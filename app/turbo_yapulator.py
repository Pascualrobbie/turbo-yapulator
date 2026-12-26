"""
Turbo Yapulator - push-to-talk dictation into any window (Windows and macOS).

Hold your talk key, speak, let go: the words are transcribed locally with
Whisper and pasted wherever your cursor is.
"""

import collections
import ctypes
import json
import math
import os
import queue
import re
import sys
import threading
import time
import traceback
import zipfile

APP = "Turbo Yapulator"
OLD_APP_NAMES = ["Voice Typer"]     # earlier names; their settings and models are moved over
VERSION = "1.2.0"
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
PASTE_KEYS = "Cmd+V" if IS_MAC else "Ctrl+V"

if IS_MAC:
    os.environ.setdefault("LANG", "en_US.UTF-8")     # apps opened from Finder get no locale

if IS_WIN:
    # The bundled runtime folder holds python3.dll and the C++ runtime DLLs that the
    # speech engine needs; make sure every extension module can find them.
    try:
        os.add_dll_directory(sys.base_prefix)
    except (OSError, AttributeError):
        pass

# ----------------------------------------------------------------- paths
def _dir(env, fallback):
    if IS_MAC:
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get(env) or os.path.expanduser(fallback)
    path = os.path.join(base, APP)
    os.makedirs(path, exist_ok=True)
    return path

CONFIG_DIR = _dir("APPDATA", "~/.config")
DATA_DIR = _dir("LOCALAPPDATA", "~/.local/share")
SETTINGS_FILE = os.path.join(CONFIG_DIR, "settings.json")
LOG_FILE = os.path.join(DATA_DIR, "turbo-yapulator.log")
CUDA_DIR = os.path.join(DATA_DIR, "gpu-libs")
HF_HOME = os.path.join(DATA_DIR, "models")
APP_DIR = os.path.dirname(os.path.abspath(__file__))

os.environ.setdefault("HF_HOME", HF_HOME)
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")             # plain HTTP download, progress visible
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")


# --------------------------------------------------------------- logging
def _setup_logging():
    """A windowed app has no console, so send prints and errors to a log file."""
    try:
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 1_000_000:
            os.replace(LOG_FILE, LOG_FILE + ".old")
        f = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None or not sys.stdout.isatty():
            sys.stdout = f
        if sys.stderr is None or not sys.stderr.isatty():
            sys.stderr = f
    except Exception:
        pass


def log(msg):
    try:
        print(time.strftime("%Y-%m-%d %H:%M:%S  ") + str(msg), flush=True)
    except Exception:
        pass


def fatal_box(text):
    log(text)
    if IS_WIN:
        ctypes.windll.user32.MessageBoxW(None, text, APP, 0x10)


# -------------------------------------------------------------- settings
DEFAULTS = {
    # On a Mac "vk" holds a macOS key code (Right Option = 61; most Mac keyboards have no Right Ctrl)
    "hotkey": {"kind": "key", "vk": 61, "name": "Right Option"} if IS_MAC
    else {"kind": "key", "vk": 0xA3, "name": "Right Ctrl"},
    "mode": "hold",            # "hold" or "toggle"
    "sounds": True,
    "mic": None,               # None = system default, else device name
    "model": "auto",           # auto (follows "speed") | base.en | small.en | medium.en | large-v3-turbo ...
    "speed": "accurate",       # accurate | fast (a smaller model, for slower PCs)
    "language": "en",
    "output": "paste",         # paste | type
    "vocab_hint": "",
    "trailing_space": True,
    "style": "Modern",          # theme: font, sounds, wording, shapes
    "color": "Midnight",        # that theme's colour
    "close_to_tray": True,
}


def load_settings():
    s = dict(DEFAULTS)
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            s.update(json.load(f))
    except FileNotFoundError:
        pass
    except Exception as e:
        log(f"settings unreadable, using defaults: {e}")
    return s


def save_settings(s):
    try:
        tmp = SETTINGS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2)
        os.replace(tmp, SETTINGS_FILE)
    except Exception as e:
        log(f"couldn't save settings: {e}")


# ---------------------------------------------------- windows key helpers
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105
WM_MBUTTONDOWN, WM_MBUTTONUP, WM_XBUTTONDOWN, WM_XBUTTONUP = 0x207, 0x208, 0x20B, 0x20C
KB_INJECTED = 0x10 | 0x02          # LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED
MOUSE_INJECTED = 0x01 | 0x02       # LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED
VK_ESCAPE = 0x1B

VK_NAMES = {
    0xA0: "Left Shift", 0xA1: "Right Shift", 0xA2: "Left Ctrl", 0xA3: "Right Ctrl",
    0xA4: "Left Alt", 0xA5: "Right Alt", 0x5B: "Left Win", 0x5C: "Right Win", 0x5D: "Menu",
    0x14: "Caps Lock", 0x90: "Num Lock", 0x91: "Scroll Lock", 0x13: "Pause", 0x2D: "Insert",
    0x2E: "Delete", 0x24: "Home", 0x23: "End", 0x21: "Page Up", 0x22: "Page Down",
    0x20: "Space", 0x0D: "Enter", 0x09: "Tab", 0x08: "Backspace", 0xC0: "` ~",
    0xAD: "Mute", 0xAE: "Volume Down", 0xAF: "Volume Up", 0xB3: "Play/Pause",
}
for _i in range(24):
    VK_NAMES[0x70 + _i] = f"F{_i + 1}"
MOUSE_NAMES = {"middle": "Middle Mouse", "x1": "Mouse Back Button", "x2": "Mouse Forward Button"}


def key_name(vk, scan=0, extended=False):
    if IS_MAC:
        return MAC_KEY_NAMES.get(vk, f"Key {vk}")
    if vk in VK_NAMES:
        return VK_NAMES[vk]
    if IS_WIN and scan:
        buf = ctypes.create_unicode_buffer(64)
        lparam = (scan << 16) | (0x1000000 if extended else 0)
        if ctypes.windll.user32.GetKeyNameTextW(lparam, buf, 64) > 0:
            return buf.value.title() if len(buf.value) > 1 else buf.value.upper()
    return f"Key {vk}"


def key_types_text(vk):
    """True for keys that normally type a character (letters, digits, space...)."""
    if IS_MAC:
        return vk in MAC_TYPING_KEYS
    if vk in (0x20, 0x0D, 0x09, 0x08):
        return True
    if IS_WIN:
        return ctypes.windll.user32.MapVirtualKeyW(vk, 2) != 0   # MAPVK_VK_TO_CHAR
    return False


def hotkey_label(hk):
    return hk.get("name") or "?"


# ------------------------------------------------------------ mac key helpers
# macOS virtual key codes (the physical key; names are for a US keyboard)
MAC_KEY_NAMES = {
    54: "Right Command", 55: "Left Command", 56: "Left Shift", 60: "Right Shift", 58: "Left Option",
    61: "Right Option", 59: "Left Control", 62: "Right Control", 63: "Fn", 57: "Caps Lock",
    36: "Return", 48: "Tab", 49: "Space", 51: "Delete", 53: "Esc", 117: "Forward Delete", 114: "Help",
    115: "Home", 119: "End", 116: "Page Up", 121: "Page Down", 123: "Left Arrow", 124: "Right Arrow",
    125: "Down Arrow", 126: "Up Arrow", 76: "Keypad Enter", 71: "Keypad Clear", 50: "` ~",
}
for _code, _name in zip((122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111, 105, 107, 113, 106, 64, 79, 80, 90),
                        range(1, 21)):
    MAC_KEY_NAMES[_code] = f"F{_name}"
_MAC_CHARS = {0: "A", 11: "B", 8: "C", 2: "D", 14: "E", 3: "F", 5: "G", 4: "H", 34: "I", 38: "J", 40: "K",
              37: "L", 46: "M", 45: "N", 31: "O", 35: "P", 12: "Q", 15: "R", 1: "S", 17: "T", 32: "U", 9: "V",
              13: "W", 7: "X", 16: "Y", 6: "Z", 29: "0", 18: "1", 19: "2", 20: "3", 21: "4", 23: "5", 22: "6",
              26: "7", 28: "8", 25: "9", 27: "-", 24: "=", 33: "[", 30: "]", 42: "\\", 41: ";", 39: "'",
              43: ",", 47: ".", 44: "/", 65: "Keypad .", 67: "Keypad *", 69: "Keypad +", 75: "Keypad /",
              78: "Keypad -", 81: "Keypad ="}
for _i, _code in enumerate((82, 83, 84, 85, 86, 87, 88, 89, 91, 92)):
    _MAC_CHARS[_code] = f"Keypad {_i}"
MAC_KEY_NAMES.update(_MAC_CHARS)
MAC_TYPING_KEYS = set(_MAC_CHARS) | {36, 48, 49, 51, 50, 76, 117}
# flagsChanged: which device flag says that particular modifier key is down
MAC_MODIFIER_MASKS = {59: 0x01, 56: 0x02, 60: 0x04, 55: 0x08, 54: 0x10, 58: 0x20, 61: 0x40, 62: 0x2000,
                      63: 0x800000}
MAC_ESCAPE, MAC_CAPS_LOCK = 53, 57
MAC_KEY_DOWN, MAC_KEY_UP, MAC_FLAGS_CHANGED, MAC_OTHER_DOWN, MAC_OTHER_UP = 10, 11, 12, 25, 26
MAC_TAP_DISABLED = (0xFFFFFFFE, 0xFFFFFFFF)       # by timeout / by user input: switch it back on
MAC_MOUSE_BUTTONS = {2: "middle", 3: "x1", 4: "x2"}
MAC_ACCESSIBILITY_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
MAC_MIC_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"
MAC_TRUST_MSG = "Click Open, then switch on Turbo Yapulator."


# ------------------------------------------------------- start with windows
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def startup_enabled():
    if not IS_WIN:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP)
            return True
    except OSError:
        return False


def set_startup(enabled):
    if not IS_WIN:
        return
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, f'"{sys.executable}" --minimized')
        else:
            try:
                winreg.DeleteValue(k, APP)
            except OSError:
                pass


# ------------------------------------------------------------- GPU support
GPU_WHEELS = [  # matched to the CUDA 12 / cuDNN 9.10 build of ctranslate2 4.9.3
    ("nvidia-cublas-cu12", "12.9.2.10"),
    ("nvidia-cudnn-cu12", "9.10.2.21"),
]
GPU_MARKER = os.path.join(CUDA_DIR, "installed.txt")


def add_gpu_dll_dir():
    if not (IS_WIN and os.path.isdir(CUDA_DIR)):
        return
    os.environ["PATH"] = CUDA_DIR + os.pathsep + os.environ.get("PATH", "")
    try:
        os.add_dll_directory(CUDA_DIR)
    except OSError:
        pass


def nvidia_gpu_present():
    try:
        import ctranslate2
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


def gpu_libs_load():
    """Checked up front: a missing CUDA DLL would otherwise crash the app on first use."""
    if not IS_WIN:
        return False
    for dll in ("cublas64_12.dll", "cudnn_ops64_9.dll"):
        try:
            ctypes.WinDLL(dll)
        except OSError:
            return False
    return True


def download_gpu_libs(progress, cancelled):
    """Fetch NVIDIA's cuBLAS + cuDNN wheels from PyPI and keep only their DLLs."""
    import urllib.request
    os.makedirs(CUDA_DIR, exist_ok=True)
    plan = []
    for name, ver in GPU_WHEELS:
        with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{ver}/json", timeout=30) as r:
            meta = json.load(r)
        f = next(u for u in meta["urls"] if u["filename"].endswith("win_amd64.whl"))
        plan.append((f["url"], f["size"]))
    total = sum(size for _, size in plan)
    done = 0
    for url, size in plan:
        part = os.path.join(CUDA_DIR, "download.part")
        with urllib.request.urlopen(url, timeout=60) as r, open(part, "wb") as out:
            while True:
                if cancelled():
                    raise RuntimeError("cancelled")
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                progress(done / total, done, total)
        with zipfile.ZipFile(part) as z:
            for member in z.namelist():
                if member.lower().endswith(".dll") and "/bin/" in member:
                    with z.open(member) as src, open(os.path.join(CUDA_DIR, os.path.basename(member)), "wb") as dst:
                        while True:
                            b = src.read(1 << 20)
                            if not b:
                                break
                            dst.write(b)
        os.remove(part)
    with open(GPU_MARKER, "w") as f:
        f.write("ok")


# ---------------------------------------------------- where is the cursor?
if IS_WIN:
    from ctypes import wintypes

    _U32 = ctypes.WinDLL("user32")
    _K32 = ctypes.WinDLL("kernel32", use_last_error=True)
    for _fn in ("CreateMutexW", "CreateEventW", "OpenEventW"):
        getattr(_K32, _fn).restype = ctypes.c_void_p
    _K32.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    _K32.CreateEventW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
    _K32.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    _K32.SetEvent.argtypes = (ctypes.c_void_p,)
    _K32.WaitForSingleObject.argtypes = (ctypes.c_void_p, wintypes.DWORD)
    _K32.WaitForSingleObject.restype = wintypes.DWORD
    _U32.GetForegroundWindow.restype = ctypes.c_void_p
    _U32.GetWindowThreadProcessId.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
    _U32.GetClassNameW.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int)
    _K32.OpenProcess.restype = ctypes.c_void_p
    _K32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _K32.QueryFullProcessImageNameW.argtypes = (ctypes.c_void_p, wintypes.DWORD, ctypes.c_wchar_p,
                                                ctypes.POINTER(wintypes.DWORD))
    _K32.CloseHandle.argtypes = (ctypes.c_void_p,)
    _K32.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint)
    _K32.K32EnumProcesses.argtypes = (ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    _U32.MonitorFromWindow.restype = ctypes.c_void_p
    _U32.MonitorFromWindow.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    _U32.MessageBoxW.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint)
    _K32.GetCurrentThread.restype = ctypes.c_void_p
    _K32.SetThreadPriority.argtypes = (ctypes.c_void_p, ctypes.c_int)
    _K32.GetLogicalProcessorInformation.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32))

    # SendInput structures, with fixed-width fields (Windows x64: INPUT is 40 bytes)
    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", ctypes.c_uint16), ("wScan", ctypes.c_uint16), ("dwFlags", ctypes.c_uint32),
                    ("time", ctypes.c_uint32), ("dwExtraInfo", ctypes.c_size_t)]

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", ctypes.c_int32), ("dy", ctypes.c_int32), ("mouseData", ctypes.c_uint32),
                    ("dwFlags", ctypes.c_uint32), ("time", ctypes.c_uint32), ("dwExtraInfo", ctypes.c_size_t)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", ctypes.c_uint32), ("u", _INPUTUNION)]

    _U32.SendInput.argtypes = (ctypes.c_uint32, ctypes.POINTER(_INPUT), ctypes.c_int)
    _U32.SendInput.restype = ctypes.c_uint32
    _U32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
    _U32.MapVirtualKeyW.restype = wintypes.UINT

FRIENDLY_APPS = {
    "excel": "Excel", "winword": "Word", "powerpnt": "PowerPoint", "outlook": "Outlook", "olk": "Outlook",
    "onenote": "OneNote", "chrome": "Chrome", "msedge": "Edge", "firefox": "Firefox", "brave": "Brave",
    "opera": "Opera", "discord": "Discord", "slack": "Slack", "ms-teams": "Teams", "teams": "Teams",
    "notepad": "Notepad", "code": "VS Code", "unity": "Unity", "devenv": "Visual Studio", "blender": "Blender",
    "explorer": "File Explorer", "windowsterminal": "Terminal", "whatsapp": "WhatsApp", "telegram": "Telegram",
    "notion": "Notion", "obsidian": "Obsidian", "spotify": "Spotify", "steamwebhelper": "Steam",
}


def foreground_info():
    """(is_this_app, window_class, app_name) for the window that has keyboard focus right now."""
    if IS_MAC:
        return mac_foreground()
    if not IS_WIN:
        return False, "", ""
    try:
        hwnd = _U32.GetForegroundWindow()
        if not hwnd:
            return False, "", ""
        pid = ctypes.c_ulong()
        _U32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        buf = ctypes.create_unicode_buffer(256)
        _U32.GetClassNameW(hwnd, buf, 256)
        name = ""
        h = _K32.OpenProcess(0x1000, False, pid.value)       # PROCESS_QUERY_LIMITED_INFORMATION
        if h:
            path = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if _K32.QueryFullProcessImageNameW(h, 0, path, ctypes.byref(size)):
                stem = os.path.splitext(os.path.basename(path.value))[0]
                name = FRIENDLY_APPS.get(stem.lower(), stem if len(stem) <= 24 else "")
            _K32.CloseHandle(h)
        return pid.value == os.getpid(), buf.value, name
    except Exception:
        return False, "", ""


def copy_text(text):
    """Put text on the real Windows clipboard (and leave it there). Retries if another app has it locked."""
    import pyperclip
    last_err = None
    for _ in range(5):
        try:
            pyperclip.copy(text)
            if pyperclip.paste() == text:
                return
        except Exception as e:
            last_err = e
        time.sleep(0.04)
    raise RuntimeError(f"clipboard busy ({last_err})")


def send_ctrl_v():
    """Press Ctrl+V as one atomic burst, using key codes directly so it works on any keyboard layout."""
    VK_CONTROL, VK_V, KEYUP = 0x11, 0x56, 0x0002
    seq = [(VK_CONTROL, 0), (VK_V, 0), (VK_V, KEYUP), (VK_CONTROL, KEYUP)]
    arr = (_INPUT * 4)(*[_INPUT(1, _INPUTUNION(ki=_KEYBDINPUT(vk, _U32.MapVirtualKeyW(vk, 0), fl, 0, 0)))
                        for vk, fl in seq])
    sent = _U32.SendInput(4, arr, ctypes.sizeof(_INPUT))
    if sent != 4:
        raise RuntimeError(f"Windows accepted {sent} of 4 key presses")


# ------------------------------------------------------------------- macOS
_MAC_AX = None


