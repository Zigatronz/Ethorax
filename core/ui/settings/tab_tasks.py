from __future__ import annotations
from typing import Any
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)


def build_tasks_tab(dlg: Any) -> QWidget:
    # Builds the Tasks & Automation Engine management tab with double-click row editing
    widget: QWidget = QWidget()
    widget.setObjectName("settingsTabPage")
    layout: QVBoxLayout = QVBoxLayout(widget)
    layout.setContentsMargins(6, 6, 12, 6)
    layout.setSpacing(10)

    hdr_row: QHBoxLayout = QHBoxLayout()
    desc: QLabel = QLabel(
        "Schedule zero-overhead reminders, recurring calendar routines, and rising-edge condition monitors. "
        "Double-click any row to edit."
    )
    desc.setObjectName("mutedDescLabel")
    desc.setWordWrap(True)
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
    dlg.tasks_table.setObjectName("settingsDataTable")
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

    btn_resume_suspended: QPushButton = QPushButton("Resume Suspended")
    btn_resume_suspended.setObjectName("secondaryBtn")
    btn_resume_suspended.setToolTip("Resume processes suspended by process-trigger tasks or process-management tools.")
    btn_resume_suspended.clicked.connect(dlg._on_resume_suspended_processes)
    act_row.addWidget(btn_resume_suspended)

    btn_refresh_tasks: QPushButton = QPushButton("Refresh")
    btn_refresh_tasks.setObjectName("secondaryBtn")
    btn_refresh_tasks.clicked.connect(dlg._refresh_tasks_list)
    act_row.addWidget(btn_refresh_tasks)
    layout.addLayout(act_row)

    dlg._refresh_tasks_list()
    return widget
