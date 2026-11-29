from __future__ import annotations
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QComboBox,
    QPushButton,
    QFrame,
    QWidget,
    QButtonGroup,
    QRadioButton,
)
from core.logger import logger
from core.extensions_core.loader import extension_manager, get_allowed_categories
from core.notification import notification_manager, center_widget_on_cursor_screen, load_ethorax_icon
from core.theme import build_base_qss, get_colors, theme_manager
from core.ui.widgets import style_combobox_popup


# Base directory for the Ethorax application
BASE_DIR: Path = Path(__file__).resolve().parent.parent.parent

# Extensions destination directory
EXTENSIONS_DIR: Path = BASE_DIR / "extensions"

# Extension templates directory containing <template_name>/template.json and template files
TEMPLATES_ROOT_DIR: Path = BASE_DIR / "core" / "extension_template"

# User settings path
SETTINGS_PATH: Path = BASE_DIR / "userdata" / "settings.json"

# Preferred display order for built-in templates
PREFERRED_TEMPLATE_ORDER: List[str] = [
    "default",
    "external_script",
    "simple_bmi",
    "cpu_ram_graph",
]


def load_extension_templates() -> List[Dict[str, Any]]:
    # Discovers all extension templates from core/extension_template/<template_name>/template.json
    templates: List[Dict[str, Any]] = []
    if not TEMPLATES_ROOT_DIR.is_dir():
        logger.warning(f"Extension templates directory not found: {TEMPLATES_ROOT_DIR}")
        return templates

    for folder in sorted(TEMPLATES_ROOT_DIR.iterdir()):
        if not folder.is_dir():
            continue
        template_json_path: Path = folder / "template.json"
        if not template_json_path.is_file():
            continue
        try:
            with open(template_json_path, "r", encoding="utf-8") as file_handle:
                data: Dict[str, Any] = json.load(file_handle)
            template_id: str = str(data.get("id", folder.name)).strip() or folder.name
            template_name: str = str(data.get("name", template_id)).strip()
            template_desc: str = str(data.get("description", "")).strip()
            template_files: List[str] = [
                str(item) for item in data.get("files", ["extension.json", "main.py"])
            ]
            templates.append(
                {
                    "id": template_id,
                    "name": template_name,
                    "description": template_desc,
                    "files": template_files,
                    "entrypoint": str(data.get("entrypoint", "main.py")),
                    "manifest": str(data.get("manifest", "extension.json")),
                    "persist_chat": bool(data.get("persist_chat", True)),
                    "_folder": folder,
                }
            )
        except Exception as exc:
            logger.error(f"Failed to read template.json in {folder}: {exc}")

    def _sort_key(item: Dict[str, Any]) -> Tuple[int, str]:
        tid: str = str(item.get("id", ""))
        if tid in PREFERRED_TEMPLATE_ORDER:
            return (PREFERRED_TEMPLATE_ORDER.index(tid), tid)
        return (len(PREFERRED_TEMPLATE_ORDER), tid)

    templates.sort(key=_sort_key)
    return templates


def _resolve_current_username() -> str:
    # Reads username from settings.json or falls back to OS user account name
    if SETTINGS_PATH.is_file():
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as file_handle:
                data: Dict[str, Any] = json.load(file_handle)
                configured: str = str(data.get("username", "")).strip()
                if configured:
                    return configured
        except Exception as exc:
            logger.debug(f"Could not read username from settings.json: {exc}")
    try:
        return getpass.getuser()
    except Exception:
        return "Zigatronz"


def _slugify_name(raw_name: str) -> str:
    # Converts display name into a valid snake_case extension identifier
    cleaned: str = re.sub(r"[^a-zA-Z0-9]+", "_", raw_name.strip().lower()).strip("_")
    return cleaned or "custom_extension"


def _open_directory_in_os(target_dir: Path) -> None:
    # Opens the given folder in the native OS file manager non-blockingly
    try:
        if sys.platform == "win32" and hasattr(os, "startfile"):
            getattr(os, "startfile")(str(target_dir))
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(target_dir)])
        else:
            subprocess.Popen(["xdg-open", str(target_dir)])
    except Exception as exc:
        logger.debug(f"Could not open extension directory in file manager: {exc}")


