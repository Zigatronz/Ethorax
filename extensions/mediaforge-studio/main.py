from __future__ import annotations

import atexit
import logging
import os
from pathlib import Path
import shutil
import json
import subprocess
import sys
import threading
import time
import webbrowser
from typing import Any, Callable, Dict, List, Optional

EXT_DIR: Path = Path(__file__).resolve().parent
EXT_ID: str = "mediaforge_studio"
EXT_NAME: str = "MediaForge Studio"
VALID_TABS: tuple[str, ...] = (
    "cleaner",
    "merge",
    "bulk-merge",
    "trimmer",
    "to-jpg",
    "video-rotator",
    "video-mp4",
    "video-compress",
    "pdf-png",
    "qr-tools",
    "trash",
    "settings",
)


def _ensure_ext_on_sys_path() -> None:
    ext_str: str = str(EXT_DIR)
    if ext_str not in sys.path:
        sys.path.insert(0, ext_str)
    ethorax_root: Path = EXT_DIR.parent.parent
    if (ethorax_root / "core").is_dir():
        root_str: str = str(ethorax_root)
        if root_str not in sys.path:
            sys.path.insert(0, root_str)


class _FallbackNotificationManager:
    def notify(
        self,
        title: str,
        message: str,
        level: str = "notify",
        duration_ms: int = 5000,
        callback: Optional[Callable[[], None]] = None,
        play_audio: bool = True,
    ) -> None:
        _ = (title, message, level, duration_ms, callback, play_audio)


def _fallback_get_userdata_path(ext_name: Optional[str] = None) -> Path:
    folder_name: str = ext_name or EXT_ID
    ethorax_root: Path = EXT_DIR.parent.parent
    if (ethorax_root / "core").is_dir():
        base_dir: Path = ethorax_root / "userdata" / "extensions" / folder_name
    else:
        base_dir = Path.home() / ".ethorax" / "userdata" / "extensions" / folder_name
    base_dir.mkdir(parents=True, exist_ok=True)
    return base_dir


def _fallback_notify_missing_dependency(package_name: str, feature_name: str = "") -> None:
    logger.warning(f"Missing optional library '{package_name}' for {feature_name or EXT_NAME}.")


try:
    from core.logger import logger as _core_logger
    logger: Any = _core_logger
except ImportError:
    logger = logging.getLogger(EXT_ID)

try:
    from core.extension_manager import get_userdata_path as _core_get_userdata_path
    get_userdata_path: Callable[[Optional[str]], Path] = _core_get_userdata_path
except ImportError:
    get_userdata_path = _fallback_get_userdata_path

try:
    from core.notification import notification_manager as _core_notification_manager
    notification_manager: Any = _core_notification_manager
except ImportError:
    notification_manager = _FallbackNotificationManager()

try:
    from core.dependencies import notify_missing_dependency as _core_notify_missing_dependency
    notify_missing_dependency: Callable[[str, str], None] = _core_notify_missing_dependency
except ImportError:
    notify_missing_dependency = _fallback_notify_missing_dependency


_NO_WINDOW_FLAGS: int = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_studio_process: Optional[subprocess.Popen[bytes]] = None
_studio_launch_mode: str = "desktop"
_studio_web_port: int = 3000
_studio_recent_logs: List[str] = []
_qt_quit_hooked: bool = False
_theme_hooked: bool = False


def _terminate_studio_process() -> None:
    global _studio_process
    proc: Optional[subprocess.Popen[bytes]] = _studio_process
    _studio_process = None
    if proc is None:
        return

    try:
        if proc.stdin is not None:
            try:
                proc.stdin.write(b"q")
                proc.stdin.flush()
            except Exception as exc:
                _ = exc
            try:
                proc.stdin.close()
            except Exception as exc:
                _ = exc

        if proc.poll() is None:
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired as exc:
                _ = exc

        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired as exc:
                _ = exc

        if proc.poll() is None:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=_NO_WINDOW_FLAGS,
                    timeout=5,
                )
            else:
                proc.kill()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired as exc:
                    _ = exc
    except Exception as exc:
        logger.error(f"Error stopping {EXT_NAME} process: {exc}")


