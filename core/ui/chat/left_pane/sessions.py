from __future__ import annotations
from typing import Any, Dict, List, Optional
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from core.chat import (
    SessionRenameWorker,
    chat_session_manager,
)
from core.logger import logger
from core.mesh.workers import MeshRpcWorker
from core.mesh.manager import mesh_manager
from core.notification import notification_manager
from core.prompt_overlay import prompt_overlay
from core.theme import color_with_alpha, get_colors
from core.toolextractor import tool_extractor
from core.ui.chat.left_pane.footer import build_left_pane_footer
from core.ui.widgets.controls import clear_layout


class LeftPaneSessionsMixin:
    # Left Pane session list rendering, switching, renaming, and lifecycle actions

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

        footer_box, self.version_lbl = build_left_pane_footer()
        layout.addWidget(footer_box)

        return pane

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
