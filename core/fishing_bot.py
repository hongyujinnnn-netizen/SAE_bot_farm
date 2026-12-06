import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw


@dataclass
class FishingConfig:
    hold_seconds: float = 1.2
    wait_timeout_seconds: float = 15.0
    click_count: int = 15
    click_interval_ms: int = 80
    keep_clicking_while_visible: bool = True
    cooldown_seconds: float = 3
    cast_x: int = 800
    cast_y: int = 450


class ClickFastDetector:
    """
    Fast detector for 'Tap Fast! (000)' / 'Click Fast! (000)' minigame bar.

    Covers both LDPlayer mobile layout (y ~ 0.75..0.88) and PC layout (y ~ 0.82..0.93):
    1. Lime-Green Progress Bar Fill: x in [0.200, 0.560], y in [0.790, 0.930]
    2. Red 'STOP' Octagon Badge:     x in [0.690, 0.800], y in [0.800, 0.940]
    3. White 'Tap/Click Fast!' Text: x in [0.360, 0.590], y in [0.745, 0.870]
    """

    BAR_BOX = (0.200, 0.790, 0.560, 0.930)
    FULL_BAR_BOX = (0.200, 0.785, 0.800, 0.940)
    STOP_BOX = (0.690, 0.800, 0.800, 0.940)
    TEXT_BOX = (0.360, 0.745, 0.590, 0.870)

    @staticmethod
    def _scan_box_bytes(img: Image.Image, box: Tuple[float, float, float, float]) -> Tuple[bytes, int]:
        w, h = img.size
        crop = img.crop(
            (int(w * box[0]), int(h * box[1]), int(w * box[2]), int(h * box[3]))
        )
        cw, ch = crop.size
        if cw > 4 and ch > 4:
            nearest = getattr(Image, "Resampling", Image).NEAREST
            crop = crop.resize((cw // 2, ch // 2), nearest)
        data = crop.tobytes()
        return data, max(1, len(data) // 3)

    @classmethod
    def detect(
        cls, img: Image.Image, annotate: bool = False
    ) -> Tuple[bool, str, Image.Image]:
        w, h = img.size
        if w < 100 or h < 100:
            return False, "Invalid image size", img

        rgb_img = img.convert("RGB") if img.mode != "RGB" else img

        # 1. Lime-Green Progress Bar region
        bar_data, bar_total = cls._scan_box_bytes(rgb_img, cls.BAR_BOX)
        green_count = 0
        for i in range(0, len(bar_data), 3):
            r, g, b = bar_data[i], bar_data[i + 1], bar_data[i + 2]
            if g >= 175 and 50 <= r <= 195 and b <= 95 and (g - b) >= 95:
                green_count += 1
        green_ratio = green_count / bar_total

        # 2. Red 'STOP' badge region
        stop_data, stop_total = cls._scan_box_bytes(rgb_img, cls.STOP_BOX)
        red_count = 0
        for i in range(0, len(stop_data), 3):
            r, g, b = stop_data[i], stop_data[i + 1], stop_data[i + 2]
            if r >= 170 and g <= 90 and b <= 90 and (r - g) >= 90:
                red_count += 1
        red_ratio = red_count / stop_total

        # 3. White 'Tap Fast!' / 'Click Fast!' text region
        text_data, text_total = cls._scan_box_bytes(rgb_img, cls.TEXT_BOX)
        white_count = 0
        for i in range(0, len(text_data), 3):
            r, g, b = text_data[i], text_data[i + 1], text_data[i + 2]
            if r >= 220 and g >= 220 and b >= 220:
                white_count += 1
        white_ratio = white_count / text_total

        # Calibrated to detect immediately on the very first (000) frame
        detected = (
            (green_ratio >= 0.018 and red_ratio >= 0.025)
            or (green_ratio >= 0.018 and white_ratio >= 0.030)
            or (red_ratio >= 0.025 and white_ratio >= 0.030)
        )

        metrics = (
            f"ClickFast={'YES' if detected else 'NO'} "
            f"(GreenBar:{green_ratio*100:.1f}%, RedSTOP:{red_ratio*100:.1f}%, Text:{white_ratio*100:.1f}%)"
        )

        if not annotate:
            return detected, metrics, img

        annotated = rgb_img.copy()
        draw = ImageDraw.Draw(annotated)
        fx1, fy1, fx2, fy2 = (
            int(w * cls.FULL_BAR_BOX[0]),
            int(h * cls.FULL_BAR_BOX[1]),
            int(w * cls.FULL_BAR_BOX[2]),
            int(h * cls.FULL_BAR_BOX[3]),
        )
        sx1, sy1, sx2, sy2 = (
            int(w * cls.STOP_BOX[0]),
            int(h * cls.STOP_BOX[1]),
            int(w * cls.STOP_BOX[2]),
            int(h * cls.STOP_BOX[3]),
        )
        tx1, ty1, tx2, ty2 = (
            int(w * cls.TEXT_BOX[0]),
            int(h * cls.TEXT_BOX[1]),
            int(w * cls.TEXT_BOX[2]),
            int(h * cls.TEXT_BOX[3]),
        )
        main_color = "#00FF66" if detected else "#88C0D0"
        draw.rectangle([fx1, fy1, fx2, fy2], outline=main_color, width=4)
        draw.rectangle([sx1, sy1, sx2, sy2], outline="#FF4444", width=3)
        draw.rectangle([tx1, ty1, tx2, ty2], outline="#FFEB3B", width=2)
        return detected, metrics, annotated


class FishingBot:
    """Runs the Hold -> Wait for 'Click Fast!' -> 15 Fast Clicks -> Repeat loop."""

    LOG_TAG = "FISHING"
    FARM_NAME = "Fishing Farm"
    MODE = "fishing"

    def __init__(
        self,
        controller,
        on_log: Callable[[str], None],
        on_state_change: Callable[[str, int, int], None],
    ):
        self.controller = controller
        self.on_log = on_log
        self.on_state_change = on_state_change

        self.config = FishingConfig()
        self.running = False
        self.target_index: Optional[int] = None
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._worker_thread: Optional[threading.Thread] = None

        self.loop_count = 0
        self.catch_count = 0
        self.current_state = "IDLE"
        self._last_emitted: Tuple[str, int, int] = ("IDLE", 0, 0)

    def _emit_state(self, state: str, loops: int, catches: int, force: bool = False):
        with self._lock:
            payload = (state, loops, catches)
            if not force and payload == self._last_emitted:
                return
            self._last_emitted = payload
        try:
            self.on_state_change(state, loops, catches)
        except Exception:
            pass

    def _set_worker_state(
        self,
        stop_event: threading.Event,
        state: str,
        force: bool = False,
    ):
        with self._lock:
            if (
                self._worker_thread is not threading.current_thread()
                or stop_event.is_set()
            ):
                return
            self.current_state = state
            payload = (state, self.loop_count, self.catch_count)
            if not force and payload == self._last_emitted:
                return
            self._last_emitted = payload
        try:
            self.on_state_change(*payload)
        except Exception:
            pass

    def get_snapshot(self) -> Tuple[bool, str, int, int]:
        with self._lock:
            return (
                self.running,
                self.current_state,
                self.loop_count,
                self.catch_count,
            )

    def start(self, index: int, config: FishingConfig, wait_for: Optional[List[threading.Thread]] = None):
        with self._lock:
            if self.running:
                return
            # Signal any lingering old worker to stop. Don't join() here: start() runs on the
            # Tk main thread, and the old worker's log/state callbacks need the main thread,
            # so joining would freeze the UI. Each worker has its own stop_event, and the new
            # worker waits briefly for previous workers in the background before touching ADB.
            self._stop_event.set()
            prev_threads = [t for t in (wait_for or []) if t is not None]
            if self._worker_thread is not None:
                prev_threads.append(self._worker_thread)

            self.target_index = index
            self.config = config
            self.running = True
            self.current_state = "CONNECTING ADB..."
            stop_event = threading.Event()
            self._stop_event = stop_event
            worker = threading.Thread(
                target=self._run_loop,
                args=(index, config, stop_event, prev_threads),
                daemon=True,
            )
            self._worker_thread = worker
            loops = self.loop_count
            catches = self.catch_count
            self._last_emitted = ("CONNECTING ADB...", loops, catches)
            worker.start()

        try:
            self.on_state_change("CONNECTING ADB...", loops, catches)
        except Exception:
            pass

    def stop(self):
        with self._lock:
            if not self.running:
                return
            tag = f" #{self.target_index}" if self.target_index is not None else ""
            self._stop_event.set()
            self.running = False
            self.current_state = "STOPPED"
            loops = self.loop_count
            catches = self.catch_count
            self._last_emitted = ("STOPPED", loops, catches)

        self.on_log(f"[{self.LOG_TAG}{tag}] Stopping {self.FARM_NAME} loop...")
        try:
            self.on_state_change("STOPPED", loops, catches)
        except Exception:
            pass

    @staticmethod
    def _sleep_interruptible(
        stop_event: threading.Event, seconds: float, step_sec: float = 0.1
    ) -> bool:
        """Sleeps up to `seconds`, returning False early if stopped."""
        end_time = time.monotonic() + seconds
        while time.monotonic() < end_time:
            if stop_event.is_set():
                return False
            remaining = end_time - time.monotonic()
            time.sleep(min(step_sec, max(0.01, remaining)))
        return not stop_event.is_set()

    @staticmethod
    def _wait_previous_workers(
        stop_event: threading.Event,
        prev_threads: Optional[List[threading.Thread]],
        max_wait: float = 3.0,
    ) -> bool:
        """Waits (bounded) for older workers on this instance to exit. False if stopped meanwhile."""
        if not prev_threads:
            return not stop_event.is_set()
        if isinstance(prev_threads, threading.Thread):
            prev_threads = [prev_threads]
        end = time.monotonic() + max_wait
        for t in prev_threads:
            while t.is_alive() and time.monotonic() < end:
                if stop_event.is_set():
                    return False
                time.sleep(0.05)
        return not stop_event.is_set()

    def _run_loop(
        self,
        index: int,
        cfg: FishingConfig,
        stop_event: threading.Event,
        prev_threads: Optional[List[threading.Thread]] = None,
    ):
        try:
            if not self._wait_previous_workers(stop_event, prev_threads):
                return

            self.on_log(
                f"[FISHING #{index}] Started | Hold: {cfg.hold_seconds:.1f}s | "
                f"Fast Clicks: {cfg.click_count}x | Pos: ({cfg.cast_x}, {cfg.cast_y})"
            )

            # Ensure ADB is connected before starting
            ok_conn, conn_msg = self.controller.connect_adb(
                index, stop_event=stop_event
            )
            if not ok_conn:
                if not stop_event.is_set():
                    self.on_log(f"[FISHING #{index} ERROR] {conn_msg}")
                    self.on_log(
                        f"[FISHING #{index}] Cannot start without an active ADB connection."
                    )
                stop_event.set()

            while not stop_event.is_set():
                with self._lock:
                    self.loop_count += 1
                    loop_num = self.loop_count
                hold_ms = int(cfg.hold_seconds * 1000)

                # ==================== STEP 1: HOLD TO CAST ====================
                self._set_worker_state(
                    stop_event, f"HOLDING CAST ({cfg.hold_seconds:.1f}s)", force=True
                )
                self.on_log(
                    f"[#{index}][Loop #{loop_num}] Step 1: Holding at ({cfg.cast_x}, {cfg.cast_y}) for {cfg.hold_seconds:.1f}s..."
                )

                hold_done = threading.Event()
                hold_result = [False, ""]

                def _do_hold():
                    try:
                        ok, msg = self.controller.hold(
                            index,
                            cfg.cast_x,
                            cfg.cast_y,
                            hold_ms,
                            stop_event=stop_event,
                        )
                        hold_result[0] = ok
                        hold_result[1] = msg
                    except Exception as exc:
                        hold_result[0] = False
                        hold_result[1] = str(exc)
                    finally:
                        hold_done.set()

                hold_thread = threading.Thread(target=_do_hold, daemon=True)
                hold_thread.start()

                start_hold = time.monotonic()
                while not hold_done.is_set():
                    if stop_event.is_set():
                        break
                    elapsed = time.monotonic() - start_hold
                    rem = max(0.0, cfg.hold_seconds - elapsed)
                    self._set_worker_state(stop_event, f"HOLDING CAST ({rem:.1f}s left)")
                    time.sleep(0.2)

                if stop_event.is_set():
                    hold_thread.join(timeout=1.0)
                    break

                if not hold_result[0]:
                    self.on_log(f"[FISHING #{index} ERROR] {hold_result[1]}")
                    if not self._sleep_interruptible(stop_event, 2.0):
                        break
                    continue

                # ==================== STEP 2: WAIT FOR 'CLICK FAST!' ====================
                self._set_worker_state(
                    stop_event, "WAITING FOR 'CLICK FAST!'", force=True
                )
                self.on_log(
                    f"[#{index}][Loop #{loop_num}] Step 2: Scanning screen for 'Click Fast!' (max {cfg.wait_timeout_seconds:.1f}s)..."
                )

                wait_start = time.monotonic()
                last_wait_emit = wait_start - 1.0
                detected_click_fast = False
                capture_fail_count = 0

                while (time.monotonic() - wait_start) < cfg.wait_timeout_seconds:
                    if stop_event.is_set():
                        break

                    now = time.monotonic()
                    if (now - last_wait_emit) >= 0.25:
                        elapsed_wait = now - wait_start
                        self._set_worker_state(
                            stop_event,
                            f"WAITING FOR 'CLICK FAST!' ({elapsed_wait:.1f}s / {cfg.wait_timeout_seconds:.0f}s)",
                        )
                        last_wait_emit = now

                    ok_img, img, err_img = self.controller.capture_pil_image(index)
                    if ok_img and img is not None:
                        capture_fail_count = 0
                        is_cf, _, _ = ClickFastDetector.detect(
                            img, annotate=False
                        )
                        if is_cf:
                            detected_click_fast = True
                            self.on_log(
                                f"[#{index}][Loop #{loop_num}] 'Click Fast!' DETECTED!"
                            )
                            break
                    else:
                        capture_fail_count += 1
                        if capture_fail_count == 3:
                            self.on_log(
                                f"[FISHING #{index} WARN] Screen capture failing: {err_img or 'Unknown error'}"
                            )
                        if not self._sleep_interruptible(stop_event, 0.15, step_sec=0.05):
                            break
                        continue

                    time.sleep(0.02)

                if stop_event.is_set():
                    break

                # ==================== STEP 3: RAPID CLICK 15 TIMES ====================
                if detected_click_fast:
                    burst_num = 0
                    click_succeeded = False
                    while not stop_event.is_set():
                        burst_num += 1
                        self._set_worker_state(
                            stop_event,
                            f"CLICKING FAST! ({cfg.click_count}x Burst #{burst_num})",
                            force=True,
                        )
                        self.on_log(
                            f"[#{index}][Loop #{loop_num}] Step 3: Sending {cfg.click_count} fast clicks at ({cfg.cast_x}, {cfg.cast_y})..."
                        )
                        ok_click, click_msg = self.controller.fast_click(
                            index,
                            cfg.cast_x,
                            cfg.cast_y,
                            count=cfg.click_count,
                            interval_ms=cfg.click_interval_ms,
                            stop_event=stop_event,
                        )
                        if not ok_click:
                            if not stop_event.is_set():
                                self.on_log(f"[FISHING #{index} WARN] {click_msg}")
                            break

                        click_succeeded = True

                        if not cfg.keep_clicking_while_visible or burst_num >= 4:
                            break

                        # Check if 'Click Fast!' bar is still visible
                        ok_img, img, _ = self.controller.capture_pil_image(index)
                        if ok_img and img is not None:
                            still_cf, _, _ = ClickFastDetector.detect(
                                img, annotate=False
                            )
                            if not still_cf:
                                break
                        else:
                            break

                    if click_succeeded and not stop_event.is_set():
                        with self._lock:
                            self.catch_count += 1
                            catches_now = self.catch_count
                        self.on_log(
                            f"[#{index}][Loop #{loop_num}] Completed fast clicks! Catches: {catches_now}"
                        )
                else:
                    self.on_log(
                        f"[#{index}][Loop #{loop_num}] Did not see 'Click Fast!' within {cfg.wait_timeout_seconds:.1f}s. Recasting..."
                    )

                if stop_event.is_set():
                    break

                # ==================== STEP 4: COOLDOWN BEFORE NEXT LOOP ====================
                self._set_worker_state(
                    stop_event, f"COOLDOWN ({cfg.cooldown_seconds:.1f}s)", force=True
                )
                if not self._sleep_interruptible(stop_event, cfg.cooldown_seconds):
                    break
        except Exception as exc:
            self.on_log(f"[FISHING #{index} ERROR] Unexpected error: {exc}")
        finally:
            emit_idle = False
            loops = 0
            catches = 0
            with self._lock:
                if self._worker_thread is threading.current_thread():
                    self.running = False
                    self.current_state = "IDLE"
                    loops = self.loop_count
                    catches = self.catch_count
                    self._last_emitted = ("IDLE", loops, catches)
                    emit_idle = True
            if emit_idle:
                try:
                    self.on_state_change("IDLE", loops, catches)
                except Exception:
                    pass
            self.on_log(f"[FISHING #{index}] Fishing Farm stopped.")


class MultiFishingManager:
    """
    Manages independent farm workers across multiple LDPlayer instances in parallel.

    Supports every farm mode: a `FishingConfig` starts a FishingBot, a
    `SwitchHitConfig` starts a SwitchHitBot. Each instance runs one worker at a time.
    """

    def __init__(
        self,
        controller,
        on_log: Callable[[str], None],
        on_state_change: Callable[[int, str, int, int], None],
    ):
        self.controller = controller
        self.on_log = on_log
        self.on_state_change = on_state_change
        self._lock = threading.Lock()
        # One bot per (instance, mode) so each mode keeps its own counters.
        self._bots: Dict[int, Dict[str, FishingBot]] = {}
        self._active_mode: Dict[int, str] = {}

    @staticmethod
    def _bot_class_for(config) -> type:
        from core.switch_hit_bot import SwitchHitBot, SwitchHitConfig

        if isinstance(config, SwitchHitConfig):
            return SwitchHitBot
        return FishingBot

    def _active_bot(self, index: int) -> Optional[FishingBot]:
        """Returns the running bot for an instance, else the most recently started one."""
        with self._lock:
            mode_bots = dict(self._bots.get(index, {}))
            active_mode = self._active_mode.get(index)
        for bot in mode_bots.values():
            if bot.get_snapshot()[0]:
                return bot
        return mode_bots.get(active_mode) if active_mode else None

    def _all_bots(self) -> List[FishingBot]:
        with self._lock:
            return [b for mode_bots in self._bots.values() for b in mode_bots.values()]

    def start(self, index: int, config) -> bool:
        bot_cls = self._bot_class_for(config)
        with self._lock:
            mode_bots = self._bots.setdefault(index, {})
            for other in mode_bots.values():
                if type(other) is not bot_cls and other.get_snapshot()[0]:
                    running_name = other.FARM_NAME
                    break
            else:
                running_name = None
            if running_name is None:
                bot = mode_bots.get(bot_cls.MODE)
                if bot is None:
                    bot = bot_cls(
                        controller=self.controller,
                        on_log=self.on_log,
                        on_state_change=lambda state, loops, catches, idx=index: self.on_state_change(
                            idx, state, loops, catches
                        ),
                    )
                    mode_bots[bot_cls.MODE] = bot
                # A just-stopped worker of another mode may still be finishing its ADB command;
                # the new worker waits for it so the two never send input at the same time.
                wait_for = [
                    o._worker_thread
                    for o in mode_bots.values()
                    if o is not bot and o._worker_thread is not None and o._worker_thread.is_alive()
                ]
                self._active_mode[index] = bot_cls.MODE
        if running_name is not None:
            self.on_log(
                f"[WARN] Instance #{index} is already running {running_name}. Stop it first."
            )
            return False
        bot.start(index, config, wait_for=wait_for)
        return True

    def get_mode(self, index: int) -> Optional[str]:
        bot = self._active_bot(index)
        return bot.MODE if bot is not None else None

    def stop(self, index: int):
        with self._lock:
            bots = list(self._bots.get(index, {}).values())
        for bot in bots:
            bot.stop()

    def stop_all(self):
        for bot in self._all_bots():
            bot.stop()

    def is_running(self, index: int) -> bool:
        bot = self._active_bot(index)
        return bot.get_snapshot()[0] if bot is not None else False

    def any_running(self) -> bool:
        return any(bot.get_snapshot()[0] for bot in self._all_bots())

    def running_indices(self) -> List[int]:
        with self._lock:
            indices = list(self._bots.keys())
        return sorted(idx for idx in indices if self.is_running(idx))

    def get_state(self, index: int) -> str:
        bot = self._active_bot(index)
        return bot.get_snapshot()[1] if bot is not None else "IDLE"

    def get_catches(self, index: int, mode: Optional[str] = None) -> int:
        """Count for the instance's active mode, or for a specific `mode`."""
        if mode is None:
            bot = self._active_bot(index)
        else:
            with self._lock:
                bot = self._bots.get(index, {}).get(mode)
        return bot.get_snapshot()[3] if bot is not None else 0

    def total_catches(self, mode: Optional[str] = None) -> int:
        """Total catches/cycles across instances, optionally only for one mode."""
        return sum(
            bot.get_snapshot()[3]
            for bot in self._all_bots()
            if mode is None or bot.MODE == mode
        )
