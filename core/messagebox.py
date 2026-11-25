from __future__ import annotations
from typing import Optional, Callable
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QMessageBox, QWidget
from core.notification import center_widget_on_cursor_screen, load_ethorax_icon
from core.theme import build_base_qss, get_colors


class NativeMessageBox:
    # Static container for keeping references to open non-blocking dialogs
    _active_dialogs: list[QMessageBox] = []

    @classmethod
    def _show_centered(cls, box: QMessageBox) -> None:
        c = get_colors()
        extra_qss: str = f"""
QMessageBox {{
    background-color: {c["bg_surface"]};
    color: {c["text_primary"]};
}}
QMessageBox QLabel {{
    color: {c["text_primary"]};
    font-size: 13px;
    background: transparent;
}}
QMessageBox QPushButton {{
    min-width: 76px;
}}
"""
        box.setStyleSheet(build_base_qss(colors=c, extra_qss=extra_qss))
        box.setWindowIcon(load_ethorax_icon())
        box.adjustSize()
        center_widget_on_cursor_screen(box)
        box.show()
        box.raise_()

    @classmethod
    def show_info(
        cls,
        title: str,
        message: str,
        parent: Optional[QWidget] = None,
        callback: Optional[Callable[[], None]] = None,
    ) -> QMessageBox:
        # Construct information modal dialog
        box: QMessageBox = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle(title)
        box.setText(message)
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.setWindowModality(Qt.WindowModality.NonModal)

        # Ensure reference retention during async display
        cls._active_dialogs.append(box)

        def _cleanup() -> None:
            if box in cls._active_dialogs:
                cls._active_dialogs.remove(box)
            if callback is not None:
                callback()

        box.finished.connect(_cleanup)
        QTimer.singleShot(0, lambda b=box: cls._show_centered(b))
        return box

    @classmethod
    def show_warning(
        cls,
        title: str,
        message: str,
        parent: Optional[QWidget] = None,
        callback: Optional[Callable[[], None]] = None,
    ) -> QMessageBox:
        # Construct warning modal dialog
        box: QMessageBox = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(title)
        box.setText(message)
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.setWindowModality(Qt.WindowModality.NonModal)

        # Ensure reference retention during async display
        cls._active_dialogs.append(box)

        def _cleanup() -> None:
            if box in cls._active_dialogs:
                cls._active_dialogs.remove(box)
            if callback is not None:
                callback()

        box.finished.connect(_cleanup)
        QTimer.singleShot(0, lambda b=box: cls._show_centered(b))
        return box

    @classmethod
    def show_error(
        cls,
        title: str,
        message: str,
        parent: Optional[QWidget] = None,
        callback: Optional[Callable[[], None]] = None,
    ) -> QMessageBox:
        # Construct critical error modal dialog
        box: QMessageBox = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle(title)
        box.setText(message)
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.setWindowModality(Qt.WindowModality.NonModal)

        # Ensure reference retention during async display
        cls._active_dialogs.append(box)

        def _cleanup() -> None:
            if box in cls._active_dialogs:
                cls._active_dialogs.remove(box)
            if callback is not None:
                callback()

        box.finished.connect(_cleanup)
        QTimer.singleShot(0, lambda b=box: cls._show_centered(b))
        return box


def show_info_dialog(title: str, message: str, parent: Optional[QWidget] = None) -> QMessageBox:
    # Convenience function for informational alerts
    return NativeMessageBox.show_info(title, message, parent)


def show_warning_dialog(title: str, message: str, parent: Optional[QWidget] = None) -> QMessageBox:
    # Convenience function for warning alerts
    return NativeMessageBox.show_warning(title, message, parent)


def show_error_dialog(title: str, message: str, parent: Optional[QWidget] = None) -> QMessageBox:
    # Convenience function for error alerts
    return NativeMessageBox.show_error(title, message, parent)
