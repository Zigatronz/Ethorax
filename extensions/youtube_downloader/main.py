from __future__ import annotations

import http.cookiejar
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

import browser_cookie3
import yt_dlp

from core.extension_manager import get_userdata_path
from core.logger import logger
from core.notification import notification_manager


QUALITY_HEIGHTS: Dict[str, Optional[int]] = {
    "best": None, "2160p": 2160, "1440p": 1440, "1080p": 1080,
    "720p": 720, "480p": 480, "360p": 360,
}
BROWSERS: Tuple[Tuple[str, str], ...] = (
    ("Firefox", "firefox"), ("Brave", "brave"), ("Microsoft Edge", "edge"),
    ("Opera", "opera"), ("Google Chrome", "chrome"),
)
_DOWNLOAD_LOCK = threading.RLock()
_FFMPEG_AVAILABLE = False


def _notify(message: str, level: str = "notify") -> None:
    try:
        notification_manager.notify(
            "YouTube Downloader", message, level=level, duration_ms=5000
        )
    except Exception:
        logger.warning("Notification delivery failed.", exc_info=True)


def on_active() -> None:
    global _FFMPEG_AVAILABLE
    _FFMPEG_AVAILABLE = shutil.which("ffmpeg") is not None
    if not _FFMPEG_AVAILABLE:
        _notify(
            "FFmpeg was not detected in PATH. Video merging and soft subtitle embedding may be unavailable.",
            "warning",
        )
    logger.info("YouTube Downloader activated; FFmpeg available: %s", _FFMPEG_AVAILABLE)


def on_deactive() -> None:
    logger.info("YouTube Downloader deactivated.")


def _userdata() -> Path:
    path = Path(get_userdata_path())
    path.mkdir(parents=True, exist_ok=True)
    return path


