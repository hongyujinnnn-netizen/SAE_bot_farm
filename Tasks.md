# Tasks — Open Game & Server Hop Features (Steal an Egg)

Goal:
1. **Open Game (on Emulator Instances):** One-click button on each LDPlayer instance card that launches the emulator (if stopped), waits for Android & ADB to be ready, opens Roblox, and automatically launches **Steal an Egg** (`STEAL_AN_EGG_PLACE_ID = 107778070777162`).
2. **Server Hop:** Automatically move the Roblox client running inside an LDPlayer instance to a different public server of **Steal an Egg**, either on demand ("Hop Now") or on a schedule, and then resume the fishing bot.

---

## Overview

### A. Open Game Flow (per Emulator Instance) ✅ COMPLETED
```
[Click "Open Game" on Instance Card]
        │
        ▼
[Is emulator running?] ── No ──▶ [launch_instance(index)]
        │ Yes                           │
        ▼                               ▼
[Wait for Android Ready + ADB connected + boot_completed]
        │
        ▼
[Open Roblox (com.roblox.client)] → [Wait for Roblox to initialize]
        │
        ▼
[am start -d "roblox://placeId=107778070777162"]
        │
        ▼
[Wait until Steal an Egg is loaded] → [Ready to Farm]
```

### B. Server Hop Flow
```
[Fishing loop running]
        │  (timer reached / condition met / "Hop Now" clicked)
        ▼
[Pause fishing bot]
        ▼
[Fetch public server list]  ← games.roblox.com API (107778070777162)
        ▼
[Pick target server]        ← filter: not full, not visited recently, player-count rule
        ▼
[force-stop Roblox] → [am start roblox://placeId=107778070777162&gameInstanceId=…]
        ▼
[Wait until game loaded]    ← screenshot detection
        ▼
[Resume fishing bot]
```

New / changed files:

| File | Change |
|------|--------|
| `core/server_hopper.py` | **NEW** — `STEAL_AN_EGG_PLACE_ID`, `open_game()` sequence, server list fetching, server selection, hop logic |
| `core/ld_controller.py` | Add helpers: `wait_until_ready`, `launch_app`, `force_stop_app`, `open_deep_link`, `is_app_foreground` |
| `core/fishing_bot.py` | Add pause/resume hooks + auto-hop trigger inside the loop |
| `ui/app_window.py` | Add **"Open Game"** button on each Emulator Instance card + **"Server Hop"** settings card & **"Hop Now"** button |
| `requirements` / `SAE_Farm.spec` | Add `requests` (if not already bundled) |

---

## Phase 1 — Research & Constants

- [x] **1.1 Hardcode the Place ID of "Steal an Egg"** ✅ known: **`107778070777162`**
  - Store as a constant in `core/server_hopper.py`:
    ```python
    STEAL_AN_EGG_PLACE_ID = 107778070777162  # fixed — used automatically, no user input
    ```
  - The Place ID is **not** shown or editable in the UI. Every hop always targets this game.
  - If the game ever changes Place ID, only this one constant needs to be updated.
- [ ] **1.2 Confirm the Roblox Android package name**
  - Run `adb shell pm list packages | findstr roblox` on the LDPlayer instance.
  - Expected: `com.roblox.client`. Store as `ROBLOX_PACKAGE`.
- [ ] **1.3 Manually test the deep link** (before writing code)
  - `adb -s <serial> shell am force-stop com.roblox.client`
  - `adb -s <serial> shell am start -a android.intent.action.VIEW -d "roblox://placeId=107778070777162&gameInstanceId=<JOB_ID>"`
  - Verify the client opens and joins the exact server. Note any popup/"Join" button that appears (needed for Phase 3.6).
  - Fallback link to test if the first fails: `https://www.roblox.com/games/start?placeId=107778070777162&gameInstanceId=<JOB_ID>`
- [ ] **1.4 Manually test the server list API** in a browser:
  - https://games.roblox.com/v1/games/107778070777162/servers/Public?sortOrder=Asc&limit=100
  - Confirm response fields: `data[].id` (JobId), `data[].playing`, `data[].maxPlayers`, `data[].ping`, `nextPageCursor`.

---

## Phase 2 — `core/server_hopper.py` (NEW)

