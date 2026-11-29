from __future__ import annotations
import sys
from typing import Any, Dict, Tuple
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel
from core.notification import ETHORAX_WORDMARK_SVG, load_svg_pixmap
from core.settings import get_app_metadata


def build_left_pane_footer() -> Tuple[QFrame, QLabel]:
    # Builds the Left Pane footer bar with brand wordmark, version, and OS tag
    footer_box: QFrame = QFrame()
    footer_box.setObjectName("leftFooterBox")
    footer_layout: QHBoxLayout = QHBoxLayout(footer_box)
    footer_layout.setContentsMargins(2, 6, 2, 2)
    footer_layout.setSpacing(8)

    logo_lbl: QLabel = QLabel()
    scaled_pix: QPixmap = load_svg_pixmap(ETHORAX_WORDMARK_SVG, height=18)
    if not scaled_pix.isNull():
        logo_lbl.setPixmap(scaled_pix)
    else:
        logo_lbl.setText("ETHORAX")
        logo_lbl.setObjectName("brandLogoFallback")
    footer_layout.addWidget(logo_lbl)

    meta: Dict[str, Any] = get_app_metadata()
    version_str: str = str(meta.get("version", "1.0.0"))
    version_lbl: QLabel = QLabel(f"v{version_str}")
    version_lbl.setObjectName("brandVersionLabel")
    footer_layout.addWidget(version_lbl)
    footer_layout.addStretch()

    platform_tag: QLabel = QLabel("Win32" if sys.platform == "win32" else "Linux")
    platform_tag.setObjectName("brandPlatformLabel")
    footer_layout.addWidget(platform_tag)

    return footer_box, version_lbl
