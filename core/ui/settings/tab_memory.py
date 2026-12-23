from __future__ import annotations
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

def build_memory_tab(dlg: Any) -> QWidget:
    # Builds the Long-Term Memory Engine management tab with ranked search and async optimization
    widget: QWidget = QWidget()
    widget.setObjectName("settingsTabPage")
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

    dlg.btn_opt_mem = QPushButton("Optimize")
    dlg.btn_opt_mem.setObjectName("secondaryBtn")
    dlg.btn_opt_mem.clicked.connect(dlg._on_optimize_memories)
    top_row.addWidget(dlg.btn_opt_mem)
    layout.addLayout(top_row)

    dlg.lbl_memory_stats = QLabel("0 saved memories")
    dlg.lbl_memory_stats.setObjectName("hintLabel")
    layout.addWidget(dlg.lbl_memory_stats)

    dlg.memory_table = QTableWidget(0, 5)
    dlg.memory_table.setObjectName("settingsDataTable")
    dlg.memory_table.setHorizontalHeaderLabels(
        ["Status", "Summary", "Tags", "Last Access", "Access Count"]
    )
    dlg.memory_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    dlg.memory_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    dlg.memory_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    dlg.memory_table.verticalHeader().setVisible(False)
    mem_header = dlg.memory_table.horizontalHeader()
    mem_header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
    mem_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
    mem_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
    mem_header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
    mem_header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
    mem_header.setSectionsClickable(True)
    mem_header.setSortIndicatorShown(True)
    mem_header.sectionClicked.connect(dlg._on_memory_header_clicked)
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