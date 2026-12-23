from __future__ import annotations
from typing import Any, Optional
from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPainter, QPainterPath, QPaintEvent, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from core.ui.widgets.controls import style_combobox_popup


class ExtensionBannerLabel(QLabel):
    # Paints a rounded, center-cropped banner that never forces its parent layout wider
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._source_pixmap: QPixmap = QPixmap()
        self.setObjectName("extBannerLabel")
        self.setFixedHeight(110)
        self.setMinimumWidth(1)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def set_banner_path(self, asset_path: str) -> None:
        pix = QPixmap()
        if asset_path:
            icon = QIcon(asset_path)
            if not icon.isNull():
                pix = icon.pixmap(960, 240)
            if pix.isNull():
                pix = QPixmap(asset_path)
        self._source_pixmap = pix
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if self._source_pixmap.isNull():
            return
        rect = self.contentsRect()
        if rect.width() <= 0 or rect.height() <= 0:
            return
        scaled = self._source_pixmap.scaled(
            rect.width(),
            rect.height(),
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        x_off = max(0, (scaled.width() - rect.width()) // 2)
        y_off = max(0, (scaled.height() - rect.height()) // 2)
        cropped = scaled.copy(x_off, y_off, rect.width(), rect.height())

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        clip_path = QPainterPath()
        clip_path.addRoundedRect(rect.x(), rect.y(), rect.width(), rect.height(), 7, 7)
        painter.setClipPath(clip_path)
        painter.drawPixmap(rect.topLeft(), cropped)
        painter.end()


def build_extensions_tab(dlg: Any) -> QWidget:
    # Builds the Extensions Studio master-detail tab with a draggable splitter
    widget: QWidget = QWidget()
    widget.setObjectName("settingsTabPage")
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

    btn_manage_cats: QPushButton = QPushButton("Manage Categories")
    btn_manage_cats.setObjectName("secondaryBtn")
    btn_manage_cats.clicked.connect(dlg._open_category_manager_dialog)
    top_bar.addWidget(btn_manage_cats)
    root_vbox.addLayout(top_bar)

    dlg.ext_splitter = QSplitter(Qt.Orientation.Horizontal)
    dlg.ext_splitter.setObjectName("extSplitter")
    dlg.ext_splitter.setChildrenCollapsible(False)
    dlg.ext_splitter.setHandleWidth(6)

    left_pane: QWidget = QWidget()
    left_pane.setObjectName("settingsTransparentBody")
    left_pane.setMinimumWidth(220)
    left_col: QVBoxLayout = QVBoxLayout(left_pane)
    left_col.setContentsMargins(0, 0, 4, 0)
    left_col.setSpacing(6)

    dlg.edit_ext_filter = QLineEdit()
    dlg.edit_ext_filter.setPlaceholderText("Filter extensions by name, ID, category, or tool...")
    dlg.edit_ext_filter.setClearButtonEnabled(True)
    dlg.edit_ext_filter.textChanged.connect(lambda _text: dlg._populate_extensions_list())
    left_col.addWidget(dlg.edit_ext_filter)

    dlg.ext_list_scroll = QScrollArea()
    dlg.ext_list_scroll.setObjectName("settingsInsetScroll")
    dlg.ext_list_scroll.setWidgetResizable(True)
    dlg.ext_list_scroll.viewport().setObjectName("settingsInsetViewport")

    dlg.ext_list_container = QWidget()
    dlg.ext_list_container.setObjectName("settingsTransparentBody")
    dlg.ext_list_layout = QVBoxLayout(dlg.ext_list_container)
    dlg.ext_list_layout.setContentsMargins(6, 6, 12, 6)
    dlg.ext_list_layout.setSpacing(3)
    dlg.ext_list_scroll.setWidget(dlg.ext_list_container)
    left_col.addWidget(dlg.ext_list_scroll, 1)

    dlg.ext_splitter.addWidget(left_pane)

    dlg.detail_frame = QFrame()
    dlg.detail_frame.setObjectName("detailFrame")
    dlg.detail_frame.setMinimumWidth(280)
    detail_layout: QVBoxLayout = QVBoxLayout(dlg.detail_frame)
    detail_layout.setContentsMargins(14, 14, 14, 14)
    detail_layout.setSpacing(8)

    dlg.lbl_ext_banner = ExtensionBannerLabel()
    detail_layout.addWidget(dlg.lbl_ext_banner)

    title_row: QHBoxLayout = QHBoxLayout()
    title_row.setContentsMargins(0, 2, 0, 0)
    title_row.setSpacing(10)

    dlg.lbl_ext_icon = QLabel()
    dlg.lbl_ext_icon.setObjectName("extDetailIconLabel")
    dlg.lbl_ext_icon.setFixedSize(36, 36)
    dlg.lbl_ext_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
    title_row.addWidget(dlg.lbl_ext_icon)

    dlg.lbl_ext_title = QLabel("Select an extension")
    dlg.lbl_ext_title.setObjectName("detailAccentTitle")
    dlg.lbl_ext_title.setMinimumWidth(1)
    dlg.lbl_ext_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    title_row.addWidget(dlg.lbl_ext_title, 1)
    detail_layout.addLayout(title_row)

    dlg.lbl_ext_meta = QLabel("Click any extension on the left to inspect its manifest and tools.")
    dlg.lbl_ext_meta.setObjectName("hintLabel")
    dlg.lbl_ext_meta.setWordWrap(True)
    dlg.lbl_ext_meta.setMinimumWidth(1)
    detail_layout.addWidget(dlg.lbl_ext_meta)

    cat_assign_row: QHBoxLayout = QHBoxLayout()
    cat_assign_row.addWidget(QLabel("Category:"))
    dlg.combo_ext_cat_assign = QComboBox()
    style_combobox_popup(dlg.combo_ext_cat_assign)
    dlg.combo_ext_cat_assign.currentTextChanged.connect(dlg._on_ext_category_changed)
    cat_assign_row.addWidget(dlg.combo_ext_cat_assign, 1)
    detail_layout.addLayout(cat_assign_row)

    lbl_tools_hdr: QLabel = QLabel("Available Tools in Extension:")
    lbl_tools_hdr.setObjectName("sectionSubHeader")
    detail_layout.addWidget(lbl_tools_hdr)

    dlg.list_ext_tools = QListWidget()
    dlg.list_ext_tools.setObjectName("extToolsList")
    dlg.list_ext_tools.setWordWrap(True)
    dlg.list_ext_tools.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    dlg.list_ext_tools.setResizeMode(QListWidget.ResizeMode.Adjust)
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

    dlg.ext_splitter.addWidget(dlg.detail_frame)
    dlg.ext_splitter.setStretchFactor(0, 5)
    dlg.ext_splitter.setStretchFactor(1, 6)
    dlg.ext_splitter.setSizes([360, 480])

    root_vbox.addWidget(dlg.ext_splitter, 1)
    dlg._populate_extensions_list()
    return widget