- [ ] **2.1 Data classes**
  ```python
  @dataclass
  class ServerInfo:
      job_id: str
      playing: int
      max_players: int
      ping: int = 0

      @property
      def is_full(self) -> bool: ...

  @dataclass
  class HopConfig:
      # place_id is NOT a user setting — always STEAL_AN_EGG_PLACE_ID
      mode: str = "low"            # "low" | "high" | "random"
      min_players: int = 1
      max_players: int = 100       # upper bound on players in target server
      auto_hop_enabled: bool = False
      hop_every_minutes: float = 30.0
      load_timeout_seconds: float = 60.0
      recent_history_size: int = 20
  ```
- [ ] **2.2 `fetch_servers(max_pages=3) -> List[ServerInfo]`**
  - Always requests `STEAL_AN_EGG_PLACE_ID` (no place_id parameter needed).
  - Use `requests.get` with a timeout (e.g. 10 s) and a normal User-Agent.
  - Follow `nextPageCursor` up to `max_pages`.
  - Handle errors:
    - HTTP **429** → wait (exponential backoff: 2 s, 4 s, 8 s), retry max 3 times, then return what was collected.
    - Network error / non-200 → log and return `[]`.
- [ ] **2.3 Server list cache**
  - Cache the result for ~60 s (`_cache: Tuple[float, List[ServerInfo]]`) so multiple instances / repeated hops don't spam the API.
  - Make the cache thread-safe with a `threading.Lock`.
- [ ] **2.4 Recently-visited history**
  - Keep a `deque(maxlen=recent_history_size)` of JobIds joined **per instance index** (`Dict[int, deque]`).
  - Always skip the last joined JobId (= current server).
- [ ] **2.5 `pick_server(servers, config, instance_index) -> Optional[ServerInfo]`**
  - Filter: not full (`playing < max_players`, leave at least 1 slot), `min_players <= playing <= config.max_players`, not in history.
  - Sort by mode:
    - `low` → ascending `playing` (fewer players)
    - `high` → descending `playing`
    - `random` → `random.choice`
  - If nothing left after filtering → clear history once and retry; still nothing → return `None`.
- [ ] **2.6 `ServerHopper` class** (`open_game()` ✅ completed; `hop()` pending)
  ```python
  class ServerHopper:
      def __init__(self, controller, on_log): ...
      def open_game(self, index: int,
                    boot_timeout: float = 120.0,
                    roblox_wait: float = 8.0,
                    load_timeout: float = 60.0,
                    stop_event: Optional[threading.Event] = None) -> Tuple[bool, str]: ...
      def hop(self, index: int, config: HopConfig,
              stop_event: Optional[threading.Event] = None) -> Tuple[bool, str]: ...
  ```
  `open_game()` steps (for Emulator Instance "Open Game" button):
  1. Check instance status via `controller.get_instances()`.
     - If not running → call `controller.launch_instance(index, auto_enable_adb=True)` and log `"[OPEN GAME] Launching emulator #<index>..."`.
  2. Wait until emulator is ready (`controller.wait_until_ready(index, timeout=boot_timeout, stop_event=stop_event)`):
     - Polls `is_android_ready == True`, connects ADB (`connect_adb(index)`), and verifies `getprop sys.boot_completed` returns `1`.
     - If timeout → return `(False, "Emulator boot timeout")`.
  3. Open Roblox app (`controller.launch_app(index, ROBLOX_PACKAGE)`):
     - Log `"[OPEN GAME] Opening Roblox..."`.
     - Wait until Roblox is in foreground (`is_app_foreground`) + `roblox_wait` seconds so Roblox finishes initializing its home/session.
  4. Open **Steal an Egg** automatically via deep link (no user input):
     - `url = f"roblox://placeId={STEAL_AN_EGG_PLACE_ID}"`
     - Call `controller.open_deep_link(index, url)` and log `"[OPEN GAME] Launching Steal an Egg (107778070777162)..."`.
  5. Wait until the game finishes loading (`wait_until_loaded(index, load_timeout, stop_event)`).
  6. Return `(True, "Steal an Egg opened and ready")`.

  `hop()` steps:
  1. `fetch_servers()` (cached)
  2. `pick_server()` → if `None`, return `(False, "No suitable server")`
  3. `controller.force_stop_app(index, ROBLOX_PACKAGE)`; sleep ~1.5 s
  4. Build the URL automatically and open it:
     `url = f"roblox://placeId={STEAL_AN_EGG_PLACE_ID}&gameInstanceId={server.job_id}"`
     → `controller.open_deep_link(index, url)`
  5. `wait_until_loaded(index, timeout)` (Phase 3)
  6. On success → add JobId to history, log `"[HOP] Joined server <job_id> (<playing>/<max>)"`
  7. On failure → log and try the next candidate (max 3 attempts per hop)
  - All sleeps must be interruptible via `stop_event` (reuse the `_sleep_interruptible` pattern from `fishing_bot.py`).

