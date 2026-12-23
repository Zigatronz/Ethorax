from __future__ import annotations
import copy
import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set
from PySide6.QtCore import QCoreApplication, QObject, QRunnable, QThreadPool, Qt, Signal
from core.logger import logger


BASE_DIR: Path = Path(__file__).resolve().parent.parent.parent

MAX_FLOW_DEPTH: int = 12
MAX_FLOW_STEPS: int = 64

FLOW_STEP_TYPES: Set[str] = {
    "tool",
    "notify",
    "prompt",
    "if",
    "switch",
    "set_var",
    "slm",
    "noop",
}

_TEMPLATE_RE: re.Pattern[str] = re.compile(
    r"\{\{\s*([a-zA-Z0-9_.\[\]]+)\s*\}\}|\{\s*([a-zA-Z0-9_.\[\]]+)\s*\}"
)

_ANGLE_PLACEHOLDER_RE: re.Pattern[str] = re.compile(
    r"<\s*(filename|file_name|filepath|file_path|filestem|file_stem|fileext|file_ext|watchdir|watch_dir|custom_var|user_input)\s*>",
    re.IGNORECASE,
)

_ANGLE_PLACEHOLDER_MAP: Dict[str, str] = {
    "filename": "file_name",
    "file_name": "file_name",
    "filepath": "file_path",
    "file_path": "file_path",
    "filestem": "file_stem",
    "file_stem": "file_stem",
    "fileext": "file_ext",
    "file_ext": "file_ext",
    "watchdir": "watch_dir",
    "watch_dir": "watch_dir",
    "custom_var": "custom_var",
    "user_input": "user_input",
}


def _coerce_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    low: str = str(value).strip().lower()
    if low in ("true", "1", "yes", "on", "y"):
        return True
    if low in ("false", "0", "no", "off", "n", ""):
        return False
    return default


def _lookup_ctx_path(ctx: Dict[str, Any], path_expr: str) -> Tuple_Found:
    # Looks up a direct key or dot/index path inside flow context dictionary
    if path_expr in ctx:
        return True, ctx[path_expr]
    parts: List[str] = [p for p in re.split(r"\.|\[|\]", path_expr) if p != ""]
    if not parts or parts[0] not in ctx:
        return False, None
    current: Any = ctx[parts[0]]
    for part in parts[1:]:
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, (list, tuple)):
            try:
                current = current[int(part)]
            except Exception:
                return False, None
        else:
            return False, None
    return True, current


Tuple_Found = tuple[bool, Any]


def render_flow_template(value: Any, ctx: Dict[str, Any]) -> Any:
    # Recursively interpolates {var}, {{var}}, {obj.field}, and <filename>/<filepath> placeholders safely
    if isinstance(value, str):
        normalized_str: str = _ANGLE_PLACEHOLDER_RE.sub(
            lambda m: "{" + _ANGLE_PLACEHOLDER_MAP.get(m.group(1).lower(), m.group(1).lower()) + "}",
            value,
        )

        def _replace(match: re.Match[str]) -> str:
            key: str = match.group(1) or match.group(2) or ""
            found, resolved = _lookup_ctx_path(ctx, key)
            if not found:
                return match.group(0)
            if resolved is None:
                return ""
            return str(resolved)

        return _TEMPLATE_RE.sub(_replace, normalized_str)
    if isinstance(value, list):
        return [render_flow_template(item, ctx) for item in value]
    if isinstance(value, dict):
        return {k: render_flow_template(v, ctx) for k, v in value.items()}
    return value


def _normalize_branch_steps(raw: Any, depth: int = 0) -> List[Dict[str, Any]]:
    if depth > MAX_FLOW_DEPTH or raw is None:
        return []
    if isinstance(raw, dict):
        return normalize_flow_steps([raw], depth=depth + 1)
    if isinstance(raw, list):
        return normalize_flow_steps(raw, depth=depth + 1)
    return []


