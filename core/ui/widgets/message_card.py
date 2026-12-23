from __future__ import annotations
from typing import Optional
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget
from core.theme import get_colors


class CollapsibleMessageCard(QFrame):
    # Expandable message bubble used for system prompts, memory notices, and tool outputs
    def __init__(
        self,
        role_tag: str,
        summary_title: str,
        full_content: str,
        accent_color: str = "accent",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._is_expanded: bool = False
        self._summary_title: str = summary_title
        self._accent_color: str = accent_color or "accent"

        self.setObjectName("collapsibleCard")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        layout: QVBoxLayout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(6)

        top_row: QHBoxLayout = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)

        self.tag_lbl: QLabel = QLabel(role_tag.upper())
        top_row.addWidget(self.tag_lbl)

        escaped_title: str = self._summary_title.replace("&", "&&")
        self.btn_toggle: QPushButton = QPushButton(f"▸ {escaped_title} (Click to expand)")
        self.btn_toggle.setMinimumWidth(0)
        self.btn_toggle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.btn_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle.clicked.connect(self._toggle_expand)
        top_row.addWidget(self.btn_toggle, 1)

        layout.addLayout(top_row)

        self.body_lbl: QLabel = QLabel(full_content)
        self.body_lbl.setMinimumWidth(0)
        self.body_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.body_lbl.setWordWrap(True)
        self.body_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body_lbl.setVisible(False)
        layout.addWidget(self.body_lbl)

        self.refresh_theme()

    def refresh_theme(self) -> None:
        from core.theme import color_with_alpha, get_colors

        c = get_colors()
        raw_acc: str = str(self._accent_color or "accent").strip()
        if raw_acc.lower() in ("accent", "#38bdf8"):
            resolved_accent: str = c["accent"]
        elif raw_acc.lower() in ("success", "#10b981"):
            resolved_accent = c["success"]
        elif raw_acc.lower() in ("text_muted", "#94a3b8"):
            resolved_accent = c["text_muted"]
        else:
            resolved_accent = c.get(raw_acc, raw_acc)

        self.setStyleSheet(
            f"""
            QFrame#collapsibleCard {{
                background-color: {color_with_alpha(c['bg_tool_bubble'], 0.78)};
                border: 1px dashed {color_with_alpha(resolved_accent, 0.38)};
                border-radius: 10px;
            }}
            """
        )
        self.tag_lbl.setStyleSheet(
            f"background-color: {color_with_alpha(resolved_accent, 0.16)}; color: {resolved_accent}; "
            "border-radius: 4px; padding: 2px 6px; font-size: 9px; font-weight: 700; font-family: monospace; border: none;"
        )
        self.btn_toggle.setStyleSheet(
            f"""
            QPushButton {{
                text-align: left;
                background: transparent;
                color: {c['text_secondary']};
                font-size: 11px;
                font-weight: 600;
                border: none;
                padding: 0;
            }}
            QPushButton:hover {{
                color: {c['text_primary']};
            }}
            """
        )
        self.body_lbl.setStyleSheet(
            f"color: {c['text_primary']}; font-size: 11px; font-family: monospace; "
            f"background-color: {color_with_alpha(c['bg_canvas'], 0.78)}; "
            f"border: 1px solid {c['border_subtle']}; border-radius: 6px; padding: 8px;"
        )

    def _toggle_expand(self) -> None:
        # Toggles visibility of the full system or tool payload
        self._is_expanded = not self._is_expanded
        self.body_lbl.setVisible(self._is_expanded)
        escaped_title: str = self._summary_title.replace("&", "&&")
        if self._is_expanded:
            self.btn_toggle.setText(f"▾ {escaped_title} (Click to collapse)")
        else:
            self.btn_toggle.setText(f"▸ {escaped_title} (Click to expand)")
