from __future__ import annotations
import html as html_lib
import re
from typing import List, Optional
from core.theme import get_colors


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


def _split_pipe_row(line: str) -> List[str]:
    stripped: str = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    cells: List[str] = []
    cur: List[str] = []
    escaped_char: bool = False
    for ch in stripped:
        if escaped_char:
            cur.append(ch)
            escaped_char = False
        elif ch == "\\":
            escaped_char = True
        elif ch == "|":
            cells.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    cells.append("".join(cur).strip())
    return cells


def _parse_align_cells(sep_line: str) -> Optional[List[str]]:
    cells: List[str] = _split_pipe_row(sep_line)
    if not cells:
        return None
    aligns: List[str] = []
    for cell in cells:
        token: str = cell.replace(" ", "")
        if not re.fullmatch(r":?-{3,}:?", token):
            return None
        if token.startswith(":") and token.endswith(":"):
            aligns.append("center")
        elif token.endswith(":"):
            aligns.append("right")
        else:
            aligns.append("left")
    return aligns


def _normalize_markdown_tables(md_text: str) -> str:
    # Ensures pipe tables are separated from surrounding prose so Markdown parsers recognize them reliably
    lines: List[str] = str(md_text or "").replace("\r\n", "\n").split("\n")
    out: List[str] = []
    in_fence: bool = False
    i: int = 0
    n: int = len(lines)

    while i < n:
        line: str = lines[i]
        stripped: str = line.strip()
        if re.match(r"^(```|~~~)", stripped):
            in_fence = not in_fence
            out.append(line)
            i += 1
            continue

        if not in_fence and "|" in line and (i + 1) < n and "|" in lines[i + 1]:
            aligns: Optional[List[str]] = _parse_align_cells(lines[i + 1])
            if aligns is not None:
                if out and out[-1].strip() != "":
                    out.append("")
                out.append(line)
                out.append(lines[i + 1])
                i += 2
                while i < n and "|" in lines[i] and lines[i].strip():
                    out.append(lines[i])
                    i += 1
                if i < n and lines[i].strip() != "":
                    out.append("")
                continue

        out.append(line)
        i += 1

    return "\n".join(out)


def _format_inline_fallback(text: str) -> str:
    escaped: str = html_lib.escape(text)
    escaped = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<em>\1</em>", escaped)
    escaped = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", r'<a href="\2">\1</a>', escaped)
    return escaped