---

## Phase 3 — `core/ld_controller.py` helpers + Load Detection

- [x] **3.1 `wait_until_ready(index, timeout=120.0, stop_event=None) -> Tuple[bool, str]`**
  - Poll every ~2 s until `timeout`:
    1. Check `get_instances()` for `inst.is_android_ready`.
    2. Call `connect_adb(index)`.
    3. Run `adb_shell(index, "getprop sys.boot_completed")` and check output == `"1"`.
  - Return `(True, "Emulator ready")` once all 3 pass, or `(False, "Timed out waiting for emulator")`.
- [x] **3.2 `launch_app(index, package) -> Tuple[bool, str]`**
  - `self.adb_shell(index, f"monkey -p {package} -c android.intent.category.LAUNCHER 1")`
  - Used to open Roblox cleanly before firing the game deep link.
- [x] **3.3 `force_stop_app(index, package) -> Tuple[bool, str]`**
  - `self.adb_shell(index, f"am force-stop {package}")`
- [x] **3.4 `open_deep_link(index, url) -> Tuple[bool, str]`**
  - `self.adb_shell(index, f'am start -a android.intent.action.VIEW -d "{url}"')`
  - Quote the URL properly — `&` must not be interpreted by the Android shell.
- [x] **3.5 `is_app_foreground(index, package) -> bool`**
  - `adb_shell(index, "dumpsys window | grep mCurrentFocus")` and check `package` in output.
- [ ] **3.6 `wait_until_loaded(index, timeout)` (in `server_hopper.py`)**
  - Loop every ~2 s until timeout:
    1. Roblox in foreground? (`is_app_foreground`)
    2. Screenshot via `controller.capture_pil_image(index)`
    3. Detect "in game" state. Options (pick the simplest that works):
       - Loading screen is gone (mostly dark/solid image → no longer).
       - A known in-game HUD element is visible (pixel/color check like `ClickFastDetector`).
    4. If a "Join"/"Open" popup is detected → `controller.tap()` at its position.
    5. If an error dialog is detected ("Server is full", "Disconnected", error code) → return `False` so `hop()` tries another server.
  - Save a debug screenshot to `screenshots/hop_fail_<time>.png` on timeout.
- [ ] **3.7 Calibrate detection** using real screenshots in `screenshots/` (loading screen, in-game HUD, full-server error, join popup).

---

## Phase 4 — Integrate with `core/fishing_bot.py`

- [ ] **4.1 Inject the hopper**
  - `FishingBot.__init__(..., hopper: Optional[ServerHopper] = None)`
  - `FishingBot.start(index, config, hop_config: Optional[HopConfig] = None)`
- [ ] **4.2 Auto-hop timer**
  - Record `self._last_hop_time = time.time()` when the loop starts.
  - At the **start of each loop iteration** (safe point, not in the middle of a cast/fast-click):
    if `hop_config.auto_hop_enabled` and elapsed ≥ `hop_every_minutes * 60` → call hop.
- [ ] **4.3 Hop during loop**
  - `self._set_state("SERVER HOPPING")`
  - `ok, msg = self.hopper.hop(index, hop_config, stop_event)`
  - After success: wait a few seconds for the character to spawn, then continue the loop.
  - After failure: log warning, reset timer, keep fishing on current server (do not stop the bot).
- [ ] **4.4 Manual "Hop Now" request**
  - Add `request_hop()` that sets a `threading.Event` (`self._hop_requested`).
  - The loop checks this flag at the same safe point as 4.2.
  - If the bot is **not running**, the UI calls `hopper.hop()` directly in a worker thread.
