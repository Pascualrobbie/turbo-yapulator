"""
Turbo Yapulator - push-to-talk dictation into any window (Windows).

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
VERSION = "1.0.1"
VERSION_SHORT = ".".join(VERSION.split(".")[:2])
IS_WIN = os.name == "nt"

if IS_WIN:
    # The bundled runtime folder holds python3.dll and the C++ runtime DLLs that the
    # speech engine needs; make sure every extension module can find them.
    try:
        os.add_dll_directory(sys.base_prefix)
    except (OSError, AttributeError):
        pass

# ----------------------------------------------------------------- paths
def _dir(env, fallback):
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
    "hotkey": {"kind": "key", "vk": 0xA3, "name": "Right Ctrl"},
    "mode": "hold",            # "hold" or "toggle"
    "sounds": True,
    "mic": None,               # None = system default, else device name
    "model": "auto",           # auto | base.en | small.en | medium.en | large-v3-turbo ...
    "language": "en",
    "output": "paste",         # paste | type
    "vocab_hint": "",
    "trailing_space": True,
    "theme": "Midnight",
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
    if vk in (0x20, 0x0D, 0x09, 0x08):
        return True
    if IS_WIN:
        return ctypes.windll.user32.MapVirtualKeyW(vk, 2) != 0   # MAPVK_VK_TO_CHAR
    return False


def hotkey_label(hk):
    return hk.get("name") or "?"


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


# --------------------------------------------------------------- the engine
SAMPLE_RATE = 16000
BLOCK = 1600                 # 0.1 s per audio callback
PREROLL_BLOCKS = 3           # keep 0.3 s from before the key press
MIN_SECONDS = 0.3
HALLUCINATIONS = {"you", "thanks for watching", "thank you for watching",
                  "subtitles by the amaraorg community"}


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
        threading.Thread(target=self._worker, daemon=True).start()

    def emit(self, *ev):
        self.events.put(ev)

    # ---------------- model
    def load_model_async(self):
        threading.Thread(target=self._load_model, daemon=True).start()

    def _load_model(self):
        self.model = None
        self.emit("model_loading")
        try:
            self.emit("loading", "Starting up...", None)
            import numpy as np
            add_gpu_dll_dir()
            from faster_whisper import WhisperModel
            gpu = nvidia_gpu_present()
            use_gpu = gpu and gpu_libs_load()
            self.emit("gpu_info", gpu, use_gpu)
            device = "cuda" if use_gpu else "cpu"
            name = self.s.get("model") or "auto"
            if name == "auto":
                name = "large-v3-turbo" if device == "cuda" else "small.en"
            size_mb = {"large-v3-turbo": 1620, "small.en": 485, "base.en": 145,
                       "medium.en": 1530, "large-v3": 3090}.get(name, 0)

            stop_poll = threading.Event()
            if not self._model_cached(name):
                threading.Thread(target=self._poll_download, args=(size_mb, stop_poll), daemon=True).start()
            else:
                self.emit("loading", "Loading speech model...", None)
            try:
                compute = "float16" if device == "cuda" else "int8"
                try:
                    model = WhisperModel(name, device=device, compute_type=compute)
                except Exception as e:
                    if device != "cuda":
                        raise
                    log(f"GPU load failed, using CPU: {e}")
                    device, compute = "cpu", "int8"
                    if (self.s.get("model") or "auto") == "auto":
                        name = "small.en"
                    model = WhisperModel(name, device=device, compute_type=compute)
            finally:
                stop_poll.set()
            self.emit("loading", "Warming up...", None)
            list(model.transcribe(np.zeros(SAMPLE_RATE, dtype=np.float32), language=self.s["language"])[0])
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
    def open_mic(self):
        import sounddevice as sd
        self.close_mic()
        name = self.s.get("mic")
        device = self._mic_index(name) if name else None
        try:
            if name and device is None:
                raise RuntimeError("saved microphone not found")
            self.stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                                         blocksize=BLOCK, device=device, callback=self._on_audio)
            self.stream.start()
            self.emit("mic_ok")
            return True
        except Exception as e:
            log(f"mic open failed ({name}): {e}")
            self.stream = None
            if name:                          # saved mic unplugged? fall back to the default one
                self.s["mic"] = None
                return self.open_mic()
            self.emit("error", "mic", "Plug a mic in, then click Retry.")
            return False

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
        chunk = indata[:, 0].copy()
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
            self.level = 0.0
        self.chime("start")
        self.emit("listening")

    def stop(self, cancel=False):
        import numpy as np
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
        audio = np.concatenate(frames) if frames else np.zeros(0, np.float32)
        if len(audio) < MIN_SECONDS * SAMPLE_RATE:
            self.emit("ready_again", "Too short. Hold the key while you talk.")
            return
        self.emit("working")
        self.jobs.put(audio)

    def _worker(self):
        while True:
            audio = self.jobs.get()
            t0 = time.time()
            try:
                segments, _ = self.model.transcribe(
                    audio, language=self.s.get("language") or None,
                    beam_size=5 if self.device == "cuda" else 1,
                    vad_filter=True, condition_on_previous_text=False,
                    initial_prompt=self.s.get("vocab_hint") or None)
                text = clean_text("".join(seg.text for seg in segments))
            except Exception as e:
                log("transcribe failed:\n" + traceback.format_exc())
                self.emit("ready_again", f"Transcription error: {e}")
                continue
            if not text:
                self.emit("ready_again", "Didn't catch anything")
                continue
            secs = time.time() - t0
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
            self.emit("typed", text, secs, app_name)

    def output(self, text):
        """Paste text (already on the clipboard) into the focused app."""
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

        def play():
            try:
                import numpy as np
                import sounddevice as sd
                notes = {"start": (660, 880), "stop": (880, 660), "cancel": (440, 330)}[kind]
                sr, dur = 44100, 0.07
                t = np.arange(int(sr * dur)) / sr
                env = np.sin(np.pi * t / dur) ** 2
                wave = np.concatenate([np.sin(2 * np.pi * f * t) * env for f in notes]) * 0.12
                sd.play(wave.astype(np.float32), sr)
            except Exception:
                pass
        threading.Thread(target=play, daemon=True).start()

    # ---------------- hotkey hooks
    def start_hooks(self):
        from pynput import keyboard
        self.kb_listener = keyboard.Listener(win32_event_filter=self._kb_filter)
        self.kb_listener.start()
        self._sync_mouse_hook()

    def stop_hooks(self):
        for lst in (self.kb_listener, self.mouse_listener):
            if lst is not None:
                lst.stop()
        self.kb_listener = self.mouse_listener = None

    def _sync_mouse_hook(self):
        """A mouse hook only runs while a mouse button is (being) bound, to keep the cursor snappy."""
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

    def _kb_filter(self, msg, data):
        """Runs inside Windows' keyboard hook: keep it quick. Return False = we handled it."""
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
THEMES = {
    "Midnight": dict(
        mode="dark", font="Segoe UI", swatch="#7c6cff",
        bg="#0f1115", card="#171a21", card2="#1f232c", line="#2a2f3a",
        text="#eceef3", muted="#9aa1b2", faint="#626a7d",
        accent="#7c6cff", accent_hover="#6a59f0", on_accent="#ffffff",
        green="#34d399", red="#f43f5e", red_dim="#7f1d2e", amber="#fbbf24", blue="#60a5fa", gray="#6b7280",
        good_bg="#12291f", toast="#2b3040", toast_text="#eceef3",
        knob="#ffffff", knob_hover="#e5e7eb", switch_off="#2a2f3a"),
    "Deep Sea": dict(
        mode="dark", font="Segoe UI", swatch="#22d3ee",
        bg="#07111f", card="#0d1b2e", card2="#13243b", line="#1f3350",
        text="#e6f1ff", muted="#8fa8c7", faint="#58708f",
        accent="#22d3ee", accent_hover="#06b6d4", on_accent="#03202a",
        green="#34d399", red="#fb7185", red_dim="#7a2233", amber="#fbbf24", blue="#7dd3fc", gray="#64748b",
        good_bg="#0f2a26", toast="#16304d", toast_text="#e6f1ff",
        knob="#ffffff", knob_hover="#e2e8f0", switch_off="#1f3350"),
    "Lava": dict(
        mode="dark", font="Segoe UI", swatch="#ff6b35",
        bg="#120c0a", card="#1c1411", card2="#271c17", line="#3b2a22",
        text="#fbeee6", muted="#c3a596", faint="#85695c",
        accent="#ff6b35", accent_hover="#f0541c", on_accent="#ffffff",
        green="#4ade80", red="#f43f5e", red_dim="#7f1d2e", amber="#fbbf24", blue="#60a5fa", gray="#78716c",
        good_bg="#1a2a17", toast="#33231c", toast_text="#fbeee6",
        knob="#ffffff", knob_hover="#f5e7df", switch_off="#3b2a22"),
    "Hacker": dict(
        mode="dark", font="Consolas", swatch="#22c55e",
        bg="#050806", card="#0b120d", card2="#112016", line="#1c3323",
        text="#d7ffe0", muted="#7fb48c", faint="#4b7356",
        accent="#22c55e", accent_hover="#16a34a", on_accent="#03140a",
        green="#4ade80", red="#f43f5e", red_dim="#6b1a28", amber="#facc15", blue="#38bdf8", gray="#4b5563",
        good_bg="#10301b", toast="#15241a", toast_text="#d7ffe0",
        knob="#d7ffe0", knob_hover="#b9f5c8", switch_off="#1c3323"),
    "Bubblegum": dict(
        mode="dark", font="Segoe UI", swatch="#ff5fb8",
        bg="#150c14", card="#1f121d", card2="#2b1828", line="#41253b",
        text="#ffeefa", muted="#d3a6c6", faint="#8c6483",
        accent="#ff5fb8", accent_hover="#f0429f", on_accent="#ffffff",
        green="#34d399", red="#fb7185", red_dim="#7a2238", amber="#fbbf24", blue="#93c5fd", gray="#7a6b78",
        good_bg="#142a22", toast="#33202f", toast_text="#ffeefa",
        knob="#ffffff", knob_hover="#fde2f3", switch_off="#41253b"),
    "Daylight": dict(
        mode="light", font="Segoe UI", swatch="#e9ebf0",
        bg="#f3f4f7", card="#ffffff", card2="#eef0f5", line="#dde1e9",
        text="#14161c", muted="#5b6475", faint="#8b93a5",
        accent="#6d5dfc", accent_hover="#5a49f0", on_accent="#ffffff",
        green="#059669", red="#e11d48", red_dim="#fda4af", amber="#d97706", blue="#2563eb", gray="#9ca3af",
        good_bg="#d1fae5", toast="#1f2430", toast_text="#ffffff",
        knob="#ffffff", knob_hover="#f3f4f6", switch_off="#cfd4de", switch_bw=2),
}
THEME_ORDER = ["Midnight", "Deep Sea", "Lava", "Hacker", "Bubblegum", "Daylight"]
TRAY_ENABLED = IS_WIN


