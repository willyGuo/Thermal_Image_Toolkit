"""Serial Terminal right pane. The UVC controls use the shared Single UVC viewer."""

import time

from PyQt5.QtCore import QRegularExpression
from PyQt5.QtGui import QSyntaxHighlighter, QTextCharFormat
from PyQt5.QtWidgets import QTabBar

from thermal_toolkit.core.qt import (
    QColor, QFont, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QStackedWidget,
    QTextEdit, QVBoxLayout, QWidget, Qt,
)
from thermal_toolkit.features.single_uvc.gray_stats import GrayStatsBar
from thermal_toolkit.ui.widgets.groups import QualityScoreCheckBox
from thermal_toolkit.ui.widgets.inputs import FocusWheelComboBox
from thermal_toolkit.ui.widgets.preview import PreviewLabel
from thermal_toolkit.uvc.fps import PreviewFpsCounter
from .raw_points import RawPointMarkers


class ConsoleHighlighter(QSyntaxHighlighter):
    """Highlight results on the displayed line, including replies split across reads."""

    _OK_FIELD = r'(?:"(?:\w+_)?ok"|\bok)\s*[:=]\s*'
    SUCCESS = QRegularExpression(
        _OK_FIELD + r'true\b|\b(?:OK|PASS)\b(?!["\s]*[:=])',
        QRegularExpression.CaseInsensitiveOption,
    )
    FAILURE = QRegularExpression(
        # Toolkit ERROR records include the command and the device's exact reason.
        _OK_FIELD + r'false\b|\bERROR  .*|"(?:pc_)?error"\s*:\s*"[^"]+"'
        r'|"dsi_error"\s*:\s*-?[1-9]\d*\b|\bERR(?:OR)?\b(?!"\s*:)'
        r'|\b(?:(?:\w+_)?(?:FAIL(?:ED|URE)?|REJECTED|TIMEOUT)|timed out|no reply)\b',
        QRegularExpression.CaseInsensitiveOption,
    )
    GREEN = "#45f58b"
    RED = "#ff6868"

    def __init__(self, document):
        super().__init__(document)
        self.rules = []
        for pattern, color in ((self.SUCCESS, self.GREEN), (self.FAILURE, self.RED)):
            style = QTextCharFormat()
            style.setForeground(QColor(color))
            style.setFontWeight(QFont.Bold)
            self.rules.append((pattern, style))

    def highlightBlock(self, text):
        for pattern, style in self.rules:
            matches = pattern.globalMatch(text)
            while matches.hasNext():
                match = matches.next()
                self.setFormat(match.capturedStart(), match.capturedLength(), style)


