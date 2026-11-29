from __future__ import annotations
import configparser
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from core.extension_manager import get_userdata_path
from core.logger import logger
from core.notification import notification_manager
from core.prompt_overlay import prompt_overlay, score_word_and_char_match


EXT_ID: str = "app_launcher"
DISPLAY_NAME: str = "App Launcher"

BLOCKED_NAME_KEYWORDS: Tuple[str, ...] = (
    "uninstall",
    "readme",
    "license",
    "release notes",
    "documentation",
    "help",
    "more...",
)


def _config_file() -> Path:
    return get_userdata_path(EXT_ID) / "config.json"


def _load_config() -> Dict[str, Any]:
    cfg_path: Path = _config_file()
    default_cfg: Dict[str, Any] = {
        "custom_apps": {},
        "noise_keywords": list(BLOCKED_NAME_KEYWORDS),
    }
    if not cfg_path.is_file():
        return default_cfg
    try:
        with open(cfg_path, "r", encoding="utf-8") as fh:
            raw: Any = json.load(fh)
        if not isinstance(raw, dict):
            return default_cfg
        custom_apps: Dict[str, str] = {
            str(k).strip(): str(v).strip()
            for k, v in dict(raw.get("custom_apps") or {}).items()
            if str(k).strip() and str(v).strip()
        }
        raw_noise = raw.get("noise_keywords")
        if isinstance(raw_noise, list):
            noise_keywords: List[str] = [
                str(item).strip().lower()
                for item in raw_noise
                if str(item).strip()
            ]
        else:
            noise_keywords = list(BLOCKED_NAME_KEYWORDS)
        return {
            "custom_apps": custom_apps,
            "noise_keywords": noise_keywords,
        }
    except Exception as exc:
        logger.warning(f"[AppLauncher] Failed to read config.json: {exc}")
        return default_cfg


def _save_config(cfg: Dict[str, Any]) -> None:
    cfg_path: Path = _config_file()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=4, ensure_ascii=False)


def _is_blocked_name(name: str, noise_keywords: List[str]) -> bool:
    low_name: str = str(name or "").strip().lower()
    if not low_name:
        return True
    for kw in noise_keywords:
        clean_kw: str = str(kw or "").strip().lower()
        if clean_kw and clean_kw in low_name:
            return True
    return False


