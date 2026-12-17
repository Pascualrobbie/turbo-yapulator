import re
import numpy as np
import os, sys, queue, time, types
os.environ["APPDATA"] = "/tmp/vt_t_app"; os.environ["LOCALAPPDATA"] = "/tmp/vt_t_local"
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
import numpy as np
import turbo_yapulator as vt
copied = []
vt.copy_text = lambda t: copied.append(t)
_real_watchdog = vt.Engine._watchdog
vt.Engine._watchdog = lambda self: None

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
vt.Engine._watchdog = lambda self: None   # reload brought the real one back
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
check("window shows the full version", "f\"v{VERSION}\"" in open(vt.__file__, encoding="utf-8").read())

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

# ---- v1.0.2: sleep / wake / display-change robustness
print("\n-- sleep & display scaling")
check("DPI 144 -> 150% scaling", vt.dpi_to_scaling(0, 144, 144, 1.0) == 1.5)
check("DPI error while waking keeps last good value", vt.dpi_to_scaling(-2147024809, 0, 0, 1.5) == 1.5)
check("DPI zero keeps last good value (no divide-by-zero)", vt.dpi_to_scaling(0, 0, 0, 2.0) == 2.0)
check("absurd DPI ignored", vt.dpi_to_scaling(0, 9999, 9999, 1.25) == 1.25)
d = vt.Debounce(3)
seq = [d.feed(1.0, 2.0), d.feed(1.0, 2.0), d.feed(2.0, 2.0), d.feed(1.0, 2.0), d.feed(1.0, 2.0), d.feed(1.0, 2.0)]
check(f"scaling change must hold before it's applied {seq}", seq == [False, False, False, False, False, True])
w = vt.WakeWatch()
ticks = [w.tick(t) for t in (0, 2, 4.1, 45, 47)]
check(f"sleep detected from a wall-clock jump {ticks}", ticks == [False, False, False, True, False])
check("restart: launcher exe", vt.restart_command(r"C:\Apps\Turbo Yapulator.exe", "x.py") == [r"C:\Apps\Turbo Yapulator.exe"])
check("restart: from source", vt.restart_command("/usr/bin/python3", "app/x.py")[1].endswith("app/x.py"))
check("only our exe can be ended", vt.is_our_exe(r"C:\A\Turbo Yapulator.exe") and vt.is_our_exe("Voice Typer.exe")
      and not vt.is_our_exe(r"C:\Windows\explorer.exe") and not vt.is_our_exe(None))
check("mic stall: no audio for 5 s", vt.audio_stalled(10.0, 5.0, True, True))
check("mic stall: stream stopped", vt.audio_stalled(10.0, 9.9, True, False))
check("mic fine", not vt.audio_stalled(10.0, 9.9, True, True) and not vt.audio_stalled(10.0, 0, False, False))

# scaling checker: bad readings, hidden windows, failures that used to leave the window broken
class FakeWin:
    def __init__(self, state="normal"):
        self._state, self.alpha, self.after_calls, self.fixes = state, 1, [], 0
    def winfo_exists(self): return True
    def state(self): return self._state
    def attributes(self, k, v): self.alpha = v
    def after(self, ms, fn): self.after_calls.append(ms)
    def _after_rescale(self): self.fixes += 1
class FakeST:
    window_widgets_dict = {}
    window_dpi_scaling_dict = {}
    update_loop_interval, loop_pause_after_new_scaling, update_loop_running = 100, 1500, True
    calls = []
    @classmethod
    def update_scaling_callbacks_for_window(cls, w):
        cls.calls.append(cls.window_dpi_scaling_dict[w])
        if cls.window_dpi_scaling_dict[w] == 3.0:
            raise ZeroDivisionError("library blew up mid-rescale")
fake_ctk = types.SimpleNamespace(ScalingTracker=FakeST)
win, hidden = FakeWin(), FakeWin("withdrawn")
FakeST.window_widgets_dict = {win: [], hidden: []}
FakeST.window_dpi_scaling_dict = {win: 1.5, hidden: 1.5}
readings = {"v": 1.0}
vt.install_dpi_guard(fake_ctk, read_fn=lambda w: readings["v"])
for _ in range(5):
    FakeST.check_dpi_scaling()
check("brief wrong scaling while waking is ignored (no shrink)", FakeST.window_dpi_scaling_dict[win] == 1.5 and not FakeST.calls)
readings["v"] = 1.5
for _ in range(10):
    FakeST.check_dpi_scaling()
