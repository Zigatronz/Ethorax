from __future__ import annotations

import os
import platform
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.logger import logger
from core.notification import center_widget_on_cursor_screen, load_ethorax_icon, notification_manager
from core.theme import apply_theme, get_colors

from .internal.backend import apply_pack, reset_cursors
from .internal.constants import CURSOR_SLOTS, SUPPORTED_EXTENSIONS
from .internal.storage import (
    create_pack,
    delete_pack,
    get_packs_dir,
    import_cursor_files,
    list_packs,
    load_config,
    resolve_pack_files,
    save_config,
    set_slot_override,
)


class _CursorWorker(QThread):
    finished_result = Signal(dict)

    def __init__(self, action: str, pack_name: str = "") -> None:
        super().__init__()
        self._action = action
        self._pack_name = pack_name

    def run(self) -> None:
        try:
            if self._action == "apply":
                res = apply_pack(self._pack_name)
            else:
                res = reset_cursors()
            self.finished_result.emit(res)
        except Exception as exc:
            self.finished_result.emit({"status": "error", "message": str(exc)})


class CursorManagerDialog(QDialog):
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Ethorax — Cursor Manager")
        self.resize(860, 560)
        self.setWindowIcon(load_ethorax_icon())
        apply_theme(self)

        self._worker: Optional[_CursorWorker] = None
        self._current_pack: str = ""
        self._build_ui()
        self._refresh_all()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        center_widget_on_cursor_screen(self)

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 16, 16, 16)
        root_layout.setSpacing(12)

        # Header row
        header_row = QHBoxLayout()
        title_lbl = QLabel("Cursor Manager")
        title_lbl.setStyleSheet("font-size: 18px; font-weight: 700;")
        header_row.addWidget(title_lbl)

        self._status_lbl = QLabel("")
        colors = get_colors()
        self._status_lbl.setStyleSheet(f"color: {colors['text_secondary']};")
        header_row.addStretch(1)
        header_row.addWidget(self._status_lbl)
        root_layout.addLayout(header_row)

        # Main split area
        body_row = QHBoxLayout()
        body_row.setSpacing(12)

        # Left panel: Packs
        left_card = QFrame()
        left_card.setProperty("ethoraxCard", True)
        left_layout = QVBoxLayout(left_card)
        left_layout.setContentsMargins(12, 12, 12, 12)
        left_layout.setSpacing(8)

        packs_hdr = QLabel("Cursor Packs (userdata)")
        packs_hdr.setStyleSheet("font-weight: 600;")
        left_layout.addWidget(packs_hdr)

        self._pack_list = QListWidget()
        self._pack_list.currentItemChanged.connect(self._on_pack_selected)
        left_layout.addWidget(self._pack_list, 1)

        pack_btn_row = QHBoxLayout()
        self._btn_new_pack = QPushButton("New Pack")
        self._btn_new_pack.setObjectName("secondaryBtn")
        self._btn_new_pack.clicked.connect(self._on_new_pack)

        self._btn_import = QPushButton("Import .cur/.ani")
        self._btn_import.setObjectName("secondaryBtn")
        self._btn_import.clicked.connect(self._on_import_files)

        self._btn_delete_pack = QPushButton("Delete")
        self._btn_delete_pack.setObjectName("dangerBtn")
        self._btn_delete_pack.clicked.connect(self._on_delete_pack)

        pack_btn_row.addWidget(self._btn_new_pack)
        pack_btn_row.addWidget(self._btn_import)
        pack_btn_row.addWidget(self._btn_delete_pack)
        left_layout.addLayout(pack_btn_row)

        self._btn_open_folder = QPushButton("Open Packs Folder")
        self._btn_open_folder.setObjectName("secondaryBtn")
        self._btn_open_folder.clicked.connect(self._on_open_folder)
        left_layout.addWidget(self._btn_open_folder)

        body_row.addWidget(left_card, 2)

        # Right panel: Slot mappings
        right_card = QFrame()
        right_card.setProperty("ethoraxCard", True)
        right_layout = QVBoxLayout(right_card)
        right_layout.setContentsMargins(12, 12, 12, 12)
        right_layout.setSpacing(8)

        slots_hdr = QLabel("Cursor Slot Assignments")
        slots_hdr.setStyleSheet("font-weight: 600;")
        right_layout.addWidget(slots_hdr)

        self._slot_table = QTableWidget(len(CURSOR_SLOTS), 3)
        self._slot_table.setHorizontalHeaderLabels(["Slot ID", "Role", "Assigned File"])
        self._slot_table.verticalHeader().setVisible(False)
        self._slot_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._slot_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self._slot_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self._slot_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        right_layout.addWidget(self._slot_table, 1)

        body_row.addWidget(right_card, 3)
        root_layout.addLayout(body_row, 1)

        # Footer controls
        footer_row = QHBoxLayout()
        self._chk_auto_apply = QCheckBox("Auto-apply active pack on Ethorax startup")
        self._chk_auto_apply.toggled.connect(self._on_toggle_auto_apply)
        footer_row.addWidget(self._chk_auto_apply)
        footer_row.addStretch(1)

        self._btn_reset = QPushButton("Reset to Default")
        self._btn_reset.setObjectName("dangerBtn")
        self._btn_reset.clicked.connect(self._on_reset_clicked)

        self._btn_apply = QPushButton("Apply Selected Pack")
        self._btn_apply.setObjectName("successBtn")
        self._btn_apply.clicked.connect(self._on_apply_clicked)

        self._btn_close = QPushButton("Close")
        self._btn_close.setObjectName("secondaryBtn")
        self._btn_close.clicked.connect(self.close)

        footer_row.addWidget(self._btn_reset)
        footer_row.addWidget(self._btn_apply)
        footer_row.addWidget(self._btn_close)
        root_layout.addLayout(footer_row)

    def _refresh_all(self) -> None:
        config = load_config()
        active_pack = config.get("active_pack", "")
        self._chk_auto_apply.blockSignals(True)
        self._chk_auto_apply.setChecked(bool(config.get("auto_apply_on_startup", True)))
        self._chk_auto_apply.blockSignals(False)

        self._status_lbl.setText(
            f"Active pack: {active_pack}" if active_pack else "Active pack: System Default"
        )

        self._pack_list.blockSignals(True)
        self._pack_list.clear()
        packs = list_packs()
        selected_row = 0
        for idx, pack in enumerate(packs):
            name = pack["name"]
            badge = " [Active]" if name == active_pack else ""
            item = QListWidgetItem(f"{name}{badge} ({pack['matched_slots']}/14)")
            item.setData(Qt.ItemDataRole.UserRole, name)
            self._pack_list.addItem(item)
            if name == self._current_pack or (not self._current_pack and name == active_pack):
                selected_row = idx
        self._pack_list.blockSignals(False)

        if self._pack_list.count() > 0:
            self._pack_list.setCurrentRow(selected_row)
            self._current_pack = str(self._pack_list.currentItem().data(Qt.ItemDataRole.UserRole))
        else:
            self._current_pack = ""
        self._populate_slot_table()

    def _populate_slot_table(self) -> None:
        pack_name = self._current_pack
        resolved: Dict[str, Path] = resolve_pack_files(pack_name) if pack_name else {}
        pack_files: List[str] = []
        if pack_name:
            pack_dir = get_packs_dir() / pack_name
            if pack_dir.exists():
                pack_files = sorted(
                    f.name
                    for f in pack_dir.iterdir()
                    if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS
                )

        for row, (slot_id, label) in enumerate(CURSOR_SLOTS):
            id_item = QTableWidgetItem(slot_id)
            id_item.setFlags(id_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            role_item = QTableWidgetItem(label)
            role_item.setFlags(role_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self._slot_table.setItem(row, 0, id_item)
            self._slot_table.setItem(row, 1, role_item)

            combo = QComboBox()
            combo.addItem("(Auto / None)", "")
            for fname in pack_files:
                combo.addItem(fname, fname)

            current_path = resolved.get(slot_id)
            if current_path is not None:
                idx = combo.findData(current_path.name)
                if idx >= 0:
                    combo.setCurrentIndex(idx)

            combo.setEnabled(bool(pack_name))
            combo.currentIndexChanged.connect(
                lambda _idx, s=slot_id, c=combo: self._on_slot_changed(s, str(c.currentData() or ""))
            )
            self._slot_table.setCellWidget(row, 2, combo)

    def _on_pack_selected(self, current: Optional[QListWidgetItem], _prev: Optional[QListWidgetItem]) -> None:
        if current is None:
            self._current_pack = ""
        else:
            self._current_pack = str(current.data(Qt.ItemDataRole.UserRole) or "")
        self._populate_slot_table()

    def _on_slot_changed(self, slot_id: str, filename: str) -> None:
        if not self._current_pack:
            return
        try:
            set_slot_override(self._current_pack, slot_id, filename or None)
        except Exception as exc:
            logger.error(f"Failed to update slot override: {exc}")

    def _on_new_pack(self) -> None:
        name, ok = QInputDialog.getText(self, "New Cursor Pack", "Enter pack name:")
        if not ok or not name.strip():
            return
        try:
            pack_dir = create_pack(name)
            self._current_pack = pack_dir.name
            self._refresh_all()
        except Exception as exc:
            notification_manager.notify("Cursor Manager", str(exc), level="error")

    def _on_import_files(self) -> None:
        if not self._current_pack:
            self._on_new_pack()
            if not self._current_pack:
                return
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Import Cursor Files",
            "",
            "Cursor Files (*.cur *.ani)",
        )
        if not files:
            return
        imported = import_cursor_files(self._current_pack, [Path(f) for f in files])
        notification_manager.notify(
            "Cursor Manager",
            f"Imported {len(imported)} cursor file(s) into '{self._current_pack}'.",
            level="notify",
        )
        self._refresh_all()

    def _on_delete_pack(self) -> None:
        if not self._current_pack:
            return
        target = self._current_pack
        if delete_pack(target):
            self._current_pack = ""
            notification_manager.notify("Cursor Manager", f"Moved pack '{target}' to trash.", level="notify")
            self._refresh_all()

    def _on_open_folder(self) -> None:
        packs_dir = get_packs_dir()
        try:
            if platform.system().lower() == "windows":
                os.startfile(str(packs_dir))
            else:
                subprocess.Popen(["xdg-open", str(packs_dir)])
        except Exception as exc:
            logger.error(f"Could not open packs folder: {exc}")

    def _on_toggle_auto_apply(self, checked: bool) -> None:
        config = load_config()
        config["auto_apply_on_startup"] = bool(checked)
        save_config(config)

    def _set_busy(self, busy: bool) -> None:
        self._btn_apply.setEnabled(not busy)
        self._btn_reset.setEnabled(not busy)

    def _on_apply_clicked(self) -> None:
        if not self._current_pack:
            notification_manager.notify("Cursor Manager", "Select or create a cursor pack first.", level="warning")
            return
        self._set_busy(True)
        self._worker = _CursorWorker("apply", self._current_pack)
        self._worker.finished_result.connect(self._on_worker_finished)
        self._worker.start()

    def _on_reset_clicked(self) -> None:
        self._set_busy(True)
        self._worker = _CursorWorker("reset")
        self._worker.finished_result.connect(self._on_worker_finished)
        self._worker.start()

    def _on_worker_finished(self, result: Dict[str, object]) -> None:
        self._set_busy(False)
        status = str(result.get("status", "error"))
        msg = str(
            result.get("message")
            or f"Applied {result.get('applied_count', 0)} cursor(s) from '{result.get('pack_name', '')}'."
        )
        notification_manager.notify(
            "Cursor Manager",
            msg,
            level="notify" if status == "success" else "error",
        )
        self._refresh_all()
