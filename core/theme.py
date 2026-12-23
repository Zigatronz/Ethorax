from __future__ import annotations
import array
import json
import math
import subprocess
import sys
import threading
import wave
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from PySide6.QtCore import QObject, Signal
from core.logger import logger


# Base directory for the Ethorax application
BASE_DIR: Path = Path(__file__).resolve().parent.parent

# Core built-in themes folder
CORE_THEME_DIR: Path = BASE_DIR / "core" / "theme"

# User customizable themes folder
USER_THEME_DIR: Path = BASE_DIR / "userdata" / "theme"

# Path to settings.json
SETTINGS_PATH: Path = BASE_DIR / "userdata" / "settings.json"

# Default fallback theme identifier ("Ethorax" — Deep Cobalt Slate)
DEFAULT_THEME_ID: str = "ethorax"

# Default 3-seed palette used when any theme field or file is missing
DEFAULT_SEED_COLORS: Dict[str, str] = {
    "primary": "#2589E5",
    "secondary": "#18A56B",
    "neutral": "#131A26",
}

# Standard 11-step perceptual ramp keys
RAMP_STEPS: Tuple[str, ...] = (
    "50",
    "100",
    "200",
    "300",
    "400",
    "500",
    "600",
    "700",
    "800",
    "900",
    "950",
)

# Perceptual OKLCH lightness stops for chromatic ramps (50 = lightest, 950 = darkest)
_CHROMATIC_LIGHTNESS: Dict[str, float] = {
    "50": 0.965,
    "100": 0.920,
    "200": 0.855,
    "300": 0.770,
    "400": 0.680,
    "500": 0.595,
    "600": 0.510,
    "700": 0.430,
    "800": 0.355,
    "900": 0.285,
    "950": 0.215,
}

# Chroma envelope multipliers across chromatic steps (prevents washed tints and muddy shadows)
_CHROMATIC_CHROMA_SCALE: Dict[str, float] = {
    "50": 0.14,
    "100": 0.28,
    "200": 0.48,
    "300": 0.72,
    "400": 0.92,
    "500": 1.00,
    "600": 0.96,
    "700": 0.84,
    "800": 0.68,
    "900": 0.52,
    "950": 0.38,
}

# Perceptual OKLCH lightness stops for neutral UI surfaces and text
_NEUTRAL_LIGHTNESS: Dict[str, float] = {
    "50": 0.972,
    "100": 0.928,
    "200": 0.855,
    "300": 0.765,
    "400": 0.665,
    "500": 0.535,
    "600": 0.395,
    "700": 0.300,
    "800": 0.235,
    "900": 0.185,
    "950": 0.140,
}

# Subtle chroma envelope for neutral ramps so slate undertones stay refined
_NEUTRAL_CHROMA_SCALE: Dict[str, float] = {
    "50": 0.25,
    "100": 0.38,
    "200": 0.50,
    "300": 0.62,
    "400": 0.74,
    "500": 0.82,
    "600": 0.90,
    "700": 0.96,
    "800": 1.00,
    "900": 0.96,
    "950": 0.88,
}

# Canonical semantic anchor hues and base chromas in OKLCH (Success, Warning, Error, Info)
_SEMANTIC_ANCHORS: Dict[str, Tuple[float, float, float]] = {
    "success": (0.64, 0.155, 152.0),
    "warning": (0.74, 0.160, 74.0),
    "error": (0.60, 0.195, 25.0),
    "info": (0.65, 0.155, 244.0),
}


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def normalize_hex(color_str: Any, fallback: str = "#2589E5") -> str:
    # Normalizes #RGB or #RRGGBB strings to uppercase #RRGGBB
    raw: str = str(color_str or "").strip()
    if raw.startswith("#"):
        raw = raw[1:]
    if len(raw) == 3 and all(ch in "0123456789abcdefABCDEF" for ch in raw):
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) == 6 and all(ch in "0123456789abcdefABCDEF" for ch in raw):
        return f"#{raw.upper()}"
    return fallback.upper()


def hex_to_rgb(hex_color: str) -> Tuple[int, int, int]:
    # Parses #RRGGBB into (R, G, B) integers in [0, 255]
    clean: str = normalize_hex(hex_color, "#000000")[1:]
    return int(clean[0:2], 16), int(clean[2:4], 16), int(clean[4:6], 16)


def rgb_to_hex(r: int, g: int, b: int) -> str:
    # Formats (R, G, B) integers into uppercase #RRGGBB
    cr: int = int(_clamp(round(r), 0, 255))
    cg: int = int(_clamp(round(g), 0, 255))
    cb: int = int(_clamp(round(b), 0, 255))
    return f"#{cr:02X}{cg:02X}{cb:02X}"


def color_with_alpha(hex_color: str, alpha: float) -> str:
    # Converts a hex color into a Qt-compatible rgba(r, g, b, a) string
    r, g, b = hex_to_rgb(hex_color)
    a: float = round(_clamp(float(alpha), 0.0, 1.0), 3)
    return f"rgba({r}, {g}, {b}, {a})"


def _srgb_to_linear(channel: float) -> float:
    if channel <= 0.04045:
        return channel / 12.92
    return ((channel + 0.055) / 1.055) ** 2.4


def _linear_to_srgb(channel: float) -> float:
    if channel <= 0.0031308:
        return 12.92 * channel
    return 1.055 * (channel ** (1.0 / 2.4)) - 0.055


def _cbrt(value: float) -> float:
    return math.copysign(abs(value) ** (1.0 / 3.0), value)


