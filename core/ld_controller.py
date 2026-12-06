import io
import json
import os
import re
import subprocess
import threading
import time
import winreg
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from PIL import Image

try:
    import adbutils
except ImportError:
    adbutils = None


CREATE_NO_WINDOW = 0x08000000


@dataclass
class LDInstallation:
    name: str
    install_dir: str
    version: str = ""
    vms_dir: str = ""
    instance_count: int = 0

    @property
    def ldconsole_path(self) -> str:
        for exe in ("ldconsole.exe", "dnconsole.exe"):
            candidate = os.path.join(self.install_dir, exe)
            if os.path.isfile(candidate):
                return candidate
        return os.path.join(self.install_dir, "ldconsole.exe")

    @property
    def adb_path(self) -> str:
        return os.path.join(self.install_dir, "adb.exe")

    @property
    def is_valid(self) -> bool:
        return os.path.isfile(self.ldconsole_path) and os.path.isfile(self.adb_path)


@dataclass
class LDInstance:
    index: int
    name: str
    top_hwnd: int
    bind_hwnd: int
    in_android: int
    pid: int
    vbox_pid: int
    width: int
    height: int
    dpi: int
    adb_debug_config: int = 0
    adb_serial: str = ""
    adb_status: str = "disconnected"

    @property
    def is_running(self) -> bool:
        return (
            self.in_android > 0
            or (self.pid > 0 and self.vbox_pid > 0)
            or self.adb_status == "device"
        )

    @property
    def is_android_ready(self) -> bool:
        return self.in_android == 1 or self.adb_status == "device"

    @property
    def expected_tcp_serial(self) -> str:
        return f"127.0.0.1:{5555 + self.index * 2}"

    @property
    def expected_emu_serial(self) -> str:
        return f"emulator-{5554 + self.index * 2}"

    @property
    def status_text(self) -> str:
        if self.is_android_ready:
            return "Running (Ready)"
        if self.is_running:
            return "Booting..."
        return "Stopped"