def mac_trusted(prompt=False):
    """Accessibility permission: needed to notice the talk key and to press Cmd+V.
    prompt=True also shows macOS's own "allow this app" dialog (once per launch is plenty)."""
    global _MAC_AX
    try:
        if _MAC_AX is None:
            _MAC_AX = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
            _MAC_AX.AXIsProcessTrusted.restype = ctypes.c_bool
            _MAC_AX.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool
            _MAC_AX.AXIsProcessTrustedWithOptions.argtypes = (ctypes.c_void_p,)
        if prompt:
            import objc
            from Foundation import NSDictionary
            opts = NSDictionary.dictionaryWithObject_forKey_(True, "AXTrustedCheckOptionPrompt")
            return bool(_MAC_AX.AXIsProcessTrustedWithOptions(objc.pyobjc_id(opts)))
        return bool(_MAC_AX.AXIsProcessTrusted())
    except Exception as e:
        log(f"accessibility check failed: {e}")
        return True                   # can't tell: try anyway, the key watcher reports if it fails


MAC_BUNDLE_ID = "com.pascualrobbie.turboyapulator"


def mac_mic_status():
    """Microphone permission: 0 not asked yet, 1 restricted, 2 denied, 3 allowed (-1 = can't tell)."""
    try:
        import objc
        objc.loadBundle("AVFoundation", {}, bundle_path="/System/Library/Frameworks/AVFoundation.framework")
        return int(objc.lookUpClass("AVCaptureDevice").authorizationStatusForMediaType_("soun"))   # audio
    except Exception as e:
        log(f"microphone permission check failed: {e}")
        return -1


def mac_reset_permission(service):
    """Forget this app's entry for one macOS permission (Accessibility, Microphone), so macOS asks
    afresh. Clears entries an earlier copy of the app left in a state that can't be switched on."""
    import subprocess
    try:
        r = subprocess.run(["/usr/bin/tccutil", "reset", service, MAC_BUNDLE_ID], capture_output=True,
                           text=True, timeout=10)
        log(f"reset {service} permission: {(r.stdout or r.stderr).strip()}")
    except Exception as e:
        log(f"couldn't reset {service} permission: {e}")


def mac_open(target):
    """Open a file, folder or System Settings page."""
    import subprocess
    subprocess.Popen(["/usr/bin/open", target])


def mac_bundle():
    """The Turbo Yapulator.app folder this copy runs from (None when run as a plain script)."""
    exe = os.path.realpath(sys.executable)
    if "/Contents/MacOS/" in exe:
        return exe.split("/Contents/MacOS/")[0]
    return None


def mac_foreground():
    """(is_this_app, app_id, app_name) for the app in front. Excel reports XLMAIN like on Windows."""
    try:
        import objc
        from AppKit import NSWorkspace
        with objc.autorelease_pool():
            app = NSWorkspace.sharedWorkspace().frontmostApplication()
            if app is None:
                return False, "", ""
            pid = int(app.processIdentifier())
            bundle_id = str(app.bundleIdentifier() or "")
            name = str(app.localizedName() or "")
        return pid == os.getpid(), "XLMAIN" if bundle_id == "com.microsoft.Excel" else bundle_id, \
            name if len(name) <= 24 else ""
    except Exception:
        return False, "", ""


def send_cmd_v():
    """Press Cmd+V by key code (works with any keyboard layout's Cmd+V)."""
    import Quartz
    for down in (True, False):
        ev = Quartz.CGEventCreateKeyboardEvent(None, 9, down)       # 9 = the V key
        Quartz.CGEventSetFlags(ev, Quartz.kCGEventFlagMaskCommand)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
        time.sleep(0.012)


def mac_physical_cores():
    """Performance cores on Apple Silicon (the efficiency cores only slow Whisper down), else real cores."""
    import subprocess
    for key in ("hw.perflevel0.physicalcpu", "hw.physicalcpu"):
        try:
            n = int(subprocess.run(["/usr/sbin/sysctl", "-n", key], capture_output=True, text=True,
                                   timeout=3).stdout.strip())
            if n > 0:
                return n
        except Exception:
            pass
    return 0


def mac_interactive_thread():
    """Ask macOS to run this thread promptly (the key watcher sees every key press on the Mac)."""
    try:
        ctypes.CDLL("/usr/lib/libSystem.B.dylib").pthread_set_qos_class_self_np(0x21, 0)   # USER_INTERACTIVE
    except Exception:
        pass


class MacTap:
    """A macOS event tap on its own thread: sees key presses, modifier changes and extra mouse
    buttons, and can swallow them. handler(event_type, event) returns True to swallow."""

    MASK = (1 << MAC_KEY_DOWN) | (1 << MAC_KEY_UP) | (1 << MAC_FLAGS_CHANGED) | (1 << MAC_OTHER_DOWN) \
        | (1 << MAC_OTHER_UP)

    def __init__(self, handler):
        self.handler = handler
        self.tap = self.loop = None
        self.running = False
        self.failed = False
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()
        self.ready.wait(5)

    def _run(self):
        try:
            import Quartz as Q
            mac_interactive_thread()
            self.tap = Q.CGEventTapCreate(Q.kCGSessionEventTap, Q.kCGHeadInsertEventTap, Q.kCGEventTapOptionDefault,
                                          self.MASK, self._callback, None)
            if self.tap is None:
                log("macOS refused the key watcher (Accessibility permission?)")
                self.failed = True
                return
            source = Q.CFMachPortCreateRunLoopSource(None, self.tap, 0)
            self.loop = Q.CFRunLoopGetCurrent()
            Q.CFRunLoopAddSource(self.loop, source, Q.kCFRunLoopDefaultMode)
            Q.CGEventTapEnable(self.tap, True)
            self.running = True
            self.ready.set()
            while self.running:
                Q.CFRunLoopRunInMode(Q.kCFRunLoopDefaultMode, 1.0, False)
        except Exception:
            log("key watcher:\n" + traceback.format_exc())
            self.failed = True
        finally:
            self.running = False
            self.ready.set()

    def _callback(self, proxy, event_type, event, refcon):
        if event_type in MAC_TAP_DISABLED:            # macOS pauses slow taps: switch it straight back on
            try:
                import Quartz
                Quartz.CGEventTapEnable(self.tap, True)
            except Exception:
                pass
            return event
        try:
            return None if self.handler(event_type, event) else event
        except Exception:
            log("key watcher event:\n" + traceback.format_exc())
            return event

    def stop(self):
        self.running = False
        try:
            if self.loop is not None:
                import Quartz
                Quartz.CFRunLoopStop(self.loop)
        except Exception:
            pass

    def is_alive(self):
        return self.thread.is_alive() and not self.failed


# ------------------------------------------- sleep / wake / display-change robustness
def dpi_to_scaling(hresult, x_dpi, y_dpi, last):
    """Windows' DPI answer -> scaling factor. While a PC wakes up, monitors can be missing
    for a moment and Windows answers with errors or zeros; then keep the last good value."""
    if hresult != 0 or not (48 <= x_dpi <= 960 and 48 <= y_dpi <= 960):
        return last
    return (x_dpi + y_dpi) / (2 * 96)


class Debounce:
    """Believe a new value only once it has been seen `needed` times in a row."""

    def __init__(self, needed):
        self.needed, self.value, self.count = needed, None, 0

    def feed(self, value, current):
        if value == current:
            self.value, self.count = None, 0
            return False
        if value == self.value:
            self.count += 1
        else:
            self.value, self.count = value, 1
        if self.count >= self.needed:
            self.value, self.count = None, 0
            return True
        return False


class WakeWatch:
    """Notices that the PC slept: a short wait that took far longer on the wall clock."""

    def __init__(self, interval=2.0, threshold=15.0):
        self.interval, self.threshold, self.last = interval, threshold, None

    def tick(self, now):
        slept = self.last is not None and (now - self.last) > self.interval + self.threshold
        self.last = now
        return slept


def restart_command(executable, script):
    """Command that starts a fresh copy: the .exe launcher, or python + this file when run from source."""
    if os.path.basename(executable).lower().startswith("python"):
        return [executable, os.path.abspath(script)]
    return [executable]


def is_our_exe(path):
    name = re.split(r"[\\/]", path or "")[-1].lower()
    return name in ("turbo yapulator.exe", "voice typer.exe")


def audio_stalled(now, last_audio, stream_open, stream_active, limit=4.0):
    """The mic stream is open but no audio has arrived for a while (typical after sleep or a device reset)."""
    return stream_open and (not stream_active or now - last_audio > limit)


# --------------------------------------------------------------- the engine
SAMPLE_RATE = 16000
BLOCK = 1600                 # 0.1 s per audio callback
PREROLL_BLOCKS = 3           # keep 0.3 s from before the key press
MIN_SECONDS = 0.3
MAX_SECONDS = 600            # a recording stops by itself after 10 minutes
HALLUCINATIONS = {"you", "thanks for watching", "thank you for watching",
                  "subtitles by the amaraorg community"}


def count_core_records(raw, rec_size):
    """Count RelationProcessorCore (0) records in GetLogicalProcessorInformation output."""
    return sum(1 for off in range(0, len(raw) - rec_size + 1, rec_size)
               if int.from_bytes(raw[off + 8:off + 12], "little") == 0)


