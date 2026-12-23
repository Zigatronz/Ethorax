from __future__ import annotations
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from core.llm.mermaid_fixer import fix_mermaid_blocks
from core.llm.thinking_engine import strip_think_tags


_PATCH_BLOCK_RE: re.Pattern[str] = re.compile(
    r"<{5,9}\s*SEARCH[ \t]*\r?\n([\s\S]*?)\r?\n={5,9}[ \t]*\r?\n([\s\S]*?)\r?\n>{5,9}\s*REPLACE",
    flags=re.MULTILINE,
)


def parse_search_replace_blocks(llm_output: str) -> List[Tuple[str, str]]:
    # Strips <think> tags and extracts structured SEARCH/REPLACE patch blocks from LLM output
    cleaned: str = strip_think_tags(str(llm_output or ""))
    matches: List[Tuple[str, str]] = []
    for m in _PATCH_BLOCK_RE.finditer(cleaned):
        search_txt: str = m.group(1).replace("\r\n", "\n")
        replace_txt: str = m.group(2).replace("\r\n", "\n")
        matches.append((search_txt, replace_txt))
    return matches


def apply_exact_context_patch(
    target_file: Path,
    blocks: List[Tuple[str, str]],
    workspace_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    # Validates count == 1 for every SEARCH block and applies exact replacements atomically without creating .bak files
    resolved_target: Path = Path(target_file).resolve()
    if workspace_dir is not None:
        resolved_root: Path = Path(workspace_dir).resolve()
        try:
            resolved_target.relative_to(resolved_root)
        except ValueError:
            return {
                "status": "FAILED",
                "applied_blocks": 0,
                "changes": "",
                "error": f"Security guardrail: target path '{target_file}' escapes workspace root.",
            }

    if not blocks:
        return {
            "status": "FAILED",
            "applied_blocks": 0,
            "changes": "",
            "error": "No valid <<<<<<< SEARCH / ======= / >>>>>>> REPLACE patch blocks found in LLM output.",
        }

    # Allow creating a brand-new module ONLY when file does not exist and SEARCH block is empty
    if not resolved_target.exists():
        if len(blocks) == 1 and blocks[0][0].strip() == "":
            resolved_target.parent.mkdir(parents=True, exist_ok=True)
            new_content: str = blocks[0][1]
            resolved_target.write_text(new_content, encoding="utf-8")
            return {
                "status": "SUCCESS",
                "applied_blocks": 1,
                "changes": f"Created new file '{resolved_target.name}' ({len(new_content.splitlines())} lines).",
                "error": "",
            }
        return {
            "status": "FAILED",
            "applied_blocks": 0,
            "changes": "",
            "error": f"Target file '{resolved_target}' does not exist and SEARCH block is non-empty.",
        }

    try:
        original_raw: str = resolved_target.read_text(encoding="utf-8")
    except Exception as exc:
        return {
            "status": "FAILED",
            "applied_blocks": 0,
            "changes": "",
            "error": f"Could not read target file '{resolved_target}': {exc}",
        }

    newline_style: str = "\r\n" if "\r\n" in original_raw else "\n"
    working_text: str = original_raw.replace("\r\n", "\n")

    change_summaries: List[str] = []
    for idx, (search_block, replace_block) in enumerate(blocks, start=1):
        if not search_block:
            return {
                "status": "FAILED",
                "applied_blocks": 0,
                "changes": "",
                "error": f"Patch block #{idx} has an empty SEARCH section for existing file '{resolved_target.name}'.",
            }
        match_count: int = working_text.count(search_block)
        if match_count != 1:
            return {
                "status": "FAILED",
                "applied_blocks": 0,
                "changes": "",
                "error": (
                    f"Exact-context match failure on block #{idx} in '{resolved_target.name}': "
                    f"expected count == 1, got count == {match_count}."
                ),
            }
        working_text = working_text.replace(search_block, replace_block, 1)
        s_lines: int = len(search_block.splitlines())
        r_lines: int = len(replace_block.splitlines())
        change_summaries.append(f"Block #{idx}: replaced {s_lines} line(s) -> {r_lines} line(s)")

    final_text: str = working_text if newline_style == "\n" else working_text.replace("\n", "\r\n")
    try:
        resolved_target.write_text(final_text, encoding="utf-8")
    except Exception as exc:
        return {
            "status": "FAILED",
            "applied_blocks": 0,
            "changes": "",
            "error": f"Failed writing patched file '{resolved_target}': {exc}",
        }

    return {
        "status": "SUCCESS",
        "applied_blocks": len(blocks),
        "changes": "; ".join(change_summaries),
        "error": "",
    }
