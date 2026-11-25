from __future__ import annotations

import argparse
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import queue
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser

EXT_ROOT: Path = Path(__file__).resolve().parent.parent
ETHORAX_ROOT: Path = EXT_ROOT.parent.parent
if str(EXT_ROOT) not in sys.path:
    sys.path.insert(0, str(EXT_ROOT))
if (ETHORAX_ROOT / "core").is_dir() and str(ETHORAX_ROOT) not in sys.path:
    sys.path.insert(0, str(ETHORAX_ROOT))

from internal.hasher import decode_image_rgb, encode_png_rgb
from internal.manager import PipelineManager
from internal.settings import get_extension_userdata_dir
from internal.utils import open_file_externally, reveal_file_in_explorer

BROWSER_SAFE_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".jpe", ".jfif", ".webp", ".gif", ".bmp", ".svg", ".avif"}
_STDOUT_NOTIFY_LOCK = threading.Lock()


def _default_ethorax_colors() -> dict:
    return {
        "bg_canvas": "#0B0F17",
        "bg_surface": "#111722",
        "bg_card": "#182132",
        "bg_elevated": "#212D42",
        "bg_hover": "#2B3A54",
        "bg_overlay": "rgba(17, 23, 34, 0.95)",
        "bg_input": "#0B0F17",
        "primary": "#2589E5",
        "primary_hover": "#1D72C2",
        "on_primary": "#FFFFFF",
        "secondary": "#18A56B",
        "accent": "#4DA3F5",
        "accent_bright": "#79BCFA",
        "accent_muted": "rgba(77, 163, 245, 0.16)",
        "border": "rgba(226, 232, 240, 0.13)",
        "border_subtle": "rgba(226, 232, 240, 0.07)",
        "border_strong": "rgba(226, 232, 240, 0.24)",
        "text_primary": "#F1F5F9",
        "text_secondary": "#CBD5E1",
        "text_muted": "#94A3B8",
        "text_disabled": "#64748B",
        "success": "#34D399",
        "success_bg": "rgba(52, 211, 153, 0.16)",
        "success_border": "rgba(52, 211, 153, 0.42)",
        "warning": "#FBBF24",
        "warning_bg": "rgba(251, 191, 36, 0.16)",
        "warning_border": "rgba(251, 191, 36, 0.42)",
        "error": "#F87171",
        "error_fill": "#DC2626",
        "error_hover": "#B91C1C",
        "error_bg": "rgba(248, 113, 113, 0.16)",
        "error_border": "rgba(248, 113, 113, 0.42)",
        "on_error": "#FFFFFF",
    }


def build_ethorax_theme_css(colors: dict, mode: str = "dark") -> str:
    # Maps Ethorax OKLCH semantic tokens onto every MediaForge Studio CSS custom property
    defaults = _default_ethorax_colors()
    c = {**defaults, **(colors or {})}
    clean_mode = "light" if str(mode or "dark").strip().lower() == "light" else "dark"

    bg_canvas = c["bg_canvas"]
    bg_surface = c["bg_surface"]
    bg_card = c["bg_card"]
    bg_elevated = c["bg_elevated"]
    bg_hover = c["bg_hover"]
    bg_input = c["bg_input"]
    bg_overlay = c["bg_overlay"]
    border_hairline = c["border"]
    border_control = c["border_strong"]
    border_subtle = c["border_subtle"]
    text_primary = c["text_primary"]
    text_secondary = c["text_secondary"]
    text_muted = c["text_muted"]
    text_dim = c["text_disabled"]
    primary = c["primary"]
    primary_hover = c["primary_hover"]
    on_primary = c["on_primary"]
    accent = c["accent"]
    accent_bright = c["accent_bright"]
    accent_muted = c["accent_muted"]
    success = c["success"]
    success_bg = c["success_bg"]
    success_border = c["success_border"]
    warning = c["warning"]
    warning_bg = c["warning_bg"]
    warning_border = c["warning_border"]
    error_fg = c["error"]
    error_fill = c["error_fill"]
    error_hover = c["error_hover"]
    error_bg = c["error_bg"]
    error_border = c["error_border"]
    on_error = c["on_error"]

    return (
        ":root {"
        f"color-scheme: {clean_mode};"
        f"--ethorax-bg-canvas: {bg_canvas};"
        f"--ethorax-bg-surface: {bg_surface};"
        f"--ethorax-bg-card: {bg_card};"
        f"--ethorax-bg-elevated: {bg_elevated};"
        f"--ethorax-bg-hover: {bg_hover};"
        f"--ethorax-accent: {accent};"
        f"--ethorax-primary: {primary};"
        f"--ethorax-primary-hover: {primary_hover};"
        f"--ethorax-on-primary: {on_primary};"
        f"--ethorax-text: {text_primary};"
        f"--ethorax-text-muted: {text_muted};"
        f"--ethorax-border: {border_hairline};"
        f"--bg-canvas: {bg_canvas};"
        f"--bg-sidebar: {bg_surface};"
        f"--bg-surface: {bg_surface};"
        f"--bg-card: {bg_card};"
        f"--bg-elevated: {bg_elevated};"
        f"--bg-hover: {bg_hover};"
        f"--bg-input: {bg_input};"
        f"--bg-well: {bg_canvas};"
        f"--bg-overlay: {bg_overlay};"
        f"--border-hairline: {border_hairline};"
        f"--border-control: {border_control};"
        f"--border-subtle: {border_subtle};"
        f"--text-primary: {text_primary};"
        f"--text-secondary: {text_secondary};"
        f"--text-muted: {text_muted};"
        f"--text-dim: {text_dim};"
        f"--accent-cobalt: {primary};"
        f"--accent-cobalt-hover: {primary_hover};"
        f"--accent-bright: {accent_bright};"
        f"--accent-muted: {accent_muted};"
        f"--on-primary: {on_primary};"
        f"--accent-emerald: {success};"
        f"--accent-emerald-bg: {success_bg};"
        f"--accent-emerald-border: {success_border};"
        f"--accent-crimson: {error_fill};"
        f"--accent-crimson-hover: {error_hover};"
        f"--accent-crimson-fg: {error_fg};"
        f"--accent-crimson-bg: {error_bg};"
        f"--accent-crimson-border: {error_border};"
        f"--on-danger: {on_error};"
        f"--accent-amber: {warning};"
        f"--accent-amber-bg: {warning_bg};"
        f"--accent-amber-border: {warning_border};"
        f"--accent-sky: {accent};"
        f"--bg: {bg_canvas};"
        f"--bg-primary: {bg_canvas};"
        f"--bg-secondary: {bg_surface};"
        f"--surface: {bg_surface};"
        f"--card: {bg_card};"
        f"--card-bg: {bg_card};"
        f"--panel-bg: {bg_surface};"
        f"--sidebar-bg: {bg_surface};"
        f"--primary: {primary};"
        f"--primary-hover: {primary_hover};"
        f"--accent: {accent};"
        f"--accent-hover: {primary_hover};"
        f"--border: {border_hairline};"
        f"--border-color: {border_hairline};"
        f"--text: {text_primary};"
        f"--success: {success};"
        f"--warning: {warning};"
        f"--danger: {error_fg};"
        f"--error: {error_fg};"
        "}"
        f"html, body {{ background-color: {bg_canvas} !important; color: {text_primary} !important; }}"
    )