def _render_template_tokens(content: str, replacements: Dict[str, str]) -> str:
    # Replaces template placeholders (__EXT_ID__, __DISPLAY_NAME__, etc.) in file content
    rendered: str = content
    for token, value in replacements.items():
        rendered = rendered.replace(token, value)
    return rendered


def scaffold_extension(
    ext_name: str,
    category: str,
    template_id: str = "default",
    author: Optional[str] = None,
    description: str = "",
    open_folder_after: bool = False,
) -> Tuple[bool, str, str]:
    # Scaffolds a new extension from core/extension_template/<template_id>/template.json
    ext_id: str = _slugify_name(ext_name)
    display_name: str = ext_name.strip() or ext_id.replace("_", " ").title()
    resolved_author: str = (author or _resolve_current_username()).strip() or "Zigatronz"
    clean_category: str = category.strip().lower() or "utility"
    ext_dir: Path = EXTENSIONS_DIR / ext_id

    if ext_dir.exists():
        return False, ext_id, f"Extension folder '{ext_id}' already exists."

    templates: List[Dict[str, Any]] = load_extension_templates()
    selected_template: Optional[Dict[str, Any]] = None
    for tmpl in templates:
        if tmpl["id"] == template_id:
            selected_template = tmpl
            break
    if selected_template is None and templates:
        selected_template = templates[0]

    if selected_template is None:
        return False, ext_id, f"No extension templates found in {TEMPLATES_ROOT_DIR}."

    template_folder: Path = Path(selected_template["_folder"])
    resolved_template_id: str = str(selected_template["id"])
    resolved_description: str = (
        description.strip()
        or f"{display_name} ({resolved_template_id} template) created by {resolved_author}."
    )

    replacements: Dict[str, str] = {
        "__EXT_ID__": ext_id,
        "__DISPLAY_NAME__": display_name,
        "__AUTHOR__": resolved_author,
        "__CATEGORY__": clean_category,
        "__DESCRIPTION__": resolved_description,
    }

    try:
        ext_dir.mkdir(parents=True, exist_ok=True)
        files_to_copy: List[str] = list(selected_template.get("files", []))

        for rel_file in files_to_copy:
            src_file: Path = template_folder / rel_file
            dst_file: Path = ext_dir / rel_file
            if not src_file.is_file():
                logger.warning(f"Template file listed in template.json is missing: {src_file}")
                continue

            dst_file.parent.mkdir(parents=True, exist_ok=True)

            if src_file.suffix.lower() in (".py", ".json", ".txt", ".md"):
                raw_text: str = src_file.read_text(encoding="utf-8")
                rendered_text: str = _render_template_tokens(raw_text, replacements)

                if src_file.suffix.lower() == ".json":
                    parsed_json: Any = json.loads(rendered_text)
                    with open(dst_file, "w", encoding="utf-8") as fh:
                        json.dump(parsed_json, fh, indent=4)
                else:
                    dst_file.write_text(rendered_text, encoding="utf-8")
            else:
                shutil.copy2(src_file, dst_file)

        # Register and activate the newly scaffolded extension immediately
        extension_manager.scan_extensions()
        extension_manager.enable_extension(ext_id)

        if open_folder_after:
            _open_directory_in_os(ext_dir)

        logger.info(
            f"Scaffolded and activated extension '{ext_id}' from template '{resolved_template_id}'."
        )
        return (
            True,
            ext_id,
            f"Extension '{display_name}' ({ext_id}) created from '{selected_template['name']}' and enabled.",
        )

    except Exception as exc:
        logger.error(f"Failed to scaffold extension '{ext_id}': {exc}")
        return False, ext_id, f"Error creating extension: {exc}"


