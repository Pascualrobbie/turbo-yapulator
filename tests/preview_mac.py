"""Screenshots of the Mac-only screens (rendered on Linux with the app's Mac branches switched on):
permission step, home, settings, help, and the blocked-microphone message."""
import os, sys, threading, time, subprocess, types, json, traceback
os.environ["APPDATA"] = "/tmp/vt_appdata_mac"; os.environ["LOCALAPPDATA"] = "/tmp/vt_local_mac"
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
OUT = os.environ.get("SHOTS", "/tmp/mac_shots")
os.makedirs(OUT, exist_ok=True)
cfg = "/tmp/vt_appdata_mac/Turbo Yapulator"
os.makedirs(cfg, exist_ok=True)
json.dump({"seen_help": True, "hotkey": {"kind": "key", "vk": 61, "name": "Right Option"}},
          open(os.path.join(cfg, "settings.json"), "w"))

import turbo_yapulator as vt
vt.IS_MAC = True
vt.PASTE_KEYS = "Cmd+V"
vt.DEFAULT_WORDS["sub_copied"] = "Click where you want it, then press Cmd+V."
TRUST = {"v": False}
OPENED = []
vt.mac_trusted = lambda prompt=False: TRUST["v"]
vt.mac_open = lambda target: OPENED.append(target)
vt.mac_mic_status = lambda: 3
vt.mac_reset_permission = lambda service: None

class FakeTap:
    def __init__(self, handler): self.alive = False
    def start(self): self.alive = True
    def is_alive(self): return self.alive
    def stop(self): self.alive = False
vt.MacTap = FakeTap
E = {}
orig_init = vt.Engine.__init__
def init(self, *a, **k):
    orig_init(self, *a, **k); E["e"] = self
vt.Engine.__init__ = init
vt.Engine._watchdog = lambda self: None
vt.Engine.list_mics = staticmethod(lambda: ["MacBook Pro Microphone"])
def open_mic(self, quiet=False):
    self.stream = object(); self.emit("mic_ok"); return True
vt.Engine.open_mic = open_mic
vt.Engine.close_mic = lambda self: None
vt.Engine.chime = lambda self, k: None
def fake_load(self):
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


def shot(name, wait=0.6):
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
        print("UI CALL FAILED:\n" + box["err"], flush=True)
    return box.get("v")


def widgets(cls):
    out = []
    def walk(w):
        for c in w.winfo_children():
            if isinstance(c, cls):
                out.append(c)
            walk(c)
    walk(W["root"]); return out


def tab(i):
    tabs = widgets(ctk.CTkSegmentedButton)[-1]
    v = tabs.cget("values")[i]
    ui(lambda: (tabs.set(v), tabs._command(v)))


def script():
    try:
        time.sleep(2.5)
        e = E["e"]
        shot("1_needs_accessibility")
        ch = [b for b in widgets(ctk.CTkButton) if b.cget("text") == "Change"][0]
        ui(lambda: ch.invoke())
        shot("1b_change_before_allowed", 0.4)
        print("capturing after Change without permission:", E["e"].capturing, flush=True)
        btn = [b for b in widgets(ctk.CTkButton) if b.cget("text") == "Open" and b.winfo_ismapped()]
        if btn:
            ui(lambda: btn[0].invoke())
        print("Open button opened:", OPENED, flush=True)
        TRUST["v"] = True
        e.start_hooks()
        time.sleep(0.4)
        e.emit("typed", "Hey, are we still on for tonight? I'll bring the sub box.", 0.9, "Messages")
        shot("2_home_ready")
        e.emit("mic_blocked")
        shot("3_mic_blocked")
        e.emit("listening"); time.sleep(0.2); e.emit("working"); time.sleep(0.1)
        e.emit("kept", "Copied only, because this window was in front.", 0.5)
        shot("4_copied_in_front")
        tab(1); shot("5_settings")
        tab(2); shot("6_help")
        help_scroll = [w for w in widgets(ctk.CTkScrollableFrame)][0]
        ui(lambda: help_scroll._parent_canvas.yview_moveto(0.55)); shot("7_help_more")
        ui(lambda: help_scroll._parent_canvas.yview_moveto(1.0)); shot("8_help_end")
        # close button keeps it running (Dock), Dock click brings it back
        ui(lambda: W["root"].tk.call(W["root"].protocol("WM_DELETE_WINDOW")))
        time.sleep(0.4)
        state_after_close = ui(lambda: W["root"].state())
        ui(lambda: W["root"].tk.call("::tk::mac::ReopenApplicationEvent"))
        time.sleep(0.4)
        print("after close:", state_after_close, "| after Dock click:", ui(lambda: W["root"].state()), flush=True)
    except Exception:
        traceback.print_exc()
    finally:
        sys.stdout.flush()
        os._exit(0)


threading.Thread(target=script, daemon=True).start()
vt.run_ui(start_hidden=False)
