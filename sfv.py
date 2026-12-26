"""
SFV Controller Hooker & Live Tester (PySide6 + Frida Admin Hook)
Remaps Player 1-4 XInput slots directly inside StreetFighterV.exe
with a real-time controller tester, rumble check, auto-detect picker,
and optional pnputil device-isolation fallback.
"""

import ctypes
import json
import os
import re
import subprocess
import sys
import threading
import time
from typing import Dict, List, Optional

import psutil
from PySide6.QtCore import (
    QObject,
    QPointF,
    QRectF,
    Qt,
    QThread,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

# ---------------------------------------------------------------------------
# Paths & Constants
# ---------------------------------------------------------------------------
if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
GAME_EXE = os.path.join(BASE_DIR, "StreetFighterV.exe")
GAME_BIN_EXE = os.path.join(
    BASE_DIR, "StreetFighterV", "Binaries", "Win64", "StreetFighterV.exe"
)
CONFIG_PATH = os.path.join(BASE_DIR, "sfv_hook_config.json")
DEBUG_LOG_PATH = os.path.join(BASE_DIR, "sfv_debug.log")
PROXY_DLL_PATH = os.path.join(BASE_DIR, "sfv_xinput_proxy.dll")
DEBUG_MODE = "--debug" in sys.argv

ERROR_SUCCESS = 0
ERROR_DEVICE_NOT_CONNECTED = 1167

# XInput button bitmasks
XINPUT_GAMEPAD_DPAD_UP = 0x0001
XINPUT_GAMEPAD_DPAD_DOWN = 0x0002
XINPUT_GAMEPAD_DPAD_LEFT = 0x0004
XINPUT_GAMEPAD_DPAD_RIGHT = 0x0008
XINPUT_GAMEPAD_START = 0x0010
XINPUT_GAMEPAD_BACK = 0x0020
XINPUT_GAMEPAD_LEFT_THUMB = 0x0040
XINPUT_GAMEPAD_RIGHT_THUMB = 0x0080
XINPUT_GAMEPAD_LEFT_SHOULDER = 0x0100
XINPUT_GAMEPAD_RIGHT_SHOULDER = 0x0200
XINPUT_GAMEPAD_A = 0x1000
XINPUT_GAMEPAD_B = 0x2000
XINPUT_GAMEPAD_X = 0x4000
XINPUT_GAMEPAD_Y = 0x8000


# ---------------------------------------------------------------------------
# Admin Elevation Helpers
# ---------------------------------------------------------------------------
def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def elevate_self() -> None:
    if getattr(sys, "frozen", False):
        params = " ".join(f'"{arg}"' for arg in sys.argv[1:])
    else:
        params = " ".join(f'"{arg}"' for arg in [os.path.abspath(__file__)] + sys.argv[1:])
    ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, BASE_DIR, 1)
    sys.exit(0)


# ---------------------------------------------------------------------------
# Native XInput Structures & Wrapper
# ---------------------------------------------------------------------------
class XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", ctypes.c_ushort),
        ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]


class XINPUT_STATE(ctypes.Structure):
    _fields_ = [
        ("dwPacketNumber", ctypes.c_uint),
        ("Gamepad", XINPUT_GAMEPAD),
    ]


class XINPUT_VIBRATION(ctypes.Structure):
    _fields_ = [
        ("wLeftMotorSpeed", ctypes.c_ushort),
        ("wRightMotorSpeed", ctypes.c_ushort),
    ]


class XInputReader:
    """Reads real physical/virtual XInput slots directly from System32."""

    def __init__(self) -> None:
        self._dll = None
        for dll_path in (
            r"C:\Windows\System32\xinput1_4.dll",
            r"C:\Windows\System32\xinput1_3.dll",
            r"C:\Windows\System32\xinput9_1_0.dll",
        ):
            if os.path.exists(dll_path):
                try:
                    self._dll = ctypes.WinDLL(dll_path)
                    break
                except OSError:
                    continue
        if self._dll is not None:
            self._dll.XInputGetState.argtypes = [ctypes.c_uint, ctypes.POINTER(XINPUT_STATE)]
            self._dll.XInputGetState.restype = ctypes.c_uint
            if hasattr(self._dll, "XInputSetState"):
                self._dll.XInputSetState.argtypes = [
                    ctypes.c_uint,
                    ctypes.POINTER(XINPUT_VIBRATION),
                ]
                self._dll.XInputSetState.restype = ctypes.c_uint

    def get_state(self, slot: int) -> Optional[XINPUT_STATE]:
        if self._dll is None or not (0 <= slot <= 3):
            return None
        state = XINPUT_STATE()
        rc = self._dll.XInputGetState(slot, ctypes.byref(state))
        if rc == ERROR_SUCCESS:
            return state
        return None

    def set_vibration(self, slot: int, left: int, right: int) -> bool:
        if self._dll is None or not hasattr(self._dll, "XInputSetState"):
            return False
        vib = XINPUT_VIBRATION(max(0, min(65535, left)), max(0, min(65535, right)))
        return self._dll.XInputSetState(slot, ctypes.byref(vib)) == ERROR_SUCCESS


# ---------------------------------------------------------------------------
# PnP Device Enumeration (for info & fallback isolation mode)
# ---------------------------------------------------------------------------
def enumerate_xinput_pnp_devices() -> List[Dict[str, str]]:
    """Lists connected Xbox 360 / XInput / DirectInput game controller devices."""
    try:
        out = subprocess.check_output(
            ["pnputil", "/enum-devices", "/connected"],
            text=True,
            errors="ignore",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except Exception:
        return []

    devices: List[Dict[str, str]] = []
    for block in re.split(r"\r?\n\r?\n", out):
        m_id = re.search(r"Instance ID:\s+(.+)", block)
        if not m_id:
            continue
        dev_id = m_id.group(1).strip()
        m_desc = re.search(r"Device Description:\s+(.+)", block)
        m_cls = re.search(r"Class Name:\s+(.+)", block)
        desc = m_desc.group(1).strip() if m_desc else "Unknown"
        cls_name = m_cls.group(1).strip() if m_cls else ""
        up = (dev_id + " " + desc).upper()

        if (
            cls_name.lower() == "xnacomposite"
            or re.match(r"^USB\\VID_045E&PID_028E\\[^&]+$", dev_id, re.IGNORECASE)
            or ("ZHIXU" in up and dev_id.upper().startswith("USB\\"))
        ):
            devices.append(
                {
                    "id": dev_id,
                    "desc": desc,
                    "class": cls_name,
                }
            )
    return devices


def set_device_enabled(dev_id: str, enabled: bool) -> tuple[bool, int, str]:
    action = "/enable-device" if enabled else "/disable-device"
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        res = subprocess.run(
            ["pnputil", action, dev_id],
            capture_output=True,
            text=True,
            errors="ignore",
            creationflags=flags,
        )
        out = ((res.stdout or "") + " " + (res.stderr or "")).strip().replace("\r", " ").replace("\n", " | ")
        if res.returncode == 0:
            return True, 0, out
        # Fallback to PowerShell PnpDevice cmdlet if pnputil returned non-zero
        cmdlet = "Enable-PnpDevice" if enabled else "Disable-PnpDevice"
        ps_res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", f'{cmdlet} -InstanceId "{dev_id}" -Confirm:$false -ErrorAction Stop'],
            capture_output=True,
            text=True,
            errors="ignore",
            creationflags=flags,
        )
        ps_out = ((ps_res.stdout or "") + " " + (ps_res.stderr or "")).strip().replace("\r", " ").replace("\n", " | ")
        if ps_res.returncode == 0:
            return True, 0, f"ps:{cmdlet} ok"
        return False, res.returncode, f"pnputil({res.returncode}): {out} | ps({ps_res.returncode}): {ps_out}"
    except Exception as exc:
        return False, -1, str(exc)


