from __future__ import annotations
from pathlib import Path
from typing import List, Optional, Set
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QMimeData, Qt, Signal
from PySide6.QtGui import QImage, QKeyEvent, QKeySequence, QResizeEvent, QTextOption
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from core.theme import color_with_alpha, get_colors
from core.ui.widgets.controls import clear_layout


# Supported image extensions for chat attach, paste, and drag-and-drop
SUPPORTED_IMAGE_SUFFIXES: Set[str] = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}

# Supported PDF document extensions for chat attach, paste, and drag-and-drop
SUPPORTED_PDF_SUFFIXES: Set[str] = {".pdf"}

# Supported code, markup, config, and plain-text extensions for chat attach, paste, and drag-and-drop
SUPPORTED_CODE_SUFFIXES: Set[str] = {
    ".py",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".html",
    ".htm",
    ".css",
    ".scss",
    ".less",
    ".cs",
    ".java",
    ".c",
    ".cpp",
    ".cc",
    ".h",
    ".hpp",
    ".go",
    ".rs",
    ".rb",
    ".php",
    ".swift",
    ".kt",
    ".kts",
    ".sql",
    ".sh",
    ".bash",
    ".zsh",
    ".bat",
    ".cmd",
    ".ps1",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".conf",
    ".xml",
    ".md",
    ".markdown",
    ".txt",
    ".log",
    ".csv",
    ".env",
    ".r",
    ".lua",
}


