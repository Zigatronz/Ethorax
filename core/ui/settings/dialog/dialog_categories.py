from __future__ import annotations

from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.extensions_core.loader import extension_manager, get_allowed_categories
from core.notification import center_widget_on_cursor_screen, load_ethorax_icon, notification_manager
from core.theme import apply_theme
from core.ui.settings.config_store import load_settings, save_settings
from core.ui.widgets.controls import style_combobox_popup

BUILTIN_CATEGORIES: tuple[str, ...] = ("entertainment", "utility", "productivity", "system")


class CategoryManagerDialog(QDialog):
    categories_changed: Signal = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Manage Extension Categories")
        self.setWindowIcon(load_ethorax_icon())
        self.resize(820, 500)
        self.setMinimumSize(660, 420)
        self._has_centered: bool = False
        self._ext_checkboxes: Dict[str, QCheckBox] = {}
        apply_theme(self)

        self._build_ui()
        self._refresh_all()

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        if not self._has_centered:
            self._has_centered = True
            center_widget_on_cursor_screen(self)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        body = QHBoxLayout()
        body.setSpacing(12)

        # Left panel: Categories table + CRUD buttons
        left_card = QFrame()
        left_card.setProperty("ethoraxCard", True)
        left_layout = QVBoxLayout(left_card)
        left_layout.setContentsMargins(12, 12, 12, 12)
        left_layout.setSpacing(8)

        lbl_cats = QLabel("Categories")
        lbl_cats.setStyleSheet("font-weight: 700; font-size: 13px;")
        left_layout.addWidget(lbl_cats)

        self.table_categories = QTableWidget(0, 3)
        self.table_categories.setObjectName("settingsDataTable")
        self.table_categories.setHorizontalHeaderLabels(["Category", "Count", "Type"])
        self.table_categories.verticalHeader().setVisible(False)
        self.table_categories.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_categories.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table_categories.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table_categories.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table_categories.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table_categories.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table_categories.itemSelectionChanged.connect(self._update_category_button_states)
        left_layout.addWidget(self.table_categories, 1)

        cat_btns = QHBoxLayout()
        cat_btns.setSpacing(6)

        self.btn_add = QPushButton("Add")
        self.btn_add.setObjectName("secondaryBtn")
        self.btn_add.clicked.connect(self._on_add_category)
        cat_btns.addWidget(self.btn_add)

        self.btn_rename = QPushButton("Rename")
        self.btn_rename.setObjectName("secondaryBtn")
        self.btn_rename.clicked.connect(self._on_rename_category)
        cat_btns.addWidget(self.btn_rename)

        self.btn_remove = QPushButton("Remove")
        self.btn_remove.setObjectName("dangerBtn")
        self.btn_remove.clicked.connect(self._on_remove_category)
        cat_btns.addWidget(self.btn_remove)

        left_layout.addLayout(cat_btns)
        body.addWidget(left_card, 4)

        # Right panel: Extensions table with checkboxes for bulk assignment
        right_card = QFrame()
        right_card.setProperty("ethoraxCard", True)
        right_layout = QVBoxLayout(right_card)
        right_layout.setContentsMargins(12, 12, 12, 12)
        right_layout.setSpacing(8)

        ext_hdr_row = QHBoxLayout()
        lbl_exts = QLabel("Extensions")
        lbl_exts.setStyleSheet("font-weight: 700; font-size: 13px;")
        ext_hdr_row.addWidget(lbl_exts)
        ext_hdr_row.addStretch(1)

        btn_sel_all = QPushButton("Select All")
        btn_sel_all.setObjectName("secondaryBtn")
        btn_sel_all.clicked.connect(lambda: self._set_all_checkboxes(True))
        ext_hdr_row.addWidget(btn_sel_all)

        btn_clear_sel = QPushButton("Clear")
        btn_clear_sel.setObjectName("secondaryBtn")
        btn_clear_sel.clicked.connect(lambda: self._set_all_checkboxes(False))
        ext_hdr_row.addWidget(btn_clear_sel)
        right_layout.addLayout(ext_hdr_row)

        self.table_extensions = QTableWidget(0, 3)
        self.table_extensions.setObjectName("settingsDataTable")
        self.table_extensions.setHorizontalHeaderLabels(["", "Extension", "Category"])
        self.table_extensions.verticalHeader().setVisible(False)
        self.table_extensions.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_extensions.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table_extensions.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table_extensions.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table_extensions.setColumnWidth(0, 36)
        self.table_extensions.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table_extensions.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table_extensions.cellClicked.connect(self._on_extension_cell_clicked)
        right_layout.addWidget(self.table_extensions, 1)

        bulk_row = QHBoxLayout()
        bulk_row.setSpacing(8)
        bulk_row.addWidget(QLabel("Assign checked to:"))

        self.combo_target_cat = QComboBox()
        style_combobox_popup(self.combo_target_cat)
        bulk_row.addWidget(self.combo_target_cat, 1)

        self.btn_assign = QPushButton("Apply Bulk Assign")
        self.btn_assign.setObjectName("successBtn")
        self.btn_assign.clicked.connect(self._on_bulk_assign)
        bulk_row.addWidget(self.btn_assign)
        right_layout.addLayout(bulk_row)

        body.addWidget(right_card, 6)
        root.addLayout(body, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        btn_close = QPushButton("Close")
        btn_close.setObjectName("secondaryBtn")
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close)
        root.addLayout(footer)

    def _set_all_checkboxes(self, checked: bool) -> None:
        for cb in self._ext_checkboxes.values():
            cb.setChecked(checked)

    def _on_extension_cell_clicked(self, row: int, col: int) -> None:
        if col == 0:
            return
        name_item = self.table_extensions.item(row, 1)
        if name_item is None:
            return
        ext_id = str(name_item.data(Qt.ItemDataRole.UserRole) or "")
        cb = self._ext_checkboxes.get(ext_id)
        if cb is not None:
            cb.setChecked(not cb.isChecked())

    def _update_category_button_states(self) -> None:
        selected_cat = self._get_selected_category()
        is_editable = bool(selected_cat) and (selected_cat not in BUILTIN_CATEGORIES)
        self.btn_rename.setEnabled(is_editable)
        self.btn_remove.setEnabled(is_editable)

    def _refresh_all(self) -> None:
        previously_checked = {
            ext_id for ext_id, cb in self._ext_checkboxes.items() if cb.isChecked()
        }
        extension_manager.scan_extensions()
        all_exts: Dict[str, Dict[str, Any]] = extension_manager.get_all_extensions()
        cats: List[str] = get_allowed_categories()

        counts: Dict[str, int] = {}
        for manifest in all_exts.values():
            c_key = str(manifest.get("type", "utility")).strip().lower() or "utility"
            counts[c_key] = counts.get(c_key, 0) + 1

        self.table_categories.setRowCount(0)
        for row_idx, cat in enumerate(cats):
            self.table_categories.insertRow(row_idx)
            cat_item = QTableWidgetItem(cat.title())
            cat_item.setData(Qt.ItemDataRole.UserRole, cat)
            cnt_item = QTableWidgetItem(str(counts.get(cat, 0)))
            cnt_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            kind_item = QTableWidgetItem("Built-in" if cat in BUILTIN_CATEGORIES else "Custom")
            kind_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            self.table_categories.setItem(row_idx, 0, cat_item)
            self.table_categories.setItem(row_idx, 1, cnt_item)
            self.table_categories.setItem(row_idx, 2, kind_item)
            self.table_categories.setRowHeight(row_idx, 30)

        self._update_category_button_states()

        prev_target = self.combo_target_cat.currentText()
        self.combo_target_cat.blockSignals(True)
        self.combo_target_cat.clear()
        self.combo_target_cat.addItems(cats)
        if prev_target in cats:
            self.combo_target_cat.setCurrentText(prev_target)
        self.combo_target_cat.blockSignals(False)

        # Sort extensions by category first, then by display name
        sorted_exts = sorted(
            all_exts.items(),
            key=lambda kv: (
                str(kv[1].get("type", "utility")).strip().lower(),
                str(kv[1].get("name", kv[0])).strip().lower(),
            ),
        )

        self._ext_checkboxes.clear()
        self.table_extensions.setRowCount(0)
        for row_idx, (ext_id, manifest) in enumerate(sorted_exts):
            self.table_extensions.insertRow(row_idx)
            name = str(manifest.get("name", ext_id))
            cat = str(manifest.get("type", "utility")).strip().lower() or "utility"

            cb_wrap = QWidget()
            cb_wrap.setObjectName("settingsTransparentBody")
            cb_lay = QHBoxLayout(cb_wrap)
            cb_lay.setContentsMargins(0, 0, 0, 0)
            cb_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cb = QCheckBox()
            cb.setChecked(ext_id in previously_checked)
            cb_lay.addWidget(cb)
            self._ext_checkboxes[ext_id] = cb
            self.table_extensions.setCellWidget(row_idx, 0, cb_wrap)

            name_item = QTableWidgetItem(name)
            name_item.setData(Qt.ItemDataRole.UserRole, ext_id)
            cat_item = QTableWidgetItem(cat.title())

            self.table_extensions.setItem(row_idx, 1, name_item)
            self.table_extensions.setItem(row_idx, 2, cat_item)
            self.table_extensions.setRowHeight(row_idx, 30)

    def _get_selected_category(self) -> str:
        row = self.table_categories.currentRow()
        if row < 0:
            return ""
        item = self.table_categories.item(row, 0)
        if item is None:
            return ""
        return str(item.data(Qt.ItemDataRole.UserRole) or "")

    def _on_add_category(self) -> None:
        raw, ok = QInputDialog.getText(self, "Add Category", "New category name:")
        if not ok:
            return
        new_cat = raw.strip().lower()
        if not new_cat:
            return
        if new_cat in get_allowed_categories():
            notification_manager.notify("Category Exists", f"Category '{new_cat}' already exists.", level="warning")
            return
        settings = load_settings()
        custom_cats: List[str] = list(settings.get("custom_categories", []))
        if new_cat not in custom_cats:
            custom_cats.append(new_cat)
            settings["custom_categories"] = custom_cats
            save_settings(settings)
        self._refresh_all()
        self.categories_changed.emit()

    def _on_rename_category(self) -> None:
        old_cat = self._get_selected_category()
        if not old_cat:
            notification_manager.notify("Select Category", "Select a custom category to rename.", level="warning")
            return
        if old_cat in BUILTIN_CATEGORIES:
            notification_manager.notify(
                "Built-in Category",
                f"'{old_cat}' is a built-in category and cannot be renamed.",
                level="warning",
            )
            return

        raw, ok = QInputDialog.getText(self, "Rename Category", f"Rename '{old_cat}' to:", text=old_cat)
        if not ok:
            return
        new_cat = raw.strip().lower()
        if not new_cat or new_cat == old_cat:
            return
        if new_cat in get_allowed_categories():
            notification_manager.notify("Category Exists", f"Category '{new_cat}' already exists.", level="warning")
            return

        settings = load_settings()
        custom_cats: List[str] = list(settings.get("custom_categories", []))
        custom_cats = [new_cat if str(c).strip().lower() == old_cat else c for c in custom_cats]
        if new_cat not in custom_cats:
            custom_cats.append(new_cat)
        settings["custom_categories"] = custom_cats
        save_settings(settings)

        for ext_id, manifest in list(extension_manager.get_all_extensions().items()):
            if str(manifest.get("type", "")).strip().lower() == old_cat:
                extension_manager.update_extension_category(ext_id, new_cat)

        self._refresh_all()
        self.categories_changed.emit()

    def _on_remove_category(self) -> None:
        target_cat = self._get_selected_category()
        if not target_cat:
            notification_manager.notify("Select Category", "Select a custom category to remove.", level="warning")
            return
        if target_cat in BUILTIN_CATEGORIES:
            notification_manager.notify(
                "Built-in Category",
                f"'{target_cat}' is a built-in category and cannot be removed.",
                level="warning",
            )
            return

        for ext_id, manifest in list(extension_manager.get_all_extensions().items()):
            if str(manifest.get("type", "")).strip().lower() == target_cat:
                extension_manager.update_extension_category(ext_id, "utility")

        settings = load_settings()
        custom_cats: List[str] = [
            c for c in list(settings.get("custom_categories", [])) if str(c).strip().lower() != target_cat
        ]
        settings["custom_categories"] = custom_cats
        save_settings(settings)

        self._refresh_all()
        self.categories_changed.emit()

    def _on_bulk_assign(self) -> None:
        checked_ids = [ext_id for ext_id, cb in self._ext_checkboxes.items() if cb.isChecked()]
        if not checked_ids:
            notification_manager.notify("No Selection", "Check one or more extensions first.", level="warning")
            return
        target_cat = self.combo_target_cat.currentText().strip().lower()
        if not target_cat:
            return
        updated = 0
        for ext_id in checked_ids:
            if extension_manager.update_extension_category(ext_id, target_cat):
                updated += 1
        notification_manager.notify(
            "Categories Updated",
            f"Assigned {updated} extension(s) to '{target_cat}'.",
            level="notify",
        )
        self._set_all_checkboxes(False)
        self._refresh_all()
        self.categories_changed.emit()