def _normalize_single_step(raw_step: Any, depth: int = 0) -> Optional[Dict[str, Any]]:
    # Normalizes LLM-authored or UI-authored flow steps tolerating common key aliases
    if depth > MAX_FLOW_DEPTH or not isinstance(raw_step, dict):
        return None

    step: Dict[str, Any] = dict(raw_step)
    raw_type: str = str(step.get("type") or step.get("action") or "").strip().lower()
    tool_name: str = str(step.get("tool_name") or step.get("tool") or "").strip()

    # Promote send_notification tool steps that define on_click / on_dismiss into interactive notify steps
    if (
        (not raw_type or raw_type == "tool")
        and tool_name == "send_notification"
        and any(k in step for k in ("on_click", "on_dismiss", "on_close", "on_timeout"))
    ):
        raw_type = "notify"

        tool_args_raw: Any = step.get("tool_args")
        t_args: Dict[str, Any] = (
            tool_args_raw if isinstance(tool_args_raw, dict) else {}
        )

        step.setdefault("title", t_args.get("title", "Ethorax Notification"))
        step.setdefault("message", t_args.get("message", ""))
        step.setdefault("level", t_args.get("level", "notify"))

    # Infer type when omitted
    if not raw_type:
        if tool_name:
            raw_type = "tool"
        elif "question" in step or "cases" in step or "options" in step:
            if "question" in step or "options" in step:
                raw_type = "prompt"
            else:
                raw_type = "switch"
        elif "then" in step or "operator" in step or "condition" in step:
            raw_type = "if"
        elif "title" in step and ("message" in step or "on_click" in step):
            raw_type = "notify"
        elif "slm_prompt" in step:
            raw_type = "slm"
        elif "name" in step and "value" in step:
            raw_type = "set_var"
        else:
            return None

    # Normalize common type aliases
    type_aliases: Dict[str, str] = {
        "notification": "notify",
        "send_notification": "notify",
        "ask": "prompt",
        "ask_user": "prompt",
        "prompt_overlay": "prompt",
        "branch": "if",
        "cond": "if",
        "condition": "if",
        "match": "switch",
        "set": "set_var",
        "var": "set_var",
        "variable": "set_var",
        "call": "tool",
        "call_tool": "tool",
        "do_nothing": "noop",
        "pass": "noop",
    }
    step_type: str = type_aliases.get(raw_type, raw_type)
    if step_type not in FLOW_STEP_TYPES:
        return None

    if step_type == "noop":
        return {"type": "noop"}

    if step_type == "tool":
        if not tool_name:
            return None

        tool_args_raw: Any = step.get("tool_args")

        if not isinstance(tool_args_raw, dict):
            tool_args_raw = step.get("arguments")

        tool_args: Dict[str, Any] = (
            tool_args_raw if isinstance(tool_args_raw, dict) else {}
        )

        out: Dict[str, Any] = {
            "type": "tool",
            "tool_name": tool_name,
            "tool_args": tool_args.copy(),
        }

        save_as: str = str(step.get("save_as") or step.get("output_var") or "").strip()

        if save_as:
            out["save_as"] = save_as

        return out

    if step_type == "notify":
        level: str = str(step.get("level", "notify") or "notify").strip().lower()
        if level not in ("notify", "warning", "error", "success"):
            level = "notify"
        try:
            duration_ms: int = max(5000, min(60000, int(step.get("duration_ms", 12000) or 12000)))
        except Exception:
            duration_ms = 12000
        on_click_raw = step.get("on_click")
        on_dismiss_raw = (
            step.get("on_dismiss")
            if "on_dismiss" in step
            else (step.get("on_close") if "on_close" in step else step.get("on_timeout"))
        )
        notify_out: Dict[str, Any] = {
            "type": "notify",
            "title": str(step.get("title", "Ethorax Task") or "Ethorax Task"),
            "message": str(step.get("message", "") or ""),
            "level": level,
            "duration_ms": duration_ms,
            "on_click": _normalize_branch_steps(on_click_raw, depth=depth + 1),
            "on_dismiss": _normalize_branch_steps(on_dismiss_raw, depth=depth + 1),
        }
        for flag_key in ("click_required", "wait_for_click", "notify_click_required"):
            if flag_key in step:
                notify_out["click_required"] = _coerce_bool(step.get(flag_key), default=True)
                break
        return notify_out

    if step_type == "prompt":
        question: str = str(step.get("question") or step.get("title") or "Choose an option:").strip()
        raw_opts = step.get("options") if "options" in step else step.get("choices", [])
        options: List[str] = []
        if isinstance(raw_opts, str):
            options = [o.strip() for o in raw_opts.split(",") if o.strip()]
        elif isinstance(raw_opts, list):
            for o in raw_opts:
                s = str(o or "").strip()
                if s and s not in options:
                    options.append(s)

        var_name: str = str(step.get("var_name") or step.get("custom_var") or step.get("save_as") or "custom_var").strip()
        if not var_name:
            var_name = "custom_var"

        raw_cases_raw: Any = step.get("cases")
        raw_cases: Dict[str, Any] = (
            raw_cases_raw if isinstance(raw_cases_raw, dict) else {}
        )
        norm_cases: Dict[str, Any] = {}
        extracted_custom: Any = None
        extracted_blank: Any = None
        extracted_dismiss: Any = None

        raw_cases_raw: Any = raw_cases
        raw_cases_dict: Dict[str, Any] = (
            raw_cases_raw if isinstance(raw_cases_raw, dict) else {}
        )

        for raw_k, raw_v in raw_cases_dict.items():
            k_clean: str = str(raw_k or "").strip().lower()

            if k_clean in ("custom", "default", "else", "other", "*"):
                extracted_custom = raw_v
                continue

            if k_clean in ("blank", "empty", ""):
                extracted_blank = raw_v
                continue

            if k_clean in ("dismiss", "esc", "escape", "close", "cancel"):
                extracted_dismiss = raw_v
                continue

            if isinstance(raw_v, str) and raw_v.strip():
                norm_cases[k_clean] = raw_v.strip().lower()
            else:
                norm_cases[k_clean] = _normalize_branch_steps(
                    raw_v, depth=depth + 1
                )

        # Support top-level shorthand keys like on_yes / on_no if LLM writes them
        for key_name, key_val in step.items():
            if key_name.startswith("on_") and key_name not in ("on_custom", "on_blank", "on_dismiss", "on_cancel", "on_esc", "on_close", "on_other", "on_submit"):
                branch_key: str = key_name[3:].strip().lower()
                if branch_key and branch_key not in norm_cases:
                    if isinstance(key_val, str) and key_val.strip():
                        norm_cases[branch_key] = key_val.strip().lower()
                    else:
                        norm_cases[branch_key] = _normalize_branch_steps(key_val, depth=depth + 1)

        raw_on_custom = (
            step.get("on_custom")
            if "on_custom" in step
            else (
                step.get("on_other")
                if "on_other" in step
                else (
                    step.get("default")
                    if "default" in step
                    else (
                        step.get("else")
                        if "else" in step
                        else (step.get("on_submit") if "on_submit" in step else extracted_custom)
                    )
                )
            )
        )
        on_custom: List[Dict[str, Any]] = _normalize_branch_steps(raw_on_custom, depth=depth + 1)

        raw_on_blank = step.get("on_blank") if "on_blank" in step else extracted_blank
        on_blank: Any = None
        if isinstance(raw_on_blank, str) and raw_on_blank.strip():
            on_blank = raw_on_blank.strip().lower()
        elif raw_on_blank is not None:
            on_blank = _normalize_branch_steps(raw_on_blank, depth=depth + 1)

        raw_on_dismiss = (
            step.get("on_dismiss")
            if "on_dismiss" in step
            else (
                step.get("on_cancel")
                if "on_cancel" in step
                else (
                    step.get("on_esc")
                    if "on_esc" in step
                    else (step.get("on_close") if "on_close" in step else extracted_dismiss)
                )
            )
        )
        on_dismiss: List[Dict[str, Any]] = _normalize_branch_steps(raw_on_dismiss, depth=depth + 1)

        return {
            "type": "prompt",
            "question": question,
            "options": options,
            "placeholder": str(step.get("placeholder", "") or ""),
            "var_name": var_name,
            "show_all_on_empty": _coerce_bool(step.get("show_all_on_empty", True), default=True),
            "allow_custom": _coerce_bool(step.get("allow_custom", True), default=True),
            "cases": norm_cases,
            "on_custom": on_custom,
            "on_blank": on_blank,
            "on_dismiss": on_dismiss,
        }

    if step_type == "if":
        condition_raw: Any = step.get("condition")
        cond_obj: Dict[str, Any] = (
            condition_raw if isinstance(condition_raw, dict) else step
        )

        left_val: Any = (
            cond_obj.get("left")
            if "left" in cond_obj
            else cond_obj.get("var", "")
        )

        op_val: str = str(
            cond_obj.get("operator") or cond_obj.get("op") or "=="
        ).strip().lower()

        right_val: Any = (
            cond_obj.get("right")
            if "right" in cond_obj
            else cond_obj.get("value", "")
        )

        elif_list: List[Dict[str, Any]] = []

        raw_elifs: Any = step.get("elif")

        if isinstance(raw_elifs, list):
            for el in raw_elifs:
                if not isinstance(el, dict):
                    continue

                e_condition_raw: Any = el.get("condition")
                e_cond: Dict[str, Any] = (
                    e_condition_raw if isinstance(e_condition_raw, dict) else el
                )

                elif_list.append({
                    "left": (
                        e_cond.get("left")
                        if "left" in e_cond
                        else e_cond.get("var", "")
                    ),
                    "operator": str(
                        e_cond.get("operator") or e_cond.get("op") or "=="
                    ).strip().lower(),
                    "right": (
                        e_cond.get("right")
                        if "right" in e_cond
                        else e_cond.get("value", "")
                    ),
                    "then": _normalize_branch_steps(
                        el.get("then"), depth=depth + 1
                    ),
                })

        return {
            "type": "if",
            "left": left_val,
            "operator": op_val,
            "right": right_val,
            "then": _normalize_branch_steps(
                step.get("then"), depth=depth + 1
            ),
            "elif": elif_list,
            "else": _normalize_branch_steps(
                step.get("else"), depth=depth + 1
            ),
        }

    if step_type == "switch":
        val_expr: Any = (
            step.get("value") if "value" in step else step.get("var", "")
        )

        raw_cases_raw: Any = step.get("cases")
        raw_cases: Dict[str, Any] = (
            raw_cases_raw if isinstance(raw_cases_raw, dict) else {}
        )

        norm_cases: Dict[str, Any] = {}

        for rk, rv in raw_cases.items():
            kc: str = str(rk or "").strip().lower()

            if isinstance(rv, str) and rv.strip():
                norm_cases[kc] = rv.strip().lower()
            else:
                norm_cases[kc] = _normalize_branch_steps(
                    rv, depth=depth + 1
                )

        default_steps = _normalize_branch_steps(
            step.get("default") if "default" in step else step.get("else"),
            depth=depth + 1,
        )

        return {
            "type": "switch",
            "value": val_expr,
            "cases": norm_cases,
            "default": default_steps,
        }

    if step_type == "set_var":
        v_name: str = str(step.get("name") or step.get("var") or "").strip()
        if not v_name:
            return None
        return {
            "type": "set_var",
            "name": v_name,
            "value": step.get("value", ""),
        }

    if step_type == "slm":
        prompt_str: str = str(step.get("slm_prompt") or step.get("prompt") or "").strip()
        if not prompt_str:
            return None
        allowed: List[str] = []
        raw_allowed = step.get("allowed_tools", [])
        if isinstance(raw_allowed, list):
            for item in raw_allowed:
                s = str(item or "").strip()
                if s and s not in allowed:
                    allowed.append(s)
        return {
            "type": "slm",
            "slm_prompt": prompt_str,
            "allowed_tools": allowed,
        }

    return None


