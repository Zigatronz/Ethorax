from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, 
    QComboBox, QPushButton, QCheckBox, QGroupBox, QFormLayout
)
from PySide6.QtCore import Qt
from core.settings import load_settings, save_settings
from core.logger import get_logger


class SettingsWindow(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.logger = get_logger()
        self.setWindowTitle("Ethorax Settings")
        self.setFixedSize(480, 380)
        self.setStyleSheet("""
            QDialog {
                background-color: #1C1C1E;
                color: #FFFFFF;
            }
            QLabel {
                color: #D1D1D6;
            }
            QLineEdit, QComboBox {
                background-color: #2C2C2E;
                color: #FFFFFF;
                border: 1px solid #3A3A3C;
                border-radius: 5px;
                padding: 6px;
            }
            QPushButton {
                background-color: #0A84FF;
                color: #FFFFFF;
                border-radius: 5px;
                padding: 8px 16px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #007AFF;
            }
        """)
        self.init_ui()
        self.load_values()

    def init_ui(self) -> None:
        layout = QVBoxLayout(self)

        form_group = QGroupBox("Core Configuration", self)
        form_group.setStyleSheet("QGroupBox { color: #8E8E93; font-weight: bold; }")
        form_layout = QFormLayout(form_group)

        self.main_model_input = QLineEdit(self)
        form_layout.addRow(QLabel("Main Model:"), self.main_model_input)

        self.slm_model_input = QLineEdit(self)
        form_layout.addRow(QLabel("SLM Model:"), self.slm_model_input)

        self.slm_debounce_input = QLineEdit(self)
        form_layout.addRow(QLabel("SLM Debounce (ms):"), self.slm_debounce_input)

        self.hotkey_input = QLineEdit(self)
        form_layout.addRow(QLabel("Global Hotkey:"), self.hotkey_input)

        self.log_level_combo = QComboBox(self)
        self.log_level_combo.addItems(["DEBUG", "INFO", "WARNING", "ERROR"])
        form_layout.addRow(QLabel("Log Level:"), self.log_level_combo)

        layout.addWidget(form_group)

        # Save Button
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        self.save_btn = QPushButton("Save Settings", self)
        self.save_btn.clicked.connect(self.on_save)
        btn_layout.addWidget(self.save_btn)

        layout.addLayout(btn_layout)

    def load_values(self) -> None:
        # Load active values from settings.json
        cfg = load_settings()
        self.main_model_input.setText(str(cfg.get("main_model", "qwen2.5")))
        self.slm_model_input.setText(str(cfg.get("slm_model", "phi4-mini")))
        self.slm_debounce_input.setText(str(cfg.get("slm_debounce_ms", 500)))
        self.hotkey_input.setText(str(cfg.get("global_hotkey", "Ctrl+Win+X")))

        level = str(cfg.get("log_level", "INFO")).upper()
        idx = self.log_level_combo.findText(level)
        if idx >= 0:
            self.log_level_combo.setCurrentIndex(idx)

    def on_save(self) -> None:
        # Persist updated values back to settings.json
        cfg = load_settings()
        cfg["main_model"] = self.main_model_input.text().strip()
        cfg["slm_model"] = self.slm_model_input.text().strip()
        try:
            cfg["slm_debounce_ms"] = int(self.slm_debounce_input.text().strip())
        except ValueError:
            cfg["slm_debounce_ms"] = 500

        cfg["global_hotkey"] = self.hotkey_input.text().strip()
        cfg["log_level"] = self.log_level_combo.currentText()

        save_settings(cfg)
        self.logger.info("Settings updated via Settings UI.")
        self.accept()


def show_settings_ui(parent=None) -> None:
    # Handler function mapped in constants.json for open_settings tool call
    dlg = SettingsWindow(parent)
    dlg.exec()