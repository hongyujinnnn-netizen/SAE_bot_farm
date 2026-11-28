"""Shared visual design tokens for SAE Farm (Obsidian Studio Dark theme)."""

import tkinter as tk
import weakref
from typing import Dict, Optional, Tuple

import customtkinter as ctk

# ==================== SURFACES ====================
BG_APP = "#090B10"          # Deepest canvas / main background
BG_SIDEBAR = "#0E1118"      # Header, sidebar, and status bar
BG_SURFACE = "#131722"      # Primary workspace cards
BG_ELEVATED = "#191F2D"     # Instance cards / elevated containers
BG_HOVER = "#202738"        # Subtle hover state for cards
BG_SELECTED = "#162624"     # Selected card highlight (subtle emerald-slate tint)
BG_INPUT = "#0B0E14"        # Inputs & console background

# ==================== BORDERS & DIVIDERS ====================
BORDER_SUBTLE = "#1E2536"   # Hairline dividers & card edges
BORDER_DEFAULT = "#2B344A"  # Input & secondary button borders
BORDER_FOCUS = "#3E4C6B"    # Hover / focus border

# ==================== TYPOGRAPHY ====================
TEXT_PRIMARY = "#F8FAFC"    # Crisp high-contrast off-white
TEXT_SECONDARY = "#94A3B8"  # Metadata & subtitles
TEXT_MUTED = "#64748B"      # Section headers & hints

# ==================== SEMANTIC ACCENTS ====================
ACCENT = "#10B981"          # Primary Emerald (Play / Active)
ACCENT_HOVER = "#059669"
ACCENT_TEXT = "#34D399"
ACCENT_TINT = "#0B2922"
ACCENT_BORDER = "#155E4B"

DANGER = "#E11D48"          # Stop / Quit
DANGER_HOVER = "#BE123C"
DANGER_TEXT = "#FB7185"
DANGER_TINT = "#2C101A"
DANGER_BORDER = "#6F1D34"

WARN = "#D97706"            # Booting / Waiting / Reboot
WARN_HOVER = "#B45309"
WARN_TEXT = "#FBBF24"
WARN_TINT = "#291D0D"
WARN_BORDER = "#6B4414"

INFO = "#0EA5E9"            # Info / ADB Connect / Game Launch (Crisp Sky-Cyan)
INFO_HOVER = "#0284C7"
INFO_TEXT = "#38BDF8"
INFO_TINT = "#0C2235"
INFO_BORDER = "#164E75"

# ==================== NEUTRAL BUTTONS ====================
BTN_SEC_BG = "#1B2232"
BTN_SEC_HOVER = "#252E42"
BTN_GHOST_HOVER = "#181E2C"

FONT_FAMILY = "Segoe UI"
FONT_MONO = "Consolas"


_FONT_CACHE: Dict[Tuple[str, int, str], ctk.CTkFont] = {}
_FONT_ROOT_REF: Optional[weakref.ref] = None


def _get_cached_font(family: str, size: int, weight: str) -> ctk.CTkFont:
    global _FONT_ROOT_REF
    root = tk._default_root
    cached_root = _FONT_ROOT_REF() if _FONT_ROOT_REF is not None else None
    if root is not cached_root:
        _FONT_CACHE.clear()
        _FONT_ROOT_REF = weakref.ref(root) if root is not None else None
    key = (family, size, weight)
    cached = _FONT_CACHE.get(key)
    if cached is None:
        cached = ctk.CTkFont(family=family, size=size, weight=weight)
        _FONT_CACHE[key] = cached
    return cached


def font(size: int = 12, weight: str = "normal") -> ctk.CTkFont:
    return _get_cached_font(FONT_FAMILY, size, weight)


def mono_font(size: int = 12, weight: str = "normal") -> ctk.CTkFont:
    return _get_cached_font(FONT_MONO, size, weight)


def make_divider(parent, vertical: bool = False, color: str = BORDER_SUBTLE) -> ctk.CTkFrame:
    return ctk.CTkFrame(parent, width=1, height=1, fg_color=color, corner_radius=0)