def physical_cores():
    """Real CPU cores. Whisper gains little from hyper-threads, and too many threads slow it down."""
    logical = os.cpu_count() or 2
    if IS_MAC:
        return mac_physical_cores() or max(1, logical // 2)
    if IS_WIN:
        try:
            size = ctypes.c_uint32(0)
            _K32.GetLogicalProcessorInformation(None, ctypes.byref(size))
            buf = ctypes.create_string_buffer(size.value)
            if size.value and _K32.GetLogicalProcessorInformation(buf, ctypes.byref(size)):
                n = count_core_records(buf.raw[:size.value], 32 if ctypes.sizeof(ctypes.c_void_p) == 8 else 24)
                if n:
                    return n
        except Exception as e:
            log(f"core count: {e}")
    return logical // 2 if logical >= 4 else logical


def whisper_threads(cores):
    return max(1, min(8, cores))


def pick_compute(device, supported):
    """The fastest number format this CPU or graphics card handles well."""
    prefs = ("float16", "int8_float16", "int8", "int8_float32", "float32") if device == "cuda" \
        else ("int8", "int8_float32", "float32")
    return next((c for c in prefs if c in supported), "default")


def pick_model(setting, speed, device):
    if setting and setting != "auto":
        return setting
    if speed == "fast":
        return "small.en" if device == "cuda" else "base.en"
    return "large-v3-turbo" if device == "cuda" else "small.en"


def clean_text(text):
    text = re.sub(r"\s+", " ", text).strip()
    bare = re.sub(r"[^a-z ]", "", text.lower()).strip()
    return "" if (not bare or bare in HALLUCINATIONS) else text


class Engine:
    """Microphone + hotkey hooks + Whisper. Talks to the UI only through `events`."""

    def __init__(self, settings, events):
        self.s = settings
        self.events = events               # queue of (name, *args) for the UI thread
        self.lock = threading.Lock()
        self.model = None
        self.device = None
        self.model_name = None
        self.recording = False
        self.key_down = False
        self.capturing = False
        self.paused = False            # paused = talk key behaves like a normal key again
        self.frames = []
        self.preroll = collections.deque(maxlen=PREROLL_BLOCKS)
        self.level = 0.0
        self.jobs = queue.Queue()
        self.stream = None
        self.kb_listener = None
        self.mouse_listener = None
        self.kb = None
        self.last_audio = time.monotonic()
        self.mic_lock = threading.RLock()
        self.hook_lock = threading.RLock()
        self.load_lock = threading.Lock()      # one model load at a time (two would double the memory)
        self.load_gen = 0
        self.force_cpu = False                 # set if the graphics card fails mid-session
        self.rec_started = 0.0
        self.slow_runs = 0
        self._boosted = set()
        self.last_sound = time.monotonic()     # last time the mic gave anything but digital silence
        self._asked_trust = False
        self.mic_status = -1                   # macOS microphone permission, see mac_mic_status()
        threading.Thread(target=self._worker, daemon=True).start()
        threading.Thread(target=self._watchdog, daemon=True).start()

    def emit(self, *ev):
        self.events.put(ev)

    # ---------------- model
    def load_model_async(self):
        self.load_gen += 1
        threading.Thread(target=self._load_model, args=(self.load_gen,), daemon=True).start()

    def _load_model(self, gen=None):
        with self.load_lock:
            if gen is not None and gen != self.load_gen:
                return                          # a newer request (e.g. Speed changed again) takes over
            self._load_model_locked()

    def _new_model(self, name, device):
        import ctranslate2
        from faster_whisper import WhisperModel
        try:
            supported = ctranslate2.get_supported_compute_types(device)
        except Exception:
            supported = set()
        compute = pick_compute(device, supported)
        threads = whisper_threads(physical_cores())
        log(f"loading {name} on {device} ({compute}, {threads} CPU threads)")
        return WhisperModel(name, device=device, compute_type=compute, cpu_threads=threads)

    def _load_model_locked(self):
        self.model = None                       # drop the old model first, so two never sit in memory
        self.emit("model_loading")
        try:
            self.emit("loading", "Starting up...", None)
            import numpy as np
            add_gpu_dll_dir()
            gpu = nvidia_gpu_present()
            use_gpu = gpu and not self.force_cpu and gpu_libs_load()
            self.emit("gpu_info", gpu, use_gpu)
            device = "cuda" if use_gpu else "cpu"
            name = pick_model(self.s.get("model"), self.s.get("speed"), device)
            size_mb = {"large-v3-turbo": 1620, "small.en": 485, "base.en": 145,
                       "medium.en": 1530, "large-v3": 3090}.get(name, 0)

            stop_poll = threading.Event()
            if not self._model_cached(name):
                threading.Thread(target=self._poll_download, args=(size_mb, stop_poll), daemon=True).start()
            else:
                self.emit("loading", "Loading speech model...", None)
            try:
                try:
                    model = self._new_model(name, device)
                except Exception as e:
                    if device != "cuda":
                        raise
                    log(f"GPU load failed, using CPU: {e}")
                    device = "cpu"
                    name = pick_model(self.s.get("model"), self.s.get("speed"), device)
                    model = self._new_model(name, device)
            finally:
                stop_poll.set()
            self.emit("loading", "Warming up...", None)
            # One quick pass so the first real dictation isn't slow (kept short: no retries, few words).
            list(model.transcribe(np.zeros(SAMPLE_RATE, dtype=np.float32), language=self.s.get("language") or None,
                                  beam_size=1, temperature=0.0, max_new_tokens=8, without_timestamps=True,
                                  condition_on_previous_text=False)[0])
            try:
                from faster_whisper.vad import get_vad_model
                get_vad_model()                 # the silence trimmer, loaded now instead of on first use
            except Exception as e:
                log(f"VAD preload: {e}")
            self.model, self.device, self.model_name = model, device, name
            log(f"model ready: {name} on {device}")
            self.emit("ready", device, name)
        except Exception as e:
            log("model load failed:\n" + traceback.format_exc())
            msg = str(e).splitlines()[0][:160] if str(e) else type(e).__name__
            low = msg.lower()
            if any(w in low for w in ("connect", "resolve", "offline", "timed out", "proxy", "ssl", "403", "404")):
                msg = "Couldn't download the speech model. Check your internet connection."
            self.emit("error", "model", msg)

    @staticmethod
    def _model_cached(name):
        hub = os.path.join(os.environ["HF_HOME"], "hub")
        if not os.path.isdir(hub):
            return False
        tail = "faster-whisper-" + name
        for d in os.listdir(hub):
            if d.endswith(tail) and os.path.isdir(os.path.join(hub, d, "snapshots")):
                for snap in os.listdir(os.path.join(hub, d, "snapshots")):
                    if os.path.exists(os.path.join(hub, d, "snapshots", snap, "model.bin")):
                        return True
        return False

    def _poll_download(self, size_mb, stop):
        root = os.environ["HF_HOME"]
        start = self._dir_size(root)
        while not stop.wait(0.5):
            got = (self._dir_size(root) - start) / 1e6
            frac = min(got / size_mb, 0.99) if size_mb else None
            label = f"Downloading speech model · {got:,.0f} of ~{size_mb:,} MB" if size_mb else \
                    f"Downloading speech model · {got:,.0f} MB"
            self.emit("loading", label, frac)

    @staticmethod
    def _dir_size(path):
        total = 0
        for dp, _, files in os.walk(path):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(dp, f))
                except OSError:
                    pass
        return total

    # ---------------- microphone
    def open_mic(self, quiet=False):
        with self.mic_lock:
            return self._open_mic(quiet)

    def _open_mic(self, quiet):
        import sounddevice as sd
        self.close_mic()
        if IS_MAC:
            self._mac_mic_check()
        name = self.s.get("mic")
        device = self._mic_index(name) if name else None
        try:
            if name and device is None:
                raise RuntimeError("saved microphone not found")
            self.stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                                         blocksize=BLOCK, device=device, callback=self._on_audio)
            self.stream.start()
            self.last_audio = time.monotonic()
            self.emit("mic_ok")
            return True
        except Exception as e:
            log(f"mic open failed ({name}): {e}")
            self.stream = None
            if name:                          # saved mic unplugged? fall back to the default one
                self.s["mic"] = None
                return self._open_mic(quiet)
            if not quiet:
                self.emit("error", "mic", "Plug a mic in, then click Retry. (It'll also keep trying by itself.)")
            return False

    def _mac_mic_check(self):
        """Before opening the mic: if an older copy left a 'denied' answer behind, clear it once so
        macOS asks again; if it's denied now, say so (opening the mic would only give silence)."""
        status = mac_mic_status()
        if status == 2 and self.s.get("mac_reset_mic") != VERSION:
            self.s["mac_reset_mic"] = VERSION
            save_settings(self.s)
            mac_reset_permission("Microphone")
            status = mac_mic_status()
        self.mic_status = status
        if status in (1, 2):
            self.emit("mic_blocked")

    @staticmethod
    def _default_api():
        import sounddevice as sd
        try:
            return sd.default.hostapi if sd.default.hostapi >= 0 else 0
        except Exception:
            return 0

    @classmethod
    def _mic_index(cls, name):
        import sounddevice as sd
        api = cls._default_api()
        for i, d in enumerate(sd.query_devices()):
            if d["name"] == name and d["hostapi"] == api and d["max_input_channels"] > 0:
                return i
        return None

    def close_mic(self):
        if self.stream is not None:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None

    @staticmethod
    def list_mics():
        """Input devices on the default host API (MME), which resamples for us."""
        import sounddevice as sd
        api = Engine._default_api()
        names = []
        for d in sd.query_devices():
            if d["max_input_channels"] > 0 and d["hostapi"] == api and d["name"] not in names:
                if "Sound Mapper" not in d["name"]:
                    names.append(d["name"])
        return names

    def _on_audio(self, indata, frames, t, status):
        self.last_audio = time.monotonic()
        self._stalls = 0
        chunk = indata[:, 0].copy()
        if chunk.any():
            self.last_sound = self.last_audio
        with self.lock:
            if self.recording:
                self.frames.append(chunk)
                self.level = float(abs(chunk).max())
            else:
                self.preroll.append(chunk)

    # ---------------- recording
    def start(self):
        if self.model is None:
            self.emit("toast", "Still getting ready, one moment...")
            return
        with self.lock:
            if self.recording:
                return
            self.frames = list(self.preroll)
            self.preroll.clear()
            self.recording = True
            self.rec_started = time.monotonic()
            self.level = 0.0
        self.chime("start")
        self.emit("listening")

    def stop(self, cancel=False):
        with self.lock:
            if not self.recording:
                return
            self.recording = False
            frames, self.frames = self.frames, []
        if cancel:
            self.chime("cancel")
            self.emit("ready_again", "Cancelled")
            return
        self.chime("stop")
        if sum(len(f) for f in frames) < MIN_SECONDS * SAMPLE_RATE:
            self.emit("ready_again", "Too short. Hold the key while you talk.")
            return
        self.emit("working")
        self.jobs.put(frames)                   # joined on the worker thread, not in the key hook

    def _transcribe(self, audio):
        if self.model is None:
            raise RuntimeError("the speech model isn't loaded. Click Retry on the Home tab")
        segments, _ = self.model.transcribe(
            audio, language=self.s.get("language") or None,
            beam_size=5 if self.device == "cuda" else 1,
            vad_filter=True, condition_on_previous_text=False,
            initial_prompt=self.s.get("vocab_hint") or None)
        return clean_text("".join(seg.text for seg in segments))

    def _worker(self):
        import numpy as np
        while True:
            frames = self.jobs.get()
            audio = np.concatenate(frames)
            if IS_MAC and not audio.any():
                self.emit("mic_blocked")
                continue
            waited = 0.0
            while self.model is None and waited < 300:     # a model switch is still loading
                time.sleep(0.25)
                waited += 0.25
            t0 = time.time()
            try:
                try:
                    text = self._transcribe(audio)
                except Exception:
                    if self.device != "cuda":
                        raise
                    # Graphics card trouble (out of memory, driver reset): finish on the CPU instead.
                    log("GPU transcription failed, switching to CPU:\n" + traceback.format_exc())
                    self.emit("toast", "Graphics card problem. Switching to CPU...")
                    self.force_cpu = True
                    self._load_model()
                    if self.model is None:
                        raise RuntimeError("couldn't load the CPU model")
                    t0 = time.time()
                    text = self._transcribe(audio)
            except Exception as e:
                log("transcribe failed:\n" + traceback.format_exc())
                self.emit("ready_again", f"Transcription error: {e}")
                continue
            if not text:
                self.emit("ready_again", "Didn't catch anything")
                continue
            secs = time.time() - t0
            self._note_speed(secs, len(audio) / SAMPLE_RATE)
            is_us, window_class, app_name = foreground_info()
            # A trailing space keeps back-to-back dictations apart (not in Excel cells, and not
            # when there's nowhere to paste).
            space = " " if (self.s.get("trailing_space", True) and window_class != "XLMAIN" and not is_us) else ""
            try:
                copy_text(text + space)             # 1. onto the real clipboard, and it stays there
            except Exception as e:
                log(f"copy failed: {e}")
            if is_us:
                # Our own window is in front: there's no text box to paste into.
                log(f"({secs:.2f}s) kept on clipboard: {text}")
                self.emit("kept", text, secs)
                continue
            try:
                self.output(text + space)           # 2. straight into whatever has focus
            except Exception as e:
                log(f"paste failed in {app_name or window_class}: {e}")
                self.emit("kept", text, secs)
                continue
            log(f"({secs:.2f}s) pasted into {app_name or '?'} [{window_class}]: {text}")
            self.chime("done")
            self.emit("typed", text, secs, app_name)

    def _note_speed(self, secs, audio_secs):
        """Short clips that take ages = a slow PC: suggest the Fast setting once."""
        if self.device != "cpu" or self.s.get("speed") == "fast" or audio_secs > 20:
            return
        self.slow_runs = self.slow_runs + 1 if secs > 4.0 else max(0, self.slow_runs - 1)
        if self.slow_runs >= 3:
            self.slow_runs = 0
            self.emit("slow_pc", secs)

    def output(self, text):
        """Paste text (already on the clipboard) into the focused app."""
        if IS_MAC:
            if not mac_trusted():
                self.emit("toast", "Copied. Allow Accessibility so it can paste for you")
                raise RuntimeError("Accessibility permission is off")
            send_cmd_v()
            return
        if self.s.get("output") == "type":       # optional: fake keystrokes instead of Ctrl+V
            from pynput import keyboard
            if self.kb is None:
                self.kb = keyboard.Controller()
            self.kb.type(text)
            return
        send_ctrl_v()

    def chime(self, kind):
        if not self.s.get("sounds", True):
            return
        pack = STYLES.get(self.s.get("style"), STYLES["Modern"]).get("sounds", "soft")

        def play():
            try:
                import sounddevice as sd
                wave = synth_sound(pack, kind)
                if wave is not None:
                    sd.play(wave, 44100)
            except Exception:
                pass
        threading.Thread(target=play, daemon=True).start()

    # ---------------- hotkey hooks
    def start_hooks(self):
        if IS_MAC:
            return self._start_mac_tap()
        from pynput import keyboard
        with self.hook_lock:
            self.kb_listener = keyboard.Listener(win32_event_filter=self._kb_filter)
            self.kb_listener.start()
            self._sync_mouse_hook()

    def stop_hooks(self):
        with self.hook_lock:
            for lst in (self.kb_listener, self.mouse_listener):
                if lst is not None:
                    lst.stop()
            self.kb_listener = self.mouse_listener = None

    def _start_mac_tap(self):
        with self.hook_lock:
            if self.kb_listener is not None and self.kb_listener.is_alive():
                return True
            self.kb_listener = None
            if not mac_trusted():
                if not self._asked_trust:            # macOS shows its own "allow" dialog, once
                    self._asked_trust = True
                    if self.s.get("mac_reset_access") != VERSION:
                        # A switch left over from an older copy can look on but never work: start clean.
                        self.s["mac_reset_access"] = VERSION
                        save_settings(self.s)
                        mac_reset_permission("Accessibility")
                    mac_trusted(prompt=True)
                self.emit("error", "trust", MAC_TRUST_MSG)
                return False
            tap = MacTap(self._mac_event)
            tap.start()
            if not tap.is_alive():
                self.emit("error", "hook", "macOS wouldn't let it watch the keyboard. Quit Turbo Yapulator "
                                           "and open it again.")
                return False
            self.kb_listener = tap
            self.emit("hook_ok")
            return True

    def _mac_event(self, event_type, event):
        """Runs for every key press on the Mac: keep it quick. Return True to swallow the event."""
        import Quartz as Q
        if Q.CGEventGetIntegerValueField(event, Q.kCGEventSourceUnixProcessID) == os.getpid():
            return False                              # our own Cmd+V
        if self.paused and not self.capturing:
            return False
        if event_type in (MAC_OTHER_DOWN, MAC_OTHER_UP):
            btn = MAC_MOUSE_BUTTONS.get(Q.CGEventGetIntegerValueField(event, Q.kCGMouseEventButtonNumber))
            return btn is not None and self._mac_button(btn, event_type == MAC_OTHER_DOWN)
        code = Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode)
        if event_type == MAC_FLAGS_CHANGED:           # a modifier key (Option, Command, Shift, Fn...)
            mask = MAC_MODIFIER_MASKS.get(code)
            if mask is None:
                return False
            down = bool(Q.CGEventGetFlags(event) & mask)
            self._mac_key(code, down, not down, Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventAutorepeat))
            return False                              # modifiers always pass through
        return self._mac_key(code, event_type == MAC_KEY_DOWN, event_type == MAC_KEY_UP,
                             Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventAutorepeat))

    def _mac_key(self, code, down, up, repeat=0):
        if self.capturing:
            if down and not repeat:
                if code == MAC_ESCAPE:
                    self.capturing = False
                    self.emit("capture_done", None)
                elif code != MAC_CAPS_LOCK:
                    hk = {"kind": "key", "vk": int(code), "name": key_name(code)}
                    self.s["hotkey"] = hk             # take effect now, so its key-up is swallowed too
                    self.capturing = False
                    self.emit("capture_done", hk)
            return True
        hk = self.s["hotkey"]
        if hk["kind"] == "key" and code == hk["vk"]:
            if down:
                self._hot_down()
            elif up:
                self._hot_up()
            return True                               # the talk key never reaches other apps
        if down and code == MAC_ESCAPE and self.recording:
            self.stop(cancel=True)
        return False

    def _mac_button(self, btn, down):
        if self.capturing:
            if down:
                hk = {"kind": "mouse", "button": btn, "name": MOUSE_NAMES[btn]}
                self.s["hotkey"] = hk
                self.capturing = False
                self.emit("capture_done", hk)
            return True
        hk = self.s["hotkey"]
        if hk["kind"] == "mouse" and hk["button"] == btn:
            self._hot_down() if down else self._hot_up()
            return True
        return False

    def restart_hooks(self):
        """Windows quietly drops keyboard/mouse hooks during sleep or when the PC is very busy."""
        try:
            self.stop_hooks()
        except Exception as e:
            log(f"stopping hooks: {e}")
        time.sleep(0.2)
        self.key_down = False
        self.start_hooks()

    def _watchdog(self):
        """Every 2 s: notice sleep/wake, a dead mic stream, or a missing mic, and fix them."""
        wake = WakeWatch()
        last_hook_refresh = last_mic_try = time.monotonic()
        while True:
            time.sleep(2)
            try:
                mono = time.monotonic()
                if wake.tick(time.time()):
                    log("PC woke up: refreshing talk key, microphone and window")
                    if self.recording:
                        self.stop(cancel=True)
                    self.restart_hooks()
                    last_hook_refresh = mono
                    self.open_mic(quiet=True)
                    self.emit("woke")
                    continue
                if self.recording and mono - self.rec_started > MAX_SECONDS:
                    log("recording hit the 10 minute limit")
                    self.emit("toast", "Stopped at 10 minutes. Writing it down...")
                    self.stop()
                stream = self.stream
                if audio_stalled(mono, self.last_audio, stream is not None,
                                 bool(stream is not None and getattr(stream, "active", True))):
                    stalls = getattr(self, "_stalls", 0) + 1
                    self._stalls = stalls
                    if stalls <= 3 or stalls % 30 == 0:
                        log(f"microphone stopped sending audio: reopening it (#{stalls})")
                    self.open_mic(quiet=True)
                elif stream is None and mono - last_mic_try > 5:
                    last_mic_try = mono
                    if self.open_mic(quiet=True):
                        log("microphone is back")
                idle = not (self.recording or self.capturing or self.key_down)
                if IS_MAC:
                    # Microphone switched on in System Settings while running: the open stream only
                    # gives silence until it's reopened. (Never reopen otherwise: that asks again.)
                    if self.mic_status in (0, 1, 2) and idle:
                        now_status = mac_mic_status()
                        if now_status == 3:
                            log("microphone permission given: reopening the mic")
                            self.open_mic(quiet=True)
                            self.emit("mic_allowed")
                    if (self.kb_listener is None or not self.kb_listener.is_alive()) \
                            and mono - getattr(self, "_tap_tried", 0) > (2 if self.kb_listener is None else 10):
                        self._tap_tried = mono
                        if mac_trusted():                 # Accessibility just got switched on
                            self.kb_listener = None
                            if self._start_mac_tap():
                                log("key watcher started")
                    continue
                hook_dead = self.kb_listener is not None and not self.kb_listener.is_alive()
                if hook_dead or (idle and mono - last_hook_refresh > 600):
                    if hook_dead:
                        log("talk key listener stopped: restarting it")
                    self.restart_hooks()
                    last_hook_refresh = mono
            except Exception:
                log("watchdog:\n" + traceback.format_exc())

    def _sync_mouse_hook(self):
        """A mouse hook only runs while a mouse button is (being) bound, to keep the cursor snappy."""
        with self.hook_lock:
            self._sync_mouse_hook_locked()

    def _sync_mouse_hook_locked(self):
        need = self.capturing or self.s["hotkey"]["kind"] == "mouse"
        if need and self.mouse_listener is None:
            from pynput import mouse
            self.mouse_listener = mouse.Listener(win32_event_filter=self._mouse_filter)
            self.mouse_listener.start()
        elif not need and self.mouse_listener is not None:
            self.mouse_listener.stop()
            self.mouse_listener = None

    def begin_capture(self):
        self.capturing = True
        self._sync_mouse_hook()

    def set_paused(self, paused):
        if paused and self.recording:
            self.stop(cancel=True)
        self.paused = paused
        self.key_down = False

    def end_capture(self, new_hotkey=None):
        if new_hotkey:
            self.s["hotkey"] = new_hotkey
            save_settings(self.s)
        self.capturing = False
        self._sync_mouse_hook()

    def _hot_down(self):
        if self.key_down:                  # Windows auto-repeat while held
            return
        self.key_down = True
        if self.s["mode"] == "toggle" and self.recording:
            self.stop()
        else:
            self.start()

    def _hot_up(self):
        self.key_down = False
        if self.s["mode"] == "hold":
            self.stop()

    def _boost_hook_thread(self):
        """Every key on the PC passes through our hook, so its thread must never wait behind
        Whisper (which keeps the CPU busy while writing). Raise its priority once."""
        tid = threading.get_ident()
        if tid not in self._boosted:
            self._boosted.add(tid)
            if IS_WIN:
                try:
                    _K32.SetThreadPriority(_K32.GetCurrentThread(), 2)      # THREAD_PRIORITY_HIGHEST
                except Exception:
                    pass

    def _kb_filter(self, msg, data):
        """Runs inside Windows' keyboard hook: keep it quick. Return False = we handled it."""
        self._boost_hook_thread()
        if data.flags & KB_INJECTED:       # our own Ctrl+V and typing
            return False
        if self.paused and not self.capturing:
            return False
        down = msg in (WM_KEYDOWN, WM_SYSKEYDOWN)
        up = msg in (WM_KEYUP, WM_SYSKEYUP)
        if self.capturing:
            if down:
                if data.vkCode == VK_ESCAPE:
                    self.capturing = False
                    self.emit("capture_done", None)
                else:
                    hk = {"kind": "key", "vk": int(data.vkCode),
                          "name": key_name(data.vkCode, data.scanCode, bool(data.flags & 0x01))}
                    self.s["hotkey"] = hk          # take effect now, so its key-up is swallowed too
                    self.capturing = False
                    self.emit("capture_done", hk)
            self.kb_listener.suppress_event()
        hk = self.s["hotkey"]
        if hk["kind"] == "key" and data.vkCode == hk["vk"]:
            if down:
                self._hot_down()
            elif up:
                self._hot_up()
            self.kb_listener.suppress_event()  # the talk key never reaches other apps
        if down and data.vkCode == VK_ESCAPE and self.recording:
            self.stop(cancel=True)
        return False

    def _mouse_filter(self, msg, data):
        self._boost_hook_thread()
        if data.flags & MOUSE_INJECTED or (self.paused and not self.capturing):
            return False
        if msg in (WM_MBUTTONDOWN, WM_MBUTTONUP):
            btn = "middle"
        elif msg in (WM_XBUTTONDOWN, WM_XBUTTONUP):
            btn = "x1" if ((data.mouseData >> 16) & 0xFFFF) == 1 else "x2"
        else:
            return False
        down = msg in (WM_MBUTTONDOWN, WM_XBUTTONDOWN)
        if self.capturing:
            if down:
                hk = {"kind": "mouse", "button": btn, "name": MOUSE_NAMES[btn]}
                self.s["hotkey"] = hk
                self.capturing = False
                self.emit("capture_done", hk)
            self.mouse_listener.suppress_event()
        hk = self.s["hotkey"]
        if hk["kind"] == "mouse" and hk["button"] == btn:
            if down:
                self._hot_down()
            else:
                self._hot_up()
            self.mouse_listener.suppress_event()
        return False


# =================================================================== themes
# A theme ("style") sets the personality: font, corners, borders, wording and sounds.
# Each style comes in several colours; a recipe turns one colour into a full palette.

BLACK, WHITE = "#000000", "#ffffff"


def _rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def _hex(rgb):
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(round(v)))) for v in rgb)


def mix(a, b, t):
    """Blend colour a toward b (t=0 -> a, t=1 -> b)."""
    return _hex([x + (y - x) * t for x, y in zip(_rgb(a), _rgb(b))])


def luminance(h):
    """WCAG relative luminance."""
    lin = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in (c / 255 for c in _rgb(h))]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def ink_on(h, dark="#0b0b0d", light=WHITE):
    """Whichever text colour reads better on top of h."""
    return dark if contrast(h, dark) >= contrast(h, light) else light


DARK_SEMANTIC = dict(green="#34d399", red="#f43f5e", red_dim="#7f1d2e", amber="#fbbf24", blue="#60a5fa", gray="#6b7280")
LIGHT_SEMANTIC = dict(green="#059669", red="#dc2626", red_dim="#fca5a5", amber="#d97706", blue="#2563eb", gray="#9ca3af")


def dark_ui(bg, card, card2, line, text, muted, faint, accent, on_accent=None, **extra):
    p = dict(mode="dark", bg=bg, card=card, card2=card2, line=line, text=text, muted=muted, faint=faint,
             accent=accent, accent_hover=mix(accent, BLACK, 0.15), on_accent=on_accent or ink_on(accent, dark=bg),
             good_bg=mix(card, "#34d399", 0.18), toast=card2, toast_text=text,
             knob=WHITE, knob_hover=mix(WHITE, accent, 0.25), switch_off=line, swatch=accent, **DARK_SEMANTIC)
    p.update(extra)
    return p


