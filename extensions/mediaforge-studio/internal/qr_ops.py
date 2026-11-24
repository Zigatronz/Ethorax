from __future__ import annotations

import base64
import os
from pathlib import Path
import platform
import shutil
import subprocess
import time

from internal.hasher import decode_image_rgb, decode_image_rgb_bytes, encode_png_rgb
from internal.settings import get_extension_userdata_dir

try:
    import qrcode
    HAS_QRCODE = True
except ImportError:
    qrcode = None
    HAS_QRCODE = False

try:
    import cv2
    import numpy as np
    HAS_CV2 = True
except ImportError:
    cv2 = None
    np = None
    HAS_CV2 = False

try:
    from pyzbar.pyzbar import decode as pyzbar_decode
    HAS_PYZBAR = True
except ImportError:
    pyzbar_decode = None
    HAS_PYZBAR = False

ZBARIMG_BIN = shutil.which("zbarimg")
_NO_WINDOW_FLAGS: int = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


# --- Pure-Python ISO/IEC 18004 QR Code Encoder (Versions 1-40, Byte Mode, ECC L/M/Q/H) ---
_ECC_CODEWORDS_PER_BLOCK = {
    "L": [
        -1, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18, 20, 24, 26, 30, 22, 24, 28,
        30, 28, 28, 28, 28, 30, 30, 26, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30,
        30, 30, 30, 30, 30,
    ],
    "M": [
        -1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28,
        26, 26, 26, 26, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28,
        28, 28, 28, 28, 28,
    ],
    "Q": [
        -1, 13, 22, 18, 26, 18, 24, 18, 22, 20, 24, 28, 26, 24, 20, 30, 24, 28,
        28, 26, 30, 28, 30, 30, 30, 30, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30,
        30, 30, 30, 30, 30,
    ],
    "H": [
        -1, 17, 28, 22, 16, 22, 28, 26, 26, 24, 28, 24, 28, 22, 24, 24, 30, 28,
        28, 26, 28, 30, 24, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30,
        30, 30, 30, 30, 30,
    ],
}

_NUM_ERROR_CORRECTION_BLOCKS = {
    "L": [
        -1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4, 4, 4, 4, 4, 6, 6, 6, 6, 7, 8, 8, 9,
        9, 10, 12, 12, 12, 13, 14, 15, 16, 17, 18, 19, 19, 20, 21, 22, 24, 25,
    ],
    "M": [
        -1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16,
        17, 17, 18, 20, 21, 23, 25, 26, 28, 29, 31, 33, 35, 37, 38, 40, 43, 45,
        47, 49,
    ],
    "Q": [
        -1, 1, 1, 2, 2, 4, 4, 6, 6, 8, 8, 8, 10, 12, 16, 12, 17, 16, 18, 21,
        20, 23, 23, 25, 27, 29, 34, 34, 35, 38, 40, 43, 45, 48, 51, 53, 56, 59,
        62, 65, 68,
    ],
    "H": [
        -1, 1, 1, 2, 4, 4, 4, 5, 6, 8, 8, 11, 11, 16, 16, 18, 16, 19, 21, 25,
        25, 25, 34, 30, 32, 35, 37, 40, 42, 45, 48, 51, 54, 57, 60, 63, 66, 70,
        74, 77, 81,
    ],
}

_FORMAT_BITS_LEVEL = {"L": 1, "M": 0, "Q": 3, "H": 2}


def _get_num_raw_data_modules(ver):
    result = (16 * ver + 128) * ver + 64
    if ver >= 2:
        num_align = ver // 7 + 2
        result -= (25 * num_align - 10) * num_align - 55
        if ver >= 7:
            result -= 36
    return result


def _get_num_data_codewords(ver, ecc):
    return (
        _get_num_raw_data_modules(ver) // 8
        - _ECC_CODEWORDS_PER_BLOCK[ecc][ver] * _NUM_ERROR_CORRECTION_BLOCKS[ecc][ver]
    )


