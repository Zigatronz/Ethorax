from __future__ import annotations
import html as html_lib
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import Qt, QTimer, QThread, Signal, QBuffer, QIODevice, QByteArray
from PySide6.QtGui import (
    QKeyEvent,
    QMouseEvent,
    QColor,
    QPixmap,
    QImage,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QKeySequence,
)
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QComboBox,
    QScrollArea,
    QFrame,
    QGraphicsDropShadowEffect,
    QApplication,
    QLayout,
    QSizePolicy,
    QTextBrowser,
    QFileDialog,
)
from core.logger import logger
from core.settings import (
    load_settings,
    update_setting,
    get_app_metadata,
    get_configured_main_model,
    get_configured_slm_model,
    get_configured_vlm_model,
    get_os_username,
    SettingsDialog,
    settings_notifier,
)
from core.chat import (
    chat_session_manager,
    OllamaChatWorker,
    OllamaHealthCheckWorker,
    warm_up_both_models,
    _normalize_tool_arguments,
    format_timestamped_user_message,
    save_chat_image_bytes,
)
from core.toolextractor import (
    tool_extractor,
    SLMFilterWorker,
)
from core.notification import (
    ETHORAX_WORDMARK_SVG,
    MODERN_SCROLLBAR_QSS,
    notification_manager,
    theme_manager,
    fit_overlay_to_cursor_screen,
    load_ethorax_icon,
    load_svg_pixmap,
)
from core.create_extension import CreateExtensionDialog
from core.quick_launch import quick_launch
from core.mesh import mesh_manager, MeshRpcWorker
from core.searxng import searxng_manager
from core.deep_research import DeepResearchWorker


# Base directory for loading brand assets
BASE_DIR: Path = Path(__file__).resolve().parent.parent

# Supported image extensions for chat attach, paste, and drag-and-drop
SUPPORTED_IMAGE_SUFFIXES: Set[str] = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}


def _fallback_markdown_to_html(md_text: str) -> str:
    # Zero-dependency standard Markdown-to-HTML converter used when the 'markdown' package is not installed
    text: str = str(md_text or "").replace("\r\n", "\n")
    code_blocks: List[str] = []

    def _stash_code(match: re.Match[str]) -> str:
        code_body: str = html_lib.escape(match.group(2))
        idx: int = len(code_blocks)
        code_blocks.append(f"<pre><code>{code_body}</code></pre>")
        return f"@@ETHORAXCODE{idx}@@"

    text = re.sub(r"```([a-zA-Z0-9_+-]*)\n?(.*?)```", _stash_code, text, flags=re.DOTALL)
    escaped: str = html_lib.escape(text)

    # Headings h1-h4
    escaped = re.sub(r"(?m)^####\s+(.+)$", r"<h4>\1</h4>", escaped)
    escaped = re.sub(r"(?m)^###\s+(.+)$", r"<h3>\1</h3>", escaped)
    escaped = re.sub(r"(?m)^##\s+(.+)$", r"<h2>\1</h2>", escaped)
    escaped = re.sub(r"(?m)^#\s+(.+)$", r"<h1>\1</h1>", escaped)

    # Blockquotes
    escaped = re.sub(r"(?m)^&gt;\s?(.*)$", r"<blockquote>\1</blockquote>", escaped)

    # Inline formatting: code, bold, italic, links
    escaped = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<em>\1</em>", escaped)
    escaped = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", r'<a href="\2">\1</a>', escaped)

    # Unordered list items
    lines: List[str] = escaped.split("\n")
    out_lines: List[str] = []
    in_ul: bool = False
    for line in lines:
        m_li = re.match(r"^\s*[-*]\s+(.+)$", line)
        if m_li:
            if not in_ul:
                out_lines.append("<ul>")
                in_ul = True
            out_lines.append(f"<li>{m_li.group(1)}</li>")
        else:
            if in_ul:
                out_lines.append("</ul>")
                in_ul = False
            out_lines.append(line)
    if in_ul:
        out_lines.append("</ul>")

    html_body: str = "<br/>".join(out_lines)
    html_body = re.sub(r"(</h[1-4]>|</ul>|</blockquote>)<br/>", r"\1", html_body)
    html_body = re.sub(r"<br/>(<ul>|<h[1-4]>|<blockquote>)", r"\1", html_body)

    for idx, block_html in enumerate(code_blocks):
        html_body = html_body.replace(f"@@ETHORAXCODE{idx}@@", block_html)
    return html_body


def render_markdown_to_html(md_text: str) -> str:
    # Converts standard Markdown text into styled dark-mode HTML suitable for QTextBrowser rendering
    raw_text: str = str(md_text or "")
    body_html: str = ""
    try:
        import markdown as md_lib

        body_html = md_lib.markdown(
            raw_text,
            extensions=["fenced_code", "tables", "nl2br", "sane_lists"],
        )
    except Exception:
        body_html = _fallback_markdown_to_html(raw_text)

    css: str = (
        "body { color: #f1f5f9; font-family: 'Segoe UI', system-ui, sans-serif; font-size: 13px; margin: 0; padding: 0; }"
        "p { margin: 4px 0 6px 0; }"
        "h1 { color: #38bdf8; font-size: 17px; font-weight: 700; margin: 8px 0 4px 0; }"
        "h2 { color: #38bdf8; font-size: 15px; font-weight: 700; margin: 7px 0 4px 0; }"
        "h3, h4 { color: #7dd3fc; font-size: 13px; font-weight: 700; margin: 6px 0 3px 0; }"
        "a { color: #38bdf8; text-decoration: underline; }"
        "code { background-color: #0f172a; color: #7dd3fc; font-family: monospace; font-size: 12px; padding: 1px 4px; }"
        "pre { background-color: #0b0e17; color: #e2e8f0; border: 1px solid #334155; padding: 8px 10px; "
        "font-family: monospace; font-size: 12px; white-space: pre-wrap; margin: 6px 0; }"
        "blockquote { border-left: 3px solid #38bdf8; padding-left: 8px; color: #cbd5e1; margin: 5px 0; }"
        "ul, ol { margin: 4px 0 6px 16px; padding: 0; }"
        "li { margin: 2px 0; }"
        "table { border-collapse: collapse; margin: 6px 0; width: 100%; }"
        "th { background-color: #0f172a; color: #7dd3fc; font-weight: 700; border: 1px solid #334155; padding: 4px 8px; text-align: left; }"
        "td { border: 1px solid #334155; padding: 4px 8px; }"
        "hr { border: 0; border-top: 1px solid #334155; margin: 8px 0; }"
    )
    return f"<html><head><style>{css}</style></head><body>{body_html}</body></html>"


