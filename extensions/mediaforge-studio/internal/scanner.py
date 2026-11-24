from __future__ import annotations

import os
from pathlib import Path

VALID_EXTENSIONS = {
    # JPEG
    ".jpg", ".jpeg", ".jpe", ".jif", ".jfif", ".jfi", ".pjpeg", ".pjp",
    # PNG
    ".png",
    # WebP
    ".webp",
    # AVIF
    ".avif",
    # HEIF
    ".heif", ".heic",
    # JPEG XL
    ".jxl",
    # JPEG 2000
    ".jp2", ".j2k", ".jpf", ".jpx", ".jpm",
    # TIFF
    ".tiff", ".tif",
    # BMP
    ".bmp", ".dib",
    # Legacy & Netpbm
    ".pbm", ".pgm", ".ppm", ".pnm", ".tga", ".pcx",
    # Camera RAW
    ".raw", ".dng", ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw",
    ".srf", ".sr2", ".raf", ".orf", ".rw2", ".pef",
}

VALID_VIDEO_EXTENSIONS = {
    ".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".flv", ".wmv",
    ".ts", ".mts", ".m2ts", ".3gp", ".ogv", ".mpg", ".mpeg",
}


def sanitize_and_validate_path(input_path_str):
    if not input_path_str or not input_path_str.strip():
        return None
    clean_path = Path(input_path_str.strip()).resolve()
    if clean_path.exists() and clean_path.is_dir():
        return clean_path
    return None


def scan_directory_generator(root_path):
    for dirpath, dirnames, filenames in os.walk(root_path, followlinks=False):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for filename in filenames:
            if filename.startswith("."):
                continue
            ext = os.path.splitext(filename)[1].lower()
            if ext not in VALID_EXTENSIONS:
                continue
            full_path = os.path.join(dirpath, filename)
            try:
                file_size = os.path.getsize(full_path)
                if file_size >= 10240:
                    yield full_path, file_size
            except OSError:
                continue
