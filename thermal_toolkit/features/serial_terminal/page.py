"""Event-driven console, device controls and framed RAW reception over Qt serial."""

import codecs
import json
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from PyQt5.QtCore import QIODevice, QTimer, pyqtSignal
from PyQt5.QtGui import QTextCursor
from PyQt5.QtWidgets import QToolButton
try:
    from PyQt5.QtSerialPort import QSerialPort, QSerialPortInfo
except ImportError:
    QSerialPort = QSerialPortInfo = None

from thermal_toolkit.core.qt import (
    QComboBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget, Qt,
)
from thermal_toolkit.core.settings import default_toolkit_settings
from thermal_toolkit.ui.widgets.groups import CollapsibleGroupBox
from thermal_toolkit.ui.widgets.inputs import FocusWheelComboBox
from thermal_toolkit.features.serial_terminal.file_transfer import TableTransferPanel
from .console import TerminalConsole
from .raw_points import decode_points
from .device_panel import DevicePanel, FFC_RAW_COMMAND
from .commands import (
    CORRECTION_SETTINGS, OUTPUT_SETTINGS,
    RAW_POINTS_COMMAND, RAW_STAGES, SENSOR_COMMAND_LIST, TEMPERATURE_COMMANDS,
    decode_command, setting_command,
)
from .nuc_dialog import NucCalibrationDialog
from .tdc_dialog import TdcCalibrationDialog
from .tdc_calibration import TDC_HEIGHT, TDC_TABLE_BYTES, TDC_UPLOAD_KINDS, TDC_WIDTH
from .bpr_dialog import BprCalibrationDialog
from .firmware_dialog import FirmwareUpdateDialog
from .firmware_update import DFU_ENTER_COMMAND
from .protocol import FrameParser, ProtocolFault, RESPONSE, EVENT, RAW_BEGIN, RAW_DATA, RAW_END
from .raw_receiver import RawWriter
from .cfg_upload import CFG_KINDS, NUC_BPR_BYTES, FileUploadClient
from .file_download import FileDownloadClient

LINE_ENDING = b"\r\n"
PORT_REFRESH_INTERVAL_MS = 1000


class _ConsoleInput(QLineEdit):
    """Recall messages sent from this input during the current Toolkit session."""

    def __init__(self):
        super().__init__()
        self._history = []
        self._history_index = 0
        self._draft = ""

    def finish_send(self, text):
        if text.strip():
            self._history.append(text)
        self._history_index = len(self._history)
        self._draft = ""
        self.clear()
        self.setFocus()

    def keyPressEvent(self, event):
        key = event.key()
        if event.modifiers() or key not in (Qt.Key_Up, Qt.Key_Down) or not self._history:
            super().keyPressEvent(event)
            return

        end = len(self._history)
        step = -1 if key == Qt.Key_Up else 1
        index = max(0, min(end, self._history_index + step))
        if index != self._history_index:
            if self._history_index == end:
                self._draft = self.text()
            self._history_index = index
            self.setText(self._draft if index == end else self._history[index])
        event.accept()