def rgb_to_oklch(r: int, g: int, b: int) -> Tuple[float, float, float]:
    # Converts 8-bit sRGB to perceptual OKLCH (L in [0,1], C >= 0, H in [0,360))
    rl: float = _srgb_to_linear(r / 255.0)
    gl: float = _srgb_to_linear(g / 255.0)
    bl: float = _srgb_to_linear(b / 255.0)

    l_lms: float = 0.4122214708 * rl + 0.5363325363 * gl + 0.0514459929 * bl
    m_lms: float = 0.2119034982 * rl + 0.6806995451 * gl + 0.1073969566 * bl
    s_lms: float = 0.0883024619 * rl + 0.2817188376 * gl + 0.6299787005 * bl

    l_cr: float = _cbrt(l_lms)
    m_cr: float = _cbrt(m_lms)
    s_cr: float = _cbrt(s_lms)

    L: float = 0.2104542553 * l_cr + 0.7936177850 * m_cr - 0.0040720468 * s_cr
    a: float = 1.9779984951 * l_cr - 2.4285922050 * m_cr + 0.4505937099 * s_cr
    b_ok: float = 0.0259040371 * l_cr + 0.7827717662 * m_cr - 0.8086757660 * s_cr

    C: float = math.hypot(a, b_ok)
    H: float = math.degrees(math.atan2(b_ok, a)) % 360.0
    return L, C, H


def _oklch_to_linear_srgb(L: float, C: float, H: float) -> Tuple[float, float, float]:
    h_rad: float = math.radians(H)
    a: float = C * math.cos(h_rad)
    b_ok: float = C * math.sin(h_rad)

    l_cr: float = L + 0.3963377774 * a + 0.2158037573 * b_ok
    m_cr: float = L - 0.1055613458 * a - 0.0638541728 * b_ok
    s_cr: float = L - 0.0894841775 * a - 1.2914855480 * b_ok

    l_lms: float = l_cr * l_cr * l_cr
    m_lms: float = m_cr * m_cr * m_cr
    s_lms: float = s_cr * s_cr * s_cr

    rl: float = 4.0767416621 * l_lms - 3.3077115913 * m_lms + 0.2309699292 * s_lms
    gl: float = -1.2684380046 * l_lms + 2.6097574011 * m_lms - 0.3413193965 * s_lms
    bl: float = -0.0041960863 * l_lms - 0.7034186147 * m_lms + 1.7076147010 * s_lms
    return rl, gl, bl


def _in_srgb_gamut(rl: float, gl: float, bl: float, eps: float = 1e-5) -> bool:
    return (-eps <= rl <= 1.0 + eps) and (-eps <= gl <= 1.0 + eps) and (-eps <= bl <= 1.0 + eps)


def oklch_to_rgb(L: float, C: float, H: float) -> Tuple[int, int, int]:
    # Converts OKLCH to 8-bit sRGB using binary-search chroma gamut mapping to preserve L and H
    clamped_L: float = _clamp(L, 0.0, 1.0)
    clamped_C: float = max(0.0, C)
    norm_H: float = H % 360.0

    rl, gl, bl = _oklch_to_linear_srgb(clamped_L, clamped_C, norm_H)
    if not _in_srgb_gamut(rl, gl, bl):
        lo: float = 0.0
        hi: float = clamped_C
        for _ in range(18):
            mid: float = (lo + hi) * 0.5
            trl, tgl, tbl = _oklch_to_linear_srgb(clamped_L, mid, norm_H)
            if _in_srgb_gamut(trl, tgl, tbl):
                lo = mid
            else:
                hi = mid
        rl, gl, bl = _oklch_to_linear_srgb(clamped_L, lo, norm_H)

    r_out: int = int(round(_linear_to_srgb(_clamp(rl, 0.0, 1.0)) * 255.0))
    g_out: int = int(round(_linear_to_srgb(_clamp(gl, 0.0, 1.0)) * 255.0))
    b_out: int = int(round(_linear_to_srgb(_clamp(bl, 0.0, 1.0)) * 255.0))
    return r_out, g_out, b_out


def hex_to_oklch(hex_color: str) -> Tuple[float, float, float]:
    r, g, b = hex_to_rgb(hex_color)
    return rgb_to_oklch(r, g, b)


def oklch_to_hex(L: float, C: float, H: float) -> str:
    r, g, b = oklch_to_rgb(L, C, H)
    return rgb_to_hex(r, g, b)


def relative_luminance(hex_color: str) -> float:
    # Computes WCAG 2.1 relative luminance Y in [0.0, 1.0]
    r, g, b = hex_to_rgb(hex_color)
    rl: float = _srgb_to_linear(r / 255.0)
    gl: float = _srgb_to_linear(g / 255.0)
    bl: float = _srgb_to_linear(b / 255.0)
    return 0.2126 * rl + 0.7152 * gl + 0.0722 * bl


def contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    # Computes WCAG 2.1 contrast ratio in [1.0, 21.0]
    y1: float = relative_luminance(fg_hex)
    y2: float = relative_luminance(bg_hex)
    lighter: float = max(y1, y2)
    darker: float = min(y1, y2)
    return (lighter + 0.05) / (darker + 0.05)


def ensure_wcag_contrast(fg_hex: str, bg_hex: str, min_ratio: float = 4.5) -> str:
    # Adjusts foreground OKLCH lightness while preserving hue until WCAG min_ratio is satisfied
    clean_fg: str = normalize_hex(fg_hex, "#F8FAFC")
    clean_bg: str = normalize_hex(bg_hex, "#131A26")
    if contrast_ratio(clean_fg, clean_bg) >= min_ratio:
        return clean_fg

    L_fg, C_fg, H_fg = hex_to_oklch(clean_fg)
    bg_lum: float = relative_luminance(clean_bg)
    prefer_lighter: bool = bg_lum < 0.22

    def _search_direction(go_lighter: bool) -> Optional[str]:
        if go_lighter:
            lo_L: float = L_fg
            hi_L: float = 0.985
        else:
            lo_L = 0.06
            hi_L = L_fg

        best_hex: Optional[str] = None
        for _ in range(20):
            mid_L: float = (lo_L + hi_L) * 0.5
            # Softly attenuate chroma near extreme lightness so hue stays clean
            extreme_factor: float = 1.0 - max(0.0, (abs(mid_L - 0.55) - 0.28) * 1.6)
            cand_C: float = max(0.0, C_fg * _clamp(extreme_factor, 0.25, 1.0))
            cand_hex: str = oklch_to_hex(mid_L, cand_C, H_fg)
            ratio: float = contrast_ratio(cand_hex, clean_bg)
            if ratio >= min_ratio:
                best_hex = cand_hex
                if go_lighter:
                    hi_L = mid_L
                else:
                    lo_L = mid_L
            else:
                if go_lighter:
                    lo_L = mid_L
                else:
                    hi_L = mid_L
        return best_hex

    found: Optional[str] = _search_direction(prefer_lighter)
    if found is not None:
        return found
    alt_found: Optional[str] = _search_direction(not prefer_lighter)
    if alt_found is not None:
        return alt_found

    white_ratio: float = contrast_ratio("#FFFFFF", clean_bg)
    black_ratio: float = contrast_ratio("#090D14", clean_bg)
    return "#FFFFFF" if white_ratio >= black_ratio else "#090D14"


