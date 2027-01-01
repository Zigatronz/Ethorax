from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from PySide6.QtCore import QTimer

from core.extension_manager import get_userdata_path
from core.logger import logger
from core.notification import notification_manager
from core.prompt_overlay import prompt_overlay

from extensions.minesweeper.internal.game_window import MinesweeperWindow
from extensions.minesweeper.internal.highscore_dialog import HighScoreDialog
from extensions.minesweeper.internal.models import (
    DIFFICULTY_CONFIGS,
    Difficulty,
    ExtensionStorageData,
)
from extensions.minesweeper.internal.storage import (
    clear_highscores,
    load_storage_data,
    record_highscore,
    save_storage_data,
)

_EXTENSION_DIR: Path = Path(__file__).resolve().parent

_STORAGE_DATA: Optional[ExtensionStorageData] = None
_GAME_WINDOW: Optional[MinesweeperWindow] = None
_HIGHSCORE_DIALOG: Optional[HighScoreDialog] = None
_PENDING_DIFFICULTY: Optional[Difficulty] = None


def _ensure_storage() -> ExtensionStorageData:
    global _STORAGE_DATA
    if _STORAGE_DATA is None:
        _STORAGE_DATA = load_storage_data()
    return _STORAGE_DATA


def _save_storage(data: ExtensionStorageData) -> None:
    global _STORAGE_DATA
    _STORAGE_DATA = data
    save_storage_data(data)


def _record_win(difficulty: Difficulty, player_name: str, time_seconds: int) -> None:
    data = _ensure_storage()
    record_highscore(data, difficulty, player_name, time_seconds)
    _save_storage(data)

    if _HIGHSCORE_DIALOG is not None:
        try:
            _HIGHSCORE_DIALOG.set_scores(data.highscores)
        except RuntimeError:
            return


def _open_highscore_dialog() -> None:
    global _HIGHSCORE_DIALOG
    data = _ensure_storage()

    if _HIGHSCORE_DIALOG is None:
        parent_widget = _GAME_WINDOW
        _HIGHSCORE_DIALOG = HighScoreDialog(
            scores_by_difficulty=data.highscores,
            on_clear_all_requested=_request_clear_highscores,
            parent=parent_widget,
        )
    else:
        _HIGHSCORE_DIALOG.set_scores(data.highscores)

    _HIGHSCORE_DIALOG.show()
    _HIGHSCORE_DIALOG.raise_()
    _HIGHSCORE_DIALOG.activateWindow()


def _request_clear_highscores() -> None:
    prompt_overlay.enqueue_dialog(
        question="Clear all Minesweeper high scores across every difficulty?",
        options=["Cancel", "Clear All"],
        callback=_on_clear_highscores_choice,
        on_dismiss_callback=None,
        show_all_on_empty=True,
        placeholder="Select an option...",
    )


def _on_clear_highscores_choice(choice: str) -> None:
    if choice != "Clear All":
        return
    data = _ensure_storage()
    clear_highscores(data, difficulty=None)
    _save_storage(data)

    if _HIGHSCORE_DIALOG is not None:
        try:
            _HIGHSCORE_DIALOG.set_scores(data.highscores)
        except RuntimeError:
            return

    notification_manager.notify(
        title="Minesweeper",
        message="All high scores cleared.",
        level="notify",
        duration_ms=5000,
        callback=None,
        play_audio=False,
    )


def _ensure_game_window() -> MinesweeperWindow:
    global _GAME_WINDOW
    data = _ensure_storage()

    if _GAME_WINDOW is None:
        _GAME_WINDOW = MinesweeperWindow(
            extension_dir=_EXTENSION_DIR,
            storage_data=data,
            on_save_storage=_save_storage,
            on_request_highscore_dialog=_open_highscore_dialog,
            on_record_win=_record_win,
            parent=None,
        )
    return _GAME_WINDOW


def _parse_difficulty(raw: Optional[str]) -> Optional[Difficulty]:
    if not raw:
        return None
    normalized = raw.strip().lower()
    for diff in Difficulty:
        if diff.value == normalized:
            return diff
    return None


