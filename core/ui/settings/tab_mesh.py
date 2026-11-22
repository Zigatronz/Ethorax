from __future__ import annotations
import socket
from typing import Any
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from core.ui.widgets import ModernToggleSwitch


def build_mesh_tab(dlg: Any) -> QWidget:
    # Builds the Peer-to-Peer Mesh & Peers management tab with comfortable scrollbar margins
    from core.mesh import mesh_manager

    widget: QWidget = QWidget()
    root_vbox: QVBoxLayout = QVBoxLayout(widget)
    root_vbox.setContentsMargins(6, 6, 12, 6)
    root_vbox.setSpacing(10)

    top_frame: QFrame = QFrame()
    top_frame.setObjectName("meshTopCard")
    top_frame.setStyleSheet(
        "QFrame#meshTopCard { background-color: #0b0d14; border: 1px solid rgba(255,255,255,0.08); border-radius: 8px; }"
    )
    top_vbox: QVBoxLayout = QVBoxLayout(top_frame)
    top_vbox.setContentsMargins(12, 10, 12, 10)
    top_vbox.setSpacing(8)

    toggles_row: QHBoxLayout = QHBoxLayout()
    dlg.toggle_mesh_enabled = ModernToggleSwitch("Enable Peer-to-Peer Mesh")
    toggles_row.addWidget(dlg.toggle_mesh_enabled)
    dlg.toggle_mesh_discovery = ModernToggleSwitch("Enable LAN Discovery")
    toggles_row.addWidget(dlg.toggle_mesh_discovery)
    toggles_row.addStretch()
    top_vbox.addLayout(toggles_row)

    id_row: QHBoxLayout = QHBoxLayout()
    id_row.addWidget(QLabel("This Device Name:"))
    dlg.edit_mesh_node_name = QLineEdit()
    dlg.edit_mesh_node_name.setPlaceholderText(socket.gethostname())
    id_row.addWidget(dlg.edit_mesh_node_name, 1)

    node_id, _ = mesh_manager.get_node_identity()
    status_tag: str = (
        f"Port {mesh_manager.active_mesh_port} · ID {node_id[:8]}"
        if mesh_manager.is_running()
        else f"Stopped · ID {node_id[:8]}"
    )
    dlg.lbl_mesh_node_meta = QLabel(status_tag)
    dlg.lbl_mesh_node_meta.setStyleSheet(
        "color: #38bdf8; font-family: monospace; font-size: 11px; padding: 4px 8px; "
        "background: rgba(56, 189, 248, 0.12); border-radius: 5px;"
    )
    id_row.addWidget(dlg.lbl_mesh_node_meta)
    top_vbox.addLayout(id_row)

    action_row: QHBoxLayout = QHBoxLayout()
    btn_pair_new: QPushButton = QPushButton("Pair New Device")
    btn_pair_new.clicked.connect(lambda: dlg._open_mesh_pairing_dialog())
    action_row.addWidget(btn_pair_new)

    dlg.btn_scan_lan = QPushButton("Scan LAN")
    dlg.btn_scan_lan.setObjectName("secondaryBtn")
    dlg.btn_scan_lan.clicked.connect(dlg._trigger_mesh_lan_scan)
    action_row.addWidget(dlg.btn_scan_lan)

    dlg.lbl_mesh_scan_status = QLabel("Zero-broker AES-128-GCM P2P Mesh")
    dlg.lbl_mesh_scan_status.setStyleSheet("color: #64748b; font-size: 11px;")
    action_row.addWidget(dlg.lbl_mesh_scan_status, 1)
    top_vbox.addLayout(action_row)
    root_vbox.addWidget(top_frame)

    split_row: QHBoxLayout = QHBoxLayout()
    split_row.setSpacing(12)

    disc_col: QVBoxLayout = QVBoxLayout()
    disc_hdr: QLabel = QLabel("Discovered LAN / Tailscale Devices")
    disc_hdr.setStyleSheet("color: #cbd5e1; font-size: 12px; font-weight: 700;")
    disc_col.addWidget(disc_hdr)

    disc_scroll: QScrollArea = QScrollArea()
    disc_scroll.setWidgetResizable(True)
    disc_scroll.setStyleSheet("background: #0b0d14; border: 1px solid rgba(255,255,255,0.08); border-radius: 8px;")
    disc_scroll.viewport().setStyleSheet("background: #0b0d14; border: none;")
    dlg.mesh_disc_container = QWidget()
    dlg.mesh_disc_container.setStyleSheet("background: transparent;")
    dlg.mesh_disc_layout = QVBoxLayout(dlg.mesh_disc_container)
    dlg.mesh_disc_layout.setContentsMargins(8, 8, 16, 8)
    dlg.mesh_disc_layout.setSpacing(6)
    disc_scroll.setWidget(dlg.mesh_disc_container)
    disc_col.addWidget(disc_scroll, 1)
    split_row.addLayout(disc_col, 4)

    paired_col: QVBoxLayout = QVBoxLayout()
    paired_hdr: QLabel = QLabel("Paired Peers (Dynamic IP Routing · AES-128-GCM)")
    paired_hdr.setStyleSheet("color: #cbd5e1; font-size: 12px; font-weight: 700;")
    paired_col.addWidget(paired_hdr)

    paired_scroll: QScrollArea = QScrollArea()
    paired_scroll.setWidgetResizable(True)
    paired_scroll.setStyleSheet("background: #0b0d14; border: 1px solid rgba(255,255,255,0.08); border-radius: 8px;")
    paired_scroll.viewport().setStyleSheet("background: #0b0d14; border: none;")
    dlg.mesh_paired_container = QWidget()
    dlg.mesh_paired_container.setStyleSheet("background: transparent;")
    dlg.mesh_paired_layout = QVBoxLayout(dlg.mesh_paired_container)
    dlg.mesh_paired_layout.setContentsMargins(8, 8, 16, 8)
    dlg.mesh_paired_layout.setSpacing(6)
    paired_scroll.setWidget(dlg.mesh_paired_container)
    paired_col.addWidget(paired_scroll, 1)
    split_row.addLayout(paired_col, 6)

    root_vbox.addLayout(split_row, 1)

    dlg._mesh_scan_worker = None
    mesh_manager.peers_updated.connect(dlg._refresh_mesh_lists)
    dlg._refresh_mesh_lists()
    return widget