def get_ethorax_theme_payload(override: dict | None = None) -> dict:
    # Reads the active Ethorax OKLCH theme palette dynamically for web/pywebview styling
    if isinstance(override, dict) and isinstance(override.get("colors"), dict):
        colors = dict(override.get("colors", {}))
        mode = str(override.get("mode", "dark"))
        return {
            "status": "success",
            "id": str(override.get("id", "ethorax")),
            "name": str(override.get("name", "Ethorax")),
            "mode": mode,
            "colors": colors,
            "css": build_ethorax_theme_css(colors, mode=mode),
        }
    try:
        from core.theme import theme_manager

        theme_manager.scan_themes()
        theme = theme_manager.get_active_theme()
        colors = dict(theme.get("colors", {}))
        mode = str(theme.get("mode", "dark"))
        return {
            "status": "success",
            "id": str(theme.get("id", "ethorax")),
            "name": str(theme.get("name", "Ethorax")),
            "mode": mode,
            "colors": colors,
            "css": build_ethorax_theme_css(colors, mode=mode),
        }
    except Exception:
        colors = _default_ethorax_colors()
        return {
            "status": "fallback",
            "id": "ethorax",
            "name": "Ethorax",
            "mode": "dark",
            "colors": colors,
            "css": build_ethorax_theme_css(colors, mode="dark"),
        }


def apply_ethorax_theme_to_webview(win, theme_payload: dict | None = None) -> None:
    if win is None:
        return
    try:
        payload = get_ethorax_theme_payload(override=theme_payload)
        css_text = str(payload.get("css") or build_ethorax_theme_css(payload.get("colors", {}), mode=str(payload.get("mode", "dark"))))
        mode_str = str(payload.get("mode", "dark"))
        theme_id = str(payload.get("id", "ethorax"))
        js_code = (
            "(function(){"
            f"var css={json.dumps(css_text)};"
            f"var mode={json.dumps(mode_str)};"
            f"var tid={json.dumps(theme_id)};"
            "var root=document.documentElement;"
            "if(root){root.dataset.themeMode=mode;root.dataset.themeId=tid;}"
            "var target=document.head||root;"
            "if(!target){return;}"
            "var el=document.getElementById('ethorax-theme-override');"
            "if(!el){el=document.createElement('style');el.id='ethorax-theme-override';target.appendChild(el);}"
            "el.textContent=css;"
            "})();"
        )
        win.evaluate_js(js_code)
    except Exception:
        return


def emit_ethorax_notification(
    title: str,
    message: str,
    level: str = "notify",
    duration_ms: int = 5000,
    undo_token: str = "",
) -> dict:
    clean_title = str(title or "MediaForge Studio").strip()
    clean_msg = str(message or "").strip()
    if not clean_msg:
        return {"status": "error", "message": "Empty notification message."}
    clean_level = str(level or "notify").strip().lower()
    if clean_level not in ("notify", "warning", "error"):
        clean_level = "notify"
    safe_duration = max(5000, int(duration_ms or 5000))
    payload = {
        "title": clean_title,
        "message": clean_msg,
        "level": clean_level,
        "duration_ms": safe_duration,
        "undo_token": str(undo_token or "").strip(),
    }
    encoded_line = f"ETHORAX_NOTIFY:{json.dumps(payload, separators=(',', ':'))}\n"
    out_stream = sys.__stdout__ or sys.stdout
    if out_stream is not None:
        try:
            with _STDOUT_NOTIFY_LOCK:
                out_stream.write(encoded_line)
                out_stream.flush()
            return {"status": "success"}
        except Exception as exc:
            _ = exc
    try:
        from core.notification import notification_manager

        notification_manager.notify(
            title=clean_title,
            message=clean_msg,
            level=clean_level,
            duration_ms=safe_duration,
        )
        return {"status": "success"}
    except Exception as exc:
        return {"status": "error", "message": str(exc)}