def _steps_reference_var(steps_obj: Any, var_names: Set[str]) -> bool:
    # Checks whether any template string inside steps references one of var_names
    if isinstance(steps_obj, str):
        low: str = steps_obj.lower()
        for vn in var_names:
            v_low: str = vn.lower()
            if (
                f"{{{v_low}}}" in low
                or f"{{{{{v_low}}}}}" in low
                or f"<{v_low}>" in low
                or low.strip() == v_low
            ):
                return True
        return False
    if isinstance(steps_obj, list):
        return any(_steps_reference_var(item, var_names) for item in steps_obj)
    if isinstance(steps_obj, dict):
        return any(_steps_reference_var(v, var_names) for v in steps_obj.values())
    return False


def _has_click_cue(title: str, message: str) -> bool:
    combined: str = f"{title} {message}".lower()
    return bool(re.search(r"\b(?:click|tap|press)\b", combined))


def _auto_nest_sequential_flow_steps(steps: List[Dict[str, Any]], depth: int = 0) -> List[Dict[str, Any]]:
    # Repairs flat LLM-emitted sequential flows like [notify, prompt, move_path] into proper nested logic
    if depth > MAX_FLOW_DEPTH or len(steps) <= 1:
        return steps

    out: List[Dict[str, Any]] = []
    i: int = 0
    n: int = len(steps)

    while i < n:
        cur: Dict[str, Any] = steps[i]
        cur_type: str = str(cur.get("type", "")).lower()
        remaining: List[Dict[str, Any]] = steps[i + 1 :]

        # 1. Flat notify (or send_notification tool) with empty on_click followed by prompt or click-cued steps
        if remaining and (
            (cur_type == "notify" and not cur.get("on_click"))
            or (cur_type == "tool" and str(cur.get("tool_name", "")).strip() == "send_notification")
        ):
            explicit_click: Optional[bool] = (
                bool(cur.get("click_required")) if "click_required" in cur else None
            )
            next_is_prompt: bool = str(remaining[0].get("type", "")).lower() == "prompt"
            if cur_type == "notify":
                n_title: str = str(cur.get("title", "") or "")
                n_msg: str = str(cur.get("message", "") or "")
            else:
                tool_args_raw: Any = cur.get("tool_args")
                t_args: Dict[str, Any] = (
                    tool_args_raw if isinstance(tool_args_raw, dict) else {}
                )

                n_title = str(t_args.get("title", "Ethorax Task") or "Ethorax Task")
                n_msg = str(t_args.get("message", "") or "")

            should_nest_click: bool = False
            if explicit_click is True:
                should_nest_click = True
            elif explicit_click is False:
                should_nest_click = False
            elif next_is_prompt or _has_click_cue(n_title, n_msg):
                should_nest_click = True

        if should_nest_click:
            nested_tail: List[Dict[str, Any]] = _auto_nest_sequential_flow_steps(
                remaining, depth=depth + 1
            )

            if cur_type == "notify":
                promoted: Dict[str, Any] = dict(cur)
                promoted["on_click"] = nested_tail
                promoted.pop("click_required", None)

            else:
                tool_args_raw: Any = cur.get("tool_args")
                t_args: Dict[str, Any] = (
                    tool_args_raw if isinstance(tool_args_raw, dict) else {}
                )

                lvl: str = str(
                    t_args.get("level", "notify") or "notify"
                ).strip().lower()

                if lvl not in ("notify", "warning", "error", "success"):
                    lvl = "notify"

                promoted = {
                    "type": "notify",
                    "title": n_title,
                    "message": n_msg,
                    "level": lvl,
                    "duration_ms": 15000,
                    "on_click": nested_tail,
                    "on_dismiss": [],
                }

            out.append(promoted)
            break

        # 2. Flat prompt with empty cases/on_custom followed by non-conditional action steps
        if (
            remaining
            and cur_type == "prompt"
            and not cur.get("cases")
            and not cur.get("on_custom")
        ):
            next_type: str = str(remaining[0].get("type", "")).lower()
            if next_type not in ("if", "switch"):
                nested_tail = _auto_nest_sequential_flow_steps(remaining, depth=depth + 1)
                var_name: str = str(cur.get("var_name", "custom_var") or "custom_var").strip()
                refs_var: bool = _steps_reference_var(nested_tail, {var_name, "custom_var", "user_input"})
                opts_lower: List[str] = [str(o).strip().lower() for o in list(cur.get("options") or [])]
                has_yes_opt: bool = (not opts_lower) or any(o in ("yes", "y", "ok", "confirm") for o in opts_lower)

                rebuilt_prompt: Dict[str, Any] = dict(cur)
                if refs_var and not has_yes_opt:
                    rebuilt_prompt["on_custom"] = nested_tail
                else:
                    yes_key: str = next(
                        (o for o in opts_lower if o in ("yes", "y", "ok", "confirm")),
                        "yes",
                    )
                    no_key: str = next(
                        (o for o in opts_lower if o in ("no", "n", "cancel", "skip")),
                        "no",
                    )
                    rebuilt_prompt["cases"] = {yes_key: nested_tail, no_key: []}
                    if refs_var:
                        rebuilt_prompt["on_custom"] = nested_tail
                out.append(rebuilt_prompt)
                break

        cleaned_step: Dict[str, Any] = dict(cur)
        if cur_type == "notify":
            cleaned_step.pop("click_required", None)
        out.append(cleaned_step)
        i += 1

    return out


