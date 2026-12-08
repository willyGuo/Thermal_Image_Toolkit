"""Read the NT98533 NOR DFU bundle and drive its existing dfu-util."""
from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Timer

DFU_IMAGE_TIMEOUT = 600
DFU_COMPLETION_TIMEOUT = 90
DFU_USB_ID = "07b4:0109"
DFU_ENTER_COMMAND = "EXEC firmware ENTER DFU"
DFU_DOWNLOAD_PROGRESS = re.compile(rb"Download\s+\[[^\]\r\n]*\]\s*\d+%\s+(\d+)\s+bytes")
DFU_PARTITIONS = (
    ("bootloader", 0, "loader", "LD98533A.bin"),
    ("dts", 1, "fdt", "nvt-evb.bin"),
    ("u-boot", 2, "uboot", "u-boot.lzma.bin"),
    ("kernel", 3, "linux", "uImage.bin"),
    ("rootfs", 4, "rootfs", "rootfs.squash.bin.raw"),
    ("appfs", 5, "app", "appfs.jffs2.nor.bin.raw"),
)


@dataclass(frozen=True)
class FirmwareImage:
    key: str
    alt: int
    alt_name: str
    path: Path
    size: int


@dataclass(frozen=True)
class DfuBundle:
    folder: Path
    utility: Path
    version: str
    images: tuple[FirmwareImage, ...]


