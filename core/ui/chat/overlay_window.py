from __future__ import annotations
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QMoveEvent,
    QPixmap,
    QResizeEvent,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from core.llm.ollama_workers import resolve_vram_aware_num_ctx
from core.chat import (
    OllamaChatWorker,
    OllamaHealthCheckWorker,
    SessionRenameWorker,
    _normalize_tool_arguments,
    chat_session_manager,
    download_remote_image_to_attachments,
    resolve_ethorax_path,
    save_chat_image_bytes,
    save_chat_pdf_bytes,
    warm_up_both_models,
)
from core.create_extension import CreateExtensionDialog
from core.deep_research import DeepResearchWorker
from core.logger import logger
from core.mesh import MeshRpcWorker, mesh_manager
from core.notification import (
    ETHORAX_WORDMARK_SVG,
    get_cursor_screen,
    load_ethorax_icon,
    load_svg_pixmap,
    notification_manager,
    theme_manager,
)
from core.theme import build_scrollbar_qss, color_with_alpha, get_colors
from core.prompt_overlay import prompt_overlay
from core.searxng import searxng_manager
from core.settings import (
    SettingsDialog,
    get_app_metadata,
    get_configured_main_model,
    get_configured_slm_model,
    get_configured_tool_filter_model,
    get_configured_vlm_model,
    get_os_username,
    load_settings,
    save_settings,
    settings_notifier,
    update_setting,
)
from core.memory import (
    MemoryExtractWorker,
    collect_injection_for_prompt,
    get_all_memory_entries,
    match_memory_candidates,
    should_attempt_memory_extraction,
)
from core.tool_registry import tool_registry
from core.toolextractor import SLMFilterWorker, ToolPruneWorker, tool_extractor
from core.ui.chat.input_bar import (
    SUPPORTED_IMAGE_SUFFIXES,
    SUPPORTED_PDF_SUFFIXES,
    ActiveToolsBar,
    ChatPromptInput,
)
from core.ui.chat.clarification_form import ClarificationFormCard
from core.ui.chat.media_preview import ClickableImageLabel, ImagePreviewDialog
from core.ui.chat.steps_card import AIStepsCard
from core.ui.widgets import (
    CollapsibleMessageCard,
    MarkdownBubbleView,
    build_centered_plus_icon,
    clear_layout,
    extract_markdown_image_urls,
    style_combobox_popup,
)


# Base directory for loading brand assets
BASE_DIR: Path = Path(__file__).resolve().parent.parent.parent.parent


