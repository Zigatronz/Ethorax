from __future__ import annotations

from typing import Callable, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.notification import center_widget_on_cursor_screen, load_ethorax_icon
from core.theme import apply_theme, build_scrollbar_qss, get_colors, theme_manager

from extensions.minesweeper.internal.models import DIFFICULTY_CONFIGS, Difficulty, HighScoreEntry


class HighScoreDialog(QDialog):
    def __init__(
        self,
        scores_by_difficulty: Dict[Difficulty, List[HighScoreEntry]],
        on_clear_all_requested: Callable[[], None],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._scores_by_difficulty: Dict[Difficulty, List[HighScoreEntry]] = {
            diff: list(entries) for diff, entries in scores_by_difficulty.items()
        }
        self._on_clear_all_requested: Callable[[], None] = on_clear_all_requested
        self._tables: Dict[Difficulty, QTableWidget] = {}
        self._centered_once: bool = False

        self.setWindowTitle("Minesweeper — High Scores")
        self.setMinimumSize(460, 360)
        icon = load_ethorax_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)

        self._build_ui()
        self._apply_ethorax_theme()
        theme_manager.theme_changed.connect(self._apply_ethorax_theme)

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 16, 16, 16)
        root_layout.setSpacing(12)

        header = QLabel("High Scores")
        header.setObjectName("highscoreTitle")
        root_layout.addWidget(header)

        self._tabs = QTabWidget(self)
        for diff in (Difficulty.EASY, Difficulty.MEDIUM, Difficulty.HARD):
            config = DIFFICULTY_CONFIGS[diff]
            tab_widget = QWidget(self._tabs)
            tab_layout = QVBoxLayout(tab_widget)
            tab_layout.setContentsMargins(8, 8, 8, 8)

            table = QTableWidget(0, 2, tab_widget)
            table.setHorizontalHeaderLabels(["Name", "Time"])
            table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            table.verticalHeader().setVisible(False)
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
            table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
            table.setAlternatingRowColors(True)
            table.setSortingEnabled(False)

            tab_layout.addWidget(table)
            self._tables[diff] = table
            self._tabs.addTab(tab_widget, f"{config.label} ({config.rows}x{config.cols})")

        root_layout.addWidget(self._tabs, 1)

        footer_layout = QHBoxLayout()
        footer_layout.setSpacing(8)

        self._clear_button = QPushButton("Clear All", self)
        self._clear_button.clicked.connect(self._handle_clear_clicked)
        footer_layout.addWidget(self._clear_button)

        footer_layout.addStretch(1)

        self._close_button = QPushButton("Close", self)
        self._close_button.clicked.connect(self.close)
        footer_layout.addWidget(self._close_button)

        root_layout.addLayout(footer_layout)
        self.set_scores(self._scores_by_difficulty)

    def _apply_ethorax_theme(self) -> None:
        apply_theme(self)
        colors = get_colors()
        surface = colors.get("surface", "#1e1e1e")
        surface_alt = colors.get("surface_alt", "#252525")
        border = colors.get("border", "#3a3a3a")
        text = colors.get("text", "#e6e6e6")
        muted = colors.get("text_muted", "#9e9e9e")
        accent = colors.get("accent", "#d86b3e")

        self.setStyleSheet(
            f"""
            QDialog {{
                background-color: {surface};
                color: {text};
            }}
            QLabel#highscoreTitle {{
                font-size: 18px;
                font-weight: 700;
                color: {text};
                background-color: transparent;
            }}
            QTabWidget::pane {{
                background-color: {surface};
                border: 1px solid {border};
                border-radius: 6px;
                top: -1px;
            }}
            QTabWidget > QWidget {{
                background-color: {surface};
                color: {text};
            }}
            QTabBar::tab {{
                background-color: {surface_alt};
                color: {muted};
                border: 1px solid {border};
                border-bottom: none;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
                padding: 6px 12px;
                margin-right: 2px;
            }}
            QTabBar::tab:selected {{
                background-color: {surface};
                color: {text};
                font-weight: 600;
            }}
            QTableWidget {{
                background-color: {surface};
                alternate-background-color: {surface_alt};
                color: {text};
                border: 1px solid {border};
                border-radius: 6px;
                gridline-color: {border};
            }}
            QTableWidget::item:selected {{
                background-color: {accent};
                color: #ffffff;
            }}
            QHeaderView::section {{
                background-color: {surface_alt};
                color: {text};
                border: none;
                border-bottom: 1px solid {border};
                padding: 6px 10px;
                font-weight: 600;
            }}
            QPushButton {{
                border: 1px solid {border};
                border-radius: 6px;
                padding: 6px 14px;
                background-color: {surface_alt};
                color: {text};
            }}
            QPushButton:hover {{
                border-color: {accent};
            }}
            {build_scrollbar_qss(colors)}
            """
        )

    def set_scores(self, scores_by_difficulty: Dict[Difficulty, List[HighScoreEntry]]) -> None:
        self._scores_by_difficulty = {
            diff: list(entries) for diff, entries in scores_by_difficulty.items()
        }
        for diff, table in self._tables.items():
            entries = self._scores_by_difficulty.get(diff, [])
            sorted_entries = sorted(entries, key=lambda item: (item.time_seconds, item.recorded_at))
            table.setRowCount(len(sorted_entries))
            for row_idx, entry in enumerate(sorted_entries):
                name_item = QTableWidgetItem(entry.name)
                time_item = QTableWidgetItem(self._format_duration(entry.time_seconds))
                time_item.setTextAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                )
                table.setItem(row_idx, 0, name_item)
                table.setItem(row_idx, 1, time_item)

    def _format_duration(self, total_seconds: int) -> str:
        minutes, seconds = divmod(max(0, total_seconds), 60)
        if minutes >= 60:
            hours, rem_minutes = divmod(minutes, 60)
            return f"{hours:02d}:{rem_minutes:02d}:{seconds:02d}"
        return f"{minutes:02d}:{seconds:02d}"

    def _handle_clear_clicked(self) -> None:
        self._on_clear_all_requested()

    def showEvent(self, event: object) -> None:
        super().showEvent(event)
        if not self._centered_once:
            center_widget_on_cursor_screen(self)
            self._centered_once = True

    def closeEvent(self, event: object) -> None:
        try:
            theme_manager.theme_changed.disconnect(self._apply_ethorax_theme)
        except (RuntimeError, TypeError):
            pass
        super().closeEvent(event)