def pick_accessible_foreground(
    bg_hex: str,
    light_hex: str = "#F8FAFC",
    dark_hex: str = "#0B1018",
    min_ratio: float = 4.5,
) -> str:
    # Picks light or dark ink for maximum WCAG legibility on a colored surface
    r_light: float = contrast_ratio(light_hex, bg_hex)
    r_dark: float = contrast_ratio(dark_hex, bg_hex)
    chosen: str = light_hex if r_light >= r_dark else dark_hex
    if max(r_light, r_dark) >= min_ratio:
        return chosen
    return ensure_wcag_contrast(chosen, bg_hex, min_ratio=min_ratio)


def _shortest_hue_delta(from_deg: float, to_deg: float) -> float:
    return ((to_deg - from_deg + 180.0) % 360.0) - 180.0


def generate_chromatic_ramp(seed_hex: str) -> Dict[str, str]:
    # Generates an 11-step perceptual OKLCH ramp (50..950) from a single accent seed color
    clean_seed: str = normalize_hex(seed_hex, DEFAULT_SEED_COLORS["primary"])
    seed_L, seed_C, seed_H = hex_to_oklch(clean_seed)
    base_C: float = _clamp(seed_C, 0.03, 0.24)

    # Shift lightness slightly for naturally luminous hues (amber/citrine) while anchoring midtones
    l_bias: float = _clamp((seed_L - 0.60) * 0.28, -0.05, 0.08)
    ramp: Dict[str, str] = {}
    for step in RAMP_STEPS:
        target_L: float = _clamp(_CHROMATIC_LIGHTNESS[step] + l_bias * (0.5 if step in ("50", "950") else 1.0), 0.16, 0.975)
        target_C: float = base_C * _CHROMATIC_CHROMA_SCALE[step]
        # Subtle warm/cool hue micro-shift at lightness extremes for natural perceptual richness
        hue_shift: float = 0.0
        if step in ("50", "100", "200"):
            hue_shift = 2.0 if 200.0 <= seed_H <= 320.0 else -1.5
        elif step in ("800", "900", "950"):
            hue_shift = -2.5 if 20.0 <= seed_H <= 110.0 else 2.0
        ramp[step] = oklch_to_hex(target_L, target_C, seed_H + hue_shift)
    return ramp


def generate_neutral_ramp(seed_hex: str) -> Dict[str, str]:
    # Generates a refined 11-step neutral ramp carrying the seed's subtle undertone hue
    clean_seed: str = normalize_hex(seed_hex, DEFAULT_SEED_COLORS["neutral"])
    seed_L, seed_C, seed_H = hex_to_oklch(clean_seed)
    # Cap neutral chroma so backgrounds feel richly tinted without overwhelming foreground content
    base_C: float = _clamp(seed_C, 0.0, 0.034)
    # Preserve the user's exact neutral depth around step 800/900
    dark_anchor_bias: float = _clamp((seed_L - 0.215) * 0.35, -0.03, 0.03) if seed_L < 0.5 else 0.0

    ramp: Dict[str, str] = {}
    for step in RAMP_STEPS:
        base_L: float = _NEUTRAL_LIGHTNESS[step]
        if step in ("700", "800", "900", "950"):
            base_L = _clamp(base_L + dark_anchor_bias, 0.11, 0.36)
        target_C: float = base_C * _NEUTRAL_CHROMA_SCALE[step]
        ramp[step] = oklch_to_hex(base_L, target_C, seed_H)
    return ramp


def generate_harmonized_semantic_ramps(
    primary_hex: str,
    secondary_hex: str,
) -> Dict[str, Dict[str, str]]:
    # Builds Success (green), Warning (amber), Error (red), and Info (blue) harmonized to theme chroma & temperature
    _, p_C, p_H = hex_to_oklch(primary_hex)
    _, s_C, _ = hex_to_oklch(secondary_hex)
    theme_chroma: float = _clamp((p_C * 0.65 + s_C * 0.35), 0.07, 0.22)

    ramps: Dict[str, Dict[str, str]] = {}
    for role, (base_L, base_C, base_H) in _SEMANTIC_ANCHORS.items():
        # Harmonize chroma gently with the theme while preserving unmistakable semantic identity
        harm_C: float = _clamp(base_C * 0.68 + theme_chroma * 0.32, 0.095, 0.215)
        # Apply a subtle bounded hue pull toward the theme's primary temperature (max +/- 7 deg)
        hue_pull: float = _clamp(_shortest_hue_delta(base_H, p_H) * 0.08, -7.0, 7.0)
        seed_hex: str = oklch_to_hex(base_L, harm_C, base_H + hue_pull)
        ramps[role] = generate_chromatic_ramp(seed_hex)
    return ramps


