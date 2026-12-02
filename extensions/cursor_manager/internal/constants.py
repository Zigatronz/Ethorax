from __future__ import annotations

from typing import Dict, List, Tuple

SYSTEM_CURSOR_IDS: Dict[str, int] = {
    "OCR_NORMAL": 32512,
    "OCR_IBEAM": 32513,
    "OCR_WAIT": 32514,
    "OCR_CROSS": 32515,
    "OCR_UP": 32516,
    "OCR_SIZENWSE": 32642,
    "OCR_SIZENESW": 32643,
    "OCR_SIZEWE": 32644,
    "OCR_SIZENS": 32645,
    "OCR_SIZEALL": 32646,
    "OCR_NO": 32648,
    "OCR_HAND": 32649,
    "OCR_APPSTARTING": 32650,
    "OCR_HELP": 32651,
}

CURSOR_SLOTS: List[Tuple[str, str]] = [
    ("OCR_NORMAL", "Normal Select"),
    ("OCR_HELP", "Help Select"),
    ("OCR_APPSTARTING", "Working in Background"),
    ("OCR_WAIT", "Busy"),
    ("OCR_CROSS", "Precision Select"),
    ("OCR_IBEAM", "Text Select"),
    ("OCR_NO", "Unavailable"),
    ("OCR_SIZENS", "Vertical Resize"),
    ("OCR_SIZEWE", "Horizontal Resize"),
    ("OCR_SIZENWSE", "Diagonal Resize 1"),
    ("OCR_SIZENESW", "Diagonal Resize 2"),
    ("OCR_SIZEALL", "Move"),
    ("OCR_UP", "Alternate Select"),
    ("OCR_HAND", "Link Select"),
]

# Mapping from Windows OCR slot IDs to primary XCursor name and aliases
XCURSOR_NAMES: Dict[str, List[str]] = {
    "OCR_NORMAL": ["default", "left_ptr", "arrow", "top_left_arrow"],
    "OCR_HELP": ["help", "question_arrow", "left_ptr_help", "whats_this"],
    "OCR_APPSTARTING": ["progress", "left_ptr_watch", "half-busy"],
    "OCR_WAIT": ["wait", "watch"],
    "OCR_CROSS": ["crosshair", "cross", "tcross"],
    "OCR_IBEAM": ["text", "xterm", "ibeam"],
    "OCR_NO": ["not-allowed", "no-drop", "crossed_circle", "forbidden"],
    "OCR_SIZENS": ["ns-resize", "sb_v_double_arrow", "v_double_arrow", "size_ver"],
    "OCR_SIZEWE": ["ew-resize", "sb_h_double_arrow", "h_double_arrow", "size_hor"],
    "OCR_SIZENWSE": ["nwse-resize", "bd_double_arrow", "size_fdiag"],
    "OCR_SIZENESW": ["nesw-resize", "fd_double_arrow", "size_bdiag"],
    "OCR_SIZEALL": ["all-scroll", "fleur", "move", "size_all"],
    "OCR_UP": ["up-arrow", "center_ptr"],
    "OCR_HAND": ["pointer", "hand2", "hand1", "pointing_hand"],
}

SUPPORTED_EXTENSIONS = {".cur", ".ani"}