check("goes back to normal without ever rescaling", not FakeST.calls)
readings["v"] = 2.0
for _ in range(8):
    FakeST.check_dpi_scaling()
check("a real scaling change is applied once it holds", FakeST.calls == [2.0] and win.fixes == 1 and win.alpha == 1)
check("hidden (tray) window is left alone", FakeST.window_dpi_scaling_dict[hidden] == 1.5)
readings["v"] = 3.0
for _ in range(8):
    FakeST.check_dpi_scaling()
check("a failed rescale no longer leaves the window see-through", win.alpha == 1 and win.fixes == 2)
n = len(win.after_calls)
FakeST.check_dpi_scaling()
check("checker keeps running after a failure", len(win.after_calls) == n + 1)

# watchdog: drive its loop with a fake clock
print("\n-- watchdog")
class FakeClock:
    def __init__(self): self.wall, self.mono, self.steps, self.plan = 1000.0, 50.0, 0, {}
    def time(self): return self.wall
    def monotonic(self): return self.mono
    def sleep(self, n):
        if n == 2:
            self.steps += 1
            if self.steps > 12: raise SystemExit
            self.wall += self.plan.get(self.steps, 2); self.mono += 2
real_time = vt.time
clock = FakeClock(); vt.time = clock
try:
    e, ev = make("hold")
    actions = []
    e.restart_hooks = lambda: actions.append("hooks")
    def fake_open(quiet=False):
        actions.append(f"mic(quiet={quiet})"); e.stream = types.SimpleNamespace(active=True); e.last_audio = clock.mono; return True
    e.open_mic = fake_open
    e.stream = types.SimpleNamespace(active=True); e.last_audio = clock.mono
    e.kb_listener = types.SimpleNamespace(is_alive=lambda: True)
    clock.plan = {3: 300}          # the PC sleeps for ~5 minutes during the 3rd wait
    try:
        _real_watchdog(e)
    except SystemExit:
        pass
    evs = drain(ev)
    check(f"after sleep: talk key + mic refreshed, window told ({actions[:2]}, woke in events)",
          actions[:2] == ["hooks", "mic(quiet=True)"] and "woke" in evs)
    # mic stream that went silent
    actions.clear(); clock.steps = 0; clock.plan = {}
    e.stream = types.SimpleNamespace(active=True); e.last_audio = clock.mono - 10
    try:
        _real_watchdog(e)
    except SystemExit:
        pass
    check(f"silent mic stream gets reopened ({actions[:1]})", actions[:1] == ["mic(quiet=True)"])
    # dead key listener
    actions.clear(); clock.steps = 0
    e.kb_listener = types.SimpleNamespace(is_alive=lambda: False)
    try:
        _real_watchdog(e)
    except SystemExit:
        pass
    check(f"dead talk-key listener gets restarted ({actions.count('hooks')}x)", "hooks" in actions)
    # no mic at login: keeps retrying quietly
    actions.clear(); clock.steps = 0
    e.kb_listener = types.SimpleNamespace(is_alive=lambda: True)
    e.stream = None
    def failing_open(quiet=False):
        actions.append(f"mic(quiet={quiet})"); return False
    e.open_mic = failing_open
    try:
        _real_watchdog(e)
    except SystemExit:
        pass
    check(f"missing mic retried quietly every ~6 s ({actions.count('mic(quiet=True)')} tries in 24 s)",
          3 <= actions.count("mic(quiet=True)") <= 5 and all(a == "mic(quiet=True)" for a in actions))
finally:
    vt.time = real_time
# ---- v1.1 themes
print("\n-- themes")
need = set(vt.build_palette("Modern", "Midnight"))
combos = [(st, c) for st in vt.STYLE_ORDER for c in vt.STYLES[st]["colors"]]
check(f"{len(vt.STYLES)} themes, {len(combos)} colour options, every one builds a full palette",
      len(vt.STYLES) == 15 and all(need <= set(vt.build_palette(st, c)) for st, c in combos))
at = vt.STYLES["Atomic Terminal"]["colors"]
check("Atomic Terminal comes in green, orange, red, blue and pink",
      all(c in at for c in ("Green", "Orange", "Red", "Blue", "Pink")))
check("unknown colour falls back to the theme's first", vt.build_palette("Atomic Terminal", "Nope")["color"] == "Green")
check("unknown theme falls back to Modern", vt.build_palette("Nope", None)["style"] == "Modern")
check("Modern keeps the v1.0 colour themes exactly",
      all(vt.build_palette("Modern", n)["accent"] == p["accent"] for n, p in vt.MODERN_COLORS.items()))
