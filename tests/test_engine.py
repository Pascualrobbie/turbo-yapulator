import os, sys, queue, time, types
os.environ["APPDATA"] = "/tmp/vt_t_app"; os.environ["LOCALAPPDATA"] = "/tmp/vt_t_local"
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
import numpy as np
import turbo_yapulator as vt
copied = []
vt.copy_text = lambda t: copied.append(t)

class Suppressed(Exception): pass
class FakeListener:
    def suppress_event(self): raise Suppressed()
def kb(vk, flags=0, scan=0): return types.SimpleNamespace(vkCode=vk, flags=flags, scanCode=scan)
def ms(data=0, flags=0): return types.SimpleNamespace(mouseData=data, flags=flags)

def send(fn, msg, data):
    """Returns 'blocked' if the event was swallowed, else 'passed'."""
    try:
        fn(msg, data); return "passed"
    except Suppressed:
        return "blocked"

def make(mode="hold"):
    s = dict(vt.DEFAULTS); s["mode"] = mode; s["sounds"] = False; s["hotkey"] = dict(vt.DEFAULTS["hotkey"])
    ev = queue.Queue()
    e = vt.Engine(s, ev)
    e.kb_listener = FakeListener(); e.mouse_listener = FakeListener()
    e.model = types.SimpleNamespace(transcribe=lambda a, **k: (iter([types.SimpleNamespace(text=" Hello world.")]), None))
    e.device = "cpu"
    e.output = lambda text: out.append(text)
    e._sync_mouse_hook = lambda: None
    return e, ev
out = []
def drain(ev):
    items = []
    try:
        while True: items.append(ev.get_nowait()[0])
    except queue.Empty: return items
def audio(e, secs):
    for _ in range(int(secs * 10)): e._on_audio(np.full((vt.BLOCK, 1), 0.1, np.float32), vt.BLOCK, None, None)

ok = True
def check(name, cond):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name)

# ---- hold mode with Right Ctrl
e, ev = make("hold")
audio(e, 0.5)
check("talk key down is blocked from other apps", send(e._kb_filter, vt.WM_KEYDOWN, kb(0xA3)) == "blocked")
check("recording started", e.recording)
check("auto-repeat ignored", send(e._kb_filter, vt.WM_KEYDOWN, kb(0xA3)) == "blocked" and e.recording)
check("other keys pass through", send(e._kb_filter, vt.WM_KEYDOWN, kb(0x41)) == "passed")
check("our injected Ctrl+V passes through", send(e._kb_filter, vt.WM_KEYDOWN, kb(0xA2, flags=0x10)) == "passed")
check("injected copy of talk key passes and is ignored",
      send(e._kb_filter, vt.WM_KEYUP, kb(0xA3, flags=0x10)) == "passed" and e.recording)
audio(e, 1.0)
check("talk key up blocked + stops", send(e._kb_filter, vt.WM_KEYUP, kb(0xA3)) == "blocked" and not e.recording)
time.sleep(0.3)
evs = drain(ev)
check(f"pipeline events listening->working->typed ({evs})", ["listening", "working", "typed"] == [x for x in evs if x in ("listening","working","typed")])
check(f"text output with trailing space: {out}", out and out[-1] == "Hello world. ")

# ---- Esc cancels while recording (Esc itself not blocked)
send(e._kb_filter, vt.WM_KEYDOWN, kb(0xA3)); audio(e, 0.5)
check("Esc passes through", send(e._kb_filter, vt.WM_KEYDOWN, kb(0x1B)) == "passed")
check("Esc cancelled recording", not e.recording)
send(e._kb_filter, vt.WM_KEYUP, kb(0xA3)); drain(ev)

# ---- short tap ignored
send(e._kb_filter, vt.WM_KEYDOWN, kb(0xA3)); send(e._kb_filter, vt.WM_KEYUP, kb(0xA3))
check("short tap -> no job", e.jobs.qsize() == 0 and "ready_again" in drain(ev))

# ---- toggle mode
e, ev = make("toggle")
send(e._kb_filter, vt.WM_KEYDOWN, kb(0xA3)); send(e._kb_filter, vt.WM_KEYUP, kb(0xA3))
check("toggle: first tap starts and keeps recording", e.recording)
audio(e, 1.0)
send(e._kb_filter, vt.WM_KEYDOWN, kb(0xA3)); send(e._kb_filter, vt.WM_KEYUP, kb(0xA3))
check("toggle: second tap stops", not e.recording)
time.sleep(0.3); drain(ev)