class ChatOverlayWindow(QWidget):
    # Emits when chat window hides or closes to tray
    overlay_closed: Signal = Signal()
    # Emits when exit_app command is executed
    app_exit_requested: Signal = Signal()
    # Emits when restart_app command is executed
    app_restart_requested: Signal = Signal()
    # Emits when reload_extensions command is executed
    reload_extensions_requested: Signal = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)

        # Standard bordered, resizable desktop window that remembers size & screen-relative position
        self.setWindowFlags(Qt.WindowType.Window)
        self.setWindowTitle("Ethorax")
        self.setWindowIcon(load_ethorax_icon())
        self.setMinimumSize(880, 560)
        self.setAcceptDrops(True)

        self._is_processing: bool = False
        self._user_stop_requested: bool = False
        self._is_restoring_geometry: bool = False
        self._tools_dirty: bool = False
        self._current_slm_worker: Optional[SLMFilterWorker] = None
        self._current_chat_worker: Optional[OllamaChatWorker] = None
        self._current_research_worker: Optional[DeepResearchWorker] = None
        # Pool of active QThreads to prevent premature C++ QThread destruction
        self._running_workers: Set[QThread] = set()
        self._candidate_tool_names: List[str] = []
        self._last_preview_tools: List[str] = []
        self._memory_candidates: List[Dict[str, Any]] = []
        self._session_injected_memories: Dict[str, str] = {}
        self._session_active_tools: List[str] = []
        self._turn_tool_names: List[str] = []
        self._pending_turn_saved_memories: List[Dict[str, Any]] = []
        self._current_prune_worker: Optional[ToolPruneWorker] = None
        self._current_mem_extract_worker: Optional[MemoryExtractWorker] = None
        self._last_submitted_user_prompt: str = ""
        self._latest_user_widget: Optional[QWidget] = None
        self._assistant_bubbles: List[MarkdownBubbleView] = []
        self._user_bubbles: List[Tuple[QWidget, QLabel]] = []

        self._scroll_timer: QTimer = QTimer(self)
        self._scroll_timer.setSingleShot(True)
        self._scroll_timer.setInterval(25)
        self._scroll_timer.timeout.connect(self._apply_scroll_to_bottom)

        self._scroll_settle_timer: QTimer = QTimer(self)
        self._scroll_settle_timer.setSingleShot(True)
        self._scroll_settle_timer.setInterval(110)
        self._scroll_settle_timer.timeout.connect(self._apply_scroll_to_bottom)
        self._turn_collected_image_paths: List[str] = []
        self._pending_user_prompt: Optional[str] = None
        self._pending_user_msg_index: Optional[int] = None
        self._pending_images: List[Dict[str, Any]] = []
        self._pending_pdfs: List[Dict[str, Any]] = []
        self._deep_research_mode: bool = False
        self._web_search_mode: bool = False
        self._turn_start_ts: float = 0.0
        self._last_prompt_tokens: int = 0
        self._last_max_ctx: int = 0
        self._inline_status_widget: Optional[QFrame] = None
        self._active_ai_steps_card: Optional[AIStepsCard] = None
        self._active_tools_bar: Optional[ActiveToolsBar] = None
        self._active_clarification_card: Optional[ClarificationFormCard] = None
        self._pending_clarification_ctx: Optional[Dict[str, Any]] = None
        self._streaming_bubble: Optional[MarkdownBubbleView] = None
        self._streaming_wrapper: Optional[QWidget] = None
        self._streaming_text_buffer: str = ""
        self._active_request_model: str = ""
        self._active_request_session_id: str = ""
        self._tool_call_depth: int = 0
        self._executed_tools_in_turn: Set[str] = set()
        self._executed_call_signatures: Set[str] = set()
        self._react_nudge_count: int = 0

        # Remote Mesh machine control state ("local" or paired peer node_id)
        self._target_machine_id: str = "local"
        self._target_machine_name: str = mesh_manager.get_node_identity()[1]
        self._last_machine_status_suffix: str = ""
        self._slm_dot_state: str = "success"
        self._mem_dot_state: str = "accent"
        self._last_eval_tokens: int = 0
        self._remote_state: Optional[Dict[str, Any]] = None
        self._current_remote_slm_worker: Optional[MeshRpcWorker] = None

        # Debounce timer for SLM real-time speculative filtering
        self.slm_debounce_timer: QTimer = QTimer(self)
        self.slm_debounce_timer.setSingleShot(True)
        self.slm_debounce_timer.timeout.connect(self._on_debounce_timer_timeout)

        # Debounce timer for persisting resized/repositioned window geometry cleanly
        self._geom_save_timer: QTimer = QTimer(self)
        self._geom_save_timer.setSingleShot(True)
        self._geom_save_timer.setInterval(250)
        self._geom_save_timer.timeout.connect(self._persist_window_geometry)

        self._init_ui()
        self.installEventFilter(self)
        self.input_field.installEventFilter(self)
        self.transcript_scroll.viewport().installEventFilter(self)

        # Window-wide Escape shortcut hides the Chat UI cleanly from any focused child widget
        self._esc_shortcut: QShortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._esc_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        self._esc_shortcut.activated.connect(self._hide_overlay_on_escape)

        self._apply_theme_styles()
        self._restore_window_geometry()
        self._load_initial_session()
        self._update_tool_pills([])
        self._refresh_machine_dropdown()
        self._fetch_available_ollama_models()
        self.on_searxng_status_changed(searxng_manager.is_available(), searxng_manager.get_active_url())

        # Subscribe to live settings, theme, and Mesh peer/session updates
        settings_notifier.all_settings_reloaded.connect(self._on_settings_saved)
        theme_manager.theme_changed.connect(self._apply_theme_styles)
        mesh_manager.peers_updated.connect(self._refresh_machine_dropdown)
        mesh_manager.remote_sessions_changed.connect(self._on_remote_sessions_changed)

    def _is_viewing_request_session(self) -> bool:
        req_sid: str = str(self._active_request_session_id or "").strip()
        if not req_sid:
            return True
        cur_sid: str = str(chat_session_manager.active_session_id or "").strip()
        return cur_sid == req_sid

    def _load_target_session_without_switching_view(self, target_session_id: str) -> Dict[str, Any]:
        clean_target: str = str(target_session_id or "").strip()
        prev_active_id: Optional[str] = chat_session_manager.active_session_id
        if clean_target:
            loaded: Optional[Dict[str, Any]] = chat_session_manager.load_session(clean_target)
            if prev_active_id and prev_active_id != clean_target:
                chat_session_manager.active_session_id = prev_active_id
            if loaded is not None:
                return loaded
        return chat_session_manager.get_or_create_active_session()

    def _is_worker_running(self, worker: Optional[QThread]) -> bool:
        # Safely checks if a QThread wrapper still points to a live C++ object that is currently running
        if worker is None:
            return False
        try:
            return bool(worker.isRunning())
        except RuntimeError:
            return False

    def _register_worker(self, worker: QThread) -> None:
        # Retains reference to running QThread until finished and clears pointer references before deleteLater
        self._running_workers.add(worker)

        def _cleanup() -> None:
            if self._current_slm_worker is worker:
                self._current_slm_worker = None
            if self._current_chat_worker is worker:
                self._current_chat_worker = None
            if self._current_research_worker is worker:
                self._current_research_worker = None
            if self._current_prune_worker is worker:
                self._current_prune_worker = None
            if self._current_mem_extract_worker is worker:
                self._current_mem_extract_worker = None
            self._running_workers.discard(worker)
            try:
                worker.deleteLater()
            except RuntimeError:
                logger.debug("Worker C++ object was already deleted during cleanup.")

        worker.finished.connect(_cleanup)

    def _init_ui(self) -> None:
        # Edge-to-edge full-window container for the bordered resizable 3-pane workspace
        outer_layout: QVBoxLayout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        self.card_container: QFrame = QFrame(self)
        self.card_container.setObjectName("cardContainer")
        self.card_container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        card_layout: QHBoxLayout = QHBoxLayout(self.card_container)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        # Left Pane: Session History
        self.left_pane: QWidget = self._build_left_pane()
        self.left_pane.setMinimumWidth(210)
        self.left_pane.setMaximumWidth(280)
        card_layout.addWidget(self.left_pane, 2)

        # Divider line 1
        div1: QFrame = QFrame()
        div1.setObjectName("paneDivider")
        div1.setFrameShape(QFrame.Shape.VLine)
        div1.setFixedWidth(1)
        card_layout.addWidget(div1)

        # Center Pane: Transcript & Input
        self.center_pane: QWidget = self._build_center_pane()
        self.center_pane.setMinimumWidth(420)
        card_layout.addWidget(self.center_pane, 5)

        # Divider line 2
        div2: QFrame = QFrame()
        div2.setObjectName("paneDivider")
        div2.setFrameShape(QFrame.Shape.VLine)
        div2.setFixedWidth(1)
        card_layout.addWidget(div2)

        # Right Pane: Speculative SLM Tools & Mesh Control
        self.right_pane: QWidget = self._build_right_pane()
        self.right_pane.setMinimumWidth(220)
        self.right_pane.setMaximumWidth(300)
        card_layout.addWidget(self.right_pane, 2)

        outer_layout.addWidget(self.card_container)


        # ETHORAX_INITIAL_FILTER_SEED
        try:
            self._update_tool_pills(list(getattr(self, "_session_active_tools", []) or []))
            self._refresh_memory_candidates_ui()
        except Exception:
            pass
    def _restore_window_geometry(self) -> None:
        # Restores remembered size and screen-relative position onto the monitor containing the cursor
        settings: Dict[str, Any] = load_settings()
        saved_w: int = int(settings.get("chat_win_width", 1180) or 1180)
        saved_h: int = int(settings.get("chat_win_height", 720) or 720)
        saved_dx: int = int(settings.get("chat_win_offset_x", -1))
        saved_dy: int = int(settings.get("chat_win_offset_y", -1))

        screen = get_cursor_screen()
        self._is_restoring_geometry = True
        try:
            if screen is not None:
                avail = screen.availableGeometry()
                target_w: int = min(max(self.minimumWidth(), saved_w), max(self.minimumWidth(), avail.width()))
                target_h: int = min(max(self.minimumHeight(), saved_h), max(self.minimumHeight(), avail.height()))
                if saved_dx >= 0 and saved_dy >= 0:
                    max_dx: int = max(0, avail.width() - target_w)
                    max_dy: int = max(0, avail.height() - target_h)
                    target_x: int = avail.x() + min(saved_dx, max_dx)
                    target_y: int = avail.y() + min(saved_dy, max_dy)
                else:
                    target_x = avail.x() + max(0, (avail.width() - target_w) // 2)
                    target_y = avail.y() + max(0, (avail.height() - target_h) // 2)
                self.resize(target_w, target_h)
                self.move(target_x, target_y)
            else:
                self.resize(max(self.minimumWidth(), saved_w), max(self.minimumHeight(), saved_h))
        finally:
            self._is_restoring_geometry = False

    def _persist_window_geometry(self) -> None:
        # Persists current Chat UI size and screen-relative offset quietly to settings.json
        if self._is_restoring_geometry:
            return
        if self.isMinimized() or self.isMaximized():
            return
        width: int = max(self.minimumWidth(), int(self.width()))
        height: int = max(self.minimumHeight(), int(self.height()))

        screen = self.screen() or get_cursor_screen()
        offset_x: int = -1
        offset_y: int = -1
        if screen is not None:
            avail = screen.availableGeometry()
            pos = self.pos()
            offset_x = max(0, int(pos.x() - avail.x()))
            offset_y = max(0, int(pos.y() - avail.y()))

        settings: Dict[str, Any] = load_settings()
        if (
            int(settings.get("chat_win_width", 0)) == width
            and int(settings.get("chat_win_height", 0)) == height
            and int(settings.get("chat_win_offset_x", -1)) == offset_x
            and int(settings.get("chat_win_offset_y", -1)) == offset_y
        ):
            return

        settings["chat_win_width"] = width
        settings["chat_win_height"] = height
        settings["chat_win_offset_x"] = offset_x
        settings["chat_win_offset_y"] = offset_y
        save_settings(settings)

    def _configure_transparent_scroll_area(self, scroll: QScrollArea) -> None:
        # Ensures QScrollArea and its viewport remain transparent and inherit live themed scrollbars
        scroll.setObjectName("chatTransparentScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setAutoFillBackground(False)
        viewport: QWidget = scroll.viewport()
        viewport.setObjectName("chatTransparentViewport")
        viewport.setAutoFillBackground(False)

    def _set_slm_status_dot(self, state: str = "success") -> None:
        self._slm_dot_state = state
        if hasattr(self, "slm_status_dot"):
            c: Dict[str, str] = get_colors()
            fg: str = c.get(state, c["success"])
            self.slm_status_dot.setStyleSheet(f"color: {fg}; font-size: 10px; background: transparent; border: none;")

    def _set_mem_status_dot(self, state: str = "accent") -> None:
        self._mem_dot_state = state
        if hasattr(self, "mem_status_dot"):
            c: Dict[str, str] = get_colors()
            fg: str = c.get(state, c["accent"])
            self.mem_status_dot.setStyleSheet(f"color: {fg}; font-size: 10px; background: transparent; border: none;")

    def _apply_theme_styles(self, _theme_payload: Optional[Dict[str, Any]] = None) -> None:
        # Dynamically styles the entire 3-pane Chat UI and all live child widgets using OKLCH theme tokens
        c: Dict[str, str] = get_colors()
        scrollbar_qss: str = build_scrollbar_qss(c)
        accent_border: str = color_with_alpha(c["accent"], 0.36)
        accent_hover_bg: str = color_with_alpha(c["accent"], 0.24)

        self.setStyleSheet(
            f"""
            ChatOverlayWindow {{
                background-color: {c["bg_canvas"]};
                color: {c["text_primary"]};
                font-family: 'Segoe UI', system-ui, sans-serif;
            }}
            QToolTip {{
                background-color: {c["bg_elevated"]};
                color: {c["text_primary"]};
                border: 1px solid {c["border_strong"]};
                border-radius: 4px;
                padding: 4px 8px;
            }}
            """
        )
        self.card_container.setStyleSheet(
            f"""
            QFrame#cardContainer {{
                background-color: {c["bg_canvas"]};
                border: none;
                border-radius: 0px;
            }}
            QWidget#leftPane, QWidget#rightPane {{
                background-color: {c["bg_canvas"]};
            }}
            QWidget#centerPane {{
                background-color: {c["bg_surface"]};
            }}
            QWidget#sessionListWidget, QWidget#transcriptContainer, QWidget#toolsWidget, QWidget#memContainer,
            QWidget#chatTransparentViewport, QScrollArea#chatTransparentScroll {{
                background: transparent;
                background-color: transparent;
                border: none;
            }}
            QAbstractScrollArea::corner {{
                background: transparent;
            }}
            QFrame#paneDivider, QFrame#sectionDivider {{
                background-color: {c["border_subtle"]};
                border: none;
            }}
            QFrame#leftFooterBox {{
                border-top: 1px solid {c["border_subtle"]};
                padding-top: 8px;
                background: transparent;
            }}
            QLabel {{
                background: transparent;
                border: none;
                color: {c["text_secondary"]};
            }}
            QLabel#paneHeaderLabel {{
                font-size: 13px;
                font-weight: 700;
                color: {c["text_muted"]};
                letter-spacing: 0.4px;
            }}
            QLabel#paneAccentCount {{
                color: {c["accent"]};
                font-size: 10px;
                font-family: monospace;
                font-weight: 700;
            }}
            QLabel#paneMonoMuted {{
                font-size: 10px;
                color: {c["text_muted"]};
                font-family: monospace;
            }}
            QLabel#paneStatusLabel {{
                color: {c["text_secondary"]};
                font-size: 11px;
                font-weight: 600;
            }}
            QLabel#brandLogoFallback {{
                color: {c["text_primary"]};
                font-weight: 800;
                font-size: 11px;
            }}
            QLabel#brandVersionLabel {{
                color: {c["text_muted"]};
                font-size: 11px;
                font-weight: 600;
                font-family: monospace;
            }}
            QLabel#brandPlatformLabel {{
                color: {c["text_disabled"]};
                font-size: 10px;
                font-family: monospace;
            }}
            QLabel#sessionTitleLabel {{
                font-size: 15px;
                font-weight: 700;
                color: {c["text_primary"]};
            }}
            QLabel#modelTagLabel {{
                color: {c["text_muted"]};
                font-size: 11px;
                font-weight: 600;
            }}
            QComboBox#mainModelCombo {{
                background-color: {c["accent_muted"]};
                color: {c["accent_bright"]};
                border: 1px solid {accent_border};
                border-radius: 6px;
                padding: 3px 10px;
                font-size: 11px;
                font-weight: 700;
                font-family: monospace;
            }}
            QComboBox#mainModelCombo:hover {{
                background-color: {accent_hover_bg};
                border: 1px solid {c["accent"]};
            }}
            QComboBox#mainModelCombo::drop-down {{
                border: none;
                width: 18px;
            }}
            QPushButton#quickSettingsBtn {{
                background-color: {c["bg_elevated"]};
                color: {c["text_secondary"]};
                border: 1px solid {c["border_subtle"]};
                border-radius: 6px;
                padding: 4px 10px;
                font-size: 11px;
                font-weight: 600;
            }}
            QPushButton#quickSettingsBtn:hover {{
                background-color: {c["bg_hover"]};
                color: {c["text_primary"]};
            }}
            QPushButton#newChatBtn {{
                background-color: {c["accent_muted"]};
                color: {c["accent_bright"]};
                border: 1px solid {accent_border};
                border-radius: 8px;
                padding: 8px 12px;
                font-weight: 600;
                font-size: 13px;
            }}
            QPushButton#newChatBtn:hover {{
                background-color: {accent_hover_bg};
                border-color: {c["accent"]};
            }}
            QPushButton#refreshPeersBtn {{
                background-color: {c["bg_elevated"]};
                color: {c["text_secondary"]};
                border: 1px solid {c["border_subtle"]};
                border-radius: 6px;
                font-size: 14px;
                font-weight: 700;
            }}
            QPushButton#refreshPeersBtn:hover {{
                background-color: {c["accent_muted"]};
                color: {c["accent_bright"]};
                border-color: {accent_border};
            }}
            QPushButton#meshBackLocalBtn {{
                background-color: {c["secondary_muted"]};
                color: {c["secondary_fg"]};
                border: 1px solid {color_with_alpha(c["secondary_fg"], 0.55)};
                border-radius: 7px;
                padding: 6px 10px;
                font-size: 11px;
                font-weight: 800;
            }}
            QPushButton#meshBackLocalBtn:hover {{
                background-color: {c["secondary"]};
                color: {c["on_secondary"]};
            }}
            QFrame#pendingAttachmentsBar {{
                background-color: {c["bg_card"]};
                border: 1px solid {accent_border};
                border-radius: 9px;
            }}
            QPlainTextEdit#chatPromptInput {{
                background-color: {c["bg_input"]};
                border: 1px solid {c["border_strong"]};
                border-radius: 10px;
                padding: 10px 14px;
                color: {c["text_primary"]};
                font-size: 14px;
            }}
            QPlainTextEdit#chatPromptInput:focus {{
                border: 1px solid {c["border_focus"]};
                background-color: {c["bg_input_focus"]};
            }}
            QFrame#inlineStatusCard {{
                background-color: {c["accent_muted"]};
                border: 1px solid {accent_border};
                border-radius: 10px;
            }}
            QLabel#inlineStatusDot {{
                color: {c["accent"]};
                font-size: 13px;
                font-weight: bold;
            }}
            QLabel#inlineStatusModelTag {{
                background-color: {accent_hover_bg};
                color: {c["accent_bright"]};
                border-radius: 4px;
                padding: 1px 6px;
                font-size: 10px;
                font-weight: 700;
                font-family: monospace;
            }}
            QLabel#inlineStatusText {{
                color: {c["text_primary"]};
                font-size: 12px;
                font-style: italic;
            }}
            QLabel#userSenderLabel {{
                color: {c["accent"]};
                font-size: 10px;
                font-weight: 700;
                font-family: monospace;
                padding-right: 4px;
                background: transparent;
            }}
            QLabel#assistantSenderLabel {{
                color: {c["secondary_fg"]};
                font-size: 10px;
                font-weight: 700;
                font-family: monospace;
                padding-left: 4px;
                background: transparent;
            }}
            QLabel#userMessageBubble {{
                background-color: {c["bg_user_bubble"]};
                color: {c["on_primary"]};
                border: none;
                border-radius: 12px;
                padding: 10px 14px;
                font-size: 13px;
            }}
            QLabel#pdfAttachBadge {{
                background-color: {c["error_bg"]};
                color: {c["error"]};
                border: 1px solid {c["error_border"]};
                border-radius: 7px;
                padding: 4px 9px;
                font-size: 11px;
                font-weight: 600;
                font-family: monospace;
            }}
            QLabel#msgDurationLabel {{
                color: {c["text_muted"]};
                font-size: 10px;
                font-family: monospace;
                padding-left: 4px;
                background: transparent;
            }}
            QPushButton#branchMsgBtn {{
                background-color: {c["bg_card"]};
                color: {c["text_muted"]};
                border: 1px solid {c["border_subtle"]};
                border-radius: 6px;
                padding: 2px 9px;
                font-size: 10px;
                font-weight: 600;
            }}
            QPushButton#branchMsgBtn:hover {{
                background-color: {c["accent_muted"]};
                border-color: {color_with_alpha(c["accent"], 0.50)};
                color: {c["accent_bright"]};
            }}
            {scrollbar_qss}
            """
        )

        if hasattr(self, "combo_main_model"):
            style_combobox_popup(self.combo_main_model)
        if hasattr(self, "combo_target_machine"):
            style_combobox_popup(self.combo_target_machine)
        if hasattr(self, "btn_plus_menu"):
            self._apply_plus_button_style()
        if hasattr(self, "btn_send"):
            self._set_send_button_running(self._is_processing)
        if hasattr(self, "lbl_token_usage"):
            self._update_token_usage_label(
                self._last_prompt_tokens,
                self._last_eval_tokens,
                self._last_max_ctx or resolve_vram_aware_num_ctx(),
            )
        self._set_slm_status_dot(self._slm_dot_state)
        self._set_mem_status_dot(self._mem_dot_state)
        if hasattr(self, "mesh_ctrl_box"):
            self._update_machine_status_label(self._last_machine_status_suffix)
        if hasattr(self, "session_list_layout"):
            self._refresh_session_list()
        if hasattr(self, "tools_layout"):
            self._update_tool_pills(self._candidate_tool_names)
        if hasattr(self, "mem_layout"):
            self._refresh_memory_candidates_ui()
        if hasattr(self, "pending_attachments_layout"):
            self._refresh_pending_attachments_bar()

        for widget_cls in (MarkdownBubbleView, CollapsibleMessageCard, AIStepsCard, ActiveToolsBar, ClickableImageLabel, ClarificationFormCard):
            for child in self.findChildren(widget_cls):
                try:
                    child.refresh_theme()
                except RuntimeError:
                    continue

    def _build_left_pane(self) -> QWidget:
        # Constructs the Left Pane for conversation session history with Rename/Delete & Brand Logo
        pane: QWidget = QWidget()
        pane.setObjectName("leftPane")
        layout: QVBoxLayout = QVBoxLayout(pane)
        layout.setContentsMargins(14, 16, 14, 14)
        layout.setSpacing(10)

        header_lbl: QLabel = QLabel("Sessions")
        header_lbl.setObjectName("paneHeaderLabel")
        layout.addWidget(header_lbl)

        self.btn_new_chat: QPushButton = QPushButton("+ New Chat")
        self.btn_new_chat.setObjectName("newChatBtn")
        self.btn_new_chat.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_new_chat.clicked.connect(self._create_new_session)
        layout.addWidget(self.btn_new_chat)

        self.session_scroll: QScrollArea = QScrollArea()
        self._configure_transparent_scroll_area(self.session_scroll)

        self.session_list_widget: QWidget = QWidget()
        self.session_list_widget.setObjectName("sessionListWidget")
        self.session_list_widget.setAutoFillBackground(False)
        self.session_list_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.session_list_widget.setStyleSheet("background: transparent; background-color: transparent;")
        self.session_list_layout: QVBoxLayout = QVBoxLayout(self.session_list_widget)
        self.session_list_layout.setContentsMargins(0, 0, 0, 0)
        self.session_list_layout.setSpacing(5)
        self.session_list_layout.addStretch()

        self.session_scroll.setWidget(self.session_list_widget)
        layout.addWidget(self.session_scroll, 1)

        footer_box: QFrame = QFrame()
        footer_box.setObjectName("leftFooterBox")
        footer_layout: QHBoxLayout = QHBoxLayout(footer_box)
        footer_layout.setContentsMargins(2, 6, 2, 2)
        footer_layout.setSpacing(8)

        logo_lbl: QLabel = QLabel()
        scaled_pix: QPixmap = load_svg_pixmap(ETHORAX_WORDMARK_SVG, height=18)
        if not scaled_pix.isNull():
            logo_lbl.setPixmap(scaled_pix)
        else:
            logo_lbl.setText("ETHORAX")
            logo_lbl.setObjectName("brandLogoFallback")
        footer_layout.addWidget(logo_lbl)

        meta: Dict[str, Any] = get_app_metadata()
        version_str: str = str(meta.get("version", "1.0.0"))
        self.version_lbl: QLabel = QLabel(f"v{version_str}")
        self.version_lbl.setObjectName("brandVersionLabel")
        footer_layout.addWidget(self.version_lbl)
        footer_layout.addStretch()

        platform_tag: QLabel = QLabel("Win32" if sys.platform == "win32" else "Linux")
        platform_tag.setObjectName("brandPlatformLabel")
        footer_layout.addWidget(platform_tag)

        layout.addWidget(footer_box)

        return pane

    def _build_center_pane(self) -> QWidget:
        # Constructs the Center Pane for chat transcript and command input
        pane: QWidget = QWidget()
        pane.setObjectName("centerPane")
        layout: QVBoxLayout = QVBoxLayout(pane)
        layout.setContentsMargins(22, 16, 22, 16)
        layout.setSpacing(10)

        header_box: QHBoxLayout = QHBoxLayout()
        header_box.setSpacing(8)

        self.lbl_session_title: QLabel = QLabel("Active Session")
        self.lbl_session_title.setObjectName("sessionTitleLabel")
        self.lbl_session_title.setMinimumWidth(0)
        self.lbl_session_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        header_box.addWidget(self.lbl_session_title, 1)

        model_tag_lbl: QLabel = QLabel("Model:")
        model_tag_lbl.setObjectName("modelTagLabel")
        header_box.addWidget(model_tag_lbl)

        self.combo_main_model: QComboBox = QComboBox()
        self.combo_main_model.setObjectName("mainModelCombo")
        self.combo_main_model.setCursor(Qt.CursorShape.PointingHandCursor)
        self.combo_main_model.setToolTip("Quick-pick active Ollama model (populated dynamically from Ollama)")
        self.combo_main_model.setMinimumWidth(115)
        self.combo_main_model.setMaximumWidth(230)
        style_combobox_popup(self.combo_main_model)
        self.combo_main_model.currentTextChanged.connect(self._on_main_model_combo_changed)
        header_box.addWidget(self.combo_main_model)

        self.lbl_token_usage: QLabel = QLabel("0 / 4,096 tok (0%)")
        self.lbl_token_usage.setToolTip("Tokens fed into Ollama vs. hardware/VRAM-safe context window")
        header_box.addWidget(self.lbl_token_usage)

        self.btn_settings_quick: QPushButton = QPushButton("Settings")
        self.btn_settings_quick.setObjectName("quickSettingsBtn")
        self.btn_settings_quick.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_settings_quick.clicked.connect(lambda: self._open_settings_dialog("general"))
        header_box.addWidget(self.btn_settings_quick)

        layout.addLayout(header_box)

        self.transcript_scroll: QScrollArea = QScrollArea()
        self._configure_transparent_scroll_area(self.transcript_scroll)

        self.transcript_container: QWidget = QWidget()
        self.transcript_container.setObjectName("transcriptContainer")
        self.transcript_container.setAutoFillBackground(False)
        self.transcript_container.setStyleSheet("background: transparent; background-color: transparent;")
        self.transcript_layout: QVBoxLayout = QVBoxLayout(self.transcript_container)
        self.transcript_layout.setContentsMargins(4, 4, 8, 4)
        self.transcript_layout.setSpacing(12)

        self.transcript_scroll.setWidget(self.transcript_container)
        layout.addWidget(self.transcript_scroll, 1)

        self.pending_attachments_bar: QFrame = QFrame()
        self.pending_attachments_bar.setObjectName("pendingAttachmentsBar")
        self.pending_attachments_bar.setVisible(False)
        self.pending_attachments_layout: QHBoxLayout = QHBoxLayout(self.pending_attachments_bar)
        self.pending_attachments_layout.setContentsMargins(8, 6, 8, 6)
        self.pending_attachments_layout.setSpacing(8)
        layout.addWidget(self.pending_attachments_bar)

        # Input Row: Geometrically Centered '+' Expand Menu + Prompt Box + Run Button
        input_box: QHBoxLayout = QHBoxLayout()
        input_box.setSpacing(8)

        self.btn_plus_menu: QPushButton = QPushButton("")
        self.btn_plus_menu.setFixedSize(42, 44)
        self.btn_plus_menu.setIconSize(QSize(18, 18))
        self.btn_plus_menu.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_plus_menu.setToolTip("Attach image, attach PDF, or toggle AI Web Search / Deep Research")
        self._apply_plus_button_style()
        self.btn_plus_menu.clicked.connect(self._open_plus_menu)
        input_box.addWidget(self.btn_plus_menu, 0, Qt.AlignmentFlag.AlignBottom)

        self.input_field: ChatPromptInput = ChatPromptInput()
        self.input_field.setMinimumWidth(0)
        self.input_field.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.input_field.setPlaceholderText("Ask AI, paste/drop an image or PDF (Shift+Enter for new line)...")
        self.input_field.textChanged.connect(lambda: self._on_input_text_changed(self.input_field.text()))
        self.input_field.returnPressed.connect(self._on_user_submit)
        self.input_field.image_pasted.connect(self._on_clipboard_image_pasted)
        self.input_field.image_files_pasted.connect(self._add_image_files)
        self.input_field.pdf_files_pasted.connect(self._add_pdf_files)
        input_box.addWidget(self.input_field, 1, Qt.AlignmentFlag.AlignBottom)

        self.btn_send: QPushButton = QPushButton("Run")
        self.btn_send.setFixedHeight(44)
        self.btn_send.setCursor(Qt.CursorShape.PointingHandCursor)
        self._set_send_button_running(False)
        self.btn_send.clicked.connect(self._on_send_or_stop_clicked)
        input_box.addWidget(self.btn_send, 0, Qt.AlignmentFlag.AlignBottom)

        layout.addLayout(input_box)

        return pane

    def _format_routing_status_summary(self, settings: Optional[Dict[str, Any]] = None) -> str:
        active_settings: Dict[str, Any] = settings if settings is not None else load_settings()
        prune_n: int = max(1, int(active_settings.get("tool_prune_interval", 3) or 3))
        router_model: str = (
            get_configured_tool_filter_model(active_settings)
            or get_configured_slm_model(active_settings)
        )
        router_label: str = f"On-Submit SLM ({router_model})" if router_model else "Tier-0 Only"
        return f"Tier-0 + {router_label} · N={prune_n} Prune"

    def _build_right_pane(self) -> QWidget:
        # Constructs the Right Pane displaying compact speculative SLM tools & Mesh control
        pane: QWidget = QWidget()
        pane.setObjectName("rightPane")
        layout: QVBoxLayout = QVBoxLayout(pane)
        layout.setContentsMargins(14, 16, 14, 14)
        layout.setSpacing(8)

        header_row: QHBoxLayout = QHBoxLayout()
        header_lbl: QLabel = QLabel("Tool Filtering Candidates")
        header_lbl.setObjectName("paneHeaderLabel")
        header_row.addWidget(header_lbl)
        header_row.addStretch()

        self.lbl_tools_count: QLabel = QLabel("0/0")
        self.lbl_tools_count.setObjectName("paneAccentCount")
        header_row.addWidget(self.lbl_tools_count)
        layout.addLayout(header_row)

        self.lbl_slm_model_info: QLabel = QLabel(f"Tool Filter: {get_configured_tool_filter_model()}")
        self.lbl_slm_model_info.setObjectName("paneMonoMuted")
        layout.addWidget(self.lbl_slm_model_info)

        self.tools_scroll: QScrollArea = QScrollArea()
        self._configure_transparent_scroll_area(self.tools_scroll)

        self.tools_widget: QWidget = QWidget()
        self.tools_widget.setObjectName("toolsWidget")
        self.tools_widget.setAutoFillBackground(False)
        self.tools_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.tools_layout: QVBoxLayout = QVBoxLayout(self.tools_widget)
        self.tools_layout.setContentsMargins(0, 0, 2, 0)
        self.tools_layout.setSpacing(4)

        self.tools_scroll.setWidget(self.tools_widget)
        layout.addWidget(self.tools_scroll, 1)

        # Tool Filtering Status Block (positioned directly above Memory Candidates)
        tool_status_row: QHBoxLayout = QHBoxLayout()
        tool_status_row.setContentsMargins(0, 4, 0, 0)
        tool_status_row.setSpacing(6)
        self.slm_status_dot: QLabel = QLabel("●")
        tool_status_row.addWidget(self.slm_status_dot)
        self.lbl_slm_status: QLabel = QLabel("Tool Filtering: Ready")
        self.lbl_slm_status.setObjectName("paneStatusLabel")
        tool_status_row.addWidget(self.lbl_slm_status)
        tool_status_row.addStretch()
        layout.addLayout(tool_status_row)

        self.lbl_slm_keepalive: QLabel = QLabel(self._format_routing_status_summary())
        self.lbl_slm_keepalive.setObjectName("paneMonoMuted")
        layout.addWidget(self.lbl_slm_keepalive)

        tool_mem_divider: QFrame = QFrame()
        tool_mem_divider.setObjectName("sectionDivider")
        tool_mem_divider.setFrameShape(QFrame.Shape.HLine)
        tool_mem_divider.setFixedHeight(1)
        layout.addWidget(tool_mem_divider)

        # Memory Candidates Section (mirrors Tool Filtering Candidates layout & status)
        mem_hdr_row: QHBoxLayout = QHBoxLayout()
        mem_hdr_row.setContentsMargins(0, 2, 0, 0)
        self.lbl_mem_candidates_title: QLabel = QLabel("Memory Candidates")
        self.lbl_mem_candidates_title.setObjectName("paneHeaderLabel")
        mem_hdr_row.addWidget(self.lbl_mem_candidates_title)
        mem_hdr_row.addStretch()
        self.lbl_mem_count: QLabel = QLabel("0/0")
        self.lbl_mem_count.setObjectName("paneAccentCount")
        mem_hdr_row.addWidget(self.lbl_mem_count)
        layout.addLayout(mem_hdr_row)

        self.lbl_mem_filter_info: QLabel = QLabel("Memory Filter: Dynamic Index")
        self.lbl_mem_filter_info.setObjectName("paneMonoMuted")
        layout.addWidget(self.lbl_mem_filter_info)

        self.mem_scroll: QScrollArea = QScrollArea()
        self._configure_transparent_scroll_area(self.mem_scroll)

        self.mem_container: QWidget = QWidget()
        self.mem_container.setObjectName("memContainer")
        self.mem_container.setAutoFillBackground(False)
        self.mem_layout: QVBoxLayout = QVBoxLayout(self.mem_container)
        self.mem_layout.setContentsMargins(0, 0, 2, 0)
        self.mem_layout.setSpacing(4)
        self.mem_layout.addStretch()

        self.mem_scroll.setWidget(self.mem_container)
        layout.addWidget(self.mem_scroll, 1)

        # Memory Filtering Status Block (mirrors Tool Filtering status block)
        mem_status_row: QHBoxLayout = QHBoxLayout()
        mem_status_row.setContentsMargins(0, 4, 0, 0)
        mem_status_row.setSpacing(6)
        self.mem_status_dot: QLabel = QLabel("●")
        mem_status_row.addWidget(self.mem_status_dot)
        self.lbl_mem_status: QLabel = QLabel("Memory Filter: Ready")
        self.lbl_mem_status.setObjectName("paneStatusLabel")
        mem_status_row.addWidget(self.lbl_mem_status)
        mem_status_row.addStretch()
        layout.addLayout(mem_status_row)

        self.lbl_mem_substatus: QLabel = QLabel("Dynamic Memory Injection · Session Deduplicated")
        self.lbl_mem_substatus.setObjectName("paneMonoMuted")
        layout.addWidget(self.lbl_mem_substatus)

        mesh_divider: QFrame = QFrame()
        mesh_divider.setObjectName("sectionDivider")
        mesh_divider.setFrameShape(QFrame.Shape.HLine)
        mesh_divider.setFixedHeight(1)
        layout.addWidget(mesh_divider)

        self.mesh_ctrl_box: QFrame = QFrame()
        self.mesh_ctrl_box.setObjectName("meshControlBox")
        mesh_ctrl_layout: QVBoxLayout = QVBoxLayout(self.mesh_ctrl_box)
        mesh_ctrl_layout.setContentsMargins(10, 10, 10, 10)
        mesh_ctrl_layout.setSpacing(8)

        mesh_hdr_row: QHBoxLayout = QHBoxLayout()
        mesh_hdr_row.setContentsMargins(0, 0, 0, 0)
        mesh_hdr_row.setSpacing(8)

        self.lbl_machine_icon: QLabel = QLabel("🖥️")
        self.lbl_machine_icon.setFixedSize(28, 28)
        self.lbl_machine_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mesh_hdr_row.addWidget(self.lbl_machine_icon)

        machine_text_col: QVBoxLayout = QVBoxLayout()
        machine_text_col.setContentsMargins(0, 0, 0, 0)
        machine_text_col.setSpacing(1)

        self.lbl_machine_mode_tag: QLabel = QLabel("LOCAL MACHINE")
        machine_text_col.addWidget(self.lbl_machine_mode_tag)

        self.lbl_machine_status: QLabel = QLabel("● Local")
        self.lbl_machine_status.setWordWrap(True)
        machine_text_col.addWidget(self.lbl_machine_status)

        mesh_hdr_row.addLayout(machine_text_col, 1)

        btn_refresh_peers: QPushButton = QPushButton("↻")
        btn_refresh_peers.setObjectName("refreshPeersBtn")
        btn_refresh_peers.setFixedSize(26, 26)
        btn_refresh_peers.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_refresh_peers.setToolTip("Scan LAN & refresh paired Mesh machines")
        btn_refresh_peers.clicked.connect(self._on_refresh_mesh_peers_clicked)
        mesh_hdr_row.addWidget(btn_refresh_peers, 0, Qt.AlignmentFlag.AlignTop)
        mesh_ctrl_layout.addLayout(mesh_hdr_row)

        self.combo_target_machine: QComboBox = QComboBox()
        self.combo_target_machine.setCursor(Qt.CursorShape.PointingHandCursor)
        self.combo_target_machine.setToolTip("Select Local or a paired remote Ethorax machine to control")
        style_combobox_popup(self.combo_target_machine)
        self.combo_target_machine.currentIndexChanged.connect(self._on_target_machine_changed)
        mesh_ctrl_layout.addWidget(self.combo_target_machine)

        self.btn_card_back_local: QPushButton = QPushButton("↩ Return to Local Machine")
        self.btn_card_back_local.setObjectName("meshBackLocalBtn")
        self.btn_card_back_local.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_card_back_local.setVisible(False)
        self.btn_card_back_local.clicked.connect(self._switch_back_to_local)
        mesh_ctrl_layout.addWidget(self.btn_card_back_local)

        layout.addWidget(self.mesh_ctrl_box)

        return pane
    def _resolve_active_display_model(self) -> str:
        # Resolves the currently active model name dynamically for Local or Remote mode
        if self._is_remote_mode() and self._remote_state is not None:
            remote_model: str = str(self._remote_state.get("main_model", "")).strip()
            if remote_model:
                return remote_model
        if self._active_request_model.strip():
            return self._active_request_model.strip()
        combo_text: str = self.combo_main_model.currentText().strip() if hasattr(self, "combo_main_model") else ""
        if combo_text:
            return combo_text
        return get_configured_main_model()

    def _sync_main_model_combo(self, model_name: str) -> None:
        # Synchronizes the Center Pane model dropdown without triggering recursive save signals
        clean_model: str = model_name.strip() or get_configured_main_model()
        self.combo_main_model.blockSignals(True)
        if clean_model and self.combo_main_model.findText(clean_model) == -1:
            self.combo_main_model.addItem(clean_model)
        if clean_model:
            self.combo_main_model.setCurrentText(clean_model)
        self.combo_main_model.blockSignals(False)

    def _on_main_model_combo_changed(self, selected_model: str) -> None:
        # Updates settings.json immediately when user quick-picks an LLM/SLM from the Center Pane dropdown
        if self._is_remote_mode():
            return
        clean_model: str = selected_model.strip()
        if not clean_model:
            return
        current_saved: str = get_configured_main_model()
        if clean_model != current_saved:
            logger.info(f"Center pane quick-pick changed main_model to '{clean_model}'")
            update_setting("main_model", clean_model)
            warm_up_both_models("10m")

    def _fetch_available_ollama_models(self) -> None:
        # Queries local Ollama server in background to populate installed models into quick-pick dropdown
        settings: Dict[str, Any] = load_settings()
        worker: OllamaHealthCheckWorker = OllamaHealthCheckWorker(
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            parent=None,
        )
        self._register_worker(worker)
        worker.health_checked.connect(self._on_ollama_models_fetched)
        worker.start()

    def _on_ollama_models_fetched(self, is_online: bool, models: List[str], _error: str = "") -> None:
        if not is_online or not models:
            return
        current_text: str = self.combo_main_model.currentText().strip() or get_configured_main_model()
        self.combo_main_model.blockSignals(True)
        self.combo_main_model.clear()
        for m_name in models:
            clean_m: str = str(m_name).strip()
            if clean_m and self.combo_main_model.findText(clean_m) == -1:
                self.combo_main_model.addItem(clean_m)
        if current_text and self.combo_main_model.findText(current_text) == -1:
            self.combo_main_model.addItem(current_text)
        if current_text:
            self.combo_main_model.setCurrentText(current_text)
        self.combo_main_model.blockSignals(False)

    def _load_initial_session(self) -> None:
        # Loads the most recent chat session or reuses/creates a single fresh empty session
        settings: Dict[str, Any] = load_settings()
        self._sync_main_model_combo(get_configured_main_model(settings))
        self.lbl_slm_model_info.setText(f"Tool Filter: {get_configured_tool_filter_model(settings)}")

        if settings.get("new_chat_on_open", False):
            session_data: Dict[str, Any] = chat_session_manager.get_or_create_fresh_empty_session()
        else:
            session_data = chat_session_manager.get_or_create_active_session()
        self._session_active_tools = tool_extractor.expand_tool_groups(
            list(session_data.get("active_tools", []) or [])
        )
        self._sync_web_search_mode_from_session(session_data)
        self._render_transcript(session_data)

        self._refresh_session_list()
        self._refresh_memory_candidates_ui()

    def refresh_active_view(self) -> None:
        # Refreshes both the Center Pane transcript and Left Pane sessions list from disk or remote peer
        if self._is_processing:
            logger.debug("Skipping refresh_active_view while a chat request is actively processing.")
            return

        if self._is_remote_mode():
            logger.debug(
                f"Refreshing remote Chat GUI state from peer '{self._target_machine_name}' ({self._target_machine_id[:8]})."
            )
            worker: MeshRpcWorker = MeshRpcWorker(
                manager=mesh_manager,
                target_peer=self._target_machine_id,
                action="get_state",
                payload={},
                timeout=12.0,
                parent=None,
            )
            self._register_worker(worker)
            worker.rpc_completed.connect(self._on_remote_state_loaded)
            worker.start()
            return

        settings: Dict[str, Any] = load_settings()
        self._sync_main_model_combo(get_configured_main_model(settings))
        self.lbl_slm_model_info.setText(f"Tool Filter: {get_configured_tool_filter_model(settings)}")
        session_data: Dict[str, Any] = chat_session_manager.get_or_create_active_session()
        self._session_active_tools = tool_extractor.expand_tool_groups(
            list(session_data.get("active_tools", []) or [])
        )
        self._sync_web_search_mode_from_session(session_data)
        logger.debug(
            f"Refreshed local Chat GUI view (session='{session_data.get('id', '')}', "
            f"messages={len(session_data.get('messages', []))}, active_tools={len(self._session_active_tools)})"
        )
        self._render_transcript(session_data)
        self._refresh_session_list()
        self._update_tool_pills(self._candidate_tool_names)
        self._refresh_machine_dropdown()

    def _on_remote_sessions_changed(self) -> None:
        # Live-refreshes local Chat GUI whenever an incoming Mesh RPC modifies local sessions
        if self._is_remote_mode() or self._is_processing:
            return
        logger.debug("Detected remote session modification via Mesh RPC; refreshing local Chat GUI.")
        self.refresh_active_view()

    def summon_overlay(self, initial_prompt: Optional[str] = None) -> None:
        # Summons the bordered Chat GUI on the cursor monitor using remembered size & relative position
        was_visible: bool = self.isVisible()
        settings: Dict[str, Any] = load_settings()
        created_fresh: bool = False
        if settings.get("new_chat_on_open", False) and not was_visible and self._target_machine_id == "local":
            logger.info("new_chat_on_open is enabled; ensuring a single fresh empty chat session on summon.")
            self._sync_main_model_combo(get_configured_main_model(settings))
            self.lbl_slm_model_info.setText(f"Tool Filter: {get_configured_tool_filter_model(settings)}")
            fresh_session: Dict[str, Any] = chat_session_manager.get_or_create_fresh_empty_session()
            self._session_active_tools = tool_extractor.expand_tool_groups(
                list(fresh_session.get("active_tools", []) or [])
            )
            self._sync_web_search_mode_from_session(fresh_session)
            self._render_transcript(fresh_session)
            self._refresh_session_list()
            self.input_field.clear()
            self._update_tool_pills([])
            self._refresh_machine_dropdown()
            created_fresh = True

        if not created_fresh:
            self.refresh_active_view()
        elif self._tools_dirty:
            self._tools_dirty = False
            self._update_tool_pills(self._candidate_tool_names)

        if not was_visible:
            self._restore_window_geometry()
            theme_manager.play_sound("ui_pop")
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self.input_field.setFocus()

        if initial_prompt and initial_prompt.strip():
            self.input_field.setText(initial_prompt.strip())
            QTimer.singleShot(80, self._on_user_submit)

    def bring_to_front(self) -> None:
        # Callback used when user clicks a notification card
        was_visible: bool = self.isVisible()
        self.refresh_active_view()
        if not was_visible:
            self._restore_window_geometry()
            theme_manager.play_sound("ui_pop")
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self.input_field.setFocus()

    def _is_remote_mode(self) -> bool:
        return self._target_machine_id != "local"

    def _switch_back_to_local(self) -> None:
        # Immediately returns Chat GUI focus back to the Local Ethorax machine
        if self.combo_target_machine.count() > 0:
            self.combo_target_machine.setCurrentIndex(0)

    def _update_machine_status_label(self, status_suffix: str = "") -> None:
        # High-clarity themed color/icon cues on the right-pane Mesh control card
        self._last_machine_status_suffix = status_suffix
        c: Dict[str, str] = get_colors()
        if not self._is_remote_mode():
            local_name: str = mesh_manager.get_node_identity()[1]
            sec_col: str = c["secondary_fg"]
            sec_border: str = color_with_alpha(sec_col, 0.48)
            sec_bg: str = color_with_alpha(sec_col, 0.12)
            sec_icon_bg: str = color_with_alpha(sec_col, 0.22)
            self.mesh_ctrl_box.setStyleSheet(
                f"""
                QFrame#meshControlBox {{
                    background-color: {sec_bg};
                    border: 1.5px solid {sec_border};
                    border-radius: 10px;
                }}
                """
            )
            self.lbl_machine_icon.setText("🖥️")
            self.lbl_machine_icon.setStyleSheet(
                f"font-size: 18px; background-color: {sec_icon_bg}; "
                f"border: 1px solid {sec_border}; border-radius: 7px;"
            )
            self.lbl_machine_mode_tag.setText("LOCAL MACHINE")
            self.lbl_machine_mode_tag.setStyleSheet(
                f"color: {sec_col}; font-size: 10px; font-weight: 800; letter-spacing: 0.9px; background: transparent; border: none;"
            )
            self.lbl_machine_status.setText(f"● {local_name}")
            self.lbl_machine_status.setStyleSheet(
                f"color: {c['text_primary']}; font-size: 14px; font-weight: 800; background: transparent; border: none;"
            )
            self.btn_card_back_local.setVisible(False)
            self.combo_target_machine.setStyleSheet(
                f"""
                QComboBox {{
                    background-color: {c["bg_input"]};
                    color: {c["text_primary"]};
                    border: 1.5px solid {sec_border};
                    border-radius: 7px;
                    padding: 6px 10px;
                    font-size: 12px;
                    font-weight: 700;
                    font-family: monospace;
                }}
                QComboBox:hover, QComboBox:focus {{ border: 1.5px solid {sec_col}; }}
                QComboBox::drop-down {{ border: none; width: 20px; }}
                """
            )
            style_combobox_popup(self.combo_target_machine)
            self._refresh_input_placeholder()
        else:
            suffix: str = f" · {status_suffix}" if status_suffix else ""
            is_offline: bool = status_suffix.lower() == "offline"
            border_col: str = c["warning"] if is_offline else c["accent"]
            bg_tint: str = c["warning_bg"] if is_offline else c["accent_muted"]
            icon_bg: str = color_with_alpha(border_col, 0.24)
            tag_col: str = c["warning"] if is_offline else c["accent_bright"]

            self.mesh_ctrl_box.setStyleSheet(
                f"""
                QFrame#meshControlBox {{
                    background-color: {bg_tint};
                    border: 2px solid {border_col};
                    border-radius: 10px;
                }}
                """
            )
            self.lbl_machine_icon.setText("🌐")
            self.lbl_machine_icon.setStyleSheet(
                f"font-size: 18px; background-color: {icon_bg}; "
                f"border: 1px solid {border_col}; border-radius: 7px;"
            )
            self.lbl_machine_mode_tag.setText("⚡ CONTROLLING REMOTE")
            self.lbl_machine_mode_tag.setStyleSheet(
                f"color: {tag_col}; font-size: 10px; font-weight: 800; letter-spacing: 0.9px; background: transparent; border: none;"
            )
            self.lbl_machine_status.setText(f"● {self._target_machine_name}{suffix}")
            self.lbl_machine_status.setStyleSheet(
                f"color: {c['text_primary']}; font-size: 14px; font-weight: 800; background: transparent; border: none;"
            )
            self.btn_card_back_local.setVisible(True)
            self.combo_target_machine.setStyleSheet(
                f"""
                QComboBox {{
                    background-color: {c["bg_input"]};
                    color: {c["text_primary"]};
                    border: 1.5px solid {border_col};
                    border-radius: 7px;
                    padding: 6px 10px;
                    font-size: 12px;
                    font-weight: 700;
                    font-family: monospace;
                }}
                QComboBox:hover, QComboBox:focus {{ border: 2px solid {c["accent_bright"]}; }}
                QComboBox::drop-down {{ border: none; width: 20px; }}
                """
            )
            style_combobox_popup(self.combo_target_machine)
            self._refresh_input_placeholder()

    def _refresh_machine_dropdown(self) -> None:
        # Populates the Right Pane machine selector with Local + paired Mesh peers
        prev_id: str = self._target_machine_id
        local_name: str = mesh_manager.get_node_identity()[1]
        paired_peers: List[Dict[str, Any]] = mesh_manager.get_paired_peers()

        self.combo_target_machine.blockSignals(True)
        self.combo_target_machine.clear()
        self.combo_target_machine.addItem(f"Local ({local_name})", userData="local")

        target_index: int = 0
        for idx, peer in enumerate(paired_peers, start=1):
            p_id: str = str(peer["node_id"])
            p_name: str = str(peer["display_name"])
            state_str: str = "Online" if peer.get("online") else "Offline"
            self.combo_target_machine.addItem(f"{p_name} ({state_str})", userData=p_id)
            if p_id == prev_id:
                target_index = idx
                self._target_machine_name = p_name

        self.combo_target_machine.setCurrentIndex(target_index)
        self.combo_target_machine.blockSignals(False)

        if target_index == 0 and prev_id != "local":
            self._target_machine_id = "local"
            self._remote_state = None
            self._load_initial_session()
            self._update_tool_pills([])

        self._update_machine_status_label("Online" if self._is_remote_mode() and self._remote_state else "")

    def _on_refresh_mesh_peers_clicked(self) -> None:
        self.lbl_machine_status.setText("● Scanning LAN peers...")
        mesh_manager.start_background_discovery()

    def _on_target_machine_changed(self, index: int) -> None:
        # Switches Chat GUI context between Local machine and selected Remote Ethorax peer
        if index < 0:
            return
        selected_id: str = str(self.combo_target_machine.itemData(index) or "local")
        self._candidate_tool_names = []
        self.input_field.clear()

        if selected_id == "local":
            self._target_machine_id = "local"
            self._target_machine_name = mesh_manager.get_node_identity()[1]
            self._remote_state = None
            self.combo_main_model.setEnabled(True)
            self._memory_candidates = []
            self._update_machine_status_label()
            self._load_initial_session()
            self.on_searxng_status_changed(searxng_manager.is_available(), searxng_manager.get_active_url())
            return

        peers: List[Dict[str, Any]] = mesh_manager.get_paired_peers()
        matched_peer: Optional[Dict[str, Any]] = next((p for p in peers if p["node_id"] == selected_id), None)
        self._target_machine_id = selected_id
        self._target_machine_name = (
            str(matched_peer["display_name"]) if matched_peer else selected_id[:8]
        )
        self._clear_pending_attachments()
        self._set_deep_research_mode(False)
        self._set_web_search_mode(False, persist=False)
        self.combo_main_model.setEnabled(False)
        self.on_searxng_status_changed(searxng_manager.is_available(), searxng_manager.get_active_url())
        self._update_machine_status_label("Syncing...")
        self._set_inline_processing_status(f"Syncing sessions & tools from {self._target_machine_name}...")

        worker: MeshRpcWorker = MeshRpcWorker(
            manager=mesh_manager,
            target_peer=selected_id,
            action="get_state",
            payload={},
            timeout=12.0,
            parent=None,
        )
        self._register_worker(worker)
        worker.rpc_completed.connect(self._on_remote_state_loaded)
        worker.start()

    def _on_remote_state_loaded(self, ok: bool, resp: Dict[str, Any], error: str) -> None:
        self._set_inline_processing_status("")
        if not self._is_remote_mode():
            return
        if not ok or resp.get("status") != "success":
            err_msg: str = error or str(resp.get("message", "Unable to sync remote Ethorax peer."))
            self._update_machine_status_label("Offline")
            notification_manager.notify(
                title=f"Remote Sync Failed ({self._target_machine_name})",
                message=err_msg,
                level="warning",
            )
            return

        self._remote_state = resp
        self._update_machine_status_label("Online")
        remote_main: str = str(resp.get("main_model", "")).strip() or get_configured_main_model()
        remote_filter: str = str(
            resp.get("tool_filter_model", resp.get("slm_model", ""))
        ).strip() or get_configured_tool_filter_model()
        self._sync_main_model_combo(remote_main)
        self.lbl_slm_model_info.setText(f"Remote Filter: {remote_filter}")

        active_sess: Dict[str, Any] = dict(resp.get("active_session", {}))
        self._session_injected_memories = dict(active_sess.get('injected_memories') or {})
        self._memory_candidates = []
        self._render_transcript(active_sess)
        self._refresh_session_list()
        self._update_tool_pills([])
        self._refresh_memory_candidates_ui()

    def _refresh_session_list(self) -> None:
        # Clears and re-populates the Left Pane session list with full width matching '+ New Chat'
        vbar = self.session_scroll.verticalScrollBar() if hasattr(self, "session_scroll") else None
        saved_scroll: int = int(vbar.value()) if vbar is not None else 0
        self.session_list_widget.setUpdatesEnabled(False)
        clear_layout(self.session_list_layout)

        if self._is_remote_mode() and self._remote_state is not None:
            sessions: List[Dict[str, Any]] = list(self._remote_state.get("sessions", []))
            active_id: Optional[str] = str(self._remote_state.get("active_session", {}).get("id", ""))
        else:
            sessions = chat_session_manager.list_sessions()
            active_id = chat_session_manager.active_session_id

        c: Dict[str, str] = get_colors()
        active_border: str = color_with_alpha(c["accent"], 0.40)
        hover_row_bg: str = color_with_alpha(c["bg_elevated"], 0.55)

        for session in sessions:
            s_id: str = session["id"]
            s_title: str = session.get("title", "Conversation")
            is_active: bool = (s_id == active_id)

            row_frame: QFrame = QFrame()
            row_frame.setObjectName("sessionRowFrame")
            row_frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            if is_active:
                row_frame.setStyleSheet(
                    f"QFrame#sessionRowFrame {{ background-color: {c['bg_card']}; "
                    f"border: 1px solid {active_border}; border-radius: 7px; }}"
                )
            else:
                row_frame.setStyleSheet(
                    "QFrame#sessionRowFrame { background-color: transparent; border: 1px solid transparent; border-radius: 7px; }"
                    f"QFrame#sessionRowFrame:hover {{ background-color: {hover_row_bg}; }}"
                )

            row_layout: QHBoxLayout = QHBoxLayout(row_frame)
            row_layout.setContentsMargins(6, 4, 4, 4)
            row_layout.setSpacing(4)

            btn_select: QPushButton = QPushButton(s_title)
            btn_select.setMinimumWidth(0)
            btn_select.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            btn_select.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn_select.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_select.setToolTip(s_title)
            if is_active:
                btn_select.setStyleSheet(
                    f"QPushButton {{ text-align: left; background: transparent; color: {c['accent']}; "
                    "font-size: 12px; font-weight: 700; border: none; padding: 2px 4px; }"
                )
            else:
                btn_select.setStyleSheet(
                    f"QPushButton {{ text-align: left; background: transparent; color: {c['text_secondary']}; "
                    "font-size: 12px; border: none; padding: 2px 4px; }"
                    f"QPushButton:hover {{ color: {c['text_primary']}; }}"
                )
            btn_select.clicked.connect(lambda checked=False, target_id=s_id: self._switch_session(target_id))
            row_layout.addWidget(btn_select, 1)

            btn_rename: QPushButton = QPushButton("✎")
            btn_rename.setFixedSize(22, 22)
            btn_rename.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn_rename.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_rename.setToolTip("Rename Session (Manual or Auto Rename via SLM)")
            btn_rename.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {c['text_muted']}; border: none; border-radius: 4px; font-size: 11px; }}"
                f"QPushButton:hover {{ background: {c['accent_muted']}; color: {c['accent_bright']}; }}"
            )
            btn_rename.clicked.connect(
                lambda checked=False, target_id=s_id, cur_title=s_title: self._prompt_rename_session(target_id, cur_title)
            )
            row_layout.addWidget(btn_rename)

            btn_delete: QPushButton = QPushButton("✕")
            btn_delete.setFixedSize(22, 22)
            btn_delete.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn_delete.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_delete.setToolTip("Delete Session")
            btn_delete.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {c['text_muted']}; border: none; border-radius: 4px; font-size: 11px; }}"
                f"QPushButton:hover {{ background: {c['error_bg']}; color: {c['error']}; }}"
            )
            btn_delete.clicked.connect(lambda checked=False, target_id=s_id: self._delete_session(target_id))
            row_layout.addWidget(btn_delete)

            self.session_list_layout.addWidget(row_frame)

        self.session_list_layout.addStretch()
        self.session_list_widget.setUpdatesEnabled(True)
        if vbar is not None:
            def _restore_session_scroll(pos: int = saved_scroll) -> None:
                try:
                    bar = self.session_scroll.verticalScrollBar()
                    bar.setValue(min(pos, bar.maximum()))
                except RuntimeError:
                    pass
            _restore_session_scroll()
            QTimer.singleShot(0, _restore_session_scroll)

    def _trigger_slm_session_rename(
        self,
        session_id: str,
        messages: List[Dict[str, Any]],
        full_conversation: bool = False,
        notify_user: bool = False,
    ) -> None:
        # Runs SessionRenameWorker in background to generate a concise topic title via SLM
        if not session_id or not messages or self._is_remote_mode():
            return
        worker: SessionRenameWorker = SessionRenameWorker(
            session_id=session_id,
            messages=messages,
            full_conversation=full_conversation,
            parent=None,
        )
        self._register_worker(worker)
        worker.title_generated.connect(
            lambda sid, new_title, show_notif=notify_user: self._on_slm_session_renamed(
                sid,
                new_title,
                notify_user=show_notif,
            )
        )
        worker.start()

    def _on_slm_session_renamed(self, session_id: str, new_title: str, notify_user: bool = False) -> None:
        # Applies SLM-generated session title to disk and updates the Left & Center Panes
        clean_title: str = str(new_title or "").strip()
        if not clean_title or self._is_remote_mode():
            return
        if chat_session_manager.rename_session(session_id, clean_title):
            if chat_session_manager.active_session_id == session_id:
                self.lbl_session_title.setText(clean_title)
            self._refresh_session_list()
            if notify_user:
                notification_manager.notify(
                    title="Session Auto-Renamed",
                    message=f"Renamed session to '{clean_title}'.",
                    level="info",
                    duration_ms=5000,
                )

    def _maybe_auto_rename_session_after_first_reply(self, active_session: Dict[str, Any]) -> None:
        # Automatically summarizes the first user prompt + first assistant reply into a concise session title via SLM
        if self._is_remote_mode():
            return
        session_id: str = str(active_session.get("id", "")).strip()
        messages: List[Dict[str, Any]] = list(active_session.get("messages", []) or [])
        if not session_id or not messages:
            return
        assistant_replies: List[Dict[str, Any]] = [
            m
            for m in messages
            if m.get("role") == "assistant" and str(m.get("content", "")).strip()
        ]
        if len(assistant_replies) != 1:
            return
        logger.debug(f"Triggering initial SLM auto-rename for session '{session_id}' after first assistant reply.")
        self._trigger_slm_session_rename(
            session_id=session_id,
            messages=messages,
            full_conversation=False,
            notify_user=False,
        )

    def _prompt_rename_session(self, session_id: str, current_title: str) -> None:
        # Uses Prompt Overlay FIFO dialog offering 'Auto Rename (SLM)' or manual title entry
        auto_choice: str = "Auto Rename (SLM)"

        def _apply_rename(new_title: str) -> None:
            cleaned: str = new_title.strip()
            if not cleaned:
                return
            if cleaned.lower() in ("auto rename (slm)", "auto rename", "auto"):
                if self._is_remote_mode():
                    notification_manager.notify(
                        title="Auto Rename Unavailable Remotely",
                        message="SLM Auto Rename is available on Local sessions.",
                        level="info",
                        duration_ms=5000,
                    )
                    return
                sess_data: Optional[Dict[str, Any]] = chat_session_manager.load_session(session_id)
                if not sess_data or not sess_data.get("messages"):
                    notification_manager.notify(
                        title="Nothing to Summarize",
                        message="Session has no conversation messages yet.",
                        level="warning",
                        duration_ms=5000,
                    )
                    return
                notification_manager.notify(
                    title="Auto-Renaming Session",
                    message="Summarizing full conversation via SLM...",
                    level="info",
                    duration_ms=5000,
                )
                self._trigger_slm_session_rename(
                    session_id=session_id,
                    messages=list(sess_data.get("messages", [])),
                    full_conversation=True,
                    notify_user=True,
                )
                return

            if self._is_remote_mode():
                worker = MeshRpcWorker(
                    mesh_manager,
                    self._target_machine_id,
                    "rename_session",
                    {"session_id": session_id, "new_title": cleaned},
                    timeout=10.0,
                    parent=None,
                )
                self._register_worker(worker)

                def _on_renamed(ok: bool, resp: Dict[str, Any], _err: str) -> None:
                    if ok and self._remote_state is not None:
                        self._remote_state["sessions"] = resp.get("sessions", [])
                        if self._remote_state.get("active_session", {}).get("id") == session_id:
                            self._remote_state["active_session"]["title"] = cleaned
                            self.lbl_session_title.setText(cleaned)
                        self._refresh_session_list()

                worker.rpc_completed.connect(_on_renamed)
                worker.start()
                return

            if chat_session_manager.rename_session(session_id, cleaned):
                if chat_session_manager.active_session_id == session_id:
                    self.lbl_session_title.setText(cleaned)
                self._refresh_session_list()

        choices: List[str] = [auto_choice, current_title] if not self._is_remote_mode() else [current_title]
        prompt_overlay.enqueue_dialog(
            title=f"Rename '{current_title}'",
            choices=choices,
            callback=_apply_rename,
            placeholder="Pick 'Auto Rename (SLM)' or type a custom title and press Enter...",
        )

    def _delete_session(self, session_id: str) -> None:
        # Deletes the specified session on Local or Remote machine
        if self._is_remote_mode():
            worker = MeshRpcWorker(
                mesh_manager,
                self._target_machine_id,
                "delete_session",
                {"session_id": session_id},
                timeout=10.0,
                parent=None,
            )
            self._register_worker(worker)

            def _on_deleted(ok: bool, resp: Dict[str, Any], _err: str) -> None:
                if ok and self._remote_state is not None:
                    self._remote_state["sessions"] = resp.get("sessions", [])
                    if resp.get("active_session"):
                        self._remote_state["active_session"] = resp["active_session"]
                        self._render_transcript(resp["active_session"])
                    self._refresh_session_list()

            worker.rpc_completed.connect(_on_deleted)
            worker.start()
            return

        was_active: bool = (session_id == chat_session_manager.active_session_id)
        if chat_session_manager.delete_session(session_id):
            if was_active:
                next_session: Dict[str, Any] = chat_session_manager.get_or_create_active_session()
                self._render_transcript(next_session)
            self._refresh_session_list()

    def _switch_session(self, session_id: str) -> None:
        # Switches view to the requested Local or Remote session
        if self._is_remote_mode():
            worker = MeshRpcWorker(
                mesh_manager,
                self._target_machine_id,
                "load_session",
                {"session_id": session_id},
                timeout=10.0,
                parent=None,
            )
            self._register_worker(worker)

            def _on_loaded(ok: bool, resp: Dict[str, Any], _err: str) -> None:
                if ok and resp.get("session") and self._remote_state is not None:
                    self._remote_state["active_session"] = resp["session"]
                    self._render_transcript(resp["session"])
                    self._refresh_session_list()

            worker.rpc_completed.connect(_on_loaded)
            worker.start()
            return

        logger.debug(f"Switching active view to session '{session_id}'")
        session_data: Optional[Dict[str, Any]] = chat_session_manager.load_session(session_id)
        if session_data is not None:
            self._session_active_tools = tool_extractor.expand_tool_groups(
                list(session_data.get("active_tools", []) or [])
            )
            self._candidate_tool_names = []
            self._session_injected_memories = dict(session_data.get('injected_memories') or {})
            self._memory_candidates = []
            self._sync_web_search_mode_from_session(session_data)
            self._render_transcript(session_data)
            self._refresh_session_list()
            self._update_tool_pills([])
            self._refresh_memory_candidates_ui()

    def _create_new_session(self) -> None:
        # Creates a new conversation on Local or Remote machine and renders it
        if self._is_remote_mode():
            worker = MeshRpcWorker(
                mesh_manager,
                self._target_machine_id,
                "create_session",
                {},
                timeout=10.0,
                parent=None,
            )
            self._register_worker(worker)

            def _on_created(ok: bool, resp: Dict[str, Any], _err: str) -> None:
                if ok and resp.get("session") and self._remote_state is not None:
                    self._remote_state["active_session"] = resp["session"]
                    self._remote_state["sessions"] = resp.get("sessions", [])
                    self._render_transcript(resp["session"])
                    self._refresh_session_list()
                    self.input_field.clear()
                    self.input_field.setFocus()

            worker.rpc_completed.connect(_on_created)
            worker.start()
            return

        new_data: Dict[str, Any] = chat_session_manager.create_new_session()
        self._session_injected_memories = {}
        self._memory_candidates = []
        self._session_active_tools = []
        self._candidate_tool_names = []
        self._sync_web_search_mode_from_session(new_data)
        self._render_transcript(new_data)
        self._refresh_session_list()
        self._update_tool_pills([])
        self._refresh_memory_candidates_ui()
        self.input_field.clear()
        self.input_field.setFocus()

    def _get_transcript_usable_width(self) -> int:
        if hasattr(self, "transcript_scroll") and self.transcript_scroll.viewport() is not None:
            vp_w: int = int(self.transcript_scroll.viewport().width())
            if vp_w > 60:
                return max(220, vp_w - 16)
        pane_w: int = int(self.center_pane.width()) if hasattr(self, "center_pane") else 640
        return max(220, pane_w - 56)

    def _compute_assistant_bubble_max_width(self) -> int:
        # Computes responsive Markdown bubble max-width fitted strictly inside the transcript viewport
        usable_w: int = self._get_transcript_usable_width()
        return max(200, int(usable_w * 0.94))

    def _compute_user_bubble_max_width(self) -> int:
        # Computes responsive user bubble max-width fitted strictly inside the transcript viewport
        usable_w: int = self._get_transcript_usable_width()
        return max(180, int(usable_w * 0.82))

    def _reflow_transcript_bubbles(self) -> None:
        # Dynamically updates all existing user and assistant bubbles when the chat window is resized
        a_max: int = self._compute_assistant_bubble_max_width()
        u_max: int = self._compute_user_bubble_max_width()

        alive_assistant: List[MarkdownBubbleView] = []
        for md_b in self._assistant_bubbles:
            try:
                md_b.set_max_bubble_width(a_max)
                alive_assistant.append(md_b)
            except RuntimeError:
                continue
        self._assistant_bubbles = alive_assistant

        alive_user: List[Tuple[QWidget, QLabel]] = []
        for wrapper, lbl in self._user_bubbles:
            try:
                wrapper.setMaximumWidth(u_max)
                lbl.setMaximumWidth(u_max)
                lbl.updateGeometry()
                wrapper.updateGeometry()
                alive_user.append((wrapper, lbl))
            except RuntimeError:
                continue
        self._user_bubbles = alive_user

    @staticmethod
    def _format_duration_label(duration_sec: float) -> str:
        # Formats elapsed generation seconds into compact human text (e.g. 'took 4.2s' or 'took 1m 23s')
        secs: float = max(0.0, float(duration_sec))
        if secs < 60.0:
            return f"took {secs:.1f}s"
        total_int: int = int(round(secs))
        mins: int = total_int // 60
        rem_s: int = total_int % 60
        if mins < 60:
            return f"took {mins}m {rem_s}s"
        hrs: int = mins // 60
        rem_m: int = mins % 60
        return f"took {hrs}h {rem_m}m {rem_s}s"

    def _update_token_usage_label(self, prompt_tokens: int, eval_tokens: int, max_ctx: int) -> None:
        # Renders live token usage vs. VRAM-aware max context with themed semantic load thresholds
        c: Dict[str, str] = get_colors()
        safe_max: int = max(1, int(max_ctx or 0))
        used: int = max(0, int(prompt_tokens or 0))
        self._last_prompt_tokens = used
        self._last_eval_tokens = max(0, int(eval_tokens or 0))
        self._last_max_ctx = safe_max
        pct: int = min(999, int(round((used / safe_max) * 100.0)))

        if pct >= 90:
            fg, bg, bd = c["error"], c["error_bg"], c["error_border"]
        elif pct >= 70:
            fg, bg, bd = c["warning"], c["warning_bg"], c["warning_border"]
        else:
            fg, bg, bd = c["success"], c["success_bg"], c["success_border"]

        self.lbl_token_usage.setText(f"{used:,} / {safe_max:,} tok ({pct}%)")
        extra_eval: str = f" | Last reply output: {eval_tokens:,} tok" if eval_tokens > 0 else ""
        self.lbl_token_usage.setToolTip(
            f"Context fed to Ollama: {used:,} / {safe_max:,} tokens ({pct}%){extra_eval}"
        )
        self.lbl_token_usage.setStyleSheet(
            f"background-color: {bg}; color: {fg}; border: 1px solid {bd}; "
            "border-radius: 6px; padding: 3px 8px; font-size: 10px; font-weight: 700; font-family: monospace;"
        )

    def _on_llm_token_usage_updated(self, prompt_tokens: int, eval_tokens: int, max_ctx: int) -> None:
        if self._is_viewing_request_session():
            self._update_token_usage_label(prompt_tokens, eval_tokens, max_ctx)
        if not self._is_remote_mode() and self._active_request_session_id:
            target_session = self._load_target_session_without_switching_view(self._active_request_session_id)
            target_session["last_prompt_tokens"] = int(prompt_tokens)
            target_session["last_max_ctx"] = int(max_ctx)
            chat_session_manager.save_session(target_session)

    def _render_transcript(self, session_data: Dict[str, Any]) -> None:
        # Recursively clears previous widgets and renders clean messages in the Center Pane
        self.lbl_session_title.setText(session_data.get("title", "Conversation"))
        saved_tok: int = int(session_data.get("last_prompt_tokens", 0) or 0)
        saved_max: int = int(session_data.get("last_max_ctx", 0) or 0)
        if saved_max <= 0:
            saved_max = resolve_vram_aware_num_ctx()
        self._update_token_usage_label(saved_tok, 0, saved_max)
        self._inline_status_widget = None
        self._active_ai_steps_card = None
        self._active_tools_bar = None
        self._active_clarification_card = None
        self._latest_user_widget = None
        self._assistant_bubbles.clear()
        self._user_bubbles.clear()
        self._streaming_bubble = None
        self._streaming_wrapper = None
        if not self._is_processing:
            self._streaming_text_buffer = ""

        clear_layout(self.transcript_layout)
        self.transcript_layout.addStretch()

        session_default_model: str = str(session_data.get("model", ""))
        messages: List[Dict[str, Any]] = session_data.get("messages", [])

        covered_tool_indices: Set[int] = set()
        for idx, msg in enumerate(messages):
            if msg.get("role") == "assistant" and msg.get("ai_steps"):
                back_i: int = idx - 1
                while back_i >= 0 and messages[back_i].get("role") in ("tool", "assistant"):
                    if messages[back_i].get("role") == "tool":
                        covered_tool_indices.add(back_i)
                    elif messages[back_i].get("role") == "assistant" and not str(messages[back_i].get("content", "")).strip():
                        back_i -= 1
                        continue
                    else:
                        break
                    back_i -= 1

        for idx, msg in enumerate(messages):
            role: str = str(msg.get("role", ""))
            content: str = str(msg.get("content", ""))
            tool_name: str = str(msg.get("name", ""))
            msg_model: str = str(msg.get("model", session_default_model))
            msg_image_paths: List[str] = list(msg.get("image_paths", []) or [])
            msg_pdf_paths: List[str] = list(msg.get("pdf_paths", []) or [])
            msg_ai_steps: List[Dict[str, str]] = list(msg.get("ai_steps", []) or [])

            if role == "assistant" and not content.strip() and msg.get("tool_calls"):
                continue
            if role == "tool" and (idx in covered_tool_indices or tool_name in ("save_memory", "ask_user_clarification")):
                continue

            if role == "assistant" and msg_ai_steps:
                tail_offset: int = 2 if self._inline_status_widget is not None else 1
                insert_idx: int = max(0, self.transcript_layout.count() - tail_offset)
                steps_card: AIStepsCard = AIStepsCard(
                    steps=msg_ai_steps,
                    working=False,
                    initially_expanded=False,
                )
                self.transcript_layout.insertWidget(insert_idx, steps_card)

            if role == "memory_injection":
                self._append_collapsed_memory_card(
                    titles=list(msg.get("titles", []) or []),
                    formatted_block=content,
                    persist=False,
                )
                continue

            if role == "memory_saved":
                saved_title: str = str(msg.get("title") or f"Memory Saved: {msg.get('summary', 'Memory')}").strip()
                self._append_saved_memory_feedback_card(
                    title=saved_title,
                    formatted_block=content,
                )
                continue

            if role == "clarification_form":
                tail_offset = 2 if self._inline_status_widget is not None else 1
                insert_idx = max(0, self.transcript_layout.count() - tail_offset)
                locked_card: ClarificationFormCard = ClarificationFormCard(
                    form_spec=dict(msg.get("spec") or {}),
                    initial_state=str(msg.get("state") or "submitted"),
                    initial_answers=dict(msg.get("answers") or {}),
                )
                self.transcript_layout.insertWidget(insert_idx, locked_card)
                continue

            if role in ("user", "assistant", "system", "tool"):
                raw_dur: Any = msg.get("duration_sec")
                msg_dur: Optional[float] = float(raw_dur) if isinstance(raw_dur, (int, float)) else None
                self._add_message_bubble(
                    role,
                    content,
                    tool_name=tool_name,
                    model_name=msg_model,
                    image_paths=msg_image_paths,
                    pdf_paths=msg_pdf_paths,
                    msg_index=idx,
                    duration_sec=msg_dur,
                )

            if role == "user" and "active_tools" in msg:
                saved_tools: List[str] = [str(t) for t in (msg.get("active_tools") or [])]
                self._insert_active_tools_bar(saved_tools)

        if (
            self._pending_clarification_ctx is not None
            and str(self._pending_clarification_ctx.get("session_id", "")) == str(session_data.get("id", ""))
        ):
            self._mount_clarification_card(dict(self._pending_clarification_ctx.get("arguments") or {}))

        self._scroll_transcript_to_bottom()

    def _apply_scroll_to_bottom(self) -> None:
        vbar = self.transcript_scroll.verticalScrollBar()
        vbar.setValue(vbar.maximum())

    def _should_auto_scroll(self, force: bool = False) -> bool:
        if force:
            return True
        vbar = self.transcript_scroll.verticalScrollBar()
        if vbar.maximum() <= vbar.minimum():
            return True
        # Sensitive near-bottom check so normal reading near the end always follows new replies
        if (vbar.maximum() - vbar.value()) <= 280:
            return True
        # Scroll if the latest user prompt is visible on viewport, above viewport, or just entering below
        latest_user: Optional[QWidget] = self._latest_user_widget
        if latest_user is not None:
            try:
                if latest_user.isVisible():
                    viewport: QWidget = self.transcript_scroll.viewport()
                    top_in_vp: int = latest_user.mapTo(viewport, QPoint(0, 0)).y()
                    if top_in_vp <= (viewport.height() + 120):
                        return True
            except RuntimeError:
                self._latest_user_widget = None
        return False

    def _scroll_transcript_to_bottom(self, force: bool = False) -> None:
        # Auto-scrolls to latest message with a fast initial pass and a layout-settle pass
        if not self._should_auto_scroll(force=force):
            return
        self._apply_scroll_to_bottom()
        self._scroll_timer.start()
        self._scroll_settle_timer.start()

    def _insert_active_tools_bar(self, tool_names: List[str]) -> ActiveToolsBar:
        # Inserts a default-collapsed horizontal ActiveToolsBar right below the user message
        from core.tool_registry import filter_visible_tool_names

        tail_offset: int = 2 if self._inline_status_widget is not None else 1
        insert_idx: int = max(0, self.transcript_layout.count() - tail_offset)
        bar: ActiveToolsBar = ActiveToolsBar(filter_visible_tool_names(tool_names))
        self.transcript_layout.insertWidget(insert_idx, bar)
        self._scroll_transcript_to_bottom()
        return bar

    def _ensure_active_ai_steps_card(self, title: str = "", detail: str = "") -> Optional[AIStepsCard]:
        # Creates or appends to the live auto-expanded AIStepsCard for the current AI turn
        if not self._is_viewing_request_session():
            return None
        if self._active_ai_steps_card is None:
            tail_offset: int = 2 if self._inline_status_widget is not None else 1
            insert_idx: int = max(0, self.transcript_layout.count() - tail_offset)
            card: AIStepsCard = AIStepsCard(steps=[], working=True, initially_expanded=True)
            self.transcript_layout.insertWidget(insert_idx, card)
            self._active_ai_steps_card = card
        if title:
            self._active_ai_steps_card.add_step(title, detail)
        self._scroll_transcript_to_bottom()
        return self._active_ai_steps_card

    def _finalize_active_ai_steps(self, auto_collapse: bool = True) -> List[Dict[str, str]]:
        # Collapses the live AI Steps card when the assistant generates its reply and returns saved steps
        if self._active_ai_steps_card is None:
            return []
        steps_snapshot: List[Dict[str, str]] = self._active_ai_steps_card.get_steps()
        self._active_ai_steps_card.mark_finished(auto_collapse=auto_collapse)
        self._active_ai_steps_card = None
        return steps_snapshot

    def _on_llm_thinking_extracted(self, thinking_text: str) -> None:
        clean_think: str = str(thinking_text or "").strip()
        if clean_think:
            self._ensure_active_ai_steps_card("🧠 Model Reasoning", clean_think)

    def _on_llm_memory_injected(self, count: int, preview: str) -> None:
        if count > 0:
            noun: str = "memory" if count == 1 else "memories"
            self._ensure_active_ai_steps_card(
                f"🧩 Long-Term Memory ({count} {noun} recalled)",
                preview,
            )

    def _open_image_preview(self, path_str: str) -> None:
        # Opens the single-click dark lightbox modal for any attached, web, or Deep Research image
        resolved: Path = resolve_ethorax_path(path_str)
        dlg: ImagePreviewDialog = ImagePreviewDialog(resolved, parent=self)
        dlg.exec()

    def _on_branch_from_message(self, msg_index: int) -> None:
        # Creates a new conversation branched up through the selected assistant reply
        if self._is_processing or self._is_remote_mode():
            return
        source_id: Optional[str] = chat_session_manager.active_session_id
        if not source_id:
            return
        branched: Optional[Dict[str, Any]] = chat_session_manager.branch_session(source_id, msg_index)
        if branched is None:
            notification_manager.notify(
                title="Branch Failed",
                message="Could not branch from that message.",
                level="warning",
                duration_ms=5000,
            )
            return

        if isinstance(self._session_injected_memories, dict) and self._session_injected_memories:
            branched["injected_memories"] = dict(self._session_injected_memories)
            chat_session_manager.save_session(branched)

        self._session_active_tools = tool_extractor.expand_tool_groups(
            list(branched.get("active_tools", []) or [])
        )
        self._candidate_tool_names = []
        self._sync_web_search_mode_from_session(branched)
        self._render_transcript(branched)
        self._refresh_session_list()
        self._update_tool_pills([])
        self.input_field.setFocus()
        notification_manager.notify(
            title="Conversation Branched",
            message=f"Switched to '{branched.get('title', 'Branch')}'.",
            level="info",
            duration_ms=5000,
        )

    def _set_inline_processing_status(self, status_text: str) -> None:
        # Renders or updates the inline processing status banner inside the chat stream
        if not status_text.strip():
            if self._inline_status_widget is not None:
                self._inline_status_widget.setParent(None)
                self._inline_status_widget.deleteLater()
                self._inline_status_widget = None
            return

        if not self._is_viewing_request_session():
            return

        model_label: str = self._resolve_active_display_model()

        if self._inline_status_widget is None:
            status_card: QFrame = QFrame()
            status_card.setObjectName("inlineStatusCard")
            card_layout: QHBoxLayout = QHBoxLayout(status_card)
            card_layout.setContentsMargins(12, 8, 12, 8)
            card_layout.setSpacing(8)

            pulse_dot: QLabel = QLabel("✦")
            pulse_dot.setObjectName("inlineStatusDot")
            card_layout.addWidget(pulse_dot)

            tag_lbl: QLabel = QLabel(model_label)
            tag_lbl.setObjectName("inlineStatusModelTag")
            card_layout.addWidget(tag_lbl)

            text_lbl: QLabel = QLabel(status_text)
            text_lbl.setObjectName("inlineStatusText")
            text_lbl.setMinimumWidth(0)
            text_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            text_lbl.setWordWrap(True)
            card_layout.addWidget(text_lbl, 1)

            self._inline_status_widget = status_card
            insert_idx: int = max(0, self.transcript_layout.count() - 1)
            self.transcript_layout.insertWidget(insert_idx, self._inline_status_widget)
        else:
            tag_lbl_existing = self._inline_status_widget.findChild(QLabel, "inlineStatusModelTag")
            if tag_lbl_existing is not None:
                tag_lbl_existing.setText(model_label)
            lbl = self._inline_status_widget.findChild(QLabel, "inlineStatusText")
            if lbl is not None:
                lbl.setText(status_text)

        self._scroll_transcript_to_bottom()

    def _add_message_bubble(
        self,
        role: str,
        content: str,
        tool_name: str = "",
        model_name: str = "",
        image_paths: Optional[List[str]] = None,
        pdf_paths: Optional[List[str]] = None,
        msg_index: Optional[int] = None,
        duration_sec: Optional[float] = None,
    ) -> None:
        # Creates a styled message card with sender tags, clickable images, PDF badges, Markdown, and Branch action
        settings: Dict[str, Any] = load_settings()
        username: str = str(settings.get("username", "")).strip() or get_os_username()
        main_model: str = model_name.strip() or self._resolve_active_display_model()

        tail_offset: int = 2 if self._inline_status_widget is not None else 1
        insert_idx: int = max(0, self.transcript_layout.count() - tail_offset)

        if role == "system":
            card = CollapsibleMessageCard(
                role_tag="system",
                summary_title="System Prompt & Injected Context",
                full_content=content,
                accent_color="text_muted",
            )
            self.transcript_layout.insertWidget(insert_idx, card)
            self._scroll_transcript_to_bottom()
            return

        if role == "tool":
            summary_label: str = f"Tool Output ({tool_name})" if tool_name else "Tool Execution Output"
            card = CollapsibleMessageCard(
                role_tag="tool",
                summary_title=summary_label,
                full_content=content,
                accent_color="accent",
            )
            self.transcript_layout.insertWidget(insert_idx, card)
            self._scroll_transcript_to_bottom()
            return

        row_layout: QHBoxLayout = QHBoxLayout()
        msg_wrapper: QWidget = QWidget()
        msg_wrapper.setStyleSheet("background: transparent;")
        msg_vbox: QVBoxLayout = QVBoxLayout(msg_wrapper)
        msg_vbox.setContentsMargins(0, 0, 0, 0)
        msg_vbox.setSpacing(4)

        sender_lbl: QLabel = QLabel()
        if role == "user":
            sender_lbl.setText(username)
            sender_lbl.setObjectName("userSenderLabel")
            sender_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        else:
            sender_lbl.setText(main_model)
            sender_lbl.setObjectName("assistantSenderLabel")
            sender_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft)
        msg_vbox.addWidget(sender_lbl)

        if role == "user":
            if image_paths:
                img_row: QHBoxLayout = QHBoxLayout()
                img_row.setContentsMargins(0, 0, 0, 0)
                img_row.setSpacing(6)
                img_row.addStretch()
                for img_p in image_paths:
                    resolved_img: Path = resolve_ethorax_path(str(img_p))
                    thumb_lbl: ClickableImageLabel = ClickableImageLabel(
                        resolved_path=resolved_img,
                        display_label=str(img_p),
                        max_w=140,
                        max_h=140,
                    )
                    if not thumb_lbl.pixmap().isNull():
                        thumb_lbl.clicked.connect(self._open_image_preview)
                        img_row.addWidget(thumb_lbl)
                msg_vbox.addLayout(img_row)

            if pdf_paths:
                pdf_row: QHBoxLayout = QHBoxLayout()
                pdf_row.setContentsMargins(0, 0, 0, 0)
                pdf_row.setSpacing(6)
                pdf_row.addStretch()
                for pdf_p in pdf_paths:
                    pdf_name: str = Path(str(pdf_p)).name
                    pdf_badge: QLabel = QLabel(f"📄 {pdf_name}")
                    pdf_badge.setObjectName("pdfAttachBadge")
                    pdf_badge.setToolTip(str(pdf_p))
                    pdf_row.addWidget(pdf_badge)
                msg_vbox.addLayout(pdf_row)

            u_max_w: int = self._compute_user_bubble_max_width()
            msg_wrapper.setMaximumWidth(u_max_w)
            bubble: QLabel = QLabel(content)
            bubble.setObjectName("userMessageBubble")
            bubble.setWordWrap(True)
            bubble.setMinimumWidth(0)
            bubble.setMaximumWidth(u_max_w)
            bubble.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
            bubble.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            msg_vbox.addWidget(bubble)
            row_layout.addStretch()
            row_layout.addWidget(msg_wrapper)
            self._latest_user_widget = msg_wrapper
            self._user_bubbles.append((msg_wrapper, bubble))
        else:
            md_bubble: MarkdownBubbleView = MarkdownBubbleView(
                content,
                max_width=self._compute_assistant_bubble_max_width(),
            )
            msg_vbox.addWidget(md_bubble)
            self._assistant_bubbles.append(md_bubble)

            # Render Deep Research, search_web_images, or Markdown-fetched images as clickable thumbnails
            if image_paths:
                res_img_row: QHBoxLayout = QHBoxLayout()
                res_img_row.setContentsMargins(2, 4, 2, 2)
                res_img_row.setSpacing(8)
                added_res_imgs: int = 0
                for img_p in image_paths:
                    resolved_img = resolve_ethorax_path(str(img_p))
                    if not resolved_img.is_file():
                        continue
                    r_thumb: ClickableImageLabel = ClickableImageLabel(
                        resolved_path=resolved_img,
                        display_label=str(img_p),
                        max_w=175,
                        max_h=130,
                    )
                    if not r_thumb.pixmap().isNull():
                        r_thumb.clicked.connect(self._open_image_preview)
                        res_img_row.addWidget(r_thumb)
                        added_res_imgs += 1
                if added_res_imgs > 0:
                    res_img_row.addStretch()
                    msg_vbox.addLayout(res_img_row)

            if duration_sec is not None and duration_sec > 0.0:
                dur_lbl: QLabel = QLabel(self._format_duration_label(duration_sec))
                dur_lbl.setObjectName("msgDurationLabel")
                msg_vbox.addWidget(dur_lbl)

            if msg_index is not None and not self._is_remote_mode():
                action_row: QHBoxLayout = QHBoxLayout()
                action_row.setContentsMargins(2, 2, 0, 0)
                action_row.setSpacing(6)

                btn_branch: QPushButton = QPushButton("⑂ Branch")
                btn_branch.setObjectName("branchMsgBtn")
                btn_branch.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_branch.setToolTip("Fork a new chat session up to this response")
                target_idx: int = int(msg_index)
                btn_branch.clicked.connect(
                    lambda checked=False, b_idx=target_idx: self._on_branch_from_message(b_idx)
                )
                action_row.addWidget(btn_branch)
                action_row.addStretch()
                msg_vbox.addLayout(action_row)

            row_layout.addWidget(msg_wrapper)
            row_layout.addStretch()

        self.transcript_layout.insertLayout(insert_idx, row_layout)
        self._scroll_transcript_to_bottom(force=(role == "user"))

    def _apply_plus_button_style(self) -> None:
        # Styles the '+' button using a geometrically centered themed vector QIcon
        c: Dict[str, str] = get_colors()
        if self._deep_research_mode:
            self.btn_plus_menu.setIcon(build_centered_plus_icon(c["accent_bright"], size=18))
            self.btn_plus_menu.setStyleSheet(
                f"""
                QPushButton {{
                    background-color: {color_with_alpha(c["accent"], 0.26)};
                    border: 1.5px solid {c["accent"]};
                    border-radius: 10px;
                    padding: 0px;
                }}
                QPushButton:hover {{
                    background-color: {color_with_alpha(c["accent"], 0.38)};
                }}
                """
            )
        elif self._web_search_mode:
            self.btn_plus_menu.setIcon(build_centered_plus_icon(c["secondary_fg"], size=18))
            self.btn_plus_menu.setStyleSheet(
                f"""
                QPushButton {{
                    background-color: {color_with_alpha(c["secondary_fg"], 0.24)};
                    border: 1.5px solid {c["secondary_fg"]};
                    border-radius: 10px;
                    padding: 0px;
                }}
                QPushButton:hover {{
                    background-color: {color_with_alpha(c["secondary_fg"], 0.36)};
                }}
                """
            )
        else:
            self.btn_plus_menu.setIcon(build_centered_plus_icon(c["text_secondary"], size=18))
            self.btn_plus_menu.setStyleSheet(
                f"""
                QPushButton {{
                    background-color: {c["bg_card"]};
                    border: 1px solid {c["border_strong"]};
                    border-radius: 10px;
                    padding: 0px;
                }}
                QPushButton:hover {{
                    background-color: {c["accent_muted"]};
                    border: 1px solid {c["accent"]};
                }}
                """
            )

    def _open_plus_menu(self) -> None:
        # Opens the unified '+' popup menu for Image Attach, PDF Attach, and Deep Research toggle
        c: Dict[str, str] = get_colors()
        menu: QMenu = QMenu(self)
        menu.setStyleSheet(
            f"""
            QMenu {{
                background-color: {c["bg_card"]};
                color: {c["text_primary"]};
                border: 1px solid {color_with_alpha(c["accent"], 0.42)};
                border-radius: 9px;
                padding: 5px;
                font-size: 12px;
            }}
            QMenu::item {{
                padding: 7px 14px;
                border-radius: 6px;
            }}
            QMenu::item:selected {{
                background-color: {c["accent_muted"]};
                color: {c["text_primary"]};
            }}
            QMenu::item:disabled {{
                color: {c["text_disabled"]};
            }}
            QMenu::separator {{
                height: 1px;
                background: {c["border_subtle"]};
                margin: 4px 8px;
            }}
            """
        )

        act_img: QAction = menu.addAction("🖼  Attach Image...")
        act_img.setEnabled(not self._is_remote_mode())
        act_img.triggered.connect(self._open_image_file_dialog)

        act_pdf: QAction = menu.addAction("📄  Attach PDF...")
        act_pdf.setEnabled(not self._is_remote_mode())
        act_pdf.triggered.connect(self._open_pdf_file_dialog)

        menu.addSeparator()

        can_research: bool = searxng_manager.is_available() and not self._is_remote_mode()
        ws_label: str = (
            "🌐  AI Web Search (SearXNG)"
            if can_research
            else "🌐  AI Web Search (SearXNG Unavailable)"
        )
        act_web_search: QAction = menu.addAction(ws_label)
        act_web_search.setCheckable(True)
        act_web_search.setChecked(self._web_search_mode and can_research)
        act_web_search.setEnabled(can_research)
        act_web_search.toggled.connect(self._set_web_search_mode)

        dr_label: str = (
            "🔬  Deep Research Mode"
            if can_research
            else "🔬  Deep Research Mode (SearXNG Unavailable)"
        )
        act_research: QAction = menu.addAction(dr_label)
        act_research.setCheckable(True)
        act_research.setChecked(self._deep_research_mode and can_research)
        act_research.setEnabled(can_research)
        act_research.toggled.connect(self._set_deep_research_mode)

        menu.adjustSize()
        menu_h: int = menu.sizeHint().height()
        anchor: QPoint = self.btn_plus_menu.mapToGlobal(QPoint(0, -menu_h - 6))
        menu.exec(anchor)

    def on_searxng_status_changed(self, available: bool, active_url: str = "") -> None:
        # Syncs AI Web Search and Deep Research availability when SearXNG connects/disconnects or switching Remote mode
        can_research: bool = bool(available) and not self._is_remote_mode()
        if not can_research and self._deep_research_mode:
            self._set_deep_research_mode(False)
        if not can_research and self._web_search_mode:
            self._set_web_search_mode(False, persist=False)
            if not available and not self._is_remote_mode():
                notification_manager.notify(
                    title="AI Web Search Paused",
                    message="SearXNG went offline. Reconnect SearXNG in Settings -> AI & Ollama to resume AI Web Search.",
                    level="warning",
                )
        elif can_research and not self._web_search_mode and not self._deep_research_mode:
            active_sess: Optional[Dict[str, Any]] = None
            if chat_session_manager.active_session_id:
                active_sess = chat_session_manager.load_session(chat_session_manager.active_session_id)
            if active_sess and bool(active_sess.get("web_search_mode", False)):
                self._set_web_search_mode(True, persist=False)
        if can_research and active_url:
            self.btn_plus_menu.setToolTip(
                f"Attach image, attach PDF, or toggle AI Web Search / Deep Research (SearXNG: {active_url})"
            )
        else:
            self.btn_plus_menu.setToolTip("Attach image, attach PDF, or toggle AI Web Search / Deep Research")
        self._update_tool_pills(self._candidate_tool_names)

    def _sync_web_search_mode_from_session(self, session_data: Dict[str, Any]) -> None:
        # Restores session-persistent AI Web Search toggle without re-writing session JSON on disk
        desired: bool = bool(session_data.get("web_search_mode", False))
        self._set_web_search_mode(desired, persist=False)

    def _refresh_input_placeholder(self) -> None:
        # Keeps the prompt placeholder synchronized with Remote, Deep Research, and AI Web Search states
        if self._deep_research_mode:
            self.input_field.setPlaceholderText("Deep Research topic (SearXNG multi-step planner & web synthesis)...")
        elif self._web_search_mode:
            self.input_field.setPlaceholderText("AI Web Search active (SearXNG grounding — Shift+Enter for new line)...")
        elif self._is_remote_mode():
            self.input_field.setPlaceholderText(f"Remote command for {self._target_machine_name}...")
        else:
            self.input_field.setPlaceholderText("Ask AI, paste/drop an image or PDF (Shift+Enter for new line)...")

    def _set_web_search_mode(self, enabled: bool, persist: bool = True) -> None:
        # Toggles session-persistent SearXNG AI Web Search grounding and keeps it mutually exclusive with Deep Research
        can_enable: bool = bool(enabled) and searxng_manager.is_available() and not self._is_remote_mode()
        if can_enable and self._deep_research_mode:
            self._deep_research_mode = False
            if not self._is_processing:
                self.btn_send.setText("Run")
        self._web_search_mode = can_enable
        if persist and not self._is_remote_mode() and chat_session_manager.active_session_id:
            chat_session_manager.update_session_web_search_mode(
                chat_session_manager.active_session_id,
                can_enable,
            )
        self._apply_plus_button_style()
        self._refresh_input_placeholder()
        self._refresh_pending_attachments_bar()

    def _set_deep_research_mode(self, enabled: bool) -> None:
        # Updates Deep Research mode state, input prompt hint, and pending chip bar
        can_enable: bool = bool(enabled) and searxng_manager.is_available() and not self._is_remote_mode()
        if can_enable and self._web_search_mode:
            self._set_web_search_mode(False, persist=True)
        self._deep_research_mode = can_enable
        self._apply_plus_button_style()
        self._refresh_input_placeholder()
        if not self._is_processing:
            self.btn_send.setText("Research" if can_enable else "Run")
        self._refresh_pending_attachments_bar()

    def _ensure_vlm_configured(self) -> Optional[str]:
        # Enforces that a VLM (e.g. moondream:latest) is configured in Settings before using image chat
        vlm_model: str = get_configured_vlm_model()
        if not vlm_model:
            logger.warning("Blocked image chat attempt because no VLM model is configured in settings.")
            notification_manager.notify(
                title="Vision Model (VLM) Required",
                message=(
                    "Please configure a Vision Language Model (e.g. moondream:latest) "
                    "in Settings -> AI & Ollama before sending images."
                ),
                level="warning",
                callback=lambda: self._open_settings_dialog("models"),
            )
            return None
        return vlm_model

    def _open_image_file_dialog(self) -> None:
        if self._ensure_vlm_configured() is None:
            return
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Image(s) for Vision Chat",
            "",
            "Images (*.png *.jpg *.jpeg *.webp *.bmp *.gif)",
        )
        if files:
            self._add_image_files(files)

    def _open_pdf_file_dialog(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Select PDF Document(s) for Chat",
            "",
            "PDF Documents (*.pdf)",
        )
        if files:
            self._add_pdf_files(files)

    def _on_clipboard_image_pasted(self, raw_bytes: bytes, ext: str) -> None:
        if self._ensure_vlm_configured() is None:
            return
        if not raw_bytes:
            return
        self._pending_images.append({
            "bytes": raw_bytes,
            "ext": ext or "png",
            "label": f"Clipboard.{ext or 'png'}",
        })
        self._refresh_pending_attachments_bar()

    def _add_image_files(self, file_paths: List[str]) -> None:
        if self._ensure_vlm_configured() is None:
            return
        added: int = 0
        for raw_path in file_paths:
            p: Path = Path(str(raw_path))
            if not p.is_file() or p.suffix.lower() not in SUPPORTED_IMAGE_SUFFIXES:
                continue
            try:
                raw_bytes: bytes = p.read_bytes()
                if not raw_bytes:
                    continue
                self._pending_images.append({
                    "bytes": raw_bytes,
                    "ext": p.suffix.lstrip(".").lower() or "png",
                    "label": p.name,
                })
                added += 1
            except Exception as exc:
                logger.error(f"Failed to read attached image '{p}': {exc}")
        if added > 0:
            self._refresh_pending_attachments_bar()

    def _add_pdf_files(self, file_paths: List[str]) -> None:
        # Queues attached or dropped PDF documents for Main LLM reading via PyMuPDF4LLM
        added: int = 0
        for raw_path in file_paths:
            p: Path = Path(str(raw_path))
            if not p.is_file() or p.suffix.lower() not in SUPPORTED_PDF_SUFFIXES:
                continue
            try:
                raw_bytes: bytes = p.read_bytes()
                if not raw_bytes:
                    continue
                self._pending_pdfs.append({
                    "bytes": raw_bytes,
                    "label": p.name,
                })
                added += 1
            except Exception as exc:
                logger.error(f"Failed to read attached PDF '{p}': {exc}")
        if added > 0:
            self._refresh_pending_attachments_bar()

    def _remove_pending_image(self, index: int) -> None:
        if 0 <= index < len(self._pending_images):
            self._pending_images.pop(index)
            self._refresh_pending_attachments_bar()

    def _remove_pending_pdf(self, index: int) -> None:
        if 0 <= index < len(self._pending_pdfs):
            self._pending_pdfs.pop(index)
            self._refresh_pending_attachments_bar()

    def _clear_pending_attachments(self) -> None:
        self._pending_images.clear()
        self._pending_pdfs.clear()
        self._refresh_pending_attachments_bar()

    def _refresh_pending_attachments_bar(self) -> None:
        # Renders active Deep Research chip, pending image thumbnails, and pending PDF badges
        clear_layout(self.pending_attachments_layout)
        has_anything: bool = bool(
            self._deep_research_mode
            or self._web_search_mode
            or self._pending_images
            or self._pending_pdfs
        )
        if not has_anything:
            self.pending_attachments_bar.setVisible(False)
            return

        c: Dict[str, str] = get_colors()

        if self._web_search_mode:
            ws_chip: QFrame = QFrame()
            ws_chip.setStyleSheet(
                f"QFrame {{ background-color: {c['secondary_muted']}; "
                f"border: 1px solid {c['secondary_fg']}; border-radius: 6px; }}"
            )
            ws_row: QHBoxLayout = QHBoxLayout(ws_chip)
            ws_row.setContentsMargins(7, 3, 5, 3)
            ws_row.setSpacing(6)

            ws_lbl: QLabel = QLabel("🌐 AI Web Search ON")
            ws_lbl.setStyleSheet(
                f"color: {c['secondary_fg']}; font-size: 10px; font-weight: 700; font-family: monospace; border: none;"
            )
            ws_row.addWidget(ws_lbl)

            btn_ws_off: QPushButton = QPushButton("✕")
            btn_ws_off.setFixedSize(16, 16)
            btn_ws_off.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_ws_off.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {c['secondary_fg']}; border: none; font-size: 10px; font-weight: 700; }}"
                f"QPushButton:hover {{ color: {c['text_primary']}; }}"
            )
            btn_ws_off.clicked.connect(lambda: self._set_web_search_mode(False))
            ws_row.addWidget(btn_ws_off)
            self.pending_attachments_layout.addWidget(ws_chip)

        if self._deep_research_mode:
            dr_chip: QFrame = QFrame()
            dr_chip.setStyleSheet(
                f"QFrame {{ background-color: {c['accent_muted']}; "
                f"border: 1px solid {c['accent']}; border-radius: 6px; }}"
            )
            dr_row: QHBoxLayout = QHBoxLayout(dr_chip)
            dr_row.setContentsMargins(7, 3, 5, 3)
            dr_row.setSpacing(6)

            dr_lbl: QLabel = QLabel("🔬 Deep Research ON")
            dr_lbl.setStyleSheet(
                f"color: {c['accent_bright']}; font-size: 10px; font-weight: 700; font-family: monospace; border: none;"
            )
            dr_row.addWidget(dr_lbl)

            btn_dr_off: QPushButton = QPushButton("✕")
            btn_dr_off.setFixedSize(16, 16)
            btn_dr_off.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_dr_off.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {c['accent_bright']}; border: none; font-size: 10px; font-weight: 700; }}"
                f"QPushButton:hover {{ color: {c['text_primary']}; }}"
            )
            btn_dr_off.clicked.connect(lambda: self._set_deep_research_mode(False))
            dr_row.addWidget(btn_dr_off)
            self.pending_attachments_layout.addWidget(dr_chip)

        if self._pending_images:
            vlm_name: str = get_configured_vlm_model() or "VLM unset"
            vlm_tag: QLabel = QLabel(f"VLM: {vlm_name}")
            vlm_tag.setStyleSheet(
                f"background-color: {c['accent_muted']}; color: {c['accent_bright']}; "
                "border-radius: 5px; padding: 3px 7px; font-size: 10px; font-weight: 700; font-family: monospace;"
            )
            self.pending_attachments_layout.addWidget(vlm_tag)

            for idx, item in enumerate(self._pending_images):
                chip: QFrame = QFrame()
                chip.setStyleSheet(
                    f"QFrame {{ background-color: {c['bg_elevated']}; border: 1px solid {c['border']}; border-radius: 6px; }}"
                )
                chip_row: QHBoxLayout = QHBoxLayout(chip)
                chip_row.setContentsMargins(4, 3, 4, 3)
                chip_row.setSpacing(5)

                thumb: QLabel = QLabel()
                pix: QPixmap = QPixmap()
                pix.loadFromData(item["bytes"])
                if not pix.isNull():
                    thumb.setPixmap(
                        pix.scaled(
                            32,
                            32,
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation,
                        )
                    )
                chip_row.addWidget(thumb)

                lbl_name: QLabel = QLabel(str(item.get("label", "image"))[:16])
                lbl_name.setStyleSheet(f"color: {c['text_primary']}; font-size: 11px; border: none;")
                chip_row.addWidget(lbl_name)

                btn_x: QPushButton = QPushButton("✕")
                btn_x.setFixedSize(18, 18)
                btn_x.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_x.setStyleSheet(
                    f"QPushButton {{ background: transparent; color: {c['text_muted']}; border: none; font-size: 11px; font-weight: 700; }}"
                    f"QPushButton:hover {{ color: {c['error']}; }}"
                )
                btn_x.clicked.connect(lambda checked=False, i=idx: self._remove_pending_image(i))
                chip_row.addWidget(btn_x)
                self.pending_attachments_layout.addWidget(chip)

        if self._pending_pdfs:
            for idx, item in enumerate(self._pending_pdfs):
                p_chip: QFrame = QFrame()
                p_chip.setStyleSheet(
                    f"QFrame {{ background-color: {c['error_bg']}; "
                    f"border: 1px solid {c['error_border']}; border-radius: 6px; }}"
                )
                p_row: QHBoxLayout = QHBoxLayout(p_chip)
                p_row.setContentsMargins(6, 3, 4, 3)
                p_row.setSpacing(5)

                p_lbl: QLabel = QLabel(f"📄 {str(item.get('label', 'document.pdf'))[:20]}")
                p_lbl.setStyleSheet(f"color: {c['error']}; font-size: 11px; font-weight: 600; border: none;")
                p_row.addWidget(p_lbl)

                btn_px: QPushButton = QPushButton("✕")
                btn_px.setFixedSize(18, 18)
                btn_px.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_px.setStyleSheet(
                    f"QPushButton {{ background: transparent; color: {c['error']}; border: none; font-size: 11px; font-weight: 700; }}"
                    f"QPushButton:hover {{ color: {c['text_primary']}; }}"
                )
                btn_px.clicked.connect(lambda checked=False, i=idx: self._remove_pending_pdf(i))
                p_row.addWidget(btn_px)
                self.pending_attachments_layout.addWidget(p_chip)

        self.pending_attachments_layout.addStretch()
        self.pending_attachments_bar.setVisible(True)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        # Accepts dragged image or PDF files dropped anywhere on the Chat UI window
        mime = event.mimeData()
        if mime is not None and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    suffix: str = Path(url.toLocalFile()).suffix.lower()
                    if suffix in SUPPORTED_IMAGE_SUFFIXES or suffix in SUPPORTED_PDF_SUFFIXES:
                        event.acceptProposedAction()
                        return
        event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        event.accept()

    def dropEvent(self, event: QDropEvent) -> None:
        mime = event.mimeData()
        if mime is None or not mime.hasUrls():
            return
        dropped_images: List[str] = []
        dropped_pdfs: List[str] = []
        for url in mime.urls():
            if url.isLocalFile():
                fpath: str = url.toLocalFile()
                suffix: str = Path(fpath).suffix.lower()
                if suffix in SUPPORTED_IMAGE_SUFFIXES:
                    dropped_images.append(fpath)
                elif suffix in SUPPORTED_PDF_SUFFIXES:
                    dropped_pdfs.append(fpath)
        if dropped_images or dropped_pdfs:
            event.acceptProposedAction()
            if dropped_images:
                self._add_image_files(dropped_images)
            if dropped_pdfs:
                self._add_pdf_files(dropped_pdfs)

    def _on_input_text_changed(self, text: str) -> None:
        # Debounces Tier-0 keyword/group preview using configured slm_debounce_ms (default 150ms)
        self.slm_debounce_timer.stop()
        clean_text: str = text.strip()
        if not clean_text:
            self._candidate_tool_names = []
            self._last_preview_tools = []
            self._memory_candidates = []
            self.lbl_slm_status.setText("Tool Filtering: Ready")
            self._set_slm_status_dot("success")
            self._update_tool_pills([])
            self._refresh_memory_candidates_ui()
            return

        settings: Dict[str, Any] = load_settings()
        debounce_ms: int = max(0, int(settings.get("slm_debounce_ms", 150)))
        if debounce_ms <= 0:
            self._run_tier0_preview(clean_text)
        else:
            self.slm_debounce_timer.start(debounce_ms)

    def _run_tier0_preview(self, clean_text: str) -> None:
        if not clean_text:
            return
        if self._is_remote_mode():
            self._trigger_slm_filter()
            rem_cands: List[Dict[str, Any]] = match_memory_candidates(
                clean_text,
                limit=6,
                entries_override=self._get_active_machine_memory_entries(),
            )
            self._memory_candidates = rem_cands
            self._refresh_memory_candidates_ui(rem_cands)
            return

        tier0: Dict[str, Any] = tool_extractor.evaluate_tier0_routing(clean_text)
        preview_tools: List[str] = list(tier0.get("expanded_tools", []))
        conf: str = str(tier0.get("confidence", "none"))
        self._candidate_tool_names = preview_tools

        if conf == "high":
            self.lbl_slm_status.setText(f"Tier-0 Match ({len(preview_tools)} tools)")
            self._set_slm_status_dot("success")
        elif conf == "ambiguous":
            self.lbl_slm_status.setText("Tier-0 Weak (SLM on Submit)")
            self._set_slm_status_dot("warning")
        else:
            self.lbl_slm_status.setText("Tier-0 Direct Chat")
            self._set_slm_status_dot("accent")

        if preview_tools != self._last_preview_tools:
            self._last_preview_tools = list(preview_tools)
            self._update_tool_pills(preview_tools)

        mem_cands: List[Dict[str, Any]] = match_memory_candidates(
            clean_text,
            limit=6,
            entries_override=self._get_active_machine_memory_entries(),
        )
        self._memory_candidates = mem_cands
        self._refresh_memory_candidates_ui(mem_cands)

    def _on_debounce_timer_timeout(self) -> None:
        clean_text: str = self.input_field.text().strip()
        if not clean_text:
            self._candidate_tool_names = []
            self._last_preview_tools = []
            self._memory_candidates = []
            self._update_tool_pills([])
            self._refresh_memory_candidates_ui([])
            return
        self._run_tier0_preview(clean_text)

    def _trigger_slm_filter(self) -> None:
        # Initiates background speculative tool filtering on Local OR Remote machine
        prompt_text: str = self.input_field.text().strip()
        if not prompt_text:
            self._update_tool_pills([])
            return

        if self._is_remote_mode():
            self.lbl_slm_status.setText(f"Tool Filtering ({self._target_machine_name}): Filtering...")
            self._set_slm_status_dot("accent")
            r_worker = MeshRpcWorker(
                mesh_manager,
                self._target_machine_id,
                "slm_filter",
                {"prompt": prompt_text},
                timeout=12.0,
                parent=None,
            )
            self._register_worker(r_worker)
            self._current_remote_slm_worker = r_worker

            def _on_remote_slm(ok: bool, resp: Dict[str, Any], _err: str) -> None:
                if not self._is_remote_mode():
                    return
                matched: List[str] = list(resp.get("matched_tools", [])) if ok else []
                self._candidate_tool_names = matched
                self.lbl_slm_status.setText("Tool Filtering: Ready (Remote)")
                self._set_slm_status_dot("accent")
                self._update_tool_pills(matched)

            r_worker.rpc_completed.connect(_on_remote_slm)
            r_worker.start()
            return

        summaries: List[Dict[str, str]] = tool_extractor.get_tool_summaries()
        settings: Dict[str, Any] = load_settings()

        if self._current_slm_worker is not None and self._is_worker_running(self._current_slm_worker):
            try:
                self._current_slm_worker.abort()
                self._current_slm_worker.filter_completed.disconnect(self._on_slm_filter_completed)
                self._current_slm_worker.filter_failed.disconnect(self._on_slm_filter_failed)
            except (RuntimeError, TypeError) as exc:
                logger.debug(f"Tool filter signal already disconnected: {exc}")
        self._current_slm_worker = None

        self.lbl_slm_status.setText("Tool Filtering: Filtering...")
        self._set_slm_status_dot("warning")

        worker: SLMFilterWorker = SLMFilterWorker(
            prompt=prompt_text,
            tool_summaries=summaries,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=get_configured_tool_filter_model(settings),
            parent=None,
        )
        self._register_worker(worker)
        self._current_slm_worker = worker
        worker.filter_completed.connect(self._on_slm_filter_completed)
        worker.filter_failed.connect(self._on_slm_filter_failed)
        worker.start()

    def _on_slm_filter_completed(self, prompt_snapshot: str, tool_names: List[str]) -> None:
        # Handles (prompt_snapshot, selected_tool_names) from the speculative Tool Filtering worker
        if self._user_stop_requested:
            return
        self.lbl_slm_status.setText("Tool Filtering: Ready")
        self._set_slm_status_dot("success")

        clean_tools: List[str] = (
            [str(t).strip() for t in tool_names if str(t).strip()]
            if isinstance(tool_names, (list, tuple, set))
            else []
        )
        current_input: str = self.input_field.text().strip()
        if current_input:
            if not prompt_snapshot.strip() or prompt_snapshot.strip() == current_input:
                self._candidate_tool_names = list(clean_tools)
                self._update_tool_pills(clean_tools)
        else:
            self._candidate_tool_names = []
            self._update_tool_pills([])

        if self._pending_user_prompt is not None:
            prompt: str = self._pending_user_prompt
            self._pending_user_prompt = None
            self._execute_main_llm_with_filtered_tools(prompt, clean_tools)

    def _on_slm_filter_failed(self, error_msg: str) -> None:
        # Recovers cleanly when speculative Tool Filtering fails or times out
        if self._user_stop_requested:
            return
        logger.warning(f"SLM tool filtering failed: {error_msg}")
        self.lbl_slm_status.setText("Tool Filtering: Ready")
        self._set_slm_status_dot("warning")

        if self._pending_user_prompt is not None:
            prompt: str = self._pending_user_prompt
            self._pending_user_prompt = None
            self._execute_main_llm_with_filtered_tools(prompt, [])

    def _get_active_machine_memory_entries(self) -> List[Dict[str, Any]]:
        if self._is_remote_mode() and self._remote_state is not None:
            return list(self._remote_state.get("memories", []) or [])
        return get_all_memory_entries()

    def _refresh_memory_candidates_ui(self, candidates: Optional[List[Dict[str, Any]]] = None) -> None:
        if not hasattr(self, "mem_layout"):
            return
        all_entries: List[Dict[str, Any]] = self._get_active_machine_memory_entries()
        is_querying: bool = bool(self.input_field.text().strip()) if hasattr(self, "input_field") else False

        matched_ids: Set[str] = set()
        if candidates is not None:
            for c in candidates:
                c_id = str(c.get("_mem_id") or c.get("id") or "").strip()
                if c_id:
                    matched_ids.add(c_id)
        elif self._memory_candidates:
            for c in self._memory_candidates:
                c_id = str(c.get("_mem_id") or c.get("id") or "").strip()
                if c_id:
                    matched_ids.add(c_id)

        items: List[Dict[str, Any]] = []
        for idx, mem in enumerate(all_entries):
            mid: str = str(mem.get("_mem_id") or mem.get("id") or f"mem_{idx}").strip()
            tier1_title: str = str(
                mem.get("summary")
                or mem.get("_mem_title")
                or mem.get("title")
                or "Untitled Memory"
            ).strip()
            body: str = str(mem.get("_mem_content") or mem.get("content") or "").strip()
            tags_list: List[str] = [str(t).strip() for t in list(mem.get("tags", []) or []) if str(t).strip()]
            desc_text: str = body if body and body != tier1_title else (", ".join(f"#{t}" for t in tags_list) or tier1_title)

            item_copy: Dict[str, Any] = dict(mem)
            item_copy["_mem_id"] = mid
            item_copy["_mem_title"] = tier1_title
            item_copy["_mem_content"] = desc_text
            item_copy["_mem_sig"] = str(mem.get("_mem_sig", ""))
            items.append(item_copy)

        # Sort injected first, then matched candidates, then passive/idle memories (matching tool list order)
        def _sort_key(m: Dict[str, Any]) -> Tuple[int, str]:
            m_id = str(m.get("_mem_id", ""))
            m_sig = str(m.get("_mem_sig", ""))
            is_inj = bool(m_id and m_id in self._session_injected_memories and (not m_sig or self._session_injected_memories.get(m_id) == m_sig))
            is_cand = m_id in matched_ids
            rank = 0 if (is_inj or is_cand) else 1
            return (rank, str(m.get("_mem_title", "")).lower())

        items.sort(key=_sort_key)

        c: Dict[str, str] = get_colors()
        passive_pill_bg: str = color_with_alpha(c["bg_card"], 0.72)

        self.mem_container.setUpdatesEnabled(False)
        try:
            clear_layout(self.mem_layout)

            active_mem_count: int = 0
            for item in items:
                mid = str(item.get("_mem_id", ""))
                sig = str(item.get("_mem_sig", ""))
                is_injected: bool = bool(
                    mid
                    and mid in self._session_injected_memories
                    and (not sig or self._session_injected_memories.get(mid) == sig)
                )
                is_candidate: bool = is_querying and (mid in matched_ids)
                is_highlighted: bool = is_injected or is_candidate
                if is_highlighted:
                    active_mem_count += 1

                title_text: str = str(item.get("_mem_title", "Memory")).strip()
                desc_text = str(item.get("_mem_content", "")).strip()

                pill_card: QFrame = QFrame(self.mem_container)
                pill_card.setObjectName("memPillCard")
                pill_card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                pill_card.setToolTip(f"{title_text}: {desc_text}")

                if is_highlighted:
                    pill_card.setStyleSheet(
                        f"QFrame#memPillCard {{ background-color: {c['accent_muted']}; "
                        f"border: 1px solid {c['accent']}; border-radius: 6px; }}"
                    )
                else:
                    pill_card.setStyleSheet(
                        f"QFrame#memPillCard {{ background-color: {passive_pill_bg}; "
                        f"border: 1px solid {c['border_subtle']}; border-radius: 6px; }}"
                    )

                p_layout: QVBoxLayout = QVBoxLayout(pill_card)
                p_layout.setContentsMargins(7, 4, 7, 4)
                p_layout.setSpacing(2)

                title_row: QHBoxLayout = QHBoxLayout()
                title_row.setContentsMargins(0, 0, 0, 0)
                title_row.setSpacing(4)

                name_lbl: QLabel = QLabel(title_text, pill_card)
                name_lbl.setMinimumWidth(0)
                name_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                if is_highlighted:
                    name_lbl.setStyleSheet(
                        f"color: {c['accent_bright']}; font-weight: 700; font-size: 11px; background: transparent; border: none;"
                    )
                else:
                    name_lbl.setStyleSheet(
                        f"color: {c['text_secondary']}; font-weight: 600; font-size: 11px; background: transparent; border: none;"
                    )
                title_row.addWidget(name_lbl, 1)

                if is_candidate:
                    badge_text: str = "ACTIVE"
                elif is_injected:
                    badge_text = "INJECTED"
                else:
                    badge_text = "PASSIVE" if not is_querying else "IDLE"

                badge_lbl: QLabel = QLabel(badge_text, pill_card)
                badge_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                if is_highlighted:
                    badge_lbl.setStyleSheet(
                        f"background-color: {c['primary']}; color: {c['on_primary']}; border-radius: 3px; "
                        "padding: 1px 4px; font-size: 8px; font-weight: 700; border: none;"
                    )
                else:
                    badge_lbl.setStyleSheet(
                        f"background-color: {c['bg_elevated']}; color: {c['text_muted']}; border-radius: 3px; "
                        "padding: 1px 4px; font-size: 8px; border: none;"
                    )
                title_row.addWidget(badge_lbl)
                p_layout.addLayout(title_row)

                if desc_text:
                    compact_desc: str = desc_text if len(desc_text) <= 44 else desc_text[:41] + "..."
                    desc_lbl: QLabel = QLabel(compact_desc, pill_card)
                    desc_lbl.setWordWrap(True)
                    desc_lbl.setMinimumWidth(0)
                    desc_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                    desc_lbl.setStyleSheet(f"color: {c['text_muted']}; font-size: 9px; background: transparent; border: none;")
                    p_layout.addWidget(desc_lbl)

                self.mem_layout.addWidget(pill_card)

            self.mem_layout.addStretch()
        finally:
            self.mem_container.setUpdatesEnabled(True)

        total_shown: int = len(items)
        self.lbl_mem_count.setText(f"{active_mem_count}/{total_shown} active")
        if hasattr(self, "lbl_mem_status") and hasattr(self, "mem_status_dot"):
            scope_prefix: str = f"Memory Filter ({self._target_machine_name})" if self._is_remote_mode() else "Memory Filter"
            if is_querying:
                if matched_ids:
                    self.lbl_mem_status.setText(f"{scope_prefix}: {len(matched_ids)} matched")
                    self._set_mem_status_dot("success")
                else:
                    self.lbl_mem_status.setText(f"{scope_prefix}: No match")
                    self._set_mem_status_dot("text_muted")
            elif active_mem_count > 0:
                self.lbl_mem_status.setText(f"{scope_prefix}: {active_mem_count} injected")
                self._set_mem_status_dot("success")
            else:
                self.lbl_mem_status.setText(f"{scope_prefix}: Ready")
                self._set_mem_status_dot("accent")

    def _append_saved_memory_feedback_card(self, title: str, formatted_block: str) -> None:
        if not title or not formatted_block:
            return
        card: CollapsibleMessageCard = CollapsibleMessageCard(
            role_tag="MEMORY",
            summary_title=title,
            full_content=formatted_block,
            accent_color="success",
        )
        tail_offset: int = 2 if self._inline_status_widget is not None else 1
        insert_idx: int = max(0, self.transcript_layout.count() - tail_offset)
        self.transcript_layout.insertWidget(insert_idx, card)
        self._scroll_transcript_to_bottom(force=False)

    def _maybe_schedule_memory_extraction(
        self,
        session_id: str,
        user_prompt: str,
        assistant_reply: str = "",
    ) -> None:
        if self._is_remote_mode():
            return
        clean_sid: str = str(session_id or "").strip()
        clean_prompt: str = str(user_prompt or "").strip()
        if not clean_sid or not clean_prompt or not should_attempt_memory_extraction(clean_prompt):
            return

        m_worker: MemoryExtractWorker = MemoryExtractWorker(
            session_id=clean_sid,
            user_prompt=clean_prompt,
            assistant_reply=assistant_reply,
            parent=None,
        )
        self._register_worker(m_worker)
        self._current_mem_extract_worker = m_worker
        m_worker.memory_saved.connect(self._on_auto_memory_saved)
        m_worker.start()

    def _on_auto_memory_saved(self, session_id: str, result: Dict[str, Any]) -> None:
        mem_obj: Dict[str, Any] = dict(result.get("memory") or {})
        action_str: str = str(result.get("action", "created")).strip().lower()
        formatted_block: str = str(result.get("formatted_block", "")).strip()
        summary_txt: str = str(mem_obj.get("summary", "Memory")).strip()
        if not formatted_block:
            return

        badge_word: str = "Merged" if action_str == "merged" else "Saved"
        card_title: str = f"Memory {badge_word}: {summary_txt}"

        target_session = self._load_target_session_without_switching_view(session_id)
        target_session.setdefault("messages", []).append(
            {
                "role": "memory_saved",
                "title": card_title,
                "summary": summary_txt,
                "action": action_str,
                "content": formatted_block,
            }
        )
        chat_session_manager.save_session(target_session)

        cur_sid: str = str(chat_session_manager.active_session_id or "").strip()
        if not self._is_remote_mode() and cur_sid == session_id:
            self._append_saved_memory_feedback_card(card_title, formatted_block)
            self._refresh_memory_candidates_ui()

    def _append_collapsed_memory_card(self, titles: List[str], formatted_block: str, persist: bool = True) -> None:
        if not titles or not formatted_block:
            return
        summary_str: str = f"Injected Memories ({len(titles)}): " + ", ".join(titles[:4])
        if len(titles) > 4:
            summary_str += "..."
        card: CollapsibleMessageCard = CollapsibleMessageCard(
            role_tag="MEMORY",
            summary_title=summary_str,
            full_content=formatted_block,
            accent_color="accent",
        )
        if not persist or self._is_viewing_request_session():
            tail_offset: int = 2 if self._inline_status_widget is not None else 1
            insert_idx: int = max(0, self.transcript_layout.count() - tail_offset)
            self.transcript_layout.insertWidget(insert_idx, card)
            self._scroll_transcript_to_bottom(force=False)
        else:
            card.deleteLater()
        if persist:
            target_session = self._load_target_session_without_switching_view(self._active_request_session_id)
            target_session.setdefault("messages", []).append(
                {
                    "role": "memory_injection",
                    "titles": list(titles),
                    "content": formatted_block,
                }
            )
            target_session["injected_memories"] = dict(target_session.get("injected_memories") or self._session_injected_memories)
            chat_session_manager.save_session(target_session)

    def _update_tool_pills(self, active_tool_names: List[str]) -> None:
        # Renders compact tool items in the Right Pane (populates immediately even on fresh startup)
        was_visible: bool = self.isVisible()
        self._tools_dirty = False

        self.tools_widget.setUpdatesEnabled(False)
        if was_visible:
            self.tools_widget.hide()
        try:
            clear_layout(self.tools_layout)

            if self._is_remote_mode() and self._remote_state is not None:
                all_summaries: List[Dict[str, str]] = list(self._remote_state.get("tools", []))
            else:
                all_summaries = tool_extractor.get_tool_summaries()

            is_querying: bool = bool(self.input_field.text().strip())
            persisted_set: Set[str] = (
                set(tool_extractor.expand_tool_groups(self._session_active_tools))
                if not self._is_remote_mode()
                else set()
            )
            candidate_set: Set[str] = (
                set(tool_extractor.expand_tool_groups(active_tool_names))
                if (is_querying and not self._is_remote_mode())
                else (set(active_tool_names) if is_querying else set())
            )
            active_set: Set[str] = persisted_set | candidate_set

            self.lbl_tools_count.setText(f"{len(active_set)}/{len(all_summaries)} active")

            c: Dict[str, str] = get_colors()
            passive_pill_bg: str = color_with_alpha(c["bg_card"], 0.72)

            if not all_summaries:
                no_lbl: QLabel = QLabel("No extensions or tools currently enabled.", self.tools_widget)
                no_lbl.setWordWrap(True)
                no_lbl.setStyleSheet(
                    f"color: {c['text_muted']}; font-size: 11px; font-style: italic; padding: 6px; background: transparent; border: none;"
                )
                self.tools_layout.addWidget(no_lbl)
                self.tools_layout.addStretch()
                return

            sorted_tools: List[Dict[str, str]] = sorted(
                all_summaries,
                key=lambda t: (0 if t["name"] in active_set else 1, t["name"]),
            )

            for tool_info in sorted_tools:
                name: str = tool_info["name"]
                desc_text: str = tool_info["description"]
                is_active: bool = name in active_set

                pill_card: QFrame = QFrame(self.tools_widget)
                pill_card.setObjectName("toolPillCard")
                pill_card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                pill_card.setToolTip(f"{name}: {desc_text}")

                if is_active:
                    pill_card.setStyleSheet(
                        f"QFrame#toolPillCard {{ background-color: {c['accent_muted']}; "
                        f"border: 1px solid {c['accent']}; border-radius: 6px; }}"
                    )
                else:
                    pill_card.setStyleSheet(
                        f"QFrame#toolPillCard {{ background-color: {passive_pill_bg}; "
                        f"border: 1px solid {c['border_subtle']}; border-radius: 6px; }}"
                    )

                p_layout: QVBoxLayout = QVBoxLayout(pill_card)
                p_layout.setContentsMargins(7, 4, 7, 4)
                p_layout.setSpacing(2)

                title_row: QHBoxLayout = QHBoxLayout()
                title_row.setContentsMargins(0, 0, 0, 0)
                title_row.setSpacing(4)

                name_lbl: QLabel = QLabel(name, pill_card)
                name_lbl.setMinimumWidth(0)
                name_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                if is_active:
                    name_lbl.setStyleSheet(
                        f"color: {c['accent_bright']}; font-weight: 700; font-size: 11px; background: transparent; border: none;"
                    )
                else:
                    name_lbl.setStyleSheet(
                        f"color: {c['text_secondary']}; font-weight: 600; font-size: 11px; background: transparent; border: none;"
                    )
                title_row.addWidget(name_lbl, 1)

                if name in candidate_set:
                    badge_text: str = "ACTIVE"
                elif name in persisted_set:
                    badge_text = "PERSISTED"
                else:
                    badge_text = "PASSIVE" if not is_querying else "IDLE"
                badge_lbl: QLabel = QLabel(
                    badge_text,
                    pill_card,
                )
                badge_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                if is_active:
                    badge_lbl.setStyleSheet(
                        f"background-color: {c['primary']}; color: {c['on_primary']}; border-radius: 3px; "
                        "padding: 1px 4px; font-size: 8px; font-weight: 700; border: none;"
                    )
                else:
                    badge_lbl.setStyleSheet(
                        f"background-color: {c['bg_elevated']}; color: {c['text_muted']}; border-radius: 3px; "
                        "padding: 1px 4px; font-size: 8px; border: none;"
                    )
                title_row.addWidget(badge_lbl)
                p_layout.addLayout(title_row)

                if desc_text:
                    compact_desc: str = desc_text if len(desc_text) <= 44 else desc_text[:41] + "..."
                    desc_lbl: QLabel = QLabel(compact_desc, pill_card)
                    desc_lbl.setWordWrap(True)
                    desc_lbl.setMinimumWidth(0)
                    desc_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                    desc_lbl.setStyleSheet(f"color: {c['text_muted']}; font-size: 9px; background: transparent; border: none;")
                    p_layout.addWidget(desc_lbl)

                self.tools_layout.addWidget(pill_card)

            self.tools_layout.addStretch()
        finally:
            if was_visible:
                self.tools_widget.show()
            self.tools_widget.setUpdatesEnabled(True)

    def _set_send_button_running(self, running: bool) -> None:
        # Switches the action button between Run/Research (theme primary) and Stop (theme error) while active
        c: Dict[str, str] = get_colors()
        self.btn_send.setEnabled(True)
        if running:
            self.btn_send.setText("Stop")
            self.btn_send.setToolTip("Stop current generation")
            self.btn_send.setStyleSheet(
                f"""
                QPushButton {{
                    background-color: {c["error_fill"]};
                    color: {c["on_error"]};
                    border-radius: 10px;
                    padding: 0px 20px;
                    font-size: 14px;
                    font-weight: 600;
                    border: none;
                }}
                QPushButton:hover {{
                    background-color: {c["error_hover"]};
                }}
                """
            )
        else:
            self.btn_send.setText("Research" if self._deep_research_mode else "Run")
            self.btn_send.setToolTip("Run prompt (Enter to submit, Shift+Enter for new line)")
            self.btn_send.setStyleSheet(
                f"""
                QPushButton {{
                    background-color: {c["primary"]};
                    color: {c["on_primary"]};
                    border-radius: 10px;
                    padding: 0px 20px;
                    font-size: 14px;
                    font-weight: 600;
                    border: none;
                }}
                QPushButton:hover {{
                    background-color: {c["primary_hover"]};
                }}
                QPushButton:pressed {{
                    background-color: {c["primary_active"]};
                }}
                QPushButton:disabled {{
                    background-color: {c["bg_elevated"]};
                    color: {c["text_disabled"]};
                }}
                """
            )

    def _on_send_or_stop_clicked(self) -> None:
        if self._is_processing:
            self._on_stop_generation()
        else:
            self._on_user_submit()

    def _on_stop_generation(self) -> None:
        # Halts active SLM routing, LLM streaming, tool loops, or Deep Research immediately on user Stop click
        if not self._is_processing:
            return
        logger.info("User clicked Stop button; halting active generation pipeline.")
        self._user_stop_requested = True
        self._is_processing = False
        self._pending_user_prompt = None
        self._react_nudge_count = 99
        self._set_send_button_running(False)
        self._set_inline_processing_status("")
        self.lbl_slm_status.setText("Tool Filtering: Ready")
        self._set_slm_status_dot("success")

        if self._current_slm_worker is not None:
            try:
                self._current_slm_worker.abort()
                self._current_slm_worker.filter_completed.disconnect(self._on_slm_filter_completed)
                self._current_slm_worker.filter_failed.disconnect(self._on_slm_filter_failed)
            except Exception:
                pass
            self._current_slm_worker = None

        if self._current_chat_worker is not None:
            try:
                self._current_chat_worker.abort()
                self._current_chat_worker.token_streamed.disconnect(self._on_llm_token_streamed)
                self._current_chat_worker.thinking_extracted.disconnect(self._on_llm_thinking_extracted)
                self._current_chat_worker.memory_injected.disconnect(self._on_llm_memory_injected)
                self._current_chat_worker.response_ready.disconnect(self._on_llm_response)
                self._current_chat_worker.tool_call_requested.disconnect(self._on_tool_call_requested)
                self._current_chat_worker.request_failed.disconnect(self._on_chat_failed)
            except Exception:
                pass
            self._current_chat_worker = None

        if self._current_research_worker is not None:
            for cancel_name in ("abort", "cancel", "stop"):
                cancel_fn = getattr(self._current_research_worker, cancel_name, None)
                if callable(cancel_fn):
                    try:
                        cancel_fn()
                    except Exception:
                        pass
            try:
                self._current_research_worker.progress_updated.disconnect(self._on_deep_research_progress)
                self._current_research_worker.research_completed.disconnect(self._on_deep_research_finished)
                self._current_research_worker.research_failed.disconnect(self._on_deep_research_failed)
            except Exception:
                pass
            self._current_research_worker = None

        self._cancel_pending_clarification_for_stop()
        steps_snapshot: List[Dict[str, str]] = self._finalize_active_ai_steps(auto_collapse=True)
        partial_text: str = str(self._streaming_text_buffer or "").strip()
        self._clear_streaming_bubble()
        self._turn_collected_image_paths = []

        req_sid: str = self._active_request_session_id
        viewing_same: bool = self._is_viewing_request_session()
        self._active_request_session_id = ""

        if partial_text and not self._is_remote_mode():
            used_model: str = self._active_request_model or get_configured_main_model()
            target_session = self._load_target_session_without_switching_view(req_sid)
            assistant_record: Dict[str, Any] = {
                "role": "assistant",
                "model": used_model,
                "content": partial_text,
            }
            if steps_snapshot:
                assistant_record["ai_steps"] = steps_snapshot
            target_session["messages"].append(assistant_record)
            saved_idx: int = len(target_session["messages"]) - 1
            chat_session_manager.save_session(target_session)
            if viewing_same:
                self._add_message_bubble(
                    "assistant",
                    partial_text,
                    model_name=used_model,
                    msg_index=saved_idx,
                )

    def _on_user_submit(self) -> None:
        # Handles user command submission: always passes user prompts to Main LLM first (VLM/PDF act as LLM tools)
        if self._is_processing:
            return
        self._user_stop_requested = False
        self._turn_start_ts = time.perf_counter()

        user_text: str = self.input_field.text().strip()
        has_images: bool = len(self._pending_images) > 0
        has_pdfs: bool = len(self._pending_pdfs) > 0
        if not user_text and not has_images and not has_pdfs:
            return

        if not has_images and not has_pdfs and user_text.lower() in ("exit", "quit", ":q", "exit app"):
            logger.info(f"User requested exit via prompt: '{user_text}'")
            self.app_exit_requested.emit()
            return

        if has_images:
            checked_vlm: Optional[str] = self._ensure_vlm_configured()
            if checked_vlm is None:
                return
            if not user_text:
                user_text = "Describe and analyze this image."
        elif has_pdfs and not user_text:
            user_text = "Summarize and analyze this PDF document."

        saved_image_paths: List[str] = []
        if has_images:
            for item in self._pending_images:
                saved_path: str = save_chat_image_bytes(
                    item["bytes"],
                    ext=str(item.get("ext", "png")),
                )
                saved_image_paths.append(saved_path)

        saved_pdf_paths: List[str] = []
        if has_pdfs:
            for item in self._pending_pdfs:
                saved_pdf: str = save_chat_pdf_bytes(
                    item["bytes"],
                    original_name=str(item.get("label", "document.pdf")),
                )
                saved_pdf_paths.append(saved_pdf)

        if has_images or has_pdfs:
            self._clear_pending_attachments()

        was_debouncing: bool = self.slm_debounce_timer.isActive()
        cached_candidates: List[str] = list(self._candidate_tool_names)
        self.slm_debounce_timer.stop()

        self.input_field.blockSignals(True)
        self.input_field.clear()
        self.input_field.blockSignals(False)

        self._candidate_tool_names = []
        self._last_preview_tools = []
        self._turn_collected_image_paths = []
        self._update_tool_pills([])
        self._active_ai_steps_card = None
        self._active_tools_bar = None
        self._pending_user_msg_index = None

        self._add_message_bubble(
            "user",
            user_text,
            image_paths=saved_image_paths,
            pdf_paths=saved_pdf_paths,
        )

        if self._is_remote_mode():
            self._is_processing = True
            self._set_send_button_running(True)
            self._set_inline_processing_status(f"Running command on {self._target_machine_name} (encrypted RPC)...")
            remote_sess_id: str = ""
            if self._remote_state is not None:
                remote_sess_id = str(self._remote_state.get("active_session", {}).get("id", ""))
            r_worker = MeshRpcWorker(
                mesh_manager,
                self._target_machine_id,
                "remote_chat",
                {"prompt": user_text, "session_id": remote_sess_id},
                timeout=100.0,
                parent=None,
            )
            self._register_worker(r_worker)
            r_worker.rpc_completed.connect(self._on_remote_chat_completed)
            r_worker.start()
            return

        active_session = chat_session_manager.get_or_create_active_session()
        self._active_request_session_id = str(active_session.get("id", "")).strip()
        self._last_submitted_user_prompt = user_text
        if len(active_session.get("messages", [])) <= 1:
            active_session["title"] = user_text[:28] + ("..." if len(user_text) > 28 else "")
            self.lbl_session_title.setText(active_session["title"])
            self._refresh_session_list()
        user_msg_record: Dict[str, Any] = {"role": "user", "content": user_text}
        if saved_image_paths:
            user_msg_record["image_paths"] = saved_image_paths
        if saved_pdf_paths:
            user_msg_record["pdf_paths"] = saved_pdf_paths
        active_session["messages"].append(user_msg_record)
        self._pending_user_msg_index = len(active_session["messages"]) - 1
        chat_session_manager.save_session(active_session)

        if not has_images and not has_pdfs and self._deep_research_mode:
            if not searxng_manager.is_available():
                self._set_deep_research_mode(False)
                notification_manager.notify(
                    title="SearXNG Unavailable",
                    message="Enable and approve a SearXNG instance to use Deep Research.",
                    level="warning",
                )
            else:
                self._execute_deep_research(user_text)
                return

        summaries: List[Dict[str, str]] = tool_extractor.get_tool_summaries()
        tier0_res: Dict[str, Any] = tool_extractor.evaluate_tier0_routing(
            prompt=user_text,
            tool_summaries=summaries,
        )
        t0_conf: str = str(tier0_res.get("confidence", "none"))
        t0_tools: List[str] = list(tier0_res.get("expanded_tools", []))
        t0_score: int = int(tier0_res.get("top_score", 0))

        logger.info(
            f"[Tier-0 Router] Submit evaluation: confidence='{t0_conf}' top_score={t0_score} "
            f"matched={tier0_res.get('matched_tools', [])} expanded={t0_tools}"
        )

        # Tier-0 High Confidence or Zero-Signal Pure Chat: bypass SLM completely (0ms overhead, no VRAM swap)
        if t0_conf in ("high", "none"):
            self.lbl_slm_status.setText("Tiered Routing: Ready")
            self._set_slm_status_dot("success")
            self._execute_main_llm_with_filtered_tools(user_text, t0_tools)
            return

        # Tier-1 Ambiguous Prompt: invoke SLM group router on submit only
        settings: Dict[str, Any] = load_settings()
        router_model: str = (
            get_configured_tool_filter_model(settings)
            or get_configured_slm_model(settings)
        )
        if not router_model:
            logger.info("[Tier-1 SLM Router] No SLM configured; using Tier-0 partial matches.")
            self._execute_main_llm_with_filtered_tools(user_text, t0_tools)
            return

        last_assistant_ctx: str = ""
        for prev_msg in reversed(active_session.get("messages", [])[:-1]):
            if str(prev_msg.get("role", "")).strip().lower() == "assistant":
                prev_txt: str = str(prev_msg.get("content", "")).strip()
                if prev_txt:
                    last_assistant_ctx = prev_txt
                    break

        self._is_processing = True
        self._set_send_button_running(True)
        self.lbl_slm_status.setText("Tier-1 SLM: Routing...")
        self._set_slm_status_dot("warning")
        self._set_inline_processing_status(f"Tier-1 SLM routing ambiguous prompt ({router_model})...")
        self._pending_user_prompt = user_text

        worker = SLMFilterWorker(
            prompt=user_text,
            tool_summaries=summaries,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=router_model,
            keep_alive="2m",
            recent_context=last_assistant_ctx,
            parent=None,
        )
        self._register_worker(worker)
        self._current_slm_worker = worker
        worker.filter_completed.connect(self._on_slm_filter_completed)
        worker.filter_failed.connect(self._on_slm_filter_failed)
        worker.start()

    def _on_deep_research_progress(self, status_msg: str) -> None:
        self._set_inline_processing_status(status_msg)
        if status_msg.strip():
            self._ensure_active_ai_steps_card("🔬 Deep Research", status_msg.strip())

    def _execute_deep_research(self, topic: str) -> None:
        self._is_processing = True
        self._set_send_button_running(True)
        if not self._active_request_session_id:
            self._active_request_session_id = str(
                chat_session_manager.get_or_create_active_session().get("id", "")
            ).strip()
        main_model: str = get_configured_main_model()
        self._active_request_model = f"{main_model or 'SLM'} · Deep Research"
        init_status: str = "Deep Research: Planning initial search queries..."
        self._set_inline_processing_status(init_status)
        self._ensure_active_ai_steps_card("🔬 Deep Research Started", init_status)

        r_worker: DeepResearchWorker = DeepResearchWorker(topic=topic, max_iterations=None, parent=None)
        self._register_worker(r_worker)
        self._current_research_worker = r_worker
        r_worker.progress_updated.connect(self._on_deep_research_progress)
        r_worker.research_completed.connect(self._on_deep_research_finished)
        r_worker.research_failed.connect(self._on_deep_research_failed)
        r_worker.start()

    def _on_deep_research_failed(self, err_msg: str) -> None:
        if self._user_stop_requested:
            return
        self._is_processing = False
        self._set_send_button_running(False)
        self._set_inline_processing_status("")
        self._finalize_active_ai_steps(auto_collapse=True)
        self._on_chat_failed(err_msg or "Deep Research failed.")

    def _on_deep_research_finished(self, result: Dict[str, Any]) -> None:
        if self._user_stop_requested:
            return
        self._is_processing = False
        self._set_send_button_running(False)
        self._set_inline_processing_status("")

        if str(result.get("status", "")).lower() != "success":
            self._finalize_active_ai_steps(auto_collapse=True)
            err_msg: str = str(result.get("message", "Deep Research failed."))
            self._on_chat_failed(err_msg)
            return

        steps_snapshot: List[Dict[str, str]] = self._finalize_active_ai_steps(auto_collapse=True)
        elapsed_sec: Optional[float] = None
        if self._turn_start_ts > 0.0:
            elapsed_sec = round(max(0.0, time.perf_counter() - self._turn_start_ts), 2)
            self._turn_start_ts = 0.0

        report_md: str = str(
            result.get("report_markdown") or result.get("report", "")
        ).strip() or "No findings produced."
        res_image_paths: List[str] = [
            str(p) for p in (result.get("image_paths", []) or []) if str(p).strip()
        ]
        used_model: str = self._active_request_model or get_configured_main_model()

        req_sid: str = self._active_request_session_id
        viewing_same: bool = self._is_viewing_request_session()
        target_session = self._load_target_session_without_switching_view(req_sid)
        assistant_record: Dict[str, Any] = {
            "role": "assistant",
            "model": used_model,
            "content": report_md,
        }
        if elapsed_sec is not None:
            assistant_record["duration_sec"] = elapsed_sec
        if res_image_paths:
            assistant_record["image_paths"] = res_image_paths
        if steps_snapshot:
            assistant_record["ai_steps"] = steps_snapshot
        target_session["messages"].append(assistant_record)
        saved_idx: int = len(target_session["messages"]) - 1
        chat_session_manager.save_session(target_session)
        self._active_request_session_id = ""

        if viewing_same:
            self._add_message_bubble(
                "assistant",
                report_md,
                model_name=used_model,
                image_paths=res_image_paths,
                msg_index=saved_idx,
                duration_sec=elapsed_sec,
            )
        self._maybe_auto_rename_session_after_first_reply(target_session)

        if not self.isVisible() or not self.isActiveWindow():
            notification_manager.notify(
                title="Deep Research Completed",
                message=f"Finished report ({len(result.get('sources', []))} sources analyzed).",
                level="notify",
                callback=self.bring_to_front,
            )

    def _execute_main_llm_with_filtered_tools(self, prompt: str, tool_names: List[str]) -> None:
        self._is_processing = True
        self._set_send_button_running(True)
        self._tool_call_depth = 0
        self._executed_tools_in_turn = set()
        self._executed_call_signatures = set()
        self._react_nudge_count = 0
        self._pending_turn_saved_memories = []

        if not self._active_request_session_id:
            self._active_request_session_id = str(
                chat_session_manager.get_or_create_active_session().get("id", "")
            ).strip()
        active_session = self._load_target_session_without_switching_view(self._active_request_session_id)
        viewing_same: bool = self._is_viewing_request_session()
        history_messages: List[Dict[str, Any]] = active_session.get("messages", [])
        session_has_images: bool = any(bool(m.get("image_paths")) for m in history_messages)
        session_has_pdfs: bool = any(bool(m.get("pdf_paths")) for m in history_messages)

        persisted_tools: List[str] = list(active_session.get("active_tools", []) or [])
        merged_raw_tools: List[str] = list(persisted_tools)
        for t_name in tool_names:
            if t_name not in merged_raw_tools:
                merged_raw_tools.append(t_name)
        if session_has_images and "analyze_image" not in merged_raw_tools:
            merged_raw_tools.append("analyze_image")
        if session_has_pdfs and "read_pdf" not in merged_raw_tools:
            merged_raw_tools.append("read_pdf")

        web_search_grounded: bool = bool(
            self._web_search_mode
            and searxng_manager.is_available()
            and not self._is_remote_mode()
        )
        if web_search_grounded:
            for ws_tool in ("web_search", "fetch_webpage"):
                if ws_tool not in merged_raw_tools:
                    merged_raw_tools.append(ws_tool)

        effective_tools: List[str] = tool_extractor.expand_tool_groups(merged_raw_tools)
        active_session["active_tools"] = list(effective_tools)

        self._turn_tool_names = list(effective_tools)
        if (
            self._pending_user_msg_index is not None
            and 0 <= self._pending_user_msg_index < len(history_messages)
            and history_messages[self._pending_user_msg_index].get("role") == "user"
        ):
            history_messages[self._pending_user_msg_index]["active_tools"] = list(effective_tools)
        chat_session_manager.save_session(active_session)

        if viewing_same:
            self._session_active_tools = list(effective_tools)
            self._active_tools_bar = self._insert_active_tools_bar(effective_tools)
            self._update_tool_pills([])

        prev_injected: Dict[str, str] = dict(active_session.get("injected_memories") or {})
        mem_pack: Dict[str, Any] = collect_injection_for_prompt(
            prompt=prompt,
            already_injected=prev_injected,
            max_items=4,
        )
        injected_list: List[Dict[str, Any]] = list(mem_pack.get("injected", []))
        injected_block: str = str(mem_pack.get("formatted_block", ""))
        if injected_list and injected_block:
            updated_inj_map: Dict[str, str] = dict(mem_pack.get("injected_map", {}))
            active_session["injected_memories"] = updated_inj_map
            if viewing_same:
                self._session_injected_memories = updated_inj_map
                self._memory_candidates = list(mem_pack.get("candidates", []))
                self._refresh_memory_candidates_ui(self._memory_candidates)
            self._append_collapsed_memory_card(
                titles=list(mem_pack.get("titles", [])),
                formatted_block=injected_block,
                persist=True,
            )
            active_session = self._load_target_session_without_switching_view(self._active_request_session_id)
            history_messages = active_session.get("messages", [])

        settings: Dict[str, Any] = load_settings()
        selected_model: str = get_configured_main_model(settings)
        self._active_request_model = selected_model
        self._set_inline_processing_status(
            f"Generating response ({len(effective_tools)} filtered tools injected)..."
        )
        filtered_schemas: List[Dict[str, Any]] = tool_extractor.filter_schemas_by_names(effective_tools)
        injected_schema_names: Set[str] = {
            str(s.get("function", {}).get("name", "")).strip()
            for s in filtered_schemas
            if isinstance(s, dict)
        }
        if "web_search" in effective_tools and "web_search" not in injected_schema_names:
            self._ensure_active_ai_steps_card(
                "⚠ Web Search Unavailable (SearXNG Offline)",
                "Enable or connect a SearXNG instance in Settings -> AI & Ollama to use web_search.",
            )

        active_session["model"] = selected_model
        worker_messages: List[Dict[str, Any]] = [
            dict(m) for m in history_messages if str(m.get("role", "")) not in ("memory_injection", "memory_saved", "clarification_form")
        ]
        if injected_block:
            if worker_messages and str(worker_messages[0].get("role", "")).strip().lower() == "system":
                worker_messages[0]["content"] = f"{str(worker_messages[0].get('content', '')).rstrip()}\n\n{injected_block}"
            else:
                worker_messages.insert(0, {"role": "system", "content": injected_block})

        worker = OllamaChatWorker(
            messages=worker_messages,
            tools=filtered_schemas,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=selected_model,
            web_search_grounded=web_search_grounded,
            enable_ask_user=not self._is_remote_mode(),
            parent=None,
        )
        self._register_worker(worker)
        self._current_chat_worker = worker
        worker.token_streamed.connect(self._on_llm_token_streamed)
        worker.thinking_extracted.connect(self._on_llm_thinking_extracted)
        worker.memory_injected.connect(self._on_llm_memory_injected)
        worker.token_usage_updated.connect(self._on_llm_token_usage_updated)
        worker.response_ready.connect(self._on_llm_response)
        worker.tool_call_requested.connect(self._on_tool_call_requested)
        worker.request_failed.connect(self._on_chat_failed)
        worker.start()

    def _collect_response_images(self, response_text: str) -> List[str]:
        # Merges tool-downloaded web images and any Markdown image links into Ethorax-relative attachment paths
        merged: List[str] = []
        seen: Set[str] = set()

        for rel_path in self._turn_collected_image_paths:
            clean_p: str = str(rel_path or "").strip()
            if clean_p and clean_p not in seen:
                seen.add(clean_p)
                merged.append(clean_p)

        for target in extract_markdown_image_urls(response_text):
            if len(merged) >= 6:
                break
            if target.lower().startswith(("http://", "https://")):
                downloaded_rel: Optional[str] = download_remote_image_to_attachments(target, timeout=10.0)
                if downloaded_rel and downloaded_rel not in seen:
                    seen.add(downloaded_rel)
                    merged.append(downloaded_rel)
            else:
                resolved_local: Path = resolve_ethorax_path(target)
                if resolved_local.is_file() and target not in seen:
                    seen.add(target)
                    merged.append(target)

        return merged

    def _clear_streaming_bubble(self) -> None:
        wrapper: Optional[QWidget] = self._streaming_wrapper
        self._streaming_bubble = None
        self._streaming_wrapper = None
        self._streaming_text_buffer = ""
        if wrapper is not None:
            try:
                wrapper.hide()
                wrapper.setParent(None)
                wrapper.deleteLater()
            except RuntimeError:
                pass

    def _on_llm_token_streamed(self, delta: str) -> None:
        if self._user_stop_requested or not delta:
            return
        self._streaming_text_buffer += str(delta)
        if not self._is_viewing_request_session():
            return
        # Avoid showing raw JSON tool call payloads mid-stream if the model emits JSON text tool calls
        stripped_buf: str = self._streaming_text_buffer.lstrip()
        if stripped_buf.startswith("{") or stripped_buf.startswith("["):
            return

        if self._streaming_bubble is None:
            settings: Dict[str, Any] = load_settings()
            main_model: str = self._active_request_model or get_configured_main_model(settings)
            tail_offset: int = 2 if self._inline_status_widget is not None else 1
            insert_idx: int = max(0, self.transcript_layout.count() - tail_offset)

            row_layout: QHBoxLayout = QHBoxLayout()
            msg_wrapper: QWidget = QWidget()
            msg_wrapper.setStyleSheet("background: transparent;")
            msg_vbox: QVBoxLayout = QVBoxLayout(msg_wrapper)
            msg_vbox.setContentsMargins(0, 0, 0, 0)
            msg_vbox.setSpacing(4)

            sender_lbl: QLabel = QLabel(main_model)
            sender_lbl.setObjectName("assistantSenderLabel")
            sender_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft)
            msg_vbox.addWidget(sender_lbl)

            md_bubble: MarkdownBubbleView = MarkdownBubbleView(
                self._streaming_text_buffer,
                max_width=self._compute_assistant_bubble_max_width(),
            )
            msg_vbox.addWidget(md_bubble)
            row_layout.addWidget(msg_wrapper)
            row_layout.addStretch()

            self.transcript_layout.insertLayout(insert_idx, row_layout)
            self._streaming_bubble = md_bubble
            self._streaming_wrapper = msg_wrapper
            self._assistant_bubbles.append(md_bubble)
        else:
            try:
                self._streaming_bubble.set_markdown(self._streaming_text_buffer)
            except RuntimeError:
                self._streaming_bubble = None
                self._streaming_wrapper = None
                return

        self._scroll_transcript_to_bottom(force=False)

    @staticmethod
    def _should_enforce_web_search_for_prompt(prompt_low: str) -> bool:
        # Skips forced web search for trivial greetings, short acknowledgements, or simple arithmetic
        cleaned: str = re.sub(r"[^a-z0-9\s+\-*/=()]", " ", str(prompt_low or "").lower()).strip()
        cleaned = re.sub(r"\s+", " ", cleaned)
        if len(cleaned) < 4:
            return False
        trivial_exact: Set[str] = {
            "hi",
            "hey",
            "hello",
            "yo",
            "sup",
            "thanks",
            "thank you",
            "thx",
            "ok",
            "okay",
            "cool",
            "nice",
            "great",
            "bye",
            "goodbye",
            "good morning",
            "good afternoon",
            "good evening",
            "good night",
            "test",
            "testing",
            "ping",
        }
        if cleaned in trivial_exact:
            return False
        if re.fullmatch(r"[0-9\s+\-*/().=]+", cleaned):
            return False
        return True

    def _maybe_continue_incomplete_react_turn(self, _draft_reply: str) -> bool:
        # Forces unfulfilled multi-step tool requirements (e.g. analyze_image -> web_search) using isolated tool schemas & user-turn nudge
        if self._react_nudge_count >= 1:
            return False

        settings: Dict[str, Any] = load_settings()
        max_react_steps: int = max(1, min(25, int(settings.get("react_max_steps", 6) or 6)))
        if self._tool_call_depth >= max_react_steps:
            return False

        active_session = self._load_target_session_without_switching_view(self._active_request_session_id)
        session_msgs: List[Dict[str, Any]] = list(active_session.get("messages", []) or [])
        has_any_image: bool = any(bool(m.get("image_paths")) for m in session_msgs)
        prompt_low: str = str(self._last_submitted_user_prompt or "").strip().lower()
        if not prompt_low:
            return False

        available_schemas: List[Dict[str, Any]] = tool_extractor.filter_schemas_by_names(
            list(self._turn_tool_names)
        )
        available_names: Set[str] = {
            str(s.get("function", {}).get("name", "")).strip()
            for s in available_schemas
            if isinstance(s, dict)
        }

        missing_tool: str = ""
        nudge_user_msg: str = ""
        step_detail: str = ""

        # Case 1: Image is attached in session, but model tried to answer without calling analyze_image
        if (
            has_any_image
            and "analyze_image" in available_names
            and "analyze_image" not in self._executed_tools_in_turn
        ):
            missing_tool = "analyze_image"
            step_detail = "Attached image was not inspected yet; forcing 'analyze_image' first."
            nudge_user_msg = (
                "You have not inspected the attached image yet. Call the 'analyze_image' tool right now on the "
                "attached image path and ask for ALL visible text, account usernames/handles, names, and visual details."
            )
        # Case 2: Model ran analyze_image (or another step) and stopped without running requested web_search
        elif (
            "web_search" in available_names
            and "web_search" not in self._executed_tools_in_turn
            and (
                bool(
                    re.search(
                        r"\b(?:online\s+search|web\s+search|search\s+online|look\s+up|google|find\s+online|check\s+online|search\s+for|search\s+about|based\s+on\s+the\s+account)\b",
                        prompt_low,
                    )
                )
                or ("analyze_image" in self._executed_tools_in_turn and bool(re.search(r"\bsearch\b", prompt_low)))
            )
        ):
            missing_tool = "web_search"
            step_detail = "User prompt requested an online search ('web_search'); forcing 'web_search' on the discovered account/subject."
            nudge_user_msg = (
                "Do not answer yet — you still need to perform the online search requested in the prompt. "
                "Call the 'web_search' tool now using the account name, handle, or subject identified in the image "
                "(for example, searching the handle/username and keywords from the user's question)."
            )
        # Case 3: User explicitly asked to create a task, but model answered without calling a task creation tool
        elif (
            bool(available_names & {"create_folder_watch_task", "create_task"})
            and not (self._executed_tools_in_turn & {"create_folder_watch_task", "create_task"})
            and not self._executed_tools_in_turn
            and bool(re.search(r"\b(?:create|add|make|set\s+up|schedule)\s+(?:a\s+|an\s+|new\s+)?task\b", prompt_low))
        ):
            is_folder_watch_req: bool = bool(
                re.search(r"\b(?:new\s+file|watch|folder|directory|extension|\.[a-z0-9]{1,8})\b|[a-z]:[/\\]", prompt_low)
            )
            if is_folder_watch_req and "create_folder_watch_task" in available_names:
                missing_tool = "create_folder_watch_task"
                step_detail = "User requested a folder-watch task; enforcing flat 'create_folder_watch_task' tool call."
                nudge_user_msg = (
                    "Execute the request now by calling 'create_folder_watch_task' with flat parameters "
                    "(use forward slashes '/' in watch_path, set extensions, notify_message, prompt_question, launch_app/launch_args or move_to)."
                )
            else:
                missing_tool = "create_task"
                step_detail = "User explicitly requested creating a task; enforcing 'create_task' tool execution."
                nudge_user_msg = (
                    "Execute the request now by calling 'create_task' with valid JSON arguments "
                    "(use forward slashes '/' for Windows paths)."
                )
        # Case 4: AI Web Search Grounding mode is ON, but model answered from memory without calling web_search
        elif (
            self._web_search_mode
            and searxng_manager.is_available()
            and not self._is_remote_mode()
            and "web_search" in available_names
            and "web_search" not in self._executed_tools_in_turn
            and not self._executed_tools_in_turn
            and self._should_enforce_web_search_for_prompt(prompt_low)
        ):
            missing_tool = "web_search"
            step_detail = "AI Web Search mode is active; enforcing SearXNG 'web_search' lookup before answering."
            nudge_user_msg = (
                "AI Web Search mode is enabled. Do not answer from memory alone — call the 'web_search' tool right now "
                "using concise, high-signal search keywords distilled from the user's prompt so you can give an accurate, "
                "source-grounded answer."
            )

        if not missing_tool:
            return False

        focused_schemas: List[Dict[str, Any]] = tool_extractor.filter_schemas_by_names([missing_tool])
        if not focused_schemas:
            return False

        self._react_nudge_count += 1
        self._set_inline_processing_status(
            f"ReAct Completeness Check: Running required '{missing_tool}' step..."
        )
        self._ensure_active_ai_steps_card(
            f"🔎 ReAct Completeness Check ({missing_tool})",
            step_detail,
        )

        # Do NOT append the premature draft answer, and preserve strict role alternation (no user->user)
        next_messages: List[Dict[str, Any]] = [
            dict(m)
            for m in session_msgs
            if str(m.get("role", "")) not in ("memory_injection", "memory_saved", "clarification_form")
        ]
        if next_messages and str(next_messages[-1].get("role", "")).strip().lower() == "user":
            next_messages[-1]["content"] = (
                f"{str(next_messages[-1].get('content', '')).rstrip()}\n\n[Execution Directive: {nudge_user_msg}]"
            )
        else:
            next_messages.append({"role": "user", "content": nudge_user_msg})

        selected_model: str = self._active_request_model or get_configured_main_model(settings)
        self._active_request_model = selected_model
        worker = OllamaChatWorker(
            messages=next_messages,
            tools=focused_schemas,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=selected_model,
            strict_tools_only=True,
            parent=None,
        )
        self._register_worker(worker)
        self._current_chat_worker = worker
        worker.token_streamed.connect(self._on_llm_token_streamed)
        worker.thinking_extracted.connect(self._on_llm_thinking_extracted)
        worker.memory_injected.connect(self._on_llm_memory_injected)
        worker.token_usage_updated.connect(self._on_llm_token_usage_updated)
        worker.response_ready.connect(self._on_llm_response)
        worker.tool_call_requested.connect(self._on_tool_call_requested)
        worker.request_failed.connect(self._on_chat_failed)
        worker.start()
        return True

    def _on_llm_response(self, text: str) -> None:
        # Receives conversational reply, attaches web images, collapses AI Steps, and triggers SLM auto-rename
        if self._user_stop_requested:
            return
        self._clear_streaming_bubble()
        if self._maybe_continue_incomplete_react_turn(text):
            return

        self._is_processing = False
        self._set_send_button_running(False)
        self._set_inline_processing_status("")

        elapsed_sec: Optional[float] = None
        if self._turn_start_ts > 0.0:
            elapsed_sec = round(max(0.0, time.perf_counter() - self._turn_start_ts), 2)
            self._turn_start_ts = 0.0

        steps_snapshot: List[Dict[str, str]] = self._finalize_active_ai_steps(auto_collapse=True)
        assistant_image_paths: List[str] = self._collect_response_images(text)
        self._turn_collected_image_paths = []
        had_stream_bubble: bool = self._streaming_bubble is not None
        self._clear_streaming_bubble()
        req_sid: str = self._active_request_session_id
        viewing_same: bool = self._is_viewing_request_session()
        if not str(text or "").strip():
            self._active_request_session_id = ""
            if viewing_same:
                used_m_low: str = str(self._active_request_model or "").lower()
                hint_suffix: str = (
                    " (Tip: for qwen3 in Ollama, set OLLAMA_GO_TEMPLATE=false and restart Ollama.)"
                    if "qwen3" in used_m_low
                    else ""
                )
                self._set_inline_processing_status(
                    f"Model returned an empty response; try again or rephrase.{hint_suffix}"
                )
            return

        settings: Dict[str, Any] = load_settings()
        used_model: str = self._active_request_model or get_configured_main_model(settings)

        target_session = self._load_target_session_without_switching_view(req_sid)
        target_session["model"] = used_model
        assistant_record: Dict[str, Any] = {
            "role": "assistant",
            "model": used_model,
            "content": text,
        }
        if elapsed_sec is not None:
            assistant_record["duration_sec"] = elapsed_sec
        if assistant_image_paths:
            assistant_record["image_paths"] = assistant_image_paths
        if steps_snapshot:
            assistant_record["ai_steps"] = steps_snapshot
        target_session["messages"].append(assistant_record)
        saved_idx: int = len(target_session["messages"]) - 1
        chat_session_manager.save_session(target_session)
        self._active_request_session_id = ""

        if viewing_same:
            self._add_message_bubble(
                "assistant",
                text,
                model_name=used_model,
                image_paths=assistant_image_paths,
                msg_index=saved_idx,
                duration_sec=elapsed_sec,
            )
        self._maybe_auto_rename_session_after_first_reply(target_session)
        self._maybe_schedule_tool_pruning(target_session)

        queued_memories: List[Dict[str, Any]] = list(self._pending_turn_saved_memories)
        self._pending_turn_saved_memories.clear()
        for saved_mem_item in queued_memories:
            self._on_auto_memory_saved(req_sid, saved_mem_item)

        if not self.isVisible() or not self.isActiveWindow():
            preview: str = text.strip()
            if len(preview) > 120:
                preview = preview[:117] + "..."
            notification_manager.notify(
                title=f"{used_model} finished generating",
                message=preview,
                level="notify",
                callback=self.bring_to_front,
            )

    def _on_tool_call_requested(self, tool_name: str, arguments: Dict[str, Any]) -> None:
        if self._user_stop_requested:
            return
        self._clear_streaming_bubble()
        # Handles single or chained multi-step tool calls emitted by main LLM
        logger.info(f"LLM tool call requested: {tool_name} with arguments {arguments}")

        extra_calls: List[Dict[str, Any]] = []
        if self._current_chat_worker is not None and getattr(self._current_chat_worker, "extra_tool_calls", None):
            extra_calls = list(self._current_chat_worker.extra_tool_calls)
            self._current_chat_worker.extra_tool_calls = []

        calls_to_run: List[Tuple[str, Dict[str, Any]]] = [(tool_name, arguments)]
        for extra in extra_calls:
            fn_obj: Dict[str, Any] = extra.get("function", {})
            e_name: str = str(fn_obj.get("name", ""))
            e_args: Dict[str, Any] = _normalize_tool_arguments(
                fn_obj.get("arguments", fn_obj.get("parameters", {}))
            )
            if e_name:
                calls_to_run.append((e_name, e_args))

        settings: Dict[str, Any] = load_settings()
        max_react_steps: int = max(1, min(25, int(settings.get("react_max_steps", 6) or 6)))
        selected_model: str = self._active_request_model or get_configured_main_model(settings)
        active_session = self._load_target_session_without_switching_view(self._active_request_session_id)
        should_keep_overlay: bool = True
        any_tool_error: bool = False
        last_error_msg: str = ""

        for current_tool_name, current_args in calls_to_run:
            if self._tool_call_depth >= max_react_steps:
                logger.info(f"[ReAct Loop] Reached configured react_max_steps={max_react_steps}; stopping further tool calls.")
                break

            call_sig: str = f"{current_tool_name}:{json.dumps(current_args, sort_keys=True, ensure_ascii=False)}"
            if call_sig in self._executed_call_signatures:
                logger.info(f"[ReAct Loop] Skipping identical duplicate tool call: {call_sig}")
                any_tool_error = True
                last_error_msg = f"Duplicate call to '{current_tool_name}' with identical arguments skipped; choose a different tool or query."
                continue

            if current_tool_name == "ask_user_clarification":
                self._ensure_active_ai_steps_card(
                    "❓ Clarification Requested",
                    str(current_args.get("title") or "Waiting for user form input..."),
                )
                active_session["messages"].append({
                    "role": "assistant",
                    "model": selected_model,
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": current_tool_name,
                                "arguments": current_args,
                            }
                        }
                    ],
                })
                chat_session_manager.save_session(active_session)
                self._pending_clarification_ctx = {
                    "session_id": self._active_request_session_id,
                    "tool_name": current_tool_name,
                    "arguments": dict(current_args),
                    "selected_model": selected_model,
                }
                if self._is_viewing_request_session():
                    self._mount_clarification_card(current_args)
                    self._set_inline_processing_status("Waiting for your clarification...")
                if not self.isVisible() or not self.isActiveWindow():
                    notification_manager.notify(
                        title=str(current_args.get("title") or "Clarification Needed"),
                        message=str(current_args.get("message") or "Ethorax needs a quick clarification to continue."),
                        level="notify",
                        callback=self.bring_to_front,
                    )
                return

            step_num: int = self._tool_call_depth + 1
            is_hidden_mem_tool: bool = current_tool_name == "save_memory"
            if is_hidden_mem_tool:
                self._set_inline_processing_status("Saving memory...")
            else:
                self._set_inline_processing_status(
                    f"ReAct Step {step_num}/{max_react_steps}: Executing '{current_tool_name}'..."
                )
                args_preview: str = json.dumps(current_args, ensure_ascii=False)
                self._ensure_active_ai_steps_card(
                    f"⚙ Tool Call: {current_tool_name}",
                    f"Arguments: {args_preview}",
                )

            result_data, persist_chat = tool_extractor.execute_tool(current_tool_name, current_args)
            self._executed_tools_in_turn.add(current_tool_name)
            self._executed_call_signatures.add(call_sig)
            self._tool_call_depth += 1

            if is_hidden_mem_tool and isinstance(result_data, dict) and result_data.get("status") == "success":
                mem_obj = dict(result_data.get("memory") or {})
                act_str = str(result_data.get("action", "created")).strip().lower()
                tags_joined = ", ".join(mem_obj.get("tags", [])) or "general"
                formatted_block = (
                    "<saved_memory>\n"
                    f"- Action: {act_str}\n"
                    f"- Summary: {mem_obj.get('summary', '')}\n"
                    f"- Details: {mem_obj.get('content', '')}\n"
                    f"- Tags: {tags_joined}\n"
                    "</saved_memory>"
                )
                self._pending_turn_saved_memories.append(
                    {
                        "action": act_str,
                        "memory": mem_obj,
                        "formatted_block": formatted_block,
                    }
                )

            if isinstance(result_data, dict) and str(result_data.get("status", "")).lower() == "error":
                any_tool_error = True
                last_error_msg = str(result_data.get("message", "Tool execution failed.")).strip()

            # Capture any downloaded web image paths returned by search_web_images or extension tools
            if isinstance(result_data, dict):
                tool_imgs = result_data.get("image_paths", [])
                if isinstance(tool_imgs, list):
                    for img_rel in tool_imgs:
                        clean_rel: str = str(img_rel or "").strip()
                        if clean_rel and clean_rel not in self._turn_collected_image_paths:
                            self._turn_collected_image_paths.append(clean_rel)

            if current_tool_name == "exit_app" or result_data.get("action") == "exit_app":
                self._is_processing = False
                self._set_send_button_running(False)
                self._set_inline_processing_status("")
                self._finalize_active_ai_steps(auto_collapse=True)
                self.app_exit_requested.emit()
                return

            if current_tool_name == "restart_app" or result_data.get("action") == "restart_app":
                self._is_processing = False
                self._set_send_button_running(False)
                self._set_inline_processing_status("")
                self._finalize_active_ai_steps(auto_collapse=True)
                self.app_restart_requested.emit()
                return

            action: str = str(result_data.get("action", ""))
            if action == "open_settings":
                focus_tab: str = str(result_data.get("focus_tab", "general"))
                QTimer.singleShot(100, lambda tab=focus_tab: self._open_settings_dialog(tab))
            elif action == "open_create_extension_wizard":
                QTimer.singleShot(100, self._open_create_extension_wizard)
            elif action == "reload_extensions":
                self.reload_extensions_requested.emit()
            elif action == "clear_chat_history":
                self._create_new_session()
                active_session = chat_session_manager.get_or_create_active_session()
                self._active_request_session_id = str(active_session.get("id", "")).strip()

            formatted_result: str = json.dumps(result_data, indent=4, ensure_ascii=False)
            if current_tool_name != "save_memory":
                self._ensure_active_ai_steps_card(
                    f"✓ Tool Output: {current_tool_name}",
                    formatted_result,
                )

            active_session["messages"].append({
                "role": "assistant",
                "model": selected_model,
                "content": "",
                "tool_calls": [
                    {
                        "function": {
                            "name": current_tool_name,
                            "arguments": current_args,
                        }
                    }
                ],
            })
            active_session["messages"].append({
                "role": "tool",
                "name": current_tool_name,
                "content": formatted_result,
            })

            if not persist_chat:
                should_keep_overlay = False

        chat_session_manager.save_session(active_session)
        if self._is_viewing_request_session():
            self._update_tool_pills(self._candidate_tool_names)

        if not should_keep_overlay:
            logger.info(f"Tool '{tool_name}' has persist_chat=False. Hiding chat window.")
            self._is_processing = False
            self._set_send_button_running(False)
            self._set_inline_processing_status("")
            self._finalize_active_ai_steps(auto_collapse=True)
            self.hide()
            return

        remaining_tool_names: List[str] = []
        if self._tool_call_depth < max_react_steps:
            remaining_tool_names = list(self._turn_tool_names)
        remaining_schemas: List[Dict[str, Any]] = tool_extractor.filter_schemas_by_names(remaining_tool_names)

        selected_model = get_configured_main_model(settings)
        self._active_request_model = selected_model
        if remaining_schemas:
            self._set_inline_processing_status(
                f"ReAct Step {self._tool_call_depth}/{max_react_steps}: Evaluating '{tool_name}' output..."
            )
        else:
            self._set_inline_processing_status(
                f"Reached ReAct step limit ({max_react_steps}); synthesizing final response..."
            )

        next_messages: List[Dict[str, Any]] = [
            m for m in active_session["messages"] if str(m.get("role", "")) not in ("memory_injection", "memory_saved", "clarification_form")
        ]
        if any_tool_error and remaining_schemas:
            recovery_hint: str = (
                f"[ReAct Observation Notice] The previous tool call returned an error ({last_error_msg}). "
                "Do NOT give up or ask the user to search manually. Reason about why it failed and immediately invoke "
                "'web_search' (with a clean search query) or another appropriate tool to fulfill the user's request."
            )
            next_messages.append({"role": "system", "content": recovery_hint})

        web_search_grounded: bool = bool(
            self._web_search_mode
            and searxng_manager.is_available()
            and not self._is_remote_mode()
        )
        worker = OllamaChatWorker(
            messages=next_messages,
            tools=remaining_schemas,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=selected_model,
            web_search_grounded=web_search_grounded,
            enable_ask_user=bool(self._tool_call_depth < max_react_steps and not self._is_remote_mode()),
            parent=None,
        )
        self._register_worker(worker)
        self._current_chat_worker = worker
        worker.token_streamed.connect(self._on_llm_token_streamed)
        worker.thinking_extracted.connect(self._on_llm_thinking_extracted)
        worker.memory_injected.connect(self._on_llm_memory_injected)
        worker.token_usage_updated.connect(self._on_llm_token_usage_updated)
        worker.response_ready.connect(self._on_llm_response)
        worker.tool_call_requested.connect(self._on_tool_call_requested)
        worker.request_failed.connect(self._on_chat_failed)
        worker.start()

    def _mount_clarification_card(self, form_args: Dict[str, Any]) -> None:
        if self._active_clarification_card is not None:
            try:
                self._active_clarification_card.setParent(None)
                self._active_clarification_card.deleteLater()
            except RuntimeError:
                pass
            self._active_clarification_card = None

        tail_offset: int = 2 if self._inline_status_widget is not None else 1
        insert_idx: int = max(0, self.transcript_layout.count() - tail_offset)
        card: ClarificationFormCard = ClarificationFormCard(form_spec=form_args, initial_state="active")
        card.submitted.connect(self._on_clarification_submitted)
        card.cancelled.connect(self._on_clarification_cancelled)
        self.transcript_layout.insertWidget(insert_idx, card)
        self._active_clarification_card = card
        self._scroll_transcript_to_bottom(force=True)

    def _cancel_pending_clarification_for_stop(self) -> None:
        ctx: Optional[Dict[str, Any]] = self._pending_clarification_ctx
        self._pending_clarification_ctx = None
        card: Optional[ClarificationFormCard] = self._active_clarification_card
        self._active_clarification_card = None
        if card is not None:
            try:
                card.mark_cancelled()
            except RuntimeError:
                pass
        if ctx is None:
            return
        req_sid: str = str(ctx.get("session_id", "")).strip()
        target_session = self._load_target_session_without_switching_view(req_sid)
        cancel_payload: str = json.dumps({"status": "cancelled", "message": "User stopped generation."}, indent=4)
        target_session["messages"].append({
            "role": "tool",
            "name": "ask_user_clarification",
            "content": cancel_payload,
        })
        target_session["messages"].append({
            "role": "clarification_form",
            "state": "cancelled",
            "spec": dict(ctx.get("arguments") or {}),
            "answers": {},
            "content": cancel_payload,
        })
        chat_session_manager.save_session(target_session)

    def _on_clarification_submitted(self, answers: Dict[str, Any]) -> None:
        ctx: Optional[Dict[str, Any]] = self._pending_clarification_ctx
        if ctx is None or self._user_stop_requested:
            return
        self._pending_clarification_ctx = None
        self._active_clarification_card = None

        req_sid: str = str(ctx.get("session_id", "")).strip()
        target_session = self._load_target_session_without_switching_view(req_sid)
        result_data: Dict[str, Any] = {"status": "submitted", "answers": dict(answers or {})}
        formatted_result: str = json.dumps(result_data, indent=4, ensure_ascii=False)

        self._executed_tools_in_turn.add("ask_user_clarification")
        self._tool_call_depth += 1
        self._ensure_active_ai_steps_card("✓ Clarification Submitted", formatted_result)

        target_session["messages"].append({
            "role": "tool",
            "name": "ask_user_clarification",
            "content": formatted_result,
        })
        target_session["messages"].append({
            "role": "clarification_form",
            "state": "submitted",
            "spec": dict(ctx.get("arguments") or {}),
            "answers": dict(answers or {}),
            "content": formatted_result,
        })
        chat_session_manager.save_session(target_session)

        settings: Dict[str, Any] = load_settings()
        max_react_steps: int = max(1, min(25, int(settings.get("react_max_steps", 6) or 6)))
        remaining_tool_names: List[str] = (
            list(self._turn_tool_names) if self._tool_call_depth < max_react_steps else []
        )
        remaining_schemas: List[Dict[str, Any]] = tool_extractor.filter_schemas_by_names(remaining_tool_names)
        selected_model: str = get_configured_main_model(settings)
        self._active_request_model = selected_model
        self._set_inline_processing_status("Continuing with your clarification...")

        next_messages: List[Dict[str, Any]] = [
            m for m in target_session["messages"] if str(m.get("role", "")) not in ("memory_injection", "memory_saved", "clarification_form")
        ]
        web_search_grounded: bool = bool(
            self._web_search_mode
            and searxng_manager.is_available()
            and not self._is_remote_mode()
        )
        worker = OllamaChatWorker(
            messages=next_messages,
            tools=remaining_schemas,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=selected_model,
            web_search_grounded=web_search_grounded,
            enable_ask_user=bool(self._tool_call_depth < max_react_steps and not self._is_remote_mode()),
            parent=None,
        )
        self._register_worker(worker)
        self._current_chat_worker = worker
        worker.token_streamed.connect(self._on_llm_token_streamed)
        worker.thinking_extracted.connect(self._on_llm_thinking_extracted)
        worker.memory_injected.connect(self._on_llm_memory_injected)
        worker.token_usage_updated.connect(self._on_llm_token_usage_updated)
        worker.response_ready.connect(self._on_llm_response)
        worker.tool_call_requested.connect(self._on_tool_call_requested)
        worker.request_failed.connect(self._on_chat_failed)
        worker.start()

    def _on_clarification_cancelled(self) -> None:
        ctx: Optional[Dict[str, Any]] = self._pending_clarification_ctx
        self._pending_clarification_ctx = None
        self._active_clarification_card = None
        if ctx is not None:
            req_sid: str = str(ctx.get("session_id", "")).strip()
            target_session = self._load_target_session_without_switching_view(req_sid)
            cancel_payload: str = json.dumps({"status": "cancelled", "message": "User cancelled the clarification form."}, indent=4)
            target_session["messages"].append({
                "role": "tool",
                "name": "ask_user_clarification",
                "content": cancel_payload,
            })
            target_session["messages"].append({
                "role": "clarification_form",
                "state": "cancelled",
                "spec": dict(ctx.get("arguments") or {}),
                "answers": {},
                "content": cancel_payload,
            })
            chat_session_manager.save_session(target_session)
        self._is_processing = False
        self._set_send_button_running(False)
        self._set_inline_processing_status("")
        self._finalize_active_ai_steps(auto_collapse=True)
        self._active_request_session_id = ""

    def _on_remote_chat_completed(self, ok: bool, resp: Dict[str, Any], error: str) -> None:
        if self._user_stop_requested:
            return
        self._is_processing = False
        self._set_send_button_running(False)
        self._set_inline_processing_status("")

        if not ok or resp.get("status") != "success":
            err_msg: str = error or str(resp.get("message", "Remote chat execution failed."))
            self._add_message_bubble(
                "assistant",
                f"Remote Error ({self._target_machine_name}): {err_msg}",
                model_name=self._target_machine_name,
            )
            notification_manager.notify(
                title=f"Remote Command Failed ({self._target_machine_name})",
                message=err_msg,
                level="error",
                callback=self.bring_to_front,
            )
            return

        if self._remote_state is None:
            self._remote_state = {}
        if resp.get("session"):
            self._remote_state["active_session"] = resp["session"]
        if resp.get("sessions"):
            self._remote_state["sessions"] = resp["sessions"]

        self._candidate_tool_names = []
        self._update_tool_pills([])
        if resp.get("memories") is not None:
            self._remote_state["memories"] = list(resp.get("memories") or [])
        if self._remote_state.get("active_session"):
            self._session_injected_memories = dict(self._remote_state["active_session"].get("injected_memories") or {})
            self._render_transcript(self._remote_state["active_session"])
        self._refresh_memory_candidates_ui()
        self._refresh_session_list()

        if not self.isVisible() or not self.isActiveWindow():
            reply_preview: str = str(resp.get("reply", "")).strip()[:120]
            notification_manager.notify(
                title=f"{self._target_machine_name} finished",
                message=reply_preview or "Remote command completed.",
                level="notify",
                callback=self.bring_to_front,
            )

    def _maybe_schedule_tool_pruning(self, active_session: Dict[str, Any]) -> None:
        # Every N user messages (2N user+assistant messages), dispatches background SLM pruning of unreasonable tool groups
        if self._is_remote_mode():
            return
        session_id: str = str(active_session.get("id", "")).strip()
        if not session_id:
            return

        current_active: List[str] = tool_extractor.expand_tool_groups(
            list(active_session.get("active_tools", self._session_active_tools) or [])
        )
        if not current_active:
            return

        settings: Dict[str, Any] = load_settings()
        prune_interval: int = max(1, int(settings.get("tool_prune_interval", 3) or 3))
        messages: List[Dict[str, Any]] = list(active_session.get("messages", []) or [])
        user_msg_count: int = sum(
            1 for m in messages if str(m.get("role", "")).strip().lower() == "user"
        )
        last_pruned_count: int = int(active_session.get("last_pruned_user_count", 0) or 0)

        if (user_msg_count - last_pruned_count) < prune_interval:
            return

        # 1070 Ti VRAM Swap Guard: if <= 1 tool group is active, skip SLM swap and advance checkpoint
        tool_to_group, _ = tool_extractor.get_tool_group_mappings()
        active_groups: Set[str] = {
            tool_to_group.get(t, f"core:{t}") for t in current_active
        }
        if len(active_groups) <= 1:
            logger.debug(
                f"[Tier-2 SLM Pruner] Skipping VRAM model swap for session '{session_id}' at "
                f"user_turn={user_msg_count}: only {len(active_groups)} active group ({sorted(active_groups)})."
            )
            chat_session_manager.update_session_active_tools(
                session_id=session_id,
                active_tools=current_active,
                last_pruned_user_count=user_msg_count,
            )
            active_session["last_pruned_user_count"] = user_msg_count
            return

        # Collect the last N user messages and N assistant responses (up to 2N conversational messages)
        convo_messages: List[Dict[str, Any]] = [
            m
            for m in messages
            if str(m.get("role", "")).strip().lower() in ("user", "assistant")
            and str(m.get("content", "")).strip()
        ]
        chunk_size: int = prune_interval * 2
        message_chunk: List[Dict[str, Any]] = convo_messages[-chunk_size:]
        if not message_chunk:
            return

        slm_model: str = get_configured_slm_model(settings) or get_configured_main_model(settings)
        if not slm_model:
            return

        logger.debug(
            f"Scheduling background SLM tool pruning for session '{session_id}' at user_msg_count={user_msg_count} "
            f"(interval={prune_interval}, chunk_messages={len(message_chunk)}, active_tools={current_active})"
        )
        p_worker: ToolPruneWorker = ToolPruneWorker(
            session_id=session_id,
            message_chunk=message_chunk,
            active_tools=current_active,
            processed_user_count=user_msg_count,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=slm_model,
            parent=None,
        )
        self._register_worker(p_worker)
        self._current_prune_worker = p_worker
        p_worker.prune_completed.connect(self._on_tool_prune_completed)
        p_worker.start()

    def _on_tool_prune_completed(
        self,
        session_id: str,
        remaining_tools: List[str],
        dropped_tools: List[str],
        processed_user_count: int,
    ) -> None:
        # Persists pruned active_tools to disk and refreshes Right Pane pills if still on that session
        preserved_raw: List[str] = list(remaining_tools or [])
        keep_web_mode: bool = (
            not self._is_remote_mode()
            and chat_session_manager.active_session_id == session_id
            and self._web_search_mode
        )
        if not keep_web_mode and not self._is_remote_mode():
            disk_sess: Optional[Dict[str, Any]] = self._load_target_session_without_switching_view(session_id)
            keep_web_mode = bool(disk_sess and disk_sess.get("web_search_mode", False))
        if keep_web_mode and searxng_manager.is_available():
            for ws_tool in ("web_search", "fetch_webpage"):
                if ws_tool not in preserved_raw:
                    preserved_raw.append(ws_tool)
        clean_remaining: List[str] = tool_extractor.expand_tool_groups(preserved_raw)
        chat_session_manager.update_session_active_tools(
            session_id=session_id,
            active_tools=clean_remaining,
            last_pruned_user_count=processed_user_count,
        )
        if not self._is_remote_mode() and chat_session_manager.active_session_id == session_id:
            self._session_active_tools = list(clean_remaining)
            self._update_tool_pills(self._candidate_tool_names)
            if dropped_tools:
                logger.info(
                    f"Session '{session_id}' pruned unreasonable tools: {dropped_tools} -> active: {clean_remaining}"
                )

    def _on_chat_failed(self, error_msg: str) -> None:
        if self._user_stop_requested:
            return
        self._clear_streaming_bubble()
        self._is_processing = False
        self._set_send_button_running(False)
        self._set_inline_processing_status("")
        self._finalize_active_ai_steps(auto_collapse=True)
        self._turn_collected_image_paths = []

        viewing_same: bool = self._is_viewing_request_session()
        self._active_request_session_id = ""
        used_model: str = self._active_request_model or get_configured_main_model()
        if viewing_same:
            self._add_message_bubble("assistant", f"Error: {error_msg}", model_name=used_model)
        notification_manager.notify(
            title="LLM Request Failed",
            message=error_msg,
            level="error",
            callback=self.bring_to_front,
        )

    def _open_settings_dialog(self, focus_tab: str = "general") -> None:
        # Opens modal SettingsDialog; live sync runs once via settings_notifier.all_settings_reloaded
        dlg: SettingsDialog = SettingsDialog(self, initial_tab=focus_tab)
        dlg.exec()

    def _open_create_extension_wizard(self) -> None:
        dlg: CreateExtensionDialog = CreateExtensionDialog(self)
        dlg.extension_created.connect(lambda _: self._update_tool_pills(self._candidate_tool_names))
        dlg.exec()

    def _on_settings_saved(self) -> None:
        tool_registry.invalidate_metadata_cache()
        settings: Dict[str, Any] = load_settings()
        if not self._is_remote_mode():
            self._sync_main_model_combo(get_configured_main_model(settings))
            self.lbl_slm_model_info.setText(f"Tool Filter: {get_configured_tool_filter_model(settings)}")
            self.lbl_slm_keepalive.setText(self._format_routing_status_summary(settings))
        self._apply_theme_styles()
        self.on_searxng_status_changed(searxng_manager.is_available(), searxng_manager.get_active_url())
        self._refresh_machine_dropdown()
        if self.isVisible():
            self._refresh_pending_attachments_bar()

    def _matches_configured_shortcut(self, event: QKeyEvent, shortcut_text: str) -> bool:
        clean_sc: str = str(shortcut_text or "").strip()
        if not clean_sc:
            return False
        target_seq: QKeySequence = QKeySequence(clean_sc)
        if target_seq.isEmpty():
            return False

        key_val: int = int(event.key())
        if key_val == int(Qt.Key.Key_Backtab):
            key_val = int(Qt.Key.Key_Tab)

        mods = event.modifiers() & (
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.ShiftModifier
            | Qt.KeyboardModifier.AltModifier
            | Qt.KeyboardModifier.MetaModifier
        )
        try:
            event_seq: QKeySequence = QKeySequence(int(mods.value) | key_val)
        except Exception:
            event_seq = QKeySequence(int(mods) | key_val)
        return event_seq.matches(target_seq) == QKeySequence.SequenceMatch.ExactMatch

    def _cycle_session(self, direction: int) -> None:
        if self._is_processing:
            return
        if self._is_remote_mode() and self._remote_state is not None:
            sessions: List[Dict[str, Any]] = list(self._remote_state.get("sessions", []))
            active_id: str = str(self._remote_state.get("active_session", {}).get("id", ""))
        else:
            sessions = chat_session_manager.list_sessions()
            active_id = str(chat_session_manager.active_session_id or "")

        if len(sessions) <= 1:
            return

        session_ids: List[str] = [str(s.get("id", "")) for s in sessions if s.get("id")]
        if not session_ids:
            return

        try:
            cur_idx: int = session_ids.index(active_id)
        except ValueError:
            cur_idx = 0

        next_idx: int = (cur_idx + direction) % len(session_ids)
        target_id: str = session_ids[next_idx]
        if target_id != active_id:
            logger.debug(f"Shortcut cycling session ({direction:+d}): '{active_id}' -> '{target_id}'")
            self._switch_session(target_id)

    def _handle_configurable_shortcuts(self, event: QKeyEvent) -> bool:
        settings: Dict[str, Any] = load_settings()
        sc_new: str = str(settings.get("shortcut_new_session", "Ctrl+N")).strip() or "Ctrl+N"
        sc_next: str = str(settings.get("shortcut_next_session", "Ctrl+Tab")).strip() or "Ctrl+Tab"
        sc_prev: str = str(settings.get("shortcut_prev_session", "Ctrl+Shift+Tab")).strip() or "Ctrl+Shift+Tab"

        if self._matches_configured_shortcut(event, sc_prev):
            self._cycle_session(-1)
            event.accept()
            return True
        if self._matches_configured_shortcut(event, sc_next):
            self._cycle_session(1)
            event.accept()
            return True
        if self._matches_configured_shortcut(event, sc_new):
            if not self._is_processing:
                self._create_new_session()
            event.accept()
            return True
        return False

    def _hide_overlay_on_escape(self) -> None:
        # Hides the Chat UI on Escape unless a temporary popup widget is currently active
        if QApplication.activePopupWidget() is not None:
            return
        if self.isVisible():
            self._persist_window_geometry()
            self.hide()
            self.overlay_closed.emit()

    def eventFilter(self, watched: Any, event: Any) -> bool:
        if (
            event is not None
            and event.type() == QEvent.Type.Resize
            and hasattr(self, "transcript_scroll")
            and watched is self.transcript_scroll.viewport()
        ):
            self._reflow_transcript_bubbles()
        if event is not None and event.type() == QEvent.Type.KeyPress:
            if isinstance(event, QKeyEvent):
                if event.key() == Qt.Key.Key_Escape:
                    self._hide_overlay_on_escape()
                    event.accept()
                    return True
                if self._handle_configurable_shortcuts(event):
                    return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._handle_configurable_shortcuts(event):
            return
        if event.key() == Qt.Key.Key_Escape:
            self._hide_overlay_on_escape()
            event.accept()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        super().mousePressEvent(event)

    def moveEvent(self, event: QMoveEvent) -> None:
        super().moveEvent(event)
        if not self._is_restoring_geometry and self.isVisible():
            self._geom_save_timer.start()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if not self._is_restoring_geometry and self.isVisible():
            self._geom_save_timer.start()

    def hideEvent(self, event: Any) -> None:
        self._persist_window_geometry()
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        # Clicking the OS titlebar close button hides Ethorax to tray and remembers window geometry
        self._persist_window_geometry()
        event.ignore()
        self.hide()
        self.overlay_closed.emit()

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self._reflow_transcript_bubbles)
        self.input_field.setFocus()
        warm_up_both_models("10m")
