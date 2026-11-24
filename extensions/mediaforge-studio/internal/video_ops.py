import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from internal.hasher import FFMPEG_BIN, decode_png_rgb_bytes
from internal.image_ops import _transform_rgb, encode_rgb_to_data_url

FFPROBE_BIN = shutil.which("ffprobe")


def check_ffmpeg_available():
    return bool(FFMPEG_BIN and FFPROBE_BIN)


def _extract_rotation_cw(video_stream):
    """
    Returns current visual clockwise rotation in degrees (0, 90, 180, 270).
    In FFprobe: tags.rotate is clockwise; Display Matrix rotation is CCW.
    """
    tags = video_stream.get("tags") or {}
    if "rotate" in tags:
        try:
            return int(float(tags["rotate"])) % 360
        except Exception:
            pass

    for sd in video_stream.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                return (-int(round(float(sd["rotation"])))) % 360
            except Exception:
                pass
    return 0


def probe_video_info(file_path):
    if not check_ffmpeg_available():
        return {"status": "error", "message": "ffmpeg/ffprobe binary not found in PATH."}
    if not os.path.exists(file_path):
        return {"status": "error", "message": "Video file not found."}

    try:
        proc = subprocess.run(
            [
                FFPROBE_BIN,
                "-v", "quiet",
                "-analyzeduration", "100M",
                "-probesize", "100M",
                "-print_format", "json",
                "-show_streams",
                "-show_format",
                str(file_path),
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if proc.returncode != 0:
            return {"status": "error", "message": "ffprobe failed to inspect video."}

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
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0 and proc.stdout:
            data = json.loads(proc.stdout)
            for fr in data.get("frames") or []:
                for key in ("best_effort_timestamp_time", "pkt_pts_time", "pkt_dts_time"):
                    if fr.get(key) is not None:
                        val = float(fr[key])
                        if val >= 0.0:
                            return val
    except Exception:
        pass
    return None


def extract_video_frame_previews(file_path, max_dim=360):
    """
    Extracts an auto-oriented representative preview frame from the video and generates
    three PNG data URLs:
      - current_preview: current video frame
      - cw90_preview: what it looks like after rotating 90° clockwise
      - ccw90_preview: what it looks like after rotating 90° counter-clockwise
    """
    if not FFMPEG_BIN or not os.path.exists(file_path):
        return None

    scale_filter = f"scale='if(gt(iw,ih),min({max_dim},iw),-2)':'if(gt(ih,iw),min({max_dim},ih),-2)'"
    for seek in ("0.5", "0"):
        try:
            proc = subprocess.run(
                [
                    FFMPEG_BIN, "-v", "error",
                    "-ss", seek,
                    "-i", str(file_path),
                    "-vframes", "1",
                    "-vf", scale_filter,
                    "-f", "image2pipe", "-vcodec", "png", "-",
                ],
                capture_output=True,
                timeout=15,
            )
            if proc.returncode == 0 and proc.stdout:
                decoded = decode_png_rgb_bytes(proc.stdout)
                if decoded is not None:
                    w, h, rgb = decoded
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
        except Exception:
            pass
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


def rotate_video_lossless_overwrite(file_path, delta_cw_deg):
    """
    Rotates video by `delta_cw_deg` (multiple of 90 CW) using FFmpeg stream copy (`-c copy`)
    with display-matrix / rotate metadata so there is ZERO re-encoding.
    Falls back to re-encode transpose only if the container strictly rejects metadata rotation.
    """
    if not check_ffmpeg_available():
        return {"status": "error", "message": "ffmpeg/ffprobe not installed."}

    delta_cw = int(delta_cw_deg) % 360
    if delta_cw == 0:
        return {"status": "success", "lossless": True, "rotation_cw": 0, "message": "No rotation change."}

    probe = probe_video_info(file_path)
    if probe.get("status") != "success":
        return probe

    src = Path(file_path)
    orig_cw = probe["rotation_cw"]
    target_cw = (orig_cw + delta_cw) % 360
    ffmpeg_rot_arg = (360 - target_cw) % 360

    tmp_out = src.parent / f".rot_tmp_{int(time.time() * 1000)}{src.suffix}"
    ext = src.suffix.lower()

    lossless_containers = {".mp4", ".mov", ".m4v", ".3gp", ".mkv", ".webm"}
    used_lossless = False

    if ext in lossless_containers:
        cmd = [
            FFMPEG_BIN, "-y", "-v", "error",
            "-i", str(src),
            "-map", "0", "-c", "copy",
            "-metadata:s:v:0", f"rotate={ffmpeg_rot_arg}",
            str(tmp_out),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if proc.returncode == 0 and tmp_out.exists() and tmp_out.stat().st_size > 0:
            used_lossless = True
        else:
            if tmp_out.exists():
                tmp_out.unlink()
            cmd2 = [
                FFMPEG_BIN, "-y", "-v", "error",
                "-i", str(src),
                "-map", "0:v?", "-map", "0:a?", "-c", "copy",
                "-metadata:s:v:0", f"rotate={ffmpeg_rot_arg}",
                str(tmp_out),
            ]
            proc2 = subprocess.run(cmd2, capture_output=True, text=True, timeout=60)
            if proc2.returncode == 0 and tmp_out.exists() and tmp_out.stat().st_size > 0:
                used_lossless = True

    if not used_lossless:
        if tmp_out.exists():
            tmp_out.unlink()
        vf_map = {
            90: "transpose=1",
            180: "transpose=1,transpose=1",
            270: "transpose=2",
        }
        vf = vf_map.get(delta_cw, "transpose=1")
        cmd_fb = [
            FFMPEG_BIN, "-y", "-v", "error",
            "-i", str(src),
            "-vf", vf,
            "-c:a", "copy",
            str(tmp_out),
        ]
        proc_fb = subprocess.run(cmd_fb, capture_output=True, text=True, timeout=180)
        if proc_fb.returncode != 0 or not tmp_out.exists() or tmp_out.stat().st_size == 0:
            if tmp_out.exists():
                tmp_out.unlink()
            return {
                "status": "error",
                "message": f"FFmpeg rotation failed: {(proc_fb.stderr or '').strip()}",
            }

    shutil.move(str(tmp_out), str(src))
    after_probe = probe_video_info(str(src))
    return {
        "status": "success",
        "lossless": used_lossless,
        "rotation_cw": after_probe.get("rotation_cw", target_cw),
        "width": after_probe.get("width", probe["width"]),
        "height": after_probe.get("height", probe["height"]),
        "path": str(src),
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
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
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
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            bufsize=0,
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
                    except Exception:
                        pass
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
                except OSError:
                    pass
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
            except Exception:
                pass
        if out_file.exists():
            try:
                out_file.unlink()
            except OSError:
                pass
        return {"status": "error", "message": str(exc)}


