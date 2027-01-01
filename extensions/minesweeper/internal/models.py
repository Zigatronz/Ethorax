from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Tuple


class Difficulty(str, Enum):
    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"


class GameStatus(str, Enum):
    IDLE = "idle"
    PLAYING = "playing"
    WON = "won"
    LOST = "lost"


class CellState(str, Enum):
    HIDDEN = "hidden"
    REVEALED = "revealed"
    FLAGGED = "flagged"


@dataclass(frozen=True)
class DifficultyConfig:
    key: Difficulty
    label: str
    rows: int
    cols: int
    mines: int


DIFFICULTY_CONFIGS: Dict[Difficulty, DifficultyConfig] = {
    Difficulty.EASY: DifficultyConfig(
        key=Difficulty.EASY,
        label="Easy",
        rows=9,
        cols=9,
        mines=10,
    ),
    Difficulty.MEDIUM: DifficultyConfig(
        key=Difficulty.MEDIUM,
        label="Medium",
        rows=16,
        cols=16,
        mines=32,
    ),
    Difficulty.HARD: DifficultyConfig(
        key=Difficulty.HARD,
        label="Hard",
        rows=20,
        cols=20,
        mines=54,
    ),
}

UI_SCALE_OPTIONS: Tuple[int, ...] = (50, 75, 100, 125, 150)
VOLUME_OPTIONS: Tuple[int, ...] = (0, 10, 30, 50, 70, 100)
MAX_SOLVE_ATTEMPTS: int = 5


@dataclass
class HighScoreEntry:
    name: str
    time_seconds: int
    recorded_at: str

    def to_dict(self) -> Dict[str, object]:
        return {
            "name": self.name,
            "time_seconds": self.time_seconds,
            "recorded_at": self.recorded_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, object]) -> Optional[HighScoreEntry]:
        raw_name = data.get("name")
        raw_time = data.get("time_seconds")
        raw_date = data.get("recorded_at")
        if not isinstance(raw_name, str) or not isinstance(raw_time, int):
            return None
        clean_name = raw_name.strip() or "Anonymous"
        clean_date = raw_date if isinstance(raw_date, str) else ""
        return cls(
            name=clean_name,
            time_seconds=max(0, raw_time),
            recorded_at=clean_date,
        )


@dataclass
class SavedGameState:
    difficulty: Difficulty = Difficulty.EASY
    status: GameStatus = GameStatus.IDLE
    elapsed_seconds: int = 0
    board_generated: bool = False
    mines: List[List[bool]] = field(default_factory=list)
    states: List[List[CellState]] = field(default_factory=list)
    adjacent_counts: List[List[int]] = field(default_factory=list)
    exploded_cell: Optional[Tuple[int, int]] = None
    failed_solve_streak: int = 0
    needs_retry_click: bool = False

    def to_dict(self) -> Dict[str, object]:
        serialized_states: List[List[str]] = [
            [cell.value for cell in row] for row in self.states
        ]
        exploded_list: Optional[List[int]] = None
        if self.exploded_cell is not None:
            exploded_list = [self.exploded_cell[0], self.exploded_cell[1]]
        return {
            "difficulty": self.difficulty.value,
            "status": self.status.value,
            "elapsed_seconds": self.elapsed_seconds,
            "board_generated": self.board_generated,
            "mines": self.mines,
            "states": serialized_states,
            "adjacent_counts": self.adjacent_counts,
            "exploded_cell": exploded_list,
            "failed_solve_streak": self.failed_solve_streak,
            "needs_retry_click": self.needs_retry_click,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, object]) -> SavedGameState:
        raw_diff = data.get("difficulty", Difficulty.EASY.value)
        try:
            difficulty = Difficulty(str(raw_diff))
        except ValueError:
            difficulty = Difficulty.EASY

        raw_status = data.get("status", GameStatus.IDLE.value)
        try:
            status = GameStatus(str(raw_status))
        except ValueError:
            status = GameStatus.IDLE

        config = DIFFICULTY_CONFIGS[difficulty]
        rows = config.rows
        cols = config.cols

        raw_elapsed = data.get("elapsed_seconds", 0)
        elapsed_seconds = raw_elapsed if isinstance(raw_elapsed, int) and raw_elapsed >= 0 else 0

        raw_generated = data.get("board_generated", False)
        board_generated = bool(raw_generated)

        mines = _parse_bool_grid(data.get("mines"), rows, cols)
        states = _parse_state_grid(data.get("states"), rows, cols)
        adjacent_counts = _parse_int_grid(data.get("adjacent_counts"), rows, cols)

        exploded_cell: Optional[Tuple[int, int]] = None
        raw_exploded = data.get("exploded_cell")
        if (
            isinstance(raw_exploded, list)
            and len(raw_exploded) == 2
            and isinstance(raw_exploded[0], int)
            and isinstance(raw_exploded[1], int)
        ):
            er, ec = raw_exploded[0], raw_exploded[1]
            if 0 <= er < rows and 0 <= ec < cols:
                exploded_cell = (er, ec)

        raw_streak = data.get("failed_solve_streak", 0)
        failed_solve_streak = raw_streak if isinstance(raw_streak, int) and raw_streak >= 0 else 0
        needs_retry_click = bool(data.get("needs_retry_click", False))

        return cls(
            difficulty=difficulty,
            status=status,
            elapsed_seconds=elapsed_seconds,
            board_generated=board_generated,
            mines=mines,
            states=states,
            adjacent_counts=adjacent_counts,
            exploded_cell=exploded_cell,
            failed_solve_streak=failed_solve_streak,
            needs_retry_click=needs_retry_click,
        )


