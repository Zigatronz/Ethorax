from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from internal.hasher import FFMPEG_BIN, decode_image_rgb, decode_image_rgb_bytes
from internal.image_ops import _transform_rgb, encode_rgb_to_data_url
from internal.settings import get_extension_userdata_dir

FFPROBE_BIN = shutil.which("ffprobe")
_NO_WINDOW_FLAGS: int = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _vlog():
    try:
        from internal.manager import get_logger
        return get_logger()
    except Exception:
        return logging.getLogger("mediaforge_studio.video_ops")


def _get_ffmpeg_bins():
    global FFMPEG_BIN, FFPROBE_BIN
    if not FFMPEG_BIN:
        FFMPEG_BIN = shutil.which("ffmpeg")
    if not FFPROBE_BIN:
        FFPROBE_BIN = shutil.which("ffprobe")
    return FFMPEG_BIN, FFPROBE_BIN


def check_ffmpeg_available():
    ff_bin, fp_bin = _get_ffmpeg_bins()
    return bool(ff_bin and fp_bin)


def _extract_rotation_cw(video_stream):
    """
    Returns current visual clockwise rotation in degrees (0, 90, 180, 270).
    In FFprobe: tags.rotate is clockwise; Display Matrix rotation is CCW.
    """
    tags = video_stream.get("tags") or {}
    if "rotate" in tags:
        try:
            return int(float(tags["rotate"])) % 360
        except Exception as exc:
            _ = exc

    for sd in video_stream.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                return (-int(round(float(sd["rotation"])))) % 360
            except Exception as exc:
                _ = exc
    return 0