# ---------------------------------------------------------------------------
# Frida Hook Script Builder (Frida 17 compatible + re-entrancy guard)
# ---------------------------------------------------------------------------
def build_frida_script(slot_map: List[int], debug: bool = False) -> str:
    """
    Safe Frida 17 XInput hook:
    - Uses pure Interceptor.attach (no Module.load, no Interceptor.replace).
    - Polls Process.enumerateModules() via setInterval instead of hooking
      kernelbase!LoadLibrary* (avoids loader-lock crashes during UE4 startup).
    - Once SFV loads System32\\xinput1_3.dll, captures its real XInputGetState
      and XInputSetState pointers and forwards calls inside onLeave (while
      threadDepth > 0 so it never recurses), bypassing Binaries\\Win64\\XINPUT1_3.dll's
      broken Slot 2 mapping (rc=1167).
    """
    map_json = json.dumps(slot_map)
    dbg_json = "true" if debug else "false"
    return rf"""
'use strict';

const SLOT_MAP = {map_json}; // index = game slot (0..3), value = real slot (0..3) or -1 (disabled)
const DEBUG = {dbg_json};
const XINPUT_RE = /^xinput(1_4|1_3|9_1_0)\.dll$/i;
const HOOKED_FUNCS = [
    'XInputGetState',
    'XInputSetState',
    'XInputGetCapabilities',
    'XInputGetBatteryInformation',
    'XInputGetKeystroke',
];

const hookedAddresses = new Set();
const hookedModules = new Set();
const threadDepth = new Map();

let sysGetState = null;
let sysGetStateEx = null;
let sysSetState = null;
let sysBackendPath = null;

let remapCount = 0;
let outerCalls = 0;
let nestedCalls = 0;
let disabledCalls = 0;
let sysForwards = 0;
let sampleLogsLeft = DEBUG ? 25 : 0;
const callsByOrig = [0, 0, 0, 0];
const callsByTarget = [0, 0, 0, 0];
const lastButtonsByOrig = [0, 0, 0, 0];
let lastReport = 0;

const kernel32 = Process.getModuleByName('kernel32.dll');
const getProcAddressPtr = kernel32 ? kernel32.findExportByName('GetProcAddress') : null;
const getProcAddress = getProcAddressPtr
    ? new NativeFunction(getProcAddressPtr, 'pointer', ['pointer', 'pointer'])
    : null;

function dbg(msg) {{
    if (DEBUG) send({{ type: 'debug', msg: msg }});
}}

function maybeCaptureSysBackend(mod) {{
    if (sysGetState) return;
    if (!mod || !mod.path.toLowerCase().includes('\\system32\\xinput')) return;
    try {{
        const pGet = mod.findExportByName('XInputGetState');
        if (pGet && !pGet.isNull()) {{
            sysGetState = new NativeFunction(pGet, 'uint32', ['uint32', 'pointer']);
            sysBackendPath = mod.path;
        }}
        const pSet = mod.findExportByName('XInputSetState');
        if (pSet && !pSet.isNull()) {{
            sysSetState = new NativeFunction(pSet, 'uint32', ['uint32', 'pointer']);
        }}
        if (getProcAddress) {{
            const p100 = getProcAddress(mod.base, ptr(100));
            if (p100 && !p100.isNull()) {{
                sysGetStateEx = new NativeFunction(p100, 'uint32', ['uint32', 'pointer']);
            }}
        }}
        if (!sysGetStateEx) sysGetStateEx = sysGetState;
        dbg(`Captured real System32 backend: ${{sysBackendPath}}`);
    }} catch (err) {{
        dbg(`Failed to capture System32 backend: ${{err}}`);
    }}
}}

function maybeReportStats(origSlot, targetSlot) {{
    const now = Date.now();
    if (now - lastReport > 2000) {{
        lastReport = now;
        send({{
            type: 'stats',
            remaps: remapCount,
            outer: outerCalls,
            nested: nestedCalls,
            disabled: disabledCalls,
            sysForwards: sysForwards,
            byOrig: callsByOrig.slice(),
            byTarget: callsByTarget.slice(),
            lastOrig: origSlot,
            lastTarget: targetSlot,
        }});
    }}
}}

function attachXInputExport(modName, label, addr, isGetState, isSetState, isEx) {{
    if (!addr || addr.isNull()) return false;
    const key = addr.toString();
    if (hookedAddresses.has(key)) return false;
    hookedAddresses.add(key);

    try {{
        Interceptor.attach(addr, {{
            onEnter(args) {{
                const tid = this.threadId;
                const depth = threadDepth.get(tid) || 0;
                threadDepth.set(tid, depth + 1);
                this.isOuter = (depth === 0);
                this.forceDisconnected = false;
                this.statePtr = null;
                this.vibPtr = null;
                this.origSlot = args[0].toInt32();
                this.mappedSlot = this.origSlot;
                this.isGetState = isGetState;
                this.isSetState = isSetState;
                this.isEx = isEx;

                if (this.isOuter) {{
                    outerCalls++;
                    if (this.origSlot >= 0 && this.origSlot <= 3) {{
                        callsByOrig[this.origSlot]++;
                        const mapped = SLOT_MAP[this.origSlot];
                        this.mappedSlot = mapped;
                        if (mapped === -1) {{
                            disabledCalls++;
                            this.forceDisconnected = true;
                            if (isGetState) this.statePtr = args[1];
                            args[0] = ptr(0xFE);
                        }} else {{
                            callsByTarget[mapped]++;
                            if (isGetState) this.statePtr = args[1];
                            if (isSetState) this.vibPtr = args[1];
                            if (mapped !== this.origSlot) remapCount++;
                            args[0] = ptr(mapped);
                        }}
                    }}
                }} else {{
                    nestedCalls++;
                }}
            }},
            onLeave(retval) {{
                const tid = this.threadId;
                let rc = retval.toInt32();

                if (this.isOuter && this.origSlot >= 0 && this.origSlot <= 3) {{
                    if (this.forceDisconnected) {{
                        if (this.statePtr && !this.statePtr.isNull()) {{
                            try {{ this.statePtr.writeByteArray(new Uint8Array(16)); }} catch (_) {{}}
                        }}
                        rc = 1167;
                        retval.replace(ptr(1167));
                    }} else if (this.isGetState && this.statePtr && !this.statePtr.isNull()) {{
                        const realFn = this.isEx ? sysGetStateEx : sysGetState;
                        if (realFn) {{
                            try {{
                                // threadDepth[tid] > 0 here so calling realFn will not recurse
                                rc = realFn(this.mappedSlot, this.statePtr);
                                sysForwards++;
                                retval.replace(ptr(rc));
                            }} catch (_) {{}}
                        }}
                    }} else if (this.isSetState && this.vibPtr && !this.vibPtr.isNull() && sysSetState) {{
                        try {{
                            rc = sysSetState(this.mappedSlot, this.vibPtr);
                            retval.replace(ptr(rc));
                        }} catch (_) {{}}
                    }}

                    if (sampleLogsLeft > 0 && (this.mappedSlot !== this.origSlot || this.forceDisconnected)) {{
                        sampleLogsLeft--;
                        dbg(`${{modName}}!${{label}} tid=${{tid}} slot ${{this.origSlot}}->${{this.mappedSlot}} rc=${{rc}} fwd=${{!!sysGetState}}`);
                    }}
                    if (DEBUG && this.isGetState && rc === 0 && this.statePtr && !this.statePtr.isNull()) {{
                        try {{
                            const pkt = this.statePtr.readU32();
                            const btns = this.statePtr.add(4).readU16();
                            if (btns !== lastButtonsByOrig[this.origSlot]) {{
                                lastButtonsByOrig[this.origSlot] = btns;
                                if (btns !== 0) {{
                                    dbg(`INPUT gameP${{this.origSlot + 1}} (real slot ${{this.mappedSlot}}) btn=0x${{btns.toString(16).toUpperCase().padStart(4, '0')}} pkt=${{pkt}} via ${{modName}}!${{label}}`);
                                }}
                            }}
                        }} catch (_) {{}}
                    }}
                    maybeReportStats(this.origSlot, this.mappedSlot);
                }}

                const nextDepth = (threadDepth.get(tid) || 1) - 1;
                if (nextDepth <= 0) threadDepth.delete(tid);
                else threadDepth.set(tid, nextDepth);
            }}
        }});
        return true;
    }} catch (err) {{
        send({{ type: 'warn', msg: `Failed to hook ${{modName}}!${{label}}: ${{err}}` }});
        return false;
    }}
}}

function hookModule(mod) {{
    if (!mod || !XINPUT_RE.test(mod.name)) return;
    const modKey = mod.path.toLowerCase();
    maybeCaptureSysBackend(mod);
    if (hookedModules.has(modKey)) return;
    hookedModules.add(modKey);

    dbg(`Found module: ${{mod.name}} base=${{mod.base}} size=${{mod.size}} path=${{mod.path}}`);
    const hookedList = [];
    for (const fn of HOOKED_FUNCS) {{
        const addr = mod.findExportByName(fn);
        if (addr && attachXInputExport(mod.name, fn, addr, fn === 'XInputGetState', fn === 'XInputSetState', false)) {{
            hookedList.push(`${{fn}}@${{addr}}`);
        }}
    }}

    if (getProcAddress) {{
        try {{
            const ord100 = getProcAddress(mod.base, ptr(100));
            if (ord100 && !ord100.isNull()) {{
                if (attachXInputExport(mod.name, 'Ordinal100(XInputGetStateEx)', ord100, true, false, true)) {{
                    hookedList.push(`XInputGetStateEx(ord100)@${{ord100}}`);
                }}
            }}
        }} catch (_) {{}}
    }}

    if (hookedList.length > 0) {{
        send({{
            type: 'hooked',
            module: mod.name,
            path: mod.path,
            exports: hookedList,
        }});
    }}
}}

let firstScan = true;
function scanAllModules() {{
    const all = Process.enumerateModules();
    if (firstScan) {{
        firstScan = false;
        dbg(`Scanning ${{all.length}} loaded modules for xinput*.dll...`);
    }}
    for (const mod of all) {{
        hookModule(mod);
    }}
}}

recv('update_map', function onUpdate(msg) {{
    if (Array.isArray(msg.slot_map) && msg.slot_map.length === 4) {{
        for (let i = 0; i < 4; i++) SLOT_MAP[i] = msg.slot_map[i];
        send({{ type: 'info', msg: 'Live slot map updated: ' + JSON.stringify(SLOT_MAP) }});
    }}
    recv('update_map', onUpdate);
}});

scanAllModules();
setInterval(scanAllModules, 500);
send({{ type: 'ready', slot_map: SLOT_MAP, modules: Array.from(hookedModules), debug: DEBUG }});
"""


def pid_has_visible_window(target_pid: int) -> bool:
    """Returns True if target_pid owns at least one visible top-level window."""
    if os.name != "nt":
        return True
    found = False
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    user32 = ctypes.windll.user32

    def _cb(hwnd, lparam):
        nonlocal found
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == target_pid:
            found = True
            return False
        return True

    try:
        user32.EnumWindows(WNDENUMPROC(_cb), 0)
    except Exception:
        return False
    return found