def light_ui(bg, card, card2, line, text, muted, faint, accent, on_accent=None, **extra):
    p = dict(mode="light", bg=bg, card=card, card2=card2, line=line, text=text, muted=muted, faint=faint,
             accent=accent, accent_hover=mix(accent, BLACK, 0.15), on_accent=on_accent or ink_on(accent, light=card),
             good_bg=mix(card, "#059669", 0.15), toast="#1f2430", toast_text=WHITE,
             knob=WHITE, knob_hover="#f3f4f6", switch_off=mix(line, BLACK, 0.08), switch_bw=2, swatch=accent,
             **LIGHT_SEMANTIC)
    p.update(extra)
    return p


def phosphor(c):
    """Monochrome CRT: everything is a shade of one glowing colour."""
    bg, card, card2, line = mix(BLACK, c, 0.05), mix(BLACK, c, 0.09), mix(BLACK, c, 0.16), mix(BLACK, c, 0.38)
    return dict(mode="dark", bg=bg, card=card, card2=card2, line=line, text=c, muted=mix(BLACK, c, 0.74),
                faint=mix(BLACK, c, 0.5), accent=c, accent_hover=mix(BLACK, c, 0.8), on_accent=bg,
                green=c, red=c, red_dim=mix(BLACK, c, 0.32), amber=mix(c, WHITE, 0.35), blue=mix(c, WHITE, 0.2),
                gray=mix(BLACK, c, 0.5), good_bg=card2, toast=card2, toast_text=c,
                knob=bg, knob_hover=card2, switch_off=line, swatch=c)


MODERN_COLORS = {
    "Midnight": dict(
        mode="dark", swatch="#7c6cff",
        bg="#0f1115", card="#171a21", card2="#1f232c", line="#2a2f3a",
        text="#eceef3", muted="#9aa1b2", faint="#626a7d",
        accent="#7c6cff", accent_hover="#6a59f0", on_accent="#ffffff",
        green="#34d399", red="#f43f5e", red_dim="#7f1d2e", amber="#fbbf24", blue="#60a5fa", gray="#6b7280",
        good_bg="#12291f", toast="#2b3040", toast_text="#eceef3",
        knob="#ffffff", knob_hover="#e5e7eb", switch_off="#2a2f3a"),
    "Deep Sea": dict(
        mode="dark", swatch="#22d3ee",
        bg="#07111f", card="#0d1b2e", card2="#13243b", line="#1f3350",
        text="#e6f1ff", muted="#8fa8c7", faint="#58708f",
        accent="#22d3ee", accent_hover="#06b6d4", on_accent="#03202a",
        green="#34d399", red="#fb7185", red_dim="#7a2233", amber="#fbbf24", blue="#7dd3fc", gray="#64748b",
        good_bg="#0f2a26", toast="#16304d", toast_text="#e6f1ff",
        knob="#ffffff", knob_hover="#e2e8f0", switch_off="#1f3350"),
    "Lava": dict(
        mode="dark", swatch="#ff6b35",
        bg="#120c0a", card="#1c1411", card2="#271c17", line="#3b2a22",
        text="#fbeee6", muted="#c3a596", faint="#85695c",
        accent="#ff6b35", accent_hover="#f0541c", on_accent="#1a0d08",
        green="#4ade80", red="#f43f5e", red_dim="#7f1d2e", amber="#fbbf24", blue="#60a5fa", gray="#78716c",
        good_bg="#1a2a17", toast="#33231c", toast_text="#fbeee6",
        knob="#ffffff", knob_hover="#f5e7df", switch_off="#3b2a22"),
    "Hacker": dict(
        mode="dark", swatch="#22c55e",
        bg="#050806", card="#0b120d", card2="#112016", line="#1c3323",
        text="#d7ffe0", muted="#7fb48c", faint="#4b7356",
        accent="#22c55e", accent_hover="#16a34a", on_accent="#03140a",
        green="#4ade80", red="#f43f5e", red_dim="#6b1a28", amber="#facc15", blue="#38bdf8", gray="#4b5563",
        good_bg="#10301b", toast="#15241a", toast_text="#d7ffe0",
        knob="#d7ffe0", knob_hover="#b9f5c8", switch_off="#1c3323"),
    "Bubblegum": dict(
        mode="dark", swatch="#ff5fb8",
        bg="#150c14", card="#1f121d", card2="#2b1828", line="#41253b",
        text="#ffeefa", muted="#d3a6c6", faint="#8c6483",
        accent="#ff5fb8", accent_hover="#f0429f", on_accent="#21091a",
        green="#34d399", red="#fb7185", red_dim="#7a2238", amber="#fbbf24", blue="#93c5fd", gray="#7a6b78",
        good_bg="#142a22", toast="#33202f", toast_text="#ffeefa",
        knob="#ffffff", knob_hover="#fde2f3", switch_off="#41253b"),
    "Daylight": dict(
        mode="light", swatch="#e9ebf0",
        bg="#f3f4f7", card="#ffffff", card2="#eef0f5", line="#dde1e9",
        text="#14161c", muted="#5b6475", faint="#8b93a5",
        accent="#6d5dfc", accent_hover="#5a49f0", on_accent="#ffffff",
        green="#059669", red="#e11d48", red_dim="#fda4af", amber="#d97706", blue="#2563eb", gray="#9ca3af",
        good_bg="#d1fae5", toast="#1f2430", toast_text="#ffffff",
        knob="#ffffff", knob_hover="#f3f4f6", switch_off="#cfd4de", switch_bw=2),
}


def _lcd(c):
    darkest, dark, light = mix(c, BLACK, 0.82), mix(c, BLACK, 0.66), mix(c, BLACK, 0.12)
    return dict(mode="light", bg=mix(c, "#4a4a4a", 0.6), card=c, card2=light, line=dark, text=darkest,
                muted=dark, faint=mix(dark, c, 0.45), accent=darkest, accent_hover=dark, on_accent=c,
                green=dark, red=darkest, red_dim=light, amber=dark, blue=dark, gray=mix(dark, c, 0.45),
                good_bg=light, toast=darkest, toast_text=c, knob=mix(c, WHITE, 0.45), knob_hover=WHITE,
                switch_off=mix(c, BLACK, 0.35), swatch=c)


def _beige(c):
    return dict(mode="light", bg=c, card="#c0c0c0", card2="#d4d0c8", line="#7b7b7b", text="#000000",
                muted="#2e2e2e", faint="#5a5a5a", accent="#000080", accent_hover="#1b1b9a", on_accent=WHITE,
                good_bg="#b8d8b8", toast="#ffffe1", toast_text="#000000", knob=WHITE, knob_hover="#f0f0f0",
                switch_off="#a0a0a0", switch_bw=2, swatch=c, **LIGHT_SEMANTIC)


def _comic(c):
    return dict(mode="light", bg=c, card=WHITE, card2=mix(WHITE, c, 0.35), line="#111111", text="#111111",
                muted="#2f2f2f", faint="#666666", accent="#e0262b", accent_hover="#b81d22", on_accent=WHITE,
                good_bg="#d8f5c4", toast="#111111", toast_text=WHITE, knob=WHITE, knob_hover="#f3f3f3",
                switch_off=mix(WHITE, "#111111", 0.25), switch_bw=2, swatch=c, **LIGHT_SEMANTIC)


def _blueprint(c):
    return dict(mode="dark", bg=c, card=mix(c, WHITE, 0.06), card2=mix(c, WHITE, 0.15), line=mix(c, WHITE, 0.45),
                text="#eef5ff", muted=mix(c, WHITE, 0.74), faint=mix(c, WHITE, 0.5), accent=WHITE,
                accent_hover=mix(WHITE, c, 0.15), on_accent=c, good_bg=mix(c, "#34d399", 0.3),
                toast=mix(c, BLACK, 0.35), toast_text=WHITE, knob=WHITE, knob_hover=mix(WHITE, c, 0.2),
                switch_off=mix(c, WHITE, 0.3), swatch=c, **DARK_SEMANTIC)


ENCABULATOR_BABBLE = ["Spooling the yap turbines", "Calibrating the flux of yap", "Aligning the semantic gaskets",
                      "Torquing the consonant manifold", "Balancing the verbosity bearings",
                      "Degreasing the vowel sprockets", "Venting excess syllables"]

STYLES = {
    "Modern": dict(
        font="Segoe UI", radius=1.0, sounds="soft", blurb="Clean and simple",
        colors={n: p["swatch"] for n, p in MODERN_COLORS.items()},
        recipe=lambda name, c: dict(MODERN_COLORS[name]), words={}),
    "Atomic Terminal": dict(
        font="VT323", font_scale=1.4, radius=0, upper=True, typeout=True, cursor=True, bold=False,
        sounds="terminal", blurb="Green-screen CRT",
        colors={"Green": "#33ff66", "Amber": "#ffb000", "Orange": "#ff7a1a", "Red": "#ff4040",
                "Blue": "#4fc3ff", "Pink": "#ff5fc8", "White": "#e6f0ff"},
        recipe=lambda name, c: phosphor(c),
        words=dict(ready="> Voice link ready", listening="> Receiving transmission", working="> Decoding audio",
                   loading="> Booting", paused="> Link suspended", copied="> Copied to buffer",
                   capture="> Press new talk key", hint_hold="Hold [{key}] to transmit",
                   hint_tap="Tap [{key}] to transmit", sub_listen_hold="Release [{key}] to end",
                   sub_working="Processing...", pasted="Sent to {app}", pill_ready="Online",
                   pill_listening="Rx", pill_working="Busy", last_empty="> No transmissions logged")),
    "Arcade": dict(
        font="Press Start 2P", font_scale=0.72, body_font="Silkscreen", body_scale=0.95, radius=0, border=2, btn_border=2, upper=True, bold=False,
        hiscore=True, sounds="arcade", blurb="8-bit pixels and coin blips",
        colors={"Magenta": "#ff3fa4", "Cyan": "#3ff3ff", "Lime": "#b4ff3f", "Yellow": "#ffd23f",
                "Orange": "#ff8a3d", "Blue": "#6b8cff"},
        recipe=lambda name, c: dark_ui("#0d0720", "#160b33", "#21104a", c, "#f5f3ff", "#b9b3d6", "#7a73a3", c,
                                       on_accent="#0d0720"),
        words=dict(ready="Ready!", listening="Go!", working="Loading...", paused="Pause", copied="Saved!",
                   capture="Press any key", hint_hold="Hold {key} to start", hint_tap="Press {key} to start",
                   sub_listen_hold="Let go to finish", sub_working="Please wait", pasted="+1  {app}",
                   pill_ready="1UP", pill_listening="Rec", last_empty="Insert words to play")),
    "Mission Control": dict(
        font="Share Tech Mono", font_scale=1.05, radius=0.35, upper=True, bold=False,
        sounds="radio", blurb="Console with radio beeps",
        colors={"Amber": "#ffb347", "Green": "#6ee7a0", "Red": "#ff6b6b", "Blue": "#6fb7ff",
                "White": "#dfe6ee", "Purple": "#b49bff"},
        recipe=lambda name, c: dark_ui("#0f1317", "#161b21", "#1e252d", "#2c3540", "#e8ecf1", "#8f9bab",
                                       "#5d6878", c),
        words=dict(ready="Standing by", listening="Transmitting", working="Copy, processing",
                   loading="Pre-flight checks", paused="Radio silence", copied="Logged",
                   hint_hold="Key {key} to transmit", hint_tap="Tap {key} to transmit",
                   sub_listen_hold="Release {key} to end transmission", sub_working="Stand by",
                   pasted="Copy that  ·  {app}", pill_ready="Go", pill_listening="Tx",
                   last_empty="No transmissions yet")),
    "Typewriter": dict(
        font="Special Elite", font_scale=1.0, radius=0.2, bold=False, sounds="typewriter",
        blurb="Paper, ink and a bell",
        colors={"Red": "#a3241c", "Blue": "#1f3d8a", "Green": "#2f6b3a", "Purple": "#5a2a82", "Black": "#2b2722"},
        recipe=lambda name, c: light_ui("#efe5cf", "#fbf6ea", "#ece2cb", "#c9b994", "#231f1a", "#5f5546",
                                        "#9a8d76", c, on_accent="#fbf6ea"),
        words=dict(ready="Ready for dictation", listening="The machine is listening...",
                   working="Typing it up...", paused="The machine rests", copied="Carbon copy made",
                   hint_hold="Hold {key} and speak.", hint_tap="Tap {key} and speak.",
                   sub_listen_hold="Release {key} when finished.", pasted="Typed into {app}.",
                   last_empty="A blank page awaits.")),
    "Encabulator": dict(
        font="Saira Stencil One", font_scale=1.0, radius=0.2, border=2, bold=False, sounds="turbine",
        babble=ENCABULATOR_BABBLE, blurb="Industrial technobabble",
        colors={"Hazard": "#f2c200", "Orange": "#ff8c1a", "Red": "#ff4136", "Green": "#39e75f",
                "Blue": "#3aa0ff", "Pink": "#ff5fb8"},
        recipe=lambda name, c: dark_ui("#1b1e22", "#23272c", "#2d3238", mix("#3d434a", c, 0.35), "#e9edf0",
                                       "#9aa4ad", "#66707a", c),
        words=dict(ready="Encabulator online", listening="Spooling the yap turbines", working="Encabulating",
                   loading="Warming the stator", paused="Turbines idle", copied="Clipboard encabulated",
                   hint_hold="Hold {key} to engage", sub_listen_hold="Release {key} to vent",
                   pasted="Encabulated into {app}", pill_ready="Online", pill_listening="Spooling",
                   last_empty="Awaiting yap input")),
    "Synthwave": dict(
        font="Orbitron", font_scale=0.88, radius=1.0, sounds="synth", blurb="80s neon",
        colors={"Pink": "#ff6ad5", "Sunset": "#ff9f45", "Cyan": "#3ff3ff", "Violet": "#b388ff", "Gold": "#ffd23f"},
        recipe=lambda name, c: dark_ui("#140823", "#1d0d33", "#2a1347", mix("#2a1347", c, 0.45), "#ffe3f6",
                                       "#c6a9e6", "#7d68a3", c),
        words=dict(ready="Ready to roll", listening="Feel the rhythm", working="Rendering in neon",
                   paused="On pause", hint_hold="Hold {key}  ·  let go", pasted="Dropped into {app}",
                   last_empty="Your words, in neon")),
    "Redline": dict(
        font="Russo One", font_scale=0.95, radius=0.5, upper=True, sounds="redline", blurb="Turbo gauges",
        colors={"Red": "#ff3b30", "Orange": "#ff8a00", "Blue": "#2f9bff", "Green": "#3ddc84",
                "Yellow": "#ffd60a", "Purple": "#a066ff"},
        recipe=lambda name, c: dark_ui("#0b0b0d", "#141417", "#1e1e22", "#2e2e33", "#f1f1f1", "#9a9aa3",
                                       "#5f5f66", c, red=c),
        words=dict(ready="Idle", listening="Spooling", working="Full boost", loading="Warming up",
                   paused="Parked", copied="In the clipboard", hint_hold="Hold {key} to launch",
                   hint_tap="Tap {key} to launch", sub_listen_hold="Let go to dump it",
                   sub_working="Shifting gears", pasted="Pssh  ·  into {app}", pill_ready="Idle",
                   pill_listening="Boost", last_empty="No laps yet")),
    "Pocket LCD": dict(
        font="Silkscreen", font_scale=0.98, radius=0.25, upper=True, bold=False, sounds="lcd",
        blurb="4-shade handheld screen",
        colors={"Classic": "#9bbc0f", "Teal": "#7fd4c1", "Grape": "#c7a6e6", "Berry": "#f29bb3",
                "Gold": "#e8c547", "Ice": "#b8d8f2"},
        recipe=lambda name, c: _lcd(c),
        words=dict(ready="Ready", listening="Rec", working="Please wait", paused="Paused",
                   hint_hold="Press {key}", sub_listen_hold="Release to save", pasted="Saved to {app}",
                   last_empty="No save data")),
    "Beige Box": dict(
        font="Tahoma", font_scale=1.0, radius=0, border=2, btn_border=1, sounds="beige",
        blurb="90s desktop",
        colors={"Teal": "#008080", "Blue": "#3a6ea5", "Plum": "#5a3e85", "Forest": "#2f6b3a",
                "Slate": "#5b6770", "Rose": "#a8577e"},
        recipe=lambda name, c: _beige(c),
        words=dict(ready="Ready.", listening="Recording...", working="Please wait...", paused="Suspended",
                   copied="Copied to Clipboard", hint_hold="Hold {key} to dictate.",
                   sub_listen_hold="Release {key} to stop.", pasted="Text sent to {app}.",
                   last_empty="(No recent documents)")),
    "Top Secret": dict(
        font="Courier Prime", title_font="Black Ops One", font_scale=1.0, title_scale=1.05, radius=0.15,
        redact=True, sounds="secret", blurb="Classified dossier",
        colors={"Red": "#b3261e", "Black": "#2a2a2a", "Blue": "#1f3d8a", "Green": "#2f6b3a"},
        recipe=lambda name, c: light_ui("#d8c08a", "#e8d5a3", "#dcc58e", "#b89a5a", "#2b2416", "#54472c",
                                        "#8a7650", c, on_accent="#f3e6c4"),
        words=dict(ready="Line secure", listening="Recording, agent", working="Decrypting",
                   loading="Establishing contact", paused="Gone dark", copied="Dead drop: clipboard",
                   hint_hold="Hold {key} to report in", sub_listen_hold="Release {key} to end report",
                   pasted="Delivered to {app}", pill_ready="Secure", pill_listening="Live",
                   last_empty="No intel yet. Hover to read reports.")),
    "Comic Book": dict(
        font="Comic Neue", title_font="Bangers", font_scale=1.05, title_scale=1.25, radius=1.0, border=3,
        btn_border=2, sounds="comic", blurb="Bold ink and big sound effects",
        colors={"Yellow": "#ffe14d", "Cyan": "#6fe3ff", "Pink": "#ff9ad5", "Lime": "#b6f24d", "Orange": "#ffb14d"},
        recipe=lambda name, c: _comic(c),
        words=dict(ready="Ready, hero!", listening="Talk away!", working="Thinking...", paused="Taking a break",
                   copied="Zap! Copied!", hint_hold="Hold {key} and talk!", pasted="Ka-pow! Into {app}!",
                   last_empty="Your words go in this bubble!")),
    "Wizard's Scroll": dict(
        font="MedievalSharp", font_scale=1.05, radius=0.3, sounds="scroll", blurb="Parchment and quill",
        colors={"Crimson": "#7a1f1f", "Royal": "#1f3a7a", "Emerald": "#1f5e3a", "Amethyst": "#4b1f6e",
                "Gold": "#8a6a12"},
        recipe=lambda name, c: light_ui("#e3d1a6", "#f3e7c9", "#e7d7ae", "#a8864e", "#3b2a14", "#5e4627",
                                        "#937a52", c, on_accent="#f3e7c9"),
        words=dict(ready="The scribe awaits", listening="Speak, and it shall be written",
                   working="The quill doth scratch", loading="Sharpening the quill", paused="The scribe slumbers",
                   copied="Copied to thy clipboard", hint_hold="Hold the {key} rune and speak",
                   sub_listen_hold="Release the rune when done", pasted="Inscribed upon {app}",
                   last_empty="Thy words shall appear here")),
    "Sonar": dict(
        font="Share Tech Mono", font_scale=1.05, radius=0.6, upper=True, bold=False, sounds="sonar",
        blurb="Submarine pings",
        colors={"Teal": "#3cf2d6", "Green": "#39ff8a", "Blue": "#4fb3ff", "Amber": "#ffbf3c",
                "Red": "#ff5a5a", "Violet": "#b48cff"},
        recipe=lambda name, c: phosphor(c),
        words=dict(ready="Sonar ready", listening="Pinging", working="Contact, analyzing", paused="Silent running",
                   copied="Logged", hint_hold="Hold {key} to ping", sub_listen_hold="Release {key} to end ping",
                   pasted="Contact  ·  {app}", pill_ready="Ready", pill_listening="Ping",
                   last_empty="No contacts")),
    "Blueprint": dict(
        font="Architects Daughter", font_scale=1.05, radius=0.2, sounds="blueprint", blurb="Grid paper and pencil",
        colors={"Blue": "#1d4e89", "Green": "#1f5f4a", "Red": "#7a2430", "Black": "#20252b",
                "Purple": "#3f2a6e", "Teal": "#0f5c63"},
        recipe=lambda name, c: _blueprint(c),
        words=dict(ready="Ready to draft", listening="Sketching...", working="Inking it in...",
                   paused="Pencils down", hint_hold="Hold {key} and dictate", pasted="Drafted into {app}",
                   last_empty="Drawing no. 1 goes here")),
}
STYLE_ORDER = list(STYLES)