def build_theme_system(
    primary_hex: str,
    secondary_hex: str,
    neutral_hex: str,
) -> Dict[str, Any]:
    # Compiles 3 seed colors into full perceptual ramps + WCAG-verified UI semantic tokens
    p_seed: str = normalize_hex(primary_hex, DEFAULT_SEED_COLORS["primary"])
    s_seed: str = normalize_hex(secondary_hex, DEFAULT_SEED_COLORS["secondary"])
    n_seed: str = normalize_hex(neutral_hex, DEFAULT_SEED_COLORS["neutral"])

    n_L, _, _ = hex_to_oklch(n_seed)
    mode: str = "light" if n_L > 0.58 else "dark"

    primary_ramp: Dict[str, str] = generate_chromatic_ramp(p_seed)
    secondary_ramp: Dict[str, str] = generate_chromatic_ramp(s_seed)
    neutral_ramp: Dict[str, str] = generate_neutral_ramp(n_seed)
    semantic_ramps: Dict[str, Dict[str, str]] = generate_harmonized_semantic_ramps(p_seed, s_seed)

    ramps: Dict[str, Dict[str, str]] = {
        "primary": primary_ramp,
        "secondary": secondary_ramp,
        "neutral": neutral_ramp,
        **semantic_ramps,
    }

    if mode == "dark":
        bg_canvas: str = neutral_ramp["950"]
        bg_surface: str = neutral_ramp["900"]
        bg_card: str = neutral_ramp["800"]
        bg_elevated: str = neutral_ramp["700"]
        bg_hover: str = neutral_ramp["600"]
        bg_input: str = neutral_ramp["950"]
        bg_input_focus: str = neutral_ramp["900"]

        text_primary: str = ensure_wcag_contrast(neutral_ramp["50"], bg_card, min_ratio=7.0)
        text_secondary: str = ensure_wcag_contrast(neutral_ramp["300"], bg_card, min_ratio=4.6)
        text_muted: str = ensure_wcag_contrast(neutral_ramp["400"], bg_surface, min_ratio=3.2)
        text_disabled: str = neutral_ramp["500"]

        # Interactive accent text/icons guaranteed WCAG AA (>= 4.5:1) against dark cards
        accent_fg: str = ensure_wcag_contrast(primary_ramp["400"], bg_card, min_ratio=4.6)
        accent_bright: str = ensure_wcag_contrast(primary_ramp["300"], bg_card, min_ratio=5.5)
        primary_fill: str = primary_ramp["600"]
        primary_hover: str = primary_ramp["700"]
        primary_active: str = primary_ramp["800"]
        on_primary: str = pick_accessible_foreground(primary_fill, "#FFFFFF", neutral_ramp["950"], min_ratio=4.5)

        secondary_fg: str = ensure_wcag_contrast(secondary_ramp["400"], bg_card, min_ratio=4.6)
        secondary_fill: str = secondary_ramp["600"]
        secondary_hover: str = secondary_ramp["700"]
        on_secondary: str = pick_accessible_foreground(secondary_fill, "#FFFFFF", neutral_ramp["950"], min_ratio=4.5)

        border_color: str = color_with_alpha(neutral_ramp["100"], 0.13)
        border_subtle: str = color_with_alpha(neutral_ramp["100"], 0.07)
        border_strong: str = color_with_alpha(neutral_ramp["200"], 0.24)
        border_focus: str = accent_fg

        bg_overlay: str = color_with_alpha(bg_surface, 0.95)
        bg_pane_side: str = color_with_alpha(bg_canvas, 0.78)
        bg_user_bubble: str = primary_fill
        bg_assistant_bubble: str = bg_card
        bg_tool_bubble: str = bg_surface
        accent_muted: str = color_with_alpha(accent_fg, 0.16)
        secondary_muted: str = color_with_alpha(secondary_fg, 0.16)
    else:
        bg_canvas = neutral_ramp["100"]
        bg_surface = neutral_ramp["50"]
        bg_card = "#FFFFFF"
        bg_elevated = neutral_ramp["100"]
        bg_hover = neutral_ramp["200"]
        bg_input = "#FFFFFF"
        bg_input_focus = neutral_ramp["50"]

        text_primary = ensure_wcag_contrast(neutral_ramp["950"], bg_card, min_ratio=7.0)
        text_secondary = ensure_wcag_contrast(neutral_ramp["700"], bg_card, min_ratio=4.6)
        text_muted = ensure_wcag_contrast(neutral_ramp["500"], bg_surface, min_ratio=3.2)
        text_disabled = neutral_ramp["400"]

        accent_fg = ensure_wcag_contrast(primary_ramp["600"], bg_card, min_ratio=4.6)
        accent_bright = ensure_wcag_contrast(primary_ramp["700"], bg_card, min_ratio=5.5)
        primary_fill = primary_ramp["600"]
        primary_hover = primary_ramp["700"]
        primary_active = primary_ramp["800"]
        on_primary = pick_accessible_foreground(primary_fill, "#FFFFFF", neutral_ramp["950"], min_ratio=4.5)

        secondary_fg = ensure_wcag_contrast(secondary_ramp["600"], bg_card, min_ratio=4.6)
        secondary_fill = secondary_ramp["600"]
        secondary_hover = secondary_ramp["700"]
        on_secondary = pick_accessible_foreground(secondary_fill, "#FFFFFF", neutral_ramp["950"], min_ratio=4.5)

        border_color = color_with_alpha(neutral_ramp["900"], 0.14)
        border_subtle = color_with_alpha(neutral_ramp["900"], 0.08)
        border_strong = color_with_alpha(neutral_ramp["900"], 0.25)
        border_focus = accent_fg

        bg_overlay = color_with_alpha(bg_surface, 0.96)
        bg_pane_side = color_with_alpha(bg_canvas, 0.88)
        bg_user_bubble = primary_fill
        bg_assistant_bubble = bg_card
        bg_tool_bubble = bg_elevated
        accent_muted = color_with_alpha(accent_fg, 0.14)
        secondary_muted = color_with_alpha(secondary_fg, 0.14)

    # Harmonized semantic tokens with WCAG contrast guarantees
    semantic_tokens: Dict[str, str] = {}
    for role in ("success", "warning", "error", "info"):
        r_map: Dict[str, str] = semantic_ramps[role]
        fg_step: str = "400" if mode == "dark" else "600"
        fill_step: str = "600"
        role_fg: str = ensure_wcag_contrast(r_map[fg_step], bg_card, min_ratio=4.6)
        role_fill: str = r_map[fill_step]
        role_hover: str = r_map["700"]
        role_on: str = pick_accessible_foreground(role_fill, "#FFFFFF", neutral_ramp["950"], min_ratio=4.5)
        semantic_tokens[role] = role_fg
        semantic_tokens[f"{role}_fill"] = role_fill
        semantic_tokens[f"{role}_hover"] = role_hover
        semantic_tokens[f"{role}_bg"] = color_with_alpha(role_fg, 0.16 if mode == "dark" else 0.12)
        semantic_tokens[f"{role}_border"] = color_with_alpha(role_fg, 0.42)
        semantic_tokens[f"on_{role}"] = role_on

    colors: Dict[str, str] = {
        # Surfaces & elevation
        "bg_canvas": bg_canvas,
        "bg_surface": bg_surface,
        "bg_card": bg_card,
        "bg_elevated": bg_elevated,
        "bg_hover": bg_hover,
        "bg_overlay": bg_overlay,
        "bg_pane_side": bg_pane_side,
        "bg_input": bg_input,
        "bg_input_focus": bg_input_focus,
        "bg_user_bubble": bg_user_bubble,
        "bg_assistant_bubble": bg_assistant_bubble,
        "bg_tool_bubble": bg_tool_bubble,
        # Brand primary & secondary
        "primary": primary_fill,
        "primary_fg": accent_fg,
        "primary_hover": primary_hover,
        "primary_active": primary_active,
        "primary_muted": accent_muted,
        "on_primary": on_primary,
        "secondary": secondary_fill,
        "secondary_fg": secondary_fg,
        "secondary_hover": secondary_hover,
        "secondary_muted": secondary_muted,
        "on_secondary": on_secondary,
        # Legacy-compatible & standard accent aliases
        "accent": accent_fg,
        "accent_bright": accent_bright,
        "accent_hover": primary_hover,
        "accent_muted": accent_muted,
        # Borders
        "border": border_color,
        "border_subtle": border_subtle,
        "border_strong": border_strong,
        "border_focus": border_focus,
        # Typography
        "text_primary": text_primary,
        "text_secondary": text_secondary,
        "text_muted": text_muted,
        "text_disabled": text_disabled,
        # Harmonized semantic states
        **semantic_tokens,
    }

    return {
        "mode": mode,
        "seeds": {
            "primary": p_seed,
            "secondary": s_seed,
            "neutral": n_seed,
        },
        "ramps": ramps,
        "colors": colors,
    }


