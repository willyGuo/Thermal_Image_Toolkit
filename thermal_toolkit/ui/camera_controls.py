"""ui / camera_controls."""

from thermal_toolkit.core.constants import CAMERA_DEVICE_ID_ROLE, CAMERA_FRIENDLY_NAME_ROLE, DEFAULT_CAMERA_INDEX
from thermal_toolkit.core.qt import Qt
from thermal_toolkit.uvc.devices import CameraEnumerationThread, enumerate_camera_devices


class CameraControlsMixin:
    """ui / camera_controls behavior composed by the main window."""

    @staticmethod
    def stable_camera_id(worker):
        device_id = getattr(worker, "camera_device_id", None)
        if device_id and not device_id.startswith("camera-index:"):
            return device_id
        return None

    @staticmethod
    def camera_combo_device_id(combo):
        return combo.currentData(CAMERA_DEVICE_ID_ROLE)

    @staticmethod
    def camera_combo_friendly_name(combo):
        name = combo.currentData(CAMERA_FRIENDLY_NAME_ROLE)
        return str(name) if name else combo.currentText()

    @staticmethod
    def populate_camera_combo(
        combo,
        devices,
        default_index,
        preferred_device_id=None,
        preferred_name=None,
        keep_missing=False,
    ):
        combo.blockSignals(True)
        try:
            combo.clear()
            selected_item = -1
            for device in devices:
                camera_index = int(device["index"])
                friendly_name = str(device["name"])
                device_id = str(device["device_id"])
                combo.addItem(
                    f"{friendly_name} (Camera {camera_index})",
                    camera_index,
                )
                item_index = combo.count() - 1
                combo.setItemData(
                    item_index, device_id, CAMERA_DEVICE_ID_ROLE
                )
                combo.setItemData(
                    item_index, friendly_name, CAMERA_FRIENDLY_NAME_ROLE
                )
                if preferred_device_id and device_id == preferred_device_id:
                    selected_item = item_index

            if selected_item < 0 and keep_missing:
                selected_item = combo.count()
                combo.addItem(f"{preferred_name} (disconnected)", None)
                combo.setItemData(selected_item, preferred_device_id, CAMERA_DEVICE_ID_ROLE)
                combo.setItemData(selected_item, preferred_name, CAMERA_FRIENDLY_NAME_ROLE)
            elif combo.count() == 0:
                combo.addItem("No camera detected", None)
                combo.setItemData(
                    0, "", CAMERA_DEVICE_ID_ROLE
                )
                combo.setItemData(
                    0, "No camera detected", CAMERA_FRIENDLY_NAME_ROLE
                )
                selected_item = 0
            elif selected_item < 0:
                selected_item = combo.findData(default_index)
                if selected_item < 0:
                    selected_item = 0
            combo.setCurrentIndex(selected_item)
        finally:
            combo.blockSignals(False)

    def selected_camera_info(self, combo):
        camera_index = combo.currentData()
        return {
            "index": None if camera_index is None else int(camera_index),
            "device_id": self.camera_combo_device_id(combo),
            "name": self.camera_combo_friendly_name(combo),
        }

    def refresh_camera_devices(self, _checked=False, log_changes=True):
        if self._closing or self._camera_refresh_worker is not None:
            return
        try:
            devices = enumerate_camera_devices()
        except Exception as exc:
            self.log.append(f"Camera refresh failed: {exc}")
            return
        self.apply_camera_devices(devices, log_changes)

    def refresh_camera_devices_async(self):
        """Coalesce periodic scans: there is at most one enumeration in flight."""
        if self._closing or self._camera_refresh_worker is not None:
            return
        worker = CameraEnumerationThread(enumerate_camera_devices, self)
        worker.finished.connect(self.handle_camera_refresh_finished, Qt.QueuedConnection)
        worker.finished.connect(worker.deleteLater)
        self._camera_refresh_worker = worker
        worker.start()

    def handle_camera_refresh_finished(self):
        worker = self.sender()
        if worker is not self._camera_refresh_worker:
            return
        self._camera_refresh_worker = None
        if self._closing:
            return
        if worker.error_message is not None:
            self.log.append(f"Camera refresh failed: {worker.error_message}")
            return
        self.apply_camera_devices(worker.devices)

    def stop_camera_device_refresh(self, wait_ms=0):
        worker = self._camera_refresh_worker
        if worker is None:
            return True
        # Qt's device enumeration cannot be interrupted. Keep the owning window
        # alive until this scan returns; never terminate QThread.
        if not worker.wait(wait_ms):
            return False
        self._camera_refresh_worker = None
        return True

    def populate_camera_selections(self, devices):
        # A device can disappear and return before the capture thread exits.
        # Pin active slots to their original IDs throughout both scans.
        for combo, worker, pending_id in (
            (self.viewer_uvc_camera_combo, self.viewer_uvc_worker, self.viewer_uvc_reconnect_device_id),
            (self.uvc_camera_combo, self.uvc_worker, self.uvc_reconnect_device_id),
        ):
            target = pending_id or self.stable_camera_id(worker)
            self.populate_camera_combo(
                combo, devices, DEFAULT_CAMERA_INDEX, target or self.camera_combo_device_id(combo),
                self.camera_combo_friendly_name(combo), keep_missing=bool(target),
            )

        self.serial_uvc.camera.setCurrentIndex(self.viewer_uvc_camera_combo.currentIndex())

        # If the cameras were plugged in one at a time, multiple idle slots
        # may still point at the first one. Allocate unused devices in order.
        defaults = [DEFAULT_CAMERA_INDEX] + [i for i in range(4) if i != DEFAULT_CAMERA_INDEX]
        available = {str(d["device_id"]): int(d["index"]) for d in devices}
        for key, default in zip(self.CAMERA_KEYS, defaults):
            combo = self.dual_uvc_get("camera", key)
            target = self.dual_uvc_reconnect_ids.get(key) or self.stable_camera_id(self.dual_uvc_get("worker", key))
            preferred = target or self.camera_combo_device_id(combo)
            if not target and preferred not in available:
                preferred = None
                if available and default not in available.values():
                    default = next(iter(available.values()))
            self.populate_camera_combo(
                combo, devices, default, preferred, self.camera_combo_friendly_name(combo),
                keep_missing=bool(target),
            )
            available.pop(self.camera_combo_device_id(combo), None)

    def reconnect_uvc_previews(self, devices_by_id):
        if self._closing:
            return
        info = devices_by_id.get(self.viewer_uvc_reconnect_device_id)
        if info is not None:
            self.reconnect_uvc_viewer(info)
        info = devices_by_id.get(self.uvc_reconnect_device_id)
        if info is not None:
            self.reconnect_uvc_algorithm(info)
        for key, device_id in tuple(self.dual_uvc_reconnect_ids.items()):
            info = devices_by_id.get(device_id)
            if info is not None:
                self.reconnect_dual_uvc_camera(key, info)

    def apply_camera_devices(self, devices, log_changes=True):
        signature = tuple(
            (
                int(device["index"]),
                str(device["device_id"]),
                str(device["name"]),
            )
            for device in devices
        )
        devices_by_id = {str(device["device_id"]): device for device in devices}
        if signature == self._camera_device_signature:
            # A read timeout or fast unplug/replug can leave the list unchanged.
            self.reconnect_uvc_previews(devices_by_id)
            return

        old_devices = {
            str(device["device_id"]): str(device["name"])
            for device in self.camera_devices
        }
        new_devices = {
            str(device["device_id"]): str(device["name"])
            for device in devices
        }
        self.populate_camera_selections(devices)
        self.camera_devices = devices
        self._camera_device_signature = signature
        for worker in (
            self.viewer_uvc_worker,
            self.uvc_worker,
            *self.dual_uvc_workers(),
        ):
            if worker is None or not worker.camera_device_id:
                continue
            device = devices_by_id.get(str(worker.camera_device_id))
            if device is None:
                worker.update_camera_device(None)
            else:
                worker.update_camera_device(
                    int(device["index"]), str(device["name"])
                )

        if log_changes and hasattr(self, "log"):
            added = [
                new_devices[device_id]
                for device_id in new_devices.keys() - old_devices.keys()
            ]
            removed = [
                old_devices[device_id]
                for device_id in old_devices.keys() - new_devices.keys()
            ]
            if added:
                self.log.append("Camera connected: " + ", ".join(added))
            if removed:
                self.log.append("Camera disconnected: " + ", ".join(removed))

        self.reconnect_uvc_previews(devices_by_id)
