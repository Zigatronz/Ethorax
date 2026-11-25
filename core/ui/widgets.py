from __future__ import annotations
import html as html_lib
import math
import re
from typing import Any, List, Optional
from PySide6.QtCore import Qt, QPoint, QRect, QRectF, QSize, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)


def clear_layout(layout: QLayout) -> None:
    # Recursively hides and deletes child widgets without spawning top-level window flashes
    while layout.count() > 0:
        item = layout.takeAt(0)
        if item is None:
            continue
        widget: Optional[QWidget] = item.widget()
        sub_layout: Optional[QLayout] = item.layout()
        if widget is not None:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        elif sub_layout is not None:
            clear_layout(sub_layout)


def style_combobox_popup(combo: QComboBox) -> None:
    # Enforces active Ethorax OKLCH theme on QComboBox popups so OS native palettes never bleed through
    try:
        from core.theme import get_colors

        c = get_colors()
        view = combo.view()
        if view is not None:
            view.setStyleSheet(
                f"""
                QAbstractItemView {{
                    background-color: {c['bg_input']};
                    color: {c['text_primary']};
                    selection-background-color: {c['primary']};
                    selection-color: {c['on_primary']};
                    border: 1px solid {c['border_strong']};
                    outline: none;
                    padding: 4px;
                }}
                QAbstractItemView::item {{
                    padding: 5px 8px;
                    min-height: 22px;
                }}
                QAbstractItemView::item:hover {{
                    background-color: {c['accent_muted']};
                    color: {c['text_primary']};
                }}
                """
            )
            parent_win = view.window()
            if parent_win is not None:
                parent_win.setStyleSheet(f"background-color: {c['bg_input']}; color: {c['text_primary']};")
    except Exception:
        return


class ModernToggleSwitch(QCheckBox):
    # Sleek iOS/macOS style animated pill toggle switch with non-clipping label sizing
    def __init__(self, label_text: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(label_text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet("QCheckBox { font-size: 13px; background: transparent; }")
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        text_w: int = fm.horizontalAdvance(self.text()) if self.text() else 0
        total_w: int = 44 + (12 + text_w + 10 if text_w > 0 else 4)
        total_h: int = max(26, fm.height() + 8)
        return QSize(total_w, total_h)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def hitButton(self, pos: QPoint) -> bool:
        return self.contentsRect().contains(pos)

    def paintEvent(self, _event: Any) -> None:
        painter: QPainter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect: QRect = self.rect()
        pill_w: int = 40
        pill_h: int = 22
        pill_x: int = 2
        pill_y: int = (rect.height() - pill_h) // 2

        from core.theme import get_colors

        c = get_colors()
        track_color: QColor = QColor(c["primary"]) if self.isChecked() else QColor(c["bg_hover"])
        if not self.isEnabled():
            track_color = QColor(c["bg_elevated"])
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_color)
        painter.drawRoundedRect(QRectF(pill_x, pill_y, pill_w, pill_h), pill_h / 2.0, pill_h / 2.0)

        knob_d: int = 16
        knob_y: int = pill_y + (pill_h - knob_d) // 2
        knob_x: int = (pill_x + pill_w - knob_d - 3) if self.isChecked() else (pill_x + 3)
        knob_color: QColor = QColor(c["on_primary"]) if self.isEnabled() else QColor(c["text_disabled"])
        painter.setBrush(knob_color)
        painter.drawEllipse(QRectF(knob_x, knob_y, knob_d, knob_d))

        if self.text():
            text_color: QColor = QColor(c["text_primary"]) if self.isEnabled() else QColor(c["text_disabled"])
            painter.setPen(text_color)
            text_rect: QRect = QRect(pill_x + pill_w + 10, 0, max(0, rect.width() - pill_x - pill_w - 10), rect.height())
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                self.text(),
            )
        painter.end()


def build_centered_plus_icon(color_hex: str = "#cbd5e1", size: int = 18) -> QIcon:
    # Renders a geometrically centered crisp vector '+' QIcon so font ascender/descender metrics never offset it
    px_size: int = max(14, int(size))
    pixmap: QPixmap = QPixmap(px_size, px_size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter: QPainter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen: QPen = QPen(QColor(color_hex))
    pen.setWidthF(2.2)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)

    mid: float = px_size / 2.0
    margin: float = max(2.5, px_size * 0.22)
    painter.drawLine(QPoint(int(round(margin)), int(round(mid))), QPoint(int(round(px_size - margin)), int(round(mid))))
    painter.drawLine(QPoint(int(round(mid)), int(round(margin))), QPoint(int(round(mid)), int(round(px_size - margin))))
    painter.end()

    return QIcon(pixmap)


