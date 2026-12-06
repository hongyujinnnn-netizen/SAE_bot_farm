import math
import os
import re
import sys
import threading
from datetime import datetime
from typing import Dict, List, Optional, Set, Tuple

import customtkinter as ctk
from PIL import Image, ImageTk

from core.fishing_bot import FishingConfig, MultiFishingManager
from core.switch_hit_bot import (
    HOTBAR_SLOTS,
    MOVE_MODE_AUTO_MONSTER,
    MOVE_MODE_OFF,
    MOVE_MODE_RANDOM,
    SwitchHitConfig,
)
from core.ld_controller import LDController, LDInstance
from core.server_hopper import ServerHopper
from ui.settings_dialog import ADBSettingsDialog
from ui.theme import (
    ACCENT,
    ACCENT_BORDER,
    ACCENT_HOVER,
    ACCENT_TEXT,
    ACCENT_TINT,
    BG_APP,
    BG_ELEVATED,
    BG_INPUT,
    BG_SELECTED,
    BG_SIDEBAR,
    BG_SURFACE,
    BORDER_DEFAULT,
    BORDER_FOCUS,
    BORDER_SUBTLE,
    BTN_GHOST_HOVER,
    BTN_SEC_BG,
    BTN_SEC_HOVER,
    DANGER,
    DANGER_BORDER,
    DANGER_HOVER,
    DANGER_TEXT,
    DANGER_TINT,
    INFO,
    INFO_BORDER,
    INFO_HOVER,
    INFO_TEXT,
    INFO_TINT,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    WARN_BORDER,
    WARN_TEXT,
    WARN_TINT,
    font,
    make_divider,
    mono_font,
)