DEFAULT_WORDS = {
    "ready": "Ready", "listening": "Listening...", "working": "Writing it down...", "loading": "Getting ready",
    "paused": "Paused", "copied": "Copied to clipboard", "capture": "Press your new talk key",
    "no_mic": "No microphone", "cant_start": "Couldn't start", "key_unavail": "Talk key unavailable",
    "needs_access": "One more step", "cant_hear": "Can't hear you",
    "hint_hold": "Hold {key} and talk", "hint_tap": "Tap {key} to start, tap again to finish",
    "sub_listen_hold": "Let go of {key} when you're done", "sub_listen_tap": "Tap {key} to finish  ·  Esc cancels",
    "sub_working": "Turning your speech into text", "pasted": "Pasted into {app}", "done_in": "Done in {secs}s",
    "sub_copied": f"Click where you want it, then press {PASTE_KEYS}.", "sub_paused": "{key} works normally for now.",
    "sub_capture": "Any key, or your mouse's middle or side buttons. Esc cancels.",
    "pill_loading": "Starting", "pill_ready": "Ready", "pill_listening": "Listening", "pill_working": "Writing",
    "pill_capture": "Set key", "pill_error": "Problem", "pill_paused": "Paused", "pill_setup": "Setup",
    "last_empty": "What you say will show up here too.",
}


def build_palette(style_name, color_name):
    """Everything the UI needs for one style + colour: colours, fonts, shapes, wording."""
    st = STYLES.get(style_name) or STYLES["Modern"]
    colors = st["colors"]
    if color_name not in colors:
        color_name = next(iter(colors))
    p = dict(st["recipe"](color_name, colors[color_name]))
    p.setdefault("switch_bw", 0)
    style_name = style_name if style_name in STYLES else "Modern"
    # the header sits on the window background, not on a card: keep its name and version readable there
    p["head"] = p["text"] if contrast(p["text"], p["bg"]) >= 4.5 else ink_on(p["bg"])
    p["head_dim"] = next((c for c in (p["faint"], p["muted"]) if contrast(c, p["bg"]) >= 3),
                         mix(p["head"], p["bg"], 0.25))
    r = st.get("radius", 1.0)
    p.update(
        style=style_name, color=color_name,
        font=font_family(st.get("font", "Segoe UI")),
        title_font=font_family(st.get("title_font", st.get("font", "Segoe UI"))),
        body_font=font_family(st.get("body_font", st.get("font", "Segoe UI"))),
        font_scale=st.get("font_scale", 1.0), title_scale=st.get("title_scale", st.get("font_scale", 1.0)),
        body_scale=st.get("body_scale", st.get("font_scale", 1.0)),
        bold=st.get("bold", True), upper=st.get("upper", False), typeout=st.get("typeout", False),
        cursor=st.get("cursor", False), redact=st.get("redact", False), hiscore=st.get("hiscore", False),
        babble=st.get("babble"), sounds=st.get("sounds", "soft"),
        words={**DEFAULT_WORDS, **st.get("words", {})},
        r_card=round(16 * r), r_btn=round(10 * r), r_small=round(8 * r), r_pill=round(11 * r),
        r_halo=round(14 * r), r_dot=round(6 * r), r_pdot=round(4 * r), r_bar=round(3 * r), r_num=round(12 * r),
        r_sw=1000 if r >= 0.6 else max(1, round(4 * r)), sw_len=0 if r >= 0.6 else 14,
        bw_card=st.get("border", 1), bw_btn=st.get("btn_border", 0),
    )
    return p


# fonts every Mac has, standing in for the Windows ones
MAC_FONT_SUBS = {"Segoe UI": "Helvetica Neue", "Consolas": "Menlo"}


def font_family(name):
    return MAC_FONT_SUBS.get(name, name) if IS_MAC else name


def _mac_register_font(path):
    """Register a font for this process only (CoreText), so Tk can use it by family name."""
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    ct = ctypes.CDLL("/System/Library/Frameworks/CoreText.framework/CoreText")
    cf.CFURLCreateFromFileSystemRepresentation.restype = ctypes.c_void_p
    cf.CFURLCreateFromFileSystemRepresentation.argtypes = (ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long,
                                                           ctypes.c_bool)
    cf.CFRelease.argtypes = (ctypes.c_void_p,)
    ct.CTFontManagerRegisterFontsForURL.restype = ctypes.c_bool
    ct.CTFontManagerRegisterFontsForURL.argtypes = (ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p)
    raw = os.fsencode(path)
    url = cf.CFURLCreateFromFileSystemRepresentation(None, raw, len(raw), False)
    if url:
        try:
            ct.CTFontManagerRegisterFontsForURL(url, 1, None)     # 1 = this process only
        finally:
            cf.CFRelease(url)


def load_theme_fonts():
    """Make the bundled theme fonts usable by this app only (nothing gets installed)."""
    folder = os.path.join(APP_DIR, "fonts")
    if not os.path.isdir(folder):
        return
    for name in sorted(os.listdir(folder)):
        if not name.lower().endswith((".ttf", ".otf")):
            continue
        path = os.path.join(folder, name)
        try:
            if IS_WIN:
                # FR_PRIVATE only: still listable by this app, which Tk needs to find the family by name
                ctypes.windll.gdi32.AddFontResourceExW(path, 0x10, 0)
            elif IS_MAC:
                _mac_register_font(path)
            else:
                import customtkinter as ctk
                ctk.FontManager.load_font(path)
        except Exception as e:
            log(f"font {name}: {e}")


def make_tray_image(color, size=64):
    """The tray icon in the theme's colour (a microphone on a rounded square)."""
    from PIL import Image, ImageDraw
    S = 256
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([6, 6, S - 6, S - 6], radius=58, fill=color)
    ink = ink_on(color, dark="#101014", light=WHITE)
    d.rounded_rectangle([94, 50, 162, 148], radius=34, fill=ink)
    d.arc([70, 58, 186, 174], start=0, end=180, fill=ink, width=20)
    d.line([128, 174, 128, 206], fill=ink, width=20)
    return img.resize((size, size), Image.LANCZOS)


# ------------------------------------------------------------------ sounds
_SOUND_CACHE = {}


def synth_sound(pack, kind, sr=44100):
    """Short sound effects, generated on the fly (no audio files to ship or license)."""
    key = (pack, kind)
    if key in _SOUND_CACHE:
        return _SOUND_CACHE[key]
    import numpy as np
    rng = np.random.default_rng(7)

    def t(d):
        return np.arange(int(sr * d)) / sr

    def env(n, attack=0.004, release=0.05):
        e = np.ones(n)
        a, r = int(sr * attack), int(sr * release)
        if a:
            e[:a] = np.linspace(0, 1, a)
        if r and r < n:
            e[-r:] *= np.linspace(1, 0, r)
        return e

    def tone(f, d, shape="sine", vol=0.12, decay=None):
        x = t(d)
        ph = 2 * np.pi * f * x
        w = {"sine": np.sin(ph), "square": np.sign(np.sin(ph)) * 0.6,
             "saw": (2 * ((f * x) % 1) - 1) * 0.6}[shape]
        w = w * env(len(x))
        if decay:
            w = w * np.exp(-x / decay)
        return w * vol

    def sweep(f0, f1, d, vol=0.1, shape="sine"):
        x = t(d)
        f = np.linspace(f0, f1, len(x))
        ph = 2 * np.pi * np.cumsum(f) / sr
        w = np.sin(ph) if shape == "sine" else np.sign(np.sin(ph)) * 0.6
        return w * env(len(x), 0.01, 0.06) * vol

    def noise(d, vol=0.1, decay=0.05, smooth=1):
        n = rng.standard_normal(int(sr * d))
        if smooth > 1:
            n = np.convolve(n, np.ones(smooth) / smooth, mode="same")
        return n * np.exp(-t(d) / decay) * vol

    def gap(d):
        return np.zeros(int(sr * d))

    def seq(*parts):
        return np.concatenate(parts)

    def mixdown(*parts):
        n = max(len(p) for p in parts)
        out = np.zeros(n)
        for p in parts:
            out[:len(p)] += p
        return out

    S = {
        "soft": dict(start=seq(tone(660, .07), tone(880, .07)), stop=seq(tone(880, .07), tone(660, .07)),
                     cancel=seq(tone(440, .07), tone(330, .07)), done=None),
        "terminal": dict(start=mixdown(noise(.02, .25, .004), tone(110, .05, vol=.2, decay=.02)),
                         stop=tone(880, .05, "square", .06), done=seq(tone(1320, .05, "square", .06), gap(.03),
                                                                    tone(1760, .07, "square", .06)),
                         cancel=tone(220, .14, "square", .07)),
        "arcade": dict(start=seq(tone(988, .06, "square", .06), tone(1319, .2, "square", .06, decay=.12)),
                       stop=tone(660, .05, "square", .05),
                       done=seq(*[tone(f, .05, "square", .05) for f in (523, 659, 784, 1047)]),
                       cancel=seq(*[tone(f, .07, "square", .05) for f in (392, 330, 262)])),
        "radio": dict(start=tone(2525, .25, vol=.07), stop=tone(2475, .25, vol=.07),
                      done=seq(tone(1200, .06, vol=.06), gap(.05), tone(1200, .06, vol=.06)),
                      cancel=noise(.15, .08, .08)),
        "typewriter": dict(start=mixdown(noise(.015, .35, .004), tone(2000, .01, vol=.1)),
                           stop=mixdown(noise(.015, .3, .004), tone(1700, .01, vol=.08)),
                           done=mixdown(tone(2093, .9, vol=.08, decay=.35), tone(4186, .6, vol=.03, decay=.2)),
                           cancel=seq(noise(.015, .3, .004), gap(.06), noise(.015, .3, .004))),
        "turbine": dict(start=mixdown(sweep(300, 2600, .45, .07), noise(.45, .02, .5, 8)),
                        stop=sweep(2000, 400, .3, .06), done=tone(1568, .5, vol=.07, decay=.2),
                        cancel=tone(90, .2, "square", .06)),
        "redline": dict(start=mixdown(sweep(600, 4200, .55, .05), noise(.55, .015, .6, 6)),
                        stop=mixdown(tone(80, .07, vol=.2, decay=.03), noise(.02, .2, .005)),
                        done=noise(.4, .16, .12, 3), cancel=tone(70, .12, vol=.2, decay=.05)),
        "synth": dict(start=mixdown(*[tone(f, .35, "saw", .03) for f in (220, 261.6, 329.6)]),
                      stop=mixdown(*[tone(f, .15, "saw", .025) for f in (329.6, 392)]),
                      done=seq(*[tone(f, .06, "saw", .04) for f in (440, 554, 659, 880)]),
                      cancel=mixdown(tone(110, .25, "saw", .04), tone(113, .25, "saw", .04))),
        "lcd": dict(start=tone(1046, .05, "square", .05), stop=tone(784, .05, "square", .05),
                    done=seq(*[tone(f, .04, "square", .05) for f in (1046, 1318, 1568)]),
                    cancel=tone(196, .12, "square", .05)),
        "beige": dict(start=seq(*[seq(noise(.006, .3, .002), gap(.02)) for _ in range(6)]),
                      stop=noise(.008, .3, .002), done=mixdown(tone(880, .6, vol=.06, decay=.25),
                                                               tone(1320, .6, vol=.04, decay=.25)),
                      cancel=mixdown(tone(330, .3, vol=.06, decay=.15), tone(392, .3, vol=.04, decay=.15))),
        "secret": dict(start=seq(noise(.01, .35, .003), gap(.06), noise(.01, .3, .003)),
                       stop=noise(.01, .3, .003),
                       done=seq(*[seq(noise(.012, .3, .004), gap(.05)) for _ in range(3)]),
                       cancel=tone(300, .15, vol=.06)),
        "comic": dict(start=sweep(900, 300, .08, .12), stop=sweep(500, 200, .06, .1),
                      done=sweep(200, 700, .35, .1), cancel=sweep(1200, 300, .4, .08)),
        "scroll": dict(start=mixdown(tone(1047, .7, vol=.06, decay=.3), tone(1568, .7, vol=.04, decay=.25)),
                       stop=seq(*[seq(noise(.04, .08, .03, 2), gap(.02)) for _ in range(3)]),
                       done=seq(*[tone(f, .18, vol=.06, decay=.12) for f in (523, 659, 784, 1047)]),
                       cancel=tone(392, .5, vol=.06, decay=.2)),
        "sonar": dict(start=mixdown(tone(1200, 1.0, vol=.08, decay=.3),
                                    seq(gap(.35), tone(1200, .6, vol=.03, decay=.2))),
                      stop=tone(900, .4, vol=.06, decay=.12),
                      done=seq(tone(1400, .25, vol=.07, decay=.08), gap(.06), tone(1400, .25, vol=.07, decay=.08)),
                      cancel=tone(400, .5, vol=.06, decay=.2)),
        "blueprint": dict(start=noise(.02, .2, .006, 2), stop=noise(.15, .08, .1, 3),
                          done=seq(noise(.12, .08, .08, 3), gap(.04), noise(.12, .08, .08, 3)),
                          cancel=noise(.25, .07, .2, 12)),
    }
    w = S.get(pack, S["soft"]).get(kind)
    if w is not None:
        loud = np.abs(w) > 0.05 * np.abs(w).max()          # even out loudness between packs
        rms = float(np.sqrt(np.mean(w[loud] ** 2))) if loud.any() else 0.0
        if rms > 0:
            w = w * min(0.05 / rms, 0.6 / np.abs(w).max())
        w = np.clip(w, -1, 1).astype(np.float32)
    _SOUND_CACHE[key] = w
    return w


TRAY_ENABLED = IS_WIN


# ============================================================ display scaling guard
def install_dpi_guard(ctk, read_fn=None):
    """CustomTkinter re-reads the display scaling every 100 ms. While a PC wakes from sleep the
    monitor can be missing for a moment: Windows then reports nonsense, CustomTkinter rescales the
    window to it (it looks shrunk), and if that rescale fails it stays shrunk and half-transparent.
    This replaces its checker with one that ignores bad readings, waits for a change to hold,
    skips hidden windows, and always recovers."""
    ST = ctk.ScalingTracker

    class Guard:
        def read(self, window):
            return ST.window_dpi_scaling_dict.get(window) or 1.0

        def rescale_now(self, window):
            new = self.read(window)
            if new != ST.window_dpi_scaling_dict.get(window):
                log(f"display scaling {ST.window_dpi_scaling_dict.get(window)} -> {new} (on show)")
                ST.window_dpi_scaling_dict[window] = new
                try:
                    ST.update_scaling_callbacks_for_window(window)
                except Exception:
                    log("rescale:\n" + traceback.format_exc())

    guard = Guard()
    if not IS_WIN and read_fn is None:
        return guard

    if read_fn is not None:              # tests
        guard.read = read = read_fn
        return _patch_scaling_tracker(ST, read, guard)

    user32 = ctypes.WinDLL("user32")
    shcore = ctypes.WinDLL("shcore")
    user32.MonitorFromWindow.restype = ctypes.c_void_p
    user32.MonitorFromWindow.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    shcore.GetDpiForMonitor.restype = ctypes.c_long
    shcore.GetDpiForMonitor.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint),
                                        ctypes.POINTER(ctypes.c_uint))

    def read(window):
        last = ST.window_dpi_scaling_dict.get(window) or 1.0
        try:
            monitor = user32.MonitorFromWindow(window.winfo_id(), 2)    # nearest monitor
            if not monitor:
                return last
            x, y = ctypes.c_uint(), ctypes.c_uint()
            hr = shcore.GetDpiForMonitor(monitor, 0, ctypes.byref(x), ctypes.byref(y))
            return dpi_to_scaling(hr, x.value, y.value, last)
        except Exception:
            return last
    guard.read = read
    return _patch_scaling_tracker(ST, read, guard)


