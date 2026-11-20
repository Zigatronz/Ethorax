from __future__ import annotations
import json
from pathlib import Path
from typing import List, Optional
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
        self.setFixedSize(400, 340)
        self.storage_dir: Path = get_userdata_path()
        self._init_ui()
        BMICalculatorWidget._active_instances.append(self)

    def _init_ui(self) -> None:
        outer: QVBoxLayout = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)

        card: QFrame = QFrame(self)
        card.setStyleSheet(
            """
            QFrame {
                background-color: rgba(15, 20, 30, 0.96);
                border: 1px solid rgba(56, 189, 248, 0.35);
                border-radius: 14px;
            }
            QLabel {
                color: #e2e8f0;
                font-size: 13px;
                border: none;
            }
            QLineEdit {
                background-color: #0b0d14;
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 8px;
                padding: 8px 12px;
                color: #f8fafc;
                font-size: 13px;
            }
            """
        )
        shadow: QGraphicsDropShadowEffect = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(24)
        shadow.setColor(QColor(0, 0, 0, 180))
        shadow.setOffset(0, 6)
        card.setGraphicsEffect(shadow)

        layout: QVBoxLayout = QVBoxLayout(card)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        header: QHBoxLayout = QHBoxLayout()
        title_text: str = (
            DISPLAY_NAME
            if not DISPLAY_NAME.startswith("__")
            else "Simple BMI Calculator"
        )
        title: QLabel = QLabel(title_text)
        title.setStyleSheet("font-size: 16px; font-weight: 700; color: #38bdf8;")
        header.addWidget(title)
        header.addStretch()

        btn_close: QPushButton = QPushButton("Close")
        btn_close.setStyleSheet(
            "background: rgba(239, 68, 68, 0.2); color: #fca5a5; "
            "border-radius: 6px; padding: 4px 10px; font-size: 12px; border: none;"
        )
        btn_close.clicked.connect(self._close_window)
        header.addWidget(btn_close)
        layout.addLayout(header)

        layout.addWidget(QLabel("Height (cm):"))
        self.edit_height: QLineEdit = QLineEdit()
        self.edit_height.setPlaceholderText("e.g. 175")
        layout.addWidget(self.edit_height)

        layout.addWidget(QLabel("Weight (kg):"))
        self.edit_weight: QLineEdit = QLineEdit()
        self.edit_weight.setPlaceholderText("e.g. 70")
        layout.addWidget(self.edit_weight)

        btn_calc: QPushButton = QPushButton("Calculate BMI")
        btn_calc.setStyleSheet(
            "background-color: #0284c7; color: #ffffff; border-radius: 8px; "
            "padding: 10px; font-weight: 700; font-size: 13px; border: none;"
        )
        btn_calc.clicked.connect(self._calculate_bmi)
        layout.addWidget(btn_calc)

        # Output on footer
        self.lbl_footer: QLabel = QLabel("Enter height and weight to calculate BMI.")
        self.lbl_footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_footer.setStyleSheet(
            "background-color: rgba(56, 189, 248, 0.1); color: #38bdf8; "
            "border-radius: 8px; padding: 8px; font-size: 12px; font-weight: 600;"
        )
        layout.addWidget(self.lbl_footer)

        outer.addWidget(card)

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

    def _close_window(self) -> None:
        if self in BMICalculatorWidget._active_instances:
            BMICalculatorWidget._active_instances.remove(self)
        self.close()
