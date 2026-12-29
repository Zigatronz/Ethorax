from __future__ import annotations
from typing import Dict, List, Optional
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QPlainTextEdit,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from core.theme import color_with_alpha, get_colors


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

        outer: QVBoxLayout = QVBoxLayout(self)
        outer.setContentsMargins(12, 8, 12, 8)
        outer.setSpacing(6)

        hdr_row: QHBoxLayout = QHBoxLayout()
        hdr_row.setContentsMargins(0, 0, 0, 0)
        hdr_row.setSpacing(8)

        self.badge_lbl: QLabel = QLabel("AI STEPS")
        self.badge_lbl.setObjectName("aiStepsBadge")
        hdr_row.addWidget(self.badge_lbl)

        self.btn_toggle: QPushButton = QPushButton()
        self.btn_toggle.setObjectName("aiStepsToggleBtn")
        self.btn_toggle.setMinimumWidth(0)
        self.btn_toggle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.btn_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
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

        self.refresh_theme()

        for st in (steps or []):
            self.add_step(str(st.get("title", "Step")), str(st.get("detail", "")))
        self._sync_header()

    def _apply_card_style(self) -> None:
        self.refresh_theme()

    def refresh_theme(self) -> None:
        c = get_colors()
        border_col: str = color_with_alpha(c["accent"], 0.55) if self._working else c["border"]
        bg_col: str = (
            color_with_alpha(c["accent"], 0.10)
            if self._working
            else color_with_alpha(c["bg_tool_bubble"], 0.78)
        )
        self.setStyleSheet(
            f"""
            QFrame#aiStepsCard {{
                background-color: {bg_col};
                border: 1px solid {border_col};
                border-radius: 10px;
            }}
            QLabel#aiStepsBadge {{
                background-color: {c['accent_muted']};
                color: {c['accent_bright']};
                border-radius: 4px;
                padding: 2px 6px;
                font-size: 9px;
                font-weight: 700;
                font-family: monospace;
                border: none;
            }}
            QPushButton#aiStepsToggleBtn {{
                text-align: left;
                background: transparent;
                color: {c['text_secondary']};
                font-size: 11px;
                font-weight: 600;
                border: none;
                padding: 0;
            }}
            QPushButton#aiStepsToggleBtn:hover {{
                color: {c['text_primary']};
            }}
            QFrame#aiStepRow {{
                background-color: {color_with_alpha(c['bg_canvas'], 0.72)};
                border: 1px solid {c['border_subtle']};
                border-radius: 6px;
            }}
            QLabel#aiStepTitle {{
                color: {c['text_primary']};
                font-size: 11px;
                font-weight: 700;
                background: transparent;
                border: none;
            }}
            QLabel#aiStepDetail {{
                color: {c['text_muted']};
                font-size: 10px;
                font-family: monospace;
                background: transparent;
                border: none;
            }}
            QPlainTextEdit#aiStepDetailEdit {{
                color: {c['text_muted']};
                font-size: 10px;
                font-family: monospace;
                background: transparent;
                border: none;
                padding: 0px;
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
        row_frame.setObjectName("aiStepRow")
        r_layout: QVBoxLayout = QVBoxLayout(row_frame)
        r_layout.setContentsMargins(8, 5, 8, 5)
        r_layout.setSpacing(3)

        t_lbl: QLabel = QLabel(clean_title)
        t_lbl.setObjectName("aiStepTitle")
        t_lbl.setMinimumWidth(0)
        t_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        t_lbl.setWordWrap(True)
        r_layout.addWidget(t_lbl)

        if clean_detail:
            if len(clean_detail) <= 1800 and clean_detail.count("\n") <= 28:
                d_lbl: QLabel = QLabel(clean_detail)
                d_lbl.setObjectName("aiStepDetail")
                d_lbl.setMinimumWidth(0)
                d_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                d_lbl.setWordWrap(True)
                d_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                r_layout.addWidget(d_lbl)
            else:
                from PySide6.QtWidgets import QPlainTextEdit

                d_edit: QPlainTextEdit = QPlainTextEdit(clean_detail)
                d_edit.setObjectName("aiStepDetailEdit")
                d_edit.setReadOnly(True)
                d_edit.setMinimumWidth(0)
                d_edit.setFixedHeight(260)
                d_edit.setStyleSheet(
                    "QPlainTextEdit { background: transparent; color: #94a3b8; border: none; "
                    "font-family: monospace; font-size: 10px; padding: 0px; }"
                )
                r_layout.addWidget(d_edit)

        self.steps_layout.addWidget(row_frame)
        self._sync_header()

    def update_step(self, title: str, detail: str) -> bool:
        # Updates the most recent matching step without creating another row.
        clean_title: str = str(title or "Step").strip()
        clean_detail: str = str(detail or "").strip()

        for index in range(len(self._steps) - 1, -1, -1):
            if self._steps[index].get("title") != clean_title:
                continue

            item = self.steps_layout.itemAt(index)
            row_frame = item.widget() if item is not None else None
            if not isinstance(row_frame, QFrame):
                return False

            detail_label = row_frame.findChild(QLabel, "aiStepDetail")
            detail_edit = row_frame.findChild(QPlainTextEdit, "aiStepDetailEdit")
            layout = row_frame.layout()

            if not clean_detail:
                detail_widget = detail_label or detail_edit
                if detail_widget is not None and layout is not None:
                    layout.removeWidget(detail_widget)
                    detail_widget.deleteLater()
            elif detail_edit is not None:
                detail_edit.setPlainText(clean_detail)
            elif detail_label is not None and (
                len(clean_detail) <= 1800 and clean_detail.count("\\n") <= 28
            ):
                detail_label.setText(clean_detail)
            else:
                if detail_label is not None and layout is not None:
                    layout.removeWidget(detail_label)
                    detail_label.deleteLater()

                if layout is not None:
                    if len(clean_detail) <= 1800 and clean_detail.count("\\n") <= 28:
                        detail_widget = QLabel(clean_detail)
                        detail_widget.setObjectName("aiStepDetail")
                        detail_widget.setMinimumWidth(0)
                        detail_widget.setSizePolicy(
                            QSizePolicy.Policy.Ignored,
                            QSizePolicy.Policy.Preferred,
                        )
                        detail_widget.setWordWrap(True)
                        detail_widget.setTextInteractionFlags(
                            Qt.TextInteractionFlag.TextSelectableByMouse
                        )
                    else:
                        detail_widget = QPlainTextEdit(clean_detail)
                        detail_widget.setObjectName("aiStepDetailEdit")
                        detail_widget.setReadOnly(True)
                        detail_widget.setMinimumWidth(0)
                        detail_widget.setFixedHeight(260)
                        detail_widget.setStyleSheet(
                            "QPlainTextEdit { background: transparent; color: #94a3b8; border: none; "
                            "font-family: monospace; font-size: 10px; padding: 0px; }"
                        )
                    layout.addWidget(detail_widget)

            self._steps[index]["detail"] = clean_detail
            self._sync_header()
            return True

        return False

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