def _send_studio_stdin_cmd(proc: Optional[subprocess.Popen[bytes]], cmd_line: str) -> bool:
    if proc is None or proc.poll() is not None or proc.stdin is None:
        return False
    try:
        proc.stdin.write(f"{cmd_line}\n".encode("utf-8"))
        proc.stdin.flush()
        return True
    except Exception as exc:
        logger.debug(f"Failed sending '{cmd_line}' to {EXT_NAME}: {exc}")
        return False


def _send_studio_undo(proc: subprocess.Popen[bytes], undo_token: str) -> None:
    if not undo_token:
        return
    _send_studio_stdin_cmd(proc, f"UNDO:{undo_token}")


def _on_ethorax_theme_changed(payload: Any = None) -> None:
    if isinstance(payload, dict) and isinstance(payload.get("colors"), dict):
        compact_payload: Dict[str, Any] = {
            "id": str(payload.get("id", "ethorax")),
            "name": str(payload.get("name", "Ethorax")),
            "mode": str(payload.get("mode", "dark")),
            "colors": dict(payload.get("colors", {})),
        }
        try:
            encoded: str = json.dumps(compact_payload, separators=(",", ":"))
            _send_studio_stdin_cmd(_studio_process, f"THEME_REFRESH:{encoded}")
            return
        except Exception:
            pass
    _send_studio_stdin_cmd(_studio_process, "THEME_REFRESH")


def _hook_theme_changes() -> None:
    global _theme_hooked
    if _theme_hooked:
        return
    try:
        from core.theme import theme_manager

        theme_manager.theme_changed.connect(_on_ethorax_theme_changed)
        _theme_hooked = True
    except Exception:
        return


def _unhook_theme_changes() -> None:
    global _theme_hooked
    if not _theme_hooked:
        return
    try:
        from core.theme import theme_manager

        theme_manager.theme_changed.disconnect(_on_ethorax_theme_changed)
    except Exception:
        pass
    _theme_hooked = False


def _start_studio_stdout_bridge(proc: subprocess.Popen[bytes]) -> None:
    # Reads ETHORAX_NOTIFY events and forwards any child stderr/stdout diagnostics to Ethorax logger
    def _reader() -> None:
        stream = proc.stdout
        if stream is None:
            return
        prefix: str = "ETHORAX_NOTIFY:"
        try:
            while True:
                raw_line: bytes = stream.readline()
                if not raw_line:
                    break
                line: str = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                if not line.startswith(prefix):
                    _studio_recent_logs.append(line)
                    if len(_studio_recent_logs) > 25:
                        del _studio_recent_logs[:-25]
                    logger.warning(f"[{EXT_NAME} subprocess] {line}")
                    continue
                payload_str: str = line[len(prefix):].strip()
                try:
                    data: Any = json.loads(payload_str)
                except Exception:
                    continue
                if not isinstance(data, dict):
                    continue
                title: str = str(data.get("title") or EXT_NAME).strip()
                message: str = str(data.get("message") or "").strip()
                if not message:
                    continue
                level: str = str(data.get("level") or "notify").strip().lower()
                if level not in ("notify", "warning", "error"):
                    level = "notify"
                try:
                    duration_ms: int = max(5000, int(data.get("duration_ms") or 5000))
                except Exception:
                    duration_ms = 5000
                undo_token: str = str(data.get("undo_token") or "").strip()
                cb: Optional[Callable[[], None]] = (
                    (lambda p=proc, tok=undo_token: _send_studio_undo(p, tok))
                    if undo_token
                    else None
                )
                notification_manager.notify(
                    title=title,
                    message=message,
                    level=level,
                    duration_ms=duration_ms,
                    callback=cb,
                )
        except Exception as exc:
            logger.debug(f"{EXT_NAME} stdout notification bridge closed: {exc}")

    threading.Thread(
        target=_reader,
        name="MediaForgeNotifyBridge",
        daemon=True,
    ).start()


