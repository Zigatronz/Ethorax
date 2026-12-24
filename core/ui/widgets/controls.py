from __future__ import annotations
from typing import Any, List, Optional
from PySide6.QtCore import Qt, QPoint, QRect, QRectF, QSize, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPainterPath
from PySide6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QLabel, QLayout, QPushButton, QSizePolicy, QWidget
from core.theme import get_colors


def clear_layout(layout: QLayout) -> None:
    # Recursively hides and deletes child widgets without spawning top-level window flashes
    while layout.count() > 0:
        item = layout.takeAt(0)
        if item is None:
            continue
        widget: Optional[QWidget] = item.widget()
        sub_layout: Optional[QLayout] = item.layout()
        if widget is not None:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        elif sub_layout is not None:
            clear_layout(sub_layout)


def style_combobox_popup(combo: QComboBox) -> None:
    # Enforces active Ethorax OKLCH theme on QComboBox popups so OS native palettes never bleed through
    try:
        from core.theme import get_colors

        c = get_colors()
        view = combo.view()
        if view is not None:
            view.setStyleSheet(
                f"""
                QAbstractItemView {{
                    background-color: {c['bg_input']};
                    color: {c['text_primary']};
                    selection-background-color: {c['primary']};
                    selection-color: {c['on_primary']};
                    border: 1px solid {c['border_strong']};
                    outline: none;
                    padding: 4px;
                }}
                QAbstractItemView::item {{
                    padding: 5px 8px;
                    min-height: 22px;
                }}
                QAbstractItemView::item:hover {{
                    background-color: {c['accent_muted']};
                    color: {c['text_primary']};
                }}
                """
            )
            parent_win = view.window()
            if parent_win is not None:
                parent_win.setStyleSheet(f"background-color: {c['bg_input']}; color: {c['text_primary']};")
    except Exception:
        return


class ModernToggleSwitch(QCheckBox):
    # Sleek iOS/macOS style animated pill toggle switch with non-clipping label sizing
    def __init__(self, label_text: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(label_text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet("QCheckBox { font-size: 13px; background: transparent; }")
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        text_w: int = fm.horizontalAdvance(self.text()) if self.text() else 0
        total_w: int = 44 + (12 + text_w + 10 if text_w > 0 else 4)
        total_h: int = max(26, fm.height() + 8)
        return QSize(total_w, total_h)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def hitButton(self, pos: QPoint) -> bool:
        return self.contentsRect().contains(pos)

    def paintEvent(self, _event: Any) -> None:
        painter: QPainter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect: QRect = self.rect()
        pill_w: int = 40
        pill_h: int = 22
        pill_x: int = 2
        pill_y: int = (rect.height() - pill_h) // 2

        from core.theme import get_colors

        c = get_colors()
        track_color: QColor = QColor(c["primary"]) if self.isChecked() else QColor(c["bg_hover"])
        if not self.isEnabled():
            track_color = QColor(c["bg_elevated"])
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_color)
        painter.drawRoundedRect(QRectF(pill_x, pill_y, pill_w, pill_h), pill_h / 2.0, pill_h / 2.0)

        knob_d: int = 16
        knob_y: int = pill_y + (pill_h - knob_d) // 2
        knob_x: int = (pill_x + pill_w - knob_d - 3) if self.isChecked() else (pill_x + 3)
        knob_color: QColor = QColor(c["on_primary"]) if self.isEnabled() else QColor(c["text_disabled"])
        painter.setBrush(knob_color)
        painter.drawEllipse(QRectF(knob_x, knob_y, knob_d, knob_d))

        if self.text():
            text_color: QColor = QColor(c["text_primary"]) if self.isEnabled() else QColor(c["text_disabled"])
            painter.setPen(text_color)
            text_rect: QRect = QRect(pill_x + pill_w + 10, 0, max(0, rect.width() - pill_x - pill_w - 10), rect.height())
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                self.text(),
            )
        painter.end()