def _prompt_difficulty_selection() -> None:
    options = []
    for diff in (
        Difficulty.EASY,
        Difficulty.MEDIUM,
        Difficulty.HARD,
    ):
        cfg = DIFFICULTY_CONFIGS[diff]
        options.append(f"{cfg.label} ({cfg.rows}x{cfg.cols}, {cfg.mines} mines)")

    prompt_overlay.enqueue_dialog(
        question="Choose a Minesweeper difficulty:",
        options=options,
        callback=_on_difficulty_selected,
        on_dismiss_callback=None,
        show_all_on_empty=True,
        placeholder="Easy, Medium, or Hard...",
    )


def _on_difficulty_selected(choice: str) -> None:
    lowered = choice.lower()
    selected = Difficulty.EASY
    if lowered.startswith("medium"):
        selected = Difficulty.MEDIUM
    elif lowered.startswith("hard"):
        selected = Difficulty.HARD

    window = _ensure_game_window()
    window.show()
    window.raise_()
    window.activateWindow()
    window.start_new_game(selected)


def _on_confirm_abandon_game(choice: str) -> None:
    global _PENDING_DIFFICULTY
    if choice != "Start New Game":
        _PENDING_DIFFICULTY = None
        return

    pending = _PENDING_DIFFICULTY
    _PENDING_DIFFICULTY = None
    if pending is not None:
        window = _ensure_game_window()
        window.show()
        window.raise_()
        window.activateWindow()
        window.start_new_game(pending)
        return

    _prompt_difficulty_selection()


def on_active() -> None:
    try:
        storage_dir: Path = get_userdata_path()
        storage_dir.mkdir(parents=True, exist_ok=True)
        _ensure_storage()
        logger.info("Minesweeper extension activated.")
    except Exception as exc:
        logger.error(f"Minesweeper on_active failed: {exc}", exc_info=True)


def on_deactive() -> None:
    global _GAME_WINDOW, _HIGHSCORE_DIALOG, _PENDING_DIFFICULTY
    _PENDING_DIFFICULTY = None
    try:
        if _HIGHSCORE_DIALOG is not None:
            _HIGHSCORE_DIALOG.close()
            _HIGHSCORE_DIALOG = None
        if _GAME_WINDOW is not None:
            _GAME_WINDOW.shutdown()
            _GAME_WINDOW.close()
            _GAME_WINDOW = None
        if _STORAGE_DATA is not None:
            _save_storage(_STORAGE_DATA)
        logger.info("Minesweeper extension deactivated.")
    except Exception as exc:
        logger.error(f"Minesweeper on_deactive failed: {exc}", exc_info=True)


def open_minesweeper() -> Dict[str, Any]:
    try:
        window = _ensure_game_window()
        QTimer.singleShot(0, window.show)
        QTimer.singleShot(0, window.raise_)
        QTimer.singleShot(0, window.activateWindow)
        return {
            "status": "success",
            "message": "Minesweeper window opened.",
        }
    except Exception as exc:
        logger.error(f"open_minesweeper failed: {exc}", exc_info=True)
        return {"status": "error", "message": str(exc)}


def minesweeper_new_game(difficulty: str = "") -> Dict[str, Any]:
    global _PENDING_DIFFICULTY
    try:
        parsed = _parse_difficulty(difficulty)
        window = _ensure_game_window()
        QTimer.singleShot(0, window.show)

        if window.has_unfinished_game():
            _PENDING_DIFFICULTY = parsed
            prompt_overlay.enqueue_dialog(
                question="You have an unfinished Minesweeper game. Abandon it and start a new game?",
                options=["Keep Playing", "Start New Game"],
                callback=_on_confirm_abandon_game,
                on_dismiss_callback=None,
                show_all_on_empty=True,
                placeholder="Confirm new game...",
            )
            return {
                "status": "success",
                "message": "Confirmation prompt opened for unfinished game.",
            }

        if parsed is not None:
            QTimer.singleShot(0, lambda d=parsed: window.start_new_game(d))
            return {
                "status": "success",
                "message": f"Started new {parsed.value} Minesweeper game.",
            }

        _prompt_difficulty_selection()
        return {
            "status": "success",
            "message": "Difficulty selection prompt opened.",
        }
    except Exception as exc:
        logger.error(f"minesweeper_new_game failed: {exc}", exc_info=True)
        return {"status": "error", "message": str(exc)}


def execute(**kwargs: Any) -> Dict[str, Any]:
    if "difficulty" in kwargs:
        return minesweeper_new_game(difficulty=str(kwargs.get("difficulty", "")))
    return open_minesweeper()


def run(**kwargs: Any) -> Dict[str, Any]:
    return execute(**kwargs)