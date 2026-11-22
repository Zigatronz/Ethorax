from __future__ import annotations
from pathlib import Path
from typing import List, Optional, Set
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt, Signal
from PySide6.QtGui import QImage, QKeyEvent, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from core.ui.widgets import clear_layout


# Supported image extensions for chat attach, paste, and drag-and-drop
SUPPORTED_IMAGE_SUFFIXES: Set[str] = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}

# Supported PDF document extensions for chat attach, paste, and drag-and-drop
SUPPORTED_PDF_SUFFIXES: Set[str] = {".pdf"}


class ChatPromptInput(QLineEdit):
    # QLineEdit subclass that intercepts Ctrl+V clipboard images, image file URLs, and PDF file URLs
    image_pasted: Signal = Signal(bytes, str)
    image_files_pasted: Signal = Signal(list)
    pdf_files_pasted: Signal = Signal(list)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.matches(QKeySequence.StandardKey.Paste):
            if self._try_handle_clipboard_attachments():
                return
        super().keyPressEvent(event)

    def _try_handle_clipboard_attachments(self) -> bool:
        clipboard = QApplication.clipboard()
        if clipboard is None:
            return False
        mime = clipboard.mimeData()
        if mime is None:
            return False

        # Check copied local image and PDF file URLs first
        if mime.hasUrls():
            img_paths: List[str] = []
            pdf_paths: List[str] = []
            for url in mime.urls():
                if url.isLocalFile():
                    local_path: str = url.toLocalFile()
                    suffix: str = Path(local_path).suffix.lower()
                    if suffix in SUPPORTED_IMAGE_SUFFIXES:
                        img_paths.append(local_path)
                    elif suffix in SUPPORTED_PDF_SUFFIXES:
                        pdf_paths.append(local_path)
            handled: bool = False
            if img_paths:
                self.image_files_pasted.emit(img_paths)
                handled = True
            if pdf_paths:
                self.pdf_files_pasted.emit(pdf_paths)
                handled = True
            if handled:
                return True

        # Check raw bitmap image in clipboard (screenshots, browser copy-image)
        if mime.hasImage():
            qimg: QImage = clipboard.image()
            if not qimg.isNull():
                byte_arr: QByteArray = QByteArray()
                buf: QBuffer = QBuffer(byte_arr)
                buf.open(QIODevice.OpenModeFlag.WriteOnly)
                qimg.save(buf, "PNG")
                buf.close()
                raw_bytes: bytes = bytes(byte_arr.data())
                if raw_bytes:
                    self.image_pasted.emit(raw_bytes, "png")
                    return True
        return False


class ActiveToolsBar(QFrame):
    # Default-collapsed horizontal active tools bar rendered right after a submitted user prompt
    def __init__(self, tool_names: List[str], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._tool_names: List[str] = self._normalize_tool_names(tool_names)
        self._is_expanded: bool = False

        self.setObjectName("activeToolsBar")
        self.setStyleSheet(
            """
            QFrame#activeToolsBar {
                background-color: rgba(15, 23, 42, 0.52);
                border: 1px solid rgba(56, 189, 248, 0.22);
                border-radius: 8px;
            }
            """
        )

        outer: QVBoxLayout = QVBoxLayout(self)
        outer.setContentsMargins(10, 5, 10, 5)
        outer.setSpacing(6)

        self.btn_toggle: QPushButton = QPushButton()
        self.btn_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle.setStyleSheet(
            """
            QPushButton {
                text-align: left;
                background: transparent;
                color: #7dd3fc;
                font-size: 11px;
                font-weight: 600;
                font-family: monospace;
                border: none;
                padding: 1px 0;
            }
            QPushButton:hover {
                color: #e0f2fe;
            }
            """
        )
        self.btn_toggle.clicked.connect(self._toggle_expand)
        outer.addWidget(self.btn_toggle)

        self.chips_container: QWidget = QWidget()
        self.chips_container.setStyleSheet("background: transparent;")
        self.chips_container.setVisible(False)
        self.chips_grid: QGridLayout = QGridLayout(self.chips_container)
        self.chips_grid.setContentsMargins(0, 2, 0, 2)
        self.chips_grid.setHorizontalSpacing(6)
        self.chips_grid.setVerticalSpacing(5)
        outer.addWidget(self.chips_container)

        self._rebuild_chips()
        self._sync_header()

    @staticmethod
    def _normalize_tool_names(tool_names: List[str]) -> List[str]:
        # Ensures tool names are always a clean list of non-empty strings (never split character-by-character)
        if isinstance(tool_names, str):
            cleaned: str = tool_names.strip()
            return [cleaned] if cleaned else []
        if isinstance(tool_names, (list, tuple, set)):
            return [str(t).strip() for t in tool_names if str(t).strip()]
        return []

    def set_tools(self, tool_names: List[str]) -> None:
        # Updates active tool pills dynamically (e.g. when analyze_image or read_pdf is auto-attached)
        self._tool_names = self._normalize_tool_names(tool_names)
        self._rebuild_chips()
        self._sync_header()

    def _sync_header(self) -> None:
        arrow: str = "▾" if self._is_expanded else "▸"
        count: int = len(self._tool_names)
        if count == 0:
            self.btn_toggle.setText(f"{arrow} Active Tools (0 — Direct LLM)")
        else:
            self.btn_toggle.setText(f"{arrow} Active Tools ({count})")

    def _rebuild_chips(self) -> None:
        clear_layout(self.chips_grid)
        if not self._tool_names:
            empty_lbl: QLabel = QLabel("No tools injected for this turn.")
            empty_lbl.setStyleSheet("color: #64748b; font-size: 10px; font-style: italic; background: transparent;")
            self.chips_grid.addWidget(empty_lbl, 0, 0)
            return

        # Arrange tool chips horizontally across compact rows (4 per row)
        cols_per_row: int = 4
        for idx, t_name in enumerate(self._tool_names):
            chip: QLabel = QLabel(t_name)
            chip.setStyleSheet(
                "background-color: rgba(14, 165, 233, 0.16); color: #7dd3fc; "
                "border: 1px solid rgba(56, 189, 248, 0.35); border-radius: 5px; "
                "padding: 2px 7px; font-size: 10px; font-weight: 600; font-family: monospace;"
            )
            row_i: int = idx // cols_per_row
            col_i: int = idx % cols_per_row
            self.chips_grid.addWidget(chip, row_i, col_i, Qt.AlignmentFlag.AlignLeft)
        self.chips_grid.setColumnStretch(cols_per_row, 1)

    def _toggle_expand(self) -> None:
        self._is_expanded = not self._is_expanded
        self.chips_container.setVisible(self._is_expanded)
        self._sync_header()