@dataclass
class ExtensionStorageData:
    ui_scale: int = 100
    volume: int = 70
    game: SavedGameState = field(default_factory=SavedGameState)
    highscores: Dict[Difficulty, List[HighScoreEntry]] = field(
        default_factory=lambda: {
            Difficulty.EASY: [],
            Difficulty.MEDIUM: [],
            Difficulty.HARD: [],
        }
    )

    def to_dict(self) -> Dict[str, object]:
        scores_dict: Dict[str, List[Dict[str, object]]] = {}
        for diff in Difficulty:
            entries = self.highscores.get(diff, [])
            scores_dict[diff.value] = [entry.to_dict() for entry in entries]
        return {
            "ui_scale": self.ui_scale,
            "volume": self.volume,
            "game": self.game.to_dict(),
            "highscores": scores_dict,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, object]) -> ExtensionStorageData:
        raw_scale = data.get("ui_scale", 100)
        ui_scale = raw_scale if isinstance(raw_scale, int) and raw_scale in UI_SCALE_OPTIONS else 100

        raw_vol = data.get("volume", 70)
        volume = raw_vol if isinstance(raw_vol, int) and raw_vol in VOLUME_OPTIONS else 70

        raw_game = data.get("game")
        game = SavedGameState.from_dict(raw_game) if isinstance(raw_game, dict) else SavedGameState()

        highscores: Dict[Difficulty, List[HighScoreEntry]] = {
            Difficulty.EASY: [],
            Difficulty.MEDIUM: [],
            Difficulty.HARD: [],
        }
        raw_scores = data.get("highscores")
        if isinstance(raw_scores, dict):
            for diff in Difficulty:
                raw_list = raw_scores.get(diff.value)
                if not isinstance(raw_list, list):
                    continue
                parsed: List[HighScoreEntry] = []
                for item in raw_list:
                    if isinstance(item, dict):
                        entry = HighScoreEntry.from_dict(item)
                        if entry is not None:
                            parsed.append(entry)
                parsed.sort(key=lambda e: (e.time_seconds, e.recorded_at))
                highscores[diff] = parsed[:20]

        return cls(
            ui_scale=ui_scale,
            volume=volume,
            game=game,
            highscores=highscores,
        )


def _parse_bool_grid(raw: object, rows: int, cols: int) -> List[List[bool]]:
    if not isinstance(raw, list) or len(raw) != rows:
        return [[False for _ in range(cols)] for _ in range(rows)]
    grid: List[List[bool]] = []
    for row in raw:
        if not isinstance(row, list) or len(row) != cols:
            return [[False for _ in range(cols)] for _ in range(rows)]
        grid.append([bool(cell) for cell in row])
    return grid


def _parse_state_grid(raw: object, rows: int, cols: int) -> List[List[CellState]]:
    if not isinstance(raw, list) or len(raw) != rows:
        return [[CellState.HIDDEN for _ in range(cols)] for _ in range(rows)]
    grid: List[List[CellState]] = []
    for row in raw:
        if not isinstance(row, list) or len(row) != cols:
            return [[CellState.HIDDEN for _ in range(cols)] for _ in range(rows)]
        parsed_row: List[CellState] = []
        for cell in row:
            try:
                parsed_row.append(CellState(str(cell)))
            except ValueError:
                parsed_row.append(CellState.HIDDEN)
        grid.append(parsed_row)
    return grid


def _parse_int_grid(raw: object, rows: int, cols: int) -> List[List[int]]:
    if not isinstance(raw, list) or len(raw) != rows:
        return [[0 for _ in range(cols)] for _ in range(rows)]
    grid: List[List[int]] = []
    for row in raw:
        if not isinstance(row, list) or len(row) != cols:
            return [[0 for _ in range(cols)] for _ in range(rows)]
        parsed_row: List[int] = []
        for cell in row:
            parsed_row.append(cell if isinstance(cell, int) else 0)
        grid.append(parsed_row)
    return grid