# ---------------------------------------------------------------------------
# Background Worker: Launch / Attach / Frida Hook / pnputil Isolation
# ---------------------------------------------------------------------------
class HookWorker(QObject):
    log = Signal(str)
    status = Signal(str, str)  # (text, color_hex)
    hooked_pid = Signal(int)
    finished = Signal()

    def __init__(
        self,
        slot_map: List[int],
        mode: str,
        launch_game: bool = True,
        disable_dev_ids: Optional[List[str]] = None,
        debug: bool = False,
    ) -> None:
        super().__init__()
        self.slot_map = list(slot_map)
        self.mode = mode  # "frida" or "pnputil"
        self.launch_game = launch_game
        self.disable_dev_ids = disable_dev_ids or []
        self.debug = debug
        self._stop_event = threading.Event()
        self._script = None
        self._session = None
        self._disabled_applied: List[str] = []

    def stop(self) -> None:
        self._stop_event.set()

    def update_slot_map(self, new_map: List[int]) -> None:
        self.slot_map = list(new_map)
        if self.mode == "proxy":
            self._write_proxy_map(self.slot_map)
            self.log.emit(f"[Proxy] Live slot map updated: {self.slot_map}")
        elif self._script is not None:
            try:
                self._script.post({"type": "update_map", "slot_map": self.slot_map})
            except Exception:
                pass

    def _write_proxy_map(self, slot_map: List[int]) -> None:
        bin_dir = os.path.dirname(GAME_BIN_EXE)
        ini_path = os.path.join(bin_dir, "sfv_xinput_map.ini")
        lines = [f"{i}={slot_map[i]}\n" for i in range(4)]
        with open(ini_path, "w", encoding="utf-8") as f:
            f.writelines(lines)

    def _restore_proxy_dlls(self) -> None:
        bin_dir = os.path.dirname(GAME_BIN_EXE)
        for name in ("xinput1_3.dll", "xinput1_4.dll"):
            dst = os.path.join(bin_dir, name)
            bak = dst + ".sfv_orig"
            if os.path.exists(bak):
                try:
                    import shutil
                    shutil.move(bak, dst)
                    self.log.emit(f"[Proxy] Restored original {name}")
                except Exception as exc:
                    self.log.emit(f"[WARN] Could not restore {name}: {exc}")
        ini_path = os.path.join(bin_dir, "sfv_xinput_map.ini")
        if os.path.exists(ini_path):
            try:
                os.remove(ini_path)
            except Exception:
                pass

    def _run_proxy_mode(self) -> None:
        import shutil

        if not os.path.exists(PROXY_DLL_PATH):
            self.log.emit(f"[ERROR] Missing proxy DLL: {PROXY_DLL_PATH}")
            self.status.emit("Proxy DLL Missing", "#E63946")
            return

        bin_dir = os.path.dirname(GAME_BIN_EXE)
        self.status.emit("Installing XInput Proxy...", "#F4A261")
        for name in ("xinput1_3.dll", "xinput1_4.dll"):
            dst = os.path.join(bin_dir, name)
            bak = dst + ".sfv_orig"
            if os.path.exists(dst) and not os.path.exists(bak):
                shutil.copy2(dst, bak)
                self.log.emit(f"[Proxy] Backed up {name} -> {name}.sfv_orig")
            shutil.copy2(PROXY_DLL_PATH, dst)
            self.log.emit(f"[Proxy] Installed native XInput proxy -> {name}")

        self._write_proxy_map(self.slot_map)
        self.log.emit(f"[Proxy] Wrote sfv_xinput_map.ini: [P1,P2,P3,P4] -> {self.slot_map}")

        if self.launch_game:
            if not os.path.exists(GAME_EXE):
                self.log.emit(f"[ERROR] Game not found: {GAME_EXE}")
                self.status.emit("Game Not Found", "#E63946")
                return
            self.log.emit(f"[Launch] Starting {GAME_EXE} (Native Proxy DLL — zero crash!)")
            subprocess.Popen([GAME_EXE], cwd=BASE_DIR)

        self.status.emit("ACTIVE • Native XInput Proxy", "#2EC4B6")
        # Wait up to 25s for SFV to appear (handles launcher -> Win64 stub handoff)
        seen = False
        for _ in range(50):
            if self._stop_event.is_set():
                return
            if self._any_sfv_running():
                seen = True
                break
            time.sleep(0.5)

        absent_streak = 0
        while not self._stop_event.is_set():
            if self._any_sfv_running():
                seen = True
                absent_streak = 0
            else:
                absent_streak += 1
                # Require 5 consecutive seconds of absence so stub handoffs don't restore early
                if seen and absent_streak >= 5:
                    self.log.emit("[Launch] StreetFighterV.exe exited.")
                    break
                if not seen and absent_streak >= 20:
                    self.log.emit("[WARN] StreetFighterV.exe did not stay running.")
                    break
            time.sleep(1.0)

    def _find_sfv_pid(self, prefer_bin: bool = True) -> Optional[int]:
        fallback_pid = None
        for proc in psutil.process_iter(["pid", "name", "exe"]):
            try:
                name = (proc.info.get("name") or "").lower()
                if name != "streetfighterv.exe":
                    continue
                exe = (proc.info.get("exe") or "").lower()
                if "binaries\\win64\\streetfighterv.exe" in exe:
                    return proc.info["pid"]
                if not prefer_bin:
                    return proc.info["pid"]
                fallback_pid = proc.info["pid"]
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return fallback_pid

    def _any_sfv_running(self) -> bool:
        for proc in psutil.process_iter(["name"]):
            try:
                if (proc.info.get("name") or "").lower() == "streetfighterv.exe":
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return False

    def _on_frida_message(self, message, data) -> None:
        if message["type"] == "send":
            p = message.get("payload", {})
            t = p.get("type")
            if t == "ready":
                self.log.emit(
                    f"[Frida] Hook active! Slot map [P1,P2,P3,P4] -> {p.get('slot_map')} (debug={p.get('debug')})"
                )
            elif t == "hooked":
                exports = p.get("exports", [])
                self.log.emit(
                    f"[Frida] Hooked {p.get('module')} ({len(exports)} exports)"
                )
                if self.debug:
                    self.log.emit(f"[DEBUG]   path={p.get('path')} exports={exports}")
            elif t == "stats":
                if self.debug:
                    self.log.emit(
                        f"[DEBUG] stats outer={p.get('outer')} nested(skipped)={p.get('nested')} "
                        f"remaps={p.get('remaps')} disabled={p.get('disabled')} "
                        f"byOrig={p.get('byOrig')} byTarget={p.get('byTarget')}"
                    )
                else:
                    self.log.emit(
                        f"[Frida] Remapped {p.get('remaps')} calls (last: Game Slot {p.get('lastOrig')} -> Real Slot {p.get('lastTarget')})"
                    )
            elif t == "debug":
                self.log.emit(f"[DEBUG] {p.get('msg')}")
            elif t == "warn":
                self.log.emit(f"[WARN] {p.get('msg')}")
            elif t == "info":
                self.log.emit(f"[Frida] {p.get('msg')}")
        elif message["type"] == "error":
            self.log.emit(f"[Frida ERROR] {message.get('description', message)}")

    def _run_reorder_mode(self) -> None:
        """
        Zero-crash, all-controllers-enabled XInput slot reorder!
        1. Identifies which PnP device corresponds to each XInput slot (0..3)
           by briefly disabling one device at a time and checking which slot
           drops.
        2. Disables all controller devices briefly, then re-enables them one
           by one starting with the user's preferred P1 device (Slot 0),
           followed by P2 (Slot 1), P3 (Slot 2), etc.
        3. Launches StreetFighterV.exe cleanly with ZERO injection / ZERO crashes.
        """
        reader = XInputReader()
        devs = enumerate_xinput_pnp_devices()
        if not devs:
            self.log.emit("[ERROR] No XInput/Xbox USB controller devices found.")
            self.status.emit("No Devices", "#E63946")
            return

        desired_p1_slot = self.slot_map[0]
        if desired_p1_slot < 0:
            self.log.emit("[ERROR] Game P1 cannot be Disabled in Slot Reorder mode.")
            self.status.emit("Invalid P1", "#E63946")
            return

        self.status.emit("Identifying controllers...", "#F4A261")
        self.log.emit(f"[Reorder] Mapping {len(devs)} PnP device(s) to XInput slots...")

        def active_slots() -> set:
            return {i for i in range(4) if reader.get_state(i) is not None}

        # Step 1: Identify each device's current XInput slot
        slot_to_dev: Dict[int, str] = {}
        dev_ids = [d["id"] for d in devs]
        for dev in devs:
            if self._stop_event.is_set():
                return
            dev_id = dev["id"]
            before = active_slots()
            ok, rc, msg = set_device_enabled(dev_id, False)
            if not ok:
                self.log.emit(f"[WARN] Could not toggle {dev_id}: {msg}")
                continue
            time.sleep(0.6)
            after = active_slots()
            dropped = before - after
            if dropped:
                for s in dropped:
                    slot_to_dev[s] = dev_id
                    self.log.emit(f"[Reorder] Slot {s} == {dev['desc']} ({dev_id})")
            # Leave disabled for now so we can re-enable in exact desired order
            self._disabled_applied.append(dev_id)

        if self._stop_event.is_set():
            return

        if desired_p1_slot not in slot_to_dev:
            self.log.emit(
                f"[ERROR] Could not identify which PnP device is on Slot {desired_p1_slot}. "
                f"Mapped slots: {slot_to_dev}. Restoring any disabled devices..."
            )
            self.status.emit("Reorder Failed", "#E63946")
            return

        # Step 2: Determine exact re-enable order: [P1, P2, P3, P4, ...rest]
        ordered_devs: List[str] = []
        for game_slot in range(4):
            real_slot = self.slot_map[game_slot]
            if real_slot in slot_to_dev:
                did = slot_to_dev[real_slot]
                if did not in ordered_devs:
                    ordered_devs.append(did)
        for did in dev_ids:
            if did not in ordered_devs:
                ordered_devs.append(did)

        self.status.emit("Reordering XInput slots...", "#F4A261")
        time.sleep(0.4)

        # Step 3: Re-enable one by one so Windows assigns Slot 0 = P1, Slot 1 = P2, etc.
        for idx, did in enumerate(ordered_devs):
            if self._stop_event.is_set():
                return
            before = active_slots()
            ok, rc, msg = set_device_enabled(did, True)
            if ok:
                if did in self._disabled_applied:
                    self._disabled_applied.remove(did)
            else:
                self.log.emit(f"[WARN] Failed to re-enable {did}: {msg}")
            # Wait up to 3.5s for this controller to come back online before enabling the next
            assigned = None
            for _ in range(14):
                time.sleep(0.25)
                added = active_slots() - before
                if added:
                    assigned = sorted(added)[0]
                    break
            role = f"P{idx + 1}"
            self.log.emit(
                f"[Reorder] Enabled {role} -> {did} (assigned XInput Slot {assigned})"
            )

        final_slots = sorted(active_slots())
        self.log.emit(f"[Reorder] All controllers restored! Active XInput slots: {final_slots}")

        if self.launch_game:
            if not os.path.exists(GAME_EXE):
                self.log.emit(f"[ERROR] Game not found: {GAME_EXE}")
                self.status.emit("Game Not Found", "#E63946")
                return
            self.log.emit(f"[Launch] Starting {GAME_EXE} (no hook, zero crash!)")
            subprocess.Popen([GAME_EXE], cwd=BASE_DIR)

        self.status.emit(f"READY • Slots {final_slots}", "#2EC4B6")

    def run(self) -> None:
        try:
            if self.mode == "proxy":
                self._run_proxy_mode()
            elif self.mode == "reorder":
                self._run_reorder_mode()
            elif self.mode == "pnputil":
                self._run_pnputil_mode()
            else:
                self._run_frida_mode()
        except Exception as exc:
            self.log.emit(f"[ERROR] {exc}")
            self.status.emit("Error", "#E63946")
        finally:
            self._cleanup()
            self.finished.emit()

    def _run_pnputil_mode(self) -> None:
        if self.disable_dev_ids:
            self.status.emit("Isolating devices...", "#F4A261")
            for dev_id in self.disable_dev_ids:
                self.log.emit(f"[pnputil] Disabling: {dev_id}")
                ok, rc, msg = set_device_enabled(dev_id, False)
                if ok:
                    self._disabled_applied.append(dev_id)
                else:
                    self.log.emit(f"[WARN] Could not disable {dev_id}: {msg}")
            time.sleep(1.0)

        if self.launch_game:
            if not os.path.exists(GAME_EXE):
                self.log.emit(f"[ERROR] Game not found: {GAME_EXE}")
                self.status.emit("Game Not Found", "#E63946")
                return
            self.log.emit(f"[Launch] Starting {GAME_EXE}")
            subprocess.Popen([GAME_EXE], cwd=BASE_DIR)

        self.status.emit("Running (Isolated Mode)", "#2EC4B6")
        # Wait up to 20s for SFV to appear
        for _ in range(40):
            if self._stop_event.is_set():
                return
            if self._any_sfv_running():
                break
            time.sleep(0.5)

        while not self._stop_event.is_set():
            if not self._any_sfv_running():
                self.log.emit("[Launch] StreetFighterV.exe exited.")
                break
            time.sleep(1.0)

    def _run_frida_mode(self) -> None:
        import frida

        if self.launch_game:
            existing = self._find_sfv_pid(prefer_bin=True)
            if existing:
                self.log.emit(
                    f"[Info] StreetFighterV.exe already running (PID {existing}); attaching..."
                )
            else:
                if not os.path.exists(GAME_EXE):
                    self.log.emit(f"[ERROR] Game not found: {GAME_EXE}")
                    self.status.emit("Game Not Found", "#E63946")
                    return
                self.status.emit("Launching SFV...", "#F4A261")
                self.log.emit(f"[Launch] Starting {GAME_EXE}")
                subprocess.Popen([GAME_EXE], cwd=BASE_DIR)

        self.status.emit("Waiting for Win64 process...", "#F4A261")
        attached = False
        dead_pids = set()
        pid_attempts = {}
        deadline = time.time() + 45.0

        while not self._stop_event.is_set() and time.time() < deadline:
            # Prefer Binaries\Win64\StreetFighterV.exe, skip already-dead stub PIDs
            target_pid = None
            fallback_pid = None
            for proc in psutil.process_iter(["pid", "name", "exe"]):
                try:
                    pid = proc.info["pid"]
                    if pid in dead_pids:
                        continue
                    name = (proc.info.get("name") or "").lower()
                    if name != "streetfighterv.exe":
                        continue
                    exe = (proc.info.get("exe") or "").lower()
                    if self.debug:
                        self.log.emit(f"[DEBUG] Candidate PID {pid}: {exe}")
                    if "binaries\\win64\\streetfighterv.exe" in exe:
                        target_pid = pid
                        break
                    fallback_pid = pid
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue

            if not target_pid:
                target_pid = fallback_pid

            if not target_pid:
                time.sleep(0.25)
                continue

            # Wait until the Win64 process has settled past unpacking / winmm.dll init
            # (attaching too early kills SFV; waiting for a visible window or >=7s works cleanly)
            try:
                proc_obj = psutil.Process(target_pid)
                proc_exe = (proc_obj.exe() or "").lower()
                if "binaries\\win64\\streetfighterv.exe" not in proc_exe and time.time() < deadline - 5:
                    if self.debug:
                        self.log.emit(f"[DEBUG] Waiting for Win64 child (currently seeing {proc_exe})...")
                    time.sleep(0.5)
                    continue
                age = time.time() - proc_obj.create_time()
                has_win = pid_has_visible_window(target_pid)
                ready_to_attach = (not self.launch_game) or (has_win and age >= 10.0) or (age >= 14.0)
                if not ready_to_attach:
                    if self.debug:
                        self.log.emit(
                            f"[DEBUG] Waiting for SFV to finish init (PID {target_pid}, age={age:.1f}s, window={has_win})..."
                        )
                    self.status.emit(f"Waiting for SFV window ({age:.0f}s)...", "#F4A261")
                    time.sleep(0.5)
                    continue
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                dead_pids.add(target_pid)
                continue

            try:
                self.log.emit(f"[Frida] Attaching to StreetFighterV.exe (PID {target_pid})...")
                self.status.emit(f"Hooking PID {target_pid}...", "#F4A261")
                self._session = frida.attach(target_pid)
                self.log.emit(f"[Frida] Attached! Loading XInput hook script into PID {target_pid}...")
                script_src = build_frida_script(self.slot_map, debug=self.debug)
                self._script = self._session.create_script(script_src)
                self._script.on("message", self._on_frida_message)
                self._script.load()
                attached = True
                break
            except Exception as exc:
                err_msg = str(exc).lower()
                transient = (
                    "unable to find process" in err_msg
                    or "connection is closed" in err_msg
                    or "process terminated" in err_msg
                    or "process not found" in err_msg
                    or isinstance(
                        exc,
                        (
                            frida.ProcessNotFoundError,
                            frida.InvalidOperationError,
                            frida.TransportError,
                        ),
                    )
                )
                if transient:
                    still_alive = psutil.pid_exists(target_pid)
                    self.log.emit(
                        f"[Frida] Transient error on PID {target_pid} (alive={still_alive}): {exc}. Rescanning..."
                    )
                    if not still_alive:
                        dead_pids.add(target_pid)
                    else:
                        pid_attempts[target_pid] = pid_attempts.get(target_pid, 0) + 1
                        if pid_attempts[target_pid] >= 3:
                            self.log.emit(
                                f"[ERROR] PID {target_pid} rejected Frida {pid_attempts[target_pid]} times; aborting retry loop."
                            )
                            self.status.emit("Hook Failed", "#E63946")
                            return
                    self._cleanup_frida_only()
                    time.sleep(0.75)
                    continue
                raise

        if self._stop_event.is_set():
            return

        if not attached or not target_pid:
            self.log.emit("[ERROR] Timed out waiting for a live StreetFighterV.exe process.")
            self.status.emit("Timed Out", "#E63946")
            return

        self.hooked_pid.emit(target_pid)
        self.status.emit(f"HOOKED • PID {target_pid}", "#2EC4B6")

        attach_time = time.time()
        while not self._stop_event.is_set():
            if not psutil.pid_exists(target_pid):
                # If it exited within 8s, check if a child/restarted SFV process replaced it
                if time.time() - attach_time < 8.0:
                    dead_pids.add(target_pid)
                    self._cleanup_frida_only()
                    time.sleep(0.5)
                    replacement = self._find_sfv_pid(prefer_bin=True)
                    if replacement and replacement not in dead_pids:
                        self.log.emit(
                            f"[Frida] Process respawned as PID {replacement}; re-attaching..."
                        )
                        try:
                            self._session = frida.attach(replacement)
                            script_src = build_frida_script(self.slot_map, debug=self.debug)
                            self._script = self._session.create_script(script_src)
                            self._script.on("message", self._on_frida_message)
                            self._script.load()
                            target_pid = replacement
                            attach_time = time.time()
                            self.hooked_pid.emit(target_pid)
                            self.status.emit(f"HOOKED • PID {target_pid}", "#2EC4B6")
                            continue
                        except Exception as exc:
                            self.log.emit(f"[WARN] Re-attach failed: {exc}")
                self.log.emit(f"[Launch] Game process (PID {target_pid}) exited.")
                break
            time.sleep(0.5)

    def _cleanup_frida_only(self) -> None:
        if self._script is not None:
            try:
                self._script.unload()
            except Exception:
                pass
            self._script = None
        if self._session is not None:
            try:
                self._session.detach()
            except Exception:
                pass
            self._session = None

    def _cleanup(self) -> None:
        self._cleanup_frida_only()
        if self.mode == "proxy":
            self._restore_proxy_dlls()
        if self._disabled_applied:
            self.log.emit("[pnputil] Restoring disabled controllers...")
            for dev_id in self._disabled_applied:
                ok, rc, msg = set_device_enabled(dev_id, True)
                if ok:
                    self.log.emit(f"[pnputil] Restored: {dev_id}")
                else:
                    self.log.emit(f"[WARN] Failed to restore {dev_id}: {msg}")
            self._disabled_applied.clear()


