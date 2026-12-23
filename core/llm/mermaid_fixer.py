from __future__ import annotations
import re
from typing import List


def _fix_single_mermaid_block(mermaid_body: str) -> str:
    # Repairs common qwen3:8b Mermaid syntax errors line-by-line inside a fenced mermaid block
    raw: str = str(mermaid_body or "").replace("\r\n", "\n")
    raw = (
        raw.replace("“", '"')
        .replace("”", '"')
        .replace("‘", "'")
        .replace("’", "'")
        .replace("—>", "-->")
        .replace("–>", "-->")
        .replace("→", "-->")
    )

    lines: List[str] = raw.split("\n")
    fixed_lines: List[str] = []
    in_pie: bool = False

    for line in lines:
        stripped: str = line.strip()
        if not stripped:
            fixed_lines.append(line)
            continue

        indent_len: int = len(line) - len(line.lstrip(" \t"))
        indent: str = line[:indent_len]

        if re.match(r"^pie\b", stripped, flags=re.IGNORECASE):
            in_pie = True
            fixed_lines.append(line)
            continue
        if re.match(r"^(?:flowchart|graph|sequenceDiagram|classDiagram|stateDiagram|erDiagram|gantt|xychart-beta|mindmap|timeline|gitGraph|quadrantChart|journey)\b", stripped, flags=re.IGNORECASE):
            in_pie = False

        # Fix unquoted title: title Quarterly Revenue -> title "Quarterly Revenue"
        m_title = re.match(r'^title\s+(.+)$', stripped, flags=re.IGNORECASE)
        if m_title is not None:
            t_val: str = m_title.group(1).strip()
            if t_val and not (
                (t_val.startswith('"') and t_val.endswith('"'))
                or (t_val.startswith("'") and t_val.endswith("'"))
            ):
                t_val_escaped: str = t_val.replace('"', "'")
                fixed_lines.append(f'{indent}title "{t_val_escaped}"')
                continue

        # Fix unbracketed x-axis list: x-axis Q1, Q2, Q3, Q4 -> x-axis [Q1, Q2, Q3, Q4]
        m_xaxis = re.match(r'^x-axis\s+(.+)$', stripped, flags=re.IGNORECASE)
        if m_xaxis is not None:
            x_val: str = m_xaxis.group(1).strip()
            if "," in x_val and not x_val.startswith("["):
                # Handle optional axis title before comma list, e.g. x-axis "Quarter" Q1, Q2
                m_prefixed = re.match(r'^("[^"]+"|\'[^\']+\')\s+(.+)$', x_val)
                if m_prefixed is not None:
                    axis_lbl: str = m_prefixed.group(1)
                    items_raw: str = m_prefixed.group(2).strip()
                    if not items_raw.startswith("["):
                        items_clean: str = ", ".join(p.strip() for p in items_raw.split(",") if p.strip())
                        fixed_lines.append(f"{indent}x-axis {axis_lbl} [{items_clean}]")
                        continue
                else:
                    items_clean = ", ".join(p.strip() for p in x_val.split(",") if p.strip())
                    fixed_lines.append(f"{indent}x-axis [{items_clean}]")
                    continue

        # Fix y-axis range operator: y-axis 0 to 100000 -> y-axis 0 --> 100000
        m_yaxis = re.match(r'^y-axis\s+(.+)$', stripped, flags=re.IGNORECASE)
        if m_yaxis is not None:
            y_val: str = m_yaxis.group(1).strip()
            y_fixed: str = re.sub(
                r'(-?\d+(?:\.\d+)?)\s+(?:to|until)\s+(-?\d+(?:\.\d+)?)',
                r'\1 --> \2',
                y_val,
                flags=re.IGNORECASE,
            )
            fixed_lines.append(f"{indent}y-axis {y_fixed}")
            continue

        # Fix unbracketed bar / line arrays: bar 120000, 150000 -> bar [120000, 150000]
        m_series = re.match(r'^(bar|line)\s+(.+)$', stripped, flags=re.IGNORECASE)
        if m_series is not None:
            kw: str = m_series.group(1).lower()
            vals_raw: str = m_series.group(2).strip()
            if not vals_raw.startswith("["):
                vals_clean: str = ", ".join(v.strip() for v in vals_raw.split(",") if v.strip())
                fixed_lines.append(f"{indent}{kw} [{vals_clean}]")
                continue

        # Fix unquoted pie slice labels: Category A : 40 -> "Category A" : 40
        if in_pie and ":" in stripped and not stripped.startswith(('"', "'", "%%", "title", "showData")):
            left_part, right_part = stripped.split(":", 1)
            left_clean: str = left_part.strip()
            right_clean: str = right_part.strip()
            if left_clean and right_clean and not (left_clean.startswith('"') and left_clean.endswith('"')):
                fixed_lines.append(f'{indent}"{left_clean.replace(chr(34), chr(39))}" : {right_clean}')
                continue

        fixed_lines.append(line)

    return "\n".join(fixed_lines).strip()


def fix_mermaid_blocks(markdown_text: str) -> str:
    # Auto-repairs Mermaid code fences produced by compact local LLMs such as qwen3:8b
    raw: str = str(markdown_text or "")
    if "```" not in raw:
        return raw

    pattern: str = r"```\s*mermaid\s*\n([\s\S]*?)```"

    def _replace_match(match: re.Match[str]) -> str:
        inner: str = match.group(1)
        fixed_inner: str = _fix_single_mermaid_block(inner)
        return f"```mermaid\n{fixed_inner}\n```"

    return re.sub(pattern, _replace_match, raw, flags=re.IGNORECASE)
