from __future__ import annotations
from pathlib import Path
from typing import Any, Optional
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from core.notification import fit_overlay_to_cursor_screen
from core.theme import color_with_alpha, get_colors


class ImagePreviewDialog(QDialog):
    # Full-screen dark lightbox modal for single-click image enlargement
    def __init__(self, image_path: Path, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._image_path: Path = image_path
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setModal(True)

        # Size backdrop to active cursor monitor so lightbox centers cleanly
        fit_overlay_to_cursor_screen(self)

        outer: QVBoxLayout = QVBoxLayout(self)
        outer.setContentsMargins(36, 36, 36, 36)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)

        c = get_colors()
        self._backdrop: QFrame = QFrame(self)
        self._backdrop.setObjectName("imagePreviewCard")
        self._backdrop.setStyleSheet(
            f"""
            QFrame#imagePreviewCard {{
                background-color: {color_with_alpha(c['bg_surface'], 0.96)};
                border: 1px solid {color_with_alpha(c['accent'], 0.45)};
                border-radius: 14px;
            }}
            """
        )
        card_layout: QVBoxLayout = QVBoxLayout(self._backdrop)
        card_layout.setContentsMargins(16, 12, 16, 16)
        card_layout.setSpacing(10)

        pix: QPixmap = QPixmap(str(image_path))
        dim_text: str = f"{pix.width()} x {pix.height()} px" if not pix.isNull() else "Unavailable"

        hdr_row: QHBoxLayout = QHBoxLayout()
        hdr_row.setSpacing(10)

        lbl_title: QLabel = QLabel(f"Image  {image_path.name}  ({dim_text})")
        lbl_title.setStyleSheet(
            f"color: {c['text_primary']}; font-size: 12px; font-weight: 700; font-family: monospace; background: transparent; border: none;"
        )
        hdr_row.addWidget(lbl_title, 1)

        btn_close: QPushButton = QPushButton("Close (Esc)")
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.setStyleSheet(
            f"QPushButton {{ background-color: {c['bg_elevated']}; color: {c['text_primary']}; "
            f"border: 1px solid {c['border']}; border-radius: 6px; padding: 4px 10px; "
            "font-size: 11px; font-weight: 600; }"
            f"QPushButton:hover {{ background-color: {c['error_fill']}; color: {c['on_error']}; border-color: {c['error_border']}; }}"
        )
        btn_close.clicked.connect(self.accept)
        hdr_row.addWidget(btn_close)
        card_layout.addLayout(hdr_row)

        img_lbl: QLabel = QLabel()
        img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        img_lbl.setStyleSheet(f"background-color: {c['bg_canvas']}; border-radius: 8px; padding: 6px;")

        if not pix.isNull():
            max_w: int = max(420, int(self.width() * 0.82))
            max_h: int = max(320, int(self.height() * 0.78))
            if pix.width() > max_w or pix.height() > max_h:
                scaled_pix: QPixmap = pix.scaled(
                    max_w,
                    max_h,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            else:
                scaled_pix = pix
            img_lbl.setPixmap(scaled_pix)
        else:
            img_lbl.setText(f"Could not load image:\n{image_path}")
            img_lbl.setStyleSheet(
                f"color: {c['text_muted']}; font-size: 13px; background-color: {c['bg_canvas']}; border-radius: 8px; padding: 28px;"
            )

        card_layout.addWidget(img_lbl)
        outer.addWidget(self._backdrop)

    def paintEvent(self, event: Any) -> None:
        # Renders semi-transparent themed backdrop behind the centered image preview card
        c = get_colors()
        bg_col: QColor = QColor(c["bg_canvas"])
        bg_col.setAlpha(210)
        painter: QPainter = QPainter(self)
        painter.fillRect(self.rect(), bg_col)
        painter.end()
        super().paintEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        # Clicking outside the centered preview card closes the lightbox cleanly
        if not self._backdrop.geometry().contains(event.pos()):
            self.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.accept()
            event.accept()
            return
        super().keyPressEvent(event)


class ClickableImageLabel(QLabel):
    # Thumbnail image widget that emits clicked(resolved_path) on single left-click
    clicked: Signal = Signal(str)

    def __init__(
        self,
        resolved_path: Path,
        display_label: str = "",
        max_w: int = 160,
        max_h: int = 140,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._resolved_path: str = str(resolved_path)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"Click to enlarge: {display_label or resolved_path.name}")
        self.refresh_theme()
        pix: QPixmap = QPixmap(self._resolved_path)
        if not pix.isNull():
            self.setPixmap(
                pix.scaled(
                    max_w,
                    max_h,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

    def refresh_theme(self) -> None:
        c = get_colors()
        self.setStyleSheet(
            f"""
            QLabel {{
                border: 1px solid {color_with_alpha(c['accent'], 0.42)};
                border-radius: 8px;
                padding: 3px;
                background-color: {c['bg_canvas']};
            }}
            QLabel:hover {{
                border: 1.5px solid {c['accent']};
                background-color: {c['bg_elevated']};
            }}
            """
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._resolved_path)
            event.accept()
            return
        super().mousePressEvent(event)