# ---------------------------------------------------------------------------
# Custom QPainter Live Gamepad Visualizer
# ---------------------------------------------------------------------------
class GamepadCanvas(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumSize(460, 225)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._connected = False
        self._buttons = 0
        self._lt = 0
        self._rt = 0
        self._lx = 0
        self._ly = 0
        self._rx = 0
        self._ry = 0

    def update_state(self, state: Optional[XINPUT_STATE]) -> None:
        if state is None:
            self._connected = False
            self._buttons = 0
            self._lt = self._rt = 0
            self._lx = self._ly = self._rx = self._ry = 0
        else:
            gp = state.Gamepad
            self._connected = True
            self._buttons = gp.wButtons
            self._lt = gp.bLeftTrigger
            self._rt = gp.bRightTrigger
            self._lx = gp.sThumbLX
            self._ly = gp.sThumbLY
            self._rx = gp.sThumbRX
            self._ry = gp.sThumbRY
        self.update()

    def _btn(self, mask: int) -> bool:
        return bool(self._buttons & mask)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        w, h = self.width(), self.height()
        cx = w / 2.0
        cy = h / 2.0 + 12

        # Outer card background
        p.setPen(QPen(QColor("#2A2F3E"), 1.5))
        p.setBrush(QColor("#12151E"))
        p.drawRoundedRect(QRectF(2, 2, w - 4, h - 4), 12, 12)

        if not self._connected:
            p.setPen(QColor("#6B7280"))
            f = QFont("Segoe UI", 11, QFont.Medium)
            p.setFont(f)
            p.drawText(QRectF(0, 0, w, h), Qt.AlignCenter, "Slot Disconnected — Select an Active Controller")
            return

        # Controller body silhouette
        body = QPainterPath()
        body.addRoundedRect(QRectF(cx - 175, cy - 68, 350, 140), 42, 42)
        p.setPen(QPen(QColor("#32384B"), 2))
        p.setBrush(QColor("#1D2230"))
        p.drawPath(body)

        # Triggers (LT / RT) bars
        self._draw_trigger(p, cx - 150, cy - 96, 86, 16, self._lt, "LT")
        self._draw_trigger(p, cx + 64, cy - 96, 86, 16, self._rt, "RT")

        # Bumpers (LB / RB)
        self._draw_pill(p, cx - 148, cy - 72, 74, 15, self._btn(XINPUT_GAMEPAD_LEFT_SHOULDER), "LB")
        self._draw_pill(p, cx + 74, cy - 72, 74, 15, self._btn(XINPUT_GAMEPAD_RIGHT_SHOULDER), "RB")

        # Left Analog Stick
        self._draw_stick(
            p,
            cx - 102,
            cy - 10,
            self._lx,
            self._ly,
            self._btn(XINPUT_GAMEPAD_LEFT_THUMB),
            "LS",
        )

        # Right Analog Stick
        self._draw_stick(
            p,
            cx + 48,
            cy + 26,
            self._rx,
            self._ry,
            self._btn(XINPUT_GAMEPAD_RIGHT_THUMB),
            "RS",
        )

        # D-Pad
        self._draw_dpad(p, cx - 50, cy + 28)

        # Center Back / Start
        self._draw_pill(p, cx - 34, cy - 22, 26, 14, self._btn(XINPUT_GAMEPAD_BACK), "BK", 7)
        self._draw_pill(p, cx + 8, cy - 22, 26, 14, self._btn(XINPUT_GAMEPAD_START), "ST", 7)

        # Face Buttons (A, B, X, Y)
        fcx, fcy = cx + 104, cy - 12
        self._draw_face(p, fcx, fcy - 23, self._btn(XINPUT_GAMEPAD_Y), "Y", QColor("#F4C430"))
        self._draw_face(p, fcx + 23, fcy, self._btn(XINPUT_GAMEPAD_B), "B", QColor("#E63946"))
        self._draw_face(p, fcx - 23, fcy, self._btn(XINPUT_GAMEPAD_X), "X", QColor("#3A86FF"))
        self._draw_face(p, fcx, fcy + 23, self._btn(XINPUT_GAMEPAD_A), "A", QColor("#2EC4B6"))

        # Numeric stick readout at bottom
        p.setPen(QColor("#8E97AE"))
        p.setFont(QFont("Consolas", 8))
        info = f"L({self._lx:+6d},{self._ly:+6d})   R({self._rx:+6d},{self._ry:+6d})   LT:{self._lt:3d}  RT:{self._rt:3d}"
        p.drawText(QRectF(10, h - 22, w - 20, 16), Qt.AlignCenter, info)

    def _draw_trigger(self, p: QPainter, x, y, w, h, val, label) -> None:
        ratio = val / 255.0
        p.setPen(QPen(QColor("#384056"), 1.2))
        p.setBrush(QColor("#0F121A"))
        p.drawRoundedRect(QRectF(x, y, w, h), 5, 5)
        if ratio > 0.01:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#E63946"))
            p.drawRoundedRect(QRectF(x + 1, y + 1, (w - 2) * ratio, h - 2), 4, 4)
        p.setPen(QColor("#E5E7EB"))
        p.setFont(QFont("Segoe UI", 7, QFont.Bold))
        p.drawText(QRectF(x, y, w, h), Qt.AlignCenter, f"{label} {val}")

    def _draw_pill(self, p: QPainter, x, y, w, h, active, label, font_sz=8) -> None:
        p.setPen(QPen(QColor("#E63946") if active else QColor("#3B4257"), 1.4))
        p.setBrush(QColor("#E63946") if active else QColor("#262C3D"))
        p.drawRoundedRect(QRectF(x, y, w, h), h / 2.0, h / 2.0)
        p.setPen(QColor("#FFFFFF") if active else QColor("#C5CBD8"))
        p.setFont(QFont("Segoe UI", font_sz, QFont.Bold))
        p.drawText(QRectF(x, y, w, h), Qt.AlignCenter, label)

    def _draw_stick(self, p: QPainter, cx, cy, sx, sy, pressed, label) -> None:
        r = 25
        p.setPen(QPen(QColor("#E63946") if pressed else QColor("#3E465E"), 2))
        p.setBrush(QColor("#141824"))
        p.drawEllipse(QPointF(cx, cy), r, r)

        nx = max(-1.0, min(1.0, sx / 32767.0))
        ny = max(-1.0, min(1.0, sy / 32767.0))
        dx = nx * (r - 9)
        dy = -ny * (r - 9)

        p.setPen(QPen(QColor("#FFFFFF") if pressed else QColor("#64708C"), 1.5))
        p.setBrush(QColor("#E63946") if pressed else QColor("#2E3548"))
        p.drawEllipse(QPointF(cx + dx, cy + dy), 11, 11)

        p.setPen(QColor("#D1D5DB"))
        p.setFont(QFont("Segoe UI", 6, QFont.Bold))
        p.drawText(QRectF(cx + dx - 10, cy + dy - 7, 20, 14), Qt.AlignCenter, label)

    def _draw_dpad(self, p: QPainter, cx, cy) -> None:
        arm = 11
        length = 14
        dirs = [
            (cx - arm / 2, cy - arm / 2 - length, arm, length, self._btn(XINPUT_GAMEPAD_DPAD_UP)),
            (cx - arm / 2, cy + arm / 2, arm, length, self._btn(XINPUT_GAMEPAD_DPAD_DOWN)),
            (cx - arm / 2 - length, cy - arm / 2, length, arm, self._btn(XINPUT_GAMEPAD_DPAD_LEFT)),
            (cx + arm / 2, cy - arm / 2, length, arm, self._btn(XINPUT_GAMEPAD_DPAD_RIGHT)),
        ]
        # center hub
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#2A3142"))
        p.drawRect(QRectF(cx - arm / 2, cy - arm / 2, arm, arm))
        for x, y, w, h, active in dirs:
            p.setPen(QPen(QColor("#2EC4B6") if active else QColor("#3E465E"), 1))
            p.setBrush(QColor("#2EC4B6") if active else QColor("#262C3D"))
            p.drawRoundedRect(QRectF(x, y, w, h), 2, 2)

    def _draw_face(self, p: QPainter, cx, cy, active, label, color: QColor) -> None:
        r = 12
        p.setPen(QPen(color, 2))
        p.setBrush(color if active else QColor("#232838"))
        p.drawEllipse(QPointF(cx, cy), r, r)
        p.setPen(QColor("#0F1117") if active else color)
        p.setFont(QFont("Segoe UI", 8, QFont.Bold))
        p.drawText(QRectF(cx - r, cy - r, r * 2, r * 2), Qt.AlignCenter, label)


# ---------------------------------------------------------------------------
# Slot Card Widget
# ---------------------------------------------------------------------------
class SlotCard(QFrame):
    selected_slot = Signal(int)
    set_p1_requested = Signal(int)

    def __init__(self, slot_idx: int, parent=None) -> None:
        super().__init__(parent)
        self.slot_idx = slot_idx
        self._is_selected = False
        self._connected = False
        self.setObjectName("SlotCard")
        self.setCursor(Qt.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)

        top = QHBoxLayout()
        self.lbl_title = QLabel(f"SLOT {slot_idx}")
        self.lbl_title.setStyleSheet("font-size: 13px; font-weight: 700; color: #F3F4F6;")
        self.lbl_role = QLabel("")
        self.lbl_role.setStyleSheet(
            "font-size: 10px; font-weight: 700; padding: 2px 7px; border-radius: 8px; "
            "background: #2D3345; color: #9CA3AF;"
        )
        top.addWidget(self.lbl_title)
        top.addStretch()
        top.addWidget(self.lbl_role)
        lay.addLayout(top)

        self.lbl_status = QLabel("● Disconnected")
        self.lbl_status.setStyleSheet("font-size: 11px; color: #6B7280;")
        lay.addWidget(self.lbl_status)

        self.lbl_activity = QLabel("Idle")
        self.lbl_activity.setStyleSheet("font-size: 10px; color: #6B7280; font-family: Consolas;")
        lay.addWidget(self.lbl_activity)

        self.btn_p1 = QPushButton("Set as P1")
        self.btn_p1.setFixedHeight(26)
        self.btn_p1.setCursor(Qt.PointingHandCursor)
        self.btn_p1.setStyleSheet(
            "QPushButton { background: #262C3D; color: #E5E7EB; border: 1px solid #3B4257; "
            "border-radius: 6px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: #E63946; border-color: #E63946; color: white; }"
        )
        self.btn_p1.clicked.connect(lambda: self.set_p1_requested.emit(self.slot_idx))
        lay.addWidget(self.btn_p1)

        self._apply_border()

    def mousePressEvent(self, event) -> None:
        self.selected_slot.emit(self.slot_idx)
        super().mousePressEvent(event)

    def set_selected(self, sel: bool) -> None:
        self._is_selected = sel
        self._apply_border()

    def set_role(self, role_text: str, is_p1: bool = False) -> None:
        if not role_text:
            self.lbl_role.setVisible(False)
            return
        self.lbl_role.setVisible(True)
        self.lbl_role.setText(role_text)
        if is_p1:
            self.lbl_role.setStyleSheet(
                "font-size: 10px; font-weight: 800; padding: 2px 8px; border-radius: 8px; "
                "background: #E63946; color: white;"
            )
        else:
            self.lbl_role.setStyleSheet(
                "font-size: 10px; font-weight: 700; padding: 2px 7px; border-radius: 8px; "
                "background: #233845; color: #2EC4B6;"
            )

    def update_state(self, state: Optional[XINPUT_STATE]) -> None:
        if state is None:
            self._connected = False
            self.lbl_status.setText("● Disconnected")
            self.lbl_status.setStyleSheet("font-size: 11px; color: #6B7280;")
            self.lbl_activity.setText("—")
        else:
            self._connected = True
            gp = state.Gamepad
            active_input = (
                gp.wButtons != 0
                or gp.bLeftTrigger > 20
                or gp.bRightTrigger > 20
                or abs(gp.sThumbLX) > 8000
                or abs(gp.sThumbLY) > 8000
                or abs(gp.sThumbRX) > 8000
                or abs(gp.sThumbRY) > 8000
            )
            if active_input:
                self.lbl_status.setText("● INPUT ACTIVE")
                self.lbl_status.setStyleSheet("font-size: 11px; font-weight: 700; color: #F4C430;")
            else:
                self.lbl_status.setText("● Connected")
                self.lbl_status.setStyleSheet("font-size: 11px; color: #2EC4B6;")
            self.lbl_activity.setText(f"pkt:{state.dwPacketNumber}  btn:0x{gp.wButtons:04X}")
        self._apply_border()

    def _apply_border(self) -> None:
        if self._is_selected:
            border = "#E63946"
            bg = "#1E2230"
        elif self._connected:
            border = "#2EC4B6"
            bg = "#181C26"
        else:
            border = "#262B3A"
            bg = "#141720"
        self.setStyleSheet(
            f"#SlotCard {{ background: {bg}; border: 1.5px solid {border}; border-radius: 10px; }}"
        )


# ---------------------------------------------------------------------------
# Main Window
# ---------------------------------------------------------------------------
APP_QSS = """
QMainWindow, QWidget {
    background-color: #0F1117;
    color: #E5E7EB;
    font-family: "Segoe UI", Arial, sans-serif;
}
QGroupBox {
    background-color: #161922;
    border: 1px solid #262B3A;
    border-radius: 10px;
    margin-top: 10px;
    padding: 10px 12px 12px 12px;
    font-size: 12px;
    font-weight: 700;
    color: #D1D5DB;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: #F3F4F6;
}
QComboBox {
    background: #1E2230;
    border: 1px solid #353C52;
    border-radius: 6px;
    padding: 5px 10px;
    color: #F3F4F6;
    font-size: 12px;
}
QComboBox::drop-down { border: none; width: 20px; }
QComboBox QAbstractItemView {
    background: #1E2230;
    color: #F3F4F6;
    selection-background-color: #E63946;
}
QPlainTextEdit {
    background: #0B0D12;
    border: 1px solid #262B3A;
    border-radius: 8px;
    color: #B4BDD0;
    font-family: Consolas, monospace;
    font-size: 11px;
    padding: 6px;
}
QCheckBox {
    font-size: 11px;
    color: #C5CBD8;
}
"""


class SFVHookerWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("SFV Controller Hooker & Tester — Player 1 Hook")
        self.resize(980, 740)
        self.setMinimumSize(880, 660)
        self.setStyleSheet(APP_QSS)

        self.xinput = XInputReader()
        self.selected_test_slot = 0
        self.auto_detecting = False
        self.slot_map: List[int] = [0, 1, 2, 3]
        self.pnp_devices: List[Dict[str, str]] = []
        self._hook_thread: Optional[QThread] = None
        self._hook_worker: Optional[HookWorker] = None
        self._rumble_slot: Optional[int] = None

        self._load_config()
        self._build_ui()
        self._sync_combos_from_map()
        self._refresh_pnp()
        self._check_wrapper_notice()

        # Live 30 FPS polling timer
        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll_controllers)
        self._poll_timer.start(33)

        if self.chk_debug.isChecked():
            self._dump_debug_env()
        self.log("Ready. Select or auto-detect your Player 1 controller, test inputs, then launch SFV.")

    # ---------------- UI Construction ----------------
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Header
        header = QHBoxLayout()
        title_box = QVBoxLayout()
        lbl_title = QLabel("SFV CONTROLLER HOOKER")
        lbl_title.setStyleSheet("font-size: 20px; font-weight: 800; color: #FFFFFF; letter-spacing: 0.5px;")
        lbl_sub = QLabel("Live XInput Tester • Player 1 Slot Picker • Admin Process Hook")
        lbl_sub.setStyleSheet("font-size: 11px; color: #9CA3AF;")
        title_box.addWidget(lbl_title)
        title_box.addWidget(lbl_sub)
        header.addLayout(title_box)
        header.addStretch()

        self.badge_admin = QLabel("ADMIN" if is_admin() else "NO ADMIN")
        self.badge_admin.setStyleSheet(
            f"font-size: 10px; font-weight: 800; padding: 4px 10px; border-radius: 10px; "
            f"background: {'#163832' if is_admin() else '#4A1D24'}; "
            f"color: {'#2EC4B6' if is_admin() else '#FF758F'};"
        )
        self.badge_status = QLabel("IDLE")
        self.badge_status.setStyleSheet(
            "font-size: 10px; font-weight: 800; padding: 4px 12px; border-radius: 10px; "
            "background: #232838; color: #D1D5DB;"
        )
        header.addWidget(self.badge_admin)
        header.addWidget(self.badge_status)
        root.addLayout(header)

        # Slot Cards Row
        cards_row = QHBoxLayout()
        cards_row.setSpacing(10)
        self.slot_cards: List[SlotCard] = []
        for i in range(4):
            card = SlotCard(i)
            card.selected_slot.connect(self._on_select_test_slot)
            card.set_p1_requested.connect(self._on_set_p1)
            self.slot_cards.append(card)
            cards_row.addWidget(card)
        root.addLayout(cards_row)

        # Middle Split: Left = Live Tester, Right = Hook Mapping
        mid = QHBoxLayout()
        mid.setSpacing(12)

        # Left: Controller Tester
        tester_grp = QGroupBox("LIVE CONTROLLER TESTER")
        tlay = QVBoxLayout(tester_grp)
        tlay.setSpacing(8)

        t_top = QHBoxLayout()
        self.lbl_testing = QLabel("Testing: XInput Slot 0")
        self.lbl_testing.setStyleSheet("font-size: 12px; font-weight: 700; color: #2EC4B6;")
        t_top.addWidget(self.lbl_testing)
        t_top.addStretch()

        self.btn_auto_pick = QPushButton("⚡ Auto-Detect P1 (Press Button)")
        self.btn_auto_pick.setCursor(Qt.PointingHandCursor)
        self.btn_auto_pick.setStyleSheet(
            "QPushButton { background: #2A2438; color: #F4C430; border: 1px solid #F4C430; "
            "border-radius: 6px; padding: 5px 10px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background: #F4C430; color: #0F1117; }"
        )
        self.btn_auto_pick.clicked.connect(self._toggle_auto_detect)
        t_top.addWidget(self.btn_auto_pick)
        tlay.addLayout(t_top)

        self.gamepad_canvas = GamepadCanvas()
        tlay.addWidget(self.gamepad_canvas)

        t_bot = QHBoxLayout()
        self.btn_rumble = QPushButton("Test Rumble (L+R)")
        self.btn_rumble.setCursor(Qt.PointingHandCursor)
        self.btn_rumble.setStyleSheet(
            "QPushButton { background: #262C3D; color: #E5E7EB; border: 1px solid #3B4257; "
            "border-radius: 6px; padding: 6px 12px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: #37415A; }"
        )
        self.btn_rumble.clicked.connect(self._test_rumble)
        self.lbl_raw = QLabel("wButtons: 0x0000")
        self.lbl_raw.setStyleSheet("font-family: Consolas; font-size: 11px; color: #8E97AE;")
        t_bot.addWidget(self.btn_rumble)
        t_bot.addStretch()
        t_bot.addWidget(self.lbl_raw)
        tlay.addLayout(t_bot)
        mid.addWidget(tester_grp, 3)

        # Right: Hook Configuration
        hook_grp = QGroupBox("HOOK & SLOT MAPPING")
        hlay = QVBoxLayout(hook_grp)
        hlay.setSpacing(8)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        self.role_combos: List[QComboBox] = []
        role_labels = ["Game P1 →", "Game P2 →", "Game P3 →", "Game P4 →"]
        for i, rtext in enumerate(role_labels):
            lbl = QLabel(rtext)
            lbl.setStyleSheet(
                f"font-weight: 700; color: {'#E63946' if i == 0 else '#D1D5DB'};"
            )
            cb = QComboBox()
            cb.addItem("Disabled (Hidden)", -1)
            for s in range(4):
                cb.addItem(f"Real XInput Slot {s}", s)
            cb.currentIndexChanged.connect(lambda _, idx=i: self._on_combo_changed(idx))
            self.role_combos.append(cb)
            grid.addWidget(lbl, i, 0)
            grid.addWidget(cb, i, 1)
        hlay.addLayout(grid)

        self.chk_autoswap = QCheckBox("Auto-swap when changing P1 (prevents duplicates)")
        self.chk_autoswap.setChecked(True)
        hlay.addWidget(self.chk_autoswap)

        self.chk_debug = QCheckBox("Debug logging (writes sfv_debug.log + traces calls/inputs)")
        self.chk_debug.setChecked(DEBUG_MODE)
        self.chk_debug.stateChanged.connect(self._on_debug_toggled)
        hlay.addWidget(self.chk_debug)

        lbl_mode = QLabel("Hook Mode:")
        lbl_mode.setStyleSheet("font-size: 11px; font-weight: 700; color: #9CA3AF; margin-top: 4px;")
        hlay.addWidget(lbl_mode)

        self.cb_mode = QComboBox()
        self.cb_mode.addItem("Native XInput Proxy DLL (Recommended — Zero Crash)", "proxy")
        self.cb_mode.addItem("Frida Process Hook (All Controllers ON)", "frida")
        self.cb_mode.addItem("Reorder XInput Slots (PnP Toggle)", "reorder")
        self.cb_mode.addItem("Device Isolation (Disable Others While Running)", "pnputil")
        self.cb_mode.currentIndexChanged.connect(self._on_mode_changed)
        hlay.addWidget(self.cb_mode)

        # PnPUtil device selection area (only shown in pnputil mode)
        self.pnp_frame = QFrame()
        pnp_lay = QVBoxLayout(self.pnp_frame)
        pnp_lay.setContentsMargins(0, 4, 0, 0)
        pnp_lay.setSpacing(4)
        pnp_hdr = QHBoxLayout()
        pnp_hdr.addWidget(QLabel("Devices to disable while SFV runs:"))
        btn_ref_pnp = QPushButton("Refresh")
        btn_ref_pnp.setFixedHeight(22)
        btn_ref_pnp.clicked.connect(self._refresh_pnp)
        pnp_hdr.addWidget(btn_ref_pnp)
        pnp_lay.addLayout(pnp_hdr)
        self.pnp_checks_box = QVBoxLayout()
        pnp_lay.addLayout(self.pnp_checks_box)
        self.pnp_checks: Dict[str, QCheckBox] = {}
        self.pnp_frame.setVisible(False)
        hlay.addWidget(self.pnp_frame)

        hlay.addStretch()

        self.btn_apply_live = QPushButton("Apply Slot Map Live")
        self.btn_apply_live.setEnabled(False)
        self.btn_apply_live.clicked.connect(self._apply_live_map)
        self.btn_apply_live.setStyleSheet(
            "QPushButton { background: #1F2937; color: #2EC4B6; border: 1px solid #2EC4B6; "
            "border-radius: 6px; padding: 5px; font-weight: 700; font-size: 11px; }"
            "QPushButton:disabled { color: #4B5563; border-color: #374151; }"
        )
        hlay.addWidget(self.btn_apply_live)

        mid.addWidget(hook_grp, 2)
        root.addLayout(mid)

        # Action Buttons Bar
        actions = QHBoxLayout()
        actions.setSpacing(10)

        self.btn_launch = QPushButton("▶  LAUNCH STREET FIGHTER V WITH HOOK")
        self.btn_launch.setFixedHeight(44)
        self.btn_launch.setCursor(Qt.PointingHandCursor)
        self.btn_launch.setStyleSheet(
            "QPushButton { background: #E63946; color: white; border: none; "
            "border-radius: 8px; font-size: 13px; font-weight: 800; letter-spacing: 0.4px; }"
            "QPushButton:hover { background: #F04E5A; }"
            "QPushButton:disabled { background: #4B2328; color: #9CA3AF; }"
        )
        self.btn_launch.clicked.connect(lambda: self._start_hook(launch_game=True))

        self.btn_attach = QPushButton("Hook Running SFV")
        self.btn_attach.setFixedHeight(44)
        self.btn_attach.setCursor(Qt.PointingHandCursor)
        self.btn_attach.setStyleSheet(
            "QPushButton { background: #232838; color: #F3F4F6; border: 1px solid #3B4257; "
            "border-radius: 8px; padding: 0 16px; font-size: 12px; font-weight: 700; }"
            "QPushButton:hover { background: #2F364C; }"
            "QPushButton:disabled { color: #6B7280; }"
        )
        self.btn_attach.clicked.connect(lambda: self._start_hook(launch_game=False))

        self.btn_stop = QPushButton("Detach / Restore")
        self.btn_stop.setFixedHeight(44)
        self.btn_stop.setEnabled(False)
        self.btn_stop.setCursor(Qt.PointingHandCursor)
        self.btn_stop.setStyleSheet(
            "QPushButton { background: #2D2228; color: #FF758F; border: 1px solid #7F2D3A; "
            "border-radius: 8px; padding: 0 16px; font-size: 12px; font-weight: 700; }"
            "QPushButton:disabled { background: #181B24; color: #4B5563; border-color: #262B3A; }"
        )
        self.btn_stop.clicked.connect(self._stop_hook)

        actions.addWidget(self.btn_launch, 3)
        actions.addWidget(self.btn_attach, 1)
        actions.addWidget(self.btn_stop, 1)
        root.addLayout(actions)

        # Log panel
        self.txt_log = QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.setMinimumHeight(115)
        self.txt_log.setMaximumHeight(160)
        root.addWidget(self.txt_log)

        self.slot_cards[self.selected_test_slot].set_selected(True)
        self._update_role_badges()

    # ---------------- Config ----------------
    def _load_config(self) -> None:
        if not os.path.exists(CONFIG_PATH):
            return
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            m = data.get("slot_map")
            if isinstance(m, list) and len(m) == 4:
                self.slot_map = [int(v) if v in (-1, 0, 1, 2, 3) else -1 for v in m]
        except Exception:
            pass

    def _save_config(self) -> None:
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "slot_map": self.slot_map,
                        "mode": self.cb_mode.currentData() if hasattr(self, "cb_mode") else "frida",
                    },
                    f,
                    indent=2,
                )
        except Exception:
            pass

    def _check_wrapper_notice(self) -> None:
        bin_dir = os.path.dirname(GAME_BIN_EXE)
        if os.path.exists(os.path.join(bin_dir, "xinput1_4.dll")) or os.path.exists(
            os.path.join(bin_dir, "xinput1_3.dll")
        ):
            self.log(
                "[Info] Detected custom XInput DLL in StreetFighterV\\Binaries\\Win64. "
                "Frida re-entrancy guard is enabled so wrapper -> System32 calls won't double-swap."
            )
        if os.path.exists(os.path.join(bin_dir, "XInputPlus.ini")):
            self.log(
                "[Info] Found XInputPlus.ini in Binaries\\Win64 (ignored by DirectInput wrapper 0.0.3.1)."
            )

    # ---------------- Logging & Status ----------------
    def log(self, text: str) -> None:
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] {text}"
        self.txt_log.appendPlainText(line)
        debug_on = hasattr(self, "chk_debug") and self.chk_debug.isChecked()
        if debug_on or DEBUG_MODE:
            try:
                print(line, flush=True)
            except Exception:
                pass
            try:
                with open(DEBUG_LOG_PATH, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
                    f.flush()
            except Exception:
                pass

    def _on_debug_toggled(self) -> None:
        if self.chk_debug.isChecked():
            self._dump_debug_env()

    def _dump_debug_env(self) -> None:
        import frida
        import PySide6

        self.log(f"[DEBUG] === SFV Hooker Debug Snapshot ({DEBUG_LOG_PATH}) ===")
        self.log(
            f"[DEBUG] admin={is_admin()} python={sys.version.split()[0]} "
            f"PySide6={PySide6.__version__} frida={frida.__version__}"
        )
        self.log(f"[DEBUG] slot_map={self.slot_map} mode={self.cb_mode.currentData()}")
        active = [i for i in range(4) if self.xinput.get_state(i) is not None]
        self.log(f"[DEBUG] Active XInput slots: {active}")
        for d in self.pnp_devices:
            self.log(f"[DEBUG] PnP: {d['class']} | {d['desc']} | {d['id']}")
        bin_dir = os.path.dirname(GAME_BIN_EXE)
        if os.path.isdir(bin_dir):
            dlls = [
                f for f in os.listdir(bin_dir) if f.lower().endswith((".dll", ".ini"))
            ]
            self.log(f"[DEBUG] Binaries\\Win64 files: {dlls}")
            ini_path = os.path.join(bin_dir, "XInputPlus.ini")
            if os.path.exists(ini_path):
                try:
                    content = open(ini_path, "r", encoding="utf-8", errors="ignore").read().strip()
                    self.log(f"[DEBUG] XInputPlus.ini: {content.replace(chr(10), ' | ')}")
                except Exception:
                    pass

    def _set_status_badge(self, text: str, color: str) -> None:
        self.badge_status.setText(text.upper())
        self.badge_status.setStyleSheet(
            f"font-size: 10px; font-weight: 800; padding: 4px 12px; border-radius: 10px; "
            f"background: #1C202C; color: {color}; border: 1px solid {color};"
        )

    # ---------------- Slot Selection & Mapping ----------------
    def _on_select_test_slot(self, slot: int) -> None:
        self.selected_test_slot = slot
        for i, card in enumerate(self.slot_cards):
            card.set_selected(i == slot)
        self.lbl_testing.setText(f"Testing: XInput Slot {slot}")

    def _on_set_p1(self, target_real_slot: int) -> None:
        old_p1 = self.slot_map[0]
        if self.chk_autoswap.isChecked() and target_real_slot != old_p1:
            for i in range(1, 4):
                if self.slot_map[i] == target_real_slot:
                    self.slot_map[i] = old_p1
        self.slot_map[0] = target_real_slot
        self._sync_combos_from_map()
        self._update_role_badges()
        self._on_select_test_slot(target_real_slot)
        self._save_config()
        self.log(f"[Pick] Player 1 set to Real XInput Slot {target_real_slot} -> Map: {self.slot_map}")
        if self._hook_worker is not None:
            self._hook_worker.update_slot_map(self.slot_map)

    def _sync_combos_from_map(self) -> None:
        for i, cb in enumerate(self.role_combos):
            cb.blockSignals(True)
            idx = cb.findData(self.slot_map[i])
            cb.setCurrentIndex(idx if idx >= 0 else 0)
            cb.blockSignals(False)

    def _on_combo_changed(self, game_slot: int) -> None:
        new_real = self.role_combos[game_slot].currentData()
        old_real = self.slot_map[game_slot]
        if self.chk_autoswap.isChecked() and new_real != -1 and new_real != old_real:
            for i in range(4):
                if i != game_slot and self.slot_map[i] == new_real:
                    self.slot_map[i] = old_real
        self.slot_map[game_slot] = new_real
        self._sync_combos_from_map()
        self._update_role_badges()
        self._save_config()

    def _update_role_badges(self) -> None:
        for real_slot in range(4):
            roles = [f"P{g+1}" for g, r in enumerate(self.slot_map) if r == real_slot]
            if roles:
                self.slot_cards[real_slot].set_role(" / ".join(roles), is_p1=("P1" in roles))
            else:
                self.slot_cards[real_slot].set_role("HIDDEN", is_p1=False)

    def _on_mode_changed(self) -> None:
        mode = self.cb_mode.currentData()
        self.pnp_frame.setVisible(mode == "pnputil")
        if mode == "pnputil":
            self._refresh_pnp()

    def _refresh_pnp(self) -> None:
        while self.pnp_checks_box.count():
            item = self.pnp_checks_box.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        self.pnp_checks.clear()
        self.pnp_devices = enumerate_xinput_pnp_devices()
        if not self.pnp_devices:
            self.pnp_checks_box.addWidget(QLabel("No Xbox/ZhiXu USB devices found."))
            return
        for dev in self.pnp_devices:
            chk = QCheckBox(f"{dev['desc']} ({dev['id']})")
            self.pnp_checks[dev["id"]] = chk
            self.pnp_checks_box.addWidget(chk)

    # ---------------- Polling & Auto-Detect ----------------
    def _poll_controllers(self) -> None:
        for slot in range(4):
            state = self.xinput.get_state(slot)
            self.slot_cards[slot].update_state(state)

            if slot == self.selected_test_slot:
                self.gamepad_canvas.update_state(state)
                if state is not None:
                    self.lbl_raw.setText(
                        f"wButtons: 0x{state.Gamepad.wButtons:04X}   pkt: {state.dwPacketNumber}"
                    )
                else:
                    self.lbl_raw.setText("Disconnected")

            if self.auto_detecting and state is not None:
                gp = state.Gamepad
                if (
                    gp.wButtons != 0
                    or gp.bLeftTrigger > 80
                    or gp.bRightTrigger > 80
                    or abs(gp.sThumbLX) > 18000
                    or abs(gp.sThumbLY) > 18000
                ):
                    self.auto_detecting = False
                    self.btn_auto_pick.setText("⚡ Auto-Detect P1 (Press Button)")
                    self._on_set_p1(slot)
                    self.log(f"[Auto-Detect] Caught input on Slot {slot}! Assigned as Player 1.")

    def _toggle_auto_detect(self) -> None:
        self.auto_detecting = not self.auto_detecting
        if self.auto_detecting:
            self.btn_auto_pick.setText("Waiting... Press ANY Button!")
            self.log("[Auto-Detect] Press ANY button/trigger on the controller you want as Player 1...")
        else:
            self.btn_auto_pick.setText("⚡ Auto-Detect P1 (Press Button)")

    def _test_rumble(self) -> None:
        slot = self.selected_test_slot
        if self.xinput.set_vibration(slot, 45000, 45000):
            self._rumble_slot = slot
            self.log(f"[Test] Rumble sent to XInput Slot {slot}.")
            QTimer.singleShot(350, self._stop_rumble)
        else:
            self.log(f"[Test] Slot {slot} is not connected or does not support rumble.")

    def _stop_rumble(self) -> None:
        if self._rumble_slot is not None:
            self.xinput.set_vibration(self._rumble_slot, 0, 0)
            self._rumble_slot = None

    # ---------------- Launch & Hook Lifecycle ----------------
    def _apply_live_map(self) -> None:
        if self._hook_worker is not None:
            self._hook_worker.update_slot_map(self.slot_map)
            self._save_config()

    def _start_hook(self, launch_game: bool) -> None:
        if self._hook_thread is not None:
            return

        if not is_admin():
            QMessageBox.warning(
                self,
                "Admin Required",
                "Administrator privileges are required to hook StreetFighterV.exe or isolate devices.",
            )
            return

        mode = self.cb_mode.currentData()
        disable_ids = [
            dev_id for dev_id, chk in self.pnp_checks.items() if chk.isChecked()
        ]
        self._save_config()

        if mode == "proxy":
            self.log(
                f"[Start] Mode=Native Proxy DLL | Map [P1,P2,P3,P4] -> {self.slot_map}"
            )
        elif mode == "reorder":
            self.log(
                f"[Start] Mode=Reorder (All Controllers ON, No Crash) | Target [P1,P2,P3,P4] <- {self.slot_map}"
            )
        elif mode == "frida":
            self.log(
                f"[Start] Mode=Frida | Map [P1,P2,P3,P4] -> {self.slot_map}"
            )
        else:
            self.log(
                f"[Start] Mode=pnputil | Disabling {len(disable_ids)} device(s)"
            )

        self.btn_launch.setEnabled(False)
        self.btn_attach.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.btn_apply_live.setEnabled(mode in ("frida", "proxy"))

        # Pause GUI XInput polling during reorder/pnputil so we don't fight Windows PnP stop/start
        if mode in ("reorder", "pnputil"):
            self._poll_timer.stop()

        self._hook_thread = QThread()
        self._hook_worker = HookWorker(
            slot_map=self.slot_map,
            mode=mode,
            launch_game=launch_game,
            disable_dev_ids=disable_ids,
            debug=self.chk_debug.isChecked(),
        )
        self._hook_worker.moveToThread(self._hook_thread)
        self._hook_thread.started.connect(self._hook_worker.run)
        self._hook_worker.log.connect(self.log)
        self._hook_worker.status.connect(self._set_status_badge)
        self._hook_worker.finished.connect(self._on_hook_finished)
        self._hook_thread.start()

    def _stop_hook(self) -> None:
        if self._hook_worker is not None:
            self.log("[Stop] Detaching hook / restoring state...")
            self._hook_worker.stop()
            self.btn_stop.setEnabled(False)

    def _on_hook_finished(self) -> None:
        if self._hook_thread is not None:
            self._hook_thread.quit()
            self._hook_thread.wait(3000)
            self._hook_thread = None
        self._hook_worker = None
        self.btn_launch.setEnabled(True)
        self.btn_attach.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.btn_apply_live.setEnabled(False)
        self._set_status_badge("IDLE", "#D1D5DB")
        if not self._poll_timer.isActive():
            self._poll_timer.start(33)

    def closeEvent(self, event) -> None:
        self._poll_timer.stop()
        if self._hook_worker is not None:
            self._hook_worker.stop()
        if self._hook_thread is not None:
            self._hook_thread.quit()
            self._hook_thread.wait(3000)
        self._save_config()
        super().closeEvent(event)


def main() -> None:
    if "--no-elevate" not in sys.argv and not is_admin():
        elevate_self()
        return

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    win = SFVHookerWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
