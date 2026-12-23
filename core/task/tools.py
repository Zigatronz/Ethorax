from __future__ import annotations
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from core.task.engine import task_engine
from core.task.schema import (
    _coerce_bool,
    describe_condition,
    describe_schedule,
)
from core.task.watch import _normalize_watch_extensions


def _parse_json_object_arg(raw: Any) -> Dict[str, Any]:
    # Accepts dicts or JSON-encoded object strings (with Windows backslash repair fallback)
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        cleaned: str = raw.strip()
        if not cleaned:
            return {}
        try:
            decoded: Any = json.loads(cleaned)
            if isinstance(decoded, dict):
                return decoded
        except Exception:
            try:
                repaired: str = re.sub(
                    r'(?<!\\)\\(?!(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))',
                    r"\\\\",
                    cleaned,
                )
                decoded = json.loads(repaired)
                if isinstance(decoded, dict):
                    return decoded
            except Exception:
                return {}
    return {}


_FLAT_FLOW_ACTION_KEYS: Tuple[str, ...] = (
    "notify_title",
    "notify_message",
    "notify_click_required",
    "notify_level",
    "notify_duration_ms",
    "prompt_question",
    "prompt_options",
    "prompt_placeholder",
    "on_blank",
    "allow_custom",
    "custom_var_name",
    "var_name",
    "launch_app",
    "launch_args",
    "move_to",
    "destination",
    "conflict_policy",
    "action_tool",
    "action_args",
    "on_yes_tool",
    "on_yes_args",
    "on_no_tool",
    "on_no_args",
    "on_custom_tool",
    "on_custom_args",
)

_FLAT_WATCH_KEYS: Tuple[str, ...] = (
    "watch_path",
    "extensions",
    "extension",
    "ext",
    "file_extension",
    "pattern",
    "new_only",
    "only_new",
    "recursive",
    "process_existing",
    "debounce_ms",
    "events",
)