@dataclass(frozen=True)
class ThemePalette:
    # Ergonomic read-only wrapper over the active theme for extensions and core UI modules
    theme_id: str
    name: str
    mode: str
    seeds: Dict[str, str]
    ramps: Dict[str, Dict[str, str]]
    colors: Dict[str, str]

    def get(self, token: str, fallback: str = "") -> str:
        return str(self.colors.get(token, fallback))

    def ramp(self, ramp_name: str, step: str | int = "500") -> str:
        group: Dict[str, str] = self.ramps.get(str(ramp_name).lower(), self.ramps.get("primary", {}))
        return str(group.get(str(step), self.colors.get("accent", "#2589E5")))

    def rgba(self, token_or_hex: str, alpha: float) -> str:
        resolved: str = self.colors.get(token_or_hex, token_or_hex)
        return color_with_alpha(resolved, alpha)


class ThemeManager(QObject):
    # Emits the newly resolved active theme dictionary whenever the theme changes
    theme_changed: Signal = Signal(dict)

    def __init__(self) -> None:
        super().__init__()
        self.themes: Dict[str, Dict[str, Any]] = {}
        self.scan_themes()

    def _compile_theme_record(
        self,
        raw_data: Dict[str, Any],
        folder: Path,
        source_tag: str,
        fallback_seeds: Dict[str, str],
    ) -> Dict[str, Any]:
        theme_id: str = str(raw_data.get("id", folder.name)).strip().lower() or folder.name.lower()
        raw_colors: Any = raw_data.get("colors", {})
        if not isinstance(raw_colors, dict):
            raw_colors = {}

        # Extract only the 3 algorithmic seed colors, falling back to Ethorax defaults for any missing key
        p_hex: str = normalize_hex(
            raw_colors.get("primary") or raw_colors.get("accent") or fallback_seeds["primary"],
            fallback_seeds["primary"],
        )
        s_hex: str = normalize_hex(
            raw_colors.get("secondary") or fallback_seeds["secondary"],
            fallback_seeds["secondary"],
        )
        n_hex: str = normalize_hex(
            raw_colors.get("neutral") or raw_colors.get("bg_input") or fallback_seeds["neutral"],
            fallback_seeds["neutral"],
        )

        system_data: Dict[str, Any] = build_theme_system(p_hex, s_hex, n_hex)
        raw_sounds: Any = raw_data.get("sounds", {})
        sounds_map: Dict[str, str] = dict(raw_sounds) if isinstance(raw_sounds, dict) else {}

        return {
            "id": theme_id,
            "name": str(raw_data.get("name", folder.name.replace("_", " ").title())).strip() or theme_id,
            "author": str(raw_data.get("author", "Zigatronz")).strip() or "Zigatronz",
            "description": str(raw_data.get("description", "")).strip(),
            "mode": system_data["mode"],
            "seeds": system_data["seeds"],
            "ramps": system_data["ramps"],
            "colors": system_data["colors"],
            "sounds": sounds_map,
            "_id": theme_id,
            "_folder": str(folder),
            "_source": source_tag,
        }

    def _build_fallback_ethorax_theme(self) -> Dict[str, Any]:
        # Synthesizes the default Ethorax Deep Cobalt Slate theme if files are missing on disk
        system_data: Dict[str, Any] = build_theme_system(
            DEFAULT_SEED_COLORS["primary"],
            DEFAULT_SEED_COLORS["secondary"],
            DEFAULT_SEED_COLORS["neutral"],
        )
        return {
            "id": DEFAULT_THEME_ID,
            "name": "Ethorax",
            "author": "Zigatronz",
            "description": "Default Deep Cobalt Slate theme with perceptual OKLCH WCAG-accessible color ramps.",
            "mode": system_data["mode"],
            "seeds": system_data["seeds"],
            "ramps": system_data["ramps"],
            "colors": system_data["colors"],
            "sounds": {
                "notify": "sounds/notify.wav",
                "warning": "sounds/warning.wav",
                "error": "sounds/error.wav",
            },
            "_id": DEFAULT_THEME_ID,
            "_folder": str(CORE_THEME_DIR / DEFAULT_THEME_ID),
            "_source": "core",
        }

    def scan_themes(self) -> Dict[str, Dict[str, Any]]:
        # Scans core/theme/*/theme.json and userdata/theme/*/theme.json, placing Ethorax first
        discovered: Dict[str, Dict[str, Any]] = {}
        fallback_seeds: Dict[str, str] = dict(DEFAULT_SEED_COLORS)

        # Pre-load Ethorax seeds first if present so partial themes inherit its defaults
        ethorax_json: Path = CORE_THEME_DIR / DEFAULT_THEME_ID / "theme.json"
        if ethorax_json.is_file():
            try:
                with open(ethorax_json, "r", encoding="utf-8") as fh:
                    e_raw: Dict[str, Any] = json.load(fh)
                e_colors: Any = e_raw.get("colors", {})
                if isinstance(e_colors, dict):
                    for key in ("primary", "secondary", "neutral"):
                        if e_colors.get(key):
                            fallback_seeds[key] = normalize_hex(e_colors[key], fallback_seeds[key])
            except Exception as exc:
                logger.warning(f"Failed to pre-read Ethorax fallback theme seeds: {exc}")

        core_ids: List[str] = []
        user_ids: List[str] = []

        for root_dir, source_tag in [(CORE_THEME_DIR, "core"), (USER_THEME_DIR, "userdata")]:
            if not root_dir.is_dir():
                root_dir.mkdir(parents=True, exist_ok=True)
                continue
            for folder in sorted(root_dir.iterdir(), key=lambda p: p.name.lower()):
                if not folder.is_dir():
                    continue
                theme_json: Path = folder / "theme.json"
                if not theme_json.is_file():
                    continue
                try:
                    with open(theme_json, "r", encoding="utf-8") as fh:
                        raw_data: Dict[str, Any] = json.load(fh)
                    record: Dict[str, Any] = self._compile_theme_record(
                        raw_data=raw_data,
                        folder=folder,
                        source_tag=source_tag,
                        fallback_seeds=fallback_seeds,
                    )
                    tid: str = record["id"]
                    discovered[tid] = record
                    if source_tag == "core":
                        if tid not in core_ids:
                            core_ids.append(tid)
                    else:
                        if tid not in user_ids:
                            user_ids.append(tid)
                except Exception as exc:
                    logger.warning(f"Failed to load theme {theme_json}: {exc}")

        if DEFAULT_THEME_ID not in discovered:
            discovered[DEFAULT_THEME_ID] = self._build_fallback_ethorax_theme()
            core_ids.insert(0, DEFAULT_THEME_ID)

        # Deterministic display order: Ethorax first, then core themes, then userdata themes
        ordered: Dict[str, Dict[str, Any]] = {}
        ordered[DEFAULT_THEME_ID] = discovered[DEFAULT_THEME_ID]
        for tid in sorted(core_ids):
            if tid != DEFAULT_THEME_ID and tid in discovered:
                ordered[tid] = discovered[tid]
        for tid in sorted(user_ids):
            if tid not in ordered and tid in discovered:
                ordered[tid] = discovered[tid]

        self.themes = ordered
        return self.themes

    def get_available_themes(self) -> Dict[str, Dict[str, Any]]:
        self.scan_themes()
        return self.themes

    def get_active_theme_id(self) -> str:
        # Reads active theme id from settings.json, defaulting cleanly to 'ethorax'
        if SETTINGS_PATH.is_file():
            try:
                with open(SETTINGS_PATH, "r", encoding="utf-8") as fh:
                    data: Dict[str, Any] = json.load(fh)
                raw_id: str = str(data.get("theme", DEFAULT_THEME_ID)).strip().lower()
                if raw_id:
                    return raw_id
            except Exception as exc:
                logger.debug(f"Fallback to default theme id: {exc}")
        return DEFAULT_THEME_ID

    def get_active_theme(self) -> Dict[str, Any]:
        # Returns the active compiled theme dictionary, falling back to Ethorax if missing
        theme_id: str = self.get_active_theme_id()
        if theme_id not in self.themes:
            self.scan_themes()
        if theme_id in self.themes:
            return self.themes[theme_id]
        if DEFAULT_THEME_ID in self.themes:
            return self.themes[DEFAULT_THEME_ID]
        return self._build_fallback_ethorax_theme()

    def get_active_palette(self) -> ThemePalette:
        theme: Dict[str, Any] = self.get_active_theme()
        return ThemePalette(
            theme_id=str(theme.get("id", DEFAULT_THEME_ID)),
            name=str(theme.get("name", "Ethorax")),
            mode=str(theme.get("mode", "dark")),
            seeds=dict(theme.get("seeds", DEFAULT_SEED_COLORS)),
            ramps=dict(theme.get("ramps", {})),
            colors=dict(theme.get("colors", {})),
        )

    def get_colors(self) -> Dict[str, str]:
        return dict(self.get_active_theme().get("colors", {}))

    def get_color(self, token: str, fallback: str = "") -> str:
        return str(self.get_colors().get(token, fallback))

    def get_ramp(self, ramp_name: str) -> Dict[str, str]:
        ramps: Dict[str, Dict[str, str]] = self.get_active_theme().get("ramps", {})
        return dict(ramps.get(str(ramp_name).lower(), {}))

    def notify_theme_changed(self) -> Dict[str, Any]:
        # Re-scans active theme and broadcasts theme_changed to all subscribed core and extension widgets
        self.scan_themes()
        active: Dict[str, Any] = self.get_active_theme()
        self.theme_changed.emit(active)
        return active

    def resolve_sound_path(self, sound_key: str) -> Optional[Path]:
        # Resolves sound file from active theme, strictly falling back to core/theme/ethorax/sounds/
        clean_key: str = str(sound_key or "notify").strip().lower()
        active_theme: Dict[str, Any] = self.get_active_theme()
        folder_str: str = str(active_theme.get("_folder", ""))
        sounds_map: Dict[str, str] = active_theme.get("sounds", {})
        rel_sound: str = str(sounds_map.get(clean_key, f"sounds/{clean_key}.wav"))

        if folder_str:
            candidate: Path = Path(folder_str) / rel_sound
            if candidate.is_file():
                return candidate

        fallback: Path = CORE_THEME_DIR / DEFAULT_THEME_ID / "sounds" / f"{clean_key}.wav"
        if fallback.is_file():
            return fallback
        return None

    def _resolve_scaled_wav_path(self, wav_path: Path, volume_pct: int) -> Path:
        # Returns a cached volume-scaled WAV copy in userdata/cache/audio when volume_pct < 100
        if volume_pct >= 100:
            return wav_path
        try:
            cache_dir: Path = BASE_DIR / "userdata" / "cache" / "audio"
            cache_dir.mkdir(parents=True, exist_ok=True)
            mtime_ns: int = int(wav_path.stat().st_mtime_ns)
            cached_path: Path = cache_dir / f"{wav_path.stem}_{mtime_ns}_{volume_pct}.wav"
            if cached_path.is_file():
                return cached_path

            with wave.open(str(wav_path), "rb") as src:
                params = src.getparams()
                sampwidth: int = src.getsampwidth()
                raw_frames: bytes = src.readframes(src.getnframes())

            scale: float = max(0.0, min(1.0, float(volume_pct) / 100.0))
            if sampwidth == 2:
                samples = array.array("h")
                samples.frombytes(raw_frames)
                if sys.byteorder != "little":
                    samples.byteswap()
                for idx in range(len(samples)):
                    val: int = int(round(samples[idx] * scale))
                    samples[idx] = max(-32768, min(32767, val))
                if sys.byteorder != "little":
                    samples.byteswap()
                scaled_bytes: bytes = samples.tobytes()
            elif sampwidth == 1:
                samples_u8 = array.array("B")
                samples_u8.frombytes(raw_frames)
                for idx in range(len(samples_u8)):
                    centered: float = float(samples_u8[idx] - 128) * scale
                    samples_u8[idx] = max(0, min(255, int(round(centered + 128))))
                scaled_bytes = samples_u8.tobytes()
            elif sampwidth == 4:
                samples_i32 = array.array("i")
                samples_i32.frombytes(raw_frames)
                if sys.byteorder != "little":
                    samples_i32.byteswap()
                for idx in range(len(samples_i32)):
                    val32: int = int(round(samples_i32[idx] * scale))
                    samples_i32[idx] = max(-2147483648, min(2147483647, val32))
                if sys.byteorder != "little":
                    samples_i32.byteswap()
                scaled_bytes = samples_i32.tobytes()
            else:
                return wav_path

            tmp_path: Path = cache_dir / f"{wav_path.stem}_{mtime_ns}_{volume_pct}.tmp.wav"
            with wave.open(str(tmp_path), "wb") as dst:
                dst.setparams(params)
                dst.writeframes(scaled_bytes)
            tmp_path.replace(cached_path)
            return cached_path
        except Exception as exc:
            logger.debug(f"Could not scale WAV volume for '{wav_path.name}': {exc}")
            return wav_path

    def play_sound(
        self,
        sound_key: str,
        volume_override: Optional[int] = None,
    ) -> None:
        # Plays notify, warning, or error WAV sound non-blockingly scaled by notification_sound_volume
        sound_enabled: bool = True
        volume_pct: int = 80
        if SETTINGS_PATH.is_file():
            try:
                with open(SETTINGS_PATH, "r", encoding="utf-8") as fh:
                    data: Dict[str, Any] = json.load(fh)
                    sound_enabled = bool(data.get("notification_sound_enabled", True))
                    volume_pct = max(0, min(100, int(data.get("notification_sound_volume", 80))))
            except Exception:
                sound_enabled = True
                volume_pct = 80

        if volume_override is not None:
            volume_pct = max(0, min(100, int(volume_override)))

        if not sound_enabled or volume_pct <= 0:
            return

        wav_path: Optional[Path] = self.resolve_sound_path(sound_key)
        if wav_path is None or not wav_path.is_file():
            logger.debug(f"Sound file for '{sound_key}' not found.")
            return

        playback_path: Path = self._resolve_scaled_wav_path(wav_path, volume_pct)

        def _play_worker(file_path: str) -> None:
            try:
                if sys.platform == "win32":
                    import winsound

                    winsound.PlaySound(file_path, winsound.SND_FILENAME | winsound.SND_ASYNC)
                else:
                    for player in ["paplay", "aplay", "ffplay"]:
                        try:
                            cmd = (
                                [player, file_path]
                                if player != "ffplay"
                                else [player, "-nodisp", "-autoexit", file_path]
                            )
                            subprocess.run(
                                cmd,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                timeout=4.0,
                                check=False,
                            )
                            break
                        except FileNotFoundError:
                            continue
            except Exception as exc:
                logger.debug(f"Audio playback skipped: {exc}")

        threading.Thread(target=_play_worker, args=(str(playback_path),), daemon=True).start()