def probe_video_info(file_path):
    log = _vlog()
    if not check_ffmpeg_available():
        log.error("probe_video_info: ffmpeg/ffprobe not found (ffmpeg=%s, ffprobe=%s)", FFMPEG_BIN, FFPROBE_BIN)
        return {"status": "error", "message": "ffmpeg/ffprobe binary not found in PATH."}
    if not file_path or not os.path.exists(file_path):
        log.error("probe_video_info: file not found on disk: %r", file_path)
        return {"status": "error", "message": f"Video file not found: {file_path}"}

    try:
        file_size = os.path.getsize(file_path)
        log.debug("probe_video_info: inspecting '%s' (%d bytes) via %s", file_path, file_size, FFPROBE_BIN)
        proc = subprocess.run(
            [
                FFPROBE_BIN,
                "-v", "error",
                "-analyzeduration", "20M",
                "-probesize", "20M",
                "-print_format", "json",
                "-show_streams",
                "-show_format",
                str(file_path),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=_NO_WINDOW_FLAGS,
        )
        if proc.returncode != 0:
            err_txt = (proc.stderr or "").strip()
            log.error("probe_video_info: ffprobe exited rc=%s for '%s': %s", proc.returncode, file_path, err_txt)
            return {
                "status": "error",
                "message": f"ffprobe failed (code {proc.returncode}): {err_txt or 'Unable to inspect video.'}",
            }

        info = json.loads(proc.stdout or "{}")
        streams = info.get("streams") or []
        v_streams = [
            s for s in streams
            if s.get("codec_type") == "video"
            and (s.get("disposition") or {}).get("attached_pic", 0) == 0
        ]
        if not v_streams:
            v_streams = [s for s in streams if s.get("codec_type") == "video"]

        a_streams = [
            s for s in streams
            if s.get("codec_type") == "audio"
            and int(s.get("channels") or 1) > 0
        ]
        if not v_streams:
            return {"status": "error", "message": "No video stream found in file."}

        vs = v_streams[0]
        fmt = info.get("format") or {}
        cw_deg = _extract_rotation_cw(vs)
        raw_w = int(vs.get("width") or 0)
        raw_h = int(vs.get("height") or 0)
        disp_w, disp_h = (raw_h, raw_w) if cw_deg in (90, 270) else (raw_w, raw_h)
        audio_codecs = [s.get("codec_name", "unknown") for s in a_streams]
        fps_val = _parse_ffprobe_fps(vs)
        duration_sec = round(float(fmt.get("duration") or vs.get("duration") or 0), 2)
        size_bytes = os.path.getsize(file_path)
        bitrate_raw = fmt.get("bit_rate") or vs.get("bit_rate")
        if bitrate_raw:
            try:
                bitrate_kbps = round(float(bitrate_raw) / 1000.0, 1)
            except Exception:
                bitrate_kbps = 0.0
        elif duration_sec > 0:
            bitrate_kbps = round((size_bytes * 8.0) / (duration_sec * 1000.0), 1)
        else:
            bitrate_kbps = 0.0

        return {
            "status": "success",
            "width": disp_w,
            "height": disp_h,
            "raw_width": raw_w,
            "raw_height": raw_h,
            "rotation_cw": cw_deg,
            "fps": fps_val,
            "bitrate_kbps": bitrate_kbps,
            "video_codec": vs.get("codec_name", "unknown"),
            "audio_codec": audio_codecs[0] if audio_codecs else "none",
            "audio_codecs": audio_codecs,
            "audio_stream_count": len(a_streams),
            "format_name": fmt.get("format_name", ""),
            "duration_sec": duration_sec,
            "size_bytes": size_bytes,
        }
    except Exception as exc:
        log.exception("probe_video_info: exception inspecting '%s': %s", file_path, exc)
        return {"status": "error", "message": str(exc)}


def _parse_ffprobe_fps(video_stream):
    for key in ("avg_frame_rate", "r_frame_rate"):
        raw = str(video_stream.get(key) or "").strip()
        if not raw or raw in ("0/0", "0"):
            continue
        try:
            if "/" in raw:
                num_s, den_s = raw.split("/", 1)
                num, den = float(num_s), float(den_s)
                if den > 0 and num > 0:
                    val = num / den
                    if 1.0 <= val <= 240.0:
                        return round(val, 2)
            else:
                val = float(raw)
                if 1.0 <= val <= 240.0:
                    return round(val, 2)
        except Exception:
            continue
    return 30.0


def _find_first_keyframe_pts(file_path):
    """
    For mid-stream MPEG-TS (.ts/.mts/.m2ts) recordings that start before an IDR keyframe,
    finds the timestamp (seconds) of the first video keyframe within the first 8 seconds.
    """
    if not FFPROBE_BIN:
        return None
    try:
        proc = subprocess.run(
            [
                FFPROBE_BIN,
                "-v", "error",
                "-select_streams", "v:0",
                "-skip_frame", "nokey",
                "-read_intervals", "%+8",
                "-show_entries", "frame=best_effort_timestamp_time,pkt_pts_time,pkt_dts_time",
                "-of", "json",
                str(file_path),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=_NO_WINDOW_FLAGS,
        )
        if proc.returncode == 0 and proc.stdout:
            data = json.loads(proc.stdout)
            for fr in data.get("frames") or []:
                for key in ("best_effort_timestamp_time", "pkt_pts_time", "pkt_dts_time"):
                    if fr.get(key) is not None:
                        val = float(fr[key])
                        if val >= 0.0:
                            return val
    except Exception as exc:
        _ = exc
    return None


def _build_three_preview_payload(w, h, rgb):
    cur_url, _ = encode_rgb_to_data_url(w, h, rgb)
    cw_w, cw_h, cw_rgb = _transform_rgb(w, h, rgb, "rot90")
    cw_url, _ = encode_rgb_to_data_url(cw_w, cw_h, cw_rgb)
    ccw_w, ccw_h, ccw_rgb = _transform_rgb(w, h, rgb, "rot270")
    ccw_url, _ = encode_rgb_to_data_url(ccw_w, ccw_h, ccw_rgb)
    return {
        "width": w,
        "height": h,
        "rgb": rgb,
        "current_preview": cur_url,
        "cw90_preview": cw_url,
        "ccw90_preview": ccw_url,
    }


def _extract_frame_via_cv2(file_path, max_dim=360):
    try:
        import cv2
    except ImportError:
        return None
    cap = None
    try:
        cap = cv2.VideoCapture(str(file_path))
        if not cap.isOpened():
            return None
        ok, frame = cap.read()
        if not ok or frame is None:
            return None
        h, w = frame.shape[:2]
        if w <= 0 or h <= 0:
            return None
        scale = min(1.0, float(max_dim) / float(max(w, h)))
        if scale < 1.0:
            nw = max(2, int(round(w * scale)))
            nh = max(2, int(round(h * scale)))
            frame = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_AREA)
            h, w = nh, nw
        rgb_arr = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        return w, h, rgb_arr.tobytes()
    except Exception:
        return None
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception as exc:
                _ = exc


def extract_video_frame_previews(file_path, max_dim=360, error_out=None):
    """
    Extracts an auto-oriented representative preview frame from the video and generates
    three PNG data URLs:
      - current_preview: current video frame
      - cw90_preview: what it looks like after rotating 90° clockwise
      - ccw90_preview: what it looks like after rotating 90° counter-clockwise
    """
    log = _vlog()
    ff_bin, _ = _get_ffmpeg_bins()
    if not ff_bin:
        msg = "FFmpeg binary not found in PATH."
        log.error("extract_video_frame_previews: %s", msg)
        if isinstance(error_out, dict):
            error_out["message"] = msg
        return None
    if not file_path or not os.path.exists(file_path):
        msg = f"Video file not found on disk: {file_path}"
        log.error("extract_video_frame_previews: %s", msg)
        if isinstance(error_out, dict):
            error_out["message"] = msg
        return None

    safe_dim = max(64, int(max_dim or 360))
    scale_filter = f"scale={safe_dim}:{safe_dim}:force_original_aspect_ratio=decrease"
    cache_dir = get_extension_userdata_dir() / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    last_err = ""

    # Fast single-thread extraction without stdin pipe blocking; avoids multi-thread frame queue deadlocks
    attempts = [
        ("first_frame", ["-fflags", "+discardcorrupt", "-err_detect", "ignore_err", "-threads", "1", "-i", str(file_path)]),
        ("keyframe_only", ["-fflags", "+discardcorrupt", "-err_detect", "ignore_err", "-threads", "1", "-skip_frame", "nokey", "-i", str(file_path)]),
    ]

    for idx, (mode_label, input_args) in enumerate(attempts):
        tmp_png = cache_dir / f".vprev_{int(time.time() * 1000)}_{os.getpid()}_{idx}.png"
        try:
            cmd = [
                ff_bin,
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                *input_args,
                "-map",
                "0:v:0",
                "-an",
                "-sn",
                "-dn",
                "-frames:v",
                "1",
                "-vf",
                scale_filter,
                "-y",
                str(tmp_png),
            ]
            t0 = time.perf_counter()
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=8,
                creationflags=_NO_WINDOW_FLAGS,
            )
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            stderr_msg = (proc.stderr or "").strip()
            if tmp_png.exists() and tmp_png.stat().st_size > 0:
                decoded = decode_image_rgb(str(tmp_png))
                if decoded is not None:
                    w, h, rgb = decoded
                    log.debug(
                        "extract_video_frame_previews: extracted %dx%d frame for '%s' via %s in %.1fms",
                        w,
                        h,
                        file_path,
                        mode_label,
                        elapsed_ms,
                    )
                    return _build_three_preview_payload(w, h, rgb)
                last_err = "Extracted PNG frame could not be decoded into RGB buffer."
                log.warning("extract_video_frame_previews: %s (mode=%s, file='%s')", last_err, mode_label, file_path)
            else:
                last_err = stderr_msg or f"FFmpeg produced no output frame (rc={proc.returncode}, mode={mode_label})"
                log.warning(
                    "extract_video_frame_previews attempt %d (%s) failed for '%s' in %.1fms (rc=%s): %s",
                    idx + 1,
                    mode_label,
                    file_path,
                    elapsed_ms,
                    proc.returncode,
                    last_err,
                )
        except subprocess.TimeoutExpired:
            last_err = f"FFmpeg timed out after 8s while decoding preview frame ({mode_label})."
            log.error("extract_video_frame_previews timeout (%s, file='%s'): %s", mode_label, file_path, last_err)
            break
        except Exception as exc:
            last_err = str(exc)
            log.exception("extract_video_frame_previews exception (mode=%s, file='%s'): %s", mode_label, file_path, exc)
        finally:
            if tmp_png.exists():
                try:
                    tmp_png.unlink()
                except OSError as exc:
                    _ = exc

    cv2_res = _extract_frame_via_cv2(file_path, max_dim=safe_dim)
    if cv2_res is not None:
        w, h, rgb = cv2_res
        log.info("extract_video_frame_previews: recovered %dx%d preview via OpenCV fallback for '%s'", w, h, file_path)
        return _build_three_preview_payload(w, h, rgb)

    final_msg = f"Unable to extract video preview frame: {last_err or 'FFmpeg returned no video frame.'}"
    log.error("extract_video_frame_previews failed for '%s': %s", file_path, final_msg)
    if isinstance(error_out, dict):
        error_out["message"] = final_msg
    return None


