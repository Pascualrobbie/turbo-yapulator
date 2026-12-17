"""Modern theme preview: every colour, all tabs, tray behaviour (with a recording fake tray icon)."""
import os, sys, threading, time, subprocess, types
os.environ["APPDATA"] = "/tmp/vt_appdata"; os.environ["LOCALAPPDATA"] = "/tmp/vt_local"
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
from pystray._base import Menu, MenuItem
import turbo_yapulator as vt

TRAY_LOG = []
class FakeIcon:
    def __init__(self, name, icon, title, menu):
        self.name, self._icon, self._title, self.menu = name, icon, title, menu
        TRAY_LOG.append(("create", title))
    def run(self): TRAY_LOG.append(("run",))
    @property
    def icon(self): return self._icon
    @icon.setter
    def icon(self, v):
        self._icon = v; TRAY_LOG.append(("icon", [k for k, im in IMGS.items() if im is v]))
    @property
    def title(self): return self._title
    @title.setter
    def title(self, v): self._title = v; TRAY_LOG.append(("title", v))
    def notify(self, msg, title=None): TRAY_LOG.append(("notify", msg))
    def update_menu(self): TRAY_LOG.append(("update_menu",))
    def stop(self): TRAY_LOG.append(("stop",))
IMGS = {}
fake = types.ModuleType("pystray"); fake.Icon, fake.Menu, fake.MenuItem = FakeIcon, Menu, MenuItem
sys.modules["pystray"] = fake
vt.TRAY_ENABLED = True
from PIL import Image
_open = Image.open
def tracked_open(path, *a, **k):
    im = _open(path, *a, **k).copy()
    IMGS[os.path.basename(path)[5:-4]] = im
    return im
Image.open = tracked_open
_orig_copy = Image.Image.copy
# keep identity: app calls .copy() after open; make copy return self for tracked images
Image.Image.copy = lambda self: self if any(self is v for v in IMGS.values()) else _orig_copy(self)

E = {}
orig_init = vt.Engine.__init__
def init(self, *a, **k):
    orig_init(self, *a, **k); E["e"] = self
vt.Engine.__init__ = init
vt.Engine.start_hooks = lambda self: None
vt.Engine._watchdog = lambda self: None     # covered by tests/test_engine.py
vt.Engine.stop_hooks = lambda self: None
vt.Engine.list_mics = staticmethod(lambda: ["Microphone (Realtek(R) Audio)", "Headset Mic (HyperX Cloud II)"])
def open_mic(self, quiet=False):
    self.stream = object(); self.emit("mic_ok"); return True
vt.Engine.open_mic = open_mic
vt.Engine.close_mic = lambda self: None
vt.Engine.chime = lambda self, k: None
vt.copy_text = lambda t: None
def fake_load(self):
    self.emit("model_loading"); self.emit("gpu_info", True, False); time.sleep(0.3)
    self.model = object(); self.device = "cpu"; self.model_name = "small.en"
    self.emit("ready", "cpu", "small.en")
vt.Engine._load_model_locked = fake_load

import customtkinter as ctk
W = {}
_ctk_init = ctk.CTk.__init__
def ctk_init(self, *a, **k):
    _ctk_init(self, *a, **k); W["root"] = self
ctk.CTk.__init__ = ctk_init

def shot(name, h=420):
    time.sleep(0.7)
    subprocess.run(["import", "-window", "root", "-crop", f"360x{h}+0+0", os.environ.get("SHOTS", "/tmp/shots") + f"/{name}.png"])
def ui(fn):
    done = threading.Event()
    W["root"].after(0, lambda: (fn(), done.set())); done.wait(5)

def find_widget(cls, text=None):
    out = []
    def walk(w):
        for c in w.winfo_children():
            if isinstance(c, cls) and (text is None or (hasattr(c, "cget") and c.cget("text") == text)):
                out.append(c)
            walk(c)
    walk(W["root"]); return out