def scan_programs(noise_keywords: Optional[List[str]] = None) -> Dict[str, str]:
    # Scans installed desktop applications on Windows (.lnk Start Menu) and Linux (.desktop entries)
    active_noise: List[str] = (
        list(noise_keywords)
        if noise_keywords is not None
        else list(_load_config().get("noise_keywords", list(BLOCKED_NAME_KEYWORDS)))
    )
    apps: Dict[str, str] = {}

    if sys.platform == "win32":
        start_menu_paths: List[str] = [
            os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
            os.path.join(os.environ.get("PROGRAMDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
        ]
        for base_path in start_menu_paths:
            if not base_path or not os.path.exists(base_path):
                continue
            for root, _, files in os.walk(base_path):
                for file_name in files:
                    if file_name.lower().endswith(".lnk"):
                        app_name: str = os.path.splitext(file_name)[0].strip()
                        if not _is_blocked_name(app_name, active_noise):
                            apps[app_name] = os.path.join(root, file_name)

    elif sys.platform.startswith("linux"):
        desktop_paths: List[str] = [
            "/usr/share/applications",
            "/usr/local/share/applications",
            "/var/lib/snapd/desktop/applications",
            "/var/lib/flatpak/exports/share/applications",
            os.path.expanduser("~/.local/share/applications"),
        ]
        for base_path in desktop_paths:
            if not os.path.exists(base_path):
                continue
            for root, _, files in os.walk(base_path):
                for file_name in files:
                    if not file_name.endswith(".desktop"):
                        continue
                    full_path: str = os.path.join(root, file_name)
                    parser: configparser.ConfigParser = configparser.ConfigParser(interpolation=None)
                    try:
                        parser.read(full_path, encoding="utf-8")
                        if "Desktop Entry" not in parser:
                            continue
                        entry = parser["Desktop Entry"]
                        if entry.get("NoDisplay", "false").lower() == "true":
                            continue
                        if entry.get("Hidden", "false").lower() == "true":
                            continue
                        if entry.get("Type") != "Application":
                            continue

                        app_name = str(entry.get("Name", "")).strip()
                        exec_cmd: str = str(entry.get("Exec", "")).strip()
                        if app_name and exec_cmd and not _is_blocked_name(app_name, active_noise):
                            clean_cmd: str = re.sub(r"%[fFuUdDnNickvm]", "", exec_cmd).strip()
                            if clean_cmd:
                                apps[app_name] = clean_cmd
                    except Exception:
                        continue

    return apps


def _get_all_apps() -> Dict[str, str]:
    # Merges scanned OS applications with manually registered custom apps (custom entries take precedence)
    cfg: Dict[str, Any] = _load_config()
    noise_keywords: List[str] = list(cfg.get("noise_keywords", list(BLOCKED_NAME_KEYWORDS)))
    merged: Dict[str, str] = scan_programs(noise_keywords=noise_keywords)
    for custom_name, custom_cmd in dict(cfg.get("custom_apps") or {}).items():
        merged[custom_name] = custom_cmd
    return merged


def _strip_matching_quotes(token: str) -> str:
    s: str = str(token or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        return s[1:-1]
    return s


def _split_command_line(text: str) -> List[str]:
    # Splits a CLI string cleanly without mangling Windows backslashes like D:\
    clean: str = str(text or "").strip()
    if not clean:
        return []
    try:
        raw_tokens: List[str] = shlex.split(clean, posix=(sys.platform != "win32"))
    except ValueError:
        raw_tokens = clean.split()
    return [_strip_matching_quotes(tok) for tok in raw_tokens if tok]


def _extract_head_and_rest(raw_cmd: str) -> Tuple[str, str]:
    # Extracts the leading executable/token (quoted or unquoted) and any trailing argument string
    s: str = str(raw_cmd or "").strip()
    if not s:
        return "", ""
    if s[0] in ('"', "'"):
        quote_ch: str = s[0]
        end_idx: int = s.find(quote_ch, 1)
        if end_idx != -1:
            return s[1:end_idx].strip(), s[end_idx + 1 :].strip()
    parts: List[str] = s.split(None, 1)
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], parts[1].strip()


def _parse_cli_args(raw_args: Any) -> List[str]:
    # Normalizes string or list arguments while preserving unquoted Windows paths containing spaces
    if raw_args is None:
        return []
    if isinstance(raw_args, (list, tuple)):
        return [str(item) for item in raw_args if item is not None and str(item) != ""]
    if not isinstance(raw_args, str):
        return [str(raw_args)]

    clean: str = raw_args.strip()
    if not clean:
        return []

    unquoted: str = _strip_matching_quotes(clean)
    expanded: str = os.path.expanduser(unquoted)
    if os.path.exists(expanded):
        return [expanded]

    if sys.platform == "win32":
        # Preserve a single unquoted drive/UNC path like D:\My Folder or D:\ even if not yet created
        if (
            '"' not in clean
            and "'" not in clean
            and (re.match(r"^[A-Za-z]:[/\\]", clean) or clean.startswith("\\\\"))
            and " -" not in clean
            and " /" not in clean
        ):
            return [clean]

    return _split_command_line(clean)


def _normalize_windows_path_arg(raw_path: str) -> str:
    clean: str = _strip_matching_quotes(raw_path)
    if not clean:
        return ""
    expanded: str = os.path.expanduser(clean)
    if re.match(r"^[A-Za-z]:$", expanded):
        return f"{expanded}\\"
    normed: str = os.path.normpath(expanded)
    if re.match(r"^[A-Za-z]:$", normed):
        return f"{normed}\\"
    return normed


def _normalize_explorer_args(exe_path: str, arg_list: List[str]) -> List[str]:
    # Normalizes path separators and /select,<path> syntax so Windows explorer.exe opens target paths reliably
    if sys.platform != "win32" or Path(exe_path).name.lower() != "explorer.exe":
        return list(arg_list)

    normalized: List[str] = []
    for raw_arg in arg_list:
        token: str = str(raw_arg or "").strip()
        if not token:
            continue
        low_tok: str = token.lower()
        if low_tok.startswith("/select,"):
            target_part: str = token[len("/select,") :].strip()
            if target_part:
                normalized.append("/select,")
                normalized.append(_normalize_windows_path_arg(target_part))
            else:
                normalized.append("/select,")
            continue
        if token.startswith("/") and not token.startswith("//"):
            normalized.append(token)
            continue
        normalized.append(_normalize_windows_path_arg(token))
    return normalized


def _resolve_executable(token: str) -> Optional[str]:
    # Resolves an executable path, system alias, or PATH binary cleanly on Windows and Linux
    clean: str = _strip_matching_quotes(token)
    if not clean:
        return None
    expanded: str = os.path.expanduser(clean)
    if os.path.isfile(expanded):
        return os.path.abspath(expanded)

    found: Optional[str] = shutil.which(expanded)
    if found:
        return found

    if sys.platform == "win32":
        low: str = clean.lower()
        builtin_aliases: Dict[str, str] = {
            "explorer": "explorer.exe",
            "file explorer": "explorer.exe",
            "windows explorer": "explorer.exe",
        }
        alias_exe: Optional[str] = builtin_aliases.get(low)
        if alias_exe:
            resolved_alias: Optional[str] = shutil.which(alias_exe)
            if resolved_alias:
                return resolved_alias
            windir_cand: str = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), alias_exe)
            if os.path.isfile(windir_cand):
                return windir_cand

        if not low.endswith((".exe", ".bat", ".cmd", ".com", ".msc")):
            found_exe: Optional[str] = shutil.which(f"{clean}.exe")
            if found_exe:
                return found_exe

    return None