def read_bundle(folder, *, app_only=False):
    """Read the package selection, or select only rootfs for an App update."""
    folder = Path(folder).expanduser().resolve()
    if (folder / "dfu_image").is_dir():
        folder = folder / "dfu_image"
    if folder.name.lower() != "dfu_image" or not folder.is_dir():
        raise ValueError("Select the dfu_image folder from the NT98533 DFU bundle.")

    package = folder.parent
    utility = package / "dfu-util-static.exe"
    if not utility.is_file():
        raise ValueError("The DFU bundle is missing dfu-util-static.exe.")
    settings = {}
    keys = {"FW", "uenv"} | {key for key, _, _, _ in DFU_PARTITIONS}
    for line in (package / "dfu.cfg").read_text(encoding="utf-8-sig").splitlines():
        parts = line.split("#", 1)[0].split()
        if not parts:
            continue
        if len(parts) != 2 or parts[0] not in keys or parts[0] in settings:
            raise ValueError(f"Invalid entry in dfu.cfg: {line}")
        settings[parts[0]] = parts[1].strip('"')
    version = settings.get("FW", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", version):
        raise ValueError("dfu.cfg needs a valid FW version (up to 64 characters).")
    for key in keys - {"FW"}:
        if settings.get(key, "0") not in ("0", "1"):
            raise ValueError(f"Use 0 or 1 for {key} in dfu.cfg.")
    if not app_only and settings.get("uenv") == "1":
        raise ValueError("The bundle selects uenv. Use the existing DFU procedure for uenv updates.")

    images = []
    for key, alt, alt_name, filename in DFU_PARTITIONS:
        selected = key == "rootfs" if app_only else settings.get(key) == "1"
        if selected:
            path = folder / filename
            if not path.is_file() or path.stat().st_size == 0:
                raise ValueError(f"{key} is selected but {filename} is missing or empty.")
            images.append(FirmwareImage(key, alt, alt_name, path, path.stat().st_size))
    if not images:
        raise ValueError("No firmware partitions are enabled in dfu.cfg.")
    return DfuBundle(folder, utility, version, tuple(images))


def parse_dfu_devices(output):
    devices = {}
    for line in output.splitlines():
        if not re.match(r"\s*Found DFU:\s*\[07b4:0109\]", line, re.IGNORECASE):
            continue
        path = re.search(r'\bpath="([0-9.-]+)"', line)
        alt = re.search(r'\balt=(\d+)', line)
        name = re.search(r'\bname="([^"]+)"', line)
        if not path or not alt or not name:
            raise ValueError("The DFU device did not report a usable USB path and partition list.")
        partitions = devices.setdefault(path[1], {})
        number = int(alt[1])
        if number in partitions and partitions[number] != name[1]:
            raise ValueError("The DFU device reported conflicting partition information.")
        partitions[number] = name[1]
    return devices


def _run_dfu(bundle, args, *, cwd=None, timeout=None, download_progress=None):
    argv = [str(bundle.utility), "-d", DFU_USB_ID, *args]
    options = dict(cwd=str(cwd or bundle.utility.parent), stdout=subprocess.PIPE,
                   stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if download_progress is None:
        result = subprocess.run(argv, timeout=timeout, **options)
        return result.returncode, result.stdout.decode("utf-8", errors="replace")

    # dfu-util prints carriage-return progress without newlines and flushes stdout.
    # read1 returns available bytes so the UI can advance while the process runs.
    output = bytearray()
    pending = b""
    last_written = -1
    with subprocess.Popen(argv, **options) as process:
        expired = Event()

        def kill_on_timeout():
            if process.poll() is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    return
                expired.set()

        watchdog = None
        if timeout is not None:
            watchdog = Timer(timeout, kill_on_timeout)
            watchdog.daemon = True
            watchdog.start()
        try:
            while chunk := process.stdout.read1(4096):
                output.extend(chunk)
                pending += chunk
                consumed = 0
                for match in DFU_DOWNLOAD_PROGRESS.finditer(pending):
                    written = int(match[1])
                    if written > last_written:
                        download_progress(written)
                        last_written = written
                    consumed = match.end()
                pending = pending[consumed:][-512:]
            code = process.wait()
        finally:
            if watchdog is not None:
                watchdog.cancel()
                watchdog.join()
    if expired.is_set():
        raise subprocess.TimeoutExpired(argv, timeout, output=bytes(output))
    return code, output.decode("utf-8", errors="replace")


def scan_dfu(bundle):
    try:
        code, output = _run_dfu(bundle, ["-l"], timeout=8)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("USB DFU detection timed out.") from exc
    if code:
        raise RuntimeError(f"USB DFU detection failed ({code}). {output.strip()[-700:]}")
    return parse_dfu_devices(output)


def flash_bundle(bundle, devices, progress):
    if len(devices) != 1:
        raise ValueError("Connect exactly one NT98533 device in DFU mode.")
    path, partitions = next(iter(devices.items()))
    for image in bundle.images:
        if partitions.get(image.alt) != image.alt_name:
            raise ValueError(f"The DFU device partition map does not match {image.key}.")
        if not image.path.is_file() or image.path.stat().st_size != image.size:
            raise ValueError(f"The selected image changed: {image.path.name}.")
    if "update_done" not in partitions.values():
        raise ValueError("The DFU device does not support automatic update completion.")

    prefix = ["-p", path]
    # Weight progress by image bytes and stay below 100% until update_done succeeds.
    total = sum(image.size for image in bundle.images)
    completed = 0
    with TemporaryDirectory(prefix="thermal_dfu_") as work:
        marker = Path(work) / "update_done.bin"
        marker.write_bytes(f"UPDATE_DONE:{bundle.version}".encode("ascii"))
        for image in bundle.images:
            message = f"Writing {image.key}: {image.path.name}"
            progress(completed, total, message)

            def download_progress(written):
                written = min(written, image.size)
                progress(min(completed + written, total - 1), total,
                         f"{message} ({written * 100 // image.size}%)")

            # The shipped Windows utility receives ASCII image arguments even in a Unicode folder.
            relative_image = image.path.relative_to(bundle.utility.parent)
            try:
                code, output = _run_dfu(
                    bundle, [*prefix, "-a", str(image.alt), "-D", str(relative_image)],
                    timeout=DFU_IMAGE_TIMEOUT, download_progress=download_progress,
                )
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(f"DFU timed out writing {image.key} after {exc.timeout:g} seconds.") from exc
            if code:
                raise RuntimeError(f"DFU failed at {image.key} ({code}). {output.strip()[-1000:]}")
            completed += image.size
            progress(min(completed, total - 1), total, f"{message} (100%)")
        progress(total - 1, total, "Saving the firmware version and restarting the device.")
        try:
            code, output = _run_dfu(
                bundle, [*prefix, "-a", "update_done", "-D", marker.name, "-R"],
                cwd=marker.parent, timeout=DFU_COMPLETION_TIMEOUT,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"DFU completion was not confirmed within {exc.timeout:g} seconds.") from exc
        if code:
            raise RuntimeError(f"DFU completion failed ({code}). {output.strip()[-1000:]}")
    progress(total, total, "Firmware written. Reconnect Virtual COM when it reappears.")
