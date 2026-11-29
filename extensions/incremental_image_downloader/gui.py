from __future__ import annotations

import mimetypes
import os
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from PySide6.QtCore import (
    QObject,
    QRunnable,
    Qt,
    QThreadPool,
    Signal,
    Slot,
)
from PySide6.QtGui import QColor, QFont, QKeyEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.extension_manager import get_userdata_path
from core.logger import logger
from core.notification import (
    center_widget_on_cursor_screen,
    load_ethorax_icon,
    notification_manager,
)
from core.theme import build_scrollbar_qss, color_with_alpha, get_colors, theme_manager

EXT_ID: str = "incremental_image_downloader"
EXT_NAME: str = "Incremental Image Downloader"

DEFAULT_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}


def get_default_output_dir() -> Path:
    # Resolves isolated Ethorax userdata downloads folder for this extension
    downloads_dir: Path = get_userdata_path(EXT_ID) / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    return downloads_dir


def open_folder_in_file_manager(folder_path: Path | str) -> None:
    # Opens the target directory in the native OS file manager
    target: Path = Path(folder_path).resolve()
    target.mkdir(parents=True, exist_ok=True)
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(target))
            return
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        subprocess.Popen(["xdg-open", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as exc:
        logger.warning(f"[{EXT_ID}] Failed to open folder '{target}': {exc}")


def detect_image_format(data: bytes) -> Optional[str]:
    # Identifies standard image formats via magic bytes and returns a normalized extension
    if len(data) < 12:
        return None

    # JPEG
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"

    # PNG
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"

    # GIF
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"

    # WebP
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"

    # BMP
    if data.startswith(b"BM"):
        return ".bmp"

    # TIFF (Little Endian and Big Endian)
    if data.startswith((b"II*\x00", b"MM\x00*")):
        return ".tiff"

    # ICO
    if data.startswith(b"\x00\x00\x01\x00"):
        return ".ico"

    # AVIF / HEIC (ISO Base Media File Format)
    if data[4:8] == b"ftyp":
        brand: bytes = data[8:12]
        if brand in (b"avif", b"avis"):
            return ".avif"
        if brand in (b"heic", b"heix", b"hevc", b"hevx", b"mif1"):
            return ".heic"

    # SVG (XML or SVG text header)
    header_snippet: bytes = data[:512].lstrip().lower()
    if header_snippet.startswith((b"<svg", b"<?xml")) and b"<svg" in header_snippet:
        return ".svg"

    return None


def build_image_filename(
    url: str,
    formatted_idx: str,
    content_type: str,
    detected_ext: str,
) -> str:
    # Resolves a clean filename using the URL path or fallback MIME/magic-byte extension
    parsed_path: str = urllib.parse.urlparse(url).path
    raw_name: str = os.path.basename(parsed_path)

    if not raw_name:
        raw_name = f"image_{formatted_idx}"

    stem, ext = os.path.splitext(raw_name)

    if not ext:
        mime_clean: str = content_type.split(";")[0].strip().lower()
        guessed_ext: Optional[str] = mimetypes.guess_extension(mime_clean)
        if guessed_ext == ".jpe":
            guessed_ext = ".jpg"
        ext = guessed_ext or detected_ext

    return f"{stem}{ext}"


def download_single_image(
    url_template: str,
    index: int,
    zero_pad: int,
    output_dir: Path,
    timeout: int = 15,
) -> Tuple[bool, str, str, Optional[Path]]:
    # Downloads, validates, and saves one indexed image; returns (ok, filename, message, saved_path)
    formatted_idx: str = str(index).zfill(zero_pad) if zero_pad > 0 else str(index)
    url: str = url_template.replace("<index>", formatted_idx)
    fallback_name: str = os.path.basename(urllib.parse.urlparse(url).path) or f"image_{formatted_idx}"

    try:
        response = requests.get(url, headers=DEFAULT_HEADERS, timeout=timeout)
        response.raise_for_status()

        content: bytes = response.content
        content_type: str = response.headers.get("Content-Type", "")
        detected_ext: Optional[str] = detect_image_format(content)

        is_image_mime: bool = "image/" in content_type.lower()
        if not detected_ext and not is_image_mime:
            raise ValueError(f"Not a valid image (Content-Type: {content_type or 'unknown'})")

        final_ext: str = detected_ext or ".img"
        filename: str = build_image_filename(url, formatted_idx, content_type, final_ext)
        filepath: Path = output_dir / filename
        filepath.write_bytes(content)

        fmt_label: str = final_ext.lstrip(".").upper()
        msg: str = f"Saved [{fmt_label}] ({len(content) / 1024:.1f} KB)"
        return True, filename, msg, filepath
    except Exception as exc:
        return False, fallback_name, f"Failed: {exc}", None


def _build_window_qss(c: Dict[str, str]) -> str:
    # Builds dynamic stylesheet strictly from active Ethorax OKLCH theme tokens
    scrollbar_qss: str = build_scrollbar_qss(c)
    alt_row_bg: str = color_with_alpha(c["bg_elevated"], 0.42)

    return f"""
QMainWindow, QWidget#CentralWidget {{
    background-color: {c["bg_surface"]};
    color: {c["text_primary"]};
    font-family: "Segoe UI", system-ui, sans-serif;
    font-size: 13px;
}}

QFrame#card {{
    background-color: {c["bg_card"]};
    border: 1px solid {c["border"]};
    border-radius: 10px;
}}

QLabel {{
    color: {c["text_secondary"]};
    font-weight: 500;
    background: transparent;
}}

QLabel#WindowTitle {{
    color: {c["text_primary"]};
    font-size: 18px;
    font-weight: 700;
}}

QLabel#WindowSubtitle {{
    color: {c["text_muted"]};
    font-size: 12px;
    font-weight: 400;
}}

QLineEdit, QSpinBox {{
    background-color: {c["bg_input"]};
    color: {c["text_primary"]};
    border: 1px solid {c["border"]};
    border-radius: 6px;
    padding: 6px 10px;
    selection-background-color: {c["primary"]};
    selection-color: {c["on_primary"]};
}}

QLineEdit:focus, QSpinBox:focus {{
    background-color: {c["bg_input_focus"]};
    border: 1.5px solid {c["border_focus"]};
}}

QPushButton {{
    background-color: {c["bg_elevated"]};
    color: {c["text_primary"]};
    border: 1px solid {c["border"]};
    border-radius: 6px;
    padding: 8px 16px;
    font-weight: 600;
}}

QPushButton:hover {{
    background-color: {c["bg_hover"]};
    border-color: {c["border_focus"]};
}}

QPushButton:pressed {{
    background-color: {c["bg_canvas"]};
}}

QPushButton:disabled {{
    background-color: {c["bg_canvas"]};
    color: {c["text_disabled"]};
    border-color: {c["border_subtle"]};
}}

QPushButton#accentButton {{
    background-color: {c["primary"]};
    color: {c["on_primary"]};
    border: 1px solid {c["primary"]};
}}

QPushButton#accentButton:hover {{
    background-color: {c["primary_hover"]};
    border-color: {c["primary_hover"]};
}}

QPushButton#accentButton:pressed {{
    background-color: {c["primary_active"]};
}}

QPushButton#accentButton:disabled {{
    background-color: {c["bg_elevated"]};
    color: {c["text_disabled"]};
    border: 1px solid {c["border_subtle"]};
}}

QPushButton#cancelButton {{
    background-color: {c["error_bg"]};
    color: {c["error"]};
    border: 1px solid {c["error_border"]};
}}

QPushButton#cancelButton:hover {{
    background-color: {c["error_fill"]};
    color: {c["on_error"]};
    border-color: {c["error_fill"]};
}}

QPushButton#cancelButton:disabled {{
    background-color: {c["bg_canvas"]};
    color: {c["text_disabled"]};
    border-color: {c["border_subtle"]};
}}

QProgressBar {{
    background-color: {c["bg_elevated"]};
    border: 1px solid {c["border"]};
    border-radius: 6px;
    text-align: center;
    color: {c["text_primary"]};
    min-height: 20px;
}}

QProgressBar::chunk {{
    background-color: {c["primary"]};
    border-radius: 5px;
}}

QTableWidget, QTextEdit {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border"]};
    border-radius: 8px;
    gridline-color: {c["border_subtle"]};
    color: {c["text_primary"]};
    selection-background-color: {c["accent_muted"]};
    selection-color: {c["text_primary"]};
}}

QTableWidget {{
    alternate-background-color: {alt_row_bg};
}}

QHeaderView::section {{
    background-color: {c["bg_elevated"]};
    color: {c["text_secondary"]};
    padding: 6px 8px;
    border: none;
    border-bottom: 1px solid {c["border"]};
    font-weight: 700;
}}

QSplitter::handle {{
    background-color: {c["border"]};
    height: 4px;
    margin: 2px 6px;
    border-radius: 2px;
}}

QSplitter::handle:hover {{
    background-color: {c["accent"]};
}}

{scrollbar_qss}
"""


class DownloadWorkerSignals(QObject):
    # Signals emitted from background QRunnable to the main Qt UI thread
    progress_updated: Signal = Signal(int, int, str, bool, str)
    finished: Signal = Signal(bool, int, int, str)
    log_emitted: Signal = Signal(str)


class DownloadWorker(QRunnable):
    # Background worker executing sequential image downloads without blocking Qt UI
    def __init__(
        self,
        url_template: str,
        start_idx: int,
        end_idx: int,
        zero_pad: int,
        output_dir: Path,
        signals: DownloadWorkerSignals,
    ) -> None:
        super().__init__()
        self.url_template: str = url_template
        self.start_idx: int = start_idx
        self.end_idx: int = end_idx
        self.zero_pad: int = zero_pad
        self.output_dir: Path = output_dir
        self.signals: DownloadWorkerSignals = signals
        self._is_cancelled: bool = False

    def cancel(self) -> None:
        # Flags worker loop to stop after the active request completes
        self._is_cancelled = True

    def run(self) -> None:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        total_items: int = self.end_idx - self.start_idx + 1
        succeeded: int = 0
        failed: int = 0

        for idx in range(self.start_idx, self.end_idx + 1):
            if self._is_cancelled:
                self.signals.log_emitted.emit(">>> Download operation cancelled by user.")
                break

            ok, filename, msg, _saved_path = download_single_image(
                url_template=self.url_template,
                index=idx,
                zero_pad=self.zero_pad,
                output_dir=self.output_dir,
            )
            if ok:
                succeeded += 1
                self.signals.log_emitted.emit(f"SUCCESS [{idx}/{self.end_idx}]: {filename} — {msg}")
            else:
                failed += 1
                self.signals.log_emitted.emit(f"ERROR [{idx}/{self.end_idx}]: {msg}")

            self.signals.progress_updated.emit(idx, total_items, filename, ok, msg)

        self.signals.finished.emit(self._is_cancelled, succeeded, failed, str(self.output_dir))


class IncrementalImageDownloaderWindow(QMainWindow):
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.thread_pool: QThreadPool = QThreadPool.globalInstance()
        self.active_worker: Optional[DownloadWorker] = None
        self._active_signals: Optional[DownloadWorkerSignals] = None
        self._centered_once: bool = False

        self._init_ui()
        self._apply_ethorax_theme()
        theme_manager.theme_changed.connect(self._apply_ethorax_theme)

    def _init_ui(self) -> None:
        self.setWindowTitle(EXT_NAME)
        self.setWindowIcon(load_ethorax_icon())
        self.resize(1000, 680)
        self.setMinimumSize(760, 520)

        central_widget = QWidget(self)
        central_widget.setObjectName("CentralWidget")
        self.setCentralWidget(central_widget)

        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(16, 16, 16, 16)
        main_layout.setSpacing(12)

        # Header Bar
        header_layout = QHBoxLayout()
        title_label = QLabel(EXT_NAME)
        title_label.setObjectName("WindowTitle")
        title_font = QFont()
        title_font.setPointSize(15)
        title_font.setBold(True)
        title_label.setFont(title_font)

        subtitle_label = QLabel("Supports JPG, PNG, WebP, GIF, AVIF, HEIC, BMP, TIFF, ICO & SVG")
        subtitle_label.setObjectName("WindowSubtitle")

        header_layout.addWidget(title_label)
        header_layout.addStretch(1)
        header_layout.addWidget(subtitle_label)
        main_layout.addLayout(header_layout)

        # Config Form Card
        config_card = QFrame()
        config_card.setObjectName("card")
        config_card.setProperty("ethoraxCard", True)
        form_layout = QFormLayout(config_card)
        form_layout.setContentsMargins(14, 14, 14, 14)
        form_layout.setSpacing(10)

        self.txt_url_template = QLineEdit()
        self.txt_url_template.setPlaceholderText("e.g. https://example.com/gallery/img_<index>.jpg")

        range_layout = QHBoxLayout()
        self.spin_start_index = QSpinBox()
        self.spin_start_index.setRange(0, 999999)
        self.spin_start_index.setValue(1)

        self.spin_end_index = QSpinBox()
        self.spin_end_index.setRange(0, 999999)
        self.spin_end_index.setValue(50)

        self.spin_zero_pad = QSpinBox()
        self.spin_zero_pad.setRange(0, 10)
        self.spin_zero_pad.setValue(0)
        self.spin_zero_pad.setToolTip(
            "Number of digits to zero-pad (e.g. 3 turns 1 into 001; 0 disables padding)"
        )

        range_layout.addWidget(QLabel("Start:"))
        range_layout.addWidget(self.spin_start_index)
        range_layout.addSpacing(12)
        range_layout.addWidget(QLabel("End:"))
        range_layout.addWidget(self.spin_end_index)
        range_layout.addSpacing(12)
        range_layout.addWidget(QLabel("Zero-Pad Digits:"))
        range_layout.addWidget(self.spin_zero_pad)
        range_layout.addStretch(1)

        dir_layout = QHBoxLayout()
        self.txt_output_dir = QLineEdit(str(get_default_output_dir()))
        self.btn_browse = QPushButton("Browse...")
        self.btn_browse.clicked.connect(self._browse_directory)
        self.btn_open_folder = QPushButton("Open Folder")
        self.btn_open_folder.clicked.connect(self._open_output_directory)
        dir_layout.addWidget(self.txt_output_dir, 1)
        dir_layout.addWidget(self.btn_browse)
        dir_layout.addWidget(self.btn_open_folder)

        form_layout.addRow("URL Template:", self.txt_url_template)
        form_layout.addRow("Sequence Range:", range_layout)
        form_layout.addRow("Save Location:", dir_layout)

        main_layout.addWidget(config_card)

        # Action Buttons and Progress Bar
        action_layout = QHBoxLayout()
        self.btn_start = QPushButton("Start Download")
        self.btn_start.setObjectName("accentButton")
        self.btn_start.clicked.connect(self._start_download)

        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setObjectName("cancelButton")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self._cancel_download)

        action_layout.addWidget(self.btn_start)
        action_layout.addWidget(self.btn_cancel)
        main_layout.addLayout(action_layout)

        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        main_layout.addWidget(self.progress_bar)

        # Bottom Splitter: Status Table and Execution Logs
        splitter = QSplitter(Qt.Orientation.Vertical)

        self.table_status = QTableWidget(0, 4)
        self.table_status.setHorizontalHeaderLabels(["Index", "Filename", "Status", "Details"])
        self.table_status.setAlternatingRowColors(True)
        self.table_status.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table_status.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_status.verticalHeader().setVisible(False)
        header = self.table_status.horizontalHeader()
        if header is not None:
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
            header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)

        self.txt_logs = QTextEdit()
        self.txt_logs.setReadOnly(True)
        self.txt_logs.setPlaceholderText("Execution logs will appear here...")

        splitter.addWidget(self.table_status)
        splitter.addWidget(self.txt_logs)
        splitter.setSizes([320, 160])

        main_layout.addWidget(splitter, 1)

    def _apply_ethorax_theme(self, _theme_payload: Optional[Dict[str, Any]] = None) -> None:
        # Synchronizes stylesheet and table status colors with Ethorax's active OKLCH theme
        colors: Dict[str, str] = get_colors()
        self.setStyleSheet(_build_window_qss(colors))
        success_color = QColor(colors.get("success", "#18A56B"))
        error_color = QColor(colors.get("error", "#EF4444"))
        for row_idx in range(self.table_status.rowCount()):
            status_item = self.table_status.item(row_idx, 2)
            if status_item is None:
                continue
            status_item.setForeground(success_color if status_item.text() == "PASS" else error_color)

    def configure_fields(
        self,
        url_template: Optional[str] = None,
        start_index: Optional[int] = None,
        end_index: Optional[int] = None,
        zero_pad: Optional[int] = None,
        output_dir: Optional[str] = None,
        auto_start: bool = False,
    ) -> None:
        # Prefills form controls from tool arguments and optionally starts the batch immediately
        if url_template is not None and str(url_template).strip():
            self.txt_url_template.setText(str(url_template).strip())
        if start_index is not None:
            self.spin_start_index.setValue(max(0, min(999999, int(start_index))))
        if end_index is not None:
            self.spin_end_index.setValue(max(0, min(999999, int(end_index))))
        if zero_pad is not None:
            self.spin_zero_pad.setValue(max(0, min(10, int(zero_pad))))
        if output_dir is not None and str(output_dir).strip():
            self.txt_output_dir.setText(str(Path(str(output_dir).strip()).resolve()))

        if auto_start and self.active_worker is None and "<index>" in self.txt_url_template.text():
            self._start_download()

    def cancel_active_work(self) -> None:
        # Requests graceful cancellation of any running background batch
        if self.active_worker is not None:
            self.active_worker.cancel()

    @Slot()
    def _browse_directory(self) -> None:
        selected_dir: str = QFileDialog.getExistingDirectory(
            self,
            "Select Save Directory",
            self.txt_output_dir.text(),
        )
        if selected_dir:
            self.txt_output_dir.setText(selected_dir)

    @Slot()
    def _open_output_directory(self) -> None:
        raw_dir: str = self.txt_output_dir.text().strip()
        target_dir: Path = Path(raw_dir) if raw_dir else get_default_output_dir()
        open_folder_in_file_manager(target_dir)

    @Slot()
    def _start_download(self) -> None:
        url_template: str = self.txt_url_template.text().strip()
        start_idx: int = self.spin_start_index.value()
        end_idx: int = self.spin_end_index.value()
        zero_pad: int = self.spin_zero_pad.value()
        raw_output_dir: str = self.txt_output_dir.text().strip()
        output_dir: Path = Path(raw_output_dir).resolve() if raw_output_dir else get_default_output_dir()
        self.txt_output_dir.setText(str(output_dir))

        if "<index>" not in url_template:
            self.txt_logs.append("ERROR: URL template must contain '<index>' placeholder.")
            return

        if start_idx > end_idx:
            self.txt_logs.append("ERROR: Start Index cannot be greater than End Index.")
            return

        self.table_status.setRowCount(0)
        self.progress_bar.setValue(0)
        self.progress_bar.setMaximum(end_idx - start_idx + 1)
        self.btn_start.setEnabled(False)
        self.btn_cancel.setEnabled(True)

        self.txt_logs.append(f"Starting download batch for indices [{start_idx}..{end_idx}] -> {output_dir}")
        logger.info(f"[{EXT_ID}] Starting GUI batch [{start_idx}..{end_idx}] into {output_dir}")

        signals = DownloadWorkerSignals()
        signals.progress_updated.connect(self._on_progress_updated)
        signals.log_emitted.connect(self._on_log_emitted)
        signals.finished.connect(self._on_download_finished)
        self._active_signals = signals

        worker = DownloadWorker(
            url_template=url_template,
            start_idx=start_idx,
            end_idx=end_idx,
            zero_pad=zero_pad,
            output_dir=output_dir,
            signals=signals,
        )
        self.active_worker = worker
        self.thread_pool.start(worker)

    @Slot()
    def _cancel_download(self) -> None:
        if self.active_worker is not None:
            self.active_worker.cancel()
            self.btn_cancel.setEnabled(False)

    @Slot(int, int, str, bool, str)
    def _on_progress_updated(
        self,
        index: int,
        total: int,
        filename: str,
        success: bool,
        message: str,
    ) -> None:
        _ = total
        self.progress_bar.setValue(self.progress_bar.value() + 1)

        row: int = self.table_status.rowCount()
        self.table_status.insertRow(row)

        idx_item = QTableWidgetItem(str(index))
        file_item = QTableWidgetItem(filename)
        status_item = QTableWidgetItem("PASS" if success else "FAIL")
        details_item = QTableWidgetItem(message)

        colors: Dict[str, str] = get_colors()
        status_hex: str = colors.get("success", "#18A56B") if success else colors.get("error", "#EF4444")
        status_item.setForeground(QColor(status_hex))

        self.table_status.setItem(row, 0, idx_item)
        self.table_status.setItem(row, 1, file_item)
        self.table_status.setItem(row, 2, status_item)
        self.table_status.setItem(row, 3, details_item)
        self.table_status.scrollToBottom()

    @Slot(str)
    def _on_log_emitted(self, log_msg: str) -> None:
        self.txt_logs.append(log_msg)

    @Slot(bool, int, int, str)
    def _on_download_finished(
        self,
        was_cancelled: bool,
        succeeded: int,
        failed: int,
        output_dir_str: str,
    ) -> None:
        self.btn_start.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        self.active_worker = None
        self._active_signals = None

        status_label: str = "Batch cancelled." if was_cancelled else "Batch processing finished."
        self.txt_logs.append(f"{status_label} Saved: {succeeded}, Failed: {failed}.")
        logger.info(f"[{EXT_ID}] {status_label} Saved={succeeded}, Failed={failed}, Dir={output_dir_str}")

        level: str = "warning" if (was_cancelled or (succeeded == 0 and failed > 0)) else "notify"
        summary_msg: str = (
            f"Saved {succeeded} image(s), {failed} failed.\nClick to open download folder."
        )
        notification_manager.notify(
            title=EXT_NAME,
            message=summary_msg,
            level=level,
            duration_ms=7000,
            callback=lambda target=Path(output_dir_str): open_folder_in_file_manager(target),
        )

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        if not self._centered_once:
            self._centered_once = True
            center_widget_on_cursor_screen(self)

    def closeEvent(self, event: Any) -> None:
        self.cancel_active_work()
        try:
            theme_manager.theme_changed.disconnect(self._apply_ethorax_theme)
        except Exception:
            logger.debug(f"[{EXT_ID}] Theme listener already disconnected.")
        super().closeEvent(event)