def _resolve_windows_shortcut(lnk_path: str) -> Tuple[Optional[str], List[str], Optional[str]]:
    # Resolves a Windows .lnk shortcut's target executable, default arguments, and working directory
    if sys.platform != "win32" or not lnk_path.lower().endswith(".lnk"):
        return None, [], None
    ps_escaped: str = lnk_path.replace("'", "''")
    ps_script: str = (
        f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{ps_escaped}');"
        "$o=@{target=$s.TargetPath;args=$s.Arguments;cwd=$s.WorkingDirectory};"
        "$o | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=5.0,
            creationflags=0x08000000,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            data: Dict[str, Any] = json.loads(proc.stdout.strip())
            target_exe: str = str(data.get("target") or "").strip()
            default_args: List[str] = _split_command_line(str(data.get("args") or ""))
            lnk_cwd: str = str(data.get("cwd") or "").strip()
            if target_exe and os.path.exists(target_exe):
                return target_exe, default_args, (lnk_cwd if lnk_cwd and os.path.isdir(lnk_cwd) else None)
    except Exception as exc:
        logger.debug(f"[AppLauncher] Shortcut resolution fallback for '{lnk_path}': {exc}")
    return None, [], None


def _launch_command(
    app_name: str,
    command: str,
    extra_args: Optional[List[str]] = None,
    working_dir: Optional[str] = None,
) -> Tuple[bool, str]:
    # Launches an application or executable cleanly with optional CLI arguments on Windows or Linux
    target: str = str(command or "").strip()
    if not target:
        return False, f"Empty launch command for '{app_name}'."

    args_to_pass: List[str] = [str(a) for a in (extra_args or []) if a is not None and str(a) != ""]
    eff_cwd: Optional[str] = None
    if working_dir:
        cand_cwd: str = os.path.abspath(os.path.expanduser(str(working_dir).strip()))
        if os.path.isdir(cand_cwd):
            eff_cwd = cand_cwd

    try:
        if sys.platform == "win32":
            create_flags: int = 0x00000200  # CREATE_NEW_PROCESS_GROUP
            expanded_target: str = os.path.expanduser(target)

            # 1. Existing directory -> open with explorer.exe
            if os.path.isdir(expanded_target):
                explorer_exe: str = _resolve_executable("explorer.exe") or "explorer.exe"
                norm_dir: str = _normalize_windows_path_arg(expanded_target)
                subprocess.Popen(
                    [explorer_exe, norm_dir],
                    cwd=eff_cwd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=create_flags,
                )
                logger.info(f"[AppLauncher] Opened directory '{app_name}' -> {explorer_exe} {norm_dir}")
                return True, f"Opened '{norm_dir}' in File Explorer."

            # 2. Existing .lnk shortcut
            if os.path.isfile(expanded_target) and expanded_target.lower().endswith(".lnk"):
                if not args_to_pass and not eff_cwd:
                    os.startfile(expanded_target)  # type: ignore[attr-defined]
                    logger.info(f"[AppLauncher] Launched '{app_name}' -> {expanded_target}")
                    return True, f"Launched '{app_name}'."

                lnk_exe, lnk_args, lnk_cwd = _resolve_windows_shortcut(expanded_target)
                if lnk_exe:
                    final_args: List[str] = _normalize_explorer_args(lnk_exe, lnk_args + args_to_pass)
                    subprocess.Popen(
                        [lnk_exe, *final_args],
                        cwd=eff_cwd or lnk_cwd,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=create_flags,
                    )
                    logger.info(f"[AppLauncher] Launched '{app_name}' -> {[lnk_exe, *final_args]}")
                    return True, f"Launched '{app_name}' with args {final_args}."

                import ctypes

                params_str: str = subprocess.list2cmdline(args_to_pass) if args_to_pass else ""
                rc: int = int(
                    ctypes.windll.shell32.ShellExecuteW(
                        None,
                        "open",
                        expanded_target,
                        params_str or None,
                        eff_cwd,
                        1,
                    )
                )
                if rc <= 32:
                    return False, f"Windows ShellExecuteW failed for '{app_name}' (code={rc})."
                logger.info(f"[AppLauncher] Launched shortcut '{app_name}' -> {expanded_target} {params_str}")
                return True, f"Launched '{app_name}'."

            # 3. Existing executable/file directly on disk
            if os.path.isfile(expanded_target):
                if expanded_target.lower().endswith((".exe", ".bat", ".cmd", ".com")):
                    final_args = _normalize_explorer_args(expanded_target, args_to_pass)
                    subprocess.Popen(
                        [expanded_target, *final_args],
                        cwd=eff_cwd,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=create_flags,
                    )
                    logger.info(f"[AppLauncher] Launched '{app_name}' -> {[expanded_target, *final_args]}")
                    return True, f"Launched '{app_name}'."
                os.startfile(expanded_target)  # type: ignore[attr-defined]
                logger.info(f"[AppLauncher] Opened file '{app_name}' -> {expanded_target}")
                return True, f"Opened '{app_name}'."

            # 4. Command string (e.g., registered command or executable on PATH)
            cmd_head, cmd_rest = _extract_head_and_rest(target)
            resolved_exe: Optional[str] = _resolve_executable(cmd_head)
            if resolved_exe:
                base_args: List[str] = _parse_cli_args(cmd_rest)
                final_args = _normalize_explorer_args(resolved_exe, base_args + args_to_pass)
                subprocess.Popen(
                    [resolved_exe, *final_args],
                    cwd=eff_cwd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=create_flags,
                )
                logger.info(f"[AppLauncher] Launched '{app_name}' -> {[resolved_exe, *final_args]}")
                return True, f"Launched '{app_name}'."

            # 5. Shell fallback for complex registered shell commands
            full_shell_cmd: str = target
            if args_to_pass:
                full_shell_cmd = f"{target} {subprocess.list2cmdline(args_to_pass)}"
            subprocess.Popen(
                full_shell_cmd,
                shell=True,
                cwd=eff_cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=create_flags,
            )
            logger.info(f"[AppLauncher] Launched shell command '{app_name}' -> {full_shell_cmd}")
            return True, f"Launched '{app_name}'."

        # Linux / macOS launch path
        expanded_unix: str = os.path.expanduser(target)
        if os.path.isdir(expanded_unix):
            opener: Optional[str] = shutil.which("xdg-open") or shutil.which("open") or shutil.which("gio")
            if opener:
                cmd_vec: List[str] = [opener, "open", expanded_unix] if Path(opener).name == "gio" else [opener, expanded_unix]
                subprocess.Popen(
                    cmd_vec,
                    cwd=eff_cwd,
                    start_new_session=True,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                logger.info(f"[AppLauncher] Opened directory '{app_name}' -> {cmd_vec}")
                return True, f"Opened '{expanded_unix}'."

        cmd_tokens: List[str] = [expanded_unix] if os.path.isfile(expanded_unix) else shlex.split(target)
        cmd_vec = cmd_tokens + args_to_pass
        subprocess.Popen(
            cmd_vec,
            cwd=eff_cwd,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        logger.info(f"[AppLauncher] Launched '{app_name}' -> {cmd_vec}")
        return True, f"Launched '{app_name}'."
    except Exception as exc:
        logger.error(f"[AppLauncher] Failed to launch '{app_name}' ({target}, args={args_to_pass}): {exc}")
        return False, f"Failed to launch '{app_name}': {exc}"


def _match_app_prefix_with_args(raw_query: str, apps: Dict[str, str]) -> Optional[Tuple[str, str, List[str]]]:
    # Matches an app name prefix followed by whitespace + inline arguments (e.g. 'Visual Studio Code D:\proj')
    clean: str = str(raw_query or "").strip()
    low: str = clean.lower()
    if not clean:
        return None
    for name in sorted(apps.keys(), key=lambda s: len(s), reverse=True):
        low_name: str = name.lower()
        if low.startswith(low_name) and len(clean) > len(name) and clean[len(name)].isspace():
            rest_str: str = clean[len(name) :].strip()
            return name, apps[name], _parse_cli_args(rest_str)
    return None


def _resolve_app_match(query: str, apps: Dict[str, str]) -> Optional[Tuple[str, str]]:
    clean_q: str = str(query or "").strip()
    if not clean_q:
        return None
    low_q: str = clean_q.lower()
    for name, cmd in apps.items():
        if name.lower() == low_q:
            return name, cmd

    best_score: float = 0.0
    best_pair: Optional[Tuple[str, str]] = None
    for name, cmd in apps.items():
        sc: float = score_word_and_char_match(clean_q, name)
        if sc > best_score:
            best_score = sc
            best_pair = (name, cmd)
    if best_score >= 95.0 and best_pair is not None:
        return best_pair
    return None


def on_active() -> None:
    logger.info(f"{DISPLAY_NAME} ({EXT_ID}) activated.")


def on_deactive() -> None:
    logger.info(f"{DISPLAY_NAME} ({EXT_ID}) deactivated.")


def app_launch(
    app: Optional[str] = None,
    args: Optional[Any] = None,
    working_dir: Optional[str] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    # Launches an app/executable/path with optional CLI arguments, or spawns Prompt Overlay picker if omitted
    apps: Dict[str, str] = _get_all_apps()
    raw_app_val: Any = (
        app
        if app not in (None, "")
        else (
            kwargs.get("command")
            or kwargs.get("cmd")
            or kwargs.get("program")
            or kwargs.get("executable")
            or kwargs.get("target")
        )
    )
    raw_args_val: Any = (
        args
        if args is not None
        else (
            kwargs.get("arguments")
            if "arguments" in kwargs
            else (
                kwargs.get("arg")
                if "arg" in kwargs
                else (kwargs.get("params") if "params" in kwargs else kwargs.get("path"))
            )
        )
    )
    eff_working_dir: Optional[str] = (
        str(working_dir).strip()
        if working_dir
        else (str(kwargs.get("cwd")).strip() if kwargs.get("cwd") else None)
    )

    clean_app: str = str(raw_app_val or "").strip()
    parsed_extra_args: List[str] = _parse_cli_args(raw_args_val)

    if not clean_app:
        sorted_names: List[str] = sorted(apps.keys(), key=lambda s: s.lower())
        if not sorted_names:
            return {
                "status": "error",
                "message": "No installed or registered applications were found.",
            }

        def _on_pick(selected_name: str) -> None:
            picked: str = str(selected_name or "").strip()
            if not picked:
                return
            res: Dict[str, Any] = app_launch(app=picked)
            if str(res.get("status", "")).lower() != "success":
                notification_manager.notify(
                    title="App Launch Failed",
                    message=str(res.get("message", f"Could not launch '{picked}'.")),
                    level="error",
                )

        prompt_overlay.enqueue_dialog(
            title="Launch Application",
            choices=sorted_names,
            callback=_on_pick,
            placeholder="Type an application name or command (e.g. explorer.exe D:\\)...",
            show_all_on_empty=True,
            allow_custom_input=True,
        )
        return {
            "status": "success",
            "action": "prompt_overlay_picker",
            "available_count": len(sorted_names),
            "message": f"Opened Prompt Overlay picker with {len(sorted_names)} applications.",
        }

    # 1. Exact registered / scanned app name match
    low_app: str = clean_app.lower()
    for exact_name, exact_cmd in apps.items():
        if exact_name.lower() == low_app:
            ok, msg = _launch_command(
                exact_name,
                exact_cmd,
                extra_args=parsed_extra_args,
                working_dir=eff_working_dir,
            )
            return {
                "status": "success" if ok else "error",
                "app": exact_name,
                "command": exact_cmd,
                "args": parsed_extra_args,
                "message": msg,
            }

    # 2. Direct existing local path (folder, file, or executable path)
    unquoted_app: str = _strip_matching_quotes(clean_app)
    expanded_app: str = os.path.expanduser(unquoted_app)
    if os.path.exists(expanded_app):
        ok, msg = _launch_command(
            Path(expanded_app).name or expanded_app,
            expanded_app,
            extra_args=parsed_extra_args,
            working_dir=eff_working_dir,
        )
        return {
            "status": "success" if ok else "error",
            "app": expanded_app,
            "command": expanded_app,
            "args": parsed_extra_args,
            "message": msg,
        }

    # 3. Direct executable/command with optional inline arguments (e.g. 'explorer.exe D:\')
    head_token, rest_str = _extract_head_and_rest(clean_app)
    resolved_exe: Optional[str] = _resolve_executable(head_token)
    if resolved_exe:
        inline_args: List[str] = _parse_cli_args(rest_str) if rest_str else []
        combined_args: List[str] = inline_args + parsed_extra_args
        display_exe: str = Path(resolved_exe).name or head_token
        ok, msg = _launch_command(
            display_exe,
            resolved_exe,
            extra_args=combined_args,
            working_dir=eff_working_dir,
        )
        return {
            "status": "success" if ok else "error",
            "app": display_exe,
            "command": resolved_exe,
            "args": combined_args,
            "message": msg,
        }

    # 4. Exact app name prefix followed by inline arguments (e.g. 'Visual Studio Code D:\project')
    prefix_match = _match_app_prefix_with_args(clean_app, apps)
    if prefix_match is not None:
        matched_name, matched_cmd, inline_args = prefix_match
        combined_args = inline_args + parsed_extra_args
        ok, msg = _launch_command(
            matched_name,
            matched_cmd,
            extra_args=combined_args,
            working_dir=eff_working_dir,
        )
        return {
            "status": "success" if ok else "error",
            "app": matched_name,
            "command": matched_cmd,
            "args": combined_args,
            "message": msg,
        }

    # 5. Fuzzy app name match (only when no unresolvable inline command arguments were supplied)
    match = _resolve_app_match(clean_app, apps)
    if match is None and rest_str:
        match = _resolve_app_match(head_token, apps)
        if match is not None:
            parsed_extra_args = _parse_cli_args(rest_str) + parsed_extra_args

    if match is None:
        return {
            "status": "error",
            "message": f"No application or executable matching '{clean_app}' was found.",
        }

    matched_name, matched_cmd = match
    ok, msg = _launch_command(
        matched_name,
        matched_cmd,
        extra_args=parsed_extra_args,
        working_dir=eff_working_dir,
    )
    return {
        "status": "success" if ok else "error",
        "app": matched_name,
        "command": matched_cmd,
        "args": parsed_extra_args,
        "message": msg,
    }


def app_list() -> Dict[str, Any]:
    apps: Dict[str, str] = _get_all_apps()
    sorted_names: List[str] = sorted(apps.keys(), key=lambda s: s.lower())
    return {
        "status": "success",
        "count": len(sorted_names),
        "apps": [{"name": name, "command": apps[name]} for name in sorted_names],
    }


def app_search(q: str, n: int = 10) -> Dict[str, Any]:
    query: str = str(q or "").strip()
    if not query:
        return {"status": "error", "message": "Search query 'q' cannot be empty."}
    try:
        limit: int = max(1, min(100, int(n or 10)))
    except Exception:
        limit = 10

    apps: Dict[str, str] = _get_all_apps()
    scored: List[Tuple[float, str, str]] = []
    for name, cmd in apps.items():
        sc: float = score_word_and_char_match(query, name)
        if sc > 0.0:
            scored.append((sc, name, cmd))
    scored.sort(key=lambda item: (-item[0], item[1].lower()))
    top_items = [
        {"name": name, "command": cmd, "score": round(sc, 2)}
        for sc, name, cmd in scored[:limit]
    ]
    return {
        "status": "success",
        "query": query,
        "count": len(top_items),
        "results": top_items,
    }


def app_register(name: str, command: str) -> Dict[str, Any]:
    clean_name: str = str(name or "").strip()
    clean_cmd: str = str(command or "").strip()
    if not clean_name or not clean_cmd:
        return {"status": "error", "message": "Both 'name' and 'command' are required."}
    cfg: Dict[str, Any] = _load_config()
    custom_apps: Dict[str, str] = dict(cfg.get("custom_apps") or {})
    custom_apps[clean_name] = clean_cmd
    cfg["custom_apps"] = custom_apps
    _save_config(cfg)
    logger.info(f"[AppLauncher] Registered custom app '{clean_name}' -> {clean_cmd}")
    return {
        "status": "success",
        "name": clean_name,
        "command": clean_cmd,
        "message": f"Registered application '{clean_name}'.",
    }


def app_unregister(name: str) -> Dict[str, Any]:
    clean_name: str = str(name or "").strip()
    if not clean_name:
        return {"status": "error", "message": "Application 'name' is required."}
    cfg: Dict[str, Any] = _load_config()
    custom_apps: Dict[str, str] = dict(cfg.get("custom_apps") or {})
    target_key: Optional[str] = None
    for existing in custom_apps.keys():
        if existing.lower() == clean_name.lower():
            target_key = existing
            break
    if target_key is None:
        return {
            "status": "error",
            "message": f"Manually registered application '{clean_name}' not found.",
        }
    custom_apps.pop(target_key, None)
    cfg["custom_apps"] = custom_apps
    _save_config(cfg)
    logger.info(f"[AppLauncher] Unregistered custom app '{target_key}'")
    return {
        "status": "success",
        "name": target_key,
        "message": f"Unregistered application '{target_key}'.",
    }


def app_noise_keyword_list() -> Dict[str, Any]:
    cfg: Dict[str, Any] = _load_config()
    keywords: List[str] = list(cfg.get("noise_keywords", list(BLOCKED_NAME_KEYWORDS)))
    return {
        "status": "success",
        "count": len(keywords),
        "keywords": keywords,
    }


def app_noise_keyword_add(key: str) -> Dict[str, Any]:
    clean_key: str = str(key or "").strip().lower()
    if not clean_key:
        return {"status": "error", "message": "Noise keyword 'key' cannot be empty."}
    cfg: Dict[str, Any] = _load_config()
    keywords: List[str] = list(cfg.get("noise_keywords", list(BLOCKED_NAME_KEYWORDS)))
    if clean_key not in keywords:
        keywords.append(clean_key)
        cfg["noise_keywords"] = keywords
        _save_config(cfg)
    return {
        "status": "success",
        "key": clean_key,
        "keywords": keywords,
        "message": f"Added noise keyword '{clean_key}'.",
    }


def app_noise_keyword_remove(key: str) -> Dict[str, Any]:
    clean_key: str = str(key or "").strip().lower()
    if not clean_key:
        return {"status": "error", "message": "Noise keyword 'key' cannot be empty."}
    cfg: Dict[str, Any] = _load_config()
    keywords: List[str] = list(cfg.get("noise_keywords", list(BLOCKED_NAME_KEYWORDS)))
    if clean_key not in keywords:
        return {
            "status": "error",
            "message": f"Noise keyword '{clean_key}' is not in the filter list.",
        }
    keywords = [k for k in keywords if k != clean_key]
    cfg["noise_keywords"] = keywords
    _save_config(cfg)
    return {
        "status": "success",
        "key": clean_key,
        "keywords": keywords,
        "message": f"Removed noise keyword '{clean_key}'.",
    }


def execute(**kwargs: Any) -> Dict[str, Any]:
    return app_launch(**kwargs)


def run(**kwargs: Any) -> Dict[str, Any]:
    return execute(**kwargs)