def build_oriented_previews_from_rgb(w, h, rgb, delta_cw_deg):
    op_map = {0: "id", 90: "rot90", 180: "rot180", 270: "rot270"}
    cur_op = op_map.get(delta_cw_deg % 360, "id")
    cw, ch, crgb = _transform_rgb(w, h, rgb, cur_op)
    cur_url, _ = encode_rgb_to_data_url(cw, ch, crgb)

    cw_w, cw_h, cw_rgb = _transform_rgb(cw, ch, crgb, "rot90")
    cw_url, _ = encode_rgb_to_data_url(cw_w, cw_h, cw_rgb)

    ccw_w, ccw_h, ccw_rgb = _transform_rgb(cw, ch, crgb, "rot270")
    ccw_url, _ = encode_rgb_to_data_url(ccw_w, ccw_h, ccw_rgb)
    return cur_url, cw_url, ccw_url


def _build_rotated_output_path(src: Path) -> Path:
    # Builds <input_file_parent>/<input_filename>_rotated.<ext> without colliding with any pre-existing file
    candidate = src.parent / f"{src.stem}_rotated{src.suffix}"
    if not candidate.exists():
        return candidate
    counter = 2
    while True:
        alt = src.parent / f"{src.stem}_rotated_{counter}{src.suffix}"
        if not alt.exists():
            return alt
        counter += 1


