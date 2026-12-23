from __future__ import annotations
from typing import List, Optional
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget
from core.theme import get_colors


class CodeBlockWidget(QFrame):
    # Collapsible fenced code block card with Copy button and default 5-line collapsed preview
    size_changed: Signal = Signal()

    def __init__(
        self,
        code_text: str,
        language: str = "",
        collapsed_lines: int = 5,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._full_code: str = str(code_text or "").rstrip("\n")
        self._language: str = str(language or "").strip() or "code"
        self._collapsed_lines: int = max(1, int(collapsed_lines or 5))
        lines: List[str] = self._full_code.splitlines()
        self._line_count: int = len(lines)
        self._is_collapsible: bool = self._line_count > self._collapsed_lines
        self._is_expanded: bool = False

        self.setObjectName("codeSnippetCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        layout: QVBoxLayout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._hdr: QFrame = QFrame(self)
        self._hdr.setObjectName("codeSnippetHdr")
        hdr_row: QHBoxLayout = QHBoxLayout(self._hdr)
        hdr_row.setContentsMargins(10, 5, 8, 5)
        hdr_row.setSpacing(8)

        line_word: str = "line" if self._line_count == 1 else "lines"
        self._lang_lbl: QLabel = QLabel(f"{self._language}  ·  {self._line_count} {line_word}", self._hdr)
        hdr_row.addWidget(self._lang_lbl)
        hdr_row.addStretch()

        self._btn_toggle: QPushButton = QPushButton("", self._hdr)
        self._btn_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_toggle.clicked.connect(self._toggle_expand)
        self._btn_toggle.setVisible(self._is_collapsible)
        hdr_row.addWidget(self._btn_toggle)

        self._btn_copy: QPushButton = QPushButton("Copy", self._hdr)
        self._btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_copy.clicked.connect(self._copy_code)
        hdr_row.addWidget(self._btn_copy)
        layout.addWidget(self._hdr)

        self._code_lbl: QLabel = QLabel(self)
        self._code_lbl.setWordWrap(False)
        self._code_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._code_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self._code_lbl)

        self._sync_code_text()
        self.refresh_theme()

    def _sync_code_text(self) -> None:
        lines: List[str] = self._full_code.splitlines()
        if self._is_collapsible and not self._is_expanded:
            hidden_cnt: int = max(0, len(lines) - self._collapsed_lines)
            preview: str = "\n".join(lines[: self._collapsed_lines])
            self._code_lbl.setText(preview)
            self._btn_toggle.setText(f"▸ Expand (+{hidden_cnt} lines)")
        else:
            self._code_lbl.setText(self._full_code)
            if self._is_collapsible:
                self._btn_toggle.setText(f"▾ Collapse (top {self._collapsed_lines})")
        self._code_lbl.adjustSize()
        self.updateGeometry()
        self.size_changed.emit()

    def _toggle_expand(self) -> None:
        if not self._is_collapsible:
            return
        self._is_expanded = not self._is_expanded
        self._sync_code_text()

    def _copy_code(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._full_code)
        self._btn_copy.setText("Copied!")
        QTimer.singleShot(1400, self._restore_copy_label)

    def _restore_copy_label(self) -> None:
        try:
            self._btn_copy.setText("Copy")
        except RuntimeError:
            return

    def refresh_theme(self) -> None:
        from core.theme import get_colors

        c = get_colors()
        self.setStyleSheet(
            f"""
            QFrame#codeSnippetCard {{
                background-color: {c['bg_canvas']};
                border: 1px solid {c['border']};
                border-radius: 8px;
            }}
            QFrame#codeSnippetHdr {{
                background-color: {c['bg_surface']};
                border-bottom: 1px solid {c['border_subtle']};
                border-top-left-radius: 8px;
                border-top-right-radius: 8px;
            }}
            """
        )
        self._lang_lbl.setStyleSheet(
            f"color: {c['text_secondary']}; font-family: monospace; font-size: 11px; font-weight: 700; background: transparent; border: none;"
        )
        btn_style: str = (
            f"QPushButton {{ background-color: {c['bg_elevated']}; color: {c['text_primary']}; "
            f"border: 1px solid {c['border']}; border-radius: 5px; padding: 2px 8px; font-size: 10px; font-weight: 600; }}"
            f"QPushButton:hover {{ background-color: {c['accent_muted']}; border-color: {c['accent']}; }}"
        )
        self._btn_copy.setStyleSheet(btn_style)
        self._btn_toggle.setStyleSheet(btn_style)
        self._code_lbl.setStyleSheet(
            f"color: {c['text_primary']}; font-family: monospace; font-size: 12px; "
            "background: transparent; border: none; padding: 8px 10px;"
        )