def _destination(output_path: str) -> Path:
    path = Path(output_path).expanduser() if output_path.strip() else _userdata() / "downloads"
    if not path.is_absolute():
        path = Path.cwd() / path
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def _valid_url(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
        host = (parsed.hostname or "").lower()
        return parsed.scheme in {"http", "https"} and (
            host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com")
        )
    except (AttributeError, ValueError):
        return False


def _load_cookies() -> Optional[http.cookiejar.CookieJar]:
    for browser_name, function_name in BROWSERS:
        try:
            loader = getattr(browser_cookie3, function_name)
            jar = loader(domain_name="youtube.com")
            if jar is not None and len(jar):
                logger.info("Loaded YouTube browser cookies from %s.", browser_name)
                return jar
        except Exception as exc:
            logger.debug("Cookie load failed for %s (%s).", browser_name, type(exc).__name__)
    return None


def _write_cookie_file(jar: http.cookiejar.CookieJar, path: Path) -> None:
    rows = ["# Netscape HTTP Cookie File"]
    for cookie in jar:
        domain = cookie.domain or ""
        if not domain or not cookie.name:
            continue
        rows.append("\t".join((
            domain, "TRUE" if domain.startswith(".") else "FALSE",
            cookie.path or "/", "TRUE" if cookie.secure else "FALSE",
            str(int(cookie.expires or 0)), cookie.name, cookie.value,
        )))
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")


def _extract(url: str) -> Dict[str, Any]:
    if not _valid_url(url):
        raise ValueError("A valid YouTube video or playlist URL is required.")
    jar = _load_cookies()
    with tempfile.TemporaryDirectory(prefix="ethorax-ytdlp-") as temp_name:
        options: Dict[str, Any] = {
            "quiet": True, "no_warnings": True, "noprogress": True,
            "restrictfilenames": True, "windowsfilenames": True,
            "ignoreerrors": False, "overwrites": False,
        }
        cookie_path = Path(temp_name) / "cookies.txt"
        if jar is not None:
            _write_cookie_file(jar, cookie_path)
            if cookie_path.stat().st_size > 32:
                options["cookiefile"] = str(cookie_path)
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                raw = ydl.extract_info(url.strip(), download=False)
                if not isinstance(raw, dict):
                    raise RuntimeError("yt-dlp returned no metadata.")
                result = ydl.sanitize_info(raw)
                if not isinstance(result, dict):
                    raise RuntimeError("yt-dlp returned unsupported metadata.")
                return result
        except Exception:
            if jar is None:
                raise
            logger.warning("Cookie-authenticated metadata lookup failed; retrying anonymously.")
            with yt_dlp.YoutubeDL({
                "quiet": True, "no_warnings": True, "noprogress": True,
                "restrictfilenames": True, "windowsfilenames": True,
            }) as ydl:
                raw = ydl.extract_info(url.strip(), download=False)
                if not isinstance(raw, dict):
                    raise RuntimeError("yt-dlp returned no metadata.")
                result = ydl.sanitize_info(raw)
                if not isinstance(result, dict):
                    raise RuntimeError("yt-dlp returned unsupported metadata.")
                return result


def _formats(info: Dict[str, Any]) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    seen: set[Tuple[Any, ...]] = set()
    raw_formats = info.get("formats", [])
    if not isinstance(raw_formats, list):
        return result
    for item in raw_formats:
        if not isinstance(item, dict) or item.get("vcodec") == "none":
            continue
        key = (item.get("format_id"), item.get("height"), item.get("ext"))
        if key in seen:
            continue
        seen.add(key)
        height = item.get("height")
        result.append({
            "format_id": str(item.get("format_id") or ""),
            "ext": str(item.get("ext") or ""),
            "height": height if isinstance(height, int) else None,
            "resolution": str(item.get("resolution") or (f"{height}p" if height else "unknown")),
            "has_audio": item.get("acodec") != "none",
            "filesize": item.get("filesize") or item.get("filesize_approx"),
        })
    result.sort(key=lambda value: value["height"] or 0, reverse=True)
    return result


def _languages(info: Dict[str, Any]) -> List[str]:
    found: set[str] = set()
    for field in ("subtitles", "automatic_captions"):
        value = info.get(field, {})
        if isinstance(value, dict):
            found.update(str(language) for language in value)
    return sorted(found)


def youtube_get_info(url: str) -> Dict[str, Any]:
    try:
        info = _extract(url)
        entries_value = info.get("entries")
        if isinstance(entries_value, list):
            entries = [{
                "id": str(item.get("id") or ""),
                "title": str(item.get("title") or "Untitled"),
                "url": str(item.get("webpage_url") or item.get("url") or ""),
                "duration": item.get("duration"),
                "thumbnail": str(item.get("thumbnail") or ""),
            } for item in entries_value if isinstance(item, dict)]
            return {
                "status": "success", "message": "Playlist information retrieved.",
                "type": "playlist",
                "playlist": {
                    "title": str(info.get("title") or "Untitled Playlist"),
                    "id": str(info.get("id") or ""), "count": len(entries), "entries": entries,
                },
            }
        return {
            "status": "success", "message": "Video information retrieved.", "type": "video",
            "video": {
                "title": str(info.get("title") or ""), "id": str(info.get("id") or ""),
                "uploader": str(info.get("uploader") or info.get("channel") or ""),
                "duration": info.get("duration"), "thumbnail": str(info.get("thumbnail") or ""),
                "webpage_url": str(info.get("webpage_url") or url),
                "formats": _formats(info), "subtitle_languages": _languages(info),
            },
        }
    except Exception as exc:
        logger.error("YouTube metadata lookup failed: %s", exc, exc_info=True)
        return {"status": "error", "message": str(exc)}


def _safe_stem(value: str) -> str:
    try:
        from yt_dlp.utils import sanitize_filename
        cleaned = sanitize_filename(value, restricted=True)
    except Exception:
        cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value)
    cleaned = re.sub(r"_+", "_", cleaned).strip("._- ")
    return cleaned[:150] or "youtube_video"


def _unique_path(folder: Path, stem: str, extension: str) -> Path:
    candidate = folder / f"{stem}.{extension}"
    number = 1
    while candidate.exists():
        candidate = folder / f"{stem}_{number}.{extension}"
        number += 1
    return candidate


def _selector(quality: str) -> str:
    if quality not in QUALITY_HEIGHTS:
        raise ValueError("Unsupported quality selection.")
    height = QUALITY_HEIGHTS[quality]
    if not _FFMPEG_AVAILABLE:
        if height is None:
            return "best"
        return f"best[height<={height}]"
    if height is None:
        return "bestvideo*+bestaudio/best"
    return f"bestvideo[height<={height}]+bestaudio/best[height<={height}]"