def _patch_scaling_tracker(ST, read, guard):
    waits = {}

    def get_window_dpi_scaling(cls, window):
        return read(window)

    def check_dpi_scaling(cls):
        changed = False
        for window in list(cls.window_widgets_dict):
            try:
                if not window.winfo_exists() or window.state() in ("iconic", "withdrawn"):
                    continue
                new, cur = read(window), cls.window_dpi_scaling_dict.get(window)
                if not waits.setdefault(window, Debounce(8)).feed(new, cur):   # must hold ~1 s
                    continue
                log(f"display scaling {cur} -> {new}")
                cls.window_dpi_scaling_dict[window] = new
                try:
                    window.attributes("-alpha", 0.15)
                    cls.update_scaling_callbacks_for_window(window)
                finally:
                    try:
                        window.attributes("-alpha", 1)
                        getattr(window, "_after_rescale", lambda: None)()
                    except Exception:
                        pass
                changed = True
            except Exception:
                log("scaling check:\n" + traceback.format_exc())
        for app in list(cls.window_widgets_dict):
            try:
                app.after(cls.loop_pause_after_new_scaling if changed else cls.update_loop_interval,
                          cls.check_dpi_scaling)
                return
            except Exception:
                continue
        cls.update_loop_running = False

    ST.get_window_dpi_scaling = classmethod(get_window_dpi_scaling)
    ST.check_dpi_scaling = classmethod(check_dpi_scaling)
    return guard