def normalize_flow_steps(raw_steps: Any, depth: int = 0) -> List[Dict[str, Any]]:
    if depth > MAX_FLOW_DEPTH or not isinstance(raw_steps, list):
        return []
    result: List[Dict[str, Any]] = []
    for item in raw_steps:
        norm = _normalize_single_step(item, depth=depth)
        if norm is not None:
            result.append(norm)
    return _auto_nest_sequential_flow_steps(result, depth=depth)


def describe_flow_steps(steps: List[Dict[str, Any]], depth: int = 0) -> str:
    # Produces a concise structural logic summary for tool responses and logs
    if not steps or depth > 6:
        return "noop"
    parts: List[str] = []
    for st in steps:
        if not isinstance(st, dict):
            continue
        st_type: str = str(st.get("type", "")).lower()
        if st_type == "tool":
            parts.append(str(st.get("tool_name", "tool")))
        elif st_type == "notify":
            on_click = list(st.get("on_click") or [])
            if on_click:
                parts.append(f"notify -> on_click({describe_flow_steps(on_click, depth + 1)})")
            else:
                parts.append("notify")
        elif st_type == "prompt":
            branches: List[str] = []
            for k, v in dict(st.get("cases") or {}).items():
                if isinstance(v, list):
                    branches.append(f"{k}=>{describe_flow_steps(v, depth + 1)}")
                elif isinstance(v, str):
                    branches.append(f"{k}=>{v}")
            if st.get("on_custom"):
                branches.append(f"custom=>{describe_flow_steps(list(st.get('on_custom') or []), depth + 1)}")
            if st.get("on_blank") is not None:
                ob = st.get("on_blank")
                ob_str = ob if isinstance(ob, str) else describe_flow_steps(list(ob or []), depth + 1)
                branches.append(f"blank=>{ob_str}")
            parts.append(f"prompt({', '.join(branches)})" if branches else "prompt")
        elif st_type == "if":
            then_s = describe_flow_steps(list(st.get("then") or []), depth + 1)
            else_s = describe_flow_steps(list(st.get("else") or []), depth + 1) if st.get("else") else "noop"
            parts.append(f"if({then_s} | else {else_s})")
        elif st_type == "switch":
            parts.append("switch")
        elif st_type == "set_var":
            parts.append(f"set({st.get('name', '')})")
        elif st_type == "slm":
            parts.append("slm")
        elif st_type == "noop":
            parts.append("noop")
    return " -> ".join(parts) if parts else "noop" 