def _video_height(info: Dict[str, Any]) -> Optional[int]:
    height = info.get("height")
    if isinstance(height, int):
        return height
    requested = info.get("requested_formats")
    if isinstance(requested, list):
        values = [part.get("height") for part in requested if isinstance(part, dict)]
        valid = [value for value in values if isinstance(value, int)]
        return max(valid) if valid else None
    return None


def _download_one(
    url: str, folder: Path, quality: str, container: str,
    languages: Sequence[str], prefix: str = "",
) -> Dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="yt-item-", dir=str(folder)) as temp_name:
        temp_dir = Path(temp_name)
        options: Dict[str, Any] = {
            "quiet": True, "no_warnings": True, "noprogress": True,
            "restrictfilenames": True, "windowsfilenames": True,
            "overwrites": False, "noplaylist": True,
            "format": _selector(quality),
            "merge_output_format": container,
            "outtmpl": str(temp_dir / "%(title).180B.%(ext)s"),
            "writesubtitles": bool(languages),
            "writeautomaticsub": bool(languages),
            "subtitleslangs": list(languages),
            "subtitlesformat": "srt/best",
            "embedsubtitles": bool(languages and _FFMPEG_AVAILABLE),
        }
        jar = _load_cookies()
        with tempfile.TemporaryDirectory(prefix="yt-cookie-") as cookie_temp:
            cookie_path = Path(cookie_temp) / "cookies.txt"
            if jar is not None:
                _write_cookie_file(jar, cookie_path)
                if cookie_path.stat().st_size > 32:
                    options["cookiefile"] = str(cookie_path)
            try:
                with yt_dlp.YoutubeDL(options) as ydl:
                    info = ydl.extract_info(url, download=True)
            except Exception:
                if jar is None:
                    raise
                logger.warning("Cookie-authenticated download failed; retrying anonymously.")
                options.pop("cookiefile", None)
                with yt_dlp.YoutubeDL(options) as ydl:
                    info = ydl.extract_info(url, download=True)
        if not isinstance(info, dict):
            raise RuntimeError("yt-dlp did not return completed download information.")
        candidates = [
            path for path in temp_dir.iterdir()
            if path.is_file() and path.suffix.lower() in {
                ".mp4", ".mkv", ".webm", ".ts", ".mov", ".flv", ".avi",
            } and not path.name.endswith(".part")
        ]
        if not candidates:
            raise RuntimeError("No playable video file was found after downloading.")
        media = max(candidates, key=lambda path: path.stat().st_size)
        actual_ext = media.suffix.lower().lstrip(".")
        if actual_ext != container and _FFMPEG_AVAILABLE:
            remuxed = temp_dir / f"remuxed.{container}"
            command = [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(media), "-map", "0", "-c", "copy", "-f", container, str(remuxed),
            ]
            try:
                subprocess.run(command, check=True, capture_output=True, text=True, timeout=1800)
                if remuxed.is_file() and remuxed.stat().st_size:
                    media = remuxed
                    actual_ext = container
            except (OSError, subprocess.SubprocessError) as exc:
                logger.warning("Remux failed; keeping original playable container (%s).", type(exc).__name__)
        title = str(info.get("title") or media.stem)
        stem = f"{prefix}{_safe_stem(title)}"
        final_path = _unique_path(folder, stem, actual_ext)
        shutil.move(str(media), str(final_path))
        subtitle_results: List[Dict[str, Any]] = []
        for subtitle in list(temp_dir.iterdir()):
            if not subtitle.is_file() or subtitle.suffix.lower() not in {".srt", ".vtt", ".ass"}:
                continue
            language = subtitle.stem.rsplit(".", 1)[-1]
            sub_target = final_path.with_name(f"{final_path.stem}.{language}{subtitle.suffix.lower()}")
            if sub_target.exists():
                sub_target = _unique_path(sub_target.parent, sub_target.stem, sub_target.suffix[1:])
            shutil.move(str(subtitle), str(sub_target))
            subtitle_results.append({
                "language": language, "path": sub_target.as_posix(),
                "embedded": bool(languages and _FFMPEG_AVAILABLE),
                "fallback_srt": sub_target.suffix.lower() == ".srt",
            })
        if not final_path.is_file() or final_path.stat().st_size == 0:
            raise RuntimeError("Downloaded file verification failed.")
        height = _video_height(info)
        return {
            "status": "success", "title": title, "path": final_path.as_posix(),
            "format": actual_ext, "requested_format": container,
            "quality": f"{height}p" if height else "unknown",
            "duration": info.get("duration"), "subtitles": subtitle_results,
        }


