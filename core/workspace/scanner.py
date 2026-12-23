from __future__ import annotations
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
import pathspec


SKIP_WORKSPACE_DIRS: Set[str] = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "__pycache__",
    ".local_agent",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".next",
    ".nuxt",
    "userdata",
}

BINARY_SKIP_SUFFIXES: Set[str] = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".bmp",
    ".ico",
    ".pdf",
    ".zip",
    ".tar",
    ".gz",
    ".7z",
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".pyc",
    ".pyo",
    ".bin",
    ".wav",
    ".mp3",
    ".mp4",
    ".woff",
    ".woff2",
    ".ttf",
}


def _count_file_lines_fast(file_path: Path, max_bytes: int = 512 * 1024) -> int:
    # Counts text lines quickly while guarding against giant binary blobs
    try:
        size_b: int = file_path.stat().st_size
        if size_b == 0:
            return 0
        if size_b > max_bytes:
            return -1
        with open(file_path, "rb") as fh:
            data: bytes = fh.read()
        if b"\x00" in data[:4096]:
            return -1
        return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)
    except Exception:
        return -1


def generate_workspace_tree(
    workspace_dir: Path,
    state_dir_name: str = ".local_agent",
    max_files: int = 350,
) -> Tuple[str, List[Dict[str, Any]]]:
    # Scans workspace_dir, respecting .gitignore, writes
    # <workspace>/.local_agent/tree.txt, and returns it.
    root: Path = Path(workspace_dir).resolve()
    state_dir: Path = root / state_dir_name
    state_dir.mkdir(parents=True, exist_ok=True)

    # Load root .gitignore
    gitignore_path: Path = root / ".gitignore"
    gitignore_spec = None

    if gitignore_path.is_file():
        try:
            gitignore_spec = pathspec.PathSpec.from_lines(
                "gitwildmatch",
                gitignore_path.read_text(encoding="utf-8").splitlines(),
            )
        except Exception:
            gitignore_spec = None

    entries: List[Dict[str, Any]] = []
    truncated: bool = False

    for cur_root, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SKIP_WORKSPACE_DIRS
            and not d.startswith(".")
        )

        for fname in sorted(filenames):
            full_path: Path = Path(cur_root) / fname

            if full_path.suffix.lower() in BINARY_SKIP_SUFFIXES:
                continue

            try:
                rel_posix: str = full_path.relative_to(root).as_posix()

                # Respect .gitignore
                if gitignore_spec and gitignore_spec.match_file(rel_posix):
                    continue

                size_bytes: int = int(full_path.stat().st_size)

            except Exception:
                continue

            line_cnt: int = _count_file_lines_fast(full_path)

            entries.append(
                {
                    "path": rel_posix,
                    "bytes": size_bytes,
                    "lines": line_cnt,
                }
            )

            if len(entries) >= max_files:
                truncated = True
                break

        if truncated:
            break

    lines_out: List[str] = [
        f"WORKSPACE ROOT: {root.name}",
        f"FILES SCANNED: {len(entries)}"
        + (" (truncated at limit)" if truncated else ""),
        "",
        "RELATIVE_PATH | BYTES | LINES",
        "-" * 48,
    ]

    for item in entries:
        l_str: str = (
            str(item["lines"])
            if int(item["lines"]) >= 0
            else "binary/large"
        )
        lines_out.append(
            f"{item['path']} | {item['bytes']} B | {l_str} L"
        )

    tree_text: str = "\n".join(lines_out) + "\n"

    (state_dir / "tree.txt").write_text(
        tree_text,
        encoding="utf-8",
    )

    return tree_text, entries


def extract_relevant_code_slice(
    workspace_dir: Path,
    rel_path: str,
    symbol_hints: Optional[List[str]] = None,
    start_line: Optional[int] = None,
    end_line: Optional[int] = None,
    max_lines: int = 130,
) -> str:
    # Reads only the targeted section/functions + line context so prompt stays compact for 8GB VRAM
    root: Path = Path(workspace_dir).resolve()
    target: Path = (root / str(rel_path).lstrip("/\\")).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return "(Target path rejected: outside workspace scope)"

    if not target.is_file():
        return "(New file — does not exist yet on disk)"

    try:
        all_lines: List[str] = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception as exc:
        return f"(Failed reading target file: {exc})"

    total: int = len(all_lines)
    if total == 0:
        return "(Empty file — 0 lines)"

    if total <= max_lines:
        return "\n".join(f"{idx}: {ln}" for idx, ln in enumerate(all_lines, start=1))

    # Explicit line range slice
    if start_line is not None:
        s_idx: int = max(1, int(start_line) - 10)
        e_idx: int = min(total, int(end_line or (s_idx + max_lines - 1)) + 10)
        if (e_idx - s_idx + 1) > max_lines:
            e_idx = min(total, s_idx + max_lines - 1)
        snippet: List[str] = [f"{i}: {all_lines[i - 1]}" for i in range(s_idx, e_idx + 1)]
        return f"(Lines {s_idx}-{e_idx} of {total})\n" + "\n".join(snippet)

    # Symbol/function heuristic search slice
    clean_hints: List[str] = [
        str(h).strip()
        for h in (symbol_hints or [])
        if str(h).strip() and len(str(h).strip()) >= 3
    ]
    if clean_hints:
        hit_line: Optional[int] = None
        for idx, line_txt in enumerate(all_lines, start=1):
            low: str = line_txt.lower()
            if any(h.lower() in low for h in clean_hints):
                hit_line = idx
                break
        if hit_line is not None:
            head_cnt: int = min(25, total)
            head_block: List[str] = [f"{i}: {all_lines[i - 1]}" for i in range(1, head_cnt + 1)]
            win_start: int = max(head_cnt + 1, hit_line - 15)
            win_end: int = min(total, win_start + (max_lines - head_cnt) - 1)
            body_block: List[str] = [f"{i}: {all_lines[i - 1]}" for i in range(win_start, win_end + 1)]
            if win_start > head_cnt + 1:
                return "\n".join(head_block) + f"\n... (skipped lines {head_cnt + 1}-{win_start - 1}) ...\n" + "\n".join(body_block)
            return "\n".join(head_block + body_block)

    # Default compact head slice
    capped: List[str] = [f"{i}: {all_lines[i - 1]}" for i in range(1, min(total, max_lines) + 1)]
    return f"(First {len(capped)} of {total} lines)\n" + "\n".join(capped)


def extract_raw_slice_without_line_numbers(
    workspace_dir: Path,
    rel_path: str,
    symbol_hints: Optional[List[str]] = None,
    max_lines: int = 130,
) -> str:
    # Extracts exact verbatim source slice without line-number prefixes so SEARCH blocks copy verbatim
    numbered: str = extract_relevant_code_slice(
        workspace_dir=workspace_dir,
        rel_path=rel_path,
        symbol_hints=symbol_hints,
        max_lines=max_lines,
    )
    out_lines: List[str] = []
    for ln in numbered.splitlines():
        if ln.startswith("(") and ln.endswith(")"):
            out_lines.append(ln)
            continue
        if ln.startswith("... (skipped lines"):
            out_lines.append(ln)
            continue
        out_lines.append(re.sub(r"^\d+:\s", "", ln))
    return "\n".join(out_lines)
