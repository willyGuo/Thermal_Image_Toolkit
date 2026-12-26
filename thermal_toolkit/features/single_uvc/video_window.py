"""Image-only Single UVC window with double-click return for Serial Terminal."""

from thermal_toolkit.core.qt import QSizePolicy, Qt
from thermal_toolkit.ui.widgets.preview import UvcVideoWindow


class ViewerVideoWindow(UvcVideoWindow):
    def __init__(self):
        super().__init__()
        self.image_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.double_click_to_close = False
        # Changing the topmost flag recreates the native window. A fast minimize
        # and restore can then deliver WindowStateChange without a new showEvent.
        self.restored.connect(self._restore_display)

    def _restore_display(self):
        if self.isVisible():
            self.display_changed.emit(True)

    def mouseDoubleClickEvent(self, event):
        if (event.button() == Qt.LeftButton and self.double_click_to_close
                and self.image_label.geometry().contains(event.pos())):
            self.close()
            return
        super().mouseDoubleClickEvent(event)