def rotate_video_lossless_overwrite(file_path, delta_cw_deg, trash_fn=None):
    """
    Non-destructive video rotation flow:
      1. Generate rotated video to <input_file_parent>/<input_filename>_rotated.<ext>
         (verifies lossless display-matrix rotation first; falls back to transpose re-encode if needed)
      2. Move original video to Trash via `trash_fn` (or `delete_file_safely`)
      3. Rename the generated `_rotated` file to the original filename
    """
    log = _vlog()
    ff_bin, _ = _get_ffmpeg_bins()
    if not check_ffmpeg_available() or not ff_bin:
        return {"status": "error", "message": "ffmpeg/ffprobe not installed."}

    delta_cw = int(delta_cw_deg) % 360
    if delta_cw == 0:
        return {
            "status": "error",
            "message": "Video rotation is at 0° delta. Click Rotate 90° CW or CCW first.",
        }

    probe = probe_video_info(file_path)
    if probe.get("status") != "success":
        return probe

    src = Path(file_path).resolve()
    if not src.exists():
        return {"status": "error", "message": f"Source video file not found: {src}"}

    orig_cw = int(probe.get("rotation_cw") or 0)
    target_cw = (orig_cw + delta_cw) % 360
    ffmpeg_ccw_arg = (360 - target_cw) % 360

    rotated_out = _build_rotated_output_path(src)
    ext = src.suffix.lower()
    lossless_containers = {".mp4", ".mov", ".m4v", ".3gp"}
    used_lossless = False

    log.info(
        "rotate_video: generating '%s' from '%s' (delta=%d deg CW, orig_cw=%d, target_cw=%d)",
        rotated_out,
        src,
        delta_cw,
        orig_cw,
        target_cw,
    )

    if ext in lossless_containers:
        lossless_cmds = [
            [
                ff_bin, "-nostdin", "-y", "-v", "error",
                "-display_rotation:v:0", str(ffmpeg_ccw_arg),
                "-i", str(src),
                "-map", "0", "-c", "copy",
                "-metadata:s:v:0", f"rotate={target_cw}",
                str(rotated_out),
            ],
            [
                ff_bin, "-nostdin", "-y", "-v", "error",
                "-display_rotation:v:0", str(ffmpeg_ccw_arg),
                "-i", str(src),
                "-map", "0:v:0", "-map", "0:a?", "-c", "copy",
                "-metadata:s:v:0", f"rotate={target_cw}",
                str(rotated_out),
            ],
        ]
        for attempt_idx, cmd in enumerate(lossless_cmds, start=1):
            if rotated_out.exists():
                try:
                    rotated_out.unlink()
                except OSError as exc:
                    _ = exc
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
                creationflags=_NO_WINDOW_FLAGS,
            )
            if proc.returncode == 0 and rotated_out.exists() and rotated_out.stat().st_size > 256:
                check_probe = probe_video_info(str(rotated_out))
                if (
                    check_probe.get("status") == "success"
                    and int(check_probe.get("rotation_cw", -1)) == target_cw
                ):
                    used_lossless = True
                    log.debug(
                        "rotate_video: lossless display-matrix rotation verified (attempt %d, rotation_cw=%d)",
                        attempt_idx,
                        target_cw,
                    )
                    break
                log.warning(
                    "rotate_video: lossless attempt %d did not update rotation_cw (got %s, expected %s); falling back to transpose.",
                    attempt_idx,
                    check_probe.get("rotation_cw"),
                    target_cw,
                )
            else:
                log.warning(
                    "rotate_video: lossless attempt %d failed (rc=%s): %s",
                    attempt_idx,
                    proc.returncode,
                    (proc.stderr or "").strip(),
                )

    if not used_lossless:
        if rotated_out.exists():
            try:
                rotated_out.unlink()
            except OSError as exc:
                _ = exc
        vf_map = {
            90: "transpose=1",
            180: "transpose=1,transpose=1",
            270: "transpose=2",
        }
        vf = vf_map.get(delta_cw, "transpose=1")
        transpose_cmds = [
            [
                ff_bin, "-nostdin", "-y", "-v", "error",
                "-i", str(src),
                "-map", "0:v:0", "-map", "0:a?",
                "-vf", vf,
                "-metadata:s:v:0", "rotate=0",
                "-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                "-c:a", "copy",
                str(rotated_out),
            ],
            [
                ff_bin, "-nostdin", "-y", "-v", "error",
                "-i", str(src),
                "-map", "0:v:0", "-map", "0:a?",
                "-vf", vf,
                "-metadata:s:v:0", "rotate=0",
                "-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k",
                str(rotated_out),
            ],
        ]
        last_fb_err = ""
        fb_ok = False
        for cmd_fb in transpose_cmds:
            if rotated_out.exists():
                try:
                    rotated_out.unlink()
                except OSError as exc:
                    _ = exc
            proc_fb = subprocess.run(
                cmd_fb,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=240,
                creationflags=_NO_WINDOW_FLAGS,
            )
            if proc_fb.returncode == 0 and rotated_out.exists() and rotated_out.stat().st_size > 256:
                fb_ok = True
                break
            last_fb_err = (proc_fb.stderr or "").strip()

        if not fb_ok:
            if rotated_out.exists():
                try:
                    rotated_out.unlink()
                except OSError as exc:
                    _ = exc
            log.error("rotate_video: FFmpeg transpose rotation failed for '%s': %s", src, last_fb_err)
            return {
                "status": "error",
                "message": f"FFmpeg rotation failed: {last_fb_err or 'Unable to encode rotated video.'}",
            }

    # Step 2: Move original video to Trash
    trash_dest = None
    if callable(trash_fn):
        trash_dest = trash_fn(str(src))
    else:
        from internal.utils import delete_file_safely
        ok_del, dest_del = delete_file_safely(str(src), trash_dir_name="trash")
        trash_dest = dest_del if ok_del else None

    if not trash_dest or src.exists():
        log.error(
            "rotate_video: failed moving original '%s' to Trash; keeping generated '%s'",
            src,
            rotated_out,
        )
        return {
            "status": "error",
            "message": f"Could not move original video to Trash (is it open in a player?). Rotated copy kept at '{rotated_out.name}'.",
        }

    # Step 3: Rename <input_filename>_rotated.<ext> to original <input_filename>.<ext>
    try:
        shutil.move(str(rotated_out), str(src))
    except Exception as rename_exc:
        log.exception("rotate_video: failed renaming '%s' -> '%s': %s", rotated_out, src, rename_exc)
        from internal.utils import restore_file_from_trash
        restore_file_from_trash(trash_dest, str(src))
        return {
            "status": "error",
            "message": f"Failed replacing original filename with rotated video: {rename_exc}",
        }

    after_probe = probe_video_info(str(src))
    log.info(
        "rotate_video completed: '%s' -> Trash ('%s'), renamed '%s' -> '%s' (lossless=%s, cw=%s)",
        src.name,
        trash_dest,
        rotated_out.name,
        src.name,
        used_lossless,
        after_probe.get("rotation_cw", target_cw),
    )
    return {
        "status": "success",
        "lossless": used_lossless,
        "rotation_cw": after_probe.get("rotation_cw", target_cw),
        "width": after_probe.get("width", probe["width"]),
        "height": after_probe.get("height", probe["height"]),
        "path": str(src),
        "trash_path": trash_dest,
        "rotated_temp_name": rotated_out.name,
    }


