from __future__ import annotations

import io
import shutil
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from core.logger import logger

XCURSOR_MAGIC = b"Xcur"
XCURSOR_HEADER_SIZE = 16
XCURSOR_VERSION = 0x00010000
XCURSOR_IMAGE_TYPE = 0xFFFD0002
XCURSOR_IMAGE_HEADER_SIZE = 36
XCURSOR_IMAGE_VERSION = 1


@dataclass
class CursorFrame:
    width: int
    height: int
    xhot: int
    yhot: int
    delay_ms: int
    argb_pixels: bytes


def _premultiply_rgba_to_argb(width: int, height: int, rgba_bytes: bytes) -> bytes:
    out = bytearray(width * height * 4)
    for idx in range(0, width * height * 4, 4):
        r = rgba_bytes[idx]
        g = rgba_bytes[idx + 1]
        b = rgba_bytes[idx + 2]
        a = rgba_bytes[idx + 3]
        pr = (r * a + 127) // 255
        pg = (g * a + 127) // 255
        pb = (b * a + 127) // 255
        struct.pack_into("<I", out, idx, (a << 24) | (pr << 16) | (pg << 8) | pb)
    return bytes(out)


def _decode_png_bytes(data: bytes) -> Optional[Tuple[int, int, bytes]]:
    try:
        from PIL import Image

        img = Image.open(io.BytesIO(data)).convert("RGBA")
        return img.width, img.height, img.tobytes("raw", "RGBA")
    except Exception:
        return None


def _decode_dib_bytes(data: bytes, expected_w: int, expected_h: int) -> Optional[Tuple[int, int, bytes]]:
    if len(data) < 40:
        return None
    header_size, dib_w, dib_h, _planes, bpp = struct.unpack_from("<IiiHH", data, 0)
    if header_size < 40:
        return None
    width = dib_w if dib_w > 0 else expected_w
    height = abs(dib_h) // 2 if dib_h != 0 else expected_h
    if width <= 0 or height <= 0:
        return None

    if bpp == 32:
        pixel_offset = header_size
        row_bytes = width * 4
        if pixel_offset + row_bytes * height > len(data):
            return None
        rgba = bytearray(width * height * 4)
        for y in range(height):
            src_row = height - 1 - y
            src_pos = pixel_offset + src_row * row_bytes
            dst_pos = y * row_bytes
            for x in range(width):
                b = data[src_pos + x * 4]
                g = data[src_pos + x * 4 + 1]
                r = data[src_pos + x * 4 + 2]
                a = data[src_pos + x * 4 + 3]
                rgba[dst_pos + x * 4] = r
                rgba[dst_pos + x * 4 + 1] = g
                rgba[dst_pos + x * 4 + 2] = b
                rgba[dst_pos + x * 4 + 3] = a
        return width, height, bytes(rgba)

    # Fallback for indexed/24-bit DIBs via Pillow ICO loader
    try:
        from PIL import Image

        ico_header = struct.pack("<HHH", 0, 1, 1)
        w_byte = 0 if width >= 256 else width
        h_byte = 0 if height >= 256 else height
        entry = struct.pack("<BBBBHHII", w_byte, h_byte, 0, 0, 1, bpp, len(data), 22)
        img = Image.open(io.BytesIO(ico_header + entry + data)).convert("RGBA")
        return img.width, img.height, img.tobytes("raw", "RGBA")
    except Exception:
        return None


def parse_cur_bytes(data: bytes, delay_ms: int = 50) -> Optional[CursorFrame]:
    if len(data) < 6:
        return None
    _reserved, res_type, count = struct.unpack_from("<HHH", data, 0)
    if res_type not in (1, 2) or count <= 0:
        return None

    best_entry: Optional[Tuple[int, int, int, int, int, int]] = None
    for idx in range(count):
        offset = 6 + idx * 16
        if offset + 16 > len(data):
            break
        w_b, h_b, _colors, _res, xhot, yhot, size_bytes, img_offset = struct.unpack_from(
            "<BBBBHHII", data, offset
        )
        width = 256 if w_b == 0 else w_b
        height = 256 if h_b == 0 else h_b
        if best_entry is None or width > best_entry[0]:
            best_entry = (width, height, xhot, yhot, size_bytes, img_offset)

    if best_entry is None:
        return None

    width, height, xhot, yhot, size_bytes, img_offset = best_entry
    chunk = data[img_offset : img_offset + size_bytes]
    if chunk.startswith(b"\x89PNG\r\n\x1a\n"):
        decoded = _decode_png_bytes(chunk)
    else:
        decoded = _decode_dib_bytes(chunk, width, height)

    if decoded is None:
        return None

    dec_w, dec_h, rgba = decoded
    xhot = min(max(0, xhot), dec_w - 1)
    yhot = min(max(0, yhot), dec_h - 1)
    argb = _premultiply_rgba_to_argb(dec_w, dec_h, rgba)
    return CursorFrame(
        width=dec_w,
        height=dec_h,
        xhot=xhot,
        yhot=yhot,
        delay_ms=max(10, delay_ms),
        argb_pixels=argb,
    )