# =================================================================== the UI
def run_ui(start_hidden):
    import random
    import tkinter as tk
    import customtkinter as ctk

    settings = load_settings()
    if "theme" in settings:                  # settings from v1.0.x: that colour theme becomes Modern + colour
        old = settings.pop("theme")
        settings["style"], settings["color"] = "Modern", old if old in MODERN_COLORS else "Midnight"
        save_settings(settings)
    if settings.get("style") not in STYLES:
        settings["style"] = "Modern"
    load_theme_fonts()
    P = build_palette(settings["style"], settings.get("color"))   # the live theme; everything reads from it
    settings["color"] = P["color"]
    ctk.set_appearance_mode(P["mode"])
    events = queue.Queue()
    engine = Engine(settings, events)

    themed, texts, fonts, segs = [], [], {}, []

    def fmt(s):
        return s.upper() if P["upper"] else s

    def W(word_id, **kw):
        """Theme wording (each theme can say things its own way)."""
        s = P["words"].get(word_id, DEFAULT_WORDS.get(word_id, word_id))
        try:
            s = s.format(**kw)
        except (KeyError, IndexError, ValueError):
            pass
        return fmt(s)

    def paint(w, **opts):
        """Style a widget from the theme (values are theme keys) and remember it for theme changes."""
        themed.append((w, opts))
        w.configure(**{k: P.get(v, v) for k, v in opts.items()})
        return w

    def say(w, text):
        """Fixed text that follows the theme's letter case."""
        texts.append((w, text))
        w.configure(text=fmt(text))
        return w

    def font_spec(size, weight, kind):
        family, scale = {"title": (P["title_font"], P["title_scale"]),
                         "body": (P["body_font"], P["body_scale"])}.get(kind, (P["font"], P["font_scale"]))
        return dict(family=family, size=max(7, round(size * scale)), weight=weight if P["bold"] else "normal")

    def font(size, weight="normal", title=False, body=False):
        """Theme font. title = headings; body = text that can wrap onto several lines."""
        key = (size, weight, "title" if title else "body" if body else "ui")
        if key not in fonts:
            fonts[key] = ctk.CTkFont(**font_spec(*key))
        return fonts[key]

    def label(parent, text="", size=12, weight="normal", color="text", title=False, static=True, **kw):
        f = font(size, weight, title, body="wraplength" in kw and not title)
        w = paint(ctk.CTkLabel(parent, text="", font=f, **kw), text_color=color)
        if text:
            say(w, text) if static else w.configure(text=text)
        return w

    def frame(parent):
        return ctk.CTkFrame(parent, fg_color="transparent")

    def card(parent):
        return paint(ctk.CTkFrame(parent), fg_color="card", border_color="line",
                     corner_radius="r_card", border_width="bw_card")

    def button(parent, text, primary=True, size=13, **kw):
        b = ctk.CTkButton(parent, text="", font=font(size, "bold"), **kw)
        say(b, text)
        shape = dict(corner_radius="r_btn", border_width="bw_btn", border_color="line")
        if primary:
            return paint(b, fg_color="accent", hover_color="accent_hover", text_color="on_accent", **shape)
        return paint(b, fg_color="card2", hover_color="line", text_color="text", text_color_disabled="faint", **shape)

    def divider(parent, **pack):
        d = paint(tk.Frame(parent, height=1, bd=0, highlightthickness=0), bg="line")
        d.pack(fill="x", **pack)
        return d

    def style_seg(sb):
        """Give the selected segment readable text on the accent colour."""
        cur = sb.get()
        for value, btn in getattr(sb, "_buttons_dict", {}).items():
            btn.configure(text_color=P["on_accent"] if value == cur else P["text"])

    def segmented(parent, keys, on_pick, current, **kw):
        sb = ctk.CTkSegmentedButton(parent, values=[fmt(k) for k in keys], font=font(12), **kw)
        paint(sb, fg_color="card2", selected_color="accent", selected_hover_color="accent_hover",
              unselected_color="card2", unselected_hover_color="line", text_color="text", corner_radius="r_btn")
        state = {"key": current}

        def picked(value):
            for k in keys:
                if fmt(k) == value:
                    state["key"] = k
            style_seg(sb)
            on_pick(state["key"])
        sb.configure(command=picked)
        sb.set(fmt(current))
        segs.append((sb, keys, state))
        return sb, state

    def refresh_segs():
        for sb, keys, state in segs:
            sb.configure(values=[fmt(k) for k in keys])
            sb.set(fmt(state["key"]))
            style_seg(sb)

    def switch(parent, text, value, cmd):
        label(parent, text, 12).pack(side="left")
        sw = ctk.CTkSwitch(parent, text="", width=44, command=cmd)
        paint(sw, progress_color="accent", button_color="knob", button_hover_color="knob_hover", fg_color="switch_off",
              border_color="switch_off", border_width="switch_bw", corner_radius="r_sw", button_length="sw_len")
        sw.pack(side="right")
        sw.select() if value else sw.deselect()
        return sw

    def option_menu(parent, values, width, cmd):
        m = ctk.CTkOptionMenu(parent, values=values, width=width, height=30, font=font(11), dropdown_font=font(11),
                              dynamic_resizing=False, command=cmd)
        return paint(m, fg_color="card2", button_color="card2", button_hover_color="line", text_color="text",
                     dropdown_fg_color="card", dropdown_hover_color="card2", dropdown_text_color="text",
                     corner_radius="r_small")

    # ------------------------------------------------------------ window (compact)
    WIN_SIZE = "360x420"
    dpi = install_dpi_guard(ctk)

    class AppWindow(ctk.CTk):
        def _update_dimensions_event(self, event=None):
            pass   # fixed-size window: ignore sizes Windows reports while displays come and go

    root = AppWindow()
    paint(root, fg_color="bg")
    root.title(APP)
    root.geometry(WIN_SIZE)
    root.resizable(False, False)
    ico = os.path.join(APP_DIR, "icon.ico")
    if os.path.exists(ico):
        def _icon():
            try:
                root.iconbitmap(ico)
            except Exception:
                pass
        _icon()
        root.after(300, _icon)          # in case CustomTkinter sets its own later

    body = frame(root)
    body.pack(fill="both", expand=True, padx=14, pady=(12, 12))

    # ---- header: name, version, live status pill
    head = frame(body)
    head.pack(fill="x")
    label(head, APP, 17, "bold", "head", title=True).pack(side="left")
    label(head, f"v{VERSION}", 10, "bold", "head_dim", static=False).pack(side="left", padx=(6, 0), pady=(6, 0))
    pill = paint(ctk.CTkFrame(head), fg_color="card2", corner_radius="r_pill")
    pill.pack(side="right")
    pill_dot = paint(ctk.CTkFrame(pill, width=8, height=8), corner_radius="r_pdot")
    pill_dot.pack(side="left", padx=(9, 5), pady=8)
    pill_text = label(pill, "", 11, "bold", "muted", height=24)
    pill_text.pack(side="left", padx=(0, 10))

    pages = frame(body)
    home, setp, helpp = frame(pages), frame(pages), frame(pages)

    # ---- HOME: status card
    status = card(home)
    status.pack(fill="x")
    srow = frame(status)
    srow.pack(fill="x", padx=14, pady=(12, 0))
    halo = paint(ctk.CTkFrame(srow, width=28, height=28), fg_color="card2", corner_radius="r_halo")
    halo.pack(side="left", anchor="n", pady=(2, 0))
    halo.pack_propagate(False)
    dot = paint(ctk.CTkFrame(halo, width=12, height=12), corner_radius="r_dot")
    dot.place(relx=0.5, rely=0.5, anchor="center")
    action = button(srow, "Retry", width=68, height=28, size=12)
    stexts = frame(srow)
    stexts.pack(side="left", padx=(10, 0), fill="x", expand=True)
    title = label(stexts, "", 15, "bold", title=True, anchor="w", height=20)
    title.pack(fill="x")
    sub = label(stexts, "", 11, color="muted", anchor="nw", justify="left", wraplength=250, height=30)
    sub.pack(fill="x")
    bar = paint(ctk.CTkProgressBar(status, height=5), corner_radius="r_bar")
    bar.set(0)
    bar.pack(fill="x", padx=14, pady=(4, 0))
    divider(status, padx=14, pady=(10, 0))
    lastrow = frame(status)
    lastrow.pack(fill="x", padx=14, pady=(8, 10))
    copy_btn = button(lastrow, "Copy", primary=False, size=11, width=54, height=26, state="disabled")
    copy_btn.pack(side="right", anchor="n", padx=(8, 0))
    last = ctk.CTkLabel(lastrow, text="", font=font(11, body=True), anchor="nw", justify="left", wraplength=236, height=32)
    redact_font = ctk.CTkFont(family=font_family("Consolas"), size=11)          # has solid blocks for the black bars
    last.pack(side="left", fill="x", expand=True)

    # ---- HOME: controls card (talk key, mode, microphone)
    def row(parent, top=4, bottom=4):
        r = frame(parent)
        r.pack(fill="x", padx=14, pady=(top, bottom))
        return r

    keyc = card(home)
    keyc.pack(fill="x", pady=(10, 0))
    krow = row(keyc, top=12, bottom=8)
    label(krow, "Talk key", 12).pack(side="left")
    change = button(krow, "Change", size=12, width=74, height=30)
    change.pack(side="right")
    keycap = paint(ctk.CTkLabel(krow, text="", font=font(12, "bold"), height=30, padx=12),
                   fg_color="card2", text_color="text", corner_radius="r_small")
    keycap.pack(side="right", padx=(0, 8))
    keynote = label(keyc, "", 10, color="amber", anchor="w", justify="left", wraplength=290)
    mode_seg, mode_state = segmented(keyc, ["Hold to talk", "Tap to start / stop"], lambda k: on_mode(k),
                                     "Hold to talk" if settings["mode"] == "hold" else "Tap to start / stop", height=28)
    mode_seg.pack(fill="x", padx=14, pady=(0, 8))
    mrow = row(keyc, top=2, bottom=12)
    label(mrow, "Mic", 12).pack(side="left")
    mic_menu = option_menu(mrow, ["Default microphone"], 210, lambda v: on_mic(v))
    mic_menu.pack(side="right")

    # ---- SETTINGS
    gen = card(setp)
    gen.pack(fill="x")
    r = row(gen, top=12, bottom=4)
    label(r, "Theme", 12).pack(side="left")
    style_menu = option_menu(r, STYLE_ORDER, 196, lambda v: apply_theme(v))
    style_menu.set(settings["style"])
    style_menu.pack(side="right")
    r = row(gen, top=4, bottom=4)
    label(r, "Color", 12).pack(side="left")
    color_name = label(r, "", 11, color="muted")
    color_name.pack(side="left", padx=(6, 0))
    swatch_row = frame(r)
    swatch_row.pack(side="right")
    swatches = {}
    divider(gen, padx=14, pady=(2, 2))
    r = row(gen)
    label(r, "Speed", 12).pack(side="left")
    speed_seg, speed_state = segmented(r, ["Accurate", "Fast"], lambda k: on_speed(k),
                                       "Fast" if settings.get("speed") == "fast" else "Accurate", width=170, height=28)
    speed_seg.pack(side="right")
    sounds_sw = switch(row(gen), "Sounds", settings.get("sounds", True), lambda: on_sounds())
    startup_sw = None
    if IS_WIN:
        startup_sw = switch(row(gen), "Start with Windows", startup_enabled(), lambda: on_startup_switch())
    tray_sw = switch(row(gen, bottom=12), "Keep running when closed" if IS_MAC else "Keep in tray when closed",
                     settings.get("close_to_tray", True), lambda: on_tray_switch())

    gpu_box = card(setp)        # only shown when an NVIDIA card is found but not yet in use
    grow = row(gpu_box, top=10, bottom=10)
    gtexts = frame(grow)
    gtexts.pack(side="left", fill="x", expand=True)
    label(gtexts, "GPU boost", 12, "bold", anchor="w", height=18).pack(fill="x")
    GPU_IDLE_NOTE = "Faster, more accurate · 1.2 GB"
    gpu_note = label(gtexts, GPU_IDLE_NOTE, 11, color="muted", anchor="w", height=16, static=False)
    gpu_note.pack(fill="x")
    gpu_btn = paint(ctk.CTkButton(grow, text="", width=76, height=30, font=font(12, "bold")),
                    fg_color="green", hover_color="green", text_color="bg", corner_radius="r_small")
    say(gpu_btn, "Turn on")
    gpu_btn.pack(side="right")
    gpu_bar = paint(ctk.CTkProgressBar(gpu_box, height=5), fg_color="card2", progress_color="green",
                    corner_radius="r_bar")
    gpu_bar.set(0)

    # ---- HELP (built when shown, so it always matches your key and theme)
    help_scroll = ctk.CTkScrollableFrame(helpp, corner_radius=0)
    paint(help_scroll, fg_color="bg", scrollbar_button_color="card2", scrollbar_button_hover_color="line")
    help_scroll.pack(fill="both", expand=True)

    toast = paint(ctk.CTkLabel(root, text="", font=font(12), height=34, padx=14),
                  fg_color="toast", text_color="toast_text", corner_radius="r_btn")

    # tabs go last in the header so the pages exist when the first one is shown
    tabs, tab_state = segmented(body, ["Home", "Settings", "Help"], lambda k: show_tab(k), "Home", height=30)
    tabs.pack(fill="x", pady=(10, 0))
    pages.pack(fill="both", expand=True, pady=(10, 0))

    # ============================================================ state
    ui = {"state": None, "status_fn": None, "pulse": 0.0, "toast_id": None, "gpu_cancel": False,
          "downloading": False, "errors": {}, "loading_text": "Starting up...", "loading_frac": None,
          "last_text": None, "reveal": False, "tab": "Home", "engine": ("Loading...", "muted"),
          "startup": startup_enabled(), "title_final": "", "type_job": None, "blink": None}
    tray = {"icon": None, "imgs": {}, "cur": None, "tip": None}
    PILL = {"loading": ("pill_loading", "gray"), "ready": ("pill_ready", "green"),
            "listening": ("pill_listening", "red"), "working": ("pill_working", "amber"),
            "capture": ("pill_capture", "blue"), "error": ("pill_error", "red"), "paused": ("pill_paused", "gray"),
            "setup": ("pill_setup", "amber")}

    def hk_name():
        return hotkey_label(settings["hotkey"])

    def idle_hint():
        return W("hint_hold" if settings["mode"] == "hold" else "hint_tap", key=hk_name())

    def show_bar(spec, color_key="accent"):
        """spec: False = hidden (keeps its space so nothing jumps), None = busy, float = progress."""
        if spec is False:
            bar.stop()
            bar.configure(mode="determinate", fg_color=P["card"], progress_color=P["card"])
            bar.set(0)
            return
        bar.configure(fg_color=P["card2"], progress_color=P[color_key])
        if spec is None:
            if bar.cget("mode") != "indeterminate":
                bar.configure(mode="indeterminate")
                bar.start()
        else:
            if bar.cget("mode") != "determinate":
                bar.stop()
                bar.configure(mode="determinate")
            bar.set(spec)

    def set_title(text):
        if ui["type_job"]:
            root.after_cancel(ui["type_job"])
            ui["type_job"] = None
        old, ui["title_final"] = ui["title_final"], text
        ui["blink"] = None
        if P["typeout"] and text != old:          # terminal themes type their status out
            def step(i=1):
                title.configure(text=text[:i] + ("_" if i < len(text) else ""))
                ui["type_job"] = root.after(18, step, i + 1) if i < len(text) else None
            step()
        else:
            title.configure(text=text)

    def show(fn):
        """Show a status, remembering how, so a theme change can redraw it in the new wording."""
        ui["status_fn"] = fn
        fn()

    def set_status(state, head_text, sub_text, color, bar_spec=False, action_spec=None):
        ui["state"] = state
        set_title(head_text)
        sub.configure(text=sub_text, wraplength=170 if action_spec else 250)
        dot.configure(fg_color=P[color])
        status.configure(border_color=P[color] if state in ("listening", "capture", "error", "setup") else P["line"])
        show_bar(bar_spec, "red" if state == "listening" else "accent")
        if action_spec:
            action.configure(text=fmt(action_spec[0]), command=action_spec[1])
            if not action.winfo_ismapped():
                action.pack(side="right", anchor="n", padx=(8, 0), pady=(2, 0), before=stexts)
        elif action.winfo_ismapped():
            action.pack_forget()
        pkey, pcolor = PILL.get(state, ("pill_ready", "gray"))
        ptext = W(pkey)
        pill_text.configure(text=ptext)
        pill_dot.configure(fg_color=P[pcolor])
        tray_show_state(state, ptext)

    def settle(note=None):
        """Show whichever resting state is true right now."""
        if ui["state"] == "capture":
            return
        errs = ui["errors"]
        if "trust" in errs:
            show(lambda: set_status("setup", W("needs_access"), errs["trust"], "amber",
                                    action_spec=("Open", lambda: mac_open(MAC_ACCESSIBILITY_URL))))
        elif "micperm" in errs:
            show(lambda: set_status("error", W("cant_hear"), errs["micperm"], "red",
                                    action_spec=("Open", lambda: mac_open(MAC_MIC_URL))))
        elif "mic" in errs:
            show(lambda: set_status("error", W("no_mic"), errs.get("mic", ""), "red", action_spec=("Retry", on_retry)))
        elif "model" in errs:
            show(lambda: set_status("error", W("cant_start"), errs.get("model", ""), "red",
                                    action_spec=("Retry", on_retry)))
        elif "hook" in errs:
            show(lambda: set_status("error", W("key_unavail"), errs.get("hook", ""), "red"))
        elif engine.model is None:
            show(lambda: set_status("loading", W("loading"), ui["loading_text"], "gray", bar_spec=ui["loading_frac"]))
        elif engine.paused:
            show(lambda: set_status("paused", W("paused"), W("sub_paused", key=hk_name()), "gray",
                                    action_spec=("Resume", lambda: set_paused(False))))
        else:
            show(lambda: set_status("ready", W("ready"),
                                    f"{note.rstrip('.')}  ·  {idle_hint()}" if note else idle_hint(), "green"))

    def refresh_key():
        keycap.configure(text=fmt(hk_name()))
        hk = settings["hotkey"]
        if hk["kind"] == "key" and key_types_text(hk["vk"]):
            keynote.configure(text=fmt("Heads up: this key won't type anywhere else while the app is running."))
            keynote.pack(fill="x", padx=14, pady=(0, 6), before=mode_seg)
        else:
            keynote.pack_forget()
        tray_menu_refresh()

    def show_toast(text, ms=2600):
        toast.configure(text=fmt(text))
        toast.place(relx=0.5, rely=1.0, y=-12, anchor="s")
        toast.lift()
        if ui["toast_id"]:
            root.after_cancel(ui["toast_id"])
        ui["toast_id"] = root.after(ms, toast.place_forget)

    def refresh_last():
        text = ui["last_text"]
        if not text:
            last.configure(text=W("last_empty"), text_color=P["faint"], font=font(11, body=True))
            return
        hidden = P["redact"] and not ui["reveal"]                    # Top Secret: hover to read
        f = redact_font if hidden else font(11, body=True)
        look = (lambda x: re.sub(r"\S", "\u2588", x)) if hidden else (lambda x: x)
        shown = text
        while len(shown) > 8 and f.measure(look(shown) + "...\u201c\u201d") > 236 * 1.85:   # fits in two lines
            shown = shown[:-4].rstrip()
        if shown != text:
            shown = shown.rstrip(" ,.;:") + "..."
        last.configure(text=f"\u201c{look(shown)}\u201d", text_color=P["muted"], font=f)

    def show_last(text):
        ui["last_text"] = text
        copy_btn.configure(state="normal")
        refresh_last()

    last.bind("<Enter>", lambda e: (ui.__setitem__("reveal", True), refresh_last()) if P["redact"] else None)
    last.bind("<Leave>", lambda e: (ui.__setitem__("reveal", False), refresh_last()) if P["redact"] else None)

    def show_engine(text, color):
        ui["engine"] = (text, color)
        if ui["tab"] == "Help":
            build_help()

    # ============================================================ themes
    def refresh_swatches():
        for name, b in swatches.items():
            b.configure(border_color=P["text"] if name == settings["color"] else P["line"],
                        corner_radius=11 if P["r_btn"] >= 4 else 0)
        color_name.configure(text=fmt(settings["color"]))

    def build_swatches():
        for w in swatch_row.winfo_children():
            w.destroy()
        swatches.clear()
        for name, hexv in STYLES[settings["style"]]["colors"].items():
            b = ctk.CTkButton(swatch_row, text="", width=22, height=22, border_width=2, fg_color=hexv,
                              hover_color=hexv, command=lambda n=name: apply_theme(settings["style"], n))
            b.pack(side="left", padx=(5, 0))
            b.bind("<Enter>", lambda e, n=name: color_name.configure(text=fmt(n)))
            b.bind("<Leave>", lambda e: color_name.configure(text=fmt(settings["color"])))
            swatches[name] = b
        refresh_swatches()

    def apply_theme(style, color=None):
        if style not in STYLES:
            return
        if color is None:
            color = settings.get("theme_colors", {}).get(style)
        new = build_palette(style, color)
        if style == settings["style"] and new["color"] == settings["color"]:
            return
        settings["style"], settings["color"] = style, new["color"]
        settings.setdefault("theme_colors", {})[style] = new["color"]
        save_settings(settings)
        old_mode = P["mode"]
        P.clear()
        P.update(new)
        if P["mode"] != old_mode:
            ctk.set_appearance_mode(P["mode"])
        if settings.get("sounds", True):
            engine.chime("done")              # a taste of the theme's sounds
        for key, f in fonts.items():
            f.configure(**font_spec(*key))
        alive = []
        for w, opts in themed:
            try:
                if w.winfo_exists():
                    w.configure(**{k: P.get(v, v) for k, v in opts.items()})
                    alive.append((w, opts))
            except Exception:
                pass
        themed[:] = alive
        live = []
        for w, text in texts:
            try:
                if w.winfo_exists():
                    w.configure(text=fmt(text))
                    live.append((w, text))
            except Exception:
                pass
        texts[:] = live
        refresh_segs()
        if engine.capturing:
            change.configure(text=fmt("Cancel"), fg_color=P["card2"], hover_color=P["line"], text_color=P["text"])
        style_menu.set(style)
        build_swatches()
        refresh_key()
        refresh_last()
        if ui["status_fn"]:
            ui["status_fn"]()
        tray_retint()
        if ui["tab"] == "Help":
            build_help()

    # ============================================================ tabs + help
    def show_tab(name):
        ui["tab"] = name
        tab_state["key"] = name
        for n, page in (("Home", home), ("Settings", setp), ("Help", helpp)):
            if n == name:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()
        if tabs.get() != fmt(name):
            tabs.set(fmt(name))
        style_seg(tabs)
        if name == "Help":
            build_help()

    def build_help():
        for child in help_scroll.winfo_children():
            child.destroy()
        themed[:] = [(w, o) for w, o in themed if w.winfo_exists()]
        texts[:] = [(w, t) for w, t in texts if w.winfo_exists()]
        page = help_scroll
        key = hk_name()
        hold = settings["mode"] == "hold"
        WRAP = 236

        about = card(page)
        about.pack(fill="x", padx=2, pady=(2, 0))
        ar = frame(about)
        ar.pack(fill="x", padx=14, pady=(12, 2))
        label(ar, f"{APP} {VERSION}", 13, "bold", title=True).pack(side="left")
        etext, ecolor = ui["engine"]
        label(ar, etext, 11, "bold", ecolor).pack(side="right")
        label(about, "Powered by a genuine retro encabulator.", 11, color="faint", anchor="w").pack(fill="x", padx=14)
        br = frame(about)
        br.pack(fill="x", padx=14, pady=(6, 12))
        button(br, "What's new", primary=False, size=11, width=86, height=26,
               command=lambda: open_path(os.path.join(os.path.dirname(APP_DIR), "CHANGELOG.txt"))).pack(side="left")
        button(br, "Open logs", primary=False, size=11, width=80, height=26,
               command=lambda: open_path(DATA_DIR)).pack(side="left", padx=(6, 0))
        button(br, "Licenses", primary=False, size=11, width=72, height=26,
               command=lambda: open_path(os.path.join(os.path.dirname(APP_DIR), "THIRD-PARTY-NOTICES.txt"))
               ).pack(side="left", padx=(6, 0))

        def heading(text, top=18):
            label(page, text.upper(), 11, "bold", "faint", anchor="w").pack(fill="x", padx=2, pady=(top, 8))

        heading("The basics", top=14)
        steps = [
            ("Click where you want the words",
             "A chat box, an email, a doc, an Excel cell, a search bar: anywhere you could type."),
            (f"{'Hold' if hold else 'Tap'} {key} and talk",
             "Speak normally. Punctuation and capital letters are added for you."
             if hold else "Speak normally, then tap it again when you're done."),
            ("Let go" if hold else f"Tap {key} again",
             "Your words are pasted right where you clicked, and stay on your clipboard too."),
        ]
        for i, (t, d) in enumerate(steps, 1):
            c = card(page)
            c.pack(fill="x", padx=2, pady=(0, 8))
            rr = frame(c)
            rr.pack(fill="x", padx=12, pady=10)
            paint(ctk.CTkLabel(rr, text=str(i), width=24, height=24, font=font(12, "bold")),
                  fg_color="accent", text_color="on_accent", corner_radius="r_num").pack(side="left", anchor="n")
            tx = frame(rr)
            tx.pack(side="left", fill="x", expand=True, padx=(10, 0))
            label(tx, t, 12, "bold", anchor="w", justify="left", wraplength=WRAP - 34, height=18).pack(fill="x")
            label(tx, d, 11, color="muted", anchor="w", justify="left", wraplength=WRAP - 34,
                  height=15, static=False).pack(fill="x", pady=(2, 0))

        def tips(heading_text, items):
            heading(heading_text)
            c = card(page)
            c.pack(fill="x", padx=2)
            for i, (t, d) in enumerate(items):
                if i:
                    divider(c, padx=12)
                rr = frame(c)
                rr.pack(fill="x", padx=12, pady=8)
                label(rr, t, 12, "bold", anchor="w", justify="left", wraplength=WRAP, height=18).pack(fill="x")
                label(rr, d, 11, color="muted", anchor="w", justify="left", wraplength=WRAP,
                      height=15, static=False).pack(fill="x", pady=(2, 0))

        mac_tips = [
            ("It stays in your Dock",
             "Closing the window keeps it running. Click its Dock icon to open the window again. "
             "Quit with Cmd+Q, or right-click the Dock icon > Quit."),
            ("Open it when you log in",
             "Right-click the Dock icon > Options > Open at Login."),
            ("It's on your clipboard too",
             "Every dictation is pasted where you're typing and also stays on your clipboard, so Cmd+V pastes "
             "it again anywhere. The Copy button copies your last one."),
            ("When this window is in front",
             "There's no text box to type into, so your words are only copied. Click where you want them and "
             "press Cmd+V."),
            ("Changed your mind?", "Press Esc while recording to cancel."),
            ("Long messages", "Switch to \"Tap to start / stop\" so you don't have to hold the key."),
            ("Pick any talk key",
             "Click Change, then press a key or a mouse side button. Right Option is the default. A letter "
             "or F-key you pick is reserved for dictation while the app runs."),
            ("Make it yours",
             f"Settings has {len(STYLES)} themes, each with its own font, sounds and wording, and most come "
             "in several colours. Try Atomic Terminal in amber."),
            ("Older Mac?",
             "Settings > Speed > Fast uses a smaller speech model: about 3x quicker, a little less accurate. "
             "Accurate is the default."),
        ]
        mac_trouble = [
            ("Nothing gets pasted",
             "System Settings > Privacy & Security > Accessibility: switch on Turbo Yapulator. If it's already "
             "on, switch it off and on again, then quit and reopen the app."),
            ("It doesn't hear me",
             "System Settings > Privacy & Security > Microphone: switch on Turbo Yapulator. Then pick your mic "
             "on the Home tab. The bar there should move while you talk."),
            ("The talk key does nothing",
             "Also switch it on under Privacy & Security > Input Monitoring, then quit and reopen the app."),
            ("Still stuck?", "Open logs (top of this page) and send turbo-yapulator.log to whoever is helping you."),
        ]
        tips("Good to know", mac_tips if IS_MAC else [
            ("It lives in your system tray",
             "That's the little icons by the clock. Closing the window keeps it running there. Click the "
             "icon to open the window, right-click it to pause, restart or quit. It turns red while listening."),
            ("Can't see the tray icon?",
             "On Windows 11 click the ^ arrow by the clock, then drag the icon onto the taskbar to keep it in view."),
            ("It's on your clipboard too",
             "Every dictation is pasted where you're typing and also stays on your clipboard, so Ctrl+V pastes "
             "it again anywhere. The Copy button copies your last one."),
            ("When this window is in front",
             "There's no text box to type into, so your words are only copied. Click where you want them and "
             "press Ctrl+V."),
            ("Excel", "Click a cell, then talk. Double-click a cell first to add to what's already there."),
            ("Changed your mind?", "Press Esc while recording to cancel."),
            ("Long messages", "Switch to \"Tap to start / stop\" so you don't have to hold the key."),
            ("Pick any talk key",
             "Click Change, then press a key or a mouse side button. That key is reserved for dictation "
             "while the app runs. Pause it from the tray icon when you need it back, e.g. for gaming."),
            ("Make it yours",
             f"Settings has {len(STYLES)} themes, each with its own font, sounds and wording, and most come "
             "in several colours. Try Atomic Terminal in amber."),
            ("Slow PC, or no graphics card?",
             "Settings > Speed > Fast uses a smaller speech model: about 3x quicker, a little less accurate. "
             "Accurate is the default."),
            ("NVIDIA graphics card?", "Turn on GPU boost in Settings for faster, more accurate results."),
        ])
        tips("If something's off", mac_trouble if IS_MAC else [
            ("Nothing appeared", "Click into the box first, then talk. Or use the Copy button."),
            ("It doesn't hear me",
             "Pick your mic on the Home tab. The bar there should move while you talk."),
            ("Some apps won't take the text",
             "Apps running as Administrator only accept text from apps that also run as Administrator. "
             "Right-click the app's .exe and choose Run as administrator."),
            ("Acting weird after sleep?",
             "Right-click the tray icon and choose Restart. If the app ever freezes, just open it again: "
             "it will offer to restart the stuck copy."),
            ("Still stuck?", "Open logs (top of this page) and send turbo-yapulator.log to whoever is helping you."),
        ])
        frame(page).pack(pady=6)

    # ============================================================ tray
    def start_tray():
        if not TRAY_ENABLED:
            return
        try:
            import pystray
            from PIL import Image
            imgs = {k: Image.open(os.path.join(APP_DIR, f"tray_{k}.png")).copy()
                    for k in ("listening", "working", "paused")}
            imgs["idle"] = make_tray_image(P["accent"])

            def act(what):
                return lambda icon, item: events.put(("tray", what))

            menu = pystray.Menu(
                pystray.MenuItem(f"Open {APP}", act("show"), default=True),
                pystray.MenuItem(lambda item: f"Talk key: {hk_name()}", act("noop"), enabled=False),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Pause talk key", act("pause"), checked=lambda item: engine.paused),
                pystray.MenuItem("Start with Windows", act("startup"), checked=lambda item: ui["startup"]),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(f"Restart {APP}", act("restart")),
                pystray.MenuItem(f"Quit {APP}", act("quit")),
            )
            icon = pystray.Icon("TurboYapulator", imgs["idle"], f"{APP} - Starting", menu)
            tray.update(icon=icon, imgs=imgs, cur="idle")
            threading.Thread(target=icon.run, daemon=True).start()
        except Exception as e:
            log(f"tray unavailable: {e}")
            tray["icon"] = None

    def tray_retint():
        if tray["icon"] is None:
            return
        try:
            tray["imgs"]["idle"] = make_tray_image(P["accent"])
            if tray["cur"] == "idle":
                tray["icon"].icon = tray["imgs"]["idle"]
        except Exception as e:
            log(f"tray retint failed: {e}")

    def tray_show_state(state, ptext):
        icon = tray["icon"]
        if icon is None:
            return
        key = {"listening": "listening", "working": "working", "paused": "paused"}.get(state, "idle")
        tip = f"{APP} - {ptext.title() if P['upper'] else ptext}" if ptext else APP
        try:
            if tray["cur"] != key:
                icon.icon = tray["imgs"][key]
                tray["cur"] = key
            if tray["tip"] != tip:
                icon.title = tip
                tray["tip"] = tip
        except Exception as e:
            log(f"tray update failed: {e}")

    def tray_menu_refresh():
        if tray["icon"] is not None:
            try:
                tray["icon"].update_menu()
            except Exception as e:
                log(f"tray menu refresh failed: {e}")

    def fix_window():
        """Undo whatever sleep or a monitor change did: right scaling, right size, on screen, opaque."""
        try:
            dpi.rescale_now(root)
            root.geometry(WIN_SIZE)
            root.attributes("-alpha", 1)
            if IS_WIN and not _U32.MonitorFromWindow(int(root.wm_frame(), 16), 0):   # off every monitor
                root.geometry("+120+120")
        except Exception as e:
            log(f"fix window: {e}")
    root._after_rescale = lambda: root.geometry(WIN_SIZE)

    def show_window():
        fix_window()
        root.deiconify()
        root.lift()
        root.attributes("-topmost", True)
        root.after(250, lambda: root.attributes("-topmost", False))
        root.focus_force()

    def hide_window():
        if IS_MAC:
            root.withdraw()                      # it stays in the Dock; clicking the icon brings it back
            return
        if tray["icon"] is None:
            root.iconify()
            return
        root.withdraw()
        if not settings.get("tray_tip_shown"):
            settings["tray_tip_shown"] = True
            save_settings(settings)
            try:
                hint = W("hint_hold" if settings["mode"] == "hold" else "hint_tap", key=hk_name())
                tray["icon"].notify(f"Still running down here. {hint}. Right-click this icon to pause or quit.", APP)
            except Exception:
                pass

    def restart_app():
        log("restarting on request")
        if IS_MAC and mac_bundle():
            # Relaunch through macOS (not as our child), so its permissions stay attached to the app.
            try:
                engine.stop_hooks()
                engine.close_mic()
                import subprocess
                subprocess.Popen(["/bin/sh", "-c", 'sleep 1; /usr/bin/open "$0"', mac_bundle()],
                                 start_new_session=True, close_fds=True)
            except Exception as e:
                log(f"restart failed: {e}")
            os._exit(0)
        try:
            engine.stop_hooks()
            engine.close_mic()
            if tray["icon"] is not None:
                tray["icon"].stop()
        except Exception:
            pass
        release_single_instance()
        try:
            import subprocess
            subprocess.Popen(restart_command(sys.executable, __file__), close_fds=True,
                             creationflags=0x00000008 | 0x00000200 if IS_WIN else 0)
        except Exception as e:
            log(f"restart failed: {e}")
        os._exit(0)

    def quit_app():
        try:
            engine.stop_hooks()
            engine.close_mic()
        except Exception:
            pass
        try:
            if tray["icon"] is not None:
                tray["icon"].stop()
        except Exception:
            pass
        root.destroy()

    def on_close():
        if settings.get("close_to_tray", True) and (tray["icon"] is not None or IS_MAC):
            hide_window()
        else:
            quit_app()
    root.protocol("WM_DELETE_WINDOW", on_close)
    if IS_MAC:
        try:
            root.createcommand("::tk::mac::ReopenApplicationEvent", show_window)   # Dock icon clicked
            root.createcommand("::tk::mac::Quit", quit_app)                       # Cmd+Q, Dock > Quit
        except Exception as e:
            log(f"mac app events: {e}")

    # ============================================================ actions
    def end_capture_ui():
        change.configure(text=fmt("Change"), fg_color=P["accent"], hover_color=P["accent_hover"],
                         text_color=P["on_accent"])
        ui["state"] = None
        settle()

    def on_change():
        if IS_MAC and not (engine.kb_listener is not None and engine.kb_listener.is_alive()):
            # Picking a key needs the same Accessibility permission as using it.
            show_toast("Allow Accessibility first, then pick your key")
            settle()
            return
        if engine.capturing:
            engine.end_capture()
            end_capture_ui()
            return
        engine.begin_capture()
        change.configure(text=fmt("Cancel"), fg_color=P["card2"], hover_color=P["line"], text_color=P["text"])
        show(lambda: set_status("capture", W("capture"), W("sub_capture"), "blue"))
    change.configure(command=on_change)

    def on_mode(key):
        settings["mode"] = "hold" if key.startswith("Hold") else "toggle"
        save_settings(settings)
        if ui["state"] in ("ready", "paused"):
            settle()

    def set_paused(paused):
        engine.set_paused(paused)
        tray_menu_refresh()
        ui["state"] = None if ui["state"] != "capture" else "capture"
        settle()
        show_toast(f"Paused. {hk_name()} works normally." if paused else "Back on. Ready when you are.")

    def on_speed(key):
        speed = "fast" if key == "Fast" else "accurate"
        if speed == settings.get("speed", "accurate"):
            return
        settings["speed"] = speed
        save_settings(settings)
        if (settings.get("model") or "auto") != "auto":
            show_toast("Your settings file picks a model, so Speed is ignored")
            return
        show_toast("Switching to the faster model..." if speed == "fast" else "Switching to the accurate model...")
        engine.load_model_async()

    def on_sounds():
        settings["sounds"] = bool(sounds_sw.get())
        save_settings(settings)
        if settings["sounds"]:
            engine.chime("done")            # a taste of this theme's sounds

    def apply_startup(enabled):
        try:
            set_startup(enabled)
        except Exception as e:
            log(f"startup toggle failed: {e}")
        ui["startup"] = startup_enabled()
        if startup_sw is not None:
            startup_sw.select() if ui["startup"] else startup_sw.deselect()
        tray_menu_refresh()

    def on_startup_switch():
        apply_startup(bool(startup_sw.get()))

    def on_tray_switch():
        settings["close_to_tray"] = bool(tray_sw.get())
        save_settings(settings)

    def refresh_mics():
        try:
            names = Engine.list_mics()
        except Exception:
            names = []
        mic_menu.configure(values=["Default microphone"] + names)
        mic_menu.set(settings["mic"] if settings.get("mic") in names else "Default microphone")

    def on_mic(value):
        settings["mic"] = None if value == "Default microphone" else value
        save_settings(settings)
        if engine.open_mic():
            show_toast(f"Using {value}")
        refresh_mics()

    def on_retry():
        if "mic" in ui["errors"]:
            engine.open_mic()
            refresh_mics()
        if "model" in ui["errors"]:
            ui["errors"].pop("model", None)
            engine.load_model_async()
        settle()

    def on_copy():
        if not ui.get("last_text"):
            return
        try:
            copy_text(ui["last_text"])
        except Exception as e:
            log(f"copy failed: {e}")
            show_toast("Couldn't copy, try again")
            return
        copy_btn.configure(text=fmt("Copied"), fg_color=P["good_bg"], text_color=P["green"])
        root.after(1500, lambda: copy_btn.configure(text=fmt("Copy"), fg_color=P["card2"], text_color=P["text"]))
        show_toast(f"Copied. Paste it anywhere with {PASTE_KEYS}")
    copy_btn.configure(command=on_copy)

    def open_path(path):
        try:
            mac_open(path) if IS_MAC else os.startfile(path)
        except Exception as e:
            log(f"open failed {path}: {e}")
            show_toast("Couldn't open that")

    def on_gpu():
        if ui["downloading"]:
            ui["gpu_cancel"] = True
            gpu_btn.configure(state="disabled", text="...")
            return
        ui["downloading"], ui["gpu_cancel"] = True, False
        gpu_btn.configure(text=fmt("Cancel"), fg_color=P["card2"], hover_color=P["line"], text_color=P["text"])
        gpu_bar.set(0)
        grow.pack_configure(pady=(10, 2))          # make room for the progress bar inside the window
        gpu_bar.pack(fill="x", padx=14, pady=(0, 10))
        gpu_note.configure(text="Starting download...")

        def work():
            try:
                download_gpu_libs(lambda f, d, t: events.put(("gpu_progress", f, d, t)),
                                  lambda: ui["gpu_cancel"])
                events.put(("gpu_done", None))
            except Exception as e:
                log("gpu download failed:\n" + traceback.format_exc())
                events.put(("gpu_done", str(e) or type(e).__name__))
        threading.Thread(target=work, daemon=True).start()
    gpu_btn.configure(command=on_gpu)

    # ============================================================ engine + tray events
    def handle(ev):
        name, args = ev[0], ev[1:]
        busy = ui["state"] == "capture"
        if name == "model_loading":
            ui["errors"].pop("model", None)
            ui["loading_text"], ui["loading_frac"] = "Starting up...", None
            if not busy:
                settle()
        elif name == "loading":
            ui["loading_text"], ui["loading_frac"] = args
            if not busy and engine.model is None and not ui["errors"]:
                settle()
        elif name == "mic_ok":
            ui["errors"].pop("mic", None)
            if not busy and ui["state"] in (None, "error"):
                settle()
        elif name == "error":
            kind, msg = args
            ui["errors"][kind] = msg
            if not busy:
                settle()
        elif name == "gpu_info":
            has_gpu, using = args
            if has_gpu and not using and not ui["downloading"]:
                if not gpu_box.winfo_ismapped():
                    gpu_box.pack(fill="x", pady=(8, 0))
            elif not ui["downloading"] and gpu_box.winfo_ismapped():
                gpu_box.pack_forget()
        elif name == "ready":
            device, model_name = args
            show_engine(("GPU" if device == "cuda" else "CPU") + "  ·  " + model_name,
                        "green" if device == "cuda" else "muted")
            if not busy:
                settle()
        elif name == "listening":
            ui["errors"].pop("micperm", None)
            show(lambda: set_status(
                "listening", W("listening"),
                W("sub_listen_hold" if settings["mode"] == "hold" else "sub_listen_tap", key=hk_name()),
                "red", bar_spec=0.0))
        elif name == "working":
            if not busy:
                babble = random.choice(P["babble"]) if P["babble"] else None
                show(lambda: set_status("working", W("working"), fmt(babble) if babble else W("sub_working"),
                                        "amber", bar_spec=None))
        elif name == "typed":
            text, secs, app_name = args
            show_last(text)
            if not busy:
                note = W("pasted", app=app_name) if app_name else W("done_in", secs=f"{secs:.1f}")
                if P["hiscore"]:
                    best = settings.get("best_secs")
                    if best is None or secs < best:
                        settings["best_secs"] = round(secs, 2)
                        save_settings(settings)
                        note = fmt(f"New hi-score! {secs:.1f}s")
                    else:
                        note = f"{note}  ·  {fmt('Hi')} {best:.1f}s"
                settle(note)
        elif name == "kept":
            text, secs = args
            show_last(text)
            if not busy:
                show(lambda: set_status("ready", W("copied"), W("sub_copied"), "green"))
        elif name == "ready_again":
            if not busy:
                settle(fmt(args[0]))
        elif name == "toast":
            show_toast(args[0])
        elif name == "slow_pc":
            if not settings.get("speed_tip_shown") and settings.get("speed") != "fast":
                settings["speed_tip_shown"] = True
                save_settings(settings)
                show_toast(f"Slow {'Mac' if IS_MAC else 'PC'}? Try Settings > Speed > Fast", ms=8000)
                if root.state() != "normal" and tray["icon"] is not None:
                    try:
                        tray["icon"].notify("Writing is taking a while on this PC. Settings > Speed > Fast "
                                            "uses a smaller model that's about 3x quicker.", APP)
                    except Exception:
                        pass
        elif name == "capture_done":
            hk = args[0]
            engine.end_capture(hk)
            refresh_key()
            end_capture_ui()
            if hk:
                show_toast(f"Talk key set to {hk['name']}")
        elif name == "gpu_progress":
            frac, done, total = args
            gpu_bar.set(frac)
            gpu_note.configure(text=f"Downloading · {done / 1e6:,.0f} of {total / 1e6:,.0f} MB")
        elif name == "gpu_done":
            err = args[0]
            ui["downloading"] = False
            gpu_bar.pack_forget()
            grow.pack_configure(pady=(10, 10))
            gpu_btn.configure(text=fmt("Turn on"), state="normal", fg_color=P["green"], hover_color=P["green"],
                              text_color=P["bg"])
            if err:
                gpu_note.configure(text="Download cancelled" if err == "cancelled" else "Download failed. Try again?")
            else:
                gpu_box.pack_forget()
                show_toast("GPU boost is on. Loading the faster model...")
                engine.force_cpu = False
                engine.load_model_async()
        elif name == "hook_ok":
            ui["errors"].pop("trust", None)
            ui["errors"].pop("hook", None)
            if not busy:
                settle()
        elif name == "mic_blocked":
            ui["errors"]["micperm"] = "Click Open, then switch on Turbo Yapulator."
            if not busy:
                settle()
        elif name == "mic_allowed":
            if ui["errors"].pop("micperm", None) is not None and not busy:
                settle()
        elif name == "woke":
            if root.state() == "normal":
                fix_window()
            tray_menu_refresh()
            if not busy:
                settle()
        elif name == "tray":
            what = args[0]
            if what == "show":
                show_window()
                if IS_WIN and SHOW_ACK:
                    _K32.SetEvent(SHOW_ACK)        # tell the copy that just launched we're alive
            elif what == "restart":
                restart_app()
            elif what == "pause":
                set_paused(not engine.paused)
            elif what == "startup":
                apply_startup(not ui["startup"])
            elif what == "quit":
                quit_app()

    def pump():
        try:
            while True:
                handle(events.get_nowait())
        except queue.Empty:
            pass
        except Exception:
            log("event error:\n" + traceback.format_exc())
        try:
            visible = root.state() == "normal"
        except Exception:
            return                              # the window is closing
        if visible and ui["state"] == "listening":          # breathing dot + live mic level
            ui["pulse"] += 0.22
            k = (math.sin(ui["pulse"]) + 1) / 2
            lo, hi = _rgb(P["red_dim"]), _rgb(P["red"])
            dot.configure(fg_color=_hex([a + (b - a) * k for a, b in zip(lo, hi)]))
            bar.set(min(1.0, (engine.level * 4) ** 0.6))
        if visible and P["cursor"] and not ui["type_job"]:   # blinking terminal cursor
            on = int(time.monotonic() * 1.9) % 2 == 0
            if on != ui["blink"]:
                ui["blink"] = on
                title.configure(text=ui["title_final"] + ("_" if on else " "))
        try:
            root.after(40 if visible else 200, pump)    # hidden in the tray: 5 checks a second is plenty
        except Exception:
            pass

    def report(exc, val, tb):
        log("UI error:\n" + "".join(traceback.format_exception(exc, val, tb)))
    root.report_callback_exception = report

    if IS_WIN and SHOW_EVENT:
        def wait_for_show_requests():          # someone double-clicked the .exe again
            while True:
                if _K32.WaitForSingleObject(SHOW_EVENT, 0xFFFFFFFF) == 0:
                    events.put(("tray", "show"))
        threading.Thread(target=wait_for_show_requests, daemon=True).start()

    # ============================================================ go
    build_swatches()
    refresh_last()
    show_tab("Home")
    refresh_key()
    settle()
    if engine.open_mic():
        refresh_mics()
    try:
        engine.start_hooks()
    except Exception as e:
        log(f"hotkey hook failed: {e}")
        ui["errors"]["hook"] = "Couldn't listen for your talk key. Try restarting the app."
    engine.load_model_async()
    start_tray()
    root.after(40, pump)
    if start_hidden:
        if tray["icon"] is not None:
            root.withdraw()
        else:
            root.after(400, root.iconify)
    elif not settings.get("seen_help"):
        settings["seen_help"] = True
        save_settings(settings)
        show_tab("Help")
    root.mainloop()
    os._exit(0)     # don't wait on background threads (downloads, hooks, tray)