class TerminalConsole(QWidget):
    CONSOLE, VIDEO = range(2)
    LATEST_COLOR = "#a8d7fa"

    def __init__(self, raw_points):
        super().__init__()
        self.setObjectName("virtualComConsole")
        self.attached = False
        self.pause_reason = ""
        self._state = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.header = QHBoxLayout()
        self.tabs = QTabBar()
        self.tabs.addTab("Console")
        self.tabs.addTab("UVC Preview")
        self.tabs.setExpanding(False)
        self.tabs.setDrawBase(False)
        self.tabs.setUsesScrollButtons(False)
        self.tabs.setElideMode(Qt.ElideNone)
        # Use the same font weight for tab measurement and painting.
        self.tabs.setStyleSheet("""
            QTabBar {font-weight:600;}
            QTabBar::tab {padding:6px 12px; border-bottom:3px solid transparent;
                          color:#b5c4d1;}
            QTabBar::tab:selected {color:#9dd5ff; border-color:#78b7e6;}
            QTabBar::tab:hover {background:#333d48;}
        """)
        self.header.addWidget(self.tabs)
        self.header.addStretch()
        self.status = QLabel("Camera stopped")
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.status.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.header.addWidget(self.status, 1)
        self.show_fps = QualityScoreCheckBox("Show FPS")
        self.show_fps.setFixedSize(110, 34)
        self.header.addWidget(self.show_fps)
        self.clear_btn = QPushButton("Clear")
        self.header.addWidget(self.clear_btn)
        layout.addLayout(self.header)

        tools = QHBoxLayout()
        tools.setSpacing(6)
        self.camera = FocusWheelComboBox()
        self.camera.setSizeAdjustPolicy(self.camera.AdjustToMinimumContentsLengthWithIcon)
        self.camera.setMinimumContentsLength(6)
        self.camera.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.camera.setMinimumWidth(90)
        self.camera.currentTextChanged.connect(self.camera.setToolTip)
        tools.addWidget(self.camera, 1)
        self.start_stop = QPushButton("Start Camera")
        self.capture = QPushButton("UVC Capture")
        self.capture.setObjectName("captureButton")
        self.capture.setToolTip("Save the UVC image and analysis, as in Single UVC Statistic.")
        self.record = QPushButton("Record UVC")
        self.record.setToolTip("Start / stop the UVC AVI recording. RAW recording is independent.")
        for button in (self.start_stop, self.capture, self.record):
            tools.addWidget(button)
        layout.addLayout(tools)

        self.views = QStackedWidget()
        self.console = QTextEdit()
        self.console.setReadOnly(True)
        self.console.setAcceptRichText(False)
        self.console.document().setMaximumBlockCount(2000)
        self._highlighter = ConsoleHighlighter(self.console.document())
        self.views.addWidget(self.console)
        self.preview = PreviewLabel("Serial Terminal - UVC Preview")
        self.preview.setMinimumSize(300, 120)
        self.preview.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.preview.setToolTip("Double-click to open a resizable preview and return to Console.")
        self.views.addWidget(self.preview)
        layout.addWidget(self.views, 1)
        self.raw_points = raw_points
        self.markers = RawPointMarkers(self.preview, self.raw_points)
        self.stats = GrayStatsBar()
        layout.addWidget(self.stats)
        self.latest = QLabel()
        self.latest.setTextFormat(Qt.PlainText)
        self.latest.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self._console_font = "font-family: Consolas, monospace;"
        self._latest_color = self.LATEST_COLOR
        layout.addWidget(self.latest)
        self.tabs.currentChanged.connect(self._show_tab)
        self._show_tab(self.CONSOLE)
        self.set_stream_state(False, False, False, False, False)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Keep the sidebar and both tabs readable when the FPS text gets long.
        rate_width = self.status.fontMetrics().horizontalAdvance("3840×2160   RX 120.0   Preview 120.0 FPS")
        reserved = self.header.minimumSize().width() + rate_width
        if self.clear_btn.isHidden():
            reserved += self.clear_btn.sizeHint().width()
        narrow = event.size().width() < reserved
        if narrow and self.header.indexOf(self.status) >= 0:
            self.header.removeWidget(self.status)
            self.layout().insertWidget(2, self.status)
        elif not narrow and self.layout().indexOf(self.status) >= 0:
            self.layout().removeWidget(self.status)
            self.header.insertWidget(2, self.status, 1)

    def set_console_font_size(self, size):
        self._console_font = f"font-family: Consolas, monospace; font-size: {size}px;"
        self.console.setStyleSheet(self._console_font)
        self._style_latest()

    def _style_latest(self):
        self.latest.setStyleSheet(
            f"background:#181c21; padding:4px 8px; color:{self._latest_color}; {self._console_font}"
        )

    def _show_tab(self, index):
        self.views.setCurrentIndex(index)
        self.latest.setVisible(index == self.VIDEO)
        self.clear_btn.setVisible(index == self.CONSOLE)
        if index == self.CONSOLE:
            self.tabs.setTabText(self.CONSOLE, "Console")
            self.console.ensureCursorVisible()
        self.stats.setVisible(index == self.VIDEO or bool(self._state and self._state[0]))

    def show_latest(self, text):
        # Truncate only the preview. A device error may be near the end of a long reply.
        self.latest.setText(text[:512])
        failed = ConsoleHighlighter.FAILURE.match(text).hasMatch()
        color = self.LATEST_COLOR
        if failed:
            color = ConsoleHighlighter.RED
        elif ConsoleHighlighter.SUCCESS.match(text).hasMatch():
            color = ConsoleHighlighter.GREEN
        if color != self._latest_color:
            self._latest_color = color
            self._style_latest()
        if failed and self.tabs.currentIndex() == self.VIDEO:
            self.tabs.setTabText(self.CONSOLE, "Console (!)")

    def set_statistics(self, values):
        if self.pause_reason:
            values = {}
        self.stats.set_values(values)

    def set_stream_state(self, running, reconnecting, ready, recording, finishing):
        state = (running or reconnecting, reconnecting, ready, recording, finishing, self.pause_reason)
        if self._state == state:
            return False
        self._state = state
        self._next_status_update = 0.0
        active = running or reconnecting
        paused = bool(self.pause_reason)
        self.camera.setEnabled(not recording and not reconnecting)
        self.start_stop.setText("Stop Camera" if active else "Start Camera")
        self.start_stop.setEnabled(not recording and (active or not paused))
        self.capture.setEnabled(ready and not paused)
        self.record.setEnabled(not finishing and (recording or (ready and not paused)))
        self.record.setText("Finalizing..." if finishing else "Stop UVC" if recording else "Record UVC")
        self.record.setStyleSheet("background:#843943; color:white;" if recording else "")
        self.stats.setVisible(active or self.tabs.currentIndex() == self.VIDEO)
        if not ready or paused:
            if paused:
                status = "UVC Paused"
                message = f"{status} — {self.pause_reason}"
            elif reconnecting:
                status = message = "Waiting for original camera..."
            elif running:
                status = message = "Waiting for UVC frame..."
            else:
                status = "Camera stopped"
                message = "Select a camera and click Start Camera."
            self.status.setText(status)
            self.status.setToolTip(message)
            self.preview.set_array(None)
            self.preview.setText(message)
            self.set_statistics({})
        else:
            self.status.setToolTip(
                "RX counts frames decoded on the PC. Preview counts frames consumed by the GUI.\n"
                "The video overlay shows Preview FPS. Statistics exclude the overlay."
            )
        return True

    def show_live_status(self, frame, fps, flow):
        now = time.monotonic()
        if self.pause_reason or now < self._next_status_update:
            return
        # RX changes every frame. Avoid relaying out the header at capture rate.
        if fps > 0:
            self._next_status_update = now + PreviewFpsCounter.UPDATE_SECONDS
        height, width = frame.shape[:2]
        rate = f"{fps:.1f}" if fps > 0 else "--"
        received = f"{flow.received_fps:.1f}" if flow.window_seconds > 0 and fps > 0 else "--"
        text = f"{width}×{height}   RX {received}   Preview {rate} FPS"
        if self.status.text() != text:
            self.status.setText(text)

    def show_record_time(self, text):
        if self.stats.record_status.text() == text:
            return
        self.stats.record_status.setText(text)
