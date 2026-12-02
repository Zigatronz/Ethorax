from __future__ import annotations
import json
import os
import plistlib
import random
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse
from core.dependencies import notify_missing_dependency
from core.extension_manager import get_userdata_path
from core.logger import logger
from core.ui.settings.config_store import get_os_username


AUDIO_EXTENSIONS = {".mp3", ".flac", ".m4a", ".ogg", ".opus", ".wav", ".wma", ".aac"}
VALID_CONFLICT_POLICIES = ("overwrite", "ask", "skip")

MUSICBEE_FIELD_CODES: Dict[str, str] = {
    "14": "FilePlayCount",
    "16": "Rating",
    "20": "Year",
    "30": "Artist",
    "32": "Album",
    "53": "Genre",
    "65": "Title",
}


def _import_mutagen_file() -> Any:
    try:
        from mutagen import File as MutagenFile

        return MutagenFile
    except ImportError:
        notify_missing_dependency("mutagen", "MusicBee & xAutoPF Playlists")
        return None


def get_default_itunes_xml_path() -> str:
    if sys.platform == "win32":
        username: str = get_os_username()
        return str(Path("C:/Users") / username / "Music" / "MusicBee" / "iTunes Music Library.xml")
    return str(Path.home() / "Music" / "MusicBee" / "iTunes Music Library.xml")


def get_config_file_path() -> Path:
    storage_dir: Path = get_userdata_path("musicbee_playlists")
    return storage_dir / "config.json"


def load_extension_config() -> Dict[str, Any]:
    defaults: Dict[str, Any] = {
        "itunes_xml_path": get_default_itunes_xml_path(),
        "playlists_folder": "",
        "music_root_folder": "",
        "export_m3u_folder": "",
        "conflict_policy": "ask",
        "watch_debounce_sec": 2.0,
    }
    cfg_path: Path = get_config_file_path()
    if not cfg_path.is_file():
        return defaults
    try:
        raw_data: Any = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(raw_data, dict):
            return defaults
        merged: Dict[str, Any] = dict(defaults)
        for key in ("itunes_xml_path", "playlists_folder", "music_root_folder", "export_m3u_folder"):
            val: Any = raw_data.get(key)
            if isinstance(val, str):
                merged[key] = val.strip()
        if not merged["itunes_xml_path"]:
            merged["itunes_xml_path"] = defaults["itunes_xml_path"]

        policy_val: str = str(raw_data.get("conflict_policy", "ask")).strip().lower()
        merged["conflict_policy"] = policy_val if policy_val in VALID_CONFLICT_POLICIES else "ask"

        try:
            debounce_val: float = float(raw_data.get("watch_debounce_sec", 2.0))
            merged["watch_debounce_sec"] = max(0.5, min(60.0, debounce_val))
        except (ValueError, TypeError):
            merged["watch_debounce_sec"] = 2.0
        return merged
    except Exception as exc:
        logger.warning(f"[musicbee_playlists] Failed to read config.json: {exc}")
        return defaults


def save_extension_config(config: Dict[str, Any]) -> bool:
    cfg_path: Path = get_config_file_path()
    tmp_path: Path = cfg_path.with_suffix(".json.tmp")
    policy: str = str(config.get("conflict_policy", "ask")).strip().lower()
    if policy not in VALID_CONFLICT_POLICIES:
        policy = "ask"
    try:
        debounce_sec: float = max(0.5, min(60.0, float(config.get("watch_debounce_sec", 2.0))))
    except (ValueError, TypeError):
        debounce_sec = 2.0

    payload: Dict[str, Any] = {
        "itunes_xml_path": str(config.get("itunes_xml_path", "")).strip() or get_default_itunes_xml_path(),
        "playlists_folder": str(config.get("playlists_folder", "")).strip(),
        "music_root_folder": str(config.get("music_root_folder", "")).strip(),
        "export_m3u_folder": str(config.get("export_m3u_folder", "")).strip(),
        "conflict_policy": policy,
        "watch_debounce_sec": round(debounce_sec, 2),
    }
    try:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.write_text(json.dumps(payload, indent=4, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp_path.replace(cfg_path)
        return True
    except Exception as exc:
        logger.error(f"[musicbee_playlists] Failed to save config.json: {exc}")
        return False


def _file_url_to_path(location: str) -> str:
    if not location:
        return ""
    if location.startswith("file://"):
        parsed = urlparse(location)
        raw_path: str = unquote(parsed.path)
        if os.name == "nt" and re.match(r"^/[A-Za-z]:/", raw_path):
            raw_path = raw_path[1:]
        return str(Path(raw_path).resolve())
    return str(Path(location).resolve())


def _clean_xml_for_plist(xml_text: str) -> str:
    cleaned: str = re.sub(
        r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]",
        "",
        xml_text,
    )
    cleaned = re.sub(
        r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)",
        "&amp;",
        cleaned,
    )
    return cleaned


