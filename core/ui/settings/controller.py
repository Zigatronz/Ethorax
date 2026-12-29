from __future__ import annotations
from datetime import datetime
from typing import Any, Dict, List, Optional
from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidgetItem,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from core.logger import logger
from core.notification import notification_manager
from core.ui.settings.config_store import (
    load_settings,
    save_settings,
    settings_notifier,
)
from core.ui.settings.dialogs import (
    CategoryManagerDialog,
    MemoryEditorDialog,
    MeshPairingDialog,
    TaskEditorDialog,
)
from core.ui.widgets.controls import ModernToggleSwitch, clear_layout


class SettingsDialogControllerMixin:
    # Tab action, refresh, and background-worker handlers mixed into SettingsDialog

    def _fetch_ollama_models_async(self) -> None:
        from core.llm.ollama_workers import OllamaHealthCheckWorker

        host: str = self.edit_host.text().strip() or "127.0.0.1"
        port: int = self.spin_port.value() or 11434
        self.btn_refresh_models.setEnabled(False)
        self.btn_refresh_models.setText("Loading...")
        worker = OllamaHealthCheckWorker(host, port, parent=self)
        self._models_fetch_worker = worker
        worker.health_checked.connect(self._on_ollama_models_fetched)
        worker.start()

    def _on_ollama_models_fetched(self, is_healthy: bool, models: List[str], error: str) -> None:
        self.btn_refresh_models.setEnabled(True)
        self.btn_refresh_models.setText("Refresh Models")
        if not is_healthy or not models:
            logger.debug(f"Settings Ollama model fetch skipped/empty: healthy={is_healthy}, error={error}")
            return

        def _populate_combo(combo: QComboBox, include_blank: bool = True) -> None:
            current_val: str = combo.currentText().strip()
            combo.blockSignals(True)
            combo.clear()
            if include_blank:
                combo.addItem("")
            for model_name in models:
                if model_name and combo.findText(model_name) == -1:
                    combo.addItem(model_name)
            if current_val and combo.findText(current_val) == -1:
                combo.addItem(current_val)
            combo.setCurrentText(current_val)
            combo.blockSignals(False)

        _populate_combo(self.combo_main_model, include_blank=True)
        _populate_combo(self.combo_slm_model, include_blank=True)
        _populate_combo(self.combo_tool_filter_model, include_blank=True)
        _populate_combo(self.combo_vlm_model, include_blank=True)

    def _ping_searxng_now(self) -> None:
        from core.searxng import (
            SearxngPingWorker,
            searxng_manager,
        )
    
        if searxng_manager.is_stopping():
            logger.debug(
                "[SearXNG] Settings ping ignored during shutdown."
            )
            return
    
        raw_url: str = (
            self.edit_searxng_url.text().strip()
            or searxng_manager.get_active_url()
        )
    
        if not raw_url:
            notification_manager.notify(
                title="SearXNG URL Required",
                message=(
                    "Enter a SearXNG URL "
                    "(e.g. http://127.0.0.1:8080) "
                    "or click Scan Localhost & LAN first."
                ),
                level="warning",
            )
            return
    
        if hasattr(self, "btn_ping_searxng"):
            self.btn_ping_searxng.setEnabled(False)
            self.btn_ping_searxng.setText("Pinging...")
    
        self._set_searxng_status(
            f"● Pinging {raw_url}...",
            "warning",
        )
    
        # The settings dialog is delete-on-close. The manager is the
        # longer-lived QObject owner of this worker.
        worker = SearxngPingWorker(
            searxng_manager,
            raw_url=raw_url,
            parent=searxng_manager,
        )
    
        self._searxng_ping_worker = worker
        worker.ping_completed.connect(
            self._on_searxng_ping_completed
        )
        if not searxng_manager.start_ping_worker(worker):
            self._searxng_ping_worker = None
            return

    def _on_searxng_ping_completed(
        self,
        is_online: bool,
        latency_ms: float,
        status_msg: str,
        candidate: Any,
    ) -> None:
        from core.searxng import searxng_manager
    
        # Receiver may still exist while application shutdown is underway.
        # Check before touching any dialog widgets.
        if searxng_manager.is_stopping():
            return
    
        if hasattr(self, "btn_ping_searxng"):
            self.btn_ping_searxng.setEnabled(True)
            self.btn_ping_searxng.setText("Ping / Test")
    
        if is_online and candidate is not None:
            self.edit_searxng_url.setText(candidate.base_url)
    
            if self.toggle_searxng_enabled.isChecked():
                searxng_manager._activate_candidate(
                    candidate,
                    persist=True,
                )
    
            if searxng_manager.is_stopping():
                return
    
            self._set_searxng_status(
                f"● Active: {candidate.base_url} "
                f"({latency_ms:.0f}ms)",
                "success",
            )
    
            notification_manager.notify(
                title="SearXNG Online",
                message=status_msg,
                level="notify",
            )
        else:
            self._set_searxng_status(
                f"✕ Offline ({latency_ms:.0f}ms)",
                "error",
            )
    
            notification_manager.notify(
                title="SearXNG Ping Failed",
                message=status_msg,
                level="warning",
            )

    def _scan_searxng_now(self) -> None:
        from core.searxng import searxng_manager

        self._set_searxng_status("Status: Scanning localhost & LAN...", "warning")
        searxng_manager.start_background_scan(force_prompt=True)
        notification_manager.notify(
            title="SearXNG Scan Started",
            message="Scanning localhost and LAN for SearXNG instances...",
            level="notify",
        )

    def _test_prompt_overlay_dialog(self) -> None:
        from core.prompt_overlay import prompt_overlay

        prompt_overlay.enqueue_dialog(
            question="Confirm sample action?",
            options=["yes", "no", "abort", "cancel"],
            callback=lambda ans: notification_manager.notify(
                "Prompt Overlay Dialog Answered",
                f"You selected: {ans}",
                level="notify",
            ),
        )

    @staticmethod
    def _load_scaled_pixmap(asset_path: str, width: int, height: int, crop_fill: bool = False, radius: int = 0) -> QPixmap:
        # Loads SVG/PNG/JPG/ICO safely via QIcon/QPixmap and scales cleanly with optional rounded crop
        pix: QPixmap = QPixmap()
        if asset_path:
            icon = QIcon(asset_path)
            if not icon.isNull():
                pix = icon.pixmap(width * 2 if crop_fill else width, height * 2 if crop_fill else height)
            if pix.isNull():
                pix = QPixmap(asset_path)
        if pix.isNull():
            return QPixmap()

        if crop_fill:
            scaled = pix.scaled(
                width,
                height,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            x_off = max(0, (scaled.width() - width) // 2)
            y_off = max(0, (scaled.height() - height) // 2)
            cropped = scaled.copy(x_off, y_off, width, height)
            if radius <= 0:
                return cropped
            rounded = QPixmap(width, height)
            rounded.fill(Qt.GlobalColor.transparent)
            painter = QPainter(rounded)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            clip_path = QPainterPath()
            clip_path.addRoundedRect(0, 0, width, height, radius, radius)
            painter.setClipPath(clip_path)
            painter.drawPixmap(0, 0, cropped)
            painter.end()
            return rounded

        return pix.scaled(
            width,
            height,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )

    def _toggle_ext_category_collapse(self, category: str) -> None:
        # Toggles category visibility in-place so the scroll position never jumps
        if not hasattr(self, "_ext_collapsed_cats"):
            self._ext_collapsed_cats: set[str] = set()
        if category in self._ext_collapsed_cats:
            self._ext_collapsed_cats.discard(category)
            is_collapsed = False
        else:
            self._ext_collapsed_cats.add(category)
            is_collapsed = True

        cat_widgets = getattr(self, "_ext_cat_sections", {}).get(category)
        if cat_widgets is not None:
            btn, body_widget, count = cat_widgets
            arrow = "▸" if is_collapsed else "▾"
            btn.setText(f"{arrow}  {category.title()} ({count})")
            body_widget.setVisible(not is_collapsed)
            return
        self._populate_extensions_list()

    def _populate_extensions_list(self) -> None:
        from core.extension_manager import extension_manager, get_allowed_categories

        if not hasattr(self, "_ext_collapsed_cats"):
            self._ext_collapsed_cats = set()
        if not hasattr(self, "_ext_row_frames"):
            self._ext_row_frames: Dict[str, QFrame] = {}
        self._ext_cat_sections: Dict[str, tuple[QPushButton, QWidget, int]] = {}

        prev_scroll = 0
        if hasattr(self, "ext_list_scroll"):
            prev_scroll = self.ext_list_scroll.verticalScrollBar().value()

        clear_layout(self.ext_list_layout)
        self.ext_toggles.clear()
        self._ext_row_frames.clear()
        extension_manager.scan_extensions()
        all_exts = extension_manager.get_all_extensions()
        settings = load_settings()
        enabled_ids: List[str] = list(settings.get("enabled_extensions", []))
        allowed_cats: List[str] = get_allowed_categories()

        self.combo_ext_cat_assign.blockSignals(True)
        self.combo_ext_cat_assign.clear()
        self.combo_ext_cat_assign.addItems(allowed_cats)
        self.combo_ext_cat_assign.blockSignals(False)

        filter_query: str = (
            self.edit_ext_filter.text().strip().lower()
            if hasattr(self, "edit_ext_filter")
            else ""
        )

        grouped: Dict[str, List[tuple[str, Dict[str, Any]]]] = {}
        for ext_id, manifest in sorted(
            all_exts.items(),
            key=lambda kv: str(kv[1].get("name", kv[0])).lower(),
        ):
            if filter_query:
                name_low = str(manifest.get("name", ext_id)).lower()
                cat_low = str(manifest.get("type", "utility")).lower()
                desc_low = str(manifest.get("description", "")).lower()
                tool_names = " ".join(
                    str(t.get("function", {}).get("name", "")).lower()
                    for t in manifest.get("tools", [])
                    if isinstance(t, dict)
                )
                haystack = f"{ext_id.lower()} {name_low} {cat_low} {desc_low} {tool_names}"
                if filter_query not in haystack:
                    continue
            cat_key = str(manifest.get("type", "utility")).strip().lower() or "utility"
            grouped.setdefault(cat_key, []).append((ext_id, manifest))

        ordered_cats: List[str] = [c for c in allowed_cats if c in grouped]
        for extra_cat in sorted(grouped.keys()):
            if extra_cat not in ordered_cats:
                ordered_cats.append(extra_cat)

        visible_ids: List[str] = []
        current_selected: Optional[str] = getattr(self, "_selected_ext_id", None)

        if not ordered_cats:
            empty_lbl = QLabel("No matching extensions found.")
            empty_lbl.setObjectName("emptyItalicLabel")
            self.ext_list_layout.addWidget(empty_lbl)
        else:
            for cat_key in ordered_cats:
                items = grouped[cat_key]
                is_collapsed = (cat_key in self._ext_collapsed_cats) and not bool(filter_query)
                arrow = "▸" if is_collapsed else "▾"
                cat_btn = QPushButton(f"{arrow}  {cat_key.title()} ({len(items)})")
                cat_btn.setObjectName("extCatHeaderBtn")
                cat_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                cat_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                cat_btn.clicked.connect(
                    lambda _checked=False, c=cat_key: self._toggle_ext_category_collapse(c)
                )
                self.ext_list_layout.addWidget(cat_btn)

                cat_body = QWidget(self.ext_list_container)
                cat_body.setObjectName("settingsTransparentBody")
                cat_body_lay = QVBoxLayout(cat_body)
                cat_body_lay.setContentsMargins(0, 0, 0, 2)
                cat_body_lay.setSpacing(3)

                for ext_id, manifest in items:
                    visible_ids.append(ext_id)
                    row_frame: QFrame = QFrame()
                    is_selected = ext_id == current_selected
                    row_frame.setObjectName(
                        "extListRowCompactSelected" if is_selected else "extListRowCompact"
                    )
                    row_frame.setFixedHeight(32)
                    r_layout: QHBoxLayout = QHBoxLayout(row_frame)
                    r_layout.setContentsMargins(6, 2, 6, 2)
                    r_layout.setSpacing(6)

                    toggle: ModernToggleSwitch = ModernToggleSwitch("")
                    toggle.setFixedWidth(44)
                    toggle.setChecked(ext_id in enabled_ids)
                    toggle.toggled.connect(lambda checked, eid=ext_id: self._on_ext_toggled_live(eid, checked))
                    self.ext_toggles[ext_id] = toggle
                    r_layout.addWidget(toggle)

                    icon_lbl: QLabel = QLabel()
                    icon_lbl.setObjectName("extIconLabel")
                    icon_lbl.setFixedSize(20, 20)
                    icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    icon_pix = self._load_scaled_pixmap(str(manifest.get("_icon_path", "")), 20, 20)
                    if not icon_pix.isNull():
                        icon_lbl.setPixmap(icon_pix)
                    r_layout.addWidget(icon_lbl)

                    btn_select: QPushButton = QPushButton(str(manifest.get("name", ext_id)))
                    btn_select.setObjectName("extListSelectBtn")
                    btn_select.setCursor(Qt.CursorShape.PointingHandCursor)
                    btn_select.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                    btn_select.clicked.connect(lambda checked=False, eid=ext_id: self._inspect_extension(eid))
                    r_layout.addWidget(btn_select, 1)

                    self._ext_row_frames[ext_id] = row_frame
                    cat_body_lay.addWidget(row_frame)

                self._ext_cat_sections[cat_key] = (cat_btn, cat_body, len(items))
                self.ext_list_layout.addWidget(cat_body)
                cat_body.setVisible(not is_collapsed)

        self.ext_list_layout.addStretch()
        if current_selected and current_selected in visible_ids:
            self._inspect_extension(current_selected)
        elif visible_ids:
            self._inspect_extension(visible_ids[0])

        if hasattr(self, "ext_list_scroll"):
            QTimer.singleShot(
                0,
                lambda v=prev_scroll: self.ext_list_scroll.verticalScrollBar().setValue(v),
            )

    def _on_ext_toggled_live(self, ext_id: str, enabled: bool) -> None:
        from core.extension_manager import extension_manager

        if enabled:
            extension_manager.enable_extension(ext_id)
        else:
            extension_manager.disable_extension(ext_id)

    def _inspect_extension(self, ext_id: str) -> None:
        from core.extension_manager import extension_manager

        manifest = extension_manager.get_all_extensions().get(ext_id)
        if not manifest:
            return
        self._selected_ext_id = ext_id

        if hasattr(self, "_ext_row_frames"):
            for row_eid, frame in self._ext_row_frames.items():
                target_name = "extListRowCompactSelected" if row_eid == ext_id else "extListRowCompact"
                if frame.objectName() != target_name:
                    frame.setObjectName(target_name)
                    frame.style().unpolish(frame)
                    frame.style().polish(frame)

        if hasattr(self, "lbl_ext_banner") and hasattr(self.lbl_ext_banner, "set_banner_path"):
            self.lbl_ext_banner.set_banner_path(str(manifest.get("_banner_path", "")))

        if hasattr(self, "lbl_ext_icon"):
            icon_pix = self._load_scaled_pixmap(str(manifest.get("_icon_path", "")), 36, 36)
            self.lbl_ext_icon.setPixmap(icon_pix)

        self.lbl_ext_title.setText(f"{manifest.get('name', ext_id)} (v{manifest.get('version', '1.0.0')})")
        author: str = str(manifest.get("author", "Zigatronz"))
        desc: str = str(manifest.get("description", ""))
        self.lbl_ext_meta.setText(f"ID: {ext_id}  ·  Author: {author}\n{desc}")

        self.combo_ext_cat_assign.blockSignals(True)
        self.combo_ext_cat_assign.setCurrentText(str(manifest.get("type", "utility")))
        self.combo_ext_cat_assign.blockSignals(False)

        self.list_ext_tools.clear()
        for t_def in manifest.get("tools", []):
            func = t_def.get("function", {})
            t_name = func.get("name", "unnamed")
            t_desc = func.get("description", "")
            params = list(func.get("parameters", {}).get("properties", {}).keys())
            item_text = f"• {t_name}({', '.join(params)})\n{t_desc}"
            item = QListWidgetItem(item_text)
            item.setToolTip(item_text)
            self.list_ext_tools.addItem(item)
        self.list_ext_tools.doItemsLayout()

    def _on_ext_category_changed(self, new_cat: str) -> None:
        if not self._selected_ext_id or not new_cat.strip():
            return
        from core.extension_manager import extension_manager

        if extension_manager.update_extension_category(self._selected_ext_id, new_cat):
            self._populate_extensions_list()
            self._inspect_extension(self._selected_ext_id)

    def _open_category_manager_dialog(self) -> None:
        dlg = CategoryManagerDialog(parent=self)
        dlg.categories_changed.connect(self._populate_extensions_list)
        dlg.exec()

    def _open_selected_ext_folder(self) -> None:
        from core.extension_manager import extension_manager

        if not self._selected_ext_id:
            return
        manifest = extension_manager.get_all_extensions().get(self._selected_ext_id)
        if manifest and "_folder" in manifest:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(manifest["_folder"])))

    def _open_selected_ext_userdata(self) -> None:
        from core.extension_manager import get_userdata_path

        if not self._selected_ext_id:
            return
        u_path = get_userdata_path(self._selected_ext_id)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(u_path)))

    def _reload_extensions_now(self) -> None:
        from core.extension_manager import extension_manager, extension_watcher

        summary: Dict[str, Any] = extension_manager.reload_extensions()
        extension_watcher.refresh_watched_paths()
        self._populate_extensions_list()
        settings_notifier.all_settings_reloaded.emit()
        notification_manager.notify(
            "Extensions Reloaded",
            f"Refreshed {summary.get('total', 0)} extension(s) ({summary.get('active', 0)} active).",
            level="notify",
        )

    def _open_create_extension_wizard(self) -> None:
        from core.create_extension import CreateExtensionDialog

        wiz = CreateExtensionDialog(parent=self)
        wiz.extension_created.connect(lambda _eid: self._populate_extensions_list())
        wiz.exec()

    def _open_mesh_pairing_dialog(
        self,
        prefill_ip: str = "",
        prefill_port: int = 11435,
        start_on_connect: bool = False,
    ) -> None:
        dlg = MeshPairingDialog(
            parent=self,
            prefill_ip=prefill_ip,
            prefill_port=prefill_port,
            start_on_connect=start_on_connect,
        )
        dlg.exec()
        self._refresh_mesh_lists()

    def _trigger_mesh_lan_scan(self) -> None:
        from core.mesh.manager import mesh_manager
        from core.mesh.workers import MeshScanWorker

        self.btn_scan_lan.setEnabled(False)
        self.lbl_mesh_scan_status.setText("Scanning RFC1918 LAN & Tailscale ports 11435–11438...")
        worker = MeshScanWorker(mesh_manager, parent=self)
        self._mesh_scan_worker = worker
        worker.scan_completed.connect(self._on_mesh_scan_completed)
        worker.start()

    def _on_mesh_scan_completed(self, discovered: List[Dict[str, Any]]) -> None:
        self.btn_scan_lan.setEnabled(True)
        self.lbl_mesh_scan_status.setText(f"Scan finished: {len(discovered)} Ethorax peer(s) discovered.")
        self._refresh_mesh_lists()

    def _refresh_mesh_lists(self) -> None:
        from core.mesh.manager import mesh_manager

        clear_layout(self.mesh_disc_layout)
        discovered: List[Dict[str, Any]] = mesh_manager.get_discovered_nodes()
        if not discovered:
            empty_d: QLabel = QLabel("No LAN devices discovered yet.\nClick 'Scan LAN' to probe local peers.")
            empty_d.setObjectName("emptyItalicLabel")
            empty_d.setWordWrap(True)
            self.mesh_disc_layout.addWidget(empty_d)
        else:
            for node in discovered:
                card: QFrame = QFrame()
                card.setObjectName("settingsListRow")
                row: QHBoxLayout = QHBoxLayout(card)
                row.setContentsMargins(8, 6, 8, 6)
                row.setSpacing(6)

                col: QVBoxLayout = QVBoxLayout()
                col.setSpacing(1)
                n_lbl: QLabel = QLabel(str(node.get("hostname", "Ethorax-Peer")))
                n_lbl.setObjectName("listItemTitle")
                col.addWidget(n_lbl)
                sub_lbl: QLabel = QLabel(f"{node.get('ip')}:{node.get('port')} · {str(node.get('node_id', ''))[:8]}")
                sub_lbl.setObjectName("listItemMonoMeta")
                col.addWidget(sub_lbl)
                row.addLayout(col, 1)

                if node.get("paired"):
                    tag: QLabel = QLabel("Paired")
                    tag.setObjectName("statusSuccessLabel")
                    row.addWidget(tag)
                else:
                    btn_pair: QPushButton = QPushButton("Pair")
                    btn_pair.setObjectName("compactPrimaryBtn")
                    btn_pair.setFixedHeight(26)
                    btn_pair.clicked.connect(
                        lambda checked=False, ip=str(node["ip"]), port=int(node["port"]): self._open_mesh_pairing_dialog(
                            prefill_ip=ip,
                            prefill_port=port,
                            start_on_connect=True,
                        )
                    )
                    row.addWidget(btn_pair)
                self.mesh_disc_layout.addWidget(card)
        self.mesh_disc_layout.addStretch()

        clear_layout(self.mesh_paired_layout)
        paired_peers: List[Dict[str, Any]] = mesh_manager.get_paired_peers()
        if not paired_peers:
            empty_p: QLabel = QLabel("No paired peers yet.\nClick 'Pair New Device' to establish an encrypted link.")
            empty_p.setObjectName("emptyItalicLabel")
            empty_p.setWordWrap(True)
            self.mesh_paired_layout.addWidget(empty_p)
        else:
            for peer in paired_peers:
                nid: str = str(peer["node_id"])
                dname: str = str(peer["display_name"])
                is_online: bool = bool(peer["online"])
                status_text: str = f"Online ({peer['ip']}:{peer['port']})" if is_online else "Offline"

                p_card: QFrame = QFrame()
                p_card.setObjectName("settingsListRow")
                p_vbox: QVBoxLayout = QVBoxLayout(p_card)
                p_vbox.setContentsMargins(8, 6, 8, 6)
                p_vbox.setSpacing(4)

                top_r: QHBoxLayout = QHBoxLayout()
                name_lbl: QLabel = QLabel(dname)
                name_lbl.setObjectName("listItemTitleBold")
                top_r.addWidget(name_lbl, 1)
                st_lbl: QLabel = QLabel(f"● {status_text}")
                st_lbl.setObjectName("statusSuccessLabel" if is_online else "statusMutedLabel")
                top_r.addWidget(st_lbl)
                p_vbox.addLayout(top_r)

                id_lbl: QLabel = QLabel(f"Node ID: {nid}")
                id_lbl.setObjectName("listItemMonoSmall")
                p_vbox.addWidget(id_lbl)

                btns_r: QHBoxLayout = QHBoxLayout()
                btns_r.setSpacing(6)

                btn_ren: QPushButton = QPushButton("Rename")
                btn_ren.setObjectName("compactSecondaryBtn")
                btn_ren.setFixedHeight(26)
                btn_ren.clicked.connect(lambda checked=False, p_id=nid, cur=dname: self._rename_mesh_peer(p_id, cur))
                btns_r.addWidget(btn_ren)

                btn_ping: QPushButton = QPushButton("Test Ping")
                btn_ping.setObjectName("compactSecondaryBtn")
                btn_ping.setFixedHeight(26)
                btn_ping.clicked.connect(lambda checked=False, p_id=nid, cur=dname: self._ping_mesh_peer(p_id, cur))
                btns_r.addWidget(btn_ping)

                btn_rm: QPushButton = QPushButton("Remove")
                btn_rm.setObjectName("compactDangerBtn")
                btn_rm.setFixedHeight(26)
                btn_rm.clicked.connect(lambda checked=False, p_id=nid: self._remove_mesh_peer(p_id))
                btns_r.addWidget(btn_rm)
                btns_r.addStretch()

                p_vbox.addLayout(btns_r)
                self.mesh_paired_layout.addWidget(p_card)
        self.mesh_paired_layout.addStretch()

    def _rename_mesh_peer(self, node_id: str, current_name: str) -> None:
        from core.mesh.manager import mesh_manager

        new_name, ok = QInputDialog.getText(self, "Rename Mesh Peer", "Display name:", text=current_name)
        if ok and new_name.strip():
            mesh_manager.rename_peer(node_id, new_name.strip())
            self._refresh_mesh_lists()

    def _ping_mesh_peer(self, node_id: str, display_name: str) -> None:
        from core.mesh.manager import mesh_manager
        from core.mesh.workers import MeshPingWorker

        if hasattr(self, "lbl_mesh_scan_status"):
            self.lbl_mesh_scan_status.setText(f"Pinging {display_name}...")

        worker = MeshPingWorker(mesh_manager, node_id=node_id, display_name=display_name, parent=self)
        self._mesh_ping_workers.append(worker)
        worker.ping_finished.connect(self._on_mesh_ping_finished)
        worker.finished.connect(lambda w=worker: self._cleanup_mesh_ping_worker(w))
        worker.start()

    def _cleanup_mesh_ping_worker(self, worker: Any) -> None:
        if worker in self._mesh_ping_workers:
            self._mesh_ping_workers.remove(worker)
        try:
            worker.deleteLater()
        except RuntimeError:
            pass

    def _on_mesh_ping_finished(self, _node_id: str, display_name: str, ok: bool, msg: str) -> None:
        if hasattr(self, "lbl_mesh_scan_status"):
            self.lbl_mesh_scan_status.setText(f"Ping {display_name}: {'Online' if ok else 'Failed'}")
        notification_manager.notify(
            title=f"Mesh Ping: {display_name}",
            message=msg,
            level="notify" if ok else "warning",
        )
        self._refresh_mesh_lists()

    def _remove_mesh_peer(self, node_id: str) -> None:
        from core.mesh.manager import mesh_manager

        mesh_manager.remove_peer(node_id)
        self._refresh_mesh_lists()

    def _get_selected_task_id(self) -> str:
        row: int = self.tasks_table.currentRow()
        if row < 0:
            return ""
        item = self.tasks_table.item(row, 0)
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item is not None else ""

    def _refresh_tasks_list(self) -> None:
        if not hasattr(self, "tasks_table"):
            return
        from core.tasks import describe_condition, describe_schedule, task_engine

        tasks: List[Dict[str, Any]] = task_engine.list_tasks()
        self.tasks_table.setRowCount(0)
        for row_idx, task in enumerate(tasks):
            self.tasks_table.insertRow(row_idx)
            tid: str = str(task.get("id", ""))
            name_item: QTableWidgetItem = QTableWidgetItem(str(task.get("name", tid)))
            name_item.setData(Qt.ItemDataRole.UserRole, tid)
            self.tasks_table.setItem(row_idx, 0, name_item)
            self.tasks_table.setItem(row_idx, 1, QTableWidgetItem(describe_schedule(task.get("schedule", {}))))
            self.tasks_table.setItem(row_idx, 2, QTableWidgetItem(describe_condition(task.get("condition"))))
            self.tasks_table.setItem(
                row_idx, 3, QTableWidgetItem(str(task.get("process", {}).get("mode", "direct")).upper())
            )
            sched_type_str: str = str(task.get("schedule", {}).get("type", "")).lower()
            is_watch_active: bool = bool(task.get("enabled", True)) and sched_type_str == "watch"
            is_process_active: bool = bool(task.get("enabled", True)) and sched_type_str == "process"
            if is_watch_active:
                next_run_lbl: str = "Watching"
            elif is_process_active:
                next_run_lbl = "Watching Processes"
            else:
                next_run_lbl = str(task.get("next_run", "") or "—")
            self.tasks_table.setItem(row_idx, 4, QTableWidgetItem(next_run_lbl))

            toggle_wrap: QWidget = QWidget()
            toggle_wrap.setObjectName("settingsTransparentBody")
            tw_lay: QHBoxLayout = QHBoxLayout(toggle_wrap)
            tw_lay.setContentsMargins(6, 2, 6, 2)
            tw_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
            sw: ModernToggleSwitch = ModernToggleSwitch("")
            sw.setChecked(bool(task.get("enabled", True)))
            sw.toggled.connect(lambda checked, task_id=tid: task_engine.toggle_task(task_id, checked))
            tw_lay.addWidget(sw)
            self.tasks_table.setCellWidget(row_idx, 5, toggle_wrap)
            self.tasks_table.setRowHeight(row_idx, 36)

    def _on_create_task(self) -> None:
        from core.tasks import task_engine

        dlg: TaskEditorDialog = TaskEditorDialog(parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.result_payload is None:
            return

        payload = dlg.result_payload

        try:
            result = task_engine.create_task(
                name=payload["name"],
                schedule=payload["schedule"],
                process=payload["process"],
                condition=payload["condition"],
                fire_policy=payload["fire_policy"],
                auto_disable_on_fire=payload["auto_disable_on_fire"],
                enabled=payload["enabled"],
            )
        except Exception as exc:
            logger.exception("[SettingsTasks] Unexpected task creation failure.")
            notification_manager.notify(
                "Task Creation Failed",
                f"Could not save task '{payload.get('name', '')}': {exc}",
                level="error",
            )
            return

        if result.get("status") != "success":
            message = str(result.get("message", "Unknown task creation error."))
            logger.warning(
                f"[SettingsTasks] Task creation rejected "
                f"(name='{payload.get('name', '')}'): {message}"
            )
            notification_manager.notify(
                "Task Creation Failed",
                message,
                level="error",
            )
            return

        task = result.get("task", {})
        logger.info(
            f"[SettingsTasks] Created task "
            f"'{task.get('name', payload.get('name', ''))}' "
            f"({task.get('id', '<unknown>')})."
        )
        notification_manager.notify(
            "Task Created",
            str(result.get("schedule_summary", "Task saved successfully.")),
            level="notify",
        )
        self._refresh_tasks_list()

    def _on_edit_task_row(self, row: int) -> None:
        # Opens TaskEditorDialog directly when user double-clicks a table row
        if row < 0 or row >= self.tasks_table.rowCount():
            return
        self.tasks_table.selectRow(row)
        self._on_edit_selected_task()

    def _on_edit_selected_task(self) -> None:
        from core.tasks import task_engine

        tid: str = self._get_selected_task_id()
        if not tid:
            notification_manager.notify(
                "Select a Task",
                "Click a task row first to edit it.",
                level="warning",
            )
            return

        existing = task_engine.get_task(tid)
        if existing is None:
            logger.warning(
                f"[SettingsTasks] Cannot edit task '{tid}': task was not found."
            )
            notification_manager.notify(
                "Task Not Found",
                f"Task '{tid}' could not be found.",
                level="warning",
            )
            self._refresh_tasks_list()
            return

        dlg: TaskEditorDialog = TaskEditorDialog(
            existing_task=existing,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.result_payload is None:
            return

        try:
            result = task_engine.update_task(tid, dlg.result_payload)
        except Exception as exc:
            logger.exception(
                f"[SettingsTasks] Unexpected update failure for task '{tid}'."
            )
            notification_manager.notify(
                "Task Update Failed",
                f"Could not save changes to task '{tid}': {exc}",
                level="error",
            )
            return

        if result.get("status") != "success":
            message = str(result.get("message", "Unknown task update error."))
            logger.warning(
                f"[SettingsTasks] Task update rejected "
                f"(id='{tid}'): {message}"
            )
            notification_manager.notify(
                "Task Update Failed",
                message,
                level="error",
            )
            return

        logger.info(f"[SettingsTasks] Updated task '{tid}'.")
        notification_manager.notify(
            "Task Updated",
            str(result.get("schedule_summary", "Task updated successfully.")),
            level="notify",
        )
        self._refresh_tasks_list()

    def _on_run_selected_task_now(self) -> None:
        from core.tasks import task_engine

        tid: str = self._get_selected_task_id()
        if not tid:
            notification_manager.notify("Select a Task", "Click a task row first to test-run it.", level="warning")
            return
        res = task_engine.run_task_now(tid)
        notification_manager.notify(
            title="Task Triggered",
            message=str(res.get("message", "Running task in background...")),
            level="notify" if res.get("status") == "success" else "warning",
        )

    def _on_delete_selected_task(self) -> None:
        from core.tasks import task_engine

        tid: str = self._get_selected_task_id()
        if not tid:
            notification_manager.notify(
                "Select a Task",
                "Click a task row first to delete it.",
                level="warning",
            )
            return

        try:
            result = task_engine.delete_task(tid)
        except Exception as exc:
            logger.exception(
                f"[SettingsTasks] Unexpected deletion failure for task '{tid}'."
            )
            notification_manager.notify(
                "Task Deletion Failed",
                f"Could not delete task '{tid}': {exc}",
                level="error",
            )
            return

        if result.get("status") != "success":
            message = str(result.get("message", "Unknown task deletion error."))
            logger.warning(
                f"[SettingsTasks] Task deletion rejected "
                f"(id='{tid}'): {message}"
            )
            notification_manager.notify(
                "Task Deletion Failed",
                message,
                level="error",
            )
            return

        logger.info(f"[SettingsTasks] Deleted task '{tid}'.")
        notification_manager.notify(
            "Task Deleted",
            f"Task '{tid}' was deleted successfully.",
            level="notify",
        )
        self._refresh_tasks_list()

    def _on_resume_suspended_processes(self) -> None:
        from core.tools.process_tools import resume_process_tool

        res = resume_process_tool({})
        notification_manager.notify(
            title="Process Recovery",
            message=str(res.get("message", "Checked suspended processes.")),
            level="notify" if res.get("status") == "success" else "warning",
        )

    def _get_selected_memory_id(self) -> str:
        row: int = self.memory_table.currentRow()
        if row < 0:
            return ""
        item = self.memory_table.item(row, 1)
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item is not None else ""

    @staticmethod
    def _parse_memory_timestamp(raw_iso: str) -> float:
        clean: str = str(raw_iso or "").strip()
        if not clean:
            return 0.0
        try:
            return datetime.fromisoformat(clean).timestamp()
        except Exception:
            return 0.0

    @staticmethod
    def _format_relative_duration(raw_iso: str) -> str:
        clean: str = str(raw_iso or "").strip()
        if not clean:
            return "Never"
        try:
            dt: datetime = datetime.fromisoformat(clean)
        except Exception:
            return "Never"
        delta_sec: int = max(0, int((datetime.now() - dt).total_seconds()))
        if delta_sec < 60:
            return "just now"
        mins: int = delta_sec // 60
        if mins < 60:
            return f"{mins} min ago" if mins == 1 else f"{mins} mins ago"
        hours: int = mins // 60
        if hours < 24:
            return f"{hours} hour ago" if hours == 1 else f"{hours} hours ago"
        days: int = hours // 24
        if days < 30:
            return f"{days} day ago" if days == 1 else f"{days} days ago"
        months: int = days // 30
        if months < 12:
            return f"{months} month ago" if months == 1 else f"{months} months ago"
        years: int = days // 365
        return f"{years} year ago" if years == 1 else f"{years} years ago"

    def _on_memory_header_clicked(self, col_idx: int) -> None:
        if self._memory_sort_col == col_idx:
            self._memory_sort_desc = not self._memory_sort_desc
        else:
            self._memory_sort_col = col_idx
            # Default descending for Last Access / Access Count, ascending for text/status columns
            self._memory_sort_desc = col_idx in (3, 4)
        self._refresh_memories_list()

    def _refresh_memories_list(self) -> None:
        if not hasattr(self, "memory_table"):
            return
        from core.memory import memory_engine
        from core.memory_engine.store import normalize_memory_status
        from core.ui.widgets.controls import ThreeWayMemoryStatusSwitch
        

        query: str = self.edit_memory_search.text().strip() if hasattr(self, "edit_memory_search") else ""
        records: List[Dict[str, Any]] = (
            memory_engine.search_memory(query, limit=50, include_disabled=True)
            if query
            else memory_engine.list_all_memories()
        )

        status_rank: Dict[str, int] = {
            "disabled": 0,
            "enabled": 1,
            "all_time": 2,
        }

        def _sort_key(rec: Dict[str, Any]) -> Any:
            col = self._memory_sort_col
            if col == 0:
                st_norm = normalize_memory_status(rec.get("status"), "enabled")
                return status_rank.get(st_norm, 1)
            if col == 1:
                return str(rec.get("summary", "")).lower()
            if col == 2:
                return ", ".join(rec.get("tags", [])).lower()
            if col == 4:
                return int(rec.get("access_count", 0) or 0)
            raw_ts = str(rec.get("last_accessed") or rec.get("updated_at") or "")
            return self._parse_memory_timestamp(raw_ts)

        records.sort(key=_sort_key, reverse=self._memory_sort_desc)
        self.memory_table.horizontalHeader().setSortIndicator(
            self._memory_sort_col,
            Qt.SortOrder.DescendingOrder if self._memory_sort_desc else Qt.SortOrder.AscendingOrder,
        )

        total_indexed: int = len(memory_engine.list_index())
        self.lbl_memory_stats.setText(
            f"Showing {len(records)} of {total_indexed} saved long-term memory item(s)"
            + (f" matching '{query}'" if query else "")
        )
        self.memory_table.setRowCount(0)
        for row_idx, rec in enumerate(records):
            self.memory_table.insertRow(row_idx)
            mid: str = str(rec.get("id", ""))

            st_val: str = normalize_memory_status(rec.get("status"), "enabled")
            switch_widget: ThreeWayMemoryStatusSwitch = ThreeWayMemoryStatusSwitch(st_val)
            switch_widget.status_changed.connect(
                lambda new_status, memory_id=mid: memory_engine.set_memory_status(memory_id, new_status)
            )
            self.memory_table.setCellWidget(row_idx, 0, switch_widget)

            sum_item: QTableWidgetItem = QTableWidgetItem(str(rec.get("summary", "")))
            sum_item.setData(Qt.ItemDataRole.UserRole, mid)
            sum_item.setToolTip(str(rec.get("content", "")))
            self.memory_table.setItem(row_idx, 1, sum_item)

            self.memory_table.setItem(row_idx, 2, QTableWidgetItem(", ".join(rec.get("tags", [])) or "—"))

            raw_access: str = str(rec.get("last_accessed") or rec.get("updated_at") or "")
            access_item: QTableWidgetItem = QTableWidgetItem(self._format_relative_duration(raw_access))
            if raw_access:
                access_item.setToolTip(raw_access)
            self.memory_table.setItem(row_idx, 3, access_item)

            self.memory_table.setItem(row_idx, 4, QTableWidgetItem(str(int(rec.get("access_count", 0) or 0))))
            self.memory_table.setRowHeight(row_idx, 38)

    def _on_add_memory(self) -> None:
        from core.memory import memory_engine

        dlg: MemoryEditorDialog = MemoryEditorDialog(parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_payload is not None:
            p = dlg.result_payload
            memory_engine.save_memory(
                summary=p["summary"],
                content=p["content"],
                tags=p["tags"],
                allow_auto_merge=False,
            )
            self._refresh_memories_list()

    def _on_edit_selected_memory(self) -> None:
        from core.memory import memory_engine

        mid: str = self._get_selected_memory_id()
        if not mid:
            notification_manager.notify("Select a Memory", "Click a memory row first to edit it.", level="warning")
            return
        rec = memory_engine.get_memory(mid)
        if rec is None:
            return
        dlg: MemoryEditorDialog = MemoryEditorDialog(existing_memory=rec, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_payload is not None:
            p = dlg.result_payload
            memory_engine.update_memory(
                memory_id=mid,
                summary=p["summary"],
                content=p["content"],
                tags=p["tags"],
            )
            self._refresh_memories_list()

    def _on_delete_selected_memory(self) -> None:
        from core.memory import memory_engine

        mid: str = self._get_selected_memory_id()
        if not mid:
            return
        memory_engine.delete_memory(mid)
        self._refresh_memories_list()

    def _on_optimize_memories(self) -> None:
        from core.memory import memory_engine

        started: bool = memory_engine.optimize_memories_async()
        if started:
            self.btn_opt_mem.setEnabled(False)
            self.btn_opt_mem.setText("Optimizing...")
            self.lbl_memory_stats.setText("Running background SLM deduplication & consolidation...")
        else:
            notification_manager.notify(
                "Optimization Busy",
                "Memory optimization is already running in the background.",
                level="warning",
            )

    def _on_memory_optimization_finished(self, result: Dict[str, Any]) -> None:
        if hasattr(self, "btn_opt_mem"):
            self.btn_opt_mem.setEnabled(True)
            self.btn_opt_mem.setText("Optimize")
        self._refresh_memories_list()
        notification_manager.notify(
            title="Memory Optimization",
            message=str(result.get("message", "Optimization completed.")),
            level="notify" if result.get("status") == "success" else "warning",
        )
