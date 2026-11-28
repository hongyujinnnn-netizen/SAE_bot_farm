import os
import sys
import threading
from tkinter import filedialog
from typing import Callable, Optional, Tuple

import customtkinter as ctk
from PIL import Image

from core.ld_controller import LDController
from ui.theme import (
    ACCENT,
    ACCENT_BORDER,
    ACCENT_HOVER,
    ACCENT_TEXT,
    ACCENT_TINT,
    BG_APP,
    BG_ELEVATED,
    BG_INPUT,
    BG_SIDEBAR,
    BG_SURFACE,
    BORDER_DEFAULT,
    BORDER_SUBTLE,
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
    WARN,
    WARN_BORDER,
    WARN_HOVER,
    WARN_TEXT,
    WARN_TINT,
    font,
    make_divider,
    mono_font,
)


class ADBSettingsDialog(ctk.CTkToplevel):
    """Diagnostics & ADB Studio Tools dialog:
    - LDPlayer installation selector
    - Emulator lifecycle & ADB connection
    - ADB tap / keyevent / shell test
    - Live frame capture preview with click-to-pick coordinates
    """

    def __init__(
        self,
        parent,
        controller: LDController,
        get_selected_index: Callable[[], int],
        on_log: Callable[[str], None],
        on_refresh_instances: Callable[[], None],
        on_install_changing: Optional[Callable[[], None]] = None,
        on_apply_tap_coords: Optional[Callable[[int, int], None]] = None,
    ):
        super().__init__(parent)

        self.controller = controller
        self.get_selected_index = get_selected_index
        self.on_log = on_log
        self.on_refresh_instances = on_refresh_instances
        self.on_install_changing = on_install_changing
        self.on_apply_tap_coords = on_apply_tap_coords
        self._preview_ctk_image: Optional[ctk.CTkImage] = None
        self._preview_img_size: Optional[Tuple[int, int]] = None
        self._preview_disp_size: Optional[Tuple[int, int]] = None
        self._install_label_map: dict = {}

        self.title("ADB & Diagnostics — SAE Farm")
        self.geometry("920x590")
        self.minsize(840, 540)
        self.configure(fg_color=BG_APP)
        self.transient(parent)
        self.lift()
        self.focus_force()

        self._build_ui()
        self._populate_install_dropdown()

    def _build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # ==================== TOP HEADER BAR ====================
        header = ctk.CTkFrame(self, height=54, corner_radius=0, fg_color=BG_SIDEBAR)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_propagate(False)
        header.grid_columnconfigure(0, weight=1)
        header.grid_rowconfigure(0, weight=1)

        title_wrap = ctk.CTkFrame(header, fg_color="transparent")
        title_wrap.grid(row=0, column=0, sticky="w", padx=18)

        ctk.CTkLabel(
            title_wrap,
            text="ADB & Emulator Diagnostics",
            font=font(14, "bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            title_wrap,
            text="Device lifecycle, shell testing & frame coordinate picker",
            font=font(10),
            text_color=TEXT_MUTED,
        ).grid(row=1, column=0, sticky="w")

        idx = self.get_selected_index()
        self.header_badge = ctk.CTkLabel(
            header,
            text=f"●  Target: Instance #{idx}",
            fg_color=INFO_TINT,
            text_color=INFO_TEXT,
            corner_radius=10,
            padx=11,
            pady=4,
            font=font(11, "bold"),
        )
        self.header_badge.grid(row=0, column=1, sticky="e", padx=18)

        make_divider(self, vertical=False).grid(row=1, column=0, sticky="ew")

        # ==================== TWO-COLUMN WORKSPACE ====================
        body = ctk.CTkFrame(self, fg_color=BG_APP, corner_radius=0)
        body.grid(row=2, column=0, sticky="nsew", padx=16, pady=16)
        body.grid_columnconfigure(0, weight=5, minsize=420)
        body.grid_columnconfigure(1, weight=5, minsize=360)
        body.grid_rowconfigure(0, weight=1)

        # LEFT COLUMN: Setup + Diagnostics Controls
        left_col = ctk.CTkFrame(body, fg_color="transparent")
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        left_col.grid_columnconfigure(0, weight=1)

        # ---- Card 1: Installation & Connection ----
        setup_card = ctk.CTkFrame(
            left_col,
            corner_radius=12,
            fg_color=BG_SURFACE,
            border_width=1,
            border_color=BORDER_SUBTLE,
        )
        setup_card.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        setup_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            setup_card,
            text="INSTALLATION & CONNECTION",
            font=font(10, "bold"),
            text_color=TEXT_MUTED,
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 8))

        make_divider(setup_card, vertical=False).grid(row=1, column=0, sticky="ew")

        # Path row
        path_row = ctk.CTkFrame(setup_card, fg_color="transparent")
        path_row.grid(row=2, column=0, sticky="ew", padx=14, pady=(12, 10))
        path_row.grid_columnconfigure(0, weight=1)

        self.install_combo = ctk.CTkOptionMenu(
            path_row,
            values=["Detecting..."],
            command=self._on_install_selected,
            height=32,
            corner_radius=7,
            fg_color=BG_INPUT,
            button_color=BTN_SEC_BG,
            button_hover_color=BTN_SEC_HOVER,
            dropdown_fg_color=BG_ELEVATED,
            dropdown_hover_color=BTN_SEC_HOVER,
            text_color=TEXT_PRIMARY,
            font=font(11),
        )
        self.install_combo.grid(row=0, column=0, padx=(0, 8), sticky="ew")

        self.browse_btn = ctk.CTkButton(
            path_row,
            text="Browse...",
            width=84,
            height=32,
            corner_radius=7,
            fg_color=BTN_SEC_BG,
            hover_color=BTN_SEC_HOVER,
            border_width=1,
            border_color=BORDER_DEFAULT,
            text_color=TEXT_PRIMARY,
            font=font(11, "bold"),
            command=self._on_browse_install,
        )
        self.browse_btn.grid(row=0, column=1)

        # Lifecycle buttons
        life_row = ctk.CTkFrame(setup_card, fg_color="transparent")
        life_row.grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 8))
        life_row.grid_columnconfigure((0, 1, 2), weight=1)

        ctk.CTkButton(
            life_row,
            text="▶  Launch",
            height=32,
            corner_radius=7,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            font=font(11, "bold"),
            command=self._cmd_launch,
        ).grid(row=0, column=0, padx=(0, 5), sticky="ew")

        ctk.CTkButton(
            life_row,
            text="■  Quit",
            height=32,
            corner_radius=7,
            fg_color=DANGER_TINT,
            hover_color=DANGER_HOVER,
            border_width=1,
            border_color=DANGER_BORDER,
            text_color=DANGER_TEXT,
            font=font(11, "bold"),
            command=self._cmd_quit,
        ).grid(row=0, column=1, padx=5, sticky="ew")

        ctk.CTkButton(
            life_row,
            text="↻  Reboot",
            height=32,
            corner_radius=7,
            fg_color=WARN_TINT,
            hover_color=WARN_HOVER,
            border_width=1,
            border_color=WARN_BORDER,
            text_color=WARN_TEXT,
            font=font(11, "bold"),
            command=self._cmd_reboot,
        ).grid(row=0, column=2, padx=(5, 0), sticky="ew")

        # ADB row
        adb_row = ctk.CTkFrame(setup_card, fg_color="transparent")
        adb_row.grid(row=4, column=0, sticky="ew", padx=14, pady=(0, 14))
        adb_row.grid_columnconfigure(0, weight=3)
        adb_row.grid_columnconfigure(1, weight=2)

        ctk.CTkButton(
            adb_row,
            text="Enable ADB Config (leidian.config)",
            height=32,
            corner_radius=7,
            fg_color=BTN_SEC_BG,
            hover_color=BTN_SEC_HOVER,
            border_width=1,
            border_color=BORDER_DEFAULT,
            text_color=TEXT_PRIMARY,
            font=font(11, "bold"),
            command=self._cmd_enable_adb_config,
        ).grid(row=0, column=0, padx=(0, 6), sticky="ew")

        ctk.CTkButton(
            adb_row,
            text="Connect ADB",
            height=32,
            corner_radius=7,
            fg_color=INFO,
            hover_color=INFO_HOVER,
            text_color="#FFFFFF",
            font=font(11, "bold"),
            command=self._cmd_connect_adb,
        ).grid(row=0, column=1, padx=(6, 0), sticky="ew")

        # ---- Card 2: Input & Shell Test ----
        input_card = ctk.CTkFrame(
            left_col,
            corner_radius=12,
            fg_color=BG_SURFACE,
            border_width=1,
            border_color=BORDER_SUBTLE,
        )
        input_card.grid(row=1, column=0, sticky="ew")
        input_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            input_card,
            text="INPUT & SHELL TEST",
            font=font(10, "bold"),
            text_color=TEXT_MUTED,
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 8))

        make_divider(input_card, vertical=False).grid(row=1, column=0, sticky="ew")

        # Tap X / Y row
        tap_row = ctk.CTkFrame(input_card, fg_color="transparent")
        tap_row.grid(row=2, column=0, sticky="ew", padx=14, pady=(12, 8))
        tap_row.grid_columnconfigure(4, weight=1)

        ctk.CTkLabel(
            tap_row, text="X", font=font(11, "bold"), text_color=TEXT_SECONDARY
        ).grid(row=0, column=0, padx=(0, 6))

        vcmd_int = (
            self.register(lambda s: s == "" or s.isdigit()),
            "%P",
        )

        self.tap_x_entry = ctk.CTkEntry(
            tap_row,
            width=66,
            height=30,
            corner_radius=7,
            fg_color=BG_INPUT,
            border_width=1,
            border_color=BORDER_DEFAULT,
            text_color=TEXT_PRIMARY,
            font=font(12, "bold"),
            justify="center",
            validate="key",
            validatecommand=vcmd_int,
        )
        self.tap_x_entry.insert(0, "800")
        self.tap_x_entry.grid(row=0, column=1, padx=(0, 10))

        ctk.CTkLabel(
            tap_row, text="Y", font=font(11, "bold"), text_color=TEXT_SECONDARY
        ).grid(row=0, column=2, padx=(0, 6))

        self.tap_y_entry = ctk.CTkEntry(
            tap_row,
            width=66,
            height=30,
            corner_radius=7,
            fg_color=BG_INPUT,
            border_width=1,
            border_color=BORDER_DEFAULT,
            text_color=TEXT_PRIMARY,
            font=font(12, "bold"),
            justify="center",
            validate="key",
            validatecommand=vcmd_int,
        )
        self.tap_y_entry.insert(0, "450")
        self.tap_y_entry.grid(row=0, column=3, padx=(0, 10))

        ctk.CTkButton(
            tap_row,
            text="Send Tap",
            height=30,
            corner_radius=7,
            fg_color=BTN_SEC_BG,
            hover_color=BTN_SEC_HOVER,
            border_width=1,
            border_color=BORDER_DEFAULT,
            text_color=TEXT_PRIMARY,
            font=font(11, "bold"),
            command=self._cmd_tap,
        ).grid(row=0, column=4, sticky="ew")

        if self.on_apply_tap_coords is not None:
            ctk.CTkButton(
                tap_row,
                text="Use in Macro",
                width=96,
                height=30,
                corner_radius=7,
                fg_color=ACCENT_TINT,
                hover_color=BTN_SEC_HOVER,
                border_width=1,
                border_color=ACCENT_BORDER,
                text_color=ACCENT_TEXT,
                font=font(11, "bold"),
                command=self._cmd_use_in_macro,
            ).grid(row=0, column=5, padx=(6, 0))

        # Android key buttons
        keys_row = ctk.CTkFrame(input_card, fg_color="transparent")
        keys_row.grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 10))
        keys_row.grid_columnconfigure((0, 1, 2), weight=1)

        for col, (label, code) in enumerate(
            [("Home", 3), ("Back", 4), ("Recents", 187)]
        ):
            pad_l = 0 if col == 0 else 4
            pad_r = 0 if col == 2 else 4
            ctk.CTkButton(
                keys_row,
                text=label,
                height=30,
                corner_radius=7,
                fg_color=BG_ELEVATED,
                hover_color=BTN_SEC_HOVER,
                border_width=1,
                border_color=BORDER_SUBTLE,
                text_color=TEXT_SECONDARY,
                font=font(11, "bold"),
                command=lambda kc=code: self._cmd_keyevent(kc),
            ).grid(row=0, column=col, padx=(pad_l, pad_r), sticky="ew")

        # Shell command row
        shell_row = ctk.CTkFrame(input_card, fg_color="transparent")
        shell_row.grid(row=4, column=0, sticky="ew", padx=14, pady=(0, 14))
        shell_row.grid_columnconfigure(0, weight=1)

        self.shell_entry = ctk.CTkEntry(
            shell_row,
            height=32,
            corner_radius=7,
            fg_color=BG_INPUT,
            border_width=1,
            border_color=BORDER_DEFAULT,
            text_color=TEXT_PRIMARY,
            font=mono_font(11),
            placeholder_text="ADB shell command...",
        )
        self.shell_entry.insert(0, "getprop ro.product.model")
        self.shell_entry.grid(row=0, column=0, padx=(0, 8), sticky="ew")

        ctk.CTkButton(
            shell_row,
            text="Run Shell",
            width=86,
            height=32,
            corner_radius=7,
            fg_color=INFO,
            hover_color=INFO_HOVER,
            text_color="#FFFFFF",
            font=font(11, "bold"),
            command=self._cmd_shell,
        ).grid(row=0, column=1)

        # RIGHT COLUMN: Live Frame Capture Preview
        screen_card = ctk.CTkFrame(
            body,
            corner_radius=12,
            fg_color=BG_SURFACE,
            border_width=1,
            border_color=BORDER_SUBTLE,
        )
        screen_card.grid(row=0, column=1, sticky="nsew")
        screen_card.grid_columnconfigure(0, weight=1)
        screen_card.grid_rowconfigure(2, weight=1)

        sc_header = ctk.CTkFrame(screen_card, fg_color="transparent")
        sc_header.grid(row=0, column=0, sticky="ew", padx=16, pady=(10, 8))
        sc_header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            sc_header,
            text="FRAME CAPTURE PREVIEW",
            font=font(10, "bold"),
            text_color=TEXT_MUTED,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkButton(
            sc_header,
            text="Capture Frame",
            width=116,
            height=28,
            corner_radius=7,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            font=font(11, "bold"),
            command=self._cmd_screenshot,
        ).grid(row=0, column=1, sticky="e")

        make_divider(screen_card, vertical=False).grid(row=1, column=0, sticky="ew")

        self.preview_label = ctk.CTkLabel(
            screen_card,
            text="No frame captured yet\n\nLaunch LDPlayer and click 'Capture Frame'\nto verify ADB screen capture & pick coordinates.",
            text_color=TEXT_MUTED,
            font=font(11),
            fg_color=BG_INPUT,
            corner_radius=9,
            justify="center",
        )
        self.preview_label.grid(row=2, column=0, sticky="nsew", padx=14, pady=(14, 8))
        self.preview_label.bind("<Button-1>", self._on_preview_click)

        self.preview_hint_label = ctk.CTkLabel(
            screen_card,
            text="Tip: Click anywhere on a captured frame to pick Tap X / Y.",
            font=font(10),
            text_color=TEXT_MUTED,
        )
        self.preview_hint_label.grid(row=3, column=0, pady=(0, 10))

    # ==================== ACTIONS ====================
    def refresh_target_label(self):
        idx = self.get_selected_index()
        self.header_badge.configure(text=f"●  Target: Instance #{idx}")
        self._populate_install_dropdown()

    def _populate_install_dropdown(self):
        installs = self.controller.installations
        if not installs:
            self.install_combo.configure(values=["No LDPlayer found (Click Browse)"])
            self.install_combo.set("No LDPlayer found (Click Browse)")
            return

        labels = []
        selected_label = None
        current = self.controller.current_install
        self._install_label_map = {}
        for inst in installs:
            lbl = f"{inst.name} ({inst.install_dir}) — [{inst.instance_count} VM(s)]"
            labels.append(lbl)
            self._install_label_map[lbl] = inst
            if (
                current
                and os.path.normpath(inst.install_dir).lower()
                == os.path.normpath(current.install_dir).lower()
            ):
                selected_label = lbl

        self.install_combo.configure(values=labels)
        self.install_combo.set(selected_label or labels[0])

    def _on_install_selected(self, choice: str):
        inst = self._install_label_map.get(choice)
        if inst is None or inst is self.controller.current_install:
            return
        if self.on_install_changing:
            self.on_install_changing()
        self.controller.current_install = inst
        self.controller.reset_adb_cache()
        self.on_log(
            f"Switched LDPlayer installation to: {inst.name} ({inst.install_dir})"
        )
        self.on_refresh_instances()

    def _on_browse_install(self):
        folder = filedialog.askdirectory(
            parent=self,
            title="Select LDPlayer Installation Directory (containing ldconsole.exe & adb.exe)",
        )
        if not folder:
            return
        if not self.controller.is_valid_install_dir(folder):
            self.on_log(
                f"ERROR: '{folder}' does not contain ldconsole.exe and adb.exe!"
            )
            return
        norm_folder = os.path.normpath(folder).lower()
        current = self.controller.current_install
        is_same = (
            current is not None
            and os.path.normpath(current.install_dir).lower() == norm_folder
        )
        if not is_same and self.on_install_changing:
            self.on_install_changing()
        if self.controller.set_install_dir(folder):
            self._populate_install_dropdown()
            self.on_log(f"Added LDPlayer directory: {folder}")
            self.on_refresh_instances()
        else:
            self.on_log(
                f"ERROR: '{folder}' does not contain ldconsole.exe and adb.exe!"
            )

    def _run_action_async(self, fn, *args):
        def _worker():
            try:
                ok, msg = fn(*args)
            except Exception as e:
                ok, msg = False, f"Error: {e}"
            prefix = "OK" if ok else "WARN"
            self.on_log(f"[{prefix}] {msg}")
            self.on_refresh_instances()

        threading.Thread(target=_worker, daemon=True).start()

    def _cmd_launch(self):
        idx = self.get_selected_index()
        self.on_log(f"Launching LDPlayer instance #{idx}...")
        self._run_action_async(self.controller.launch_instance, idx, True)

    def _cmd_quit(self):
        idx = self.get_selected_index()
        self.on_log(f"Quitting LDPlayer instance #{idx}...")
        self._run_action_async(self.controller.quit_instance, idx)

    def _cmd_reboot(self):
        idx = self.get_selected_index()
        self.on_log(f"Rebooting LDPlayer instance #{idx}...")
        self._run_action_async(self.controller.reboot_instance, idx)

    def _cmd_enable_adb_config(self):
        idx = self.get_selected_index()
        self._run_action_async(self.controller.enable_adb_debug, idx)

    def _cmd_connect_adb(self):
        idx = self.get_selected_index()
        self.on_log(f"Connecting ADB to instance #{idx}...")
        self._run_action_async(self.controller.connect_adb, idx)

    def _cmd_tap(self):
        idx = self.get_selected_index()
        try:
            x = int(self.tap_x_entry.get().strip())
            y = int(self.tap_y_entry.get().strip())
        except ValueError:
            self.on_log("[ERROR] Tap X and Y must be integers.")
            return
        self._run_action_async(self.controller.tap, idx, x, y)

    def _cmd_use_in_macro(self):
        if self.on_apply_tap_coords is None:
            return
        try:
            x = int(self.tap_x_entry.get().strip())
            y = int(self.tap_y_entry.get().strip())
        except ValueError:
            self.on_log("[ERROR] Tap X and Y must be integers.")
            return
        self.on_apply_tap_coords(x, y)

    def _cmd_keyevent(self, keycode: int):
        idx = self.get_selected_index()
        self._run_action_async(self.controller.key_event, idx, keycode)

    def _cmd_shell(self):
        idx = self.get_selected_index()
        cmd = self.shell_entry.get().strip()
        if not cmd:
            return
        self.on_log(f"Running ADB shell on #{idx}: {cmd}")
        self._run_action_async(self.controller.adb_shell, idx, cmd)

    def _cmd_screenshot(self):
        idx = self.get_selected_index()
        if getattr(sys, "frozen", False):
            base_dir = os.path.dirname(sys.executable)
        else:
            base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        save_path = os.path.join(base_dir, "screenshots", f"ld_screen_{idx}.png")
        self.on_log(f"Capturing screenshot from instance #{idx}...")

        def _worker():
            ok, res = self.controller.capture_screenshot(idx, save_path)
            if ok:
                self.on_log(f"[OK] Screenshot saved: {res}")
                try:
                    self.after(0, lambda p=res: self._update_screenshot_preview(p))
                except Exception:
                    pass
            else:
                self.on_log(f"[WARN] Screenshot failed: {res}")

        threading.Thread(target=_worker, daemon=True).start()

    def _update_screenshot_preview(self, img_path: str):
        try:
            if not self.winfo_exists():
                return
            with Image.open(img_path) as raw_img:
                pil_img = raw_img.convert("RGB").copy()
            w, h = pil_img.size
            max_w, max_h = 350, 350
            scale = min(max_w / max(w, 1), max_h / max(h, 1))
            disp_w, disp_h = max(1, int(w * scale)), max(1, int(h * scale))
            self._preview_img_size = (w, h)
            self._preview_disp_size = (disp_w, disp_h)
            self._preview_ctk_image = ctk.CTkImage(
                light_image=pil_img, dark_image=pil_img, size=(disp_w, disp_h)
            )
            self.preview_label.configure(
                image=self._preview_ctk_image,
                text=f"{w} × {h} px",
                compound="bottom",
                cursor="crosshair",
            )
        except Exception as e:
            self.on_log(f"[ERROR] Preview load failed: {e}")

    def _on_preview_click(self, event):
        if not self._preview_img_size or not self._preview_disp_size:
            return
        img_w, img_h = self._preview_img_size
        disp_w, disp_h = self._preview_disp_size
        lbl_w = self.preview_label.winfo_width()
        lbl_h = self.preview_label.winfo_height()
        # Image is centered horizontally and slightly above bottom text
        offset_x = max(0, (lbl_w - disp_w) / 2)
        offset_y = max(0, (lbl_h - disp_h - 18) / 2)
        rel_x = event.x - offset_x
        rel_y = event.y - offset_y
        if 0 <= rel_x <= disp_w and 0 <= rel_y <= disp_h:
            tap_x = max(0, min(img_w - 1, int(round(rel_x * img_w / disp_w))))
            tap_y = max(0, min(img_h - 1, int(round(rel_y * img_h / disp_h))))
            self.tap_x_entry.delete(0, "end")
            self.tap_x_entry.insert(0, str(tap_x))
            self.tap_y_entry.delete(0, "end")
            self.tap_y_entry.insert(0, str(tap_y))
            self.preview_hint_label.configure(
                text=f"Picked coordinates: ({tap_x}, {tap_y}) — click 'Use in Macro' to apply",
                text_color=ACCENT_TEXT,
            )