def _install_process_exception_logging(manager) -> None:
    # Captures all uncaught main-thread and worker-thread exceptions into the MediaForge session log
    def _handle_sys_exc(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        formatted = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        manager.log.error("Unhandled exception in MediaForge Studio:\n%s", formatted)

    def _handle_thread_exc(args) -> None:
        formatted = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        thread_name = getattr(args.thread, "name", "unknown")
        manager.log.error("Unhandled thread exception (%s):\n%s", thread_name, formatted)

    sys.excepthook = _handle_sys_exc
    if hasattr(threading, "excepthook"):
        threading.excepthook = _handle_thread_exc


class PyWebViewApi:
    """
    Desktop pywebview JS-Python bridge.
    Keep internal state underscore-prefixed (`_manager`) so pywebview's
    recursive attribute introspection never traverses Path.parent cycles.
    """

    def __init__(self, manager, window_holder=None):
        self._manager = manager
        self._window_holder = window_holder or {"win": None}

    def _run_api(self, op_name, fn, *args, **kwargs):
        try:
            res = fn(*args, **kwargs)
            if isinstance(res, dict) and res.get("status") in ("error", "failed"):
                self._manager.log.warning(
                    "[PyWebViewApi.%s] returned %s: %s",
                    op_name,
                    res.get("status"),
                    res.get("message", ""),
                )
            return res
        except Exception as exc:
            self._manager.log.exception("[PyWebViewApi.%s] unhandled exception: %s", op_name, exc)
            return {"status": "error", "message": f"{op_name} failed: {exc}"}

    def pick_files(self, allow_multiple=True, kind="image"):
        win = self._window_holder.get("win")
        if win is None:
            return []
        try:
            import webview
            if kind == "video":
                ftypes = ("Video Files (*.mp4;*.mov;*.mkv;*.avi;*.webm;*.m4v;*.ts;*.mts;*.m2ts;*.flv)", "All Files (*.*)")
            elif kind == "pdf":
                ftypes = ("PDF Documents (*.pdf)", "All Files (*.*)")
            else:
                ftypes = ("Image Files (*.png;*.jpg;*.jpeg;*.webp;*.avif;*.heic;*.tif;*.tiff;*.bmp;*.tga;*.dng;*.cr2;*.nef;*.arw)", "All Files (*.*)")
            result = win.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=bool(allow_multiple),
                file_types=ftypes,
            )
            if not result:
                return []
            valid_paths = [p for p in result if os.path.exists(p)]
            self._manager.register_dropped_paths(valid_paths)
            return [{"path": p, "name": os.path.basename(p)} for p in valid_paths]
        except Exception as exc:
            self._manager.log.warning("Native file dialog error: %s", exc)
            return []

    def pick_folder(self):
        win = self._window_holder.get("win")
        if win is None:
            return {"status": "error", "path": ""}
        try:
            import webview
            result = win.create_file_dialog(webview.FOLDER_DIALOG)
            if not result or not len(result):
                return {"status": "cancelled", "path": ""}
            folder = str(result[0])
            if os.path.isdir(folder):
                self._manager.remember_directory(folder)
                return {"status": "success", "path": folder}
            return {"status": "error", "path": ""}
        except Exception as exc:
            self._manager.log.warning("Native folder dialog error: %s", exc)
            return {"status": "error", "path": ""}

    def resolve_dropped_file(self, payload):
        if not isinstance(payload, dict):
            return {"status": "not_found", "path": "", "name": ""}
        return self._manager.resolve_dropped_file(
            name=payload.get("name", ""),
            size=payload.get("size"),
            last_modified=payload.get("last_modified"),
            path=payload.get("path", ""),
            head_b64=payload.get("head_b64", ""),
        )

    def get_active_tasks(self):
        return self._manager.get_active_tasks()

    def check_folder(self, path):
        return self._run_api("check_folder", self._manager.check_directory, path)

    def start_indexing(self):
        return self._run_api("start_indexing", self._manager.start_indexing)

    def stop_indexing(self):
        self._manager.stop_indexing()

    def trigger_comparison(self):
        return self._run_api("trigger_comparison", self._manager.run_comparison)

    def fetch_page(self, page, rows_per_page=None):
        return self._run_api(
            "fetch_page",
            self._manager.get_page_data,
            int(page),
            int(rows_per_page) if rows_per_page else None,
        )

    def action_view_image(self, path):
        open_file_externally(path)

    def get_image_data_url(self, path):
        if not path or not os.path.exists(path):
            return {"status": "error", "data_url": ""}
        ext = os.path.splitext(path)[1].lower()
        try:
            if ext in BROWSER_SAFE_IMAGE_EXTS:
                mime, _ = mimetypes.guess_type(path)
                with open(path, "rb") as f:
                    raw = f.read()
                b64 = base64.b64encode(raw).decode("ascii")
                return {"status": "success", "data_url": f"data:{mime or 'image/png'};base64,{b64}"}
            decoded = decode_image_rgb(path)
            if decoded is None:
                return {"status": "error", "data_url": ""}
            png_bytes = encode_png_rgb(decoded[0], decoded[1], decoded[2], compress_level=6)
            b64 = base64.b64encode(png_bytes).decode("ascii")
            return {"status": "success", "data_url": f"data:image/png;base64,{b64}"}
        except Exception as exc:
            return {"status": "error", "message": str(exc), "data_url": ""}

    def action_open_folder(self, path):
        reveal_file_in_explorer(path)

    def action_delete_image(self, path):
        return self._manager.execute_delete(path)

    def action_undo_delete(self, undo_token=None, target_path=None):
        return self._manager.undo_delete(undo_token=undo_token, target_path=target_path)

    def get_trash(self):
        return self._manager.get_trash()

    def restore_all_trash(self):
        return self._manager.restore_all_trash()

    def delete_permanent(self, path):
        return self._manager.delete_permanent(path)

    def delete_all_permanent(self):
        return self._manager.delete_all_permanent()

    def get_ethorax_theme(self):
        return get_ethorax_theme_payload()

    def get_settings(self):
        return self._manager.get_settings()

    def update_settings(self, new_settings):
        return self._manager.update_settings(new_settings)

    def reset_settings(self):
        return self._manager.reset_settings()

    def get_log_info(self, tail_lines=80):
        return self._manager.get_log_info(tail_lines=int(tail_lines))

    def process_merge(self, items):
        return self._run_api("process_merge", self._manager.process_merge, items)

    def export_merge(self, merge_id):
        return self._run_api("export_merge", self._manager.export_and_cleanup_merge, merge_id)

    def process_bulk_merge(self, items):
        return self._run_api("process_bulk_merge", self._manager.process_bulk_merge, items)

    def export_bulk_merge(self, bulk_id, group_id=None):
        return self._run_api("export_bulk_merge", self._manager.export_bulk_merge, bulk_id, group_id=group_id)

    def discard_bulk_merge(self, bulk_id):
        return self._run_api("discard_bulk_merge", self._manager.discard_bulk_merge, bulk_id)

    def process_trim(self, items):
        return self._run_api("process_trim", self._manager.process_trim, items)

    def keep_trim(self, trim_id):
        return self._run_api("keep_trim", self._manager.keep_trim, trim_id)

    def discard_trim(self, trim_id):
        return self._run_api("discard_trim", self._manager.discard_trim, trim_id)

    def convert_images_to_jpg(self, items):
        return self._run_api("convert_images_to_jpg", self._manager.convert_images_to_jpg, items)

    def save_temp_upload(self, filename, folder, data_url):
        try:
            fname = os.path.basename(filename or "upload.bin") or "upload.bin"
            payload = data_url.split(",", 1)[1] if "," in (data_url or "") else (data_url or "")
            raw_bytes = base64.b64decode(payload) if payload else b""
            head_b64 = base64.b64encode(raw_bytes[:8192]).decode("utf-8") if raw_bytes else ""

            resolved = self._manager.resolve_dropped_file(
                name=fname,
                size=len(raw_bytes) if raw_bytes else None,
                head_b64=head_b64,
            )
            if resolved.get("path") and os.path.exists(resolved["path"]):
                self._manager.log.debug("save_temp_upload resolved '%s' -> %s", fname, resolved["path"])
                return {"status": "success", "path": resolved["path"], "name": resolved["name"]}

            if not raw_bytes:
                self._manager.log.error("save_temp_upload received empty payload for '%s' (folder=%s)", fname, folder)
                return {"status": "error", "message": f"Empty upload payload for '{fname}'."}

            base_dir = (
                Path(self._manager.active_root_path)
                if (self._manager.active_root_path and os.path.isdir(self._manager.active_root_path))
                else (get_extension_userdata_dir() / "uploads")
            )
            base_dir.mkdir(parents=True, exist_ok=True)
            dest = base_dir / fname
            dest.write_bytes(raw_bytes)
            abs_dest = str(dest.resolve())
            self._manager.register_dropped_paths([abs_dest])
            self._manager.log.info("save_temp_upload wrote %d bytes to %s", len(raw_bytes), abs_dest)
            return {"status": "success", "path": abs_dest, "name": fname}
        except Exception as exc:
            self._manager.log.exception("save_temp_upload failed for '%s': %s", filename, exc)
            return {"status": "error", "message": f"Upload failed: {exc}"}

    def load_video_for_rotate(self, path):
        return self._run_api("load_video_for_rotate", self._manager.load_video_for_rotate, path)

    def step_video_rotate(self, video_id, direction="cw"):
        return self._run_api("step_video_rotate", self._manager.step_video_rotate, video_id, direction)

    def save_video_rotate(self, video_id):
        return self._run_api("save_video_rotate", self._manager.save_video_rotate, video_id)

    def discard_video_rotate(self, video_id):
        return self._run_api("discard_video_rotate", self._manager.discard_video_rotate, video_id)

    def convert_videos_to_mp4(self, paths):
        return self._run_api("convert_videos_to_mp4", self._manager.convert_videos_to_mp4, paths)

    def convert_pdfs_to_png(self, items):
        return self._run_api("convert_pdfs_to_png", self._manager.convert_pdfs_to_png, items)

    def probe_video_compress(self, path_or_item):
        return self._run_api("probe_video_compress", self._manager.probe_video_for_compress, path_or_item)

    def start_video_compress(self, session_id, preset_id):
        return self._run_api("start_video_compress", self._manager.start_video_compress, session_id, preset_id)

    def get_video_compress_status(self, job_id):
        return self._run_api("get_video_compress_status", self._manager.get_video_compress_status, job_id)

    def cancel_video_compress(self, job_id):
        return self._run_api("cancel_video_compress", self._manager.cancel_video_compress, job_id)

    def finalize_video_compress(self, job_id, action):
        return self._run_api("finalize_video_compress", self._manager.finalize_video_compress, job_id, action)

    def generate_qr(self, text, ecc="M"):
        return self._run_api("generate_qr", self._manager.generate_qr_image, text, ecc=ecc)

    def copy_qr_image(self, data_url):
        return self._run_api("copy_qr_image", self._manager.copy_qr_image_clipboard, data_url)

    def decode_qr_image(self, item):
        return self._run_api("decode_qr_image", self._manager.decode_qr_image_input, item)

    def run_benchmark(self):
        return self._manager.run_benchmark()

    def get_cache_stats(self):
        return self._manager.redis.get_telemetry()

    def flush_cache(self):
        self._manager.redis.flush_all()
        return self._manager.redis.get_telemetry()

    def notify(self, title="MediaForge Studio", message="", level="notify", duration_ms=5000, undo_token=""):
        return emit_ethorax_notification(
            title=title,
            message=message,
            level=level,
            duration_ms=duration_ms,
            undo_token=undo_token,
        )


