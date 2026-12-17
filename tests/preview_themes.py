"""v1.1 preview: every theme (home, listening, settings), every Atomic Terminal colour, theme switching."""
import os, sys, threading, time, subprocess, types, json, traceback
os.environ["APPDATA"] = "/tmp/vt_appdata"; os.environ["LOCALAPPDATA"] = "/tmp/vt_local"
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
OUT = os.environ.get("SHOTS", "/tmp/theme_shots")
ONLY = os.environ.get("ONLY")                       # comma list of styles to limit the run
CYCLE = os.environ.get("CYCLE", "Atomic Terminal")   # theme whose colours get a screenshot each
os.makedirs(OUT, exist_ok=True)

# a v1.0.x settings file, to check the migration
cfg = "/tmp/vt_appdata/Turbo Yapulator"
os.makedirs(cfg, exist_ok=True)
json.dump({"theme": "Hacker", "seen_help": True, "hotkey": {"kind": "key", "vk": 163, "name": "Right Ctrl"}},
          open(os.path.join(cfg, "settings.json"), "w"))

from pystray._base import Menu, MenuItem
import turbo_yapulator as vt

TRAY = {}
class FakeIcon:
    def __init__(self, name, icon, title, menu):
        self.icon, self.title, self.menu = icon, title, menu
        TRAY["icon"] = self
    def run(self): pass
    def notify(self, *a): pass
    def update_menu(self): pass
    def stop(self): pass
fake = types.ModuleType("pystray"); fake.Icon, fake.Menu, fake.MenuItem = FakeIcon, Menu, MenuItem
sys.modules["pystray"] = fake
vt.TRAY_ENABLED = True

E = {}
orig_init = vt.Engine.__init__
def init(self, *a, **k):
    orig_init(self, *a, **k); E["e"] = self
vt.Engine.__init__ = init
vt.Engine.start_hooks = lambda self: None
vt.Engine._watchdog = lambda self: None
vt.Engine.stop_hooks = lambda self: None
vt.Engine.list_mics = staticmethod(lambda: ["Microphone (Realtek(R) Audio)"])
def open_mic(self, quiet=False):
    self.stream = object(); self.emit("mic_ok"); return True
vt.Engine.open_mic = open_mic
vt.Engine.close_mic = lambda self: None
vt.Engine.chime = lambda self, k: None
vt.copy_text = lambda t: None
LOADS = [0]
def fake_load(self):
    LOADS[0] += 1
    self.emit("model_loading"); time.sleep(0.2)
    self.model = object(); self.device = "cpu"; self.model_name = "small.en"
    self.emit("ready", "cpu", "small.en")
vt.Engine._load_model_locked = fake_load

import customtkinter as ctk
W = {}
_ctk_init = ctk.CTk.__init__
def ctk_init(self, *a, **k):
    _ctk_init(self, *a, **k); W["root"] = self
ctk.CTk.__init__ = ctk_init
ERRORS = []
_log = vt.log
def log(msg):
    if "error" in msg.lower() or "Traceback" in msg:
        ERRORS.append(msg)
    _log(msg)
vt.log = log


def shot(name, wait=0.5):
    time.sleep(wait)
    subprocess.run(["import", "-window", "root", "-crop", "360x420+0+0", f"{OUT}/{name}.png"])


def ui(fn):
    done, box = threading.Event(), {}
    def run():
        try:
            box["v"] = fn()
        except Exception:
            box["err"] = traceback.format_exc()
        done.set()
    W["root"].after(0, run); done.wait(5)
    if "err" in box:
        print("UI CALL FAILED:\n" + box["err"], flush=True); ERRORS.append(box["err"])
    return box.get("v")


def widgets(cls):
    out = []
    def walk(w):
        for c in w.winfo_children():
            if isinstance(c, cls):
                out.append(c)
            walk(c)
    walk(W["root"]); return out


def style_menu():
    return [m for m in widgets(ctk.CTkOptionMenu) if "Modern" in m.cget("values")][0]


def pick_style(name):
    m = style_menu()
    ui(lambda: (m.set(name), m._command(name)))