def render_qr_pixmap(qr_text: str, size: int = 230) -> Optional[QPixmap]:
    # Renders a scannable black-on-white QR code QPixmap from raw QR payload text using qrcode or segno
    clean_text: str = str(qr_text or "").strip()
    if not clean_text:
        return None

    matrix: Optional[List[List[bool]]] = None
    try:
        import qrcode

        qr_obj = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=1,
            border=2,
        )
        qr_obj.add_data(clean_text)
        qr_obj.make(fit=True)
        matrix = [[bool(cell) for cell in row] for row in qr_obj.get_matrix()]
    except ImportError:
        try:
            import segno

            seg = segno.make(clean_text)
            raw_rows = list(seg.matrix)
            border_pad: int = 2
            cols: int = len(raw_rows[0]) if raw_rows else 0
            padded: List[List[bool]] = []
            empty_row: List[bool] = [False] * (cols + border_pad * 2)
            for _ in range(border_pad):
                padded.append(list(empty_row))
            for r in raw_rows:
                padded.append(([False] * border_pad) + [bool(c) for c in r] + ([False] * border_pad))
            for _ in range(border_pad):
                padded.append(list(empty_row))
            matrix = padded
        except ImportError:
            return None
    except Exception:
        return None

    if not matrix or not matrix[0]:
        return None

    modules: int = len(matrix)
    target_px: int = max(120, int(size))
    cell_px: int = max(2, target_px // modules)
    canvas_px: int = cell_px * modules

    pixmap: QPixmap = QPixmap(canvas_px, canvas_px)
    pixmap.fill(QColor("#ffffff"))

    painter: QPainter = QPainter(pixmap)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#000000"))

    for r_idx, row in enumerate(matrix):
        y_pos: int = r_idx * cell_px
        for c_idx, is_dark in enumerate(row):
            if is_dark:
                painter.drawRect(c_idx * cell_px, y_pos, cell_px, cell_px)
    painter.end()

    if canvas_px != target_px:
        return pixmap.scaled(
            target_px,
            target_px,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
    return pixmap


def extract_markdown_image_urls(md_text: str) -> List[str]:
    # Extracts all image targets from Markdown ![alt](url_or_path) syntax without duplicates
    raw: str = str(md_text or "")
    matches = re.findall(r"!\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)", raw)
    seen: set[str] = set()
    urls: List[str] = []
    for candidate in matches:
        cleaned: str = candidate.strip().strip("<>").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            urls.append(cleaned)
    return urls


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
    # Strip raw Markdown image syntax because images are rendered cleanly as clickable thumbnails below the bubble
    text = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)", "", text)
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
    # Remove raw ![alt](url) tags from HTML body since QTextBrowser cannot fetch remote HTTPS images directly
    cleaned_md: str = re.sub(r"!\[[^\]]*\]\([^)\s]+(?:\s+\"[^\"]*\")?\)", "", raw_text).strip()
    if not cleaned_md and raw_text.strip():
        cleaned_md = "Attached image(s) displayed below."

    body_html: str = ""
    try:
        import markdown as md_lib

        body_html = md_lib.markdown(
            cleaned_md,
            extensions=["fenced_code", "tables", "nl2br", "sane_lists"],
        )
    except ImportError:
        from core.dependencies import notify_missing_dependency

        notify_missing_dependency("markdown", feature_name="Rich Markdown chat rendering")
        body_html = _fallback_markdown_to_html(cleaned_md)
    except Exception:
        body_html = _fallback_markdown_to_html(cleaned_md)

    from core.theme import get_colors

    c = get_colors()
    css: str = (
        f"body {{ color: {c['text_primary']}; font-family: 'Segoe UI', system-ui, sans-serif; font-size: 13px; margin: 0; padding: 0; word-wrap: break-word; }}"
        "p { margin: 4px 0 6px 0; word-wrap: break-word; }"
        f"h1 {{ color: {c['accent']}; font-size: 17px; font-weight: 700; margin: 8px 0 4px 0; }}"
        f"h2 {{ color: {c['accent']}; font-size: 15px; font-weight: 700; margin: 7px 0 4px 0; }}"
        f"h3, h4 {{ color: {c['accent_bright']}; font-size: 13px; font-weight: 700; margin: 6px 0 3px 0; }}"
        f"a {{ color: {c['accent']}; text-decoration: underline; word-wrap: break-word; }}"
        f"code {{ background-color: {c['bg_surface']}; color: {c['accent_bright']}; font-family: monospace; font-size: 12px; padding: 1px 4px; word-wrap: break-word; }}"
        f"pre {{ background-color: {c['bg_canvas']}; color: {c['text_primary']}; border: 1px solid {c['bg_hover']}; padding: 8px 10px; "
        "font-family: monospace; font-size: 12px; white-space: pre-wrap; word-wrap: break-word; margin: 6px 0; }"
        f"blockquote {{ border-left: 3px solid {c['accent']}; padding-left: 8px; color: {c['text_secondary']}; margin: 5px 0; }}"
        "ul, ol { margin: 4px 0 6px 16px; padding: 0; }"
        "li { margin: 2px 0; word-wrap: break-word; }"
        "table { border-collapse: collapse; margin: 6px 0; width: 100%; table-layout: fixed; }"
        f"th {{ background-color: {c['bg_surface']}; color: {c['accent_bright']}; font-weight: 700; border: 1px solid {c['bg_hover']}; padding: 4px 8px; text-align: left; word-wrap: break-word; }}"
        f"td {{ border: 1px solid {c['bg_hover']}; padding: 4px 8px; word-wrap: break-word; }}"
        f"hr {{ border: 0; border-top: 1px solid {c['bg_hover']}; margin: 8px 0; }}"
    )
    return f"<html><head><style>{css}</style></head><body>{body_html}</body></html>"


class _NoScrollMarkdownBrowser(QTextBrowser):
    # Inner QTextBrowser that never captures wheel scrolling so the outer chat transcript scrolls smoothly
    def wheelEvent(self, event: Any) -> None:
        event.ignore()


class MarkdownBubbleView(QFrame):
    # Full-height auto-sizing Markdown bubble container that never clips or scrolls vertically
    def __init__(self, md_text: str, max_width: int = 560, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._max_bubble_width: int = max_width
        self._raw_md_text: str = str(md_text or "")
        self._pad_x: int = 14
        self._pad_y: int = 10

        self.setObjectName("mdBubbleFrame")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        outer_layout: QVBoxLayout = QVBoxLayout(self)
        outer_layout.setContentsMargins(self._pad_x, self._pad_y, self._pad_x, self._pad_y)
        outer_layout.setSpacing(0)

        self._browser: _NoScrollMarkdownBrowser = _NoScrollMarkdownBrowser(self)
        self._browser.setOpenExternalLinks(True)
        self._browser.setFrameShape(QFrame.Shape.NoFrame)
        self._browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._browser.setReadOnly(True)
        self._browser.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.LinksAccessibleByMouse
        )
        self._browser.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._browser.document().setDocumentMargin(0.0)
        outer_layout.addWidget(self._browser)

        self._browser.document().contentsChanged.connect(self._sync_height)
        self.refresh_theme()
        QTimer.singleShot(0, self._sync_height)

    def refresh_theme(self) -> None:
        # Re-applies active OKLCH theme tokens to bubble frame and rendered Markdown HTML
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
        self._browser.setStyleSheet(
            f"QTextBrowser {{ background: transparent; color: {c['text_primary']}; border: none; padding: 0; margin: 0; font-size: 13px; }}"
        )
        self._browser.setHtml(render_markdown_to_html(self._raw_md_text))
        self._sync_height()

    def set_max_bubble_width(self, max_width: int) -> None:
        # Updates bubble wrapping width dynamically when the chat window is resized
        new_max: int = max(180, int(max_width))
        if new_max != self._max_bubble_width:
            self._max_bubble_width = new_max
            self._sync_height()

    def set_markdown(self, md_text: str) -> None:
        # Updates rendered Markdown content incrementally (used during live token streaming)
        self._raw_md_text = str(md_text or "")
        self._browser.setHtml(render_markdown_to_html(self._raw_md_text))
        self._sync_height()

    def _sync_height(self) -> None:
        # Computes exact full wrapped document height so no text is ever clipped or internally scrolled
        inner_max: int = max(140, self._max_bubble_width - (self._pad_x * 2))
        doc = self._browser.document()
        doc.setTextWidth(-1.0)
        ideal_w: float = doc.idealWidth()
        target_text_w: int = int(min(float(inner_max), max(96.0, math.ceil(ideal_w) + 6.0)))
        doc.setTextWidth(float(target_text_w))
        layout_size = doc.documentLayout().documentSize()
        content_h: int = max(22, int(math.ceil(layout_size.height())) + 8)
        self._browser.setFixedSize(target_text_w, content_h)
        self.setFixedSize(target_text_w + (self._pad_x * 2), content_h + (self._pad_y * 2))

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        self._sync_height()


class CollapsibleMessageCard(QFrame):
    # Expandable message bubble used for system prompts, memory notices, and tool outputs
    def __init__(
        self,
        role_tag: str,
        summary_title: str,
        full_content: str,
        accent_color: str = "accent",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._is_expanded: bool = False
        self._summary_title: str = summary_title
        self._accent_color: str = accent_color or "accent"

        self.setObjectName("collapsibleCard")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        layout: QVBoxLayout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(6)

        top_row: QHBoxLayout = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)

        self.tag_lbl: QLabel = QLabel(role_tag.upper())
        top_row.addWidget(self.tag_lbl)

        escaped_title: str = self._summary_title.replace("&", "&&")
        self.btn_toggle: QPushButton = QPushButton(f"▸ {escaped_title} (Click to expand)")
        self.btn_toggle.setMinimumWidth(0)
        self.btn_toggle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.btn_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle.clicked.connect(self._toggle_expand)
        top_row.addWidget(self.btn_toggle, 1)

        layout.addLayout(top_row)

        self.body_lbl: QLabel = QLabel(full_content)
        self.body_lbl.setMinimumWidth(0)
        self.body_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.body_lbl.setWordWrap(True)
        self.body_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body_lbl.setVisible(False)
        layout.addWidget(self.body_lbl)

        self.refresh_theme()

    def refresh_theme(self) -> None:
        from core.theme import color_with_alpha, get_colors

        c = get_colors()
        raw_acc: str = str(self._accent_color or "accent").strip()
        if raw_acc.lower() in ("accent", "#38bdf8"):
            resolved_accent: str = c["accent"]
        elif raw_acc.lower() in ("success", "#10b981"):
            resolved_accent = c["success"]
        elif raw_acc.lower() in ("text_muted", "#94a3b8"):
            resolved_accent = c["text_muted"]
        else:
            resolved_accent = c.get(raw_acc, raw_acc)

        self.setStyleSheet(
            f"""
            QFrame#collapsibleCard {{
                background-color: {color_with_alpha(c['bg_tool_bubble'], 0.78)};
                border: 1px dashed {color_with_alpha(resolved_accent, 0.38)};
                border-radius: 10px;
            }}
            """
        )
        self.tag_lbl.setStyleSheet(
            f"background-color: {color_with_alpha(resolved_accent, 0.16)}; color: {resolved_accent}; "
            "border-radius: 4px; padding: 2px 6px; font-size: 9px; font-weight: 700; font-family: monospace; border: none;"
        )
        self.btn_toggle.setStyleSheet(
            f"""
            QPushButton {{
                text-align: left;
                background: transparent;
                color: {c['text_secondary']};
                font-size: 11px;
                font-weight: 600;
                border: none;
                padding: 0;
            }}
            QPushButton:hover {{
                color: {c['text_primary']};
            }}
            """
        )
        self.body_lbl.setStyleSheet(
            f"color: {c['text_primary']}; font-size: 11px; font-family: monospace; "
            f"background-color: {color_with_alpha(c['bg_canvas'], 0.78)}; "
            f"border: 1px solid {c['border_subtle']}; border-radius: 6px; padding: 8px;"
        )

    def _toggle_expand(self) -> None:
        # Toggles visibility of the full system or tool payload
        self._is_expanded = not self._is_expanded
        self.body_lbl.setVisible(self._is_expanded)
        escaped_title: str = self._summary_title.replace("&", "&&")
        if self._is_expanded:
            self.btn_toggle.setText(f"▾ {escaped_title} (Click to collapse)")
        else:
            self.btn_toggle.setText(f"▸ {escaped_title} (Click to expand)")
