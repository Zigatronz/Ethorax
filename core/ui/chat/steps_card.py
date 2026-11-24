from __future__ import annotations
from typing import Dict, List, Optional
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


class AIStepsCard(QFrame):
    # Expandable AI thinking/ReAct/Deep Research card: auto-expands while working, auto-collapses on final reply
    def __init__(
        self,
        steps: Optional[List[Dict[str, str]]] = None,
        working: bool = True,
        initially_expanded: bool = True,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._steps: List[Dict[str, str]] = []
        self._working: bool = working
        self._is_expanded: bool = initially_expanded

        self.setObjectName("aiStepsCard")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._apply_card_style()

        outer: QVBoxLayout = QVBoxLayout(self)
        outer.setContentsMargins(12, 8, 12, 8)
        outer.setSpacing(6)

        hdr_row: QHBoxLayout = QHBoxLayout()
        hdr_row.setContentsMargins(0, 0, 0, 0)
        hdr_row.setSpacing(8)

        self.badge_lbl: QLabel = QLabel("AI STEPS")
        self.badge_lbl.setStyleSheet(
            "background-color: rgba(168, 85, 247, 0.18); color: #c084fc; "
            "border-radius: 4px; padding: 2px 6px; font-size: 9px; font-weight: 700; font-family: monospace;"
        )
        hdr_row.addWidget(self.badge_lbl)

        self.btn_toggle: QPushButton = QPushButton()
        self.btn_toggle.setMinimumWidth(0)
        self.btn_toggle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.btn_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle.setStyleSheet(
            """
            QPushButton {
                text-align: left;
                background: transparent;
                color: #cbd5e1;
                font-size: 11px;
                font-weight: 600;
                border: none;
                padding: 0;
            }
            QPushButton:hover {
                color: #f8fafc;
            }
            """
        )
        self.btn_toggle.clicked.connect(self._toggle_expand)
        hdr_row.addWidget(self.btn_toggle, 1)
        outer.addLayout(hdr_row)

        self.steps_container: QWidget = QWidget()
        self.steps_container.setStyleSheet("background: transparent;")
        self.steps_layout: QVBoxLayout = QVBoxLayout(self.steps_container)
        self.steps_layout.setContentsMargins(0, 2, 0, 0)
        self.steps_layout.setSpacing(5)
        self.steps_container.setVisible(self._is_expanded)
        outer.addWidget(self.steps_container)

        for st in (steps or []):
            self.add_step(str(st.get("title", "Step")), str(st.get("detail", "")))
        self._sync_header()

    def _apply_card_style(self) -> None:
        border_col: str = "rgba(168, 85, 247, 0.50)" if self._working else "rgba(148, 163, 184, 0.28)"
        bg_col: str = "rgba(30, 22, 52, 0.58)" if self._working else "rgba(15, 23, 42, 0.62)"
        self.setStyleSheet(
            f"""
            QFrame#aiStepsCard {{
                background-color: {bg_col};
                border: 1px solid {border_col};
                border-radius: 10px;
            }}
            """
        )

    def _logical_step_count(self) -> int:
        # Counts each Tool Call + matching Tool Output pair as 1 logical ReAct step
        logical: int = 0
        prev_was_tool_call: bool = False
        for item in self._steps:
            title: str = str(item.get("title", "")).strip()
            if title.startswith("✓ Tool Output:"):
                if prev_was_tool_call:
                    prev_was_tool_call = False
                    continue
            logical += 1
            prev_was_tool_call = title.startswith("⚙ Tool Call:")
        return logical

    def _sync_header(self) -> None:
        arrow: str = "▾" if self._is_expanded else "▸"
        count: int = self._logical_step_count()
        step_word: str = "step" if count == 1 else "steps"
        if self._working:
            self.btn_toggle.setText(f"{arrow} AI Thinking & Steps — Working... ({count} {step_word})")
        else:
            action_hint: str = "Click to collapse" if self._is_expanded else "Click to inspect"
            self.btn_toggle.setText(f"{arrow} AI Thinking & Steps ({count} {step_word} · {action_hint})")

    def add_step(self, title: str, detail: str = "") -> None:
        clean_title: str = str(title or "Step").strip()
        clean_detail: str = str(detail or "").strip()
        self._steps.append({"title": clean_title, "detail": clean_detail})

        row_frame: QFrame = QFrame()
        row_frame.setStyleSheet(
            "QFrame { background-color: rgba(2, 6, 23, 0.50); border: 1px solid rgba(255, 255, 255, 0.06); "
            "border-radius: 6px; }"
        )
        r_layout: QVBoxLayout = QVBoxLayout(row_frame)
        r_layout.setContentsMargins(8, 5, 8, 5)
        r_layout.setSpacing(3)

        t_lbl: QLabel = QLabel(clean_title)
        t_lbl.setMinimumWidth(0)
        t_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        t_lbl.setWordWrap(True)
        t_lbl.setStyleSheet(
            "color: #e2e8f0; font-size: 11px; font-weight: 700; background: transparent; border: none;"
        )
        r_layout.addWidget(t_lbl)

        if clean_detail:
            display_detail: str = clean_detail if len(clean_detail) <= 1200 else clean_detail[:1197] + "..."
            d_lbl: QLabel = QLabel(display_detail)
            d_lbl.setMinimumWidth(0)
            d_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            d_lbl.setWordWrap(True)
            d_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            d_lbl.setStyleSheet(
                "color: #94a3b8; font-size: 10px; font-family: monospace; background: transparent; border: none;"
            )
            r_layout.addWidget(d_lbl)

        self.steps_layout.addWidget(row_frame)
        self._sync_header()

    def set_expanded(self, expanded: bool) -> None:
        self._is_expanded = bool(expanded)
        self.steps_container.setVisible(self._is_expanded)
        self._sync_header()

    def mark_finished(self, auto_collapse: bool = True) -> None:
        # Transitions card from working to completed and auto-collapses when final reply begins
        self._working = False
        self._apply_card_style()
        if auto_collapse:
            self.set_expanded(False)
        else:
            self._sync_header()

    def get_steps(self) -> List[Dict[str, str]]:
        return [dict(item) for item in self._steps]

    def _toggle_expand(self) -> None:
        self.set_expanded(not self._is_expanded)