# ================================================================ entry
SHOW_EVENT = None
SHOW_ACK = None
_NAMES = {"mutex": "Local\\VoiceTyper.SingleInstance", "show": "Local\\VoiceTyper.Show",
          "ack": "Local\\TurboYapulator.ShowAck"}


def release_single_instance():
    for h in (getattr(single_instance, "mutex", None), SHOW_EVENT, SHOW_ACK):
        if h:
            try:
                _K32.CloseHandle(h)
            except Exception:
                pass
    single_instance.mutex = None


def _other_copies():
    """PIDs of other running copies of this app (any version), found by their .exe name."""
    pids = (wintypes.DWORD * 4096)()
    used = wintypes.DWORD()
    if not _K32.K32EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(used)):
        return []
    found = []
    for pid in pids[:used.value // ctypes.sizeof(wintypes.DWORD)]:
        if pid in (0, os.getpid()):
            continue
        h = _K32.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            continue
        try:
            path = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if _K32.QueryFullProcessImageNameW(h, 0, path, ctypes.byref(size)) and is_our_exe(path.value):
                found.append(pid)
        finally:
            _K32.CloseHandle(h)
    return found


def _terminate_stuck_copy():
    """End other running copies of this app (and only this app)."""
    ended = False
    for pid in _other_copies():
        h = _K32.OpenProcess(0x0001 | 0x00100000, False, pid)   # PROCESS_TERMINATE | SYNCHRONIZE
        if not h:
            continue
        try:
            log(f"ending stuck copy (pid {pid})")
            _K32.TerminateProcess(h, 1)
            _K32.WaitForSingleObject(h, 5000)
            ended = True
        finally:
            _K32.CloseHandle(h)
    return ended


def single_instance():
    """Only one copy runs. Opening the app again brings the running copy into view (even from the
    tray). If that copy doesn't answer within a few seconds it's stuck, so offer to restart it.
    The mutex/show names still say VoiceTyper so the old build and this one never run side by side."""
    global SHOW_EVENT, SHOW_ACK
    if not IS_WIN:
        return True
    for attempt in (1, 2):
        single_instance.mutex = _K32.CreateMutexW(None, False, _NAMES["mutex"])
        if ctypes.get_last_error() != 183:      # we are the only copy
            break
        _K32.CloseHandle(single_instance.mutex)
        single_instance.mutex = None
        ack = _K32.CreateEventW(None, False, False, _NAMES["ack"])
        ev = _K32.OpenEventW(0x0002, False, _NAMES["show"])      # EVENT_MODIFY_STATE
        if ev:
            _K32.SetEvent(ev)
            _K32.CloseHandle(ev)
        answered = bool(ack) and _K32.WaitForSingleObject(ack, 5000) == 0
        if ack:
            _K32.CloseHandle(ack)
        if answered or attempt == 2:
            return False
        choice = _U32.MessageBoxW(None, f"{APP} is already running but isn't answering. It may be stuck, "
                                        "or it may be an older version.\n\nClose it and start this one?",
                                  APP, 0x4 | 0x30 | 0x10000)
        if choice != 6:                          # IDYES
            return False
        if not _terminate_stuck_copy():
            _U32.MessageBoxW(None, f"Couldn't close the stuck copy. Open Task Manager, end "
                                   f"\"{APP}\", then start it again.", APP, 0x30)
            return False
        time.sleep(0.5)
    SHOW_EVENT = _K32.CreateEventW(None, False, False, _NAMES["show"])
    SHOW_ACK = _K32.CreateEventW(None, False, False, _NAMES["ack"])
    return True


def migrate_old_data():
    """Move settings, downloaded models and GPU files over from an earlier name (no re-download)."""
    import shutil
    for env, fallback in (("APPDATA", "~/.config"), ("LOCALAPPDATA", "~/.local/share")):
        base = os.environ.get(env) or os.path.expanduser(fallback)
        new = os.path.join(base, APP)
        for old_name in OLD_APP_NAMES:
            old = os.path.join(base, old_name)
            if not os.path.isdir(old):
                continue
            os.makedirs(new, exist_ok=True)
            for entry in os.listdir(old):
                src, dst = os.path.join(old, entry), os.path.join(new, entry)
                if os.path.exists(dst):
                    continue
                try:
                    shutil.move(src, dst)
                    log(f"moved {src} -> {dst}")
                except Exception as e:
                    log(f"couldn't move {src}: {e}")
            try:
                os.rmdir(old)          # only succeeds once it's empty
            except OSError:
                pass
    if IS_WIN:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as k:
                for old_name in OLD_APP_NAMES:
                    try:
                        winreg.QueryValueEx(k, old_name)
                    except OSError:
                        continue
                    winreg.DeleteValue(k, old_name)
                    set_startup(True)          # keep "Start with Windows" on, pointing at this app
                    log(f"startup entry moved from {old_name}")
        except OSError:
            pass


def main():
    _setup_logging()
    log(f"---- {APP} {VERSION} starting (python {sys.version.split()[0]})")
    if not single_instance():
        return
    try:
        migrate_old_data()
    except Exception as e:
        log(f"migration skipped: {e}")
    if IS_WIN:
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("TurboYapulator.App")
        except Exception:
            pass
    try:
        run_ui("--minimized" in sys.argv)
    except Exception:
        fatal_box(f"{APP} hit a problem and has to close.\n\n{traceback.format_exc()[-1500:]}\n\n"
                  f"Details are in:\n{LOG_FILE}")


if __name__ == "__main__":
    main()
