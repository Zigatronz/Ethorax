from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import hashlib
import json
import logging
import os
from pathlib import Path
import queue
import shutil
import threading
import time
from typing import Any
import uuid

from internal.bktree import find_pairs_legacy, find_pairs_optimized
from internal.database import ImageDatabase
from internal.hasher import (
    calculate_checksum,
    generate_dhash,
    generate_orientation_dhashes,
    get_image_dimensions,
)
from internal.image_ops import (
    bulk_merge_images,
    convert_image_to_jpg,
    merge_two_images,
    save_rgb_to_file,
    trim_auto_border,
)
from internal.pdf_ops import convert_pdf_to_pngs
from internal.qr_ops import (
    copy_png_bytes_to_clipboard,
    decode_qr_from_image,
    generate_qr_code,
)
from internal.redis_cache import RedisCacheService
from internal.scanner import (
    VALID_VIDEO_EXTENSIONS,
    sanitize_and_validate_path,
    scan_directory_generator,
)
from internal.settings import SettingsManager, get_extension_userdata_dir
from internal.utils import (
    delete_file_safely,
    generate_base64_thumbnail,
    permanent_delete_file,
    restore_file_from_trash,
)
from internal.video_ops import (
    build_oriented_previews_from_rgb,
    build_smart_compress_presets,
    check_ffmpeg_available,
    compress_video_hevc_ssim,
    convert_video_to_mp4_strict_copy,
    extract_video_frame_previews,
    probe_video_info,
    rotate_video_lossless_overwrite,
)


def _hash_key(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _format_size(size_bytes):
    if size_bytes >= 1048576:
        return f"{size_bytes / 1048576:.2f} MB"
    return f"{size_bytes / 1024:.1f} KB"


_SKIP_SEARCH_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "env",
    "dist",
    "build",
    "AppData",
    "Application Data",
    "Library",
    "System Volume Information",
    "$RECYCLE.BIN",
    "Windows",
    "Program Files",
    "Program Files (x86)",
    "ProgramData",
    "trash",
    "workspace_inputs",
}


_VALID_LOG_LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
}