def _entry_url(entry: Dict[str, Any]) -> str:
    value = entry.get("webpage_url") or entry.get("url")
    if isinstance(value, str) and _valid_url(value):
        return value
    video_id = entry.get("id")
    if isinstance(video_id, str) and video_id:
        return f"https://www.youtube.com/watch?v={video_id}"
    raise ValueError("Playlist entry has no usable YouTube URL.")


def youtube_download(
    url: str,
    quality: str = "best",
    output_path: str = "",
    subtitle_language: str = "",
) -> Dict[str, Any]:
    """Download one video or automatically detected playlist."""

    try:
        if not _valid_url(url):
            raise ValueError(
                "A valid YouTube video or playlist URL is required."
            )

        _selector(quality)

        languages = [
            part.strip()
            for part in subtitle_language.split(",")
            if part.strip()
        ]

        destination = _destination(output_path)

        with _DOWNLOAD_LOCK:
            info = _extract(url)
            entries_value = info.get("entries")

            is_playlist = (
                isinstance(entries_value, (list, tuple))
                or info.get("_type") == "playlist"
            )

            if is_playlist:
                if not isinstance(entries_value, (list, tuple)):
                    raise RuntimeError(
                        "Playlist metadata was returned without entries."
                    )

                title = str(
                    info.get("title") or "YouTube_Playlist"
                )

                folder = destination / _safe_stem(title)
                folder.mkdir(parents=True, exist_ok=True)

                entries = list(entries_value)
                completed: List[Dict[str, Any]] = []
                failed: List[Dict[str, str]] = []

                for index, entry in enumerate(entries, start=1):
                    if not isinstance(entry, dict):
                        failed.append({
                            "index": str(index),
                            "title": f"Video {index}",
                            "error": "Invalid playlist entry metadata.",
                        })
                        continue

                    entry_title = str(
                        entry.get("title") or f"Video {index}"
                    )

                    try:
                        entry_url = _entry_url(entry)

                        result = _download_one(
                            entry_url,
                            folder,
                            quality,
                            "mp4",
                            languages,
                            prefix=f"{index:02d}_-_",
                        )

                        completed.append(result)

                    except Exception as exc:
                        logger.error(
                            "Playlist item %d failed: %s",
                            index,
                            exc,
                            exc_info=True,
                        )

                        failed.append({
                            "index": str(index),
                            "title": entry_title,
                            "error": str(exc),
                        })

                if not failed:
                    status = "success"
                elif completed:
                    status = "partial"
                else:
                    status = "error"

                _notify(
                    f"Playlist: {len(completed)}/"
                    f"{len(entries)} videos downloaded.",
                    "error" if status == "error" else "notify",
                )

                return {
                    "status": status,
                    "message": (
                        "Playlist completed."
                        if status == "success"
                        else (
                            "Playlist completed with some failures."
                            if status == "partial"
                            else "No playlist videos could be downloaded."
                        )
                    ),
                    "playlist": {
                        "title": title,
                        "total": len(entries),
                        "successful": len(completed),
                        "failed": len(failed),
                        "folder": folder.as_posix(),
                    },
                    "files": completed,
                    "failed_items": failed,
                }

            result = _download_one(
                url,
                destination,
                quality,
                "mp4",
                languages,
            )

            result["message"] = "Video downloaded successfully."

            _notify(f"Downloaded: {result['title']}")

            return result

    except Exception as exc:
        logger.error(
            "YouTube download failed: %s",
            exc,
            exc_info=True,
        )

        _notify(f"Download failed: {exc}", "error")

        return {
            "status": "error",
            "message": str(exc),
        }



def execute(**kwargs: Any) -> Dict[str, Any]:
    tool_name = str(kwargs.pop("tool_name", ""))
    if tool_name == "youtube_get_info":
        return youtube_get_info(**kwargs)
    if tool_name == "youtube_download":
        return youtube_download(**kwargs)
    return {"status": "error", "message": "Unknown YouTube Downloader tool."}


def run(**kwargs: Any) -> Dict[str, Any]:
    return execute(**kwargs)