def swatches():
    return [b for b in widgets(ctk.CTkButton) if b.cget("width") == 22 and b.cget("text") == ""]


def tab(i):
    tabs = widgets(ctk.CTkSegmentedButton)[-1]
    v = tabs.cget("values")[i]
    ui(lambda: (tabs.set(v), tabs._command(v)))


def req_height():
    r = W["root"]; r.update_idletasks(); return r.winfo_reqheight()


def script():
    try:
        time.sleep(2.5)
        e = E["e"]
        s = json.load(open(os.path.join(cfg, "settings.json")))
        print("MIGRATED:", s.get("style"), s.get("color"), "theme" in s, flush=True)
        styles = [x for x in vt.STYLE_ORDER if not ONLY or x in ONLY.split(",")]
        heights = {}
        for n, st in enumerate(styles):
            slug = st.replace(" ", "").replace("'", "")
            pick_style(st)
            tab(0)
            e.emit("typed", "Hey, can you send me the notes from today? I will look them over tonight.", 0.7, "Discord")
            time.sleep(0.25)
            heights[st] = [req_height()]
            shot(f"{n:02d}_{slug}_home", 0.8)
            e.emit("listening")
            for lvl in (0.05, 0.15, 0.22, 0.12):
                e.level = lvl; time.sleep(0.08)
            shot(f"{n:02d}_{slug}_listen", 0.4)
            e.emit("working"); time.sleep(0.1)
            e.emit("typed", "Order two more boxes of printer paper.", 0.5, "Excel"); time.sleep(0.2)
            if st == "Top Secret":
                lbl = [l for l in widgets(ctk.CTkLabel) if str(l.cget("text")).startswith("\u201c")][0]
                ui(lambda: lbl._label.event_generate("<Enter>")); shot(f"{n:02d}_{slug}_reveal", 0.3)
                ui(lambda: lbl._label.event_generate("<Leave>"))
            tab(1)
            heights[st].append(req_height())
            shot(f"{n:02d}_{slug}_settings", 0.5)
        print("REQ HEIGHTS (window is 420):", heights, flush=True)
        if not ONLY or CYCLE in ONLY:
            pick_style(CYCLE); tab(0)
            e.emit("typed", "Hey, can you send me the notes from today? I will look them over tonight.", 0.7, "Discord")
            for i, b in enumerate(swatches()):
                ui(lambda b=b: b.invoke())
                shot(f"at_{i}_{list(vt.STYLES[CYCLE]['colors'])[i]}" if CYCLE == "Atomic Terminal"
                     else f"cy_{i}_{list(vt.STYLES[CYCLE]['colors'])[i]}", 0.9)
            tab(2); shot("at_help", 0.8)
            # theme remembers its colour
            pick_style("Modern"); pick_style(CYCLE)
            print("REMEMBERED COLOUR:", json.load(open(os.path.join(cfg, "settings.json"))).get("color"), flush=True)
        # Speed switch: reloads the model, then comes back ready
        tab(1)
        seg = [w for w in widgets(ctk.CTkSegmentedButton) if any(v.lower() == "fast" for v in w.cget("values"))][0]
        fast = [v for v in seg.cget("values") if v.lower() == "fast"][0]
        loads_before = LOADS[0]
        ui(lambda: (seg.set(fast), seg._command(fast)))
        time.sleep(1.5)
        saved = json.load(open(os.path.join(cfg, "settings.json")))
        print("SPEED SWITCH:", saved.get("speed"), "| reloaded:", LOADS[0] - loads_before, "| model ready:",
              E["e"].model is not None, flush=True)
        shot("speed_fast", 0.2)
        print("TRAY ICON SIZE:", getattr(TRAY.get("icon"), "icon", None) and TRAY["icon"].icon.size, flush=True)
        print("ERRORS:", len(ERRORS), flush=True)
        for x in ERRORS[:5]:
            print(x, flush=True)
    except Exception:
        traceback.print_exc()
    finally:
        sys.stdout.flush()
        os._exit(0)


threading.Thread(target=script, daemon=True).start()
vt.run_ui(start_hidden=False)