def _extract_primary_tool_steps_from_task(task: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    # Extracts existing non-notification tool steps from a task so modify_task can wrap them cleanly in a flow
    if not isinstance(task, dict):
        return []
    proc_raw: Any = task.get("process")
    proc: Dict[str, Any] = (
        proc_raw if isinstance(proc_raw, dict) else {}
    )
    found: List[Dict[str, Any]] = []

    for act in list(proc.get("direct_actions") or []):
        if not isinstance(act, dict):
            continue
        t_name: str = str(act.get("tool_name", "")).strip()
        if t_name and t_name != "send_notification":
            found.append({
                "type": "tool",
                "tool_name": t_name,
                "tool_args": dict(act.get("tool_args") or {}),
            })
    if found:
        return found

    def _walk(step_list: Any) -> None:
        if not isinstance(step_list, list):
            return

        for st in step_list:
            if not isinstance(st, dict):
                continue

            st_type: str = str(st.get("type", "")).lower()

            if st_type == "tool":
                t_name_inner: str = str(st.get("tool_name", "")).strip()

                if t_name_inner and t_name_inner != "send_notification":
                    tool_args_raw: Any = st.get("tool_args")
                    tool_args_inner: Dict[str, Any] = (
                        tool_args_raw if isinstance(tool_args_raw, dict) else {}
                    )

                    found.append({
                        "type": "tool",
                        "tool_name": t_name_inner,
                        "tool_args": tool_args_inner.copy(),
                    })

            elif st_type == "notify":
                _walk(st.get("on_click"))

            elif st_type == "prompt":
                cases_raw: Any = st.get("cases")
                cases: Dict[str, Any] = (
                    cases_raw if isinstance(cases_raw, dict) else {}
                )

                if isinstance(cases.get("yes"), list):
                    _walk(cases.get("yes"))
                else:
                    for b_val in cases.values():
                        if isinstance(b_val, list):
                            _walk(b_val)

            elif st_type == "if":
                _walk(st.get("then"))

    _walk(proc.get("steps"))
    return found


def _build_process_from_flat_args(
    args: Dict[str, Any],
    existing_task: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    # Deterministically builds a nested flow or direct process payload from flat LLM arguments
    action_tool: str = str(args.get("action_tool") or args.get("on_yes_tool") or "").strip()
    action_args: Dict[str, Any] = _parse_json_object_arg(
        args.get("action_args") if "action_args" in args else args.get("on_yes_args")
    )
    launch_app_name: str = str(args.get("launch_app") or "").strip()
    launch_args_raw: Any = args.get("launch_args")
    move_to_dir: str = str(args.get("move_to") or args.get("destination") or "").strip()

    primary_steps: List[Dict[str, Any]] = []
    if action_tool:
        if action_tool == "app_launch" and not action_args and launch_app_name:
            action_args = {
                "app": launch_app_name,
                "args": launch_args_raw if launch_args_raw is not None else "{file_path}",
            }
        elif action_tool == "move_path" and move_to_dir and "destination" not in action_args:
            action_args.setdefault("source", "{file_path}")
            action_args["destination"] = move_to_dir
            action_args.setdefault("conflict_policy", "rename")
            action_args.setdefault("into_directory", True)
        primary_steps.append({
            "type": "tool",
            "tool_name": action_tool,
            "tool_args": action_args,
        })
    elif launch_app_name:
        eff_launch_args: Any = (
            "{file_path}" if launch_args_raw in (None, "", "filepath", "file_path") else launch_args_raw
        )
        primary_steps.append({
            "type": "tool",
            "tool_name": "app_launch",
            "tool_args": {
                "app": launch_app_name,
                "args": eff_launch_args,
            },
        })
    elif move_to_dir:
        primary_steps.append({
            "type": "tool",
            "tool_name": "move_path",
            "tool_args": {
                "source": "{file_path}",
                "destination": move_to_dir,
                "conflict_policy": str(args.get("conflict_policy", "rename") or "rename"),
                "into_directory": True,
            },
        })
    elif existing_task is not None:
        # Preserve existing task's core tool action (e.g., move_path) when wrapping in notify/prompt
        primary_steps = _extract_primary_tool_steps_from_task(existing_task)

    on_no_tool: str = str(args.get("on_no_tool") or "").strip()
    on_no_args: Dict[str, Any] = _parse_json_object_arg(args.get("on_no_args"))
    on_no_steps: List[Dict[str, Any]] = (
        [{"type": "tool", "tool_name": on_no_tool, "tool_args": on_no_args}] if on_no_tool else []
    )

    on_custom_tool: str = str(args.get("on_custom_tool") or "").strip()
    on_custom_args: Dict[str, Any] = _parse_json_object_arg(args.get("on_custom_args"))
    on_custom_steps: List[Dict[str, Any]] = (
        [{"type": "tool", "tool_name": on_custom_tool, "tool_args": on_custom_args}] if on_custom_tool else []
    )

    prompt_question: str = str(args.get("prompt_question") or "").strip()
    notify_title: str = str(args.get("notify_title") or "").strip()
    notify_message: str = str(args.get("notify_message") or "").strip()

    next_steps: List[Dict[str, Any]] = list(primary_steps)
    if prompt_question:
        raw_opts: Any = args.get("prompt_options")
        if isinstance(raw_opts, list) and raw_opts:
            opts_list: List[str] = [str(o).strip() for o in raw_opts if str(o).strip()]
        elif isinstance(raw_opts, str) and raw_opts.strip():
            opts_list = [o.strip() for o in raw_opts.split(",") if o.strip()]
        else:
            opts_list = ["yes", "no"]

        var_name: str = str(args.get("custom_var_name") or args.get("var_name") or "custom_var").strip() or "custom_var"
        raw_on_blank: Any = args.get("on_blank")
        on_blank_val: Optional[str] = str(raw_on_blank).strip().lower() if raw_on_blank not in (None, "") else None

        prompt_step: Dict[str, Any] = {
            "type": "prompt",
            "question": prompt_question,
            "options": opts_list,
            "placeholder": str(args.get("prompt_placeholder") or ""),
            "var_name": var_name,
            "show_all_on_empty": True,
            "allow_custom": bool(on_custom_steps) or _coerce_bool(args.get("allow_custom", True), default=True),
            "cases": {
                "yes": primary_steps,
                "no": on_no_steps,
            },
            "on_custom": on_custom_steps,
            "on_dismiss": [],
        }
        if on_blank_val is not None:
            prompt_step["on_blank"] = on_blank_val
        next_steps = [prompt_step]

    if notify_message or notify_title:
        click_required: bool = _coerce_bool(
            args.get("notify_click_required", bool(next_steps)),
            default=bool(next_steps),
        )
        try:
            notify_dur: int = max(5000, min(60000, int(args.get("notify_duration_ms", 15000) or 15000)))
        except Exception:
            notify_dur = 15000
        fallback_title: str = (
            str(args.get("name") or "").strip()
            or (str(existing_task.get("name", "")).strip() if isinstance(existing_task, dict) else "")
            or "File Detected"
        )
        eff_title: str = notify_title or fallback_title
        eff_msg: str = notify_message or f"Detected {{file_name}} in {{watch_dir}}"
        if click_required and next_steps:
            steps_list: List[Dict[str, Any]] = [
                {
                    "type": "notify",
                    "title": eff_title,
                    "message": eff_msg,
                    "level": str(args.get("notify_level", "notify") or "notify"),
                    "duration_ms": notify_dur,
                    "on_click": next_steps,
                    "on_dismiss": [],
                }
            ]
        else:
            steps_list = [
                {
                    "type": "notify",
                    "title": eff_title,
                    "message": eff_msg,
                    "level": str(args.get("notify_level", "notify") or "notify"),
                    "duration_ms": notify_dur,
                    "on_click": [],
                    "on_dismiss": [],
                }
            ] + next_steps
        return {"mode": "flow", "steps": steps_list}

    if prompt_question:
        return {"mode": "flow", "steps": next_steps}

    if primary_steps:
        return {
            "mode": "direct",
            "direct_actions": [
                {"tool_name": st["tool_name"], "tool_args": st.get("tool_args", {})}
                for st in primary_steps
            ],
        }

    return None


def _build_folder_watch_task_from_flat_args(args: Dict[str, Any]) -> Dict[str, Any]:
    # Deterministically builds a lightweight OS-event folder watchdog task (direct or flow) from flat LLM args
    watch_path: str = str(
        args.get("watch_path")
        or args.get("folder")
        or args.get("path")
        or args.get("directory")
        or ""
    ).strip()
    if not watch_path:
        return {"status": "error", "message": "Missing required 'watch_path' folder path."}

    raw_exts: Any = (
        args.get("extensions")
        if "extensions" in args
        else (
            args.get("extension")
            if "extension" in args
            else (args.get("ext") if "ext" in args else args.get("file_extension", []))
        )
    )
    norm_exts: List[str] = _normalize_watch_extensions(raw_exts)
    pattern_str: str = str(args.get("pattern", "") or "").strip()
    new_only: bool = _coerce_bool(args.get("new_only", True), default=True)
    recursive: bool = _coerce_bool(args.get("recursive", False), default=False)
    process_existing: bool = _coerce_bool(args.get("process_existing", False), default=False)
    if process_existing:
        new_only = False
    try:
        debounce_ms: int = max(100, min(30000, int(args.get("debounce_ms", 600) or 600)))
    except Exception:
        debounce_ms = 600

    schedule: Dict[str, Any] = {
        "type": "watch",
        "watch": {
            "path": watch_path,
            "extensions": norm_exts,
            "pattern": pattern_str,
            "new_only": new_only,
            "events": ["created"] if new_only else list(args.get("events") or ["created"]),
            "recursive": recursive,
            "process_existing": process_existing,
            "debounce_ms": debounce_ms,
            "ignore_temp": True,
        },
    }

    process: Optional[Dict[str, Any]] = _build_process_from_flat_args(args, existing_task=None)
    if process is None:
        return {
            "status": "error",
            "message": "Specify at least one action: notify_message, prompt_question, launch_app, move_to, or action_tool.",
        }

    default_name: str = f"Watch {Path(watch_path).name or watch_path}"
    if norm_exts:
        default_name = f"Watch {Path(watch_path).name or watch_path} ({', '.join(norm_exts)})"
    task_name: str = str(args.get("name") or default_name).strip() or default_name

    return task_engine.create_task(
        name=task_name,
        schedule=schedule,
        process=process,
        auto_disable_on_fire=_coerce_bool(args.get("auto_disable_on_fire", False), default=False),
    )


def execute_task_tool(tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    # Dispatches core LLM task management tools
    args: Dict[str, Any] = arguments or {}
    if tool_name == "create_folder_watch_task":
        return _build_folder_watch_task_from_flat_args(args)
    if tool_name == "create_task":
        sched_obj: Dict[str, Any] = _parse_json_object_arg(args.get("schedule"))
        proc_obj: Dict[str, Any] = _parse_json_object_arg(args.get("process"))
        cond_obj: Dict[str, Any] = _parse_json_object_arg(args.get("condition"))
        fp_obj: Dict[str, Any] = _parse_json_object_arg(args.get("fire_policy"))
        return task_engine.create_task(
            name=str(args.get("name", "Untitled Task")),
            schedule=sched_obj,
            process=proc_obj,
            condition=cond_obj if cond_obj else None,
            fire_policy=fp_obj if fp_obj else None,
            auto_disable_on_fire=_coerce_bool(args.get("auto_disable_on_fire", False), default=False),
        )
    if tool_name == "list_tasks":
        filter_enabled = args.get("filter_enabled", None)
        if isinstance(filter_enabled, str):
            low = filter_enabled.strip().lower()
            filter_enabled = True if low == "true" else (False if low == "false" else None)
        tasks: List[Dict[str, Any]] = task_engine.list_tasks(filter_enabled=filter_enabled)
        return {
            "status": "success",
            "count": len(tasks),
            "tasks": [
                {
                    "id": t["id"],
                    "name": t["name"],
                    "enabled": t["enabled"],
                    "schedule_type": str(t.get("schedule", {}).get("type", "once")),
                    "schedule": describe_schedule(t.get("schedule", {})),
                    "condition": describe_condition(t.get("condition")),
                    "mode": t.get("process", {}).get("mode", "direct"),
                    "next_run": (
                        "Watching (event-driven)"
                        if t.get("enabled") and str(t.get("schedule", {}).get("type", "")).lower() == "watch"
                        else (
                            "Watching processes (event-driven)"
                            if t.get("enabled") and str(t.get("schedule", {}).get("type", "")).lower() == "process"
                            else t.get("next_run", "")
                        )
                    ),
                    "last_run": t.get("last_run", ""),
                }
                for t in tasks
            ],
        }
    if tool_name == "get_task":
        identifier: str = str(args.get("task_id") or args.get("id") or args.get("task_name") or args.get("name") or "").strip()
        return task_engine.get_task_details(identifier)
    if tool_name in ("update_task", "modify_task"):
        target_ref: str = str(args.get("task_id") or args.get("id") or args.get("task_name") or "").strip()
        updates_dict: Dict[str, Any] = _parse_json_object_arg(args.get("updates"))
        for flat_key in (
            "enabled",
            "auto_disable_on_fire",
            "schedule",
            "watch",
            "condition",
            "clear_condition",
            "fire_policy",
            "process",
        ):
            if flat_key in args and flat_key not in updates_dict:
                updates_dict[flat_key] = args[flat_key]

        for obj_key in ("schedule", "watch", "condition", "fire_policy", "process"):
            if obj_key in updates_dict and isinstance(updates_dict[obj_key], str):
                updates_dict[obj_key] = _parse_json_object_arg(updates_dict[obj_key])

        if "new_name" in args and str(args.get("new_name") or "").strip():
            updates_dict["name"] = str(args["new_name"]).strip()
        elif "name" in args and "name" not in updates_dict:
            if target_ref:
                updates_dict["name"] = args["name"]
            else:
                target_ref = str(args.get("name") or "").strip()

        # Gather flat watch updates (top-level or inside updates)
        flat_watch_patch: Dict[str, Any] = {}
        for wk in _FLAT_WATCH_KEYS:
            val_present: bool = False
            val_item: Any = None
            if wk in args:
                val_present = True
                val_item = args[wk]
            elif wk in updates_dict:
                val_present = True
                val_item = updates_dict.pop(wk)
            if val_present:
                mapped_k: str = "path" if wk == "watch_path" else wk
                flat_watch_patch[mapped_k] = val_item
        if flat_watch_patch:
            base_w_upd: Dict[str, Any] = dict(updates_dict.get("watch") or {}) if isinstance(updates_dict.get("watch"), dict) else {}
            base_w_upd.update(flat_watch_patch)
            updates_dict["watch"] = base_w_upd

        # Gather flat interactive/action flow parameters so modify_task builds nested notify->on_click->prompt->yes deterministically
        flat_flow_args: Dict[str, Any] = {}
        for fk in _FLAT_FLOW_ACTION_KEYS:
            if fk in args:
                flat_flow_args[fk] = args[fk]
            elif fk in updates_dict:
                flat_flow_args[fk] = updates_dict.pop(fk)

        if flat_flow_args:
            existing_task_snap: Optional[Dict[str, Any]] = task_engine.get_task(target_ref)
            built_proc: Optional[Dict[str, Any]] = _build_process_from_flat_args(
                flat_flow_args,
                existing_task=existing_task_snap,
            )
            if built_proc is not None:
                updates_dict["process"] = built_proc

        return task_engine.update_task(task_id=target_ref, updates=updates_dict)
    if tool_name == "delete_task":
        del_ref: str = str(args.get("task_id") or args.get("id") or args.get("task_name") or args.get("name") or "").strip()
        return task_engine.delete_task(task_id=del_ref)
    if tool_name == "toggle_task":
        tog_ref: str = str(args.get("task_id") or args.get("id") or args.get("task_name") or args.get("name") or "").strip()
        en_bool: bool = _coerce_bool(args.get("enabled", True), default=True)
        return task_engine.toggle_task(task_id=tog_ref, enabled=en_bool)
    return {"status": "error", "message": f"Unknown task tool '{tool_name}'."}
