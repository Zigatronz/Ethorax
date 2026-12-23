from __future__ import annotations
import math
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QLabel, QSizePolicy, QTextBrowser, QVBoxLayout, QWidget
from core.llm.attachments import resolve_ethorax_path
from core.theme import get_colors
if TYPE_CHECKING:
    from core.ui.chat.media_preview import ClickableImageLabel
from core.ui.widgets.code_block import CodeBlockWidget
from core.ui.widgets.controls import clear_layout
from core.ui.widgets.markdown import render_markdown_to_html
from core.ui.widgets.mermaid import MermaidDiagramWidget


class _NoScrollMarkdownBrowser(QTextBrowser):
    # Inner QTextBrowser that never captures wheel scrolling so the outer chat transcript scrolls smoothly
    def wheelEvent(self, event: Any) -> None:
        event.ignore()


def _split_markdown_segments(md_text: str) -> List[Dict[str, str]]:
    # Splits Markdown into ordered text, code, mermaid, and inline image segments
    raw: str = str(md_text or "").replace("\r\n", "\n")
    segments: List[Dict[str, str]] = []

    fence_pat: re.Pattern[str] = re.compile(r"```([a-zA-Z0-9_+-]*)[ \t]*\n([\s\S]*?)```")
    img_pat: re.Pattern[str] = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")

    def _append_text_with_images(chunk: str) -> None:
        if not chunk:
            return
        pos: int = 0
        for m_img in img_pat.finditer(chunk):
            before: str = chunk[pos : m_img.start()].strip("\n")
            if before.strip():
                segments.append({"type": "text", "content": before})
            segments.append({
                "type": "image",
                "alt": m_img.group(1).strip(),
                "src": m_img.group(2).strip().strip("<>").strip(),
            })
            pos = m_img.end()
        tail: str = chunk[pos:].strip("\n")
        if tail.strip():
            segments.append({"type": "text", "content": tail})

    cursor: int = 0
    for m_fence in fence_pat.finditer(raw):
        before_fence: str = raw[cursor : m_fence.start()]
        _append_text_with_images(before_fence)
        lang: str = str(m_fence.group(1) or "").strip().lower()
        body: str = str(m_fence.group(2) or "")
        if lang == "mermaid":
            segments.append({"type": "mermaid", "lang": "mermaid", "content": body.strip()})
        else:
            segments.append({"type": "code", "lang": lang or "code", "content": body})
        cursor = m_fence.end()

    _append_text_with_images(raw[cursor:])
    return segments