contrast = vt.contrast
weak = [(st, c) for st, c in combos
        if contrast(vt.build_palette(st, c)["text"], vt.build_palette(st, c)["card"]) < 4.5]
check(f"main text is readable on cards in every theme and colour {weak or ''}", not weak)
weak = [(st, c) for st, c in combos
        if contrast(vt.build_palette(st, c)["on_accent"], vt.build_palette(st, c)["accent"]) < 3]
check(f"button text is readable on buttons everywhere {weak or ''}", not weak)
words = {k for st in vt.STYLES.values() for k in st["words"]}
check("themes only reword things the app knows about", words <= set(vt.DEFAULT_WORDS))
bad = [(st, k) for st, sd in vt.STYLES.items() for k, v in sd["words"].items()
       if "{" in v and not set(re.findall(r"{(\w+)}", v)) <= set(re.findall(r"{(\w+)}", vt.DEFAULT_WORDS[k]))]
check(f"theme wording only uses placeholders the app fills in {bad or ''}", not bad)
packs = {st.get("sounds", "soft") for st in vt.STYLES.values()}
snd = {(pk, k): vt.synth_sound(pk, k) for pk in packs for k in ("start", "stop", "done", "cancel")}
check(f"{len(packs)} sound packs, every sound short, finite and not too loud",
      all(w is None or (len(w) / 44100 <= 1.2 and np.isfinite(w).all() and np.abs(w).max() <= 0.6)
          for w in snd.values()) and all(snd[(pk, k)] is not None for pk in packs for k in ("start", "stop", "cancel")))
img = vt.make_tray_image("#ff7a1a")
weak = [(st, c) for st, c in combos
        if contrast(vt.build_palette(st, c)["head_dim"], vt.build_palette(st, c)["bg"]) < 3]
check(f"version number in the header is readable in every theme and colour {weak or ''}", not weak)
weak = [(st, c) for st, c in combos
        if contrast(vt.build_palette(st, c)["head"], vt.build_palette(st, c)["bg"]) < 4.5]
check(f"app name in the header is readable in every theme and colour {weak or ''}", not weak)
check("tray icon takes the theme colour", img.size == (64, 64) and img.getpixel((10, 32))[:3] == (255, 122, 26))
# ---- v1.1 slower-PC and no-GPU handling
print("\n-- slower PCs")
def rec(rel):  # one SYSTEM_LOGICAL_PROCESSOR_INFORMATION record (x64 layout, 32 bytes)
    return (1).to_bytes(8, "little") + rel.to_bytes(4, "little") + bytes(20)
raw = rec(0) + rec(2) + rec(0) + rec(3) + rec(0) + rec(0) + rec(1)
check("counts real CPU cores from Windows' processor list", vt.count_core_records(raw, 32) == 4)
check("Whisper threads = real cores, 1 to 8", [vt.whisper_threads(n) for n in (0, 1, 2, 4, 6, 16)] == [1, 1, 2, 4, 6, 8])
check("fallback core guess never returns 0", vt.physical_cores() >= 1)
check("CPU uses int8 when it can", vt.pick_compute("cpu", {"int8", "int8_float32", "float32"}) == "int8")
check("old CPU without int8 falls back to float32", vt.pick_compute("cpu", {"float32"}) == "float32")
check("modern graphics card uses float16", vt.pick_compute("cuda", {"float16", "int8_float16", "int8", "float32"}) == "float16")
check("GTX 10-series (no fast float16) uses int8 instead of giving up on the GPU",
      vt.pick_compute("cuda", {"int8", "int8_float32", "float32"}) == "int8")
check("Accurate: small.en on CPU, large-v3-turbo on GPU",
      (vt.pick_model("auto", "accurate", "cpu"), vt.pick_model("auto", "accurate", "cuda")) == ("small.en", "large-v3-turbo"))
check("Fast: base.en on CPU, small.en on GPU",
      (vt.pick_model("auto", "fast", "cpu"), vt.pick_model("auto", "fast", "cuda")) == ("base.en", "small.en"))
check("a model named in the settings file wins", vt.pick_model("medium.en", "fast", "cpu") == "medium.en")

e, ev = make("hold"); drain(ev)
e.recording = False; e.start(); audio(e, 1.0)
held = []
e.jobs = types.SimpleNamespace(put=held.append)
e.stop()
check("letting go of the key hands raw blocks to the worker (no joining inside the key hook)",
      len(held) == 1 and isinstance(held[0], list) and len(held[0]) >= 10)