def _get_alignment_pattern_positions(ver):
    if ver == 1:
        return []
    num_align = ver // 7 + 2
    step = 26 if ver == 32 else ((ver * 4 + num_align * 2 + 1) // (num_align * 2 - 2)) * 2
    result = [6]
    pos = ver * 4 + 10
    for _ in range(num_align - 1):
        result.insert(1, pos)
        pos -= step
    return result


def _rs_multiply(x, y):
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_compute_divisor(degree):
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _rs_multiply(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _rs_multiply(root, 0x02)
    return result


def _rs_compute_remainder(data, divisor):
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _rs_multiply(coef, factor)
    return result


def _append_bits(buf, val, length):
    for i in range(length - 1, -1, -1):
        buf.append((val >> i) & 1)


def _encode_qr_matrix(text, ecc="M"):
    ecc = (ecc or "M").upper()
    if ecc not in _FORMAT_BITS_LEVEL:
        ecc = "M"

    data_bytes = text.encode("utf-8")
    ver = None
    for v in range(1, 41):
        cc_bits = 8 if v <= 9 else 16
        bits_needed = 4 + cc_bits + len(data_bytes) * 8
        if bits_needed <= _get_num_data_codewords(v, ecc) * 8:
            ver = v
            break

    if ver is None:
        raise ValueError("Input text exceeds maximum QR Code capacity.")

    data_cap_bytes = _get_num_data_codewords(ver, ecc)
    data_cap_bits = data_cap_bytes * 8

    bit_buf = []
    # Mode indicator: Byte mode (0100)
    _append_bits(bit_buf, 0b0100, 4)
    cc_bits = 8 if ver <= 9 else 16
    _append_bits(bit_buf, len(data_bytes), cc_bits)
    for b in data_bytes:
        _append_bits(bit_buf, b, 8)

    # Terminator + byte-boundary alignment
    _append_bits(bit_buf, 0, min(4, data_cap_bits - len(bit_buf)))
    _append_bits(bit_buf, 0, (8 - len(bit_buf) % 8) % 8)

    pad_cycle = (0xEC, 0x11)
    pad_idx = 0
    while len(bit_buf) < data_cap_bits:
        _append_bits(bit_buf, pad_cycle[pad_idx], 8)
        pad_idx ^= 1

    data_codewords = [0] * data_cap_bytes
    for i, bit in enumerate(bit_buf):
        data_codewords[i >> 3] |= bit << (7 - (i & 7))

    # Split into blocks and append Reed-Solomon ECC
    num_blocks = _NUM_ERROR_CORRECTION_BLOCKS[ecc][ver]
    block_ecc_len = _ECC_CODEWORDS_PER_BLOCK[ecc][ver]
    raw_codewords = _get_num_raw_data_modules(ver) // 8
    num_short_blocks = num_blocks - raw_codewords % num_blocks
    short_block_len = raw_codewords // num_blocks

    rs_div = _rs_compute_divisor(block_ecc_len)
    blocks = []
    k = 0
    for i in range(num_blocks):
        dat_len = short_block_len - block_ecc_len + (0 if i < num_short_blocks else 1)
        dat = data_codewords[k:k + dat_len]
        k += dat_len
        ecc_bytes = _rs_compute_remainder(dat, rs_div)
        if i < num_short_blocks:
            dat = list(dat) + [None]
        blocks.append((dat, ecc_bytes))

    interleaved = []
    max_dat = max(len(b[0]) for b in blocks)
    for i in range(max_dat):
        for dat, _ in blocks:
            if i < len(dat) and dat[i] is not None:
                interleaved.append(dat[i])
    for i in range(block_ecc_len):
        for _, ecc_b in blocks:
            interleaved.append(ecc_b[i])

    size = ver * 4 + 17
    modules = [[False] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def set_func(x, y, is_dark):
        modules[y][x] = is_dark
        is_func[y][x] = True

    # Timing patterns
    for i in range(size):
        set_func(6, i, i % 2 == 0)
        set_func(i, 6, i % 2 == 0)

    # Finder patterns + separators
    def draw_finder(cx, cy):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                xx, yy = cx + dx, cy + dy
                if 0 <= xx < size and 0 <= yy < size:
                    dist = max(abs(dx), abs(dy))
                    set_func(xx, yy, dist not in (2, 4))

    draw_finder(3, 3)
    draw_finder(size - 4, 3)
    draw_finder(3, size - 4)

    # Alignment patterns
    align_pos = _get_alignment_pattern_positions(ver)
    num_a = len(align_pos)
    for i in range(num_a):
        for j in range(num_a):
            if (i == 0 and j == 0) or (i == 0 and j == num_a - 1) or (i == num_a - 1 and j == 0):
                continue
            cx, cy = align_pos[i], align_pos[j]
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    set_func(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

    # Format info placeholder
    def draw_format_bits(mask_id):
        data_f = (_FORMAT_BITS_LEVEL[ecc] << 3) | mask_id
        rem = data_f
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = ((data_f << 10) | rem) ^ 0x5412

        for i in range(6):
            set_func(8, i, bool((bits >> i) & 1))
        set_func(8, 7, bool((bits >> 6) & 1))
        set_func(8, 8, bool((bits >> 7) & 1))
        set_func(7, 8, bool((bits >> 8) & 1))
        for i in range(9, 15):
            set_func(14 - i, 8, bool((bits >> i) & 1))

        for i in range(8):
            set_func(size - 1 - i, 8, bool((bits >> i) & 1))
        for i in range(8, 15):
            set_func(8, size - 15 + i, bool((bits >> i) & 1))
        set_func(8, size - 8, True)

    draw_format_bits(0)

    # Version info for v >= 7
    if ver >= 7:
        rem = ver
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        vbits = (ver << 12) | rem
        for i in range(18):
            bit = bool((vbits >> i) & 1)
            a = size - 11 + (i % 3)
            b = i // 3
            set_func(a, b, bit)
            set_func(b, a, bit)

    # Place data codewords in zigzag pattern (skipping vertical timing column 6)
    bit_idx = 0
    total_bits = len(interleaved) * 8
    upward = True
    right = size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            y = (size - 1 - vert) if upward else vert
            for j in range(2):
                x = right - j
                if not is_func[y][x]:
                    dark = False
                    if bit_idx < total_bits:
                        dark = bool((interleaved[bit_idx >> 3] >> (7 - (bit_idx & 7))) & 1)
                        bit_idx += 1
                    modules[y][x] = dark
        upward = not upward
        right -= 2

    # Apply and evaluate all 8 mask patterns
    def apply_mask(mask_id):
        for y in range(size):
            for x in range(size):
                if is_func[y][x]:
                    continue
                if mask_id == 0:
                    inv = (x + y) % 2 == 0
                elif mask_id == 1:
                    inv = y % 2 == 0
                elif mask_id == 2:
                    inv = x % 3 == 0
                elif mask_id == 3:
                    inv = (x + y) % 3 == 0
                elif mask_id == 4:
                    inv = (x // 3 + y // 2) % 2 == 0
                elif mask_id == 5:
                    inv = (x * y) % 2 + (x * y) % 3 == 0
                elif mask_id == 6:
                    inv = ((x * y) % 2 + (x * y) % 3) % 2 == 0
                else:
                    inv = ((x + y) % 2 + (x * y) % 3) % 2 == 0
                if inv:
                    modules[y][x] = not modules[y][x]

    def penalty_score():
        score = 0
        # Rule 1: runs of 5+ same-color modules
        for y in range(size):
            run_color = modules[y][0]
            run_len = 1
            for x in range(1, size):
                if modules[y][x] == run_color:
                    run_len += 1
                    if run_len == 5:
                        score += 3
                    elif run_len > 5:
                        score += 1
                else:
                    run_color = modules[y][x]
                    run_len = 1
        for x in range(size):
            run_color = modules[0][x]
            run_len = 1
            for y in range(1, size):
                if modules[y][x] == run_color:
                    run_len += 1
                    if run_len == 5:
                        score += 3
                    elif run_len > 5:
                        score += 1
                else:
                    run_color = modules[y][x]
                    run_len = 1
        # Rule 2: 2x2 blocks
        for y in range(size - 1):
            for x in range(size - 1):
                c = modules[y][x]
                if c == modules[y][x + 1] == modules[y + 1][x] == modules[y + 1][x + 1]:
                    score += 3
        # Rule 3: finder-like patterns in rows/cols
        pat1 = [True, False, True, True, True, False, True, False, False, False, False]
        pat2 = [False, False, False, False, True, False, True, True, True, False, True]
        for y in range(size):
            row = modules[y]
            for x in range(size - 10):
                seg = row[x:x + 11]
                if seg == pat1 or seg == pat2:
                    score += 40
        for x in range(size):
            col = [modules[y][x] for y in range(size)]
            for y in range(size - 10):
                seg = col[y:y + 11]
                if seg == pat1 or seg == pat2:
                    score += 40
        # Rule 4: dark/light balance
        dark_count = sum(1 for row in modules for cell in row if cell)
        total = size * size
        k_bal = abs(dark_count * 20 - total * 10) // total
        score += k_bal * 10
        return score

    best_mask = 0
    best_penalty = None
    for m in range(8):
        apply_mask(m)
        draw_format_bits(m)
        pen = penalty_score()
        if best_penalty is None or pen < best_penalty:
            best_penalty = pen
            best_mask = m
        apply_mask(m)

    apply_mask(best_mask)
    draw_format_bits(best_mask)
    return ver, modules


def _matrix_to_png_bytes(matrix, scale=8, border=4):
    n = len(matrix)
    total_mod = n + border * 2
    img_size = total_mod * scale
    rgb = bytearray(img_size * img_size * 3)
    # Fill white background
    rgb[:] = b"\xff" * len(rgb)

    black_row = b"\x00" * (scale * 3)
    stride = img_size * 3
    for my, row in enumerate(matrix):
        base_y = (my + border) * scale
        for mx, is_dark in enumerate(row):
            if not is_dark:
                continue
            base_x = (mx + border) * scale * 3
            for sy in range(scale):
                pos = (base_y + sy) * stride + base_x
                rgb[pos:pos + scale * 3] = black_row

    return img_size, img_size, encode_png_rgb(img_size, img_size, bytes(rgb), compress_level=6)


def generate_qr_code(text, ecc="M", scale=None, border=4):
    """
    Generates a scannable QR code PNG for any UTF-8 text/URL.
    Returns dict with png_bytes, data_url, width, height, version, ecc.
    """
    raw_text = str(text or "")
    if not raw_text.strip():
        return {"status": "error", "message": "Enter text or URL to generate a QR code."}

    ecc_clean = (ecc or "M").upper()
    if ecc_clean not in ("L", "M", "Q", "H"):
        ecc_clean = "M"

    try:
        ver, matrix = _encode_qr_matrix(raw_text, ecc=ecc_clean)
        mod_count = len(matrix) + border * 2
        if scale is None:
            # Target crisp ~320-420px output for easy pasting into Discord / MS Paint
            scale = max(4, min(12, 360 // max(1, mod_count)))
        w, h, png_bytes = _matrix_to_png_bytes(matrix, scale=scale, border=border)
        b64 = base64.b64encode(png_bytes).decode("ascii")
        return {
            "status": "success",
            "text": raw_text,
            "version": ver,
            "ecc": ecc_clean,
            "width": w,
            "height": h,
            "size_bytes": len(png_bytes),
            "png_bytes": png_bytes,
            "data_url": f"data:image/png;base64,{b64}",
        }
    except Exception as exc:
        return {"status": "error", "message": f"QR generation failed: {exc}"}


def copy_png_bytes_to_clipboard(png_bytes):
    """
    Copies PNG image bytes directly to the OS clipboard so the user can paste
    into Discord, MS Paint, Slack, etc. Works on Windows, macOS, and Linux.
    """
    if not png_bytes:
        return {"status": "error", "message": "No QR image data to copy."}

    system = platform.system().lower()
    tmp_path = None
    try:
        cache_dir: Path = get_extension_userdata_dir() / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp_file: Path = cache_dir / f".clip_qr_{int(time.time() * 1000)}_{os.getpid()}.png"
        tmp_file.write_bytes(png_bytes)
        tmp_path = str(tmp_file)

        if system == "windows":
            escaped = tmp_path.replace("'", "''")
            ps_script = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "Add-Type -AssemblyName System.Drawing; "
                f"$img = [System.Drawing.Image]::FromFile('{escaped}'); "
                "[System.Windows.Forms.Clipboard]::SetImage($img); "
                "$img.Dispose();"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-STA", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=_NO_WINDOW_FLAGS,
            )
            if proc.returncode == 0:
                return {"status": "success", "method": "windows-powershell"}
            return {"status": "error", "message": proc.stderr.strip() or "Windows clipboard copy failed."}

        if system == "darwin":
            escaped = tmp_path.replace('"', '\\"')
            osa = f'set the clipboard to (read (POSIX file "{escaped}") as «class PNGf»)'
            proc = subprocess.run(["osascript", "-e", osa], capture_output=True, text=True, timeout=10)
            if proc.returncode == 0:
                return {"status": "success", "method": "macos-osascript"}
            return {"status": "error", "message": proc.stderr.strip() or "macOS clipboard copy failed."}

        # Linux: try wl-copy (Wayland) or xclip (X11)
        wl_copy = shutil.which("wl-copy")
        if wl_copy:
            proc = subprocess.run(
                [wl_copy, "--type", "image/png"],
                input=png_bytes,
                capture_output=True,
                timeout=5,
            )
            if proc.returncode == 0:
                return {"status": "success", "method": "wayland-wl-copy"}

        xclip = shutil.which("xclip")
        if xclip:
            proc = subprocess.run(
                [xclip, "-selection", "clipboard", "-t", "image/png", "-i", tmp_path],
                capture_output=True,
                timeout=5,
            )
            if proc.returncode == 0:
                return {"status": "success", "method": "x11-xclip"}

        return {
            "status": "unsupported",
            "message": "No native headless clipboard utility found; use browser clipboard API.",
        }
    except Exception as exc:
        return {"status": "error", "message": str(exc)}
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError as exc:
                _ = exc


def _decode_via_node_jsqr(width, height, rgb_bytes):
    """
    Uses vendored web/js/jsQR.js via Node.js when OpenCV/pyzbar are not installed,
    guaranteeing accurate server-side QR decoding across all image formats.
    """
    node_bin = shutil.which("node")
    jsqr_path = Path(__file__).resolve().parent.parent / "web" / "js" / "jsQR.js"
    if not node_bin or not jsqr_path.exists():
        return None

    rgba = bytearray(width * height * 4)
    rgba[0::4] = rgb_bytes[0::3]
    rgba[1::4] = rgb_bytes[1::3]
    rgba[2::4] = rgb_bytes[2::3]
    rgba[3::4] = b"\xff" * (width * height)

    script = (
        "const fs = require('fs');"
        f"const codeStr = fs.readFileSync({str(jsqr_path)!r}, 'utf8');"
        "const m = { exports: {} };"
        "new Function('module', 'exports', codeStr)(m, m.exports);"
        "const jsQR = typeof m.exports === 'function' ? m.exports : (m.exports && (m.exports.default || m.exports.jsQR));"
        f"const w = {int(width)}, h = {int(height)};"
        "const buf = fs.readFileSync(0);"
        "const arr = new Uint8ClampedArray(buf.buffer, buf.byteOffset, buf.byteLength);"
        "const code = jsQR(arr, w, h, { inversionAttempts: 'attemptBoth' });"
        "if (code && code.data) { process.stdout.write(code.data); }"
    )
    try:
        proc = subprocess.run(
            [node_bin, "-e", script],
            input=bytes(rgba),
            capture_output=True,
            timeout=12,
            creationflags=_NO_WINDOW_FLAGS,
        )
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout.decode("utf-8", errors="replace")
    except Exception as exc:
        _ = exc
    return None


def decode_qr_from_image(file_path=None, raw_bytes=None, ext=".png"):
    """
    Decodes a QR code from an image file path or raw image bytes.
    Tries OpenCV QRCodeDetector, pyzbar, zbarimg CLI, and vendored jsQR via Node.
    """
    t0 = time.perf_counter()
    if file_path and os.path.exists(file_path):
        ext = os.path.splitext(file_path)[1].lower() or ext
        if HAS_CV2:
            try:
                img = cv2.imread(str(file_path))
                if img is not None:
                    det = cv2.QRCodeDetector()
                    text, _, _ = det.detectAndDecode(img)
                    if text:
                        return {
                            "status": "success",
                            "text": text,
                            "engine": "opencv",
                            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                        }
            except Exception as exc:
                _ = exc

        if ZBARIMG_BIN:
            try:
                proc = subprocess.run(
                    [ZBARIMG_BIN, "--raw", "-q", str(file_path)],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    creationflags=_NO_WINDOW_FLAGS,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    return {
                        "status": "success",
                        "text": proc.stdout.strip(),
                        "engine": "zbarimg",
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    }
            except Exception as exc:
                _ = exc

        decoded_rgb = decode_image_rgb(file_path)
    elif raw_bytes:
        decoded_rgb = decode_image_rgb_bytes(raw_bytes, ext=ext)
    else:
        return {"status": "error", "message": "No image provided for QR decoding."}

    if decoded_rgb is None:
        return {"status": "error", "message": "Unable to decode image file."}

    w, h, rgb = decoded_rgb

    if HAS_CV2 and np is not None:
        try:
            arr = np.frombuffer(rgb, dtype=np.uint8).reshape((h, w, 3))
            bgr = arr[:, :, ::-1]
            det = cv2.QRCodeDetector()
            text, _, _ = det.detectAndDecode(bgr)
            if text:
                return {
                    "status": "success",
                    "text": text,
                    "engine": "opencv",
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                }
        except Exception:
            pass

    if HAS_PYZBAR:
        try:
            from PIL import Image
            pil_img = Image.frombytes("RGB", (w, h), rgb)
            res = pyzbar_decode(pil_img)
            if res:
                return {
                    "status": "success",
                    "text": res[0].data.decode("utf-8", errors="replace"),
                    "engine": "pyzbar",
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                }
        except Exception:
            pass

    node_text = _decode_via_node_jsqr(w, h, rgb)
    if node_text:
        return {
            "status": "success",
            "text": node_text,
            "engine": "jsqr",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    return {"status": "not_found", "message": "No QR code detected in this image."}
