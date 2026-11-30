dfu-util 0.9

These binaries are for Microsoft Windows 64-bit

They were built using MinGW-64 from MSYS2 with gcc 5.3.0,
for build instructions please see:
http://dfu-util.sourceforge.net/build.html

Source code:
https://sourceforge.net/p/dfu-util/dfu-util/ci/v0.9/tree/

dfu-util.exe requires libusb-1.0.dll. The shipped libusb-1.0.dll
is built from libusb 1.0.20 and can be replaced with another
version if desired.

dfu-util-static.exe has the libusb 1.0.20 code embedded and runs
without any libusb-1.0.dll.

Notes:
1. To work around a bug in gcc/mingw, a small patch was applied, see
   https://sourceforge.net/p/dfu-util/tickets/13/
2. The dfu-util-static.exe includes libusb that has been patched
   to work around a silicon bug in STM32F42X devices:
   https://github.com/axoloti/axoloti/blob/master/platform_osx/src/libusb.stdfu.patch

2016-02-11 Tormod Volden

NT98533 Python GUI
-----------------
Install: python -m pip install pyserial
Start:   python dfu_gui.py

The GUI loads dfu.cfg beside dfu_gui.py. Save the selected images and FW
version before updating. dfu.bat runs inside the GUI (no separate console);
its output is shown in Log. Use "Stop update" to abort it. When Log shows
"[SUCCESS] Selected firmware updated successfully, device rebooted!", a
dialog reports that DFU succeeded and the device is rebooting. A non-zero
exit code shows a failure dialog.

The command COM Port sends dfu-update and waits for an OK response.
Device COM Port is a separate UART console: select its port and baud rate,
then click Open. Received text is shown continuously; the input box sends
text using the selected line ending (Enter also sends).
The command port and the opened Device COM Port must be different.

Automatic update is enabled by default. Open Device COM Port first, then
send dfu-update using the command port. Only a new
"nvt_udc: cx_stall!" message on Device COM Port after sending triggers
dfu.bat. An OK response alone does not start flashing. The trigger can be
split across serial reads and only starts the batch once per request.
The wait timeout defaults to 30 seconds. A timeout, disconnect, or command
port error cancels automatic update; the reason is recorded in Log.
Uncheck automatic update to use the original command-only workflow.

Device COM Port stays open while dfu.bat runs. For uenv updates, follow
the batch instructions: exit DFU with Ctrl+C in the device console, then
enter reset. The GUI does not automatically send reset.
The console displays serial text; it is not an ANSI terminal emulator.
