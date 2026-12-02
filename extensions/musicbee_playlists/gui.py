from __future__ import annotations
from pathlib import Path
from typing import Any, Dict, List, Optional
from PySide6.QtGui import QCloseEvent, QShowEvent
from PySide6.QtWidgets import QDialog, QTabWidget, QVBoxLayout, QWidget
from core.notification import center_widget_on_cursor_screen, load_ethorax_icon
from core.theme import apply_theme, theme_manager
from extensions.musicbee_playlists.internal.engine import scan_playlist_files
from extensions.musicbee_playlists.internal.ui.batch.tab import BatchTab
from extensions.musicbee_playlists.internal.ui.converter.tab import ConverterTab
from extensions.musicbee_playlists.internal.ui.settings.tab import SettingsTab
from extensions.musicbee_playlists.internal.watcher import PlaylistFolderWatcher


class MusicBeePlaylistsDialog(QDialog):
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._centered_once: bool = False
        self.setWindowTitle("MusicBee & xAutoPF Playlists")
        self.setWindowIcon(load_ethorax_icon())
        self.resize(920, 680)
        self.setMinimumSize(760, 560)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        self._tabs = QTabWidget()
        self._settings_tab = SettingsTab(parent=self)
        self._batch_tab = BatchTab(
            get_config_fn=self._settings_tab.get_current_config,
            validate_paths_fn=self._validate_and_focus_settings,
            parent=self,
        )
        self._converter_tab = ConverterTab(
            get_config_fn=self._settings_tab.get_current_config,
            validate_paths_fn=self._validate_and_focus_settings,
            parent=self,
        )

        self._tabs.addTab(self._batch_tab, "Batch")
        self._tabs.addTab(self._converter_tab, "Converter")
        self._tabs.addTab(self._settings_tab, "Settings")
        root.addWidget(self._tabs, 1)

        cfg: Dict[str, Any] = self._settings_tab.get_current_config()
        self._watcher = PlaylistFolderWatcher(
            debounce_sec=float(cfg.get("watch_debounce_sec", 2.0)),
            parent=self,
        )
        self._watcher.rescan_requested.connect(self._rescan_playlists)
        self._settings_tab.settings_saved.connect(self._on_settings_saved)

        apply_theme(self)
        theme_manager.theme_changed.connect(self._refresh_theme)
        self._refresh_theme()
        self._rescan_playlists()
        self._watcher.watch_folder(str(cfg.get("playlists_folder", "")))

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not self._centered_once:
            self._centered_once = True
            center_widget_on_cursor_screen(self)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.stop_worker()
        super().closeEvent(event)

    def stop_worker(self) -> None:
        self._watcher.stop()
        self._batch_tab.stop_worker()
        self._converter_tab.stop_worker()

    def _refresh_theme(self) -> None:
        self._batch_tab.refresh_styles()
        self._converter_tab.refresh_styles()
        self._settings_tab.refresh_styles()

    def _validate_and_focus_settings(self, require_xml: bool) -> bool:
        ok: bool = self._settings_tab.validate_for_execution(require_xml=require_xml)
        if not ok:
            self._tabs.setCurrentWidget(self._settings_tab)
        return ok

    def _on_settings_saved(self, cfg: Dict[str, Any]) -> None:
        self._watcher.set_debounce_sec(float(cfg.get("watch_debounce_sec", 2.0)))
        self._watcher.watch_folder(str(cfg.get("playlists_folder", "")))
        self._rescan_playlists()

    def _rescan_playlists(self) -> None:
        folder: str = str(self._settings_tab.get_current_config().get("playlists_folder", "")).strip()
        items: List[Dict[str, str]] = scan_playlist_files(folder) if folder and Path(folder).is_dir() else []
        self._batch_tab.set_playlist_items(items)
        self._converter_tab.set_playlist_items(items)
