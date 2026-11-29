from __future__ import annotations
from pathlib import Path
from typing import Any, Dict, List, Optional
from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import (
    QAction,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QPixmap,
)
from PySide6.QtWidgets import (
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
from core.chat import (
    OllamaHealthCheckWorker,
    chat_session_manager,
    warm_up_both_models,
)
from core.logger import logger
from core.notification import notification_manager
from core.searxng import searxng_manager
from core.settings import (
    get_configured_main_model,
    get_configured_vlm_model,
    load_settings,
    update_setting,
)
from core.theme import color_with_alpha, get_colors
from core.ui.chat.input_bar import (
    SUPPORTED_IMAGE_SUFFIXES,
    SUPPORTED_PDF_SUFFIXES,
    ChatPromptInput,
)
from core.ui.widgets import (
    build_centered_plus_icon,
    clear_layout,
    style_combobox_popup,
)


class CenterPaneHeaderMixin:
    # Center Pane shell, model picker, plus menu, and pending image/PDF attachment controls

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