class SerialTerminalPage(QWidget):
    """Connection controls; console_widget is hosted in the right preview stack.

    The port belongs to the GUI event loop: readyRead/errorOccurred deliver
    events without a polling timer or blocking waitForReadyRead/BytesWritten.
    """

    MAX_PENDING_BYTES = 64 * 1024
    MAX_CONSOLE_CHARS = 256 * 1024
    result_saved = pyqtSignal(str)

    def __init__(self, parent=None, output_root_provider=None, bpr_params=None, save_bpr_params=None,
                 *, nuc_params=None, save_nuc_params=None, firmware_folder="", save_firmware_folder=None):
        super().__init__(parent)
        self.setObjectName("virtualComPage")
        self.setAttribute(Qt.WA_StyledBackground)
        self.port = QSerialPort(self) if QSerialPort is not None else None
        self._opening = False
        self._closing = False
        self._disconnect_after_nuc = False
        self._connected = False
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._rx_line_open = False
        self._skip_lf = False
        self.output_root_provider = output_root_provider or (lambda: str(Path.cwd() / "Thermal_RAW_Results"))
        self.parser = FrameParser()
        self.writer = RawWriter(self)
        self._request_id = 0
        self._pending = {}
        self._gamma_restore_request = None
        self._protocol_ready = False
        self._system_status_received = False
        self._link_session = None
        self._firmware_version = None
        self._last_capture_rx = 0
        self._ffc_raw_request = None
        self._capture_error = ""
        self._recording = False
        self._last_status_sent = 0
        self._active_transfer = 0
        self._discard_transfer = 0
        self._record_crc_retry = False
        self._snapshot_crc_retry = False
        self._bpr_crc_retry = self._nuc_crc_retry = False
        self._record_stop_requested = False
        self._record_stop_sent = 0
        self._normal_record_request = None
        self._bpr_record_request = None
        self._bpr_raw_sequence = 1
        self._active_raw_metadata = None
        self._active_raw_request = 0
        self._active_raw_retried = False
        self._retry_expected = None
        self._retry_pending = 0
        self._rejected_transfers = deque(maxlen=64)

        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        connection = CollapsibleGroupBox("Connection")
        connection_layout = QVBoxLayout(connection)
        connection_layout.setSpacing(8)
        ports = QHBoxLayout()
        self.port_combo = FocusWheelComboBox()
        self.port_combo.setAccessibleName("COM Port")
        self.port_combo.setPlaceholderText("Select COM port")
        self.port_combo.setMinimumContentsLength(12)
        self.port_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.refresh_btn = QPushButton("Refresh")
        ports.addWidget(self.port_combo, 1)
        ports.addWidget(self.refresh_btn)
        connection_layout.addLayout(ports)
        self.connect_btn = QPushButton("Connect")
        self.connect_btn.setObjectName("primaryButton")
        controls = QHBoxLayout()
        controls.addWidget(self.connect_btn, 1)
        connection_layout.addLayout(controls)
        self.status_label = QLabel("Disconnected")
        self.status_label.setWordWrap(True)
        connection_layout.addWidget(self.status_label)

        details_btn = QToolButton()
        details_btn.setObjectName("virtualComConnectionDetails")
        details_btn.setText("Connection Details")
        details_btn.setCheckable(True)
        details_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        details_btn.setArrowType(Qt.RightArrow)
        connection_layout.addWidget(details_btn, alignment=Qt.AlignLeft)
        details = QWidget()
        details_form = QFormLayout(details)
        details_form.setContentsMargins(0, 0, 0, 0)
        details_form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.baud_combo = FocusWheelComboBox()
        for baud in (9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600):
            self.baud_combo.addItem(str(baud), baud)
        self.baud_combo.setCurrentIndex(self.baud_combo.findData(115200))
        details_form.addRow("Baud Rate", self.baud_combo)
        serial_format = QLabel("8 bits / No parity / 1 stop bit")
        serial_format.setWordWrap(True)
        details_form.addRow("Format", serial_format)
        details_form.addRow("Flow Control", QLabel("None"))
        connection_layout.addWidget(details)
        details.hide()
        details_btn.toggled.connect(lambda expanded: connection.set_body_widget_visible(details, expanded))
        details_btn.toggled.connect(
            lambda expanded: details_btn.setArrowType(Qt.DownArrow if expanded else Qt.RightArrow)
        )
        self.file_transfer = TableTransferPanel(self)
        self.device = DevicePanel(connection, self.file_transfer)
        controls.addWidget(self.device.read_status, 1)
        scroll = QScrollArea()
        scroll.setObjectName("formScroll")
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.viewport().setObjectName("formViewport")
        scroll.setWidget(self.device)
        root.addWidget(scroll)

        defaults = default_toolkit_settings()
        if bpr_params is None:
            bpr_params = defaults["terminal_bpr_calibration"]
        if nuc_params is None:
            nuc_params = defaults["terminal_nuc_calibration"]
        self.tdc_supported = False
        self.tdc_dialog = TdcCalibrationDialog(self._send_calibration_request, self._send_raw_status, self)
        self.uploader = FileUploadClient(self.send_command, self._file_transfer_changed)
        self.downloader = FileDownloadClient(self.send_command, self._file_transfer_changed,
                                             self.output_root_provider, self.result_saved.emit)
        self.bpr_dimensions = None
        self.bpr_dialog = BprCalibrationDialog(
            self._start_bpr_capture, lambda: self.send_command("EXEC raw STOP"),
            self._upload_bpr_table, self.uploader.cancel, self.output_root_provider,
            bpr_params, save_bpr_params, self,
        )
        self.nuc_dialog = NucCalibrationDialog(
            self._send_calibration_request, self._send_raw_ack, nuc_params, save_nuc_params, self,
            bpr_parameters=self.bpr_dialog.parameters,
        )
        self.nuc_supported = False
        self.dfu_supported = False
        self.firmware_dialog = FirmwareUpdateDialog(
            self._request_firmware_dfu, self._firmware_runtime_gone, self.disconnect_port, self,
            folder=firmware_folder, save_folder=save_firmware_folder,
        )

        self.raw_points = self.device.raw_points
        self.console_widget = TerminalConsole(self.raw_points)
        self.raw_points.requested.connect(self._request_points)
        self.console = self.console_widget.console
        self.clear_btn = self.console_widget.clear_btn
        self.message_edit = _ConsoleInput()
        self.message_edit.setMaxLength(4096)
        self.message_edit.setPlaceholderText("Type a message and press Enter")
        self.message_edit.setToolTip(
            "Enter or Send transmits UTF-8 text followed by CRLF. "
            "Use Up and Down to recall messages sent during this session."
        )
        send_row = QHBoxLayout()
        send_row.addWidget(self.message_edit, 1)
        self.send_btn = QPushButton("Send")
        self.send_btn.setObjectName("primaryButton")
        send_row.addWidget(self.send_btn)
        self.console_widget.layout().addLayout(send_row)

        self.refresh_btn.clicked.connect(self.refresh_ports)
        self.port_combo.currentIndexChanged.connect(
            lambda _index: self.port_combo.setToolTip(self.port_combo.currentText())
        )
        self.connect_btn.clicked.connect(self.toggle_connection)
        self.send_btn.clicked.connect(self.send_message)
        self.message_edit.returnPressed.connect(self.send_message)
        self.clear_btn.clicked.connect(self.clear_console)
        self.device.command.connect(self.send_command)
        self.device.gamma_read_requested.connect(self._restore_gamma)
        self.device.gamma.preview.connect(self._preview_gamma)
        self.device.nuc_calibration_requested.connect(self.nuc_dialog.open_calibration)
        self.nuc_dialog.state_changed.connect(self._sync_control_pending)
        self.device.tdc_calibration_requested.connect(self.tdc_dialog.open_calibration)
        self.tdc_dialog.state_changed.connect(self._sync_control_pending)
        self.device.bpr_calibration_requested.connect(self.open_bpr_calibration)
        self.bpr_dialog.state_changed.connect(self._sync_control_pending)
        self.device.firmware_update_requested.connect(self.open_firmware_update)
        self.firmware_dialog.state_changed.connect(self._firmware_update_changed)
        self.file_transfer.send_btn.clicked.connect(self.start_file_upload)
        self.file_transfer.receive_btn.clicked.connect(self.start_file_download)
        self.file_transfer.cancel_btn.clicked.connect(self.cancel_file_transfer)
        self.writer.acknowledged.connect(self._writer_acknowledged)
        self.writer.file_saved.connect(self._file_saved)
        self.writer.recording_finished.connect(self._recording_finished)
        self.writer.progress.connect(self._writer_progress)
        self.writer.failed.connect(self._writer_failed)
        self.writer.retry_ready.connect(self._writer_retry_ready)
        self.request_timer = QTimer(self)
        self.request_timer.setInterval(1000)
        self.request_timer.timeout.connect(self._check_timeouts)
        self.request_timer.start()
        if self.port is not None:
            self.port.setReadBufferSize(self.MAX_PENDING_BYTES)
            self.port.readyRead.connect(self.read_received)
            self.port.errorOccurred.connect(self.handle_error)
        self.refresh_ports()
        self.port_refresh_timer = QTimer(self)
        self.port_refresh_timer.setInterval(PORT_REFRESH_INTERVAL_MS)
        self.port_refresh_timer.timeout.connect(self.refresh_ports)
        self.port_refresh_timer.start()
        self.update_controls()

    def showEvent(self, event):
        # Fit all four columns even when the CINT label includes the capacitance.
        self.setMinimumWidth(350)
        super().showEvent(event)

    def hideEvent(self, event):
        # Only leaving Serial Terminal stops polling. Collapsing Sensor & Lens
        # should leave both the inline and detached preview markers live.
        self.raw_points.reset()
        self.setMinimumWidth(0)
        super().hideEvent(event)

    def refresh_ports(self):
        if self._connected:
            return
        ports = []
        if QSerialPortInfo is not None:
            for info in sorted(QSerialPortInfo.availablePorts(), key=lambda item: item.portName()):
                name, description = info.portName(), info.description()
                ports.append((f"{name} — {description}" if description else name, name))
        current = [(self.port_combo.itemText(index), self.port_combo.itemData(index))
                   for index in range(self.port_combo.count())]
        if ports == current:
            return
        selected = self.port_combo.currentData()
        self.port_combo.blockSignals(True)
        try:
            self.port_combo.clear()
            for label, name in ports:
                self.port_combo.addItem(label, name)
            index = self.port_combo.findData(selected)
            if self.port_combo.count():
                self.port_combo.setCurrentIndex(max(index, 0))
        finally:
            self.port_combo.blockSignals(False)
        self.port_combo.setToolTip(self.port_combo.currentText())
        if ports and not current and self.status_label.text().startswith("No COM ports"):
            self.status_label.setText("Disconnected. Select a COM port and click Connect.")
        self.update_controls()

    def update_controls(self):
        available = self.port is not None
        self.port_combo.setEnabled(available and not self._connected)
        self.baud_combo.setEnabled(available and not self._connected)
        self.refresh_btn.setEnabled(available and not self._connected)
        self.connect_btn.setText("Disconnect" if self._connected else "Connect")
        self.connect_btn.setEnabled(available and not self._disconnect_after_nuc
                                    and (self._connected or self.port_combo.count() > 0))
        self.send_btn.setEnabled(self._connected)
        self.message_edit.setEnabled(self._connected)
        if not available:
            self.status_label.setText("QtSerialPort is unavailable; reinstall PyQt5 to enable serial ports.")
        elif not self._connected and self.port_combo.count() == 0:
            self.status_label.setText("No COM ports found. The list updates automatically when a device is connected.")

    def toggle_connection(self):
        if self._connected:
            if self.nuc_dialog.active or any(decode_command(command).kind.startswith("nuc_") for command, _, _ in self._pending.values()):
                if self.send_command("EXEC nuc CANCEL"):
                    self._disconnect_after_nuc = True
                    self.status_label.setText("Cancelling NUC before disconnecting…")
                    self.nuc_dialog.cancel_raw()
                    self.update_controls()
                    return
            self.disconnect_port()
            return
        if self.port is None or not self.port_combo.currentData():
            return
        name = self.port_combo.currentData()
        self.port.setPortName(name)
        self.port.setBaudRate(self.baud_combo.currentData())
        self.port.setDataBits(QSerialPort.Data8)
        self.port.setParity(QSerialPort.NoParity)
        self.port.setStopBits(QSerialPort.OneStop)
        self.port.setFlowControl(QSerialPort.NoFlowControl)
        self._opening = True
        opened = self.port.open(QIODevice.ReadWrite)
        self._opening = False
        if not opened:
            message = f"Cannot open {name}: {self.port.errorString()}"
            self.status_label.setText(message)
            self.append_record("ERROR", message)
            self.update_controls()
            return
        self._connected = True
        self._capture_error = ""
        self.device.reset_capture_status()
        self.parser.reset()
        self._decoder.reset()
        self._skip_lf = False
        message = f"Connected: {name} / {self.baud_combo.currentText()} / 8N1"
        self.status_label.setText(message)
        self.append_record("SYS", message)
        self.update_controls()
        self.message_edit.setFocus()
        self.send_command("HELLO")

    def disconnect_port(self):
        if self._closing:
            return
        self._closing = True
        self._disconnect_after_nuc = False
        was_connected = self._connected
        self._connected = False
        self._protocol_ready = False
        self._system_status_received = False
        self._link_session = None
        self._firmware_version = None
        self._recording = False
        self._pending.clear()
        self.raw_points.configure(False)
        self._gamma_restore_request = None
        self._active_transfer = self._discard_transfer = 0
        self._record_crc_retry = False
        self._snapshot_crc_retry = False
        self._bpr_crc_retry = self._nuc_crc_retry = False
        self._record_stop_requested = False
        self._record_stop_sent = 0
        self._normal_record_request = None
        self._bpr_record_request = None
        self._active_raw_metadata = None
        self._active_raw_request = 0
        self._active_raw_retried = False
        self._retry_expected = None
        self._retry_pending = 0
        self._rejected_transfers.clear()
        self.writer.abort(self._capture_error or "COM disconnected")
        self.parser.reset()
        self.device.set_ready(False)
        self.nuc_supported = False
        self.device.set_action_supported("NUC", False)
        self.device.set_action_supported("NUC_BPR", False)
        self.nuc_dialog.disconnected()
        self.tdc_supported = False
        self.device.set_action_supported("TDC", False)
        self.tdc_dialog.disconnected()
        self.bpr_dimensions = None
        self.device.set_action_supported("BPR", False)
        self.dfu_supported = False
        self.device.set_action_supported("FIRMWARE", False)
        self.device.set_action_supported(FFC_RAW_COMMAND, False)
        for command in TEMPERATURE_COMMANDS:
            self.device.set_action_supported(command, False)
        self._ffc_raw_request = None
        self.firmware_dialog.available = False
        self.firmware_dialog.com_disconnected()
        self.firmware_dialog.refresh()
        self.uploader.disconnected()
        self.bpr_dialog.disconnected()
        self.downloader.disconnected()
        self.file_transfer.set_available(False, False)
        if self.port is not None and self.port.isOpen():
            self.port.close()
        tail = self._decoder.decode(b"", final=True)
        if tail:
            self.append_received(tail)
        self._decoder.reset()
        self._skip_lf = False
        self._closing = False
        if was_connected:
            self.append_record("SYS", "Disconnected")
        self.status_label.setText("Disconnected")
        self.update_controls()

    def handle_error(self, error):
        if self.port is None or self._opening or self._closing or not self._connected:
            return
        if error in (QSerialPort.NoError, QSerialPort.TimeoutError):
            return
        message = self.port.errorString()
        self.append_record("ERROR", message)
        self.disconnect_port()
        self.status_label.setText(f"Disconnected: {message}")

    def send_message(self):
        if not self._connected or not self.port.isOpen():
            return
        text = self.message_edit.text()
        if text.split(" ", 1)[0] in {"LIST", "GET", "SET", "EXEC", "FILE"}:
            if self.send_command(text):
                self.message_edit.finish_send(text)
            return
        if any(ch in text for ch in "\r\n\0"):
            self.append_record("ERROR", "Enter one line of text at a time.")
            return
        payload = text.encode("utf-8") + LINE_ENDING
        if self.port.bytesToWrite() + len(payload) > self.MAX_PENDING_BYTES:
            self.append_record("ERROR", "Transmit queue is full. Wait for the device before sending again.")
            return
        queued = self.port.write(payload)
        if queued != len(payload):
            self.append_record("ERROR", f"Only {max(queued, 0)}/{len(payload)} bytes queued; message was not fully sent.")
            return
        # TX records bytes accepted by Qt, not an acknowledgement from the device.
        self.append_record("TX", text)
        self.message_edit.finish_send(text)

    def _request_points(self, quiet):
        if not self._protocol_ready or self.raw_points.blocked or not self.raw_points.supported:
            return
        if quiet and self._pending:
            return
        self.send_command(RAW_POINTS_COMMAND, quiet=quiet)

    def _points_reply(self, item, quiet):
        # A late reply after Pause, Clear, a calibration or a page switch is obsolete.
        if item.request_id != self.raw_points.request_id:
            return
        self.raw_points.request_id = None
        try:
            if isinstance(item, ProtocolFault):
                raise ValueError("Invalid RAW points packet")
            reply = item.json()
            if reply.get("ok") is not True:
                raise ValueError(reply.get("error") or "No RAW data")
            points = decode_points(reply)
        except ValueError as error:
            self.raw_points.show_points({}, str(error).replace("_", " ").capitalize())
            if not quiet:
                self.append_record("ERROR", f"{RAW_POINTS_COMMAND}: {error}")
            return
        self.raw_points.show_points(points)
        if not quiet:
            self.append_record("RX", json.dumps(reply))

    def read_received(self):
        data = bytes(self.port.readAll())
        refresh_controls = False
        for item in self.parser.feed(data):
            if isinstance(item, bytes):
                self.append_received(self._decoder.decode(item))
                continue
            if item.kind == RESPONSE:
                pending = self._pending.get(item.request_id)
                if pending and pending[0] == RAW_POINTS_COMMAND:
                    self._pending.pop(item.request_id)
                    self._points_reply(item, pending[2])
                    continue
            # Point polling does not change any device or calibration controls.
            refresh_controls = True
            if isinstance(item, ProtocolFault):
                if item.kind == RESPONSE and self.tdc_dialog.temperature_reply(item.request_id, {}):
                    self._pending.pop(item.request_id, None)
                    continue
                if (item.kind in (RAW_BEGIN, RAW_DATA, RAW_END)
                    and item.transfer_id in self._rejected_transfers):
                    continue
                transfer = self.active_file_transfer()
                if transfer:
                    if item.payload_crc and item.kind == RESPONSE and item.request_id:
                        pending = self._pending.get(item.request_id)
                        if pending is None:
                            continue
                        if transfer.retry_interrupted(pending[0]):
                            self._pending.pop(item.request_id, None)
                            continue
                    transfer.disconnected("File transfer response CRC failed. Reconnect before retrying.")
                    self.disconnect_port()
                    break
                if self.nuc_dialog.receiving_raw:
                    if self._nuc_crc_retry and self.nuc_dialog.retry_raw_crc(item, self._send_raw_status):
                        self._rejected_transfers.append(item.transfer_id)
                    else:
                        self.nuc_dialog.raw_failed(item.message, item.transfer_id)
                elif self.tdc_dialog.request_id is not None and self.tdc_dialog.request_id == item.request_id:
                    if item.payload_crc and item.kind in (RAW_DATA, RAW_END) and self.tdc_dialog.retry_raw(item.transfer_id):
                        self._rejected_transfers.append(item.transfer_id)
                    else:
                        self.tdc_dialog.raw_failed(item.message, item.transfer_id)
                elif self._retry_capture_crc(item):
                    pass
                else:
                    self._raw_failed(item.message)
                continue
            try:
                if item.kind == RESPONSE:
                    self._response(item)
                elif item.kind == EVENT:
                    self._event(item.json(), item.request_id)
                elif item.kind in (RAW_BEGIN, RAW_DATA, RAW_END):
                    if not self._protocol_ready:
                        continue
                    if item.transfer_id in self._rejected_transfers:
                        continue
                    if self.nuc_dialog.receiving_raw and item.request_id == self.nuc_dialog.request_id:
                        if self._nuc_crc_retry and self.nuc_dialog.retry_raw_gap(item, self._send_raw_status):
                            self._rejected_transfers.append(item.transfer_id)
                            continue
                        self.nuc_dialog.receive_raw(item, self._link_session)
                        continue
                    if self.tdc_dialog.request_id is not None and item.request_id == self.tdc_dialog.request_id:
                        if self.tdc_dialog.receive_raw(item, self._link_session):
                            self._rejected_transfers.append(item.transfer_id)
                        continue
                    if item.kind == RAW_BEGIN:
                        metadata = item.json()
                        if metadata.get("kind") == "tdc":
                            self._rejected_transfers.append(item.transfer_id)
                            self._send_raw_ack(item.transfer_id, False)
                            continue
                        if metadata.get("kind") == "nuc":
                            self._send_raw_ack(item.transfer_id, False)
                            continue
                        if metadata.get("link_session") != self._link_session:
                            self._acknowledge(item.transfer_id, False)
                            continue
                        self._active_transfer = item.transfer_id
                        if self._retry_expected is not None:
                            request, expected = self._retry_expected
                            if self._retry_pending or item.request_id != request or metadata != expected:
                                raise ValueError("RAW retry changed the image identity")
                            self._active_raw_retried = True
                            self._retry_expected = None
                        else:
                            self._active_raw_retried = False
                        self._active_raw_metadata = metadata
                        self._active_raw_request = item.request_id
                        self._bpr_raw_sequence = 1
                        self._discard_transfer = 0
                        self.device.set_capture_active(True)
                    if item.transfer_id != self._active_transfer or item.transfer_id == self._discard_transfer:
                        continue
                    if item.kind in (RAW_DATA, RAW_END) and item.request_id == self._bpr_record_request:
                        if (item.sequence > self._bpr_raw_sequence and self._retry_capture_frame(
                                item.kind, item.transfer_id, item.request_id, "BPR RAW packet missing")):
                            continue
                        self._bpr_raw_sequence += 1
                    self._last_capture_rx = time.monotonic()
                    settings = self.device.saved_cfg_settings() if item.kind == RAW_BEGIN else None
                    if not self.writer.submit(item, self.output_root_provider() if item.kind == RAW_BEGIN else None, settings):
                        self._raw_failed("PC writer queue is full")
            except (ValueError, TypeError, KeyError, OSError) as exc:
                transfer = self.active_file_transfer()
                if transfer:
                    transfer.disconnected(f"File transfer response failed: {exc}. Reconnect before retrying.")
                    self.disconnect_port()
                    break
                self._raw_failed(str(exc))
        if refresh_controls:
            self._sync_control_pending()

    def _restore_gamma(self, command="GET gamma value"):
        # Only the Read button may turn a query into an ISP preview.
        if not self.send_command(command):
            self.device.gamma_error("Gamma request not sent")
            return
        self._gamma_restore_request = self._request_id
        self._sync_control_pending()

    def _gamma_restore_reply(self, curve, kind, sent):
        # The readback supersedes any earlier slider reply still in flight.
        for request, (text, started, quiet) in list(self._pending.items()):
            if quiet and started <= sent and decode_command(text).kind == "gamma_preview":
                self._pending.pop(request)
        if curve.get("restart_required"):
            return
        if curve["enabled"] == curve["saved_enabled"] and curve["value"] == curve["saved_value"]:
            return
        if kind == "gamma_read":
            # 'keep' restores the original ISP table, including Custom curves.
            self._restore_gamma(f"SET gamma preview keep {int(curve['saved_enabled'])}")
        else:
            self.device.gamma_error("Camera did not restore the saved Gamma")

    def _preview_gamma(self, command):
        # At most one outstanding preview. Retry with the latest controls only.
        if any(decode_command(text).kind == "gamma_preview" for text, _, _ in self._pending.values()):
            self.device.gamma.timer.start()
            return
        if not self.send_command(command, quiet=True):
            self.device.gamma_error("Preview not sent")

    def send_command(self, command, *, quiet=False):
        if any(ch in command for ch in "\r\n\0"):
            self.append_record("ERROR", "Enter one command at a time.")
            return False
        cmd = decode_command(command)
        command = cmd.text
        if cmd.kind == "other":
            self.append_record("ERROR", "Unknown or incomplete device command.")
            return False
        if cmd.kind == "ffc_raw" and self._ffc_raw_request is not None:
            return False
        # Pause and Clear retire the old ID. A new Read need not wait for its reply.
        if cmd.kind == "raw_points" and self.raw_points.request_id is not None:
            return False
        if cmd.kind == "stop":
            # User intent also suppresses a queued retry when TX cannot accept STOP.
            self._record_stop_requested = True
            self._record_stop_sent = time.monotonic()
        if not self._connected or not self.port.isOpen():
            self.device.set_capture_active(False)
            return False
        if len(self._pending) >= 8:
            self.append_record("ERROR", "Device command queue is full; wait for replies.")
            return False
        self._request_id = self._request_id % 0xffffffff + 1
        payload = f"@{self._request_id} {command}".encode("utf-8") + LINE_ENDING
        if len(payload) > 1026 or b"\n" in payload[:-2] or b"\r" in payload[:-2] or b"\0" in payload or self.port.bytesToWrite() + len(payload) > self.MAX_PENDING_BYTES:
            self.append_record("ERROR", "Invalid command or transmit queue is full.")
            return False
        if self.port.write(payload) != len(payload):
            self.append_record("ERROR", "Command was not fully queued; reconnect before retrying.")
            self.disconnect_port()
            return False
        sent = time.monotonic()
        self._pending[self._request_id] = (command, sent, quiet)
        if cmd.kind == "raw_points":
            self.raw_points.request_id = self._request_id
        if command in TEMPERATURE_COMMANDS and not quiet:
            self.device.temperature_notice("Reading...", cmd.text)
        elif cmd.is_sensor_register:
            self.device.sensor_rows[cmd.parameter].notice("")
        if cmd.kind == "status" and cmd.module in ("system", "raw"):
            self._last_status_sent = sent
        if cmd.kind == "ffc_raw":
            self._ffc_raw_request = self._request_id
            self._capture_error = ""
            self.device.progress.setValue(0)
            self.device.capture_status.setText("Running FFC and capturing reference frames…")
        if cmd.kind in ("snapshot", "record"):
            if cmd.kind == "snapshot" and not self.device.capture_active:
                self._record_stop_requested = False
            self._capture_error = ""
            self.device.progress.setValue(0)
            self.device.set_capture_active(True)
            self._last_capture_rx = time.monotonic()
        if cmd.kind != "raw_points":
            self._sync_control_pending()
        if not quiet and not command.startswith(("FILE DATA ", "FILE READ ")):
            self.append_record("TX", f"@{self._request_id} {command}")
        return True

    def _response(self, frame):
        value = frame.json()
        pending = self._pending.pop(frame.request_id, None)
        restore_gamma = frame.request_id == self._gamma_restore_request
        if restore_gamma:
            self._gamma_restore_request = None
        self._sync_control_pending()
        if pending is None:
            if frame.request_id == 0 and not value.get("ok"):
                self.append_record("ERROR", str(value.get("error", "Device protocol error")))
            return
        command, _sent, quiet = pending
        cmd = decode_command(command)
        if self.tdc_dialog.temperature_reply(frame.request_id, value):
            return
        if cmd.kind == "dfu":
            self.firmware_dialog.acknowledged(frame.request_id, value)
            self.append_record("RX" if value.get("ok") else "ERROR", f"{command} {json.dumps(value)}")
            return
        transfer = self.active_file_transfer()
        if cmd.kind == "file" and transfer:
            if self._disconnect_after_nuc:
                return
            if transfer.accept(command, value):
                self._sync_control_pending()
                return
        if cmd.kind == "tdc_capture" and frame.request_id == self.tdc_dialog.request_id:
            self.tdc_dialog.reply(frame.request_id, value)
            return
        if cmd.kind.startswith("nuc_"):
            if self._disconnect_after_nuc:
                if cmd.kind == "nuc_cancel":
                    self.disconnect_port()
                return
            if "nuc_phase" in value:
                self.nuc_dialog.update_status(value)
            self.nuc_dialog.reply(frame.request_id, cmd.text, value)
            if not value.get("ok"):
                self.append_record("ERROR", f"{command}: {value.get('error', 'NUC_FAILED')}")
                if self.nuc_dialog.pending != "EXEC nuc CANCEL":
                    self.send_command("GET system status", quiet=True)
            else:
                if not quiet:
                    self.append_record("RX", f"@{frame.request_id} {command} {json.dumps(value)}")
                if cmd.kind == "nuc_cancel":
                    self.send_command("LIST system settings", quiet=True)
            self._sync_control_pending()
            return
        if not value.get("ok"):
            if command == SENSOR_COMMAND_LIST and quiet:
                return
            error = value.get("error", "Device rejected request")
            message = f"{command}: {error}"
            if cmd.kind == "cfg_set" and cmd.parameter in OUTPUT_SETTINGS and "result" in value:
                message += f" (result={value['result']})"
                if value.get("width") or value.get("height"):
                    message += f" reported={value.get('width', 0)}x{value.get('height', 0)}"
            self.append_record("ERROR", message)
            if cmd.kind in ("gamma_read", "gamma_write", "gamma_preview"):
                self.device.gamma_error(error)
            if cmd.kind in ("cpld_get", "cpld_set"):
                self.device.cpld_reply(value)
            if cmd.kind == "cfg_set" and cmd.parameter in OUTPUT_SETTINGS:
                self.device.output_write_result(cmd, value)
                self.send_command(f"GET liveview {cmd.parameter}", quiet=True)
            elif cmd.kind == "cfg_set" and cmd.key in CORRECTION_SETTINGS:
                self.device.correction_write_result(cmd.key, error)
                self.send_command(setting_command("GET", cmd.key), quiet=True)
            if cmd.kind == "test_pattern":
                self.device.output_write_result(cmd, value)
                self.send_command("GET liveview status", quiet=True)
            if cmd.text in TEMPERATURE_COMMANDS:
                notice = "Unavailable" if error == "VTEMP_UNAVAILABLE" else "Read failed"
                self.device.temperature_notice(notice, cmd.text)
            elif cmd.is_sensor_register:
                label = cmd.parameter.upper()
                action = "read" if cmd.kind.endswith("_get") else "write"
                self.device.sensor_rows[cmd.parameter].notice({
                    f"INVALID_{label}_VALUE": f"Invalid {label} value. Check the range shown in the field tooltip.",
                    f"SENSOR_{label}_CFG_RESTART_REQUIRED": f"Restart Liveview to load the uploaded CFG before writing {label}.",
                    f"SENSOR_{label}_CFG_SAVE_FAILED": f"Could not save {label} to CFG. Previous {label} restored.",
                    f"SENSOR_{label}_RESTORE_FAILED": f"Could not restore {label}. Restart Liveview and read again.",
                }.get(str(error), f"{label} {action} failed."))
            if cmd.kind == "ffc_raw":
                self._ffc_raw_request = None
                self.device.capture_status.setText(f"FFC RAW capture failed. {error}")
            elif cmd.kind in ("snapshot", "record"):
                self.device.set_capture_active(False)
                detail = {
                    "RAW_AGC_DISABLED": "AGC Output RAW unavailable. Enable Percentile Linear or Weighted Mapping first.",
                    "RAW_CAPTURE_BUSY": "Device busy. Wait for the current capture or file transfer to finish.",
                    "RAW_LIVEVIEW_UNAVAILABLE": "RAW capture unavailable. Check the device Liveview status.",
                }.get(error, str(error))
                self.device.capture_status.setText(detail)
                self.bpr_dialog.capture_failed(frame.request_id, error)
                self._sync_control_pending()
            elif cmd.kind in ("gamma_set", "shutter_set"):
                self.send_command("GET system status", quiet=True)
            return
        if cmd.kind == "tone_curve":
            lines = [
                f"Tone Curve ISP API readback, pipeline={value['pipeline_id']}, "
                f"enable={int(value['enabled'])}, mode={value['mode']}, auto_sel={value['auto_select']}",
                f"AGC={value['agc']}, revision={value['revision']}, "
                f"manual LUT active={'yes' if value['manual_lut_active'] else 'no'}",
            ]
            if value.get("input_scale") is not None:
                lines.append(f"RAWALL packing scale: x{value['input_scale']}")
                offset = value.get("normalization_offset_dn", 0)
                gain = value.get("normalization_gain", 1)
                lines.append(f"Input normalization: u12=clamp((RAW12-{offset})*{gain},0,4095)")
            lines.extend([
                "Input Y/V blend (0=Y, 63=V): " + " ".join(map(str, value["input_yv_blend"])),
                "Manual LUT, X in normalized RAW12 coordinates (before x16), Y in 0..4095",
                "Table  Index     X     Y",
            ])
            for name, key in (("Left", "manual_left"), ("Right", "manual_right")):
                for index, (x, y) in enumerate(value[key]):
                    lines.append(f"{name:<5}  {index:>5} {x:>5} {y:>5}")
            self.append_record("RX", "\n".join(lines))
            return
        if cmd.kind == "tdc_diagnostic":
            has_gfx = value.get("gfx") is True
            method = "GFX" if has_gfx else "CPU math"
            gfx_header = "  GFX RAW" if has_gfx else ""
            lines = [
                f"TDC {method} (synthetic), reference {value['reference_c']:g} C, "
                f"Sensor {value['sensor_c']:g} C, Lens {value['lens_c']:g} C, input {value['raw_in_dn']} DN",
                f"Pt   Sensor K   Lens K   Drift DN  Exp Drift   Corr  Exp Corr  Pred RAW{gfx_header}  Result",
            ]
            for point in value["points"]:
                result = "PASS" if point["pass"] else "FAIL"
                gfx_raw = f"  {point['gfx_raw_dn']:>7}" if has_gfx else ""
                lines.append(
                    f"{point['point']:>2}   {point['sensor_k']:>8g}  {point['lens_k']:>7g}  "
                    f"{point['drift_dn']:>9g}  {point['expected_drift_dn']:>9g}  {point['correction_dn']:>5}  "
                    f"{point['expected_dn']:>8}  {point['predicted_raw_dn']:>8}{gfx_raw}  {result}"
                )
            detail = "GFX RAW is the device readback." if has_gfx else "RAW is predicted."
            lines.append(f"{value['passed']}/{value['total']} passed. K in DN/C; {detail}")
            self.append_record("RX", "\n".join(lines))
            return
        if cmd.kind == "hello":
            if value.get("protocol") != 1 or not value.get("raw_ack"):
                raise ValueError("Unsupported device protocol")
            for command, capability in TEMPERATURE_COMMANDS.items():
                self.device.set_action_supported(command, value.get(capability) is True)
            self._link_session = value["link_session"]
            version = value.get("firmware")
            self._firmware_version = version if isinstance(version, str) and version else None
            self._protocol_ready = True
            self._system_status_received = False
            self.raw_points.configure(value.get("raw_points") is True)
            self._record_crc_retry = value.get("record_crc_retry") is True
            self._snapshot_crc_retry = value.get("snapshot_crc_retry") is True
            self._bpr_crc_retry = value.get("bpr_crc_retry") is True
            self._nuc_crc_retry = value.get("nuc_crc_retry") is True
            for transfer in (self.uploader, self.downloader, self.nuc_dialog.uploader, self.tdc_dialog.uploader):
                transfer.retry_enabled = value.get("calibration_file_retry") is True
            self.device.set_action_supported(FFC_RAW_COMMAND, value.get("ffc_raw_capture") is True)
            self.dfu_supported = value.get("firmware_dfu") is True
            self.device.set_action_supported("FIRMWARE", self.dfu_supported)
            self.file_transfer.configure(value)
            dimensions = (value.get("width"), value.get("height"), value.get("sensor_bits"))
            self.nuc_supported = (
                value.get("nuc_raw_calibration") is True and value.get("nuc_unpatched_raw") is True
                and "nuc_kb_x8" in self.file_transfer.targets and dimensions[:2] == (640, 480)
                and value.get("container_bits") == 16 and 1 <= self.file_transfer.chunk <= 256
            )
            self.device.set_action_supported("NUC", self.nuc_supported)
            joint = (self.nuc_supported and value.get("nuc_bpr_calibration") is True
                     and self.file_transfer.maximum >= NUC_BPR_BYTES)
            self.device.set_action_supported("NUC_BPR", joint)
            if self.nuc_supported:
                self.nuc_dialog.connected(self.file_transfer.chunk, joint, dimensions[2])
            elif value.get("nuc_raw_calibration") is True and value.get("nuc_unpatched_raw") is not True:
                self.append_record("NUC", "Update device firmware to capture unpatched RAW for Calibrate NUC.")
            self.tdc_supported = (
                value.get("tdc_raw_calibration") is True
                and TDC_UPLOAD_KINDS.issubset(self.file_transfer.targets)
                and dimensions[:2] == (TDC_WIDTH, TDC_HEIGHT) and value.get("container_bits") == 16
                and 1 <= self.file_transfer.chunk <= 256
                and self.file_transfer.maximum >= TDC_TABLE_BYTES
            )
            self.tdc_dialog.chunk = self.file_transfer.chunk
            self.tdc_dialog.capture_component = value.get("tdc_capture_component") is True
            self.device.set_action_supported("TDC", self.tdc_supported)
            self.bpr_dimensions = (
                dimensions if value.get("bpr_capture") is True and "dpc" in self.file_transfer.targets
                and dimensions[:2] == (640, 480) and type(dimensions[2]) is int and 1 <= dimensions[2] <= 16
                else None
            )
            self.device.set_action_supported("BPR", self.bpr_dimensions is not None)
            self.device.set_ready(False)
            device = value.get("device") or "Device"
            firmware = f" / {self._firmware_version}" if self._firmware_version else ""
            self.status_label.setText(f"Connected: {self.port_combo.currentData()} / {device}{firmware}")
            self.send_command("LIST system settings", quiet=True)
            self.send_command("GET system status", quiet=True)
            self.send_command(SENSOR_COMMAND_LIST, quiet=True)
        elif command == SENSOR_COMMAND_LIST:
            self.device.set_sensor_commands(value.get("commands"))
        elif cmd.kind == "list_settings" and cmd.module == "system":
            self.device.load_schema(value["settings"])
            self.device.set_ready(True)
            if not quiet:
                settings = self.device.saved_cfg_settings()
                lines = [f"@{frame.request_id} {command} ({len(settings)} device settings)"]
                lines.extend(f"  {key} = {setting}" for key, setting in settings.items())
                self.append_record("RX", "\n".join(lines))
                # Read All needs the runtime pattern and route in addition to saved CFG values.
                if "mipi_source" in self.device.schema or "test_pattern" in self.device.schema:
                    self.send_command("GET liveview status", quiet=True)
            return
        elif cmd.kind in ("cfg_get", "cfg_set"):
            if cmd.kind == "cfg_set" and cmd.parameter in OUTPUT_SETTINGS:
                self.device.output_write_result(cmd, value)
            else:
                if cmd.kind == "cfg_set" and cmd.key in CORRECTION_SETTINGS:
                    self.device.correction_write_result(cmd.key, None)
                self.device.update_value(value["key"], value["value"])
            # Enabling either AGC mode also disables the other one.
            if (cmd.kind == "cfg_set" and cmd.key in ("agc_weighted_enable", "agc_histogram_p1_p99_enable")
                    and str(value["value"]) == "1"):
                self.send_command("LIST system settings", quiet=True)
            if value["key"] in OUTPUT_SETTINGS:
                self.send_command("GET liveview status", quiet=True)
        elif cmd.kind in ("gamma_read", "gamma_write", "gamma_preview"):
            curve = value.get("curve")
            self.device.gamma_reply(curve, sync_controls=restore_gamma or cmd.kind != "gamma_preview")
            if quiet:
                return
            if restore_gamma:
                self.append_record("RX", json.dumps(value, ensure_ascii=False))
                self._gamma_restore_reply(curve, cmd.kind, _sent)
                return
        elif cmd.kind == "test_pattern":
            self.device.output_write_result(cmd, value)
            self.send_command("GET liveview status", quiet=True)
        elif cmd.kind == "gamma_set":
            self.device.update_gamma(str(value.get("value")) == "1", explicit=True)
            self.send_command("GET system status", quiet=True)
        elif cmd.kind == "shutter_set":
            self.device.update_shutter("open" if command.split()[-1] == "OPEN" else "closed")
            self.send_command("GET system status", quiet=True)
        elif cmd.kind in ("cpld_get", "cpld_set"):
            self.device.cpld_reply(value)
        elif cmd.text in TEMPERATURE_COMMANDS:
            self.device.update_temperature(cmd.text, value)
        elif cmd.is_sensor_register:
            label = cmd.parameter.upper()
            notice = ""
            if cmd.kind.endswith("_set"):
                notice = (f"{label} applied and saved to CFG." if value.get("persistent") is True
                          else f"{label} applied. CFG save was not confirmed.")
            self.device.sensor_rows[cmd.parameter].update_value(value.get("value"), notice=notice)
        elif cmd.kind == "gamma_get":
            self.device.update_gamma(str(value.get("value")) == "1", explicit=True)
        elif cmd.kind == "shutter_get":
            self.device.update_shutter(value.get("value"))
        elif cmd.kind == "status" and cmd.module in ("system", "raw"):
            if cmd.module == "system" and self._protocol_ready:
                self._system_status_received = True
                self.device.update_output_status(value)
                self.raw_points.set_device_status(value)
            self.device.update_gamma(value.get("gamma"))
            self.device.update_shutter(value.get("shutter"))
            if "nuc_phase" in value:
                self.nuc_dialog.update_status(value)
            recording = bool(value.get("recording"))
            active = recording or bool(value.get("capture_busy"))
            paused = recording and value.get("shutter_calibrating") and not self._active_transfer
            if active and (not self.device.capture_active or paused):
                self._last_capture_rx = time.monotonic()
            capture_pending = any(
                decode_command(pending_command).kind in ("snapshot", "record")
                for pending_command, _, _ in self._pending.values()
            )
            if active or not capture_pending:
                if not active and (self._active_transfer or self._retry_expected is not None):
                    self.writer.abort(value.get("reason") or "Device ended transfer before RAW_END")
                    self._active_transfer = 0
                    self._retry_expected = None
                    self._retry_pending = 0
                    self.device.progress.setValue(0)
                if not active:
                    self._normal_record_request = None
                    self._bpr_record_request = None
                self.device.set_capture_active(active)
                # Idle status retains the device's last recording counters.
                if recording or (self._recording and not active):
                    self._record_status(value)
                    self._recording = recording
            self._sync_control_pending()
            if not quiet:
                status = {"firmware": self._firmware_version, **value} if self._firmware_version else value
                self.append_record("RX", f"@{frame.request_id} {command} {json.dumps(status, ensure_ascii=False)}")
            return
        elif cmd.kind == "status":
            if cmd.module == "liveview":
                self.device.update_output_status(value, explicit=not quiet)
                self.raw_points.set_device_status(value)
            if "nuc_phase" in value:
                self.nuc_dialog.update_status(value)
        elif cmd.kind == "ffc_raw":
            self.device.set_capture_active(True)
            self._last_capture_rx = time.monotonic()
            self.device.capture_status.setText("Receiving FFC reference frames…")
        elif cmd.kind in ("snapshot", "record"):
            self._recording = cmd.kind == "record"
            if self._recording:
                bpr = "BPR" in command.split()[2:]
                self._bpr_record_request = frame.request_id if bpr else None
                self._normal_record_request = None if bpr else frame.request_id
            if _sent > self._record_stop_sent:
                self._record_stop_requested = False
            self.device.set_capture_active(True)
            self._last_capture_rx = time.monotonic()
        self.append_record("RX", json.dumps(value, ensure_ascii=False))
        if value.get("reconnect_required"):
            self.status_label.setText("Restart accepted. Reconnect after the USB COM port reappears.")

    def _event(self, value, request_id=None):
        if value.get("link_session") != self._link_session:
            return
        transfer = self.active_file_transfer()
        if (value.get("event") == "upload_cancelled" and isinstance(transfer, FileUploadClient)
            and value.get("upload_id") == transfer.upload_id):
            transfer.disconnected("Device cancelled the upload. Previous device file preserved.")
        if (value.get("event") == "download_cancelled" and isinstance(transfer, FileDownloadClient)
            and value.get("download_id") == transfer.download_id):
            transfer.disconnected("Device cancelled the download.")
        if value.get("event") == "firmware_dfu_failed":
            self.firmware_dialog.command_failed(
                request_id, "The device could not set the DFU reboot request or restart. No firmware was sent.",
            )
        if value.get("event") == "nuc_cancelled":
            self.nuc_dialog.expired(value.get("reason") or "Device cancelled NUC calibration.")
            self.send_command("GET system status", quiet=True)
            self.send_command("LIST system settings", quiet=True)
        if value.get("event") in ("snapshot_complete", "recording"):
            bpr_request = self.bpr_dialog.capture_request
            if bpr_request is not None and request_id != bpr_request:
                self.writer.event(value)
                self.append_record("EVENT", json.dumps(value, ensure_ascii=False))
                return
            if self._capture_error and not value.get("active"):
                value = dict(value, pc_error=self._capture_error)
            queued = self.writer.event(value, request_id)
            if not queued and not value.get("active") and value.get("saved") == value.get("target"):
                self.bpr_dialog.capture_failed(request_id, "Could not confirm the saved BPR RAW files.")
            self._last_capture_rx = time.monotonic()
            if value["event"] == "snapshot_complete":
                self._active_transfer = 0
                self._retry_expected = None
                self._retry_pending = 0
                self.device.set_capture_active(False)
                self.device.progress.setValue(100 if value.get("ok") else 0)
                if request_id == self._ffc_raw_request and self._ffc_raw_request is not None:
                    self._ffc_raw_request = None
                    if value.get("ok"):
                        message = "FFC reference RAW saved on PC."
                        if value.get("ffc_calibration_ok") is False:
                            message += " FFC calibration reported a failure."
                    else:
                        message = self._capture_error or f"FFC RAW transfer stopped after {value.get('saved', 0)} files."
                    self.device.capture_status.setText(message)
                else:
                    self.device.capture_status.setText("Snapshot saved on PC." if value.get("ok") else self._capture_error or "Snapshot failed; see console.")
            else:
                active = bool(value.get("active"))
                self._recording = active
                if not active:
                    self._active_transfer = 0
                    self._normal_record_request = None
                    self._bpr_record_request = None
                    self._retry_expected = None
                    self._retry_pending = 0
                self.device.set_capture_active(active)
                self._record_status(value)
                self.bpr_dialog.recording_event(request_id, value)
        self.append_record("EVENT", json.dumps(value, ensure_ascii=False))

    def _record_status(self, value):
        if not value.get("target") and not value.get("recording") and not value.get("capture_busy"):
            self.device.reset_capture_status()
            return
        saved, target = value.get("saved", 0), value.get("target", 0)
        active = value.get("active") or value.get("recording") or value.get("capture_busy")
        paused = active and value.get("shutter_calibrating")
        if not active or paused:
            self.device.progress.setValue(100 if target and saved == target else 0)
        reason = self._capture_error or value.get("reason")
        if paused and not reason:
            reason = "Paused for shutter calibration. Recording resumes automatically."
        self.device.capture_status.setText(f"PC confirmed: {saved} / {target} images\nSkipped while transferring: {value.get('skipped', 0)}" + (f"\n{reason}" if reason else ""))

    def _send_raw_ack(self, transfer, ok):
        return self._send_raw_status(transfer, "OK" if ok else "ERROR")

    def _send_raw_status(self, transfer, status):
        if not transfer or not self._connected or not self.port.isOpen():
            return False
        payload = f"@0 ACK {transfer} {status}".encode("ascii") + LINE_ENDING
        if self.port.bytesToWrite() + len(payload) > self.MAX_PENDING_BYTES or self.port.write(payload) != len(payload):
            self.append_record("ERROR", "Cannot acknowledge RAW transfer; disconnecting.")
            self.disconnect_port()
            return False
        return True

    def _retry_capture_crc(self, fault):
        return fault.payload_crc and self._retry_capture_frame(
            fault.kind, fault.transfer_id, fault.request_id, fault.message
        )

    def _retry_capture_frame(self, kind, transfer_id, request_id, message):
        metadata = self._active_raw_metadata
        if not (kind in (RAW_DATA, RAW_END)
                and transfer_id == self._active_transfer and self._active_transfer
                and request_id == self._active_raw_request
                and not self._record_stop_requested and not self._capture_error
                and metadata and metadata.get("stage") in RAW_STAGES and not self._active_raw_retried
                and not self._retry_pending and self._retry_expected is None):
            return False
        if metadata.get("kind") == "recording":
            bpr_request = self._bpr_record_request or self.bpr_dialog.capture_request
            capability = self._record_crc_retry if bpr_request is None else self._bpr_crc_retry
            request = self._normal_record_request if bpr_request is None else bpr_request
            if not (capability and self._recording and request_id == request):
                return False
        elif not (self._snapshot_crc_retry and request_id and metadata.get("kind") == "snapshot"):
            return False
        self._retry_expected = (self._active_raw_request, dict(metadata))
        self._retry_pending = transfer_id
        self._rejected_transfers.append(transfer_id)
        if not self.writer.retry(transfer_id):
            self._raw_failed("PC writer queue is full while preparing RAW retry")
            return True
        self._last_capture_rx = time.monotonic()
        self.device.progress.setValue(0)
        self.device.capture_status.setText("RAW packet missing or corrupt. Retrying this image once…")
        self.append_record("RETRY", message)
        return True

    def _writer_retry_ready(self, generation, transfer):
        if (generation != self.writer.generation or transfer != self._retry_pending
            or transfer != self._active_transfer):
            return
        recording_stopped = self._active_raw_metadata.get("kind") == "recording" and not self._recording
        if self._record_stop_requested or recording_stopped or self._capture_error:
            self._raw_failed("Capture stopped before RAW retry")
            return
        if self._send_raw_status(transfer, "RETRY"):
            self._active_transfer = 0
            self._active_raw_metadata = None
            self._retry_pending = 0
            self._last_capture_rx = time.monotonic()

    def _acknowledge(self, transfer, ok):
        if transfer == self._active_transfer and self._send_raw_ack(transfer, ok):
            self._active_transfer = 0
            self._active_raw_metadata = None
            if not ok:
                self._discard_transfer = transfer

    def _writer_acknowledged(self, generation, transfer, ok):
        if generation == self.writer.generation and transfer not in self._rejected_transfers:
            self._acknowledge(transfer, ok)

    def _writer_progress(self, generation, received, total, filename):
        if generation == self.writer.generation and self.device.capture_active and not self._capture_error:
            self._raw_progress(received, total, filename)

    def _writer_failed(self, generation, message):
        if generation == self.writer.generation:
            self._raw_failed(message)

    def _file_saved(self, directory, filename):
        self.result_saved.emit(directory)
        self.append_record("SAVED", filename)

    def _recording_finished(self, generation, request_id, value, directory):
        if generation == self.writer.generation and value.get("link_session") == self._link_session:
            self.bpr_dialog.recording_saved(request_id, value, directory)

    def _raw_progress(self, received, total, filename):
        self.device.progress.setValue(int(received * 100 / max(total, 1)))
        self.device.capture_status.setText(f"Receiving {filename}\n{received:,} / {total:,} bytes")

    def _raw_failed(self, message):
        if self._capture_error and self.device.capture_active:
            return
        self.append_record("ERROR", message)
        if not self.device.capture_active and not self._active_transfer:
            return
        self._capture_error = message
        self._retry_expected = None
        self._retry_pending = 0
        self._acknowledge(self._active_transfer, False)
        if self._ffc_raw_request is None:
            self.writer.abort(message)
        self.device.progress.setValue(0)
        self.device.capture_status.setText(f"RAW transfer failed. {message}")
        if self._protocol_ready and self._ffc_raw_request is None:
            self.send_command("EXEC raw STOP")

    def _check_timeouts(self):
        now = time.monotonic()
        for request, (command, sent, quiet) in list(self._pending.items()):
            cmd = decode_command(command)
            limit = cmd.timeout
            if now - sent > limit:
                self._pending.pop(request, None)
                if cmd.kind == "raw_points":
                    if request == self.raw_points.request_id:
                        self.raw_points.request_id = None
                        self.raw_points.show_points({}, "No reply")
                        if not quiet:
                            self.append_record("ERROR", f"No reply: {command}")
                    continue
                if request == self._gamma_restore_request:
                    self._gamma_restore_request = None
                if self.tdc_dialog.temperature_reply(request, {}):
                    continue
                if command == SENSOR_COMMAND_LIST and quiet:
                    continue
                transfer = self.active_file_transfer()
                if cmd.kind == "file" and transfer:
                    if transfer.retry_interrupted(command):
                        continue
                    transfer.disconnected("File transfer timed out. Reconnect before retrying.")
                    self.disconnect_port()
                    break
                self.append_record("ERROR", f"No reply: {command}. Check GET system status before retrying an action.")
                if cmd.kind == "hello":
                    self.status_label.setText("Connected in text mode; device did not answer protocol HELLO.")
                elif cmd.kind == "dfu":
                    self.firmware_dialog.command_failed(
                        request, "The device did not acknowledge the DFU reboot. No firmware was sent.",
                    )
                elif cmd.kind == "tdc_capture":
                    self.tdc_dialog.reply(request, {"ok": False, "error": "TDC capture timed out."})
                elif cmd.kind.startswith("nuc_"):
                    if cmd.kind == "nuc_cancel" and self._disconnect_after_nuc:
                        self.disconnect_port()
                        break
                    self.nuc_dialog.reply(request, cmd.text, {"ok": False, "error": "No reply. Checking device status."})
                    if self.nuc_dialog.pending != "EXEC nuc CANCEL":
                        self.send_command("GET system status", quiet=True)
                elif cmd.kind in ("snapshot", "record"):
                    if request == self.bpr_dialog.capture_request:
                        self._raw_failed("BPR capture request timed out")
                        self.disconnect_port()
                        break
                    self.device.set_capture_active(False)
                elif cmd.kind == "ffc_raw":
                    self._ffc_raw_request = None
                    self.disconnect_port()
                    self.device.capture_status.setText("FFC RAW capture timed out. Reconnect before retrying.")
                    break
                elif cmd.kind in ("gamma_read", "gamma_write", "gamma_preview"):
                    self.device.gamma_error("Gamma request timed out")
                elif cmd.kind == "test_pattern" or (cmd.kind == "cfg_set" and cmd.parameter in OUTPUT_SETTINGS):
                    self.device.output_write_result(cmd, {"error": "OUTPUT_TIMEOUT"})
                    if cmd.kind == "cfg_set" or "mipi_source" in self.device.schema:
                        key = cmd.parameter if cmd.kind == "cfg_set" else "mipi_source"
                        self.send_command(f"GET liveview {key}", quiet=True)
                    else:
                        self.send_command("GET liveview status", quiet=True)
                elif cmd.kind == "cfg_set" and cmd.key in CORRECTION_SETTINGS:
                    self.device.correction_write_result(cmd.key, "TIMEOUT")
                    self.send_command(setting_command("GET", cmd.key), quiet=True)
                elif cmd.kind in ("gamma_set", "shutter_set"):
                    self.send_command("GET system status", quiet=True)
                elif cmd.kind in ("cpld_get", "cpld_set"):
                    self.device.cpld_reply({"error": "CPLD request timed out"})
                elif cmd.text in TEMPERATURE_COMMANDS:
                    self.device.temperature_notice("Read timed out", cmd.text)
                elif cmd.is_sensor_register:
                    label = cmd.parameter.upper()
                    self.device.sensor_rows[cmd.parameter].notice(
                        f"{label} read timed out." if cmd.kind.endswith("_get") else f"{label} write timed out. Read to verify."
                    )
        self._sync_control_pending()
        capture_pending = self.device.capture_active or self.bpr_dialog.capture_request is not None
        if self._protocol_ready and capture_pending and now - self._last_capture_rx > 20:
            self._raw_failed("RAW receive timed out")
            self.disconnect_port()
            self.status_label.setText("RAW receive timed out. Reconnect the COM port.")
        elif self._protocol_ready and self._ffc_raw_request is None and self.device.capture_active and now - self._last_status_sent > 2 and not any(decode_command(command).kind == "status" and decode_command(command).module in ("system", "raw") for command, _sent, _quiet in self._pending.values()):
            self.send_command("GET system status", quiet=True)

    def _sync_control_pending(self):
        # Quiet temperature requests are the TDC readout and must leave Capture enabled.
        pending = self.active_file_transfer() is not None or any(
            request == self._gamma_restore_request or decode_command(command).blocks_controls
            for request, (command, _sent, quiet) in self._pending.items()
            if not (quiet and command in TEMPERATURE_COMMANDS)
        )
        blocked = pending or self.nuc_dialog.active or self.tdc_dialog.active or bool(self.bpr_dialog.phase)
        # DFU can recover firmware whose settings schema this Toolkit cannot load.
        self.firmware_dialog.available = (
            self._protocol_ready and self.dfu_supported and self._system_status_received
            and not blocked and not self.device.capture_active
        )
        self.device.firmware_update.setEnabled(self.firmware_dialog.available and not self.firmware_dialog.active)
        self.firmware_dialog.refresh()
        blocked = blocked or self.firmware_dialog.active
        self.raw_points.set_blocked(blocked or self.device.capture_active)
        self.device.set_control_pending(blocked)
        if self._ffc_raw_request is not None:
            self.device.stop.setEnabled(False)
        self.nuc_dialog.available = (self.nuc_supported and self.device.ready and not pending and not self.device.capture_active
                                     and not self.firmware_dialog.active and not self.tdc_dialog.active)
        self.nuc_dialog.refresh()
        self.tdc_dialog.available = (
            self.tdc_supported and self.device.ready and not pending and not self.device.capture_active
            and not self.nuc_dialog.active and not self.bpr_dialog.phase and not self.firmware_dialog.active
        )
        self.tdc_dialog.refresh()
        self.bpr_dialog.available = (
            self._protocol_ready and self.bpr_dimensions is not None and self.device.ready
            and not pending and not self.device.capture_active and not self.nuc_dialog.active
            and not self.firmware_dialog.active and not self.tdc_dialog.active
        )
        self.bpr_dialog.refresh()
        self.file_transfer.set_available(self._connected and self._protocol_ready,
                                         self.device.capture_active or blocked)

    def open_firmware_update(self):
        self._sync_control_pending()
        if self.firmware_dialog.available and not self.firmware_dialog.active:
            self.firmware_dialog.open_update(self.port_combo.currentData())

    def _request_firmware_dfu(self):
        if self.firmware_dialog.available and self.send_command(DFU_ENTER_COMMAND):
            return self._request_id
        return None

    @staticmethod
    def _firmware_runtime_gone(port_name):
        return bool(port_name and QSerialPortInfo is not None and all(
            port.portName() != port_name for port in QSerialPortInfo.availablePorts()
        ))

    def _firmware_update_changed(self):
        self._sync_control_pending()
        if not self.firmware_dialog.active:
            self.append_record("DFU", self.firmware_dialog.status.text())
            if not self._closing and not self._connected:
                self.refresh_ports()

    def open_bpr_calibration(self):
        self._sync_control_pending()
        if self.bpr_dialog.available and not self.bpr_dialog.phase:
            self.bpr_dialog.open_calibration(self.bpr_dimensions)

    def _start_bpr_capture(self, count):
        if self.send_command(f"EXEC raw RECORD original {count} BPR"):
            return self._request_id
        return None

    def _send_calibration_request(self, command, *, quiet=False):
        if command in TEMPERATURE_COMMANDS and command in self.device.unsupported_actions:
            return None
        if self.send_command(command, quiet=quiet):
            return self._request_id
        return None

    def _upload_bpr_table(self, path):
        panel = self.file_transfer
        if self._protocol_ready and "dpc" in panel.targets and not self.active_file_transfer():
            return self.uploader.start(path, "dpc", panel.maximum, panel.chunk)
        return False

    def start_file_upload(self):
        panel = self.file_transfer
        kind = panel.type_combo.currentData()
        if kind not in CFG_KINDS:
            panel.refresh_validation()
        if not panel.send_btn.isEnabled():
            return
        # start() revalidates the exact CFG bytes it sends. Refresh stale selections on failure.
        if not self.uploader.start(panel.upload_source(), kind, panel.maximum, panel.chunk):
            panel.refresh_validation()

    def start_file_download(self):
        panel = self.file_transfer
        if panel.receive_btn.isEnabled():
            kind = panel.type_combo.currentData()
            self.downloader.start(kind, panel.targets[kind], panel.maximum)

    def active_file_transfer(self):
        if self.nuc_dialog.transfer is not None:
            return self.nuc_dialog.transfer
        if self.tdc_dialog.uploader.active:
            return self.tdc_dialog.uploader
        if self.downloader.active:
            return self.downloader
        if self.uploader.active:
            return self.uploader
        return None

    def cancel_file_transfer(self):
        transfer = self.active_file_transfer()
        if transfer:
            transfer.cancel()

    def _file_transfer_changed(self, message, percent, busy, cancellable):
        self.file_transfer.transfer_state(message, percent, busy, cancellable)
        self.bpr_dialog.update_upload(message, percent, busy, cancellable)
        self._sync_control_pending()
        if not busy:
            self.append_record("FILE", message)

    def shutdown(self):
        firmware_worker = self.firmware_dialog.worker
        if self.firmware_dialog.active or (firmware_worker is not None and firmware_worker.is_alive()):
            return False
        self.request_timer.stop()
        self.port_refresh_timer.stop()
        self.disconnect_port()
        writer_stopped = self.writer.shutdown()
        workers = (self.bpr_dialog.worker, self.nuc_dialog.worker)
        return writer_stopped and all(worker is None or not worker.is_alive() for worker in workers)

    @staticmethod
    def record_prefix(direction):
        return f"[{datetime.now():%H:%M:%S}] {direction}  "

    def insert_console_text(self, text):
        cursor = self.console.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.insertText(text)
        excess = self.console.document().characterCount() - self.MAX_CONSOLE_CHARS
        if excess > 0:
            cursor.movePosition(QTextCursor.Start)
            cursor.movePosition(QTextCursor.NextCharacter, QTextCursor.KeepAnchor, excess)
            cursor.removeSelectedText()
        cursor.movePosition(QTextCursor.End)
        self.console.setTextCursor(cursor)
        self.console.ensureCursorVisible()
        block = self.console.document().lastBlock()
        if block.length() <= 1:
            block = block.previous()
        self.console_widget.show_latest(block.text() if block.isValid() else "")

    def append_record(self, direction, text):
        separator = "\n" if self._rx_line_open else ""
        self.insert_console_text(separator + self.record_prefix(direction) + text + "\n")
        self._rx_line_open = False

    def append_received(self, text):
        parts = []
        for ch in text:
            if self._skip_lf and ch == "\n":
                self._skip_lf = False
                continue
            self._skip_lf = ch == "\r"
            if not self._rx_line_open:
                parts.append(self.record_prefix("RX"))
                self._rx_line_open = True
            if ch in "\r\n":
                parts.append("\n")
                self._rx_line_open = False
            else:
                parts.append(ch)
        if parts:
            self.insert_console_text("".join(parts))

    def clear_console(self):
        self.console.clear()
        self.console_widget.show_latest("")
        self._rx_line_open = False
        # Preserve decoder/CRLF state because Clear is not a transport reset.