# Global singleton theme manager
theme_manager: ThemeManager = ThemeManager()


def build_scrollbar_qss(colors: Optional[Dict[str, str]] = None) -> str:
    # Generates sleek themed overlay scrollbars matching the active OKLCH palette
    c: Dict[str, str] = colors if colors is not None else theme_manager.get_colors()
    handle_idle: str = color_with_alpha(c.get("text_secondary", "#94A3B8"), 0.28)
    handle_hover: str = color_with_alpha(c.get("accent", "#2589E5"), 0.72)
    return f"""
QScrollBar:vertical {{
    background: transparent;
    width: 6px;
    margin: 2px 1px 2px 1px;
    border-radius: 3px;
}}
QScrollBar::handle:vertical {{
    background: {handle_idle};
    min-height: 28px;
    border-radius: 3px;
}}
QScrollBar::handle:vertical:hover {{
    background: {handle_hover};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
    background: none;
}}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
}}
QScrollBar:horizontal {{
    height: 0px;
    background: transparent;
}}
"""


def build_base_qss(colors: Optional[Dict[str, str]] = None, extra_qss: str = "") -> str:
    # Generates a complete WCAG-accessible PySide6 stylesheet for core windows and extension GUIs
    c: Dict[str, str] = colors if colors is not None else theme_manager.get_colors()
    scrollbar_qss: str = build_scrollbar_qss(c)
    base_qss: str = f"""
QWidget {{
    color: {c["text_primary"]};
    font-family: 'Segoe UI', system-ui, sans-serif;
}}
QDialog, QMainWindow {{
    background-color: {c["bg_surface"]};
    color: {c["text_primary"]};
}}
QFrame#card, QFrame[ethoraxCard="true"] {{
    background-color: {c["bg_card"]};
    border: 1px solid {c["border"]};
    border-radius: 10px;
}}
QTabWidget::pane {{
    border: 1px solid {c["border"]};
    background-color: {c["bg_card"]};
    border-radius: 10px;
    padding: 12px;
}}
QTabBar::tab {{
    background: {c["bg_canvas"]};
    color: {c["text_secondary"]};
    padding: 8px 16px;
    margin-right: 4px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    font-size: 12px;
}}
QTabBar::tab:selected {{
    background: {c["bg_elevated"]};
    color: {c["accent"]};
    font-weight: bold;
    border-bottom: 2px solid {c["accent"]};
}}
QLabel {{
    color: {c["text_secondary"]};
    font-size: 13px;
    background: transparent;
}}
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox, QListWidget, QTableWidget {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border"]};
    border-radius: 6px;
    color: {c["text_primary"]};
    padding: 6px 10px;
    font-size: 13px;
}}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    background-color: {c["bg_input_focus"]};
    border: 1px solid {c["border_focus"]};
}}
QComboBox QAbstractItemView {{
    background-color: {c["bg_input"]};
    color: {c["text_primary"]};
    selection-background-color: {c["primary"]};
    selection-color: {c["on_primary"]};
    border: 1px solid {c["border_strong"]};
    border-radius: 6px;
    padding: 4px;
    outline: none;
}}
QComboBox QAbstractItemView::item {{
    color: {c["text_primary"]};
    background-color: {c["bg_input"]};
    padding: 6px 10px;
    min-height: 22px;
}}
QComboBox QAbstractItemView::item:selected,
QComboBox QAbstractItemView::item:hover {{
    background-color: {c["primary"]};
    color: {c["on_primary"]};
}}
QHeaderView::section {{
    background-color: {c["bg_elevated"]};
    color: {c["text_primary"]};
    border: none;
    border-bottom: 1px solid {c["border"]};
    padding: 6px 8px;
    font-weight: 600;
}}
QPushButton {{
    background-color: {c["primary"]};
    color: {c["on_primary"]};
    border: none;
    border-radius: 6px;
    padding: 8px 16px;
    font-weight: 600;
    font-size: 12px;
}}
QPushButton:hover {{
    background-color: {c["primary_hover"]};
}}
QPushButton:pressed {{
    background-color: {c["primary_active"]};
}}
QPushButton:disabled {{
    background-color: {c["bg_elevated"]};
    color: {c["text_disabled"]};
}}
QPushButton#secondaryBtn {{
    background-color: {c["bg_elevated"]};
    color: {c["text_primary"]};
    border: 1px solid {c["border"]};
}}
QPushButton#secondaryBtn:hover {{
    background-color: {c["bg_hover"]};
    color: {c["text_primary"]};
}}
QPushButton#successBtn {{
    background-color: {c["success_fill"]};
    color: {c["on_success"]};
}}
QPushButton#successBtn:hover {{
    background-color: {c["success_hover"]};
}}
QPushButton#dangerBtn {{
    background-color: {c["error_bg"]};
    color: {c["error"]};
    border: 1px solid {c["error_border"]};
}}
QPushButton#dangerBtn:hover {{
    background-color: {c["error_fill"]};
    color: {c["on_error"]};
}}
QProgressBar {{
    background-color: {c["bg_elevated"]};
    border: 1px solid {c["border_subtle"]};
    border-radius: 6px;
    text-align: center;
    color: {c["text_primary"]};
}}
QProgressBar::chunk {{
    background-color: {c["primary"]};
    border-radius: 5px;
}}
{scrollbar_qss}
"""
    if extra_qss:
        return base_qss + chr(10) + extra_qss
    return base_qss


