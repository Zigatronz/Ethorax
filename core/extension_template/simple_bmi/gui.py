from __future__ import annotations
import json
from pathlib import Path
from typing import Any, Dict, List, Optional
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QFrame,
    QGraphicsDropShadowEffect,
)
from core.extension_manager import get_userdata_path
from core.notification import center_widget_on_cursor_screen, load_ethorax_icon
from core.theme import color_with_alpha, get_colors, theme_manager


# Display title populated during template scaffolding
DISPLAY_NAME: str = "__DISPLAY_NAME__"


class BMICalculatorWidget(QWidget):
    _active_instances: List[BMICalculatorWidget] = []

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowIcon(load_ethorax_icon())
        self.setFixedSize(400, 340)
        self.storage_dir: Path = get_userdata_path()
        self._init_ui()
        self._apply_theme_styles()
        theme_manager.theme_changed.connect(self._apply_theme_styles)
        BMICalculatorWidget._active_instances.append(self)

    def _init_ui(self) -> None:
        outer: QVBoxLayout = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)

        self.card: QFrame = QFrame(self)
        self.card.setObjectName("bmiCard")
        shadow: QGraphicsDropShadowEffect = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(24)
        shadow.setColor(QColor(0, 0, 0, 180))
        shadow.setOffset(0, 6)
        self.card.setGraphicsEffect(shadow)

        layout: QVBoxLayout = QVBoxLayout(self.card)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        header: QHBoxLayout = QHBoxLayout()
        title_text: str = (
            DISPLAY_NAME
            if not DISPLAY_NAME.startswith("__")
            else "Simple BMI Calculator"
        )
        self.title_lbl: QLabel = QLabel(title_text)
        self.title_lbl.setObjectName("bmiTitle")
        header.addWidget(self.title_lbl)
        header.addStretch()

        self.btn_close: QPushButton = QPushButton("Close")
        self.btn_close.setObjectName("bmiCloseBtn")
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.clicked.connect(self._close_window)
        header.addWidget(self.btn_close)
        layout.addLayout(header)

        layout.addWidget(QLabel("Height (cm):"))
        self.edit_height: QLineEdit = QLineEdit()
        self.edit_height.setPlaceholderText("e.g. 175")
        layout.addWidget(self.edit_height)

        layout.addWidget(QLabel("Weight (kg):"))
        self.edit_weight: QLineEdit = QLineEdit()
        self.edit_weight.setPlaceholderText("e.g. 70")
        layout.addWidget(self.edit_weight)

        self.btn_calc: QPushButton = QPushButton("Calculate BMI")
        self.btn_calc.setObjectName("bmiCalcBtn")
        self.btn_calc.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_calc.clicked.connect(self._calculate_bmi)
        layout.addWidget(self.btn_calc)

        # Output on footer
        self.lbl_footer: QLabel = QLabel("Enter height and weight to calculate BMI.")
        self.lbl_footer.setObjectName("bmiFooter")
        self.lbl_footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.lbl_footer)

        outer.addWidget(self.card)

    def _apply_theme_styles(self, _theme_payload: Optional[Dict[str, Any]] = None) -> None:
        c: Dict[str, str] = get_colors()
        self.card.setStyleSheet(
            f"""
            QFrame#bmiCard {{
                background-color: {color_with_alpha(c["bg_surface"], 0.96)};
                border: 1px solid {color_with_alpha(c["accent"], 0.38)};
                border-radius: 14px;
            }}
            QLabel {{
                color: {c["text_secondary"]};
                font-size: 13px;
                background: transparent;
                border: none;
            }}
            QLabel#bmiTitle {{
                font-size: 16px;
                font-weight: 700;
                color: {c["accent"]};
            }}
            QLineEdit {{
                background-color: {c["bg_input"]};
                border: 1px solid {c["border"]};
                border-radius: 8px;
                padding: 8px 12px;
                color: {c["text_primary"]};
                font-size: 13px;
            }}
            QLineEdit:focus {{
                background-color: {c["bg_input_focus"]};
                border: 1px solid {c["border_focus"]};
            }}
            QPushButton#bmiCloseBtn {{
                background-color: {c["error_bg"]};
                color: {c["error"]};
                border: 1px solid {c["error_border"]};
                border-radius: 6px;
                padding: 4px 10px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#bmiCloseBtn:hover {{
                background-color: {c["error_fill"]};
                color: {c["on_error"]};
            }}
            QPushButton#bmiCalcBtn {{
                background-color: {c["primary"]};
                color: {c["on_primary"]};
                border-radius: 8px;
                padding: 10px;
                font-weight: 700;
                font-size: 13px;
                border: none;
            }}
            QPushButton#bmiCalcBtn:hover {{
                background-color: {c["primary_hover"]};
            }}
            QPushButton#bmiCalcBtn:pressed {{
                background-color: {c["primary_active"]};
            }}
            QLabel#bmiFooter {{
                background-color: {c["accent_muted"]};
                color: {c["accent_bright"]};
                border: 1px solid {color_with_alpha(c["accent"], 0.30)};
                border-radius: 8px;
                padding: 8px;
                font-size: 12px;
                font-weight: 600;
            }}
            """
        )

    def _calculate_bmi(self) -> None:
        try:
            h_cm: float = float(self.edit_height.text().strip())
            w_kg: float = float(self.edit_weight.text().strip())
            if h_cm <= 0 or w_kg <= 0:
                raise ValueError("Positive values required")
            bmi: float = w_kg / ((h_cm / 100.0) ** 2)
            category: str = "Normal"
            if bmi < 18.5:
                category = "Underweight"
            elif bmi >= 25.0 and bmi < 30.0:
                category = "Overweight"
            elif bmi >= 30.0:
                category = "Obese"
            self.lbl_footer.setText(f"BMI: {bmi:.1f} ({category})")
            with open(self.storage_dir / "bmi_history.json", "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "height_cm": h_cm,
                        "weight_kg": w_kg,
                        "bmi": round(bmi, 2),
                        "category": category,
                    },
                    fh,
                    indent=4,
                )
        except Exception:
            self.lbl_footer.setText("Invalid input. Please enter numeric height and weight.")

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        center_widget_on_cursor_screen(self)

    def _close_window(self) -> None:
        try:
            theme_manager.theme_changed.disconnect(self._apply_theme_styles)
        except Exception:
            pass
        if self in BMICalculatorWidget._active_instances:
            BMICalculatorWidget._active_instances.remove(self)
        self.close()