def _hook_qt_about_to_quit() -> None:
    global _qt_quit_hooked
    if _qt_quit_hooked:
        return
    try:
        from PySide6.QtCore import QCoreApplication
        app_instance: Any = QCoreApplication.instance()
        if app_instance is not None:
            app_instance.aboutToQuit.connect(_terminate_studio_process)
            _qt_quit_hooked = True
    except Exception:
        return


atexit.register(_terminate_studio_process)


def _get_storage_dir() -> Path:
    storage_path: Path = get_userdata_path(EXT_ID)
    storage_path.mkdir(parents=True, exist_ok=True)
    return storage_path


def _get_configured_trash_dir() -> str:
    _ensure_ext_on_sys_path()
    from internal.settings import SettingsManager
    return str(SettingsManager().get().get("trash_directory", "trash"))


def _resolve_python_executable(launch_mode: str) -> str:
    exe_path: Path = Path(sys.executable)
    if launch_mode == "desktop" and sys.platform == "win32":
        pythonw_path: Path = exe_path.with_name("pythonw.exe")
        if pythonw_path.exists():
            return str(pythonw_path)
    return str(exe_path)


def _launch_studio_app(
    tab: Optional[str] = None,
    launch_mode: str = "desktop",
    port: int = 3000,
) -> Dict[str, Any]:
    global _studio_process, _studio_launch_mode, _studio_web_port

    _hook_qt_about_to_quit()
    _hook_theme_changes()

    gui_script: Path = EXT_DIR / "internal" / "gui.py"
    if not gui_script.exists():
        msg: str = f"MediaForge Studio GUI entrypoint not found at {gui_script}"
        logger.error(msg)
        return {"status": "error", "message": msg}

    clean_mode: str = str(launch_mode or "desktop").strip().lower()
    if clean_mode not in ("desktop", "web"):
        clean_mode = "desktop"

    if clean_mode == "desktop":
        try:
            import webview
            _ = webview
        except ImportError:
            notify_missing_dependency("pywebview", f"{EXT_NAME} Desktop Window")
            clean_mode = "web"

    clean_tab: str = str(tab or "").strip().lower()
    if clean_tab and clean_tab not in VALID_TABS:
        clean_tab = ""

    safe_port: int = int(port) if int(port) > 0 else 3000

    if _studio_process is not None and _studio_process.poll() is None:
        if _studio_launch_mode == "web":
            url: str = f"http://127.0.0.1:{_studio_web_port}"
            if clean_tab:
                url = f"{url}/?tab={clean_tab}"
            webbrowser.open(url)
            return {
                "status": "success",
                "already_running": True,
                "pid": _studio_process.pid,
                "launch_mode": "web",
                "url": url,
                "tab": clean_tab or "cleaner",
                "message": f"{EXT_NAME} is already running; opened {url} in browser.",
            }
        _send_studio_stdin_cmd(_studio_process, f"FOCUS:{clean_tab}")
        return {
            "status": "success",
            "already_running": True,
            "pid": _studio_process.pid,
            "launch_mode": "desktop",
            "tab": clean_tab or "cleaner",
            "message": f"{EXT_NAME} is already running (PID {_studio_process.pid}); brought window to front.",
        }

    _studio_recent_logs.clear()
    py_bin: str = _resolve_python_executable(clean_mode)
    cmd: List[str] = [
        py_bin,
        str(gui_script),
        "--parent-pid",
        str(os.getpid()),
        "--watch-stdin",
        "--port",
        str(safe_port),
    ]
    if clean_mode == "web":
        cmd.extend(["--web", "--open-browser"])
    if clean_tab:
        cmd.extend(["--tab", clean_tab])

    proc: subprocess.Popen[bytes] = subprocess.Popen(
        cmd,
        cwd=str(EXT_DIR),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=_NO_WINDOW_FLAGS,
    )
    _studio_process = proc
    _studio_launch_mode = clean_mode
    _studio_web_port = safe_port
    _start_studio_stdout_bridge(proc)

    # Brief startup health check so immediate import/runtime crashes are surfaced instead of silent failure
    time.sleep(0.55)
    exit_code: Optional[int] = proc.poll()
    if exit_code is not None:
        _studio_process = None
        tail_err: str = " | ".join(_studio_recent_logs[-4:]) if _studio_recent_logs else f"Exit code {exit_code}"
        err_msg: str = f"{EXT_NAME} failed to start ({tail_err})."
        logger.error(err_msg)
        notification_manager.notify(
            f"{EXT_NAME} Launch Failed",
            tail_err[:220],
            level="error",
            duration_ms=7000,
        )
        return {
            "status": "error",
            "exit_code": exit_code,
            "message": err_msg,
        }

    target_desc: str = f" on tab '{clean_tab}'" if clean_tab else ""
    notification_manager.notify(
        EXT_NAME,
        f"Launched {EXT_NAME}{target_desc}.",
        level="notify",
        duration_ms=5000,
    )
    logger.info(f"Launched {EXT_NAME} (PID {proc.pid}, mode={clean_mode}, tab={clean_tab or 'default'}).")

    result: Dict[str, Any] = {
        "status": "success",
        "pid": proc.pid,
        "launch_mode": clean_mode,
        "tab": clean_tab or "cleaner",
        "message": f"Launched {EXT_NAME}{target_desc}.",
    }
    if clean_mode == "web":
        result["url"] = f"http://127.0.0.1:{safe_port}"
    return result


