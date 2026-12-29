from __future__ import annotations
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import QEvent, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QMoveEvent,
    QResizeEvent,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from core.chat import (
    OllamaChatWorker,
    ThinkingEffortWorker,
    chat_session_manager,
)
from core.create_extension import CreateExtensionDialog
from core.deep_research import DeepResearchWorker
from core.logger import logger
from core.memory import MemoryExtractWorker
from core.mesh.workers import MeshRpcWorker
from core.mesh.manager import mesh_manager
from core.notification import (
    get_cursor_screen,
    load_ethorax_icon,
    theme_manager,
)
from core.searxng import searxng_manager
from core.settings import (
    SettingsDialog,
    get_configured_main_model,
    get_configured_tool_filter_model,
    load_settings,
    save_settings,
    settings_notifier,
)
from core.theme import build_scrollbar_qss, color_with_alpha, get_colors
from core.tool_registry import tool_registry
from core.toolextractor import SLMFilterWorker, ToolPruneWorker, tool_extractor
from core.ui.chat.center_pane.header import CenterPaneHeaderMixin
from core.ui.chat.center_pane.transcript import CenterPaneTranscriptMixin
from core.ui.chat.center_pane.turn_controller.composition import CenterPaneTurnControllerMixin
from core.ui.chat.clarification_form import ClarificationFormCard
from core.ui.chat.input_bar import ActiveToolsBar
from core.ui.chat.left_pane.sessions import LeftPaneSessionsMixin
from core.ui.chat.media_preview import ClickableImageLabel
from core.ui.chat.right_pane.candidates_panel import RightPaneCandidatesMixin
from core.ui.chat.right_pane.mesh_panel import RightPaneMeshMixin
from core.ui.chat.steps_card import AIStepsCard
from core.ui.widgets.code_block import CodeBlockWidget
from core.ui.widgets.controls import style_combobox_popup
from core.ui.widgets.markdown_bubble import MarkdownBubbleView
from core.ui.widgets.mermaid import MermaidDiagramWidget
from core.ui.widgets.message_card import CollapsibleMessageCard
from core.workspace.worker import WorkspaceAgentWorker


# Base directory for loading brand assets
BASE_DIR: Path = Path(__file__).resolve().parent.parent.parent.parent


