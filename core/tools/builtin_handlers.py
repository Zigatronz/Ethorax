from __future__ import annotations
import os
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from core.extensions_core.loader import extension_manager
from core.logger import logger
from core.notification import notification_manager, theme_manager
from core.tools.io_helpers import (
    _move_path_to_trash,
    _open_folder_in_file_manager,
    _resolve_io_path,
    _resolve_io_path_exact,
    _unique_non_conflicting_path,
)
from core.tools.registry import ToolHandler, register_core_tool, tool_registry
from core.ui.settings.config_store import (
    BASE_DIR,
    get_setting,
    load_settings,
    update_setting,
)


@register_core_tool("get_setting", ui_bound=False)
def _handle_get_setting(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    key: str = str(arguments.get("key", "")).strip()
    if not key or key.lower() == "all":
        return {"status": "success", "settings": load_settings()}, True
    val: Any = get_setting(key, None)
    if val is None:
        return {"status": "error", "message": f"Setting key '{key}' does not exist"}, True
    return {"status": "success", "key": key, "value": val}, True


@register_core_tool("change_setting", ui_bound=False)
def _handle_change_setting(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    key: str = str(arguments.get("key", "")).strip()
    value: Any = arguments.get("value", "")
    ok, msg = update_setting(key, value)
    if not ok:
        logger.warning(f"Core tool 'change_setting' failed for {key}={value}: {msg}")
        theme_manager.play_sound("error")
        return {"status": "error", "message": msg}, True
    logger.info(f"Core tool 'change_setting' updated {key} -> {value}: {msg}")
    return {"status": "success", "message": msg}, True


@register_core_tool("open_settings", ui_bound=True)
def _handle_open_settings(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    focus_tab: str = str(arguments.get("focus_tab", "general")).strip().lower()
    logger.info(f"Core tool 'open_settings' triggered with focus_tab='{focus_tab}'")
    return {"status": "success", "action": "open_settings", "focus_tab": focus_tab}, True


@register_core_tool("create_extension", ui_bound=True)
def _handle_create_extension(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    ext_name: str = str(arguments.get("ext_name", "")).strip()
    category: str = str(arguments.get("category", "utility")).strip()
    template_key: str = str(arguments.get("template") or arguments.get("template_key") or "default").strip().lower()
    description: str = str(arguments.get("description", "")).strip()
    if ext_name:
        from core.create_extension import scaffold_extension

        ok, ext_id, msg = scaffold_extension(
            ext_name=ext_name,
            category=category,
            template_id=template_key,
            description=description,
            open_folder_after=True,
        )
        if ok:
            return {
                "status": "success",
                "extension_id": ext_id,
                "message": msg,
                "path": f"extensions/{ext_id}",
            }, True
        theme_manager.play_sound("error")
        return {"status": "error", "message": msg}, True
    return {
        "status": "success",
        "action": "open_create_extension_wizard",
        "template_key": template_key,
        "category": category,
    }, True


@register_core_tool("manage_extension", ui_bound=True)
def _handle_manage_extension(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    ext_id: str = str(arguments.get("ext_id") or arguments.get("extension_id") or "").strip().lower()
    action_arg: str = str(arguments.get("action", "")).strip().lower()
    all_exts: Dict[str, Dict[str, Any]] = extension_manager.get_all_extensions()

    is_bulk: bool = action_arg in ("enable_all", "disable_all") or ext_id in ("all", "*")
    if is_bulk:
        bulk_enable: bool = action_arg == "enable_all" or (
            action_arg in ("enable", "") and ext_id in ("all", "*")
        )
        if action_arg == "disable":
            bulk_enable = False
        succeeded: List[str] = []
        failed: List[str] = []
        for eid in sorted(all_exts.keys()):
            ok_item: bool = (
                extension_manager.enable_extension(eid)
                if bulk_enable
                else extension_manager.disable_extension(eid)
            )
            if ok_item:
                succeeded.append(eid)
            else:
                failed.append(eid)
        verb: str = "enabled" if bulk_enable else "disabled"
        return {
            "status": "success" if not failed else "partial",
            "action": "enable_all" if bulk_enable else "disable_all",
            "affected_count": len(succeeded),
            "affected_extensions": succeeded,
            "failed_extensions": failed,
            "message": f"Bulk {verb} {len(succeeded)}/{len(all_exts)} extension(s).",
        }, True

    if action_arg in ("enable", "disable"):
        should_enable: bool = action_arg == "enable"
    else:
        enable_flag: Any = arguments.get("enable", True)
        should_enable = bool(enable_flag)
        if isinstance(enable_flag, str):
            should_enable = enable_flag.strip().lower() in ("true", "1", "yes", "enable", "enabled", "on")

    if ext_id not in all_exts:
        theme_manager.play_sound("error")
        return {
            "status": "error",
            "message": f"Extension '{ext_id}' not found. Available: {list(all_exts.keys())}",
        }, True

    if should_enable:
        success: bool = extension_manager.enable_extension(ext_id)
        action_str: str = "enabled"
    else:
        success = extension_manager.disable_extension(ext_id)
        action_str = "disabled"

    if success:
        return {"status": "success", "message": f"Extension '{ext_id}' has been {action_str}."}, True
    theme_manager.play_sound("error")
    return {"status": "error", "message": f"Failed to change state for extension '{ext_id}'."}, True


@register_core_tool("reload_extensions", ui_bound=True)
def _handle_reload_extensions(_arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    summary: Dict[str, Any] = extension_manager.reload_extensions()
    return {
        "status": "success",
        "action": "reload_extensions",
        "summary": summary,
        "message": f"Reloaded {summary.get('total', 0)} extensions ({summary.get('active', 0)} active).",
    }, True


@register_core_tool("restart_app", ui_bound=True)
def _handle_restart_app(_arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    logger.info("Core tool 'restart_app' triggered. Initiating application restart.")
    return {"status": "success", "action": "restart_app"}, False


@register_core_tool("restart_app_with_admin", ui_bound=True)
def _handle_restart_app_with_admin(_arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    import os

    if os.name != "nt":
        logger.warning("Core tool 'restart_app_with_admin' called on non-Windows platform.")
        theme_manager.play_sound("error")
        return {
            "status": "error",
            "message": "Tool 'restart_app_with_admin' is exclusive to Windows.",
        }, True
    logger.info("Core tool 'restart_app_with_admin' triggered. Initiating elevated Windows restart.")
    return {"status": "success", "action": "restart_app_with_admin"}, False


@register_core_tool("list_mesh_peers", ui_bound=False)
def _handle_list_mesh_peers(_arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.mesh.manager import mesh_manager

    start_ts: float = time.time()
    peers: List[Dict[str, Any]] = mesh_manager.get_paired_peers()
    local_id, local_host = mesh_manager.get_node_identity()
    is_running: bool = mesh_manager.is_running()
    elapsed_ms: float = (time.time() - start_ts) * 1000.0
    logger.debug(
        f"Core tool 'list_mesh_peers' resolved {len(peers)} paired peer(s) in {elapsed_ms:.1f}ms "
        f"(local='{local_host}', port={mesh_manager.active_mesh_port}, running={is_running})"
    )
    return {
        "status": "success",
        "local_node": {
            "node_id": local_id,
            "hostname": local_host,
            "port": mesh_manager.active_mesh_port,
            "running": is_running,
        },
        "peers": peers,
        "count": len(peers),
    }, True


@register_core_tool("send_remote_notification", ui_bound=False)
def _handle_send_remote_notification(
    arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    from core.mesh.manager import mesh_manager

    target_peer: str = str(arguments.get("target_peer", "")).strip()
    title: str = str(arguments.get("title", "Ethorax Mesh Notification")).strip()
    message: str = str(arguments.get("message", "")).strip()
    level: str = str(arguments.get("level", "notify")).strip().lower()
    if level not in ("notify", "warning", "error"):
        level = "notify"
    ok, resp, err = mesh_manager.send_rpc(
        target_peer=target_peer,
        action="notify",
        payload={"title": title, "message": message, "level": level},
        timeout=12.0,
    )
    if not ok:
        theme_manager.play_sound("error")
        return {"status": "error", "message": err}, True
    return {"status": "success", "target_peer": target_peer, "remote_response": resp}, True


@register_core_tool("run_remote_tool", ui_bound=False)
def _handle_run_remote_tool(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.mesh.manager import mesh_manager

    target_peer: str = str(arguments.get("target_peer", "")).strip()
    remote_tool: str = str(arguments.get("tool_name", "")).strip()
    remote_args: Dict[str, Any] = dict(arguments.get("arguments", {}) or {})
    ok, resp, err = mesh_manager.send_rpc(
        target_peer=target_peer,
        action="execute_tool",
        payload={"tool_name": remote_tool, "arguments": remote_args},
        timeout=25.0,
    )
    if not ok:
        theme_manager.play_sound("error")
        return {"status": "error", "message": err}, True
    return {"status": "success", "target_peer": target_peer, "remote_response": resp}, True


@register_core_tool("send_notification", ui_bound=False)
def _handle_send_notification(
    arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    title: str = str(arguments.get("title", "Ethorax Notification")).strip()
    message: str = str(arguments.get("message", "")).strip()
    level: str = str(arguments.get("level", "notify")).strip().lower()
    if level not in ("notify", "warning", "error"):
        level = "notify"
    notification_manager.notify(title=title, message=message, level=level)
    return {"status": "success", "message": f"Notification dispatched ({level}): {title}"}, True


@register_core_tool("web_search", ui_bound=False)
def _handle_web_search(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.searxng import searxng_manager

    if not searxng_manager.is_available():
        return {"status": "error", "message": "SearXNG online search is currently disabled or unavailable."}, True
    query_str: str = str(arguments.get("query", "")).strip()
    try:
        max_results: int = max(1, min(15, int(arguments.get("max_results", 6))))
    except Exception:
        max_results = 6
    categories: str = str(arguments.get("categories", "general")).strip() or "general"
    time_range: str = str(arguments.get("time_range", "")).strip()
    return searxng_manager.search(
        query=query_str,
        max_results=max_results,
        categories=categories,
        time_range=time_range,
    ), True


@register_core_tool("search_web_images", ui_bound=False)
def _handle_search_web_images(
    arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    from core.searxng import searxng_manager

    if not searxng_manager.is_available():
        return {"status": "error", "message": "SearXNG image search is currently disabled or unavailable."}, True
    query_str: str = str(arguments.get("query", "")).strip()
    try:
        max_results: int = max(1, min(6, int(arguments.get("max_results", 4))))
    except Exception:
        max_results = 4
    return searxng_manager.search_images(query=query_str, max_results=max_results), True


@register_core_tool("fetch_webpage", ui_bound=False)
def _handle_fetch_webpage(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.deep_research import fetch_webpage_markdown
    from core.llm.ollama_workers import resolve_vram_aware_num_ctx

    target_url: str = str(arguments.get("url", "")).strip()
    if target_url and not target_url.lower().startswith(("http://", "https://")) and target_url.lower().startswith("www."):
        target_url = f"https://{target_url}"

    # Cap webpage output relative to active VRAM-aware context budget (~25% of num_ctx in chars)
    active_ctx: int = resolve_vram_aware_num_ctx()
    vram_safe_cap: int = max(2000, min(16000, int(active_ctx)))
    default_cap: int = min(4000, vram_safe_cap)
    raw_limit: Any = arguments.get("max_chars")
    if raw_limit is None:
        raw_limit = arguments.get("max_length")
    try:
        requested_chars: int = int(raw_limit) if raw_limit is not None else default_cap
        max_chars: int = max(500, min(vram_safe_cap, requested_chars))
    except Exception:
        max_chars = default_cap
    return fetch_webpage_markdown(target_url, max_chars=max_chars), True


@register_core_tool("deep_research", ui_bound=False)
def _handle_deep_research(
    arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    from core.deep_research import deep_research_engine
    from core.searxng import searxng_manager

    if not searxng_manager.is_available():
        return {
            "status": "error",
            "message": "Deep Research requires an approved SearXNG instance to be active.",
        }, True

    topic_str: str = str(arguments.get("topic") or "").strip()

    max_iters: Optional[int] = None
    raw_max_iterations: Any = arguments.get("max_iterations")

    if raw_max_iterations is not None:
        try:
            parsed_iterations: int = int(str(raw_max_iterations).strip())
            max_iters = max(1, min(8, parsed_iterations))
        except (ValueError, TypeError, OverflowError):
            max_iters = None

    return deep_research_engine.run_research(
        topic=topic_str,
        max_iterations=max_iters,
    ), True


@register_core_tool("analyze_image", ui_bound=False)
def _handle_analyze_image(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.llm.submodels import run_vlm_image_analysis

    img_path: str = str(arguments.get("image_path", "")).strip()
    question: str = str(arguments.get("question", "")).strip()
    if not img_path:
        return {"status": "error", "message": "Missing required 'image_path' argument."}, True
    return run_vlm_image_analysis(image_path=img_path, question=question), True


@register_core_tool("list_chat_sessions", ui_bound=False)
def _handle_list_chat_sessions(
    arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    from core.llm.session_manager import chat_session_manager

    try:
        limit_val: int = max(1, min(100, int(arguments.get("limit", 20))))
    except Exception:
        limit_val = 20
    all_sessions: List[Dict[str, Any]] = chat_session_manager.list_sessions()
    return {
        "status": "success",
        "active_session_id": chat_session_manager.active_session_id,
        "total_sessions": len(all_sessions),
        "sessions": all_sessions[:limit_val],
    }, True


@register_core_tool("get_session_info", ui_bound=False)
def _handle_get_session_info(
    arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    from core.llm.session_manager import chat_session_manager

    req_id: str = str(arguments.get("session_id", "")).strip()
    info: Optional[Dict[str, Any]] = chat_session_manager.get_session_info(req_id)
    if info is None:
        return {"status": "error", "message": f"Chat session '{req_id}' not found."}, True
    return {"status": "success", "session": info}, True


@register_core_tool("read_pdf", ui_bound=False)
def _handle_read_pdf(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.llm.attachments import extract_pdf_markdown

    pdf_path: str = str(arguments.get("pdf_path", "")).strip()
    pages_spec: str = str(arguments.get("pages", "") or "").strip()
    try:
        max_chars_val: int = max(1000, min(60000, int(arguments.get("max_chars", 16000))))
    except Exception:
        max_chars_val = 16000
    if not pdf_path:
        return {"status": "error", "message": "Missing required 'pdf_path' argument."}, True
    return extract_pdf_markdown(pdf_path=pdf_path, pages=pages_spec, max_chars=max_chars_val), True


@register_core_tool("list_dir", ui_bound=False)
def _handle_list_dir(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    raw_path: str = str(arguments.get("path", ".")).strip() or "."
    include_hidden: bool = bool(arguments.get("include_hidden", False))
    try:
        max_entries: int = max(1, min(500, int(arguments.get("max_entries", 200))))
    except Exception:
        max_entries = 200

    target: Path = _resolve_io_path(raw_path)
    if not target.exists():
        return {"status": "error", "message": f"Directory not found: '{target}'"}, True
    if not target.is_dir():
        return {"status": "error", "message": f"Path is not a directory: '{target}'"}, True

    entries: List[Dict[str, Any]] = []
    truncated: bool = False
    try:
        with os.scandir(target) as it:
            sorted_items = sorted(it, key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
            for entry in sorted_items:
                if not include_hidden and entry.name.startswith("."):
                    continue
                if len(entries) >= max_entries:
                    truncated = True
                    break
                try:
                    st = entry.stat(follow_symlinks=False)
                    is_dir: bool = entry.is_dir(follow_symlinks=False)
                    entries.append({
                        "name": entry.name,
                        "type": "directory" if is_dir else "file",
                        "size_bytes": 0 if is_dir else int(st.st_size),
                        "modified": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                    })
                except OSError as item_exc:
                    entries.append({
                        "name": entry.name,
                        "type": "unknown",
                        "error": str(item_exc),
                    })
    except PermissionError:
        return {"status": "error", "message": f"Permission denied reading directory: '{target}'"}, True
    except Exception as exc:
        return {"status": "error", "message": f"Failed to list directory '{target}': {exc}"}, True

    return {
        "status": "success",
        "path": str(target),
        "count": len(entries),
        "truncated": truncated,
        "entries": entries,
    }, True


@register_core_tool("read_file", ui_bound=False)
def _handle_read_file(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    raw_path: str = str(arguments.get("path", "")).strip()
    if not raw_path:
        return {"status": "error", "message": "Missing required 'path' argument."}, True

    target: Path = _resolve_io_path(raw_path)
    if not target.exists():
        return {"status": "error", "message": f"File not found: '{target}'"}, True
    if not target.is_file():
        return {"status": "error", "message": f"Path is not a regular file: '{target}'"}, True

    try:
        max_chars: int = max(256, min(100000, int(arguments.get("max_chars", 24000))))
    except Exception:
        max_chars = 24000

    start_line_raw: Any = arguments.get("start_line")
    end_line_raw: Any = arguments.get("end_line")
    start_line: Optional[int] = None
    end_line: Optional[int] = None
    try:
        if start_line_raw is not None:
            start_line = max(1, int(start_line_raw))
        if end_line_raw is not None:
            end_line = max(1, int(end_line_raw))
    except Exception:
        start_line = None
        end_line = None

    try:
        raw_bytes: bytes = target.read_bytes()
        if b"\x00" in raw_bytes[:4096]:
            return {
                "status": "error",
                "path": str(target),
                "size_bytes": len(raw_bytes),
                "message": "Binary file detected; read_file only reads text-based files.",
            }, True
        text: str = raw_bytes.decode("utf-8", errors="replace")
    except PermissionError:
        return {"status": "error", "message": f"Permission denied reading file: '{target}'"}, True
    except Exception as exc:
        return {"status": "error", "message": f"Failed to read file '{target}': {exc}"}, True

    lines: List[str] = text.splitlines()
    total_lines: int = len(lines)
    if start_line is not None or end_line is not None:
        s_idx: int = (start_line - 1) if start_line is not None else 0
        e_idx: int = end_line if end_line is not None else total_lines
        selected_lines: List[str] = lines[s_idx:e_idx]
        text = "\n".join(selected_lines)

    truncated: bool = len(text) > max_chars
    if truncated:
        text = text[:max_chars]

    return {
        "status": "success",
        "path": str(target),
        "size_bytes": target.stat().st_size,
        "total_lines": total_lines,
        "truncated": truncated,
        "content": text,
    }, True


@register_core_tool("write_file", ui_bound=False)
def _handle_write_file(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    raw_path: str = str(arguments.get("path", "")).strip()
    if not raw_path:
        return {"status": "error", "message": "Missing required 'path' argument."}, True

    content: str = str(arguments.get("content", ""))
    mode: str = str(arguments.get("mode", "overwrite")).strip().lower()
    if mode not in ("overwrite", "append"):
        return {"status": "error", "message": "Invalid 'mode'. Must be 'overwrite' or 'append'."}, True

    create_dirs: bool = bool(arguments.get("create_dirs", True))
    target: Path = _resolve_io_path(raw_path)

    if target.exists() and target.is_dir():
        return {"status": "error", "message": f"Cannot write file; path is an existing directory: '{target}'"}, True

    try:
        if create_dirs:
            target.parent.mkdir(parents=True, exist_ok=True)
        elif not target.parent.is_dir():
            return {"status": "error", "message": f"Parent directory does not exist: '{target.parent}'"}, True

        file_mode: str = "a" if mode == "append" else "w"
        with open(target, file_mode, encoding="utf-8") as fh:
            fh.write(content)
    except PermissionError:
        return {"status": "error", "message": f"Permission denied writing file: '{target}'"}, True
    except Exception as exc:
        return {"status": "error", "message": f"Failed to write file '{target}': {exc}"}, True

    return {
        "status": "success",
        "path": str(target),
        "mode": mode,
        "bytes_written": len(content.encode("utf-8")),
        "total_size_bytes": target.stat().st_size,
    }, True


@register_core_tool("move_path", ui_bound=False)
def _handle_move_path(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    raw_src: str = str(arguments.get("source", "") or arguments.get("src", "")).strip()
    raw_dst: str = str(arguments.get("destination", "") or arguments.get("dest", "") or arguments.get("dst", "")).strip()
    if not raw_src:
        return {"status": "error", "message": "Missing required 'source' argument."}, True
    if not raw_dst:
        return {"status": "error", "message": "Missing required 'destination' argument."}, True

    create_dirs: bool = bool(arguments.get("create_dirs", True))
    into_directory: bool = bool(arguments.get("into_directory", False))
    conflict_policy: str = str(arguments.get("conflict_policy", "")).strip().lower()
    if not conflict_policy:
        conflict_policy = "overwrite" if bool(arguments.get("overwrite", False)) else "error"
    if conflict_policy not in ("error", "rename", "overwrite"):
        return {
            "status": "error",
            "message": "Invalid 'conflict_policy'. Must be 'error', 'rename', or 'overwrite'.",
        }, True

    src: Path = _resolve_io_path_exact(raw_src)
    if not src.exists() and not src.is_symlink():
        return {"status": "error", "message": f"Source path does not exist: '{src}'"}, True

    is_dir: bool = src.is_dir() and not src.is_symlink()
    item_type: str = "directory" if is_dir else "file"

    dst_has_trailing_sep: bool = raw_dst.endswith(("/", "\\"))
    dst_base: Path = _resolve_io_path_exact(raw_dst)

    if dst_base.exists() and dst_base.is_dir() and not dst_base.is_symlink():
        final_dest: Path = dst_base / src.name
    elif dst_has_trailing_sep or into_directory:
        if create_dirs:
            try:
                dst_base.mkdir(parents=True, exist_ok=True)
            except Exception as exc:
                return {"status": "error", "message": f"Failed to create destination directory '{dst_base}': {exc}"}, True
        elif not dst_base.is_dir():
            return {"status": "error", "message": f"Destination directory does not exist: '{dst_base}'"}, True
        final_dest = dst_base / src.name
    else:
        final_dest = dst_base

    # No-op check when source and final destination are identical
    if str(src) == str(final_dest):
        return {
            "status": "success",
            "action": "unchanged",
            "item_type": item_type,
            "source": str(src),
            "destination": str(final_dest),
            "message": f"Source and destination are identical: '{src}'",
        }, True

    # Detect case-only rename on case-insensitive filesystems (e.g. Windows NTFS)
    is_case_only_rename: bool = False
    try:
        if (final_dest.exists() or final_dest.is_symlink()) and os.path.samefile(src, final_dest):
            is_case_only_rename = True
    except OSError:
        is_case_only_rename = False

    # Prevent moving a directory into itself or one of its descendants
    if is_dir and not is_case_only_rename:
        try:
            final_dest.resolve().relative_to(src.resolve())
            return {
                "status": "error",
                "message": f"Cannot move directory '{src}' into itself ('{final_dest}').",
            }, True
        except ValueError:
            pass

    if not is_case_only_rename and (final_dest.exists() or final_dest.is_symlink()):
        if conflict_policy == "rename":
            final_dest = _unique_non_conflicting_path(final_dest)
        elif conflict_policy == "overwrite":
            ok_trash, _method, trash_msg = _move_path_to_trash(final_dest)
            if not ok_trash:
                return {
                    "status": "error",
                    "message": f"Could not move existing target '{final_dest}' to Trash before overwrite: {trash_msg}",
                }, True
        else:
            return {
                "status": "error",
                "message": (
                    f"Destination already exists: '{final_dest}'. "
                    "Use conflict_policy='rename' or conflict_policy='overwrite'."
                ),
            }, True

    try:
        if create_dirs:
            final_dest.parent.mkdir(parents=True, exist_ok=True)
        elif not final_dest.parent.is_dir():
            return {"status": "error", "message": f"Destination parent directory does not exist: '{final_dest.parent}'"}, True

        last_perm_exc: Optional[Exception] = None
        for attempt in range(3):
            try:
                if is_case_only_rename:
                    os.rename(str(src), str(final_dest))
                else:
                    shutil.move(str(src), str(final_dest))
                last_perm_exc = None
                break
            except PermissionError as perm_exc:
                last_perm_exc = perm_exc
                if attempt < 2:
                    time.sleep(0.25)
        if last_perm_exc is not None:
            return {
                "status": "error",
                "locked": True,
                "message": f"Permission denied / file locked moving '{src}' to '{final_dest}': {last_perm_exc}",
            }, True
    except Exception as exc:
        return {"status": "error", "message": f"Failed to move '{src}' to '{final_dest}': {exc}"}, True

    action_label: str = "renamed" if src.parent == final_dest.parent else "moved"
    logger.info(f"Core tool 'move_path' {action_label} {item_type}: '{src}' -> '{final_dest}'")
    return {
        "status": "success",
        "action": action_label,
        "item_type": item_type,
        "source": str(src),
        "destination": str(final_dest),
        "message": f"{action_label.capitalize()} {item_type} '{src.name}' -> '{final_dest}'",
    }, True


@register_core_tool("delete_path", ui_bound=False)
def _handle_delete_path(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    raw_path: str = str(arguments.get("path", "")).strip()
    if not raw_path:
        return {"status": "error", "message": "Missing required 'path' argument."}, True

    target: Path = _resolve_io_path_exact(raw_path)
    if not target.exists() and not target.is_symlink():
        return {"status": "error", "message": f"Path does not exist: '{target}'"}, True

    # Guard against trashing filesystem roots, home directory, or Ethorax application root
    try:
        resolved_target: Path = target.resolve()
    except Exception:
        resolved_target = target
    protected_paths: Set[Path] = {
        target.anchor and Path(target.anchor) or target.parent,
        Path.home().resolve(),
        BASE_DIR.resolve(),
    }
    if target == target.parent or resolved_target in protected_paths:
        return {
            "status": "error",
            "message": f"Refusing to delete protected root/system directory: '{target}'",
        }, True

    item_type: str = "directory" if (target.is_dir() and not target.is_symlink()) else "file"
    ok, method, msg = _move_path_to_trash(target)
    if not ok:
        theme_manager.play_sound("error")
        return {"status": "error", "path": str(target), "item_type": item_type, "method": method, "message": msg}, True

    logger.info(f"Core tool 'delete_path' trashed {item_type} via {method}: '{target}'")
    return {
        "status": "success",
        "action": "trashed",
        "item_type": item_type,
        "path": str(target),
        "method": method,
        "message": msg,
    }, True


def _make_task_handler(t_name: str) -> ToolHandler:
    def _handler(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
        from core.tasks import execute_task_tool

        return execute_task_tool(t_name, arguments), True

    return _handler


for _task_tool_name in ("create_task", "create_folder_watch_task", "list_tasks", "get_task", "update_task", "modify_task", "delete_task", "toggle_task"):
    tool_registry.register_core_tool(_task_tool_name, ui_bound=False)(_make_task_handler(_task_tool_name))


def _make_memory_handler(m_name: str) -> ToolHandler:
    def _handler(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
        from core.memory import execute_memory_tool

        return execute_memory_tool(m_name, arguments), True

    return _handler


for _mem_tool_name in ("save_memory", "update_memory", "set_memory_status", "delete_memory", "search_memory"):
    tool_registry.register_core_tool(_mem_tool_name, ui_bound=False)(_make_memory_handler(_mem_tool_name))


@register_core_tool("open_ethorax_folder", ui_bound=False)
def _handle_open_ethorax_folder(
    _arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    target: Path = BASE_DIR.resolve()
    ok, msg = _open_folder_in_file_manager(target)
    if not ok:
        theme_manager.play_sound("error")
        return {"status": "error", "path": str(target), "message": msg}, True
    logger.info(f"Core tool 'open_ethorax_folder' opened: {target}")
    return {"status": "success", "path": str(target), "message": msg}, True


@register_core_tool("open_extension_folder", ui_bound=False)
def _handle_open_extension_folder(
    arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    ext_id: str = str(arguments.get("ext_id") or arguments.get("extension_id") or "").strip()
    extensions_root: Path = (BASE_DIR / "extensions").resolve()
    extensions_root.mkdir(parents=True, exist_ok=True)

    target: Path = extensions_root
    if ext_id:
        all_exts: Dict[str, Dict[str, Any]] = extension_manager.get_all_extensions()
        manifest: Optional[Dict[str, Any]] = all_exts.get(ext_id) or all_exts.get(ext_id.lower())
        if manifest and manifest.get("_folder"):
            target = Path(str(manifest["_folder"])).resolve()
        else:
            candidate: Path = (extensions_root / ext_id).resolve()
            if candidate.parent == extensions_root and candidate.is_dir():
                target = candidate
            else:
                theme_manager.play_sound("error")
                return {
                    "status": "error",
                    "message": f"Extension '{ext_id}' not found. Available: {sorted(all_exts.keys())}",
                }, True

    ok, msg = _open_folder_in_file_manager(target)
    if not ok:
        theme_manager.play_sound("error")
        return {"status": "error", "path": str(target), "message": msg}, True
    logger.info(f"Core tool 'open_extension_folder' opened: {target}")
    return {"status": "success", "path": str(target), "message": msg}, True


@register_core_tool("open_userdata_folder", ui_bound=False)
def _handle_open_userdata_folder(
    arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    userdata_root: Path = (BASE_DIR / "userdata").resolve()
    userdata_root.mkdir(parents=True, exist_ok=True)

    ext_id: str = str(arguments.get("ext_id") or arguments.get("extension_id") or "").strip()
    subfolder: str = str(arguments.get("subfolder") or "").strip()

    target: Path = userdata_root
    if ext_id:
        safe_ext: str = Path(ext_id).name
        target = (userdata_root / "extensions" / safe_ext).resolve()
        target.mkdir(parents=True, exist_ok=True)
    elif subfolder:
        candidate: Path = (userdata_root / subfolder).resolve()
        try:
            candidate.relative_to(userdata_root)
        except ValueError:
            theme_manager.play_sound("error")
            return {
                "status": "error",
                "message": f"Invalid subfolder '{subfolder}': must stay inside userdata directory.",
            }, True
        if not candidate.exists():
            theme_manager.play_sound("error")
            return {
                "status": "error",
                "path": str(candidate),
                "message": f"Userdata subfolder does not exist: '{candidate}'",
            }, True
        target = candidate

    ok, msg = _open_folder_in_file_manager(target)
    if not ok:
        theme_manager.play_sound("error")
        return {"status": "error", "path": str(target), "message": msg}, True
    logger.info(f"Core tool 'open_userdata_folder' opened: {target}")
    return {"status": "success", "path": str(target), "message": msg}, True


@register_core_tool("clear_chat_history", ui_bound=True)
def _handle_clear_chat_history(
    _arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    logger.info("Core tool 'clear_chat_history' triggered")
    return {"status": "success", "action": "clear_chat_history"}, True


@register_core_tool("ask_user_clarification", ui_bound=True, notify_on_complete=False)
def _handle_ask_user_clarification(
    _arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    return {
        "status": "error",
        "message": "Tool 'ask_user_clarification' is exclusive to the Ethorax Chat UI and cannot be executed on headless or bot surfaces.",
    }, True


@register_core_tool("calculator", ui_bound=False, notify_on_complete=False)
def _handle_calculator(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.tools.calculator import run_calculator

    return run_calculator(arguments), True


@register_core_tool("search_file", ui_bound=False)
def _handle_search_file(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    import fnmatch

    raw_path: str = str(arguments.get("path", ".")).strip() or "."
    query: str = str(arguments.get("query", "") or "").strip().lower()
    recursive: bool = bool(arguments.get("recursive", True))
    include_hidden: bool = bool(arguments.get("include_hidden", False))
    try:
        limit: int = max(1, min(100, int(arguments.get("limit", 25))))
    except Exception:
        limit = 25
    try:
        max_depth: int = max(1, min(12, int(arguments.get("max_depth", 6))))
    except Exception:
        max_depth = 6

    raw_exts: Any = arguments.get("extensions") or arguments.get("ext") or []
    if isinstance(raw_exts, str):
        raw_exts = [part.strip() for part in raw_exts.split(",") if part.strip()]
    ext_set: Set[str] = set()
    for ext in list(raw_exts or []):
        clean_ext: str = str(ext or "").strip().lower()
        if clean_ext:
            if not clean_ext.startswith("."):
                clean_ext = f".{clean_ext}"
            ext_set.add(clean_ext)

    target: Path = _resolve_io_path(raw_path)
    if not target.exists():
        return {"status": "error", "message": f"Directory not found: '{target}'"}, True
    if not target.is_dir():
        return {"status": "error", "message": f"Path is not a directory: '{target}'"}, True

    skip_dirs: Set[str] = {".git", "node_modules", "__pycache__", ".venv", "venv"}
    has_glob: bool = any(ch in query for ch in ("*", "?", "["))
    matches: List[Dict[str, Any]] = []
    truncated: bool = False
    base_depth: int = len(target.parts)

    try:
        for root_str, dirnames, filenames in os.walk(target):
            current_root: Path = Path(root_str)
            cur_depth: int = len(current_root.parts) - base_depth

            if not recursive or cur_depth >= max_depth:
                dirnames[:] = []
            else:
                dirnames[:] = [
                    d
                    for d in dirnames
                    if (include_hidden or (not d.startswith(".") and d.lower() not in skip_dirs))
                ]

            for fname in filenames:
                if not include_hidden and fname.startswith("."):
                    continue
                fname_low: str = fname.lower()
                if ext_set and Path(fname_low).suffix not in ext_set:
                    continue
                if query:
                    if has_glob:
                        if not fnmatch.fnmatch(fname_low, query):
                            continue
                    elif query not in fname_low:
                        continue

                if len(matches) >= limit:
                    truncated = True
                    break

                full_file: Path = current_root / fname
                try:
                    size_bytes: int = int(full_file.stat().st_size)
                except OSError:
                    size_bytes = 0
                try:
                    rel_str: str = full_file.relative_to(target).as_posix()
                except ValueError:
                    rel_str = str(full_file)

                matches.append({
                    "name": fname,
                    "rel_path": rel_str,
                    "size_bytes": size_bytes,
                })

            if truncated:
                break
    except PermissionError:
        return {"status": "error", "message": f"Permission denied searching directory: '{target}'"}, True
    except Exception as exc:
        return {"status": "error", "message": f"Failed to search files in '{target}': {exc}"}, True

    return {
        "status": "success",
        "root": str(target),
        "query": query,
        "count": len(matches),
        "truncated": truncated,
        "files": matches,
    }, True


@register_core_tool("search_folder", ui_bound=False)
def _handle_search_folder(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    import fnmatch

    raw_path: str = str(arguments.get("path", ".")).strip() or "."
    query: str = str(arguments.get("query", "") or "").strip().lower()
    recursive: bool = bool(arguments.get("recursive", True))
    include_hidden: bool = bool(arguments.get("include_hidden", False))
    try:
        limit: int = max(1, min(100, int(arguments.get("limit", 25))))
    except Exception:
        limit = 25
    try:
        max_depth: int = max(1, min(12, int(arguments.get("max_depth", 6))))
    except Exception:
        max_depth = 6

    target: Path = _resolve_io_path(raw_path)
    if not target.exists():
        return {"status": "error", "message": f"Directory not found: '{target}'"}, True
    if not target.is_dir():
        return {"status": "error", "message": f"Path is not a directory: '{target}'"}, True

    skip_dirs: Set[str] = {".git", "node_modules", "__pycache__", ".venv", "venv"}
    has_glob: bool = any(ch in query for ch in ("*", "?", "["))
    matches: List[Dict[str, Any]] = []
    truncated: bool = False
    base_depth: int = len(target.parts)

    try:
        for root_str, dirnames, _filenames in os.walk(target):
            current_root: Path = Path(root_str)
            cur_depth: int = len(current_root.parts) - base_depth

            filtered_dirs: List[str] = [
                d
                for d in dirnames
                if (include_hidden or (not d.startswith(".") and d.lower() not in skip_dirs))
            ]

            for dname in filtered_dirs:
                dname_low: str = dname.lower()
                if query:
                    if has_glob:
                        if not fnmatch.fnmatch(dname_low, query):
                            continue
                    elif query not in dname_low:
                        continue

                if len(matches) >= limit:
                    truncated = True
                    break

                full_dir: Path = current_root / dname
                try:
                    rel_str: str = full_dir.relative_to(target).as_posix()
                except ValueError:
                    rel_str = str(full_dir)

                matches.append({
                    "name": dname,
                    "rel_path": rel_str,
                })

            if truncated:
                break

            if not recursive or cur_depth >= max_depth:
                dirnames[:] = []
            else:
                dirnames[:] = filtered_dirs
    except PermissionError:
        return {"status": "error", "message": f"Permission denied searching folders in: '{target}'"}, True
    except Exception as exc:
        return {"status": "error", "message": f"Failed to search folders in '{target}': {exc}"}, True

    return {
        "status": "success",
        "root": str(target),
        "query": query,
        "count": len(matches),
        "truncated": truncated,
        "folders": matches,
    }, True


@register_core_tool("list_active_apps", ui_bound=False)
def _handle_list_active_apps(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.tools.process_tools import list_processes_by_category

    return list_processes_by_category("active", arguments), True


@register_core_tool("list_background_processes", ui_bound=False)
def _handle_list_background_processes(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.tools.process_tools import list_processes_by_category

    return list_processes_by_category("background", arguments), True


@register_core_tool("list_system_services", ui_bound=False)
def _handle_list_system_services(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.tools.process_tools import list_processes_by_category

    return list_processes_by_category("system", arguments), True


@register_core_tool("find_processes", ui_bound=False)
def _handle_find_processes(
    arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    from core.tools.process_tools import find_processes

    return find_processes(arguments), True


@register_core_tool("is_process_exist", ui_bound=False)
def _handle_is_process_exist(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.tools.process_tools import is_process_exist

    return is_process_exist(arguments), True


@register_core_tool("suspend_process", ui_bound=False)
def _handle_suspend_process(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.tools.process_tools import suspend_process_tool

    return suspend_process_tool(arguments), True


@register_core_tool("resume_process", ui_bound=False)
def _handle_resume_process(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.tools.process_tools import resume_process_tool

    return resume_process_tool(arguments), True


@register_core_tool("close_process", ui_bound=False)
def _handle_close_process(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.tools.process_tools import close_process_tool

    return close_process_tool(arguments), True


@register_core_tool("kill_process", ui_bound=False)
def _handle_kill_process(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.tools.process_tools import kill_process_tool

    return kill_process_tool(arguments), True


@register_core_tool("exit_app", ui_bound=True)
def _handle_exit_app(_arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    logger.info("Core tool 'exit_app' triggered. Initiating application shutdown.")
    return {"status": "success", "action": "exit_app"}, False