def script():
    os.makedirs(os.environ.get("SHOTS", "/tmp/shots"), exist_ok=True)
    time.sleep(2.5)
    shot("00_first_run_help")
    tabs = find_widget(ctk.CTkSegmentedButton)[-1]
    def tab(name):
        ui(lambda: (tabs.set(name), tabs._command(name)))
    tab("Home")
    e = E["e"]
    e.emit("typed", "Hey, can you send me the notes from today? I will look them over tonight.", 0.7, "Discord")
    time.sleep(0.4)
    swatches = [b for b in find_widget(ctk.CTkButton) if b.cget("text") == "" and b.cget("width") == 22]
    print("swatches:", len(swatches), flush=True)
    for i, name in enumerate(vt.MODERN_COLORS):
        ui(lambda b=swatches[i]: b.invoke()); time.sleep(0.3)
        shot(f"1_home_{i}_{name.replace(' ', '')}")
    ui(lambda: swatches[0].invoke())
    tab("Settings"); shot("2_settings_midnight")
    pages = find_widget(ctk.CTkFrame)
    def req():
        r = W["root"]; r.update_idletasks()
        sc = r._get_window_scaling() if hasattr(r, "_get_window_scaling") else 1
        print("REQ root", r.winfo_reqheight(), "actual", r.winfo_height(), flush=True)
    for t in ("Home", "Settings"):
        tab(t); time.sleep(0.3); ui(req)
    e.emit("gpu_info", True, False); time.sleep(0.3); tab("Settings"); time.sleep(0.3); ui(req); shot("2_settings_gpu")
    ui(lambda: swatches[3].invoke()); shot("2_settings_hacker")
    ui(lambda: swatches[5].invoke()); shot("2_settings_daylight")
    tab("Help"); shot("3_help_daylight")
    ui(lambda: swatches[1].invoke()); tab("Home")
    e.emit("listening")
    for lvl in (0.05, 0.15, 0.22, 0.12): e.level = lvl; time.sleep(0.1)
    shot("4_listening_deepsea")
    e.emit("working"); time.sleep(0.2)
    e.emit("typed", "Order two more boxes of printer paper.", 0.5, "Excel"); time.sleep(0.3)
    # ---- tray behaviour
    icon = None
    for _ in range(20):
        if any(t[0] == "create" for t in TRAY_LOG): break
        time.sleep(0.1)
    print("TRAY LOG so far:", TRAY_LOG[:8], flush=True)
    root = W["root"]
    ui(lambda: root.tk.call(root.protocol("WM_DELETE_WINDOW")))     # click X
    time.sleep(0.4)
    print("window state after X:", root.state(), "| notify:", [t for t in TRAY_LOG if t[0] == "notify"], flush=True)
    # inspect the tray menu as Windows would show it
    menu_items = []
    for it in FakeIconInstance()[0].menu.items:
        menu_items.append((it.text, it.checked, it.enabled, it.default))
    print("tray menu:", menu_items, flush=True)
    # click "Pause talk key" from the tray
    pause_item = [it for it in FakeIconInstance()[0].menu.items if it.text == "Pause talk key"][0]
    pause_item(FakeIconInstance()[0]); time.sleep(0.4)
    print("paused:", e.paused, "| checked now:", pause_item.checked, "| icon:", [t for t in TRAY_LOG if t[0] == "icon"][-1], flush=True)
    open_item = [it for it in FakeIconInstance()[0].menu.items if it.default][0]
    open_item(FakeIconInstance()[0]); time.sleep(0.6)
    print("window state after tray click:", root.state(), flush=True)
    shot("5_paused_deepsea")
    ui(lambda: swatches[2].invoke()); time.sleep(0.2); shot("5_paused_lava")
    resume = [b for b in find_widget(ctk.CTkButton) if b.cget("text") == "Resume"][0]
    ui(lambda: resume.invoke()); time.sleep(0.3)
    print("resumed:", not e.paused, "| icon:", [t for t in TRAY_LOG if t[0] == "icon"][-1], flush=True)
    quit_item = [it for it in FakeIconInstance()[0].menu.items if str(it.text).startswith("Quit")][0]
    print("TITLES:", [t[1] for t in TRAY_LOG if t[0] == "title"][-6:], flush=True)
    quit_item(FakeIconInstance()[0]); time.sleep(1)
    print("still alive after quit?!", flush=True); os._exit(1)

_instances = []
_fi_init = FakeIcon.__init__
def fi_init(self, *a, **k):
    _fi_init(self, *a, **k); _instances.append(self)
FakeIcon.__init__ = fi_init
def FakeIconInstance(): return _instances

threading.Thread(target=script, daemon=True).start()
vt.run_ui(False)
