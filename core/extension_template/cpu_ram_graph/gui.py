from __future__ import annotations
import os
from typing import Any, Dict, List, Optional, Tuple
from PySide6.QtCore import Qt, QTimer, QPointF
from PySide6.QtGui import QColor, QPainter, QPen, QPaintEvent, QPolygonF
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QFrame,
    QGraphicsDropShadowEffect,
)
from core.notification import center_widget_on_cursor_screen, load_ethorax_icon
from core.theme import color_with_alpha, get_colors, theme_manager


# Display title populated during template scaffolding
DISPLAY_NAME: str = "__DISPLAY_NAME__"


def _sample_cpu_ram() -> Tuple[float, float]:
    # Cross-platform lightweight CPU & RAM percentage sampler
    try:
        psutil_mod = __import__("psutil")
        return (
            float(psutil_mod.cpu_percent(interval=None)),
            float(psutil_mod.virtual_memory().percent),
        )
    except Exception:
        cpu_pct: float = 22.0
    cpu_pct = 22.0
    ram_pct: float = 48.0
    if hasattr(os, "getloadavg"):
        try:
            load1, _, _ = os.getloadavg()
            cores: int = os.cpu_count() or 1
            cpu_pct = min(100.0, max(2.0, (load1 / cores) * 100.0))
        except Exception:
            cpu_pct = 22.0
    if os.path.isfile("/proc/meminfo"):
        try:
            mem_info: Dict[str, int] = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as fh:
                for line in fh:
                    parts = line.split(":")
                    if len(parts) == 2:
                        mem_info[parts[0].strip()] = int(parts[1].strip().split()[0])
            total: int = mem_info.get("MemTotal", 1)
            avail: int = mem_info.get("MemAvailable", total // 2)
            ram_pct = ((total - avail) / float(total)) * 100.0
        except Exception:
            ram_pct = 48.0
    return round(cpu_pct, 1), round(ram_pct, 1)


class ResourceGraphCanvas(QWidget):
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(180)
        self.cpu_history: List[float] = [15.0] * 30
        self.ram_history: List[float] = [45.0] * 30

    def push_sample(self, cpu_val: float, ram_val: float) -> None:
        # Appends latest CPU and RAM percentages to rolling 30-point window
        self.cpu_history = (self.cpu_history + [cpu_val])[-30:]
        self.ram_history = (self.ram_history + [ram_val])[-30:]
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        c: Dict[str, str] = get_colors()
        painter: QPainter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w: int = self.width()
        h: int = self.height()

        painter.fillRect(0, 0, w, h, QColor(c["bg_canvas"]))
        grid_color: QColor = QColor(c["text_muted"])
        grid_color.setAlpha(40)
        grid_pen: QPen = QPen(grid_color, 1, Qt.PenStyle.DashLine)
        painter.setPen(grid_pen)
        for pct in (0.25, 0.5, 0.75):
            y_line: int = int(h * pct)
            painter.drawLine(0, y_line, w, y_line)

        def _draw_series(data: List[float], color: QColor) -> None:
            if len(data) < 2:
                return
            pen: QPen = QPen(color, 2.2)
            painter.setPen(pen)
            pts: List[QPointF] = []
            step_x: float = w / float(len(data) - 1)
            for idx, val in enumerate(data):
                x_pt: float = idx * step_x
                y_pt: float = h - ((min(100.0, max(0.0, val)) / 100.0) * (h - 16)) - 8
                pts.append(QPointF(x_pt, y_pt))
            painter.drawPolyline(QPolygonF(pts))

        _draw_series(self.cpu_history, QColor(c["accent"]))
        _draw_series(self.ram_history, QColor(c["secondary_fg"]))
        painter.end()


class CPURAMGraphWidget(QWidget):
    _active_instances: List[CPURAMGraphWidget] = []

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowIcon(load_ethorax_icon())
        self.setFixedSize(460, 330)
        self._init_ui()
        self._apply_theme_styles()
        theme_manager.theme_changed.connect(self._apply_theme_styles)
        CPURAMGraphWidget._active_instances.append(self)

        self.timer: QTimer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        self._tick()

    def _init_ui(self) -> None:
        outer: QVBoxLayout = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)

        self.card: QFrame = QFrame(self)
        self.card.setObjectName("cpuRamCard")
        shadow: QGraphicsDropShadowEffect = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(24)
        shadow.setColor(QColor(0, 0, 0, 180))
        shadow.setOffset(0, 6)
        self.card.setGraphicsEffect(shadow)

        layout: QVBoxLayout = QVBoxLayout(self.card)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)

        header: QHBoxLayout = QHBoxLayout()
        title_text: str = (
            DISPLAY_NAME
            if not DISPLAY_NAME.startswith("__")
            else "CPU & RAM Usage Graph"
        )
        self.title_lbl: QLabel = QLabel(title_text)
        self.title_lbl.setObjectName("cpuRamTitle")
        header.addWidget(self.title_lbl)
        header.addStretch()

        self.btn_close: QPushButton = QPushButton("Close")
        self.btn_close.setObjectName("cpuRamCloseBtn")
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.clicked.connect(self._close_window)
        header.addWidget(self.btn_close)
        layout.addLayout(header)

        self.canvas: ResourceGraphCanvas = ResourceGraphCanvas(self.card)
        layout.addWidget(self.canvas, 1)

        self.lbl_stats: QLabel = QLabel("CPU: --%  |  RAM: --%")
        self.lbl_stats.setObjectName("cpuRamStats")
        self.lbl_stats.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.lbl_stats)

        outer.addWidget(self.card)

    def _apply_theme_styles(self, _theme_payload: Optional[Dict[str, Any]] = None) -> None:
        c: Dict[str, str] = get_colors()
        self.card.setStyleSheet(
            f"""
            QFrame#cpuRamCard {{
                background-color: {color_with_alpha(c["bg_surface"], 0.96)};
                border: 1px solid {color_with_alpha(c["accent"], 0.38)};
                border-radius: 14px;
            }}
            QLabel#cpuRamTitle {{
                color: {c["text_primary"]};
                font-size: 15px;
                font-weight: 700;
                background: transparent;
                border: none;
            }}
            QPushButton#cpuRamCloseBtn {{
                background-color: {c["error_bg"]};
                color: {c["error"]};
                border: 1px solid {c["error_border"]};
                border-radius: 6px;
                padding: 4px 10px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#cpuRamCloseBtn:hover {{
                background-color: {c["error_fill"]};
                color: {c["on_error"]};
            }}
            QLabel#cpuRamStats {{
                color: {c["accent"]};
                font-size: 12px;
                font-weight: 600;
                background: transparent;
                border: none;
            }}
            """
        )
        self.canvas.update()

    def _tick(self) -> None:
        cpu_v, ram_v = _sample_cpu_ram()
        self.canvas.push_sample(cpu_v, ram_v)
        self.lbl_stats.setText(f"CPU: {cpu_v:.1f}%   ·   RAM: {ram_v:.1f}%")

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        center_widget_on_cursor_screen(self)

    def _close_window(self) -> None:
        self.timer.stop()
        try:
            theme_manager.theme_changed.disconnect(self._apply_theme_styles)
        except Exception:
            pass
        if self in CPURAMGraphWidget._active_instances:
            CPURAMGraphWidget._active_instances.remove(self)
        self.close()