# load requests: a stale one is skipped, so quick Speed flips don't load two models
e, ev = make("hold")
loads = []
e._load_model_locked = lambda: loads.append(e.load_gen)
e.load_gen = 5
e._load_model(gen=4); e._load_model(gen=5)
check("an outdated model load is skipped, the newest one runs", loads == [5])

# graphics card fails mid-session: reload on CPU and still deliver the text
e, ev = make("hold"); drain(ev); out.clear()
calls = {"n": 0}
def flaky(a, **k):
    calls["n"] += 1
    raise RuntimeError("CUDA failed with error out of memory")
e.model = types.SimpleNamespace(transcribe=flaky); e.device = "cuda"
def fake_reload(gen=None):
    e.model = types.SimpleNamespace(transcribe=lambda a, **k: (iter([types.SimpleNamespace(text=" Saved by the CPU.")]), None))
    e.device = "cpu"
e._load_model = fake_reload
e.jobs.put([np.full(16000, 0.1, np.float32)])
deadline = time.time() + 5
while time.time() < deadline and not out:
    time.sleep(0.05)
evs = drain(ev)
check("GPU failure mid-dictation switches to CPU and still pastes the text",
      e.force_cpu and out and out[-1].startswith("Saved by the CPU.") and "toast" in evs)

# slow-PC tip: three slow short dictations on CPU in Accurate mode
e, ev = make("hold"); drain(ev)
for t in (5.2, 6.0, 4.8):
    e._note_speed(t, 4.0)
check("three slow short dictations suggest the Fast setting once", drain(ev).count("slow_pc") == 1)
for t in (5.2, 6.0, 4.8):
    e._note_speed(t, 30.0)
check("long recordings don't count as slow", "slow_pc" not in drain(ev))
e.s["speed"] = "fast"
for t in (9, 9, 9):
    e._note_speed(t, 3.0)
check("no tip once Fast is on", "slow_pc" not in drain(ev))

# 10-minute cap (checked by the watchdog)
e, ev = make("hold"); drain(ev)
e.recording = True; e.frames = [np.zeros(1600, np.float32)] * 20; e.rec_started = 0.0
stopped = []
e.stop = lambda cancel=False: stopped.append(cancel)
class Clock2:
    n = 0
    def monotonic(self): return 10_000.0
    def time(self): return 10_000.0 + Clock2.n
    def sleep(self, secs):
        Clock2.n += 2
        if Clock2.n > 4: raise SystemExit
e.kb_listener = types.SimpleNamespace(is_alive=lambda: True); e.stream = object(); e.last_audio = 10_000.0
real_time = vt.time; vt.time = Clock2()
try:
    try:
        _real_watchdog(e)
    except SystemExit:
        pass
finally:
    vt.time = real_time
check("a recording stops by itself after 10 minutes", stopped and stopped[0] is False and "toast" in drain(ev))
# the real loading code, with a stand-in for the Whisper model
import faster_whisper
made = []
class StandInModel:
    def __init__(self, name, **kw):
        made.append((name, kw)); self.warm = None
    def transcribe(self, audio, **kw):
        self.warm = kw; return iter([]), None
real_wm = faster_whisper.WhisperModel
faster_whisper.WhisperModel = StandInModel
real_gpu = vt.nvidia_gpu_present
vt.nvidia_gpu_present = lambda: False
try:
    for speed, want in (("accurate", "small.en"), ("fast", "base.en")):
        e, ev = make("hold"); drain(ev); made.clear()
        e.s["speed"] = speed
        e._model_cached = staticmethod(lambda name: True)
        e._load_model_locked()
        name, kw = made[-1]
        evs = drain(ev)
        check(f"{speed}: loads {want} on CPU with {kw.get('compute_type')}, {kw.get('cpu_threads')} threads",
              name == want and kw["device"] == "cpu" and kw["compute_type"] in ("int8", "int8_float32", "float32")
              and 1 <= kw["cpu_threads"] <= 8 and "ready" in evs and e.model_name == want)
    w = e.model.warm
    check("warm-up is one quick pass (greedy, no retries, few words)",
          w["beam_size"] == 1 and w["temperature"] == 0.0 and w["max_new_tokens"] <= 16)
finally:
    faster_whisper.WhisperModel = real_wm
    vt.nvidia_gpu_present = real_gpu
print("\nALL PASS" if ok else "\nSOME FAILED")
