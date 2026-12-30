"""Corrected RAW readings from the COM device, independent of UVC gray statistics."""

from thermal_toolkit.core.qt import (
    QColor, QEvent, QFont, QGridLayout, QHBoxLayout, QLabel, QPainter, QPen,
    QPushButton, QRect, QSizePolicy, Qt, QTimer, QWidget, pyqtSignal,
)
from thermal_toolkit.ui.widgets.groups import QualityScoreCheckBox, section_divider
from thermal_toolkit.ui.widgets.inputs import FocusWheelComboBox


POINTS = (("min", "Min", "#80caff"), ("max", "Max", "#ff9189"), ("center", "Center", "#74e4b0"))
WIDTH, HEIGHT = 640, 480


def decode_points(reply):
    scale = reply.get("counts_per_dn")
    if type(scale) is not int or scale not in (1, 8):
        raise ValueError("Invalid RAW scale")
    points = {}
    for key, _, _ in POINTS:
        point = reply.get(key)
        if not isinstance(point, dict):
            raise ValueError("Missing RAW point")
        x, y, value = (point.get(k) for k in ("x", "y", "value"))
        if not all(type(v) is int and 0 <= v < limit
                   for v, limit in ((x, WIDTH), (y, HEIGHT), (value, 65536))):
            raise ValueError("Invalid RAW point")
        points[key] = (x, y, value / scale)
    if (points["center"][:2] != (WIDTH // 2, HEIGHT // 2)
            or not points["min"][2] <= points["center"][2] <= points["max"][2]):
        raise ValueError("Inconsistent RAW points")
    return points


class RawPointsPanel(QWidget):
    requested = pyqtSignal(bool)
    markers_changed = pyqtSignal()

    def __init__(self, section, registers):
        super().__init__(section)
        self.setObjectName("rawPoints")
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.supported = self.blocked = False
        self.request_id = None
        self.points = {}
        self.device_mirror = None
        self.preview_mirror = None
        # Share the four register columns so CINT and DN Points stay aligned.
        row = registers.rowCount()
        self.divider = section_divider()
        self.label = QLabel("DN Points")
        self.label.setToolTip("Corrected RAW before display filters and AGC. Coordinates start at (0, 0).")
        self.rate = FocusWheelComboBox()
        self.label.setBuddy(self.rate)
        self.rate.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        self.rate.setAccessibleName("DN Points refresh rate")
        for hz in (1, 5, 10):
            self.rate.addItem(f"{hz} Hz", hz)
        self.rate.setCurrentIndex(1)
        self.rate.setToolTip("DN Points refresh rate over Virtual COM. Does not change Liveview FPS.")
        self.read = QPushButton("Read")
        self.read.setToolTip("Read Min, Max and Center from the next corrected frame.")
        self.live = QPushButton("Live")
        self.live.setObjectName("primaryButton")
        self.live.setCheckable(True)
        self.live.setToolTip("Update the DN readings. Pause keeps the last readings on the preview.")
        registers.addWidget(self.divider, row, 0, 1, 4)
        registers.addWidget(self.label, row + 1, 0)
        registers.addWidget(self.rate, row + 1, 1, Qt.AlignLeft)
        registers.addWidget(self.read, row + 1, 2)
        registers.addWidget(self.live, row + 1, 3)

        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(6)
        for column in range(3):
            layout.setColumnStretch(column, 1)
        self.values, self.coordinates = {}, {}
        for row, (key, label, _) in enumerate(POINTS):
            coord = self.coordinates[key] = QLabel()
            value = self.values[key] = QLabel()
            value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            layout.addWidget(QLabel(label), row, 0)
            layout.addWidget(coord, row, 1)
            layout.addWidget(value, row, 2)
        self.show_dn = QualityScoreCheckBox("Show DN")
        self.show_dn.setChecked(True)
        self.show_dn.setFixedSize(111, 28)
        self.show_dn.setToolTip("Show the DN value beside each crosshair in the UVC preview only.")
        self.show_dn.toggled.connect(self.markers_changed)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setStyleSheet("color: #ff6868;")
        self.status.setWordWrap(True)
        self.status.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.clear_btn = QPushButton("Clear")
        self.clear_btn.setAccessibleName("Clear DN Points markers")
        self.clear_btn.setToolTip("Stop DN updates and clear the readings and preview markers.")
        self.clear_btn.clicked.connect(self.reset)
        for button in (self.live, self.clear_btn):
            button.setMinimumWidth(60)
        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addWidget(self.show_dn)
        footer.addWidget(self.status, 1)
        footer.addWidget(self.clear_btn)
        layout.addLayout(footer, layout.rowCount(), 0, 1, 3)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.rate.currentIndexChanged.connect(self._set_rate)
        self._set_rate()
        self.read.clicked.connect(lambda: self.requested.emit(False))
        self.live.toggled.connect(self._toggle)
        self.configure(False)

    def configure(self, supported):
        self.supported = supported
        self.device_mirror = None
        self.reset()
        for widget in (self.divider, self.label, self.rate, self.read, self.live, self):
            self.parentWidget().set_body_widget_visible(widget, supported)

    def reset(self):
        self.live.setChecked(False)
        self.request_id = None
        self.show_points({})

    def _set_rate(self):
        self.timer.setInterval(1000 // self.rate.currentData())

    def _toggle(self, enabled):
        self.live.setText("Pause" if enabled else "Live")
        self.live.setEnabled(enabled or not self.blocked)
        self.read.setEnabled(not enabled and not self.blocked)
        # Ignore replies already in flight without erasing the displayed sample.
        self.request_id = None
        self.status.clear()
        if enabled:
            self.timer.start()
            self._poll()
        else:
            self.timer.stop()

    def _poll(self):
        if self.supported and self.live.isChecked() and not self.blocked and self.request_id is None:
            self.requested.emit(True)

    def set_blocked(self, blocked):
        if self.blocked == blocked:
            return
        self.blocked = blocked
        self.read.setEnabled(not blocked and not self.live.isChecked())
        self.live.setEnabled(not blocked or self.live.isChecked())
        # Keep the last reading while another device operation is in progress.
        self.request_id = None

    def show_points(self, points, error=""):
        self.points = points
        self.status.setText(error)
        for key, _, _ in POINTS:
            if points:
                x, y, dn = points[key]
                self.coordinates[key].setText(f"({x}, {y})")
                self.values[key].setText(f"{dn:.3f}")
            else:
                self.coordinates[key].clear()
                self.values[key].setText("--")
        self.markers_changed.emit()

    def set_device_status(self, status):
        # A test pattern does not show the sensor scene.
        mirror = status.get("liveview_mirror")
        if status.get("liveview") is False or status.get("test_pattern"):
            mirror = None
        if status.get("liveview") is False:
            self.request_id = None
            self.show_points({}, "Liveview stopped")
        self.device_mirror = bool(mirror) if mirror in (0, 1) else None
        self.markers_changed.emit()

    def set_preview(self, mirror):
        if mirror != self.preview_mirror:
            self.preview_mirror = mirror
            self.markers_changed.emit()


class RawPointMarkers(QWidget):
    """Paint over the displayed pixmap only. Captures, statistics and recordings stay clean."""

    ARM = 13

    def __init__(self, label, bar):
        super().__init__(label)
        self.bar = bar
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setStyleSheet("background:transparent; border:none;")
        label.installEventFilter(self)
        self.setGeometry(label.rect())
        bar.markers_changed.connect(self.refresh)
        self.refresh()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize:
            self.setGeometry(obj.rect())
        return False

    def refresh(self):
        self.setVisible(bool(self.bar.points) and self.bar.device_mirror is not None
                        and self.bar.preview_mirror is not None)
        self.update()

    @classmethod
    def _label_rect(cls, area, x, y, width, height, occupied):
        # Prefer the right side. Try the left or adjacent rows near edges and
        # when multiple points coincide (e.g. Min and Max on a flat frame).
        top = max(area.top(), min(y - height // 2, area.bottom() + 1 - height))
        gap = cls.ARM + 6
        for row in (0, 1, -1, 2, -2):
            for left in (x + gap, x - gap - width):
                left = max(area.left(), min(left, area.right() + 1 - width))
                box = QRect(left, top + row * (height + 3), width, height)
                if area.contains(box) and not any(box.intersects(other) for other in occupied):
                    return box
        return None

    def paintEvent(self, event):
        label = self.parentWidget()
        pixmap = label.pixmap()
        if not pixmap or pixmap.isNull() or not self.bar.points:
            return
        area = pixmap.rect()
        area.moveCenter(label.contentsRect().center())
        painter = QPainter(self)
        painter.setClipRect(area)
        labels = []
        for key, _, color in POINTS:
            x, y, _ = self.bar.points[key]
            if self.bar.device_mirror != self.bar.preview_mirror:
                x = WIDTH - 1 - x
            px = area.x() + int((x + .5) * area.width() / WIDTH)
            py = area.y() + int((y + .5) * area.height() / HEIGHT)
            for pen in (QPen(QColor("#10151a"), 5), QPen(QColor(color), 3)):
                painter.setPen(pen)
                painter.drawLine(px - self.ARM, py, px + self.ARM, py)
                painter.drawLine(px, py - self.ARM, px, py + self.ARM)
            if self.bar.show_dn.isChecked():
                labels.append((px, py, color, self.bar.values[key].text()))
        if not labels:
            return
        font = QFont("Consolas")
        font.setBold(True)
        font.setPixelSize(22 if area.width() >= 320 else 18)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        radius = self.ARM + 3
        occupied = [QRect(x - radius, y - radius, 2 * radius + 1, 2 * radius + 1)
                    for x, y, _, _ in labels]
        painter.setClipRect(label.contentsRect())
        painter.setBrush(QColor(14, 18, 22, 220))
        for x, y, color, text in labels:
            width, height = metrics.horizontalAdvance(text) + 10, metrics.height() + 4
            box = self._label_rect(area, x, y, width, height, occupied)
            if box is None:
                # Use the preview margins if all three labels cannot fit on a small image.
                box = self._label_rect(label.contentsRect(), x, y, width, height, occupied)
            if box is not None:
                occupied.append(box.adjusted(-1, -1, 1, 1))
                painter.setPen(Qt.NoPen)
                painter.drawRoundedRect(box, 4, 4)
                painter.setPen(QColor(color))
                painter.drawText(box, Qt.AlignCenter, text)