def _parse_relative_time_cutoff(value: str) -> datetime:
    match = re.match(r"^(\d+)\s*([dwmy])$", value.strip().lower())
    now: datetime = datetime.now()
    if not match:
        return now
    amount: int = int(match.group(1))
    unit: str = match.group(2)
    if unit == "d":
        return now - timedelta(days=amount)
    if unit == "w":
        return now - timedelta(weeks=amount)
    if unit == "m":
        return now - timedelta(days=amount * 30)
    if unit == "y":
        return now - timedelta(days=amount * 365)
    return now


def _load_tracks_from_xml(
    xml_path: Path,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> List[Dict[str, Any]]:
    size_mb: float = xml_path.stat().st_size / (1024 * 1024)
    if progress_cb is not None:
        progress_cb(f"Reading {xml_path.name} ({size_mb:.2f} MB)...")
    xml_text: str = xml_path.read_text(encoding="utf-8", errors="replace")

    sanitized_xml: str = re.sub(
        r"<integer>\s*(-?\d+)\.\d+\s*</integer>",
        r"<integer>\1</integer>",
        xml_text,
    )
    sanitized_xml = _clean_xml_for_plist(sanitized_xml)
    plist_data: Dict[str, Any] = plistlib.loads(sanitized_xml.encode("utf-8"))
    tracks_dict: Dict[str, Any] = dict(plist_data.get("Tracks", {}) or {})

    tracks: List[Dict[str, Any]] = []
    for item in tracks_dict.values():
        if not isinstance(item, dict):
            continue
        loc: str = _file_url_to_path(str(item.get("Location", "")))
        if not loc:
            continue

        rating_raw: Any = item.get("Rating")
        rating_norm: Optional[int] = None
        if rating_raw is not None:
            try:
                rating_val: float = float(rating_raw)
                rating_norm = int(round(rating_val)) if rating_val > 1 else int(round(rating_val * 100))
                if rating_norm <= 0:
                    rating_norm = None
            except (ValueError, TypeError):
                rating_norm = None

        date_added: Any = item.get("Date Added")
        if not isinstance(date_added, datetime):
            date_added = None

        total_time_ms: Any = item.get("Total Time", 0)
        try:
            duration_sec: float = float(total_time_ms) / 1000.0
        except (ValueError, TypeError):
            duration_sec = 0.0

        year_val: Any = item.get("Year")
        try:
            year_int: Optional[int] = int(float(year_val)) if year_val is not None else None
        except (ValueError, TypeError):
            year_int = None

        play_count_val: Any = item.get("Play Count", 0)
        try:
            play_count_int: int = int(float(play_count_val))
        except (ValueError, TypeError):
            play_count_int = 0

        tracks.append(
            {
                "Path": loc,
                "Year": year_int,
                "Rating": rating_norm,
                "FileDuration": duration_sec,
                "FilePlayCount": play_count_int,
                "AlbumDateAdded": date_added,
                "Artist": str(item.get("Artist", "")),
                "Album": str(item.get("Album", "")),
                "Title": str(item.get("Name", Path(loc).stem)),
                "Genre": str(item.get("Genre", "")),
            }
        )

    if progress_cb is not None:
        progress_cb(f"Loaded {len(tracks)} track(s) from XML library.")
    return tracks


def _extract_rating_0_to_100(raw_audio: Any) -> Optional[int]:
    if raw_audio is None or not raw_audio.tags:
        return None
    for key, frame in raw_audio.tags.items():
        if str(key).startswith("POPM"):
            popm_val: int = int(getattr(frame, "rating", 0))
            if popm_val <= 0:
                return None
            return int(round((popm_val / 255.0) * 100))
    return None


def _extract_play_count(raw_audio: Any) -> int:
    if raw_audio is None or not raw_audio.tags:
        return 0
    if "PCNT" in raw_audio.tags:
        return int(getattr(raw_audio.tags["PCNT"], "count", 0))
    for key, frame in raw_audio.tags.items():
        if str(key).startswith("POPM"):
            return int(getattr(frame, "count", 0))
    return 0


def _load_tracks_from_folder(
    music_root: Path,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> List[Dict[str, Any]]:
    mutagen_file = _import_mutagen_file()
    audio_files: List[Path] = []
    for dirpath, _, filenames in os.walk(music_root):
        for fname in filenames:
            fpath: Path = Path(dirpath) / fname
            if fpath.suffix.lower() in AUDIO_EXTENSIONS:
                audio_files.append(fpath)

    if progress_cb is not None:
        progress_cb(f"Scanning {len(audio_files)} audio file(s) in {music_root}...")

    tracks: List[Dict[str, Any]] = []
    for fpath in audio_files:
        stat = fpath.stat()
        date_added: datetime = datetime.fromtimestamp(min(stat.st_ctime, stat.st_mtime))
        track: Dict[str, Any] = {
            "Path": str(fpath.resolve()),
            "Year": None,
            "Rating": None,
            "FileDuration": 0.0,
            "FilePlayCount": 0,
            "AlbumDateAdded": date_added,
            "Artist": "",
            "Album": "",
            "Title": fpath.stem,
            "Genre": "",
        }
        if mutagen_file is not None:
            try:
                raw_audio = mutagen_file(fpath, easy=False)
                easy_audio = mutagen_file(fpath, easy=True)
                if raw_audio is not None and getattr(raw_audio, "info", None):
                    track["FileDuration"] = float(getattr(raw_audio.info, "length", 0.0))
                track["Rating"] = _extract_rating_0_to_100(raw_audio)
                track["FilePlayCount"] = _extract_play_count(raw_audio)
                if easy_audio is not None and easy_audio.tags:
                    tags = easy_audio.tags
                    track["Artist"] = tags.get("artist", [""])[0]
                    track["Album"] = tags.get("album", [""])[0]
                    track["Title"] = tags.get("title", [fpath.stem])[0]
                    track["Genre"] = tags.get("genre", [""])[0]
                    raw_date: str = str(tags.get("date", [""])[0])
                    year_match = re.search(r"\b(19\d{2}|20\d{2})\b", raw_date)
                    if year_match:
                        track["Year"] = int(year_match.group(1))
            except Exception as exc:
                logger.debug(f"[musicbee_playlists] Tag read skipped for {fpath.name}: {exc}")
        tracks.append(track)

    return tracks


def _evaluate_condition(cond_elem: ET.Element, track: Dict[str, Any]) -> bool:
    field: str = cond_elem.attrib.get("Field", "")
    comparison: str = cond_elem.attrib.get("Comparison", "")
    val: str = cond_elem.attrib.get("Value", "")
    val1: str = cond_elem.attrib.get("Value1", "")
    val2: str = cond_elem.attrib.get("Value2", "")
    track_val: Any = track.get(field)

    if comparison == "IsNull":
        return track_val is None or track_val == ""
    if track_val is None:
        return False
    if comparison == "InTheLast":
        if isinstance(track_val, datetime):
            return track_val >= _parse_relative_time_cutoff(val)
        return False
    if comparison == "InRange":
        try:
            num_val: float = float(track_val)
            return float(val1) <= num_val <= float(val2)
        except (ValueError, TypeError):
            return False
    if comparison == "GreaterThan":
        try:
            return float(track_val) > float(val)
        except (ValueError, TypeError):
            return False
    if comparison == "LessThan":
        try:
            return float(track_val) < float(val)
        except (ValueError, TypeError):
            return False
    if comparison == "Is":
        return str(track_val).strip().lower() == val.strip().lower()
    if comparison == "IsNot":
        return str(track_val).strip().lower() != val.strip().lower()
    if comparison == "Contains":
        return val.strip().lower() in str(track_val).strip().lower()
    return False


def _evaluate_conditions_group(group_elem: ET.Element, track: Dict[str, Any]) -> bool:
    combine_method: str = group_elem.attrib.get("CombineMethod", "All").lower()
    results: List[bool] = []
    for child in group_elem:
        if child.tag == "Condition":
            results.append(_evaluate_condition(child, track))
        elif child.tag == "Conditions":
            results.append(_evaluate_conditions_group(child, track))
    if not results:
        return True
    if combine_method == "any":
        return any(results)
    return all(results)


def _extract_track_metadata(audio_path: Path, mutagen_file: Any) -> Tuple[int, str, str, str, str]:
    duration_ms: int = 0
    title: str = audio_path.stem
    album: str = ""
    artist: str = ""
    genre: str = ""
    if not audio_path.is_file() or mutagen_file is None:
        return duration_ms, title, album, artist, genre
    try:
        audio = mutagen_file(audio_path, easy=True)
        if audio is not None:
            if getattr(audio, "info", None) and getattr(audio.info, "length", None):
                duration_ms = int(round(audio.info.length * 1000))
            tags = audio.tags or {}
            title = tags.get("title", [title])[0]
            album = tags.get("album", [""])[0]
            artist = tags.get("artist", [""])[0]
            genre = tags.get("genre", [""])[0]
    except Exception as exc:
        logger.debug(f"[musicbee_playlists] Metadata extract skipped for {audio_path.name}: {exc}")
    return duration_ms, title, album, artist, genre


def _to_musicbee_relative_unix_path(track_path: Path, playlist_dir: Path) -> str:
    try:
        rel: str = os.path.relpath(track_path.resolve(), start=playlist_dir.resolve())
    except ValueError:
        return track_path.as_posix()
    posix_rel: str = Path(rel).as_posix()
    if not posix_rel.startswith("."):
        posix_rel = f"./{posix_rel}"
    elif posix_rel.startswith("../"):
        posix_rel = f"./{posix_rel}"
    return posix_rel


def scan_playlist_files(target_folder: str) -> List[Dict[str, str]]:
    folder: Path = Path(target_folder)
    if not folder.is_dir():
        return []
    entries: List[Dict[str, str]] = []
    for p in folder.iterdir():
        if not p.is_file():
            continue
        ext: str = p.suffix.lower()
        if ext == ".xautopf":
            entries.append(
                {
                    "type": "xautopf",
                    "name": p.name,
                    "stem": p.stem,
                    "display": f"[xAutoPF] {p.name}",
                    "path": str(p.resolve()),
                }
            )
        elif ext in {".m3u", ".m3u8"}:
            entries.append(
                {
                    "type": "m3u",
                    "name": p.name,
                    "stem": p.stem,
                    "display": f"[M3U] {p.name}",
                    "path": str(p.resolve()),
                }
            )
    entries.sort(key=lambda item: item["name"].lower())
    return entries


def read_m3u_track_paths(source_m3u_path: str, max_items: Optional[int] = None) -> List[str]:
    src_file: Path = Path(source_m3u_path).resolve()
    if not src_file.is_file():
        raise FileNotFoundError(f"M3U file not found: {src_file}")
    raw_text: str = src_file.read_text(encoding="utf-8-sig", errors="replace")
    music_paths: List[str] = []
    for line in raw_text.splitlines():
        stripped: str = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        candidate: Path = Path(stripped)
        if not candidate.is_absolute():
            candidate = (src_file.parent / candidate).resolve()
        music_paths.append(str(candidate))
        if max_items is not None and len(music_paths) >= max_items:
            break
    return music_paths


def generate_paths_from_xautopf(
    xautopf_path: str,
    xml_path: Optional[str],
    music_dir: Optional[str],
    progress_cb: Optional[Callable[[str], None]] = None,
    cached_tracks: Optional[List[Dict[str, Any]]] = None,
    max_items: Optional[int] = None,
) -> List[str]:
    xml_file: Path = Path(xautopf_path).resolve()
    if not xml_file.is_file():
        raise FileNotFoundError(f"xautopf file not found: {xml_file}")

    if progress_cb is not None:
        progress_cb(f"Parsing rules from {xml_file.name}...")
    root: ET.Element = ET.parse(xml_file).getroot()

    if cached_tracks is not None:
        tracks: List[Dict[str, Any]] = cached_tracks
    else:
        xml_candidate: Optional[Path] = Path(xml_path).resolve() if xml_path else None
        dir_candidate: Optional[Path] = Path(music_dir).resolve() if music_dir else None
        if xml_candidate and xml_candidate.is_file():
            tracks = _load_tracks_from_xml(xml_candidate, progress_cb=progress_cb)
        elif dir_candidate and dir_candidate.is_dir():
            if progress_cb is not None:
                progress_cb("XML not found; scanning music root folder directly...")
            tracks = _load_tracks_from_folder(dir_candidate, progress_cb=progress_cb)
        else:
            raise FileNotFoundError("Neither a valid XML library file nor a valid music root folder was found.")

    conditions_elem = root.find(".//Conditions")
    sort_elem = root.find(".//SortBy")
    limit_elem = root.find(".//Limit")

    matched: List[Dict[str, Any]] = [
        t for t in tracks
        if conditions_elem is None or _evaluate_conditions_group(conditions_elem, t)
    ]

    if sort_elem is not None:
        field_code: str = sort_elem.attrib.get("Field", "")
        order: str = sort_elem.attrib.get("Order", "Ascending").lower()
        sort_key: str = MUSICBEE_FIELD_CODES.get(field_code, "Artist")
        reverse_sort: bool = order == "descending"
        matched.sort(
            key=lambda t: (
                t.get(sort_key) is None,
                t.get(sort_key)
                if isinstance(t.get(sort_key), (int, float))
                else str(t.get(sort_key, "")).lower(),
            ),
            reverse=reverse_sort,
        )

    if limit_elem is not None and limit_elem.attrib.get("Enabled", "False").lower() == "true":
        count: int = int(limit_elem.attrib.get("Count", "25"))
        selected_by: str = limit_elem.attrib.get("SelectedBy", "Random").lower()
        if selected_by == "random":
            random.shuffle(matched)
        elif selected_by == "mostoftenplayed":
            matched.sort(key=lambda t: t.get("FilePlayCount", 0), reverse=True)
        matched = matched[:count]

    paths: List[str] = [str(t["Path"]) for t in matched]
    if max_items is not None:
        return paths[:max_items]
    return paths


def generate_ext_m3u_from_paths(
    music_paths: List[str],
    output_m3u_path: str,
    playlist_name: Optional[str] = None,
    progress_cb: Optional[Callable[[str], None]] = None,
    item_progress_cb: Optional[Callable[[int, int], None]] = None,
) -> str:
    mutagen_file = _import_mutagen_file()
    out_file: Path = Path(output_m3u_path).resolve()
    out_dir: Path = out_file.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    resolved_playlist_name: str = playlist_name if playlist_name else out_file.stem

    lines: List[str] = [
        "#EXTM3U",
        "#EXTENC:UTF-8",
        f"#PLAYLIST:{resolved_playlist_name}",
    ]

    total_tracks: int = len(music_paths)
    if progress_cb is not None:
        progress_cb(f"Writing {total_tracks} track(s) to {out_file.name}...")
    if item_progress_cb is not None:
        item_progress_cb(0, max(1, total_tracks))

    for idx, raw_path in enumerate(music_paths, start=1):
        clean_str: str = raw_path.strip()
        if clean_str:
            track_path: Path = Path(clean_str)
            if not track_path.is_absolute():
                track_path = (out_dir / track_path).resolve()
            duration_ms, title, album, artist, genre = _extract_track_metadata(track_path, mutagen_file)
            rel_unix_path: str = _to_musicbee_relative_unix_path(track_path, out_dir)
            lines.append(f"#EXTINF:{duration_ms},{title}")
            if album:
                lines.append(f"#EXTALB:{album}")
            if artist:
                lines.append(f"#EXTART:{artist}")
            if genre:
                lines.append(f"#EXTGEN:{genre}")
            lines.append(rel_unix_path)
        if item_progress_cb is not None:
            item_progress_cb(idx, max(1, total_tracks))

    content: str = "\n".join(lines) + "\n"
    out_file.write_text(content, encoding="utf-8")
    logger.info(f"[musicbee_playlists] Saved Extended M3U: {out_file}")
    return str(out_file)


def convert_basic_m3u_to_ext_m3u(
    source_m3u_path: str,
    output_m3u_path: Optional[str] = None,
    progress_cb: Optional[Callable[[str], None]] = None,
    item_progress_cb: Optional[Callable[[int, int], None]] = None,
) -> str:
    src_file: Path = Path(source_m3u_path).resolve()
    if progress_cb is not None:
        progress_cb(f"Reading basic M3U: {src_file.name}...")
    music_paths: List[str] = read_m3u_track_paths(str(src_file))
    target_out: str = str(Path(output_m3u_path).resolve()) if output_m3u_path else str(src_file)
    return generate_ext_m3u_from_paths(
        music_paths=music_paths,
        output_m3u_path=target_out,
        playlist_name=src_file.stem,
        progress_cb=progress_cb,
        item_progress_cb=item_progress_cb,
    )


def run_batch_playlists(
    items: List[Dict[str, str]],
    xml_path: str,
    music_dir: str,
    export_dir: str,
    conflict_policy: str = "ask",
    conflict_resolver: Optional[Callable[[Path], str]] = None,
    progress_cb: Optional[Callable[[str], None]] = None,
    playlist_progress_cb: Optional[Callable[[int, int, str], None]] = None,
    song_progress_cb: Optional[Callable[[int, int], None]] = None,
) -> Dict[str, Any]:
    total_playlists: int = len(items)
    if total_playlists == 0:
        return {
            "status": "error",
            "processed": 0,
            "skipped": 0,
            "failed": 0,
            "outputs": [],
            "message": "No playlists selected or found to process.",
        }

    cached_tracks: Optional[List[Dict[str, Any]]] = None
    has_xautopf: bool = any(item.get("type") == "xautopf" for item in items)
    if has_xautopf:
        xml_candidate: Optional[Path] = Path(xml_path).resolve() if xml_path else None
        dir_candidate: Optional[Path] = Path(music_dir).resolve() if music_dir else None
        if xml_candidate and xml_candidate.is_file():
            cached_tracks = _load_tracks_from_xml(xml_candidate, progress_cb=progress_cb)
        elif dir_candidate and dir_candidate.is_dir():
            cached_tracks = _load_tracks_from_folder(dir_candidate, progress_cb=progress_cb)
        else:
            raise FileNotFoundError("Neither a valid XML library file nor a valid music root folder was found.")

    effective_policy: str = conflict_policy if conflict_policy in VALID_CONFLICT_POLICIES else "ask"
    processed_outputs: List[str] = []
    skipped_files: List[str] = []
    failed_files: List[Dict[str, str]] = []

    for idx, item in enumerate(items, start=1):
        p_type: str = str(item.get("type", ""))
        p_path: str = str(item.get("path", ""))
        p_name: str = str(item.get("name", Path(p_path).name))
        stem: str = str(item.get("stem", Path(p_path).stem))
        out_path: Path = (Path(export_dir) / f"{stem}.m3u").resolve()

        if playlist_progress_cb is not None:
            playlist_progress_cb(idx - 1, total_playlists, p_name)

        if out_path.exists():
            decision: str = effective_policy
            if decision == "ask":
                if conflict_resolver is not None:
                    decision = str(conflict_resolver(out_path) or "skip").strip().lower()
                else:
                    decision = "skip"
            if decision == "overwrite_all":
                effective_policy = "overwrite"
                decision = "overwrite"
            elif decision == "skip_all":
                effective_policy = "skip"
                decision = "skip"

            if decision != "overwrite":
                skipped_files.append(str(out_path))
                if progress_cb is not None:
                    progress_cb(f"Skipped existing file: {out_path.name}")
                if song_progress_cb is not None:
                    song_progress_cb(1, 1)
                if playlist_progress_cb is not None:
                    playlist_progress_cb(idx, total_playlists, p_name)
                continue

        try:
            if p_type == "xautopf":
                paths: List[str] = generate_paths_from_xautopf(
                    xautopf_path=p_path,
                    xml_path=xml_path,
                    music_dir=music_dir,
                    progress_cb=progress_cb,
                    cached_tracks=cached_tracks,
                )
                saved_path: str = generate_ext_m3u_from_paths(
                    music_paths=paths,
                    output_m3u_path=str(out_path),
                    playlist_name=stem,
                    progress_cb=progress_cb,
                    item_progress_cb=song_progress_cb,
                )
            else:
                saved_path = convert_basic_m3u_to_ext_m3u(
                    source_m3u_path=p_path,
                    output_m3u_path=str(out_path),
                    progress_cb=progress_cb,
                    item_progress_cb=song_progress_cb,
                )
            processed_outputs.append(saved_path)
        except Exception as exc:
            logger.error(f"[musicbee_playlists] Failed processing '{p_name}': {exc}")
            failed_files.append({"name": p_name, "error": str(exc)})
            if progress_cb is not None:
                progress_cb(f"Error processing {p_name}: {exc}")

        if playlist_progress_cb is not None:
            playlist_progress_cb(idx, total_playlists, p_name)

    status: str = "success" if not failed_files else ("partial" if processed_outputs else "error")
    summary_msg: str = (
        f"Batch finished: {len(processed_outputs)} exported, "
        f"{len(skipped_files)} skipped, {len(failed_files)} failed."
    )
    return {
        "status": status,
        "processed": len(processed_outputs),
        "skipped": len(skipped_files),
        "failed": len(failed_files),
        "outputs": processed_outputs,
        "skipped_files": skipped_files,
        "failed_files": failed_files,
        "message": summary_msg,
    }