def convert_video_to_mp4_strict_copy(file_path, trash_fn):
    """
    Strictly converts input video (.ts, .mts, .m2ts, .mkv, .mov, .m4v, .avi, .flv, etc.)
    to MP4 WITHOUT re-encoding (`-c copy` only), matching Avidemux Copy/Copy MP4 muxing:
      - Regenerates missing/discontinuous PTS/DTS (`-fflags +genpts+igndts+discardcorrupt`)
      - Converts MPEG-TS ADTS AAC bitstreams to MP4 ASC (`-bsf:a aac_adtstoasc`)
      - Tags HEVC streams as `hvc1` for MP4 compatibility
      - Strips incompatible MPEG-TS teletext/DVB data/subtitle packets (`-sn -dn`)
      - Handles mid-GOP MPEG-TS stream cuts by extracting extradata or seeking to first keyframe
    On success:
      1. Moves original video to Trash via `trash_fn(file_path)`
      2. Places converted `.mp4` at `<orig_parent>/<orig_stem>.mp4`
    """
    if not check_ffmpeg_available():
        return {"status": "error", "message": "ffmpeg/ffprobe not installed."}

    src = Path(file_path)
    if not src.exists():
        return {"status": "error", "message": "Source video file not found."}

    t0 = time.perf_counter()
    orig_size = src.stat().st_size
    probe = probe_video_info(str(src))
    v_codec = (probe.get("video_codec") or "unknown").lower() if probe.get("status") == "success" else "unknown"
    a_codec = (probe.get("audio_codec") or "none").lower() if probe.get("status") == "success" else "none"
    a_codecs = [c.lower() for c in (probe.get("audio_codecs") or [])]

    target_mp4 = src.parent / f"{src.stem}.mp4"
    tmp_mp4 = src.parent / f".tmp_remux_{int(time.time() * 1000)}_{os.getpid()}.mp4"

    input_flags = [
        FFMPEG_BIN, "-y", "-v", "error",
        "-fflags", "+genpts+igndts+discardcorrupt",
        "-err_detect", "ignore_err",
        "-analyzeduration", "100M",
        "-probesize", "100M",
    ]

    v_tag_args = ["-tag:v", "hvc1"] if v_codec in ("hevc", "h265") else []
    has_aac = any("aac" in c for c in a_codecs) or ("aac" in a_codec)
    bsf_aac_args = ["-bsf:a", "aac_adtstoasc"] if has_aac else []

    attempts = [
        # Attempt 1: Avidemux-style primary video + primary audio with ADTS->ASC & timestamp normalization
        input_flags + [
            "-i", str(src),
            "-map", "0:v:0", "-map", "0:a:0?",
            "-sn", "-dn",
            "-c:v", "copy", "-c:a", "copy",
        ] + bsf_aac_args + v_tag_args + [
            "-avoid_negative_ts", "make_zero",
            "-max_muxing_queue_size", "4096",
            "-movflags", "+faststart",
            str(tmp_mp4),
        ],
        # Attempt 2: Without explicit -bsf:a (for non-ADTS AAC or MP3/AC3/MP2/Opus audio) & without +faststart two-pass
        input_flags + [
            "-i", str(src),
            "-map", "0:v:0", "-map", "0:a:0?",
            "-sn", "-dn",
            "-c:v", "copy", "-c:a", "copy",
        ] + v_tag_args + [
            "-avoid_negative_ts", "make_zero",
            "-max_muxing_queue_size", "4096",
            str(tmp_mp4),
        ],
        # Attempt 3: With extract_extradata video bitstream filter for mid-stream TS cuts missing initial SPS/PPS
        input_flags + [
            "-i", str(src),
            "-map", "0:v:0", "-map", "0:a:0?",
            "-sn", "-dn",
            "-c:v", "copy", "-c:a", "copy",
            "-bsf:v", "extract_extradata",
        ] + bsf_aac_args + v_tag_args + [
            "-avoid_negative_ts", "make_zero",
            "-max_muxing_queue_size", "4096",
            str(tmp_mp4),
        ],
    ]

    # Attempt 4: If TS file starts mid-GOP with corrupt leading non-keyframe packets, seek to first keyframe
    first_kf = _find_first_keyframe_pts(str(src))
    if first_kf is not None and first_kf > 0.0:
        attempts.append(
            input_flags + [
                "-ss", f"{first_kf:.3f}",
                "-i", str(src),
                "-map", "0:v:0", "-map", "0:a:0?",
                "-sn", "-dn",
                "-c:v", "copy", "-c:a", "copy",
            ] + bsf_aac_args + v_tag_args + [
                "-avoid_negative_ts", "make_zero",
                "-max_muxing_queue_size", "4096",
                str(tmp_mp4),
            ]
        )

    # Attempt 5: Video-only stream copy if the audio track in the TS container is empty/broken
    attempts.append(
        input_flags + [
            "-i", str(src),
            "-map", "0:v:0", "-an", "-sn", "-dn",
            "-c:v", "copy",
        ] + v_tag_args + [
            "-avoid_negative_ts", "make_zero",
            str(tmp_mp4),
        ]
    )

    succeeded = False
    last_err = ""
    for cmd in attempts:
        if tmp_mp4.exists():
            try:
                tmp_mp4.unlink()
            except OSError:
                pass
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180, creationflags=_NO_WINDOW_FLAGS)
        if proc.returncode == 0 and tmp_mp4.exists() and tmp_mp4.stat().st_size > 256:
            succeeded = True
            break
        err_line = (proc.stderr or "").strip()
        if err_line:
            last_err = err_line

    if not succeeded:
        if tmp_mp4.exists():
            try:
                tmp_mp4.unlink()
            except OSError:
                pass
        return {
            "status": "failed",
            "name": src.name,
            "path": str(src),
            "video_codec": v_codec,
            "audio_codec": a_codec,
            "message": f"Strict no-reencode remux failed ({v_codec}/{a_codec}): {last_err or 'Incompatible stream format'}",
        }

    # Move original file to Trash safely first
    trash_dest = trash_fn(str(src))
    if not trash_dest:
        if tmp_mp4.exists():
            tmp_mp4.unlink()
        return {"status": "error", "message": "Failed moving original video to Trash."}

    shutil.move(str(tmp_mp4), str(target_mp4))
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    out_size = target_mp4.stat().st_size if target_mp4.exists() else 0

    return {
        "status": "success",
        "orig_name": src.name,
        "orig_path": str(src),
        "trash_path": trash_dest,
        "output_name": target_mp4.name,
        "output_path": str(target_mp4),
        "video_codec": v_codec,
        "audio_codec": a_codec,
        "orig_size": orig_size,
        "output_size": out_size,
        "elapsed_ms": elapsed_ms,
    }


