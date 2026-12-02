from __future__ import annotations
import inspect
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .itunes_metadata_fetcher import itunes_metadata_fetcher
from .logger import get_logger
from .metadata_struct import (
    Metadata_ITunes,
    Metadata_MP3,
    Metadata_SLM,
    Metadata_YouTube,
)
from .searxng import SearXNG
from .settings import get_settings
from .slm_work import SLM_work, detect_deterministic_drift, parse_input_hints
from .ytdlp import ytdlp

logger = get_logger(__name__)


def reveal_path_in_file_manager(target_path: Path | str) -> None:
    # Opens the system file manager and selects the target file on Windows, macOS, and Linux
    target: Path = Path(target_path).resolve()
    if sys.platform.startswith("win"):
        if target.is_file():
            subprocess.Popen(["explorer", "/select,", str(target)])
        else:
            os.startfile(str(target))
        return

    if sys.platform == "darwin":
        if target.is_file():
            subprocess.Popen(["open", "-R", str(target)])
        else:
            subprocess.Popen(["open", str(target)])
        return

    if target.is_file():
        file_uri: str = target.as_uri()
        dbus_uri: str = file_uri.replace(",", "%2C")
        if shutil.which("dbus-send"):
            try:
                res = subprocess.run(
                    [
                        "dbus-send",
                        "--session",
                        "--dest=org.freedesktop.FileManager1",
                        "--type=method_call",
                        "--print-reply",
                        "/org/freedesktop/FileManager1",
                        "org.freedesktop.FileManager1.ShowItems",
                        f"array:string:{dbus_uri}",
                        "string:",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                    check=False,
                )
                if res.returncode == 0:
                    return
            except Exception as exc:
                logger.debug(f"dbus-send ShowItems fallback triggered: {exc}")

        if shutil.which("gdbus"):
            try:
                escaped_uri: str = file_uri.replace("'", "%27")
                res = subprocess.run(
                    [
                        "gdbus",
                        "call",
                        "--session",
                        "--dest",
                        "org.freedesktop.FileManager1",
                        "--object-path",
                        "/org/freedesktop/FileManager1",
                        "--method",
                        "org.freedesktop.FileManager1.ShowItems",
                        f"['{escaped_uri}']",
                        "",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                    check=False,
                )
                if res.returncode == 0:
                    return
            except Exception as exc:
                logger.debug(f"gdbus ShowItems fallback triggered: {exc}")

        preferred_fm: str = ""
        if shutil.which("xdg-mime"):
            try:
                mime_res = subprocess.run(
                    ["xdg-mime", "query", "default", "inode/directory"],
                    capture_output=True,
                    text=True,
                    timeout=2,
                    check=False,
                )
                preferred_fm = (mime_res.stdout or "").strip().lower()
            except Exception:
                preferred_fm = ""

        fm_candidates = [
            ("dolphin", ["dolphin", "--select", str(target)]),
            ("nautilus", ["nautilus", "--select", str(target)]),
            ("nemo", ["nemo", str(target)]),
            ("caja", ["caja", "--select", str(target)]),
            ("pcmanfm-qt", ["pcmanfm-qt", str(target.parent)]),
            ("thunar", ["thunar", str(target.parent)]),
        ]
        if preferred_fm:
            fm_candidates.sort(key=lambda item: 0 if item[0] in preferred_fm else 1)

        for binary, cmd in fm_candidates:
            if shutil.which(binary):
                try:
                    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return
                except Exception:
                    continue

    folder: Path = target.parent if target.is_file() else target
    subprocess.Popen(["xdg-open", str(folder)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]+', "", name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned or "Untitled"


SUPPORTED_AUDIO_EXTENSIONS = {
    ".mp3",
    ".flac",
    ".wav",
    ".m4a",
    ".aac",
    ".ogg",
    ".opus",
    ".wma",
    ".aiff",
    ".aif",
    ".alac",
    ".mka",
    ".webm",
}


def convert_audio_to_mp3(source_path: Path | str, progress_callback=None) -> Path:
    # Converts a non-MP3 audio file to MP3 via ffmpeg, moves original to Trash, and replaces it
    src: Path = Path(source_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Audio file not found: {src}")
    if src.suffix.lower() == ".mp3":
        return src

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError("ffmpeg is not installed or not found on PATH.")

    try:
        from send2trash import send2trash
    except ImportError as exc:
        raise RuntimeError("Missing 'send2trash' library required to safely trash the original file.") from exc

    if progress_callback:
        progress_callback("Converting to MP3...")

    tmp_mp3: Path = src.with_name(f"{src.stem}.ethorax_tmp.mp3")
    target_mp3: Path = src.with_suffix(".mp3")

    cmd = [
        ffmpeg_bin,
        "-y",
        "-i",
        str(src),
        "-vn",
        "-codec:a",
        "libmp3lame",
        "-b:a",
        "320k",
        str(tmp_mp3),
    ]
    kwargs: dict = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.PIPE,
        "text": True,
    }
    if sys.platform.startswith("win"):
        kwargs["creationflags"] = 0x08000000

    res = subprocess.run(cmd, **kwargs)
    if res.returncode != 0 or not tmp_mp3.is_file():
        if tmp_mp3.exists():
            try:
                tmp_mp3.unlink()
            except Exception:
                pass
        err_tail = (res.stderr or "").strip().splitlines()[-1:] or ["ffmpeg conversion failed"]
        raise RuntimeError(f"FFmpeg conversion failed: {err_tail[0]}")

    # Move original non-MP3 file to system trash (non-destructive)
    send2trash(str(src))

    if target_mp3.exists():
        send2trash(str(target_mp3))

    tmp_mp3.replace(target_mp3)
    logger.info(f"Converted '{src.name}' -> '{target_mp3.name}' and moved original to Trash.")
    return target_mp3


YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
}


def normalize_youtube_url(raw_url: str) -> str:
    """
    Validates and normalizes YouTube / YouTube Music video URLs, including:
    - https://www.youtube.com/watch?v=xxxxxxxx (with or without extra query params)
    - https://youtube.com/watch?v=xxxxxxxx
    - https://m.youtube.com/watch?v=xxxxxxxx
    - https://music.youtube.com/watch?v=xxxxxxxx
    - https://youtu.be/xxxxxxxx
    - https://www.youtube.com/shorts/xxxxxxxx, /embed/xxxxxxxx, /live/xxxxxxxx
    """
    if not raw_url or not raw_url.strip():
        raise ValueError("URL is empty.")

    candidate = raw_url.strip()
    if not candidate.startswith(("http://", "https://")):
        candidate = f"https://{candidate}"

    parsed = urlparse(candidate)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or host not in YOUTUBE_HOSTS:
        raise ValueError("URL is invalid.")

    path = parsed.path or ""
    query = parse_qs(parsed.query)
    video_id = None

    if host in ("youtu.be", "www.youtu.be"):
        segments = [seg for seg in path.split("/") if seg]
        if segments:
            video_id = segments[0]
    else:
        if path == "/watch" or path.startswith("/watch/"):
            v_vals = query.get("v")
            if v_vals and v_vals[0].strip():
                video_id = v_vals[0].strip()
        else:
            segments = [seg for seg in path.split("/") if seg]
            if len(segments) >= 2 and segments[0] in ("shorts", "embed", "live", "v"):
                video_id = segments[1].strip()

    if not video_id or not re.fullmatch(r"[A-Za-z0-9_-]{6,}", video_id):
        raise ValueError("URL is invalid.")

    target_host = "music.youtube.com" if host == "music.youtube.com" else "www.youtube.com"
    return f"https://{target_host}/watch?v={video_id}"


def build_track_stem(artist: str | None, title: str | None, remix: str | None = None, fallback: str = "Untitled") -> str:
    artist_part = (artist or "").strip() or "Unknown Artist"
    title_part = (title or "").strip() or fallback
    remix_part = (remix or "").strip().strip("()[]{}").strip()
    stem = f"{artist_part} - {title_part}"
    if remix_part:
        title_low = title_part.lower()
        remix_low = remix_part.lower()
        if f"({remix_low})" not in title_low and f"[{remix_low}]" not in title_low:
            stem += f" ({remix_part})"
    return _sanitize_filename(stem)


def _existing_tags_summary(metadata: Metadata_MP3) -> str:
    parts: list[str] = []
    for attr, label in (
        ("artist", "Artist"),
        ("song_title", "Title"),
        ("album", "Album"),
        ("album_artist", "Album Artist"),
        ("year", "Year"),
        ("genre", "Genre"),
    ):
        val = getattr(metadata, attr, None)
        if val is not None and str(val).strip():
            parts.append(f"{label}={val}")
    return ", ".join(parts)


class download:
    def __init__(
        self,
        settings: dict | None = None,
        slm: SLM_work | None = None,
        searxng: SearXNG | None = None,
        progress_callback=None,
        metadata_callback=None,
    ) -> None:
        self.settings = settings if settings else get_settings()
        self.slm = slm if slm else SLM_work(settings=self.settings)
        self.searxng = searxng if searxng else SearXNG(settings=self.settings)
        self.progress_callback = progress_callback
        self.metadata_callback = metadata_callback
        self.download_folder: Path = Path(self.settings["app"]["download_folder"]).resolve()

    def _notify(self, message: str) -> None:
        if self.progress_callback:
            self.progress_callback(message)

    def _emit_metadata(self, metadata: Metadata_MP3) -> None:
        if self.metadata_callback:
            self.metadata_callback(metadata.clone())

    def _run_react_slm_with_revalidation(
        self,
        metadata: Metadata_MP3,
        seed_input: str,
        missing_text_tags: list[str],
        uploader: str = "",
        initial_query: str = "",
    ) -> Metadata_SLM:
        # Runs a 2-step ReAct search/extraction loop followed by post-extraction input-to-output revalidation
        slm_ready = bool(self.slm and self.slm.is_ready)
        searx_ready = bool(self.searxng and self.searxng.enabled and self.searxng.is_ready)
        if not slm_ready or not seed_input.strip():
            return Metadata_SLM()

        existing_summary = _existing_tags_summary(metadata)
        hints = parse_input_hints(seed_input, uploader=uploader)
        exp_artist = (metadata.artist or hints["artist"] or "").strip()
        exp_title = (metadata.song_title or hints["title"] or "").strip()
        active_query = (initial_query or hints["clean_query"] or seed_input).strip()
        collected_results: list[dict[str, str]] = []
        seen_urls: set[str] = set()

        def _merge_results(items: list[dict[str, str]]) -> None:
            for item in items:
                u = str(item.get("url") or "").strip()
                if u and u in seen_urls:
                    continue
                if u:
                    seen_urls.add(u)
                collected_results.append(item)

        best_candidate = Metadata_SLM()
        for step_idx in range(2):
            self._notify("ReAct Search + AI..." if searx_ready else f"ReAct AI ({step_idx + 1}/2)...")
            if searx_ready and active_query:
                step_results = self.searxng.search_metadata(
                    active_query,
                    expected_artist=exp_artist,
                    expected_title=exp_title,
                )
                _merge_results(step_results)

            context_str = self.searxng.format_context(collected_results[:8]) if collected_results else ""
            cand = self.slm.get_clean_metadata(
                seed_input,
                search_context=context_str,
                missing_fields=missing_text_tags,
                uploader=uploader,
            )

            # Immediately drop drifted extraction before allowing it to drive follow-up queries
            cand_drift, cand_drift_reason = detect_deterministic_drift(
                source_input=seed_input,
                candidate_artists=cand.artist,
                candidate_title=cand.song_name,
                uploader=uploader,
            )
            if cand_drift:
                logger.warning(f"[ReAct Guard] Step {step_idx + 1} drifted for '{seed_input}': {cand_drift_reason}")
                cand = self.slm.get_clean_metadata(
                    seed_input,
                    search_context="",
                    missing_fields=missing_text_tags,
                    uploader=uploader,
                )

            if cand.confidence >= best_candidate.confidence or (cand.artist and cand.song_name):
                best_candidate = cand

            if cand.artist and cand.song_name and cand.confidence >= 0.7:
                break

            next_parts = []
            if exp_artist:
                next_parts.append(exp_artist)
            elif cand.artist:
                next_parts.append(cand.artist[0] if isinstance(cand.artist, list) else str(cand.artist))
            if exp_title:
                next_parts.append(exp_title)
            elif cand.song_name:
                next_parts.append(str(cand.song_name))
            refined_q = " - ".join(next_parts).strip() if len(next_parts) == 2 else " ".join(next_parts).strip()
            if refined_q and refined_q.lower() != active_query.lower():
                active_query = refined_q
            else:
                break

        # Post-extraction ReAct revalidation: verify input-to-output satisfaction and detect music drift
        critique_notes = ""
        final_candidate = best_candidate
        for audit_idx in range(2):
            if not (final_candidate.artist or final_candidate.song_name or final_candidate.album):
                break
            self._notify("Revalidating meta...")
            context_str = self.searxng.format_context(collected_results[:8]) if collected_results else ""
            audit = self.slm.revalidate_metadata(
                source_input=seed_input,
                candidate=final_candidate,
                search_context=context_str,
                uploader=uploader,
                existing_tags=existing_summary,
                critique_notes=critique_notes,
            )
            final_candidate = audit["metadata"]
            if audit["has_music_drift"]:
                logger.warning(
                    f"[ReAct Guard] Music drift detected for '{seed_input}': {audit['drift_reason']}. "
                    "Quarantining drifted SLM fields."
                )
                quarantined = Metadata_SLM()
                quarantined.confidence = 0.0
                return quarantined

            if audit["is_satisfied"]:
                logger.info(f"[ReAct Guard] Input-to-output revalidation satisfied for '{seed_input}'.")
                return final_candidate

            critique_notes = audit.get("drift_reason") or "Incomplete or unverified metadata; refine carefully."
            followup_q = audit.get("followup_query") or ""
            if audit_idx == 0 and searx_ready and followup_q:
                self._notify("ReAct Follow-up...")
                extra_res = self.searxng.search_metadata_targeted(
                    [followup_q],
                    fetch_top_authoritative=True,
                    expected_artist=exp_artist,
                    expected_title=exp_title,
                )
                _merge_results(extra_res)
                context_str = self.searxng.format_context(collected_results[:8])
                final_candidate = self.slm.get_clean_metadata(
                    seed_input,
                    search_context=context_str,
                    missing_fields=missing_text_tags,
                    uploader=uploader,
                )
            else:
                break

        # Final deterministic guard before returning
        final_drift, final_drift_reason = detect_deterministic_drift(
            source_input=seed_input,
            candidate_artists=final_candidate.artist,
            candidate_title=final_candidate.song_name,
            uploader=uploader,
        )
        if final_drift:
            logger.warning(f"[ReAct Guard] Final drift quarantine for '{seed_input}': {final_drift_reason}")
            quarantined = Metadata_SLM()
            quarantined.confidence = 0.0
            return quarantined

        return final_candidate

    def download(self, url: str) -> Metadata_MP3:
        """
        Download MP3 from YouTube URL and complete metadata incrementally:
        1. YouTube itself (no AI)
        2. SearXNG + SLM (phi4-mini via Ollama, keep_alive 5m; distinguishes artist vs reuploader vs remixer)
        3. iTunes Search API (no AI)
        4. SearXNG image search if thumbnail is still absent
        Stops early as soon as all core tags are present.
        """
        PIPELINE = f"{self.__class__.__name__}.{inspect.currentframe().f_code.co_name}"

        url = normalize_youtube_url(url)

        # Step 1: Download audio + extract native YouTube metadata (no AI)
        try:
            os.makedirs(self.download_folder, exist_ok=True)
            logger.info(f"Downloading from URL: {url}")
            metadata_yt = ytdlp(url, progress_callback=self.progress_callback, settings=self.settings)
            logger.info("Download completed successfully. " + Path(metadata_yt.file_path).stem)
        except Exception as e:
            self._notify("Failed")
            logger.error(f"An error occurred during download: {e}")
            raise

        metadata = Metadata_MP3()
        metadata_slm = Metadata_SLM()

        # Apply Step 1 (YouTube native structured tags first; raw uploader/title fallbacks reserved for after Steps 2-3)
        metadata_yt.merge_to_mp3_metadata(
            metadata,
            include_fallback_fields=False,
            overwrite=False,
            source_label="YouTube",
        )
        metadata.preload_artwork_bytes()
        self._emit_metadata(metadata)
        missing_after_yt = metadata.get_missing_core_tags(include_artwork=True)
        logger.info(f"Step 1 (YouTube) completed. Missing core tags: {missing_after_yt or 'None'}")

        # Step 2: SearXNG + SLM (Ollama phi4-mini, keep_alive 5m) - only if core text tags are still missing
        if not metadata.has_all_core_tags(include_artwork=False):
            missing_text_tags = metadata.get_missing_core_tags(include_artwork=False)
            slm_ready = bool(self.slm and self.slm.is_ready)
            searx_ready = bool(self.searxng and self.searxng.enabled and self.searxng.is_ready)

            if slm_ready:
                try:
                    self._notify("SearXNG + AI..." if searx_ready else "Running AI...")
                    logger.info(f"Step 2: Completing missing tags {missing_text_tags} via {'SearXNG + Ollama' if searx_ready else 'Ollama'}.")
                    start_time = time.time()

                    query_parts = []
                    if metadata.artist:
                        query_parts.append(metadata.artist)
                    if metadata.song_title:
                        query_parts.append(metadata.song_title)
                    search_query = " - ".join(query_parts) if query_parts else (metadata_yt.title or "")
                    slm_input = metadata_yt.title or search_query

                    metadata_slm = self._run_react_slm_with_revalidation(
                        metadata=metadata,
                        seed_input=slm_input,
                        missing_text_tags=missing_text_tags,
                        uploader=metadata_yt.uploader or "",
                        initial_query=search_query,
                    )
                    slm_source = "SearXNG + Ollama" if searx_ready else "Ollama"

                    if (not metadata_slm.artist or not metadata_slm.song_name) and metadata_yt.uploader:
                        alt_input = f"{metadata_yt.uploader} - {metadata_yt.title}"
                        if alt_input != slm_input:
                            metadata_slm_alt = self._run_react_slm_with_revalidation(
                                metadata=metadata,
                                seed_input=alt_input,
                                missing_text_tags=missing_text_tags,
                                uploader=metadata_yt.uploader or "",
                                initial_query=alt_input,
                            )
                            if metadata_slm_alt.confidence > metadata_slm.confidence:
                                metadata_slm = metadata_slm_alt

                    metadata_slm.merge_to_mp3_metadata(
                        metadata,
                        required_confidence=0.5,
                        overwrite=False,
                        source_label=slm_source,
                    )
                    self._emit_metadata(metadata)
                    end_time = time.time()
                    logger.info(f"Step 2 (SearXNG + SLM) took {end_time - start_time:.2f}s. "
                        f"Output: {metadata_slm}. "
                        f"Remaining missing: {metadata.get_missing_core_tags(include_artwork=True) or 'None'}")
                except Exception as e:
                    logger.error(f"An error occurred during Step 2 (SearXNG + SLM): {e}")
            else:
                logger.info("Skipping Step 2 (SearXNG + SLM) because Ollama is offline.")
        else:
            logger.info("All core text tags complete after Step 1 (YouTube). Skipping Step 2.")

        # Step 3: iTunes Search API (no AI) - only if any core tag or artwork is still missing
        if not metadata.has_all_core_tags(include_artwork=True):
            try:
                self._notify("Fetch iTunes...")
                logger.info("Step 3: Fetching missing metadata from iTunes.")
                start_time = time.time()

                yt_hints = parse_input_hints(metadata_yt.title or "", uploader=metadata_yt.uploader or "")
                exp_artist = (metadata.artist or yt_hints["artist"] or "").strip()
                exp_title = (metadata.song_title or yt_hints["title"] or "").strip()

                itunes_queries: list[str] = []
                if exp_artist and exp_title:
                    itunes_queries.append(f"{exp_artist} {exp_title}")
                if yt_hints["clean_query"] and yt_hints["clean_query"] not in itunes_queries:
                    itunes_queries.append(yt_hints["clean_query"])
                if metadata_yt.uploader and exp_title and not exp_artist:
                    combo = f"{metadata_yt.uploader} {exp_title}"
                    if combo not in itunes_queries and metadata_yt.uploader.lower() not in exp_title.lower():
                        itunes_queries.append(combo)

                metadata_itunes = Metadata_ITunes()
                for query in itunes_queries:
                    if not query:
                        continue
                    try:
                        metadata_itunes = itunes_metadata_fetcher(
                            query,
                            expected_artist=exp_artist or None,
                            expected_title=exp_title or None,
                        )
                        break
                    except Exception:
                        continue

                metadata_itunes.merge_to_mp3_metadata(metadata, overwrite=False, source_label="iTunes")
                metadata.preload_artwork_bytes()
                self._emit_metadata(metadata)
                end_time = time.time()
                logger.info(f"Step 3 (iTunes) took {end_time - start_time:.2f}s. "
                    f"Remaining missing: {metadata.get_missing_core_tags(include_artwork=True) or 'None'}")
            except Exception as e:
                logger.warning(f"An error occurred during iTunes metadata fetch: {e}")
        else:
            logger.info("All core tags and artwork complete before Step 3. Skipping iTunes.")

        # Apply clean deterministic parsed hints from YouTube title before raw YouTube fallbacks
        yt_fallback_hints = parse_input_hints(metadata_yt.title or "", uploader=metadata_yt.uploader or "")
        if yt_fallback_hints["artist"]:
            metadata.set_field("artist", yt_fallback_hints["artist"], "YouTube (Parsed)", overwrite=False)
        if yt_fallback_hints["title"]:
            metadata.set_field("song_title", yt_fallback_hints["title"], "YouTube (Parsed)", overwrite=False)
        if yt_fallback_hints["remix"]:
            metadata.set_field("remix", yt_fallback_hints["remix"], "YouTube (Parsed)", overwrite=False)

        # Apply YouTube raw fallbacks ONLY for basic fields still missing after Steps 1-3
        metadata_yt.merge_to_mp3_metadata(
            metadata,
            include_fallback_fields=True,
            overwrite=False,
            source_label="YouTube",
        )
        self._emit_metadata(metadata)

        # Step 4: If thumbnail/artwork is still absent, use SearXNG image search (only if SearXNG is online)
        if not metadata.has_artwork():
            if self.searxng and self.searxng.enabled and self.searxng.is_ready:
                self._notify("Fetch cover...")
                logger.info("Step 4: Thumbnail absent. Searching image via SearXNG.")
                thumb_query = " ".join(
                    p for p in [metadata.artist, metadata.song_title, metadata.album] if p
                ).strip() or (metadata_yt.title or "")
                found_thumb = self.searxng.search_thumbnail(thumb_query)
                if found_thumb:
                    metadata.artwork_url = found_thumb
                    metadata.artwork_bytes = None
                    metadata.field_sources["artwork_url"] = "SearXNG Image"
                    metadata.preload_artwork_bytes()
                    self._emit_metadata(metadata)
                    logger.info(f"Step 4: Found thumbnail URL via SearXNG: {found_thumb}")
                else:
                    logger.warning("Step 4: No thumbnail found via SearXNG image search.")
            else:
                logger.info("Step 4: Thumbnail absent, skipping SearXNG image search (offline/disabled).")
        else:
            logger.info("Thumbnail already present. Skipping Step 4 (SearXNG image search).")

        # Embed final metadata
        self._notify("Embedding...")
        logger.info(f"Embedding metadata: {metadata}")
        try:
            metadata.embed_metadata(metadata.mp3_path)
        except Exception as e:
            logger.error(f"An error occurred during embedding metadata: {e}")

        # Rename MP3 file cleanly: "<artist> - <title> (<remixer>).mp3"
        try:
            new_stem = build_track_stem(
                artist=metadata.artist or metadata_yt.get_artist(),
                title=metadata.song_title or metadata_yt.title,
                remix=metadata.remix or metadata_slm.remix,
                fallback=Path(metadata.mp3_path).stem,
            )
            new_music_path = self.download_folder / f"{new_stem}.mp3"

            current_path = Path(metadata.mp3_path)
            if current_path.resolve() != new_music_path.resolve():
                if new_music_path.exists():
                    counter = 2
                    while (self.download_folder / f"{new_stem} ({counter}).mp3").exists():
                        counter += 1
                    new_music_path = self.download_folder / f"{new_stem} ({counter}).mp3"
                os.rename(current_path, new_music_path)
                metadata.mp3_path = str(new_music_path)
            else:
                metadata.mp3_path = str(current_path)

            logger.info(f"Filename cleaned: {Path(metadata.mp3_path).stem}")
        except Exception as e:
            logger.error(f"An error occurred during filename cleaning: {e}")

        # Clean up local downloaded thumbnail file (artwork_bytes stays cached for GUI preview/re-editing)
        metadata_yt.clean_up_local_thumbnail()

        self._emit_metadata(metadata)
        self._notify("Done")
        logger.info("Download completed successfully. " + str(Path(metadata.mp3_path).absolute()))
        return metadata

    def tag_local_mp3(
        self,
        mp3_path: Path | str,
        convert_if_needed: bool = False,
        drop_existing_metadata: bool = False,
    ) -> Metadata_MP3:
        # Auto-searches and embeds media tags for a local MP3 file using its filename via SearXNG + SLM + iTunes
        target_path: Path = Path(mp3_path).resolve()
        if not target_path.is_file():
            raise FileNotFoundError(f"File not found: {target_path}")

        if target_path.suffix.lower() != ".mp3":
            if not convert_if_needed:
                raise ValueError(f"File is not an MP3: {target_path.name}")
            target_path = convert_audio_to_mp3(target_path, progress_callback=self.progress_callback)

        filename_stem: str = target_path.stem.strip()
        if drop_existing_metadata:
            metadata = Metadata_MP3()
            metadata.mp3_path = str(target_path)
        else:
            metadata = Metadata_MP3.from_mp3_file(target_path)
        self._emit_metadata(metadata)

        # Step 1: Initial search by filename with SearXNG + Ollama SLM
        if not metadata.has_all_core_tags(include_artwork=False):
            missing_text_tags = metadata.get_missing_core_tags(include_artwork=False)
            slm_ready = bool(self.slm and self.slm.is_ready)
            searx_ready = bool(self.searxng and self.searxng.enabled and self.searxng.is_ready)

            if slm_ready:
                try:
                    slm_source = "SearXNG + Ollama" if searx_ready else "Ollama"
                    metadata_slm = self._run_react_slm_with_revalidation(
                        metadata=metadata,
                        seed_input=filename_stem,
                        missing_text_tags=missing_text_tags,
                        uploader="",
                        initial_query=filename_stem,
                    )
                    metadata_slm.merge_to_mp3_metadata(
                        metadata,
                        required_confidence=0.5,
                        overwrite=False,
                        source_label=slm_source,
                    )
                    self._emit_metadata(metadata)
                except Exception as exc:
                    logger.error(f"Local MP3 SearXNG + SLM step failed for '{filename_stem}': {exc}")

        # Anchor clean deterministic filename hints if SLM drifted/offline so iTunes & final tags stay grounded
        local_hints = parse_input_hints(filename_stem)
        if local_hints["artist"]:
            metadata.set_field("artist", local_hints["artist"], "Filename", overwrite=False)
            metadata.set_field("album_artist", local_hints["artist"], "Filename", overwrite=False)
        if local_hints["title"]:
            metadata.set_field("song_title", local_hints["title"], "Filename", overwrite=False)
        if local_hints["remix"]:
            metadata.set_field("remix", local_hints["remix"], "Filename", overwrite=False)
        self._emit_metadata(metadata)

        # Step 2: iTunes Search API fallback for missing core tags or artwork (strictly verified against artist/title)
        if not metadata.has_all_core_tags(include_artwork=True):
            try:
                self._notify("Fetch iTunes...")
                exp_artist = (metadata.artist or local_hints["artist"] or "").strip()
                exp_title = (metadata.song_title or local_hints["title"] or "").strip()

                itunes_queries: list[str] = []
                if exp_artist and exp_title:
                    itunes_queries.append(f"{exp_artist} {exp_title}")
                if local_hints["clean_query"] and local_hints["clean_query"] not in itunes_queries:
                    itunes_queries.append(local_hints["clean_query"])

                metadata_itunes = Metadata_ITunes()
                for query in itunes_queries:
                    try:
                        metadata_itunes = itunes_metadata_fetcher(
                            query,
                            expected_artist=exp_artist or None,
                            expected_title=exp_title or None,
                        )
                        break
                    except Exception:
                        continue

                metadata_itunes.merge_to_mp3_metadata(metadata, overwrite=False, source_label="iTunes")
                metadata.preload_artwork_bytes()
                self._emit_metadata(metadata)
            except Exception as exc:
                logger.warning(f"Local MP3 iTunes fetch failed for '{filename_stem}': {exc}")

        # Step 3: SearXNG image search if cover artwork is still missing
        if not metadata.has_artwork():
            if self.searxng and self.searxng.enabled and self.searxng.is_ready:
                self._notify("Fetch cover...")
                thumb_query = " ".join(
                    p for p in [metadata.artist, metadata.song_title, metadata.album] if p
                ).strip() or filename_stem
                found_thumb = self.searxng.search_thumbnail(thumb_query)
                if found_thumb:
                    metadata.artwork_url = found_thumb
                    metadata.artwork_bytes = None
                    metadata.field_sources["artwork_url"] = "SearXNG Image"
                    metadata.preload_artwork_bytes()
                    self._emit_metadata(metadata)

        # Step 4: Embed final metadata into the MP3 file (clear_empty only clears managed fields, preserving ratings/other frames)
        self._notify("Embedding...")
        metadata.mp3_path = str(target_path)
        metadata.embed_metadata(target_path, clear_empty=drop_existing_metadata)

        # Step 5: Rename MP3 cleanly as soon as tagging completes
        try:
            if metadata.artist or metadata.song_title:
                new_stem = build_track_stem(
                    artist=metadata.artist,
                    title=metadata.song_title,
                    remix=metadata.remix,
                    fallback=target_path.stem,
                )
                folder = target_path.parent
                new_path = folder / f"{new_stem}.mp3"
                if target_path.resolve() != new_path.resolve():
                    if new_path.exists():
                        counter = 2
                        while (folder / f"{new_stem} ({counter}).mp3").exists():
                            counter += 1
                        new_path = folder / f"{new_stem} ({counter}).mp3"
                    os.rename(target_path, new_path)
                    target_path = new_path
                    metadata.mp3_path = str(target_path)
        except Exception as exc:
            logger.warning(f"Local MP3 tagged, but rename failed: {exc}")

        self._emit_metadata(metadata)
        self._notify("Done")
        logger.info(f"Local MP3 auto-tagging completed: {target_path}")
        return metadata

