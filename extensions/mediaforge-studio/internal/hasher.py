from __future__ import annotations

import hashlib
from io import BytesIO
import os
from pathlib import Path
import shutil
import struct
import subprocess
import time
import zlib

from internal.settings import get_extension_userdata_dir

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    Image = None
    HAS_PIL = False

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError as exc:
    _ = exc

try:
    import pillow_avif
    _ = pillow_avif
except ImportError as exc:
    _ = exc

try:
    import pillow_jxl
    _ = pillow_jxl
except ImportError as exc:
    _ = exc

try:
    import rawpy
    _ = rawpy.imread
    HAS_RAWPY = True
except (ImportError, ValueError, RuntimeError, AttributeError) as exc:
    _ = exc
    rawpy = None
    HAS_RAWPY = False

FFMPEG_BIN = shutil.which("ffmpeg")
_NO_WINDOW_FLAGS: int = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

RAW_EXTENSIONS = {
    ".raw", ".dng", ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw",
    ".srf", ".sr2", ".raf", ".orf", ".rw2", ".pef",
}


def calculate_checksum(file_path):
    sha256 = hashlib.sha256()
    try:
        with open(file_path, "rb") as f:
            while chunk := f.read(65536):
                sha256.update(chunk)
        return sha256.hexdigest()
    except Exception:
        return None


def _paeth_predictor(a, b, c):
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def decode_png_rgb(file_path):
    """
    Pure-Python stdlib 8-bit RGB/RGBA PNG decoder.
    Returns (width, height, rgb_bytes) or None on failure.
    """
    try:
        with open(file_path, "rb") as f:
            raw = f.read()
        return decode_png_rgb_bytes(raw)
    except Exception:
        return None


def decode_png_rgb_bytes(raw):
    """
    Decodes raw PNG bytes into (width, height, rgb_bytes) or None on failure.
    """
    try:
        if raw[:8] != b"\x89PNG\r\n\x1a\n":
            return None

        pos = 8
        width = 0
        height = 0
        color_type = 2
        idat_chunks = []

        while pos + 8 <= len(raw):
            length, chunk_type = struct.unpack(">I4s", raw[pos:pos + 8])
            pos += 8
            data = raw[pos:pos + length]
            # Advance past payload and 4-byte CRC
            pos += length + 4

            if chunk_type == b"IHDR":
                width, height, bit_depth, color_type, _, _, _ = struct.unpack(">IIBBBBB", data)
                if bit_depth != 8 or color_type not in (2, 6):
                    return None
            elif chunk_type == b"IDAT":
                idat_chunks.append(data)
            elif chunk_type == b"IEND":
                break

        if width <= 0 or height <= 0 or not idat_chunks:
            return None

        bpp = 3 if color_type == 2 else 4
        stride = width * bpp
        decompressed = zlib.decompress(b"".join(idat_chunks))

        recon = bytearray(height * stride)
        idx = 0
        large_filtered = (width * height > 16000) and bool(FFMPEG_BIN)
        for y in range(height):
            filter_type = decompressed[idx]
            idx += 1
            row_start = y * stride
            if filter_type == 0:
                recon[row_start:row_start + stride] = decompressed[idx:idx + stride]
                idx += stride
                continue
            if large_filtered:
                return None

            prev_start = (y - 1) * stride
            for x in range(stride):
                val = decompressed[idx]
                idx += 1
                a = recon[row_start + x - bpp] if x >= bpp else 0
                b = recon[prev_start + x] if y > 0 else 0
                c = recon[prev_start + x - bpp] if (y > 0 and x >= bpp) else 0

                if filter_type == 1:
                    recon_val = (val + a) & 0xFF
                elif filter_type == 2:
                    recon_val = (val + b) & 0xFF
                elif filter_type == 3:
                    recon_val = (val + ((a + b) >> 1)) & 0xFF
                elif filter_type == 4:
                    recon_val = (val + _paeth_predictor(a, b, c)) & 0xFF
                else:
                    return None
                recon[row_start + x] = recon_val

        if bpp == 3:
            return width, height, bytes(recon)

        rgb = bytearray(width * height * 3)
        rgb[0::3] = recon[0::4]
        rgb[1::3] = recon[1::4]
        rgb[2::3] = recon[2::4]
        return width, height, bytes(rgb)
    except Exception:
        return None