class _EthoraxLoggerBridge:
    def __init__(self, level: str = "DEBUG") -> None:
        log_dir: Path = get_extension_userdata_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        stamp: str = datetime.now().strftime("%Y%m%d_%H%M")
        self.log_file: Path = log_dir / f"{stamp}.log"
        self._level_name: str = "DEBUG"
        self._level_num: int = logging.DEBUG
        self._file_logger: logging.Logger = logging.getLogger("mediaforge_studio.session")
        self._file_logger.propagate = False
        if not self._file_logger.handlers:
            fmt: logging.Formatter = logging.Formatter(
                "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
            fh: logging.FileHandler = logging.FileHandler(self.log_file, encoding="utf-8")
            fh.setFormatter(fmt)
            self._file_logger.addHandler(fh)
        try:
            from core.logger import logger as core_logger
            self._core_logger: Any = core_logger
        except ImportError:
            self._core_logger = logging.getLogger("mediaforge_studio")
        self.set_level(level)

    def set_level(self, level_name: str) -> None:
        upper: str = str(level_name or "DEBUG").upper().strip()
        lvl: int = _VALID_LOG_LEVELS.get(upper, logging.DEBUG)
        self._level_name = upper if upper in _VALID_LOG_LEVELS else "DEBUG"
        self._level_num = lvl
        self._file_logger.setLevel(lvl)
        for handler in self._file_logger.handlers:
            handler.setLevel(lvl)

    def get_level_name(self) -> str:
        return self._level_name

    def _format_msg(self, msg: Any, args: tuple[Any, ...]) -> str:
        if args:
            try:
                return str(msg) % args
            except Exception:
                return f"{msg} {args}"
        return str(msg)

    def debug(self, msg: Any, *args: Any) -> None:
        rendered: str = self._format_msg(msg, args)
        self._file_logger.debug(rendered)
        if self._level_num <= logging.DEBUG:
            self._core_logger.debug(f"[MediaForge Studio] {rendered}")

    def info(self, msg: Any, *args: Any) -> None:
        rendered: str = self._format_msg(msg, args)
        self._file_logger.info(rendered)
        if self._level_num <= logging.INFO:
            self._core_logger.info(f"[MediaForge Studio] {rendered}")

    def warning(self, msg: Any, *args: Any) -> None:
        rendered: str = self._format_msg(msg, args)
        self._file_logger.warning(rendered)
        if self._level_num <= logging.WARNING:
            self._core_logger.warning(f"[MediaForge Studio] {rendered}")

    def error(self, msg: Any, *args: Any) -> None:
        rendered: str = self._format_msg(msg, args)
        self._file_logger.error(rendered)
        if self._level_num <= logging.ERROR:
            self._core_logger.error(f"[MediaForge Studio] {rendered}")

    def exception(self, msg: Any, *args: Any) -> None:
        rendered: str = self._format_msg(msg, args)
        self._file_logger.exception(rendered)
        self._core_logger.error(f"[MediaForge Studio] {rendered}")


_shared_ethorax_logger: Any = None


def get_logger(level: str = "DEBUG") -> _EthoraxLoggerBridge:
    global _shared_ethorax_logger
    if _shared_ethorax_logger is None:
        _shared_ethorax_logger = _EthoraxLoggerBridge(level=level)
    else:
        _shared_ethorax_logger.set_level(level)
    return _shared_ethorax_logger


class PipelineManager:
    def __init__(self, ui_update_callback=None):
        self.db = ImageDatabase()
        self.redis = RedisCacheService()
        self.settings_mgr = SettingsManager()
        self.log = get_logger(self.settings_mgr.get().get("log_level", "DEBUG"))
        self.ui_update_callback = ui_update_callback or (lambda _evt: None)

        self.active_root_path = ""
        self.scanned_files = []
        self.match_pairs = []

        self.pending_merges = {}
        self.pending_bulk_merges = {}
        self.pending_trims = {}
        self.pending_video_rotates = {}
        self.pending_compress_sessions = {}
        self.pending_compress_jobs = {}
        self.compress_lock = threading.Lock()

        # Active background tasks registry (for left sidebar Tasks panel)
        self.active_tasks = {}
        self.tasks_lock = threading.Lock()
        self._last_task_emit_ts = 0.0

        # Known directories & dropped file path cache for resolving native disk files
        self.known_directories = []
        self.dropped_paths_cache = {}
        self._seed_known_directories()

        self.is_processing = False
        self.stop_requested = False
        self.lock = threading.Lock()
        self.log.debug("PipelineManager initialized (production mode).")

    def _seed_known_directories(self):
        candidates = []
        if self.active_root_path:
            candidates.append(self.active_root_path)
        saved_recent = self.settings_mgr.get().get("recent_directories", [])
        if isinstance(saved_recent, list):
            for item in reversed(saved_recent):
                if item and os.path.isdir(str(item)):
                    candidates.append(str(item))
        home = Path.home()
        for sub in ("Desktop", "Downloads", "Pictures", "Videos", "Documents"):
            p = home / sub
            if p.exists() and p.is_dir():
                candidates.append(str(p))
        if home.exists():
            candidates.append(str(home))
        for c in candidates:
            self.remember_directory(c, persist=False)

    def remember_directory(self, dir_path, persist=True):
        if not dir_path:
            return
        try:
            resolved = str(Path(dir_path).resolve())
            if os.path.isfile(resolved):
                resolved = os.path.dirname(resolved)
            userdata_root = str(get_extension_userdata_dir().resolve())
            if resolved.startswith(userdata_root):
                return
            if os.path.isdir(resolved):
                if resolved in self.known_directories:
                    self.known_directories.remove(resolved)
                self.known_directories.insert(0, resolved)
                if len(self.known_directories) > 60:
                    self.known_directories = self.known_directories[:60]
                if persist:
                    self.settings_mgr.update({"recent_directories": self.known_directories[:25]})
        except Exception:
            return

    def register_dropped_paths(self, paths):
        """
        Called when pywebview or file dialogs provide full native disk paths.
        """
        if not paths:
            return {"registered": 0}
        count = 0
        for p in paths:
            if not p or not isinstance(p, str):
                continue
            if os.path.exists(p) and os.path.isfile(p):
                abs_p = os.path.abspath(p)
                fname = os.path.basename(abs_p)
                try:
                    st = os.stat(abs_p)
                    self.dropped_paths_cache[(fname, st.st_size)] = abs_p
                except OSError as exc:
                    _ = exc
                self.dropped_paths_cache[fname] = abs_p
                self.remember_directory(os.path.dirname(abs_p))
                count += 1
        return {"registered": count}

    def resolve_dropped_file(self, name, size=None, last_modified=None, path="", head_b64=""):
        """
        Resolves a dropped browser/pywebview File object back to its exact original
        file path on disk without copying to workspace_inputs.
        """
        clean_name = os.path.basename(name or "").strip()
        if path and isinstance(path, str) and os.path.exists(path) and os.path.isfile(path):
            abs_p = os.path.abspath(path)
            self.register_dropped_paths([abs_p])
            return {"status": "resolved", "path": abs_p, "name": os.path.basename(abs_p)}

        if not clean_name:
            return {"status": "not_found", "path": "", "name": ""}

        target_size = int(size) if (size is not None and str(size).isdigit()) else None
        head_bytes = b""
        if head_b64:
            try:
                raw_b64 = head_b64.split(",", 1)[1] if "," in head_b64 else head_b64
                head_bytes = base64.b64decode(raw_b64)
            except Exception:
                head_bytes = b""

        userdata_root_str = str(get_extension_userdata_dir().resolve())

        def _matches_file(candidate_path):
            if not candidate_path or not os.path.isfile(candidate_path):
                return False
            try:
                resolved_cand = str(Path(candidate_path).resolve())
                if (
                    resolved_cand.startswith(userdata_root_str)
                    or "workspace_inputs" in candidate_path
                    or "mediaforge_uploads" in candidate_path
                    or f"{os.sep}trash{os.sep}" in candidate_path
                ):
                    return False
                st = os.stat(candidate_path)
                if target_size is not None and st.st_size != target_size:
                    return False
                if head_bytes:
                    with open(candidate_path, "rb") as f:
                        sample = f.read(len(head_bytes))
                    if sample != head_bytes:
                        return False
                return True
            except OSError:
                return False

        # 1. Check dropped_paths_cache
        if target_size is not None and (clean_name, target_size) in self.dropped_paths_cache:
            cand = self.dropped_paths_cache[(clean_name, target_size)]
            if _matches_file(cand):
                return {"status": "resolved", "path": cand, "name": clean_name}

        if clean_name in self.dropped_paths_cache:
            cand = self.dropped_paths_cache[clean_name]
            if _matches_file(cand):
                return {"status": "resolved", "path": cand, "name": clean_name}

        # 2. Check direct children of known_directories
        for d in list(self.known_directories):
            cand = os.path.join(d, clean_name)
            if _matches_file(cand):
                abs_c = os.path.abspath(cand)
                self.register_dropped_paths([abs_c])
                return {"status": "resolved", "path": abs_c, "name": clean_name}

        # 3. Check scanned_files & SQLite database records
        for fp, _ in self.scanned_files:
            if os.path.basename(fp) == clean_name and _matches_file(fp):
                abs_c = os.path.abspath(fp)
                self.register_dropped_paths([abs_c])
                return {"status": "resolved", "path": abs_c, "name": clean_name}

        try:
            for rec in self.db.get_all_active_records():
                fp = rec.get("file_path", "")
                if os.path.basename(fp) == clean_name and _matches_file(fp):
                    abs_c = os.path.abspath(fp)
                    self.register_dropped_paths([abs_c])
                    return {"status": "resolved", "path": abs_c, "name": clean_name}
        except Exception as exc:
            _ = exc

        # 4. Fast bounded walk across known directories and user folders (max 3.0s)
        t_deadline = time.perf_counter() + 3.0
        visited_dirs = set()
        search_roots = list(self.known_directories)

        if os.name == "nt":
            for drv in "CDEFGHIJ":
                drive_root = f"{drv}:\\"
                if os.path.exists(drive_root) and drive_root not in search_roots:
                    search_roots.append(drive_root)

        for root_dir in search_roots:
            if time.perf_counter() > t_deadline:
                break
            if not os.path.isdir(root_dir):
                continue
            try:
                root_depth = root_dir.rstrip("\\/").count(os.sep)
                for cur_root, dirs, files in os.walk(root_dir):
                    if time.perf_counter() > t_deadline:
                        break
                    norm_cur = os.path.abspath(cur_root)
                    if norm_cur in visited_dirs:
                        dirs[:] = []
                        continue
                    visited_dirs.add(norm_cur)

                    # Prune hidden/system directories and limit depth to 7 levels per root
                    cur_depth = norm_cur.rstrip("\\/").count(os.sep) - root_depth
                    if cur_depth >= 7:
                        dirs[:] = []
                    else:
                        dirs[:] = [
                            d for d in dirs
                            if not d.startswith(".") and d not in _SKIP_SEARCH_DIRS
                        ]

                    if clean_name in files:
                        cand = os.path.join(cur_root, clean_name)
                        if _matches_file(cand):
                            abs_c = os.path.abspath(cand)
                            self.register_dropped_paths([abs_c])
                            self.log.debug("Resolved dropped file '%s' -> %s", clean_name, abs_c)
                            return {"status": "resolved", "path": abs_c, "name": clean_name}
            except Exception:
                continue

        return {"status": "not_found", "path": "", "name": clean_name}

    def _emit(self, payload):
        try:
            self.ui_update_callback(payload)
        except Exception:
            return

    # --- Background Task Manager (Displayed in Left Sidebar Tasks Panel) ---
    def get_active_tasks(self):
        with self.tasks_lock:
            return [dict(t) for t in self.active_tasks.values()]

    def _broadcast_tasks(self, force=False):
        now = time.perf_counter()
        if not force and (now - self._last_task_emit_ts) < 0.08:
            return
        self._last_task_emit_ts = now
        self._emit({
            "type": "tasks_snapshot",
            "tasks": self.get_active_tasks(),
        })

    def _start_task(self, title, subtitle="", total=None, indeterminate=False):
        task_id = f"tsk_{uuid.uuid4().hex[:8]}"
        task_obj = {
            "id": task_id,
            "title": title,
            "subtitle": subtitle or "Working...",
            "pct": 0 if not indeterminate else None,
            "indeterminate": bool(indeterminate),
            "started_at": time.time(),
            "total": total,
        }
        with self.tasks_lock:
            self.active_tasks[task_id] = task_obj
        self._broadcast_tasks(force=True)
        return task_id

    def _update_task(self, task_id, current=None, total=None, pct=None, subtitle=None, indeterminate=None):
        if not task_id:
            return
        with self.tasks_lock:
            t = self.active_tasks.get(task_id)
            if not t:
                return
            if subtitle is not None:
                t["subtitle"] = subtitle
            if indeterminate is not None:
                t["indeterminate"] = bool(indeterminate)
            if total is not None:
                t["total"] = total
            if pct is not None:
                t["pct"] = max(0, min(100, int(pct)))
                t["indeterminate"] = False
            elif current is not None and t.get("total"):
                t["pct"] = max(0, min(100, int((current / max(1, t["total"])) * 100)))
                t["indeterminate"] = False
        self._broadcast_tasks(force=False)

    def _finish_task(self, task_id):
        if not task_id:
            return
        with self.tasks_lock:
            self.active_tasks.pop(task_id, None)
        self._broadcast_tasks(force=True)

    def _sim_threshold(self):
        pct = self.settings_mgr.get().get("min_similarity_percent", 85)
        return max(0.5, min(1.0, float(pct) / 100.0))

    def _zset_key(self):
        scope = _hash_key(self.active_root_path or "global")
        sim_pct = self.settings_mgr.get().get("min_similarity_percent", 85)
        return f"sim:v3:pairs:{scope}:{sim_pct}"

    # --- Settings ---
    def get_settings(self):
        return self.settings_mgr.get()

    def update_settings(self, new_settings):
        prev = self.settings_mgr.get()
        updated = self.settings_mgr.update(new_settings)
        if prev.get("log_level") != updated.get("log_level"):
            self.log.info("Changing log level from %s to %s", prev.get("log_level"), updated.get("log_level"))
            self.log.set_level(updated.get("log_level", "DEBUG"))
        self.log.debug("Settings updated: %s", updated)
        if prev.get("min_similarity_percent") != updated.get("min_similarity_percent"):
            records = self.db.get_all_active_records(path_prefix=self.active_root_path or None)
            if records:
                self.run_comparison()
        return updated

    def reset_settings(self):
        updated = self.settings_mgr.reset()
        self.log.set_level(updated.get("log_level", "DEBUG"))
        self.log.info("Settings reset to defaults: %s", updated)
        return updated

    def get_log_info(self, tail_lines=80):
        log_path = self.log.log_file
        lines = []
        if log_path.exists():
            try:
                all_lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                lines = all_lines[-tail_lines:]
            except Exception:
                lines = []
        return {
            "log_file": str(log_path),
            "level": self.log.get_level_name(),
            "lines": lines,
        }

    # --- Folder Scan ---

    def check_directory(self, path_str):
        task_id = self._start_task("Scanning Directory", os.path.basename(path_str or "") or "Checking files...", indeterminate=True)
        try:
            clean_path = sanitize_and_validate_path(path_str)
            if not clean_path:
                self.log.warning("Directory check failed for invalid path: %s", path_str)
                return {"status": "error", "message": "Invalid directory path."}

            self.active_root_path = str(clean_path)
            self.remember_directory(self.active_root_path)
            self.scanned_files = []
            for full_path, file_size in scan_directory_generator(clean_path):
                self.scanned_files.append((full_path, file_size))
                self.remember_directory(os.path.dirname(full_path))

            self.log.info("Checked directory %s: %d compatible files found", self.active_root_path, len(self.scanned_files))
            return {
                "status": "success",
                "path": self.active_root_path,
                "count": len(self.scanned_files),
            }
        finally:
            self._finish_task(task_id)

    def start_indexing(self):
        if self.is_processing:
            return {"started": False, "message": "Indexing already in progress."}
        if not self.scanned_files and self.active_root_path:
            self.check_directory(self.active_root_path)

        self.is_processing = True
        self.stop_requested = False
        threading.Thread(target=self._indexing_worker, daemon=True).start()
        return {"started": True, "message": "Indexing started."}

    def stop_indexing(self):
        self.stop_requested = True

    def _indexing_worker(self):
        MAX_THREADS = 8
        total_files = len(self.scanned_files)
        task_id = self._start_task(
            "Indexing Images",
            f"0/{total_files} files",
            total=max(1, total_files),
            indeterminate=(total_files == 0),
        )
        write_queue = queue.Queue()
        db_stop_event = threading.Event()
        cache_skipped = 0

        try:
            existing_db_map = self.db.get_path_size_map()
            skip_keys = [f"img:skip:{_hash_key(fp)}" for fp, _ in self.scanned_files]
            skip_values = self.redis.mget(skip_keys)

            def sqlite_writer_loop():
                writer_db = ImageDatabase()
                BATCH_SIZE = 50
                batch_buffer = []
                last_commit_time = time.time()

                while not db_stop_event.is_set() or not write_queue.empty():
                    try:
                        payload = write_queue.get(timeout=0.15)
                        batch_buffer.append(payload)
                        write_queue.task_done()
                    except queue.Empty:
                        continue

                    if batch_buffer and (len(batch_buffer) >= BATCH_SIZE or (time.time() - last_commit_time) >= 0.8):
                        try:
                            writer_db.insert_batch(batch_buffer)
                            batch_buffer.clear()
                            last_commit_time = time.time()
                        except Exception as e:
                            print(f"[Database Batch Error] {e}")

                if batch_buffer:
                    try:
                        writer_db.insert_batch(batch_buffer)
                    except Exception as exc:
                        _ = exc
                writer_db.close()

            writer_thread = threading.Thread(target=sqlite_writer_loop, daemon=True)
            writer_thread.start()

            redis_thumb_entries = []
            redis_skip_entries = []
            redis_lock = threading.Lock()

            def process_single_file(idx, file_path, file_size):
                nonlocal cache_skipped
                if self.stop_requested:
                    return None

                skip_key = skip_keys[idx]
                cached_skip = skip_values[idx]
                db_hit = existing_db_map.get((file_path, file_size))

                if db_hit is not None and db_hit.get("dhashes"):
                    if cached_skip is not None:
                        with redis_lock:
                            cache_skipped += 1
                    else:
                        with redis_lock:
                            cache_skipped += 1
                            redis_skip_entries.append((
                                skip_key,
                                json.dumps({"checksum": db_hit["checksum"], "file_size": file_size}),
                                86400,
                            ))
                    return file_path

                checksum = calculate_checksum(file_path)
                if not checksum or self.stop_requested:
                    return None

                dhash_list = generate_orientation_dhashes(file_path)
                if not dhash_list or self.stop_requested:
                    return None
                dhash_str = dhash_list[0]
                dhashes_json = json.dumps(dhash_list)

                width, height = get_image_dimensions(file_path)
                thumb_b64 = generate_base64_thumbnail(file_path, max_width=200)

                write_queue.put((f"{checksum}_{_hash_key(file_path)}", file_path, file_size, dhash_str, dhashes_json, width, height))

                with redis_lock:
                    redis_skip_entries.append((
                        skip_key,
                        json.dumps({"checksum": checksum, "file_size": file_size}),
                        86400,
                    ))
                    redis_thumb_entries.append((
                        f"img:thumb:{_hash_key(file_path)}",
                        json.dumps({
                            "thumb": thumb_b64,
                            "width": width,
                            "height": height,
                            "file_size": file_size,
                            "dhash": dhash_str,
                        }),
                        3600,
                    ))

                return file_path

            last_update_time = time.time()
            completed_count = 0

            with ThreadPoolExecutor(max_workers=MAX_THREADS) as executor:
                futures = [
                    executor.submit(process_single_file, idx, fp, fs)
                    for idx, (fp, fs) in enumerate(self.scanned_files)
                ]

                for future in futures:
                    if self.stop_requested:
                        executor.shutdown(wait=False, cancel_futures=True)
                        break

                    result_path = future.result()
                    completed_count += 1
                    now = time.time()
                    if (now - last_update_time >= 0.12 or completed_count == total_files) and result_path:
                        last_update_time = now
                        fname = os.path.basename(result_path)
                        self._update_task(
                            task_id,
                            current=completed_count,
                            total=max(1, total_files),
                            subtitle=f"{completed_count}/{total_files} · {fname}",
                        )
                        self._emit({
                            "type": "progress",
                            "current": completed_count,
                            "total": total_files,
                            "cache_skipped": cache_skipped,
                            "msg": f"Processing: {fname}",
                        })

            db_stop_event.set()
            writer_thread.join()

            if redis_thumb_entries:
                self.redis.mset_with_ttl(redis_thumb_entries)
            if redis_skip_entries:
                self.redis.mset_with_ttl(redis_skip_entries)
        finally:
            self._finish_task(task_id)
            self.is_processing = False

        if self.stop_requested:
            self._emit({"type": "stopped", "msg": "Indexing halted safely."})
        else:
            self._emit({"type": "status", "msg": "Indexing complete. Running BK-Tree comparison..."})
            self.run_comparison()

    def run_comparison(self):
        t0 = time.perf_counter()
        threshold = self._sim_threshold()
        min_pct = self.settings_mgr.get().get("min_similarity_percent", 85)
        task_id = self._start_task("BK-Tree Similarity Match", f"Threshold >= {min_pct}%", indeterminate=True)
        try:
            self._emit({"type": "status", "msg": f"Building orientation-aware BK-Tree at >= {min_pct}% similarity..."})

            records = self.db.get_all_active_records(path_prefix=self.active_root_path or None)
            valid_records = [r for r in records if os.path.exists(r["file_path"])]

            self.match_pairs = find_pairs_optimized(valid_records, similarity_threshold=threshold)

            zset_map = {}
            for pair in self.match_pairs:
                score = pair["similarity"] * 100 - pair["hamming_distance"]
                zset_map[json.dumps(pair)] = score
            self.redis.zreplace_all(self._zset_key(), zset_map, ttl_seconds=3600)

            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            self.log.info(
                "BK-Tree comparison done: %d records -> %d pairs (>= %s%%) in %.2fms",
                len(valid_records), len(self.match_pairs), min_pct, elapsed_ms,
            )
            self._emit({
                "type": "compare_done",
                "total_pairs": len(self.match_pairs),
                "min_similarity_percent": min_pct,
                "elapsed_ms": elapsed_ms,
            })
            return {
                "total_pairs": len(self.match_pairs),
                "min_similarity_percent": min_pct,
                "elapsed_ms": elapsed_ms,
            }
        finally:
            self._finish_task(task_id)

    def get_page_data(self, page, rows_per_page=None):
        t0 = time.perf_counter()
        if not rows_per_page:
            rows_per_page = self.settings_mgr.get().get("rows_per_page", 30)
        zkey = self._zset_key()
        total_pairs = self.redis.zcard(zkey)
        cache_source = "redis-zset"

        probe = self.redis.zrevrange(zkey, 0, 0)
        if probe is None:
            cache_source = "recomputed"
            records = self.db.get_all_active_records(path_prefix=self.active_root_path or None)
            valid_records = [r for r in records if os.path.exists(r["file_path"])]
            self.match_pairs = find_pairs_optimized(valid_records, similarity_threshold=self._sim_threshold())
            zset_map = {
                json.dumps(p): (p["similarity"] * 100 - p["hamming_distance"])
                for p in self.match_pairs
            }
            self.redis.zreplace_all(zkey, zset_map, ttl_seconds=3600)
            total_pairs = len(self.match_pairs)

        total_pages = max(1, (total_pairs + rows_per_page - 1) // rows_per_page)
        safe_page = max(1, min(page, total_pages))
        start_idx = (safe_page - 1) * rows_per_page
        stop_idx = start_idx + rows_per_page - 1

        raw_members = self.redis.zrevrange(zkey, start_idx, stop_idx) if total_pairs > 0 else []
        slice_pairs = [json.loads(m) for m in (raw_members or [])]

        if not slice_pairs:
            return {
                "rows": [],
                "total_pairs": total_pairs,
                "total_pages": total_pages,
                "current_page": safe_page,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "cache_source": cache_source,
            }

        unique_paths = list({p["path_a"] for p in slice_pairs} | {p["path_b"] for p in slice_pairs})
        thumb_keys = [f"img:thumb:{_hash_key(p)}" for p in unique_paths]
        cached_values = self.redis.mget(thumb_keys)

        hydrated = {}
        missed_paths = []
        for idx, p in enumerate(unique_paths):
            if cached_values[idx] is not None:
                hydrated[p] = json.loads(cached_values[idx])
            else:
                missed_paths.append(p)

        if missed_paths:
            db_batch = self.db.get_by_paths_batch(missed_paths)
            backfill = []
            for p in missed_paths:
                db_rec = db_batch.get(p)
                meta = self._get_file_metadata_disk(p, db_rec)
                thumb = generate_base64_thumbnail(p, max_width=200)
                entry = {
                    "thumb": thumb,
                    "width": meta["width"],
                    "height": meta["height"],
                    "file_size": meta["file_size"],
                    "dhash": db_rec["dhash"] if db_rec else "0000000000000000",
                }
                hydrated[p] = entry
                backfill.append((f"img:thumb:{_hash_key(p)}", json.dumps(entry), 3600))
            if backfill:
                self.redis.mset_with_ttl(backfill)

        payload = []
        for pair in slice_pairs:
            path_a = pair["path_a"]
            path_b = pair["path_b"]
            a = hydrated[path_a]
            b = hydrated[path_b]
            size_key_a = (int(a["width"]) * int(a["height"]), int(a["file_size"]))
            size_key_b = (int(b["width"]) * int(b["height"]), int(b["file_size"]))

            if size_key_b > size_key_a:
                path_a, path_b = path_b, path_a
                a, b = b, a
                size_key_a, size_key_b = size_key_b, size_key_a

            has_size = (size_key_a[0] > 0 or size_key_a[1] > 0)
            is_identical = has_size and (size_key_a == size_key_b)
            is_a_larger = has_size and (size_key_a > size_key_b)

            payload.append({
                "pair_key": f"{path_a}||{path_b}",
                "similarity": pair["similarity"],
                "hamming_distance": pair["hamming_distance"],
                "orientation_label": pair.get("orientation_label", ""),
                "path_a": path_a,
                "path_b": path_b,
                "file_name_a": os.path.basename(path_a),
                "file_name_b": os.path.basename(path_b),
                "thumb_a": a["thumb"],
                "thumb_b": b["thumb"],
                "meta_a": f"{_format_size(a['file_size'])} | {a['width']}x{a['height']}",
                "meta_b": f"{_format_size(b['file_size'])} | {b['width']}x{b['height']}",
                "is_a_larger": is_a_larger,
                "is_b_larger": False,
                "is_identical": is_identical,
                "dhash_a": a.get("dhash", "0000000000000000"),
                "dhash_b": b.get("dhash", "0000000000000000"),
            })

        return {
            "rows": payload,
            "total_pairs": total_pairs,
            "total_pages": total_pages,
            "current_page": safe_page,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "cache_source": cache_source,
        }

    def _get_file_metadata_disk(self, file_path, db_rec=None):
        try:
            if not os.path.exists(file_path):
                return {"file_size": 0, "width": 0, "height": 0}
            size_bytes = os.path.getsize(file_path)
            if db_rec and db_rec.get("width", 0) > 0:
                w, h = db_rec["width"], db_rec["height"]
            else:
                w, h = get_image_dimensions(file_path)
            return {"file_size": size_bytes, "width": w, "height": h}
        except Exception:
            return {"file_size": 0, "width": 0, "height": 0}

    def _trash_any_file(self, target_path):
        """
        Moves any file (image or video) into configured trash folder and records
        it in SQLite `status='trashed'` so Trash Manager can preview, restore, or purge it.
        """
        trash_dir = self.settings_mgr.get().get("trash_directory", "trash")
        ext = os.path.splitext(target_path)[1].lower()
        is_video = ext in VALID_VIDEO_EXTENSIONS

        if is_video:
            size_bytes = os.path.getsize(target_path) if os.path.exists(target_path) else 0
            vprobe = probe_video_info(target_path)
            meta = {
                "file_size": size_bytes,
                "width": vprobe.get("width", 0) if vprobe.get("status") == "success" else 0,
                "height": vprobe.get("height", 0) if vprobe.get("status") == "success" else 0,
            }
            dh = "video"
        else:
            meta = self._get_file_metadata_disk(target_path)
            dh = generate_dhash(target_path) or "0000000000000000"

        cs = calculate_checksum(target_path) or _hash_key(target_path)

        success, trash_dest = delete_file_safely(target_path, trash_dir_name=trash_dir)
        if not success or not trash_dest:
            return None

        updated = self.db.soft_delete_by_path(target_path, trash_dest)
        if not updated:
            self.db.upsert_trashed_file(
                f"{cs}_{_hash_key(target_path)}",
                target_path,
                meta["file_size"],
                dh,
                meta["width"],
                meta["height"],
                trash_dest,
            )
        return trash_dest

    def execute_delete(self, target_path):
        trash_dir = self.settings_mgr.get().get("trash_directory", "trash")
        success, trash_dest = delete_file_safely(target_path, trash_dir_name=trash_dir)
        if not success or not trash_dest:
            self.log.error("Failed soft-delete for %s", target_path)
            return {"status": "error", "message": "Failed to move target file to Trash."}

        self.db.soft_delete_by_path(target_path, trash_dest)
        self.log.info("Soft-deleted %s -> %s", target_path, trash_dest)

        zkey = self._zset_key()
        all_members = self.redis.zrevrange(zkey, 0, -1) or []
        removed_entries = {}
        for m_str in all_members:
            parsed = json.loads(m_str)
            if parsed["path_a"] == target_path or parsed["path_b"] == target_path:
                removed_entries[m_str] = parsed["similarity"] * 100 - parsed["hamming_distance"]

        if removed_entries:
            self.redis.zrem(zkey, *removed_entries.keys())

        with self.lock:
            self.match_pairs = [
                p for p in self.match_pairs
                if p["path_a"] != target_path and p["path_b"] != target_path
            ]

        undo_token = str(uuid.uuid4())
        self.redis.set(
            f"undo:trash:{undo_token}",
            json.dumps({
                "target_path": target_path,
                "trash_path": trash_dest,
                "zkey": zkey,
                "removed_entries": removed_entries,
            }),
            ttl_seconds=60,
        )

        remaining_total = self.redis.zcard(zkey)
        return {
            "status": "success",
            "undo_token": undo_token,
            "file_name": os.path.basename(target_path),
            "deleted_path": target_path,
            "remaining_total": remaining_total,
        }

    def undo_delete(self, undo_token=None, target_path=None):
        if undo_token:
            raw = self.redis.get(f"undo:trash:{undo_token}")
            if raw:
                snapshot = json.loads(raw)
                restored_ok = restore_file_from_trash(
                    snapshot["trash_path"], snapshot["target_path"]
                )
                if not restored_ok:
                    return {"status": "error", "message": "Could not restore file from Trash."}

                self.db.restore_by_path(snapshot["target_path"])
                active_paths = {
                    r["file_path"]
                    for r in self.db.get_all_active_records(path_prefix=self.active_root_path or None)
                }

                valid_pairs = {}
                for member_str, score in snapshot["removed_entries"].items():
                    p = json.loads(member_str)
                    if p["path_a"] in active_paths and p["path_b"] in active_paths:
                        valid_pairs[member_str] = score

                zkey = snapshot["zkey"]
                if valid_pairs:
                    self.redis.zadd_batch(zkey, valid_pairs)

                self.redis.delete(f"undo:trash:{undo_token}")
                return {
                    "status": "success",
                    "restored_path": snapshot["target_path"],
                    "file_name": os.path.basename(snapshot["target_path"]),
                    "remaining_total": self.redis.zcard(zkey),
                }

        if target_path:
            rec = self.db.restore_by_path(target_path)
            if not rec or not rec.get("trash_path"):
                return {"status": "error", "message": "File not found in Trash."}
            if not restore_file_from_trash(rec["trash_path"], target_path):
                return {"status": "error", "message": "Failed moving file back from Trash."}
            res = self.run_comparison()
            return {
                "status": "success",
                "restored_path": target_path,
                "file_name": os.path.basename(target_path),
                "remaining_total": res["total_pairs"],
            }

        return {"status": "error", "message": "Undo window expired or file missing."}

    def get_trash(self):
        records = self.db.get_trashed_records(path_prefix=None)
        items = []
        for r in records:
            tpath = r.get("trash_path")
            thumb = ""
            if tpath and os.path.exists(tpath):
                ext = os.path.splitext(tpath)[1].lower()
                if ext in VALID_VIDEO_EXTENSIONS:
                    vp = extract_video_frame_previews(tpath, max_dim=160)
                    thumb = vp["current_preview"] if vp else ""
                else:
                    thumb = generate_base64_thumbnail(tpath, max_width=140)
            items.append({
                "file_path": r["file_path"],
                "trash_path": tpath,
                "file_name": os.path.basename(r["file_path"]),
                "meta": f"{_format_size(r['file_size'])} | {r['width']}x{r['height']}",
                "thumb": thumb,
                "deleted_at": r["deleted_at"],
            })
        return items

    def restore_all_trash(self):
        records = self.db.get_trashed_records(path_prefix=None)
        restored = 0
        for r in records:
            if r.get("trash_path") and restore_file_from_trash(r["trash_path"], r["file_path"]):
                self.db.restore_by_path(r["file_path"])
                restored += 1
        res = self.run_comparison()
        return {"restored_count": restored, "total_pairs": res["total_pairs"]}

    def delete_permanent(self, target_path):
        rec = self.db.get_trashed_by_path(target_path)
        if not rec:
            return {"status": "error", "message": "Item not found in Trash."}
        permanent_delete_file(rec.get("trash_path"))
        self.db.permanent_delete_by_path(target_path)
        return {"status": "success", "deleted_path": target_path}

    def delete_all_permanent(self):
        records = self.db.get_trashed_records(path_prefix=None)
        for r in records:
            permanent_delete_file(r.get("trash_path"))
        count = self.db.permanent_delete_all_trashed(path_prefix=None)
        return {"status": "success", "deleted_count": count}

    # --- Original Disk File Materialization (Never uses workspace_inputs) ---
    def _materialize_input_item(self, item, tool_folder=""):
        """
        Resolves an input item to its original file path on disk.
        If `item` is a synthetic in-browser demo canvas without an existing disk file,
        writes it into the active archive/working directory using its original filename
        (never into `workspace_inputs`).
        """
        if isinstance(item, str):
            if os.path.exists(item):
                abs_p = os.path.abspath(item)
                self.register_dropped_paths([abs_p])
                return abs_p, os.path.basename(abs_p)
            resolved = self.resolve_dropped_file(name=os.path.basename(item), path=item)
            if resolved.get("path"):
                return resolved["path"], resolved["name"]
            return None, os.path.basename(item)

        if not isinstance(item, dict):
            return None, ""

        raw_path = item.get("path") or ""
        name = os.path.basename(item.get("name") or raw_path or f"image_{uuid.uuid4().hex[:6]}.png")

        if raw_path and os.path.exists(raw_path) and os.path.isfile(raw_path):
            abs_p = os.path.abspath(raw_path)
            self.register_dropped_paths([abs_p])
            return abs_p, os.path.basename(abs_p)

        data_url = item.get("data_url", "")
        raw_bytes = None
        if "," in data_url:
            try:
                _, b64 = data_url.split(",", 1)
                raw_bytes = base64.b64decode(b64)
            except Exception:
                raw_bytes = None

        size_hint = item.get("size")
        if size_hint is None and raw_bytes is not None and not item.get("synthetic"):
            size_hint = len(raw_bytes)
        head_b64 = item.get("head_b64") or ""
        if not head_b64 and raw_bytes is not None and not item.get("synthetic"):
            head_b64 = base64.b64encode(raw_bytes[:8192]).decode("utf-8")

        if not item.get("synthetic"):
            resolved = self.resolve_dropped_file(
                name=name,
                size=size_hint,
                last_modified=item.get("last_modified"),
                path=raw_path,
                head_b64=head_b64,
            )
            if resolved.get("path") and os.path.exists(resolved["path"]):
                return resolved["path"], resolved["name"]

        if raw_bytes is not None:
            # Store external browser drags inside extension userdata/uploads when no local disk path matched
            base_dir = (
                Path(self.active_root_path)
                if (self.active_root_path and os.path.isdir(self.active_root_path))
                else (get_extension_userdata_dir() / "uploads")
            )
            base_dir.mkdir(parents=True, exist_ok=True)
            dest = base_dir / name
            dest.write_bytes(raw_bytes)
            abs_dest = str(dest.resolve())
            self.register_dropped_paths([abs_dest])
            return abs_dest, name

        return None, name

    # --- Feature: Merge Image (2 Images) ---
    def process_merge(self, items):
        if not items or len(items) != 2:
            return {"status": "error", "message": "Please provide exactly 2 images to merge."}

        task_id = self._start_task("Merge Image", "Matching seam & orientation...", indeterminate=True)
        try:
            p1, name1 = self._materialize_input_item(items[0], "merge")
            p2, name2 = self._materialize_input_item(items[1], "merge")
            if not p1 or not p2:
                self.log.warning("process_merge: unable to materialize inputs")
                return {"status": "error", "message": "Could not load input images."}

            tolerance = self.settings_mgr.get().get("merge_error_tolerance_percent", 3)
            self.log.debug("Merge evaluation started: %s + %s (tol=%.1f%%)", p1, p2, tolerance)
            result = merge_two_images(p1, p2, tolerance_pct=tolerance)

            if result["status"] != "success":
                self.log.info("Merge failed within tolerance: %s", result.get("message"))
                return {
                    "status": "failed",
                    "error_pct": result.get("error_pct", 100.0),
                    "tolerance_pct": tolerance,
                    "message": result.get("message", "Images failed to match within tolerance."),
                }

            merge_id = uuid.uuid4().hex
            self.pending_merges[merge_id] = {
                "path1": p1,
                "path2": p2,
                "name1": name1,
                "name2": name2,
                "width": result["width"],
                "height": result["height"],
                "rgb": result["rgb"],
                "preview_data_url": result["preview_data_url"],
            }

            self.log.info(
                "Merge match found (%s): err=%.2f%% layout=%s out=%dx%d",
                merge_id[:8], result["error_pct"], result["layout"], result["width"], result["height"],
            )
            return {
                "status": "success",
                "merge_id": merge_id,
                "error_pct": result["error_pct"],
                "tolerance_pct": tolerance,
                "layout": result["layout"],
                "overlap_px": result["overlap_px"],
                "width": result["width"],
                "height": result["height"],
                "preview_data_url": result["preview_data_url"],
            }
        finally:
            self._finish_task(task_id)

    def export_and_cleanup_merge(self, merge_id):
        pending = self.pending_merges.pop(merge_id, None)
        if not pending:
            return {"status": "error", "message": "No pending merge result found."}

        task_id = self._start_task("Exporting Merged Image", pending["name1"], indeterminate=True)
        try:
            p1 = Path(pending["path1"])
            p2 = Path(pending["path2"])

            stem = Path(pending["name1"]).stem
            ext = Path(pending["name1"]).suffix or p1.suffix or ".png"
            out_name = f"{stem}_merge{ext}"
            out_path = p1.parent / out_name

            jpg_q = self.settings_mgr.get().get("jpg_quality", 80)
            save_rgb_to_file(str(out_path), pending["width"], pending["height"], pending["rgb"], jpg_quality=jpg_q)

            trashed = 0
            if self._trash_any_file(str(p1)):
                trashed += 1
            if str(p2) != str(p1) and self._trash_any_file(str(p2)):
                trashed += 1

            if self.active_root_path and (
                str(p1).startswith(self.active_root_path) or str(p2).startswith(self.active_root_path)
            ):
                self.run_comparison()

            self.log.info("Exported merge -> %s (trashed %d inputs)", out_path, trashed)
            return {
                "status": "success",
                "output_path": str(out_path),
                "output_name": out_name,
                "trashed_count": trashed,
                "is_temp_upload": False,
                "preview_data_url": pending["preview_data_url"],
            }
        finally:
            self._finish_task(task_id)

    # --- Feature: Bulk Merge Image (N-Image Puzzle Solver) ---
    def process_bulk_merge(self, items):
        if not items or len(items) < 2:
            return {"status": "error", "message": "Please provide at least 2 images for Bulk Merge."}

        task_id = self._start_task(
            "Bulk Merge Puzzle Solver",
            f"Preparing {len(items)} images...",
            total=100,
            indeterminate=False,
        )
        try:
            entries = []
            for item in items:
                if isinstance(item, str):
                    disk_path, orig_name = self._materialize_input_item(item, "bulk_merge")
                    if disk_path:
                        entries.append({"path": os.path.abspath(disk_path), "name": orig_name})
                elif isinstance(item, dict):
                    disk_path, orig_name = self._materialize_input_item(item, "bulk_merge")
                    if disk_path:
                        entries.append({"path": os.path.abspath(disk_path), "name": orig_name})

            if len(entries) < 2:
                return {"status": "error", "message": "Need at least 2 readable images for Bulk Merge."}

            tolerance = self.settings_mgr.get().get("merge_error_tolerance_percent", 3)
            self.log.debug("Bulk merge started for %d images (tol=%.1f%%)", len(entries), tolerance)

            def on_bulk_progress(pct, msg):
                self._update_task(task_id, pct=pct, subtitle=msg)
                self._emit({
                    "type": "bulk_merge_progress",
                    "pct": pct,
                    "msg": msg,
                })

            t0 = time.perf_counter()
            solved = bulk_merge_images(entries, tolerance_pct=tolerance, progress_cb=on_bulk_progress)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

            bulk_id = uuid.uuid4().hex
            stored_groups = {}
            ui_groups = []
            for idx, g in enumerate(solved["merged_groups"]):
                gid = f"grp_{idx + 1}"
                stored_groups[gid] = {
                    "group_id": gid,
                    "items": g["items"],
                    "included_names": g["included_names"],
                    "included_paths": g["included_paths"],
                    "width": g["width"],
                    "height": g["height"],
                    "rgb": g["rgb"],
                    "preview_data_url": g["preview_data_url"],
                }
                ui_groups.append({
                    "group_id": gid,
                    "included_names": g["included_names"],
                    "included_paths": g["included_paths"],
                    "count_merged": g["count_merged"],
                    "avg_error_pct": g["avg_error_pct"],
                    "width": g["width"],
                    "height": g["height"],
                    "preview_data_url": g["preview_data_url"],
                })

            self.pending_bulk_merges[bulk_id] = stored_groups
            self.log.info(
                "Bulk merge solved (%s) in %.1fms: total=%d, merged=%d (groups=%d), cannot_merge=%d",
                bulk_id[:8],
                elapsed_ms,
                solved["total_inputs"],
                solved["merged_input_count"],
                solved["group_count"],
                solved["unmatched_count"],
            )
            return {
                "status": "success",
                "bulk_id": bulk_id,
                "elapsed_ms": elapsed_ms,
                "tolerance_pct": tolerance,
                "total_inputs": solved["total_inputs"],
                "merged_input_count": solved["merged_input_count"],
                "unmatched_count": solved["unmatched_count"],
                "group_count": solved["group_count"],
                "merged_groups": ui_groups,
                "unmatched_items": solved["unmatched_items"],
            }
        finally:
            self._finish_task(task_id)

    def export_bulk_merge(self, bulk_id, group_id=None):
        groups = self.pending_bulk_merges.get(bulk_id)
        if not groups:
            return {"status": "error", "message": "No pending bulk merge batch found."}

        target_ids = list(groups.keys()) if (not group_id or group_id == "all") else ([group_id] if group_id in groups else [])
        if not target_ids:
            return {"status": "error", "message": "Requested merge group not found."}

        task_id = self._start_task("Exporting Puzzle Composites", f"{len(target_ids)} group(s)", total=len(target_ids))
        try:
            jpg_q = self.settings_mgr.get().get("jpg_quality", 80)
            exported = []
            trashed_total = 0

            for idx, gid in enumerate(target_ids):
                g = groups.pop(gid)
                first_item = g["items"][0]
                p1 = Path(first_item["path"])
                stem = Path(first_item["name"]).stem
                ext = Path(first_item["name"]).suffix or p1.suffix or ".png"
                out_name = f"{stem}_merge{ext}"
                out_path = p1.parent / out_name
                if out_path.exists():
                    out_name = f"{stem}_merge_{gid}{ext}"
                    out_path = p1.parent / out_name

                save_rgb_to_file(str(out_path), g["width"], g["height"], g["rgb"], jpg_quality=jpg_q)

                seen = set()
                for src_path in g["included_paths"]:
                    if src_path not in seen and os.path.exists(src_path):
                        seen.add(src_path)
                        if self._trash_any_file(src_path):
                            trashed_total += 1

                self._update_task(task_id, current=idx + 1, total=len(target_ids), subtitle=out_name)
                exported.append({
                    "group_id": gid,
                    "output_name": out_name,
                    "output_path": str(out_path),
                    "is_temp_upload": False,
                    "merged_count": len(g["items"]),
                })

            if not groups:
                self.pending_bulk_merges.pop(bulk_id, None)

            self.log.info(
                "Bulk merge exported %d composite(s), trashed %d merged input files",
                len(exported), trashed_total,
            )
            return {
                "status": "success",
                "exported": exported,
                "trashed_count": trashed_total,
                "remaining_groups": len(groups),
            }
        finally:
            self._finish_task(task_id)

    def discard_bulk_merge(self, bulk_id):
        self.pending_bulk_merges.pop(bulk_id, None)
        self.log.debug("Discarded bulk merge batch %s", bulk_id)
        return {"status": "success"}

    # --- Feature: Flexible Auto-Color Border Trimmer ---
    def process_trim(self, items):
        if not items:
            return {"status": "error", "message": "No images provided for trimming."}

        task_id = self._start_task(
            "Auto Border Trimmer",
            f"Analyzing {len(items)} image(s)...",
            total=len(items),
            indeterminate=(len(items) == 1),
        )
        try:
            tol = self.settings_mgr.get().get("border_color_tolerance", 10)
            trim_id = uuid.uuid4().hex
            entries = []
            ui_results = []

            for idx, item in enumerate(items):
                disk_path, orig_name = self._materialize_input_item(item, "trim")
                if not disk_path:
                    self.log.warning("process_trim: skipped unreadable item %s", item.get("name") if isinstance(item, dict) else item)
                    continue
                self._update_task(task_id, current=idx + 1, total=len(items), subtitle=orig_name)
                res = trim_auto_border(disk_path, color_tolerance=tol)
                if res["status"] != "success":
                    self.log.warning("process_trim failed for %s: %s", disk_path, res.get("message"))
                    continue

                resolved_target = str(Path(disk_path).resolve())
                entries.append({
                    "disk_path": resolved_target,
                    "name": orig_name,
                    "is_temp_upload": False,
                    "new_width": res["new_width"],
                    "new_height": res["new_height"],
                    "rgb": res["rgb"],
                    "preview_data_url": res["preview_data_url"],
                })
                ui_results.append({
                    "name": orig_name,
                    "path": resolved_target,
                    "is_temp_upload": False,
                    "trimmed": res["trimmed"],
                    "trimmed_sides": res.get("trimmed_sides", []),
                    "detected_colors": res.get("detected_colors", []),
                    "orig_width": res["orig_width"],
                    "orig_height": res["orig_height"],
                    "new_width": res["new_width"],
                    "new_height": res["new_height"],
                    "preview_data_url": res["preview_data_url"],
                })

            if not entries:
                return {"status": "error", "message": "Failed to decode or process any images."}

            self.pending_trims[trim_id] = entries
            self.log.debug("Processed trim batch %s (%d images, tol=%s)", trim_id[:8], len(entries), tol)
            return {"status": "success", "trim_id": trim_id, "results": ui_results}
        finally:
            self._finish_task(task_id)

    def keep_trim(self, trim_id):
        entries = self.pending_trims.get(trim_id)
        if not entries:
            self.log.warning("keep_trim: pending trim_id %s not found", trim_id)
            return {"status": "error", "message": "No pending trim batch found. Please drop or load the image again."}

        task_id = self._start_task("Overwriting Trimmed Image(s)", f"{len(entries)} file(s)", total=len(entries))
        try:
            jpg_q = self.settings_mgr.get().get("jpg_quality", 80)
            saved = []
            errors = []
            for idx, e in enumerate(entries):
                target = e["disk_path"]
                self._update_task(task_id, current=idx + 1, total=len(entries), subtitle=e["name"])
                try:
                    ok = save_rgb_to_file(
                        target, e["new_width"], e["new_height"], e["rgb"], jpg_quality=jpg_q
                    )
                    if not ok or not os.path.exists(target):
                        raise RuntimeError(f"Write failed for {target}")
                    self.redis.delete(
                        f"img:thumb:{_hash_key(target)}",
                        f"img:skip:{_hash_key(target)}",
                    )
                    self.log.info(
                        "Border Trimmer overwrote original file %s (%dx%d)",
                        target, e["new_width"], e["new_height"],
                    )
                    saved.append({
                        "name": e["name"],
                        "path": target,
                        "is_temp_upload": False,
                        "width": e["new_width"],
                        "height": e["new_height"],
                        "preview_data_url": e["preview_data_url"],
                    })
                except Exception as exc:
                    self.log.error("Border Trimmer failed writing %s: %s", target, exc)
                    errors.append(f"{e['name']}: {exc}")

            self.pending_trims.pop(trim_id, None)
            if not saved:
                return {"status": "error", "message": "; ".join(errors) or "Failed overwriting trimmed image."}

            return {
                "status": "success",
                "saved_count": len(saved),
                "saved_files": saved,
                "errors": errors,
            }
        finally:
            self._finish_task(task_id)

    def discard_trim(self, trim_id):
        self.pending_trims.pop(trim_id, None)
        self.log.debug("Discarded trim batch %s", trim_id)
        return {"status": "success"}

    # --- Feature: To JPG (High Quality / Low Size, Default 80%) ---
    def convert_images_to_jpg(self, items):
        if not items:
            return {"status": "error", "message": "No image files provided."}

        quality = int(self.settings_mgr.get().get("jpg_quality", 80))
        task_id = self._start_task(
            f"Converting to JPG ({quality}%)",
            f"{len(items)} image(s)",
            total=len(items),
            indeterminate=(len(items) == 1),
        )
        try:
            results = []
            for idx, item in enumerate(items):
                disk_path, orig_name = self._materialize_input_item(item, "to_jpg")
                self._update_task(task_id, current=idx + 1, total=len(items), subtitle=orig_name or "Converting...")

                if not disk_path or not os.path.exists(disk_path):
                    results.append({"status": "error", "name": orig_name or "Image", "message": "Image file not found on disk."})
                    continue

                res = convert_image_to_jpg(disk_path, self._trash_any_file, quality=quality)
                if res.get("orig_size") is not None:
                    res["orig_size_label"] = _format_size(res["orig_size"])
                if res.get("output_size") is not None:
                    res["output_size_label"] = _format_size(res["output_size"])
                res["is_temp_upload"] = False
                results.append(res)

                if res.get("status") == "success":
                    self.log.info(
                        "To JPG (%d%%): %s -> %s (%s -> %s, saved %.1f%%)",
                        quality, res["orig_path"], res["output_path"],
                        res.get("orig_size_label", ""), res.get("output_size_label", ""),
                        res.get("saved_pct", 0.0),
                    )
                else:
                    self.log.warning("To JPG failed for %s: %s", disk_path, res.get("message"))

            return {"status": "success", "quality": quality, "results": results}
        finally:
            self._finish_task(task_id)

    # --- Feature: Video Rotator (FFmpeg Lossless + Visual Frame Previews) ---
    def load_video_for_rotate(self, file_path):
        self.log.info("load_video_for_rotate called with input=%r", file_path)
        if not check_ffmpeg_available():
            self.log.error("load_video_for_rotate failed: FFmpeg/FFprobe not found in PATH")
            return {"status": "error", "message": "FFmpeg/FFprobe is required for video processing."}

        if isinstance(file_path, dict):
            disk_path, _ = self._materialize_input_item(file_path, "video_rotate")
            file_path = disk_path or ""
        elif isinstance(file_path, str):
            file_path = file_path.strip().strip('"').strip("'")
            if file_path and not os.path.exists(file_path):
                resolved = self.resolve_dropped_file(name=os.path.basename(file_path), path=file_path)
                if resolved.get("path"):
                    file_path = resolved["path"]

        if not file_path or not os.path.exists(file_path):
            self.log.error("load_video_for_rotate: video file not found on disk: %r", file_path)
            return {"status": "error", "message": f"Video file not found on disk: {file_path or '(empty path)'}"}

        task_id = self._start_task("Loading Video Frame Previews", os.path.basename(file_path), indeterminate=True)
        try:
            probe = probe_video_info(file_path)
            if probe.get("status") != "success":
                self.log.error("load_video_for_rotate probe failed for '%s': %s", file_path, probe.get("message"))
                return probe

            err_ctx = {}
            frames = extract_video_frame_previews(file_path, max_dim=360, error_out=err_ctx)
            if not frames:
                err_msg = err_ctx.get("message") or "Unable to extract video preview frame."
                self.log.error("load_video_for_rotate frame extraction failed for '%s': %s", file_path, err_msg)
                return {"status": "error", "message": err_msg}

            video_id = uuid.uuid4().hex
            abs_p = os.path.abspath(file_path)
            self.register_dropped_paths([abs_p])
            self.pending_video_rotates[video_id] = {
                "path": abs_p,
                "name": os.path.basename(abs_p),
                "base_w": frames["width"],
                "base_h": frames["height"],
                "base_rgb": frames["rgb"],
                "delta_cw": 0,
                "probe": probe,
            }
            self.log.info(
                "load_video_for_rotate ready: '%s' (%dx%d, %s/%s, %.2fs)",
                abs_p,
                probe["width"],
                probe["height"],
                probe["video_codec"],
                probe["audio_codec"],
                probe["duration_sec"],
            )

            return {
                "status": "success",
                "video_id": video_id,
                "path": abs_p,
                "name": os.path.basename(abs_p),
                "width": probe["width"],
                "height": probe["height"],
                "duration_sec": probe["duration_sec"],
                "video_codec": probe["video_codec"],
                "audio_codec": probe["audio_codec"],
                "size_label": _format_size(probe["size_bytes"]),
                "orig_rotation_cw": probe["rotation_cw"],
                "delta_cw": 0,
                "current_preview": frames["current_preview"],
                "cw90_preview": frames["cw90_preview"],
                "ccw90_preview": frames["ccw90_preview"],
            }
        except Exception as exc:
            self.log.exception("load_video_for_rotate unexpected error for '%s': %s", file_path, exc)
            return {"status": "error", "message": f"Failed loading video: {exc}"}
        finally:
            self._finish_task(task_id)

    def step_video_rotate(self, video_id, direction="cw"):
        sess = self.pending_video_rotates.get(video_id)
        if not sess:
            return {"status": "error", "message": "Video session expired."}

        if direction == "cw":
            sess["delta_cw"] = (sess["delta_cw"] + 90) % 360
        elif direction == "ccw":
            sess["delta_cw"] = (sess["delta_cw"] + 270) % 360
        elif direction == "reset":
            sess["delta_cw"] = 0

        delta = sess["delta_cw"]
        cur_url, cw_url, ccw_url = build_oriented_previews_from_rgb(
            sess["base_w"], sess["base_h"], sess["base_rgb"], delta
        )
        p = sess["probe"]
        disp_w, disp_h = (p["height"], p["width"]) if delta in (90, 270) else (p["width"], p["height"])

        return {
            "status": "success",
            "video_id": video_id,
            "delta_cw": delta,
            "width": disp_w,
            "height": disp_h,
            "current_preview": cur_url,
            "cw90_preview": cw_url,
            "ccw90_preview": ccw_url,
        }

    def save_video_rotate(self, video_id):
        sess = self.pending_video_rotates.get(video_id)
        if not sess:
            return {"status": "error", "message": "No pending video rotation."}

        if int(sess.get("delta_cw", 0)) % 360 == 0:
            return {
                "status": "error",
                "message": "No rotation angle applied yet. Click Rotate 90° CW or CCW first.",
            }

        task_id = self._start_task("Rotating Video & Trashing Original", sess["name"], indeterminate=True)
        try:
            res = rotate_video_lossless_overwrite(
                sess["path"],
                sess["delta_cw"],
                trash_fn=self._trash_any_file,
            )
            if res.get("status") != "success":
                self.log.error("Video rotate failed for %s: %s", sess["path"], res.get("message"))
                return res

            self.pending_video_rotates.pop(video_id, None)
            self.log.info(
                "Video rotated %s -> %s (lossless=%s, cw=%s, original trashed -> %s)",
                res.get("rotated_temp_name", ""),
                sess["path"],
                res["lossless"],
                res["rotation_cw"],
                res.get("trash_path", ""),
            )
            return {
                "status": "success",
                "name": sess["name"],
                "path": sess["path"],
                "trash_path": res.get("trash_path", ""),
                "lossless": res["lossless"],
                "rotation_cw": res["rotation_cw"],
                "width": res["width"],
                "height": res["height"],
            }
        finally:
            self._finish_task(task_id)

    def discard_video_rotate(self, video_id):
        self.pending_video_rotates.pop(video_id, None)
        return {"status": "success"}

    # --- Feature: To MP4 (Strictly Without Re-Encode) ---
    def convert_videos_to_mp4(self, paths):
        if not check_ffmpeg_available():
            return {"status": "error", "message": "FFmpeg/FFprobe is required for To MP4."}
        if not paths:
            return {"status": "error", "message": "No video files provided."}

        task_id = self._start_task(
            "Remuxing to MP4 (-c copy)",
            f"{len(paths)} video(s)",
            total=len(paths),
            indeterminate=(len(paths) == 1),
        )
        try:
            results = []
            for idx, item in enumerate(paths):
                if isinstance(item, dict):
                    disk_path, orig_name = self._materialize_input_item(item, "to_mp4")
                elif isinstance(item, str):
                    if os.path.exists(item):
                        disk_path = os.path.abspath(item)
                        orig_name = os.path.basename(item)
                    else:
                        resolved = self.resolve_dropped_file(name=os.path.basename(item), path=item)
                        disk_path = resolved.get("path") or item
                        orig_name = os.path.basename(disk_path)
                else:
                    continue

                self._update_task(task_id, current=idx + 1, total=len(paths), subtitle=orig_name)
                res = convert_video_to_mp4_strict_copy(disk_path, self._trash_any_file)
                if res.get("orig_size"):
                    res["orig_size_label"] = _format_size(res["orig_size"])
                if res.get("output_size"):
                    res["output_size_label"] = _format_size(res["output_size"])
                results.append(res)
                if res.get("status") == "success":
                    self.log.info("To MP4 (-c copy): %s -> %s", disk_path, res.get("output_path"))
                else:
                    self.log.warning("To MP4 skipped %s: %s", disk_path, res.get("message"))

            return {"status": "success", "results": results}
        finally:
            self._finish_task(task_id)

    # --- Feature: PDF to PNG (300 DPI, Output to <parent>/<pdf_stem>/<page_number>.png) ---
    def convert_pdfs_to_png(self, items):
        if isinstance(items, str):
            items = [p.strip() for p in items.replace(";", ",").split(",") if p.strip()]
        if not items:
            return {"status": "error", "message": "No PDF files provided."}

        normalized = []
        for item in items:
            if isinstance(item, str):
                parts = [p.strip().strip('"').strip("'") for p in item.replace(";", ",").split(",") if p.strip()]
                normalized.extend(parts)
            else:
                normalized.append(item)

        if not normalized:
            return {"status": "error", "message": "No PDF files provided."}

        task_id = self._start_task(
            "PDF to PNG (300 DPI)",
            f"{len(normalized)} PDF(s)",
            total=len(normalized),
            indeterminate=True,
        )
        try:
            results = []
            for idx, item in enumerate(normalized):
                disk_path, orig_name = self._materialize_input_item(item, "pdf_to_png")
                label = orig_name or (os.path.basename(str(item)) if isinstance(item, str) else "PDF")
                self._update_task(task_id, current=idx, total=len(normalized), subtitle=f"Opening {label}...")

                if not disk_path or not os.path.exists(disk_path):
                    results.append({
                        "status": "error",
                        "name": label,
                        "message": f"PDF file not found on disk: {item if isinstance(item, str) else label}",
                    })
                    continue

                def on_page(page_num, total_pages, _fname=os.path.basename(disk_path), _idx=idx):
                    # Combine outer file progress and per-page progress smoothly
                    pct_total = max(1, total_pages)
                    self._update_task(
                        task_id,
                        current=page_num,
                        total=pct_total,
                        subtitle=f"{_fname} · Page {page_num}/{total_pages}",
                    )

                res = convert_pdf_to_pngs(disk_path, dpi=300, progress_callback=on_page)
                if res.get("status") == "success":
                    res["total_output_size_label"] = _format_size(res.get("total_output_size", 0))
                    if res.get("first_page_path"):
                        res["first_page_preview"] = generate_base64_thumbnail(res["first_page_path"], max_width=240)
                    for p in res.get("pages", []):
                        p["size_label"] = _format_size(p.get("size", 0))
                    self.log.info(
                        "PDF to PNG (%s): %s -> %s (%d pages, %s, %.1fms)",
                        res.get("engine"),
                        res.get("pdf_path"),
                        res.get("output_dir"),
                        res.get("page_count", 0),
                        res.get("total_output_size_label"),
                        res.get("elapsed_ms", 0.0),
                    )
                else:
                    self.log.warning("PDF to PNG failed for %s: %s", disk_path, res.get("message"))
                results.append(res)

            return {"status": "success", "results": results}
        finally:
            self._finish_task(task_id)

    # --- Feature: Smart Video Compressor (HEVC libx265 CRF 28 Slow -tune ssim) ---
    def probe_video_for_compress(self, file_input):
        if not check_ffmpeg_available():
            return {"status": "error", "message": "FFmpeg/FFprobe is required for Smart Video Compressor."}

        if isinstance(file_input, dict):
            raw_p = str(file_input.get("path") or "").strip().strip('"').strip("'")
            if raw_p and os.path.exists(raw_p) and os.path.isfile(raw_p):
                file_path = os.path.abspath(raw_p)
            else:
                resolved = self.resolve_dropped_file(
                    name=file_input.get("name", ""),
                    size=file_input.get("size"),
                    last_modified=file_input.get("last_modified"),
                    path=raw_p,
                    head_b64=file_input.get("head_b64", ""),
                )
                file_path = resolved.get("path") or ""
        elif isinstance(file_input, str):
            raw = file_input.strip().strip('"').strip("'")
            if raw and os.path.exists(raw) and os.path.isfile(raw):
                file_path = os.path.abspath(raw)
            else:
                resolved = self.resolve_dropped_file(name=os.path.basename(raw), path=raw)
                file_path = resolved.get("path") or ""
        else:
            file_path = ""

        if not file_path or not os.path.exists(file_path):
            return {
                "status": "error",
                "message": "Could not locate the original video file on disk. Enter the local file path or click Browse Disk Video.",
            }

        task_id = self._start_task("Probing Video (FFprobe)", os.path.basename(file_path), indeterminate=True)
        try:
            probe = probe_video_info(file_path)
            if probe.get("status") != "success":
                return probe

            abs_p = os.path.abspath(file_path)
            self.register_dropped_paths([abs_p])
            tier_label, presets = build_smart_compress_presets(probe)
            for p in presets:
                p["est_size_label"] = _format_size(p["est_size_bytes"])
                p["est_saved_label"] = _format_size(p["est_saved_bytes"])

            session_id = uuid.uuid4().hex
            with self.compress_lock:
                self.pending_compress_sessions[session_id] = {
                    "session_id": session_id,
                    "path": abs_p,
                    "name": os.path.basename(abs_p),
                    "probe": probe,
                    "tier_label": tier_label,
                    "presets": {p["id"]: p for p in presets},
                    "presets_list": presets,
                }

            self.log.info(
                "Smart Compress probed %s: %dx%d @ %sfps, %.2fs, %s -> %d preset(s)",
                abs_p, probe["width"], probe["height"], probe["fps"],
                probe["duration_sec"], _format_size(probe["size_bytes"]), len(presets),
            )
            return {
                "status": "success",
                "session_id": session_id,
                "path": abs_p,
                "name": os.path.basename(abs_p),
                "width": probe["width"],
                "height": probe["height"],
                "fps": probe["fps"],
                "duration_sec": probe["duration_sec"],
                "video_codec": probe["video_codec"],
                "audio_codec": probe["audio_codec"],
                "bitrate_kbps": probe.get("bitrate_kbps", 0.0),
                "size_bytes": probe["size_bytes"],
                "size_mb": round(probe["size_bytes"] / 1048576.0, 2),
                "size_label": _format_size(probe["size_bytes"]),
                "tier_label": tier_label,
                "presets": presets,
            }
        finally:
            self._finish_task(task_id)

    def start_video_compress(self, session_id, preset_id):
        with self.compress_lock:
            sess = self.pending_compress_sessions.get(session_id)
        if not sess:
            return {"status": "error", "message": "Video compression session expired. Please drop the video again."}

        preset = sess["presets"].get(preset_id)
        if not preset:
            return {"status": "error", "message": f"Unknown compression preset: {preset_id}"}

        src_path = Path(sess["path"]).resolve()
        out_path = src_path.parent / f"{src_path.stem}_compress.mp4"
        counter = 2
        while out_path.exists():
            out_path = src_path.parent / f"{src_path.stem}_compress_{counter}.mp4"
            counter += 1

        job_id = uuid.uuid4().hex
        cancel_event = threading.Event()
        job_state = {
            "job_id": job_id,
            "session_id": session_id,
            "status": "running",
            "pct": 0.0,
            "current_sec": 0.0,
            "duration_sec": float(sess["probe"].get("duration_sec") or 0.0),
            "speed": "",
            "preset": preset,
            "orig_path": str(src_path),
            "orig_name": src_path.name,
            "output_path": str(out_path),
            "output_name": out_path.name,
            "temp_path": str(out_path),
            "result": None,
            "message": f"Generating {out_path.name} with libx265 (-tune ssim)...",
            "cancel_event": cancel_event,
        }
        with self.compress_lock:
            self.pending_compress_jobs[job_id] = job_state

        task_id = self._start_task(
            f"Compressing {sess['name']}",
            f"{out_path.name} · {preset['label']} · libx265 -tune ssim",
            total=100,
            indeterminate=False,
        )

        def _worker():
            try:
                def on_progress(pct, cur_sec, speed_str):
                    with self.compress_lock:
                        job_state["pct"] = pct
                        job_state["current_sec"] = cur_sec
                        job_state["speed"] = speed_str
                        spd_note = f" · {speed_str}" if speed_str else ""
                        job_state["message"] = f"Generating {out_path.name} · {preset['label']} ({pct:.1f}%{spd_note})"
                    self._update_task(
                        task_id,
                        current=int(round(pct)),
                        total=100,
                        subtitle=f"{out_path.name} · {pct:.1f}%{(' · ' + speed_str) if speed_str else ''}",
                    )
                    self._emit({
                        "type": "video_compress_progress",
                        "job_id": job_id,
                        "pct": pct,
                        "current_sec": cur_sec,
                        "duration_sec": job_state["duration_sec"],
                        "speed": speed_str,
                        "output_name": out_path.name,
                        "output_path": str(out_path),
                        "message": job_state["message"],
                    })

                res = compress_video_hevc_ssim(
                    input_path=str(src_path),
                    target_height=preset["target_height"],
                    target_fps=preset["target_fps"],
                    duration_sec=job_state["duration_sec"],
                    progress_callback=on_progress,
                    cancel_event=cancel_event,
                    output_path=str(out_path),
                )

                with self.compress_lock:
                    if res.get("status") == "success":
                        res["orig_size_label"] = _format_size(res["orig_size"])
                        res["compressed_size_label"] = _format_size(res["compressed_size"])
                        res["saved_size_label"] = _format_size(abs(res["saved_bytes"]))
                        res["preset_label"] = preset["label"]
                        res["target_resolution"] = preset["resolution_label"]
                        res["target_fps_label"] = preset["fps_label"]
                        job_state["status"] = "completed"
                        job_state["pct"] = 100.0
                        job_state["output_path"] = res["output_path"]
                        job_state["output_name"] = res["output_name"]
                        job_state["temp_path"] = res["output_path"]
                        job_state["result"] = res
                        job_state["message"] = "Compression complete. Review and choose file action."
                        self.log.info(
                            "Smart Compress done: %s -> %s (%s -> %s, saved %.1f%% / %.2f MB in %.1fs)",
                            src_path, res["output_path"], res["orig_size_label"], res["compressed_size_label"],
                            res["saved_pct"], res["saved_mb"], res["elapsed_sec"],
                        )
                    elif res.get("status") == "cancelled":
                        job_state["status"] = "cancelled"
                        job_state["message"] = res.get("message", "Cancelled")
                    else:
                        job_state["status"] = "error"
                        job_state["message"] = res.get("message", "Compression failed.")
                        self.log.error("Smart Compress failed for %s: %s", src_path, job_state["message"])

                self._emit({
                    "type": "video_compress_done",
                    "job_id": job_id,
                    "status": job_state["status"],
                    "message": job_state["message"],
                    "result": job_state["result"],
                })
            finally:
                self._finish_task(task_id)

        threading.Thread(target=_worker, daemon=True).start()
        return {
            "status": "started",
            "job_id": job_id,
            "output_path": str(out_path),
            "output_name": out_path.name,
            "preset": preset,
        }

    def get_video_compress_status(self, job_id):
        with self.compress_lock:
            job = self.pending_compress_jobs.get(job_id)
            if not job:
                return {"status": "error", "message": "Compression job not found."}
            return {
                "job_id": job["job_id"],
                "status": job["status"],
                "pct": job["pct"],
                "current_sec": job["current_sec"],
                "duration_sec": job["duration_sec"],
                "speed": job["speed"],
                "message": job["message"],
                "result": job["result"],
            }

    def cancel_video_compress(self, job_id):
        with self.compress_lock:
            job = self.pending_compress_jobs.get(job_id)
            if not job:
                return {"status": "success", "message": "No active compression job."}
            job["cancel_event"].set()
            tmp = job.get("temp_path")
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError as exc:
                _ = exc
        return {"status": "success", "message": "Compression cancelled."}

    def finalize_video_compress(self, job_id, action):
        with self.compress_lock:
            job = self.pending_compress_jobs.pop(job_id, None)
            if job:
                self.pending_compress_sessions.pop(job.get("session_id"), None)

        if not job:
            return {"status": "error", "message": "Compression review session not found."}

        out_path = Path(job.get("output_path") or job.get("temp_path") or "")
        orig_path = Path(job.get("orig_path") or "")

        if action == "discard":
            if out_path and out_path.exists():
                try:
                    out_path.unlink()
                except OSError as exc:
                    _ = exc
            self.log.info("Smart Compress discarded generated output %s for %s", out_path, orig_path)
            return {"status": "success", "action": "discard", "toast": "Discarded!"}

        if not out_path or not out_path.exists():
            return {"status": "error", "message": "Compressed video file is missing."}

        if action == "keep_both":
            self.log.info("Smart Compress Keep Both: %s (original untouched)", out_path)
            return {
                "status": "success",
                "action": "keep_both",
                "output_path": str(out_path),
                "output_name": out_path.name,
                "toast": "Saved!",
            }

        if action == "replace":
            if not orig_path.exists():
                return {"status": "error", "message": "Original video file no longer exists."}
            trash_dest = self._trash_any_file(str(orig_path))
            if not trash_dest:
                return {"status": "error", "message": "Failed to move original video to Trash."}
            dest = orig_path.parent / f"{orig_path.stem}.mp4"
            shutil.move(str(out_path), str(dest))
            self.log.info("Smart Compress Replace Original: %s -> %s (trashed original to %s)", orig_path, dest, trash_dest)
            return {
                "status": "success",
                "action": "replace",
                "output_path": str(dest),
                "output_name": dest.name,
                "trash_path": trash_dest,
                "toast": "Replaced!",
            }

        return {"status": "error", "message": f"Unknown action: {action}"}

    # --- Feature: QR Studio (Text -> QR + Copy to Clipboard, QR Image -> Text) ---
    def generate_qr_image(self, text, ecc="M"):
        res = generate_qr_code(text=text, ecc=ecc)
        if res.get("status") != "success":
            return res
        self.log.debug(
            "Generated QR v%s (%s) %dx%d for %d chars",
            res["version"], res["ecc"], res["width"], res["height"], len(res["text"]),
        )
        return {
            "status": "success",
            "text": res["text"],
            "version": res["version"],
            "ecc": res["ecc"],
            "width": res["width"],
            "height": res["height"],
            "size_bytes": res["size_bytes"],
            "size_label": _format_size(res["size_bytes"]),
            "data_url": res["data_url"],
        }

    def copy_qr_image_clipboard(self, data_url):
        if not data_url:
            return {"status": "error", "message": "No QR image provided."}
        try:
            payload = data_url.split(",", 1)[1] if "," in data_url else data_url
            png_bytes = base64.b64decode(payload)
        except Exception as exc:
            return {"status": "error", "message": f"Invalid image data: {exc}"}
        res = copy_png_bytes_to_clipboard(png_bytes)
        if res.get("status") == "success":
            self.log.info("Copied QR image to OS clipboard via %s", res.get("method"))
        return res

    def decode_qr_image_input(self, item):
        if isinstance(item, str):
            raw = item.strip().strip('"').strip("'")
            if os.path.exists(raw):
                return decode_qr_from_image(file_path=raw)
            return {"status": "error", "message": f"Image file not found: {raw}"}

        if isinstance(item, dict):
            path = item.get("path") or ""
            if path and os.path.exists(path):
                return decode_qr_from_image(file_path=path)
            data_url = item.get("data_url") or ""
            if "," in data_url:
                try:
                    raw_bytes = base64.b64decode(data_url.split(",", 1)[1])
                    ext = os.path.splitext(item.get("name") or ".png")[1].lower() or ".png"
                    return decode_qr_from_image(raw_bytes=raw_bytes, ext=ext)
                except Exception as exc:
                    return {"status": "error", "message": f"Invalid image payload: {exc}"}

        return {"status": "error", "message": "No valid QR image provided."}

    # --- Benchmark ---
    def run_benchmark(self):
        task_id = self._start_task("SQLite & Redis Benchmark", "Comparing legacy vs optimized...", indeterminate=True)
        try:
            threshold = self._sim_threshold()
            records = self.db.get_all_active_records(path_prefix=self.active_root_path or None)
            valid_records = [r for r in records if os.path.exists(r["file_path"])]

            if not valid_records:
                if not self.scanned_files and self.active_root_path:
                    self.check_directory(self.active_root_path)
                inserts = []
                for fp, fs in self.scanned_files:
                    cs = calculate_checksum(fp)
                    dhashes = generate_orientation_dhashes(fp)
                    w, h = get_image_dimensions(fp)
                    if cs and dhashes:
                        inserts.append((f"{cs}_{_hash_key(fp)}", fp, fs, dhashes[0], json.dumps(dhashes), w, h))
                self.db.insert_batch(inserts)
                valid_records = self.db.get_all_active_records(path_prefix=self.active_root_path or None)

            t0 = time.perf_counter()
            for r in valid_records:
                self.db.get_image_by_checksum(r["checksum"])
            legacy_db_ms = (time.perf_counter() - t0) * 1000.0

            t1 = time.perf_counter()
            legacy_pairs = find_pairs_legacy(valid_records, similarity_threshold=threshold)
            legacy_cmp_ms = (time.perf_counter() - t1) * 1000.0

            t2 = time.perf_counter()
            for p in legacy_pairs[:10]:
                generate_base64_thumbnail(p["path_a"], max_width=200)
                generate_base64_thumbnail(p["path_b"], max_width=200)
            legacy_thumb_ms = (time.perf_counter() - t2) * 1000.0

            t3 = time.perf_counter()
            opt_records = self.db.get_all_active_records(path_prefix=self.active_root_path or None)
            opt_db_ms = (time.perf_counter() - t3) * 1000.0

            t4 = time.perf_counter()
            opt_pairs = find_pairs_optimized(opt_records, similarity_threshold=threshold)
            opt_cmp_ms = (time.perf_counter() - t4) * 1000.0

            self.run_comparison()
            self.get_page_data(1)

            t5 = time.perf_counter()
            self.get_page_data(1)
            opt_page_ms = (time.perf_counter() - t5) * 1000.0

            legacy_total = legacy_db_ms + legacy_cmp_ms + legacy_thumb_ms
            opt_total = opt_db_ms + opt_cmp_ms + opt_page_ms
            speedup = round(legacy_total / opt_total, 1) if opt_total > 0 else 1.0

            return {
                "record_count": len(valid_records),
                "pair_count": len(opt_pairs),
                "legacy": {
                    "db_lookup_ms": round(legacy_db_ms, 2),
                    "comparison_ms": round(legacy_cmp_ms, 2),
                    "page_thumb_ms": round(legacy_thumb_ms, 2),
                    "total_ms": round(legacy_total, 2),
                },
                "optimized": {
                    "db_lookup_ms": round(opt_db_ms, 2),
                    "comparison_ms": round(opt_cmp_ms, 2),
                    "page_thumb_ms": round(opt_page_ms, 2),
                    "total_ms": round(opt_total, 2),
                },
                "speedup_factor": speedup,
                "query_plans": self.db.inspect_query_plans(),
            }
        finally:
            self._finish_task(task_id)