def parse_ani_bytes(data: bytes) -> List[CursorFrame]:
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"ACON":
        return []

    default_jif = 6
    rates: List[int] = []
    seq: List[int] = []
    icon_chunks: List[bytes] = []

    pos = 12
    total = len(data)
    while pos + 8 <= total:
        chunk_id = data[pos : pos + 4]
        chunk_size = struct.unpack_from("<I", data, pos + 4)[0]
        chunk_data = data[pos + 8 : pos + 8 + chunk_size]
        pos += 8 + chunk_size + (chunk_size % 2)

        if chunk_id == b"anih" and len(chunk_data) >= 36:
            default_jif = struct.unpack_from("<I", chunk_data, 28)[0] or 6
        elif chunk_id == b"rate":
            count = len(chunk_data) // 4
            rates = list(struct.unpack_from(f"<{count}I", chunk_data, 0))
        elif chunk_id == b"seq ":
            count = len(chunk_data) // 4
            seq = list(struct.unpack_from(f"<{count}I", chunk_data, 0))
        elif chunk_id == b"LIST" and len(chunk_data) >= 4 and chunk_data[:4] == b"fram":
            sub_pos = 4
            sub_len = len(chunk_data)
            while sub_pos + 8 <= sub_len:
                sub_id = chunk_data[sub_pos : sub_pos + 4]
                sub_size = struct.unpack_from("<I", chunk_data, sub_pos + 4)[0]
                sub_data = chunk_data[sub_pos + 8 : sub_pos + 8 + sub_size]
                sub_pos += 8 + sub_size + (sub_size % 2)
                if sub_id == b"icon":
                    icon_chunks.append(sub_data)

    if not icon_chunks:
        return []

    frame_indices = seq if seq else list(range(len(icon_chunks)))
    frames: List[CursorFrame] = []
    for step_idx, icon_idx in enumerate(frame_indices):
        if icon_idx < 0 or icon_idx >= len(icon_chunks):
            continue
        jif = rates[step_idx] if step_idx < len(rates) else default_jif
        delay_ms = max(16, int(round(jif * (1000.0 / 60.0))))
        frame = parse_cur_bytes(icon_chunks[icon_idx], delay_ms=delay_ms)
        if frame is not None:
            frames.append(frame)
    return frames


def write_xcursor(frames: List[CursorFrame], output_path: Path) -> bool:
    if not frames:
        return False

    ntoc = len(frames)
    header = struct.pack(
        "<4sIII",
        XCURSOR_MAGIC,
        XCURSOR_HEADER_SIZE,
        XCURSOR_VERSION,
        ntoc,
    )

    toc_entries = bytearray()
    image_chunks = bytearray()
    current_offset = XCURSOR_HEADER_SIZE + ntoc * 12

    for frame in frames:
        nominal_size = max(frame.width, frame.height)
        toc_entries.extend(
            struct.pack("<III", XCURSOR_IMAGE_TYPE, nominal_size, current_offset)
        )
        img_header = struct.pack(
            "<IIIIIIIII",
            XCURSOR_IMAGE_HEADER_SIZE,
            XCURSOR_IMAGE_TYPE,
            nominal_size,
            XCURSOR_IMAGE_VERSION,
            frame.width,
            frame.height,
            frame.xhot,
            frame.yhot,
            frame.delay_ms,
        )
        chunk = img_header + frame.argb_pixels
        image_chunks.extend(chunk)
        current_offset += len(chunk)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(header + bytes(toc_entries) + bytes(image_chunks))
    return True


def convert_cursor_to_xcursor(src_path: Path, dst_path: Path) -> bool:
    # Prefer win2xcur CLI if installed on the system
    win2xcur_bin = shutil.which("win2xcur")
    if win2xcur_bin:
        try:
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            result = subprocess.run(
                [win2xcur_bin, str(src_path), "-o", str(dst_path.parent)],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            generated = dst_path.parent / src_path.stem
            if result.returncode == 0 and generated.exists():
                if generated.resolve() != dst_path.resolve():
                    generated.replace(dst_path)
                return True
        except Exception as exc:
            logger.warning(f"win2xcur fallback triggered for {src_path.name}: {exc}")

    # Pure-Python .cur / .ani -> XCursor fallback
    try:
        raw = src_path.read_bytes()
        if src_path.suffix.lower() == ".ani":
            frames = parse_ani_bytes(raw)
        else:
            frame = parse_cur_bytes(raw)
            frames = [frame] if frame is not None else []
        return write_xcursor(frames, dst_path)
    except Exception as exc:
        logger.error(f"Failed to convert {src_path.name} to XCursor: {exc}")
        return False