- [ ] **4.5 Stats**
  - Add `self.hop_count`; include it in `on_state_change` or log output.

---

## Phase 5 — UI (`ui/app_window.py`)

- [x] **5.1 "Open Game" button on each Emulator Instance card** (in `_render_instances`)
  - Add an **"Open Game"** button (`RBX_BLUE`) beside the `Select` / `✓ Active` button on every instance card.
  - Clicking it runs `hopper.open_game(inst.index)` in a background thread (never blocks Tk):
    1. Launches the emulator if stopped, waits for Android & ADB ready.
    2. Opens Roblox (`com.roblox.client`) and waits for it to initialize.
    3. Automatically launches **Steal an Egg** (`STEAL_AN_EGG_PLACE_ID = 107778070777162`).
  - Track active launching instances in a set (`self._opening_instances: Set[int]`):
    - While running, button shows `"Opening..."` and is disabled (survives `_auto_refresh_tick` re-renders).
    - Auto-selects the instance and logs progress at each step; refreshes instance list when done.
- [ ] **5.2 New "SERVER HOP" card** (same Roblox dark theme style as the Fishing Parameters card, reuse `_make_tile`):
  - **No Place ID entry** — show a read-only label instead: `Game: Steal an Egg (107778070777162)`
  - Mode dropdown: `Low players` / `High players` / `Random`
  - Min players / Max players entries
  - Auto-hop switch (`CTkSwitch`) + "Hop every (minutes)" entry
  - Load timeout (seconds) entry
- [ ] **5.3 "HOP NOW" button** (use `RBX_BLUE`)
  - Disabled when no instance selected.
  - Runs in a background thread — never block the Tk main thread.
  - While hopping: button text → "HOPPING...", disabled.
- [ ] **5.4 `_read_hop_config() -> Optional[HopConfig]`**
  - Validate like `_read_fishing_config()` (numbers, ranges). No Place ID validation needed — it is a fixed constant; show error in log on bad input.
- [ ] **5.5 Pass config** to `FishingBot.start()` in `_start_fishing()`.
- [ ] **5.6 Status display**: show hop count + last joined server (`playing/max`) on the dashboard.
- [ ] **5.7 Persist settings** (optional): save/load hop settings to a JSON file next to the exe so they survive restarts.

---

## Phase 6 — Packaging

- [ ] **6.1** Ensure `requests` is installed and add it to requirements.
- [ ] **6.2** Check `SAE_Farm.spec` — add `requests`, `certifi` to `hiddenimports` if PyInstaller misses them; make sure HTTPS works in the built exe (certifi bundle).
- [ ] **6.3** Rebuild the exe and test on a clean machine/LDPlayer.

---

## Phase 7 — Testing Checklist

- [ ] **"Open Game" (from stopped emulator):** launches LDPlayer → waits for Android & ADB → opens Roblox → opens Steal an Egg (`107778070777162`).
- [ ] **"Open Game" (from already-running emulator):** skips emulator launch → opens Roblox → opens Steal an Egg.
- [ ] `fetch_servers` returns a list; handles no internet; handles 429 with backoff.
- [ ] `pick_server` never returns the current/recent server or a full server.
- [ ] Deep link joins the chosen JobId (verify in-game via player list / server info).
- [ ] "Hop Now" works while bot is stopped and while bot is running.
- [ ] Auto-hop triggers on time, and fishing resumes correctly afterwards.
- [ ] Stop button during a hop cancels cleanly (no stuck threads, UI responsive).
- [ ] Failed hop (full server / timeout) → tries next server → falls back to keep fishing.
- [ ] Multiple LDPlayer instances hopping at the same time don't share history or spam the API.
- [ ] Long run test (2–3 hours) with auto-hop every 15–30 min.

---

## Notes / Risks

- **Rate limiting:** the servers API returns 429 if called too often → always cache + backoff.
- **Current server unknown:** the app cannot read the current JobId from outside the game → rely on "last joined" history.
- **UI changes in Roblox:** popups and loading screens may change after Roblox updates → keep detection thresholds easy to recalibrate.
- **Account safety:** automation/macros are against Roblox Terms of Use; frequent automated hopping makes an account more noticeable. Test on an alt account and keep hop intervals reasonable.