# --- Smart Video Compressor (HEVC libx265 CRF 28 Slow -tune ssim) ---
_TIME_RE = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")
_SPEED_RE = re.compile(r"speed=\s*([0-9.]+x)")


def _estimate_compressed_size(orig_size_bytes, orig_w, orig_h, orig_fps, duration_sec, v_codec, target_h, target_fps):
    """
    Bitrate-scaling heuristic using target pixel count, target FPS ratio,
    and HEVC (-crf 28 -preset slow -tune ssim) ~55-70% reduction baseline.
    """
    if orig_size_bytes <= 0:
        return 0, 0, 0.0

    safe_orig_h = max(1, int(orig_h or target_h or 480))
    safe_orig_w = max(1, int(orig_w or int(safe_orig_h * 16 / 9)))
    safe_orig_fps = max(1.0, float(orig_fps or 30.0))
    eff_target_h = min(safe_orig_h, int(target_h))
    eff_target_w = max(2, int(round(safe_orig_w * (eff_target_h / safe_orig_h))) & ~1)
    eff_target_fps = min(safe_orig_fps, float(target_fps)) if target_fps else safe_orig_fps

    pixel_ratio = (eff_target_w * eff_target_h) / max(1.0, float(safe_orig_w * safe_orig_h))
    fps_ratio = min(1.0, eff_target_fps / safe_orig_fps)

    # Audio component: ~96 kbps AAC
    est_audio_bytes = int(max(0.0, float(duration_sec or 0.0)) * (96000.0 / 8.0))
    orig_video_bytes = max(int(orig_size_bytes * 0.72), orig_size_bytes - est_audio_bytes)

    codec_l = (v_codec or "").lower()
    # HEVC CRF 28 -tune ssim achieves ~60-66% reduction vs H.264/MPEG-4/VP8, ~38% vs existing HEVC/AV1
    if codec_l in ("hevc", "h265", "av1"):
        hevc_efficiency = 0.62
    else:
        hevc_efficiency = 0.37

    scaled_video = orig_video_bytes * (pixel_ratio ** 0.72) * (fps_ratio ** 0.65) * hevc_efficiency
    est_bytes = int(scaled_video + min(est_audio_bytes, int(orig_size_bytes * 0.25)))
    est_bytes = max(32768, min(int(orig_size_bytes * 0.92), est_bytes))

    saved_bytes = max(0, orig_size_bytes - est_bytes)
    saved_pct = round((saved_bytes / orig_size_bytes) * 100.0, 1) if orig_size_bytes > 0 else 0.0
    return est_bytes, saved_bytes, saved_pct


