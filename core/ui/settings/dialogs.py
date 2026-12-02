from __future__ import annotations
# Backward-compatible facade re-exporting split settings modal dialogs
from core.ui.settings.dialog.dialog_categories import CategoryManagerDialog
from core.ui.settings.dialog.dialog_memory import MemoryEditorDialog
from core.ui.settings.dialog.dialog_mesh import MeshPairingDialog
from core.ui.settings.dialog.dialog_task import TaskEditorDialog

__all__ = [
    "CategoryManagerDialog",
    "MeshPairingDialog",
    "TaskEditorDialog",
    "MemoryEditorDialog",
]