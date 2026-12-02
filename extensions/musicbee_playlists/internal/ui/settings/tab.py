from __future__ import annotations
import os
from pathlib import Path
from typing import Any, Dict, Optional
from PySide6.QtCore import Signal
from PySide6.QtGui import QFocusEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from core.theme import get_colors
from extensions.musicbee_playlists.internal.engine import (
    get_default_itunes_xml_path,
    load_extension_config,
    save_extension_config,
)


class _PathLineEdit(QLineEdit):
    focus_lost: Signal = Signal()

    def focusOutEvent(self, event: QFocusEvent) -> None:
        super().focusOutEvent(event)
        self.focus_lost.emit()


class SettingsTab(QWidget):
    settings_saved: Signal = Signal(dict)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._build_ui()
        self.load_values()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)

        self._xml_banner = QLabel("")
        self._xml_banner.setWordWrap(True)
        self._xml_banner.setVisible(False)
        root.addWidget(self._xml_banner)

        card = QFrame()
        card.setProperty("ethoraxCard", True)
        grid = QGridLayout(card)
        grid.setContentsMargins(12, 12, 12, 12)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(10)

        self._xml_input = _PathLineEdit()
        self._xml_input.setPlaceholderText(get_default_itunes_xml_path())
        self._xml_input.focus_lost.connect(lambda: self._check_path_warning(self._xml_input, is_file=True))
        self._xml_input.textChanged.connect(lambda _t: self._refresh_xml_banner())
        btn_xml = QPushButton("Browse...")
        btn_xml.setObjectName("secondaryBtn")
        btn_xml.clicked.connect(self._browse_xml)

        self._playlists_input = _PathLineEdit()
        self._playlists_input.setPlaceholderText("Select folder containing .xautopf / .m3u files...")
        self._playlists_input.focus_lost.connect(lambda: self._check_path_warning(self._playlists_input, is_file=False))
        btn_pl = QPushButton("Browse...")
        btn_pl.setObjectName("secondaryBtn")
        btn_pl.clicked.connect(lambda: self._browse_folder(self._playlists_input, "Select Playlists Folder"))

        self._music_input = _PathLineEdit()
        self._music_input.setPlaceholderText("Select Music Root folder...")
        self._music_input.focus_lost.connect(lambda: self._check_path_warning(self._music_input, is_file=False))
        btn_music = QPushButton("Browse...")
        btn_music.setObjectName("secondaryBtn")
        btn_music.clicked.connect(lambda: self._browse_folder(self._music_input, "Select Music Root Folder"))

        self._export_input = _PathLineEdit()
        self._export_input.setPlaceholderText("Select folder to export Extended M3U files...")
        self._export_input.focus_lost.connect(lambda: self._check_path_warning(self._export_input, is_file=False))
        btn_export = QPushButton("Browse...")
        btn_export.setObjectName("secondaryBtn")
        btn_export.clicked.connect(lambda: self._browse_folder(self._export_input, "Select Export M3U Folder"))

        self._conflict_combo = QComboBox()
        self._conflict_combo.addItems(["overwrite", "ask", "skip"])

        self._debounce_spin = QDoubleSpinBox()
        self._debounce_spin.setRange(0.5, 60.0)
        self._debounce_spin.setSingleStep(0.5)
        self._debounce_spin.setSuffix(" s")
        self._debounce_spin.setValue(2.0)

        grid.addWidget(QLabel("iTunes XML Library:"), 0, 0)
        grid.addWidget(self._xml_input, 0, 1)
        grid.addWidget(btn_xml, 0, 2)

        grid.addWidget(QLabel("Playlists Folder:"), 1, 0)
        grid.addWidget(self._playlists_input, 1, 1)
        grid.addWidget(btn_pl, 1, 2)

        grid.addWidget(QLabel("Music Root Folder:"), 2, 0)
        grid.addWidget(self._music_input, 2, 1)
        grid.addWidget(btn_music, 2, 2)

        grid.addWidget(QLabel("Export M3U Folder:"), 3, 0)
        grid.addWidget(self._export_input, 3, 1)
        grid.addWidget(btn_export, 3, 2)

        grid.addWidget(QLabel("Existing File Conflict:"), 4, 0)
        grid.addWidget(self._conflict_combo, 4, 1)

        grid.addWidget(QLabel("Watchdog Debounce:"), 5, 0)
        grid.addWidget(self._debounce_spin, 5, 1)

        save_row = QHBoxLayout()
        self._btn_save = QPushButton("Save Settings")
        self._btn_save.clicked.connect(self._on_save)
        self._status_lbl = QLabel("")
        save_row.addWidget(self._btn_save)
        save_row.addWidget(self._status_lbl, 1)
        grid.addLayout(save_row, 6, 0, 1, 3)

        root.addWidget(card)
        root.addStretch(1)

    def _set_outline_state(self, field: QLineEdit, state: str) -> None:
        field.setProperty("outlineState", state)
        colors: Dict[str, str] = get_colors()
        if state == "error":
            field.setStyleSheet(f"QLineEdit {{ border: 2px solid {colors.get('error', '#e5484d')}; }}")
        elif state == "warning":
            field.setStyleSheet(f"QLineEdit {{ border: 2px solid {colors.get('warning', '#e5a000')}; }}")
        else:
            field.setStyleSheet("")

    def refresh_styles(self) -> None:
        self._refresh_xml_banner()
        for field in (self._xml_input, self._playlists_input, self._music_input, self._export_input):
            st = str(field.property("outlineState") or "")
            if st:
                self._set_outline_state(field, st)

    def _check_path_warning(self, field: QLineEdit, is_file: bool) -> None:
        raw: str = field.text().strip()
        if not raw:
            self._set_outline_state(field, "warning")
            return
        exists: bool = os.path.isfile(raw) if is_file else os.path.exists(raw)
        self._set_outline_state(field, "" if exists else "warning")

    def _refresh_xml_banner(self) -> None:
        xml_text: str = self._xml_input.text().strip()
        if xml_text and os.path.isfile(xml_text):
            self._xml_banner.setVisible(False)
            self._set_outline_state(self._xml_input, "")
            return
        colors: Dict[str, str] = get_colors()
        self._xml_banner.setText(
            "iTunes Music Library.xml was not found at the configured path. "
            "Configure MusicBee to export 'iTunes Music Library.xml' and restart MusicBee to trigger file generation."
        )
        self._xml_banner.setStyleSheet(
            f"QLabel {{ background-color: {colors.get('warning_bg', '#332814')}; "
            f"border: 1px solid {colors.get('warning_border', '#e5a000')}; "
            f"color: {colors.get('text_primary', '#ffffff')}; border-radius: 6px; padding: 8px 10px; }}"
        )
        self._xml_banner.setVisible(True)
        self._set_outline_state(self._xml_input, "warning")

    def load_values(self) -> None:
        cfg: Dict[str, Any] = load_extension_config()
        self._xml_input.setText(str(cfg.get("itunes_xml_path", get_default_itunes_xml_path())))
        self._playlists_input.setText(str(cfg.get("playlists_folder", "")))
        self._music_input.setText(str(cfg.get("music_root_folder", "")))
        self._export_input.setText(str(cfg.get("export_m3u_folder", "")))
        policy: str = str(cfg.get("conflict_policy", "ask")).lower()
        idx = self._conflict_combo.findText(policy)
        self._conflict_combo.setCurrentIndex(idx if idx >= 0 else 1)
        self._debounce_spin.setValue(float(cfg.get("watch_debounce_sec", 2.0)))
        self._refresh_xml_banner()

    def get_current_config(self) -> Dict[str, Any]:
        return {
            "itunes_xml_path": self._xml_input.text().strip(),
            "playlists_folder": self._playlists_input.text().strip(),
            "music_root_folder": self._music_input.text().strip(),
            "export_m3u_folder": self._export_input.text().strip(),
            "conflict_policy": self._conflict_combo.currentText().strip().lower(),
            "watch_debounce_sec": float(self._debounce_spin.value()),
        }

    def validate_for_execution(self, require_xml: bool = False) -> bool:
        valid: bool = True
        pl_ok: bool = bool(self._playlists_input.text().strip()) and os.path.isdir(self._playlists_input.text().strip())
        self._set_outline_state(self._playlists_input, "" if pl_ok else "error")
        if not pl_ok:
            valid = False

        ex_ok: bool = bool(self._export_input.text().strip())
        self._set_outline_state(self._export_input, "" if ex_ok else "error")
        if not ex_ok:
            valid = False

        if require_xml:
            xml_ok: bool = bool(self._xml_input.text().strip()) and os.path.isfile(self._xml_input.text().strip())
            mr_ok: bool = bool(self._music_input.text().strip()) and os.path.isdir(self._music_input.text().strip())
            self._set_outline_state(self._xml_input, "" if xml_ok else "error")
            self._set_outline_state(self._music_input, "" if mr_ok else "error")
            if not (xml_ok and mr_ok):
                valid = False
        return valid

    def _on_save(self) -> None:
        valid: bool = True
        for field, is_file in (
            (self._playlists_input, False),
            (self._music_input, False),
            (self._export_input, False),
        ):
            raw: str = field.text().strip()
            ok: bool = bool(raw) and (os.path.isfile(raw) if is_file else os.path.exists(raw))
            self._set_outline_state(field, "" if ok else "error")
            if not ok:
                valid = False

        self._refresh_xml_banner()
        if not valid:
            self._status_lbl.setText("Fix highlighted red folder paths before saving.")
            return

        cfg = self.get_current_config()
        if save_extension_config(cfg):
            self._status_lbl.setText("Settings saved.")
            self.settings_saved.emit(cfg)
        else:
            self._status_lbl.setText("Failed to save settings.")

    def _browse_xml(self) -> None:
        start = str(Path(self._xml_input.text().strip()).parent) if self._xml_input.text().strip() else str(Path.home())
        chosen, _ = QFileDialog.getOpenFileName(self, "Select iTunes Music Library.xml", start, "XML Files (*.xml);;All Files (*)")
        if chosen:
            self._xml_input.setText(chosen)
            self._check_path_warning(self._xml_input, is_file=True)

    def _browse_folder(self, target: QLineEdit, title: str) -> None:
        start = target.text().strip() if target.text().strip() else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, title, start)
        if chosen:
            target.setText(chosen)
            self._check_path_warning(target, is_file=False)
