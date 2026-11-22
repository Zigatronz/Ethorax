from __future__ import annotations
from typing import Any, Dict, List, Optional
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from core.notification import (
    MODERN_SCROLLBAR_QSS,
    center_widget_on_cursor_screen,
    load_ethorax_icon,
    notification_manager,
)


class MemoryEditorDialog(QDialog):
    # Clean dark-themed modal form for adding or editing a two-tier Long-Term Memory entry
    def __init__(
        self,
        existing_memory: Optional[Dict[str, Any]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowIcon(load_ethorax_icon())
        self.setWindowTitle("Edit Memory" if existing_memory else "Add Long-Term Memory")
        self.resize(520, 400)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.result_payload: Optional[Dict[str, Any]] = None

        self.setStyleSheet(
            f"""
            QDialog {{
                background-color: #10131c;
                color: #e2e8f0;
                font-family: 'Segoe UI', system-ui, sans-serif;
            }}
            QLabel {{
                color: #cbd5e1;
                background: transparent;
                border: none;
                font-size: 12px;
            }}
            QLineEdit, QTextEdit {{
                background-color: #0b0d13;
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 6px;
                color: #f8fafc;
                padding: 7px 10px;
                font-size: 12px;
            }}
            QLineEdit:focus, QTextEdit:focus {{
                border: 1px solid #38bdf8;
            }}
            QPushButton {{
                background-color: #0284c7;
                color: #ffffff;
                border: none;
                border-radius: 6px;
                padding: 7px 14px;
                font-weight: 600;
                font-size: 12px;
            }}
            QPushButton#secondaryBtn {{
                background-color: #1e293b;
                color: #cbd5e1;
                border: 1px solid rgba(255, 255, 255, 0.12);
            }}
            {MODERN_SCROLLBAR_QSS}
            """
        )

        layout: QVBoxLayout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        sum_hdr_row: QHBoxLayout = QHBoxLayout()
        sum_hdr_row.addWidget(QLabel("Short Summary (Tier-1 Index, max 100 chars):"))
        sum_hdr_row.addStretch()
        self.lbl_sum_count: QLabel = QLabel("0/100")
        self.lbl_sum_count.setStyleSheet("color: #94a3b8; font-size: 11px; font-family: monospace;")
        sum_hdr_row.addWidget(self.lbl_sum_count)
        layout.addLayout(sum_hdr_row)

        self.edit_summary: QLineEdit = QLineEdit()
        self.edit_summary.setMaxLength(100)
        self.edit_summary.setPlaceholderText("e.g., Zigatronz has 2 cats (one black, one white)")
        self.edit_summary.textChanged.connect(lambda txt: self.lbl_sum_count.setText(f"{len(txt)}/100"))
        layout.addWidget(self.edit_summary)

        layout.addWidget(QLabel("Full Details (Tier-2 Body, injected on recall):"))
        self.edit_content: QTextEdit = QTextEdit()
        self.edit_content.setPlaceholderText(
            "Detailed third-person fact sheet loaded only when this memory matches a conversation..."
        )
        layout.addWidget(self.edit_content, 1)

        layout.addWidget(QLabel("Tags (comma-separated):"))
        self.edit_tags: QLineEdit = QLineEdit()
        self.edit_tags.setPlaceholderText("e.g., pets, personal, preferences")
        layout.addWidget(self.edit_tags)

        btn_row: QHBoxLayout = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel: QPushButton = QPushButton("Cancel")
        btn_cancel.setObjectName("secondaryBtn")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)
        btn_save: QPushButton = QPushButton("Save Memory")
        btn_save.clicked.connect(self._on_save)
        btn_row.addWidget(btn_save)
        layout.addLayout(btn_row)

        if existing_memory:
            self.edit_summary.setText(str(existing_memory.get("summary", "")))
            self.edit_content.setPlainText(str(existing_memory.get("content", "")))
            self.edit_tags.setText(", ".join(existing_memory.get("tags", [])))

    def _on_save(self) -> None:
        summary: str = self.edit_summary.text().strip()
        content: str = self.edit_content.toPlainText().strip()
        tags: List[str] = [t.strip() for t in self.edit_tags.text().split(",") if t.strip()]
        if not summary:
            notification_manager.notify("Invalid Memory", "Short Summary is required.", level="warning")
            return
        self.result_payload = {
            "summary": summary,
            "content": content or summary,
            "tags": tags,
        }
        self.accept()

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        center_widget_on_cursor_screen(self)