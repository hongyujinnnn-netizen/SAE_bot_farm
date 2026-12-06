<div align="center">
  <img src="assets/logo.png" alt="SAE Farm Logo" width="110" />

  <h1>SAE Farm — Auto Fishing Studio</h1>

  <p>
    <strong>Multi-instance LDPlayer auto-fishing desktop studio for Roblox <em>Steal an Egg</em>.</strong><br />
    Built with CustomTkinter, Pillow, and ADB automation for Windows.
  </p>

  <p>
    <img src="https://img.shields.io/badge/Platform-Windows-0EA5E9?style=flat-square&logo=windows&logoColor=white" alt="Platform: Windows" />
    <img src="https://img.shields.io/badge/Python-3.10%2B-10B981?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+" />
    <img src="https://img.shields.io/badge/UI-CustomTkinter-1F2937?style=flat-square" alt="UI: CustomTkinter" />
    <img src="https://img.shields.io/badge/Emulator-LDPlayer%20%2B%20ADB-D97706?style=flat-square" alt="Emulator: LDPlayer + ADB" />
    <img src="https://img.shields.io/badge/Build-PyInstaller-6366F1?style=flat-square" alt="Build: PyInstaller" />
  </p>
</div>

---

## Overview

**SAE Farm** automates the fishing minigame in Roblox **Steal an Egg** (`Place ID: 107778070777162`) across one or more **LDPlayer** Android emulator instances in parallel. Instead of relying on fragile window focus or OS mouse hijacking, it communicates directly with each emulator via **ADB** and `ldconsole.exe`, letting you farm multiple instances in the background from a single dark-themed studio interface.

---

## Key Features

- **Parallel Multi-Instance Farming** — Run independent fishing workers simultaneously across multiple LDPlayer instances with per-instance or batch (`Start All` / `Stop All`) controls.
- **Fast Minigame Detection (`ClickFastDetector`)** — Real-time frame analysis tuned for the `Tap Fast! / Click Fast!` bar (detecting the lime-green progress bar, red `STOP` badge, and white prompt text across both mobile and PC layouts).
- **One-Click Game Launcher** — Automatically starts stopped LDPlayer instances, waits for Android boot & ADB readiness, opens Roblox (`com.roblox.client`), and deep-links straight into **Steal an Egg**.
- **Built-in Macro Presets** — Switch between **Fast**, **Balanced**, and **Safe** presets or fine-tune hold time, bite timeout, click count, click interval, multi-burst mode, cooldown, and cast coordinates.
- **ADB Studio & Diagnostics** — Built-in settings dialog to auto-detect LDPlayer installations, manage emulator lifecycle, run ADB tap/keyevent/shell tests, and inspect live emulator screenshots with **click-to-pick coordinates**.
- **Obsidian Studio Dark UI** — High-contrast CustomTkinter interface with live instance cards, per-instance state badges, catch counters, and a real-time activity console.
- **Two Farm Modes** — Pick **Fishing** or **Switch Hit** from the header. Start buttons run the selected mode; different instances can run different modes at the same time.

### Switch Hit Mode

Loops through hotbar slots `1 → 0` forever (slot `2` is skipped by default). Click any slot number to include or exclude it.

| Speed | Delay per switch |
| :--- | :---: |
| **Fast** | `50 ms` |
| **Normal** | `200 ms` |
| **Slow** | `500 ms` |

- **Switch Delay** can be set to any value (`0`–`10000 ms`).
- **Auto-Detect Hotbar** (enabled by default) automatically detects the emulator resolution and exact hotbar slot positions (works whether you have 8, 9, or 10 items on the hotbar).
- **Slot 1 / Slot 0 X** and **Hotbar Y** are used as manual fallback coordinates when Auto-Detect is turned off.
- **Auto Move (Optional, Off by default):**
  - **Off** — Stay in place and only switch items.
  - **Auto Monster** — Scans live frames for the nearest moving monster (world-agnostic motion detection that ignores static rocks, walls, portals, and AoE flashes) and walks toward it using virtual keyboard WASD keys while Switch Hit keeps firing nonstop, with automatic obstacle & teleport-portal avoidance (never moves closer to glowing portals and proactively retreats/rotates away), arena roaming when clear, and a wall-stuck / no-monster recovery helper that tests camera movement first when stuck for 5s and runs long recovery moves (`S` → `S+A` → `S+D` → `W`, `1000ms` each, stopping early as soon as a monster is spotted and skipping any step that would move closer to a portal).
  - **Smart Camera (Optional, ON by default for Auto Monster)** — Automatically zooms out and sets a high ~55° bird's-eye overview angle on start, widens the upper scan area, rotates away from blocking walls, and sweeps the camera when searching for monsters (using keyboard camera controls so Switch Hit never pauses).
  - **Random Move** — Smooth tethered 8-way WASD patrol that stays near your starting area instead of wandering into a corner.
  - **Step (`ms`) / Wait (`s`)** — Fine-tune movement duration and optional wait time before the next move (`0–60s`; defaults to `3.0s` for Random Move and `0.4s` for Auto Monster).