def build_smart_compress_presets(probe):
    """
    Dynamically generates downscale presets without ever upscaling:
      - Options pool: FHD (1080p), HD (720p), SD (480p), FHD 25fps, HD 25fps, SD 25fps
      - > 1080p (e.g. 4K/1440p): FHD, HD, SD, FHD 25fps, HD 25fps, SD 25fps
      - FHD (1080p, 720 < h <= 1080): HD, SD, HD 25fps, SD 25fps
      - HD (720p, 480 < h <= 720): SD (keep fps), SD 25fps
      - <= 480p (SD or smaller): Original height (keep fps), Original height 25fps (never upscales)
    """
    orig_w = int(probe.get("width") or 0)
    orig_h = int(probe.get("height") or 0)
    orig_fps = float(probe.get("fps") or 30.0)
    orig_size = int(probe.get("size_bytes") or 0)
    duration_sec = float(probe.get("duration_sec") or 0.0)
    v_codec = str(probe.get("video_codec") or "unknown")

    # Classify resolution tier by vertical height
    if orig_h > 1080:
        tier_label = "4K / UHD" if orig_h >= 2000 else "QHD / >1080p"
        raw_specs = [
            ("fhd", "FHD", 1080, None),
            ("hd", "HD", 720, None),
            ("sd", "SD", 480, None),
            ("fhd_25", "FHD 25fps", 1080, 25),
            ("hd_25", "HD 25fps", 720, 25),
            ("sd_25", "SD 25fps", 480, 25),
        ]
    elif orig_h > 720:
        tier_label = "FHD (1080p)"
        raw_specs = [
            ("hd", "HD", 720, None),
            ("sd", "SD", 480, None),
            ("hd_25", "HD 25fps", 720, 25),
            ("sd_25", "SD 25fps", 480, 25),
        ]
    elif orig_h > 480:
        tier_label = "HD (720p)"
        raw_specs = [
            ("sd", "SD", 480, None),
            ("sd_25", "SD 25fps", 480, 25),
        ]
    else:
        tier_label = f"SD ({orig_h}p)" if orig_h > 0 else "SD"
        safe_h = max(2, (orig_h if orig_h > 0 else 480) & ~1)
        raw_specs = [("sd", "SD", safe_h, None)]
        if orig_fps > 25.5:
            raw_specs.append(("sd_25", "SD 25fps", safe_h, 25))

    presets = []
    for pid, label, th, tfps in raw_specs:
        # Strict no-upscale guard
        eff_h = min(orig_h, th) if orig_h > 0 else th
        eff_h = max(2, eff_h & ~1)
        eff_w = max(2, int(round(orig_w * (eff_h / max(1, orig_h)))) & ~1) if orig_w > 0 else 0
        eff_fps = min(orig_fps, float(tfps)) if tfps is not None else orig_fps
        fps_display = f"{int(tfps)} fps" if tfps is not None else f"Keep ({orig_fps:g} fps)"

        est_bytes, saved_bytes, saved_pct = _estimate_compressed_size(
            orig_size, orig_w, orig_h, orig_fps, duration_sec, v_codec, eff_h, tfps
        )
        presets.append({
            "id": pid,
            "label": label,
            "target_height": eff_h,
            "target_width": eff_w,
            "target_fps": tfps,
            "effective_fps": round(eff_fps, 2),
            "fps_label": fps_display,
            "resolution_label": f"{eff_w}x{eff_h}" if eff_w > 0 else f"{eff_h}p",
            "est_size_bytes": est_bytes,
            "est_size_mb": round(est_bytes / 1048576.0, 2),
            "est_saved_bytes": saved_bytes,
            "est_saved_mb": round(saved_bytes / 1048576.0, 2),
            "est_saved_pct": saved_pct,
        })

    return tier_label, presets


def _build_compress_output_path(src: Path) -> Path:
    """
    Returns a collision-safe output path in the exact same parent directory as the
    dropped/source video using the `<stem>_compress.mp4` naming convention.
    """
    candidate = src.parent / f"{src.stem}_compress.mp4"
    counter = 2
    while candidate.exists():
        candidate = src.parent / f"{src.stem}_compress_{counter}.mp4"
        counter += 1
    return candidate