class CreateExtensionDialog(QDialog):
    # Emits newly created extension ID
    extension_created: Signal = Signal(str)

    def __init__(
        self,
        parent_or_name: Union[Optional[QWidget], str] = None,
        initial_category: str = "utility",
        initial_template: str = "default",
        parent: Optional[QWidget] = None,
    ) -> None:
        resolved_parent: Optional[QWidget] = parent
        resolved_name: str = ""
        if isinstance(parent_or_name, QWidget):
            resolved_parent = parent_or_name
        elif isinstance(parent_or_name, str):
            resolved_name = parent_or_name

        super().__init__(resolved_parent)
        self.setWindowIcon(load_ethorax_icon())
        self.setWindowTitle("Ethorax — Create New Extension Wizard")
        self.setFixedSize(560, 560)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)

        self.initial_name: str = resolved_name
        self.initial_category: str = initial_category
        self.initial_template: str = initial_template
        self._selected_template_id: str = initial_template or "default"
        self._templates: List[Dict[str, Any]] = load_extension_templates()

        self._init_ui()
        self._apply_theme_styles()
        theme_manager.theme_changed.connect(self._apply_theme_styles)

    def _apply_theme_styles(self, _theme_payload: Optional[Dict[str, Any]] = None) -> None:
        c: Dict[str, str] = get_colors()
        extra_qss: str = f"""
QLabel {{
    font-size: 12px;
    border: none;
}}
QLabel#wizardHeaderLabel {{
    color: {c["accent"]};
    font-size: 18px;
    font-weight: 700;
}}
QLabel#wizardSubLabel {{
    color: {c["text_muted"]};
    font-size: 12px;
}}
QLabel#wizardAuthorValue {{
    color: {c["accent"]};
    font-weight: 700;
}}
QLabel#wizardSectionLabel {{
    font-weight: 700;
    color: {c["text_primary"]};
    margin-top: 4px;
}}
QRadioButton#wizardCardRadio {{
    color: {c["text_primary"]};
    font-size: 13px;
    font-weight: 700;
    spacing: 8px;
    background: transparent;
}}
QRadioButton#wizardCardRadio::indicator {{
    width: 14px;
    height: 14px;
    border-radius: 7px;
    border: 2px solid {c["border_strong"]};
    background-color: {c["bg_input"]};
}}
QRadioButton#wizardCardRadio::indicator:checked {{
    border: 2px solid {c["accent"]};
    background-color: {c["primary"]};
}}
QLabel#wizardCardDesc {{
    color: {c["text_muted"]};
    font-size: 11px;
    margin-left: 22px;
}}
QLabel#wizardFeedbackLabel {{
    color: {c["error"]};
    font-size: 12px;
}}
QLineEdit, QComboBox {{
    border-radius: 8px;
    padding: 8px 12px;
    font-size: 13px;
}}
QPushButton {{
    border-radius: 8px;
    padding: 8px 20px;
    font-weight: 700;
}}
QPushButton#secondaryBtn {{
    border-radius: 8px;
    padding: 8px 18px;
    font-weight: 600;
}}
"""
        self.setStyleSheet(build_base_qss(colors=c, extra_qss=extra_qss))
        if hasattr(self, "combo_category"):
            style_combobox_popup(self.combo_category)
        self._refresh_template_card_styles()

    def _init_ui(self) -> None:
        root_layout: QVBoxLayout = QVBoxLayout(self)
        root_layout.setContentsMargins(22, 22, 22, 22)
        root_layout.setSpacing(14)

        header_lbl: QLabel = QLabel("Extension Creation Wizard")
        header_lbl.setObjectName("wizardHeaderLabel")
        root_layout.addWidget(header_lbl)

        sub_lbl: QLabel = QLabel(
            "Templates loaded dynamically from core/extension_template/<template_name>/template.json."
        )
        sub_lbl.setObjectName("wizardSubLabel")
        root_layout.addWidget(sub_lbl)

        # Row 1: Extension Name & Category Dropdown
        row1: QHBoxLayout = QHBoxLayout()
        row1.setSpacing(12)

        name_col: QVBoxLayout = QVBoxLayout()
        name_col.addWidget(QLabel("Extension Name:"))
        self.edit_name: QLineEdit = QLineEdit(self.initial_name)
        self.edit_name.setPlaceholderText("e.g. Pomodoro Timer, Quick Notes...")
        name_col.addWidget(self.edit_name)
        row1.addLayout(name_col, 3)

        cat_col: QVBoxLayout = QVBoxLayout()
        cat_col.addWidget(QLabel("Category:"))
        self.combo_category: QComboBox = QComboBox()
        categories: List[str] = get_allowed_categories()
        self.combo_category.addItems(categories)
        if self.initial_category in categories:
            self.combo_category.setCurrentText(self.initial_category)
        cat_col.addWidget(self.combo_category)
        row1.addLayout(cat_col, 2)

        root_layout.addLayout(row1)

        # Row 2: Auto-picked Author
        author_row: QHBoxLayout = QHBoxLayout()
        author_row.addWidget(QLabel("Author (auto-detected from profile):"))
        self.lbl_author_val: QLabel = QLabel(_resolve_current_username())
        self.lbl_author_val.setObjectName("wizardAuthorValue")
        author_row.addWidget(self.lbl_author_val)
        author_row.addStretch()
        root_layout.addLayout(author_row)

        # Row 3: Template Selection Cards populated from template.json manifests
        tmpl_label: QLabel = QLabel("Select Starter Template:")
        tmpl_label.setObjectName("wizardSectionLabel")
        root_layout.addWidget(tmpl_label)

        self.btn_group: QButtonGroup = QButtonGroup(self)
        self.template_frames: Dict[str, QFrame] = {}

        for idx, tmpl in enumerate(self._templates):
            t_id: str = str(tmpl["id"])
            card: QFrame = QFrame()
            card.setObjectName("wizardTemplateCard")
            card.setCursor(Qt.CursorShape.PointingHandCursor)
            card_layout: QVBoxLayout = QVBoxLayout(card)
            card_layout.setContentsMargins(12, 10, 12, 10)
            card_layout.setSpacing(4)

            radio: QRadioButton = QRadioButton(str(tmpl["name"]))
            radio.setObjectName("wizardCardRadio")
            if t_id == self._selected_template_id or (idx == 0 and not self._selected_template_id):
                radio.setChecked(True)
                self._selected_template_id = t_id
            radio.toggled.connect(lambda checked, tid=t_id: self._on_template_toggled(tid, checked))
            self.btn_group.addButton(radio)
            card_layout.addWidget(radio)

            desc: QLabel = QLabel(str(tmpl["description"]))
            desc.setObjectName("wizardCardDesc")
            desc.setWordWrap(True)
            card_layout.addWidget(desc)

            self.template_frames[t_id] = card
            root_layout.addWidget(card)

        self.lbl_feedback: QLabel = QLabel("")
        self.lbl_feedback.setObjectName("wizardFeedbackLabel")
        root_layout.addWidget(self.lbl_feedback)

        root_layout.addStretch()

        # Footer Buttons
        btn_row: QHBoxLayout = QHBoxLayout()
        btn_row.addStretch()

        btn_cancel: QPushButton = QPushButton("Cancel")
        btn_cancel.setObjectName("secondaryBtn")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)

        btn_create: QPushButton = QPushButton("Create & Activate Extension")
        btn_create.clicked.connect(self._on_create_clicked)
        btn_row.addWidget(btn_create)

        root_layout.addLayout(btn_row)

    def _on_template_toggled(self, template_id: str, checked: bool) -> None:
        if checked:
            self._selected_template_id = template_id
            self._refresh_template_card_styles()

    def _refresh_template_card_styles(self) -> None:
        c: Dict[str, str] = get_colors()
        for tid, frame in self.template_frames.items():
            if tid == self._selected_template_id:
                frame.setStyleSheet(
                    f"QFrame#wizardTemplateCard {{ background-color: {c['accent_muted']}; "
                    f"border: 1px solid {c['accent']}; border-radius: 10px; }}"
                )
            else:
                frame.setStyleSheet(
                    f"QFrame#wizardTemplateCard {{ background-color: {c['bg_card']}; "
                    f"border: 1px solid {c['border']}; border-radius: 10px; }}"
                )

    def _on_create_clicked(self) -> None:
        raw_name: str = self.edit_name.text().strip()
        if not raw_name:
            self.lbl_feedback.setText("Please enter an extension name.")
            return

        category: str = self.combo_category.currentText()
        author: str = _resolve_current_username()

        ok, ext_id, msg = scaffold_extension(
            ext_name=raw_name,
            category=category,
            template_id=self._selected_template_id,
            author=author,
            open_folder_after=True,
        )
        if not ok:
            self.lbl_feedback.setText(msg)
            return

        notification_manager.notify(
            title="Extension Created",
            message=msg,
            level="notify",
        )
        self.extension_created.emit(ext_id)
        self.accept()

    def showEvent(self, event: Any) -> None:
        # Always open CreateExtensionDialog centered on the monitor containing the mouse cursor
        super().showEvent(event)
        center_widget_on_cursor_screen(self)
