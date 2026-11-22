from __future__ import annotations
from typing import Any
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)


def build_tasks_tab(dlg: Any) -> QWidget:
    # Builds the Tasks & Automation Engine management tab with double-click row editing
    widget: QWidget = QWidget()
    layout: QVBoxLayout = QVBoxLayout(widget)
    layout.setContentsMargins(6, 6, 12, 6)
    layout.setSpacing(10)

    hdr_row: QHBoxLayout = QHBoxLayout()
    desc: QLabel = QLabel(
        "Schedule zero-overhead reminders, recurring calendar routines, and rising-edge condition monitors. "
        "Double-click any row to edit."
    )
    desc.setWordWrap(True)
    desc.setStyleSheet("color: #94a3b8; font-size: 12px;")
    hdr_row.addWidget(desc, 1)

    btn_new_task: QPushButton = QPushButton("+ New Task")
    btn_new_task.clicked.connect(dlg._on_create_task)
    hdr_row.addWidget(btn_new_task)
    layout.addLayout(hdr_row)

    dlg.tasks_table = QTableWidget(0, 6)
    dlg.tasks_table.setHorizontalHeaderLabels(
        ["Name", "Schedule", "Guard Condition", "Mode", "Next Run", "Enabled"]
    )
    dlg.tasks_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    dlg.tasks_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    dlg.tasks_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    dlg.tasks_table.verticalHeader().setVisible(False)
    dlg.tasks_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    dlg.tasks_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
    dlg.tasks_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
    dlg.tasks_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
    dlg.tasks_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
    dlg.tasks_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
    dlg.tasks_table.setStyleSheet(
        "QTableWidget { background-color: #0b0d13; border: 1px solid rgba(255,255,255,0.12); border-radius: 8px; gridline-color: rgba(255,255,255,0.06); color: #f8fafc; }"
        "QHeaderView::section { background-color: #161a29; color: #94a3b8; padding: 6px; border: none; font-weight: 600; font-size: 11px; }"
        "QTableWidget::item:selected { background-color: rgba(2, 132, 199, 0.35); color: #ffffff; }"
    )
    dlg.tasks_table.cellDoubleClicked.connect(lambda row, _col: dlg._on_edit_task_row(row))
    layout.addWidget(dlg.tasks_table, 1)

    act_row: QHBoxLayout = QHBoxLayout()
    btn_edit_task: QPushButton = QPushButton("Edit")
    btn_edit_task.setObjectName("secondaryBtn")
    btn_edit_task.clicked.connect(dlg._on_edit_selected_task)
    act_row.addWidget(btn_edit_task)

    btn_run_now: QPushButton = QPushButton("Run Now")
    btn_run_now.clicked.connect(dlg._on_run_selected_task_now)
    act_row.addWidget(btn_run_now)

    btn_del_task: QPushButton = QPushButton("Delete")
    btn_del_task.setObjectName("secondaryBtn")
    btn_del_task.clicked.connect(dlg._on_delete_selected_task)
    act_row.addWidget(btn_del_task)

    act_row.addStretch()

    btn_refresh_tasks: QPushButton = QPushButton("Refresh")
    btn_refresh_tasks.setObjectName("secondaryBtn")
    btn_refresh_tasks.clicked.connect(dlg._refresh_tasks_list)
    act_row.addWidget(btn_refresh_tasks)
    layout.addLayout(act_row)

    dlg._refresh_tasks_list()
    return widget


def build_memory_tab(dlg: Any) -> QWidget:
    # Builds the Long-Term Memory Engine management tab with ranked search and async optimization
    widget: QWidget = QWidget()
    layout: QVBoxLayout = QVBoxLayout(widget)
    layout.setContentsMargins(6, 6, 12, 6)
    layout.setSpacing(10)

    top_row: QHBoxLayout = QHBoxLayout()
    dlg.edit_memory_search = QLineEdit()
    dlg.edit_memory_search.setPlaceholderText("Search memories across summaries, tags, and full details...")
    dlg.edit_memory_search.textChanged.connect(lambda _txt: dlg._refresh_memories_list())
    top_row.addWidget(dlg.edit_memory_search, 1)

    btn_add_mem: QPushButton = QPushButton("+ Add Memory")
    btn_add_mem.clicked.connect(dlg._on_add_memory)
    top_row.addWidget(btn_add_mem)

    dlg.btn_opt_mem = QPushButton("Optimize && Deduplicate Now")
    dlg.btn_opt_mem.setObjectName("secondaryBtn")
    dlg.btn_opt_mem.clicked.connect(dlg._on_optimize_memories)
    top_row.addWidget(dlg.btn_opt_mem)
    layout.addLayout(top_row)

    dlg.lbl_memory_stats = QLabel("0 saved memories")
    dlg.lbl_memory_stats.setStyleSheet("color: #94a3b8; font-size: 11px;")
    layout.addWidget(dlg.lbl_memory_stats)

    dlg.memory_table = QTableWidget(0, 4)
    dlg.memory_table.setHorizontalHeaderLabels(
        ["Summary (Tier-1 Index)", "Tags", "Last Updated", "Access Count"]
    )
    dlg.memory_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    dlg.memory_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    dlg.memory_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    dlg.memory_table.verticalHeader().setVisible(False)
    dlg.memory_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    dlg.memory_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
    dlg.memory_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
    dlg.memory_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
    dlg.memory_table.setStyleSheet(
        "QTableWidget { background-color: #0b0d13; border: 1px solid rgba(255,255,255,0.12); border-radius: 8px; gridline-color: rgba(255,255,255,0.06); color: #f8fafc; }"
        "QHeaderView::section { background-color: #161a29; color: #94a3b8; padding: 6px; border: none; font-weight: 600; font-size: 11px; }"
        "QTableWidget::item:selected { background-color: rgba(2, 132, 199, 0.35); color: #ffffff; }"
    )
    dlg.memory_table.itemDoubleClicked.connect(lambda _it: dlg._on_edit_selected_memory())
    layout.addWidget(dlg.memory_table, 1)

    mem_act_row: QHBoxLayout = QHBoxLayout()
    btn_edit_mem: QPushButton = QPushButton("Edit")
    btn_edit_mem.setObjectName("secondaryBtn")
    btn_edit_mem.clicked.connect(dlg._on_edit_selected_memory)
    mem_act_row.addWidget(btn_edit_mem)

    btn_del_mem: QPushButton = QPushButton("Delete")
    btn_del_mem.setObjectName("secondaryBtn")
    btn_del_mem.clicked.connect(dlg._on_delete_selected_memory)
    mem_act_row.addWidget(btn_del_mem)

    mem_act_row.addStretch()

    btn_ref_mem: QPushButton = QPushButton("Refresh")
    btn_ref_mem.setObjectName("secondaryBtn")
    btn_ref_mem.clicked.connect(dlg._refresh_memories_list)
    mem_act_row.addWidget(btn_ref_mem)
    layout.addLayout(mem_act_row)

    dlg._refresh_memories_list()
    return widget
