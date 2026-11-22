from __future__ import annotations
import sys
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple
from PySide6.QtCore import Qt, QObject, Signal, QTimer, QEvent, QRect, QSize
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeyEvent, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QFrame,
    QGraphicsDropShadowEffect,
    QApplication,
)
from core.logger import logger
from core.toolextractor import tool_extractor
from core.notification import fit_overlay_to_cursor_screen, get_cursor_screen, load_ethorax_icon


@dataclass
class QuickLaunchRequest:
    # Represents a queued Quick Launch invocation or custom extension dialog prompt
    question: str = "What’s on your mind?"
    options: Optional[List[str]] = None
    callback: Optional[Callable[[str], None]] = None
    on_dismiss_callback: Optional[Callable[[], None]] = None
    is_custom_dialog: bool = False
    show_all_on_empty: bool = False
    placeholder: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)


def score_word_and_char_match(query: str, target: str) -> float:
    # Fast deterministic character and wording algorithm (zero LLM/SLM overhead)
    q: str = query.strip().lower()
    t: str = target.strip().lower()
    if not q or not t:
        return 0.0

    # 1. Exact full match
    if q == t:
        return 1000.0

    # 2. Exact prefix match
    if t.startswith(q):
        return 850.0 - (len(t) - len(q)) * 0.5

    # 3. Word-boundary prefix match (e.g. "open sett" matching "open settings" and "open cookiejar")
    q_words: List[str] = [w for w in q.replace("_", " ").split() if w]
    t_words: List[str] = [w for w in t.replace("_", " ").split() if w]

    word_score: float = 0.0
    matched_words: int = 0
    for qw in q_words:
        for tw in t_words:
            if tw == qw:
                word_score += 220.0
                matched_words += 1
                break
            elif tw.startswith(qw):
                word_score += 170.0
                matched_words += 1
                break
            elif qw in tw:
                word_score += 95.0
                matched_words += 1
                break

    if matched_words > 0:
        return word_score + (matched_words / max(1, len(q_words))) * 80.0

    # 4. Direct substring match
    if q in t:
        return 140.0 - t.index(q) * 1.5

    # 5. Ordered character subsequence match
    q_idx: int = 0
    consecutive_bonus: float = 0.0
    last_match_idx: int = -2
    for idx, ch in enumerate(t):
        if q_idx < len(q) and ch == q[q_idx]:
            if idx == last_match_idx + 1:
                consecutive_bonus += 12.0
            last_match_idx = idx
            q_idx += 1

    if q_idx == len(q):
        return 45.0 + consecutive_bonus

    return 0.0


def get_zero_argument_tools() -> List[Dict[str, str]]:
    # Extracts only tools that require zero mandatory arguments for instant Quick Launch execution
    zero_arg_list: List[Dict[str, str]] = []
    all_schemas: List[Dict[str, Any]] = tool_extractor.get_all_tool_schemas()

    friendly_aliases: Dict[str, str] = {
        "open_settings": "open settings",
        "open_cookie_jar": "open cookiejar",
        "open_discord_bot_wizard": "open discord bot",
        "discord_bot_status": "discord bot status",
        "get_current_datetime": "current date and time",
        "clear_chat_history": "clear chat history",
        "create_extension": "create new extension",
        "reload_extensions": "reload extensions",
        "restart_app": "restart ethorax",
        "list_mesh_peers": "list mesh peers",
        "exit_app": "exit ethorax",
    }

    for schema in all_schemas:
        func: Dict[str, Any] = schema.get("function", {})
        name: str = str(func.get("name", "")).strip()
        if not name:
            continue
        params: Dict[str, Any] = func.get("parameters", {})
        required_params: List[str] = list(params.get("required", []))

        # Only include tools that require zero mandatory arguments
        if len(required_params) == 0:
            display_label: str = friendly_aliases.get(name, name.replace("_", " "))
            zero_arg_list.append({
                "tool_name": name,
                "display": display_label,
                "description": str(func.get("description", "")),
            })

    return zero_arg_list