def _fallback_markdown_to_html(md_text: str) -> str:
    # Zero-dependency standard Markdown-to-HTML converter with pipe-table support
    text: str = _normalize_markdown_tables(str(md_text or ""))
    code_blocks: List[str] = []

    def _stash_code(match: re.Match[str]) -> str:
        code_body: str = html_lib.escape(match.group(2))
        idx: int = len(code_blocks)
        code_blocks.append(f"<pre><code>{code_body}</code></pre>")
        return f"@@ETHORAXCODE{idx}@@"

    text = re.sub(r"```([a-zA-Z0-9_+-]*)\n?(.*?)```", _stash_code, text, flags=re.DOTALL)
    text = re.sub(r"!\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)", "", text)

    lines: List[str] = text.split("\n")
    out_lines: List[str] = []
    in_ul: bool = False
    i: int = 0
    n: int = len(lines)

    while i < n:
        line: str = lines[i]
        if "|" in line and (i + 1) < n and "|" in lines[i + 1]:
            aligns: Optional[List[str]] = _parse_align_cells(lines[i + 1])
            if aligns is not None:
                if in_ul:
                    out_lines.append("</ul>")
                    in_ul = False
                headers: List[str] = _split_pipe_row(line)
                col_count: int = max(len(headers), len(aligns))
                tbl_parts: List[str] = ["<table><thead><tr>"]
                for c_idx in range(col_count):
                    h_txt: str = headers[c_idx] if c_idx < len(headers) else ""
                    al: str = aligns[c_idx] if c_idx < len(aligns) else "left"
                    tbl_parts.append(f'<th align="{al}">{_format_inline_fallback(h_txt)}</th>')
                tbl_parts.append("</tr></thead><tbody>")
                i += 2
                while i < n and "|" in lines[i] and lines[i].strip():
                    row_cells: List[str] = _split_pipe_row(lines[i])
                    tbl_parts.append("<tr>")
                    for c_idx in range(col_count):
                        cell_txt: str = row_cells[c_idx] if c_idx < len(row_cells) else ""
                        al = aligns[c_idx] if c_idx < len(aligns) else "left"
                        tbl_parts.append(f'<td align="{al}">{_format_inline_fallback(cell_txt)}</td>')
                    tbl_parts.append("</tr>")
                    i += 1
                tbl_parts.append("</tbody></table>")
                out_lines.append("".join(tbl_parts))
                continue

        m_li = re.match(r"^\s*[-*]\s+(.+)$", line)
        if m_li:
            if not in_ul:
                out_lines.append("<ul>")
                in_ul = True
            out_lines.append(f"<li>{_format_inline_fallback(m_li.group(1))}</li>")
            i += 1
            continue

        if in_ul:
            out_lines.append("</ul>")
            in_ul = False

        formatted_line: str = _format_inline_fallback(line)
        formatted_line = re.sub(r"^####\s+(.+)$", r"<h4>\1</h4>", formatted_line)
        formatted_line = re.sub(r"^###\s+(.+)$", r"<h3>\1</h3>", formatted_line)
        formatted_line = re.sub(r"^##\s+(.+)$", r"<h2>\1</h2>", formatted_line)
        formatted_line = re.sub(r"^#\s+(.+)$", r"<h1>\1</h1>", formatted_line)
        formatted_line = re.sub(r"^&gt;\s?(.*)$", r"<blockquote>\1</blockquote>", formatted_line)
        out_lines.append(formatted_line)
        i += 1

    if in_ul:
        out_lines.append("</ul>")

    html_body: str = "<br/>".join(out_lines)
    html_body = re.sub(r"(</h[1-4]>|</ul>|</blockquote>|</table>)<br/>", r"\1", html_body)
    html_body = re.sub(r"<br/>(<ul>|<h[1-4]>|<blockquote>|<table>)", r"\1", html_body)

    for idx, block_html in enumerate(code_blocks):
        html_body = html_body.replace(f"@@ETHORAXCODE{idx}@@", block_html)
    return html_body


def render_markdown_to_html(md_text: str) -> str:
    # Converts standard Markdown text into styled dark-mode HTML suitable for QTextBrowser rendering
    raw_text: str = str(md_text or "")
    cleaned_md: str = re.sub(r"!\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)", "", raw_text).strip()
    normalized_md: str = _normalize_markdown_tables(cleaned_md)

    body_html: str = ""
    try:
        import markdown as md_lib

        body_html = md_lib.markdown(
            normalized_md,
            extensions=["fenced_code", "tables", "nl2br", "sane_lists"],
        )
    except ImportError:
        from core.dependencies import notify_missing_dependency

        notify_missing_dependency("markdown", feature_name="Rich Markdown chat rendering")
        body_html = _fallback_markdown_to_html(normalized_md)
    except Exception:
        body_html = _fallback_markdown_to_html(normalized_md)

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
        "table { border-collapse: collapse; margin: 8px 0; width: 100%; }"
        f"th {{ background-color: {c['bg_surface']}; color: {c['accent_bright']}; font-weight: 700; border: 1px solid {c['border']}; padding: 6px 10px; text-align: left; }}"
        f"td {{ border: 1px solid {c['border']}; padding: 6px 10px; color: {c['text_primary']}; }}"
        f"hr {{ border: 0; border-top: 1px solid {c['bg_hover']}; margin: 8px 0; }}"
    )
    return f"<html><head><style>{css}</style></head><body>{body_html}</body></html>"