def _action_generate_qr(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    _ensure_ext_on_sys_path()
    from internal.qr_ops import copy_png_bytes_to_clipboard, generate_qr_code

    text_val: str = str(kwargs.get("text") or "").strip()
    if not text_val:
        return {"status": "error", "message": "Missing required 'text' parameter for generate_qr."}

    ecc_val: str = str(kwargs.get("ecc") or "M").upper()
    copy_flag: bool = bool(kwargs.get("copy_to_clipboard", False))

    gen_res: Dict[str, Any] = generate_qr_code(text_val, ecc=ecc_val)
    if gen_res.get("status") != "success":
        return {"status": "error", "message": str(gen_res.get("message") or "QR generation failed.")}

    qr_dir: Path = _get_storage_dir() / "qr_exports"
    qr_dir.mkdir(parents=True, exist_ok=True)
    out_file: Path = qr_dir / f"qr_{int(time.time() * 1000)}.png"
    png_bytes: bytes = bytes(gen_res["png_bytes"])
    out_file.write_bytes(png_bytes)

    clipboard_status: str = "skipped"
    if copy_flag:
        clip_res: Dict[str, Any] = copy_png_bytes_to_clipboard(png_bytes)
        clipboard_status = str(clip_res.get("status") or "error")

    notification_manager.notify(
        EXT_NAME,
        f"QR code generated ({gen_res.get('width')}x{gen_res.get('height')}).",
        level="notify",
        duration_ms=5000,
    )
    return {
        "status": "success",
        "action": "generate_qr",
        "output_path": str(out_file),
        "width": gen_res.get("width"),
        "height": gen_res.get("height"),
        "version": gen_res.get("version"),
        "ecc": gen_res.get("ecc"),
        "clipboard_status": clipboard_status,
        "message": f"QR code saved to {out_file}.",
    }


def _action_decode_qr(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    _ensure_ext_on_sys_path()
    from internal.qr_ops import decode_qr_from_image

    input_path: str = str(kwargs.get("input_path") or "").strip()
    if not input_path:
        return {"status": "error", "message": "Missing required 'input_path' parameter for decode_qr."}

    res: Dict[str, Any] = decode_qr_from_image(file_path=input_path)
    if res.get("status") != "success":
        return {
            "status": "error",
            "action": "decode_qr",
            "message": str(res.get("message") or "No QR code detected."),
        }

    return {
        "status": "success",
        "action": "decode_qr",
        "text": res.get("text", ""),
        "engine": res.get("engine", ""),
        "elapsed_ms": res.get("elapsed_ms", 0),
        "message": "QR code decoded successfully.",
    }


def _action_pdf_to_png(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    _ensure_ext_on_sys_path()
    from internal.pdf_ops import convert_pdf_to_pngs

    input_path: str = str(kwargs.get("input_path") or "").strip()
    if not input_path:
        return {"status": "error", "message": "Missing required 'input_path' parameter for pdf_to_png."}

    res: Dict[str, Any] = convert_pdf_to_pngs(input_path, dpi=300)
    if res.get("status") != "success":
        return {
            "status": "error",
            "action": "pdf_to_png",
            "message": str(res.get("message") or "PDF to PNG conversion failed."),
        }

    notification_manager.notify(
        EXT_NAME,
        f"Converted {res.get('page_count', 0)} PDF page(s) to PNG.",
        level="notify",
        duration_ms=5000,
    )
    return {
        "status": "success",
        "action": "pdf_to_png",
        "output_dir": res.get("output_dir", ""),
        "page_count": res.get("page_count", 0),
        "engine": res.get("engine", ""),
        "elapsed_ms": res.get("elapsed_ms", 0),
        "message": f"Exported {res.get('page_count', 0)} PNG page(s) to {res.get('output_dir', '')}.",
    }


def _action_image_to_jpg(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    _ensure_ext_on_sys_path()
    from internal.image_ops import convert_image_to_jpg
    from internal.utils import delete_file_safely

    input_path: str = str(kwargs.get("input_path") or "").strip()
    if not input_path:
        return {"status": "error", "message": "Missing required 'input_path' parameter for image_to_jpg."}

    trash_dir_name: str = _get_configured_trash_dir()

    def _trash_helper(target_file: str) -> Optional[str]:
        ok, dest = delete_file_safely(target_file, trash_dir_name=trash_dir_name)
        return dest if ok else None

    res: Dict[str, Any] = convert_image_to_jpg(input_path, _trash_helper, quality=80)
    if res.get("status") != "success":
        return {
            "status": "error",
            "action": "image_to_jpg",
            "message": str(res.get("message") or "Image to JPG conversion failed."),
        }

    return {
        "status": "success",
        "action": "image_to_jpg",
        "output_path": res.get("output_path", ""),
        "trash_path": res.get("trash_path", ""),
        "orig_size": res.get("orig_size", 0),
        "output_size": res.get("output_size", 0),
        "message": f"Converted to JPG at {res.get('output_path', '')}.",
    }


def _action_video_to_mp4(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    _ensure_ext_on_sys_path()
    from internal.utils import delete_file_safely
    from internal.video_ops import convert_video_to_mp4_strict_copy

    input_path: str = str(kwargs.get("input_path") or "").strip()
    if not input_path:
        return {"status": "error", "message": "Missing required 'input_path' parameter for video_to_mp4."}

    trash_dir_name: str = _get_configured_trash_dir()

    def _trash_helper(target_file: str) -> Optional[str]:
        ok, dest = delete_file_safely(target_file, trash_dir_name=trash_dir_name)
        return dest if ok else None

    res: Dict[str, Any] = convert_video_to_mp4_strict_copy(input_path, _trash_helper)
    if res.get("status") != "success":
        return {
            "status": "error",
            "action": "video_to_mp4",
            "message": str(res.get("message") or "Lossless MP4 remux failed."),
        }

    return {
        "status": "success",
        "action": "video_to_mp4",
        "output_path": res.get("output_path", ""),
        "trash_path": res.get("trash_path", ""),
        "video_codec": res.get("video_codec", ""),
        "audio_codec": res.get("audio_codec", ""),
        "message": f"Remuxed without re-encoding to {res.get('output_path', '')}.",
    }


def _action_probe_video_compress(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    _ensure_ext_on_sys_path()
    from internal.video_ops import build_smart_compress_presets, probe_video_info

    input_path: str = str(kwargs.get("input_path") or "").strip()
    if not input_path:
        return {"status": "error", "message": "Missing required 'input_path' parameter for probe_video_compress."}

    probe: Dict[str, Any] = probe_video_info(input_path)
    if probe.get("status") != "success":
        return {
            "status": "error",
            "action": "probe_video_compress",
            "message": str(probe.get("message") or "Video probe failed."),
        }

    tier_label: str
    presets: List[Dict[str, Any]]
    tier_label, presets = build_smart_compress_presets(probe)
    return {
        "status": "success",
        "action": "probe_video_compress",
        "file_path": input_path,
        "resolution": f"{probe.get('width', 0)}x{probe.get('height', 0)}",
        "fps": probe.get("fps", 0),
        "duration_sec": probe.get("duration_sec", 0),
        "size_bytes": probe.get("size_bytes", 0),
        "tier_label": tier_label,
        "presets": presets,
        "message": f"Detected {tier_label} video with {len(presets)} smart downscale preset(s).",
    }


def _action_compress_video(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    _ensure_ext_on_sys_path()
    from internal.utils import delete_file_safely
    from internal.video_ops import (
        build_smart_compress_presets,
        compress_video_hevc_ssim,
        probe_video_info,
    )

    input_path: str = str(kwargs.get("input_path") or "").strip()
    if not input_path:
        return {"status": "error", "message": "Missing required 'input_path' parameter for compress_video."}

    probe: Dict[str, Any] = probe_video_info(input_path)
    if probe.get("status") != "success":
        return {
            "status": "error",
            "action": "compress_video",
            "message": str(probe.get("message") or "Video probe failed."),
        }

    presets: List[Dict[str, Any]]
    _, presets = build_smart_compress_presets(probe)
    if not presets:
        return {"status": "error", "action": "compress_video", "message": "No valid downscale presets available."}

    requested_preset: str = str(kwargs.get("preset") or "").strip().lower()
    selected: Dict[str, Any] = presets[0]
    if requested_preset:
        for item in presets:
            if str(item.get("id", "")).lower() == requested_preset:
                selected = item
                break

    comp_res: Dict[str, Any] = compress_video_hevc_ssim(
        input_path=input_path,
        target_height=int(selected["target_height"]),
        target_fps=selected.get("target_fps"),
        duration_sec=float(probe.get("duration_sec") or 0.0),
    )
    if comp_res.get("status") != "success":
        return {
            "status": "error",
            "action": "compress_video",
            "message": str(comp_res.get("message") or "HEVC compression failed."),
        }

    src_path: Path = Path(input_path).resolve()
    generated_path: Path = Path(str(comp_res.get("output_path") or comp_res["temp_path"]))
    replace_orig: bool = bool(kwargs.get("replace_original", False))

    if replace_orig:
        trash_dir_name: str = _get_configured_trash_dir()
        trash_ok, trash_dest = delete_file_safely(str(src_path), trash_dir_name=trash_dir_name)
        if not trash_ok or not trash_dest:
            if generated_path.exists():
                generated_path.unlink()
            return {"status": "error", "action": "compress_video", "message": "Failed moving original video to Trash."}
        final_path: Path = src_path.parent / f"{src_path.stem}.mp4"
        shutil.move(str(generated_path), str(final_path))
        mode_msg: str = "Replaced original video (original moved to Trash)."
    else:
        final_path = generated_path
        mode_msg = "Kept both original and compressed video."

    notification_manager.notify(
        EXT_NAME,
        f"Compressed {src_path.name} ({comp_res.get('saved_pct', 0)}% saved).",
        level="notify",
        duration_ms=5000,
    )
    return {
        "status": "success",
        "action": "compress_video",
        "preset": selected.get("label", ""),
        "output_path": str(final_path),
        "orig_size_mb": comp_res.get("orig_size_mb", 0),
        "compressed_size_mb": comp_res.get("compressed_size_mb", 0),
        "saved_mb": comp_res.get("saved_mb", 0),
        "saved_pct": comp_res.get("saved_pct", 0),
        "elapsed_sec": comp_res.get("elapsed_sec", 0),
        "message": f"{mode_msg} Saved to {final_path}.",
    }


def _handle_media_action(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    action_name: str = str(kwargs.get("action") or "").strip().lower()
    handlers: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {
        "generate_qr": _action_generate_qr,
        "decode_qr": _action_decode_qr,
        "pdf_to_png": _action_pdf_to_png,
        "image_to_jpg": _action_image_to_jpg,
        "video_to_mp4": _action_video_to_mp4,
        "probe_video_compress": _action_probe_video_compress,
        "compress_video": _action_compress_video,
    }
    handler: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = handlers.get(action_name)
    if handler is None:
        return {
            "status": "error",
            "message": f"Unsupported action '{action_name}'. Valid actions: {', '.join(handlers.keys())}.",
        }
    return handler(kwargs)


def open_mediaforge_studio(
    tab: Optional[str] = None,
    launch_mode: str = "desktop",
    port: int = 3000,
) -> Dict[str, Any]:
    # Tool function matched directly by function.name in extension.json
    try:
        return _launch_studio_app(tab=tab, launch_mode=launch_mode, port=port)
    except Exception as exc:
        logger.error(f"{EXT_NAME} launch error: {exc}")
        notification_manager.notify(EXT_NAME, f"Error: {exc}", level="error", duration_ms=5000)
        return {
            "status": "error",
            "message": f"{EXT_NAME} launch failed: {exc}",
        }


def mediaforge_media_action(
    action: str = "",
    input_path: str = "",
    text: str = "",
    ecc: str = "M",
    copy_to_clipboard: bool = False,
    preset: str = "",
    replace_original: bool = False,
) -> Dict[str, Any]:
    # Tool function matched directly by function.name in extension.json
    try:
        payload: Dict[str, Any] = {
            "action": action,
            "input_path": input_path,
            "text": text,
            "ecc": ecc,
            "copy_to_clipboard": copy_to_clipboard,
            "preset": preset,
            "replace_original": replace_original,
        }
        return _handle_media_action(payload)
    except Exception as exc:
        logger.error(f"{EXT_NAME} media action error: {exc}")
        notification_manager.notify(EXT_NAME, f"Error: {exc}", level="error", duration_ms=5000)
        return {
            "status": "error",
            "message": f"{EXT_NAME} media action failed: {exc}",
        }


def on_active() -> None:
    # Lifecycle hook called when the extension is enabled or on Ethorax startup
    try:
        _ensure_ext_on_sys_path()
        _get_storage_dir()
        from internal.settings import cleanup_uploads_dir

        cleanup_uploads_dir()
        _hook_qt_about_to_quit()
        logger.info(f"{EXT_NAME} extension activated.")
    except Exception as exc:
        logger.error(f"Failed activating {EXT_NAME}: {exc}")


def on_deactive() -> None:
    # Lifecycle hook called when the extension is disabled or on Ethorax exit
    try:
        _unhook_theme_changes()
        _terminate_studio_process()
        _ensure_ext_on_sys_path()
        from internal.settings import cleanup_uploads_dir

        cleanup_uploads_dir()
        logger.info(f"{EXT_NAME} extension deactivated.")
    except Exception as exc:
        logger.error(f"Failed deactivating {EXT_NAME}: {exc}")


def execute(**kwargs: Any) -> Dict[str, Any]:
    # Primary fallback entrypoint invoked by Ethorax ToolExtractor
    try:
        if "action" in kwargs and kwargs.get("action"):
            return _handle_media_action(kwargs)
        return _launch_studio_app(
            tab=kwargs.get("tab"),
            launch_mode=str(kwargs.get("launch_mode") or "desktop"),
            port=int(kwargs.get("port") or 3000),
        )
    except Exception as exc:
        logger.error(f"{EXT_NAME} execution error: {exc}")
        notification_manager.notify(EXT_NAME, f"Error: {exc}", level="error", duration_ms=5000)
        return {
            "status": "error",
            "message": f"{EXT_NAME} execution failed: {exc}",
        }


def run(**kwargs: Any) -> Dict[str, Any]:
    # Secondary fallback alias expected by Ethorax ToolExtractor
    return execute(**kwargs)