def _decode_netpbm_bytes(raw):
    """Pure-Python decoder for P3, P5, P6 Netpbm (.ppm, .pgm, .pbm, .pnm)."""
    try:
        magic = raw[:2]
        if magic not in (b"P1", b"P2", b"P3", b"P4", b"P5", b"P6"):
            return None
        pos = 2
        tokens = []
        n = len(raw)
        while len(tokens) < (2 if magic in (b"P1", b"P4") else 3) and pos < n:
            b = raw[pos:pos + 1]
            if b in b" \t\r\n":
                pos += 1
            elif b == b"#":
                nl = raw.find(b"\n", pos)
                pos = n if nl == -1 else nl + 1
            else:
                start = pos
                while pos < n and raw[pos:pos + 1] not in b" \t\r\n#":
                    pos += 1
                tokens.append(raw[start:pos].decode("ascii"))
        # Skip single whitespace byte before binary raster
        if pos < n and raw[pos:pos + 1] in b" \t\r\n":
            pos += 1

        width = int(tokens[0])
        height = int(tokens[1])
        maxval = int(tokens[2]) if len(tokens) > 2 else 1
        if width <= 0 or height <= 0 or maxval <= 0:
            return None

        if magic == b"P6" and maxval == 255:
            expected = width * height * 3
            if len(raw) - pos >= expected:
                return width, height, raw[pos:pos + expected]
        if magic == b"P5" and maxval == 255:
            expected = width * height
            if len(raw) - pos >= expected:
                rgb = bytearray(expected * 3)
                g = raw[pos:pos + expected]
                for i, v in enumerate(g):
                    rgb[i * 3] = v
                    rgb[i * 3 + 1] = v
                    rgb[i * 3 + 2] = v
                return width, height, bytes(rgb)
        if magic == b"P3":
            vals = [int(t) for t in raw[pos:].decode("ascii", errors="ignore").split()]
            if len(vals) >= width * height * 3:
                scale = 255.0 / maxval
                rgb = bytes(min(255, int(v * scale)) for v in vals[:width * height * 3])
                return width, height, rgb
        return None
    except Exception:
        return None