class ChatOverlayWindow(
    LeftPaneSessionsMixin,
    CenterPaneHeaderMixin,
    CenterPaneTranscriptMixin,
    CenterPaneTurnControllerMixin,
    RightPaneCandidatesMixin,
    RightPaneMeshMixin,
    QWidget,
):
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
        self._current_thinking_worker: Optional[ThinkingEffortWorker] = None
        self._current_workspace_worker: Optional[WorkspaceAgentWorker] = None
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
        self._pending_code_files: List[Dict[str, Any]] = []
        self._deep_research_mode: bool = False
        self._web_search_mode: bool = False
        self._workspace_mode: bool = False
        self._workspace_dir: str = ""
        init_effort: str = str(load_settings().get("thinking_effort_default", "low") or "low").strip().lower()
        self._thinking_effort: str = init_effort if init_effort in ("off", "low", "medium", "high", "xhigh") else "low"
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

        # Delayed model lifecycle transitions.
        self._model_lifecycle_stopping: bool = False
        self._model_load_in_progress: bool = False
        self._model_warmup_subscription: Optional[Any] = None

        self._model_load_timer: QTimer = QTimer(self)
        self._model_load_timer.setSingleShot(True)
        self._model_load_timer.setInterval(5000)
        self._model_load_timer.timeout.connect(
            self._on_model_load_timeout
        )

        self._model_unload_timer: QTimer = QTimer(self)
        self._model_unload_timer.setSingleShot(True)
        self._model_unload_timer.setInterval(30000)
        self._model_unload_timer.timeout.connect(
            self._on_model_unload_timeout
        )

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
            if self._current_thinking_worker is worker:
                self._current_thinking_worker = None
            if self._current_workspace_worker is worker:
                self._current_workspace_worker = None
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

    def stop_all_running_workers(self, timeout_ms: int = 2000) -> bool:
        import time as _time

        # One shared deadline prevents N workers from each consuming the full timeout.
        timeout_ms = max(0, int(timeout_ms))
        deadline = _time.monotonic() + timeout_ms / 1000.0

        self._model_lifecycle_stopping = True
        self._model_load_timer.stop()
        self._model_unload_timer.stop()
        self._cancel_model_warmup_subscription("application shutdown")

        workers: List[QThread] = list(getattr(self, "_running_workers", set()))

        def _worker_name(worker: QThread) -> str:
            try:
                name_method = getattr(worker, "objectName", None)
                name = name_method() if callable(name_method) else ""
                if isinstance(name, str) and name:
                    return name
                return type(worker).__name__
            except RuntimeError:
                return "<unavailable Qt worker>"

        logger.info(
            "[Shutdown] Beginning overlay worker shutdown: "
            f"{len(workers)} tracked worker(s), timeout={timeout_ms}ms."
        )

        # Request cancellation before waiting, so every worker gets a chance to stop.
        if getattr(self, "_is_processing", False) and hasattr(self, "_on_stop_generation"):
            try:
                self._on_stop_generation()
            except Exception as exc:
                logger.warning(
                    "[Shutdown] Error while requesting generation stop: "
                    f"{type(exc).__name__}: {exc}"
                )

        live_workers: List[QThread] = []

        for worker in workers:
            try:
                if worker is None or not worker.isRunning():
                    continue

                worker_name = _worker_name(worker)

                abort_fn = getattr(worker, "abort", None)
                if callable(abort_fn):
                    try:
                        abort_fn()
                    except Exception as exc:
                        logger.warning(
                            f"[Shutdown] Abort request failed for {worker_name}: "
                            f"{type(exc).__name__}: {exc}"
                        )

                try:
                    worker.requestInterruption()
                except RuntimeError as exc:
                    logger.debug(
                        f"[Shutdown] Could not request interruption for "
                        f"{worker_name}: {exc}"
                    )

                live_workers.append(worker)

            except RuntimeError:
                continue

        # Every wait uses only the time remaining on the same deadline.
        for worker in live_workers:
            try:
                if not worker.isRunning():
                    continue

                remaining_ms = int(
                    max(0.0, deadline - _time.monotonic()) * 1000.0
                )

                worker_name = _worker_name(worker)

                if remaining_ms <= 0:
                    logger.warning(
                        f"[Shutdown] Deadline exhausted before waiting for "
                        f"{worker_name}."
                    )
                    continue

                wait_result = worker.wait(remaining_ms)

                if wait_result or not worker.isRunning():
                    logger.info(
                        f"[Shutdown] Worker stopped: {worker_name}."
                    )
                else:
                    logger.warning(
                        f"[Shutdown] Worker remains active after its "
                        f"{remaining_ms}ms remaining wait: {worker_name}."
                    )

            except RuntimeError as exc:
                logger.debug(
                    f"[Shutdown] Qt worker object became unavailable "
                    f"during wait: {exc}"
                )

        # Recheck the original snapshot; report anything still running.
        residual_workers: List[QThread] = []

        for worker in workers:
            try:
                if worker is not None and worker.isRunning():
                    residual_workers.append(worker)
            except RuntimeError:
                continue

        if residual_workers:
            residual_names = [
                _worker_name(worker) for worker in residual_workers
            ]

            logger.warning(
                "[Shutdown] Overlay shutdown incomplete. "
                f"{len(residual_workers)} worker(s) still running: "
                f"{residual_names}"
            )
            return False

        logger.info(
            "[Shutdown] All workers in the shutdown snapshot have stopped."
        )
        return True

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

        # Horizontal resizable 3-pane workspace splitter
        self.main_splitter: QSplitter = QSplitter(Qt.Orientation.Horizontal, self.card_container)
        self.main_splitter.setObjectName("chatMainSplitter")
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.setHandleWidth(5)

        # Left Pane: Session History
        self.left_pane: QWidget = self._build_left_pane()
        self.left_pane.setMinimumWidth(160)
        self.main_splitter.addWidget(self.left_pane)

        # Center Pane: Transcript & Input
        self.center_pane: QWidget = self._build_center_pane()
        self.center_pane.setMinimumWidth(340)
        self.main_splitter.addWidget(self.center_pane)

        # Right Pane: Speculative SLM Tool Groups, Memory Candidates & Mesh Control
        self.right_pane: QWidget = self._build_right_pane()
        self.right_pane.setMinimumWidth(180)
        self.main_splitter.addWidget(self.right_pane)

        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.setStretchFactor(2, 0)
        self.main_splitter.splitterMoved.connect(self._on_splitter_moved)

        card_layout.addWidget(self.main_splitter)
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
            self._restore_splitter_sizes(settings)
        finally:
            self._is_restoring_geometry = False

    def _restore_splitter_sizes(self, settings: Optional[Dict[str, Any]] = None) -> None:
        active_settings: Dict[str, Any] = settings if settings is not None else load_settings()
        raw_main: Any = active_settings.get("chat_main_splitter_sizes")
        if (
            hasattr(self, "main_splitter")
            and isinstance(raw_main, list)
            and len(raw_main) == 3
            and all(isinstance(v, (int, float)) and int(v) > 0 for v in raw_main)
        ):
            self.main_splitter.setSizes([int(v) for v in raw_main])
        elif hasattr(self, "main_splitter"):
            self.main_splitter.setSizes([230, 690, 260])

        raw_right: Any = active_settings.get("chat_right_splitter_sizes")
        if (
            hasattr(self, "right_splitter")
            and isinstance(raw_right, list)
            and len(raw_right) == 2
            and all(isinstance(v, (int, float)) and int(v) > 0 for v in raw_right)
        ):
            self.right_splitter.setSizes([int(v) for v in raw_right])
        elif hasattr(self, "right_splitter"):
            self.right_splitter.setSizes([260, 260])

    def _on_splitter_moved(self, _pos: int = 0, _index: int = 0) -> None:
        if self._is_restoring_geometry:
            return
        self._reflow_transcript_bubbles()
        self._geom_save_timer.start()

    def _persist_window_geometry(self) -> None:
        # Persists current Chat UI size, screen-relative offset, and splitter sizes quietly to settings.json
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

        main_sizes: List[int] = (
            [int(s) for s in self.main_splitter.sizes()]
            if hasattr(self, "main_splitter")
            else []
        )
        right_sizes: List[int] = (
            [int(s) for s in self.right_splitter.sizes()]
            if hasattr(self, "right_splitter")
            else []
        )
        valid_main: bool = len(main_sizes) == 3 and all(s > 0 for s in main_sizes)
        valid_right: bool = len(right_sizes) == 2 and all(s > 0 for s in right_sizes)

        settings: Dict[str, Any] = load_settings()
        if (
            int(settings.get("chat_win_width", 0)) == width
            and int(settings.get("chat_win_height", 0)) == height
            and int(settings.get("chat_win_offset_x", -1)) == offset_x
            and int(settings.get("chat_win_offset_y", -1)) == offset_y
            and (not valid_main or settings.get("chat_main_splitter_sizes") == main_sizes)
            and (not valid_right or settings.get("chat_right_splitter_sizes") == right_sizes)
        ):
            return

        settings["chat_win_width"] = width
        settings["chat_win_height"] = height
        settings["chat_win_offset_x"] = offset_x
        settings["chat_win_offset_y"] = offset_y
        if valid_main:
            settings["chat_main_splitter_sizes"] = main_sizes
        if valid_right:
            settings["chat_right_splitter_sizes"] = right_sizes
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
            QWidget#rightSectionContainer {{
                background: transparent;
                border: none;
            }}
            QSplitter#chatMainSplitter::handle {{
                background-color: {c["border_subtle"]};
                border-left: 2px solid {c["bg_canvas"]};
                border-right: 2px solid {c["bg_canvas"]};
            }}
            QSplitter#chatMainSplitter::handle:hover,
            QSplitter#chatMainSplitter::handle:pressed {{
                background-color: {c["accent"]};
                border-left: 1px solid {c["bg_canvas"]};
                border-right: 1px solid {c["bg_canvas"]};
            }}
            QSplitter#rightPaneSplitter::handle {{
                background-color: {c["border_subtle"]};
                border-top: 2px solid {c["bg_canvas"]};
                border-bottom: 3px solid {c["bg_canvas"]};
            }}
            QSplitter#rightPaneSplitter::handle:hover,
            QSplitter#rightPaneSplitter::handle:pressed {{
                background-color: {c["accent"]};
                border-top: 2px solid {c["bg_canvas"]};
                border-bottom: 2px solid {c["bg_canvas"]};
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
            QLabel#codeAttachBadge {{
                background-color: {c["accent_muted"]};
                color: {c["accent_bright"]};
                border: 1px solid {accent_border};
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

        for widget_cls in (
            MarkdownBubbleView,
            CodeBlockWidget,
            MermaidDiagramWidget,
            CollapsibleMessageCard,
            AIStepsCard,
            ActiveToolsBar,
            ClickableImageLabel,
            ClarificationFormCard,
        ):
            for child in self.findChildren(widget_cls):
                try:
                    child.refresh_theme()
                except RuntimeError:
                    continue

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
        if hasattr(self, "btn_send"):
            self._set_send_button_running(self._is_processing)
        if self.isVisible():
            self._refresh_pending_attachments_bar()
            self._schedule_model_load()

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

    def _schedule_model_load(self) -> None:
        """Schedule model loading after a stable Chat open."""
        if self._model_lifecycle_stopping:
            return

        self._model_unload_timer.stop()

        if self.isVisible():
            self._model_load_timer.start()
            logger.debug(
                "[ModelLifecycle] Model loading scheduled in 5 seconds."
            )

    def _schedule_model_unload(self) -> None:
        """Schedule the post-hide lifecycle transition."""
        if self._model_lifecycle_stopping:
            return

        self._model_load_timer.stop()
        self._model_unload_timer.start()
        logger.debug(
            "[ModelLifecycle] Unload transition scheduled in 30 seconds."
        )

    def _cancel_model_warmup_subscription(self, reason: str) -> None:
        """Detach the overlay from its current shared warmup batch."""
        subscription = self._model_warmup_subscription
        self._model_warmup_subscription = None

        if subscription is None:
            return

        self._model_load_in_progress = False

        try:
            subscription.cancel()
            logger.info(
                "[ModelLifecycle] Overlay warmup subscription cancelled: "
                f"reason='{reason}'."
            )
        except RuntimeError:
            logger.debug(
                "[ModelLifecycle] Warmup subscription was already deleted."
            )

    def _on_model_load_timeout(self) -> None:
        """Load configured models after a stable Chat open."""
        if self._model_lifecycle_stopping or not self.isVisible():
            logger.debug(
                "[ModelLifecycle] Skipping load: Chat hidden or shutting down."
            )
            return

        if self._model_load_in_progress:
            logger.debug(
                "[ModelLifecycle] Initialization is already in progress; "
                "not starting a duplicate batch."
            )
            self.input_field.setPlaceholderText("Initializing AI models…")
            return

        logger.info(
            "[ModelLifecycle] Chat remained visible for 5 seconds; "
            "initializing configured models."
        )

        self._model_load_in_progress = True
        self.input_field.setPlaceholderText("Initializing AI models…")

        from core.llm.context_and_health import warm_up_both_models

        self._model_warmup_subscription = warm_up_both_models(
            "-1",
            on_progress=self._on_model_load_progress,
            on_complete=self._on_model_load_finished,
        )

        if self._model_warmup_subscription is None:
            self._model_load_in_progress = False

    def _on_model_load_progress(
        self,
        completed: int,
        total: int,
        model_name: str,
    ) -> None:
        if self._model_lifecycle_stopping or not self.isVisible():
            return

        logger.debug(
            f"[ModelLifecycle] Initialization progress: "
            f"{completed}/{total}; model='{model_name}'."
        )
        self.input_field.setPlaceholderText(
            f"Initializing AI models ({completed}/{total})…"
        )

    def _on_model_load_finished(
        self,
        success: bool,
        message: str,
    ) -> None:
        # Always clear the in-flight state, including when Chat is hidden.
        self._model_load_in_progress = False
        self._model_warmup_subscription = None

        if self._model_lifecycle_stopping or not self.isVisible():
            logger.debug(
                "[ModelLifecycle] Ignoring initialization UI result: "
                "Chat is hidden or shutting down."
            )
            return

        if success:
            logger.info("[ModelLifecycle] Configured models are ready.")
            self._refresh_input_placeholder()
        else:
            logger.warning(
                f"[ModelLifecycle] Initialization did not fully succeed: "
                f"{message}"
            )
            self.input_field.setPlaceholderText(
                "AI initialization failed — check Ollama connection"
            )

    def _on_model_unload_timeout(self) -> None:
        """Handle the stable-hide transition without unsafe unloading."""
        if self._model_lifecycle_stopping or self.isVisible():
            logger.debug(
                "[ModelLifecycle] Skipping unload transition: "
                "Chat reopened or application is shutting down."
            )
            return

        logger.info(
            "[ModelLifecycle] Chat remained hidden for 30 seconds. "
            "Actual unloading is deferred until request leases are "
            "integrated in Stage 7."
        )

    def hideEvent(self, event: Any) -> None:
        self._persist_window_geometry()
        super().hideEvent(event)
        self._cancel_model_warmup_subscription("Chat hidden")
        self._schedule_model_unload()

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
        self._schedule_model_load()