def contains_flow_constructs(raw_actions: Any) -> bool:
    # Returns True if a list of direct_actions contains any control-flow / interactive step definitions
    if not isinstance(raw_actions, list):
        return False
    for item in raw_actions:
        if not isinstance(item, dict):
            continue
        t = str(item.get("type") or item.get("action") or "").strip().lower()
        if t and t != "tool":
            return True
        if any(k in item for k in ("on_click", "on_dismiss", "question", "cases", "then", "else", "on_custom", "on_blank")):
            return True
    return False


def extract_flow_move_destinations(
    steps: List[Dict[str, Any]],
    path_resolver: Callable[[str], Optional[Path]],
) -> List[Path]:
    # Recursively collects concrete move_path destination folders from flow steps to avoid watch self-triggers
    dests: List[Path] = []

    def _walk(step_list: Any) -> None:
        if not isinstance(step_list, list):
            return
        for st in step_list:
            if not isinstance(st, dict):
                continue
            st_type = str(st.get("type", "")).lower()
            if st_type == "tool" and str(st.get("tool_name", "")).strip() == "move_path":
                tool_args_raw: Any = st.get("tool_args")
                t_args: Dict[str, Any] = (
                    tool_args_raw if isinstance(tool_args_raw, dict) else {}
                )

                raw_dst: str = str(
                    t_args.get("destination")
                    or t_args.get("dest")
                    or t_args.get("dst")
                    or ""
                ).strip()

                if raw_dst and "{" not in raw_dst:
                    resolved = path_resolver(raw_dst)
                    if resolved is not None:
                        dests.append(resolved)
            elif st_type == "notify":
                _walk(st.get("on_click"))
                _walk(st.get("on_dismiss"))
            elif st_type == "prompt":
                for branch in (st.get("cases") or {}).values():
                    if isinstance(branch, list):
                        _walk(branch)
                _walk(st.get("on_custom"))
                if isinstance(st.get("on_blank"), list):
                    _walk(st.get("on_blank"))
                _walk(st.get("on_dismiss"))
            elif st_type == "if":
                _walk(st.get("then"))
                for el in (st.get("elif") or []):
                    if isinstance(el, dict):
                        _walk(el.get("then"))
                _walk(st.get("else"))
            elif st_type == "switch":
                for branch in (st.get("cases") or {}).values():
                    if isinstance(branch, list):
                        _walk(branch)
                _walk(st.get("default"))

    _walk(steps)
    return dests


def _eval_flow_condition(left_expr: Any, operator: str, right_expr: Any, ctx: Dict[str, Any]) -> bool:
    # Evaluates lightweight deterministic conditionals over flow variables and template expressions
    if isinstance(left_expr, str):
        if "{" in left_expr:
            left_val: Any = render_flow_template(left_expr, ctx)
        else:
            found, resolved = _lookup_ctx_path(ctx, left_expr)
            left_val = resolved if found else left_expr
    else:
        left_val = left_expr

    right_val: Any = render_flow_template(right_expr, ctx) if isinstance(right_expr, str) else right_expr
    op: str = str(operator or "==").strip().lower()

    if op == "is_empty":
        return left_val is None or str(left_val).strip() == ""
    if op == "not_empty":
        return left_val is not None and str(left_val).strip() != ""
    if op == "exists":
        p_str = str(left_val or "").strip()
        if not p_str:
            return False
        p = Path(p_str).expanduser()
        if not p.is_absolute():
            p = BASE_DIR / p
        return p.exists()
    if op == "not_exists":
        p_str = str(left_val or "").strip()
        if not p_str:
            return True
        p = Path(p_str).expanduser()
        if not p.is_absolute():
            p = BASE_DIR / p
        return not p.exists()
    if op == "startswith":
        return str(left_val or "").lower().startswith(str(right_val or "").lower())
    if op == "endswith":
        return str(left_val or "").lower().endswith(str(right_val or "").lower())
    if op == "contains":
        return str(right_val or "").lower() in str(left_val or "").lower()
    if op == "not_contains":
        return str(right_val or "").lower() not in str(left_val or "").lower()
    if op == "regex":
        try:
            return re.search(str(right_val or ""), str(left_val or "")) is not None
        except re.error:
            return False
    if op in (">", "<", ">=", "<="):
        try:
            a_num = float(left_val)
            b_num = float(right_val)
        except (TypeError, ValueError):
            return False
        if op == ">":
            return a_num > b_num
        if op == "<":
            return a_num < b_num
        if op == ">=":
            return a_num >= b_num
        return a_num <= b_num
    if op in ("==", "!="):
        try:
            if not isinstance(left_val, bool) and not isinstance(right_val, bool):
                eq_num = float(left_val) == float(right_val)
                return eq_num if op == "==" else (not eq_num)
        except (TypeError, ValueError):
            pass
        is_eq = str(left_val or "").strip().lower() == str(right_val or "").strip().lower()
        return is_eq if op == "==" else (not is_eq)
    return False


def _resolve_case_steps(cases: Dict[str, Any], key: str, max_hops: int = 4) -> Optional[List[Dict[str, Any]]]:
    # Resolves a case key, following string alias references like {"blank": "yes"} safely
    cur: str = str(key or "").strip().lower()
    for _ in range(max_hops):
        if cur not in cases:
            return None
        val = cases[cur]
        if isinstance(val, list):
            return val
        if isinstance(val, str):
            cur = val.strip().lower()
            continue
        return None
    return None


class _FlowMainThreadDispatcher(QObject):
    dispatch_requested: Signal = Signal(object)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.dispatch_requested.connect(self._on_dispatch, Qt.ConnectionType.QueuedConnection)

    def _on_dispatch(self, fn: Any) -> None:
        if callable(fn):
            try:
                fn()
            except Exception as exc:
                logger.error(f"[TaskFlow] Main-thread UI dispatch error: {exc}", exc_info=True)


_FLOW_DISPATCHER: Optional[_FlowMainThreadDispatcher] = None


