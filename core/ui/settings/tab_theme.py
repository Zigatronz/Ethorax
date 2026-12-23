from __future__ import annotations
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from core.logger import logger
from core.notification import notification_manager
from core.theme import USER_THEME_DIR, color_with_alpha, get_colors, theme_manager
from core.ui.settings.config_store import settings_notifier, update_setting
from core.ui.widgets.controls import clear_layout


# Standard audio cue names checked for every theme pack
STANDARD_SOUND_KEYS: Tuple[str, ...] = ("notify", "warning", "error")


def _play_wav_preview(wav_path: Path) -> None:
    # Plays a specific theme WAV sound non-blockingly for settings preview
    if not wav_path.is_file():
        return

    def _worker(file_path: str) -> None:
        try:
            if sys.platform == "win32":
                import winsound

                winsound.PlaySound(file_path, winsound.SND_FILENAME | winsound.SND_ASYNC)
            else:
                for player in ("paplay", "aplay", "ffplay"):
                    try:
                        cmd: List[str] = (
                            [player, file_path]
                            if player != "ffplay"
                            else [player, "-nodisp", "-autoexit", file_path]
                        )
                        subprocess.run(
                            cmd,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=4.0,
                            check=False,
                        )
                        break
                    except FileNotFoundError:
                        continue
        except Exception as exc:
            logger.debug(f"Theme sound preview skipped for {file_path}: {exc}")

    threading.Thread(target=_worker, args=(str(wav_path),), daemon=True).start()


def _discover_theme_sounds(theme_data: Dict[str, Any]) -> Dict[str, Path]:
    # Collects WAV files physically bundled inside the theme's own folder
    discovered: Dict[str, Path] = {}
    folder_str: str = str(theme_data.get("_folder", "")).strip()
    if not folder_str:
        return discovered

    folder_path: Path = Path(folder_str)
    if not folder_path.is_dir():
        return discovered

    sounds_map: Any = theme_data.get("sounds", {})
    if isinstance(sounds_map, dict):
        for raw_key, raw_rel in sounds_map.items():
            key: str = str(raw_key or "").strip().lower()
            rel_str: str = str(raw_rel or "").strip()
            if not key or not rel_str:
                continue
            candidate: Path = folder_path / rel_str
            if candidate.is_file():
                discovered[key] = candidate

    sounds_dir: Path = folder_path / "sounds"
    if sounds_dir.is_dir():
        for wav_file in sorted(sounds_dir.glob("*.wav"), key=lambda p: p.name.lower()):
            stem: str = wav_file.stem.strip().lower()
            if stem and stem not in discovered:
                discovered[stem] = wav_file

    return discovered