class LDController:
    """Detects and controls LDPlayer instances via ldconsole.exe and adb.exe."""

    MOVE_EVDEV_SCANCODES = {"W": 17, "A": 30, "S": 31, "D": 32}
    CAMERA_EVDEV_SCANCODES = {"LEFT": 105, "RIGHT": 106, "OUT": 24, "IN": 23}
    ALL_EVDEV_SCANCODES = {**MOVE_EVDEV_SCANCODES, **CAMERA_EVDEV_SCANCODES}
    MOVE_ANDROID_KEYCODES = {
        "W": "KEYCODE_W",
        "A": "KEYCODE_A",
        "S": "KEYCODE_S",
        "D": "KEYCODE_D",
        "LEFT": "KEYCODE_DPAD_LEFT",
        "RIGHT": "KEYCODE_DPAD_RIGHT",
        "OUT": "KEYCODE_O",
        "IN": "KEYCODE_I",
    }

    def __init__(self, install_dir: Optional[str] = None):
        self.installations: List[LDInstallation] = self.detect_installations()
        self.current_install: Optional[LDInstallation] = None
        self._serial_cache: Dict[int, str] = {}
        self._kbd_dev_cache: Dict[int, str] = {}
        self._adb_client = None
        self._cache_lock = threading.Lock()

        if install_dir:
            self.set_install_dir(install_dir)
        elif self.installations:
            self.current_install = self.installations[0]

    @staticmethod
    def _subprocess_env() -> dict:
        env = os.environ.copy()
        # Prevents WinError 740 (elevation required) on ldconsole.exe / dnconsole.exe
        env["__COMPAT_LAYER"] = "RunAsInvoker"
        return env

    @classmethod
    def _run_cmd(
        cls, args: List[str], timeout: float = 10.0, text: bool = True
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            args,
            env=cls._subprocess_env(),
            capture_output=True,
            text=text,
            encoding="utf-8" if text else None,
            errors="replace" if text else None,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )

    @classmethod
    def detect_installations(cls) -> List[LDInstallation]:
        found: Dict[str, LDInstallation] = {}

        # 1. Scan Windows Registry (HKCU & HKLM)
        reg_roots = [
            (winreg.HKEY_CURRENT_USER, r"Software\XuanZhi"),
            (winreg.HKEY_CURRENT_USER, r"Software\leidian"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\XuanZhi"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\XuanZhi"),
        ]

        for hive, subkey_path in reg_roots:
            try:
                with winreg.OpenKey(hive, subkey_path) as parent_key:
                    subkey_count, _, _ = winreg.QueryInfoKey(parent_key)
                    for i in range(subkey_count):
                        child_name = winreg.EnumKey(parent_key, i)
                        try:
                            with winreg.OpenKey(parent_key, child_name) as child_key:
                                install_dir, _ = winreg.QueryValueEx(
                                    child_key, "InstallDir"
                                )
                                version = ""
                                vms_dir = ""
                                try:
                                    version, _ = winreg.QueryValueEx(
                                        child_key, "Version"
                                    )
                                except OSError:
                                    pass
                                try:
                                    vms_dir, _ = winreg.QueryValueEx(
                                        child_key, "DataDir"
                                    )
                                except OSError:
                                    pass

                                norm_dir = os.path.normpath(install_dir)
                                norm_key = norm_dir.lower()
                                if norm_key not in found:
                                    inst = LDInstallation(
                                        name=child_name,
                                        install_dir=norm_dir,
                                        version=str(version),
                                        vms_dir=os.path.normpath(vms_dir)
                                        if vms_dir
                                        else os.path.join(norm_dir, "vms"),
                                    )
                                    if inst.is_valid:
                                        found[norm_key] = inst
                        except OSError:
                            continue
            except OSError:
                continue

        # 2. Scan common folders on C:..G: drives
        for drive in "CDEFG":
            for root_folder in (
                f"{drive}:\\LDPlayer",
                f"{drive}:\\ChangZhi",
                f"{drive}:\\Program Files\\LDPlayer",
            ):
                if os.path.isdir(root_folder):
                    candidates = [root_folder]
                    try:
                        for entry in os.scandir(root_folder):
                            if entry.is_dir():
                                candidates.append(entry.path)
                    except OSError:
                        pass

                    for candidate in candidates:
                        norm_dir = os.path.normpath(candidate)
                        norm_key = norm_dir.lower()
                        if norm_key not in found:
                            inst = LDInstallation(
                                name=os.path.basename(norm_dir),
                                install_dir=norm_dir,
                                vms_dir=os.path.join(norm_dir, "vms"),
                            )
                            if inst.is_valid:
                                found[norm_key] = inst

        installations = list(found.values())
        for inst in installations:
            inst.instance_count = cls._count_instances_for_install(inst)

        installations.sort(
            key=lambda x: (x.instance_count, x.name.lower()), reverse=True
        )
        return installations

    @classmethod
    def is_valid_install_dir(cls, install_dir: str) -> bool:
        if not install_dir:
            return False
        norm_dir = os.path.normpath(install_dir)
        return LDInstallation(
            name=os.path.basename(norm_dir) or "Custom LDPlayer",
            install_dir=norm_dir,
            vms_dir=os.path.join(norm_dir, "vms"),
        ).is_valid

    @classmethod
    def _count_instances_for_install(cls, inst: LDInstallation) -> int:
        try:
            res = cls._run_cmd([inst.ldconsole_path, "list2"], timeout=4.0)
            lines = [
                line.strip()
                for line in (res.stdout or "").splitlines()
                if line.strip()
            ]
            return len(lines)
        except Exception:
            return 0

    def reset_adb_cache(self):
        with self._cache_lock:
            self._serial_cache.clear()
            self._kbd_dev_cache.clear()
            self._adb_client = None

    def set_install_dir(self, install_dir: str) -> bool:
        norm_dir = os.path.normpath(install_dir)
        for inst in self.installations:
            if os.path.normpath(inst.install_dir).lower() == norm_dir.lower():
                self.current_install = inst
                self.reset_adb_cache()
                return True

        custom = LDInstallation(
            name=os.path.basename(norm_dir) or "Custom LDPlayer",
            install_dir=norm_dir,
            vms_dir=os.path.join(norm_dir, "vms"),
        )
        if custom.is_valid:
            custom.instance_count = self._count_instances_for_install(custom)
            self.installations.insert(0, custom)
            self.current_install = custom
            self.reset_adb_cache()
            return True
        return False

    def get_config_path(
        self, index: int, install: Optional[LDInstallation] = None
    ) -> Optional[str]:
        inst = install or self.current_install
        if not inst:
            return None
        vms_dir = inst.vms_dir or os.path.join(inst.install_dir, "vms")
        cfg_path = os.path.join(vms_dir, "config", f"leidian{index}.config")
        return cfg_path if os.path.isfile(cfg_path) else None

    def read_adb_debug_config(
        self, index: int, install: Optional[LDInstallation] = None
    ) -> int:
        cfg_path = self.get_config_path(index, install=install)
        if not cfg_path:
            return -1
        try:
            with open(cfg_path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            return int(data.get("basicSettings.adbDebug", 0))
        except Exception:
            return -1

    def enable_adb_debug(self, index: int) -> Tuple[bool, str]:
        """Enables basicSettings.adbDebug = 1 in leidian{index}.config and via ldconsole modify."""
        install = self.current_install
        if not install:
            return False, "No LDPlayer installation selected."

        modify_ok = False
        try:
            res = self._run_cmd(
                [
                    install.ldconsole_path,
                    "modify",
                    "--index",
                    str(index),
                    "--adb",
                    "1",
                ],
                timeout=5.0,
            )
            modify_ok = res.returncode == 0
        except Exception:
            pass

        cfg_path = self.get_config_path(index, install=install)
        updated_file = False
        if cfg_path:
            try:
                with open(cfg_path, "r", encoding="utf-8-sig") as f:
                    data = json.load(f)
                data["basicSettings.adbDebug"] = 1
                with open(cfg_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=4, ensure_ascii=False)
                updated_file = True
            except Exception as e:
                if not modify_ok:
                    return False, f"Failed to write config: {e}"

        if updated_file:
            return (
                True,
                f"Enabled basicSettings.adbDebug = 1 in {os.path.basename(cfg_path)} (Restart instance if already running).",
            )
        if modify_ok:
            return (
                True,
                f"Enabled ADB Debug via ldconsole for instance #{index} (Restart instance if already running).",
            )
        return False, "Config file not found for this instance."

    def get_adb_devices(
        self, install: Optional[LDInstallation] = None
    ) -> Dict[str, str]:
        """Returns a dict mapping serial -> status from `adb.exe devices`."""
        inst = install or self.current_install
        if not inst:
            return {}
        try:
            res = self._run_cmd([inst.adb_path, "devices"], timeout=6.0)
            devices: Dict[str, str] = {}
            for line in (res.stdout or "").splitlines():
                line = line.strip()
                if (
                    not line
                    or line.startswith("List of devices")
                    or line.startswith("*")
                ):
                    continue
                parts = line.split()
                if len(parts) >= 2:
                    devices[parts[0]] = parts[1]
            return devices
        except Exception:
            return {}

    def get_instances_checked(self) -> Tuple[bool, List[LDInstance]]:
        """Queries LDPlayer instances, distinguishing transient ldconsole failures from empty VM lists."""
        install = self.current_install
        if not install or not install.is_valid:
            return False, []

        instances: List[LDInstance] = []
        try:
            res = self._run_cmd(
                [install.ldconsole_path, "list2"], timeout=5.0
            )
            if res.returncode != 0:
                return False, []
            adb_devices = self.get_adb_devices(install=install)

            for line in (res.stdout or "").splitlines():
                line = line.strip()
                if not line:
                    continue
                parts = line.split(",")
                if len(parts) < 7:
                    continue
                try:
                    if len(parts) > 10:
                        idx = int(parts[0])
                        name = ",".join(parts[1:-8])
                        (
                            top_hwnd,
                            bind_hwnd,
                            in_android,
                            pid,
                            vbox_pid,
                            width,
                            height,
                            dpi,
                        ) = (int(p) for p in parts[-8:])
                    else:
                        idx = int(parts[0])
                        name = parts[1]
                        top_hwnd = int(parts[2])
                        bind_hwnd = int(parts[3])
                        in_android = int(parts[4])
                        pid = int(parts[5])
                        vbox_pid = int(parts[6])
                        width = int(parts[7]) if len(parts) > 7 else 0
                        height = int(parts[8]) if len(parts) > 8 else 0
                        dpi = int(parts[9]) if len(parts) > 9 else 0
                except ValueError:
                    continue

                inst = LDInstance(
                    index=idx,
                    name=name,
                    top_hwnd=top_hwnd,
                    bind_hwnd=bind_hwnd,
                    in_android=in_android,
                    pid=pid,
                    vbox_pid=vbox_pid,
                    width=width,
                    height=height,
                    dpi=dpi,
                    adb_debug_config=self.read_adb_debug_config(idx, install=install),
                )

                emu_serial = inst.expected_emu_serial
                tcp_serial = inst.expected_tcp_serial

                if emu_serial in adb_devices and adb_devices[emu_serial] == "device":
                    inst.adb_serial = emu_serial
                    inst.adb_status = "device"
                elif tcp_serial in adb_devices and adb_devices[tcp_serial] == "device":
                    inst.adb_serial = tcp_serial
                    inst.adb_status = "device"
                elif emu_serial in adb_devices:
                    inst.adb_serial = emu_serial
                    inst.adb_status = adb_devices[emu_serial]
                elif tcp_serial in adb_devices:
                    inst.adb_serial = tcp_serial
                    inst.adb_status = adb_devices[tcp_serial]
                else:
                    inst.adb_serial = emu_serial
                    inst.adb_status = "disconnected"

                instances.append(inst)
        except Exception:
            return False, []

        install.instance_count = len(instances)
        return True, instances

    def get_instances(self) -> List[LDInstance]:
        return self.get_instances_checked()[1]

    @staticmethod
    def _is_adb_transport_error(out: str, err: str = "") -> bool:
        """Returns True if stdout/stderr from adb.exe indicates an ADB transport/connection failure."""
        combined = f"{out}\n{err}".lower()
        transport_phrases = (
            "closed",
            "device",
            "no devices",
            "more than one",
            "protocol",
            "cannot",
            "unable",
            "offline",
            "unauthorized",
            "not found",
        )
        for line in combined.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith(
                ("adb.exe:", "adb:", "cannot connect", "unable to connect")
            ):
                return True
            if stripped.startswith("error:"):
                rest = stripped[len("error:") :].strip()
                if any(phrase in rest for phrase in transport_phrases):
                    return True
            if (
                "device offline" in stripped
                or "no devices/emulators found" in stripped
                or "device unauthorized" in stripped
                or ("not found" in stripped and "device" in stripped)
                or "more than one device" in stripped
                or "protocol fault" in stripped
                or "connection reset" in stripped
                or "broken pipe" in stripped
            ):
                return True
        return False

    @staticmethod
    def _is_adb_error_output(out: str, err: str = "") -> bool:
        """Returns True if stdout/stderr from ldconsole adb indicates an ADB transport error."""
        combined = f"{out}\n{err}".lower()
        for line in combined.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if any(
                stripped.startswith(prefix)
                for prefix in (
                    "error:",
                    "adb.exe:",
                    "adb:",
                    "cannot connect",
                    "unable to connect",
                )
            ):
                return True
            if (
                "device offline" in stripped
                or "no devices/emulators found" in stripped
                or ("not found" in stripped and "device" in stripped)
                or "more than one device" in stripped
                or "protocol fault" in stripped
            ):
                return True
        return False

    @staticmethod
    def _combine_output(out: str, err: str) -> str:
        if out and err:
            return f"{out}\n{err}"
        return out or err

    @staticmethod
    def _format_ldconsole_shell_cmd(shell_cmd: str) -> str:
        """Quotes complex shell commands safely for `ldconsole adb --command`."""
        if any(ch in shell_cmd for ch in (";", "&", "|", "$", "'", '"', "`")):
            escaped = shell_cmd.replace('"', '\\"').replace("'", "'\\''")
            return f"sh -c '{escaped}'"
        return shell_cmd

    def connect_adb(
        self, index: int, stop_event: Optional[threading.Event] = None
    ) -> Tuple[bool, str]:
        """Connects ADB to the specified LDPlayer instance and verifies shell responsiveness."""
        install = self.current_install
        if not install:
            return False, "No LDPlayer installation selected."

        tcp_serial = f"127.0.0.1:{5555 + index * 2}"
        emu_serial = f"emulator-{5554 + index * 2}"

        try:
            # 1. Check already-attached devices first to avoid duplicate TCP connections
            devices = self.get_adb_devices(install=install)
            for candidate in (emu_serial, tcp_serial):
                if devices.get(candidate) == "device":
                    ok, model = self.adb_shell(
                        index,
                        "getprop ro.product.model",
                        serial=candidate,
                        timeout=4.0,
                        stop_event=stop_event,
                        allow_ldconsole_fallback=False,
                    )
                    if stop_event is not None and stop_event.is_set():
                        return False, "Cancelled"
                    if ok:
                        with self._cache_lock:
                            self._serial_cache[index] = candidate
                        return (
                            True,
                            f"Connected to {candidate} (Model: {model.strip() or 'Unknown'})",
                        )

            if stop_event is not None and stop_event.is_set():
                return False, "Cancelled"

            # 2. Try connecting via TCP ADB
            cancelled, _rc, conn_stdout, conn_stderr = self._run_cmd_interruptible(
                [install.adb_path, "connect", tcp_serial],
                timeout=5.0,
                stop_event=stop_event,
            )
            if cancelled:
                return False, "Cancelled"
            conn_out = self._combine_output(conn_stdout, conn_stderr)

            devices = self.get_adb_devices(install=install)
            for candidate in (emu_serial, tcp_serial):
                if devices.get(candidate) == "device":
                    ok, model = self.adb_shell(
                        index,
                        "getprop ro.product.model",
                        serial=candidate,
                        timeout=4.0,
                        stop_event=stop_event,
                        allow_ldconsole_fallback=False,
                    )
                    if stop_event is not None and stop_event.is_set():
                        return False, "Cancelled"
                    if ok:
                        with self._cache_lock:
                            self._serial_cache[index] = candidate
                        return (
                            True,
                            f"Connected to {candidate} (Model: {model.strip() or 'Unknown'}) | {conn_out}",
                        )

            # 3. Fallback to ldconsole adb bridge
            cancelled, ld_rc, ld_out, ld_err = self._run_cmd_interruptible(
                [
                    install.ldconsole_path,
                    "adb",
                    "--index",
                    str(index),
                    "--command",
                    "shell getprop ro.product.model",
                ],
                timeout=6.0,
                stop_event=stop_event,
            )
            if cancelled:
                return False, "Cancelled"
            if (
                ld_rc == 0
                and ld_out
                and not self._is_adb_error_output(ld_out, ld_err)
            ):
                return True, f"Connected via ldconsole ADB (Model: {ld_out})"

            cfg_val = self.read_adb_debug_config(index, install=install)
            if cfg_val == 0:
                return (
                    False,
                    f"ADB connection refused ({conn_out}). 'basicSettings.adbDebug' is 0. Enable ADB Config and restart instance!",
                )
            return (
                False,
                f"ADB not ready yet ({conn_out}). Make sure instance #{index} is running.",
            )
        except Exception as e:
            return False, f"ADB connect error: {e}"

    def launch_instance(
        self, index: int, auto_enable_adb: bool = True
    ) -> Tuple[bool, str]:
        install = self.current_install
        if not install:
            return False, "No LDPlayer installation selected."
        msg_parts = []
        if auto_enable_adb and self.read_adb_debug_config(index, install=install) == 0:
            ok, _ = self.enable_adb_debug(index)
            if ok:
                msg_parts.append("Auto-enabled ADB Debug in config.")
        try:
            res = self._run_cmd(
                [
                    install.ldconsole_path,
                    "launch",
                    "--index",
                    str(index),
                ],
                timeout=5.0,
            )
            if res.returncode != 0:
                err = (res.stderr or "").strip()
                out = (res.stdout or "").strip()
                return (
                    False,
                    err or out or f"ldconsole exited with code {res.returncode}",
                )
            msg_parts.append(f"Launched instance #{index}.")
            return True, " ".join(msg_parts)
        except Exception as e:
            return False, f"Failed to launch instance #{index}: {e}"

    def quit_instance(self, index: int) -> Tuple[bool, str]:
        install = self.current_install
        if not install:
            return False, "No LDPlayer installation selected."
        with self._cache_lock:
            self._serial_cache.pop(index, None)
        try:
            res = self._run_cmd(
                [install.ldconsole_path, "quit", "--index", str(index)],
                timeout=5.0,
            )
            if res.returncode != 0:
                err = (res.stderr or "").strip()
                out = (res.stdout or "").strip()
                return (
                    False,
                    err or out or f"ldconsole exited with code {res.returncode}",
                )
            return True, f"Sent quit command to instance #{index}."
        except Exception as e:
            return False, f"Failed to quit instance #{index}: {e}"

    def reboot_instance(self, index: int) -> Tuple[bool, str]:
        install = self.current_install
        if not install:
            return False, "No LDPlayer installation selected."
        with self._cache_lock:
            self._serial_cache.pop(index, None)
        try:
            res = self._run_cmd(
                [
                    install.ldconsole_path,
                    "reboot",
                    "--index",
                    str(index),
                ],
                timeout=5.0,
            )
            if res.returncode != 0:
                err = (res.stderr or "").strip()
                out = (res.stdout or "").strip()
                return (
                    False,
                    err or out or f"ldconsole exited with code {res.returncode}",
                )
            return True, f"Sent reboot command to instance #{index}."
        except Exception as e:
            return False, f"Failed to reboot instance #{index}: {e}"

    def _resolve_serial(
        self,
        index: int,
        use_cache: bool = True,
        install: Optional[LDInstallation] = None,
    ) -> str:
        if use_cache:
            with self._cache_lock:
                cached = self._serial_cache.get(index)
                if cached:
                    return cached
        devices = self.get_adb_devices(install=install)
        emu_serial = f"emulator-{5554 + index * 2}"
        tcp_serial = f"127.0.0.1:{5555 + index * 2}"
        if devices.get(emu_serial) == "device":
            with self._cache_lock:
                self._serial_cache[index] = emu_serial
            return emu_serial
        if devices.get(tcp_serial) == "device":
            with self._cache_lock:
                self._serial_cache[index] = tcp_serial
            return tcp_serial
        with self._cache_lock:
            self._serial_cache.pop(index, None)
        return emu_serial

    def _run_cmd_interruptible(
        self,
        args: List[str],
        timeout: float,
        stop_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, int, str, str]:
        """Runs a command, polling stop_event if provided. Returns (cancelled, returncode, stdout, stderr)."""
        if stop_event is None:
            res = self._run_cmd(args, timeout=timeout, text=True)
            return False, res.returncode, (res.stdout or "").strip(), (res.stderr or "").strip()

        proc = subprocess.Popen(
            args,
            env=self._subprocess_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        deadline = time.monotonic() + timeout
        while True:
            if stop_event.is_set():
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.communicate(timeout=1.0)
                except Exception:
                    pass
                return True, -1, "", "Stopped by user"

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.communicate(timeout=1.0)
                except Exception:
                    pass
                raise subprocess.TimeoutExpired(args, timeout)

            step = min(0.05, max(0.01, remaining))
            try:
                out, err = proc.communicate(timeout=step)
                return False, proc.returncode, (out or "").strip(), (err or "").strip()
            except subprocess.TimeoutExpired:
                continue

    def adb_shell(
        self,
        index: int,
        shell_cmd: str,
        serial: Optional[str] = None,
        timeout: float = 8.0,
        stop_event: Optional[threading.Event] = None,
        allow_ldconsole_fallback: bool = True,
    ) -> Tuple[bool, str]:
        install = self.current_install
        if not install:
            return False, "No LDPlayer installation selected."

        target_serial = serial or self._resolve_serial(
            index, use_cache=True, install=install
        )
        try:
            cancelled, rc, out, err = self._run_cmd_interruptible(
                [
                    install.adb_path,
                    "-s",
                    target_serial,
                    "shell",
                    shell_cmd,
                ],
                timeout=timeout,
                stop_event=stop_event,
            )
            if cancelled:
                return False, "Cancelled"
            combined = self._combine_output(out, err)
            if rc == 0:
                return True, combined
            if not self._is_adb_transport_error(out, err):
                return False, combined or f"Shell command failed (exit code {rc})"

            # Cached serial may be stale; clear cache, re-resolve, and retry once if different
            if serial is None:
                with self._cache_lock:
                    self._serial_cache.pop(index, None)
                fresh_serial = self._resolve_serial(
                    index, use_cache=False, install=install
                )
                if fresh_serial != target_serial:
                    cancelled, rc, out, err = self._run_cmd_interruptible(
                        [
                            install.adb_path,
                            "-s",
                            fresh_serial,
                            "shell",
                            shell_cmd,
                        ],
                        timeout=timeout,
                        stop_event=stop_event,
                    )
                    if cancelled:
                        return False, "Cancelled"
                    combined = self._combine_output(out, err)
                    if rc == 0:
                        return True, combined
                    if not self._is_adb_transport_error(out, err):
                        return False, combined or f"Shell command failed (exit code {rc})"

            if not allow_ldconsole_fallback:
                return False, self._combine_output(out, err) or "ADB command failed"

            # Fallback to ldconsole adb when adb.exe transport failed
            safe_cmd = self._format_ldconsole_shell_cmd(shell_cmd)
            cancelled, ld_rc, ld_out, ld_err = self._run_cmd_interruptible(
                [
                    install.ldconsole_path,
                    "adb",
                    "--index",
                    str(index),
                    "--command",
                    f"shell {safe_cmd}",
                ],
                timeout=timeout,
                stop_event=stop_event,
            )
            if cancelled:
                return False, "Cancelled"
            if ld_rc == 0 and not self._is_adb_error_output(ld_out, ld_err):
                return True, self._combine_output(ld_out, ld_err)
            return False, (
                self._combine_output(out, err)
                or self._combine_output(ld_out, ld_err)
                or "ADB command failed"
            )
        except Exception as e:
            return False, str(e)

    def _abort_android_input(self, index: int, pattern: str):
        """Terminates any lingering `input swipe` or `input tap` processes inside the emulator."""
        try:
            safe_pat = f"[{pattern[0]}]{pattern[1:]}" if pattern else pattern
            self.adb_shell(
                index,
                f"pkill -f '{safe_pat}' 2>/dev/null || killall input 2>/dev/null || true",
                timeout=2.0,
            )
        except Exception:
            pass

    def tap(self, index: int, x: int, y: int) -> Tuple[bool, str]:
        ok, out = self.adb_shell(index, f"input tap {int(x)} {int(y)}")
        if ok:
            return True, f"Tapped ({x}, {y}) on instance #{index}"
        return False, f"Tap failed: {out}"

    def hold(
        self,
        index: int,
        x: int,
        y: int,
        duration_ms: int = 10000,
        stop_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, str]:
        """Holds finger at (x, y) for duration_ms using `input swipe x y x y duration_ms`."""
        duration_ms = max(100, int(duration_ms))
        timeout_sec = (duration_ms / 1000.0) + 8.0
        ok, out = self.adb_shell(
            index,
            f"input swipe {int(x)} {int(y)} {int(x)} {int(y)} {duration_ms}",
            timeout=timeout_sec,
            stop_event=stop_event,
        )
        if stop_event is not None and stop_event.is_set():
            self._abort_android_input(index, "input swipe")
            return False, "Hold cancelled"
        if ok:
            return True, f"Held ({x}, {y}) for {duration_ms / 1000.0:.1f}s"
        return False, f"Hold failed: {out}"

    def fast_click(
        self,
        index: int,
        x: int,
        y: int,
        count: int = 15,
        interval_ms: int = 80,
        stop_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, str]:
        """Executes a rapid burst of `count` clicks in a single ADB shell call for high speed."""
        count = max(1, int(count))
        sleep_sec = max(0.02, interval_ms / 1000.0)
        # Overlap up to 5 background `input tap` calls at a time so clicks stay fast without choking Android JVM
        shell_script = (
            f"i=0; while [ $i -lt {count} ]; do "
            f"input tap {int(x)} {int(y)} & "
            f"i=$((i+1)); "
            f"if [ $((i % 5)) -eq 0 ]; then wait; fi; "
            f"sleep {sleep_sec:.3f} 2>/dev/null || true; "
            f"done; wait"
        )
        timeout_sec = max(10.0, (count * max(sleep_sec, 0.25)) + 8.0)
        ok, out = self.adb_shell(
            index,
            shell_script,
            timeout=timeout_sec,
            stop_event=stop_event,
        )
        if stop_event is not None and stop_event.is_set():
            self._abort_android_input(index, "input tap")
            return False, "Fast click cancelled"
        if ok:
            return True, f"Fast clicked {count}x at ({x}, {y})"
        return False, f"Fast click failed: {out}"

    def swipe(
        self, index: int, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300
    ) -> Tuple[bool, str]:
        ok, out = self.adb_shell(
            index,
            f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(duration_ms)}",
            timeout=(duration_ms / 1000.0) + 6.0,
        )
        if ok:
            return True, f"Swiped ({x1},{y1}) -> ({x2},{y2}) ({duration_ms}ms)"
        return False, f"Swipe failed: {out}"

    def key_event(self, index: int, keycode: int) -> Tuple[bool, str]:
        ok, out = self.adb_shell(index, f"input keyevent {int(keycode)}")
        if ok:
            return True, f"Sent keyevent {keycode} to instance #{index}"
        return False, f"Keyevent failed: {out}"

    def detect_keyboard_device(
        self,
        index: int,
        use_cache: bool = True,
        stop_event: Optional[threading.Event] = None,
    ) -> Optional[str]:
        """Finds the Android `/dev/input/eventX` keyboard device supporting WASD scancodes."""
        if use_cache:
            with self._cache_lock:
                cached = self._kbd_dev_cache.get(index)
            if cached:
                return cached

        ok, out = self.adb_shell(
            index, "getevent -S -p", timeout=5.0, stop_event=stop_event
        )
        if not ok or not out:
            return None

        best_dev: Optional[str] = None
        fallback_dev: Optional[str] = None
        cur_dev: Optional[str] = None
        cur_name = ""
        cur_block: List[str] = []

        def _evaluate_block():
            nonlocal best_dev, fallback_dev
            if not cur_dev:
                return
            joined = " ".join(cur_block).lower()
            has_wasd = (
                "0011" in joined
                and "001e" in joined
                and "001f" in joined
                and "0020" in joined
            )
            if has_wasd:
                if cur_name == "input":
                    best_dev = cur_dev
                elif best_dev is None and any(k in cur_name for k in ("key", "kbd", "virtio")):
                    best_dev = cur_dev
                elif fallback_dev is None:
                    fallback_dev = cur_dev

        for line in out.splitlines():
            stripped = line.strip()
            if stripped.startswith("add device "):
                _evaluate_block()
                cur_dev = stripped.split(":", 1)[1].strip() if ":" in stripped else None
                cur_name = ""
                cur_block = []
            elif stripped.startswith("name:"):
                cur_name = stripped.split(":", 1)[1].strip().strip('"').lower()
            else:
                cur_block.append(stripped)
        _evaluate_block()

        chosen = best_dev or fallback_dev
        if chosen and re.fullmatch(r"/dev/input/event\d+", chosen):
            with self._cache_lock:
                self._kbd_dev_cache[index] = chosen
            return chosen
        return None

    def release_movement_keys(self, index: int):
        """Ensures all WASD and camera evdev keys are released so none can stay stuck."""
        with self._cache_lock:
            dev = self._kbd_dev_cache.get(index)
        if not dev:
            return
        parts = [
            f"sendevent {dev} 1 {code} 0"
            for code in self.ALL_EVDEV_SCANCODES.values()
        ]
        parts.append(f"sendevent {dev} 0 0 0")
        try:
            self.adb_shell(index, "; ".join(parts), timeout=2.0)
        except Exception:
            pass

    def _hold_evdev_keys(
        self,
        index: int,
        keys: List[str],
        duration_ms: int = 350,
        stop_event: Optional[threading.Event] = None,
        action_verb: str = "Moved",
    ) -> Tuple[bool, str]:
        norm_keys = [k.upper() for k in keys if k.upper() in self.ALL_EVDEV_SCANCODES]
        if not norm_keys:
            return False, "No valid keys provided"

        duration_ms = max(50, min(5000, int(duration_ms)))
        dur_sec = duration_ms / 1000.0
        dev = self.detect_keyboard_device(index, use_cache=True, stop_event=stop_event)

        if stop_event is not None and stop_event.is_set():
            return False, f"{action_verb} cancelled"

        if dev:
            codes = [self.ALL_EVDEV_SCANCODES[k] for k in norm_keys]
            down_cmds = [f"sendevent {dev} 1 {c} 1" for c in codes]
            down_cmds.append(f"sendevent {dev} 0 0 0")
            up_cmds = [f"sendevent {dev} 1 {c} 0" for c in codes]
            up_cmds.append(f"sendevent {dev} 0 0 0")
            script = (
                "; ".join(down_cmds)
                + f"; sleep {dur_sec:.3f} 2>/dev/null || true; "
                + "; ".join(up_cmds)
            )
            ok, out = self.adb_shell(
                index, script, timeout=dur_sec + 6.0, stop_event=stop_event
            )
            if stop_event is not None and stop_event.is_set():
                self.release_movement_keys(index)
                return False, f"{action_verb} cancelled"
            if ok:
                return True, f"{action_verb} {'+'.join(norm_keys)} ({duration_ms}ms)"
            with self._cache_lock:
                self._kbd_dev_cache.pop(index, None)
            return False, f"{action_verb} failed: {out}"

        kc_args = " ".join(self.MOVE_ANDROID_KEYCODES[k] for k in norm_keys)
        ok, out = self.adb_shell(
            index,
            f"input keycombination -t {duration_ms} {kc_args}",
            timeout=dur_sec + 6.0,
            stop_event=stop_event,
        )
        if stop_event is not None and stop_event.is_set():
            return False, f"{action_verb} cancelled"
        if ok:
            return True, f"{action_verb} {'+'.join(norm_keys)} ({duration_ms}ms)"
        return False, f"{action_verb} failed: {out}"

    def hold_movement_keys(
        self,
        index: int,
        keys: List[str],
        duration_ms: int = 350,
        stop_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, str]:
        """Holds one or more WASD movement keys for `duration_ms` without touching the touchscreen."""
        wasd = [k.upper() for k in keys if k.upper() in self.MOVE_EVDEV_SCANCODES]
        return self._hold_evdev_keys(
            index, wasd, duration_ms=duration_ms, stop_event=stop_event, action_verb="Moved"
        )

    def rotate_camera(
        self,
        index: int,
        direction: str = "right",
        duration_ms: int = 380,
        stop_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, str]:
        """Rotates Roblox camera left or right using evdev arrow keys (zero touch interference)."""
        key = "LEFT" if direction.lower().startswith("l") else "RIGHT"
        return self._hold_evdev_keys(
            index, [key], duration_ms=duration_ms, stop_event=stop_event, action_verb="Rotated camera"
        )

    def zoom_camera(
        self,
        index: int,
        direction: str = "out",
        duration_ms: int = 650,
        stop_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, str]:
        """Zooms Roblox camera out (KEY_O) or in (KEY_I) without touching the touchscreen."""
        key = "IN" if direction.lower() == "in" else "OUT"
        return self._hold_evdev_keys(
            index, [key], duration_ms=duration_ms, stop_event=stop_event, action_verb="Zoomed camera"
        )

    def set_camera_overview(
        self,
        index: int,
        screen_size: Tuple[int, int] = (1600, 900),
        stop_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, str]:
        """
        Sets Roblox camera to a wide zoomed-out ~55° bird's-eye overview angle:
        1) Zooms out with KEY_O
        2) Tilts vertically down to max top-down stop, then backs off slightly to isometric ~55°.
        """
        w, h = max(320, int(screen_size[0])), max(240, int(screen_size[1]))
        ok_z, msg_z = self.zoom_camera(index, "out", duration_ms=700, stop_event=stop_event)
        if stop_event is not None and stop_event.is_set():
            return False, "Camera setup cancelled"

        cx = int(round(w * 0.50))
        y_down1 = int(round(h * 0.25))
        y_down2 = int(round(h * 0.58))
        y_up1 = int(round(h * 0.50))
        y_up2 = int(round(h * 0.41))
        script = (
            f"input swipe {cx} {y_down1} {cx} {y_down2} 220; "
            f"sleep 0.100 2>/dev/null || true; "
            f"input swipe {cx} {y_up1} {cx} {y_up2} 160"
        )
        ok_p, out_p = self.adb_shell(index, script, timeout=6.0, stop_event=stop_event)
        if stop_event is not None and stop_event.is_set():
            self._abort_android_input(index, "input swipe")
            return False, "Camera setup cancelled"
        if ok_p:
            return True, f"Overview camera calibrated ({w}x{h})"
        return False, f"Camera pitch failed: {out_p or msg_z}"

    def wait_until_ready(
        self,
        index: int,
        timeout: float = 120.0,
        stop_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, str]:
        """Waits until an instance is booted in Android, ADB is connected, and boot_completed == 1."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if stop_event is not None and stop_event.is_set():
                return False, "Cancelled."

            ok_conn, _ = self.connect_adb(index, stop_event=stop_event)
            if stop_event is not None and stop_event.is_set():
                return False, "Cancelled."
            if ok_conn:
                ok_prop, prop_out = self.adb_shell(
                    index,
                    "getprop sys.boot_completed",
                    timeout=5.0,
                    stop_event=stop_event,
                )
                if stop_event is not None and stop_event.is_set():
                    return False, "Cancelled."
                if ok_prop and prop_out.strip() == "1":
                    return True, f"Instance #{index} is booted and ADB ready."

            # Interruptible poll interval (~2s)
            sleep_end = min(deadline, time.monotonic() + 2.0)
            while time.monotonic() < sleep_end:
                if stop_event is not None and stop_event.is_set():
                    return False, "Cancelled."
                time.sleep(0.2)

        return False, f"Timed out waiting for instance #{index} to become ready ({int(timeout)}s)."

    def launch_app(
        self,
        index: int,
        package: str,
        stop_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, str]:
        """Launches an Android app via resolved LAUNCHER component (with monkey fallback)."""
        ok, out = self.adb_shell(
            index,
            f"cmd package resolve-activity --brief -c android.intent.category.LAUNCHER {package}",
            timeout=10.0,
            stop_event=stop_event,
        )
        if stop_event is not None and stop_event.is_set():
            return False, "Cancelled."
        if ok:
            if "no activity found" in out.lower():
                return False, f"App '{package}' is not installed on instance #{index}."
            component = ""
            for line in reversed(out.splitlines()):
                candidate = line.strip()
                if "/" in candidate and " " not in candidate:
                    component = candidate
                    break
            if component:
                ok2, out2 = self.adb_shell(
                    index,
                    f"am start -n {component}",
                    timeout=10.0,
                    stop_event=stop_event,
                )
                if stop_event is not None and stop_event.is_set():
                    return False, "Cancelled."
                if ok2 and "error:" not in out2.lower():
                    return True, f"Launched {package} on instance #{index}."
                return False, f"Failed to launch {package}: {out2}"

        # Fallback for older Android versions lacking `cmd package`
        ok_m, out_m = self.adb_shell(
            index,
            f"monkey -p {package} -c android.intent.category.LAUNCHER 1",
            timeout=10.0,
            stop_event=stop_event,
        )
        if stop_event is not None and stop_event.is_set():
            return False, "Cancelled."
        low_m = out_m.lower()
        if "no activities found" in low_m:
            return False, f"App '{package}' is not installed on instance #{index}."
        if not ok_m or "aborted" in low_m or "not found" in low_m:
            return False, f"Failed to launch {package}: {out_m}"
        return True, f"Launched {package} on instance #{index}."

    def force_stop_app(
        self,
        index: int,
        package: str,
        stop_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, str]:
        """Force-stops an Android app by package name."""
        ok, out = self.adb_shell(
            index,
            f"am force-stop {package}",
            timeout=8.0,
            stop_event=stop_event,
        )
        if ok:
            return True, f"Force-stopped {package} on instance #{index}."
        return False, f"Failed to force-stop {package}: {out}"

    def open_deep_link(
        self,
        index: int,
        url: str,
        stop_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, str]:
        """Opens a deep link URL via Android VIEW intent (quotes URL to protect '&')."""
        safe_url = url.replace("'", "'\\''")
        ok, out = self.adb_shell(
            index,
            f"am start -a android.intent.action.VIEW -d '{safe_url}'",
            timeout=10.0,
            stop_event=stop_event,
        )
        if ok and "error:" not in out.lower():
            return True, f"Opened deep link on instance #{index}."
        return False, f"Failed to open deep link: {out}"

    def is_app_foreground(
        self,
        index: int,
        package: str,
        stop_event: Optional[threading.Event] = None,
    ) -> bool:
        """Returns True if `package` is currently the focused foreground app."""
        ok, out = self.adb_shell(
            index,
            "dumpsys window | grep -E 'mCurrentFocus|mFocusedApp' || true",
            timeout=5.0,
            stop_event=stop_event,
        )
        if ok and package in out:
            return True
        ok2, out2 = self.adb_shell(
            index,
            "dumpsys activity activities | grep -E 'mResumedActivity|topResumedActivity' || true",
            timeout=5.0,
            stop_event=stop_event,
        )
        return ok2 and package in out2

    def _get_adbutils_device(self, serial: str):
        if adbutils is None:
            return None
        try:
            with self._cache_lock:
                if self._adb_client is None:
                    self._adb_client = adbutils.AdbClient(host="127.0.0.1", port=5037)
                client = self._adb_client
            return client.device(serial=serial)
        except Exception:
            with self._cache_lock:
                self._adb_client = None
            return None

    def capture_pil_image(self, index: int) -> Tuple[bool, Optional[Image.Image], str]:
        """Captures a live screenshot directly into a PIL.Image in memory (fast adbutils socket first)."""
        install = self.current_install
        if not install:
            return False, None, "No LDPlayer installation selected."

        target_serial = self._resolve_serial(index, use_cache=True, install=install)

        # Fast path: persistent ADB socket via adbutils (no adb.exe process spawn overhead)
        dev = self._get_adbutils_device(target_serial)
        if dev is not None:
            try:
                try:
                    img = dev.screenshot(error_ok=False)
                except TypeError:
                    img = dev.screenshot()
                if img is not None:
                    return True, img.convert("RGB"), "OK"
            except Exception:
                # Clear cached serial/client in case device reconnected
                with self._cache_lock:
                    self._serial_cache.pop(index, None)
                    self._adb_client = None

        # Fallback: adb.exe exec-out screencap -p
        target_serial = self._resolve_serial(index, use_cache=False, install=install)
        try:
            res = self._run_cmd(
                [
                    install.adb_path,
                    "-s",
                    target_serial,
                    "exec-out",
                    "screencap",
                    "-p",
                ],
                timeout=6.0,
                text=False,
            )
            data = res.stdout or b""
            png_sig = b"\x89PNG\r\n\x1a\n"
            idx = data.find(png_sig)
            if idx != -1:
                with Image.open(io.BytesIO(data[idx:])) as raw_img:
                    img = raw_img.convert("RGB")
                return True, img, "OK"
            err_msg = (res.stderr or b"").decode("utf-8", errors="replace").strip()
            return False, None, err_msg or "Failed to capture PNG screen from ADB."
        except Exception as e:
            return False, None, str(e)

    def capture_screenshot(self, index: int, save_path: str) -> Tuple[bool, str]:
        """Captures a PNG screenshot from the emulator and saves to disk."""
        ok, img, msg = self.capture_pil_image(index)
        if ok and img is not None:
            try:
                os.makedirs(os.path.dirname(os.path.abspath(save_path)), exist_ok=True)
                img.save(save_path, format="PNG")
                return True, save_path
            except Exception as e:
                return False, str(e)
        return False, msg
