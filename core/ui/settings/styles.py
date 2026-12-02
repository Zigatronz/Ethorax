from __future__ import annotations
from typing import Dict
from core.theme import color_with_alpha


def build_settings_dialog_qss(c: Dict[str, str]) -> str:
    accent_border: str = color_with_alpha(c["accent"], 0.30)
    extra_qss: str = f"""
QTabBar::tab:hover {{
background: {c["bg_card"]};
color: {c["text_primary"]};
}}
QToolTip {{
background-color: {c["bg_elevated"]};
color: {c["text_primary"]};
border: 1px solid {c["border_strong"]};
border-radius: 4px;
padding: 4px 8px;
}}
QAbstractScrollArea::corner {{
background: transparent;
}}
QWidget#settingsTabPage,
QWidget#settingsTransparentBody,
QWidget#settingsTransparentViewport,
QScrollArea#settingsTransparentScroll {{
background: transparent;
background-color: transparent;
border: none;
}}
QScrollArea#settingsInsetScroll {{
background-color: {c["bg_canvas"]};
border: 1px solid {c["border"]};
border-radius: 8px;
}}
QWidget#settingsInsetViewport {{
background-color: {c["bg_canvas"]};
border: none;
}}
QFrame#settingsSubCard {{
background-color: {c["bg_surface"]};
border: 1px solid {c["border"]};
border-radius: 8px;
padding: 10px;
}}
QFrame#settingsSectionCard {{
background-color: {c["bg_surface"]};
border: 1px solid {c["border"]};
border-radius: 8px;
}}
QFrame#searxSettingsCard,
QFrame#deepResearchSettingsCard {{
background-color: {c["bg_surface"]};
border: 1px solid {accent_border};
border-radius: 8px;
padding: 8px;
}}
QFrame#aboutCard {{
background-color: {c["bg_canvas"]};
border: 1px solid {c["border"]};
border-radius: 10px;
}}
QFrame#meshTopCard,
QFrame#detailFrame {{
background-color: {c["bg_canvas"]};
border: 1px solid {c["border"]};
border-radius: 8px;
}}
QFrame#settingsListRow {{
background-color: {c["bg_surface"]};
border: 1px solid {c["border_subtle"]};
border-radius: 6px;
}}
QFrame#settingsListRow:hover {{
border: 1px solid {c["border"]};
}}
QFrame#themeListRowSelected {{
background-color: {c["bg_elevated"]};
border: 1px solid {c["border_strong"]};
border-radius: 6px;
}}
QFrame#themeListRowActive {{
background-color: {c["accent_muted"]};
border: 1px solid {c["accent"]};
border-radius: 6px;
}}
QFrame#themeSwatchCard {{
background-color: {c["bg_surface"]};
border: 1px solid {c["border_subtle"]};
border-radius: 6px;
}}
QLabel#themeActivePill {{
background-color: {c["primary"]};
color: {c["on_primary"]};
border-radius: 4px;
padding: 2px 6px;
font-size: 9px;
font-weight: 700;
font-family: monospace;
border: none;
}}
QPushButton#themeListSelectActiveBtn {{
text-align: left;
background: transparent;
color: {c["accent_bright"]};
font-size: 12px;
font-weight: 700;
border: none;
padding: 4px;
}}
QPushButton#themeListSelectActiveBtn:hover {{
background: transparent;
color: {c["text_primary"]};
}}
QLabel#settingsDialogTitle {{
font-size: 17px;
font-weight: 700;
color: {c["accent"]};
border: none;
}}
QLabel#aboutLogoFallback {{
font-size: 24px;
font-weight: 800;
color: {c["accent"]};
border: none;
}}
QLabel#detailAccentTitle {{
color: {c["accent"]};
font-size: 15px;
font-weight: 700;
border: none;
}}
QLabel#sectionAccentTitle,
QLabel#accentSubtitleLabel {{
color: {c["accent"]};
font-size: 13px;
font-weight: 700;
border: none;
}}
QLabel#accentBadgeLabel {{
color: {c["accent"]};
font-family: monospace;
font-size: 11px;
font-weight: 600;
padding: 4px 8px;
background-color: {c["accent_muted"]};
border: 1px solid {accent_border};
border-radius: 5px;
}}
QLabel#sectionSubHeader {{
color: {c["text_primary"]};
font-size: 12px;
font-weight: 700;
border: none;
}}
QLabel#secondaryBodyLabel {{
color: {c["text_secondary"]};
font-size: 12px;
border: none;
}}
QLabel#aboutBodyLabel {{
color: {c["text_secondary"]};
font-size: 12px;
line-height: 1.5;
background: transparent;
border: none;
padding-right: 12px;
}}
QLabel#mutedDescLabel {{
color: {c["text_muted"]};
font-size: 12px;
border: none;
}}
QLabel#italicMutedLabel {{
color: {c["text_muted"]};
font-size: 12px;
font-style: italic;
border: none;
}}
QLabel#hintLabel,
QLabel#mutedSmallLabel {{
color: {c["text_muted"]};
font-size: 11px;
border: none;
}}
QLabel#emptyItalicLabel {{
color: {c["text_muted"]};
font-size: 11px;
font-style: italic;
padding: 6px;
border: none;
}}
QLabel#listItemTitle {{
color: {c["text_primary"]};
font-size: 12px;
font-weight: 600;
border: none;
}}
QLabel#listItemTitleBold {{
color: {c["text_primary"]};
font-size: 12px;
font-weight: 700;
border: none;
}}
QLabel#listItemMonoMeta {{
color: {c["text_muted"]};
font-size: 10px;
font-family: monospace;
border: none;
}}
QLabel#listItemMonoSmall {{
color: {c["text_muted"]};
font-size: 9px;
font-family: monospace;
border: none;
}}
QLabel#statusSuccessLabel {{
color: {c["success"]};
font-size: 10px;
font-family: monospace;
font-weight: 700;
border: none;
}}
QLabel#statusMutedLabel {{
color: {c["text_muted"]};
font-size: 10px;
font-family: monospace;
font-weight: 700;
border: none;
}}
QListWidget#extToolsList {{
background-color: {c["bg_surface"]};
border: 1px solid {c["border"]};
border-radius: 6px;
color: {c["text_primary"]};
font-size: 11px;
padding: 4px;
}}
QListWidget#extToolsList::item {{
padding: 4px 6px;
border-radius: 4px;
}}
QListWidget#extToolsList::item:selected {{
background-color: {c["accent_muted"]};
color: {c["text_primary"]};
}}
QListWidget#extToolsList::item:hover {{
background-color: {c["bg_elevated"]};
}}
QTableWidget#settingsDataTable {{
background-color: {c["bg_input"]};
border: 1px solid {c["border"]};
border-radius: 8px;
gridline-color: {c["border_subtle"]};
color: {c["text_primary"]};
selection-background-color: {c["accent_muted"]};
selection-color: {c["text_primary"]};
}}
QTableWidget#settingsDataTable QHeaderView::section {{
background-color: {c["bg_elevated"]};
color: {c["text_secondary"]};
padding: 6px;
border: none;
border-bottom: 1px solid {c["border_subtle"]};
font-weight: 600;
font-size: 11px;
}}
QTableWidget#settingsDataTable QTableCornerButton::section {{
background-color: {c["bg_elevated"]};
border: none;
}}
QTableWidget#settingsDataTable::item:selected {{
background-color: {c["accent_muted"]};
color: {c["text_primary"]};
}}
QPushButton#extListSelectBtn {{
text-align: left;
background: transparent;
color: {c["text_primary"]};
font-size: 12px;
font-weight: 600;
border: none;
padding: 4px;
}}
QPushButton#extListSelectBtn:hover {{
background: transparent;
color: {c["accent"]};
}}
QFrame#extListRowCompact {{
background-color: {c["bg_surface"]};
border: 1px solid {c["border_subtle"]};
border-radius: 5px;
}}
QFrame#extListRowCompact:hover {{
border: 1px solid {c["border"]};
}}
QFrame#extListRowCompactSelected {{
background-color: {c["accent_muted"]};
border: 1px solid {c["accent"]};
border-radius: 5px;
}}
QPushButton#extCatHeaderBtn {{
text-align: left;
background-color: {c["bg_elevated"]};
color: {c["text_secondary"]};
border: 1px solid {c["border_subtle"]};
border-radius: 5px;
padding: 3px 8px;
font-size: 11px;
font-weight: 700;
}}
QPushButton#extCatHeaderBtn:hover {{
color: {c["text_primary"]};
border: 1px solid {c["border"]};
}}
QLabel#extBannerLabel {{
background-color: {c["bg_surface"]};
border: 1px solid {c["border"]};
border-radius: 8px;
padding: 0px;
}}
QLabel#extIconLabel,
QLabel#extDetailIconLabel {{
background: transparent;
border: none;
}}
QSplitter#extSplitter::handle {{
background: transparent;
}}
QSplitter#extSplitter::handle:hover {{
background-color: {c["border_strong"]};
border-radius: 3px;
}}
QPushButton#compactPrimaryBtn {{
background-color: {c["primary"]};
color: {c["on_primary"]};
border: none;
border-radius: 5px;
padding: 2px 10px;
font-size: 11px;
font-weight: 600;
}}
QPushButton#compactPrimaryBtn:hover {{
background-color: {c["primary_hover"]};
}}
QPushButton#compactSecondaryBtn {{
background-color: {c["bg_elevated"]};
color: {c["text_primary"]};
border: 1px solid {c["border"]};
border-radius: 5px;
padding: 2px 10px;
font-size: 11px;
font-weight: 600;
}}
QPushButton#compactSecondaryBtn:hover {{
background-color: {c["bg_hover"]};
color: {c["text_primary"]};
}}
QPushButton#compactDangerBtn {{
background-color: {c["error_bg"]};
color: {c["error"]};
border: 1px solid {c["error_border"]};
border-radius: 5px;
padding: 2px 10px;
font-size: 11px;
font-weight: 600;
}}
QPushButton#compactDangerBtn:hover {{
background-color: {c["error_fill"]};
color: {c["on_error"]};
}}
"""
    return extra_qss
