from __future__ import annotations
from pathlib import Path
from typing import Any, List, Optional
from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPixmap, QWheelEvent
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from core.notification import fit_overlay_to_cursor_screen
from core.theme import color_with_alpha, get_colors


class ImagePreviewDialog(QDialog):
    # Full-screen dark lightbox modal with scroll-to-zoom and Left/Right image gallery navigation
    def __init__(
        self,
        image_path: Path,
        image_list: Optional[List[Path]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._image_list: List[Path] = [Path(p) for p in (image_list or [image_path])]
        if not self._image_list:
            self._image_list = [Path(image_path)]

        resolved_target: str = str(Path(image_path).resolve())
        self._current_index: int = 0
        for idx, cand in enumerate(self._image_list):
            if str(cand.resolve()) == resolved_target:
                self._current_index = idx
                break

        self._zoom_factor: float = 1.0
        self._fit_mode: bool = True
        self._original_pixmap: QPixmap = QPixmap()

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
        outer.setContentsMargins(32, 32, 32, 32)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)

        c = get_colors()
        self._backdrop: QFrame = QFrame(self)
        self._backdrop.setObjectName("imagePreviewCard")
        self._backdrop.setMinimumSize(max(520, int(self.width() * 0.72)), max(400, int(self.height() * 0.72)))
        self._backdrop.setMaximumSize(max(620, int(self.width() * 0.92)), max(480, int(self.height() * 0.90)))
        self._backdrop.setStyleSheet(
            f"""
            QFrame#imagePreviewCard {{
                background-color: {color_with_alpha(c['bg_surface'], 0.97)};
                border: 1px solid {color_with_alpha(c['accent'], 0.45)};
                border-radius: 14px;
            }}
            """
        )
        card_layout: QVBoxLayout = QVBoxLayout(self._backdrop)
        card_layout.setContentsMargins(16, 12, 16, 16)
        card_layout.setSpacing(10)

        hdr_row: QHBoxLayout = QHBoxLayout()
        hdr_row.setSpacing(8)

        self._lbl_title: QLabel = QLabel("")
        self._lbl_title.setStyleSheet(
            f"color: {c['text_primary']}; font-size: 12px; font-weight: 700; font-family: monospace; background: transparent; border: none;"
        )
        hdr_row.addWidget(self._lbl_title, 1)

        self._lbl_zoom: QLabel = QLabel("Fit")
        self._lbl_zoom.setStyleSheet(
            f"color: {c['accent_bright']}; font-size: 11px; font-weight: 700; font-family: monospace; "
            f"background-color: {c['bg_elevated']}; border: 1px solid {c['border']}; border-radius: 5px; padding: 3px 8px;"
        )
        hdr_row.addWidget(self._lbl_zoom)

        nav_btn_style: str = (
            f"QPushButton {{ background-color: {c['bg_elevated']}; color: {c['text_primary']}; "
            f"border: 1px solid {c['border']}; border-radius: 6px; padding: 4px 10px; "
            "font-size: 11px; font-weight: 600; }"
            f"QPushButton:hover {{ background-color: {c['accent_muted']}; border-color: {c['accent']}; }}"
            f"QPushButton:disabled {{ color: {c['text_disabled']}; border-color: {c['border_subtle']}; }}"
        )

        btn_zoom_out: QPushButton = QPushButton("-")
        btn_zoom_out.setToolTip("Zoom out (Scroll Down)")
        btn_zoom_out.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_zoom_out.setStyleSheet(nav_btn_style)
        btn_zoom_out.clicked.connect(lambda: self._adjust_zoom(1.0 / 1.2))
        hdr_row.addWidget(btn_zoom_out)

        btn_fit: QPushButton = QPushButton("Fit")
        btn_fit.setToolTip("Fit image to preview frame")
        btn_fit.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_fit.setStyleSheet(nav_btn_style)
        btn_fit.clicked.connect(self._reset_fit_zoom)
        hdr_row.addWidget(btn_fit)

        btn_zoom_in: QPushButton = QPushButton("+")
        btn_zoom_in.setToolTip("Zoom in (Scroll Up)")
        btn_zoom_in.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_zoom_in.setStyleSheet(nav_btn_style)
        btn_zoom_in.clicked.connect(lambda: self._adjust_zoom(1.2))
        hdr_row.addWidget(btn_zoom_in)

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

        viewer_row: QHBoxLayout = QHBoxLayout()
        viewer_row.setSpacing(10)

        self._btn_prev: QPushButton = QPushButton("‹")
        self._btn_prev.setFixedSize(40, 72)
        self._btn_prev.setToolTip("Previous / older image (Left Arrow)")
        self._btn_prev.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_prev.setStyleSheet(
            f"QPushButton {{ background-color: {c['bg_elevated']}; color: {c['text_primary']}; "
            f"border: 1px solid {c['border']}; border-radius: 8px; font-size: 24px; font-weight: 700; }}"
            f"QPushButton:hover {{ background-color: {c['accent_muted']}; border-color: {c['accent']}; }}"
            f"QPushButton:disabled {{ color: {c['text_disabled']}; background-color: {c['bg_canvas']}; }}"
        )
        self._btn_prev.clicked.connect(self._show_previous_image)
        viewer_row.addWidget(self._btn_prev, 0, Qt.AlignmentFlag.AlignVCenter)

        self._scroll_area: QScrollArea = QScrollArea(self._backdrop)
        self._scroll_area.setWidgetResizable(False)
        self._scroll_area.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._scroll_area.setStyleSheet(
            f"QScrollArea {{ background-color: {c['bg_canvas']}; border: 1px solid {c['border_subtle']}; border-radius: 8px; }}"
        )
        self._scroll_area.viewport().installEventFilter(self)

        self._img_lbl: QLabel = QLabel()
        self._img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._img_lbl.setStyleSheet("background: transparent; border: none;")
        self._img_lbl.installEventFilter(self)
        self._scroll_area.setWidget(self._img_lbl)
        viewer_row.addWidget(self._scroll_area, 1)

        self._btn_next: QPushButton = QPushButton("›")
        self._btn_next.setFixedSize(40, 72)
        self._btn_next.setToolTip("Next / latest image (Right Arrow)")
        self._btn_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_next.setStyleSheet(self._btn_prev.styleSheet())
        self._btn_next.clicked.connect(self._show_next_image)
        viewer_row.addWidget(self._btn_next, 0, Qt.AlignmentFlag.AlignVCenter)

        card_layout.addLayout(viewer_row, 1)
        outer.addWidget(self._backdrop)

        self._load_current_image()

    def _compute_fit_zoom(self) -> float:
        if self._original_pixmap.isNull():
            return 1.0
        vp = self._scroll_area.viewport()
        avail_w: int = max(320, (vp.width() if vp is not None and vp.width() > 60 else int(self.width() * 0.72)) - 20)
        avail_h: int = max(240, (vp.height() if vp is not None and vp.height() > 60 else int(self.height() * 0.68)) - 20)
        pw: int = max(1, self._original_pixmap.width())
        ph: int = max(1, self._original_pixmap.height())
        return min(1.0, avail_w / float(pw), avail_h / float(ph))

    def _load_current_image(self) -> None:
        current_path: Path = self._image_list[self._current_index]
        self._original_pixmap = QPixmap(str(current_path))
        self._fit_mode = True
        self._zoom_factor = self._compute_fit_zoom()

        total: int = len(self._image_list)
        counter_str: str = f"  [{self._current_index + 1}/{total}]" if total > 1 else ""
        if not self._original_pixmap.isNull():
            dim_text: str = f"{self._original_pixmap.width()} x {self._original_pixmap.height()} px"
            self._lbl_title.setText(f"Image  {current_path.name}  ({dim_text}){counter_str}")
        else:
            self._lbl_title.setText(f"Image  {current_path.name}  (Unavailable){counter_str}")

        show_arrows: bool = total > 1
        self._btn_prev.setVisible(show_arrows)
        self._btn_next.setVisible(show_arrows)
        self._btn_prev.setEnabled(self._current_index > 0)
        self._btn_next.setEnabled(self._current_index < (total - 1))
        self._render_scaled_pixmap()

    def _render_scaled_pixmap(self) -> None:
        c = get_colors()
        current_path: Path = self._image_list[self._current_index]
        if self._original_pixmap.isNull():
            self._img_lbl.setPixmap(QPixmap())
            self._img_lbl.setText(f"Could not load image:\n{current_path}")
            self._img_lbl.setStyleSheet(f"color: {c['text_muted']}; font-size: 13px; padding: 28px; background: transparent;")
            self._img_lbl.adjustSize()
            self._lbl_zoom.setText("--")
            return

        self._img_lbl.setText("")
        self._img_lbl.setStyleSheet("background: transparent; border: none;")
        scale: float = self._compute_fit_zoom() if self._fit_mode else self._zoom_factor
        scale = max(0.15, min(6.0, float(scale)))
        self._zoom_factor = scale

        target_w: int = max(16, int(round(self._original_pixmap.width() * scale)))
        target_h: int = max(16, int(round(self._original_pixmap.height() * scale)))
        scaled_pix: QPixmap = self._original_pixmap.scaled(
            target_w,
            target_h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._img_lbl.setPixmap(scaled_pix)
        self._img_lbl.resize(scaled_pix.size())
        pct: int = int(round(scale * 100.0))
        self._lbl_zoom.setText(f"Fit ({pct}%)" if self._fit_mode else f"{pct}%")

    def _adjust_zoom(self, multiplier: float) -> None:
        if self._original_pixmap.isNull():
            return
        self._fit_mode = False
        self._zoom_factor = max(0.15, min(6.0, self._zoom_factor * multiplier))
        self._render_scaled_pixmap()

    def _reset_fit_zoom(self) -> None:
        self._fit_mode = True
        self._render_scaled_pixmap()

    def _show_previous_image(self) -> None:
        if self._current_index > 0:
            self._current_index -= 1
            self._load_current_image()

    def _show_next_image(self) -> None:
        if self._current_index < (len(self._image_list) - 1):
            self._current_index += 1
            self._load_current_image()

    def eventFilter(self, watched: Any, event: Any) -> bool:
        if event is not None and event.type() == QEvent.Type.Wheel:
            if isinstance(event, QWheelEvent):
                delta_y: int = int(event.angleDelta().y())
                if delta_y > 0:
                    self._adjust_zoom(1.15)
                elif delta_y < 0:
                    self._adjust_zoom(1.0 / 1.15)
                event.accept()
                return True
        if event is not None and event.type() == QEvent.Type.Resize:
            if watched is self._scroll_area.viewport() and self._fit_mode:
                self._render_scaled_pixmap()
        return super().eventFilter(watched, event)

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
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.accept()
            event.accept()
            return
        if key == Qt.Key.Key_Left:
            self._show_previous_image()
            event.accept()
            return
        if key == Qt.Key.Key_Right:
            self._show_next_image()
            event.accept()
            return
        if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self._adjust_zoom(1.2)
            event.accept()
            return
        if key == Qt.Key.Key_Minus:
            self._adjust_zoom(1.0 / 1.2)
            event.accept()
            return
        if key == Qt.Key.Key_0:
            self._reset_fit_zoom()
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