# ---- capture a new keyboard key (F9) - both its down and up are swallowed
e, ev = make("hold")
e.begin_capture()
check("capture: key down swallowed", send(e._kb_filter, vt.WM_KEYDOWN, kb(0x78, scan=0x43)) == "blocked")
evs = list(ev.queue)
check(f"capture: new key reported {evs[-1]}", evs[-1][0] == "capture_done" and evs[-1][1]["name"] == "F9")
check("capture: key up swallowed too", send(e._kb_filter, vt.WM_KEYUP, kb(0x78)) == "blocked")
check("capture: not recording afterwards", not e.recording)
check("old key (Right Ctrl) now passes", send(e._kb_filter, vt.WM_KEYDOWN, kb(0xA3)) == "passed")
send(e._kb_filter, vt.WM_KEYUP, kb(0xA3))
e.end_capture(evs[-1][1])
check("settings saved with F9", vt.load_settings()["hotkey"]["vk"] == 0x78)

# ---- capture cancelled with Esc
e, ev = make("hold"); e.begin_capture()
send(e._kb_filter, vt.WM_KEYDOWN, kb(0x1B))
check("capture: Esc cancels, key unchanged", list(ev.queue)[-1] == ("capture_done", None) and e.s["hotkey"]["vk"] == 0xA3)

# ---- mouse side button
e, ev = make("hold"); e.begin_capture()
check("mouse move passes", send(e._mouse_filter, 0x200, ms()) == "passed")
check("left click passes during capture", send(e._mouse_filter, 0x201, ms()) == "passed")
check("X2 down captured + blocked", send(e._mouse_filter, vt.WM_XBUTTONDOWN, ms(2 << 16)) == "blocked")
check("X2 captured as Forward", e.s["hotkey"] == {"kind": "mouse", "button": "x2", "name": "Mouse Forward Button"})
check("X2 up blocked", send(e._mouse_filter, vt.WM_XBUTTONUP, ms(2 << 16)) == "blocked")
e.end_capture(e.s["hotkey"]); drain(ev)
audio(e, 0.4)
check("X2 press blocked (browser won't go forward) + records", send(e._mouse_filter, vt.WM_XBUTTONDOWN, ms(2 << 16)) == "blocked" and e.recording)
check("X1 (back) still passes", send(e._mouse_filter, vt.WM_XBUTTONDOWN, ms(1 << 16)) == "passed")
audio(e, 1.0)
check("X2 release stops", send(e._mouse_filter, vt.WM_XBUTTONUP, ms(2 << 16)) == "blocked" and not e.recording)
check("keyboard Right Ctrl passes when mouse is the talk key", send(e._kb_filter, vt.WM_KEYDOWN, kb(0xA3)) == "passed")
check("injected mouse passes", send(e._mouse_filter, vt.WM_XBUTTONDOWN, ms(2 << 16, flags=1)) == "passed")

# ---- not ready yet
e, ev = make("hold"); e.model = None
send(e._kb_filter, vt.WM_KEYDOWN, kb(0xA3))
check("model not loaded: no recording, toast shown, key still blocked", not e.recording and drain(ev)[-1] == "toast")

# ---- misc
check("clean_text keeps 'Thank you.'", vt.clean_text(" Thank you. ") == "Thank you.")
check("clean_text drops lone 'you'", vt.clean_text(" you") == "")
check("key_name map", vt.key_name(0xA3) == "Right Ctrl" and vt.key_name(0x7B) == "F12" and vt.key_name(0x41) == "Key 65")
print("\nALL PASS" if ok else "\nSOME FAILED")

# ---- where the text goes
print("\n-- output routing")
time.sleep(0.5); copied.clear()
e, ev = make("hold"); out.clear()
vt.foreground_info = lambda: (True, "TkTopLevel", "Turbo Yapulator")
send(e._kb_filter, vt.WM_KEYDOWN, kb(0xA3)); audio(e, 1.0); send(e._kb_filter, vt.WM_KEYUP, kb(0xA3)); time.sleep(0.3)
evs = drain(ev)
check(f"App window in front -> copied, not pasted ({evs[-1]}, out={out}, copied={copied})", "kept" in evs and not out and copied == ["Hello world."])
copied.clear(); vt.foreground_info = lambda: (False, "XLMAIN", "Excel")
send(e._kb_filter, vt.WM_KEYDOWN, kb(0xA3)); audio(e, 1.0); send(e._kb_filter, vt.WM_KEYUP, kb(0xA3)); time.sleep(0.3)
evs = list(ev.queue)
check(f"Excel -> copied AND pasted, no trailing space (copied={copied}, out={out})", out == ["Hello world."] and copied == ["Hello world."])
check(f"UI told it went to Excel ({evs[-1]})", evs[-1][0] == "typed" and evs[-1][3] == "Excel")
copied.clear(); vt.foreground_info = lambda: (False, "Chrome_WidgetWin_1", "Chrome")
send(e._kb_filter, vt.WM_KEYDOWN, kb(0xA3)); audio(e, 1.0); send(e._kb_filter, vt.WM_KEYUP, kb(0xA3)); time.sleep(0.3)
check(f"Chrome -> copied AND pasted with trailing space ({out[-1]!r}, {copied})", out[-1] == "Hello world. " and copied == ["Hello world. "])
# paste failure -> still on clipboard, UI says copied
copied.clear(); drain(ev)
def boom(t): raise RuntimeError("blocked")
e.output = boom
send(e._kb_filter, vt.WM_KEYDOWN, kb(0xA3)); audio(e, 1.0); send(e._kb_filter, vt.WM_KEYUP, kb(0xA3)); time.sleep(0.3)
check(f"paste blocked -> text still on clipboard, UI says copied", copied == ["Hello world. "] and drain(ev)[-1] == "kept")