# =================================================================== the UI
def run_ui(start_hidden):
    import tkinter as tk
    import customtkinter as ctk

    settings = load_settings()
    if settings.get("theme") not in THEMES:
        settings["theme"] = "Midnight"
    P = dict(THEMES[settings["theme"]])          # the live palette; every colour comes from here
    P.setdefault("switch_bw", 0)
    ctk.set_appearance_mode(P["mode"])
    events = queue.Queue()
    engine = Engine(settings, events)

    themed, fonts = [], {}

    def paint(w, **opts):
        """Colour a widget from the palette (values are palette keys) and remember it for theme changes."""
        themed.append((w, opts))
        w.configure(**{k: P.get(v, v) for k, v in opts.items()})
        return w

    def font(size, weight="normal"):
        if (size, weight) not in fonts:
            fonts[(size, weight)] = ctk.CTkFont(family=P["font"], size=size, weight=weight)
        return fonts[(size, weight)]

    def label(parent, text="", size=12, weight="normal", color="text", **kw):
        return paint(ctk.CTkLabel(parent, text=text, font=font(size, weight), **kw), text_color=color)

    def frame(parent):
        return ctk.CTkFrame(parent, fg_color="transparent")

    def card(parent):
        return paint(ctk.CTkFrame(parent, corner_radius=16, border_width=1), fg_color="card", border_color="line")

    def button(parent, text, primary=True, size=13, **kw):
        kw.setdefault("corner_radius", 10)
        b = ctk.CTkButton(parent, text=text, font=font(size, "bold"), **kw)
        if primary:
            return paint(b, fg_color="accent", hover_color="accent_hover", text_color="on_accent")
        return paint(b, fg_color="card2", hover_color="line", text_color="text", text_color_disabled="faint")

    def divider(parent, **pack):
        d = paint(tk.Frame(parent, height=1, bd=0, highlightthickness=0), bg="line")
        d.pack(fill="x", **pack)
        return d

    def segmented(parent, values, **kw):
        sb = ctk.CTkSegmentedButton(parent, values=values, font=font(12), corner_radius=10, **kw)
        return paint(sb, fg_color="card2", selected_color="accent", selected_hover_color="accent_hover",
                     unselected_color="card2", unselected_hover_color="line", text_color="text")

    def style_seg(sb):
        """Give the selected segment readable text on the accent colour."""
        cur = sb.get()
        for value, btn in getattr(sb, "_buttons_dict", {}).items():
            btn.configure(text_color=P["on_accent"] if value == cur else P["text"])

    def switch(parent, text, value, cmd):
        label(parent, text, 12).pack(side="left")
        sw = ctk.CTkSwitch(parent, text="", width=44, command=cmd)
        paint(sw, progress_color="accent", button_color="knob", button_hover_color="knob_hover", fg_color="switch_off",
              border_color="switch_off", border_width="switch_bw")
        sw.pack(side="right")
        sw.select() if value else sw.deselect()
        return sw

    # ------------------------------------------------------------ window (compact)
    root = ctk.CTk()
    paint(root, fg_color="bg")
    root.title(APP)
    root.geometry("360x400")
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
    label(head, APP, 17, "bold").pack(side="left")
    label(head, f"v{VERSION_SHORT}", 10, "bold", "faint").pack(side="left", padx=(6, 0), pady=(6, 0))
    pill = paint(ctk.CTkFrame(head, corner_radius=11), fg_color="card2")
    pill.pack(side="right")
    pill_dot = ctk.CTkFrame(pill, width=8, height=8, corner_radius=4)
    pill_dot.pack(side="left", padx=(9, 5), pady=8)
    pill_text = label(pill, "Starting", 11, "bold", "muted", height=24)
    pill_text.pack(side="left", padx=(0, 10))

    tabs = segmented(body, ["Home", "Settings", "Help"], height=30)
    tabs.pack(fill="x", pady=(10, 0))
    pages = frame(body)
    pages.pack(fill="both", expand=True, pady=(10, 0))
    home, setp, helpp = frame(pages), frame(pages), frame(pages)

    # ---- HOME: status card
    status = card(home)
    status.pack(fill="x")
    srow = frame(status)
    srow.pack(fill="x", padx=14, pady=(12, 0))
    halo = paint(ctk.CTkFrame(srow, width=28, height=28, corner_radius=14), fg_color="card2")
    halo.pack(side="left", anchor="n", pady=(2, 0))
    halo.pack_propagate(False)
    dot = ctk.CTkFrame(halo, width=12, height=12, corner_radius=6)
    dot.place(relx=0.5, rely=0.5, anchor="center")
    action = button(srow, "Retry", width=68, height=28, size=12)
    stexts = frame(srow)
    stexts.pack(side="left", padx=(10, 0), fill="x", expand=True)
    title = label(stexts, "", 15, "bold", anchor="w", height=20)
    title.pack(fill="x")
    sub = label(stexts, "", 11, color="muted", anchor="nw", justify="left", wraplength=250, height=30)
    sub.pack(fill="x")
    bar = ctk.CTkProgressBar(status, height=5, corner_radius=3)
    bar.set(0)
    bar.pack(fill="x", padx=14, pady=(4, 0))
    divider(status, padx=14, pady=(10, 0))
    lastrow = frame(status)
    lastrow.pack(fill="x", padx=14, pady=(8, 10))
    copy_btn = button(lastrow, "Copy", primary=False, size=11, width=54, height=26, state="disabled")
    copy_btn.pack(side="right", anchor="n", padx=(8, 0))
    last = ctk.CTkLabel(lastrow, text="What you say will show up here too.", font=font(11),
                        anchor="nw", justify="left", wraplength=236, height=32)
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
    keycap = paint(ctk.CTkLabel(krow, text="", font=font(12, "bold"), corner_radius=8, height=30, padx=12),
                   fg_color="card2", text_color="text")
    keycap.pack(side="right", padx=(0, 8))
    keynote = label(keyc, "", 10, color="amber", anchor="w", justify="left", wraplength=290)
    mode_seg = segmented(keyc, ["Hold to talk", "Tap to start / stop"], height=28)
    mode_seg.pack(fill="x", padx=14, pady=(0, 8))
    mrow = row(keyc, top=2, bottom=12)
    label(mrow, "Mic", 12).pack(side="left")
    mic_menu = ctk.CTkOptionMenu(mrow, values=["Default microphone"], width=210, height=30, corner_radius=8,
                                 font=font(11), dropdown_font=font(11), dynamic_resizing=False)
    paint(mic_menu, fg_color="card2", button_color="card2", button_hover_color="line", text_color="text",
          dropdown_fg_color="card", dropdown_hover_color="card2", dropdown_text_color="text")
    mic_menu.pack(side="right")

    # ---- SETTINGS
    gen = card(setp)
    gen.pack(fill="x")
    r = row(gen, top=12, bottom=6)
    label(r, "Theme", 12).pack(side="left")
    theme_name = label(r, "", 11, color="muted")
    theme_name.pack(side="left", padx=(6, 0))
    swatch_row = frame(r)
    swatch_row.pack(side="right")
    swatches = {}
    divider(gen, padx=14, pady=(6, 4))
    sounds_sw = switch(row(gen), "Sounds", settings.get("sounds", True), lambda: on_sounds())
    startup_sw = switch(row(gen), "Start with Windows", startup_enabled(), lambda: on_startup_switch())
    tray_sw = switch(row(gen, bottom=12), "Keep running in tray when closed",
                     settings.get("close_to_tray", True), lambda: on_tray_switch())

    gpu_box = card(setp)        # only shown when an NVIDIA card is found but not yet in use
    grow = row(gpu_box, top=12, bottom=12)
    gtexts = frame(grow)
    gtexts.pack(side="left", fill="x", expand=True)
    label(gtexts, "GPU boost", 12, "bold", anchor="w", height=18).pack(fill="x")
    GPU_IDLE_NOTE = "Faster, more accurate · 1.2 GB"
    gpu_note = label(gtexts, GPU_IDLE_NOTE, 11, color="muted", anchor="w", height=16)
    gpu_note.pack(fill="x")
    gpu_btn = paint(ctk.CTkButton(grow, text="Turn on", width=76, height=30, corner_radius=8, font=font(12, "bold")),
                    fg_color="green", hover_color="green", text_color="bg")
    gpu_btn.pack(side="right")
    gpu_bar = paint(ctk.CTkProgressBar(gpu_box, height=5, corner_radius=3), fg_color="card2", progress_color="green")
    gpu_bar.set(0)

    # ---- HELP (built when shown, so it always matches your key and theme)
    help_scroll = ctk.CTkScrollableFrame(helpp, corner_radius=0)
    paint(help_scroll, fg_color="bg", scrollbar_button_color="card2", scrollbar_button_hover_color="line")
    help_scroll.pack(fill="both", expand=True)

    toast = paint(ctk.CTkLabel(root, text="", font=font(12), corner_radius=10, height=34, padx=14),
                  fg_color="toast", text_color="toast_text")

    # ============================================================ state
    ui = {"state": None, "status": None, "pulse": 0.0, "toast_id": None, "gpu_cancel": False,
          "downloading": False, "errors": {}, "loading_text": "Starting up...", "loading_frac": None,
          "last_text": None, "tab": "Home", "engine": ("Loading...", "muted"), "startup": startup_enabled()}
    tray = {"icon": None, "imgs": {}, "cur": None, "tip": None}
    PILL = {"loading": ("Starting", "gray"), "ready": ("Ready", "green"), "listening": ("Listening", "red"),
            "working": ("Writing", "amber"), "capture": ("Set key", "blue"), "error": ("Problem", "red"),
            "paused": ("Paused", "gray")}

    def hk_name():
        return hotkey_label(settings["hotkey"])

    def idle_hint():
        if settings["mode"] == "hold":
            return f"Hold {hk_name()} and talk"
        return f"Tap {hk_name()} to start, tap again to finish"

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

    def set_status(state, head_text, sub_text, color, bar_spec=False, action_spec=None):
        ui["state"] = state
        ui["status"] = (state, head_text, sub_text, color, bar_spec, action_spec)
        title.configure(text=head_text)
        sub.configure(text=sub_text, wraplength=170 if action_spec else 250)
        dot.configure(fg_color=P[color])
        status.configure(border_color=P[color] if state in ("listening", "capture", "error") else P["line"])
        show_bar(bar_spec, "red" if state == "listening" else "accent")
        if action_spec:
            action.configure(text=action_spec[0], command=action_spec[1])
            if not action.winfo_ismapped():
                action.pack(side="right", anchor="n", padx=(8, 0), pady=(2, 0), before=stexts)
        elif action.winfo_ismapped():
            action.pack_forget()
        ptext, pcolor = PILL.get(state, ("", "gray"))
        pill_text.configure(text=ptext)
        pill_dot.configure(fg_color=P[pcolor])
        tray_show_state(state, ptext)

    def settle(note=None):
        """Show whichever resting state is true right now."""
        if ui["state"] == "capture":
            return
        errs = ui["errors"]
        if "mic" in errs:
            set_status("error", "No microphone", errs["mic"], "red", action_spec=("Retry", on_retry))
        elif "model" in errs:
            set_status("error", "Couldn't start", errs["model"], "red", action_spec=("Retry", on_retry))
        elif "hook" in errs:
            set_status("error", "Talk key unavailable", errs["hook"], "red")
        elif engine.model is None:
            set_status("loading", "Getting ready", ui["loading_text"], "gray", bar_spec=ui["loading_frac"])
        elif engine.paused:
            set_status("paused", "Paused", f"{hk_name()} works normally for now.", "gray",
                       action_spec=("Resume", lambda: set_paused(False)))
        else:
            set_status("ready", "Ready", f"{note}  ·  {idle_hint()}" if note else idle_hint(), "green")

    def refresh_key():
        keycap.configure(text=hk_name())
        hk = settings["hotkey"]
        if hk["kind"] == "key" and key_types_text(hk["vk"]):
            keynote.configure(text="Heads up: this key won't type anywhere else while the app is running.")
            keynote.pack(fill="x", padx=14, pady=(0, 6), before=mode_seg)
        else:
            keynote.pack_forget()
        tray_menu_refresh()

    def show_toast(text, ms=2600):
        toast.configure(text=text)
        toast.place(relx=0.5, rely=1.0, y=-12, anchor="s")
        toast.lift()
        if ui["toast_id"]:
            root.after_cancel(ui["toast_id"])
        ui["toast_id"] = root.after(ms, toast.place_forget)

    def show_last(text):
        ui["last_text"] = text
        limit = 48 if P["font"] == "Consolas" else 78
        shown = text if len(text) <= limit else text[:limit - 3].rstrip() + "..."
        last.configure(text=f"“{shown}”", text_color=P["muted"])
        copy_btn.configure(state="normal")

    def show_engine(text, color):
        ui["engine"] = (text, color)
        if ui["tab"] == "Help":
            build_help()

    # ============================================================ themes
    def refresh_swatches():
        for name, b in swatches.items():
            b.configure(border_color=P["text"] if name == settings["theme"] else P["line"])
        theme_name.configure(text=settings["theme"])

    def set_theme(name):
        if name == settings["theme"]:
            return
        settings["theme"] = name
        save_settings(settings)
        old_mode = P["mode"]
        P.clear()
        P.update(THEMES[name])
        P.setdefault("switch_bw", 0)
        if P["mode"] != old_mode:
            ctk.set_appearance_mode(P["mode"])
        for f in fonts.values():
            f.configure(family=P["font"])
        alive = []
        for w, opts in themed:
            try:
                if w.winfo_exists():
                    w.configure(**{k: P.get(v, v) for k, v in opts.items()})
                    alive.append((w, opts))
            except Exception:
                pass
        themed[:] = alive
        style_seg(tabs)
        style_seg(mode_seg)
        refresh_swatches()
        last.configure(text_color=P["muted"] if ui["last_text"] else P["faint"])
        if ui["status"]:
            set_status(*ui["status"])
        if ui["tab"] == "Help":
            build_help()

    for name in THEME_ORDER:
        sw = ctk.CTkButton(swatch_row, text="", width=22, height=22, corner_radius=11, border_width=2,
                           fg_color=THEMES[name]["swatch"], hover_color=THEMES[name]["swatch"],
                           command=lambda n=name: set_theme(n))
        sw.pack(side="left", padx=(5, 0))
        sw.bind("<Enter>", lambda e, n=name: theme_name.configure(text=n))
        sw.bind("<Leave>", lambda e: theme_name.configure(text=settings["theme"]))
        swatches[name] = sw

    # ============================================================ tabs + help
    def show_tab(name):
        ui["tab"] = name
        for n, page in (("Home", home), ("Settings", setp), ("Help", helpp)):
            if n == name:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()
        if tabs.get() != name:
            tabs.set(name)
        style_seg(tabs)
        if name == "Help":
            build_help()
    tabs.configure(command=show_tab)

    def build_help():
        for child in help_scroll.winfo_children():
            child.destroy()
        themed[:] = [(w, o) for w, o in themed if w.winfo_exists()]
        page = help_scroll
        key = hk_name()
        hold = settings["mode"] == "hold"
        WRAP = 236

        about = card(page)
        about.pack(fill="x", padx=2, pady=(2, 0))
        ar = frame(about)
        ar.pack(fill="x", padx=14, pady=(12, 2))
        label(ar, f"{APP} {VERSION}", 13, "bold").pack(side="left")
        etext, ecolor = ui["engine"]
        label(ar, etext, 11, "bold", ecolor).pack(side="right")
        label(about, "Powered by a genuine retro encabulator.", 11, color="faint",
              anchor="w").pack(fill="x", padx=14)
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
            paint(ctk.CTkLabel(rr, text=str(i), width=24, height=24, corner_radius=12, font=font(12, "bold")),
                  fg_color="accent", text_color="on_accent").pack(side="left", anchor="n")
            tx = frame(rr)
            tx.pack(side="left", fill="x", expand=True, padx=(10, 0))
            label(tx, t, 12, "bold", anchor="w", justify="left", wraplength=WRAP - 34, height=18).pack(fill="x")
            label(tx, d, 11, color="muted", anchor="w", justify="left", wraplength=WRAP - 34,
                  height=15).pack(fill="x", pady=(2, 0))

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
                      height=15).pack(fill="x", pady=(2, 0))

        tips("Good to know", [
            ("It lives in your system tray",
             "That's the little icons by the clock. Closing the window keeps it running there. Click the "
             "icon to open the window, right-click it to pause or quit. It turns red while listening."),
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
            ("Make it yours", "Settings has six colour themes. Try Hacker."),
            ("NVIDIA graphics card?", "Turn on GPU boost in Settings for faster, more accurate results."),
        ])
        tips("If something's off", [
            ("Nothing appeared", "Click into the box first, then talk. Or use the Copy button."),
            ("It doesn't hear me",
             "Pick your mic on the Home tab. The bar there should move while you talk."),
            ("Some apps won't take the text",
             "Apps running as Administrator only accept text from apps that also run as Administrator. "
             "Right-click the app's .exe and choose Run as administrator."),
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
                    for k in ("idle", "listening", "working", "paused")}

            def act(what):
                return lambda icon, item: events.put(("tray", what))

            menu = pystray.Menu(
                pystray.MenuItem(f"Open {APP}", act("show"), default=True),
                pystray.MenuItem(lambda item: f"Talk key: {hk_name()}", act("noop"), enabled=False),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Pause talk key", act("pause"), checked=lambda item: engine.paused),
                pystray.MenuItem("Start with Windows", act("startup"), checked=lambda item: ui["startup"]),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(f"Quit {APP}", act("quit")),
            )
            icon = pystray.Icon("TurboYapulator", imgs["idle"], f"{APP} - Starting", menu)
            tray.update(icon=icon, imgs=imgs, cur="idle")
            threading.Thread(target=icon.run, daemon=True).start()
        except Exception as e:
            log(f"tray unavailable: {e}")
            tray["icon"] = None

    def tray_show_state(state, ptext):
        icon = tray["icon"]
        if icon is None:
            return
        key = {"listening": "listening", "working": "working", "paused": "paused"}.get(state, "idle")
        tip = f"{APP} - {ptext}" if ptext else APP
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

    def show_window():
        root.deiconify()
        root.lift()
        root.attributes("-topmost", True)
        root.after(250, lambda: root.attributes("-topmost", False))
        root.focus_force()

    def hide_window():
        if tray["icon"] is None:
            root.iconify()
            return
        root.withdraw()
        if not settings.get("tray_tip_shown"):
            settings["tray_tip_shown"] = True
            save_settings(settings)
            try:
                tray["icon"].notify(f"Still running down here. {idle_hint()}. Right-click this icon to pause or quit.",
                                    APP)
            except Exception:
                pass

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
        if settings.get("close_to_tray", True) and tray["icon"] is not None:
            hide_window()
        else:
            quit_app()
    root.protocol("WM_DELETE_WINDOW", on_close)

    # ============================================================ actions
    def end_capture_ui():
        change.configure(text="Change", fg_color=P["accent"], hover_color=P["accent_hover"], text_color=P["on_accent"])
        ui["state"] = None
        settle()

    def on_change():
        if engine.capturing:
            engine.end_capture()
            end_capture_ui()
            return
        engine.begin_capture()
        change.configure(text="Cancel", fg_color=P["card2"], hover_color=P["line"], text_color=P["text"])
        set_status("capture", "Press your new talk key",
                   "Any key, or your mouse's middle or side buttons. Esc cancels.", "blue")
    change.configure(command=on_change)

    def on_mode(value):
        settings["mode"] = "hold" if value.startswith("Hold") else "toggle"
        save_settings(settings)
        style_seg(mode_seg)
        if ui["state"] in ("ready", "paused"):
            settle()
    mode_seg.configure(command=on_mode)
    mode_seg.set("Hold to talk" if settings["mode"] == "hold" else "Tap to start / stop")

    def set_paused(paused):
        engine.set_paused(paused)
        tray_menu_refresh()
        ui["state"] = None if ui["state"] != "capture" else "capture"
        settle()
        show_toast(f"Paused. {hk_name()} works normally." if paused else "Back on. Ready when you are.")

    def on_sounds():
        settings["sounds"] = bool(sounds_sw.get())
        save_settings(settings)

    def apply_startup(enabled):
        try:
            set_startup(enabled)
        except Exception as e:
            log(f"startup toggle failed: {e}")
        ui["startup"] = startup_enabled()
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
    mic_menu.configure(command=on_mic)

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
        copy_btn.configure(text="Copied", fg_color=P["good_bg"], text_color=P["green"])
        root.after(1500, lambda: copy_btn.configure(text="Copy", fg_color=P["card2"], text_color=P["text"]))
        show_toast("Copied. Paste it anywhere with Ctrl+V")
    copy_btn.configure(command=on_copy)

    def open_path(path):
        try:
            os.startfile(path)
        except Exception as e:
            log(f"open failed {path}: {e}")
            show_toast("Couldn't open that")

    def on_gpu():
        if ui["downloading"]:
            ui["gpu_cancel"] = True
            gpu_btn.configure(state="disabled", text="...")
            return
        ui["downloading"], ui["gpu_cancel"] = True, False
        gpu_btn.configure(text="Cancel", fg_color=P["card2"], hover_color=P["line"], text_color=P["text"])
        gpu_bar.set(0)
        gpu_bar.pack(fill="x", padx=14, pady=(0, 12))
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
                    gpu_box.pack(fill="x", pady=(10, 0))
            elif not ui["downloading"] and gpu_box.winfo_ismapped():
                gpu_box.pack_forget()
        elif name == "ready":
            device, model_name = args
            show_engine(("GPU" if device == "cuda" else "CPU") + "  ·  " + model_name,
                        "green" if device == "cuda" else "muted")
            if not busy:
                settle()
        elif name == "listening":
            set_status("listening", "Listening...",
                       f"Let go of {hk_name()} when you're done" if settings["mode"] == "hold"
                       else f"Tap {hk_name()} to finish  ·  Esc cancels", "red", bar_spec=0.0)
        elif name == "working":
            if not busy:
                set_status("working", "Writing it down...", "Turning your speech into text", "amber", bar_spec=None)
        elif name == "typed":
            text, secs, app_name = args
            show_last(text)
            if not busy:
                settle(f"Pasted into {app_name}" if app_name else f"Done in {secs:.1f}s")
        elif name == "kept":
            text, secs = args
            show_last(text)
            if not busy:
                set_status("ready", "Copied to clipboard", "Click where you want it, then press Ctrl+V.", "green")
        elif name == "ready_again":
            if not busy:
                settle(args[0])
        elif name == "toast":
            show_toast(args[0])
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
            gpu_btn.configure(text="Turn on", state="normal", fg_color=P["green"], hover_color=P["green"],
                              text_color=P["bg"])
            if err:
                gpu_note.configure(text="Download cancelled" if err == "cancelled" else "Download failed. Try again?")
            else:
                gpu_box.pack_forget()
                show_toast("GPU boost is on. Loading the faster model...")
                engine.load_model_async()
        elif name == "tray":
            what = args[0]
            if what == "show":
                show_window()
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
        if ui["state"] == "listening":          # breathing dot + live mic level
            ui["pulse"] += 0.22
            k = (math.sin(ui["pulse"]) + 1) / 2
            lo = [int(P["red_dim"][i:i + 2], 16) for i in (1, 3, 5)]
            hi = [int(P["red"][i:i + 2], 16) for i in (1, 3, 5)]
            dot.configure(fg_color="#%02x%02x%02x" % tuple(int(a + (b - a) * k) for a, b in zip(lo, hi)))
            bar.set(min(1.0, (engine.level * 4) ** 0.6))
        try:
            root.after(40, pump)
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
    last.configure(text_color=P["faint"])
    refresh_swatches()
    style_seg(mode_seg)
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


def single_instance():
    """Only one copy runs. Opening it again just brings the running one into view (even from the tray).
    The names still say VoiceTyper on purpose, so the old build and this one never run side by side."""
    global SHOW_EVENT
    if not IS_WIN:
        return True
    single_instance.mutex = _K32.CreateMutexW(None, False, "Local\\VoiceTyper.SingleInstance")
    if ctypes.get_last_error() == 183:      # ERROR_ALREADY_EXISTS
        ev = _K32.OpenEventW(0x0002, False, "Local\\VoiceTyper.Show")   # EVENT_MODIFY_STATE
        if ev:
            _K32.SetEvent(ev)
            _K32.CloseHandle(ev)
        return False
    SHOW_EVENT = _K32.CreateEventW(None, False, False, "Local\\VoiceTyper.Show")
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
