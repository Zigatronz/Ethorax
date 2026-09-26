from typing import Optional
from PySide6.QtWidgets import QMessageBox, QWidget


def show_error(title: str, message: str, parent: Optional[QWidget] = None) -> None:
    # Display an error message dialog
    msg_box: QMessageBox = QMessageBox(parent)
    msg_box.setIcon(QMessageBox.Icon.Critical)
    msg_box.setWindowTitle(title)
    msg_box.setText(message)
    msg_box.exec()


def show_warning(title: str, message: str, parent: Optional[QWidget] = None) -> None:
    # Display a warning message dialog
    msg_box: QMessageBox = QMessageBox(parent)
    msg_box.setIcon(QMessageBox.Icon.Warning)
    msg_box.setWindowTitle(title)
    msg_box.setText(message)
    msg_box.exec()


def show_info(title: str, message: str, parent: Optional[QWidget] = None) -> None:
    # Display an informational message dialog
    msg_box: QMessageBox = QMessageBox(parent)
    msg_box.setIcon(QMessageBox.Icon.Information)
    msg_box.setWindowTitle(title)
    msg_box.setText(message)
    msg_box.exec()