# copy_text retries a locked clipboard and verifies by reading back
import importlib, types as _t
fake = _t.ModuleType("pyperclip"); state = {"clip": "", "fails": 2}
def fcopy(t):
    if state["fails"] > 0:
        state["fails"] -= 1; raise RuntimeError("OpenClipboard failed")
    state["clip"] = t
fake.copy = fcopy; fake.paste = lambda: state["clip"]
sys.modules["pyperclip"] = fake
importlib.reload(vt)
vt.copy_text("hi there")
check("copy_text retries a busy clipboard and leaves text on it", state["clip"] == "hi there")

# ---- pause (talk key behaves normally, capture still works)
print("\n-- pause")
e, ev = make("hold"); drain(ev)
e.set_paused(True)
check("paused: talk key passes through to apps", send(e._kb_filter, vt.WM_KEYDOWN, kb(0xA3)) == "passed")
check("paused: no recording", not e.recording)
send(e._kb_filter, vt.WM_KEYUP, kb(0xA3))
e.begin_capture()
check("paused: can still capture a new key", send(e._kb_filter, vt.WM_KEYDOWN, kb(0x78)) == "blocked")
e.end_capture(e.s["hotkey"]); send(e._kb_filter, vt.WM_KEYUP, kb(0x78))
e.set_paused(False)
audio(e, 0.4)
check("resumed: new key (F9) records again", send(e._kb_filter, vt.WM_KEYDOWN, kb(0x78)) == "blocked" and e.recording)
e.set_paused(True)
check("pausing mid-recording cancels it", not e.recording)
e.s["hotkey"] = {"kind": "mouse", "button": "x1", "name": "Mouse Back Button"}
check("paused: mouse talk button passes through", send(e._mouse_filter, vt.WM_XBUTTONDOWN, ms(1 << 16)) == "passed")
check("short version", vt.VERSION_SHORT == ".".join(vt.VERSION.split(".")[:2]))

# ---- moving data over from the old "Voice Typer" name
print("\n-- migration")
import shutil, tempfile
tmp = tempfile.mkdtemp()
for env in ("APPDATA", "LOCALAPPDATA"):
    os.environ[env] = os.path.join(tmp, env)
os.makedirs(os.path.join(tmp, "APPDATA", "Voice Typer"))
open(os.path.join(tmp, "APPDATA", "Voice Typer", "settings.json"), "w").write('{"theme": "Lava"}')
os.makedirs(os.path.join(tmp, "LOCALAPPDATA", "Voice Typer", "models", "hub", "models--x"))
open(os.path.join(tmp, "LOCALAPPDATA", "Voice Typer", "models", "hub", "models--x", "model.bin"), "w").write("weights")
os.makedirs(os.path.join(tmp, "LOCALAPPDATA", vt.APP))                  # new dir already exists (log file)
open(os.path.join(tmp, "LOCALAPPDATA", vt.APP, "turbo-yapulator.log"), "w").write("log")
vt.migrate_old_data()
check("settings moved to Turbo Yapulator", open(os.path.join(tmp, "APPDATA", vt.APP, "settings.json")).read() == '{"theme": "Lava"}')
check("downloaded model moved (no re-download)",
      os.path.exists(os.path.join(tmp, "LOCALAPPDATA", vt.APP, "models", "hub", "models--x", "model.bin")))
check("old folders cleaned up", not os.path.exists(os.path.join(tmp, "APPDATA", "Voice Typer"))
      and not os.path.exists(os.path.join(tmp, "LOCALAPPDATA", "Voice Typer")))
vt.migrate_old_data()
check("running it again is harmless", os.path.exists(os.path.join(tmp, "APPDATA", vt.APP, "settings.json")))
shutil.rmtree(tmp)
check("name + version match VERSION file", vt.APP == "Turbo Yapulator" and vt.VERSION == open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "VERSION")).read().strip())
print("\nALL PASS" if ok else "\nSOME FAILED")
