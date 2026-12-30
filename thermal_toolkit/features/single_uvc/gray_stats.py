"""Shared field names and display precision for the 8-bit UVC analysis."""

from thermal_toolkit.core.qt import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget, Qt,
)

GRAY_FIELDS = (
    ('Pixel Count', 'count'),
    ('Gray Levels', 'unique_levels'),
    ('Minimum', 'min'),
    ('Maximum', 'max'),
    ('Mean', 'mean'),
    ('Median / P50', 'median'),
    ('Std Dev', 'std'),
    ('Entropy', 'entropy_bits'),
    ('P1', 'p1'),
    ('P5', 'p5'),
    ('P95', 'p95'),
    ('P99', 'p99'),
    ('P99 - P1', 'p99_p1'),
    ('Zero Clip', 'zero_clip'),
    ('255 Clip', 'full_clip'),
    ('Y <= 16', 'limited_low'),
    ('Y >= 235', 'limited_high'),
)
SUMMARY_FIELDS = (
    ('Min', 'min'), ('Max', 'max'), ('Mean', 'mean'),
    ('Std Dev', 'std'), ('P1', 'p1'), ('P99', 'p99'),
)


def format_gray_statistics(stats):
    values = {
        'count': f"{stats['count']:,}",
        'unique_levels': str(stats['unique_levels']),
        'min': str(stats['min']),
        'max': str(stats['max']),
        'entropy_bits': f"{stats['entropy_bits']:.3f} bits",
    }
    for key in ('mean', 'median', 'std', 'p1', 'p5', 'p95', 'p99', 'p99_p1'):
        values[key] = f'{stats[key]:.3f}'
    for key, prefix in (('zero_clip', 'zero'), ('full_clip', 'full'),
                        ('limited_low', 'limited_low'), ('limited_high', 'limited_high')):
        values[key] = f"{stats[prefix + '_count']:,} ({stats[prefix + '_percent']:.3f}%)"
    return values


class GrayStatsBar(QFrame):
    """Expandable live statistics below the Serial Terminal console or preview."""

    def __init__(self):
        super().__init__()
        self.setObjectName('uvcGrayBar')
        self.setStyleSheet("""
            QFrame#uvcGrayBar {background:#22272d; border:1px solid #414b56; border-radius:6px;}
            QLabel {color:#ccd8e3; background:transparent; font:17px 'Segoe UI';}
            QLabel#grayHeading {color:#e3ebf2; font-weight:600; font-size:19px;}
            QLabel#grayNumber {color:#edf3fa; font:700 26px 'Consolas';}
            QLabel#grayDetail {color:#edf3fa; font:600 20px 'Consolas';}
            QLabel#grayNumber[highlight="true"] {color:#89c9f5;}
            QPushButton {color:#90ccf6; font:600 17px 'Segoe UI';
                         padding:2px 6px; border:none; background:transparent;}
            QPushButton:hover {background:#36414d;}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 5, 10, 6)
        layout.setSpacing(3)
        header = QHBoxLayout()
        title = QLabel('Live Gray Statistics (8-bit)')
        title.setObjectName('grayHeading')
        title.setToolTip('All UVC pixels before the FPS overlay. Updated twice per second.')
        header.addWidget(title)
        header.addStretch()
        self.record_status = QLabel()
        self.record_status.setStyleSheet('color:#ff9696; font-weight:600;')
        header.addWidget(self.record_status)
        layout.addLayout(header)
        self.labels = {}
        self.summary = QHBoxLayout()
        self.summary.setSpacing(14)
        for start in (0, 3):
            group = QGridLayout()
            group.setVerticalSpacing(1)
            group.setHorizontalSpacing(14)
            for column, (label, key) in enumerate(SUMMARY_FIELDS[start:start + 3]):
                value = QLabel('--')
                value.setObjectName('grayNumber')
                value.setProperty('highlight', key in ('mean', 'std'))
                self.labels[key] = value
                group.addWidget(QLabel(label), 0, column)
                group.addWidget(value, 1, column)
                group.setColumnStretch(column, 1)
            self.summary.addLayout(group, 1)
        layout.addLayout(self.summary)
        self.more = QPushButton('All 17 ▾')
        self.more.setCheckable(True)
        header.addWidget(self.more)
        self.details = QScrollArea()
        self.details.setWidgetResizable(True)
        self.details.setFrameShape(QFrame.NoFrame)
        panel = QWidget()
        panel.setStyleSheet("background:#22272d;")
        grid = QGridLayout(panel)
        grid.setContentsMargins(0, 4, 6, 2)
        grid.setHorizontalSpacing(14)
        # Let extra width follow each value, keeping the label and number together.
        grid.setColumnStretch(1, 1)
        grid.setColumnMinimumWidth(2, 18)
        grid.setColumnStretch(4, 1)
        grid.setVerticalSpacing(2)
        extra = [(name, key) for name, key in GRAY_FIELDS if key not in self.labels]
        for i, (name, key) in enumerate(extra):
            row, col = divmod(i, 2)
            value = QLabel('--')
            value.setObjectName('grayDetail')
            self.labels[key] = value
            grid.addWidget(QLabel(name), row, col * 3, Qt.AlignRight | Qt.AlignVCenter)
            grid.addWidget(value, row, col * 3 + 1, Qt.AlignLeft | Qt.AlignVCenter)
        self.details.setWidget(panel)
        layout.addWidget(self.details)
        self.details.hide()
        self.more.toggled.connect(self._show_details)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Keep the three decimal places readable on a narrow preview.
        stacked = event.size().width() < 600
        self.summary.setDirection(QHBoxLayout.TopToBottom if stacked else QHBoxLayout.LeftToRight)
        self.summary.setSpacing(5 if stacked else 14)
        # Leave room for the preview when the summary wraps at 1024 x 768.
        self.details.setMinimumHeight(76 if stacked else 96)

    def _show_details(self, expanded):
        self.details.setVisible(expanded)
        self.more.setText('Compact ▴' if expanded else 'All 17 ▾')

    def set_values(self, values):
        for key, label in self.labels.items():
            label.setText(values.get(key, '--'))
