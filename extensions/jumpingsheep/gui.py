from PySide6.QtWidgets import QWidget, QVBoxLayout, QLabel, QPushButton
from PySide6.QtCore import Qt
from extensions.jumpingsheep.main import count_sheep


class SheepWindow(QWidget):
    # GUI displaying sheep counting outputs
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Jumping Sheep Counter")
        self.setFixedSize(350, 250)
        self.setStyleSheet("background-color: #141418; color: #30D158;")

        layout = QVBoxLayout(self)

        self.display_label = QLabel("Click button to count sheep! 🐑", self)
        self.display_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.display_label)

        self.count_btn = QPushButton("Count 5 Sheep", self)
        self.count_btn.setStyleSheet("background-color: #30D158; color: #000000; padding: 10px; font-weight: bold;")
        self.count_btn.clicked.connect(self.on_count)
        layout.addWidget(self.count_btn)

    def on_count(self) -> None:
        # Executes sheep counter logic
        result = count_sheep(5)
        self.display_label.setText(result)


def show_sheep_window() -> None:
    # Helper to instantiate GUI
    win = SheepWindow()
    win.show()