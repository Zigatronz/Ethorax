from __future__ import annotations
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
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
from extensions.musicbee_playlists.internal.engine import run_batch_playlists


class _BatchWorker(QThread):
    log_emitted: Signal = Signal(str)
    playlist_progress: Signal = Signal(int, int, str)
    song_progress: Signal = Signal(int, int)
    conflict_requested: Signal = Signal(str)
    finished_ok: Signal = Signal(dict)
    failed: Signal = Signal(str)

    def __init__(
        self,
        items: List[Dict[str, str]],
        cfg: Dict[str, Any],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._items: List[Dict[str, str]] = items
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
            result: Dict[str, Any] = run_batch_playlists(
                items=self._items,
                xml_path=str(self._cfg.get("itunes_xml_path", "")),
                music_dir=str(self._cfg.get("music_root_folder", "")),
                export_dir=str(self._cfg.get("export_m3u_folder", "")),
                conflict_policy=str(self._cfg.get("conflict_policy", "ask")),
                conflict_resolver=self._ask_conflict_inline,
                progress_cb=self.log_emitted.emit,
                playlist_progress_cb=self.playlist_progress.emit,
                song_progress_cb=self.song_progress.emit,
            )
            self.finished_ok.emit(result)
        except Exception as exc:
            logger.error(f"[musicbee_playlists] Batch worker error: {exc}")
            self.failed.emit(str(exc))


class BatchTab(QWidget):
    def __init__(
        self,
        get_config_fn: Callable[[], Dict[str, Any]],
        validate_paths_fn: Callable[[bool], bool],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._get_config_fn: Callable[[], Dict[str, Any]] = get_config_fn
        self._validate_paths_fn: Callable[[bool], bool] = validate_paths_fn
        self._worker: Optional[_BatchWorker] = None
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

        header_row = QHBoxLayout()
        header_row.addWidget(QLabel("Playlists (.xautopf + .m3u)"))
        header_row.addStretch(1)
        self._btn_select_all = QPushButton("Select All")
        self._btn_select_all.setObjectName("secondaryBtn")
        self._btn_select_all.clicked.connect(lambda: self._set_all_checked(True))
        self._btn_clear_all = QPushButton("Clear")
        self._btn_clear_all.setObjectName("secondaryBtn")
        self._btn_clear_all.clicked.connect(lambda: self._set_all_checked(False))
        self._btn_run = QPushButton("Run Batch")
        self._btn_run.clicked.connect(self._on_run_batch)
        header_row.addWidget(self._btn_select_all)
        header_row.addWidget(self._btn_clear_all)
        header_row.addWidget(self._btn_run)
        top_lay.addLayout(header_row)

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

        for label, decision in (
            ("Overwrite", "overwrite"),
            ("Skip", "skip"),
            ("Overwrite All", "overwrite_all"),
            ("Skip All", "skip_all"),
        ):
            btn = QPushButton(label)
            if decision.startswith("skip"):
                btn.setObjectName("secondaryBtn")
            btn.clicked.connect(lambda _c=False, d=decision: self._on_conflict_choice(d))
            c_lay.addWidget(btn)
        top_lay.addWidget(self._conflict_frame)

        self._playlist_bar = QProgressBar()
        self._playlist_bar.setRange(0, 1)
        self._playlist_bar.setValue(0)
        self._playlist_bar.setFormat("Playlists: 0 / 0")
        top_lay.addWidget(self._playlist_bar)

        self._song_bar = QProgressBar()
        self._song_bar.setRange(0, 1)
        self._song_bar.setValue(0)
        self._song_bar.setFormat("Current Playlist: 0 / 0 tracks")
        top_lay.addWidget(self._song_bar)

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
        self._list_widget.clear()
        for entry in items:
            item = QListWidgetItem(entry["display"])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            item.setData(Qt.ItemDataRole.UserRole, entry)
            item.setToolTip(entry["path"])
            self._list_widget.addItem(item)
        self._append_log(f"Loaded {len(items)} playlist(s) for batch processing.")

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self._list_widget.count()):
            item = self._list_widget.item(i)
            if item is not None:
                item.setCheckState(state)

    def _append_log(self, text: str) -> None:
        self._log_lines.append(text)
        self._log_lines = self._log_lines[-4:]
        self._log_box.setPlainText("\n".join(self._log_lines))

    def _set_busy(self, busy: bool) -> None:
        self._btn_run.setEnabled(not busy)
        self._btn_select_all.setEnabled(not busy)
        self._btn_clear_all.setEnabled(not busy)

    def _on_run_batch(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        selected_items: List[Dict[str, str]] = []
        for i in range(self._list_widget.count()):
            item = self._list_widget.item(i)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                data = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(data, dict):
                    selected_items.append(data)

        if not selected_items:
            self._append_log("Select at least one playlist to run batch.")
            return

        needs_xml: bool = any(it.get("type") == "xautopf" for it in selected_items)
        if not self._validate_paths_fn(needs_xml):
            self._append_log("Please fix highlighted required paths in Settings first.")
            return

        self._playlist_bar.setRange(0, len(selected_items))
        self._playlist_bar.setValue(0)
        self._playlist_bar.setFormat(f"Playlists: 0 / {len(selected_items)}")
        self._song_bar.setRange(0, 1)
        self._song_bar.setValue(0)
        self._song_bar.setFormat("Current Playlist: 0 / 0 tracks")

        self._set_busy(True)
        self._worker = _BatchWorker(items=selected_items, cfg=self._get_config_fn(), parent=self)
        self._worker.log_emitted.connect(self._append_log)
        self._worker.playlist_progress.connect(self._on_playlist_progress)
        self._worker.song_progress.connect(self._on_song_progress)
        self._worker.conflict_requested.connect(self._on_conflict_requested)
        self._worker.finished_ok.connect(self._on_finished)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_playlist_progress(self, current: int, total: int, name: str) -> None:
        self._playlist_bar.setRange(0, max(1, total))
        self._playlist_bar.setValue(current)
        self._playlist_bar.setFormat(f"Playlists: {current} / {total} ({name})")

    def _on_song_progress(self, current: int, total: int) -> None:
        self._song_bar.setRange(0, max(1, total))
        self._song_bar.setValue(current)
        self._song_bar.setFormat(f"Current Playlist: {current} / {total} tracks")

    def _on_conflict_requested(self, out_path: str) -> None:
        self.refresh_styles()
        self._conflict_lbl.setText(f"File exists: {Path(out_path).name} — Overwrite or Skip?")
        self._conflict_frame.setVisible(True)

    def _on_conflict_choice(self, decision: str) -> None:
        self._conflict_frame.setVisible(False)
        if self._worker is not None:
            self._worker.resolve_conflict(decision)

    def _on_finished(self, result: Dict[str, Any]) -> None:
        self._conflict_frame.setVisible(False)
        self._set_busy(False)
        msg: str = str(result.get("message", "Batch complete."))
        self._append_log(msg)
        notification_manager.notify(
            title="MusicBee Batch Export",
            message=msg,
            level="notify" if result.get("status") == "success" else "warning",
        )

    def _on_failed(self, err_msg: str) -> None:
        self._conflict_frame.setVisible(False)
        self._set_busy(False)
        self._append_log(f"Error: {err_msg}")
        notification_manager.notify(
            title="MusicBee Batch Export Failed",
            message=err_msg,
            level="error",
        )

    def stop_worker(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.resolve_conflict("skip_all")
            self._worker.quit()
            self._worker.wait(1500)
        self._worker = None
