"""NT98533 DFU update GUI.

Edits dfu.cfg, puts the device into update mode over a COM port,
and launches dfu.bat. Requires pyserial (pip install pyserial).
"""

import os
import codecs
import math
import queue
import re
import subprocess
import threading
import time
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk

try:
    import serial
    import serial.tools.list_ports
except ImportError:
    serial = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "dfu.cfg")
BAT_PATH = os.path.join(BASE_DIR, "dfu.bat")
IMAGE_DIR = os.path.join(BASE_DIR, "dfu_image")

# (config key, image file, DFU alt setting) - must match dfu.bat
ITEMS = [
    ("bootloader", "LD98533A.bin", 0),
    ("dts", "nvt-evb.bin", 1),
    ("u-boot", "u-boot.lzma.bin", 2),
    ("kernel", "uImage.bin", 3),
    ("rootfs", "rootfs.squash.bin.raw", 4),
    ("appfs", "appfs.jffs2.nor.bin.raw", 5),
    ("uenv", "uenv.bin", 7),
]
ITEM_KEYS = [key for key, _, _ in ITEMS]

SERIAL_COMMAND = "dfu-update"
DEVICE_READY = "nvt_udc: cx_stall!"
BAT_SUCCESS = "[SUCCESS] Selected firmware updated successfully, device rebooted!"
OK_PATTERN = re.compile(r"\bok\b", re.IGNORECASE)
FW_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")
BAUD_RATES = ["9600", "19200", "38400", "57600", "115200", "230400", "460800", "921600"]
LINE_ENDINGS = {"LF (\\n)": "\n", "CR (\\r)": "\r", "CRLF (\\r\\n)": "\r\n"}


def read_config(path):
    values = {}
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            parts = stripped.split()
            if len(parts) >= 2:
                values[parts[0]] = parts[1].strip('"')
    return values


def write_config(path, fw_version, flags):
    """Update values in place so comments and ordering are preserved."""
    new_values = {"FW": '"%s"' % fw_version}
    new_values.update({key: "1" if flags[key] else "0" for key in ITEM_KEYS})

    lines = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()

    written = set()
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key = stripped.split()[0]
        if key in new_values and key not in written:
            lines[i] = "%-12s%s" % (key, new_values[key])
            written.add(key)

    for key, value in new_values.items():
        if key not in written:
            lines.append("%-12s%s" % (key, value))

    # dfu.bat reads this file with "for /f"; keep it ASCII with CRLF.
    with open(path, "w", encoding="ascii", newline="\r\n") as f:
        f.write("\n".join(lines) + "\n")


