from __future__ import annotations
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse
from PySide6.QtCore import QDate, QPoint, Qt, Signal
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import (
    QCalendarWidget,
    QComboBox,
    QDateEdit,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from core.theme import color_with_alpha, get_colors
from core.ui.widgets.controls import style_combobox_popup


SUPPORTED_FIELD_TYPES = ("text", "choice", "multi_select", "path", "url", "date", "time")


class ScrollStepComboBox(QComboBox):
    # Dropdown selector supporting mouse wheel stepping (±1) and Shift+Wheel stepping (±5) with wrap-around
    def __init__(self, shift_step: int = 5, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._shift_step: int = max(1, int(shift_step))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def wheelEvent(self, event: QWheelEvent) -> None:
        count: int = self.count()
        if count <= 1:
            event.accept()
            return
        angle = event.angleDelta()
        delta: int = angle.y() if angle.y() != 0 else angle.x()
        if delta == 0:
            pix = event.pixelDelta()
            delta = pix.y() if pix.y() != 0 else pix.x()
        if delta == 0:
            event.accept()
            return
        step: int = self._shift_step if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier) else 1
        direction: int = 1 if delta > 0 else -1
        new_idx: int = (self.currentIndex() + direction * step) % count
        self.setCurrentIndex(new_idx)
        event.accept()


def _normalize_form_fields(raw_fields: Any) -> List[Dict[str, Any]]:
    normalized: List[Dict[str, Any]] = []
    if not isinstance(raw_fields, list):
        return normalized
    for idx, item in enumerate(raw_fields):
        if not isinstance(item, dict):
            continue
        f_id: str = str(item.get("id") or f"field_{idx + 1}").strip() or f"field_{idx + 1}"
        label: str = str(item.get("label") or f_id.replace("_", " ").title()).strip()
        raw_type: str = str(item.get("type") or "text").strip().lower()

        options: List[str] = [
            str(opt).strip()
            for opt in (item.get("options") or [])
            if str(opt).strip()
        ]
        default_val: Any = item.get("default", "")

        # Gracefully coerce legacy/accidental boolean fields into user-friendly Yes/No choice pills
        if raw_type in ("boolean", "bool"):
            raw_type = "choice"
            if not options:
                options = ["Yes", "No"]
            if isinstance(default_val, bool):
                default_val = "Yes" if default_val else "No"
        elif raw_type not in SUPPORTED_FIELD_TYPES:
            raw_type = "choice" if options else "text"

        if raw_type in ("choice", "multi_select") and not options:
            options = ["Yes", "No"]

        normalized.append(
            {
                "id": f_id,
                "label": label,
                "type": raw_type,
                "options": options,
                "allow_custom": bool(item.get("allow_custom", False)),
                "path_mode": str(item.get("path_mode", "any")).strip().lower() or "any",
                "placeholder": str(item.get("placeholder", "")).strip(),
                "default": default_val,
                "required": bool(item.get("required", True)),
            }
        )
    return normalized


class ClarificationFormCard(QFrame):
    # Interactive Chat UI clarification form card supporting text, choice, multi_select, path, url, date, and time fields
    submitted: Signal = Signal(dict)
    cancelled: Signal = Signal()

    def __init__(
        self,
        form_spec: Dict[str, Any],
        initial_state: str = "active",
        initial_answers: Optional[Dict[str, Any]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._spec: Dict[str, Any] = dict(form_spec or {})
        self._title: str = str(self._spec.get("title") or "Clarification Needed").strip()
        self._message: str = str(self._spec.get("message") or "").strip()
        self._fields: List[Dict[str, Any]] = _normalize_form_fields(self._spec.get("fields"))
        if not self._fields:
            self._fields = [
                {
                    "id": "clarification",
                    "label": "Please clarify your request",
                    "type": "text",
                    "options": [],
                    "allow_custom": False,
                    "path_mode": "any",
                    "placeholder": "Type your details here...",
                    "default": "",
                    "required": True,
                }
            ]

        self._state: str = str(initial_state or "active").strip().lower()
        if self._state not in ("active", "submitted", "cancelled"):
            self._state = "active"
        self._answers: Dict[str, Any] = dict(initial_answers or {})
        self._field_controls: List[Dict[str, Any]] = []
        self._time_combos: List[ScrollStepComboBox] = []
        self._date_edits: List[QDateEdit] = []

        self.setObjectName("clarificationFormCard")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        self._outer: QVBoxLayout = QVBoxLayout(self)
        self._outer.setContentsMargins(14, 12, 14, 12)
        self._outer.setSpacing(10)

        hdr_row: QHBoxLayout = QHBoxLayout()
        hdr_row.setContentsMargins(0, 0, 0, 0)
        hdr_row.setSpacing(8)

        self.badge_lbl: QLabel = QLabel("CLARIFICATION")
        self.badge_lbl.setObjectName("clarifyBadge")
        hdr_row.addWidget(self.badge_lbl)

        self.title_lbl: QLabel = QLabel(self._title)
        self.title_lbl.setObjectName("clarifyTitle")
        self.title_lbl.setWordWrap(True)
        hdr_row.addWidget(self.title_lbl, 1)
        self._outer.addLayout(hdr_row)

        self.msg_lbl: Optional[QLabel] = None
        if self._message:
            self.msg_lbl = QLabel(self._message)
            self.msg_lbl.setObjectName("clarifyMessage")
            self.msg_lbl.setWordWrap(True)
            self._outer.addWidget(self.msg_lbl)

        self.body_container: QWidget = QWidget()
        self.body_container.setStyleSheet("background: transparent;")
        self.body_layout: QVBoxLayout = QVBoxLayout(self.body_container)
        self.body_layout.setContentsMargins(0, 2, 0, 2)
        self.body_layout.setSpacing(10)
        self._outer.addWidget(self.body_container)

        self.error_lbl: QLabel = QLabel("")
        self.error_lbl.setObjectName("clarifyError")
        self.error_lbl.setWordWrap(True)
        self.error_lbl.setVisible(False)
        self._outer.addWidget(self.error_lbl)

        self.footer_widget: QWidget = QWidget()
        self.footer_widget.setStyleSheet("background: transparent;")
        footer_row: QHBoxLayout = QHBoxLayout(self.footer_widget)
        footer_row.setContentsMargins(0, 4, 0, 0)
        footer_row.setSpacing(8)
        footer_row.addStretch()

        self.btn_cancel: QPushButton = QPushButton("Cancel")
        self.btn_cancel.setObjectName("clarifyCancelBtn")
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)
        footer_row.addWidget(self.btn_cancel)

        self.btn_submit: QPushButton = QPushButton("Submit")
        self.btn_submit.setObjectName("clarifySubmitBtn")
        self.btn_submit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_submit.clicked.connect(self._on_submit_clicked)
        footer_row.addWidget(self.btn_submit)

        self._outer.addWidget(self.footer_widget)

        if self._state == "active":
            self._build_interactive_fields()
        else:
            self._render_locked_summary()

        self.refresh_theme()

    def _clear_body(self) -> None:
        self._field_controls.clear()
        self._time_combos.clear()
        self._date_edits.clear()
        while self.body_layout.count():
            item = self.body_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _build_option_pill_rows(
        self,
        parent_layout: QVBoxLayout,
        options: List[str],
        multi: bool,
        allow_custom: bool,
        default_val: Any,
    ) -> Tuple[List[QPushButton], Optional[QPushButton], Optional[QLineEdit]]:
        buttons: List[QPushButton] = []
        default_set = set()
        if isinstance(default_val, list):
            default_set = {str(v).strip().lower() for v in default_val if str(v).strip()}
        elif str(default_val or "").strip():
            default_set = {str(default_val).strip().lower()}

        pill_items: List[Tuple[str, bool]] = [(opt, False) for opt in options]
        if allow_custom:
            pill_items.append(("Other...", True))

        custom_btn: Optional[QPushButton] = None
        custom_edit: Optional[QLineEdit] = None

        row_widget: QWidget = QWidget()
        row_widget.setStyleSheet("background: transparent;")
        row_layout: QHBoxLayout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(6)
        row_chars: int = 0
        row_count: int = 0

        def _flush_row() -> None:
            nonlocal row_widget, row_layout, row_chars, row_count
            if row_count > 0:
                row_layout.addStretch()
                parent_layout.addWidget(row_widget)
                row_widget = QWidget()
                row_widget.setStyleSheet("background: transparent;")
                row_layout = QHBoxLayout(row_widget)
                row_layout.setContentsMargins(0, 0, 0, 0)
                row_layout.setSpacing(6)
                row_chars = 0
                row_count = 0

        for opt_text, is_custom in pill_items:
            if row_count >= 3 or (row_count > 0 and row_chars + len(opt_text) > 42):
                _flush_row()
            btn = QPushButton(opt_text)
            btn.setObjectName("clarifyOptionPill")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if not is_custom and opt_text.lower() in default_set:
                btn.setChecked(True)
            row_layout.addWidget(btn)
            row_chars += len(opt_text) + 4
            row_count += 1
            if is_custom:
                custom_btn = btn
            else:
                buttons.append(btn)

        _flush_row()

        if allow_custom and custom_btn is not None:
            custom_edit = QLineEdit()
            custom_edit.setObjectName("clarifyInput")
            custom_edit.setPlaceholderText("Enter custom value...")
            custom_edit.setVisible(False)
            parent_layout.addWidget(custom_edit)

        all_buttons: List[QPushButton] = list(buttons) + ([custom_btn] if custom_btn is not None else [])

        if not multi:
            def _on_single_clicked(checked: bool, clicked_btn: QPushButton) -> None:
                if checked:
                    for other in all_buttons:
                        if other is not clicked_btn:
                            other.setChecked(False)
                if custom_btn is not None and custom_edit is not None:
                    is_cust_on: bool = custom_btn.isChecked()
                    custom_edit.setVisible(is_cust_on)
                    if is_cust_on:
                        custom_edit.setFocus()

            for b in all_buttons:
                b.clicked.connect(lambda checked=False, btn_ref=b: _on_single_clicked(checked, btn_ref))
        elif custom_btn is not None and custom_edit is not None:
            def _on_custom_toggled(checked: bool) -> None:
                custom_edit.setVisible(checked)
                if checked:
                    custom_edit.setFocus()

            custom_btn.toggled.connect(_on_custom_toggled)

        return buttons, custom_btn, custom_edit

    def _browse_path(self, line_edit: QLineEdit, path_mode: str, anchor_btn: QPushButton) -> None:
        start_dir: str = line_edit.text().strip()

        def _pick_folder() -> None:
            chosen = QFileDialog.getExistingDirectory(self, "Select Folder", start_dir)
            if chosen:
                line_edit.setText(chosen.replace("\\", "/"))

        def _pick_file() -> None:
            chosen, _ = QFileDialog.getOpenFileName(self, "Select File", start_dir)
            if chosen:
                line_edit.setText(chosen.replace("\\", "/"))

        if path_mode == "folder":
            _pick_folder()
            return
        if path_mode == "file":
            _pick_file()
            return

        c = get_colors()
        menu = QMenu(self)
        menu.setStyleSheet(
            f"""
            QMenu {{
                background-color: {c["bg_card"]};
                color: {c["text_primary"]};
                border: 1px solid {color_with_alpha(c["accent"], 0.42)};
                border-radius: 8px;
                padding: 4px;
                font-size: 12px;
            }}
            QMenu::item {{
                padding: 6px 12px;
                border-radius: 5px;
            }}
            QMenu::item:selected {{
                background-color: {c["accent_muted"]};
                color: {c["text_primary"]};
            }}
            """
        )
        act_folder = menu.addAction("📁  Pick Folder...")
        act_folder.triggered.connect(_pick_folder)
        act_file = menu.addAction("📄  Pick File...")
        act_file.triggered.connect(_pick_file)
        menu.exec(anchor_btn.mapToGlobal(QPoint(0, anchor_btn.height() + 4)))

    def _build_interactive_fields(self) -> None:
        self._clear_body()
        for field in self._fields:
            f_type: str = field["type"]
            f_label: str = field["label"]
            required: bool = bool(field.get("required", True))
            placeholder: str = str(field.get("placeholder", "")).strip()
            default_val: Any = field.get("default", "")

            block = QWidget()
            block.setStyleSheet("background: transparent;")
            block_layout = QVBoxLayout(block)
            block_layout.setContentsMargins(0, 0, 0, 0)
            block_layout.setSpacing(5)

            lbl_text: str = f"{f_label} *" if required else f"{f_label} (optional)"
            lbl = QLabel(lbl_text)
            lbl.setObjectName("clarifyFieldLabel")
            lbl.setWordWrap(True)
            block_layout.addWidget(lbl)

            ctrl_record: Dict[str, Any] = {"field": field}

            if f_type == "choice":
                btns, cust_btn, cust_edit = self._build_option_pill_rows(
                    block_layout,
                    options=list(field.get("options") or []),
                    multi=False,
                    allow_custom=bool(field.get("allow_custom", False)),
                    default_val=default_val,
                )
                ctrl_record["buttons"] = btns
                ctrl_record["custom_btn"] = cust_btn
                ctrl_record["custom_edit"] = cust_edit

            elif f_type == "multi_select":
                btns, cust_btn, cust_edit = self._build_option_pill_rows(
                    block_layout,
                    options=list(field.get("options") or []),
                    multi=True,
                    allow_custom=bool(field.get("allow_custom", False)),
                    default_val=default_val,
                )
                ctrl_record["buttons"] = btns
                ctrl_record["custom_btn"] = cust_btn
                ctrl_record["custom_edit"] = cust_edit

            elif f_type == "path":
                path_row = QHBoxLayout()
                path_row.setContentsMargins(0, 0, 0, 0)
                path_row.setSpacing(6)

                edit = QLineEdit()
                edit.setObjectName("clarifyInput")
                edit.setPlaceholderText(placeholder or "Enter or browse path...")
                if str(default_val or "").strip():
                    edit.setText(str(default_val).strip().replace("\\", "/"))
                path_row.addWidget(edit, 1)

                p_mode: str = str(field.get("path_mode", "any")).strip().lower()
                btn_text: str = "Folder..." if p_mode == "folder" else ("File..." if p_mode == "file" else "Browse...")
                btn_browse = QPushButton(btn_text)
                btn_browse.setObjectName("clarifySecondaryBtn")
                btn_browse.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_browse.clicked.connect(
                    lambda checked=False, le=edit, pm=p_mode, b=btn_browse: self._browse_path(le, pm, b)
                )
                path_row.addWidget(btn_browse)
                block_layout.addLayout(path_row)
                ctrl_record["line_edit"] = edit

            elif f_type == "url":
                edit = QLineEdit()
                edit.setObjectName("clarifyInput")
                edit.setPlaceholderText(placeholder or "https://example.com")
                if str(default_val or "").strip():
                    edit.setText(str(default_val).strip())
                block_layout.addWidget(edit)
                ctrl_record["line_edit"] = edit

            elif f_type == "date":
                date_edit = QDateEdit()
                date_edit.setObjectName("clarifyDateEdit")
                date_edit.setCalendarPopup(True)
                date_edit.setDisplayFormat("yyyy-MM-dd")
                date_edit.setCursor(Qt.CursorShape.PointingHandCursor)

                parsed_date: QDate = QDate.fromString(str(default_val or "").strip(), "yyyy-MM-dd")
                if not parsed_date.isValid():
                    parsed_date = QDate.currentDate()
                date_edit.setDate(parsed_date)

                cal = date_edit.calendarWidget()
                if cal is not None:
                    cal.setObjectName("clarifyCalendarWidget")
                    cal.setGridVisible(True)
                    cal.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)

                block_layout.addWidget(date_edit)
                self._date_edits.append(date_edit)
                ctrl_record["date_edit"] = date_edit

            elif f_type == "time":
                time_row = QHBoxLayout()
                time_row.setContentsMargins(0, 0, 0, 0)
                time_row.setSpacing(6)

                now_dt = datetime.now()
                def_hour: int = now_dt.hour
                def_min: int = now_dt.minute
                raw_time = str(default_val or "").strip()
                time_match = re.match(r"^(\d{1,2}):(\d{1,2})$", raw_time)
                if time_match is not None:
                    h_val = int(time_match.group(1))
                    m_val = int(time_match.group(2))
                    if 0 <= h_val <= 23 and 0 <= m_val <= 59:
                        def_hour, def_min = h_val, m_val

                hour_combo = ScrollStepComboBox(shift_step=5)
                hour_combo.setObjectName("clarifyTimeCombo")
                hour_combo.setCursor(Qt.CursorShape.PointingHandCursor)
                hour_combo.setFixedWidth(74)
                hour_combo.setToolTip("Hour (00–23) · Scroll: ±1 · Shift+Scroll: ±5")
                for h in range(24):
                    hour_combo.addItem(f"{h:02d}")
                hour_combo.setCurrentIndex(def_hour)
                style_combobox_popup(hour_combo)

                colon_lbl = QLabel(":")
                colon_lbl.setObjectName("clarifyTimeColon")
                colon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

                min_combo = ScrollStepComboBox(shift_step=5)
                min_combo.setObjectName("clarifyTimeCombo")
                min_combo.setCursor(Qt.CursorShape.PointingHandCursor)
                min_combo.setFixedWidth(74)
                min_combo.setToolTip("Minute (00–59) · Scroll: ±1 · Shift+Scroll: ±5")
                for m in range(60):
                    min_combo.addItem(f"{m:02d}")
                min_combo.setCurrentIndex(def_min)
                style_combobox_popup(min_combo)

                hint_lbl = QLabel("Scroll ±1 · Shift+Scroll ±5")
                hint_lbl.setObjectName("clarifyFieldHint")

                time_row.addWidget(hour_combo)
                time_row.addWidget(colon_lbl)
                time_row.addWidget(min_combo)
                time_row.addWidget(hint_lbl)
                time_row.addStretch()

                block_layout.addLayout(time_row)
                self._time_combos.extend([hour_combo, min_combo])
                ctrl_record["hour_combo"] = hour_combo
                ctrl_record["min_combo"] = min_combo

            else:
                edit = QLineEdit()
                edit.setObjectName("clarifyInput")
                edit.setPlaceholderText(placeholder or "Type your answer...")
                if str(default_val or "").strip():
                    edit.setText(str(default_val).strip())
                block_layout.addWidget(edit)
                ctrl_record["line_edit"] = edit

            self._field_controls.append(ctrl_record)
            self.body_layout.addWidget(block)

    def _collect_and_validate(self) -> Tuple[bool, Dict[str, Any], str]:
        answers: Dict[str, Any] = {}
        for ctrl in self._field_controls:
            field: Dict[str, Any] = ctrl["field"]
            f_id: str = field["id"]
            f_label: str = field["label"]
            f_type: str = field["type"]
            required: bool = bool(field.get("required", True))

            if f_type == "choice":
                selected: str = ""
                for btn in ctrl.get("buttons", []):
                    if btn.isChecked():
                        selected = btn.text().strip()
                        break
                cust_btn: Optional[QPushButton] = ctrl.get("custom_btn")
                cust_edit: Optional[QLineEdit] = ctrl.get("custom_edit")
                if not selected and cust_btn is not None and cust_btn.isChecked():
                    selected = cust_edit.text().strip() if cust_edit is not None else ""
                if required and not selected:
                    return False, {}, f"Please select an option for '{f_label}'."
                answers[f_id] = selected

            elif f_type == "multi_select":
                picked: List[str] = [
                    btn.text().strip()
                    for btn in ctrl.get("buttons", [])
                    if btn.isChecked()
                ]
                cust_btn = ctrl.get("custom_btn")
                cust_edit = ctrl.get("custom_edit")
                if cust_btn is not None and cust_btn.isChecked() and cust_edit is not None:
                    custom_val: str = cust_edit.text().strip()
                    if custom_val:
                        picked.append(custom_val)
                if required and not picked:
                    return False, {}, f"Please select at least one option for '{f_label}'."
                answers[f_id] = picked

            elif f_type == "url":
                le: QLineEdit = ctrl["line_edit"]
                raw_url: str = le.text().strip()
                if not raw_url:
                    if required:
                        return False, {}, f"Please enter a URL for '{f_label}'."
                    answers[f_id] = ""
                    continue
                candidate: str = raw_url
                if not re.match(r"^https?://", candidate, flags=re.IGNORECASE):
                    candidate = f"https://{candidate}"
                parsed = urlparse(candidate)
                host: str = str(parsed.netloc or "").strip()
                if parsed.scheme not in ("http", "https") or not host or ("." not in host and not host.startswith("localhost")):
                    return False, {}, f"Please enter a valid URL for '{f_label}' (e.g., https://example.com)."
                answers[f_id] = candidate

            elif f_type == "date":
                de: QDateEdit = ctrl["date_edit"]
                answers[f_id] = de.date().toString("yyyy-MM-dd")

            elif f_type == "time":
                h_cb: ScrollStepComboBox = ctrl["hour_combo"]
                m_cb: ScrollStepComboBox = ctrl["min_combo"]
                answers[f_id] = f"{h_cb.currentText()}:{m_cb.currentText()}"

            else:
                le = ctrl["line_edit"]
                val: str = le.text().strip()
                if f_type == "path":
                    val = val.replace("\\", "/")
                if required and not val:
                    return False, {}, f"Please fill in '{f_label}'."
                answers[f_id] = val

        return True, answers, ""

    def _render_locked_summary(self) -> None:
        self._clear_body()
        self.error_lbl.setVisible(False)
        self.footer_widget.setVisible(False)

        if self._state == "submitted":
            self.badge_lbl.setText("SUBMITTED")
            label_by_id: Dict[str, str] = {f["id"]: f["label"] for f in self._fields}
            for key, val in self._answers.items():
                row_frame = QFrame()
                row_frame.setObjectName("clarifySummaryRow")
                r_layout = QHBoxLayout(row_frame)
                r_layout.setContentsMargins(8, 5, 8, 5)
                r_layout.setSpacing(8)

                k_lbl = QLabel(f"{label_by_id.get(key, key)}:")
                k_lbl.setObjectName("clarifySummaryKey")
                r_layout.addWidget(k_lbl)

                val_str: str = ", ".join(str(v) for v in val) if isinstance(val, list) else str(val)
                v_lbl = QLabel(val_str or "(empty)")
                v_lbl.setObjectName("clarifySummaryVal")
                v_lbl.setWordWrap(True)
                v_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                r_layout.addWidget(v_lbl, 1)
                self.body_layout.addWidget(row_frame)
        else:
            self.badge_lbl.setText("CANCELLED")
            c_lbl = QLabel("Clarification form was cancelled.")
            c_lbl.setObjectName("clarifyFieldHint")
            self.body_layout.addWidget(c_lbl)

        self.refresh_theme()

    def mark_cancelled(self) -> None:
        if self._state != "active":
            return
        self._state = "cancelled"
        self._render_locked_summary()

    def _on_submit_clicked(self) -> None:
        if self._state != "active":
            return
        ok, answers, err_msg = self._collect_and_validate()
        if not ok:
            self.error_lbl.setText(err_msg)
            self.error_lbl.setVisible(True)
            return
        self._state = "submitted"
        self._answers = answers
        self._render_locked_summary()
        self.submitted.emit(dict(answers))

    def _on_cancel_clicked(self) -> None:
        if self._state != "active":
            return
        self._state = "cancelled"
        self._render_locked_summary()
        self.cancelled.emit()

    def refresh_theme(self) -> None:
        c = get_colors()
        if self._state == "submitted":
            border_col = c["success_border"]
            bg_col = color_with_alpha(c["bg_card"], 0.82)
            badge_bg = c["success_bg"]
            badge_fg = c["success"]
        elif self._state == "cancelled":
            border_col = c["border_subtle"]
            bg_col = color_with_alpha(c["bg_card"], 0.65)
            badge_bg = c["bg_elevated"]
            badge_fg = c["text_muted"]
        else:
            border_col = color_with_alpha(c["accent"], 0.60)
            bg_col = color_with_alpha(c["bg_card"], 0.94)
            badge_bg = c["accent_muted"]
            badge_fg = c["accent_bright"]

        self.setStyleSheet(
            f"""
            QFrame#clarificationFormCard {{
                background-color: {bg_col};
                border: 1.5px solid {border_col};
                border-radius: 12px;
            }}
            QLabel#clarifyBadge {{
                background-color: {badge_bg};
                color: {badge_fg};
                border-radius: 4px;
                padding: 2px 7px;
                font-size: 9px;
                font-weight: 700;
                font-family: monospace;
                border: none;
            }}
            QLabel#clarifyTitle {{
                color: {c["text_primary"]};
                font-size: 13px;
                font-weight: 700;
                background: transparent;
                border: none;
            }}
            QLabel#clarifyMessage {{
                color: {c["text_secondary"]};
                font-size: 12px;
                background: transparent;
                border: none;
            }}
            QLabel#clarifyFieldLabel {{
                color: {c["text_primary"]};
                font-size: 11px;
                font-weight: 600;
                background: transparent;
                border: none;
            }}
            QLabel#clarifyFieldHint {{
                color: {c["text_muted"]};
                font-size: 10px;
                font-family: monospace;
                background: transparent;
                border: none;
            }}
            QLabel#clarifyTimeColon {{
                color: {c["text_primary"]};
                font-size: 14px;
                font-weight: 700;
                background: transparent;
                border: none;
            }}
            QLabel#clarifyError {{
                color: {c["error"]};
                background-color: {c["error_bg"]};
                border: 1px solid {c["error_border"]};
                border-radius: 6px;
                padding: 5px 9px;
                font-size: 11px;
                font-weight: 600;
            }}
            QLineEdit#clarifyInput {{
                background-color: {c["bg_input"]};
                color: {c["text_primary"]};
                border: 1px solid {c["border_strong"]};
                border-radius: 7px;
                padding: 6px 10px;
                font-size: 12px;
            }}
            QLineEdit#clarifyInput:focus {{
                border: 1px solid {c["border_focus"]};
                background-color: {c["bg_input_focus"]};
            }}
            QDateEdit#clarifyDateEdit {{
                background-color: {c["bg_input"]};
                color: {c["text_primary"]};
                border: 1px solid {c["border_strong"]};
                border-radius: 7px;
                padding: 6px 10px;
                font-size: 12px;
                font-family: monospace;
            }}
            QDateEdit#clarifyDateEdit:focus {{
                border: 1px solid {c["border_focus"]};
            }}
            QDateEdit#clarifyDateEdit::drop-down {{
                subcontrol-origin: padding;
                subcontrol-position: top right;
                width: 24px;
                border-left: 1px solid {c["border_subtle"]};
            }}
            QComboBox#clarifyTimeCombo {{
                background-color: {c["bg_input"]};
                color: {c["text_primary"]};
                border: 1px solid {c["border_strong"]};
                border-radius: 7px;
                padding: 5px 10px;
                font-size: 12px;
                font-weight: 700;
                font-family: monospace;
            }}
            QComboBox#clarifyTimeCombo:hover, QComboBox#clarifyTimeCombo:focus {{
                border: 1px solid {c["accent"]};
            }}
            QComboBox#clarifyTimeCombo::drop-down {{
                border: none;
                width: 18px;
            }}
            QPushButton#clarifyOptionPill {{
                background-color: {c["bg_elevated"]};
                color: {c["text_secondary"]};
                border: 1px solid {c["border_strong"]};
                border-radius: 14px;
                padding: 5px 12px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#clarifyOptionPill:hover {{
                background-color: {c["bg_hover"]};
                color: {c["text_primary"]};
                border-color: {c["accent"]};
            }}
            QPushButton#clarifyOptionPill:checked {{
                background-color: {c["primary"]};
                color: {c["on_primary"]};
                border: 1px solid {c["accent_bright"]};
            }}
            QPushButton#clarifySecondaryBtn, QPushButton#clarifyCancelBtn {{
                background-color: {c["bg_elevated"]};
                color: {c["text_secondary"]};
                border: 1px solid {c["border_strong"]};
                border-radius: 7px;
                padding: 6px 14px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#clarifySecondaryBtn:hover, QPushButton#clarifyCancelBtn:hover {{
                background-color: {c["bg_hover"]};
                color: {c["text_primary"]};
            }}
            QPushButton#clarifySubmitBtn {{
                background-color: {c["primary"]};
                color: {c["on_primary"]};
                border: none;
                border-radius: 7px;
                padding: 6px 18px;
                font-size: 12px;
                font-weight: 700;
            }}
            QPushButton#clarifySubmitBtn:hover {{
                background-color: {c["primary_hover"]};
            }}
            QPushButton#clarifySubmitBtn:pressed {{
                background-color: {c["primary_active"]};
            }}
            QFrame#clarifySummaryRow {{
                background-color: {color_with_alpha(c["bg_canvas"], 0.72)};
                border: 1px solid {c["border_subtle"]};
                border-radius: 6px;
            }}
            QLabel#clarifySummaryKey {{
                color: {c["text_muted"]};
                font-size: 11px;
                font-weight: 700;
                background: transparent;
                border: none;
            }}
            QLabel#clarifySummaryVal {{
                color: {c["text_primary"]};
                font-size: 11px;
                font-family: monospace;
                background: transparent;
                border: none;
            }}
            """
        )

        cal_qss = (
            f"QCalendarWidget QWidget {{ background-color: {c['bg_card']}; color: {c['text_primary']}; }}"
            f"QCalendarWidget QWidget#qt_calendar_navigationbar {{ background-color: {c['bg_elevated']}; border-bottom: 1px solid {c['border_subtle']}; }}"
            f"QCalendarWidget QToolButton {{ color: {c['text_primary']}; background: transparent; border: none; font-weight: 700; padding: 4px 8px; }}"
            f"QCalendarWidget QToolButton:hover {{ background-color: {c['accent_muted']}; border-radius: 4px; }}"
            f"QCalendarWidget QAbstractItemView:enabled {{ background-color: {c['bg_surface']}; color: {c['text_primary']}; selection-background-color: {c['primary']}; selection-color: {c['on_primary']}; }}"
            f"QCalendarWidget QAbstractItemView:disabled {{ color: {c['text_disabled']}; }}"
        )
        for de in self._date_edits:
            try:
                cal = de.calendarWidget()
                if cal is not None:
                    cal.setStyleSheet(cal_qss)
            except RuntimeError:
                continue

        for cb in self._time_combos:
            try:
                style_combobox_popup(cb)
            except RuntimeError:
                continue