class ThemeManagerTab(QWidget):
    # Two-pane Theme Manager tab with live list highlighting, color swatches, sound preview, and instant Apply
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsTabPage")
        self._selected_theme_id: Optional[str] = None
        self._themes_cache: Dict[str, Dict[str, Any]] = {}
        self._init_ui()
        self.refresh_themes()

    def _init_ui(self) -> None:
        root_vbox: QVBoxLayout = QVBoxLayout(self)
        root_vbox.setContentsMargins(6, 6, 12, 6)
        root_vbox.setSpacing(10)

        # Top toolbar
        top_bar: QHBoxLayout = QHBoxLayout()
        top_bar.setSpacing(8)

        btn_reload: QPushButton = QPushButton("Reload Themes")
        btn_reload.setObjectName("secondaryBtn")
        btn_reload.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_reload.clicked.connect(self._on_reload_themes)
        top_bar.addWidget(btn_reload)

        btn_open_user_dir: QPushButton = QPushButton("Open Custom Themes Folder")
        btn_open_user_dir.setObjectName("secondaryBtn")
        btn_open_user_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_open_user_dir.clicked.connect(self._open_user_themes_dir)
        top_bar.addWidget(btn_open_user_dir)

        top_bar.addStretch()

        self.lbl_summary: QLabel = QLabel("")
        self.lbl_summary.setObjectName("hintLabel")
        top_bar.addWidget(self.lbl_summary)
        root_vbox.addLayout(top_bar)

        # Split two-side layout: Left theme list | Right theme detail inspector
        split_hbox: QHBoxLayout = QHBoxLayout()
        split_hbox.setSpacing(14)

        self.left_scroll: QScrollArea = QScrollArea()
        self.left_scroll.setObjectName("settingsInsetScroll")
        self.left_scroll.setWidgetResizable(True)
        self.left_scroll.viewport().setObjectName("settingsInsetViewport")

        self.list_container: QWidget = QWidget()
        self.list_container.setObjectName("settingsTransparentBody")
        self.list_layout: QVBoxLayout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(8, 8, 16, 8)
        self.list_layout.setSpacing(6)
        self.left_scroll.setWidget(self.list_container)
        split_hbox.addWidget(self.left_scroll, 5)

        self.detail_frame: QFrame = QFrame()
        self.detail_frame.setObjectName("detailFrame")
        detail_outer: QVBoxLayout = QVBoxLayout(self.detail_frame)
        detail_outer.setContentsMargins(14, 14, 14, 14)
        detail_outer.setSpacing(10)

        detail_scroll: QScrollArea = QScrollArea()
        detail_scroll.setObjectName("settingsTransparentScroll")
        detail_scroll.setWidgetResizable(True)
        detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        detail_scroll.viewport().setObjectName("settingsTransparentViewport")

        detail_body: QWidget = QWidget()
        detail_body.setObjectName("settingsTransparentBody")
        detail_layout: QVBoxLayout = QVBoxLayout(detail_body)
        detail_layout.setContentsMargins(0, 0, 10, 4)
        detail_layout.setSpacing(10)

        # Header row: Theme title + badges
        hdr_row: QHBoxLayout = QHBoxLayout()
        hdr_row.setSpacing(8)
        self.lbl_theme_title: QLabel = QLabel("Select a theme")
        self.lbl_theme_title.setObjectName("detailAccentTitle")
        hdr_row.addWidget(self.lbl_theme_title, 1)

        self.lbl_active_badge: QLabel = QLabel("ACTIVE")
        self.lbl_active_badge.setObjectName("accentBadgeLabel")
        self.lbl_active_badge.setVisible(False)
        hdr_row.addWidget(self.lbl_active_badge)
        detail_layout.addLayout(hdr_row)

        self.lbl_theme_meta: QLabel = QLabel("")
        self.lbl_theme_meta.setObjectName("hintLabel")
        self.lbl_theme_meta.setWordWrap(True)
        detail_layout.addWidget(self.lbl_theme_meta)

        self.lbl_theme_desc: QLabel = QLabel("")
        self.lbl_theme_desc.setObjectName("secondaryBodyLabel")
        self.lbl_theme_desc.setWordWrap(True)
        detail_layout.addWidget(self.lbl_theme_desc)

        # Color Palette section
        lbl_pal_hdr: QLabel = QLabel("Color Palette")
        lbl_pal_hdr.setObjectName("sectionSubHeader")
        detail_layout.addWidget(lbl_pal_hdr)

        self.palette_container: QWidget = QWidget()
        self.palette_container.setObjectName("settingsTransparentBody")
        self.palette_layout: QVBoxLayout = QVBoxLayout(self.palette_container)
        self.palette_layout.setContentsMargins(0, 0, 0, 0)
        self.palette_layout.setSpacing(8)
        detail_layout.addWidget(self.palette_container)

        # Sounds section
        lbl_snd_hdr: QLabel = QLabel("Theme Sounds")
        lbl_snd_hdr.setObjectName("sectionSubHeader")
        detail_layout.addWidget(lbl_snd_hdr)

        self.sounds_container: QWidget = QWidget()
        self.sounds_container.setObjectName("settingsTransparentBody")
        self.sounds_layout: QVBoxLayout = QVBoxLayout(self.sounds_container)
        self.sounds_layout.setContentsMargins(0, 0, 0, 0)
        self.sounds_layout.setSpacing(6)
        detail_layout.addWidget(self.sounds_container)

        detail_layout.addStretch()
        detail_scroll.setWidget(detail_body)
        detail_outer.addWidget(detail_scroll, 1)

        # Fixed bottom action buttons inside right detail pane
        action_row: QHBoxLayout = QHBoxLayout()
        action_row.setSpacing(8)

        self.btn_open_folder: QPushButton = QPushButton("Open Folder")
        self.btn_open_folder.setObjectName("secondaryBtn")
        self.btn_open_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_folder.clicked.connect(self._open_selected_theme_folder)
        action_row.addWidget(self.btn_open_folder)

        action_row.addStretch()

        self.btn_apply_theme: QPushButton = QPushButton("Apply Theme")
        self.btn_apply_theme.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_apply_theme.clicked.connect(self._apply_selected_theme)
        action_row.addWidget(self.btn_apply_theme)

        detail_outer.addLayout(action_row)
        split_hbox.addWidget(self.detail_frame, 7)
        root_vbox.addLayout(split_hbox, 1)

    def refresh_themes(self, rescan: bool = True) -> None:
        # Reloads theme list on the left and keeps selection & active highlight synchronized
        if rescan:
            self._themes_cache = theme_manager.get_available_themes()
        else:
            self._themes_cache = dict(theme_manager.themes)

        active_id: str = theme_manager.get_active_theme_id()
        if self._selected_theme_id not in self._themes_cache:
            self._selected_theme_id = active_id if active_id in self._themes_cache else next(
                iter(self._themes_cache.keys()), None
            )

        active_theme = self._themes_cache.get(active_id, {})
        active_name: str = str(active_theme.get("name", active_id))
        self.lbl_summary.setText(
            f"{len(self._themes_cache)} theme(s) found  ·  Active: {active_name}"
        )

        self._rebuild_theme_list(active_id)
        if self._selected_theme_id is not None:
            self._inspect_theme(self._selected_theme_id, refresh_list=False)

    def _rebuild_theme_list(self, active_id: str) -> None:
        vbar = self.left_scroll.verticalScrollBar() if hasattr(self, "left_scroll") else None
        saved_scroll: int = int(vbar.value()) if vbar is not None else 0
        self.list_container.setUpdatesEnabled(False)
        clear_layout(self.list_layout)
        c: Dict[str, str] = get_colors()

        for t_id, t_data in self._themes_cache.items():
            is_active: bool = t_id == active_id
            is_selected: bool = t_id == self._selected_theme_id
            is_builtin: bool = str(t_data.get("_source", "")).lower() == "core"
            display_name: str = str(t_data.get("name", t_id))
            label_text: str = f"{display_name} (built-in)" if is_builtin else display_name

            row_frame: QFrame = QFrame()
            if is_active:
                row_frame.setObjectName("themeListRowActive")
            elif is_selected:
                row_frame.setObjectName("themeListRowSelected")
            else:
                row_frame.setObjectName("settingsListRow")

            row_lay: QHBoxLayout = QHBoxLayout(row_frame)
            row_lay.setContentsMargins(8, 6, 8, 6)
            row_lay.setSpacing(8)

            # Mini 3-dot seed swatch preview
            seeds: Dict[str, str] = dict(t_data.get("seeds", {}))
            dots_wrap: QHBoxLayout = QHBoxLayout()
            dots_wrap.setContentsMargins(0, 0, 0, 0)
            dots_wrap.setSpacing(3)
            for seed_key in ("primary", "secondary", "neutral"):
                hex_val: str = str(seeds.get(seed_key, c["accent"]))
                dot: QFrame = QFrame()
                dot.setFixedSize(10, 10)
                dot.setStyleSheet(
                    f"QFrame {{ background-color: {hex_val}; border: 1px solid {c['border_strong']}; border-radius: 5px; }}"
                )
                dots_wrap.addWidget(dot)
            row_lay.addLayout(dots_wrap)

            btn_select: QPushButton = QPushButton(label_text)
            btn_select.setObjectName("themeListSelectActiveBtn" if is_active else "extListSelectBtn")
            btn_select.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn_select.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_select.clicked.connect(lambda checked=False, tid=t_id: self._inspect_theme(tid, refresh_list=True))
            row_lay.addWidget(btn_select, 1)

            if is_active:
                active_pill: QLabel = QLabel("ACTIVE")
                active_pill.setObjectName("themeActivePill")
                row_lay.addWidget(active_pill)

            self.list_layout.addWidget(row_frame)

        self.list_layout.addStretch()
        self.list_container.setUpdatesEnabled(True)
        if vbar is not None:
            def _restore_scroll(pos: int = saved_scroll) -> None:
                try:
                    bar = self.left_scroll.verticalScrollBar()
                    bar.setValue(min(pos, bar.maximum()))
                except RuntimeError:
                    pass
            _restore_scroll()
            QTimer.singleShot(0, _restore_scroll)

    def _build_swatch_card(self, label: str, hex_code: str, colors: Dict[str, str]) -> QFrame:
        card: QFrame = QFrame()
        card.setObjectName("themeSwatchCard")
        row: QHBoxLayout = QHBoxLayout(card)
        row.setContentsMargins(8, 6, 8, 6)
        row.setSpacing(8)

        preview: QFrame = QFrame()
        preview.setFixedSize(22, 22)
        preview.setStyleSheet(
            f"QFrame {{ background-color: {hex_code}; border: 1px solid {colors['border_strong']}; border-radius: 5px; }}"
        )
        row.addWidget(preview)

        text_col: QVBoxLayout = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)

        lbl_name: QLabel = QLabel(label)
        lbl_name.setObjectName("listItemTitle")
        text_col.addWidget(lbl_name)

        lbl_hex: QLabel = QLabel(hex_code.upper())
        lbl_hex.setObjectName("listItemMonoMeta")
        lbl_hex.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        text_col.addWidget(lbl_hex)

        row.addLayout(text_col, 1)
        return card

    def _inspect_theme(self, theme_id: str, refresh_list: bool = True) -> None:
        t_data: Optional[Dict[str, Any]] = self._themes_cache.get(theme_id)
        if not t_data:
            return

        self._selected_theme_id = theme_id
        active_id: str = theme_manager.get_active_theme_id()
        is_active: bool = theme_id == active_id
        is_builtin: bool = str(t_data.get("_source", "")).lower() == "core"
        c: Dict[str, str] = get_colors()

        if refresh_list:
            self._rebuild_theme_list(active_id)

        name: str = str(t_data.get("name", theme_id))
        author: str = str(t_data.get("author", "Zigatronz"))
        mode: str = str(t_data.get("mode", "dark")).title()
        source_label: str = "Built-in" if is_builtin else "Custom (userdata/theme)"
        desc: str = str(t_data.get("description", "")).strip() or "No description provided."

        self.lbl_theme_title.setText(name)
        self.lbl_active_badge.setVisible(is_active)
        self.lbl_theme_meta.setText(f"ID: {theme_id}  ·  Author: {author}  ·  {source_label}  ·  {mode} Mode")
        self.lbl_theme_desc.setText(desc)

        # Populate color palette previews + hex codes
        clear_layout(self.palette_layout)

        seeds_hdr: QLabel = QLabel("Seed Colors (theme.json)")
        seeds_hdr.setObjectName("hintLabel")
        self.palette_layout.addWidget(seeds_hdr)

        seeds: Dict[str, str] = dict(t_data.get("seeds", {}))
        seeds_row: QHBoxLayout = QHBoxLayout()
        seeds_row.setContentsMargins(0, 0, 0, 0)
        seeds_row.setSpacing(6)
        for role_label, seed_key in (("Primary", "primary"), ("Secondary", "secondary"), ("Neutral", "neutral")):
            hex_val: str = str(seeds.get(seed_key, "#000000"))
            seeds_row.addWidget(self._build_swatch_card(role_label, hex_val, c), 1)
        self.palette_layout.addLayout(seeds_row)

        tokens_hdr: QLabel = QLabel("Generated OKLCH UI Tokens")
        tokens_hdr.setObjectName("hintLabel")
        self.palette_layout.addWidget(tokens_hdr)

        t_colors: Dict[str, str] = dict(t_data.get("colors", {}))
        token_grid: QGridLayout = QGridLayout()
        token_grid.setContentsMargins(0, 0, 0, 0)
        token_grid.setHorizontalSpacing(6)
        token_grid.setVerticalSpacing(6)

        preview_tokens: List[Tuple[str, str]] = [
            ("Canvas", "bg_canvas"),
            ("Surface", "bg_surface"),
            ("Card", "bg_card"),
            ("Text Primary", "text_primary"),
            ("Accent", "accent"),
            ("Success", "success"),
            ("Warning", "warning"),
            ("Error", "error"),
        ]
        for idx, (tok_label, tok_key) in enumerate(preview_tokens):
            tok_hex: str = str(t_colors.get(tok_key, "#000000"))
            token_grid.addWidget(self._build_swatch_card(tok_label, tok_hex, c), idx // 2, idx % 2)
        self.palette_layout.addLayout(token_grid)

        # Populate sounds checklist + play buttons
        clear_layout(self.sounds_layout)
        discovered_sounds: Dict[str, Path] = _discover_theme_sounds(t_data)
        folder_path: Path = Path(str(t_data.get("_folder", "")))

        if not discovered_sounds:
            empty_card: QFrame = QFrame()
            empty_card.setObjectName("settingsListRow")
            empty_lay: QHBoxLayout = QHBoxLayout(empty_card)
            empty_lay.setContentsMargins(10, 8, 10, 8)
            note_lbl: QLabel = QLabel(
                "No custom sounds included in this theme (uses default Ethorax audio cues)."
            )
            note_lbl.setObjectName("emptyItalicLabel")
            note_lbl.setWordWrap(True)
            empty_lay.addWidget(note_lbl)
            self.sounds_layout.addWidget(empty_card)
        else:
            ordered_keys: List[str] = list(STANDARD_SOUND_KEYS)
            for extra_key in sorted(discovered_sounds.keys()):
                if extra_key not in ordered_keys:
                    ordered_keys.append(extra_key)

            for s_key in ordered_keys:
                wav_path: Optional[Path] = discovered_sounds.get(s_key)
                s_row_frame: QFrame = QFrame()
                s_row_frame.setObjectName("settingsListRow")
                s_row: QHBoxLayout = QHBoxLayout(s_row_frame)
                s_row.setContentsMargins(10, 6, 8, 6)
                s_row.setSpacing(8)

                if wav_path is not None:
                    check_lbl: QLabel = QLabel("✓")
                    check_lbl.setObjectName("statusSuccessLabel")
                    check_lbl.setFixedWidth(14)
                    s_row.addWidget(check_lbl)

                    try:
                        rel_display: str = wav_path.relative_to(folder_path).as_posix()
                    except Exception:
                        rel_display = wav_path.name

                    info_col: QVBoxLayout = QVBoxLayout()
                    info_col.setContentsMargins(0, 0, 0, 0)
                    info_col.setSpacing(1)
                    key_lbl: QLabel = QLabel(s_key)
                    key_lbl.setObjectName("listItemTitle")
                    info_col.addWidget(key_lbl)
                    file_lbl: QLabel = QLabel(rel_display)
                    file_lbl.setObjectName("listItemMonoMeta")
                    info_col.addWidget(file_lbl)
                    s_row.addLayout(info_col, 1)

                    btn_play: QPushButton = QPushButton("▶ Play")
                    btn_play.setObjectName("compactSecondaryBtn")
                    btn_play.setFixedHeight(26)
                    btn_play.setCursor(Qt.CursorShape.PointingHandCursor)
                    btn_play.clicked.connect(lambda checked=False, p=wav_path: _play_wav_preview(p))
                    s_row.addWidget(btn_play)
                else:
                    miss_lbl: QLabel = QLabel("○")
                    miss_lbl.setObjectName("statusMutedLabel")
                    miss_lbl.setFixedWidth(14)
                    s_row.addWidget(miss_lbl)

                    info_col = QVBoxLayout()
                    info_col.setContentsMargins(0, 0, 0, 0)
                    info_col.setSpacing(1)
                    key_lbl = QLabel(s_key)
                    key_lbl.setObjectName("mutedSmallLabel")
                    info_col.addWidget(key_lbl)
                    miss_sub: QLabel = QLabel("Not included (falls back to default)")
                    miss_sub.setObjectName("listItemMonoSmall")
                    info_col.addWidget(miss_sub)
                    s_row.addLayout(info_col, 1)

                self.sounds_layout.addWidget(s_row_frame)

        # Update bottom buttons
        self.btn_open_folder.setEnabled(folder_path.is_dir())
        if is_active:
            self.btn_apply_theme.setText("Currently Active")
            self.btn_apply_theme.setEnabled(False)
        else:
            self.btn_apply_theme.setText("Apply Theme")
            self.btn_apply_theme.setEnabled(True)

    def _on_reload_themes(self) -> None:
        self.refresh_themes(rescan=True)
        notification_manager.notify(
            title="Themes Reloaded",
            message=f"Scanned {len(self._themes_cache)} theme(s) from core/theme and userdata/theme.",
            level="notify",
        )

    def _open_user_themes_dir(self) -> None:
        USER_THEME_DIR.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(USER_THEME_DIR)))

    def _open_selected_theme_folder(self) -> None:
        if not self._selected_theme_id:
            return
        t_data = self._themes_cache.get(self._selected_theme_id)
        if t_data and t_data.get("_folder"):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(t_data["_folder"])))

    def _apply_selected_theme(self) -> None:
        if not self._selected_theme_id:
            return
        target_id: str = self._selected_theme_id
        t_data = self._themes_cache.get(target_id, {})
        t_name: str = str(t_data.get("name", target_id))

        update_setting("theme", target_id)
        theme_manager.notify_theme_changed()
        settings_notifier.all_settings_reloaded.emit()
        self.refresh_themes(rescan=False)
        notification_manager.notify(
            title="Theme Applied",
            message=f"Switched active theme to '{t_name}'.",
            level="notify",
        )


def build_theme_tab(dlg: Any) -> QWidget:
    # Builds the dedicated two-pane Theme Manager tab and attaches it on SettingsDialog
    tab: ThemeManagerTab = ThemeManagerTab(parent=dlg)
    dlg.theme_manager_tab = tab
    return tab