def create_http_handler(manager):
    web_root = EXT_ROOT.joinpath("web").resolve()
    sse_clients = set()
    sse_lock = threading.Lock()

    def broadcast_sse(payload):
        msg = f"data: {json.dumps(payload)}\n\n".encode("utf-8")
        with sse_lock:
            dead = []
            for q in sse_clients:
                try:
                    q.put_nowait(msg)
                except Exception:
                    dead.append(q)
            for q in dead:
                sse_clients.discard(q)

    manager.ui_update_callback = broadcast_sse

    class AppRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            _ = (format, args)
            return

        def _send_json(self, data, status=200):
            body = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self):
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            try:
                return json.loads(raw.decode("utf-8"))
            except Exception:
                return {}

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            route = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if route == "/api/tasks":
                self._send_json({"tasks": manager.get_active_tasks()})
                return

            if route == "/api/theme":
                self._send_json(get_ethorax_theme_payload())
                return

            if route == "/api/settings":
                self._send_json(manager.get_settings())
                return

            if route == "/api/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()

                client_q = queue.Queue(maxsize=200)
                with sse_lock:
                    sse_clients.add(client_q)
                try:
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    while True:
                        try:
                            chunk = client_q.get(timeout=15.0)
                            self.wfile.write(chunk)
                            self.wfile.flush()
                        except queue.Empty:
                            self.wfile.write(b": heartbeat\n\n")
                            self.wfile.flush()
                except Exception as exc:
                    _ = exc
                finally:
                    with sse_lock:
                        sse_clients.discard(client_q)
                return

            if route == "/api/page":
                page = int(qs.get("page", ["1"])[0])
                limit = qs.get("limit", [None])[0]
                self._send_json(manager.get_page_data(page, int(limit) if limit else None))
                return

            if route == "/api/image":
                target = qs.get("path", [""])[0]
                if not target or not os.path.exists(target):
                    self._send_json({"error": "Image not found"}, status=404)
                    return
                ext = os.path.splitext(target)[1].lower()
                if ext in BROWSER_SAFE_IMAGE_EXTS:
                    mime, _ = mimetypes.guess_type(target)
                    with open(target, "rb") as f:
                        data = f.read()
                else:
                    decoded = decode_image_rgb(target)
                    if decoded is None:
                        self._send_json({"error": "Unsupported preview format"}, status=415)
                        return
                    data = encode_png_rgb(decoded[0], decoded[1], decoded[2], compress_level=6)
                    mime = "image/png"
                self.send_response(200)
                self.send_header("Content-Type", mime or "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return

            if route == "/api/media":
                target = qs.get("path", [""])[0]
                download = qs.get("download", ["0"])[0] == "1"
                if not target or not os.path.exists(target):
                    self._send_json({"error": "Media file not found"}, status=404)
                    return
                mime, _ = mimetypes.guess_type(target)
                file_size = os.path.getsize(target)
                range_hdr = self.headers.get("Range")
                if range_hdr and range_hdr.startswith("bytes="):
                    byte_range = range_hdr.replace("bytes=", "").split("-")
                    start = int(byte_range[0]) if byte_range[0] else 0
                    end = int(byte_range[1]) if len(byte_range) > 1 and byte_range[1] else file_size - 1
                    end = min(end, file_size - 1)
                    length = max(0, end - start + 1)
                    with open(target, "rb") as f:
                        f.seek(start)
                        chunk = f.read(length)
                    self.send_response(206)
                    self.send_header("Content-Type", mime or "application/octet-stream")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                else:
                    with open(target, "rb") as f:
                        data = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", mime or "application/octet-stream")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(len(data)))
                    if download:
                        fname = os.path.basename(target)
                        self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(data)
                return

            if route == "/api/trash":
                self._send_json({"items": manager.get_trash()})
                return

            if route == "/api/logs":
                tail = int(qs.get("tail", ["80"])[0])
                self._send_json(manager.get_log_info(tail_lines=tail))
                return

            if route == "/api/video/compress/status":
                job_id = qs.get("job_id", [""])[0]
                self._send_json(manager.get_video_compress_status(job_id))
                return

            if route == "/api/cache/stats":
                self._send_json(manager.redis.get_telemetry())
                return

            rel = "index.html" if route == "/" else route.lstrip("/")
            candidate = (web_root / rel).resolve()
            if not str(candidate).startswith(str(web_root)) or not candidate.is_file():
                candidate = web_root / "index.html"

            mime, _ = mimetypes.guess_type(str(candidate))
            content = candidate.read_bytes()
            if candidate.name == "index.html":
                try:
                    html_str = content.decode("utf-8")
                    theme_payload = get_ethorax_theme_payload()
                    theme_css = str(
                        theme_payload.get("css")
                        or build_ethorax_theme_css(
                            theme_payload.get("colors", {}),
                            mode=str(theme_payload.get("mode", "dark")),
                        )
                    )
                    style_tag = f'<style id="ethorax-theme-override">{theme_css}</style></head>'
                    if "</head>" in html_str:
                        html_str = html_str.replace("</head>", style_tag, 1)
                        content = html_str.encode("utf-8")
                except Exception:
                    pass
            self.send_response(200)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            route = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if route == "/api/upload-temp":
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length <= 0:
                    self._send_json({"status": "error", "message": "Empty upload body."}, status=400)
                    return
                fname = os.path.basename(qs.get("name", ["upload.bin"])[0]) or "upload.bin"
                raw_data = self.rfile.read(length)
                head_b64 = base64.b64encode(raw_data[:8192]).decode("utf-8")

                resolved = manager.resolve_dropped_file(
                    name=fname,
                    size=len(raw_data),
                    head_b64=head_b64,
                )
                if resolved.get("path") and os.path.exists(resolved["path"]):
                    self._send_json({"status": "success", "path": resolved["path"], "name": resolved["name"]})
                    return

                base_dir = (
                    Path(manager.active_root_path)
                    if (manager.active_root_path and os.path.isdir(manager.active_root_path))
                    else (get_extension_userdata_dir() / "uploads")
                )
                base_dir.mkdir(parents=True, exist_ok=True)
                dest = base_dir / fname
                dest.write_bytes(raw_data)
                abs_dest = str(dest.resolve())
                manager.register_dropped_paths([abs_dest])
                self._send_json({"status": "success", "path": abs_dest, "name": fname})
                return

            body = self._read_json_body()
            items_payload = body if isinstance(body, list) else body.get("items", [])

            try:
                if route == "/api/resolve-file":
                    self._send_json(
                        manager.resolve_dropped_file(
                            name=body.get("name", ""),
                            size=body.get("size"),
                            last_modified=body.get("last_modified"),
                            path=body.get("path", ""),
                            head_b64=body.get("head_b64", ""),
                        )
                    )
                    return

                if route == "/api/check-folder":
                    self._send_json(manager.check_directory(body.get("path", "")))
                    return

                if route == "/api/start-indexing":
                    self._send_json(manager.start_indexing())
                    return

                if route == "/api/stop-indexing":
                    manager.stop_indexing()
                    self._send_json({"ok": True})
                    return

                if route == "/api/compare":
                    self._send_json(manager.run_comparison())
                    return

                if route == "/api/delete":
                    self._send_json(manager.execute_delete(body.get("path", "")))
                    return

                if route == "/api/undo":
                    self._send_json(
                        manager.undo_delete(
                            undo_token=body.get("undo_token"),
                            target_path=body.get("path"),
                        )
                    )
                    return

                if route == "/api/trash/restore-all":
                    self._send_json(manager.restore_all_trash())
                    return

                if route == "/api/trash/delete-permanent":
                    self._send_json(manager.delete_permanent(body.get("path", "")))
                    return

                if route == "/api/trash/delete-all-permanent":
                    self._send_json(manager.delete_all_permanent())
                    return

                if route == "/api/settings":
                    self._send_json(manager.update_settings(body))
                    return

                if route == "/api/settings/reset":
                    self._send_json(manager.reset_settings())
                    return

                if route == "/api/merge/process":
                    self._send_json(manager.process_merge(items_payload))
                    return

                if route == "/api/merge/export":
                    self._send_json(manager.export_and_cleanup_merge(body.get("merge_id", "")))
                    return

                if route == "/api/bulk-merge/process":
                    self._send_json(manager.process_bulk_merge(items_payload))
                    return

                if route == "/api/bulk-merge/export":
                    self._send_json(manager.export_bulk_merge(body.get("bulk_id", ""), body.get("group_id")))
                    return

                if route == "/api/bulk-merge/discard":
                    self._send_json(manager.discard_bulk_merge(body.get("bulk_id", "")))
                    return

                if route == "/api/trim/process":
                    self._send_json(manager.process_trim(items_payload))
                    return

                if route == "/api/trim/keep":
                    self._send_json(manager.keep_trim(body.get("trim_id", "")))
                    return

                if route == "/api/trim/discard":
                    self._send_json(manager.discard_trim(body.get("trim_id", "")))
                    return

                if route == "/api/jpg/convert":
                    jpg_items = body if isinstance(body, list) else body.get("items", body.get("paths", []))
                    self._send_json(manager.convert_images_to_jpg(jpg_items))
                    return

                if route == "/api/video/rotate/load":
                    self._send_json(manager.load_video_for_rotate(body.get("path", "")))
                    return

                if route == "/api/video/rotate/step":
                    self._send_json(
                        manager.step_video_rotate(body.get("video_id", ""), body.get("direction", "cw"))
                    )
                    return

                if route == "/api/video/rotate/save":
                    self._send_json(manager.save_video_rotate(body.get("video_id", "")))
                    return

                if route == "/api/video/rotate/discard":
                    self._send_json(manager.discard_video_rotate(body.get("video_id", "")))
                    return

                if route == "/api/video/to-mp4":
                    mp4_items = body if isinstance(body, list) else body.get("paths", body.get("items", []))
                    self._send_json(manager.convert_videos_to_mp4(mp4_items))
                    return

                if route == "/api/pdf/to-png":
                    pdf_items = body if isinstance(body, list) else body.get("items", body.get("paths", []))
                    self._send_json(manager.convert_pdfs_to_png(pdf_items))
                    return

                if route == "/api/video/compress/probe":
                    target = body.get("item") if isinstance(body, dict) and "item" in body else body.get("path", body)
                    self._send_json(manager.probe_video_for_compress(target))
                    return

                if route == "/api/video/compress/start":
                    self._send_json(
                        manager.start_video_compress(body.get("session_id", ""), body.get("preset_id", ""))
                    )
                    return

                if route == "/api/video/compress/cancel":
                    self._send_json(manager.cancel_video_compress(body.get("job_id", "")))
                    return

                if route == "/api/video/compress/action":
                    self._send_json(
                        manager.finalize_video_compress(body.get("job_id", ""), body.get("action", ""))
                    )
                    return

                if route == "/api/qr/generate":
                    self._send_json(manager.generate_qr_image(body.get("text", ""), ecc=body.get("ecc", "M")))
                    return

                if route == "/api/qr/copy":
                    self._send_json(manager.copy_qr_image_clipboard(body.get("data_url", "")))
                    return

                if route == "/api/qr/decode":
                    target = body.get("item") if isinstance(body, dict) and "item" in body else body
                    self._send_json(manager.decode_qr_image_input(target))
                    return

                if route == "/api/cache/flush":
                    manager.redis.flush_all()
                    self._send_json(manager.redis.get_telemetry())
                    return

                if route == "/api/benchmark":
                    self._send_json(manager.run_benchmark())
                    return

                if route == "/api/notify":
                    self._send_json(
                        emit_ethorax_notification(
                            title=body.get("title", "MediaForge Studio"),
                            message=body.get("message", ""),
                            level=body.get("level", "notify"),
                            duration_ms=body.get("duration_ms", 5000),
                            undo_token=body.get("undo_token", ""),
                        )
                    )
                    return

                self._send_json({"error": "Not found"}, status=404)
            except Exception as exc:
                manager.log.exception("HTTP POST error on %s: %s", route, exc)
                self._send_json({"status": "error", "message": str(exc)}, status=500)

    return AppRequestHandler


def _is_parent_alive(parent_pid):
    if parent_pid <= 0:
        return True
    if os.name == "nt":
        try:
            import ctypes
            SYNCHRONIZE = 0x00100000
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            WAIT_TIMEOUT = 0x00000102
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, int(parent_pid))
            if not handle:
                return False
            try:
                wait_res = kernel32.WaitForSingleObject(handle, 0)
                return wait_res == WAIT_TIMEOUT
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return True
    try:
        if os.getppid() == 1 and parent_pid != 1:
            return False
        os.kill(int(parent_pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _start_parent_watchdog(
    parent_pid,
    watch_stdin,
    shutdown_cb,
    manager=None,
    on_theme_refresh=None,
    on_focus_tab=None,
):
    triggered = threading.Event()

    def _trigger_once():
        if triggered.is_set():
            return
        triggered.set()
        try:
            shutdown_cb()
        finally:
            def _force_exit():
                time.sleep(1.5)
                os._exit(0)
            threading.Thread(target=_force_exit, daemon=True).start()

    if watch_stdin:
        def _stdin_loop():
            try:
                stream = sys.stdin.buffer if hasattr(sys.stdin, "buffer") else sys.stdin
                if stream is None:
                    return
                while not triggered.is_set():
                    raw_line = stream.readline()
                    if not raw_line:
                        break
                    line_str = (
                        raw_line.decode("utf-8", errors="replace").strip()
                        if isinstance(raw_line, (bytes, bytearray))
                        else str(raw_line).strip()
                    )
                    if not line_str:
                        continue
                    if line_str == "q":
                        break
                    if line_str == "THEME_REFRESH" or line_str.startswith("THEME_REFRESH:"):
                        if on_theme_refresh is not None:
                            payload_override = None
                            if line_str.startswith("THEME_REFRESH:"):
                                raw_payload = line_str[len("THEME_REFRESH:"):].strip()
                                if raw_payload:
                                    try:
                                        parsed_payload = json.loads(raw_payload)
                                        if isinstance(parsed_payload, dict) and isinstance(parsed_payload.get("colors"), dict):
                                            payload_override = parsed_payload
                                    except Exception:
                                        payload_override = None
                            on_theme_refresh(payload_override)
                        continue
                    if line_str.startswith("FOCUS:"):
                        if on_focus_tab is not None:
                            on_focus_tab(line_str[6:].strip())
                        continue
                    if line_str.startswith("UNDO:") and manager is not None:
                        tok = line_str[5:].strip()
                        if tok:
                            undo_res = manager.undo_delete(undo_token=tok)
                            manager._emit({"type": "undo_completed", "result": undo_res})
            except Exception as exc:
                _ = exc
            _trigger_once()

        threading.Thread(target=_stdin_loop, daemon=True).start()

    if parent_pid and int(parent_pid) > 0:
        def _pid_loop():
            while not triggered.is_set():
                if not _is_parent_alive(int(parent_pid)):
                    _trigger_once()
                    return
                time.sleep(0.4)

        threading.Thread(target=_pid_loop, daemon=True).start()


def run_web_server(port=3000, parent_pid=0, watch_stdin=False, initial_tab="", open_browser=False):
    manager = PipelineManager()
    _install_process_exception_logging(manager)
    handler_cls = create_http_handler(manager)
    server = ThreadingHTTPServer(("0.0.0.0", port), handler_cls)

    if parent_pid > 0 or watch_stdin:
        def _shutdown_web():
            try:
                manager.stop_indexing()
            except Exception as exc:
                _ = exc
            try:
                server.shutdown()
                server.server_close()
            except Exception as exc:
                _ = exc

        def _on_web_theme_refresh(theme_payload=None):
            try:
                payload = get_ethorax_theme_payload(override=theme_payload)
                manager._emit({"type": "theme_refresh", "theme": payload})
            except Exception:
                return

        _start_parent_watchdog(
            parent_pid,
            watch_stdin,
            _shutdown_web,
            manager=manager,
            on_theme_refresh=_on_web_theme_refresh,
        )

    url = f"http://127.0.0.1:{port}"
    if initial_tab:
        url = f"{url}/?tab={urllib.parse.quote(initial_tab)}"
    print(f"MediaForge Studio (Python) running on {url}")
    if open_browser:
        threading.Timer(0.35, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()


def run_desktop_webview(initial_tab="", parent_pid=0, watch_stdin=False):
    import webview

    window_holder = {"win": None}

    def push_to_ui(data):
        win = window_holder["win"]
        if win is not None:
            try:
                payload_json = json.dumps(data)
                win.evaluate_js(f"window.handleBackendUpdate && window.handleBackendUpdate({payload_json})")
            except Exception:
                return

    manager = PipelineManager(ui_update_callback=push_to_ui)
    _install_process_exception_logging(manager)
    api = PyWebViewApi(manager, window_holder=window_holder)
    index_path = EXT_ROOT.joinpath("web", "index.html")
    url_str = index_path.as_uri()
    if initial_tab:
        url_str = f"{url_str}?tab={urllib.parse.quote(initial_tab)}"

    bg_canvas = str(get_ethorax_theme_payload().get("colors", {}).get("bg_canvas", "#0B0F17"))
    window = webview.create_window(
        "MediaForge Studio",
        url=url_str,
        js_api=api,
        width=1280,
        height=820,
        background_color=bg_canvas,
    )
    window_holder["win"] = window

    def _on_theme_refresh(theme_payload=None):
        apply_ethorax_theme_to_webview(window_holder.get("win"), theme_payload=theme_payload)

    try:
        window.events.loaded += lambda: apply_ethorax_theme_to_webview(window_holder.get("win"))
    except Exception:
        pass

    def _on_focus_tab(tab_name):
        win = window_holder.get("win")
        if win is None:
            return
        try:
            if hasattr(win, "restore"):
                win.restore()
            if hasattr(win, "show"):
                win.show()
            if tab_name:
                win.evaluate_js(
                    f"window.switchView && window.switchView({json.dumps(tab_name)})"
                )
        except Exception:
            return

    if parent_pid > 0 or watch_stdin:
        def _shutdown_desktop():
            try:
                manager.stop_indexing()
            except Exception as exc:
                _ = exc
            win = window_holder.get("win")
            if win is not None:
                try:
                    win.destroy()
                except Exception:
                    return

        _start_parent_watchdog(
            parent_pid,
            watch_stdin,
            _shutdown_desktop,
            manager=manager,
            on_theme_refresh=_on_theme_refresh,
            on_focus_tab=_on_focus_tab,
        )

    def bind_native_drop(win):
        apply_ethorax_theme_to_webview(win)
        try:
            from webview.dom import DOMEventHandler

            def on_dom_drop(e):
                try:
                    files = e.get("dataTransfer", {}).get("files", [])
                    full_paths = [
                        f.get("pywebviewFullPath")
                        for f in files
                        if isinstance(f, dict) and f.get("pywebviewFullPath")
                    ]
                    if full_paths:
                        manager.register_dropped_paths(full_paths)
                except Exception:
                    return

            win.dom.document.events.drop += DOMEventHandler(on_dom_drop, False, False)
        except Exception:
            return

    webview.start(bind_native_drop, window)


def main() -> None:
    parser = argparse.ArgumentParser(description="MediaForge Studio")
    parser.add_argument("--web", action="store_true", help="Run as HTTP web server instead of pywebview")
    parser.add_argument("--open-browser", action="store_true", help="Open browser automatically in web mode")
    parser.add_argument("--port", type=int, default=3000, help="HTTP server port (default: 3000)")
    parser.add_argument("--tab", type=str, default="", help="Initial workspace tab to open")
    parser.add_argument("--parent-pid", type=int, default=0, help="Auto-close when the given parent PID exits")
    parser.add_argument("--watch-stdin", action="store_true", help="Auto-close immediately when stdin closes (EOF)")
    args = parser.parse_args()

    if args.web:
        run_web_server(
            port=args.port,
            parent_pid=args.parent_pid,
            watch_stdin=args.watch_stdin,
            initial_tab=args.tab,
            open_browser=args.open_browser,
        )
    else:
        try:
            import webview
            _ = webview
            run_desktop_webview(initial_tab=args.tab, parent_pid=args.parent_pid, watch_stdin=args.watch_stdin)
        except Exception as exc:
            sys.stderr.write(f"Desktop webview failed ({exc}); falling back to local web server.\n")
            sys.stderr.flush()
            run_web_server(
                port=args.port,
                parent_pid=args.parent_pid,
                watch_stdin=args.watch_stdin,
                initial_tab=args.tab,
                open_browser=True,
            )


if __name__ == "__main__":
    main()