class MarkdownBubbleView(QFrame):
    # Rich Markdown bubble supporting inline text, collapsible code snippets, Mermaid SVG graphs, and inline images
    def __init__(
        self,
        md_text: str,
        max_width: int = 560,
        image_url_map: Optional[Dict[str, str]] = None,
        on_image_clicked: Optional[Callable[[str], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._max_bubble_width: int = max(200, int(max_width))
        self._raw_md_text: str = str(md_text or "")
        self._image_url_map: Dict[str, str] = dict(image_url_map or {})
        self._on_image_clicked: Optional[Callable[[str], None]] = on_image_clicked
        self._pad_x: int = 14
        self._pad_y: int = 10
        self._browsers: List[_NoScrollMarkdownBrowser] = []
        self._code_cards: List[CodeBlockWidget] = []
        self._mermaid_cards: List[MermaidDiagramWidget] = []
        self._inline_images: List[ClickableImageLabel] = []
        self._rendered_inline_paths: Set[str] = set()
        self._last_structure_sig: Optional[Tuple[Tuple[str, str], ...]] = None

        self.setObjectName("mdBubbleFrame")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)

        self._outer_layout: QVBoxLayout = QVBoxLayout(self)
        self._outer_layout.setContentsMargins(self._pad_x, self._pad_y, self._pad_x, self._pad_y)
        self._outer_layout.setSpacing(8)

        self._rebuild_content(force=True)
        self.refresh_theme()
        QTimer.singleShot(0, self._sync_sizes)

    def get_rendered_inline_paths(self) -> Set[str]:
        return set(self._rendered_inline_paths)

    def _resolve_inline_image_path(self, src: str) -> Optional[Path]:
        clean_src: str = str(src or "").strip()
        if not clean_src:
            return None
        mapped: str = self._image_url_map.get(clean_src, clean_src)
        candidate: Path = resolve_ethorax_path(mapped)
        if candidate.is_file():
            return candidate
        return None

    def _rebuild_content(self, force: bool = False) -> None:
        segments: List[Dict[str, str]] = _split_markdown_segments(self._raw_md_text)
        sig: Tuple[Tuple[str, str], ...] = tuple(
            (s.get("type", ""), s.get("lang", "") if s.get("type") != "image" else s.get("src", ""))
            for s in segments
        )
        # Fast incremental update during live streaming when only trailing text grows
        if (
            not force
            and self._last_structure_sig is not None
            and sig == self._last_structure_sig
            and segments
            and segments[-1].get("type") == "text"
            and self._browsers
        ):
            self._browsers[-1].setHtml(render_markdown_to_html(segments[-1]["content"]))
            self._sync_sizes()
            return

        self._last_structure_sig = sig
        self._browsers.clear()
        self._code_cards.clear()
        self._mermaid_cards.clear()
        self._inline_images.clear()
        self._rendered_inline_paths.clear()
        clear_layout(self._outer_layout)

        if not segments:
            segments = [{"type": "text", "content": self._raw_md_text}]

        inner_max: int = max(160, self._max_bubble_width - (self._pad_x * 2))

        for seg in segments:
            stype: str = seg.get("type", "text")
            if stype == "text":
                browser: _NoScrollMarkdownBrowser = _NoScrollMarkdownBrowser(self)
                browser.setOpenExternalLinks(True)
                browser.setFrameShape(QFrame.Shape.NoFrame)
                browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                browser.setReadOnly(True)
                browser.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse
                    | Qt.TextInteractionFlag.LinksAccessibleByMouse
                )
                browser.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                browser.document().setDocumentMargin(0.0)
                browser.setHtml(render_markdown_to_html(seg.get("content", "")))
                browser.document().contentsChanged.connect(self._sync_sizes)
                self._outer_layout.addWidget(browser)
                self._browsers.append(browser)
            elif stype == "code":
                card: CodeBlockWidget = CodeBlockWidget(
                    code_text=seg.get("content", ""),
                    language=seg.get("lang", "code"),
                    collapsed_lines=5,
                    parent=self,
                )
                card.size_changed.connect(self._sync_sizes)
                self._outer_layout.addWidget(card)
                self._code_cards.append(card)
            elif stype == "mermaid":
                m_card: MermaidDiagramWidget = MermaidDiagramWidget(
                    mermaid_code=seg.get("content", ""),
                    max_width=inner_max,
                    parent=self,
                )
                m_card.size_changed.connect(self._sync_sizes)
                self._outer_layout.addWidget(m_card)
                self._mermaid_cards.append(m_card)
            elif stype == "image":
                src: str = seg.get("src", "")
                alt: str = seg.get("alt", "") or Path(src).name
                resolved: Optional[Path] = self._resolve_inline_image_path(src)
                if resolved is not None:
                    from core.ui.chat.media_preview import ClickableImageLabel

                    img_lbl: ClickableImageLabel = ClickableImageLabel(
                        resolved_path=resolved,
                        display_label=alt,
                        max_w=min(360, inner_max),
                        max_h=240,
                        parent=self,
                    )
                    if not img_lbl.pixmap().isNull():
                        if self._on_image_clicked is not None:
                            img_lbl.clicked.connect(self._on_image_clicked)
                        self._outer_layout.addWidget(img_lbl, 0, Qt.AlignmentFlag.AlignLeft)
                        self._inline_images.append(img_lbl)
                        self._rendered_inline_paths.add(str(resolved.resolve()))
                        mapped_rel: str = self._image_url_map.get(src, src)
                        self._rendered_inline_paths.add(str(mapped_rel).strip())
                        continue
                note_lbl: QLabel = QLabel(f"[Image: {alt}]", self)
                note_lbl.setWordWrap(True)
                self._outer_layout.addWidget(note_lbl)

        self._apply_inner_styles()
        self._sync_sizes()

    def _apply_inner_styles(self) -> None:
        from core.theme import get_colors

        c = get_colors()
        for browser in self._browsers:
            browser.setStyleSheet(
                f"QTextBrowser {{ background: transparent; color: {c['text_primary']}; border: none; padding: 0; margin: 0; font-size: 13px; }}"
            )
        for card in self._code_cards:
            card.refresh_theme()
        for m_card in self._mermaid_cards:
            m_card.refresh_theme()
        for img_lbl in self._inline_images:
            img_lbl.refresh_theme()

    def refresh_theme(self) -> None:
        # Re-applies active OKLCH theme tokens to bubble frame and rendered segments
        from core.theme import get_colors

        c = get_colors()
        self.setStyleSheet(
            f"""
            QFrame#mdBubbleFrame {{
                background-color: {c['bg_assistant_bubble']};
                border: 1px solid {c['border_subtle']};
                border-radius: 12px;
            }}
            """
        )
        self._rebuild_content(force=True)

    def set_max_bubble_width(self, max_width: int) -> None:
        # Updates bubble wrapping width dynamically when the chat window is resized
        new_max: int = max(180, int(max_width))
        if new_max != self._max_bubble_width:
            self._max_bubble_width = new_max
            self._sync_sizes()

    def set_markdown(self, md_text: str) -> None:
        # Updates rendered Markdown content incrementally (used during live token streaming)
        self._raw_md_text = str(md_text or "")
        self._rebuild_content(force=False)

    def _sync_sizes(self) -> None:
        inner_max: int = max(140, self._max_bubble_width - (self._pad_x * 2))
        has_rich_cards: bool = bool(self._code_cards or self._mermaid_cards or self._inline_images)
        max_seen_w: int = inner_max if has_rich_cards else 96

        for browser in self._browsers:
            doc = browser.document()
            has_table: bool = "<table" in doc.toHtml().lower()
            doc.setTextWidth(-1.0)
            ideal_w: float = doc.idealWidth()
            target_text_w: int = int(min(float(inner_max), max(96.0, math.ceil(ideal_w) + 6.0)))
            if has_rich_cards or has_table:
                target_text_w = inner_max
            doc.setTextWidth(float(target_text_w))
            layout_size = doc.documentLayout().documentSize()
            content_h: int = max(20, int(math.ceil(layout_size.height())) + (12 if has_table else 6))
            browser.setFixedSize(target_text_w, content_h)
            max_seen_w = max(max_seen_w, target_text_w)

        for card in self._code_cards:
            card.setFixedWidth(inner_max)
            card.adjustSize()
            max_seen_w = max(max_seen_w, inner_max)

        for m_card in self._mermaid_cards:
            m_card.setFixedWidth(inner_max)
            m_card.set_max_width(inner_max)
            max_seen_w = max(max_seen_w, inner_max)

        target_frame_w: int = max_seen_w + (self._pad_x * 2)
        self.setFixedWidth(min(self._max_bubble_width, max(160, target_frame_w)))
        self.adjustSize()

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        self._sync_sizes()
