from __future__ import annotations

from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QIcon, QMouseEvent
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core.logger import logger
from core.notification import center_widget_on_cursor_screen, load_ethorax_icon
from core.settings import get_setting
from core.theme import apply_theme, get_colors, theme_manager

from extensions.minesweeper.internal.audio import AudioManager
from extensions.minesweeper.internal.models import (
    CellState,
    DIFFICULTY_CONFIGS,
    Difficulty,
    ExtensionStorageData,
    GameStatus,
    MAX_SOLVE_ATTEMPTS,
    SavedGameState,
    UI_SCALE_OPTIONS,
    VOLUME_OPTIONS,
)
from extensions.minesweeper.internal.solver import (
    compute_initial_reveal_coords,
    flood_reveal,
    generate_solvable_board,
    get_neighbors,
)

NUMBER_COLORS: Dict[int, str] = {
    1: "#3b82f6",
    2: "#22c55e",
    3: "#ef4444",
    4: "#8b5cf6",
    5: "#f59e0b",
    6: "#06b6d4",
    7: "#ec4899",
    8: "#9ca3af",
}


class CellButton(QPushButton):
    def __init__(
        self,
        row: int,
        col: int,
        on_left_click: Callable[[int, int], None],
        on_right_click: Callable[[int, int], None],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.row: int = row
        self.col: int = col
        self._on_left_click: Callable[[int, int], None] = on_left_click
        self._on_right_click: Callable[[int, int], None] = on_right_click
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            window = self.window()
            if isinstance(window, MinesweeperWindow):
                window._set_surprise_face(True)
            self._on_left_click(self.row, self.col)
            if isinstance(window, MinesweeperWindow):
                window._set_surprise_face(False)
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._on_right_click(self.row, self.col)
            event.accept()
            return
        super().mousePressEvent(event)


class MinesweeperWindow(QMainWindow):
    def __init__(
        self,
        extension_dir: Path,
        storage_data: ExtensionStorageData,
        on_save_storage: Callable[[ExtensionStorageData], None],
        on_request_highscore_dialog: Callable[[], None],
        on_record_win: Callable[[Difficulty, str, int], None],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._extension_dir: Path = extension_dir
        self._storage: ExtensionStorageData = storage_data
        self._on_save_storage: Callable[[ExtensionStorageData], None] = on_save_storage
        self._on_request_highscore_dialog: Callable[[], None] = on_request_highscore_dialog
        self._on_record_win: Callable[[Difficulty, str, int], None] = on_record_win

        self._audio: AudioManager = AudioManager(
            audio_dir=self._extension_dir / "internal" / "audio",
            volume_percent=self._storage.volume,
        )
        self._timer: QTimer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._on_timer_tick)

        self._resume_timer: QTimer = QTimer(self)
        self._resume_timer.setSingleShot(True)
        self._resume_timer.setInterval(100)
        self._resume_timer.timeout.connect(self._finish_resume_after_focus)

        self._is_unfocused_hidden: bool = False
        self._resume_grace_active: bool = False
        self._centered_once: bool = False
        self._cell_buttons: List[List[CellButton]] = []
        self._scale_actions: Dict[int, QAction] = {}
        self._volume_actions: Dict[int, QAction] = {}

        self._ensure_game_grids_valid()
        self.setWindowTitle("Minesweeper")
        self._apply_window_icon()

        self._build_menu_bar()
        self._build_central_ui()
        self._rebuild_board_grid()
        self._sync_menu_checks()
        self._apply_ethorax_theme()
        self._refresh_all_ui()

        theme_manager.theme_changed.connect(self._apply_ethorax_theme)

    def _apply_window_icon(self) -> None:
        icon_path = self._extension_dir / "icon.svg"
        if icon_path.is_file():
            svg_icon = QIcon(str(icon_path.resolve()))
            if not svg_icon.isNull():
                self.setWindowIcon(svg_icon)
                return
        fallback = load_ethorax_icon()
        if not fallback.isNull():
            self.setWindowIcon(fallback)

    def _ensure_game_grids_valid(self) -> None:
        game = self._storage.game
        config = DIFFICULTY_CONFIGS[game.difficulty]
        rows, cols = config.rows, config.cols

        if len(game.mines) != rows or any(len(r) != cols for r in game.mines):
            game.mines = [[False for _ in range(cols)] for _ in range(rows)]
        if len(game.states) != rows or any(len(r) != cols for r in game.states):
            game.states = [[CellState.HIDDEN for _ in range(cols)] for _ in range(rows)]
        if len(game.adjacent_counts) != rows or any(len(r) != cols for r in game.adjacent_counts):
            game.adjacent_counts = [[0 for _ in range(cols)] for _ in range(rows)]

    def _build_menu_bar(self) -> None:
        menu_bar = self.menuBar()

        game_menu: QMenu = menu_bar.addMenu("Game")
        new_game_menu: QMenu = game_menu.addMenu("New Game")

        for diff in (Difficulty.EASY, Difficulty.MEDIUM, Difficulty.HARD):
            config = DIFFICULTY_CONFIGS[diff]
            action = QAction(f"{config.label} ({config.rows}x{config.cols} {config.mines}m)", self)
            action.triggered.connect(lambda _checked=False, d=diff: self.start_new_game(d))
            new_game_menu.addAction(action)

        highscore_action = QAction("High Score", self)
        highscore_action.triggered.connect(self._on_request_highscore_dialog)
        game_menu.addAction(highscore_action)

        game_menu.addSeparator()

        exit_action = QAction("Exit", self)
        exit_action.triggered.connect(self.close)
        game_menu.addAction(exit_action)

        visual_menu: QMenu = menu_bar.addMenu("Visual")

        scale_menu: QMenu = visual_menu.addMenu("UI Scaling")
        scale_group = QActionGroup(self)
        scale_group.setExclusive(True)
        for percent in UI_SCALE_OPTIONS:
            action = QAction(f"{percent}%", self)
            action.setCheckable(True)
            action.triggered.connect(lambda _checked=False, p=percent: self.set_ui_scale(p))
            scale_group.addAction(action)
            scale_menu.addAction(action)
            self._scale_actions[percent] = action

        volume_menu: QMenu = visual_menu.addMenu("Audio Volume")
        volume_group = QActionGroup(self)
        volume_group.setExclusive(True)
        for vol in VOLUME_OPTIONS:
            label = "Mute" if vol == 0 else f"{vol}%"
            action = QAction(label, self)
            action.setCheckable(True)
            action.triggered.connect(lambda _checked=False, v=vol: self.set_volume(v))
            volume_group.addAction(action)
            volume_menu.addAction(action)
            self._volume_actions[vol] = action

    def _build_central_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)

        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(12, 12, 12, 12)
        root_layout.setSpacing(10)

        hud_layout = QGridLayout()
        hud_layout.setContentsMargins(0, 0, 0, 0)
        hud_layout.setSpacing(8)
        hud_layout.setColumnStretch(0, 1)
        hud_layout.setColumnStretch(1, 0)
        hud_layout.setColumnStretch(2, 1)

        self._mines_label = QLabel("Mines: 0", central)
        self._mines_label.setObjectName("hudLabel")
        self._mines_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        hud_layout.addWidget(self._mines_label, 0, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        self._face_button = QPushButton("🙂", central)
        self._face_button.setObjectName("faceButton")
        self._face_button.setFixedSize(QSize(38, 38))
        self._face_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._face_button.clicked.connect(self._reset_current_difficulty)
        hud_layout.addWidget(self._face_button, 0, 1, Qt.AlignmentFlag.AlignCenter)

        self._timer_label = QLabel("00:00", central)
        self._timer_label.setObjectName("hudLabel")
        self._timer_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        hud_layout.addWidget(self._timer_label, 0, 2, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        root_layout.addLayout(hud_layout)

        self._board_stack = QStackedWidget(central)

        self._board_container = QWidget(self._board_stack)
        self._board_grid = QGridLayout(self._board_container)
        self._board_grid.setContentsMargins(0, 0, 0, 0)
        self._board_grid.setSpacing(2)
        self._board_stack.addWidget(self._board_container)

        self._privacy_overlay = QFrame(self._board_stack)
        self._privacy_overlay.setObjectName("privacyOverlay")
        overlay_layout = QVBoxLayout(self._privacy_overlay)
        overlay_layout.setContentsMargins(12, 12, 12, 12)
        overlay_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._privacy_text = QLabel("Paused\nClick to resume", self._privacy_overlay)
        self._privacy_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._privacy_text.setWordWrap(True)
        self._privacy_text.setObjectName("privacyText")
        overlay_layout.addWidget(self._privacy_text)
        self._board_stack.addWidget(self._privacy_overlay)

        board_row_layout = QHBoxLayout()
        board_row_layout.setContentsMargins(0, 0, 0, 0)
        board_row_layout.addStretch(1)
        board_row_layout.addWidget(self._board_stack)
        board_row_layout.addStretch(1)
        root_layout.addLayout(board_row_layout)

    def _rebuild_board_grid(self) -> None:
        while self._board_grid.count():
            item = self._board_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._cell_buttons.clear()

        config = DIFFICULTY_CONFIGS[self._storage.game.difficulty]
        for r in range(config.rows):
            row_buttons: List[CellButton] = []
            for c in range(config.cols):
                btn = CellButton(
                    row=r,
                    col=c,
                    on_left_click=self._handle_left_click,
                    on_right_click=self._handle_right_click,
                    parent=self._board_container,
                )
                self._board_grid.addWidget(btn, r, c)
                row_buttons.append(btn)
            self._cell_buttons.append(row_buttons)

        self._apply_cell_sizing()

    def _apply_cell_sizing(self) -> None:
        scale_factor = self._storage.ui_scale / 100.0
        cell_size = max(16, int(round(30 * scale_factor)))
        font_size = max(8, int(round(12 * scale_factor)))

        for row_buttons in self._cell_buttons:
            for btn in row_buttons:
                btn.setFixedSize(QSize(cell_size, cell_size))
                font = btn.font()
                font.setPointSize(font_size)
                font.setBold(True)
                btn.setFont(font)

        config = DIFFICULTY_CONFIGS[self._storage.game.difficulty]
        board_w = config.cols * (cell_size + 2) - 2
        board_h = config.rows * (cell_size + 2) - 2
        self._board_stack.setFixedSize(QSize(board_w, board_h))
        self._board_container.setFixedSize(QSize(board_w, board_h))
        self._privacy_overlay.setFixedSize(QSize(board_w, board_h))
        overlay_font_size = max(9, min(14, int(round(12 * scale_factor))))
        overlay_font = self._privacy_text.font()
        overlay_font.setPointSize(overlay_font_size)
        overlay_font.setBold(True)
        self._privacy_text.setFont(overlay_font)
        if board_w < 210:
            self._privacy_text.setText("Paused")
        else:
            self._privacy_text.setText("Paused\nClick to resume")
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16777215, 16777215)
        if self.layout() is not None:
            self.layout().invalidate()
            self.layout().activate()
        central = self.centralWidget()
        if central is not None:
            central.setMinimumSize(0, 0)
            central.setMaximumSize(16777215, 16777215)
            if central.layout() is not None:
                central.layout().invalidate()
                central.layout().activate()
        if self.layout() is not None:
            self.layout().invalidate()
            self.layout().activate()
        locked_size = self.sizeHint()
        self.setWindowFlag(Qt.WindowType.MSWindowsFixedSizeDialogHint, True)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setMinimumSize(locked_size)
        self.setMaximumSize(locked_size)
        self.resize(locked_size)
        if self.isVisible():
            self.repaint()

    def _apply_ethorax_theme(self) -> None:
        apply_theme(self)
        colors = get_colors()
        surface = colors.get("surface", "#1e1e1e")
        surface_alt = colors.get("surface_alt", "#2b2b2b")
        border = colors.get("border", "#3f3f3f")
        text = colors.get("text", "#e8e8e8")
        accent = colors.get("accent", "#d86b3e")

        self.setStyleSheet(
            f"""
            QMainWindow {{
                background-color: {surface};
                color: {text};
            }}
            QLabel#hudLabel {{
                font-size: 14px;
                font-weight: 700;
                color: {text};
                padding: 4px 2px;
                background-color: transparent;
                border: none;
            }}
            QPushButton#faceButton {{
                font-size: 20px;
                background-color: {surface_alt};
                color: {text};
                border: 2px solid {border};
                border-radius: 6px;
                padding: 0px;
            }}
            QPushButton#faceButton:hover {{
                border-color: {accent};
            }}
            QPushButton#faceButton:pressed {{
                background-color: {surface};
            }}
            QFrame#privacyOverlay {{
                background-color: #6b6b6b;
                border: 1px solid {border};
                border-radius: 8px;
            }}
            QLabel#privacyText {{
                color: #f3f4f6;
                font-size: 15px;
                font-weight: 700;
            }}
            """
        )
        self._refresh_all_cells()

    def _sync_menu_checks(self) -> None:
        for percent, action in self._scale_actions.items():
            action.setChecked(percent == self._storage.ui_scale)
        for vol, action in self._volume_actions.items():
            action.setChecked(vol == self._storage.volume)

    def set_ui_scale(self, percent: int) -> None:
        if percent not in UI_SCALE_OPTIONS:
            return
        self._storage.ui_scale = percent
        self._sync_menu_checks()
        self._apply_cell_sizing()
        self._refresh_all_cells()
        self._on_save_storage(self._storage)
        QTimer.singleShot(0, self._apply_cell_sizing)

    def set_volume(self, volume_percent: int) -> None:
        if volume_percent not in VOLUME_OPTIONS:
            return
        self._storage.volume = volume_percent
        self._audio.set_volume_percent(volume_percent)
        self._sync_menu_checks()
        self._on_save_storage(self._storage)

    def has_unfinished_game(self) -> bool:
        game = self._storage.game
        return game.status == GameStatus.PLAYING or (
            game.status == GameStatus.IDLE and game.board_generated
        )

    def get_current_difficulty(self) -> Difficulty:
        return self._storage.game.difficulty

    def start_new_game(self, difficulty: Difficulty) -> None:
        self._timer.stop()
        config = DIFFICULTY_CONFIGS[difficulty]
        self._storage.game = SavedGameState(
            difficulty=difficulty,
            status=GameStatus.IDLE,
            elapsed_seconds=0,
            board_generated=False,
            mines=[[False for _ in range(config.cols)] for _ in range(config.rows)],
            states=[[CellState.HIDDEN for _ in range(config.cols)] for _ in range(config.rows)],
            adjacent_counts=[[0 for _ in range(config.cols)] for _ in range(config.rows)],
            exploded_cell=None,
            failed_solve_streak=0,
            needs_retry_click=False,
        )
        self._rebuild_board_grid()
        self._apply_ethorax_theme()
        self._refresh_all_ui()
        self._on_save_storage(self._storage)

    def _on_timer_tick(self) -> None:
        game = self._storage.game
        if game.status != GameStatus.PLAYING or self._is_unfocused_hidden:
            return
        game.elapsed_seconds += 1
        self._audio.play("tick")
        self._refresh_hud()

    def _handle_left_click(self, row: int, col: int) -> None:
        game = self._storage.game
        if game.status in (GameStatus.WON, GameStatus.LOST):
            return
        if self._is_unfocused_hidden or self._resume_grace_active:
            return

        current_state = game.states[row][col]
        if current_state == CellState.FLAGGED:
            return

        config = DIFFICULTY_CONFIGS[game.difficulty]

        if not game.board_generated:
            mines, counts, initial_revealed, solvable, attempts = generate_solvable_board(
                config=config,
                first_row=row,
                first_col=col,
            )
            if not solvable:
                game.failed_solve_streak += 1
                if game.failed_solve_streak >= MAX_SOLVE_ATTEMPTS:
                    game.needs_retry_click = True
                    game.failed_solve_streak = 0
                    self.setWindowTitle("Minesweeper")
                    self._on_save_storage(self._storage)
                    return

            game.mines = mines
            game.adjacent_counts = counts
            game.board_generated = True
            game.status = GameStatus.PLAYING
            game.failed_solve_streak = 0
            game.needs_retry_click = False

            coords_to_reveal = initial_revealed or compute_initial_reveal_coords(counts, row, col)
            for rr, cc in coords_to_reveal:
                if game.states[rr][cc] == CellState.HIDDEN:
                    game.states[rr][cc] = CellState.REVEALED

            self._audio.play("click")
            self._timer.start()
            self._check_win_or_refresh()
            self._on_save_storage(self._storage)
            logger.debug(
                f"Generated board ({config.key.value}), solvable={solvable}, attempts={attempts}"
            )
            return

        if current_state == CellState.REVEALED:
            self._handle_chord(row, col)
            return

        if game.mines[row][col]:
            game.states[row][col] = CellState.REVEALED
            game.exploded_cell = (row, col)
            game.status = GameStatus.LOST
            self._timer.stop()
            self._reveal_all_mines()
            self._audio.play("lose")
            self._refresh_all_ui()
            self._on_save_storage(self._storage)
            return

        revealed_set = {
            (r, c)
            for r in range(config.rows)
            for c in range(config.cols)
            if game.states[r][c] == CellState.REVEALED
        }
        flood_reveal(row, col, game.adjacent_counts, revealed_set)
        for rr, cc in revealed_set:
            if game.states[rr][cc] == CellState.HIDDEN:
                game.states[rr][cc] = CellState.REVEALED

        self._audio.play("click")
        self._check_win_or_refresh()
        self._on_save_storage(self._storage)

    def _handle_chord(self, row: int, col: int) -> None:
        game = self._storage.game
        clue = game.adjacent_counts[row][col]
        if clue <= 0:
            return

        config = DIFFICULTY_CONFIGS[game.difficulty]
        neighbors = get_neighbors(row, col, config.rows, config.cols)
        flagged_count = sum(1 for nr, nc in neighbors if game.states[nr][nc] == CellState.FLAGGED)
        if flagged_count != clue:
            return

        hit_mine = False
        revealed_any = False
        revealed_set = {
            (r, c)
            for r in range(config.rows)
            for c in range(config.cols)
            if game.states[r][c] == CellState.REVEALED
        }
        for nr, nc in neighbors:
            if game.states[nr][nc] != CellState.HIDDEN:
                continue
            if game.mines[nr][nc]:
                game.states[nr][nc] = CellState.REVEALED
                game.exploded_cell = (nr, nc)
                hit_mine = True
            else:
                flood_reveal(nr, nc, game.adjacent_counts, revealed_set)
                revealed_any = True

        for rr, cc in revealed_set:
            if game.states[rr][cc] == CellState.HIDDEN:
                game.states[rr][cc] = CellState.REVEALED

        if hit_mine:
            game.status = GameStatus.LOST
            self._timer.stop()
            self._reveal_all_mines()
            self._audio.play("lose")
            self._refresh_all_ui()
            self._on_save_storage(self._storage)
            return

        if revealed_any:
            self._audio.play("chord")
        self._check_win_or_refresh()
        self._on_save_storage(self._storage)

    def _handle_right_click(self, row: int, col: int) -> None:
        game = self._storage.game
        if game.status in (GameStatus.WON, GameStatus.LOST):
            return
        if self._is_unfocused_hidden or self._resume_grace_active:
            return

        state = game.states[row][col]
        if state == CellState.REVEALED:
            return

        if state == CellState.HIDDEN:
            game.states[row][col] = CellState.FLAGGED
        else:
            game.states[row][col] = CellState.HIDDEN

        self._audio.play("flag")
        self._refresh_cell(row, col)
        self._refresh_hud()
        self._on_save_storage(self._storage)

    def _reveal_all_mines(self) -> None:
        game = self._storage.game
        config = DIFFICULTY_CONFIGS[game.difficulty]
        for r in range(config.rows):
            for c in range(config.cols):
                if game.mines[r][c]:
                    game.states[r][c] = CellState.REVEALED

    def _flag_all_mines(self) -> None:
        game = self._storage.game
        config = DIFFICULTY_CONFIGS[game.difficulty]
        for r in range(config.rows):
            for c in range(config.cols):
                if game.mines[r][c]:
                    game.states[r][c] = CellState.FLAGGED

    def _check_win_or_refresh(self) -> None:
        game = self._storage.game
        config = DIFFICULTY_CONFIGS[game.difficulty]
        total_cells = config.rows * config.cols
        revealed_count = sum(
            1
            for r in range(config.rows)
            for c in range(config.cols)
            if game.states[r][c] == CellState.REVEALED and not game.mines[r][c]
        )
        if game.board_generated and revealed_count == total_cells - config.mines:
            game.status = GameStatus.WON
            self._flag_all_mines()
            self._timer.stop()
            self._audio.play("win")
            self._refresh_all_ui()
            self._prompt_win_highscore()
            return

        self._refresh_all_ui()

    def _prompt_win_highscore(self) -> None:
        game = self._storage.game
        default_username_raw = get_setting("username", "")
        default_username = default_username_raw if isinstance(default_username_raw, str) else ""

        dialog = QInputDialog(self)
        dialog.setWindowTitle("You Won!")
        dialog.setLabelText(f"Completed in {game.elapsed_seconds}s. Enter your name:")
        dialog.setTextValue(default_username)
        line_edit = dialog.findChild(QLineEdit)
        if line_edit is not None:
            line_edit.setPlaceholderText("Your name here...")

        if dialog.exec() == QInputDialog.DialogCode.Accepted:
            player_name = dialog.textValue().strip() or "Anonymous"
            self._audio.play("highscore")
            self._on_record_win(game.difficulty, player_name, game.elapsed_seconds)

    def _refresh_all_ui(self) -> None:
        self._refresh_hud()
        self._refresh_all_cells()
        self._sync_focus_overlay()

    def _refresh_hud(self) -> None:
        game = self._storage.game
        config = DIFFICULTY_CONFIGS[game.difficulty]
        flagged_count = sum(
            1
            for r in range(config.rows)
            for c in range(config.cols)
            if game.states[r][c] == CellState.FLAGGED
        )
        remaining = max(0, config.mines - flagged_count)
        self._mines_label.setText(f"Mines: {remaining}")

        minutes, seconds = divmod(max(0, game.elapsed_seconds), 60)
        self._timer_label.setText(f"{minutes:02d}:{seconds:02d}")

        self.setWindowTitle("Minesweeper")
        if game.status == GameStatus.WON:
            self._face_button.setText("😎")
        elif game.status == GameStatus.LOST:
            self._face_button.setText("💀")
        elif self._is_unfocused_hidden:
            self._face_button.setText("🤐")
        elif game.needs_retry_click:
            self._face_button.setText("😮")
        elif game.status == GameStatus.PLAYING:
            self._face_button.setText("🙂")
        else:
            self._face_button.setText("🙂")

    def _refresh_all_cells(self) -> None:
        config = DIFFICULTY_CONFIGS[self._storage.game.difficulty]
        for r in range(config.rows):
            for c in range(config.cols):
                self._refresh_cell(r, c)

    def _refresh_cell(self, row: int, col: int) -> None:
        if row >= len(self._cell_buttons) or col >= len(self._cell_buttons[row]):
            return
        btn = self._cell_buttons[row][col]
        game = self._storage.game
        state = game.states[row][col]
        colors = get_colors()
        hidden_bg = colors.get("surface_alt", "#2b2b2b")
        revealed_bg = colors.get("surface", "#191919")
        border = colors.get("border", "#454545")
        text_color = colors.get("text", "#e8e8e8")

        if state == CellState.HIDDEN:
            btn.setText("")
            btn.setStyleSheet(
                f"background-color: {hidden_bg}; color: {text_color}; border: 1px solid {border}; border-radius: 3px;"
            )
            return

        if state == CellState.FLAGGED:
            btn.setText("🚩")
            btn.setStyleSheet(
                f"background-color: {hidden_bg}; color: #f59e0b; border: 1px solid {border}; border-radius: 3px;"
            )
            return

        if game.mines[row][col]:
            is_exploded = game.exploded_cell == (row, col)
            bg = "#dc2626" if is_exploded else "#4b1d1d"
            symbol = "💥" if is_exploded else "💣"
            btn.setText(symbol)
            btn.setStyleSheet(
                f"background-color: {bg}; color: #ffffff; border: 1px solid {border}; border-radius: 3px;"
            )
            return

        clue = game.adjacent_counts[row][col]
        if clue <= 0:
            btn.setText("")
            fg = text_color
        else:
            btn.setText(str(clue))
            fg = NUMBER_COLORS.get(clue, text_color)

        btn.setStyleSheet(
            f"background-color: {revealed_bg}; color: {fg}; border: 1px solid {border}; border-radius: 3px;"
        )

    def _sync_focus_overlay(self) -> None:
        if self._is_unfocused_hidden:
            self._board_stack.setCurrentWidget(self._privacy_overlay)
        else:
            self._board_stack.setCurrentWidget(self._board_container)

    def _finish_resume_after_focus(self) -> None:
        self._resume_grace_active = False
        if not self.isActiveWindow():
            return
        self._is_unfocused_hidden = False
        if self._storage.game.status == GameStatus.PLAYING and self.isVisible():
            self._timer.start()
        self._sync_focus_overlay()
        self._refresh_hud()

    def _set_unfocused_paused(self, paused: bool) -> None:
        if paused:
            self._resume_timer.stop()
            self._resume_grace_active = False
            if self._is_unfocused_hidden:
                return
            self._is_unfocused_hidden = True
            self._timer.stop()
            self._sync_focus_overlay()
            self._refresh_hud()
            return

        if not self._is_unfocused_hidden and not self._resume_grace_active:
            return
        self._resume_grace_active = True
        self._resume_timer.start()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        event_type = event.type()
        if event_type == QEvent.Type.WindowStateChange:
            if bool(self.windowState() & Qt.WindowState.WindowMinimized):
                self._set_unfocused_paused(True)
                return
            if self.isActiveWindow():
                self._set_unfocused_paused(False)
            return
        if event_type == QEvent.Type.ActivationChange:
            if bool(self.windowState() & Qt.WindowState.WindowMinimized) or not self.isActiveWindow():
                self._set_unfocused_paused(True)
            else:
                self._set_unfocused_paused(False)

    def showEvent(self, event: object) -> None:
        super().showEvent(event)
        if not self._centered_once:
            center_widget_on_cursor_screen(self)
            self._centered_once = True
        self._set_unfocused_paused(not self.isActiveWindow())

    def closeEvent(self, event: object) -> None:
        self._timer.stop()
        self._resume_timer.stop()
        self._on_save_storage(self._storage)
        try:
            theme_manager.theme_changed.disconnect(self._apply_ethorax_theme)
        except (RuntimeError, TypeError):
            pass
        super().closeEvent(event)

    def _reset_current_difficulty(self) -> None:
        self.start_new_game(self._storage.game.difficulty)

    def _set_surprise_face(self, surprised: bool) -> None:
        game = self._storage.game
        if game.status in (GameStatus.WON, GameStatus.LOST) or self._is_unfocused_hidden:
            return
        if surprised:
            self._face_button.setText("😮")
            return
        self._face_button.setText("🙂")

    def shutdown(self) -> None:
        self._timer.stop()
        self._resume_timer.stop()
        self._on_save_storage(self._storage)
        self._audio.shutdown()