def _decode_bmp_bytes(raw):
    """Pure-Python decoder for uncompressed 24/32-bit BMP/DIB."""
    try:
        if raw[:2] != b"BM" or len(raw) < 54:
            return None
        pixel_offset = struct.unpack("<I", raw[10:14])[0]
        width, height_signed = struct.unpack("<ii", raw[18:26])
        bpp, comp = struct.unpack("<HI", raw[28:34])
        if comp != 0 or bpp not in (24, 32) or width <= 0 or height_signed == 0:
            return None
        top_down = height_signed < 0
        height = abs(height_signed)
        bypp = bpp // 8
        row_stride = ((width * bpp + 31) // 32) * 4
        if pixel_offset + row_stride * height > len(raw):
            return None
        out = bytearray(width * height * 3)
        for y in range(height):
            src_y = y if top_down else (height - 1 - y)
            row_start = pixel_offset + src_y * row_stride
            dst_start = y * width * 3
            for x in range(width):
                s = row_start + x * bypp
                d = dst_start + x * 3
                out[d] = raw[s + 2]
                out[d + 1] = raw[s + 1]
                out[d + 2] = raw[s]
        return width, height, bytes(out)
    except Exception:
        return None


def _decode_tga_bytes(raw):
    """Pure-Python decoder for uncompressed true-color TGA (type 2, 24/32-bit)."""
    try:
        if len(raw) < 18:
            return None
        id_len = raw[0]
        color_map_type = raw[1]
        img_type = raw[2]
        width, height = struct.unpack("<HH", raw[12:16])
        bpp = raw[16]
        desc = raw[17]
        if color_map_type != 0 or img_type != 2 or bpp not in (24, 32) or width <= 0 or height <= 0:
            return None
        bypp = bpp // 8
        offset = 18 + id_len
        if offset + width * height * bypp > len(raw):
            return None
        top_origin = bool(desc & 0x20)
        out = bytearray(width * height * 3)
        for y in range(height):
            src_y = y if top_origin else (height - 1 - y)
            row_start = offset + src_y * width * bypp
            dst_start = y * width * 3
            for x in range(width):
                s = row_start + x * bypp
                d = dst_start + x * 3
                out[d] = raw[s + 2]
                out[d + 1] = raw[s + 1]
                out[d + 2] = raw[s]
        return width, height, bytes(out)
    except Exception:
        return None


def _extract_largest_embedded_jpeg(raw):
    """Extracts largest embedded JPEG preview stream inside Camera RAW files."""
    best = None
    pos = 0
    while True:
        soi = raw.find(b"\xff\xd8\xff", pos)
        if soi == -1:
            break
        eoi = raw.find(b"\xff\xd9", soi + 3)
        if eoi == -1:
            break
        candidate = raw[soi:eoi + 2]
        if len(candidate) > 4096 and (best is None or len(candidate) > len(best)):
            best = candidate
        pos = eoi + 2
    return best


def _decode_via_ffmpeg_file(file_path):
    if not FFMPEG_BIN:
        return None
    try:
        proc = subprocess.run(
            [
                FFMPEG_BIN, "-nostdin", "-threads", "1", "-v", "error", "-i", str(file_path),
                "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "image2pipe", "-vcodec", "ppm", "-"
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=15,
            creationflags=_NO_WINDOW_FLAGS,
        )
        if proc.returncode == 0 and proc.stdout:
            res = _decode_netpbm_bytes(proc.stdout)
            if res is not None:
                return res
            return decode_png_rgb_bytes(proc.stdout)
    except Exception as exc:
        _ = exc
    return None


def _decode_via_ffmpeg_bytes(raw_bytes, ext=".bin"):
    if not FFMPEG_BIN:
        return None
    tmp_path = None
    try:
        suffix = ext if ext.startswith(".") else f".{ext}"
        cache_dir: Path = get_extension_userdata_dir() / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp_file: Path = cache_dir / f".dec_ff_{int(time.time() * 1000)}_{os.getpid()}{suffix}"
        tmp_file.write_bytes(raw_bytes)
        tmp_path = str(tmp_file)
        return _decode_via_ffmpeg_file(tmp_path)
    except Exception:
        return None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError as exc:
                _ = exc


def decode_image_rgb_bytes(raw_bytes, ext=""):
    """
    Decodes raw image file bytes across PNG, JPEG variants, WebP, AVIF, HEIF,
    JXL, JPEG2000, TIFF, BMP/DIB, Netpbm, TGA, PCX, and Camera RAW into (width, height, rgb_bytes).
    """
    ext = (ext or "").lower()

    if HAS_PIL and ext not in RAW_EXTENSIONS:
        try:
            with Image.open(BytesIO(raw_bytes)) as img:
                rgb_img = img.convert("RGB")
                return rgb_img.width, rgb_img.height, rgb_img.tobytes()
        except Exception as exc:
            _ = exc

    if raw_bytes[:8] == b"\x89PNG\r\n\x1a\n":
        res = decode_png_rgb_bytes(raw_bytes)
        if res is not None:
            return res

    if raw_bytes[:2] in (b"P1", b"P2", b"P3", b"P4", b"P5", b"P6"):
        res = _decode_netpbm_bytes(raw_bytes)
        if res is not None:
            return res

    if raw_bytes[:2] == b"BM":
        res = _decode_bmp_bytes(raw_bytes)
        if res is not None:
            return res

    if ext == ".tga":
        res = _decode_tga_bytes(raw_bytes)
        if res is not None:
            return res

    # For Camera RAW, try rawpy or extract embedded JPEG preview first
    if ext in RAW_EXTENSIONS:
        if HAS_RAWPY:
            tmp_path = None
            try:
                cache_dir = get_extension_userdata_dir() / "cache"
                cache_dir.mkdir(parents=True, exist_ok=True)
                tmp_file = cache_dir / f".dec_raw_{int(time.time() * 1000)}_{os.getpid()}{ext}"
                tmp_file.write_bytes(raw_bytes)
                tmp_path = str(tmp_file)
                with rawpy.imread(tmp_path) as raw_img:
                    arr = raw_img.postprocess(use_camera_wb=True, half_size=True)
                    h, w = arr.shape[0], arr.shape[1]
                    return w, h, arr.tobytes()
            except Exception as exc:
                _ = exc
            finally:
                if tmp_path and os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError as exc:
                        _ = exc

        embedded_jpg = _extract_largest_embedded_jpeg(raw_bytes)
        if embedded_jpg:
            res = decode_image_rgb_bytes(embedded_jpg, ".jpg")
            if res is not None:
                return res

    # Universal FFmpeg fallback handles JPG/WebP/TIFF/BMP/TGA/PCX/JP2/AVIF/HEIC/Netpbm
    return _decode_via_ffmpeg_bytes(raw_bytes, ext or ".img")


def decode_image_rgb(file_path):
    """
    Unified file-path decoder returning (width, height, rgb_bytes) across all supported
    image formats (Pillow + plugins, rawpy, pure-Python PNG/BMP/TGA/Netpbm, and FFmpeg fallback).
    """
    ext = os.path.splitext(file_path)[1].lower()

    if HAS_PIL and ext not in RAW_EXTENSIONS:
        try:
            with Image.open(file_path) as img:
                rgb_img = img.convert("RGB")
                return rgb_img.width, rgb_img.height, rgb_img.tobytes()
        except Exception as exc:
            _ = exc

    if HAS_RAWPY and ext in RAW_EXTENSIONS:
        try:
            with rawpy.imread(file_path) as raw_img:
                arr = raw_img.postprocess(use_camera_wb=True, half_size=True)
                h, w = arr.shape[0], arr.shape[1]
                return w, h, arr.tobytes()
        except Exception as exc:
            _ = exc

    try:
        with open(file_path, "rb") as f:
            raw = f.read()
    except Exception:
        return None

    res = decode_image_rgb_bytes(raw, ext=ext)
    if res is not None:
        return res

    return _decode_via_ffmpeg_file(file_path)


def encode_png_rgb(width, height, rgb_bytes, compress_level=1):
    raw_rows = bytearray()
    stride = width * 3
    for y in range(height):
        # Filter type 0 (None)
        raw_rows.append(0)
        start = y * stride
        raw_rows.extend(rgb_bytes[start:start + stride])

    compressed = zlib.compress(bytes(raw_rows), level=compress_level)

    def make_chunk(chunk_type, data):
        chunk = chunk_type + data
        crc = zlib.crc32(chunk) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + make_chunk(b"IHDR", ihdr)
        + make_chunk(b"IDAT", compressed)
        + make_chunk(b"IEND", b"")
    )


def get_image_dimensions(file_path):
    if HAS_PIL:
        try:
            with Image.open(file_path) as img:
                return img.size
        except Exception as exc:
            _ = exc

    decoded = decode_image_rgb(file_path)
    if decoded is not None:
        return decoded[0], decoded[1]
    return 0, 0


ORIENTATION_LABELS = (
    "",
    "Rotated 90°",
    "Rotated 180°",
    "Rotated 270°",
    "Flipped H",
    "Flipped H + 90°",
    "Flipped V",
    "Flipped H + 270°",
)


def _compute_dhash_from_pil_gray(gray_img):
    resized = gray_img.resize((9, 8), Image.Resampling.BILINEAR)
    pixels = list(resized.getdata())
    decimal_value = 0
    for row in range(8):
        base = row * 9
        for col in range(8):
            bit = 1 if pixels[base + col] > pixels[base + col + 1] else 0
            decimal_value = (decimal_value << 1) | bit
    return f"{decimal_value:016x}"


def _dhash_from_luma_buffer(width, height, lum_buf, orient_idx=0):
    """
    Computes 64-bit dHash for any of the 8 dihedral orientations (0..7)
    over a flat grayscale luminance array of shape (width, height).
    """
    is_flipped_h = orient_idx >= 4
    # 0=0 deg, 1=90 deg CW, 2=180 deg, 3=270 deg CW
    rot_steps = orient_idx % 4
    out_w = height if rot_steps in (1, 3) else width
    out_h = width if rot_steps in (1, 3) else height

    def oriented_lum(px, py):
        if rot_steps == 0:
            fx, fy = px, py
        elif rot_steps == 1:
            # 90° CW: (x, y) in out -> (y, H - 1 - x) in source
            fx, fy = py, height - 1 - px
        elif rot_steps == 2:
            fx, fy = width - 1 - px, height - 1 - py
        else:
            # 270° CW: (x, y) in out -> (W - 1 - y, x) in source
            fx, fy = width - 1 - py, px

        if is_flipped_h:
            fx = width - 1 - fx
        fx = max(0, min(width - 1, fx))
        fy = max(0, min(height - 1, fy))
        return lum_buf[fy * width + fx]

    gray_9x8 = [0.0] * 72
    for row in range(8):
        src_y = ((row + 0.5) / 8.0) * out_h - 0.5
        y0 = max(0, min(out_h - 1, int(src_y)))
        y1 = max(0, min(out_h - 1, y0 + 1))
        wy = src_y - y0
        for col in range(9):
            src_x = ((col + 0.5) / 9.0) * out_w - 0.5
            x0 = max(0, min(out_w - 1, int(src_x)))
            x1 = max(0, min(out_w - 1, x0 + 1))
            wx = src_x - x0
            top = oriented_lum(x0, y0) * (1.0 - wx) + oriented_lum(x1, y0) * wx
            bot = oriented_lum(x0, y1) * (1.0 - wx) + oriented_lum(x1, y1) * wx
            gray_9x8[row * 9 + col] = top * (1.0 - wy) + bot * wy

    decimal_value = 0
    for row in range(8):
        base = row * 9
        for col in range(8):
            bit = 1 if gray_9x8[base + col] > gray_9x8[base + col + 1] else 0
            decimal_value = (decimal_value << 1) | bit
    return f"{decimal_value:016x}"


def generate_orientation_dhashes(file_path):
    """
    Returns all 8 dihedral orientation 64-bit dHashes for `file_path`:
      [rot0, rot90_cw, rot180, rot270_cw, flip_h, flip_h+rot90_cw, flip_v, flip_h+rot270_cw]
    Index 0 is identical to generate_dhash(file_path).
    Returns None if file cannot be decoded.
    """
    if HAS_PIL:
        try:
            with Image.open(file_path) as img:
                img.verify()
            with Image.open(file_path) as img:
                gray = img.convert("L")
                h0 = _compute_dhash_from_pil_gray(gray)
                max_side = max(gray.width, gray.height)
                if max_side > 128:
                    scale = 128.0 / max_side
                    sw = max(16, int(round(gray.width * scale)))
                    sh = max(16, int(round(gray.height * scale)))
                    work = gray.resize((sw, sh), Image.Resampling.BILINEAR)
                else:
                    work = gray

                flipped = work.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                hashes = [
                    h0,
                    _compute_dhash_from_pil_gray(work.transpose(Image.Transpose.ROTATE_270)),
                    _compute_dhash_from_pil_gray(work.transpose(Image.Transpose.ROTATE_180)),
                    _compute_dhash_from_pil_gray(work.transpose(Image.Transpose.ROTATE_90)),
                    _compute_dhash_from_pil_gray(flipped),
                    _compute_dhash_from_pil_gray(flipped.transpose(Image.Transpose.ROTATE_270)),
                    _compute_dhash_from_pil_gray(work.transpose(Image.Transpose.FLIP_TOP_BOTTOM)),
                    _compute_dhash_from_pil_gray(flipped.transpose(Image.Transpose.ROTATE_90)),
                ]
                return hashes
        except Exception as exc:
            _ = exc

    decoded = decode_image_rgb(file_path)
    if decoded is None:
        return None
    width, height, rgb = decoded
    lum_buf = [
        0.299 * rgb[i] + 0.587 * rgb[i + 1] + 0.114 * rgb[i + 2]
        for i in range(0, len(rgb), 3)
    ]
    return [_dhash_from_luma_buffer(width, height, lum_buf, idx) for idx in range(8)]


def generate_dhash(file_path):
    hashes = generate_orientation_dhashes(file_path)
    return hashes[0] if hashes else None