def resource_path(relative_path: str) -> str:
    base_dir = getattr(
        sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    return os.path.join(base_dir, relative_path)


ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")


MACRO_PRESETS = {
    "Fast": {
        "hold": "1.0",
        "wait": "12.0",
        "clicks": "18",
        "interval": "60",
        "cooldown": "2.0",
        "multi_burst": True,
    },
    "Balanced": {
        "hold": "1.2",
        "wait": "15.0",
        "clicks": "15",
        "interval": "80",
        "cooldown": "3.0",
        "multi_burst": True,
    },
    "Safe": {
        "hold": "1.5",
        "wait": "20.0",
        "clicks": "12",
        "interval": "100",
        "cooldown": "4.0",
        "multi_burst": True,
    },
}


MODE_FISHING = "Fishing"
MODE_SWITCH_HIT = "Switch Hit"
FARM_MODES = {
    MODE_FISHING: "fishing",
    MODE_SWITCH_HIT: "switch_hit",
}

# Switch Hit speed presets: delay (ms) between each hotbar switch
SWITCH_SPEED_PRESETS = {
    "Fast": "50",
    "Normal": "200",
    "Slow": "500",
}

MOVE_MODES = {
    "Off": MOVE_MODE_OFF,
    "Auto Monster": MOVE_MODE_AUTO_MONSTER,
    "Random Move": MOVE_MODE_RANDOM,
}

MOVE_MODE_HINTS = {
    "Off": "Stay in place — only switch items",
    "Auto Monster": "Auto-walk to nearest monster (WASD) · avoids portals · S/S+A/S+D/W recovery",
    "Random Move": "Patrol randomly around starting area (WASD)",
}


class AutoFarmLDApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title("SAE Farm — Auto Farm Studio")
        self.geometry("1220x790")
        self.minsize(1040, 680)
        self.configure(fg_color=BG_APP)
        self._logo_ctk_image: Optional[ctk.CTkImage] = None
        self._window_icon_photo = None
        self._apply_window_icon()

        self.controller = LDController()
        self.instances: List[LDInstance] = []
        self.selected_index: int = 0
        self.selected_indices: Set[int] = set()
        self._closing: bool = False
        self._rendered_order: Optional[List[int]] = None
        self._refresh_lock = threading.Lock()
        self._refresh_state_lock = threading.Lock()
        self._refresh_pending: bool = False
        self._refresh_pending_silent: bool = True
        self._settings_dialog: Optional[ADBSettingsDialog] = None
        self._opening_instances: Set[int] = set()
        self._open_game_stops: Dict[int, threading.Event] = {}
        self._card_farm_labels: Dict[int, ctk.CTkLabel] = {}
        self._row_widgets: Dict[int, dict] = {}
        self._preset_buttons: Dict[str, ctk.CTkButton] = {}
        self._active_preset: str = "Balanced"
        self._current_mode: str = MODE_FISHING
        self._switch_speed_buttons: Dict[str, ctk.CTkButton] = {}
        self._active_switch_speed: str = "Normal"
        self._slot_buttons: Dict[str, ctk.CTkButton] = {}
        self._slot_enabled: Dict[str, bool] = {s: s != "2" for s in HOTBAR_SLOTS}
        self._active_move_mode_label: str = "Off"
        self._move_wait_by_mode: Dict[str, str] = {
            "Auto Monster": "0.4",
            "Random Move": "3.0",
        }

        self.server_hopper = ServerHopper(
            controller=self.controller,
            on_log=self.log_message,
        )

        self.fishing_manager = MultiFishingManager(
            controller=self.controller,
            on_log=self.log_message,
            on_state_change=self._on_bot_state_change,
        )

        self._build_ui()
        self.bind("<Button-1>", self._clear_entry_focus, add="+")
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.log_message("[OK] System initialized. Modes: Fishing / Switch Hit.")
        self.refresh_instances_async()
        self.after(3000, self._auto_refresh_tick)

    # ==================== UI CONSTRUCTION ====================
    def _build_ui(self):
        self.grid_columnconfigure(0, weight=0, minsize=356)
        self.grid_columnconfigure(1, weight=0)  # vertical hairline divider
        self.grid_columnconfigure(2, weight=1)
        self.grid_rowconfigure(0, weight=0)     # top header
        self.grid_rowconfigure(1, weight=0)     # horizontal hairline divider
        self.grid_rowconfigure(2, weight=1)     # main content
        self.grid_rowconfigure(3, weight=0)     # status bar divider
        self.grid_rowconfigure(4, weight=0)     # bottom status bar

        self._build_header()
        make_divider(self, vertical=False).grid(
            row=1, column=0, columnspan=3, sticky="ew"
        )
        self._build_sidebar()
        make_divider(self, vertical=True).grid(row=2, column=1, sticky="ns")
        self._build_workspace()
        make_divider(self, vertical=False).grid(
            row=3, column=0, columnspan=3, sticky="ew"
        )
        self._build_status_bar()

    def _build_header(self):
        top_bar = ctk.CTkFrame(
            self,
            height=58,
            corner_radius=0,
            fg_color=BG_SIDEBAR,
        )
        top_bar.grid(row=0, column=0, columnspan=3, sticky="ew")
        top_bar.grid_propagate(False)
        top_bar.grid_columnconfigure(1, weight=1)
        top_bar.grid_rowconfigure(0, weight=1)

        # Left: Brand identity
        brand = ctk.CTkFrame(top_bar, fg_color="transparent")
        brand.grid(row=0, column=0, padx=(18, 12), sticky="w")

        logo_png = resource_path(os.path.join("assets", "logo.png"))
        if os.path.isfile(logo_png):
            with Image.open(logo_png) as raw_logo:
                pil_logo = raw_logo.copy()
            self._logo_ctk_image = ctk.CTkImage(
                light_image=pil_logo, dark_image=pil_logo, size=(30, 30)
            )
            ctk.CTkLabel(brand, image=self._logo_ctk_image, text="").grid(
                row=0, column=0, padx=(0, 10)
            )

        title_stack = ctk.CTkFrame(brand, fg_color="transparent")
        title_stack.grid(row=0, column=1, sticky="w")

        ctk.CTkLabel(
            title_stack,
            text="SAE Farm",
            font=font(15, "bold"),
            text_color=TEXT_PRIMARY,
            height=18,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            title_stack,
            text="Multi-Instance Automation",
            font=font(10),
            text_color=TEXT_MUTED,
            height=13,
        ).grid(row=1, column=0, sticky="w")

        # Farm mode selector: Fishing / Switch Hit
        self.mode_selector = ctk.CTkSegmentedButton(
            brand,
            values=list(FARM_MODES.keys()),
            command=self._on_mode_change,
            height=30,
            corner_radius=8,
            font=font(11, "bold"),
            fg_color=BG_ELEVATED,
            selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_ELEVATED,
            unselected_hover_color=BTN_SEC_HOVER,
            text_color=TEXT_PRIMARY,
        )
        self.mode_selector.set(MODE_FISHING)
        self.mode_selector.grid(row=0, column=2, padx=(16, 0), sticky="w")

        # Right: Telemetry & utility controls
        controls = ctk.CTkFrame(top_bar, fg_color="transparent")
        controls.grid(row=0, column=2, padx=(12, 18), sticky="e")

        self.running_count_label = ctk.CTkLabel(
            controls,
            text="●  0 Farming",
            fg_color=BG_ELEVATED,
            text_color=TEXT_SECONDARY,
            corner_radius=12,
            padx=11,
            pady=4,
            font=font(11, "bold"),
        )
        self.running_count_label.grid(row=0, column=0, padx=(0, 8))

        self.header_catches_label = ctk.CTkLabel(
            controls,
            text="0 Catches",
            fg_color=BG_ELEVATED,
            text_color=TEXT_SECONDARY,
            corner_radius=12,
            padx=11,
            pady=4,
            font=font(11, "bold"),
        )
        self.header_catches_label.grid(row=0, column=1, padx=(0, 12))

        make_divider(controls, vertical=True).grid(
            row=0, column=2, sticky="ns", pady=8, padx=(0, 12)
        )

        self.auto_refresh_var = ctk.BooleanVar(value=True)
        self.auto_refresh_btn = ctk.CTkButton(
            controls,
            text="●  Auto 3s: ON",
            width=116,
            height=32,
            corner_radius=8,
            fg_color=ACCENT_TINT,
            hover_color=BTN_SEC_HOVER,
            border_width=1,
            border_color=ACCENT_BORDER,
            text_color=ACCENT_TEXT,
            font=font(11, "bold"),
            command=self._toggle_auto_refresh,
        )
        self.auto_refresh_btn.grid(row=0, column=3, padx=(0, 8))

        self.rescan_btn = ctk.CTkButton(
            controls,
            text="↻  Refresh",
            width=90,
            height=32,
            corner_radius=8,
            fg_color="transparent",
            hover_color=BTN_GHOST_HOVER,
            border_width=1,
            border_color=BORDER_DEFAULT,
            text_color=TEXT_PRIMARY,
            font=font(11, "bold"),
            command=self.refresh_instances_async,
        )
        self.rescan_btn.grid(row=0, column=4, padx=(0, 8))

        self.settings_btn = ctk.CTkButton(
            controls,
            text="⚙  ADB & Diagnostics",
            width=148,
            height=32,
            corner_radius=8,
            fg_color=BTN_SEC_BG,
            hover_color=BTN_SEC_HOVER,
            border_width=1,
            border_color=BORDER_DEFAULT,
            text_color=TEXT_PRIMARY,
            font=font(11, "bold"),
            command=self.open_settings_dialog,
        )
        self.settings_btn.grid(row=0, column=5)

    def _build_sidebar(self):
        sidebar = ctk.CTkFrame(
            self,
            width=356,
            corner_radius=0,
            fg_color=BG_SIDEBAR,
        )
        sidebar.grid(row=2, column=0, sticky="nsew")
        sidebar.grid_propagate(False)
        sidebar.grid_columnconfigure(0, weight=1)
        sidebar.grid_rowconfigure(3, weight=1)

        # Sidebar header
        sb_header = ctk.CTkFrame(sidebar, fg_color="transparent")
        sb_header.grid(row=0, column=0, sticky="ew", padx=14, pady=(14, 6))
        sb_header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            sb_header,
            text="EMULATOR FLEET",
            font=font(11, "bold"),
            text_color=TEXT_MUTED,
        ).grid(row=0, column=0, sticky="w")

        self.inst_count_label = ctk.CTkLabel(
            sb_header,
            text="0 total",
            fg_color=BG_ELEVATED,
            text_color=TEXT_SECONDARY,
            corner_radius=6,
            padx=8,
            pady=2,
            font=font(10, "bold"),
        )
        self.inst_count_label.grid(row=0, column=1, sticky="e")

        # Fleet summary strip
        self.fleet_summary_label = ctk.CTkLabel(
            sidebar,
            text="0 Ready  ·  0 Farming  ·  0 Offline",
            font=font(10),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self.fleet_summary_label.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 8))

        # Compact multi-select toolbar
        sel_bar = ctk.CTkFrame(sidebar, fg_color="transparent")
        sel_bar.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 8))
        sel_bar.grid_columnconfigure((0, 1, 2), weight=1)

        for col, (label, cmd) in enumerate(
            [
                ("Select All", self._select_all_instances),
                ("Ready Only", self._select_ready_instances),
                ("Clear", self._clear_instance_selection),
            ]
        ):
            pad_l = 0 if col == 0 else 3
            pad_r = 0 if col == 2 else 3
            ctk.CTkButton(
                sel_bar,
                text=label,
                height=26,
                corner_radius=7,
                fg_color=BG_ELEVATED,
                hover_color=BTN_SEC_HOVER,
                border_width=1,
                border_color=BORDER_SUBTLE,
                text_color=TEXT_SECONDARY,
                font=font(10, "bold"),
                command=cmd,
            ).grid(row=0, column=col, padx=(pad_l, pad_r), sticky="ew")

        # Scrollable compact instance list
        self.instances_scroll = ctk.CTkScrollableFrame(
            sidebar,
            corner_radius=0,
            fg_color="transparent",
            scrollbar_button_color=BTN_SEC_BG,
            scrollbar_button_hover_color=BTN_SEC_HOVER,
        )
        self.instances_scroll.grid(row=3, column=0, sticky="nsew", padx=(8, 4), pady=0)
        self.instances_scroll.grid_columnconfigure(0, weight=1)

        # Sidebar footer: Fleet batch controls
        make_divider(sidebar, vertical=False).grid(row=4, column=0, sticky="ew")

        fleet_bar = ctk.CTkFrame(sidebar, fg_color=BG_SIDEBAR, corner_radius=0)
        fleet_bar.grid(row=5, column=0, sticky="ew", padx=14, pady=12)
        fleet_bar.grid_columnconfigure(0, weight=3)
        fleet_bar.grid_columnconfigure(1, weight=2)

        self.start_all_btn = ctk.CTkButton(
            fleet_bar,
            text="▶  Start All Ready",
            height=36,
            corner_radius=8,
            fg_color=BTN_SEC_BG,
            hover_color=BTN_SEC_HOVER,
            border_width=1,
            border_color=BORDER_DEFAULT,
            text_color=TEXT_PRIMARY,
            font=font(12, "bold"),
            command=self._start_all_fishing,
        )
        self.start_all_btn.grid(row=0, column=0, padx=(0, 6), sticky="ew")

        self.stop_all_btn = ctk.CTkButton(
            fleet_bar,
            text="■  Stop All (0)",
            height=36,
            corner_radius=8,
            fg_color=BG_ELEVATED,
            hover_color=DANGER_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_MUTED,
            font=font(12, "bold"),
            state="disabled",
            command=self._stop_all_fishing,
        )
        self.stop_all_btn.grid(row=0, column=1, padx=(6, 0), sticky="ew")

    def _build_workspace(self):
        workspace = ctk.CTkFrame(self, fg_color=BG_APP, corner_radius=0)
        workspace.grid(row=2, column=2, sticky="nsew", padx=18, pady=16)
        workspace.grid_columnconfigure(0, weight=1)
        workspace.grid_rowconfigure(2, weight=1)

        # ==================== 1. TARGET CONTROL HERO CARD ====================
        hero_card = ctk.CTkFrame(
            workspace,
            corner_radius=12,
            fg_color=BG_SURFACE,
            border_width=1,
            border_color=BORDER_SUBTLE,
        )
        hero_card.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        hero_card.grid_columnconfigure(0, weight=1)

        hero_top = ctk.CTkFrame(hero_card, fg_color="transparent")
        hero_top.grid(row=0, column=0, sticky="ew", padx=18, pady=(16, 14))
        hero_top.grid_columnconfigure(0, weight=1)

        # Left: Target title + live status pill
        target_col = ctk.CTkFrame(hero_top, fg_color="transparent")
        target_col.grid(row=0, column=0, sticky="w")

        kicker_row = ctk.CTkFrame(target_col, fg_color="transparent")
        kicker_row.grid(row=0, column=0, sticky="w")

        self.target_kicker_label = ctk.CTkLabel(
            kicker_row,
            text="SELECTED INSTANCES",
            font=font(10, "bold"),
            text_color=TEXT_MUTED,
        )
        self.target_kicker_label.grid(row=0, column=0, sticky="w")

        self.bot_state_label = ctk.CTkLabel(
            kicker_row,
            text="●  IDLE",
            fg_color=BG_ELEVATED,
            text_color=TEXT_SECONDARY,
            corner_radius=10,
            padx=9,
            pady=2,
            font=font(10, "bold"),
        )
        self.bot_state_label.grid(row=0, column=1, padx=(10, 0), sticky="w")

        self.target_label = ctk.CTkLabel(
            target_col,
            text="No instances selected",
            font=font(20, "bold"),
            text_color=TEXT_PRIMARY,
        )
        self.target_label.grid(row=1, column=0, sticky="w", pady=(5, 0))

        # Right: 3-card KPI strip
        kpi_row = ctk.CTkFrame(hero_top, fg_color="transparent")
        kpi_row.grid(row=0, column=1, sticky="e", padx=(14, 0))
        self._kpi_titles: Dict[str, ctk.CTkLabel] = {}

        def _make_kpi(col: int, title: str, initial: str, val_color: str, pad_r: int = 8) -> ctk.CTkLabel:
            box = ctk.CTkFrame(
                kpi_row,
                corner_radius=10,
                fg_color=BG_INPUT,
                border_width=1,
                border_color=BORDER_SUBTLE,
            )
            box.grid(row=0, column=col, padx=(0, pad_r))
            title_lbl = ctk.CTkLabel(
                box,
                text=title,
                font=font(9, "bold"),
                text_color=TEXT_MUTED,
            )
            title_lbl.grid(row=0, column=0, padx=14, pady=(7, 0), sticky="w")
            self._kpi_titles[title] = title_lbl
            val_lbl = ctk.CTkLabel(
                box,
                text=initial,
                font=font(18, "bold"),
                text_color=val_color,
            )
            val_lbl.grid(row=1, column=0, padx=14, pady=(0, 7), sticky="w")
            return val_lbl

        self.active_bots_val = _make_kpi(0, "ACTIVE BOTS", "0/0", INFO_TEXT)
        self.inst_catches_val = _make_kpi(1, "SELECTED", "0", TEXT_PRIMARY)
        self.total_catches_val = _make_kpi(2, "TOTAL CATCHES", "0", ACCENT_TEXT, pad_r=0)

        # Hairline divider inside hero card
        make_divider(hero_card, vertical=False).grid(row=1, column=0, sticky="ew")

        # Primary action row
        btn_row = ctk.CTkFrame(hero_card, fg_color="transparent")
        btn_row.grid(row=2, column=0, sticky="ew", padx=18, pady=12)
        btn_row.grid_columnconfigure(0, weight=3)
        btn_row.grid_columnconfigure(1, weight=2)
        btn_row.grid_columnconfigure(2, weight=2)

        self.start_fish_btn = ctk.CTkButton(
            btn_row,
            text="▶   Start Selected (0)",
            height=40,
            corner_radius=8,
            fg_color=BG_ELEVATED,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_MUTED,
            font=font(13, "bold"),
            state="disabled",
            command=self._start_selected_fishing,
        )
        self.start_fish_btn.grid(row=0, column=0, padx=(0, 6), sticky="ew")

        self.stop_fish_btn = ctk.CTkButton(
            btn_row,
            text="■   Stop Selected (0)",
            height=40,
            corner_radius=8,
            fg_color=BG_ELEVATED,
            hover_color=DANGER_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_MUTED,
            font=font(13, "bold"),
            state="disabled",
            command=self._stop_selected_fishing,
        )
        self.stop_fish_btn.grid(row=0, column=1, padx=6, sticky="ew")

        self.open_selected_btn = ctk.CTkButton(
            btn_row,
            text="Open Game (0)",
            height=40,
            corner_radius=8,
            fg_color=BG_ELEVATED,
            hover_color=INFO_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_MUTED,
            font=font(12, "bold"),
            state="disabled",
            command=self._open_game_selected,
        )
        self.open_selected_btn.grid(row=0, column=2, padx=(6, 0), sticky="ew")

        # ==================== 2. MACRO CONFIGURATION CARD ====================
        cfg_box = ctk.CTkFrame(
            workspace,
            corner_radius=12,
            fg_color=BG_SURFACE,
            border_width=1,
            border_color=BORDER_SUBTLE,
        )
        cfg_box.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        cfg_box.grid_columnconfigure(0, weight=1)
        self.fishing_cfg_box = cfg_box

        cfg_header = ctk.CTkFrame(cfg_box, fg_color="transparent")
        cfg_header.grid(row=0, column=0, sticky="ew", padx=18, pady=(11, 10))
        cfg_header.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            cfg_header,
            text="MACRO CONFIGURATION",
            font=font(11, "bold"),
            text_color=TEXT_MUTED,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            cfg_header,
            text="Hold Cast  →  Detect Bar  →  Rapid Burst  →  Cooldown",
            font=font(10),
            text_color=TEXT_MUTED,
        ).grid(row=0, column=1, padx=(14, 0), sticky="w")

        # Quick profile presets
        preset_wrap = ctk.CTkFrame(cfg_header, fg_color="transparent")
        preset_wrap.grid(row=0, column=2, sticky="e")

        ctk.CTkLabel(
            preset_wrap,
            text="Preset:",
            font=font(10, "bold"),
            text_color=TEXT_MUTED,
        ).grid(row=0, column=0, padx=(0, 6))

        for col_idx, preset_name in enumerate(("Fast", "Balanced", "Safe")):
            is_def = preset_name == self._active_preset
            p_btn = ctk.CTkButton(
                preset_wrap,
                text=preset_name,
                width=64,
                height=24,
                corner_radius=6,
                fg_color=ACCENT_TINT if is_def else BG_ELEVATED,
                hover_color=BTN_SEC_HOVER,
                border_width=1,
                border_color=ACCENT_BORDER if is_def else BORDER_SUBTLE,
                text_color=ACCENT_TEXT if is_def else TEXT_SECONDARY,
                font=font(10, "bold"),
                command=lambda name=preset_name: self._apply_macro_preset(name),
            )
            p_btn.grid(row=0, column=col_idx + 1, padx=(0 if col_idx == 0 else 4, 0))
            self._preset_buttons[preset_name] = p_btn

        make_divider(cfg_box, vertical=False).grid(row=1, column=0, sticky="ew")

        # Clean 2-column form grid
        grid_wrap = ctk.CTkFrame(cfg_box, fg_color="transparent")
        grid_wrap.grid(row=2, column=0, sticky="ew", padx=18, pady=10)
        grid_wrap.grid_columnconfigure(0, weight=1)
        grid_wrap.grid_columnconfigure(1, weight=0)
        grid_wrap.grid_columnconfigure(2, weight=1)

        make_divider(grid_wrap, vertical=True).grid(
            row=0, column=1, rowspan=3, sticky="ns", padx=18, pady=4
        )

        def _make_field(
            r: int, c: int, title: str, subtitle: str
        ) -> ctk.CTkFrame:
            cell = ctk.CTkFrame(grid_wrap, fg_color="transparent")
            cell.grid(row=r, column=c, sticky="ew", pady=6)
            cell.grid_columnconfigure(0, weight=1)

            ctk.CTkLabel(
                cell,
                text=title,
                height=18,
                font=font(12, "bold"),
                text_color=TEXT_PRIMARY,
            ).grid(row=0, column=0, sticky="w")

            ctk.CTkLabel(
                cell,
                text=subtitle,
                height=14,
                font=font(10),
                text_color=TEXT_MUTED,
            ).grid(row=1, column=0, sticky="w", pady=(1, 0))

            ctrl = ctk.CTkFrame(cell, fg_color="transparent")
            ctrl.grid(row=0, column=1, rowspan=2, sticky="e", padx=(10, 0))
            return ctrl

        vcmd_float = (
            self.register(lambda s: s == "" or bool(re.fullmatch(r"\d*\.?\d*", s))),
            "%P",
        )
        vcmd_int = (
            self.register(lambda s: s == "" or s.isdigit()),
            "%P",
        )

        def _make_entry(
            parent, default: str, width: int = 68, kind: str = "float"
        ) -> ctk.CTkEntry:
            vcmd = vcmd_int if kind == "int" else vcmd_float
            entry = ctk.CTkEntry(
                parent,
                width=width,
                height=30,
                corner_radius=7,
                fg_color=BG_INPUT,
                border_width=1,
                border_color=BORDER_DEFAULT,
                text_color=TEXT_PRIMARY,
                font=font(12, "bold"),
                justify="center",
                validate="key",
                validatecommand=vcmd,
            )
            entry.insert(0, default)
            entry.bind(
                "<Key>",
                lambda _e, ent=entry: ent.configure(border_color=BORDER_DEFAULT),
            )
            return entry

        # (0, 0) Cast Hold Duration
        c_hold = _make_field(0, 0, "Cast Hold Duration", "Seconds to hold cast button")
        self.hold_sec_entry = _make_entry(c_hold, "1.2", width=56, kind="float")
        self.hold_sec_entry.grid(row=0, column=0, padx=(0, 4))

        ctk.CTkButton(
            c_hold,
            text="1s",
            width=32,
            height=28,
            corner_radius=6,
            fg_color=BTN_SEC_BG,
            hover_color=BTN_SEC_HOVER,
            border_width=1,
            border_color=BORDER_DEFAULT,
            text_color=TEXT_SECONDARY,
            font=font(10, "bold"),
            command=lambda: self._set_entry(self.hold_sec_entry, "1.0"),
        ).grid(row=0, column=1, padx=2)

        ctk.CTkButton(
            c_hold,
            text="10s",
            width=36,
            height=28,
            corner_radius=6,
            fg_color=BTN_SEC_BG,
            hover_color=BTN_SEC_HOVER,
            border_width=1,
            border_color=BORDER_DEFAULT,
            text_color=TEXT_SECONDARY,
            font=font(10, "bold"),
            command=lambda: self._set_entry(self.hold_sec_entry, "10.0"),
        ).grid(row=0, column=2, padx=(2, 0))

        # (0, 2) Max Bite Wait
        c_wait = _make_field(0, 2, "Max Bite Wait", "Timeout for 'Click Fast!' bar")
        self.wait_sec_entry = _make_entry(c_wait, "15.0", kind="float")
        self.wait_sec_entry.grid(row=0, column=0)
        ctk.CTkLabel(
            c_wait, text="s", font=font(11), text_color=TEXT_MUTED, width=18
        ).grid(row=0, column=1, padx=(4, 0))

        # (1, 0) Clicks per Burst
        c_clicks = _make_field(1, 0, "Clicks per Burst", "Rapid taps sent per detection")
        self.click_count_entry = _make_entry(c_clicks, "15", kind="int")
        self.click_count_entry.grid(row=0, column=0)
        ctk.CTkLabel(
            c_clicks, text="x", font=font(11), text_color=TEXT_MUTED, width=18
        ).grid(row=0, column=1, padx=(4, 0))

        # (1, 2) Click Interval
        c_int = _make_field(1, 2, "Click Interval", "Delay between taps in a burst")
        self.click_interval_entry = _make_entry(c_int, "80", kind="int")
        self.click_interval_entry.grid(row=0, column=0)
        ctk.CTkLabel(
            c_int, text="ms", font=font(11), text_color=TEXT_MUTED, width=18
        ).grid(row=0, column=1, padx=(4, 0))

        # (2, 0) Tap Coordinates
        c_xy = _make_field(2, 0, "Tap Coordinates", "Screen X / Y for cast & reel")
        self.cast_x_entry = _make_entry(c_xy, "800", width=58, kind="int")
        self.cast_x_entry.grid(row=0, column=0)
        ctk.CTkLabel(
            c_xy, text="×", font=font(11), text_color=TEXT_MUTED, width=14
        ).grid(row=0, column=1)
        self.cast_y_entry = _make_entry(c_xy, "450", width=58, kind="int")
        self.cast_y_entry.grid(row=0, column=2)

        # (2, 2) Loop Cooldown
        c_cd = _make_field(2, 2, "Loop Cooldown", "Pause before casting next line")
        self.cooldown_entry = _make_entry(c_cd, "3.0", kind="float")
        self.cooldown_entry.grid(row=0, column=0)
        ctk.CTkLabel(
            c_cd, text="s", font=font(11), text_color=TEXT_MUTED, width=18
        ).grid(row=0, column=1, padx=(4, 0))

        make_divider(cfg_box, vertical=False).grid(row=3, column=0, sticky="ew")

        # Multi-Burst Toggle Row
        burst_row = ctk.CTkFrame(cfg_box, fg_color="transparent")
        burst_row.grid(row=4, column=0, sticky="ew", padx=18, pady=10)
        burst_row.grid_columnconfigure(0, weight=1)

        burst_text = ctk.CTkFrame(burst_row, fg_color="transparent")
        burst_text.grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            burst_text,
            text="Multi-Burst Mode",
            font=font(12, "bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            burst_text,
            text="Continue sending click bursts while the 'Click Fast!' bar stays visible",
            font=font(10),
            text_color=TEXT_MUTED,
        ).grid(row=0, column=1, padx=(10, 0), sticky="w")

        self.keep_clicking_var = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(
            burst_row,
            text="",
            width=40,
            switch_width=38,
            switch_height=20,
            variable=self.keep_clicking_var,
            progress_color=ACCENT,
            button_color=TEXT_PRIMARY,
            fg_color=BTN_SEC_BG,
        ).grid(row=0, column=1, sticky="e")

        # ==================== 2b. SWITCH HIT CONFIGURATION CARD ====================
        self._build_switch_hit_card(workspace)

        # ==================== 3. ACTIVITY LOG CONSOLE ====================
        log_frame = ctk.CTkFrame(
            workspace,
            corner_radius=12,
            fg_color=BG_SURFACE,
            border_width=1,
            border_color=BORDER_SUBTLE,
        )
        log_frame.grid(row=2, column=0, sticky="nsew")
        log_frame.grid_columnconfigure(0, weight=1)
        log_frame.grid_rowconfigure(1, weight=1)

        log_header = ctk.CTkFrame(log_frame, fg_color="transparent")
        log_header.grid(row=0, column=0, sticky="ew", padx=16, pady=(10, 6))
        log_header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            log_header,
            text="ACTIVITY LOG",
            font=font(11, "bold"),
            text_color=TEXT_MUTED,
        ).grid(row=0, column=0, sticky="w")

        log_actions = ctk.CTkFrame(log_header, fg_color="transparent")
        log_actions.grid(row=0, column=1, sticky="e")

        ctk.CTkButton(
            log_actions,
            text="Copy",
            width=58,
            height=24,
            corner_radius=6,
            fg_color="transparent",
            hover_color=BTN_GHOST_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            font=font(10, "bold"),
            command=self._copy_log,
        ).grid(row=0, column=0, padx=(0, 6))

        ctk.CTkButton(
            log_actions,
            text="Clear",
            width=58,
            height=24,
            corner_radius=6,
            fg_color="transparent",
            hover_color=BTN_GHOST_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            font=font(10, "bold"),
            command=self._clear_log,
        ).grid(row=0, column=1)

        self.log_box = ctk.CTkTextbox(
            log_frame,
            height=120,
            corner_radius=8,
            font=mono_font(11),
            fg_color=BG_INPUT,
            text_color="#CBD5E1",
            border_width=1,
            border_color=BORDER_SUBTLE,
            state="disabled",
        )
        self.log_box.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))

        # Configure color-coded log tags on underlying tk.Text
        try:
            tb = self.log_box._textbox
            tb.tag_config("ts", foreground=TEXT_MUTED)
            tb.tag_config("ok", foreground=ACCENT_TEXT)
            tb.tag_config("warn", foreground=WARN_TEXT)
            tb.tag_config("err", foreground=DANGER_TEXT)
            tb.tag_config("info", foreground=INFO_TEXT)
            tb.tag_config("body", foreground="#CBD5E1")
        except Exception:
            pass

    def _build_switch_hit_card(self, workspace):
        box = ctk.CTkFrame(
            workspace,
            corner_radius=12,
            fg_color=BG_SURFACE,
            border_width=1,
            border_color=BORDER_SUBTLE,
        )
        box.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        box.grid_columnconfigure(0, weight=1)
        self.switch_cfg_box = box

        # Header: title + flow + speed presets
        header = ctk.CTkFrame(box, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=18, pady=(11, 10))
        header.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            header,
            text="SWITCH HIT CONFIGURATION",
            font=font(11, "bold"),
            text_color=TEXT_MUTED,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            header,
            text="Loop hotbar slots  →  1 to 0  →  Repeat",
            font=font(10),
            text_color=TEXT_MUTED,
        ).grid(row=0, column=1, padx=(14, 0), sticky="w")

        speed_wrap = ctk.CTkFrame(header, fg_color="transparent")
        speed_wrap.grid(row=0, column=2, sticky="e")
        ctk.CTkLabel(
            speed_wrap, text="Speed:", font=font(10, "bold"), text_color=TEXT_MUTED
        ).grid(row=0, column=0, padx=(0, 6))
        for col_idx, name in enumerate(SWITCH_SPEED_PRESETS):
            active = name == self._active_switch_speed
            btn = ctk.CTkButton(
                speed_wrap,
                text=name,
                width=64,
                height=24,
                corner_radius=6,
                fg_color=ACCENT_TINT if active else BG_ELEVATED,
                hover_color=BTN_SEC_HOVER,
                border_width=1,
                border_color=ACCENT_BORDER if active else BORDER_SUBTLE,
                text_color=ACCENT_TEXT if active else TEXT_SECONDARY,
                font=font(10, "bold"),
                command=lambda n=name: self._apply_switch_speed(n),
            )
            btn.grid(row=0, column=col_idx + 1, padx=(0 if col_idx == 0 else 4, 0))
            self._switch_speed_buttons[name] = btn

        make_divider(box, vertical=False).grid(row=1, column=0, sticky="ew")

        # Hotbar slot toggles (1 2 3 4 5 6 7 8 9 0)
        slot_row = ctk.CTkFrame(box, fg_color="transparent")
        slot_row.grid(row=2, column=0, sticky="ew", padx=18, pady=(12, 6))
        slot_row.grid_columnconfigure(0, weight=1)

        slot_text = ctk.CTkFrame(slot_row, fg_color="transparent")
        slot_text.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            slot_text, text="Loop Slots", height=18, font=font(12, "bold"), text_color=TEXT_PRIMARY
        ).grid(row=0, column=0, sticky="w")
        self.slot_summary_label = ctk.CTkLabel(
            slot_text, text="", height=14, font=font(10), text_color=TEXT_MUTED
        )
        self.slot_summary_label.grid(row=1, column=0, sticky="w", pady=(1, 0))

        slot_btns = ctk.CTkFrame(slot_row, fg_color="transparent")
        slot_btns.grid(row=0, column=1, rowspan=2, sticky="e", padx=(10, 0))
        for i, slot in enumerate(HOTBAR_SLOTS):
            btn = ctk.CTkButton(
                slot_btns,
                text=slot,
                width=34,
                height=32,
                corner_radius=7,
                border_width=1,
                hover_color=BTN_SEC_HOVER,
                font=font(13, "bold"),
                command=lambda s=slot: self._toggle_slot(s),
            )
            btn.grid(row=0, column=i, padx=(0 if i == 0 else 4, 0))
            self._slot_buttons[slot] = btn
        self._refresh_slot_buttons()

        # Form grid
        grid_wrap = ctk.CTkFrame(box, fg_color="transparent")
        grid_wrap.grid(row=3, column=0, sticky="ew", padx=18, pady=(4, 10))
        grid_wrap.grid_columnconfigure(0, weight=1)
        grid_wrap.grid_columnconfigure(1, weight=0)
        grid_wrap.grid_columnconfigure(2, weight=1)
        make_divider(grid_wrap, vertical=True).grid(
            row=0, column=1, rowspan=2, sticky="ns", padx=18, pady=4
        )

        def _field(r: int, c: int, title: str, subtitle: str) -> ctk.CTkFrame:
            cell = ctk.CTkFrame(grid_wrap, fg_color="transparent")
            cell.grid(row=r, column=c, sticky="ew", pady=6)
            cell.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                cell, text=title, height=18, font=font(12, "bold"), text_color=TEXT_PRIMARY
            ).grid(row=0, column=0, sticky="w")
            ctk.CTkLabel(
                cell, text=subtitle, height=14, font=font(10), text_color=TEXT_MUTED
            ).grid(row=1, column=0, sticky="w", pady=(1, 0))
            ctrl = ctk.CTkFrame(cell, fg_color="transparent")
            ctrl.grid(row=0, column=1, rowspan=2, sticky="e", padx=(10, 0))
            return ctrl

        vcmd_int = (self.register(lambda s: s == "" or s.isdigit()), "%P")
        vcmd_float = (
            self.register(lambda s: s == "" or bool(re.fullmatch(r"\d*\.?\d*", s))),
            "%P",
        )

        def _entry(
            parent, default: str, width: int = 68, kind: str = "int"
        ) -> ctk.CTkEntry:
            ent = ctk.CTkEntry(
                parent,
                width=width,
                height=30,
                corner_radius=7,
                fg_color=BG_INPUT,
                border_width=1,
                border_color=BORDER_DEFAULT,
                text_color=TEXT_PRIMARY,
                font=font(12, "bold"),
                justify="center",
                validate="key",
                validatecommand=vcmd_float if kind == "float" else vcmd_int,
            )
            ent.insert(0, default)
            ent.bind("<Key>", lambda _e, e=ent: e.configure(border_color=BORDER_DEFAULT))
            return ent

        # (0,0) Switch delay
        c_delay = _field(0, 0, "Switch Delay", "Wait between each slot (lower = faster)")
        self.switch_delay_entry = _entry(
            c_delay, SWITCH_SPEED_PRESETS[self._active_switch_speed]
        )
        self.switch_delay_entry.grid(row=0, column=0)
        self.switch_delay_entry.bind("<KeyRelease>", lambda _e: self._mark_custom_speed(), add="+")
        ctk.CTkLabel(
            c_delay, text="ms", font=font(11), text_color=TEXT_MUTED, width=18
        ).grid(row=0, column=1, padx=(4, 0))

        # (0,2) Auto-detect hotbar
        c_auto = _field(0, 2, "Auto-Detect Hotbar", "Auto-find slots on any resolution & count")
        self.auto_hotbar_var = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(
            c_auto,
            text="",
            width=40,
            switch_width=38,
            switch_height=20,
            variable=self.auto_hotbar_var,
            progress_color=ACCENT,
            button_color=TEXT_PRIMARY,
            fg_color=BTN_SEC_BG,
        ).grid(row=0, column=0, sticky="e")

        # (1,0) Slot X range
        c_x = _field(1, 0, "Slot 1 / Slot 0 X", "Center X of first & last hotbar slot")
        self.slot1_x_entry = _entry(c_x, "362", width=58)
        self.slot1_x_entry.grid(row=0, column=0)
        ctk.CTkLabel(c_x, text="→", font=font(11), text_color=TEXT_MUTED, width=16).grid(
            row=0, column=1
        )
        self.slot0_x_entry = _entry(c_x, "1238", width=58)
        self.slot0_x_entry.grid(row=0, column=2)

        # (1,2) Hotbar Y
        c_y = _field(1, 2, "Hotbar Y", "Screen Y of the hotbar (1600×900 default)")
        self.hotbar_y_entry = _entry(c_y, "848")
        self.hotbar_y_entry.grid(row=0, column=0)
        ctk.CTkLabel(c_y, text="px", font=font(11), text_color=TEXT_MUTED, width=18).grid(
            row=0, column=1, padx=(4, 0)
        )

        make_divider(box, vertical=False).grid(row=4, column=0, sticky="ew")

        # Optional Auto Move footer row
        move_row = ctk.CTkFrame(box, fg_color="transparent")
        move_row.grid(row=5, column=0, sticky="ew", padx=18, pady=(10, 10))
        move_row.grid_columnconfigure(0, weight=1)

        move_top = ctk.CTkFrame(move_row, fg_color="transparent")
        move_top.grid(row=0, column=0, sticky="ew")
        move_top.grid_columnconfigure(0, weight=1)

        move_text = ctk.CTkFrame(move_top, fg_color="transparent")
        move_text.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            move_text,
            text="Auto Move",
            height=18,
            font=font(12, "bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w")
        self.move_hint_label = ctk.CTkLabel(
            move_text,
            text=MOVE_MODE_HINTS["Off"],
            height=14,
            font=font(10),
            text_color=TEXT_MUTED,
        )
        self.move_hint_label.grid(row=1, column=0, sticky="w", pady=(1, 0))

        self.move_mode_var = ctk.StringVar(value="Off")
        ctk.CTkSegmentedButton(
            move_top,
            values=list(MOVE_MODES.keys()),
            variable=self.move_mode_var,
            command=self._on_move_mode_change,
            height=28,
            corner_radius=7,
            font=font(10, "bold"),
            fg_color=BG_ELEVATED,
            selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_ELEVATED,
            unselected_hover_color=BTN_SEC_HOVER,
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=1, sticky="e", padx=(10, 0))

        # Sub-bar: Step, Wait, and Smart Camera (for Auto Monster)
        move_opts = ctk.CTkFrame(move_row, fg_color="transparent")
        move_opts.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        move_opts.grid_columnconfigure(7, weight=1)

        ctk.CTkLabel(
            move_opts, text="Step", font=font(10, "bold"), text_color=TEXT_MUTED
        ).grid(row=0, column=0, padx=(0, 5))
        self.move_step_entry = _entry(move_opts, "350", width=56)
        self.move_step_entry.grid(row=0, column=1)
        ctk.CTkLabel(
            move_opts, text="ms", font=font(10), text_color=TEXT_MUTED
        ).grid(row=0, column=2, padx=(4, 14))

        ctk.CTkLabel(
            move_opts, text="Wait", font=font(10, "bold"), text_color=TEXT_MUTED
        ).grid(row=0, column=3, padx=(0, 5))
        self.move_pause_entry = _entry(move_opts, "3.0", width=56, kind="float")
        self.move_pause_entry.grid(row=0, column=4)
        self.move_pause_entry.bind(
            "<KeyRelease>", lambda _e: self._remember_move_wait(), add="+"
        )
        ctk.CTkLabel(
            move_opts, text="s", font=font(10), text_color=TEXT_MUTED
        ).grid(row=0, column=5, padx=(4, 0))

        self.smart_cam_var = ctk.BooleanVar(value=True)
        self.smart_cam_checkbox = ctk.CTkCheckBox(
            move_opts,
            text="Smart Camera  (bird's-eye view + auto-rotate scan)",
            variable=self.smart_cam_var,
            checkbox_width=16,
            checkbox_height=16,
            corner_radius=4,
            border_width=1,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            border_color=BORDER_DEFAULT,
            checkmark_color="#FFFFFF",
            font=font(11, "bold"),
            text_color=TEXT_PRIMARY,
        )
        self.smart_cam_checkbox.grid(row=0, column=8, sticky="e")

        self._on_move_mode_change("Off", log=False)
        box.grid_remove()  # Hidden until Switch Hit mode is selected

    # ==================== FARM MODE ====================
    def _on_mode_change(self, mode: str):
        if mode not in FARM_MODES:
            return
        self._current_mode = mode
        if mode == MODE_SWITCH_HIT:
            self.fishing_cfg_box.grid_remove()
            self.switch_cfg_box.grid()
        else:
            self.switch_cfg_box.grid_remove()
            self.fishing_cfg_box.grid()
        self.log_message(f"[OK] Farm mode: {mode}. Start buttons now run {mode}.")
        self._sync_hero_controls()

    def _count_word(self) -> str:
        return "Cycles" if self._current_mode == MODE_SWITCH_HIT else "Catches"

    def _toggle_slot(self, slot: str):
        self._slot_enabled[slot] = not self._slot_enabled.get(slot, False)
        self._refresh_slot_buttons()

    def _refresh_slot_buttons(self):
        for slot, btn in self._slot_buttons.items():
            on = self._slot_enabled.get(slot, False)
            btn.configure(
                fg_color=ACCENT_TINT if on else BG_INPUT,
                border_color=ACCENT_BORDER if on else BORDER_SUBTLE,
                text_color=ACCENT_TEXT if on else TEXT_MUTED,
            )
        enabled = [s for s in HOTBAR_SLOTS if self._slot_enabled.get(s)]
        skipped = [s for s in HOTBAR_SLOTS if not self._slot_enabled.get(s)]
        if enabled:
            txt = f"Loop: {' › '.join(enabled)}"
            if skipped:
                txt += f"   ·   Skip: {', '.join(skipped)}"
        else:
            txt = "No slots selected — click numbers to enable"
        if hasattr(self, "slot_summary_label"):
            self.slot_summary_label.configure(
                text=txt, text_color=TEXT_MUTED if enabled else DANGER_TEXT
            )

    def _apply_switch_speed(self, name: str):
        val = SWITCH_SPEED_PRESETS.get(name)
        if val is None:
            return
        self._set_entry(self.switch_delay_entry, val)
        self._highlight_switch_speed(name)
        self.log_message(f"[OK] Switch Hit speed: {name} ({val} ms per switch).")

    def _highlight_switch_speed(self, name: Optional[str]):
        self._active_switch_speed = name or ""
        for n, btn in self._switch_speed_buttons.items():
            active = n == name
            btn.configure(
                fg_color=ACCENT_TINT if active else BG_ELEVATED,
                border_color=ACCENT_BORDER if active else BORDER_SUBTLE,
                text_color=ACCENT_TEXT if active else TEXT_SECONDARY,
            )

    def _mark_custom_speed(self):
        raw = self.switch_delay_entry.get().strip()
        match = next((n for n, v in SWITCH_SPEED_PRESETS.items() if v == raw), None)
        self._highlight_switch_speed(match)

    def _remember_move_wait(self):
        if self._active_move_mode_label in self._move_wait_by_mode:
            raw = self.move_pause_entry.get().strip()
            if raw:
                self._move_wait_by_mode[self._active_move_mode_label] = raw

    def _on_move_mode_change(self, mode_label: str, log: bool = True):
        if mode_label not in MOVE_MODES:
            return
        self._remember_move_wait()
        self._active_move_mode_label = mode_label
        self.move_hint_label.configure(text=MOVE_MODE_HINTS[mode_label])
        enabled = mode_label != "Off"
        if enabled and mode_label in self._move_wait_by_mode:
            self.move_pause_entry.configure(state="normal")
            self._set_entry(self.move_pause_entry, self._move_wait_by_mode[mode_label])
        st = "normal" if enabled else "disabled"
        tc = TEXT_PRIMARY if enabled else TEXT_MUTED
        for ent in (self.move_step_entry, self.move_pause_entry):
            ent.configure(state=st, text_color=tc)
        is_monster = mode_label == "Auto Monster"
        self.smart_cam_checkbox.configure(
            state="normal" if is_monster else "disabled",
            text_color=TEXT_PRIMARY if is_monster else TEXT_MUTED,
        )
        if log:
            extra = (
                f" (wait {self._move_wait_by_mode[mode_label]}s)"
                if mode_label in self._move_wait_by_mode
                else ""
            )
            self.log_message(f"[OK] Switch Hit Auto Move: {mode_label}{extra}.")

    def _build_status_bar(self):
        status_bar = ctk.CTkFrame(
            self,
            height=28,
            corner_radius=0,
            fg_color=BG_SIDEBAR,
        )
        status_bar.grid(row=4, column=0, columnspan=3, sticky="ew")
        status_bar.grid_propagate(False)
        status_bar.grid_columnconfigure(0, weight=1)
        status_bar.grid_rowconfigure(0, weight=1)

        self.status_install_label = ctk.CTkLabel(
            status_bar,
            text="LDPlayer: Detecting installation...",
            font=font(10),
            text_color=TEXT_MUTED,
        )
        self.status_install_label.grid(row=0, column=0, padx=18, sticky="w")

        self.status_fleet_label = ctk.CTkLabel(
            status_bar,
            text="Auto-refresh 3s  ·  Idle",
            font=font(10),
            text_color=TEXT_MUTED,
        )
        self.status_fleet_label.grid(row=0, column=1, padx=18, sticky="e")

    # ==================== HELPERS & DIALOG ====================
    def _apply_window_icon(self):
        ico_path = resource_path(os.path.join("assets", "logo.ico"))
        png_path = resource_path(os.path.join("assets", "logo.png"))
        try:
            if os.path.isfile(ico_path):
                self.iconbitmap(ico_path)
        except Exception:
            pass
        try:
            if os.path.isfile(png_path):
                with Image.open(png_path) as icon_img:
                    self._window_icon_photo = ImageTk.PhotoImage(icon_img)
                self.wm_iconphoto(True, self._window_icon_photo)
        except Exception:
            pass

    @staticmethod
    def _set_entry(entry: ctk.CTkEntry, text: str):
        entry.delete(0, "end")
        entry.insert(0, text)
        entry.configure(border_color=BORDER_DEFAULT)

    def apply_tap_coordinates(self, x: int, y: int):
        """Updates macro Tap X / Tap Y fields (e.g. from Diagnostics preview click)."""
        if self._current_mode == MODE_SWITCH_HIT:
            self._set_entry(self.hotbar_y_entry, str(max(0, y)))
            self.log_message(
                f"[OK] Applied picked Y={y} to Switch Hit 'Hotbar Y' (X {x} ignored — set Slot 1 / Slot 0 X manually)."
            )
            return
        self._set_entry(self.cast_x_entry, str(max(0, x)))
        self._set_entry(self.cast_y_entry, str(max(0, y)))
        self.log_message(f"[OK] Applied tap coordinates ({x}, {y}) to Macro Configuration.")

    def _apply_macro_preset(self, preset_name: str):
        cfg = MACRO_PRESETS.get(preset_name)
        if not cfg:
            return
        self._active_preset = preset_name
        self._set_entry(self.hold_sec_entry, cfg["hold"])
        self._set_entry(self.wait_sec_entry, cfg["wait"])
        self._set_entry(self.click_count_entry, cfg["clicks"])
        self._set_entry(self.click_interval_entry, cfg["interval"])
        self._set_entry(self.cooldown_entry, cfg["cooldown"])
        self.keep_clicking_var.set(cfg["multi_burst"])

        for name, btn in self._preset_buttons.items():
            active = name == preset_name
            btn.configure(
                fg_color=ACCENT_TINT if active else BG_ELEVATED,
                border_color=ACCENT_BORDER if active else BORDER_SUBTLE,
                text_color=ACCENT_TEXT if active else TEXT_SECONDARY,
            )
        self.log_message(f"[OK] Applied '{preset_name}' macro preset.")

    def _clear_entry_focus(self, event):
        """Removes focus from text inputs when clicking outside them so stray keypresses cannot edit fields."""
        try:
            widget = event.widget
            if widget is not None and widget.winfo_class() not in ("Entry", "Text"):
                self.focus_set()
        except Exception:
            pass

    @staticmethod
    def _bind_click(widget, callback):
        widget.bind("<Button-1>", lambda _e: callback())
        try:
            widget.configure(cursor="hand2")
        except Exception:
            pass

    def open_settings_dialog(self):
        if (
            self._settings_dialog is not None
            and self._settings_dialog.winfo_exists()
        ):
            self._settings_dialog.lift()
            self._settings_dialog.focus_force()
            self._settings_dialog.refresh_target_label()
            return

        self._settings_dialog = ADBSettingsDialog(
            parent=self,
            controller=self.controller,
            get_selected_index=lambda: self.selected_index,
            on_log=self.log_message,
            on_refresh_instances=lambda: self.refresh_instances_async(silent=True),
            on_install_changing=self._on_install_changing,
            on_apply_tap_coords=self.apply_tap_coordinates,
        )

    def _on_install_changing(self):
        if self.fishing_manager.any_running():
            self._stop_all_fishing()
        for ev in list(self._open_game_stops.values()):
            ev.set()
        self._rendered_order = None

    def _on_close(self):
        self._closing = True
        for ev in list(self._open_game_stops.values()):
            ev.set()
        self.fishing_manager.stop_all()
        self.destroy()

    def _safe_after(self, delay_ms: int, callback):
        if getattr(self, "_closing", False):
            return

        def _guarded():
            if getattr(self, "_closing", False):
                return
            try:
                if not self.winfo_exists():
                    return
            except Exception:
                return
            callback()

        try:
            self.after(delay_ms, _guarded)
        except Exception:
            pass

    def _clear_log(self):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def _copy_log(self):
        try:
            content = self.log_box.get("1.0", "end-1c")
            if not content.strip():
                return
            self.clipboard_clear()
            self.clipboard_append(content)
            self.log_message("[OK] Activity log copied to clipboard.")
        except Exception:
            pass

    @staticmethod
    def _classify_log_tag(msg: str) -> str:
        upper = msg.upper()
        if "[ERROR]" in upper or "ERROR:" in upper or "FAILED" in upper:
            return "err"
        if "[WARN]" in upper or "TIMEOUT" in upper:
            return "warn"
        if "[OK]" in upper or "CAUGHT" in upper or "CATCH" in upper or "[FISHING]" in upper or "[SWITCH HIT" in upper:
            return "ok"
        if "[GAME]" in upper or "[OPEN GAME" in upper or "ADB" in upper:
            return "info"
        return "body"

    def log_message(self, msg: str):
        ts = datetime.now().strftime("%H:%M:%S")
        tag = self._classify_log_tag(msg)

        def _append():
            self.log_box.configure(state="normal")
            try:
                tb = self.log_box._textbox
                tb.insert("end", f"[{ts}] ", ("ts",))
                tb.insert("end", f"{msg}\n", (tag,))
            except Exception:
                self.log_box.insert("end", f"[{ts}] {msg}\n")
            try:
                num_lines = int(self.log_box.index("end-1c").split(".")[0])
                if num_lines > 1000:
                    self.log_box.delete("1.0", f"{num_lines - 800}.0")
            except Exception:
                pass
            self.log_box.see("end")
            self.log_box.configure(state="disabled")

        self._safe_after(0, _append)

    def _toggle_auto_refresh(self):
        enabled = not self.auto_refresh_var.get()
        self.auto_refresh_var.set(enabled)
        if enabled:
            self.auto_refresh_btn.configure(
                text="●  Auto 3s: ON",
                fg_color=ACCENT_TINT,
                border_color=ACCENT_BORDER,
                text_color=ACCENT_TEXT,
            )
            self.log_message("Auto refresh (3s) turned ON.")
            self.refresh_instances_async(silent=True)
        else:
            self.auto_refresh_btn.configure(
                text="○  Auto 3s: OFF",
                fg_color="transparent",
                border_color=BORDER_DEFAULT,
                text_color=TEXT_MUTED,
            )
            self.log_message("Auto refresh (3s) turned OFF.")
        self._sync_hero_controls()

    def _auto_refresh_tick(self):
        if self.auto_refresh_var.get():
            self.refresh_instances_async(silent=True)
        self._safe_after(3000, self._auto_refresh_tick)

    def refresh_instances_async(self, silent: bool = False):
        if not self._refresh_lock.acquire(blocking=False):
            with self._refresh_state_lock:
                self._refresh_pending = True
                self._refresh_pending_silent = self._refresh_pending_silent and silent
            return

        def _worker():
            follow_up_silent = None
            try:
                install_snapshot = self.controller.current_install
                ok_list, instances = self.controller.get_instances_checked()
                if self.controller.current_install is install_snapshot:
                    if ok_list:
                        self._safe_after(
                            0,
                            lambda insts=instances, s=silent: self._render_instances(
                                insts, s
                            ),
                        )
                    elif not silent:
                        self.log_message(
                            "[WARN] Failed to query LDPlayer instances; keeping current list."
                        )
            finally:
                with self._refresh_state_lock:
                    if self._refresh_pending and not getattr(self, "_closing", False):
                        follow_up_silent = self._refresh_pending_silent
                        self._refresh_pending = False
                        self._refresh_pending_silent = True
                self._refresh_lock.release()
            if follow_up_silent is not None:
                self._safe_after(
                    0, lambda s=follow_up_silent: self.refresh_instances_async(silent=s)
                )

        threading.Thread(target=_worker, daemon=True).start()

    @staticmethod
    def _state_style(state: str) -> Tuple[str, str]:
        """Returns (text_color, pill_bg_color) for a bot state."""
        if state in ("IDLE", "STOPPED"):
            return TEXT_SECONDARY, BG_ELEVATED
        if "CLICKING" in state or "SWITCHING" in state:
            return ACCENT_TEXT, ACCENT_TINT
        return WARN_TEXT, WARN_TINT

    def _get_ordered_selected_indices(self) -> List[int]:
        valid_order = [i.index for i in self.instances]
        return [idx for idx in valid_order if idx in self.selected_indices]

    def _instance_by_index(self, index: int) -> Optional[LDInstance]:
        for inst in self.instances:
            if inst.index == index:
                return inst
        return None

    @staticmethod
    def _instance_status_meta(inst: Optional[LDInstance]) -> Tuple[str, str]:
        """Returns (short_status_text, dot_color) for an LDInstance."""
        if inst is None:
            return "Offline", TEXT_MUTED
        if inst.is_android_ready or inst.adb_status == "device":
            return ("Ready" if inst.adb_status == "device" else "Running"), ACCENT_TEXT
        if inst.is_running:
            return "Booting", WARN_TEXT
        return "Offline", TEXT_MUTED

    def _format_row_subtitle(self, index: int) -> Tuple[str, str]:
        """Returns (subtitle_text, text_color) for a compact instance row."""
        is_farming = self.fishing_manager.is_running(index)
        catches = self.fishing_manager.get_catches(index)
        if is_farming:
            state = self.fishing_manager.get_state(index)
            st_color, _ = self._state_style(state)
            short_state = state if len(state) <= 22 else state[:21] + "…"
            suffix = f" · {catches}" if catches > 0 else ""
            return f"{short_state}{suffix}", st_color

        if index in self._opening_instances:
            return "Opening game...", INFO_TEXT

        inst = self._instance_by_index(index)
        st_txt, _ = self._instance_status_meta(inst)
        if catches > 0:
            word = "cycles" if self.fishing_manager.get_mode(index) == "switch_hit" else "catches"
            return f"{st_txt} · {catches} {word}", TEXT_SECONDARY
        return st_txt, TEXT_MUTED

    def _sync_hero_controls(self):
        """Syncs header telemetry, sidebar fleet controls, status bar, and right-panel hero controls."""
        sel_indices = self._get_ordered_selected_indices()
        sel_count = len(sel_indices)
        total_inst = len(self.instances)
        running_list = self.fishing_manager.running_indices()
        running_count = len(running_list)
        active_mode_key = FARM_MODES[self._current_mode]
        total_catches = self.fishing_manager.total_catches(active_mode_key)

        ready_count = sum(
            1
            for i in self.instances
            if (i.is_android_ready or i.adb_status == "device" or i.is_running)
            and not self.fishing_manager.is_running(i.index)
        )
        offline_count = max(0, total_inst - ready_count - running_count)

        # Fleet summary strip
        self.fleet_summary_label.configure(
            text=f"{ready_count} Ready  ·  {running_count} Farming  ·  {offline_count} Offline"
        )

        # Sidebar selection counter pill
        if sel_count > 0:
            self.inst_count_label.configure(
                text=f"{sel_count}/{total_inst} selected",
                fg_color=ACCENT_TINT,
                text_color=ACCENT_TEXT,
            )
        else:
            self.inst_count_label.configure(
                text=f"{total_inst} total",
                fg_color=BG_ELEVATED,
                text_color=TEXT_SECONDARY,
            )

        # Target title & status pill
        if sel_count == 0:
            self.target_kicker_label.configure(text="SELECTED INSTANCES")
            self.target_label.configure(
                text="No instances selected" if total_inst > 0 else "Waiting for instances..."
            )
            self.bot_state_label.configure(
                text="●  SELECT FROM LIST",
                text_color=TEXT_MUTED,
                fg_color=BG_ELEVATED,
            )
            sel_catches = 0
        elif sel_count == 1:
            idx = sel_indices[0]
            inst = self._instance_by_index(idx)
            inst_name = inst.name if inst else f"Instance {idx}"
            is_running = self.fishing_manager.is_running(idx)
            state = self.fishing_manager.get_state(idx) if is_running else "IDLE"
            st_fg, st_bg = self._state_style(state)
            self.target_kicker_label.configure(text="SELECTED INSTANCE")
            self.target_label.configure(text=f"#{idx}  —  {inst_name}")
            self.bot_state_label.configure(
                text=f"●  {state}",
                text_color=st_fg,
                fg_color=st_bg,
            )
            sel_catches = self.fishing_manager.get_catches(idx, active_mode_key)
        else:
            preview = ", ".join(f"#{i}" for i in sel_indices[:4])
            if sel_count > 4:
                preview += f" +{sel_count - 4}"
            sel_running = sum(1 for i in sel_indices if self.fishing_manager.is_running(i))
            self.target_kicker_label.configure(text="SELECTED INSTANCES")
            self.target_label.configure(text=f"{sel_count} Selected  ({preview})")
            if sel_running > 0:
                self.bot_state_label.configure(
                    text=f"●  {sel_running}/{sel_count} FARMING",
                    text_color=ACCENT_TEXT,
                    fg_color=ACCENT_TINT,
                )
            else:
                self.bot_state_label.configure(
                    text=f"●  {sel_count} READY",
                    text_color=TEXT_SECONDARY,
                    fg_color=BG_ELEVATED,
                )
            sel_catches = sum(
                self.fishing_manager.get_catches(i, active_mode_key) for i in sel_indices
            )

        # Primary Start / Stop / Open Game buttons for selected instances
        startable = [i for i in sel_indices if not self.fishing_manager.is_running(i)]
        stoppable = [i for i in sel_indices if self.fishing_manager.is_running(i)]
        openable = [i for i in sel_indices if i not in self._opening_instances]

        can_start = len(startable) > 0
        can_stop = len(stoppable) > 0
        can_open = len(openable) > 0

        self.start_fish_btn.configure(
            text=f"▶   Start Selected ({len(startable)})" if sel_count > 0 else "▶   Start Selected",
            state="normal" if can_start else "disabled",
            fg_color=ACCENT if can_start else BG_ELEVATED,
            text_color="#FFFFFF" if can_start else TEXT_MUTED,
        )
        self.stop_fish_btn.configure(
            text=f"■   Stop Selected ({len(stoppable)})",
            state="normal" if can_stop else "disabled",
            fg_color=DANGER if can_stop else BG_ELEVATED,
            border_color=DANGER if can_stop else BORDER_SUBTLE,
            text_color="#FFFFFF" if can_stop else TEXT_MUTED,
        )
        self.open_selected_btn.configure(
            text=f"Open Game ({len(openable)})" if sel_count > 0 else "Open Game",
            state="normal" if can_open else "disabled",
            fg_color=INFO_TINT if can_open else BG_ELEVATED,
            border_color=INFO_BORDER if can_open else BORDER_SUBTLE,
            text_color=INFO_TEXT if can_open else TEXT_MUTED,
        )

        # Fleet Stop All button
        self.stop_all_btn.configure(
            text=f"■  Stop All ({running_count})",
            state="normal" if running_count > 0 else "disabled",
            fg_color=DANGER_TINT if running_count > 0 else BG_ELEVATED,
            border_color=DANGER_BORDER if running_count > 0 else BORDER_SUBTLE,
            text_color=DANGER_TEXT if running_count > 0 else TEXT_MUTED,
        )

        # Header telemetry pills
        self.running_count_label.configure(
            text=f"●  {running_count} Farming",
            fg_color=ACCENT_TINT if running_count > 0 else BG_ELEVATED,
            text_color=ACCENT_TEXT if running_count > 0 else TEXT_SECONDARY,
        )
        self.header_catches_label.configure(
            text=f"{total_catches} {self._count_word()}",
            fg_color=ACCENT_TINT if total_catches > 0 else BG_ELEVATED,
            text_color=ACCENT_TEXT if total_catches > 0 else TEXT_SECONDARY,
        )
        kpi_total = self._kpi_titles.get("TOTAL CATCHES")
        if kpi_total is not None:
            kpi_total.configure(text=f"TOTAL {self._count_word().upper()}")

        # KPI counters
        self.active_bots_val.configure(
            text=f"{running_count}/{total_inst}",
            text_color=ACCENT_TEXT if running_count > 0 else INFO_TEXT,
        )
        self.inst_catches_val.configure(text=str(sel_catches))
        self.total_catches_val.configure(text=str(total_catches))

        # Status bar
        inst_info = self.controller.current_install
        if inst_info:
            self.status_install_label.configure(
                text=f"LDPlayer: {inst_info.name}  ({inst_info.install_dir})"
            )
        else:
            self.status_install_label.configure(
                text="LDPlayer: No installation selected — open ADB & Diagnostics"
            )
        refresh_txt = "Auto-refresh 3s" if self.auto_refresh_var.get() else "Manual refresh"
        self.status_fleet_label.configure(
            text=f"{refresh_txt}  ·  {running_count} active  ·  {total_inst} VMs"
        )

    def _update_row_widget(self, inst: LDInstance):
        row = self._row_widgets.get(inst.index)
        if not row:
            return
        card = row["card"]
        if not card.winfo_exists():
            return

        cache = row["cache"]
        is_selected = inst.index in self.selected_indices
        is_farming = self.fishing_manager.is_running(inst.index)
        is_opening = inst.index in self._opening_instances

        _, dot_color = self._instance_status_meta(inst)
        if is_farming:
            dot_color = ACCENT_TEXT

        strip_color = (
            ACCENT if is_farming else (INFO_TEXT if is_opening else dot_color)
        )
        card_bg = BG_SELECTED if is_selected else BG_ELEVATED
        card_border = (
            ACCENT_BORDER if is_selected else (WARN_BORDER if is_farming else BORDER_SUBTLE)
        )
        short_name = inst.name if len(inst.name) <= 18 else inst.name[:17] + "…"
        title_text = f"#{inst.index}  {short_name}"
        sub_text, sub_color = self._format_row_subtitle(inst.index)

        farm_spec = (
            "■" if is_farming else "▶",
            DANGER if is_farming else ACCENT_TINT,
            DANGER_HOVER if is_farming else ACCENT,
            0 if is_farming else 1,
            "#FFFFFF" if is_farming else ACCENT_TEXT,
        )
        open_spec = (
            "..." if is_opening else "Game",
            INFO_TINT if is_opening else BTN_SEC_BG,
            INFO_TEXT if is_opening else TEXT_SECONDARY,
            "disabled" if is_opening else "normal",
        )

        if cache.get("selected") != is_selected:
            row["check_var"].set(is_selected)
            cache["selected"] = is_selected
        if cache.get("card") != (card_bg, card_border):
            card.configure(fg_color=card_bg, border_color=card_border)
            cache["card"] = (card_bg, card_border)
        if cache.get("strip") != strip_color:
            row["strip_bar"].configure(fg_color=strip_color)
            cache["strip"] = strip_color
        if cache.get("dot") != dot_color:
            row["dot_lbl"].configure(text_color=dot_color)
            cache["dot"] = dot_color
        if cache.get("title") != title_text:
            row["title_lbl"].configure(text=title_text)
            cache["title"] = title_text
        if cache.get("sub") != (sub_text, sub_color):
            row["sub_lbl"].configure(text=sub_text, text_color=sub_color)
            cache["sub"] = (sub_text, sub_color)
        if cache.get("farm") != farm_spec:
            row["farm_toggle_btn"].configure(
                text=farm_spec[0],
                fg_color=farm_spec[1],
                hover_color=farm_spec[2],
                border_width=farm_spec[3],
                text_color=farm_spec[4],
            )
            cache["farm"] = farm_spec
        if cache.get("open") != open_spec:
            row["open_game_btn"].configure(
                text=open_spec[0],
                fg_color=open_spec[1],
                text_color=open_spec[2],
                state=open_spec[3],
            )
            cache["open"] = open_spec

    def _refresh_visible_rows(self):
        for inst in self.instances:
            self._update_row_widget(inst)
        self._sync_hero_controls()

    def _update_row_selection_visual(self, index: int):
        inst = self._instance_by_index(index)
        if inst is not None:
            self._update_row_widget(inst)
            return
        row = self._row_widgets.get(index)
        if not row:
            return
        card = row["card"]
        if not card.winfo_exists():
            return
        is_selected = index in self.selected_indices
        is_farming = self.fishing_manager.is_running(index)
        row["check_var"].set(is_selected)
        card.configure(
            fg_color=BG_SELECTED if is_selected else BG_ELEVATED,
            border_color=ACCENT_BORDER if is_selected else (WARN_BORDER if is_farming else BORDER_SUBTLE),
        )

    def _render_instances(self, instances: List[LDInstance], silent: bool = False):
        self.instances = instances

        if not instances:
            self._rendered_order = []
            self._card_farm_labels.clear()
            self._row_widgets.clear()
            for child in self.instances_scroll.winfo_children():
                child.destroy()
            self.selected_indices.clear()
            empty_box = ctk.CTkFrame(
                self.instances_scroll,
                corner_radius=10,
                fg_color=BG_SURFACE,
                border_width=1,
                border_color=BORDER_SUBTLE,
            )
            empty_box.grid(row=0, column=0, sticky="ew", padx=6, pady=12)
            ctk.CTkLabel(
                empty_box,
                text="No LDPlayer Instances",
                font=font(13, "bold"),
                text_color=TEXT_PRIMARY,
            ).pack(pady=(24, 4))
            ctk.CTkLabel(
                empty_box,
                text="Open ADB & Diagnostics to switch\ninstallations or create a VM in LDMultiPlayer.",
                font=font(11),
                text_color=TEXT_MUTED,
                justify="center",
            ).pack(padx=16, pady=(0, 24))
            self._sync_hero_controls()
            return

        valid_indices = {i.index for i in instances}
        self.selected_indices &= valid_indices
        if self.selected_index not in valid_indices:
            self.selected_index = instances[0].index
            if (
                self._settings_dialog is not None
                and self._settings_dialog.winfo_exists()
            ):
                self._settings_dialog.refresh_target_label()

        new_order = [i.index for i in instances]
        can_reuse = (
            self._rendered_order == new_order
            and len(self._row_widgets) == len(new_order)
            and all(
                idx in self._row_widgets and self._row_widgets[idx]["card"].winfo_exists()
                for idx in new_order
            )
        )

        if can_reuse:
            for inst in instances:
                self._update_row_widget(inst)
            self._sync_hero_controls()
        else:
            self._card_farm_labels.clear()
            self._row_widgets.clear()
            for child in self.instances_scroll.winfo_children():
                child.destroy()

            for row_idx, inst in enumerate(instances):
                is_selected = inst.index in self.selected_indices
                is_farming = self.fishing_manager.is_running(inst.index)
                is_opening = inst.index in self._opening_instances
                _, dot_color = self._instance_status_meta(inst)
                if is_farming:
                    dot_color = ACCENT_TEXT

                strip_color = (
                    ACCENT if is_farming else (INFO_TEXT if is_opening else dot_color)
                )
                card_bg = BG_SELECTED if is_selected else BG_ELEVATED
                card_border = (
                    ACCENT_BORDER if is_selected else (WARN_BORDER if is_farming else BORDER_SUBTLE)
                )

                card = ctk.CTkFrame(
                    self.instances_scroll,
                    corner_radius=9,
                    fg_color=card_bg,
                    border_width=1,
                    border_color=card_border,
                )
                card.grid(row=row_idx, column=0, sticky="ew", padx=3, pady=3)
                card.grid_columnconfigure(2, weight=1)

                # Col 0: Left status accent bar
                strip_bar = ctk.CTkFrame(
                    card,
                    width=3,
                    height=28,
                    corner_radius=2,
                    fg_color=strip_color,
                )
                strip_bar.grid(row=0, column=0, padx=(6, 4), pady=8, sticky="ns")

                # Col 1: Compact checkbox
                check_var = ctk.BooleanVar(value=is_selected)
                checkbox = ctk.CTkCheckBox(
                    card,
                    text="",
                    width=20,
                    height=20,
                    checkbox_width=16,
                    checkbox_height=16,
                    corner_radius=4,
                    border_width=1,
                    fg_color=ACCENT,
                    hover_color=ACCENT_HOVER,
                    border_color=BORDER_DEFAULT,
                    checkmark_color="#FFFFFF",
                    variable=check_var,
                    command=lambda idx=inst.index: self._toggle_instance_selection(
                        idx, from_checkbox=True
                    ),
                )
                checkbox.grid(row=0, column=1, padx=(2, 4), pady=7, sticky="w")

                # Col 2: Compact 2-line identity + live status
                info_box = ctk.CTkFrame(card, fg_color="transparent")
                info_box.grid(row=0, column=2, sticky="ew", padx=(0, 6), pady=6)
                info_box.grid_columnconfigure(1, weight=1)

                dot_lbl = ctk.CTkLabel(
                    info_box,
                    text="●",
                    font=font(9),
                    text_color=dot_color,
                    width=10,
                    height=14,
                )
                dot_lbl.grid(row=0, column=0, padx=(0, 4), sticky="w")

                short_name = inst.name if len(inst.name) <= 18 else inst.name[:17] + "…"
                title_text = f"#{inst.index}  {short_name}"
                title_lbl = ctk.CTkLabel(
                    info_box,
                    text=title_text,
                    font=font(12, "bold"),
                    text_color=TEXT_PRIMARY,
                    height=16,
                    anchor="w",
                )
                title_lbl.grid(row=0, column=1, sticky="ew")

                sub_text, sub_color = self._format_row_subtitle(inst.index)
                sub_lbl = ctk.CTkLabel(
                    info_box,
                    text=sub_text,
                    font=font(10),
                    text_color=sub_color,
                    height=14,
                    anchor="w",
                )
                sub_lbl.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(1, 0))
                self._card_farm_labels[inst.index] = sub_lbl

                # Make entire row body clickable to toggle selection
                toggle_cb = lambda idx=inst.index: self._toggle_instance_selection(idx)
                for w in (card, strip_bar, info_box, dot_lbl, title_lbl, sub_lbl):
                    self._bind_click(w, toggle_cb)

                # Col 3: Micro quick-action buttons
                actions = ctk.CTkFrame(card, fg_color="transparent")
                actions.grid(row=0, column=3, padx=(0, 8), pady=6, sticky="e")

                farm_spec = (
                    "■" if is_farming else "▶",
                    DANGER if is_farming else ACCENT_TINT,
                    DANGER_HOVER if is_farming else ACCENT,
                    0 if is_farming else 1,
                    "#FFFFFF" if is_farming else ACCENT_TEXT,
                )
                farm_toggle_btn = ctk.CTkButton(
                    actions,
                    text=farm_spec[0],
                    width=28,
                    height=26,
                    corner_radius=6,
                    fg_color=farm_spec[1],
                    hover_color=farm_spec[2],
                    border_width=farm_spec[3],
                    border_color=ACCENT_BORDER,
                    text_color=farm_spec[4],
                    font=font(10, "bold"),
                    command=lambda idx=inst.index: self._toggle_instance_fishing(idx),
                )
                farm_toggle_btn.grid(row=0, column=0, padx=(0, 4))

                open_spec = (
                    "..." if is_opening else "Game",
                    INFO_TINT if is_opening else BTN_SEC_BG,
                    INFO_TEXT if is_opening else TEXT_SECONDARY,
                    "disabled" if is_opening else "normal",
                )
                open_game_btn = ctk.CTkButton(
                    actions,
                    text=open_spec[0],
                    width=44,
                    height=26,
                    corner_radius=6,
                    fg_color=open_spec[1],
                    hover_color=BTN_SEC_HOVER,
                    border_width=1,
                    border_color=BORDER_DEFAULT,
                    text_color=open_spec[2],
                    font=font(10, "bold"),
                    state=open_spec[3],
                    command=lambda idx=inst.index: self._open_game_for_instance(idx),
                )
                open_game_btn.grid(row=0, column=1)

                self._row_widgets[inst.index] = {
                    "card": card,
                    "strip_bar": strip_bar,
                    "check_var": check_var,
                    "dot_lbl": dot_lbl,
                    "title_lbl": title_lbl,
                    "sub_lbl": sub_lbl,
                    "farm_toggle_btn": farm_toggle_btn,
                    "open_game_btn": open_game_btn,
                    "cache": {
                        "selected": is_selected,
                        "card": (card_bg, card_border),
                        "strip": strip_color,
                        "dot": dot_color,
                        "title": title_text,
                        "sub": (sub_text, sub_color),
                        "farm": farm_spec,
                        "open": open_spec,
                    },
                }

            self._rendered_order = new_order
            self._sync_hero_controls()

        if not silent and self.controller.current_install:
            self.log_message(
                f"Detected {len(instances)} instance(s) in {self.controller.current_install.name}."
            )

    def _toggle_instance_selection(self, index: int, from_checkbox: bool = False):
        if from_checkbox:
            row = self._row_widgets.get(index)
            checked = bool(row["check_var"].get()) if row else (index not in self.selected_indices)
            if checked:
                self.selected_indices.add(index)
            else:
                self.selected_indices.discard(index)
        else:
            if index in self.selected_indices:
                self.selected_indices.discard(index)
            else:
                self.selected_indices.add(index)

        self.selected_index = index
        self._update_row_selection_visual(index)
        self._sync_hero_controls()
        if (
            self._settings_dialog is not None
            and self._settings_dialog.winfo_exists()
        ):
            self._settings_dialog.refresh_target_label()

    def _select_all_instances(self):
        if not self.instances:
            return
        self.selected_indices = {i.index for i in self.instances}
        if self.selected_index not in self.selected_indices:
            self.selected_index = self.instances[0].index
            if (
                self._settings_dialog is not None
                and self._settings_dialog.winfo_exists()
            ):
                self._settings_dialog.refresh_target_label()
        for idx in self.selected_indices:
            self._update_row_selection_visual(idx)
        self._sync_hero_controls()

    def _select_ready_instances(self):
        if not self.instances:
            return
        self.selected_indices = {
            i.index
            for i in self.instances
            if i.adb_status == "device" or i.is_running
        }
        if self.selected_indices and self.selected_index not in self.selected_indices:
            self.selected_index = next(
                i.index for i in self.instances if i.index in self.selected_indices
            )
            if (
                self._settings_dialog is not None
                and self._settings_dialog.winfo_exists()
            ):
                self._settings_dialog.refresh_target_label()
        for inst in self.instances:
            self._update_row_selection_visual(inst.index)
        self._sync_hero_controls()

    def _clear_instance_selection(self):
        self.selected_indices.clear()
        for inst in self.instances:
            self._update_row_selection_visual(inst.index)
        self._sync_hero_controls()

    def _open_game_for_instance(self, index: int):
        if index in self._opening_instances:
            return
        self._opening_instances.add(index)
        stop_ev = threading.Event()
        self._open_game_stops[index] = stop_ev
        self.selected_index = index
        if (
            self._settings_dialog is not None
            and self._settings_dialog.winfo_exists()
        ):
            self._settings_dialog.refresh_target_label()
        self._refresh_visible_rows()

        def _worker():
            try:
                self.server_hopper.open_game(index, stop_event=stop_ev)
            except Exception as e:
                self.log_message(f"[OPEN GAME ERROR] Instance #{index}: {e}")
            finally:
                def _finish():
                    self._opening_instances.discard(index)
                    if self._open_game_stops.get(index) is stop_ev:
                        self._open_game_stops.pop(index, None)
                    self._refresh_visible_rows()
                    self.refresh_instances_async(silent=True)

                self._safe_after(0, _finish)

        threading.Thread(target=_worker, daemon=True).start()

    def _open_game_selected(self):
        sel = self._get_ordered_selected_indices()
        if not sel:
            self.log_message("[WARN] Select one or more instances first.")
            return
        launched = []
        for idx in sel:
            if idx not in self._opening_instances:
                self._open_game_for_instance(idx)
                launched.append(f"#{idx}")
        if launched:
            self.log_message(f"[GAME] Opening game on selected: {', '.join(launched)}")

    # ==================== FISHING BOT CONTROLS ====================
    def _read_fishing_config(self) -> Optional[FishingConfig]:
        fields = [
            ("Cast Hold Duration", self.hold_sec_entry, float, "number"),
            ("Max Bite Wait", self.wait_sec_entry, float, "number"),
            ("Clicks per Burst", self.click_count_entry, int, "integer"),
            ("Click Interval", self.click_interval_entry, int, "integer"),
            ("Tap X", self.cast_x_entry, int, "integer"),
            ("Tap Y", self.cast_y_entry, int, "integer"),
            ("Loop Cooldown", self.cooldown_entry, float, "number"),
        ]
        for _, entry, _, _ in fields:
            entry.configure(border_color=BORDER_DEFAULT)

        parsed = {}
        for label, entry, parser, kind_label in fields:
            raw = entry.get().strip()
            try:
                val = parser(raw)
                if parser is float and not math.isfinite(val):
                    raise ValueError("must be finite")
                parsed[label] = val
            except ValueError:
                entry.configure(border_color=DANGER)
                entry.focus_set()
                self.log_message(
                    f"[ERROR] Invalid '{label}' value: {raw!r} (expected a valid {kind_label})."
                )
                return None

        return FishingConfig(
            hold_seconds=max(0.2, parsed["Cast Hold Duration"]),
            wait_timeout_seconds=max(1.0, parsed["Max Bite Wait"]),
            click_count=max(1, parsed["Clicks per Burst"]),
            click_interval_ms=max(20, parsed["Click Interval"]),
            keep_clicking_while_visible=bool(self.keep_clicking_var.get()),
            cooldown_seconds=max(0.2, parsed["Loop Cooldown"]),
            cast_x=max(0, parsed["Tap X"]),
            cast_y=max(0, parsed["Tap Y"]),
        )

    def _read_switch_hit_config(self) -> Optional[SwitchHitConfig]:
        move_label = self.move_mode_var.get()
        move_mode = MOVE_MODES.get(move_label, MOVE_MODE_OFF)
        fields = [
            ("Switch Delay", self.switch_delay_entry, int, "integer"),
            ("Slot 1 X", self.slot1_x_entry, int, "integer"),
            ("Slot 0 X", self.slot0_x_entry, int, "integer"),
            ("Hotbar Y", self.hotbar_y_entry, int, "integer"),
        ]
        if move_mode != MOVE_MODE_OFF:
            fields.extend(
                [
                    ("Move Step", self.move_step_entry, int, "integer"),
                    ("Move Wait", self.move_pause_entry, float, "number"),
                ]
            )
        parsed = {}
        for _, entry, _, _ in fields:
            entry.configure(border_color=BORDER_DEFAULT)
        for label, entry, parser, kind_label in fields:
            raw = entry.get().strip()
            try:
                val = parser(raw)
                if parser is float and not math.isfinite(val):
                    raise ValueError("must be finite")
                parsed[label] = val
            except ValueError:
                entry.configure(border_color=DANGER)
                entry.focus_set()
                self.log_message(
                    f"[ERROR] Invalid '{label}' value: {raw!r} (expected a valid {kind_label})."
                )
                return None

        slots = [s for s in HOTBAR_SLOTS if self._slot_enabled.get(s)]
        if not slots:
            self.log_message("[ERROR] Switch Hit: enable at least one hotbar slot.")
            return None

        wait_sec = max(0.0, min(60.0, float(parsed.get("Move Wait", 3.0))))
        return SwitchHitConfig(
            slots=slots,
            switch_delay_ms=max(0, min(10000, parsed["Switch Delay"])),
            auto_detect_hotbar=bool(self.auto_hotbar_var.get()),
            input_method="tap",
            slot1_x=max(0, parsed["Slot 1 X"]),
            slot0_x=max(0, parsed["Slot 0 X"]),
            hotbar_y=max(0, parsed["Hotbar Y"]),
            move_mode=move_mode,
            move_step_ms=max(120, min(2000, parsed.get("Move Step", 350))),
            move_pause_ms=int(round(wait_sec * 1000)),
            smart_camera=bool(self.smart_cam_var.get()) if move_mode == MOVE_MODE_AUTO_MONSTER else False,
        )

    def _read_farm_config(self):
        """Returns the config for the currently selected farm mode."""
        if self._current_mode == MODE_SWITCH_HIT:
            return self._read_switch_hit_config()
        return self._read_fishing_config()

    def _start_fishing_for(self, index: int):
        cfg = self._read_farm_config()
        if not cfg:
            return
        self.fishing_manager.start(index, cfg)
        self._refresh_visible_rows()

    def _stop_fishing_for(self, index: int):
        self.fishing_manager.stop(index)
        self._refresh_visible_rows()

    def _toggle_instance_fishing(self, index: int):
        if self.fishing_manager.is_running(index):
            self._stop_fishing_for(index)
        else:
            self._start_fishing_for(index)

    def _start_selected_fishing(self):
        sel = self._get_ordered_selected_indices()
        if not sel:
            self.log_message("[WARN] Select one or more instances in the list first.")
            return
        cfg = self._read_farm_config()
        if not cfg:
            return
        started = []
        for idx in sel:
            if not self.fishing_manager.is_running(idx):
                if self.fishing_manager.start(idx, cfg):
                    started.append(f"#{idx}")
        if started:
            self.log_message(
                f"[{self._current_mode.upper()}] Started on selected: {', '.join(started)}"
            )
            self._refresh_visible_rows()

    def _stop_selected_fishing(self):
        sel = self._get_ordered_selected_indices()
        stopped = []
        for idx in sel:
            if self.fishing_manager.is_running(idx):
                self.fishing_manager.stop(idx)
                stopped.append(f"#{idx}")
        if stopped:
            self.log_message(
                f"[INFO] Stopped farm on selected: {', '.join(stopped)}"
            )
            self._refresh_visible_rows()

    def _start_all_fishing(self):
        cfg = self._read_farm_config()
        if not cfg:
            return
        if not self.instances:
            self.log_message("[WARN] No LDPlayer instances available to start.")
            return
        started = []
        for inst in self.instances:
            if self.fishing_manager.is_running(inst.index):
                continue
            if inst.adb_status == "device" or inst.is_running:
                if self.fishing_manager.start(inst.index, cfg):
                    started.append(f"#{inst.index}")
        if started:
            self.log_message(
                f"[{self._current_mode.upper()}] Started multi-instance farm on: {', '.join(started)}"
            )
            self._refresh_visible_rows()
        else:
            self.log_message(
                "[WARN] No ready/connected LDPlayer instances found to start. Launch instances and enable ADB first."
            )

    def _stop_all_fishing(self):
        if not self.fishing_manager.any_running():
            return
        self.log_message("[INFO] Stopping all running farm instances...")
        self.fishing_manager.stop_all()
        self._refresh_visible_rows()

    def _on_bot_state_change(self, index: int, state: str, loops: int, catches: int):
        def _update():
            inst = self._instance_by_index(index)
            if inst is not None:
                self._update_row_widget(inst)
            else:
                card_lbl = self._card_farm_labels.get(index)
                if card_lbl is not None and card_lbl.winfo_exists():
                    sub_text, sub_color = self._format_row_subtitle(index)
                    card_lbl.configure(text=sub_text, text_color=sub_color)

            self._sync_hero_controls()

        self._safe_after(0, _update)