def apply_theme(widget: Any, extra_qss: str = "", auto_refresh: bool = True) -> None:
    # One-line helper for extensions and core windows to apply active theme QSS with live reload support
    widget_ref = weakref.ref(widget)

    def _apply(_theme_payload: Optional[Dict[str, Any]] = None) -> None:
        target = widget_ref()
        if target is None:
            return
        try:
            colors: Dict[str, str] = theme_manager.get_colors()
            target.setStyleSheet(build_base_qss(colors=colors, extra_qss=extra_qss))
        except RuntimeError:
            return

    _apply()
    if auto_refresh and hasattr(widget, "destroyed"):
        theme_manager.theme_changed.connect(_apply)

        def _disconnect(*_args: Any) -> None:
            try:
                theme_manager.theme_changed.disconnect(_apply)
            except Exception:
                return

        widget.destroyed.connect(_disconnect)


# Backward-compatible scrollbar QSS snapshot initialized from active theme
MODERN_SCROLLBAR_QSS: str = build_scrollbar_qss()


# Module-level convenience aliases for extension ergonomics
def get_active_theme() -> Dict[str, Any]:
    return theme_manager.get_active_theme()


def get_active_palette() -> ThemePalette:
    return theme_manager.get_active_palette()


def get_colors() -> Dict[str, str]:
    return theme_manager.get_colors()


def get_color(token: str, fallback: str = "") -> str:
    return theme_manager.get_color(token, fallback)


def get_ramp(ramp_name: str) -> Dict[str, str]:
    return theme_manager.get_ramp(ramp_name)