class MarkdownBubbleView(QTextBrowser):
    # Frameless auto-sizing Markdown renderer for assistant chat bubbles with clickable external links
    def __init__(self, md_text: str, max_width: int = 510, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._max_bubble_width: int = max_width
        self.setOpenExternalLinks(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setReadOnly(True)
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.LinksAccessibleByMouse
        )
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.document().setDocumentMargin(2.0)
        self.setStyleSheet(
            """
            QTextBrowser {
                background-color: #1e2230;
                color: #f1f5f9;
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 12px;
                padding: 10px 14px;
                font-size: 13px;
            }
            """
        )
        self.setHtml(render_markdown_to_html(md_text))
        self.document().contentsChanged.connect(self._sync_height)
        self._sync_height()

    def _sync_height(self) -> None:
        # Computes snug bubble width and exact wrapped document height so no inner scrollbar ever appears
        inner_max: int = max(200, self._max_bubble_width - 30)
        doc = self.document()
        doc.setTextWidth(-1.0)
        ideal_w: float = doc.idealWidth()
        target_text_w: float = min(float(inner_max), max(120.0, ideal_w + 6.0))
        doc.setTextWidth(target_text_w)
        doc_size = doc.size()
        final_w: int = int(min(self._max_bubble_width, target_text_w + 32))
        final_h: int = max(38, int(doc_size.height()) + 24)
        self.setFixedWidth(final_w)
        self.setFixedHeight(final_h)


class ChatPromptInput(QLineEdit):
    # QLineEdit subclass that intercepts Ctrl+V clipboard images and image file URLs for VLM chat
    image_pasted: Signal = Signal(bytes, str)
    image_files_pasted: Signal = Signal(list)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.matches(QKeySequence.StandardKey.Paste):
            if self._try_handle_clipboard_image():
                return
        super().keyPressEvent(event)

    def _try_handle_clipboard_image(self) -> bool:
        clipboard = QApplication.clipboard()
        if clipboard is None:
            return False
        mime = clipboard.mimeData()
        if mime is None:
            return False

        # Check copied local image file URLs first
        if mime.hasUrls():
            img_paths: List[str] = []
            for url in mime.urls():
                if url.isLocalFile():
                    local_path: str = url.toLocalFile()
                    if Path(local_path).suffix.lower() in SUPPORTED_IMAGE_SUFFIXES:
                        img_paths.append(local_path)
            if img_paths:
                self.image_files_pasted.emit(img_paths)
                return True

        # Check raw bitmap image in clipboard (screenshots, browser copy-image)
        if mime.hasImage():
            qimg: QImage = clipboard.image()
            if not qimg.isNull():
                byte_arr: QByteArray = QByteArray()
                buf: QBuffer = QBuffer(byte_arr)
                buf.open(QIODevice.OpenModeFlag.WriteOnly)
                qimg.save(buf, "PNG")
                buf.close()
                raw_bytes: bytes = bytes(byte_arr.data())
                if raw_bytes:
                    self.image_pasted.emit(raw_bytes, "png")
                    return True
        return False


def _clear_layout(layout: QLayout) -> None:
    # Recursively deletes all child widgets and sub-layouts to prevent UI ghosting
    while layout.count() > 0:
        item = layout.takeAt(0)
        widget = item.widget()
        sub_layout = item.layout()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif sub_layout is not None:
            _clear_layout(sub_layout)


class CollapsibleMessageCard(QFrame):
    # Expandable message bubble used for system prompts and tool outputs (Requirements 4 & 5)
    def __init__(
        self,
        role_tag: str,
        summary_title: str,
        full_content: str,
        accent_color: str = "#38bdf8",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._is_expanded: bool = False
        self._summary_title: str = summary_title
        self._accent_color: str = accent_color

        self.setObjectName("collapsibleCard")
        self.setStyleSheet(
            f"""
            QFrame#collapsibleCard {{
                background-color: rgba(15, 23, 42, 0.65);
                border: 1px dashed rgba(56, 189, 248, 0.28);
                border-radius: 10px;
            }}
            """
        )

        layout: QVBoxLayout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(6)

        # Header row with sender tag and expand toggle button
        top_row: QHBoxLayout = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)

        tag_lbl: QLabel = QLabel(role_tag.upper())
        tag_lbl.setStyleSheet(
            f"background-color: rgba(56, 189, 248, 0.14); color: {accent_color}; "
            "border-radius: 4px; padding: 2px 6px; font-size: 9px; font-weight: 700; font-family: monospace;"
        )
        top_row.addWidget(tag_lbl)

        escaped_title: str = self._summary_title.replace("&", "&&")
        self.btn_toggle: QPushButton = QPushButton(f"▸ {escaped_title} (Click to expand)")
        self.btn_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle.setStyleSheet(
            """
            QPushButton {
                text-align: left;
                background: transparent;
                color: #94a3b8;
                font-size: 11px;
                font-weight: 600;
                border: none;
                padding: 0;
            }
            QPushButton:hover {
                color: #e2e8f0;
            }
            """
        )
        self.btn_toggle.clicked.connect(self._toggle_expand)
        top_row.addWidget(self.btn_toggle, 1)

        layout.addLayout(top_row)

        # Hidden detail body (default collapsed to keep chat minimal)
        self.body_lbl: QLabel = QLabel(full_content)
        self.body_lbl.setWordWrap(True)
        self.body_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body_lbl.setVisible(False)
        self.body_lbl.setStyleSheet(
            "color: #cbd5e1; font-size: 11px; font-family: monospace; "
            "background-color: rgba(2, 6, 23, 0.55); border-radius: 6px; padding: 8px; border: none;"
        )
        layout.addWidget(self.body_lbl)

    def _toggle_expand(self) -> None:
        # Toggles visibility of the full system or tool payload
        self._is_expanded = not self._is_expanded
        self.body_lbl.setVisible(self._is_expanded)
        escaped_title: str = self._summary_title.replace("&", "&&")
        if self._is_expanded:
            self.btn_toggle.setText(f"▾ {escaped_title} (Click to collapse)")
        else:
            self.btn_toggle.setText(f"▸ {escaped_title} (Click to expand)")


class ChatOverlayWindow(QWidget):
    # Emits when overlay closes
    overlay_closed: Signal = Signal()
    # Emits when exit_app command is executed
    app_exit_requested: Signal = Signal()
    # Emits when restart_app command is executed
    app_restart_requested: Signal = Signal()
    # Emits when reload_extensions command is executed
    reload_extensions_requested: Signal = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)

        # Full-screen translucent frameless window configuration
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.SubWindow
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowIcon(load_ethorax_icon())
        self.setAcceptDrops(True)

        self._is_processing: bool = False
        self._current_slm_worker: Optional[SLMFilterWorker] = None
        self._current_chat_worker: Optional[OllamaChatWorker] = None
        self._current_research_worker: Optional[DeepResearchWorker] = None
        # Pool of active QThreads to prevent premature C++ QThread destruction (Requirement 1)
        self._running_workers: Set[QThread] = set()
        self._candidate_tool_names: List[str] = []
        self._pending_user_prompt: Optional[str] = None
        self._pending_images: List[Dict[str, Any]] = []
        self._inline_status_widget: Optional[QFrame] = None
        self._active_request_model: str = ""
        self._tool_call_depth: int = 0
        self._executed_tools_in_turn: Set[str] = set()

        # Remote Mesh machine control state ("local" or paired peer node_id)
        self._target_machine_id: str = "local"
        self._target_machine_name: str = mesh_manager.get_node_identity()[1]
        self._remote_state: Optional[Dict[str, Any]] = None
        self._current_remote_slm_worker: Optional[MeshRpcWorker] = None

        # Debounce timer for SLM real-time speculative filtering
        self.slm_debounce_timer: QTimer = QTimer(self)
        self.slm_debounce_timer.setSingleShot(True)
        self.slm_debounce_timer.timeout.connect(self._trigger_slm_filter)

        self._init_ui()
        self._apply_theme_styles()
        self._load_initial_session()
        self._update_tool_pills([])
        self._refresh_machine_dropdown()
        self._fetch_available_ollama_models()
        self.on_searxng_status_changed(searxng_manager.is_available(), searxng_manager.get_active_url())

        # Subscribe to live settings, theme, and Mesh peer/session updates
        settings_notifier.all_settings_reloaded.connect(self._on_settings_saved)
        mesh_manager.peers_updated.connect(self._refresh_machine_dropdown)
        mesh_manager.remote_sessions_changed.connect(self._on_remote_sessions_changed)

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
            self._running_workers.discard(worker)
            try:
                worker.deleteLater()
            except RuntimeError:
                logger.debug("Worker C++ object was already deleted during cleanup.")

        worker.finished.connect(_cleanup)

    def _init_ui(self) -> None:
        # Outer fullscreen backdrop layout
        outer_layout: QVBoxLayout = QVBoxLayout(self)
        outer_layout.setContentsMargins(40, 40, 40, 40)
        outer_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # Central 3-Pane glassmorphic container card
        self.card_container: QFrame = QFrame(self)
        self.card_container.setObjectName("cardContainer")
        self.card_container.setFixedSize(1180, 700)

        # Subtle dark shadow effect
        shadow: QGraphicsDropShadowEffect = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(42)
        shadow.setColor(QColor(0, 0, 0, 195))
        shadow.setOffset(0, 10)
        self.card_container.setGraphicsEffect(shadow)

        # Horizontal 3-pane layout
        card_layout: QHBoxLayout = QHBoxLayout(self.card_container)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        # Left Pane: Session History
        self.left_pane: QWidget = self._build_left_pane()
        card_layout.addWidget(self.left_pane, 2)

        # Divider line 1
        div1: QFrame = QFrame()
        div1.setFrameShape(QFrame.Shape.VLine)
        div1.setStyleSheet("color: rgba(255, 255, 255, 0.08);")
        card_layout.addWidget(div1)

        # Center Pane: Transcript & Input
        self.center_pane: QWidget = self._build_center_pane()
        card_layout.addWidget(self.center_pane, 5)

        # Divider line 2
        div2: QFrame = QFrame()
        div2.setFrameShape(QFrame.Shape.VLine)
        div2.setStyleSheet("color: rgba(255, 255, 255, 0.08);")
        card_layout.addWidget(div2)

        # Right Pane: Speculative SLM Tools
        self.right_pane: QWidget = self._build_right_pane()
        card_layout.addWidget(self.right_pane, 2)

        outer_layout.addWidget(self.card_container)

    def _configure_transparent_scroll_area(self, scroll: QScrollArea) -> None:
        # Ensures QScrollArea and its viewport never render a white default background
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setAutoFillBackground(False)
        viewport: QWidget = scroll.viewport()
        viewport.setAutoFillBackground(False)
        viewport.setStyleSheet("background: transparent; background-color: transparent; border: none;")
        scroll.setStyleSheet(
            "QScrollArea { background: transparent; background-color: transparent; border: none; }\n"
            + MODERN_SCROLLBAR_QSS
        )

    def _apply_theme_styles(self) -> None:
        # Dynamically styles the 3-pane container according to the active theme pack (Requirement 21)
        theme: Dict[str, Any] = theme_manager.get_active_theme()
        colors: Dict[str, str] = theme.get("colors", {})
        bg_primary: str = colors.get("bg_primary", "rgba(15, 18, 26, 0.94)")
        border_col: str = colors.get("border", "rgba(255, 255, 255, 0.12)")
        accent_col: str = colors.get("accent", "#38bdf8")

        self.card_container.setStyleSheet(
            f"""
            QFrame#cardContainer {{
                background-color: {bg_primary};
                border: 1px solid {border_col};
                border-radius: 16px;
            }}
            QWidget#leftPane, QWidget#centerPane, QWidget#rightPane,
            QWidget#sessionListWidget, QWidget#transcriptContainer, QWidget#toolsWidget {{
                background: transparent;
                background-color: transparent;
            }}
            QLabel {{
                background: transparent;
                border: none;
            }}
            {MODERN_SCROLLBAR_QSS}
            """
        )
        self.btn_new_chat.setStyleSheet(
            f"""
            QPushButton {{
                background-color: rgba(56, 189, 248, 0.15);
                color: {accent_col};
                border: 1px solid rgba(56, 189, 248, 0.32);
                border-radius: 8px;
                padding: 8px 12px;
                font-weight: 600;
                font-size: 13px;
            }}
            QPushButton:hover {{
                background-color: rgba(56, 189, 248, 0.25);
            }}
            """
        )

    def _build_left_pane(self) -> QWidget:
        # Constructs the Left Pane for conversation session history with Rename/Delete & Brand Logo
        pane: QWidget = QWidget()
        pane.setObjectName("leftPane")
        layout: QVBoxLayout = QVBoxLayout(pane)
        layout.setContentsMargins(14, 18, 14, 14)
        layout.setSpacing(10)

        header_lbl: QLabel = QLabel("Sessions")
        header_lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #94a3b8; letter-spacing: 0.4px;")
        layout.addWidget(header_lbl)

        # New Chat Button
        self.btn_new_chat: QPushButton = QPushButton("+ New Chat")
        self.btn_new_chat.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_new_chat.clicked.connect(self._create_new_session)
        layout.addWidget(self.btn_new_chat)

        # Scrollable session items with modern vertical-only scrollbar (Requirement 2)
        self.session_scroll: QScrollArea = QScrollArea()
        self._configure_transparent_scroll_area(self.session_scroll)

        self.session_list_widget: QWidget = QWidget()
        self.session_list_widget.setObjectName("sessionListWidget")
        self.session_list_widget.setAutoFillBackground(False)
        self.session_list_widget.setStyleSheet("background: transparent; background-color: transparent;")
        self.session_list_layout: QVBoxLayout = QVBoxLayout(self.session_list_widget)
        self.session_list_layout.setContentsMargins(0, 0, 4, 0)
        self.session_list_layout.setSpacing(5)
        self.session_list_layout.addStretch()

        self.session_scroll.setWidget(self.session_list_widget)
        layout.addWidget(self.session_scroll, 1)

        # Left pane footer: ethorax_wordmark_logo.svg + Dynamic Version from constants.json
        footer_box: QFrame = QFrame()
        footer_box.setObjectName("leftFooterBox")
        footer_box.setStyleSheet(
            "QFrame#leftFooterBox { border-top: 1px solid rgba(255, 255, 255, 0.08); padding-top: 8px; background: transparent; }"
        )
        footer_layout: QHBoxLayout = QHBoxLayout(footer_box)
        footer_layout.setContentsMargins(2, 6, 2, 2)
        footer_layout.setSpacing(8)

        # Load official ethorax_wordmark_logo.svg brand wordmark
        logo_lbl: QLabel = QLabel()
        scaled_pix: QPixmap = load_svg_pixmap(ETHORAX_WORDMARK_SVG, height=18)
        if not scaled_pix.isNull():
            logo_lbl.setPixmap(scaled_pix)
        else:
            logo_lbl.setText("ETHORAX")
            logo_lbl.setStyleSheet("color: #f8fafc; font-weight: 800; font-size: 11px;")
        footer_layout.addWidget(logo_lbl)

        meta: Dict[str, Any] = get_app_metadata()
        version_str: str = str(meta.get("version", "1.0.0"))
        self.version_lbl: QLabel = QLabel(f"v{version_str}")
        self.version_lbl.setStyleSheet("color: #64748b; font-size: 11px; font-weight: 600; font-family: monospace;")
        footer_layout.addWidget(self.version_lbl)
        footer_layout.addStretch()

        platform_tag: QLabel = QLabel("Win32" if sys.platform == "win32" else "Linux")
        platform_tag.setStyleSheet("color: #475569; font-size: 10px; font-family: monospace;")
        footer_layout.addWidget(platform_tag)

        layout.addWidget(footer_box)

        return pane

    def _build_center_pane(self) -> QWidget:
        # Constructs the Center Pane for chat transcript and command input (Requirement 4, 6, 11)
        pane: QWidget = QWidget()
        pane.setObjectName("centerPane")
        layout: QVBoxLayout = QVBoxLayout(pane)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(10)

        # Header bar with session title and quick-pick LLM/SLM model selector dropdown
        header_box: QHBoxLayout = QHBoxLayout()
        header_box.setSpacing(8)

        self.lbl_session_title: QLabel = QLabel("Active Session")
        self.lbl_session_title.setStyleSheet("font-size: 15px; font-weight: 700; color: #f8fafc;")
        header_box.addWidget(self.lbl_session_title)
        header_box.addStretch()

        model_tag_lbl: QLabel = QLabel("Model:")
        model_tag_lbl.setStyleSheet("color: #94a3b8; font-size: 11px; font-weight: 600;")
        header_box.addWidget(model_tag_lbl)

        self.combo_main_model: QComboBox = QComboBox()
        self.combo_main_model.setCursor(Qt.CursorShape.PointingHandCursor)
        self.combo_main_model.setToolTip("Quick-pick active LLM/SLM model (updates settings.json)")
        self.combo_main_model.setMinimumWidth(155)
        self.combo_main_model.addItems([
            "qwen3:8b",
            "phi4-mini:latest",
            "allenporter/xlam:1b",
            "llama3.2:latest",
            "mistral:latest",
            "deepseek-r1:8b",
            "qwen2.5:0.5b",
            "smollm2:1.7b",
        ])
        self.combo_main_model.setStyleSheet(
            """
            QComboBox {
                background-color: rgba(14, 165, 233, 0.15);
                color: #38bdf8;
                border: 1px solid rgba(56, 189, 248, 0.32);
                border-radius: 6px;
                padding: 3px 10px;
                font-size: 11px;
                font-weight: 700;
                font-family: monospace;
            }
            QComboBox:hover {
                background-color: rgba(14, 165, 233, 0.24);
                border: 1px solid #38bdf8;
            }
            QComboBox::drop-down {
                border: none;
                width: 18px;
            }
            QComboBox QAbstractItemView {
                background-color: #0f131d;
                color: #f8fafc;
                selection-background-color: #0284c7;
                selection-color: #ffffff;
                border: 1px solid rgba(56, 189, 248, 0.35);
                border-radius: 6px;
                padding: 4px;
                font-family: monospace;
                font-size: 11px;
            }
            """
        )
        self.combo_main_model.currentTextChanged.connect(self._on_main_model_combo_changed)
        header_box.addWidget(self.combo_main_model)

        self.btn_settings_quick: QPushButton = QPushButton("Settings")
        self.btn_settings_quick.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_settings_quick.setStyleSheet(
            "QPushButton { background: rgba(255, 255, 255, 0.08); color: #cbd5e1; "
            "border-radius: 6px; padding: 4px 10px; font-size: 11px; border: none; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 0.15); color: #ffffff; }"
        )
        self.btn_settings_quick.clicked.connect(lambda: self._open_settings_dialog("general"))
        header_box.addWidget(self.btn_settings_quick)

        layout.addLayout(header_box)

        # Transcript Scroll Area with sleek vertical-only scrollbar (Requirement 2 & 4: no top redundant accordion)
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

        # Pending Image Attachments Strip (shown above input box when images are attached/pasted/dropped)
        self.pending_images_bar: QFrame = QFrame()
        self.pending_images_bar.setObjectName("pendingImagesBar")
        self.pending_images_bar.setVisible(False)
        self.pending_images_bar.setStyleSheet(
            """
            QFrame#pendingImagesBar {
                background-color: rgba(15, 23, 42, 0.85);
                border: 1px solid rgba(56, 189, 248, 0.35);
                border-radius: 9px;
            }
            """
        )
        self.pending_images_layout: QHBoxLayout = QHBoxLayout(self.pending_images_bar)
        self.pending_images_layout.setContentsMargins(8, 6, 8, 6)
        self.pending_images_layout.setSpacing(8)
        layout.addWidget(self.pending_images_bar)

        # Input Row: Image Attach + Deep Research Toggle (when SearXNG active) + Prompt Box + Run Button
        input_box: QHBoxLayout = QHBoxLayout()
        input_box.setSpacing(8)

        self.btn_attach_image: QPushButton = QPushButton("🖼")
        self.btn_attach_image.setFixedSize(42, 44)
        self.btn_attach_image.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_attach_image.setToolTip("Attach image (or paste with Ctrl+V / drag-and-drop). Requires VLM in Settings.")
        self.btn_attach_image.setStyleSheet(
            """
            QPushButton {
                background-color: #161b29;
                color: #cbd5e1;
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 10px;
                font-size: 16px;
            }
            QPushButton:hover {
                background-color: rgba(56, 189, 248, 0.18);
                border: 1px solid #38bdf8;
                color: #ffffff;
            }
            """
        )
        self.btn_attach_image.clicked.connect(self._open_image_file_dialog)
        input_box.addWidget(self.btn_attach_image)

        self.btn_deep_research: QPushButton = QPushButton("🔬")
        self.btn_deep_research.setCheckable(True)
        self.btn_deep_research.setVisible(False)
        self.btn_deep_research.setFixedSize(42, 44)
        self.btn_deep_research.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_deep_research.setToolTip("Toggle Deep Research mode (SearXNG multi-step web research)")
        self.btn_deep_research.setStyleSheet(
            """
            QPushButton {
                background-color: #161b29;
                color: #94a3b8;
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 10px;
                font-size: 16px;
            }
            QPushButton:hover {
                border: 1px solid #38bdf8;
                color: #e2e8f0;
            }
            QPushButton:checked {
                background-color: rgba(14, 165, 233, 0.28);
                border: 1.5px solid #38bdf8;
                color: #38bdf8;
            }
            """
        )
        self.btn_deep_research.toggled.connect(self._on_deep_research_toggled)
        input_box.addWidget(self.btn_deep_research)

        self.input_field: ChatPromptInput = ChatPromptInput()
        self.input_field.setPlaceholderText("Ask AI, paste/drop an image, or type a command...")
        self.input_field.setStyleSheet(
            """
            QLineEdit {
                background-color: #0b0d14;
                border: 1px solid rgba(255, 255, 255, 0.18);
                border-radius: 10px;
                padding: 12px 16px;
                color: #f8fafc;
                font-size: 14px;
            }
            QLineEdit:focus {
                border: 1px solid #38bdf8;
                background-color: #0f121d;
            }
            """
        )
        self.input_field.textChanged.connect(self._on_input_text_changed)
        self.input_field.returnPressed.connect(self._on_user_submit)
        self.input_field.image_pasted.connect(self._on_clipboard_image_pasted)
        self.input_field.image_files_pasted.connect(self._add_image_files)
        input_box.addWidget(self.input_field, 1)

        self.btn_send: QPushButton = QPushButton("Run")
        self.btn_send.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_send.setStyleSheet(
            """
            QPushButton {
                background-color: #0284c7;
                color: #ffffff;
                border-radius: 10px;
                padding: 12px 20px;
                font-size: 14px;
                font-weight: 600;
                border: none;
            }
            QPushButton:hover {
                background-color: #0369a1;
            }
            QPushButton:disabled {
                background-color: #334155;
                color: #94a3b8;
            }
            """
        )
        self.btn_send.clicked.connect(self._on_user_submit)
        input_box.addWidget(self.btn_send)

        layout.addLayout(input_box)

        return pane

    def _build_right_pane(self) -> QWidget:
        # Constructs the Right Pane displaying compact speculative SLM tools & status (Requirements 2 & 10)
        pane: QWidget = QWidget()
        pane.setObjectName("rightPane")
        layout: QVBoxLayout = QVBoxLayout(pane)
        layout.setContentsMargins(14, 18, 14, 14)
        layout.setSpacing(8)

        header_row: QHBoxLayout = QHBoxLayout()
        header_lbl: QLabel = QLabel("SLM Candidate Tools")
        header_lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #94a3b8;")
        header_row.addWidget(header_lbl)
        header_row.addStretch()

        self.lbl_tools_count: QLabel = QLabel("0/0")
        self.lbl_tools_count.setStyleSheet(
            "color: #38bdf8; font-size: 10px; font-family: monospace; font-weight: 700;"
        )
        header_row.addWidget(self.lbl_tools_count)
        layout.addLayout(header_row)

        self.lbl_slm_model_info: QLabel = QLabel(f"Speculative: {get_configured_slm_model()}")
        self.lbl_slm_model_info.setStyleSheet("font-size: 10px; color: #64748b; font-family: monospace;")
        layout.addWidget(self.lbl_slm_model_info)

        # Scrollable compact tool list without horizontal scrollbar (Requirement 2 & 10)
        self.tools_scroll: QScrollArea = QScrollArea()
        self._configure_transparent_scroll_area(self.tools_scroll)

        self.tools_widget: QWidget = QWidget()
        self.tools_widget.setObjectName("toolsWidget")
        self.tools_widget.setAutoFillBackground(False)
        self.tools_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.tools_widget.setStyleSheet("background: transparent; background-color: transparent;")
        self.tools_layout: QVBoxLayout = QVBoxLayout(self.tools_widget)
        self.tools_layout.setContentsMargins(0, 0, 2, 0)
        self.tools_layout.setSpacing(4)

        self.tools_scroll.setWidget(self.tools_widget)
        layout.addWidget(self.tools_scroll, 1)

        # Right pane footer: SLM & LLM VRAM Status
        slm_footer_box: QFrame = QFrame()
        slm_footer_box.setObjectName("slmFooterBox")
        slm_footer_box.setStyleSheet(
            "QFrame#slmFooterBox { border-top: 1px solid rgba(255, 255, 255, 0.08); padding-top: 8px; background: transparent; }"
        )
        slm_footer_layout: QVBoxLayout = QVBoxLayout(slm_footer_box)
        slm_footer_layout.setContentsMargins(2, 4, 2, 2)
        slm_footer_layout.setSpacing(3)

        status_row: QHBoxLayout = QHBoxLayout()
        status_row.setSpacing(6)

        self.slm_status_dot: QLabel = QLabel("●")
        self.slm_status_dot.setStyleSheet("color: #10b981; font-size: 10px;")
        status_row.addWidget(self.slm_status_dot)

        self.lbl_slm_status: QLabel = QLabel("SLM Status: Ready")
        self.lbl_slm_status.setStyleSheet("color: #cbd5e1; font-size: 11px; font-weight: 600;")
        status_row.addWidget(self.lbl_slm_status)
        status_row.addStretch()

        slm_footer_layout.addLayout(status_row)

        self.lbl_slm_keepalive: QLabel = QLabel("SLM + LLM Kept Alive: 10m VRAM")
        self.lbl_slm_keepalive.setStyleSheet("color: #64748b; font-size: 10px; font-family: monospace;")
        slm_footer_layout.addWidget(self.lbl_slm_keepalive)

        layout.addWidget(slm_footer_box)

        # Divider between SLM Status and Peer-to-Peer Mesh Machine Controller
        mesh_divider: QFrame = QFrame()
        mesh_divider.setFrameShape(QFrame.Shape.HLine)
        mesh_divider.setFixedHeight(1)
        mesh_divider.setStyleSheet("background-color: rgba(255, 255, 255, 0.10); border: none;")
        layout.addWidget(mesh_divider)

        # High-visibility Machine Controller Card (emerald green for Local, bold sky-blue alert card for Remote)
        self.mesh_ctrl_box: QFrame = QFrame()
        self.mesh_ctrl_box.setObjectName("meshControlBox")
        self.mesh_ctrl_box.setStyleSheet(
            """
            QFrame#meshControlBox {
                background-color: rgba(16, 185, 129, 0.11);
                border: 1.5px solid rgba(16, 185, 129, 0.45);
                border-radius: 10px;
            }
            """
        )
        mesh_ctrl_layout: QVBoxLayout = QVBoxLayout(self.mesh_ctrl_box)
        mesh_ctrl_layout.setContentsMargins(10, 10, 10, 10)
        mesh_ctrl_layout.setSpacing(8)

        mesh_hdr_row: QHBoxLayout = QHBoxLayout()
        mesh_hdr_row.setContentsMargins(0, 0, 0, 0)
        mesh_hdr_row.setSpacing(8)

        self.lbl_machine_icon: QLabel = QLabel("🖥️")
        self.lbl_machine_icon.setFixedSize(28, 28)
        self.lbl_machine_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_machine_icon.setStyleSheet(
            "font-size: 18px; background-color: rgba(16, 185, 129, 0.22); "
            "border: 1px solid rgba(16, 185, 129, 0.45); border-radius: 7px;"
        )
        mesh_hdr_row.addWidget(self.lbl_machine_icon)

        machine_text_col: QVBoxLayout = QVBoxLayout()
        machine_text_col.setContentsMargins(0, 0, 0, 0)
        machine_text_col.setSpacing(1)

        self.lbl_machine_mode_tag: QLabel = QLabel("LOCAL MACHINE")
        self.lbl_machine_mode_tag.setStyleSheet(
            "color: #34d399; font-size: 10px; font-weight: 800; letter-spacing: 0.9px; background: transparent;"
        )
        machine_text_col.addWidget(self.lbl_machine_mode_tag)

        self.lbl_machine_status: QLabel = QLabel("● Local")
        self.lbl_machine_status.setWordWrap(True)
        self.lbl_machine_status.setStyleSheet(
            "color: #ecfdf5; font-size: 14px; font-weight: 800; background: transparent;"
        )
        machine_text_col.addWidget(self.lbl_machine_status)

        mesh_hdr_row.addLayout(machine_text_col, 1)

        btn_refresh_peers: QPushButton = QPushButton("↻")
        btn_refresh_peers.setFixedSize(26, 26)
        btn_refresh_peers.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_refresh_peers.setToolTip("Scan LAN & refresh paired Mesh machines")
        btn_refresh_peers.setStyleSheet(
            "QPushButton { background: rgba(255, 255, 255, 0.08); color: #cbd5e1; border: none; border-radius: 6px; font-size: 14px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(56, 189, 248, 0.26); color: #ffffff; }"
        )
        btn_refresh_peers.clicked.connect(self._on_refresh_mesh_peers_clicked)
        mesh_hdr_row.addWidget(btn_refresh_peers, 0, Qt.AlignmentFlag.AlignTop)
        mesh_ctrl_layout.addLayout(mesh_hdr_row)

        self.combo_target_machine: QComboBox = QComboBox()
        self.combo_target_machine.setCursor(Qt.CursorShape.PointingHandCursor)
        self.combo_target_machine.setToolTip("Select Local or a paired remote Ethorax machine to control")
        self.combo_target_machine.setStyleSheet(
            """
            QComboBox {
                background-color: #0b0d14;
                color: #f8fafc;
                border: 1.5px solid rgba(16, 185, 129, 0.45);
                border-radius: 7px;
                padding: 6px 10px;
                font-size: 12px;
                font-weight: 700;
                font-family: monospace;
            }
            QComboBox:hover, QComboBox:focus {
                border: 1.5px solid #38bdf8;
            }
            QComboBox::drop-down {
                border: none;
                width: 20px;
            }
            QComboBox QAbstractItemView {
                background-color: #0b0d14;
                color: #f8fafc;
                selection-background-color: #0284c7;
                selection-color: #ffffff;
                border: 1px solid rgba(56, 189, 248, 0.35);
                border-radius: 6px;
                padding: 4px;
                font-family: monospace;
                font-size: 12px;
            }
            """
        )
        self.combo_target_machine.currentIndexChanged.connect(self._on_target_machine_changed)
        mesh_ctrl_layout.addWidget(self.combo_target_machine)

        self.btn_card_back_local: QPushButton = QPushButton("↩ Return to Local Machine")
        self.btn_card_back_local.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_card_back_local.setVisible(False)
        self.btn_card_back_local.setStyleSheet(
            "QPushButton { background-color: rgba(16, 185, 129, 0.22); color: #6ee7b7; "
            "border: 1px solid rgba(52, 211, 153, 0.65); border-radius: 7px; "
            "padding: 6px 10px; font-size: 11px; font-weight: 800; }"
            "QPushButton:hover { background-color: rgba(16, 185, 129, 0.38); color: #ffffff; }"
        )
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
        current_text: str = self.combo_main_model.currentText()
        self.combo_main_model.blockSignals(True)
        for m_name in models:
            clean_m: str = str(m_name).strip()
            if clean_m and self.combo_main_model.findText(clean_m) == -1:
                self.combo_main_model.addItem(clean_m)
        if current_text:
            self.combo_main_model.setCurrentText(current_text)
        self.combo_main_model.blockSignals(False)

    def _load_initial_session(self) -> None:
        # Loads the most recent chat session or creates a fresh one with guaranteed session ID
        settings: Dict[str, Any] = load_settings()
        self._sync_main_model_combo(get_configured_main_model(settings))
        self.lbl_slm_model_info.setText(f"Speculative: {get_configured_slm_model(settings)}")

        if settings.get("new_chat_on_open", False):
            self._create_new_session()
        else:
            session_data: Dict[str, Any] = chat_session_manager.get_or_create_active_session()
            self._render_transcript(session_data)

        self._refresh_session_list()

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
        self.lbl_slm_model_info.setText(f"Speculative: {get_configured_slm_model(settings)}")
        session_data: Dict[str, Any] = chat_session_manager.get_or_create_active_session()
        logger.debug(
            f"Refreshed local Chat GUI view (session='{session_data.get('id', '')}', "
            f"messages={len(session_data.get('messages', []))})"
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
        # Summons the Chat GUI on the monitor containing the mouse cursor and refreshes sessions/transcript
        settings: Dict[str, Any] = load_settings()
        created_fresh: bool = False
        if settings.get("new_chat_on_open", False) and not self.isVisible() and self._target_machine_id == "local":
            logger.info("new_chat_on_open is enabled; starting fresh chat session on summon.")
            self._sync_main_model_combo(get_configured_main_model(settings))
            self.lbl_slm_model_info.setText(f"Speculative: {get_configured_slm_model(settings)}")
            self._create_new_session()
            self._refresh_machine_dropdown()
            created_fresh = True

        if not created_fresh:
            self.refresh_active_view()

        fit_overlay_to_cursor_screen(self)
        self.show()
        self.raise_()
        self.activateWindow()
        self.input_field.setFocus()

        # If handed off a freeform prompt from Quick Launch, submit immediately (Requirement 12)
        if initial_prompt and initial_prompt.strip():
            self.input_field.setText(initial_prompt.strip())
            QTimer.singleShot(80, self._on_user_submit)

    def bring_to_front(self) -> None:
        # Callback used when user clicks a KDE Neon notification card
        self.refresh_active_view()
        fit_overlay_to_cursor_screen(self)
        self.show()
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
        # High-clarity color/icon cues: Emerald Green for Local; Bold Sky-Blue Banner + Card for Remote
        if not self._is_remote_mode():
            local_name: str = mesh_manager.get_node_identity()[1]
            self.mesh_ctrl_box.setStyleSheet(
                """
                QFrame#meshControlBox {
                    background-color: rgba(16, 185, 129, 0.11);
                    border: 1.5px solid rgba(16, 185, 129, 0.45);
                    border-radius: 10px;
                }
                """
            )
            self.lbl_machine_icon.setText("🖥️")
            self.lbl_machine_icon.setStyleSheet(
                "font-size: 18px; background-color: rgba(16, 185, 129, 0.22); "
                "border: 1px solid rgba(16, 185, 129, 0.45); border-radius: 7px;"
            )
            self.lbl_machine_mode_tag.setText("LOCAL MACHINE")
            self.lbl_machine_mode_tag.setStyleSheet(
                "color: #34d399; font-size: 10px; font-weight: 800; letter-spacing: 0.9px; background: transparent;"
            )
            self.lbl_machine_status.setText(f"● {local_name}")
            self.lbl_machine_status.setStyleSheet(
                "color: #ecfdf5; font-size: 14px; font-weight: 800; background: transparent;"
            )
            self.btn_card_back_local.setVisible(False)
            self.combo_target_machine.setStyleSheet(
                """
                QComboBox {
                    background-color: #0b0d14;
                    color: #f8fafc;
                    border: 1.5px solid rgba(16, 185, 129, 0.45);
                    border-radius: 7px;
                    padding: 6px 10px;
                    font-size: 12px;
                    font-weight: 700;
                    font-family: monospace;
                }
                QComboBox:hover, QComboBox:focus { border: 1.5px solid #34d399; }
                QComboBox::drop-down { border: none; width: 20px; }
                QComboBox QAbstractItemView {
                    background-color: #0b0d14; color: #f8fafc;
                    selection-background-color: #0284c7; selection-color: #ffffff;
                    border: 1px solid rgba(56, 189, 248, 0.35); border-radius: 6px;
                    padding: 4px; font-family: monospace; font-size: 12px;
                }
                """
            )

            self.input_field.setPlaceholderText("Ask AI or type a command...")
        else:
            suffix: str = f" · {status_suffix}" if status_suffix else ""
            is_offline: bool = status_suffix.lower() == "offline"
            border_col: str = "#f59e0b" if is_offline else "#38bdf8"
            bg_tint: str = "rgba(245, 158, 11, 0.18)" if is_offline else "rgba(14, 165, 233, 0.22)"
            tag_col: str = "#fcd34d" if is_offline else "#7dd3fc"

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
                f"font-size: 18px; background-color: rgba(14, 165, 233, 0.30); "
                f"border: 1px solid {border_col}; border-radius: 7px;"
            )
            self.lbl_machine_mode_tag.setText("⚡ CONTROLLING REMOTE")
            self.lbl_machine_mode_tag.setStyleSheet(
                f"color: {tag_col}; font-size: 10px; font-weight: 800; letter-spacing: 0.9px; background: transparent;"
            )
            self.lbl_machine_status.setText(f"● {self._target_machine_name}{suffix}")
            self.lbl_machine_status.setStyleSheet(
                "color: #ffffff; font-size: 14px; font-weight: 800; background: transparent;"
            )
            self.btn_card_back_local.setVisible(True)
            self.combo_target_machine.setStyleSheet(
                f"""
                QComboBox {{
                    background-color: #081224;
                    color: #e0f2fe;
                    border: 1.5px solid {border_col};
                    border-radius: 7px;
                    padding: 6px 10px;
                    font-size: 12px;
                    font-weight: 700;
                    font-family: monospace;
                }}
                QComboBox:hover, QComboBox:focus {{ border: 2px solid #7dd3fc; }}
                QComboBox::drop-down {{ border: none; width: 20px; }}
                QComboBox QAbstractItemView {{
                    background-color: #0b0d14; color: #f8fafc;
                    selection-background-color: #0284c7; selection-color: #ffffff;
                    border: 1px solid rgba(56, 189, 248, 0.45); border-radius: 6px;
                    padding: 4px; font-family: monospace; font-size: 12px;
                }}
                """
            )
            self.input_field.setPlaceholderText(f"Remote command for {self._target_machine_name}...")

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
            self._update_machine_status_label()
            self._load_initial_session()
            self.on_searxng_status_changed(searxng_manager.is_available(), searxng_manager.get_active_url())
            return

        # Switching to a remote paired machine
        peers: List[Dict[str, Any]] = mesh_manager.get_paired_peers()
        matched_peer: Optional[Dict[str, Any]] = next((p for p in peers if p["node_id"] == selected_id), None)
        self._target_machine_id = selected_id
        self._target_machine_name = (
            str(matched_peer["display_name"]) if matched_peer else selected_id[:8]
        )
        self._clear_pending_images()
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
        remote_slm: str = str(resp.get("slm_model", "")).strip() or get_configured_slm_model()
        self._sync_main_model_combo(remote_main)
        self.lbl_slm_model_info.setText(f"Remote SLM: {remote_slm}")

        active_sess: Dict[str, Any] = dict(resp.get("active_session", {}))
        self._render_transcript(active_sess)
        self._refresh_session_list()
        self._update_tool_pills([])

    def _refresh_session_list(self) -> None:
        # Clears and re-populates the Left Pane session list for Local OR Remote machine
        _clear_layout(self.session_list_layout)

        if self._is_remote_mode() and self._remote_state is not None:
            sessions: List[Dict[str, Any]] = list(self._remote_state.get("sessions", []))
            active_id: Optional[str] = str(self._remote_state.get("active_session", {}).get("id", ""))
        else:
            sessions = chat_session_manager.list_sessions()
            active_id = chat_session_manager.active_session_id

        for session in sessions:
            s_id: str = session["id"]
            s_title: str = session.get("title", "Conversation")
            is_active: bool = (s_id == active_id)

            row_frame: QFrame = QFrame()
            row_frame.setObjectName("sessionRowFrame")
            if is_active:
                row_frame.setStyleSheet(
                    "QFrame#sessionRowFrame { background-color: rgba(30, 41, 59, 0.85); "
                    "border: 1px solid rgba(56, 189, 248, 0.35); border-radius: 7px; }"
                )
            else:
                row_frame.setStyleSheet(
                    "QFrame#sessionRowFrame { background-color: transparent; border: 1px solid transparent; border-radius: 7px; }"
                    "QFrame#sessionRowFrame:hover { background-color: rgba(255, 255, 255, 0.05); }"
                )

            row_layout: QHBoxLayout = QHBoxLayout(row_frame)
            row_layout.setContentsMargins(6, 4, 4, 4)
            row_layout.setSpacing(4)

            btn_select: QPushButton = QPushButton(s_title)
            btn_select.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_select.setToolTip(s_title)
            if is_active:
                btn_select.setStyleSheet(
                    "QPushButton { text-align: left; background: transparent; color: #38bdf8; "
                    "font-size: 12px; font-weight: 700; border: none; padding: 2px 4px; }"
                )
            else:
                btn_select.setStyleSheet(
                    "QPushButton { text-align: left; background: transparent; color: #94a3b8; "
                    "font-size: 12px; border: none; padding: 2px 4px; }"
                    "QPushButton:hover { color: #f1f5f9; }"
                )
            btn_select.clicked.connect(lambda checked=False, target_id=s_id: self._switch_session(target_id))
            row_layout.addWidget(btn_select, 1)

            # Rename session button (Requirement 16)
            btn_rename: QPushButton = QPushButton("✎")
            btn_rename.setFixedSize(22, 22)
            btn_rename.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_rename.setToolTip("Rename Session")
            btn_rename.setStyleSheet(
                "QPushButton { background: transparent; color: #64748b; border: none; border-radius: 4px; font-size: 11px; }"
                "QPushButton:hover { background: rgba(56, 189, 248, 0.18); color: #38bdf8; }"
            )
            btn_rename.clicked.connect(
                lambda checked=False, target_id=s_id, cur_title=s_title: self._prompt_rename_session(target_id, cur_title)
            )
            row_layout.addWidget(btn_rename)

            # Delete session button (Requirement 16)
            btn_delete: QPushButton = QPushButton("✕")
            btn_delete.setFixedSize(22, 22)
            btn_delete.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_delete.setToolTip("Delete Session")
            btn_delete.setStyleSheet(
                "QPushButton { background: transparent; color: #64748b; border: none; border-radius: 4px; font-size: 11px; }"
                "QPushButton:hover { background: rgba(239, 68, 68, 0.2); color: #ef4444; }"
            )
            btn_delete.clicked.connect(lambda checked=False, target_id=s_id: self._delete_session(target_id))
            row_layout.addWidget(btn_delete)

            self.session_list_layout.addWidget(row_frame)

        self.session_list_layout.addStretch()

    def _prompt_rename_session(self, session_id: str, current_title: str) -> None:
        # Uses Quick Launch FIFO custom dialog to rename a Local or Remote chat session cleanly
        def _apply_rename(new_title: str) -> None:
            cleaned: str = new_title.strip()
            if not cleaned:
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

        quick_launch.enqueue_dialog(
            title=f"Rename '{current_title}'",
            choices=[current_title],
            callback=_apply_rename,
            placeholder="Enter new session title and press Enter...",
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
            self._render_transcript(session_data)
            self._refresh_session_list()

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
        self._render_transcript(new_data)
        self._refresh_session_list()
        self.input_field.clear()
        self.input_field.setFocus()

    def _render_transcript(self, session_data: Dict[str, Any]) -> None:
        # Recursively clears previous widgets and renders clean messages in the Center Pane
        self.lbl_session_title.setText(session_data.get("title", "Conversation"))
        self._inline_status_widget = None

        # Thoroughly purge all previous message bubble layouts and widgets
        _clear_layout(self.transcript_layout)
        self.transcript_layout.addStretch()

        session_default_model: str = str(session_data.get("model", ""))
        messages: List[Dict[str, Any]] = session_data.get("messages", [])
        for msg in messages:
            role: str = msg.get("role", "")
            content: str = msg.get("content", "")
            tool_name: str = msg.get("name", "")
            msg_model: str = str(msg.get("model", session_default_model))
            msg_image_paths: List[str] = list(msg.get("image_paths", []) or [])
            if role == "assistant" and not str(content).strip() and msg.get("tool_calls"):
                continue
            if role in ("user", "assistant", "system", "tool"):
                self._add_message_bubble(
                    role,
                    content,
                    tool_name=tool_name,
                    model_name=msg_model,
                    image_paths=msg_image_paths,
                )

        self._scroll_transcript_to_bottom()

    def _scroll_transcript_to_bottom(self) -> None:
        # Smooth auto-scroll to the bottom of the transcript
        QTimer.singleShot(
            50,
            lambda: self.transcript_scroll.verticalScrollBar().setValue(
                self.transcript_scroll.verticalScrollBar().maximum()
            ),
        )

    def _set_inline_processing_status(self, status_text: str) -> None:
        # Renders or updates the Gemini-Web-style inline processing status inside the chat stream (Requirement 6)
        if not status_text.strip():
            if self._inline_status_widget is not None:
                self._inline_status_widget.setParent(None)
                self._inline_status_widget.deleteLater()
                self._inline_status_widget = None
            return

        model_label: str = self._resolve_active_display_model()

        if self._inline_status_widget is None:
            status_card: QFrame = QFrame()
            status_card.setObjectName("inlineStatusCard")
            status_card.setStyleSheet(
                """
                QFrame#inlineStatusCard {
                    background-color: rgba(14, 165, 233, 0.10);
                    border: 1px solid rgba(56, 189, 248, 0.30);
                    border-radius: 10px;
                }
                """
            )
            card_layout: QHBoxLayout = QHBoxLayout(status_card)
            card_layout.setContentsMargins(12, 8, 12, 8)
            card_layout.setSpacing(8)

            pulse_dot: QLabel = QLabel("✦")
            pulse_dot.setStyleSheet("color: #38bdf8; font-size: 13px; font-weight: bold;")
            card_layout.addWidget(pulse_dot)

            tag_lbl: QLabel = QLabel(model_label)
            tag_lbl.setObjectName("inlineStatusModelTag")
            tag_lbl.setStyleSheet(
                "background-color: rgba(56, 189, 248, 0.18); color: #38bdf8; "
                "border-radius: 4px; padding: 1px 6px; font-size: 10px; font-weight: 700; font-family: monospace;"
            )
            card_layout.addWidget(tag_lbl)

            text_lbl: QLabel = QLabel(status_text)
            text_lbl.setObjectName("inlineStatusText")
            text_lbl.setStyleSheet("color: #e2e8f0; font-size: 12px; font-style: italic;")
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
    ) -> None:
        # Creates a styled message card with sender role tags, image thumbnails, and Markdown rendering
        settings: Dict[str, Any] = load_settings()
        username: str = str(settings.get("username", "")).strip() or get_os_username()
        main_model: str = model_name.strip() or self._resolve_active_display_model()

        # Insert before the bottom stretch (and before inline status card if present)
        tail_offset: int = 2 if self._inline_status_widget is not None else 1
        insert_idx: int = max(0, self.transcript_layout.count() - tail_offset)

        if role == "system":
            card = CollapsibleMessageCard(
                role_tag="system",
                summary_title="System Prompt & Injected Context",
                full_content=content,
                accent_color="#94a3b8",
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
                accent_color="#38bdf8",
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

        # Sender tag header showing username for user or recorded model name for assistant
        sender_lbl: QLabel = QLabel()
        if role == "user":
            sender_lbl.setText(username)
            sender_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
            sender_lbl.setStyleSheet(
                "color: #38bdf8; font-size: 10px; font-weight: 700; font-family: monospace; padding-right: 4px; background: transparent;"
            )
        else:
            sender_lbl.setText(main_model)
            sender_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft)
            sender_lbl.setStyleSheet(
                "color: #a855f7; font-size: 10px; font-weight: 700; font-family: monospace; padding-left: 4px; background: transparent;"
            )
        msg_vbox.addWidget(sender_lbl)

        if role == "user":
            if image_paths:
                img_row: QHBoxLayout = QHBoxLayout()
                img_row.setContentsMargins(0, 0, 0, 0)
                img_row.setSpacing(6)
                img_row.addStretch()
                for img_p in image_paths:
                    thumb_lbl: QLabel = QLabel()
                    pix: QPixmap = QPixmap(str(img_p))
                    if not pix.isNull():
                        thumb_lbl.setPixmap(
                            pix.scaled(
                                140,
                                140,
                                Qt.AspectRatioMode.KeepAspectRatio,
                                Qt.TransformationMode.SmoothTransformation,
                            )
                        )
                        thumb_lbl.setStyleSheet(
                            "border: 1px solid rgba(56, 189, 248, 0.5); border-radius: 8px; padding: 2px; background-color: #0b0d14;"
                        )
                        thumb_lbl.setToolTip(str(img_p))
                        img_row.addWidget(thumb_lbl)
                msg_vbox.addLayout(img_row)

            bubble: QLabel = QLabel(content)
            bubble.setWordWrap(True)
            bubble.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            bubble.setStyleSheet(
                "background-color: #0284c7; color: #ffffff; border: none; "
                "border-radius: 12px; padding: 10px 14px; font-size: 13px; max-width: 480px;"
            )
            msg_vbox.addWidget(bubble)
            row_layout.addStretch()
            row_layout.addWidget(msg_wrapper)
        else:
            # Render assistant replies with full standard Markdown formatting
            md_bubble: MarkdownBubbleView = MarkdownBubbleView(content, max_width=520)
            msg_vbox.addWidget(md_bubble)
            row_layout.addWidget(msg_wrapper)
            row_layout.addStretch()

        self.transcript_layout.insertLayout(insert_idx, row_layout)
        self._scroll_transcript_to_bottom()

    def on_searxng_status_changed(self, available: bool, active_url: str = "") -> None:
        # Shows/hides the Deep Research toggle button and refreshes available candidate tools
        show_btn: bool = bool(available) and not self._is_remote_mode()
        self.btn_deep_research.setVisible(show_btn)
        if not show_btn and self.btn_deep_research.isChecked():
            self.btn_deep_research.setChecked(False)
        if available and active_url:
            self.btn_deep_research.setToolTip(
                f"Toggle Deep Research mode (SearXNG: {active_url})"
            )
        self._update_tool_pills(self._candidate_tool_names)

    def _on_deep_research_toggled(self, checked: bool) -> None:
        if checked:
            self.input_field.setPlaceholderText("Deep Research topic (SearXNG multi-step planner & web synthesis)...")
            self.btn_send.setText("Research")
        else:
            self.input_field.setPlaceholderText("Ask AI, paste/drop an image, or type a command...")
            self.btn_send.setText("Run")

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
        self._refresh_pending_images_bar()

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
            self._refresh_pending_images_bar()

    def _remove_pending_image(self, index: int) -> None:
        if 0 <= index < len(self._pending_images):
            self._pending_images.pop(index)
            self._refresh_pending_images_bar()

    def _clear_pending_images(self) -> None:
        self._pending_images.clear()
        self._refresh_pending_images_bar()

    def _refresh_pending_images_bar(self) -> None:
        _clear_layout(self.pending_images_layout)
        if not self._pending_images:
            self.pending_images_bar.setVisible(False)
            return

        vlm_name: str = get_configured_vlm_model() or "VLM unset"
        vlm_tag: QLabel = QLabel(f"VLM: {vlm_name}")
        vlm_tag.setStyleSheet(
            "background-color: rgba(56, 189, 248, 0.18); color: #38bdf8; "
            "border-radius: 5px; padding: 3px 7px; font-size: 10px; font-weight: 700; font-family: monospace;"
        )
        self.pending_images_layout.addWidget(vlm_tag)

        for idx, item in enumerate(self._pending_images):
            chip: QFrame = QFrame()
            chip.setStyleSheet(
                "QFrame { background-color: rgba(30, 41, 59, 0.85); border: 1px solid rgba(255,255,255,0.14); border-radius: 6px; }"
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
            lbl_name.setStyleSheet("color: #e2e8f0; font-size: 11px; border: none;")
            chip_row.addWidget(lbl_name)

            btn_x: QPushButton = QPushButton("✕")
            btn_x.setFixedSize(18, 18)
            btn_x.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_x.setStyleSheet(
                "QPushButton { background: transparent; color: #94a3b8; border: none; font-size: 11px; font-weight: 700; }"
                "QPushButton:hover { color: #ef4444; }"
            )
            btn_x.clicked.connect(lambda checked=False, i=idx: self._remove_pending_image(i))
            chip_row.addWidget(btn_x)
            self.pending_images_layout.addWidget(chip)

        self.pending_images_layout.addStretch()
        self.pending_images_bar.setVisible(True)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        # Accepts dragged image files dropped anywhere on the Chat GUI overlay
        mime = event.mimeData()
        if mime is not None and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in SUPPORTED_IMAGE_SUFFIXES:
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        event.accept()

    def dropEvent(self, event: QDropEvent) -> None:
        mime = event.mimeData()
        if mime is None or not mime.hasUrls():
            return
        dropped_paths: List[str] = []
        for url in mime.urls():
            if url.isLocalFile():
                fpath: str = url.toLocalFile()
                if Path(fpath).suffix.lower() in SUPPORTED_IMAGE_SUFFIXES:
                    dropped_paths.append(fpath)
        if dropped_paths:
            event.acceptProposedAction()
            self._add_image_files(dropped_paths)

    def _on_input_text_changed(self, text: str) -> None:
        # Resets the SLM speculative debounce timer whenever user types
        settings: Dict[str, Any] = load_settings()
        debounce_ms: int = int(settings.get("slm_debounce_ms", 500))

        self.slm_debounce_timer.stop()
        if text.strip():
            self.lbl_slm_status.setText("SLM Status: Debouncing...")
            self.slm_debounce_timer.start(debounce_ms)
        else:
            self._candidate_tool_names = []
            self._update_tool_pills([])

    def _trigger_slm_filter(self) -> None:
        # Initiates background speculative tool filtering on Local OR Remote machine
        prompt_text: str = self.input_field.text().strip()
        if not prompt_text:
            self._update_tool_pills([])
            return

        if self._is_remote_mode():
            self.lbl_slm_status.setText(f"SLM ({self._target_machine_name}): Speculating...")
            self.slm_status_dot.setStyleSheet("color: #38bdf8; font-size: 10px;")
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
                self.lbl_slm_status.setText("SLM Status: Ready (Remote)")
                self.slm_status_dot.setStyleSheet("color: #38bdf8; font-size: 10px;")
                self._update_tool_pills(matched)

            r_worker.rpc_completed.connect(_on_remote_slm)
            r_worker.start()
            return

        summaries: List[Dict[str, str]] = tool_extractor.get_tool_summaries()
        settings: Dict[str, Any] = load_settings()

        # Safely abort any superseded SLM worker without calling methods on a deleted C++ QThread
        if self._current_slm_worker is not None and self._is_worker_running(self._current_slm_worker):
            try:
                self._current_slm_worker.abort()
                self._current_slm_worker.filter_completed.disconnect(self._on_slm_filter_completed)
            except (RuntimeError, TypeError) as exc:
                logger.debug(f"SLM signal already disconnected: {exc}")
        self._current_slm_worker = None

        self.lbl_slm_status.setText("SLM Status: Speculating...")
        self.slm_status_dot.setStyleSheet("color: #f59e0b; font-size: 10px;")

        worker: SLMFilterWorker = SLMFilterWorker(
            prompt=prompt_text,
            tool_summaries=summaries,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=get_configured_slm_model(settings),
            parent=None,
        )
        self._register_worker(worker)
        self._current_slm_worker = worker
        worker.filter_completed.connect(self._on_slm_filter_completed)
        worker.start()

    def _on_slm_filter_completed(self, tool_names: List[str]) -> None:
        # Handles results from the speculative SLM filter
        self._candidate_tool_names = tool_names
        self.lbl_slm_status.setText("SLM Status: Ready")
        self.slm_status_dot.setStyleSheet("color: #10b981; font-size: 10px;")
        self._update_tool_pills(tool_names)

        # If user pressed Enter and was waiting on this compulsory filter, proceed to main LLM now
        if self._pending_user_prompt is not None:
            prompt: str = self._pending_user_prompt
            self._pending_user_prompt = None
            self._execute_main_llm_with_filtered_tools(prompt, tool_names)

    def _update_tool_pills(self, active_tool_names: List[str]) -> None:
        # Renders compact tool items for Local OR Remote machine in the Right Pane
        _clear_layout(self.tools_layout)

        if self._is_remote_mode() and self._remote_state is not None:
            all_summaries: List[Dict[str, str]] = list(self._remote_state.get("tools", []))
        else:
            all_summaries = tool_extractor.get_tool_summaries()
        active_set: set[str] = set(active_tool_names)
        is_querying: bool = bool(self.input_field.text().strip())

        self.lbl_tools_count.setText(f"{len(active_set)}/{len(all_summaries)} active")

        if not all_summaries:
            no_lbl: QLabel = QLabel("No extensions or tools currently enabled.")
            no_lbl.setWordWrap(True)
            no_lbl.setStyleSheet("color: #64748b; font-size: 11px; font-style: italic; padding: 6px;")
            self.tools_layout.addWidget(no_lbl)
            self.tools_layout.addStretch()
            return

        # Render active tools first if querying, then passive tools
        sorted_tools = sorted(
            all_summaries,
            key=lambda t: (0 if t["name"] in active_set else 1, t["name"]),
        )

        for tool_info in sorted_tools:
            name: str = tool_info["name"]
            desc_text: str = tool_info["description"]
            is_active: bool = name in active_set

            pill_card: QFrame = QFrame()
            pill_card.setObjectName("toolPillCard")
            pill_card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            pill_card.setToolTip(f"{name}: {desc_text}")

            if is_active:
                pill_card.setStyleSheet(
                    "QFrame#toolPillCard { background-color: rgba(56, 189, 248, 0.16); "
                    "border: 1px solid #38bdf8; border-radius: 6px; }"
                )
            else:
                pill_card.setStyleSheet(
                    "QFrame#toolPillCard { background-color: rgba(30, 41, 59, 0.45); "
                    "border: 1px solid rgba(255, 255, 255, 0.07); border-radius: 6px; }"
                )

            p_layout: QVBoxLayout = QVBoxLayout(pill_card)
            p_layout.setContentsMargins(7, 4, 7, 4)
            p_layout.setSpacing(2)

            title_row: QHBoxLayout = QHBoxLayout()
            title_row.setContentsMargins(0, 0, 0, 0)
            title_row.setSpacing(4)

            name_lbl: QLabel = QLabel(name)
            name_lbl.setMinimumWidth(0)
            name_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            if is_active:
                name_lbl.setStyleSheet(
                    "color: #38bdf8; font-weight: 700; font-size: 11px; background: transparent; border: none;"
                )
            else:
                name_lbl.setStyleSheet(
                    "color: #cbd5e1; font-weight: 600; font-size: 11px; background: transparent; border: none;"
                )
            title_row.addWidget(name_lbl, 1)

            badge_lbl: QLabel = QLabel("ACTIVE" if is_active else ("PASSIVE" if not is_querying else "IDLE"))
            badge_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            if is_active:
                badge_lbl.setStyleSheet(
                    "background-color: #0284c7; color: #ffffff; border-radius: 3px; "
                    "padding: 1px 4px; font-size: 8px; font-weight: 700; border: none;"
                )
            else:
                badge_lbl.setStyleSheet(
                    "background-color: rgba(255, 255, 255, 0.06); color: #64748b; border-radius: 3px; "
                    "padding: 1px 4px; font-size: 8px; border: none;"
                )
            title_row.addWidget(badge_lbl)
            p_layout.addLayout(title_row)

            if desc_text:
                compact_desc: str = desc_text if len(desc_text) <= 44 else desc_text[:41] + "..."
                desc_lbl: QLabel = QLabel(compact_desc)
                desc_lbl.setWordWrap(True)
                desc_lbl.setMinimumWidth(0)
                desc_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                desc_lbl.setStyleSheet("color: #64748b; font-size: 9px; background: transparent; border: none;")
                p_layout.addWidget(desc_lbl)

            self.tools_layout.addWidget(pill_card)

        self.tools_layout.addStretch()

    def _on_user_submit(self) -> None:
        # Handles user command submission with VLM image support, Deep Research mode, and compulsory tool filtering
        if self._is_processing:
            return

        user_text: str = self.input_field.text().strip()
        has_images: bool = len(self._pending_images) > 0
        if not user_text and not has_images:
            return

        # Special built-in check for exit command (matching flow.jpg)
        if not has_images and user_text.lower() in ("exit", "quit", ":q", "exit app"):
            logger.info(f"User requested exit via prompt: '{user_text}'")
            self.app_exit_requested.emit()
            return

        # Strict VLM guard when images are attached
        vlm_model: str = ""
        if has_images:
            checked_vlm: Optional[str] = self._ensure_vlm_configured()
            if checked_vlm is None:
                return
            vlm_model = checked_vlm
            if not user_text:
                user_text = "Describe and analyze this image."

        # Persist pending images to disk before clearing UI strip
        saved_image_paths: List[str] = []
        if has_images:
            for item in self._pending_images:
                saved_path: str = save_chat_image_bytes(
                    item["bytes"],
                    ext=str(item.get("ext", "png")),
                )
                saved_image_paths.append(saved_path)
            self._clear_pending_images()

        # Capture current speculative filter state before clearing input_field
        was_debouncing: bool = self.slm_debounce_timer.isActive()
        cached_candidates: List[str] = list(self._candidate_tool_names)
        self.slm_debounce_timer.stop()

        self.input_field.blockSignals(True)
        self.input_field.clear()
        self.input_field.blockSignals(False)

        # Prefix user message with [DD/MM/YYYY HH:MM] timestamp to keep system prompt KV-cache stable
        timestamped_user_text: str = format_timestamped_user_message(user_text)
        self._add_message_bubble("user", timestamped_user_text, image_paths=saved_image_paths)

        # If controlling a remote paired Ethorax machine, dispatch prompt via encrypted Mesh RPC
        if self._is_remote_mode():
            self._is_processing = True
            self.btn_send.setEnabled(False)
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

        # Update active session with timestamped user message (and image_paths if any)
        active_session = chat_session_manager.get_or_create_active_session()
        if len(active_session.get("messages", [])) <= 1:
            active_session["title"] = user_text[:28] + ("..." if len(user_text) > 28 else "")
            self.lbl_session_title.setText(active_session["title"])
            self._refresh_session_list()
        user_msg_record: Dict[str, Any] = {"role": "user", "content": timestamped_user_text}
        if saved_image_paths:
            user_msg_record["image_paths"] = saved_image_paths
        active_session["messages"].append(user_msg_record)
        chat_session_manager.save_session(active_session)

        # Deep Research mode (SearXNG 4-block Planner -> Search -> Scrape & Summarize -> Final Report)
        if not has_images and self.btn_deep_research.isVisible() and self.btn_deep_research.isChecked():
            if not searxng_manager.is_available():
                self.btn_deep_research.setChecked(False)
                notification_manager.notify(
                    title="SearXNG Unavailable",
                    message="Enable and approve a SearXNG instance to use Deep Research.",
                    level="warning",
                )
            else:
                self._execute_deep_research(user_text)
                return

        # Vision Language Model route when one or more images are attached
        if has_images and vlm_model:
            self._execute_vlm_chat(vlm_model, active_session)
            return

        # Compulsory tool filter check: if an SLM worker is already running, wait for it
        if self._is_worker_running(self._current_slm_worker):
            self._is_processing = True
            self.btn_send.setEnabled(False)
            self._set_inline_processing_status("Filtering candidate tools with SLM...")
            self._pending_user_prompt = user_text
            return

        # If debounce timer was still counting down or no SLM pass ran yet for this prompt, run compulsory filter first
        if was_debouncing or not cached_candidates:
            summaries: List[Dict[str, str]] = tool_extractor.get_tool_summaries()
            settings: Dict[str, Any] = load_settings()
            self._is_processing = True
            self.btn_send.setEnabled(False)
            self._set_inline_processing_status("Filtering candidate tools with SLM...")
            self._pending_user_prompt = user_text

            worker = SLMFilterWorker(
                prompt=user_text,
                tool_summaries=summaries,
                host=str(settings.get("ollama_host", "127.0.0.1")),
                port=int(settings.get("ollama_port", 11434)),
                model_name=get_configured_slm_model(settings),
                parent=None,
            )
            self._register_worker(worker)
            self._current_slm_worker = worker
            worker.filter_completed.connect(self._on_slm_filter_completed)
            worker.start()
            return

        # SLM has already completed for current text; proceed with filtered tools
        self._execute_main_llm_with_filtered_tools(user_text, cached_candidates)

    def _execute_vlm_chat(self, vlm_model: str, active_session: Dict[str, Any]) -> None:
        # Dispatches image + prompt directly to the configured Ollama VLM (e.g. moondream:latest)
        self._is_processing = True
        self.btn_send.setEnabled(False)
        self._active_request_model = vlm_model
        self._set_inline_processing_status(f"Analyzing image(s) with VLM '{vlm_model}'...")

        settings: Dict[str, Any] = load_settings()
        worker = OllamaChatWorker(
            messages=active_session.get("messages", []),
            tools=[],
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=vlm_model,
            parent=None,
        )
        self._register_worker(worker)
        self._current_chat_worker = worker
        worker.response_ready.connect(self._on_llm_response)
        worker.tool_call_requested.connect(self._on_tool_call_requested)
        worker.request_failed.connect(self._on_chat_failed)
        worker.start()

    def _execute_deep_research(self, topic: str) -> None:
        # Runs the 4-block iterative Deep Research pipeline in a background QThread with live progress
        self._is_processing = True
        self.btn_send.setEnabled(False)
        main_model: str = get_configured_main_model()
        self._active_request_model = f"{main_model} · Deep Research"
        self._set_inline_processing_status("Deep Research: Planning initial search queries...")

        r_worker: DeepResearchWorker = DeepResearchWorker(topic=topic, max_iterations=3, parent=None)
        self._register_worker(r_worker)
        self._current_research_worker = r_worker
        r_worker.progress_updated.connect(self._set_inline_processing_status)
        r_worker.research_finished.connect(self._on_deep_research_finished)
        r_worker.start()

    def _on_deep_research_finished(self, result: Dict[str, Any]) -> None:
        self._is_processing = False
        self.btn_send.setEnabled(True)
        self._set_inline_processing_status("")

        if str(result.get("status", "")).lower() != "success":
            err_msg: str = str(result.get("message", "Deep Research failed."))
            self._on_chat_failed(err_msg)
            return

        report_md: str = str(result.get("report", "")).strip() or "No findings produced."
        used_model: str = self._active_request_model or get_configured_main_model()
        self._add_message_bubble("assistant", report_md, model_name=used_model)

        active_session = chat_session_manager.get_or_create_active_session()
        active_session["messages"].append({
            "role": "assistant",
            "model": used_model,
            "content": report_md,
        })
        chat_session_manager.save_session(active_session)

        if not self.isVisible() or not self.isActiveWindow():
            notification_manager.notify(
                title="Deep Research Completed",
                message=f"Finished report ({len(result.get('sources', []))} sources analyzed).",
                level="notify",
                callback=self.bring_to_front,
            )

    def _execute_main_llm_with_filtered_tools(self, prompt: str, tool_names: List[str]) -> None:
        # Prepares filtered schemas and dispatches to main LLM
        self._is_processing = True
        self.btn_send.setEnabled(False)
        self._tool_call_depth = 0
        self._executed_tools_in_turn = set()
        self._candidate_tool_names = list(tool_names)

        settings: Dict[str, Any] = load_settings()
        selected_model: str = get_configured_main_model(settings)
        self._active_request_model = selected_model
        self._set_inline_processing_status(
            f"Generating response ({len(tool_names)} filtered tools injected)..."
        )
        filtered_schemas: List[Dict[str, Any]] = tool_extractor.filter_schemas_by_names(tool_names)

        active_session = chat_session_manager.get_or_create_active_session()
        active_session["model"] = selected_model
        history_messages: List[Dict[str, Any]] = active_session.get("messages", [])

        worker = OllamaChatWorker(
            messages=history_messages,
            tools=filtered_schemas,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=selected_model,
            parent=None,
        )
        self._register_worker(worker)
        self._current_chat_worker = worker
        worker.response_ready.connect(self._on_llm_response)
        worker.tool_call_requested.connect(self._on_tool_call_requested)
        worker.request_failed.connect(self._on_chat_failed)
        worker.start()

    def _on_llm_response(self, text: str) -> None:
        # Receives conversational response from main LLM, records model in session*.json, and blasts notify.wav if unfocused
        self._is_processing = False
        self.btn_send.setEnabled(True)
        self._set_inline_processing_status("")

        settings: Dict[str, Any] = load_settings()
        used_model: str = self._active_request_model or get_configured_main_model(settings)

        self._add_message_bubble("assistant", text, model_name=used_model)

        active_session = chat_session_manager.get_or_create_active_session()
        active_session["model"] = used_model
        active_session["messages"].append({
            "role": "assistant",
            "model": used_model,
            "content": text,
        })
        chat_session_manager.save_session(active_session)

        # Blast notification + notify.wav if user is not focused on chat window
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
        # Handles single or chained multi-step tool calls emitted by main LLM (flow.jpg)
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
        selected_model: str = self._active_request_model or get_configured_main_model(settings)
        active_session = chat_session_manager.get_or_create_active_session()
        should_keep_overlay: bool = True

        for current_tool_name, current_args in calls_to_run:
            self._set_inline_processing_status(f"Executing tool '{current_tool_name}'...")
            result_data, persist_chat = tool_extractor.execute_tool(current_tool_name, current_args)
            self._executed_tools_in_turn.add(current_tool_name)
            self._tool_call_depth += 1

            # Check for application shutdown or restart tool commands
            if current_tool_name == "exit_app" or result_data.get("action") == "exit_app":
                self._is_processing = False
                self.btn_send.setEnabled(True)
                self._set_inline_processing_status("")
                self.app_exit_requested.emit()
                return

            if current_tool_name == "restart_app" or result_data.get("action") == "restart_app":
                self._is_processing = False
                self.btn_send.setEnabled(True)
                self._set_inline_processing_status("")
                self.app_restart_requested.emit()
                return

            # Handle built-in UI actions returned by core tools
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

            # Display expandable tool result bubble in transcript (Requirement 5)
            formatted_result: str = json.dumps(result_data, indent=4)
            self._add_message_bubble("tool", formatted_result, tool_name=current_tool_name)

            # Append assistant tool_calls turn followed by tool output for valid Ollama /api/chat context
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

        # Refresh tool pills in case an extension was enabled/disabled or created
        self._update_tool_pills(self._candidate_tool_names)

        # Handle UI visibility based on persist_chat flag
        if not should_keep_overlay:
            logger.info(f"Tool '{tool_name}' has persist_chat=False. Hiding overlay.")
            self._is_processing = False
            self.btn_send.setEnabled(True)
            self._set_inline_processing_status("")
            self.hide()
            return

        # Keep remaining unexecuted candidate tools available for chained conditional steps (up to 4 steps)
        remaining_tool_names: List[str] = []
        if self._tool_call_depth < 4:
            remaining_tool_names = [
                t_name for t_name in self._candidate_tool_names
                if t_name not in self._executed_tools_in_turn or t_name in ("change_setting", "manage_extension")
            ]
        remaining_schemas: List[Dict[str, Any]] = tool_extractor.filter_schemas_by_names(remaining_tool_names)

        # Feed tool output back to Main LLM for chained tool evaluation or final conversational synthesis (flow.jpg)
        selected_model = get_configured_main_model(settings)
        self._active_request_model = selected_model
        self._set_inline_processing_status(f"Synthesizing '{tool_name}' output with Main LLM...")

        worker = OllamaChatWorker(
            messages=active_session["messages"],
            tools=remaining_schemas,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=selected_model,
            parent=None,
        )
        self._register_worker(worker)
        self._current_chat_worker = worker
        worker.response_ready.connect(self._on_llm_response)
        worker.tool_call_requested.connect(self._on_tool_call_requested)
        worker.request_failed.connect(self._on_chat_failed)
        worker.start()

    def _on_remote_chat_completed(self, ok: bool, resp: Dict[str, Any], error: str) -> None:
        # Handles encrypted remote_chat response and synchronizes remote transcript & SLM pills
        self._is_processing = False
        self.btn_send.setEnabled(True)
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

        matched_tools: List[str] = list(resp.get("matched_tools", []))
        self._candidate_tool_names = matched_tools
        self._update_tool_pills(matched_tools)
        if self._remote_state.get("active_session"):
            self._render_transcript(self._remote_state["active_session"])
        self._refresh_session_list()

        if not self.isVisible() or not self.isActiveWindow():
            reply_preview: str = str(resp.get("reply", "")).strip()[:120]
            notification_manager.notify(
                title=f"{self._target_machine_name} finished",
                message=reply_preview or "Remote command completed.",
                level="notify",
                callback=self.bring_to_front,
            )

    def _on_chat_failed(self, error_msg: str) -> None:
        # Displays error in transcript and plays error.wav notification (Requirement 14)
        self._is_processing = False
        self.btn_send.setEnabled(True)
        self._set_inline_processing_status("")

        used_model: str = self._active_request_model or get_configured_main_model()
        self._add_message_bubble("assistant", f"Error: {error_msg}", model_name=used_model)
        notification_manager.notify(
            title="LLM Request Failed",
            message=error_msg,
            level="error",
            callback=self.bring_to_front,
        )

    def _open_settings_dialog(self, focus_tab: str = "general") -> None:
        # Displays the Settings dialog focused on the requested tab
        dlg: SettingsDialog = SettingsDialog(self, initial_tab=focus_tab)
        dlg.settings_saved.connect(self._on_settings_saved)
        dlg.exec()

    def _open_create_extension_wizard(self) -> None:
        # Opens the 4-template Create Extension Wizard dialog (Requirement 26)
        dlg: CreateExtensionDialog = CreateExtensionDialog(self)
        dlg.extension_created.connect(lambda _: self._update_tool_pills(self._candidate_tool_names))
        dlg.exec()

    def _on_settings_saved(self) -> None:
        # Reloads configuration, theme colors, machine selector, SearXNG toggle, and badge displays
        settings: Dict[str, Any] = load_settings()
        if not self._is_remote_mode():
            self._sync_main_model_combo(get_configured_main_model(settings))
            self.lbl_slm_model_info.setText(f"Speculative: {get_configured_slm_model(settings)}")
        self._apply_theme_styles()
        self.on_searxng_status_changed(searxng_manager.is_available(), searxng_manager.get_active_url())
        self._refresh_machine_dropdown()
        self._refresh_pending_images_bar()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        # Escape key closes overlay
        if event.key() == Qt.Key.Key_Escape:
            if not self._is_processing:
                self.hide()
                self.overlay_closed.emit()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        # Clicking outside card container closes overlay unless processing
        pos = event.position().toPoint()
        if not self.card_container.geometry().contains(pos):
            if not self._is_processing:
                self.hide()
                self.overlay_closed.emit()
        else:
            super().mousePressEvent(event)

    def showEvent(self, event: Any) -> None:
        # Positions overlay over the monitor containing the mouse cursor and warms up models
        super().showEvent(event)
        fit_overlay_to_cursor_screen(self)
        self.input_field.setFocus()
        warm_up_both_models("10m")