def _run_on_qt_main_thread(fn: Callable[[], None]) -> None:
    global _FLOW_DISPATCHER
    app = QCoreApplication.instance()
    if app is None:
        fn()
        return
    if _FLOW_DISPATCHER is None:
        _FLOW_DISPATCHER = _FlowMainThreadDispatcher()
    if _FLOW_DISPATCHER.thread() != app.thread():
        _FLOW_DISPATCHER.moveToThread(app.thread())
    _FLOW_DISPATCHER.dispatch_requested.emit(fn)


class _FlowContinuationRunnable(QRunnable):
    # Executes asynchronous notification click or Prompt Overlay answer branches in QThreadPool
    def __init__(
        self,
        steps: List[Dict[str, Any]],
        ctx: Dict[str, Any],
        tool_executor: Callable[[str, Dict[str, Any]], Any],
        slm_executor: Optional[Callable[[str, List[str], Dict[str, Any]], Dict[str, Any]]],
        arg_preparer: Optional[Callable[[str, Dict[str, Any], Dict[str, Any]], Dict[str, Any]]],
        task_name: str,
        depth: int,
    ) -> None:
        super().__init__()
        self._steps = steps
        self._ctx = ctx
        self._tool_executor = tool_executor
        self._slm_executor = slm_executor
        self._arg_preparer = arg_preparer
        self._task_name = task_name
        self._depth = depth

    def run(self) -> None:
        try:
            execute_flow_steps(
                steps=self._steps,
                initial_ctx=self._ctx,
                tool_executor=self._tool_executor,
                slm_executor=self._slm_executor,
                arg_preparer=self._arg_preparer,
                task_name=self._task_name,
                _depth=self._depth,
            )
        except Exception as exc:
            logger.error(f"[TaskFlow] Async continuation error in '{self._task_name}': {exc}", exc_info=True)


def _schedule_async_branch(
    steps: List[Dict[str, Any]],
    ctx: Dict[str, Any],
    tool_executor: Callable[[str, Dict[str, Any]], Any],
    slm_executor: Optional[Callable[[str, List[str], Dict[str, Any]], Dict[str, Any]]],
    arg_preparer: Optional[Callable[[str, Dict[str, Any], Dict[str, Any]], Dict[str, Any]]],
    task_name: str,
    depth: int,
) -> None:
    if not steps or depth > MAX_FLOW_DEPTH:
        return
    runnable = _FlowContinuationRunnable(
        steps=copy.deepcopy(steps),
        ctx=copy.deepcopy(ctx),
        tool_executor=tool_executor,
        slm_executor=slm_executor,
        arg_preparer=arg_preparer,
        task_name=task_name,
        depth=depth,
    )
    QThreadPool.globalInstance().start(runnable)