class ChatPromptInput(QPlainTextEdit):
    # Auto-sizing multi-line wrapping prompt input (Enter submits, Shift+Enter inserts newline, Ctrl+V intercepts media)
    returnPressed: Signal = Signal()
    image_pasted: Signal = Signal(bytes, str)
    image_files_pasted: Signal = Signal(list)
    pdf_files_pasted: Signal = Signal(list)
    code_files_pasted: Signal = Signal(list)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._min_box_height: int = 44
        self._max_box_height: int = 128
        self.setObjectName("chatPromptInput")
        self.setTabChangesFocus(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(0.0)
        self.setFixedHeight(self._min_box_height)
        self.textChanged.connect(self._adjust_height)

    def text(self) -> str:
        return self.toPlainText()

    def setText(self, value: str) -> None:
        self.setPlainText(str(value or ""))
        self._adjust_height()

    def clear(self) -> None:
        super().clear()
        self._adjust_height()

    def _adjust_height(self) -> None:
        # Keeps height strictly equal to + and Run buttons (44px) when empty or 1 line, expanding only on 2+ visual lines
        raw_text: str = self.toPlainText()
        if not raw_text:
            self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            if self.height() != self._min_box_height:
                self.setFixedHeight(self._min_box_height)
            return

        doc = self.document()
        vp_w: int = self.viewport().width() if self.viewport() is not None else 0
        if vp_w > 20:
            doc.setTextWidth(float(vp_w))

        visual_lines: int = 0
        block = doc.begin()
        while block.isValid():
            b_layout = block.layout()
            b_lines: int = b_layout.lineCount() if b_layout is not None else 0
            visual_lines += max(1, b_lines)
            block = block.next()

        if visual_lines <= 1:
            self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            if self.height() != self._min_box_height:
                self.setFixedHeight(self._min_box_height)
            return

        line_h: int = max(18, self.fontMetrics().lineSpacing())
        desired_h: int = self._min_box_height + ((visual_lines - 1) * line_h)
        clamped_h: int = min(self._max_box_height, desired_h)

        if desired_h > self._max_box_height:
            self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        else:
            self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        if self.height() != clamped_h:
            self.setFixedHeight(clamped_h)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._adjust_height()

    def insertFromMimeData(self, source: Optional[QMimeData]) -> None:
        if source is not None and source.hasText():
            self.insertPlainText(source.text())
            return
        super().insertFromMimeData(source)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.matches(QKeySequence.StandardKey.Paste):
            if self._try_handle_clipboard_attachments():
                return

        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
                return
            event.accept()
            self.returnPressed.emit()
            return

        super().keyPressEvent(event)

    def _try_handle_clipboard_attachments(self) -> bool:
        clipboard = QApplication.clipboard()
        if clipboard is None:
            return False
        mime = clipboard.mimeData()
        if mime is None:
            return False

        # Check copied local image, PDF, and code/text file URLs first
        if mime.hasUrls():
            img_paths: List[str] = []
            pdf_paths: List[str] = []
            code_paths: List[str] = []
            for url in mime.urls():
                if url.isLocalFile():
                    local_path: str = url.toLocalFile()
                    suffix: str = Path(local_path).suffix.lower()
                    if suffix in SUPPORTED_IMAGE_SUFFIXES:
                        img_paths.append(local_path)
                    elif suffix in SUPPORTED_PDF_SUFFIXES:
                        pdf_paths.append(local_path)
                    elif suffix in SUPPORTED_CODE_SUFFIXES:
                        code_paths.append(local_path)
            handled: bool = False
            if img_paths:
                self.image_files_pasted.emit(img_paths)
                handled = True
            if pdf_paths:
                self.pdf_files_pasted.emit(pdf_paths)
                handled = True
            if code_paths:
                self.code_files_pasted.emit(code_paths)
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
    # Default-collapsed responsive active tools bar rendered right after a submitted user prompt
    def __init__(self, tool_names: List[str], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._tool_names: List[str] = self._normalize_tool_names(tool_names)
        self._is_expanded: bool = False
        self._last_layout_width: int = -1

        self.setObjectName("activeToolsBar")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        outer: QVBoxLayout = QVBoxLayout(self)
        outer.setContentsMargins(10, 5, 10, 5)
        outer.setSpacing(6)

        self.btn_toggle: QPushButton = QPushButton()
        self.btn_toggle.setMinimumWidth(0)
        self.btn_toggle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.btn_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle.clicked.connect(self._toggle_expand)
        outer.addWidget(self.btn_toggle)

        self.chips_container: QWidget = QWidget()
        self.chips_container.setStyleSheet("background: transparent;")
        self.chips_container.setVisible(False)
        self.chips_layout: QVBoxLayout = QVBoxLayout(self.chips_container)
        self.chips_layout.setContentsMargins(0, 2, 0, 2)
        self.chips_layout.setSpacing(5)
        outer.addWidget(self.chips_container)

        self.refresh_theme()
        self._sync_header()

    def refresh_theme(self) -> None:
        c = get_colors()
        self.setStyleSheet(
            f"""
            QFrame#activeToolsBar {{
                background-color: {color_with_alpha(c['bg_card'], 0.72)};
                border: 1px solid {color_with_alpha(c['accent'], 0.28)};
                border-radius: 8px;
            }}
            """
        )
        self.btn_toggle.setStyleSheet(
            f"""
            QPushButton {{
                text-align: left;
                background: transparent;
                color: {c['accent']};
                font-size: 11px;
                font-weight: 600;
                font-family: monospace;
                border: none;
                padding: 1px 0;
            }}
            QPushButton:hover {{
                color: {c['accent_bright']};
            }}
            """
        )
        self._rebuild_chips()

    @staticmethod
    def _normalize_tool_names(tool_names: List[str]) -> List[str]:
        if isinstance(tool_names, str):
            cleaned: str = tool_names.strip()
            return [cleaned] if cleaned else []
        if isinstance(tool_names, (list, tuple, set)):
            return [str(t).strip() for t in tool_names if str(t).strip()]
        return []

    def set_tools(self, tool_names: List[str]) -> None:
        self._tool_names = self._normalize_tool_names(tool_names)
        self._last_layout_width = -1
        self._rebuild_chips()
        self._sync_header()

    def _sync_header(self) -> None:
        arrow: str = "▾" if self._is_expanded else "▸"
        count: int = len(self._tool_names)
        if count == 0:
            self.btn_toggle.setText(f"{arrow} Active Tools (0 — Direct LLM)")
        else:
            self.btn_toggle.setText(f"{arrow} Active Tools ({count})")

    def _build_chip_label(self, t_name: str, max_chip_w: int) -> QLabel:
        c = get_colors()
        chip: QLabel = QLabel(t_name, self.chips_container)
        chip.setMaximumWidth(max(90, max_chip_w))
        chip.setToolTip(t_name)
        chip.setStyleSheet(
            f"background-color: {c['accent_muted']}; color: {c['accent_bright']}; "
            f"border: 1px solid {color_with_alpha(c['accent'], 0.36)}; border-radius: 5px; "
            "padding: 2px 7px; font-size: 10px; font-weight: 600; font-family: monospace;"
        )
        return chip

    def _rebuild_chips(self) -> None:
        clear_layout(self.chips_layout)
        if not self._tool_names:
            c = get_colors()
            empty_lbl: QLabel = QLabel("No tools injected for this turn.", self.chips_container)
            empty_lbl.setStyleSheet(
                f"color: {c['text_muted']}; font-size: 10px; font-style: italic; background: transparent; border: none;"
            )
            self.chips_layout.addWidget(empty_lbl)
            return

        avail_w: int = self.chips_container.width()
        if avail_w <= 40:
            avail_w = max(260, self.width() - 24)
        avail_w = max(180, avail_w)

        spacing_h: int = 6
        current_row: Optional[QHBoxLayout] = None
        current_row_w: int = 0

        for t_name in self._tool_names:
            chip: QLabel = self._build_chip_label(t_name, avail_w)
            chip_w: int = max(48, chip.sizeHint().width())
            if current_row is None or (current_row_w > 0 and current_row_w + spacing_h + chip_w > avail_w):
                if current_row is not None:
                    current_row.addStretch()
                current_row = QHBoxLayout()
                current_row.setContentsMargins(0, 0, 0, 0)
                current_row.setSpacing(spacing_h)
                self.chips_layout.addLayout(current_row)
                current_row_w = 0
            current_row.addWidget(chip)
            current_row_w += (spacing_h if current_row_w > 0 else 0) + chip_w

        if current_row is not None:
            current_row.addStretch()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        new_w: int = max(0, self.width() - 24)
        if self._is_expanded and abs(new_w - self._last_layout_width) >= 12:
            self._last_layout_width = new_w
            self._rebuild_chips()

    def _toggle_expand(self) -> None:
        self._is_expanded = not self._is_expanded
        self.chips_container.setVisible(self._is_expanded)
        if self._is_expanded:
            self._last_layout_width = max(0, self.width() - 24)
            self._rebuild_chips()
        self._sync_header()
