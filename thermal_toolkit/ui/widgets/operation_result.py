"""Persistent, prominent completion feedback for device workflows."""

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout


class OperationResultBanner(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("operationResultBanner")
        self.setStyleSheet("""
            QFrame#operationResultBanner {
                background-color: #153d2b;
                border: 2px solid #55ca8a;
                border-radius: 8px;
            }
            QLabel {
                background: transparent;
                border: none;
                padding: 0;
                font-family: "Segoe UI";
            }
            QLabel#operationResultTitle {
                color: #c0f7d7;
                font-size: 20px;
                font-weight: 700;
            }
            QLabel#operationResultDetail {
                color: #e1f5e9;
                font-size: 14px;
            }
        """)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)
        icon = QLabel()
        icon.setAccessibleName("Success")
        pixmap = QPixmap(36, 36)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor("#82edaf"), 3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawEllipse(2, 2, 32, 32)
        check = QPainterPath()
        check.moveTo(10, 18)
        check.lineTo(15, 23)
        check.lineTo(26, 12)
        painter.drawPath(check)
        painter.end()
        icon.setPixmap(pixmap)
        icon.setFixedSize(36, 36)
        layout.addWidget(icon, 0, Qt.AlignTop)
        text = QVBoxLayout()
        text.setSpacing(6)
        self.title = QLabel()
        self.title.setObjectName("operationResultTitle")
        self.detail = QLabel()
        self.detail.setObjectName("operationResultDetail")
        for label in (self.title, self.detail):
            label.setWordWrap(True)
            label.setTextFormat(Qt.PlainText)
            label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            text.addWidget(label)
        layout.addLayout(text, 1)
        self.clear()

    def show_success(self, title, detail=""):
        self.title.setText(title)
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))
        self.setAccessibleName(title)
        self.setAccessibleDescription(detail)
        self.show()

    def clear(self):
        self.hide()
        self.title.clear()
        self.detail.clear()
        self.setAccessibleName("")
        self.setAccessibleDescription("")
