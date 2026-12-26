"""Serial Terminal right pane. The UVC controls use the shared Single UVC viewer."""

import time

from PyQt5.QtWidgets import QTabBar

from thermal_toolkit.core.qt import (
    QHBoxLayout, QLabel, QPushButton, QSizePolicy, QStackedWidget,
    QTextEdit, QVBoxLayout, QWidget, Qt,
)
from thermal_toolkit.features.single_uvc.gray_stats import GrayStatsBar
from thermal_toolkit.ui.widgets.groups import QualityScoreCheckBox
from thermal_toolkit.ui.widgets.inputs import FocusWheelComboBox
from thermal_toolkit.ui.widgets.preview import PreviewLabel
from thermal_toolkit.uvc.fps import PreviewFpsCounter


class TerminalConsole(QWidget):
    CONSOLE, VIDEO = range(2)

    def __init__(self):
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
        self.status.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self.header.addWidget(self.status)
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
        self.console.setStyleSheet("font-family: Consolas, monospace; font-size: 14px;")
        self.views.addWidget(self.console)
        self.preview = PreviewLabel("Serial Terminal - UVC Preview")
        self.preview.setMinimumSize(300, 120)
        self.preview.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.preview.setToolTip("Double-click to open a resizable preview and return to Console.")
        self.views.addWidget(self.preview)
        layout.addWidget(self.views, 1)
        self.stats = GrayStatsBar()
        layout.addWidget(self.stats)
        self.latest = QLabel()
        self.latest.setTextFormat(Qt.PlainText)
        self.latest.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.latest.setStyleSheet("background:#181c21; padding:4px 8px; color:#a8d7fa; font:14px Consolas;")
        layout.addWidget(self.latest)
        self.tabs.currentChanged.connect(self._show_tab)
        self._show_tab(self.CONSOLE)
        self.set_stream_state(False, False, False, False, False)

    def _show_tab(self, index):
        self.views.setCurrentIndex(index)
        self.latest.setVisible(index == self.VIDEO)
        self.clear_btn.setVisible(index == self.CONSOLE)
        if index == self.CONSOLE:
            self.tabs.setTabText(self.CONSOLE, "Console")
            self.console.ensureCursorVisible()
        self.stats.setVisible(index == self.VIDEO or bool(self._state and self._state[0]))

    def show_latest(self, text):
        # A status or CFG reply can be very long. The full text stays in Console.
        self.latest.setText(text[:512])
        if "ERROR" in text and self.tabs.currentIndex() == self.VIDEO:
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
