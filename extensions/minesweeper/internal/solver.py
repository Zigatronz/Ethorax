from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import random
from typing import Deque, Dict, FrozenSet, List, Optional, Set, Tuple

from extensions.minesweeper.internal.models import DifficultyConfig, MAX_SOLVE_ATTEMPTS

Coord = Tuple[int, int]


@dataclass
class BoardGenerationResult:
    mines: List[List[bool]]
    adjacent_counts: List[List[int]]
    revealed_on_start: List[Coord]
    solvable: bool
    attempts_used: int
    failed_streak_increment: int


def get_neighbors(row: int, col: int, rows: int, cols: int) -> List[Coord]:
    neighbors: List[Coord] = []
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if dr == 0 and dc == 0:
                continue
            nr = row + dr
            nc = col + dc
            if 0 <= nr < rows and 0 <= nc < cols:
                neighbors.append((nr, nc))
    return neighbors


def compute_adjacent_counts(mines: List[List[bool]], rows: int, cols: int) -> List[List[int]]:
    counts: List[List[int]] = [[0 for _ in range(cols)] for _ in range(rows)]
    for r in range(rows):
        for c in range(cols):
            if mines[r][c]:
                counts[r][c] = -1
                continue
            total = 0
            for nr, nc in get_neighbors(r, c, rows, cols):
                if mines[nr][nc]:
                    total += 1
            counts[r][c] = total
    return counts


def flood_reveal(
    start_row: int,
    start_col: int,
    adjacent_counts: List[List[int]],
    revealed: Set[Coord],
) -> None:
    rows = len(adjacent_counts)
    cols = len(adjacent_counts[0]) if rows > 0 else 0
    queue: Deque[Coord] = deque([(start_row, start_col)])
    revealed.add((start_row, start_col))

    while queue:
        r, c = queue.popleft()
        if adjacent_counts[r][c] != 0:
            continue
        for nr, nc in get_neighbors(r, c, rows, cols):
            if (nr, nc) in revealed:
                continue
            if adjacent_counts[nr][nc] >= 0:
                revealed.add((nr, nc))
                if adjacent_counts[nr][nc] == 0:
                    queue.append((nr, nc))


def is_board_solvable_from_click(
    mines: List[List[bool]],
    adjacent_counts: List[List[int]],
    start_row: int,
    start_col: int,
) -> bool:
    rows = len(mines)
    cols = len(mines[0]) if rows > 0 else 0
    total_mines = sum(1 for r in range(rows) for c in range(cols) if mines[r][c])
    safe_target = (rows * cols) - total_mines

    revealed: Set[Coord] = set()
    known_mines: Set[Coord] = set()
    flood_reveal(start_row, start_col, adjacent_counts, revealed)

    if len(revealed) >= safe_target:
        return True

    frontier_checked: Set[Coord] = set()

    while True:
        progressed = False

        # Pass 1: Basic single-cell constraint deduction
        for r in range(rows):
            for c in range(cols):
                if (r, c) not in revealed:
                    continue
                clue = adjacent_counts[r][c]
                if clue <= 0:
                    continue

                neighbors = get_neighbors(r, c, rows, cols)
                flagged = [n for n in neighbors if n in known_mines]
                hidden = [n for n in neighbors if n not in revealed and n not in known_mines]

                if not hidden:
                    continue

                if len(flagged) == clue:
                    for hr, hc in hidden:
                        flood_reveal(hr, hc, adjacent_counts, revealed)
                    progressed = True
                elif len(flagged) + len(hidden) == clue:
                    for hr, hc in hidden:
                        known_mines.add((hr, hc))
                    progressed = True

        if len(revealed) >= safe_target:
            return True

        if progressed:
            continue

        # Pass 2: Subset / overlapping constraint propagation
        constraints: List[Tuple[Set[Coord], int]] = []
        for r in range(rows):
            for c in range(cols):
                if (r, c) not in revealed:
                    continue
                clue = adjacent_counts[r][c]
                if clue <= 0:
                    continue
                neighbors = get_neighbors(r, c, rows, cols)
                flagged_count = sum(1 for n in neighbors if n in known_mines)
                hidden_set = {n for n in neighbors if n not in revealed and n not in known_mines}
                if hidden_set:
                    constraints.append((hidden_set, clue - flagged_count))

        subset_progressed = False
        for i in range(len(constraints)):
            cells_a, rem_a = constraints[i]
            for j in range(len(constraints)):
                if i == j:
                    continue
                cells_b, rem_b = constraints[j]
                if not cells_a.issubset(cells_b):
                    continue
                diff = cells_b - cells_a
                if not diff:
                    continue
                rem_diff = rem_b - rem_a
                if rem_diff == 0:
                    for dr, dc in diff:
                        flood_reveal(dr, dc, adjacent_counts, revealed)
                    subset_progressed = True
                elif rem_diff == len(diff):
                    for dr, dc in diff:
                        known_mines.add((dr, dc))
                    subset_progressed = True

        if len(revealed) >= safe_target:
            return True

        if not subset_progressed:
            frontier_key: FrozenSet[Coord] = frozenset(revealed) | frozenset(known_mines)
            if frontier_key in frontier_checked:
                return False
            frontier_checked.add(frontier_key)
            return False


