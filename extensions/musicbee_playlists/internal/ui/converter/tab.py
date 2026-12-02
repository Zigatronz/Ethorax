from __future__ import annotations
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from core.logger import logger
from core.notification import notification_manager
from core.theme import get_colors
from extensions.musicbee_playlists.internal.engine import (
    convert_basic_m3u_to_ext_m3u,
    generate_ext_m3u_from_paths,
    generate_paths_from_xautopf,
    read_m3u_track_paths,
)


class _ConverterWorker(QThread):
    log_emitted: Signal = Signal(str)
    progress_updated: Signal = Signal(int, int)
    conflict_requested: Signal = Signal(str)
    preview_ready: Signal = Signal(list)
    convert_done: Signal = Signal(str)
    skipped: Signal = Signal(str)
    failed: Signal = Signal(str)

    def __init__(
        self,
        mode: str,
        entry: Dict[str, str],
        cfg: Dict[str, Any],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._mode: str = mode
        self._entry: Dict[str, str] = entry
        self._cfg: Dict[str, Any] = cfg
        self._conflict_event: threading.Event = threading.Event()
        self._conflict_decision: str = "skip"

    def resolve_conflict(self, decision: str) -> None:
        self._conflict_decision = decision
        self._conflict_event.set()

    def _ask_conflict_inline(self, out_path: Path) -> str:
        self._conflict_event.clear()
        self._conflict_decision = "skip"
        self.conflict_requested.emit(str(out_path))
        self._conflict_event.wait()
        return self._conflict_decision

    def run(self) -> None:
        try:
            p_type: str = str(self._entry.get("type", ""))
            p_path: str = str(self._entry.get("path", ""))
            stem: str = str(self._entry.get("stem", Path(p_path).stem))
            xml_path: str = str(self._cfg.get("itunes_xml_path", ""))
            music_dir: str = str(self._cfg.get("music_root_folder", ""))
            export_dir: str = str(self._cfg.get("export_m3u_folder", ""))
            policy: str = str(self._cfg.get("conflict_policy", "ask"))

            if self._mode == "preview":
                if p_type == "xautopf":
                    tracks = generate_paths_from_xautopf(
                        xautopf_path=p_path,
                        xml_path=xml_path,
                        music_dir=music_dir,
                        progress_cb=self.log_emitted.emit,
                        max_items=10,
                    )
                else:
                    tracks = read_m3u_track_paths(p_path, max_items=10)
                self.preview_ready.emit(tracks)
                return

            out_path: Path = (Path(export_dir) / f"{stem}.m3u").resolve()
            if out_path.exists():
                decision: str = policy
                if decision == "ask":
                    decision = self._ask_conflict_inline(out_path)
                if decision != "overwrite":
                    self.skipped.emit(str(out_path))
                    return

            if p_type == "xautopf":
                paths: List[str] = generate_paths_from_xautopf(
                    xautopf_path=p_path,
                    xml_path=xml_path,
                    music_dir=music_dir,
                    progress_cb=self.log_emitted.emit,
                )
                saved = generate_ext_m3u_from_paths(
                    music_paths=paths,
                    output_m3u_path=str(out_path),
                    playlist_name=stem,
                    progress_cb=self.log_emitted.emit,
                    item_progress_cb=self.progress_updated.emit,
                )
            else:
                saved = convert_basic_m3u_to_ext_m3u(
                    source_m3u_path=p_path,
                    output_m3u_path=str(out_path),
                    progress_cb=self.log_emitted.emit,
                    item_progress_cb=self.progress_updated.emit,
                )
            self.convert_done.emit(saved)
        except Exception as exc:
            logger.error(f"[musicbee_playlists] Converter worker error: {exc}")
            self.failed.emit(str(exc))


class ConverterTab(QWidget):
    def __init__(
        self,
        get_config_fn: Callable[[], Dict[str, Any]],
        validate_paths_fn: Callable[[bool], bool],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._get_config_fn: Callable[[], Dict[str, Any]] = get_config_fn
        self._validate_paths_fn: Callable[[bool], bool] = validate_paths_fn
        self._all_items: List[Dict[str, str]] = []
        self._worker: Optional[_ConverterWorker] = None
        self._log_lines: List[str] = []
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)

        top_card = QFrame()
        top_card.setProperty("ethoraxCard", True)
        top_lay = QVBoxLayout(top_card)
        top_lay.setContentsMargins(12, 12, 12, 12)
        top_lay.setSpacing(8)

        search_row = QHBoxLayout()
        self._search_input = QLineEdit()
        self._search_input.setPlaceholderText("Search playlists (.xautopf / .m3u)...")
        self._search_input.textChanged.connect(self._apply_filter)
        search_row.addWidget(self._search_input, 1)
        self._btn_preview = QPushButton("Preview (First 10)")
        self._btn_preview.setObjectName("secondaryBtn")
        self._btn_preview.clicked.connect(lambda: self._start_action("preview"))
        self._btn_convert = QPushButton("Convert / Build")
        self._btn_convert.clicked.connect(lambda: self._start_action("convert"))
        search_row.addWidget(self._btn_preview)
        search_row.addWidget(self._btn_convert)
        top_lay.addLayout(search_row)

        self._list_widget = QListWidget()
        top_lay.addWidget(self._list_widget, 1)

        self._conflict_frame = QFrame()
        self._conflict_frame.setVisible(False)
        c_lay = QHBoxLayout(self._conflict_frame)
        c_lay.setContentsMargins(8, 6, 8, 6)
        c_lay.setSpacing(6)
        self._conflict_lbl = QLabel("")
        self._conflict_lbl.setWordWrap(True)
        c_lay.addWidget(self._conflict_lbl, 1)
        btn_ov = QPushButton("Overwrite")
        btn_ov.clicked.connect(lambda: self._on_conflict_choice("overwrite"))
        btn_sk = QPushButton("Skip")
        btn_sk.setObjectName("secondaryBtn")
        btn_sk.clicked.connect(lambda: self._on_conflict_choice("skip"))
        c_lay.addWidget(btn_ov)
        c_lay.addWidget(btn_sk)
        top_lay.addWidget(self._conflict_frame)

        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 1)
        self._progress_bar.setValue(0)
        self._progress_bar.setFormat("Conversion: 0 / 0 tracks")
        top_lay.addWidget(self._progress_bar)

        root.addWidget(top_card, 1)

        bottom_card = QFrame()
        bottom_card.setProperty("ethoraxCard", True)
        bottom_lay = QVBoxLayout(bottom_card)
        bottom_lay.setContentsMargins(10, 8, 10, 8)
        bottom_lay.setSpacing(4)
        bottom_lay.addWidget(QLabel("Latest Output"))
        self._log_box = QPlainTextEdit()
        self._log_box.setReadOnly(True)
        self._log_box.setFixedHeight(84)
        bottom_lay.addWidget(self._log_box)
        root.addWidget(bottom_card)

    def refresh_styles(self) -> None:
        colors: Dict[str, str] = get_colors()
        self._conflict_frame.setStyleSheet(
            f"QFrame {{ background-color: {colors.get('warning_bg', '#332814')}; "
            f"border: 1px solid {colors.get('warning_border', '#e5a000')}; border-radius: 6px; }}"
        )

    def set_playlist_items(self, items: List[Dict[str, str]]) -> None:
        self._all_items = list(items)
        self._apply_filter(self._search_input.text())

    def _apply_filter(self, query: str) -> None:
        q_low: str = str(query or "").strip().lower()
        self._list_widget.clear()
        for entry in self._all_items:
            if q_low and q_low not in entry["display"].lower():
                continue
            item = QListWidgetItem(entry["display"])
            item.setData(Qt.ItemDataRole.UserRole, entry)
            item.setToolTip(entry["path"])
            self._list_widget.addItem(item)

    def _append_log(self, text: str) -> None:
        self._log_lines.append(text)
        self._log_lines = self._log_lines[-4:]
        self._log_box.setPlainText("\n".join(self._log_lines))

    def _set_busy(self, busy: bool) -> None:
        self._btn_preview.setEnabled(not busy)
        self._btn_convert.setEnabled(not busy)

    def _start_action(self, mode: str) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        cur = self._list_widget.currentItem()
        if cur is None:
            self._append_log("Select a playlist item from the list first.")
            return
        entry = cur.data(Qt.ItemDataRole.UserRole)
        if not isinstance(entry, dict):
            return

        needs_xml: bool = entry.get("type") == "xautopf"
        if not self._validate_paths_fn(needs_xml):
            self._append_log("Please fix highlighted required paths in Settings first.")
            return

        self._progress_bar.setRange(0, 1)
        self._progress_bar.setValue(0)
        self._progress_bar.setFormat("Conversion: 0 / 0 tracks")
        self._set_busy(True)

        self._worker = _ConverterWorker(mode=mode, entry=entry, cfg=self._get_config_fn(), parent=self)
        self._worker.log_emitted.connect(self._append_log)
        self._worker.progress_updated.connect(self._on_progress_updated)
        self._worker.conflict_requested.connect(self._on_conflict_requested)
        self._worker.preview_ready.connect(self._on_preview_ready)
        self._worker.convert_done.connect(self._on_convert_done)
        self._worker.skipped.connect(self._on_skipped)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_progress_updated(self, current: int, total: int) -> None:
        self._progress_bar.setRange(0, max(1, total))
        self._progress_bar.setValue(current)
        self._progress_bar.setFormat(f"Conversion: {current} / {total} tracks")

    def _on_conflict_requested(self, out_path: str) -> None:
        self.refresh_styles()
        self._conflict_lbl.setText(f"File exists: {Path(out_path).name} — Overwrite or Skip?")
        self._conflict_frame.setVisible(True)

    def _on_conflict_choice(self, decision: str) -> None:
        self._conflict_frame.setVisible(False)
        if self._worker is not None:
            self._worker.resolve_conflict(decision)

    def _on_preview_ready(self, tracks: List[str]) -> None:
        self._set_busy(False)
        if not tracks:
            self._append_log("Preview: 0 tracks matched.")
            return
        preview_names = ", ".join(Path(t).name for t in tracks[:10])
        self._append_log(f"Preview (first {len(tracks)}): {preview_names}")

    def _on_convert_done(self, saved_path: str) -> None:
        self._conflict_frame.setVisible(False)
        self._set_busy(False)
        self._append_log(f"Exported: {Path(saved_path).name}")
        notification_manager.notify(
            title="MusicBee Playlist Exported",
            message=f"Saved Extended M3U: {Path(saved_path).name}",
            level="notify",
        )

    def _on_skipped(self, out_path: str) -> None:
        self._conflict_frame.setVisible(False)
        self._set_busy(False)
        self._append_log(f"Skipped existing file: {Path(out_path).name}")

    def _on_failed(self, err_msg: str) -> None:
        self._conflict_frame.setVisible(False)
        self._set_busy(False)
        self._append_log(f"Error: {err_msg}")
        notification_manager.notify(
            title="MusicBee Playlist Error",
            message=err_msg,
            level="error",
        )

    def stop_worker(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.resolve_conflict("skip")
            self._worker.quit()
            self._worker.wait(1500)
        self._worker = None