---

## How It Works

### Fishing Loop (per Instance)

```mermaid
flowchart LR
    A[Cast Rod<br/>Hold at Cast X,Y] --> B[Scan Frames<br/>ClickFastDetector]
    B -->|Detected| C[Fast-Click Burst<br/>Multi-Burst while Visible]
    B -->|Timeout| D[Cooldown]
    C --> D
    D --> A
```

### One-Click Open Game Flow

```mermaid
flowchart LR
    A[Click Open Game] --> B{Emulator Running?}
    B -->|No| C[Launch LDPlayer<br/>Auto-Enable ADB]
    B -->|Yes| D[Wait for Android & ADB]
    C --> D
    D --> E[Launch Roblox<br/>com.roblox.client]
    E --> F[Deep Link to Steal an Egg<br/>roblox://placeId=107778070777162]
```

---

## Project Structure

```text
SAE_Farm/
├── main.py                  # Application entry point
├── run.bat                  # Quick-launch script for Windows
├── SAE_Farm.spec            # PyInstaller build specification
├── Tasks.md                 # Feature roadmap & implementation notes
├── assets/
│   ├── logo.ico             # Windows executable icon
│   └── logo.png             # Application & README logo
├── core/
│   ├── fishing_bot.py       # ClickFastDetector, FishingBot, and MultiFishingManager
│   ├── ld_controller.py     # LDPlayer discovery, ldconsole.exe, and ADB controller
│   └── server_hopper.py     # One-click game launcher & upcoming Server Hop module
├── ui/
│   ├── app_window.py        # Main AutoFarmLDApp dashboard & instance controls
│   ├── settings_dialog.py   # ADB Studio & live coordinate-picker dialog
│   └── theme.py             # Obsidian Studio Dark design tokens & font cache
└── screenshots/             # Runtime emulator captures (ignored by git)
```

---

## Prerequisites

- **OS:** Windows 10 or Windows 11
- **Python:** 3.10+ (tested on Python 3.13)
- **Emulator:** [LDPlayer](https://www.ldplayer.net/) installed with **ADB debugging** enabled
- **Game:** Roblox (`com.roblox.client`) installed and logged in on your LDPlayer instance(s)

---

## Getting Started

### 1. Clone the Repository

```bash
git clone <your-repo-url>
cd SAE_Farm
```

### 2. Install Dependencies

*(Optional)* Create and activate a virtual environment first:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Install the required Python packages:

```powershell
pip install customtkinter pillow adbutils
```

> **Note:** `adbutils` is optional (the controller can fall back to `adb.exe` subprocesses), but installing it is strongly recommended for faster, more reliable ADB communication.

### 3. Run the Application

```powershell
python main.py
```

Or simply double-click `run.bat`.

---

## Building a Standalone `.exe`

SAE Farm includes a preconfigured PyInstaller spec (`SAE_Farm.spec`) that bundles `assets/`, `customtkinter`, and `adbutils` into a single windowed executable.

```powershell
pip install pyinstaller
pyinstaller SAE_Farm.spec
```

The compiled executable will be generated at:

```text
dist/SAE_Farm.exe
```

---

## Macro Presets & Configuration

SAE Farm provides three built-in presets in the main workspace, plus full manual overrides:

| Preset | Hold (`s`) | Wait Timeout (`s`) | Click Count | Click Interval (`ms`) | Cooldown (`s`) | Multi-Burst |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Fast** | `1.0` | `12.0` | `18` | `60` | `2.0` | Enabled |
| **Balanced** *(Default)* | `1.2` | `15.0` | `15` | `80` | `3.0` | Enabled |
| **Safe** | `1.5` | `20.0` | `12` | `100` | `4.0` | Enabled |

- **Cast Coordinates (`X`, `Y`):** Defaults to `(800, 450)`. Open **ADB Studio** from the app header to capture a live screenshot of your emulator and click directly on the preview to set exact cast coordinates for your resolution.

---

## Roadmap

- [x] Multi-instance parallel fishing loop (`MultiFishingManager`)
- [x] Calibrated `Tap Fast! / Click Fast!` visual detector
- [x] ADB Studio diagnostics & click-to-pick coordinate tool
- [x] One-click **Open Game** launcher for **Steal an Egg**
- [ ] Automated **Server Hop** via Roblox Public Servers API (low / high / random player modes)
- [ ] Scheduled auto-hop & manual **Hop Now** controls during active fishing
- [ ] Persistent JSON settings next to the executable

See [`Tasks.md`](Tasks.md) for detailed technical notes on upcoming features.

---

## Disclaimer

This project is provided for educational and personal automation purposes. Using automation or macros may violate the [Roblox Terms of Use](https://en.help.roblox.com/hc/en-us/articles/115004647846-Roblox-Terms-of-Use). Use responsibly and at your own risk (testing on an alternate account is recommended).
