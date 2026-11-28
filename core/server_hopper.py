import threading
import time
from typing import Callable, Optional, Tuple


# Fixed Place ID for "Steal an Egg" — used automatically without user input
STEAL_AN_EGG_PLACE_ID = 107778070777162
ROBLOX_PACKAGE = "com.roblox.client"


class ServerHopper:
    """Handles launching Roblox -> Steal an Egg (and future Server Hop logic) on LDPlayer instances."""

    def __init__(self, controller, on_log: Callable[[str], None]):
        self.controller = controller
        self.on_log = on_log

    @staticmethod
    def _sleep_interruptible(
        stop_event: Optional[threading.Event],
        seconds: float,
        step_sec: float = 0.2,
    ) -> bool:
        """Sleeps up to `seconds`, returning False early if `stop_event` is set."""
        end_time = time.monotonic() + seconds
        while time.monotonic() < end_time:
            if stop_event is not None and stop_event.is_set():
                return False
            remaining = end_time - time.monotonic()
            time.sleep(min(step_sec, max(0.01, remaining)))
        return not (stop_event is not None and stop_event.is_set())

    def open_game(
        self,
        index: int,
        boot_timeout: float = 120.0,
        roblox_wait: float = 8.0,
        stop_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, str]:
        """
        Open Game Flow for an emulator instance:
        1. Launch emulator if it is not already running.
        2. Wait until Android is booted and ADB is ready.
        3. Open Roblox (com.roblox.client) and wait for it to initialize.
        4. Open Steal an Egg automatically via roblox://placeId=107778070777162.
        """
        if stop_event is not None and stop_event.is_set():
            return False, "Cancelled."

        # Step 1: Check emulator status and launch if stopped
        instances = self.controller.get_instances()
        if stop_event is not None and stop_event.is_set():
            return False, "Cancelled."
        inst = next((i for i in instances if i.index == index), None)
        if inst is None:
            msg = f"Instance #{index} not found."
            self.on_log(f"[OPEN GAME ERROR] {msg}")
            return False, msg

        if not inst.is_running:
            self.on_log(
                f"[OPEN GAME] Launching emulator #{index} ({inst.name})..."
            )
            ok, msg = self.controller.launch_instance(index, auto_enable_adb=True)
            if not ok:
                self.on_log(f"[OPEN GAME ERROR] {msg}")
                return False, msg
        else:
            self.on_log(
                f"[OPEN GAME] Emulator #{index} ({inst.name}) is already running."
            )

        if stop_event is not None and stop_event.is_set():
            return False, "Cancelled."

        # Step 2: Wait for Android & ADB ready
        self.on_log(
            f"[OPEN GAME] Waiting for emulator #{index} Android & ADB to be ready..."
        )
        ok, msg = self.controller.wait_until_ready(
            index, timeout=boot_timeout, stop_event=stop_event
        )
        if not ok:
            self.on_log(f"[OPEN GAME ERROR] {msg}")
            return False, msg
        self.on_log(f"[OPEN GAME] Emulator #{index} is ready.")

        if stop_event is not None and stop_event.is_set():
            return False, "Cancelled."

        # Step 3: Open Roblox and wait for foreground + initialization
        self.on_log(f"[OPEN GAME] Opening Roblox ({ROBLOX_PACKAGE}) on instance #{index}...")
        ok, msg = self.controller.launch_app(
            index, ROBLOX_PACKAGE, stop_event=stop_event
        )
        if not ok:
            self.on_log(f"[OPEN GAME ERROR] {msg}")
            return False, msg

        # Poll up to 20s for Roblox to reach foreground
        fg_deadline = time.monotonic() + 20.0
        reached_fg = False
        while time.monotonic() < fg_deadline:
            if stop_event is not None and stop_event.is_set():
                return False, "Cancelled."
            if self.controller.is_app_foreground(index, ROBLOX_PACKAGE, stop_event=stop_event):
                reached_fg = True
                break
            if not self._sleep_interruptible(stop_event, 1.0):
                return False, "Cancelled."

        if not reached_fg:
            self.on_log(
                f"[OPEN GAME WARN] Roblox did not confirm foreground within 20s on instance #{index}; continuing with deep link..."
            )

        self.on_log(
            f"[OPEN GAME] Waiting {int(roblox_wait)}s for Roblox to initialize on instance #{index}..."
        )
        if not self._sleep_interruptible(stop_event, roblox_wait):
            return False, "Cancelled."

        if stop_event is not None and stop_event.is_set():
            return False, "Cancelled."

        # Step 4: Launch Steal an Egg automatically via deep link
        deep_link = f"roblox://placeId={STEAL_AN_EGG_PLACE_ID}"
        self.on_log(
            f"[OPEN GAME] Opening Steal an Egg (Place ID: {STEAL_AN_EGG_PLACE_ID}) on instance #{index}..."
        )
        ok, msg = self.controller.open_deep_link(
            index, deep_link, stop_event=stop_event
        )
        if not ok:
            self.on_log(f"[OPEN GAME ERROR] {msg}")
            return False, msg

        self.on_log(
            f"[OPEN GAME] Steal an Egg launched on instance #{index}! Wait for game world to load."
        )
        return True, f"Steal an Egg launched on instance #{index}."