class ThreeWayMemoryStatusSwitch(QWidget):
    # Compact 3-way switch ('disabled' / 'enabled' / 'all_time') paired with status text
    status_changed: Signal = Signal(str)

    _MODES: List[str] = ["disabled", "enabled", "all_time"]
    _LABELS: List[str] = ["Disable", "Enable", "All time"]

    def __init__(self, status: str = "enabled", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._index: int = 1
        self._track_width: int = 54
        self._track_height: int = 20
        self._knob_diameter: int = 14
        self._hit_rects: List[tuple[int, int, int, int]] = []

        layout: QHBoxLayout = QHBoxLayout(self)
        layout.setContentsMargins(6, 2, 6, 2)
        layout.setSpacing(8)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._switch_slot: QWidget = QWidget(self)
        self._switch_slot.setFixedSize(self._track_width, self._track_height)
        self._switch_slot.setCursor(Qt.CursorShape.PointingHandCursor)
        layout.addWidget(self._switch_slot)

        self._status_label: QLabel = QLabel("Enable", self)
        self._status_label.setMinimumWidth(52)
        layout.addWidget(self._status_label)

        self.setStatus(status, emit_signal=False)

    def status(self) -> str:
        return self._MODES[self._index]

    def setStatus(self, raw_status: str, emit_signal: bool = True) -> None:
        token: str = str(raw_status or "enabled").strip().lower()
        if token in ("disable", "disabled", "off", "0"):
            new_idx = 0
        elif token in ("all_time", "all time", "alltime", "always", "pinned", "2"):
            new_idx = 2
        else:
            new_idx = 1

        changed: bool = new_idx != self._index
        self._index = new_idx
        self._status_label.setText(self._LABELS[self._index])
        self._apply_label_style()
        self.update()
        if changed and emit_signal:
            self.status_changed.emit(self.status())

    def _apply_label_style(self) -> None:
        c = get_colors()
        if self._index == 0:
            fg = c["text_muted"]
            weight = "500"
        elif self._index == 2:
            fg = c["accent"]
            weight = "700"
        else:
            fg = c["success"]
            weight = "600"
        self._status_label.setStyleSheet(
            f"color: {fg}; font-size: 11px; font-weight: {weight}; background: transparent; border: none;"
        )

    def _compute_zones(self) -> List[tuple[int, int, int, int]]:
        seg_w: int = self._track_width // 3
        return [
            (0, 0, seg_w, self._track_height),
            (seg_w, 0, seg_w, self._track_height),
            (seg_w * 2, 0, self._track_width - (seg_w * 2), self._track_height),
        ]

    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            slot_pos = self._switch_slot.mapFrom(self, pos)
            if self._switch_slot.rect().contains(slot_pos):
                for idx, (zx, zy, zw, zh) in enumerate(self._compute_zones()):
                    if zx <= slot_pos.x() < zx + zw and zy <= slot_pos.y() < zy + zh:
                        self.setStatus(self._MODES[idx], emit_signal=True)
                        return
            # Clicking the text label cycles Disable -> Enable -> All time -> Disable
            self.setStatus(self._MODES[(self._index + 1) % 3], emit_signal=True)
            return
        super().mousePressEvent(event)

    def paintEvent(self, event: Any) -> None:
        super().paintEvent(event)
        self._apply_label_style()
        c = get_colors()
        painter: QPainter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        top_left = self._switch_slot.mapTo(self, self._switch_slot.rect().topLeft())
        tx: float = float(top_left.x())
        ty: float = float(top_left.y())
        tw: float = float(self._track_width)
        th: float = float(self._track_height)
        radius: float = th / 2.0

        if self._index == 0:
            track_bg = QColor(c["bg_elevated"])
            border_col = QColor(c["border"])
            knob_col = QColor(c["text_muted"])
            knob_x = tx + 3.0
        elif self._index == 2:
            track_bg = QColor(c["accent_muted"])
            border_col = QColor(c["accent"])
            knob_col = QColor(c["accent"])
            knob_x = tx + tw - self._knob_diameter - 3.0
        else:
            track_bg = QColor(c["primary"])
            border_col = QColor(c["primary"])
            knob_col = QColor(c["on_primary"])
            knob_x = tx + (tw - self._knob_diameter) / 2.0

        track_path: QPainterPath = QPainterPath()
        track_path.addRoundedRect(tx, ty, tw, th, radius, radius)
        painter.fillPath(track_path, track_bg)
        painter.setPen(border_col)
        painter.drawPath(track_path)

        # Subtle position markers along the 3-way rail
        marker_y: float = ty + th / 2.0
        painter.setPen(QColor(c["border_strong"]))
        for pos_ratio in (0.22, 0.50, 0.78):
            painter.drawPoint(int(tx + tw * pos_ratio), int(marker_y))

        knob_y: float = ty + (th - self._knob_diameter) / 2.0
        painter.setBrush(knob_col)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(int(knob_x), int(knob_y), self._knob_diameter, self._knob_diameter)
        painter.end()


def build_centered_plus_icon(color_hex: str = "#cbd5e1", size: int = 18) -> QIcon:
    # Renders a geometrically centered crisp vector '+' QIcon so font ascender/descender metrics never offset it
    px_size: int = max(14, int(size))
    pixmap: QPixmap = QPixmap(px_size, px_size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter: QPainter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen: QPen = QPen(QColor(color_hex))
    pen.setWidthF(2.2)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)

    mid: float = px_size / 2.0
    margin: float = max(2.5, px_size * 0.22)
    painter.drawLine(QPoint(int(round(margin)), int(round(mid))), QPoint(int(round(px_size - margin)), int(round(mid))))
    painter.drawLine(QPoint(int(round(mid)), int(round(margin))), QPoint(int(round(mid)), int(round(px_size - margin))))
    painter.end()

    return QIcon(pixmap)


def render_qr_pixmap(qr_text: str, size: int = 230) -> Optional[QPixmap]:
    # Renders a scannable black-on-white QR code QPixmap from raw QR payload text using qrcode or segno
    clean_text: str = str(qr_text or "").strip()
    if not clean_text:
        return None

    matrix: Optional[List[List[bool]]] = None
    try:
        import qrcode
        from qrcode.constants import ERROR_CORRECT_M

        qr_obj = qrcode.QRCode(
            version=None,
            error_correction=ERROR_CORRECT_M,
            box_size=1,
            border=2,
        )
        qr_obj.add_data(clean_text)
        qr_obj.make(fit=True)
        matrix = [[bool(cell) for cell in row] for row in qr_obj.get_matrix()]
    except ImportError:
        try:
            import segno

            seg = segno.make(clean_text)
            raw_rows = list(seg.matrix)
            border_pad: int = 2
            cols: int = len(raw_rows[0]) if raw_rows else 0
            padded: List[List[bool]] = []
            empty_row: List[bool] = [False] * (cols + border_pad * 2)
            for _ in range(border_pad):
                padded.append(list(empty_row))
            for r in raw_rows:
                padded.append(([False] * border_pad) + [bool(c) for c in r] + ([False] * border_pad))
            for _ in range(border_pad):
                padded.append(list(empty_row))
            matrix = padded
        except ImportError:
            return None
    except Exception:
        return None

    if not matrix or not matrix[0]:
        return None

    modules: int = len(matrix)
    target_px: int = max(120, int(size))
    cell_px: int = max(2, target_px // modules)
    canvas_px: int = cell_px * modules

    pixmap: QPixmap = QPixmap(canvas_px, canvas_px)
    pixmap.fill(QColor("#ffffff"))

    painter: QPainter = QPainter(pixmap)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#000000"))

    for r_idx, row in enumerate(matrix):
        y_pos: int = r_idx * cell_px
        for c_idx, is_dark in enumerate(row):
            if is_dark:
                painter.drawRect(c_idx * cell_px, y_pos, cell_px, cell_px)
    painter.end()

    if canvas_px != target_px:
        return pixmap.scaled(
            target_px,
            target_px,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
    return pixmap

class JoinedSplitButton(QWidget):
    # Composite pill button with a primary action and dropdown trigger.

    clicked: Signal = Signal()
    dropdown_clicked: Signal = Signal()

    def __init__(
        self,
        text: str = "Run",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)

        self.setSizePolicy(
            QSizePolicy.Policy.Minimum,
            QSizePolicy.Policy.Fixed,
        )

        layout: QHBoxLayout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.primary_button: QPushButton = QPushButton(text, self)
        self.primary_button.setObjectName("joinedPrimary")
        self.primary_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.primary_button.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        self.primary_button.setFixedHeight(44)
        self.primary_button.clicked.connect(self.clicked.emit)

        self.arrow_button: QPushButton = QPushButton(self)
        self.arrow_button.setObjectName("joinedArrow")
        self.arrow_button.setAccessibleName("Thinking effort options")
        self.arrow_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.arrow_button.setFixedSize(38, 44)

        colors = get_colors()
        arrow_pixmap: QPixmap = QPixmap(16, 16)
        arrow_pixmap.fill(Qt.GlobalColor.transparent)

        painter: QPainter = QPainter(arrow_pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(
            QPen(QColor(colors["on_primary"]), 1.8)
        )
        painter.drawLine(QPoint(3, 5), QPoint(8, 10))
        painter.drawLine(QPoint(8, 10), QPoint(13, 5))
        painter.end()

        self.arrow_button.setIcon(QIcon(arrow_pixmap))
        self.arrow_button.setIconSize(QSize(16, 16))
        self.arrow_button.clicked.connect(self.dropdown_clicked.emit)

        layout.addWidget(self.primary_button, 1)
        layout.addWidget(self.arrow_button)

        self.setFixedHeight(44)
        self._base_stylesheet: str = ""
        self.setStyleSheet("")

    def setText(self, text: str) -> None:
        self.primary_button.setText(text)

    def text(self) -> str:
        return self.primary_button.text()

    def setToolTip(self, text: str) -> None:
        super().setToolTip(text)
        self.primary_button.setToolTip(text)
        self.arrow_button.setToolTip(text)

    def setDropDownVisible(self, visible: bool) -> None:
        self.arrow_button.setVisible(visible)
        self.setStyleSheet(self._base_stylesheet)
    

    def setStyleSheet(self, stylesheet: str) -> None:
        self._base_stylesheet = stylesheet
        colors = get_colors()

        split_mode = not self.arrow_button.isHidden()

        primary_right_radius = "0px" if split_mode else "10px"
        primary_left_radius = "10px"

        joined_stylesheet = (
            stylesheet
            + f"""
            QPushButton#joinedPrimary {{
                border-top-left-radius: {primary_left_radius};
                border-bottom-left-radius: {primary_left_radius};
                border-top-right-radius: {primary_right_radius};
                border-bottom-right-radius: {primary_right_radius};
                border-right: none;
                min-height: 44px;
                max-height: 44px;
            }}
            QPushButton#joinedArrow {{
                border-top-left-radius: 0px;
                border-bottom-left-radius: 0px;
                border-top-right-radius: 10px;
                border-bottom-right-radius: 10px;
                border-left: 1px solid {colors["border_strong"]};
                padding: 0px;
                min-width: 38px;
                max-width: 38px;
                min-height: 44px;
                max-height: 44px;
            }}
            """
        )
        super().setStyleSheet(joined_stylesheet)
    