class ShadowedTitleLabel(QLabel):
    # Custom-painted title label with multi-pass dark contrast halo so text stays crisp over any desktop background
    SHADOW_PAD_X: int = 12
    SHADOW_PAD_TOP: int = 10
    SHADOW_PAD_BOTTOM: int = 12

    def __init__(self, text: str = "", text_width: int = 576, parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self._text_width: int = max(120, int(text_width))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.setContentsMargins(
            self.SHADOW_PAD_X,
            self.SHADOW_PAD_TOP,
            self.SHADOW_PAD_X,
            self.SHADOW_PAD_BOTTOM,
        )
        self.set_text_width(self._text_width)

    def set_text_width(self, text_width: int) -> None:
        # Sets the exact inner text wrapping width while reserving horizontal margin for shadow halo
        self._text_width = max(120, int(text_width))
        self.setFixedWidth(self._text_width + (self.SHADOW_PAD_X * 2))
        self.sync_wrapped_height()

    def set_title_font(self, font_px: int) -> None:
        # Applies font directly so QFontMetrics immediately measures wrapped text accurately
        title_font: QFont = QFont("Segoe UI")
        title_font.setPixelSize(max(12, int(font_px)))
        title_font.setWeight(QFont.Weight.Bold)
        self.setFont(title_font)
        self.setStyleSheet(
            f"""
            QLabel {{
                color: #f8fafc;
                font-family: 'Segoe UI', system-ui, sans-serif;
                font-size: {int(font_px)}px;
                font-weight: 700;
                background: transparent;
                padding: 0px;
            }}
            """
        )
        self.sync_wrapped_height()

    def _compute_wrapped_height(self) -> int:
        text_str: str = self.text() or " "
        fm: QFontMetrics = QFontMetrics(self.font())
        align_flags = Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap
        bounds: QRect = fm.boundingRect(QRect(0, 0, self._text_width, 10000), align_flags, text_str)
        return max(fm.height(), bounds.height()) + self.SHADOW_PAD_TOP + self.SHADOW_PAD_BOTTOM + 6

    def sync_wrapped_height(self) -> None:
        # Keeps widget height tightly matched to centered multi-line text so vertical anchoring stays exact
        self.setFixedHeight(self._compute_wrapped_height())
        self.updateGeometry()
        self.update()

    def setText(self, text: str) -> None:
        super().setText(text)
        self.sync_wrapped_height()

    def sizeHint(self) -> QSize:
        return QSize(self._text_width + (self.SHADOW_PAD_X * 2), self._compute_wrapped_height())

    def paintEvent(self, event: QPaintEvent) -> None:
        text_str: str = self.text()
        if not text_str:
            return

        painter: QPainter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setFont(self.font())

        rect: QRect = self.contentsRect()
        align_flags = Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap

        # Layer 1: Wide soft ambient dark glow behind text to separate it from bright desktop windows
        ambient_offsets: List[Tuple[int, int, int]] = [
            (0, 6, 120),
            (0, 4, 165),
            (-3, 3, 130),
            (3, 3, 130),
            (-2, -1, 115),
            (2, -1, 115),
            (0, -2, 110),
        ]
        for dx, dy, alpha in ambient_offsets:
            painter.setPen(QPen(QColor(4, 7, 15, alpha)))
            painter.drawText(rect.translated(dx, dy), align_flags, text_str)

        # Layer 2: Crisp 1px dark contour outline around glyphs for maximum legibility over white backgrounds
        contour_offsets: List[Tuple[int, int]] = [
            (-1, 0),
            (1, 0),
            (0, -1),
            (0, 1),
            (-1, 1),
            (1, 1),
        ]
        painter.setPen(QPen(QColor(8, 12, 22, 225)))
        for dx, dy in contour_offsets:
            painter.drawText(rect.translated(dx, dy), align_flags, text_str)

        # Layer 3: Sharp primary foreground title text
        painter.setPen(QPen(QColor(248, 250, 252, 255)))
        painter.drawText(rect, align_flags, text_str)
        painter.end()


class QuickLaunchWindow(QWidget):
    # Base width of the Quick Launch input card; title text width is strictly 1.2x this width
    INPUT_BOX_WIDTH: int = 480
    LABEL_TEXT_WIDTH_RATIO: float = 1.2

    # Emits (tool_name) when a zero-argument tool is chosen
    tool_selected: Signal = Signal(str)
    # Emits (prompt_text) when freeform unmatched prompt should hand off to Chat GUI
    handoff_to_chat: Signal = Signal(str)
    # Emits (selected_answer) when a custom queued dialog finishes
    dialog_answered: Signal = Signal(str)
    # Emits when window is dismissed
    window_dismissed: Signal = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowIcon(load_ethorax_icon())

        self.current_request: QuickLaunchRequest = QuickLaunchRequest()
        self._matched_items: List[Dict[str, str]] = []
        self._selected_index: int = 0
        self._anchor_top_margin: int = 240

        self._init_ui()

    def _get_label_text_width(self) -> int:
        # Computes label text width as input box width * 1.2
        return int(round(self.INPUT_BOX_WIDTH * self.LABEL_TEXT_WIDTH_RATIO))

    def _init_ui(self) -> None:
        self._outer_layout: QVBoxLayout = QVBoxLayout(self)
        self._outer_layout.setContentsMargins(0, self._anchor_top_margin, 0, 0)
        self._outer_layout.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)

        self._center_col: QVBoxLayout = QVBoxLayout()
        self._center_col.setSpacing(22)
        self._center_col.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)

        # Header Question ("What’s on your mind?" or custom question) centered at 1.2x input box width
        self.lbl_question: ShadowedTitleLabel = ShadowedTitleLabel(
            "What’s on your mind?",
            text_width=self._get_label_text_width(),
        )
        self.lbl_question.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_question.set_title_font(32)
        question_shadow: QGraphicsDropShadowEffect = QGraphicsDropShadowEffect(self)
        question_shadow.setBlurRadius(28)
        question_shadow.setColor(QColor(0, 0, 0, 245))
        question_shadow.setOffset(0, 5)
        self.lbl_question.setGraphicsEffect(question_shadow)
        self._center_col.addWidget(self.lbl_question, 0, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)

        # Sleek dark rounded Quick Launch card matching quick_launch.jpg
        self.box_frame: QFrame = QFrame(self)
        self.box_frame.setObjectName("quickLaunchBox")
        self.box_frame.setFixedWidth(self.INPUT_BOX_WIDTH)
        self.box_frame.setMinimumHeight(64)
        self.box_frame.setStyleSheet(
            """
            QFrame#quickLaunchBox {
                background-color: rgba(28, 35, 45, 0.96);
                border: 1.5px solid rgba(203, 213, 225, 0.75);
                border-radius: 14px;
            }
            """
        )

        box_shadow: QGraphicsDropShadowEffect = QGraphicsDropShadowEffect(self)
        box_shadow.setBlurRadius(36)
        box_shadow.setColor(QColor(0, 0, 0, 200))
        box_shadow.setOffset(0, 10)
        self.box_frame.setGraphicsEffect(box_shadow)

        self.box_layout: QVBoxLayout = QVBoxLayout(self.box_frame)
        self.box_layout.setContentsMargins(16, 12, 16, 12)
        self.box_layout.setSpacing(6)

        # Input LineEdit
        self.input_edit: QLineEdit = QLineEdit()
        self.input_edit.setPlaceholderText("Type a quick command or answer...")
        self.input_edit.setStyleSheet(
            """
            QLineEdit {
                background: transparent;
                border: none;
                color: #ffffff;
                font-size: 16px;
                font-family: 'Segoe UI', system-ui, sans-serif;
                padding: 2px 0px;
            }
            """
        )
        self.input_edit.textChanged.connect(self._on_text_changed)
        self.input_edit.returnPressed.connect(self._on_enter_pressed)
        self.input_edit.installEventFilter(self)
        self.box_layout.addWidget(self.input_edit)

        # Thin horizontal divider line (only visible when suggestions are shown)
        self.divider_line: QFrame = QFrame()
        self.divider_line.setFrameShape(QFrame.Shape.HLine)
        self.divider_line.setFixedHeight(1)
        self.divider_line.setStyleSheet("background-color: rgba(148, 163, 184, 0.45); border: none;")
        self.divider_line.setVisible(False)
        self.box_layout.addWidget(self.divider_line)

        # Suggestions Container (only visible when input has characters)
        self.suggestions_container: QWidget = QWidget()
        self.suggestions_layout: QVBoxLayout = QVBoxLayout(self.suggestions_container)
        self.suggestions_layout.setContentsMargins(0, 4, 0, 2)
        self.suggestions_layout.setSpacing(4)
        self.suggestions_container.setVisible(False)
        self.box_layout.addWidget(self.suggestions_container)

        self._center_col.addWidget(self.box_frame, 0, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self._outer_layout.addLayout(self._center_col)
        self._outer_layout.addStretch(1)

    def _update_static_anchor(self) -> None:
        # Anchors Quick Launch so the input box midpoint sits at exact vertical screen center and stays static on expansion
        screen = get_cursor_screen()
        if screen is not None:
            geom = screen.geometry()
            self.lbl_question.set_text_width(self._get_label_text_width())
            title_h: int = max(58, self.lbl_question.sizeHint().height())
            col_spacing: int = self._center_col.spacing()
            collapsed_box_half_h: int = max(32, self.box_frame.minimumHeight() // 2)
            offset_to_input_center: int = title_h + col_spacing + collapsed_box_half_h
            self._anchor_top_margin = max(40, (geom.height() // 2) - offset_to_input_center)
            self._outer_layout.setContentsMargins(0, self._anchor_top_margin, 0, 0)

    def configure_request(self, request: QuickLaunchRequest) -> None:
        # Configures Quick Launch for either standard zero-arg tool mode or custom dialog mode
        self.current_request = request
        q_text: str = request.question or "What’s on your mind?"
        font_px: int = 20 if ("\n" in q_text or len(q_text) > 48) else 32
        self.lbl_question.set_text_width(self._get_label_text_width())
        self.lbl_question.set_title_font(font_px)
        self.lbl_question.setText(q_text)
        self.input_edit.clear()
        if request.placeholder:
            self.input_edit.setPlaceholderText(request.placeholder)
        elif request.is_custom_dialog and request.options:
            opts_preview: str = " / ".join(request.options[:4])
            self.input_edit.setPlaceholderText(f"Type choice ({opts_preview})...")
        else:
            self.input_edit.setPlaceholderText("")
        self._clear_suggestions()
        if request.is_custom_dialog and request.show_all_on_empty and request.options:
            self._show_all_custom_options()

    def _show_all_custom_options(self) -> None:
        # Displays available custom dialog options immediately so users can arrow/Tab through them before typing
        if not self.current_request.is_custom_dialog or not self.current_request.options:
            return
        max_limit: int = max(self._get_max_suggestions(), 10)
        initial_matches: List[Dict[str, str]] = [
            {"tool_name": opt, "display": opt, "description": "Dialog option"}
            for opt in self.current_request.options[:max_limit]
        ]
        self._render_suggestions(initial_matches)

    def _get_max_suggestions(self) -> int:
        # Reads max suggestion limit from settings.json (default 5)
        from core.settings import load_settings
        settings: Dict[str, Any] = load_settings()
        try:
            return max(1, min(15, int(settings.get("quick_launch_max_suggestions", 5))))
        except Exception:
            return 5

    def _clear_suggestions(self) -> None:
        while self.suggestions_layout.count() > 0:
            item = self.suggestions_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._matched_items.clear()
        self._selected_index = 0
        self.divider_line.setVisible(False)
        self.suggestions_container.setVisible(False)
        self.box_frame.adjustSize()

    def _on_text_changed(self, text: str) -> None:
        # Shows suggestions while typing (or immediately for dialogs configured with show_all_on_empty)
        query: str = text.strip()
        if not query:
            if self.current_request.is_custom_dialog and self.current_request.show_all_on_empty and self.current_request.options:
                self._show_all_custom_options()
            else:
                self._clear_suggestions()
            return

        max_limit: int = self._get_max_suggestions()
        if self.current_request.is_custom_dialog and self.current_request.show_all_on_empty:
            max_limit = max(max_limit, 10)
        scored: List[Tuple[float, Dict[str, str]]] = []

        if self.current_request.is_custom_dialog and self.current_request.options:
            for opt in self.current_request.options:
                sc: float = score_word_and_char_match(query, opt)
                if sc > 0.0:
                    scored.append((sc, {"tool_name": opt, "display": opt, "description": "Dialog option"}))
        else:
            candidates: List[Dict[str, str]] = get_zero_argument_tools()
            for cand in candidates:
                sc_disp: float = score_word_and_char_match(query, cand["display"])
                sc_name: float = score_word_and_char_match(query, cand["tool_name"])
                best_sc: float = max(sc_disp, sc_name)
                if best_sc > 0.0:
                    scored.append((best_sc, cand))

        scored.sort(key=lambda item: item[0], reverse=True)
        top_matches: List[Dict[str, str]] = [item[1] for item in scored[:max_limit]]

        self._render_suggestions(top_matches)

    def _render_suggestions(self, matches: List[Dict[str, str]]) -> None:
        while self.suggestions_layout.count() > 0:
            item = self.suggestions_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

        self._matched_items = matches
        self._selected_index = 0

        if not matches:
            self.divider_line.setVisible(False)
            self.suggestions_container.setVisible(False)
            self.box_frame.adjustSize()
            return

        self.divider_line.setVisible(True)
        self.suggestions_container.setVisible(True)

        for idx, match_item in enumerate(matches):
            btn: QPushButton = QPushButton(match_item["display"])
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            is_sel: bool = (idx == self._selected_index)
            btn.setStyleSheet(self._get_suggestion_qss(is_sel))
            btn.clicked.connect(lambda checked=False, i=idx: self._activate_index(i))
            self.suggestions_layout.addWidget(btn)

        self.box_frame.adjustSize()

    def _get_suggestion_qss(self, selected: bool) -> str:
        if selected:
            return (
                "QPushButton { text-align: left; background-color: rgba(56, 189, 248, 0.18); "
                "color: #ffffff; font-style: italic; font-size: 15px; border: none; "
                "border-radius: 6px; padding: 4px 8px; }"
            )
        return (
            "QPushButton { text-align: left; background: transparent; "
            "color: #e2e8f0; font-style: italic; font-size: 15px; border: none; "
            "border-radius: 6px; padding: 4px 8px; } "
            "QPushButton:hover { background-color: rgba(255, 255, 255, 0.08); color: #ffffff; }"
        )

    def _refresh_selection_highlight(self) -> None:
        for idx in range(self.suggestions_layout.count()):
            item = self.suggestions_layout.itemAt(idx)
            if item and item.widget():
                btn = item.widget()
                if isinstance(btn, QPushButton):
                    btn.setStyleSheet(self._get_suggestion_qss(idx == self._selected_index))

    def _autocomplete_selected_suggestion(self) -> None:
        # Copies and replaces the input box text with the currently highlighted dropdown item when Tab is pressed
        if not self._matched_items:
            return
        safe_idx: int = self._selected_index
        if safe_idx < 0 or safe_idx >= len(self._matched_items):
            safe_idx = 0
        chosen_suggestion: str = str(self._matched_items[safe_idx].get("display", "")).strip()
        if not chosen_suggestion:
            return
        self.input_edit.setText(chosen_suggestion)
        self.input_edit.setCursorPosition(len(chosen_suggestion))

    def focusNextPrevChild(self, next_child: bool) -> bool:
        # Prevents Qt from moving keyboard focus away from the input box on Tab press
        return False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        # Intercepts Tab on the input box for auto-complete and Up/Down/Escape navigation
        if watched is self.input_edit and event.type() == QEvent.Type.KeyPress:
            if isinstance(event, QKeyEvent):
                if event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                    self._autocomplete_selected_suggestion()
                    return True
                if event.key() == Qt.Key.Key_Down and self._matched_items:
                    self._selected_index = (self._selected_index + 1) % len(self._matched_items)
                    self._refresh_selection_highlight()
                    return True
                if event.key() == Qt.Key.Key_Up and self._matched_items:
                    self._selected_index = (self._selected_index - 1) % len(self._matched_items)
                    self._refresh_selection_highlight()
                    return True
                if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    self._on_enter_pressed()
                    return True
                if event.key() == Qt.Key.Key_Escape:
                    self.close_Launcher()
                    return True
        return super().eventFilter(watched, event)

    def _activate_index(self, index: int) -> None:
        # Hides Quick Launch immediately upon picking an option before invoking callbacks/signals
        if 0 <= index < len(self._matched_items):
            chosen: Dict[str, str] = dict(self._matched_items[index])
            is_dialog: bool = self.current_request.is_custom_dialog
            cb: Optional[Callable[[str], None]] = self.current_request.callback
            self.close_Launcher(invoked_by_cancel=False)
            if is_dialog:
                ans: str = chosen["display"]
                if cb is not None:
                    cb(ans)
                self.dialog_answered.emit(ans)
            else:
                self.tool_selected.emit(chosen["tool_name"])

    def _on_enter_pressed(self) -> None:
        # Hides Quick Launch immediately when hitting Enter
        raw_text: str = self.input_edit.text().strip()
        if not raw_text:
            if self._matched_items and 0 <= self._selected_index < len(self._matched_items):
                self._activate_index(self._selected_index)
                return
            self.close_Launcher(invoked_by_cancel=True)
            return

        if self._matched_items and 0 <= self._selected_index < len(self._matched_items):
            self._activate_index(self._selected_index)
            return

        # If in custom dialog mode and user typed custom text
        if self.current_request.is_custom_dialog:
            cb: Optional[Callable[[str], None]] = self.current_request.callback
            self.close_Launcher(invoked_by_cancel=False)
            if cb is not None:
                cb(raw_text)
            self.dialog_answered.emit(raw_text)
            return

        # Hand off unmatched freeform text to the 3-Pane Chat GUI for Main LLM execution
        self.close_Launcher(invoked_by_cancel=False)
        self.handoff_to_chat.emit(raw_text)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            self._autocomplete_selected_suggestion()
        elif event.key() == Qt.Key.Key_Escape:
            self.close_Launcher(invoked_by_cancel=True)
        elif event.key() == Qt.Key.Key_Down and self._matched_items:
            self._selected_index = (self._selected_index + 1) % len(self._matched_items)
            self._refresh_selection_highlight()
        elif event.key() == Qt.Key.Key_Up and self._matched_items:
            self._selected_index = (self._selected_index - 1) % len(self._matched_items)
            self._refresh_selection_highlight()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        # Clicking outside the Quick Launch box never hides it; only Hotkey or Esc closes the UI
        self.input_edit.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        super().mousePressEvent(event)

    def _force_topmost_and_focus(self) -> None:
        # Promotes QuickLaunchWindow to the top of the OS z-order stack above Chat GUI and Settings UI
        if not self.isVisible():
            return
        if sys.platform == "win32":
            try:
                import ctypes
                hwnd: int = int(self.winId())
                # HWND_TOPMOST = -1, SWP_NOSIZE = 0x0001, SWP_NOMOVE = 0x0002, SWP_SHOWWINDOW = 0x0040
                ctypes.windll.user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)
                ctypes.windll.user32.BringWindowToTop(hwnd)
                ctypes.windll.user32.SetForegroundWindow(hwnd)
            except Exception as exc:
                logger.debug(f"Win32 topmost promotion skipped: {exc}")
        self.raise_()
        self.activateWindow()
        self.input_edit.setFocus(Qt.FocusReason.ActiveWindowFocusReason)

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        fit_overlay_to_cursor_screen(self)
        self._update_static_anchor()
        self._force_topmost_and_focus()
        QTimer.singleShot(30, self._force_topmost_and_focus)
        QTimer.singleShot(100, self._force_topmost_and_focus)

    def close_Launcher(self, invoked_by_cancel: bool = True) -> None:
        if not self.isVisible():
            return
        dismiss_cb: Optional[Callable[[], None]] = (
            self.current_request.on_dismiss_callback if invoked_by_cancel else None
        )
        self._clear_suggestions()
        self.hide()
        if dismiss_cb is not None:
            try:
                dismiss_cb()
            except Exception as exc:
                logger.error(f"QuickLaunch dismiss callback error: {exc}", exc_info=True)
        self.window_dismissed.emit()


class QuickLaunchManager(QObject):
    # Emits when a zero-argument tool is chosen in Quick Launch
    zero_arg_tool_triggered: Signal = Signal(str)
    # Emits when freeform prompt is handed off to Chat GUI
    freeform_prompt_handoff: Signal = Signal(str)
    # Emits when switching directly to Chat GUI
    switch_to_chat_requested: Signal = Signal()

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._queue: Deque[QuickLaunchRequest] = deque()
        # Lazily instantiated only after QApplication is constructed
        self._window: Optional[QuickLaunchWindow] = None

    def _ensure_window(self) -> QuickLaunchWindow:
        # Lazily creates QuickLaunchWindow after QApplication exists
        if self._window is None:
            self._window = QuickLaunchWindow()
            self._window.tool_selected.connect(self._on_tool_selected)
            self._window.handoff_to_chat.connect(self._on_handoff_to_chat)
            self._window.window_dismissed.connect(self._on_window_dismissed)
        return self._window

    @property
    def window(self) -> QuickLaunchWindow:
        return self._ensure_window()

    def is_visible(self) -> bool:
        if self._window is None:
            return False
        return self._window.isVisible()

    def show_standard_launcher(self) -> None:
        # Enqueues or displays the standard Quick Launch command prompt
        req = QuickLaunchRequest(
            question="What’s on your mind?",
            options=None,
            callback=None,
            is_custom_dialog=False,
        )
        self.enqueue_request(req)

    def enqueue_dialog(
        self,
        question: str = "",
        options: Optional[List[str]] = None,
        callback: Optional[Callable[[str], None]] = None,
        title: str = "",
        choices: Optional[List[str]] = None,
        placeholder: str = "",
        on_dismiss_callback: Optional[Callable[[], None]] = None,
        show_all_on_empty: bool = False,
    ) -> None:
        # Public API for extensions/scripts to enqueue a custom question & answer array dialog
        resolved_question: str = title or question or "Select an option"
        resolved_options: List[str] = list(choices if choices is not None else (options or []))
        req = QuickLaunchRequest(
            question=resolved_question,
            options=resolved_options,
            callback=callback,
            on_dismiss_callback=on_dismiss_callback,
            is_custom_dialog=True,
            show_all_on_empty=show_all_on_empty,
            placeholder=placeholder,
        )
        self.enqueue_request(req)

    def enqueue_request(self, request: QuickLaunchRequest) -> None:
        # Ensures only 1 Quick Launch is displayed at a time via FIFO queue
        win: QuickLaunchWindow = self._ensure_window()
        if win.isVisible():
            # Avoid queuing duplicate standard launchers if already open
            if not request.is_custom_dialog and not win.current_request.is_custom_dialog:
                return
            self._queue.append(request)
            logger.info(f"QuickLaunch already open; queued request '{request.question}' (queue size={len(self._queue)})")
            return

        self._display_request(request)

    def _display_request(self, request: QuickLaunchRequest) -> None:
        win: QuickLaunchWindow = self._ensure_window()
        win.configure_request(request)
        fit_overlay_to_cursor_screen(win)
        win._update_static_anchor()
        win.show()
        win._force_topmost_and_focus()
        QTimer.singleShot(35, win._force_topmost_and_focus)

    def hide_current(self) -> None:
        if self._window is not None and self._window.isVisible():
            self._window.hide()

    def _on_window_dismissed(self) -> None:
        # Automatically pops and displays the next queued Quick Launch dialog if any exist
        if len(self._queue) > 0:
            next_req: QuickLaunchRequest = self._queue.popleft()
            QTimer.singleShot(80, lambda r=next_req: self._display_request(r))

    def _on_tool_selected(self, tool_name: str) -> None:
        logger.info(f"QuickLaunch selected zero-argument tool: '{tool_name}'")
        self.zero_arg_tool_triggered.emit(tool_name)

    def _on_handoff_to_chat(self, prompt_text: str) -> None:
        logger.info(f"QuickLaunch handing off freeform prompt to Chat GUI: '{prompt_text}'")
        self.freeform_prompt_handoff.emit(prompt_text)


# Global singleton Quick Launch manager (safe at import time; creates QWidget lazily)
quick_launch: QuickLaunchManager = QuickLaunchManager()
