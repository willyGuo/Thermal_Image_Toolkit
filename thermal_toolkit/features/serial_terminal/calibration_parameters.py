"""Parameter editing and persistence shared by the calibration dialogs."""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QFormLayout, QGroupBox, QLabel


class CalibrationParameters(QGroupBox):
    def __init__(self, name, fields, parameters, save, *, validate=None):
        super().__init__(f"{name} Parameters")
        self.setObjectName("calibrationParameters")
        self.name = name
        self.saved = dict(parameters)
        self.save = save
        self.validate = validate
        self.fields = {}
        form = QFormLayout(self)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        form.setVerticalSpacing(6)
        for key, label, field in fields:
            field.setAccessibleName(label)
            form.addRow(label, field)
            self.fields[key] = field
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color: #f0c078;")
        form.addRow(self.status)
        for field in self.fields.values():
            field.valueChanged.connect(lambda _value: self.show_status(""))
        self.restore()

    def restore(self, values=None):
        if values is None:
            values = self.saved
        for key, field in self.fields.items():
            field.setValue(values[key])
        self.show_status("")

    def save_for_calibration(self):
        """Return the validated values for this run and remember them for later runs."""
        return self._save_values(for_calibration=True)

    def save_on_close(self):
        self._save_values(for_calibration=False)

    def _save_values(self, *, for_calibration):
        # Preserve the migrated comparison settings that have no editable field here.
        parameters = dict(self.saved)
        for key, field in self.fields.items():
            field.interpretText()
            parameters[key] = field.value()
        if self.validate is not None:
            error = self.validate(parameters)
            if error:
                self.show_status(error)
                return None
        if not for_calibration and parameters == self.saved:
            return parameters
        try:
            if self.save is not None:
                self.save(parameters)
        except OSError as exc:
            detail = "This calibration will use the entered values. " if for_calibration else ""
            self.show_status(f"Could not save {self.name} parameters. {detail}{exc}")
        else:
            self.saved = parameters
            self.show_status("")
        return parameters

    def show_status(self, message):
        self.status.setText(message)
        self.status.setVisible(bool(message))