def generate_solvable_board(
    config: DifficultyConfig,
    first_row: int,
    first_col: int,
    rng: Optional[random.Random] = None,
) -> Tuple[List[List[bool]], List[List[int]], List[Coord], bool, int]:
    generator = rng if rng is not None else random.Random()
    rows = config.rows
    cols = config.cols
    mine_count = config.mines

    protected_zone: Set[Coord] = {(first_row, first_col)}
    protected_zone.update(get_neighbors(first_row, first_col, rows, cols))

    all_cells: List[Coord] = [
        (r, c)
        for r in range(rows)
        for c in range(cols)
        if (r, c) not in protected_zone
    ]

    last_mines: List[List[bool]] = [[False for _ in range(cols)] for _ in range(rows)]
    last_counts: List[List[int]] = [[0 for _ in range(cols)] for _ in range(rows)]

    for attempt in range(1, MAX_SOLVE_ATTEMPTS + 1):
        mines: List[List[bool]] = [[False for _ in range(cols)] for _ in range(rows)]
        chosen_count = min(mine_count, len(all_cells))
        picked_mines: Set[Coord] = set(generator.sample(all_cells, chosen_count))

        if chosen_count < mine_count:
            remaining_needed = mine_count - chosen_count
            fallback_pool = [
                (r, c)
                for r in range(rows)
                for c in range(cols)
                if (r, c) != (first_row, first_col) and (r, c) not in picked_mines
            ]
            for extra in generator.sample(fallback_pool, min(remaining_needed, len(fallback_pool))):
                picked_mines.add(extra)

        for mr, mc in picked_mines:
            mines[mr][mc] = True

        counts = compute_adjacent_counts(mines, rows, cols)
        last_mines = mines
        last_counts = counts

        if is_board_solvable_from_click(mines, counts, first_row, first_col):
            initial_revealed: Set[Coord] = set()
            flood_reveal(first_row, first_col, counts, initial_revealed)
            return mines, counts, sorted(initial_revealed), True, attempt

    initial_revealed_fallback: Set[Coord] = set()
    flood_reveal(first_row, first_col, last_counts, initial_revealed_fallback)
    return last_mines, last_counts, sorted(initial_revealed_fallback), False, MAX_SOLVE_ATTEMPTS


def compute_initial_reveal_coords(
    adjacent_counts: List[List[int]],
    first_row: int,
    first_col: int,
) -> List[Coord]:
    revealed: Set[Coord] = set()
    flood_reveal(first_row, first_col, adjacent_counts, revealed)
    return sorted(revealed)