from __future__ import annotations
from typing import Any
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from core.ui.widgets import style_combobox_popup


def build_extensions_tab(dlg: Any) -> QWidget:
    # Builds the Extensions Studio master-detail tab with comfortable right padding away from scrollbars
    widget: QWidget = QWidget()
    root_vbox: QVBoxLayout = QVBoxLayout(widget)
    root_vbox.setContentsMargins(6, 6, 12, 6)
    root_vbox.setSpacing(10)

    top_bar: QHBoxLayout = QHBoxLayout()
    btn_new_ext: QPushButton = QPushButton("+ Create New Extension Wizard")
    btn_new_ext.clicked.connect(dlg._open_create_extension_wizard)
    top_bar.addWidget(btn_new_ext)

    btn_reload_ext: QPushButton = QPushButton("Reload Extensions")
    btn_reload_ext.setObjectName("secondaryBtn")
    btn_reload_ext.clicked.connect(dlg._reload_extensions_now)
    top_bar.addWidget(btn_reload_ext)

    top_bar.addStretch()

    dlg.edit_new_cat = QLineEdit()
    dlg.edit_new_cat.setPlaceholderText("New category name...")
    dlg.edit_new_cat.setFixedWidth(160)
    top_bar.addWidget(dlg.edit_new_cat)

    btn_add_cat: QPushButton = QPushButton("Add Category")
    btn_add_cat.setObjectName("secondaryBtn")
    btn_add_cat.clicked.connect(dlg._add_custom_category)
    top_bar.addWidget(btn_add_cat)
    root_vbox.addLayout(top_bar)

    split_hbox: QHBoxLayout = QHBoxLayout()
    split_hbox.setSpacing(14)

    left_scroll: QScrollArea = QScrollArea()
    left_scroll.setWidgetResizable(True)
    left_scroll.setStyleSheet("background: #0b0d14; border: 1px solid rgba(255,255,255,0.08); border-radius: 8px;")
    left_scroll.viewport().setStyleSheet("background: #0b0d14; border: none;")

    dlg.ext_list_container = QWidget()
    dlg.ext_list_container.setStyleSheet("background: transparent;")
    dlg.ext_list_layout = QVBoxLayout(dlg.ext_list_container)
    dlg.ext_list_layout.setContentsMargins(8, 8, 16, 8)
    dlg.ext_list_layout.setSpacing(6)
    left_scroll.setWidget(dlg.ext_list_container)
    split_hbox.addWidget(left_scroll, 5)

    dlg.detail_frame = QFrame()
    dlg.detail_frame.setObjectName("detailFrame")
    dlg.detail_frame.setStyleSheet(
        "QFrame#detailFrame { background-color: #0b0d14; border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 8px; }"
    )
    detail_layout: QVBoxLayout = QVBoxLayout(dlg.detail_frame)
    detail_layout.setContentsMargins(14, 14, 14, 14)
    detail_layout.setSpacing(8)

    dlg.lbl_ext_title = QLabel("Select an extension")
    dlg.lbl_ext_title.setStyleSheet("color: #38bdf8; font-size: 15px; font-weight: 700; border: none;")
    detail_layout.addWidget(dlg.lbl_ext_title)

    dlg.lbl_ext_meta = QLabel("Click any extension on the left to inspect its manifest and tools.")
    dlg.lbl_ext_meta.setWordWrap(True)
    dlg.lbl_ext_meta.setStyleSheet("color: #94a3b8; font-size: 11px; border: none;")
    detail_layout.addWidget(dlg.lbl_ext_meta)

    cat_assign_row: QHBoxLayout = QHBoxLayout()
    cat_assign_row.addWidget(QLabel("Category:"))
    dlg.combo_ext_cat_assign = QComboBox()
    style_combobox_popup(dlg.combo_ext_cat_assign)
    dlg.combo_ext_cat_assign.currentTextChanged.connect(dlg._on_ext_category_changed)
    cat_assign_row.addWidget(dlg.combo_ext_cat_assign, 1)
    detail_layout.addLayout(cat_assign_row)

    lbl_tools_hdr: QLabel = QLabel("Available Tools in Extension:")
    lbl_tools_hdr.setStyleSheet("color: #cbd5e1; font-size: 12px; font-weight: 600; border: none;")
    detail_layout.addWidget(lbl_tools_hdr)

    dlg.list_ext_tools = QListWidget()
    dlg.list_ext_tools.setStyleSheet(
        "QListWidget { background: #10131c; border: 1px solid rgba(255,255,255,0.08); font-size: 11px; }"
    )
    detail_layout.addWidget(dlg.list_ext_tools, 1)

    folder_btn_row: QHBoxLayout = QHBoxLayout()
    dlg.btn_open_ext_folder = QPushButton("Open Extension Folder")
    dlg.btn_open_ext_folder.setObjectName("secondaryBtn")
    dlg.btn_open_ext_folder.clicked.connect(dlg._open_selected_ext_folder)
    folder_btn_row.addWidget(dlg.btn_open_ext_folder)

    dlg.btn_open_userdata_folder = QPushButton("Open Userdata")
    dlg.btn_open_userdata_folder.setObjectName("secondaryBtn")
    dlg.btn_open_userdata_folder.clicked.connect(dlg._open_selected_ext_userdata)
    folder_btn_row.addWidget(dlg.btn_open_userdata_folder)
    detail_layout.addLayout(folder_btn_row)

    split_hbox.addWidget(dlg.detail_frame, 6)
    root_vbox.addLayout(split_hbox, 1)
    dlg._populate_extensions_list()
    return widget
