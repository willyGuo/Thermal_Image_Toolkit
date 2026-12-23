"""Static and legacy bad pixel calibration with SIE export."""
from pathlib import Path

from thermal_toolkit.core.constants import BPR_BLACKBODY_TEMPERATURE_RANGE
from thermal_toolkit.core.qt import QLabel, Qt
from thermal_toolkit.features.bpr.calibration import OVERLAP_ROWS
from thermal_toolkit.features.bpr.calibration_run import (
    DEFAULT_TEMPERATURE_A, DEFAULT_TEMPERATURE_B, run_calibration, run_static_calibration,
)
from thermal_toolkit.ui.widgets.inputs import PathRow, FocusWheelComboBox, FocusWheelDoubleSpinBox, FocusWheelSpinBox
from thermal_toolkit.ui.widgets.groups import QualityScoreCheckBox


class BadPixelCalibrationPageMixin:
    def build_bad_pixel_calibration_page(self):
        page, form = self._form_page()
        self.bad_pixel_mode = FocusWheelComboBox()
        self.bad_pixel_mode.addItem("Static BPR • frame averages", "static")
        self.bad_pixel_mode.addItem("Legacy • DC / Responsivity / NETD", "legacy")
        form.addRow("Detection method", self.bad_pixel_mode)
        self.bad_pixel_low_folder = PathRow("folder", dialog_title="Low blackbody RAW frames")
        self.bad_pixel_high_folder = PathRow("folder", dialog_title="High blackbody RAW frames")
        self.bad_pixel_static_note = QLabel()
        self.bad_pixel_static_note.setWordWrap(True)
        self._static_inputs = [self.bad_pixel_static_note]
        self._legacy_inputs = []
        form.addRow(self.bad_pixel_static_note)
        for label, field in (("Low RAW folder", self.bad_pixel_low_folder),
                             ("High RAW folder", self.bad_pixel_high_folder)):
            form.addRow(label, field)
            self._static_inputs.extend((form.labelForField(field), field))
            field.edit.textChanged.connect(self.invalidate_bad_pixel_calibration)
        filt = "RAW Files (*.raw *.RAW *.bin *.BIN)"
        self.bad_pixel_raw_a = PathRow("file", filt, "Uniform blackbody RAW at temperature A")
        self.bad_pixel_raw_b = PathRow("file", filt, "Uniform blackbody RAW at temperature B")
        self.bad_pixel_temporal = PathRow("folder", dialog_title="Same-temperature RAW sequence (100 recommended)")
        for title, row in (("Temperature A RAW (DC / response)", self.bad_pixel_raw_a),
                           ("Temperature B RAW (response)", self.bad_pixel_raw_b),
                           ("NETD temporal RAW folder", self.bad_pixel_temporal)):
            form.addRow(title, row)
            self._legacy_inputs.extend((form.labelForField(row), row))
            row.edit.textChanged.connect(self.invalidate_bad_pixel_calibration)
        def number(name, title, value, low, high, integer=False):
            widget = FocusWheelSpinBox() if integer else FocusWheelDoubleSpinBox()
            widget.setRange(low, high)
            widget.setValue(value)
            setattr(self, name, widget)
            form.addRow(title, widget)
            widget.valueChanged.connect(self.invalidate_bad_pixel_calibration)
            return widget
        number('bad_pixel_temperature_a', 'Temperature A (C)', DEFAULT_TEMPERATURE_A, *BPR_BLACKBODY_TEMPERATURE_RANGE)
        number('bad_pixel_temperature_b', 'Temperature B (C)', DEFAULT_TEMPERATURE_B, *BPR_BLACKBODY_TEMPERATURE_RANGE)
        for name, title in (('dc', 'DC Level'), ('response', 'Responsivity'), ('netd', 'NETD')):
            check = QualityScoreCheckBox('Enable ' + title)
            check.setChecked(True)
            setattr(self, 'bad_pixel_' + name, check)
            form.addRow(check)
            self._legacy_inputs.append(check)
            check.toggled.connect(self.invalidate_bad_pixel_calibration)
        self.bad_pixel_statistics, stats_layout = self.create_quality_score_container(
            'Bad Pixel Statistics')
        stats_layout.setHorizontalSpacing(10)
        stats_layout.setVerticalSpacing(7)
        for column, title in enumerate(('Method', 'Status', 'Pixels', 'Ratio')):
            header = QLabel(title)
            header.setStyleSheet('font-weight:700; color:#c9e2f2;')
            header.setAlignment(Qt.AlignLeft if column == 0 else Qt.AlignRight)
            stats_layout.addWidget(header, 0, column)
        self.bad_pixel_statistics_labels = {}
        self._method_captions = []
        for row, title in enumerate(('DC Level', 'Responsivity', 'NETD', 'Union (unique)'), 1):
            caption = QLabel(title)
            self._method_captions.append(caption)
            stats_layout.addWidget(caption, row, 0)
            values = []
            for column in range(1, 4):
                value = QLabel('--')
                value.setProperty('viewerStatValue', True)
                value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                value.setStyleSheet('color:#c9d1d9; font-weight:400;')
                stats_layout.addWidget(value, row, column)
                values.append(value)
            self.bad_pixel_statistics_labels[title] = values
        note = QLabel('Ratio: all image pixels. Union counts overlapping points once.')
        note.setWordWrap(True)
        stats_layout.addWidget(note, 5, 0, 1, 4)
        form.addRow(self.bad_pixel_statistics)
        overlap_group, overlap_layout = self.create_quality_score_container('Method Overlap')
        overlap_layout.setHorizontalSpacing(10)
        overlap_layout.setVerticalSpacing(7)
        for col, text in enumerate(('Combination', 'Pixels', 'Ratio')):
            header = QLabel(text)
            header.setStyleSheet('font-weight:700; color:#c9e2f2;')
            overlap_layout.addWidget(header, 0, col)
        self.bad_pixel_overlap_labels = {}
        for row, (title, _) in enumerate(OVERLAP_ROWS, 1):
            caption = QLabel(title)
            caption.setWordWrap(True)
            overlap_layout.addWidget(caption, row, 0)
            labels = []
            for col in (1, 2):
                value = QLabel('--')
                value.setProperty('viewerStatValue', True)
                value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                value.setStyleSheet('color:#c9d1d9; font-weight:400;')
                overlap_layout.addWidget(value, row, col)
                labels.append(value)
            self.bad_pixel_overlap_labels[title] = labels
        note = QLabel('First 7 rows sum to Union. Last 3 pairs include All three; do not add them. Ratio: all pixels. N/A: method not enabled.')
        note.setWordWrap(True)
        overlap_layout.addWidget(note, 11, 0, 1, 3)
        form.addRow(overlap_group)
        self._legacy_inputs.append(overlap_group)
        self.bad_pixel_mode.currentIndexChanged.connect(self.invalidate_bad_pixel_calibration)

        self.bad_pixel_calibration_status = QLabel('Select inputs and methods, then press Run.')
        self.bad_pixel_calibration_status.setWordWrap(True)
        form.addRow('Result', self.bad_pixel_calibration_status)
        self.resolution_combo.currentIndexChanged.connect(self.invalidate_bad_pixel_calibration)
        self.bit_depth_combo.currentIndexChanged.connect(self.invalidate_bad_pixel_calibration)
        self.stack.addWidget(page)
        self.update_bad_pixel_inputs()
        self.update_bad_pixel_statistics()

    def update_bad_pixel_statistics(self, counts=None, total=None, union=None, overlaps=None):
        if self.bad_pixel_mode.currentData() == "static":
            titles = ("Dead / Saturated", "Responsivity", "Temporal Noise", "Union (unique)")
            for caption, values, title in zip(self._method_captions, self.bad_pixel_statistics_labels.values(), titles):
                caption.setText(title)
                count = None if counts is None else union if title == titles[-1] else counts[title]
                for widget, value in zip(values, ("Pending", "--", "--") if count is None else
                                         ("Done", f"{count:,}", f"{100 * count / total:.3f}%")):
                    widget.setText(value)
            return
        for caption, title in zip(self._method_captions, self.bad_pixel_statistics_labels):
            caption.setText(title)
        rows = []
        for name, title in (("dc", "DC Level"), ("response", "Responsivity"), ("netd", "NETD")):
            enabled = getattr(self, "bad_pixel_" + name).isChecked()
            state = "Done" if counts is not None and enabled else ("Pending" if enabled else "Off")
            count = f"{counts[title]:,}" if counts is not None and enabled else "-"
            ratio = f"{100 * counts[title] / total:.3f}%" if counts is not None and enabled else "-"
            rows.append((title, state, count, ratio))
        rows.append(("Union (unique)", "Done" if counts is not None else "Pending",
                     f"{union:,}" if union is not None else "-",
                     f"{100 * union / total:.3f}%" if union is not None else "-"))
        for title, state, count, ratio in rows:
            for label, text in zip(self.bad_pixel_statistics_labels[title], (state, count, ratio)):
                label.setText('--' if text == '-' else text)

        for title, keys in OVERLAP_ROWS:
            enabled = all(getattr(self, 'bad_pixel_' + key).isChecked() for key in keys)
            values = ('--', '--') if overlaps is None else (
                (f'{overlaps[title]:,}', f'{100 * overlaps[title] / total:.3f}%') if enabled else ('N/A', 'N/A'))
            for label, text in zip(self.bad_pixel_overlap_labels[title], values):
                label.setText(text)

    def update_bad_pixel_inputs(self):
        static = self.bad_pixel_mode.currentData() == "static"
        for widget in self._static_inputs:
            widget.setVisible(static)
        for widget in self._legacy_inputs:
            widget.setVisible(not static)
        if static:
            p = self.app_settings["static_bad_pixel_calibration"]
            self.bad_pixel_static_note.setText(
                "Select two folders with the same number of uncorrected RAW frames (2–64 each, 32 recommended). "
                f"Low ≤ {p['dead_dn']} or High ≥ {p['saturated_dn']} RAW12 DN, response outside "
                f"{p['response_low_percent']:g}–{p['response_high_percent']:g}%, "
                f"noise > {p['noise_factor']:g} × median. Adjust in Setting → Bad pixel calibration.")
            self.bad_pixel_temperature_a.setEnabled(True)
            self.bad_pixel_temperature_b.setEnabled(True)
            return
        needs_b = self.bad_pixel_response.isChecked() or self.bad_pixel_netd.isChecked()
        self.bad_pixel_raw_b.setEnabled(needs_b)
        self.bad_pixel_temporal.setEnabled(self.bad_pixel_netd.isChecked())
        for name in ('temperature_a', 'temperature_b'):
            getattr(self, 'bad_pixel_' + name).setEnabled(self.bad_pixel_netd.isChecked())

    def invalidate_bad_pixel_calibration(self, _value=None):
        if not hasattr(self, 'bad_pixel_calibration_status'):
            return
        self.update_bad_pixel_inputs()
        self.update_bad_pixel_statistics()
        self.bad_pixel_calibration_status.setToolTip('')
        self.bad_pixel_calibration_status.setText('Select inputs and methods, then press Run.')
        if self.FUNCTIONS[self.current_function_index()] == 'Bad pixel calibration':
            self.current_original = self.current_result = None
            self.preview_original.set_array(None)
            self.preview_result.set_array(None)

    def run_bad_pixel_calibration(self):
        self.invalidate_bad_pixel_calibration()
        if self.bad_pixel_mode.currentData() == "static":
            self._run_static_bpr()
            return
        path_a, path_b = self.bad_pixel_raw_a.text(), self.bad_pixel_raw_b.text()
        needs_b = self.bad_pixel_response.isChecked() or self.bad_pixel_netd.isChecked()
        if not path_a:
            raise ValueError('Select temperature A RAW.')
        if needs_b and not path_b:
            raise ValueError('Responsivity / NETD requires temperature B RAW.')
        if not needs_b:
            path_b = None
        params = {name: getattr(self, 'bad_pixel_' + name).value() for name in
                  ('temperature_a', 'temperature_b')}
        params.update(self.app_settings['bad_pixel_calibration'])
        params.update({name: getattr(self, 'bad_pixel_' + name).isChecked() for name in ('dc', 'response', 'netd')})
        paths = []
        if params['netd']:
            folder = Path(self.bad_pixel_temporal.text())
            if not self.bad_pixel_temporal.text() or not folder.is_dir():
                raise ValueError('Select the NETD same-temperature RAW folder.')
            paths = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in ('.raw', '.bin'))
        out, self.current_original, self.current_result, metadata, summary, table_status = run_calibration(
            path_a, path_b, paths, self.width, self.height, self.raw_max, params,
            lambda: self.make_output('bad_pixel_calibration'),
        )
        self._show_bad_pixel_result(out, metadata, summary, table_status)

    def _run_static_bpr(self):
        def inputs(field, point):
            folder = Path(field.text())
            if not field.text() or not folder.is_dir():
                raise ValueError(f"Select the {point} RAW folder.")
            return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in (".raw", ".bin"))

        low = inputs(self.bad_pixel_low_folder, "Low")
        high = inputs(self.bad_pixel_high_folder, "High")
        params = dict(self.app_settings["bad_pixel_calibration"], **self.app_settings["static_bad_pixel_calibration"],
                      temperature_a=self.bad_pixel_temperature_a.value(),
                      temperature_b=self.bad_pixel_temperature_b.value())
        if params["temperature_a"] >= params["temperature_b"]:
            raise ValueError("Blackbody High must be greater than Blackbody Low.")
        out, self.current_original, self.current_result, metadata, summary, table_status = run_static_calibration(
            low, high, self.width, self.height, self.raw_max, params,
            lambda: self.make_output("bad_pixel_calibration"),
        )
        self._show_bad_pixel_result(out, metadata, summary, table_status)

    def _show_bad_pixel_result(self, out, metadata, summary, table_status):
        self.preview_original.set_array(self.current_original)
        self.preview_result.set_array(self.current_result)
        total, union = metadata['total_pixels'], metadata['union_count']
        self.update_bad_pixel_statistics(metadata['method_counts'], total, union, metadata.get('overlap_statistics'))
        self.bad_pixel_calibration_status.setText(f'Total: {union:,} / {total:,}\n{table_status}')
        self.bad_pixel_calibration_status.setToolTip(f'Saved results: {out}')
        self.log.append(summary)
        self.log.append(f'Saved results: {out}')
