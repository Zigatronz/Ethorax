from __future__ import annotations
from typing import Any, Dict, List, Optional
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)
from core.mesh.manager import mesh_manager
from core.mesh.workers import MeshRpcWorker
from core.notification import notification_manager
from core.searxng import searxng_manager
from core.settings import (
    get_configured_main_model,
    get_configured_tool_filter_model,
)
from core.theme import color_with_alpha, get_colors
from core.ui.widgets.controls import style_combobox_popup


class RightPaneMeshMixin():
    # Right Pane Mesh machine selector card and remote peer state synchronization

    def _build_mesh_control_card(self) -> QFrame:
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
        return self.mesh_ctrl_box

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
            self._workspace_mode = False
            self._workspace_dir = ""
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
        self._set_workspace_mode(False)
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
