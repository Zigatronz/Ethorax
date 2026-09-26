from PySide6.QtWidgets import QWidget, QVBoxLayout, QLabel, QPushButton
from PySide6.QtCore import Qt
from extensions.cookiejar.main import read_jar, add_cookie


class CookieJarWindow(QWidget):
    # Standalone GUI component for interacting with the cookie jar
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Cookie Jar")
        self.setFixedSize(300, 200)
        self.setStyleSheet("background-color: #1E1E24; color: #FFFFFF;")

        layout = QVBoxLayout(self)

        self.label = QLabel(self)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setStyleSheet("font-size: 16px; font-weight: bold;")
        layout.addWidget(self.label)

        self.add_btn = QPushButton("Add Cookie 🍪", self)
        self.add_btn.setStyleSheet("background-color: #0A84FF; padding: 10px; font-weight: bold;")
        self.add_btn.clicked.connect(self.on_add_cookie)
        layout.addWidget(self.add_btn)

        self.update_display()

    def update_display(self) -> None:
        # Updates screen text from disk state
        data = read_jar()
        self.label.setText(f"Cookies in Jar: {data.get('count', 0)}")

    def on_add_cookie(self) -> None:
        # Triggers cookie count increment
        add_cookie(1)
        self.update_display()


def show_cookie_window() -> None:
    # Instantiates and displays window widget
    win = CookieJarWindow()
    win.show()