def compress_video_hevc_ssim(
    input_path,
    target_height,
    target_fps=None,
    duration_sec=0.0,
    progress_callback=None,
    cancel_event=None,
    output_path=None,
):
    """
    Encodes input video using FFmpeg H.265 (libx265), CRF 28, preset slow, -tune ssim,
    AAC 96k audio, +faststart directly inside the source video's parent folder as
    `<ori_parent>/<filename>_compress.mp4` (no temp folder used).
    Streams FFmpeg stderr to compute real-time progress percentage.
    """
    if not check_ffmpeg_available():
        return {"status": "error", "message": "FFmpeg/FFprobe is required for video compression."}

    src = Path(input_path).resolve()
    if not src.exists():
        return {"status": "error", "message": "Source video file not found."}

    t0 = time.perf_counter()
    orig_size = src.stat().st_size
    safe_h = max(2, int(target_height) & ~1)
    if target_fps is not None and float(target_fps) > 0:
        vf_str = f"scale=-2:{safe_h},fps={target_fps}"
    else:
        vf_str = f"scale=-2:{safe_h}"

    out_file = Path(output_path).resolve() if output_path else _build_compress_output_path(src)
    cmd = [
        FFMPEG_BIN, "-y",
        "-i", str(src),
        "-vf", vf_str,
        "-c:v", "libx265",
        "-crf", "28",
        "-preset", "slow",
        "-tune", "ssim",
        "-c:a", "aac",
        "-b:a", "96k",
        "-movflags", "+faststart",
        str(out_file),
    ]

    proc = None
    stderr_tail = []
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            bufsize=0,
            creationflags=_NO_WINDOW_FLAGS,
        )

        buf = b""
        last_pct = 0.0
        while True:
            if cancel_event is not None and cancel_event.is_set():
                try:
                    proc.terminate()
                    proc.wait(timeout=4)
                except Exception:
                    try:
                        proc.kill()
                    except Exception as exc:
                        _ = exc
                if out_file.exists():
                    try:
                        out_file.unlink()
                    except OSError:
                        pass
                return {"status": "cancelled", "message": "Compression cancelled by user."}

            chunk = proc.stderr.read(256) if proc.stderr else b""
            if not chunk:
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
                continue

            buf += chunk
            while b"\r" in buf or b"\n" in buf:
                r_idx = buf.find(b"\r")
                n_idx = buf.find(b"\n")
                split_idx = min(x for x in (r_idx, n_idx) if x >= 0)
                line = buf[:split_idx].decode("utf-8", errors="replace").strip()
                buf = buf[split_idx + 1:]
                if not line:
                    continue
                stderr_tail.append(line)
                if len(stderr_tail) > 15:
                    stderr_tail.pop(0)

                m_time = _TIME_RE.search(line)
                if m_time and duration_sec and duration_sec > 0:
                    hh = int(m_time.group(1))
                    mm = int(m_time.group(2))
                    ss = float(m_time.group(3))
                    cur_sec = hh * 3600.0 + mm * 60.0 + ss
                    pct = max(last_pct, min(99.5, (cur_sec / float(duration_sec)) * 100.0))
                    last_pct = pct
                    m_spd = _SPEED_RE.search(line)
                    speed_str = m_spd.group(1) if m_spd else ""
                    if progress_callback:
                        progress_callback(round(pct, 1), round(cur_sec, 1), speed_str)

        ret = proc.wait()
        if ret != 0 or not out_file.exists() or out_file.stat().st_size < 256:
            if out_file.exists():
                try:
                    out_file.unlink()
                except OSError as exc:
                    _ = exc
            err_msg = " | ".join(stderr_tail[-3:]) if stderr_tail else f"FFmpeg exited with code {ret}"
            return {"status": "error", "message": f"HEVC compression failed: {err_msg}"}

        if progress_callback:
            progress_callback(100.0, round(float(duration_sec or 0.0), 1), "")

        out_size = out_file.stat().st_size
        saved_bytes = orig_size - out_size
        saved_pct = round((saved_bytes / orig_size) * 100.0, 1) if orig_size > 0 else 0.0
        elapsed_sec = round(time.perf_counter() - t0, 1)

        return {
            "status": "success",
            "output_path": str(out_file),
            "output_name": out_file.name,
            "temp_path": str(out_file),
            "orig_path": str(src),
            "orig_name": src.name,
            "orig_size": orig_size,
            "compressed_size": out_size,
            "saved_bytes": saved_bytes,
            "saved_mb": round(saved_bytes / 1048576.0, 2),
            "saved_pct": saved_pct,
            "orig_size_mb": round(orig_size / 1048576.0, 2),
            "compressed_size_mb": round(out_size / 1048576.0, 2),
            "elapsed_sec": elapsed_sec,
            "vf": vf_str,
        }
    except Exception as exc:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception as exc:
                _ = exc
        if out_file.exists():
            try:
                out_file.unlink()
            except OSError:
                pass
        return {"status": "error", "message": str(exc)}


