from __future__ import annotations

import base64
from io import BytesIO
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Optional, Tuple

from internal.hasher import HAS_PIL, decode_image_rgb, encode_png_rgb
from internal.settings import resolve_trash_dir

if HAS_PIL:
    from PIL import Image


def delete_file_safely(file_path: str, trash_dir_name: str = "trash") -> Tuple[bool, Optional[str]]:
    try:
        src: Path = Path(file_path)
        if not src.exists():
            return False, None
        trash_dir: Path = resolve_trash_dir(trash_dir_name)
        trash_dir.mkdir(parents=True, exist_ok=True)
        unique_name: str = f"{int(time.time() * 1000)}_{src.name}"
        dest: Path = trash_dir / unique_name
        shutil.move(str(src), str(dest))
        return True, str(dest)
    except Exception:
        return False, None


def restore_file_from_trash(trash_path, original_path):
    """
    Restores a previously soft-deleted file from ./trash/ back to its original path.
    """
    try:
        src = Path(trash_path)
        dst = Path(original_path)
        if not src.exists():
            return False
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return True
    except Exception:
        return False


def permanent_delete_file(trash_path):
    """
    Permanently removes a trashed file from disk.
    """
    try:
        if not trash_path:
            return True
        p = Path(trash_path)
        if p.exists() and p.is_file():
            p.unlink()
        return True
    except Exception:
        return False


def open_file_externally(file_path: str) -> None:
    try:
        if os.path.exists(file_path):
            if hasattr(os, "startfile"):
                os.startfile(os.path.normpath(file_path))
            else:
                subprocess.Popen(["xdg-open", os.path.normpath(file_path)])
    except Exception:
        return


def reveal_file_in_explorer(file_path: str) -> None:
    try:
        if os.path.exists(file_path):
            if os.name == "nt":
                subprocess.run(["explorer.exe", "/select,", os.path.normpath(file_path)])
            else:
                subprocess.Popen(["xdg-open", os.path.dirname(os.path.normpath(file_path))])
    except Exception:
        return


def generate_base64_thumbnail(file_path, max_width=200):
    if HAS_PIL:
        try:
            with Image.open(file_path) as img:
                aspect_ratio = img.height / img.width
                target_height = max(1, int(max_width * aspect_ratio))
                img.thumbnail((max_width, target_height), Image.Resampling.BILINEAR)
                buffered = BytesIO()
                img.convert("RGB").save(buffered, format="JPEG", quality=75)
                img_str = base64.b64encode(buffered.getvalue()).decode("utf-8")
                return f"data:image/jpeg;base64,{img_str}"
        except Exception as exc:
            _ = exc

    decoded = decode_image_rgb(file_path)
    if decoded is None:
        return ""
    width, height, rgb = decoded
    target_w = min(max_width, width)
    target_h = max(1, int(round((height / width) * target_w)))
    out_rgb = bytearray(target_w * target_h * 3)

    for ty in range(target_h):
        sy = min(height - 1, int((ty / target_h) * height))
        for tx in range(target_w):
            sx = min(width - 1, int((tx / target_w) * width))
            s_idx = (sy * width + sx) * 3
            t_idx = (ty * target_w + tx) * 3
            out_rgb[t_idx:t_idx + 3] = rgb[s_idx:s_idx + 3]

    thumb_bytes = encode_png_rgb(target_w, target_h, bytes(out_rgb), compress_level=6)
    img_str = base64.b64encode(thumb_bytes).decode("utf-8")
    return f"data:image/png;base64,{img_str}"
