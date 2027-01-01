from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Dict, List, Optional

from core.extension_manager import get_userdata_path
from core.logger import logger

from extensions.minesweeper.internal.models import (
    Difficulty,
    ExtensionStorageData,
    HighScoreEntry,
)

STATE_FILENAME: str = "state.json"


def get_state_file_path() -> Path:
    userdata_dir: Path = get_userdata_path()
    return userdata_dir / STATE_FILENAME


def load_storage_data() -> ExtensionStorageData:
    state_path = get_state_file_path()
    if not state_path.exists():
        return ExtensionStorageData()

    try:
        raw_text = state_path.read_text(encoding="utf-8")
        decoded = json.loads(raw_text)
        if not isinstance(decoded, dict):
            logger.warning("Minesweeper state.json root is not an object; resetting defaults.")
            return ExtensionStorageData()
        return ExtensionStorageData.from_dict(decoded)
    except Exception as exc:
        logger.error(f"Failed to load Minesweeper state from {state_path}: {exc}", exc_info=True)
        return ExtensionStorageData()


def save_storage_data(data: ExtensionStorageData) -> bool:
    state_path = get_state_file_path()
    temp_path = state_path.with_suffix(".json.tmp")

    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data.to_dict(), indent=4, ensure_ascii=False)
        temp_path.write_text(payload, encoding="utf-8")
        temp_path.replace(state_path)
        return True
    except Exception as exc:
        logger.error(f"Failed to save Minesweeper state to {state_path}: {exc}", exc_info=True)
        try:
            if temp_path.exists():
                temp_path.unlink()
        except OSError:
            return False
        return False


def record_highscore(
    data: ExtensionStorageData,
    difficulty: Difficulty,
    player_name: str,
    time_seconds: int,
) -> HighScoreEntry:
    clean_name = player_name.strip() or "Anonymous"
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    entry = HighScoreEntry(
        name=clean_name,
        time_seconds=max(0, time_seconds),
        recorded_at=timestamp,
    )

    bucket: List[HighScoreEntry] = list(data.highscores.get(difficulty, []))
    bucket.append(entry)
    bucket.sort(key=lambda item: (item.time_seconds, item.recorded_at))
    data.highscores[difficulty] = bucket[:20]
    return entry


def clear_highscores(
    data: ExtensionStorageData,
    difficulty: Optional[Difficulty] = None,
) -> None:
    if difficulty is None:
        data.highscores = {
            Difficulty.EASY: [],
            Difficulty.MEDIUM: [],
            Difficulty.HARD: [],
        }
        return

    updated: Dict[Difficulty, List[HighScoreEntry]] = dict(data.highscores)
    updated[difficulty] = []
    data.highscores = updated