class DfuGui(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("NT98533 DFU Update Tool")
        self.resizable(True, True)
        self.minsize(640, 560)

        self.msg_queue = queue.Queue()
        self.serial_busy = False
        self.device_thread = None
        self.device_stop = threading.Event()
        self.device_tx = queue.Queue()
        self.device_connected = False
        self.device_tail = ""
        self.auto_deadline = None
        self.auto_since = 0
        self.update_process = None
        self.bat_tail = ""
        self.bat_success = False
        self.dirty = False

        self.fw_var = tk.StringVar()
        self.item_vars = {key: tk.BooleanVar() for key in ITEM_KEYS}
        self.file_labels = {}
        self.port_var = tk.StringVar()
        self.baud_var = tk.StringVar(value="115200")
        self.eol_var = tk.StringVar(value="LF (\\n)")
        self.timeout_var = tk.StringVar(value="5")
        self.serial_status_var = tk.StringVar(value="未傳送")
        self.config_status_var = tk.StringVar()
        self.device_port_var = tk.StringVar()
        self.device_baud_var = tk.StringVar(value="115200")
        self.device_eol_var = tk.StringVar(value="CR (\\r)")
        self.device_input_var = tk.StringVar()
        self.device_status_var = tk.StringVar(value="未開啟")
        self.auto_var = tk.BooleanVar(value=True)
        self.auto_timeout_var = tk.StringVar(value="30")

        self._build_ui()
        self.load_config()
        self.refresh_ports()

        self.fw_var.trace_add("write", self._mark_dirty)
        for var in self.item_vars.values():
            var.trace_add("write", self._mark_dirty)

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self._process_queue)

    # ---------- UI ----------
    def _build_ui(self):
        pad = {"padx": 8, "pady": 4}

        cfg_frame = ttk.LabelFrame(self, text="更新項目 (dfu.cfg)")
        cfg_frame.pack(fill="x", **pad)

        fw_row = ttk.Frame(cfg_frame)
        fw_row.grid(row=0, column=0, columnspan=3, sticky="w", padx=6, pady=4)
        ttk.Label(fw_row, text="FW 版本:").pack(side="left")
        ttk.Entry(fw_row, textvariable=self.fw_var, width=16).pack(side="left", padx=4)

        for row, (key, filename, alt) in enumerate(ITEMS, start=1):
            ttk.Checkbutton(cfg_frame, text=key, variable=self.item_vars[key]).grid(
                row=row, column=0, sticky="w", padx=6)
            label = tk.Label(cfg_frame, anchor="w")
            label.grid(row=row, column=1, sticky="w", padx=6)
            self.file_labels[key] = (label, filename, alt)

        ttk.Label(cfg_frame, foreground="gray",
                  text="註: 勾選 uenv 時不會送出 update_done，更新後需在 U-Boot 輸入 reset。").grid(
            row=len(ITEMS) + 1, column=0, columnspan=3, sticky="w", padx=6, pady=(4, 0))

        btn_row = ttk.Frame(cfg_frame)
        btn_row.grid(row=len(ITEMS) + 2, column=0, columnspan=3, sticky="we", padx=6, pady=6)
        ttk.Button(btn_row, text="全選", command=lambda: self._set_all(True)).pack(side="left")
        ttk.Button(btn_row, text="全不選", command=lambda: self._set_all(False)).pack(side="left", padx=4)
        ttk.Button(btn_row, text="重新讀取", command=self.reload_config).pack(side="left", padx=4)
        ttk.Button(btn_row, text="存檔", command=self.save_config).pack(side="left", padx=4)
        ttk.Label(btn_row, textvariable=self.config_status_var).pack(side="left", padx=8)

        com_frame = ttk.LabelFrame(self, text="COM Port (進入更新模式)")
        com_frame.pack(fill="x", **pad)

        ttk.Label(com_frame, text="Port:").grid(row=0, column=0, sticky="w", padx=6, pady=4)
        self.port_combo = ttk.Combobox(com_frame, textvariable=self.port_var, width=12, state="readonly")
        self.port_combo.grid(row=0, column=1, sticky="w")
        ttk.Button(com_frame, text="重新整理", command=self.refresh_ports).grid(row=0, column=2, padx=4)

        ttk.Label(com_frame, text="Baud:").grid(row=0, column=3, sticky="w", padx=(12, 2))
        ttk.Combobox(com_frame, textvariable=self.baud_var, values=BAUD_RATES, width=9).grid(row=0, column=4)

        ttk.Label(com_frame, text="換行:").grid(row=1, column=0, sticky="w", padx=6, pady=4)
        ttk.Combobox(com_frame, textvariable=self.eol_var, values=list(LINE_ENDINGS),
                     width=12, state="readonly").grid(row=1, column=1, sticky="w")
        ttk.Label(com_frame, text="逾時(秒):").grid(row=1, column=3, sticky="w", padx=(12, 2))
        ttk.Entry(com_frame, textvariable=self.timeout_var, width=6).grid(row=1, column=4, sticky="w")

        self.send_button = ttk.Button(com_frame, text="start dfu update", command=self.send_dfu_command)
        self.send_button.grid(row=2, column=0, columnspan=2, sticky="w", padx=6, pady=6)
        self.serial_status_label = tk.Label(com_frame, textvariable=self.serial_status_var, anchor="w")
        self.serial_status_label.grid(row=2, column=2, columnspan=3, sticky="w", padx=6)

        device_frame = ttk.LabelFrame(self, text="Device COM Port (持續監看 / 輸入)")
        device_frame.pack(fill="x", **pad)
        self.device_combo = ttk.Combobox(device_frame, textvariable=self.device_port_var,
                                         width=12, state="readonly")
        self.device_combo.grid(row=0, column=0, padx=6, pady=4)
        self.device_baud_combo = ttk.Combobox(device_frame, textvariable=self.device_baud_var,
                                             values=BAUD_RATES, width=9)
        self.device_baud_combo.grid(row=0, column=1)
        self.device_button = ttk.Button(device_frame, text="開啟", command=self.toggle_device)
        self.device_button.grid(row=0, column=2, padx=6)
        ttk.Label(device_frame, textvariable=self.device_status_var).grid(row=0, column=3, sticky="w")
        ttk.Combobox(device_frame, textvariable=self.device_eol_var, values=list(LINE_ENDINGS),
                     width=12, state="readonly").grid(row=1, column=0, padx=6)
        self.device_entry = ttk.Entry(device_frame, textvariable=self.device_input_var)
        self.device_entry.grid(row=1, column=1, columnspan=2, sticky="we")
        self.device_entry.bind("<Return>", lambda event: self.send_device_text())
        ttk.Button(device_frame, text="傳送", command=self.send_device_text).grid(row=1, column=3, padx=6)
        ttk.Checkbutton(device_frame, text="傳送 dfu-update 後，收到指定字串自動執行 dfu.bat",
                        variable=self.auto_var).grid(row=2, column=0, columnspan=4, sticky="w", padx=6)
        ttk.Label(device_frame, text="等待 nvt_udc: cx_stall! 逾時(秒):").grid(
            row=3, column=0, columnspan=3, sticky="w", padx=6, pady=4)
        ttk.Entry(device_frame, textvariable=self.auto_timeout_var, width=7).grid(row=3, column=3)
        self.device_text = scrolledtext.ScrolledText(device_frame, height=8, state="disabled",
                                                    font=("Consolas", 9))
        self.device_text.grid(row=4, column=0, columnspan=4, sticky="nsew", padx=4, pady=4)
        device_frame.columnconfigure(1, weight=1)

        run_frame = ttk.LabelFrame(self, text="DFU 更新")
        run_frame.pack(fill="x", **pad)
        ttk.Button(run_frame, text="手動執行 dfu.bat", command=self.start_update).pack(
            side="left", padx=6, pady=6)
        self.stop_button = ttk.Button(run_frame, text="停止更新", command=self.stop_update, state="disabled")
        self.stop_button.pack(side="left", padx=6, pady=6)

        log_frame = ttk.LabelFrame(self, text="Log")
        log_frame.pack(fill="both", expand=True, **pad)
        self.log_text = scrolledtext.ScrolledText(log_frame, height=10, state="disabled", font=("Consolas", 9))
        self.log_text.pack(fill="both", expand=True, padx=4, pady=4)

    def log(self, text):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text.rstrip("\n") + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def append_log(self, text):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _mark_dirty(self, *_):
        self.dirty = True
        self.config_status_var.set("* 尚未存檔")

    def _set_all(self, value):
        for var in self.item_vars.values():
            var.set(value)

    def _update_file_labels(self):
        for key, (label, filename, alt) in self.file_labels.items():
            exists = os.path.isfile(os.path.join(IMAGE_DIR, filename))
            label.configure(
                text="%s  (alt %d)%s" % (filename, alt, "" if exists else "  [檔案不存在]"),
                fg="black" if exists else "red")

    # ---------- Config ----------
    def load_config(self):
        self._update_file_labels()
        if not os.path.isfile(CONFIG_PATH):
            self.log("[ERROR] 找不到設定檔: %s" % CONFIG_PATH)
            return
        try:
            values = read_config(CONFIG_PATH)
        except (OSError, UnicodeDecodeError) as e:
            messagebox.showerror("讀取失敗", "無法讀取 dfu.cfg:\n%s" % e)
            return

        self.fw_var.set(values.get("FW", ""))
        for key in ITEM_KEYS:
            self.item_vars[key].set(values.get(key, "0") == "1")

        enabled = [key for key in ITEM_KEYS if self.item_vars[key].get()]
        self.log("讀取 dfu.cfg: FW=%s, 啟用更新: %s" % (
            self.fw_var.get() or "(未設定)", ", ".join(enabled) if enabled else "(無)"))
        self.dirty = False
        self.config_status_var.set("已讀取")

    def reload_config(self):
        if self.dirty and not messagebox.askyesno("重新讀取", "目前修改尚未存檔，確定要放棄並重新讀取?"):
            return
        self.load_config()

    def save_config(self):
        fw = self.fw_var.get().strip()
        if not FW_PATTERN.match(fw):
            messagebox.showerror("FW 版本錯誤", "FW 版本不可空白，只能包含英數字、'.'、'_'、'-'。")
            return False

        missing = [filename for key, (_, filename, _) in self.file_labels.items()
                   if self.item_vars[key].get() and not os.path.isfile(os.path.join(IMAGE_DIR, filename))]
        if missing and not messagebox.askyesno(
                "檔案不存在", "以下已勾選的檔案不存在，dfu.bat 執行時會報錯:\n%s\n\n仍要存檔?" % "\n".join(missing)):
            return False

        try:
            write_config(CONFIG_PATH, fw, {key: var.get() for key, var in self.item_vars.items()})
        except OSError as e:
            messagebox.showerror("存檔失敗", "無法寫入 dfu.cfg:\n%s" % e)
            return False

        self.fw_var.set(fw)
        enabled = [key for key in ITEM_KEYS if self.item_vars[key].get()]
        self.log("已存檔 dfu.cfg: FW=%s, 啟用更新: %s" % (fw, ", ".join(enabled) if enabled else "(無)"))
        self.dirty = False
        self.config_status_var.set("已存檔")
        return True

    # ---------- Serial ----------
    def refresh_ports(self):
        if serial is None:
            self.port_combo["values"] = []
            self.device_combo["values"] = []
            self.log("[ERROR] 未安裝 pyserial，請執行: pip install pyserial")
            return
        ports = sorted(serial.tools.list_ports.comports(), key=lambda p: p.device)
        self.port_combo["values"] = [p.device for p in ports]
        if self.port_var.get() not in self.port_combo["values"]:
            self.port_var.set(ports[0].device if ports else "")
        self.device_combo["values"] = [p.device for p in ports]
        if not self.device_connected and self.device_port_var.get() not in self.device_combo["values"]:
            other_ports = [p.device for p in ports if p.device != self.port_var.get()]
            self.device_port_var.set(other_ports[0] if other_ports else "")
        self.log("COM ports: " + (", ".join("%s (%s)" % (p.device, p.description) for p in ports) or "(無)"))

    def send_dfu_command(self):
        if serial is None:
            messagebox.showerror("缺少套件", "未安裝 pyserial，請執行:\npip install pyserial")
            return
        if self.serial_busy or self.auto_deadline is not None:
            messagebox.showwarning("等待中", "上一個 dfu-update 流程尚未完成。")
            return
        port = self.port_var.get()
        if not port:
            messagebox.showwarning("COM Port", "請先選擇 COM port。")
            return
        try:
            baud = int(self.baud_var.get())
            timeout = float(self.timeout_var.get())
            if baud <= 0 or not math.isfinite(timeout) or timeout <= 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("參數錯誤", "Baud 與逾時必須是正數。")
            return

        if self.device_thread and self.device_thread.is_alive() and port == self.device_port_var.get():
            messagebox.showerror("COM Port", "指令 COM Port 不可與已開啟的 Device COM Port 相同。")
            return
        if self.auto_var.get():
            if not self.device_connected:
                messagebox.showwarning("Device COM Port", "請先開啟 Device COM Port，或取消自動更新選項。")
                return
            try:
                wait = float(self.auto_timeout_var.get())
                if not math.isfinite(wait) or wait <= 0:
                    raise ValueError
            except ValueError:
                messagebox.showerror("參數錯誤", "自動更新逾時必須是有限正數。")
                return
            if not self.prepare_update():
                return
            self.device_tail = ""
            self.auto_since = time.monotonic()
            self.auto_deadline = self.auto_since + wait
            self.log("[WAIT] 等待 Device COM Port: " + DEVICE_READY)
        self.serial_busy = True
        self.send_button.configure(state="disabled")
        self._set_serial_status("傳送中...", "blue")
        eol = LINE_ENDINGS[self.eol_var.get()]
        threading.Thread(target=self._serial_worker, args=(port, baud, eol, timeout), daemon=True).start()

    def _serial_worker(self, port, baud, eol, timeout):
        received = ""
        try:
            with serial.Serial(port, baud, timeout=0.1, write_timeout=2) as ser:
                ser.reset_input_buffer()
                self.msg_queue.put(("log", "[%s] TX: %s" % (port, SERIAL_COMMAND)))
                ser.write((SERIAL_COMMAND + eol).encode("ascii"))
                ser.flush()

                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    chunk = ser.read(ser.in_waiting or 1)
                    if not chunk:
                        continue
                    text = chunk.decode("utf-8", errors="replace")
                    received += text
                    self.msg_queue.put(("log", "[%s] RX: %s" % (port, text.rstrip("\r\n"))))
                    if OK_PATTERN.search(received.replace(SERIAL_COMMAND, "")):
                        self.msg_queue.put(("serial_done", True, "OK - 裝置已進入更新狀態"))
                        return
            self.msg_queue.put(("serial_done", False, "逾時，未收到 ok"))
        except (serial.SerialException, OSError, ValueError) as e:
            self.msg_queue.put(("command_error", str(e)))
            self.msg_queue.put(("serial_done", False, "COM port 錯誤: %s" % e))

    def toggle_device(self):
        if self.device_thread and self.device_thread.is_alive():
            self.device_stop.set()
            self.device_button.configure(state="disabled")
            self.cancel_auto("Device COM Port 關閉中")
            return
        if serial is None:
            messagebox.showerror("缺少套件", "請執行 python -m pip install pyserial")
            return
        port = self.device_port_var.get()
        if not port:
            messagebox.showwarning("Device COM Port", "請選擇 Device COM Port。")
            return
        if self.serial_busy and port == self.port_var.get():
            messagebox.showerror("COM Port", "該 COM Port 正在傳送 dfu-update。")
            return
        try:
            baud = int(self.device_baud_var.get())
            if baud <= 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("參數錯誤", "Device baud 必須是正整數。")
            return
        self.device_stop = threading.Event()
        self.device_tx = queue.Queue()
        self.device_combo.configure(state="disabled")
        self.device_baud_combo.configure(state="disabled")
        self.device_button.configure(text="關閉")
        self.device_status_var.set("開啟中...")
        self.device_thread = threading.Thread(target=self._device_worker, args=(port, baud), daemon=True)
        self.device_thread.start()

    def _device_worker(self, port, baud):
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            with serial.Serial(port, baud, timeout=0.1, write_timeout=2) as ser:
                self.msg_queue.put(("device_open", port))
                while not self.device_stop.is_set():
                    try:
                        data = self.device_tx.get_nowait()
                    except queue.Empty:
                        data = None
                    if data is not None:
                        if ser.write(data) != len(data):
                            raise serial.SerialException("Device COM Port 未完整送出資料")
                        self.msg_queue.put(("log", "[Device TX] " + data.decode("utf-8").rstrip()))
                    chunk = ser.read(ser.in_waiting or 1)
                    if chunk:
                        self.msg_queue.put(("device_rx", time.monotonic(), decoder.decode(chunk)))
        except (serial.SerialException, OSError, ValueError) as e:
            self.msg_queue.put(("device_error", str(e)))
        finally:
            self.msg_queue.put(("device_closed",))

    def send_device_text(self):
        if not self.device_connected or self.device_stop.is_set():
            messagebox.showwarning("Device COM Port", "請先開啟 Device COM Port。")
            return
        if self.auto_deadline is not None:
            messagebox.showwarning("自動更新", "等待觸發字串中，請勿送出其他命令。")
            return
        data = self.device_input_var.get() + LINE_ENDINGS[self.device_eol_var.get()]
        self.device_tx.put(data.encode("utf-8"))
        self.device_input_var.set("")

    def cancel_auto(self, reason):
        if self.auto_deadline is not None:
            self.auto_deadline = None
            self.device_tail = ""
            self.log("[AUTO CANCEL] " + reason)

    def handle_device_rx(self, received_at, text):
        self.device_text.configure(state="normal")
        self.device_text.insert("end", text)
        self.device_text.see("end")
        self.device_text.configure(state="disabled")
        if self.auto_deadline is None or received_at < self.auto_since:
            return
        if received_at > self.auto_deadline:
            self.cancel_auto("等待 " + DEVICE_READY + " 逾時")
            return
        self.device_tail += text
        if DEVICE_READY in self.device_tail:
            self.auto_deadline = None
            self.device_tail = ""
            self.log("[AUTO] 收到 " + DEVICE_READY + "，啟動 dfu.bat")
            self.launch_update()
        else:
            self.device_tail = self.device_tail[-(len(DEVICE_READY) - 1):]

    def _set_serial_status(self, text, color):
        self.serial_status_var.set(text)
        self.serial_status_label.configure(fg=color)

    def _process_queue(self):
        try:
            while True:
                msg = self.msg_queue.get_nowait()
                if msg[0] == "log":
                    self.log(msg[1])
                elif msg[0] == "device_open":
                    self.device_connected = True
                    self.device_status_var.set("已開啟 " + msg[1])
                    self.log("[Device] 已開啟 " + msg[1])
                elif msg[0] == "device_rx":
                    self.handle_device_rx(msg[1], msg[2])
                elif msg[0] == "device_error":
                    self.log("[ERROR] Device COM Port: " + msg[1])
                    self.device_status_var.set("錯誤: " + msg[1])
                    self.cancel_auto("Device COM Port 發生錯誤")
                elif msg[0] == "device_closed":
                    self.device_connected = False
                    self.device_combo.configure(state="readonly")
                    self.device_baud_combo.configure(state="normal")
                    self.device_button.configure(text="開啟", state="normal")
                    self.device_status_var.set("已關閉")
                    self.cancel_auto("Device COM Port 已關閉")
                    self.log("[Device] 已關閉")
                elif msg[0] == "command_error":
                    self.cancel_auto("dfu-update 傳送失敗: " + msg[1])
                elif msg[0] == "bat_out":
                    self.handle_bat_output(msg[1])
                elif msg[0] == "bat_exit":
                    self.handle_bat_exit(msg[1])
                elif msg[0] == "serial_done":
                    ok, text = msg[1], msg[2]
                    self._set_serial_status(text, "green" if ok else "red")
                    self.log(("[OK] " if ok else "[FAIL] ") + text)
                    self.serial_busy = False
                    self.send_button.configure(state="normal")
        except queue.Empty:
            pass
        if self.auto_deadline is not None and time.monotonic() > self.auto_deadline:
            self.cancel_auto("等待 " + DEVICE_READY + " 逾時")
        self.after(100, self._process_queue)

    # ---------- DFU ----------
    def start_update(self):
        if self.auto_deadline is not None:
            messagebox.showwarning("自動更新", "正在等待 Device COM Port 的觸發字串。")
            return
        if self.prepare_update():
            self.launch_update()

    def prepare_update(self):
        if self.update_process is not None and self.update_process.poll() is None:
            messagebox.showwarning("更新中", "dfu.bat 仍在執行中。")
            return False
        if not os.path.isfile(BAT_PATH):
            messagebox.showerror("找不到檔案", "找不到 dfu.bat:\n%s" % BAT_PATH)
            return False
        if self.dirty:
            answer = messagebox.askyesnocancel("尚未存檔", "設定已修改但尚未存檔。\n是否先存檔再開始更新?")
            if answer is None:
                return False
            if answer and not self.save_config():
                return False

        try:
            values = read_config(CONFIG_PATH)
        except (OSError, UnicodeError) as e:
            messagebox.showerror("讀取失敗", "無法讀取 dfu.cfg:\n%s" % e)
            return False
        enabled = [key for key, value in values.items() if key in ITEM_KEYS and value == "1"]
        if not enabled and not messagebox.askyesno(
                "沒有更新項目", "dfu.cfg 中沒有任何啟用的更新項目，只會送出 update_done。\n仍要繼續?"):
            return False
        return True

    def launch_update(self):
        if self.update_process is not None and self.update_process.poll() is None:
            self.log("[ERROR] dfu.bat 已在執行，略過重複啟動。")
            return
        self.bat_tail = ""
        self.bat_success = False
        try:
            self.update_process = subprocess.Popen(
                ["cmd.exe", "/c", BAT_PATH], cwd=BASE_DIR,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError as e:
            messagebox.showerror("啟動失敗", "無法執行 dfu.bat:\n%s" % e)
            return
        self.stop_button.configure(state="normal")
        self.log("已啟動 dfu.bat，執行輸出顯示於 Log。")
        threading.Thread(target=self._bat_reader, args=(self.update_process,), daemon=True).start()

    def _bat_reader(self, process):
        # cmd.exe writes to a pipe in the OEM code page.
        decoder = codecs.getincrementaldecoder("oem" if os.name == "nt" else "utf-8")(errors="replace")
        while True:
            chunk = process.stdout.read1(4096)
            if not chunk:
                break
            self.msg_queue.put(("bat_out", decoder.decode(chunk)))
        tail = decoder.decode(b"", final=True)
        if tail:
            self.msg_queue.put(("bat_out", tail))
        process.stdout.close()
        self.msg_queue.put(("bat_exit", process.wait()))

    def handle_bat_output(self, text):
        self.append_log(text)
        if self.bat_success:
            return
        self.bat_tail += text
        if BAT_SUCCESS in self.bat_tail:
            self.bat_success = True
            self.bat_tail = ""
            self._set_serial_status("", "black")
            messagebox.showinfo("DFU 更新成功", "DFU 更新成功！\n\nDevice 已重新開機，請等待開機完成。")
        else:
            self.bat_tail = self.bat_tail[-(len(BAT_SUCCESS) - 1):]

    def handle_bat_exit(self, code):
        self.stop_button.configure(state="disabled")
        self.log("[dfu.bat] 結束，exit code = %s" % code)
        if code != 0 and not self.bat_success:
            messagebox.showerror("DFU 更新失敗", "dfu.bat 執行失敗或被中斷 (exit code %s)。\n請查看 Log。" % code)

    def stop_update(self):
        process = self.update_process
        if process is None or process.poll() is not None:
            return
        if not messagebox.askyesno("停止更新", "確定要停止 dfu.bat?\n燒錄中途停止可能導致該分區資料不完整。"):
            return
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=subprocess.CREATE_NO_WINDOW)
        self.log("[dfu.bat] 已由使用者停止。")

    def on_close(self):
        if self.update_process is not None and self.update_process.poll() is None:
            messagebox.showwarning("更新中", "dfu.bat 仍在執行，請等待完成或先按「停止更新」。")
            return
        if self.dirty and not messagebox.askyesno("離開", "設定已修改但尚未存檔，確定要離開?"):
            return
        self.device_stop.set()
        if self.device_thread is not None:
            self.device_thread.join(timeout=3)
        self.destroy()


if __name__ == "__main__":
    DfuGui().mainloop()