def execute_flow_steps(
    steps: List[Dict[str, Any]],
    initial_ctx: Dict[str, Any],
    tool_executor: Callable[[str, Dict[str, Any]], Any],
    slm_executor: Optional[Callable[[str, List[str], Dict[str, Any]], Dict[str, Any]]] = None,
    arg_preparer: Optional[Callable[[str, Dict[str, Any], Dict[str, Any]], Dict[str, Any]]] = None,
    task_name: str = "",
    _depth: int = 0,
    _budget: Optional[List[int]] = None,
) -> Dict[str, Any]:
    # Deterministically executes a list of flow steps (tools, clickable notifications, Prompt Overlay dialogs, conditionals)
    if _depth > MAX_FLOW_DEPTH:
        logger.warning(f"[TaskFlow] Max nesting depth ({MAX_FLOW_DEPTH}) reached in '{task_name}'.")
        return {"status": "warning", "message": "Max flow nesting depth reached.", "executed": []}

    budget: List[int] = _budget if _budget is not None else [0]
    ctx: Dict[str, Any] = copy.deepcopy(initial_ctx or {})
    executed_log: List[Dict[str, Any]] = []
    was_locked: bool = False
    pending_interaction: bool = False

    idx: int = 0
    total: int = len(steps or [])
    while idx < total:
        if budget[0] >= MAX_FLOW_STEPS:
            logger.warning(f"[TaskFlow] Max step execution budget ({MAX_FLOW_STEPS}) reached in '{task_name}'.")
            break
        budget[0] += 1

        step: Dict[str, Any] = steps[idx]
        idx += 1
        if not isinstance(step, dict):
            continue
        step_type: str = str(step.get("type", "")).strip().lower()

        if step_type == "noop":
            executed_log.append({"type": "noop"})
            continue

        if step_type == "set_var":
            v_name: str = str(step.get("name", "")).strip()
            if v_name:
                rendered_val: Any = render_flow_template(step.get("value", ""), ctx)
                ctx[v_name] = rendered_val
                executed_log.append({"type": "set_var", "name": v_name, "value": rendered_val})
            continue

        if step_type == "tool":
            t_name: str = str(step.get("tool_name", "")).strip()
            raw_t_args: Dict[str, Any] = dict(step.get("tool_args") or {})
            if not t_name:
                continue
            if arg_preparer is not None:
                prepared_args: Dict[str, Any] = arg_preparer(t_name, raw_t_args, ctx)
            else:
                prepared_args = render_flow_template(raw_t_args, ctx)
            res: Any = tool_executor(t_name, prepared_args)
            if isinstance(res, dict) and res.get("locked"):
                was_locked = True
            ctx["last_result"] = res
            save_as: str = str(step.get("save_as", "")).strip()
            if save_as:
                ctx[save_as] = res
            executed_log.append({"type": "tool", "tool_name": t_name, "tool_args": prepared_args, "result": res})
            continue

        if step_type == "slm":
            if slm_executor is not None:
                slm_prompt: str = str(render_flow_template(step.get("slm_prompt", ""), ctx))
                allowed: List[str] = list(step.get("allowed_tools") or [])
                slm_res: Dict[str, Any] = slm_executor(slm_prompt, allowed, ctx)
                ctx["last_result"] = slm_res
                executed_log.append({"type": "slm", "result": slm_res})
            continue

        if step_type == "if":
            matched_branch: Optional[List[Dict[str, Any]]] = None
            if _eval_flow_condition(step.get("left"), str(step.get("operator", "==")), step.get("right"), ctx):
                matched_branch = list(step.get("then") or [])
            else:
                for el in list(step.get("elif") or []):
                    if isinstance(el, dict) and _eval_flow_condition(
                        el.get("left"), str(el.get("operator", "==")), el.get("right"), ctx
                    ):
                        matched_branch = list(el.get("then") or [])
                        break
                if matched_branch is None:
                    matched_branch = list(step.get("else") or [])

            if matched_branch:
                sub = execute_flow_steps(
                    steps=matched_branch,
                    initial_ctx=ctx,
                    tool_executor=tool_executor,
                    slm_executor=slm_executor,
                    arg_preparer=arg_preparer,
                    task_name=task_name,
                    _depth=_depth + 1,
                    _budget=budget,
                )
                ctx.update(sub.get("ctx") or {})
                executed_log.extend(sub.get("executed") or [])
                if sub.get("locked"):
                    was_locked = True
                if sub.get("pending_interaction"):
                    pending_interaction = True
            continue

        if step_type == "switch":
            raw_v = step.get("value", "")

            if isinstance(raw_v, str) and "{" in raw_v:
                eval_v = str(render_flow_template(raw_v, ctx)).strip().lower()
            elif isinstance(raw_v, str):
                found, resolved = _lookup_ctx_path(ctx, raw_v)
                eval_v = str(resolved if found else raw_v).strip().lower()
            else:
                eval_v = str(raw_v or "").strip().lower()

            cases_raw: Any = step.get("cases")
            cases: Dict[str, Any] = (
                cases_raw if isinstance(cases_raw, dict) else {}
            )

            branch_steps = _resolve_case_steps(cases, eval_v)

            if branch_steps is None:
                branch_steps = list(step.get("default") or [])

            if branch_steps:
                sub = execute_flow_steps(
                    steps=branch_steps,
                    initial_ctx=ctx,
                    tool_executor=tool_executor,
                    slm_executor=slm_executor,
                    arg_preparer=arg_preparer,
                    task_name=task_name,
                    _depth=_depth + 1,
                    _budget=budget,
                )
                ctx.update(sub.get("ctx") or {})
                executed_log.extend(sub.get("executed") or [])

                if sub.get("locked"):
                    was_locked = True

                if sub.get("pending_interaction"):
                    pending_interaction = True

            continue

        if step_type == "notify":
            from core.notification import notification_manager

            title_str: str = str(render_flow_template(step.get("title", "Ethorax Task"), ctx))
            msg_str: str = str(render_flow_template(step.get("message", ""), ctx))
            level_str: str = str(step.get("level", "notify"))
            duration_ms: int = max(5000, int(step.get("duration_ms", 12000) or 12000))
            on_click_steps: List[Dict[str, Any]] = list(step.get("on_click") or [])
            on_dismiss_steps: List[Dict[str, Any]] = list(step.get("on_dismiss") or [])
            ctx_snap: Dict[str, Any] = copy.deepcopy(ctx)

            click_cb: Optional[Callable[[], None]] = None
            dismiss_cb: Optional[Callable[[], None]] = None

            if on_click_steps:
                pending_interaction = True

                def _on_click(
                    st_list: List[Dict[str, Any]] = on_click_steps,
                    c_snap: Dict[str, Any] = ctx_snap,
                ) -> None:
                    logger.info(f"[TaskFlow] Notification clicked for task '{task_name}'; running on_click flow.")
                    _schedule_async_branch(
                        steps=st_list,
                        ctx=c_snap,
                        tool_executor=tool_executor,
                        slm_executor=slm_executor,
                        arg_preparer=arg_preparer,
                        task_name=task_name,
                        depth=_depth + 1,
                    )

                click_cb = _on_click

            if on_dismiss_steps:
                def _on_dismiss(
                    st_list: List[Dict[str, Any]] = on_dismiss_steps,
                    c_snap: Dict[str, Any] = ctx_snap,
                ) -> None:
                    logger.debug(f"[TaskFlow] Notification dismissed for task '{task_name}'; running on_dismiss flow.")
                    _schedule_async_branch(
                        steps=st_list,
                        ctx=c_snap,
                        tool_executor=tool_executor,
                        slm_executor=slm_executor,
                        arg_preparer=arg_preparer,
                        task_name=task_name,
                        depth=_depth + 1,
                    )

                dismiss_cb = _on_dismiss

            # Force Ethorax interactive card style when click/dismiss handlers exist so click events always fire
            style_ovr: Optional[str] = "ethorax" if (click_cb is not None or dismiss_cb is not None) else None
            notification_manager.notify(
                title=title_str,
                message=msg_str,
                level=level_str,
                duration_ms=duration_ms,
                callback=click_cb,
                on_dismiss=dismiss_cb,
                style_override=style_ovr,
            )
            executed_log.append({
                "type": "notify",
                "title": title_str,
                "interactive": bool(click_cb or dismiss_cb),
            })
            continue

        if step_type == "prompt":
            from core.prompt_overlay import prompt_overlay

            question_str: str = str(render_flow_template(step.get("question", "Choose an option:"), ctx))
            options_list: List[str] = [
                str(render_flow_template(opt, ctx)) for opt in list(step.get("options") or [])
            ]
            placeholder_str: str = str(render_flow_template(step.get("placeholder", ""), ctx))
            var_name: str = str(step.get("var_name", "custom_var") or "custom_var").strip()
            show_all: bool = bool(step.get("show_all_on_empty", True))
            allow_custom: bool = bool(step.get("allow_custom", True))
            cases_map: Dict[str, Any] = dict(step.get("cases") or {})
            on_custom_steps: List[Dict[str, Any]] = list(step.get("on_custom") or [])
            on_blank_cfg: Any = step.get("on_blank")
            on_dismiss_steps = list(step.get("on_dismiss") or [])
            tail_steps: List[Dict[str, Any]] = list(steps[idx:])
            ctx_snap = copy.deepcopy(ctx)
            pending_interaction = True

            def _run_with_answer(raw_answer: str) -> None:
                ans_clean: str = str(raw_answer or "").strip()
                ans_lower: str = ans_clean.lower()
                branch_ctx: Dict[str, Any] = copy.deepcopy(ctx_snap)
                branch_ctx[var_name] = ans_clean
                branch_ctx["user_input"] = ans_clean
                if "custom_var" not in branch_ctx or var_name == "custom_var":
                    branch_ctx["custom_var"] = ans_clean

                # If user clicked a literal "custom" preset option, open a clean freeform follow-up prompt
                if (
                    ans_lower == "custom"
                    and on_custom_steps
                    and ans_lower not in cases_map
                    and any(o.strip().lower() == "custom" for o in options_list)
                ):
                    def _on_custom_followup(custom_text: str) -> None:
                        c_val: str = str(custom_text or "").strip()
                        if not c_val:
                            return
                        f_ctx: Dict[str, Any] = copy.deepcopy(ctx_snap)
                        f_ctx[var_name] = c_val
                        f_ctx["user_input"] = c_val
                        f_ctx["custom_var"] = c_val
                        _schedule_async_branch(
                            steps=on_custom_steps + tail_steps,
                            ctx=f_ctx,
                            tool_executor=tool_executor,
                            slm_executor=slm_executor,
                            arg_preparer=arg_preparer,
                            task_name=task_name,
                            depth=_depth + 1,
                        )

                    _run_on_qt_main_thread(
                        lambda: prompt_overlay.enqueue_dialog(
                            question=f"{question_str}\n(Enter custom value)",
                            options=[],
                            callback=_on_custom_followup,
                            on_dismiss_callback=(
                                (lambda: _schedule_async_branch(
                                    steps=on_dismiss_steps,
                                    ctx=ctx_snap,
                                    tool_executor=tool_executor,
                                    slm_executor=slm_executor,
                                    arg_preparer=arg_preparer,
                                    task_name=task_name,
                                    depth=_depth + 1,
                                ))
                                if on_dismiss_steps
                                else None
                            ),
                            placeholder="Type your custom value and press Enter (Esc to cancel)...",
                            allow_custom_input=True,
                        )
                    )
                    return

                tail_is_conditional: bool = bool(
                    tail_steps and str(tail_steps[0].get("type", "")).lower() in ("if", "switch")
                )
                matched = _resolve_case_steps(cases_map, ans_lower)
                if matched is not None:
                    if not matched and not tail_is_conditional:
                        chosen_steps = []
                    else:
                        chosen_steps = list(matched) + tail_steps
                elif on_custom_steps:
                    chosen_steps = list(on_custom_steps) + tail_steps
                elif ans_lower in ("no", "n", "cancel", "abort", "skip") and not tail_is_conditional:
                    chosen_steps = []
                else:
                    chosen_steps = list(tail_steps)

                logger.info(
                    f"[TaskFlow] Prompt answered for task '{task_name}': answer={ans_clean!r}, "
                    f"running {len(chosen_steps)} step(s)."
                )
                _schedule_async_branch(
                    steps=chosen_steps,
                    ctx=branch_ctx,
                    tool_executor=tool_executor,
                    slm_executor=slm_executor,
                    arg_preparer=arg_preparer,
                    task_name=task_name,
                    depth=_depth + 1,
                )

            def _on_blank_enter() -> None:
                blank_ctx: Dict[str, Any] = copy.deepcopy(ctx_snap)
                if isinstance(on_blank_cfg, str) and on_blank_cfg.strip():
                    target_case: str = on_blank_cfg.strip().lower()
                    blank_ctx[var_name] = target_case
                    blank_ctx["user_input"] = target_case
                    resolved = _resolve_case_steps(cases_map, target_case)
                    chosen_steps = list(resolved or []) + tail_steps
                elif isinstance(on_blank_cfg, list):
                    blank_ctx[var_name] = ""
                    blank_ctx["user_input"] = ""
                    chosen_steps = list(on_blank_cfg) + tail_steps
                else:
                    chosen_steps = []

                logger.info(
                    f"[TaskFlow] Prompt blank-Enter for task '{task_name}' (on_blank={on_blank_cfg!r}); "
                    f"running {len(chosen_steps)} step(s)."
                )
                _schedule_async_branch(
                    steps=chosen_steps,
                    ctx=blank_ctx,
                    tool_executor=tool_executor,
                    slm_executor=slm_executor,
                    arg_preparer=arg_preparer,
                    task_name=task_name,
                    depth=_depth + 1,
                )

            def _on_prompt_dismiss() -> None:
                logger.info(
                    f"[TaskFlow] Prompt dismissed (Esc/Close) for task '{task_name}'; "
                    f"running {len(on_dismiss_steps)} dismiss step(s)."
                )
                _schedule_async_branch(
                    steps=on_dismiss_steps,
                    ctx=ctx_snap,
                    tool_executor=tool_executor,
                    slm_executor=slm_executor,
                    arg_preparer=arg_preparer,
                    task_name=task_name,
                    depth=_depth + 1,
                )

            blank_cb_arg: Optional[Callable[[], None]] = _on_blank_enter if on_blank_cfg is not None else None
            _run_on_qt_main_thread(
                lambda: prompt_overlay.enqueue_dialog(
                    question=question_str,
                    options=options_list,
                    callback=_run_with_answer,
                    on_dismiss_callback=_on_prompt_dismiss,
                    on_blank_callback=blank_cb_arg,
                    show_all_on_empty=show_all,
                    placeholder=placeholder_str,
                    allow_custom_input=allow_custom,
                    ranking_scope=f"task:{task_name}:{question_str[:48]}",
                )
            )
            executed_log.append({
                "type": "prompt",
                "question": question_str,
                "options": options_list,
            })
            # Remaining tail_steps are resumed asynchronously after user responds to Prompt Overlay
            break

    return {
        "status": "pending_interaction" if pending_interaction else "success",
        "mode": "flow",
        "locked": was_locked,
        "pending_interaction": pending_interaction,
        "executed": executed_log,
        "ctx": ctx,
    }
