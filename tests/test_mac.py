"""The macOS code paths, run on Linux with stand-ins for macOS's Quartz/AppKit modules.

Covers: the talk key through the event tap (regular keys, modifier keys, mouse buttons, capture,
Esc, auto-repeat, our own Cmd+V), the tap switching itself back on, Cmd+V, the app in front,
Accessibility and microphone permission handling, and the watchdog starting the key watcher
once permission is given.
"""
import os, sys, types, time, queue, threading, importlib
os.environ["APPDATA"] = "/tmp/vt_mac_appdata"; os.environ["LOCALAPPDATA"] = "/tmp/vt_mac_local"
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
import numpy as np

# ---- stand-in Quartz
posted = []
class Ev:
    def __init__(self, etype, code=0, flags=0, pid=0, button=0, repeat=0):
        self.etype, self.fields, self.flags = etype, {9: code, 41: pid, 3: button, 8: repeat}, flags
Q = types.ModuleType("Quartz")
Q.kCGKeyboardEventKeycode, Q.kCGEventSourceUnixProcessID, Q.kCGMouseEventButtonNumber = 9, 41, 3
Q.kCGKeyboardEventAutorepeat = 8
Q.kCGEventFlagMaskCommand, Q.kCGHIDEventTap = 0x100000, 0
Q.CGEventGetIntegerValueField = lambda ev, field: ev.fields.get(field, 0)
Q.CGEventGetFlags = lambda ev: ev.flags
Q.CGEventCreateKeyboardEvent = lambda src, code, down: {"code": code, "down": down}
Q.CGEventSetFlags = lambda ev, flags: ev.__setitem__("flags", flags)
Q.CGEventPost = lambda tap, ev: posted.append(dict(ev))
enabled = []
Q.CGEventTapEnable = lambda tap, on: enabled.append(on)
sys.modules["Quartz"] = Q

import turbo_yapulator as vt
vt.IS_MAC = True                       # the module's Mac branches check this at call time
_real_watchdog = vt.Engine._watchdog
vt.Engine._watchdog = lambda self: None
vt.copy_text = lambda t: None

ok = True
def check(name, cond):
    global ok
    print(("PASS " if cond else "FAIL ") + name)
    ok = ok and bool(cond)

def make(mode="hold", hotkey=None):
    ev = queue.Queue()
    s = dict(vt.DEFAULTS, mode=mode, sounds=False)
    s["hotkey"] = hotkey or {"kind": "key", "vk": 61, "name": "Right Option"}
    e = vt.Engine(s, ev)
    e.model = object()
    e.save = lambda *a: None
    return e, ev

def drain(ev):
    out = []
    while True:
        try:
            out.append(ev.get_nowait()[0])
        except queue.Empty:
            return out

vt.save_settings = lambda s: None

print("-- talk key through the macOS event tap")
e, ev = make()
r1 = e._mac_event(vt.MAC_FLAGS_CHANGED, Ev(12, code=61, flags=0x80040))      # Right Option down
check("Right Option (a modifier) starts recording and still passes through", e.recording and r1 is False)
r2 = e._mac_event(vt.MAC_FLAGS_CHANGED, Ev(12, code=61, flags=0x0))           # released
check("letting go of Right Option stops it", not e.recording and r2 is False)
e, ev = make()
e._mac_event(vt.MAC_FLAGS_CHANGED, Ev(12, code=58, flags=0x80020))            # LEFT Option down
check("Left Option is a different key: ignored", not e.recording)
e, ev = make(hotkey={"kind": "key", "vk": 105, "name": "F13"})
down = e._mac_event(vt.MAC_KEY_DOWN, Ev(10, code=105))
rep = e._mac_event(vt.MAC_KEY_DOWN, Ev(10, code=105, repeat=1))
check("a regular talk key (F13) is swallowed and starts recording", down is True and e.recording)
check("auto-repeat while holding doesn't restart anything", rep is True and e.recording)
up = e._mac_event(vt.MAC_KEY_UP, Ev(11, code=105))
check("its key-up is swallowed too and stops recording", up is True and not e.recording)
other = e._mac_event(vt.MAC_KEY_DOWN, Ev(10, code=0))
check("other keys pass through untouched", other is False)
mine = e._mac_event(vt.MAC_KEY_DOWN, Ev(10, code=105, pid=os.getpid()))
check("our own key events (Cmd+V) are ignored", mine is False and not e.recording)

e, ev = make()
e._mac_event(vt.MAC_FLAGS_CHANGED, Ev(12, code=61, flags=0x40))
drain(ev)
esc = e._mac_event(vt.MAC_KEY_DOWN, Ev(10, code=53))
check("Esc while recording cancels (and still reaches the app)", not e.recording and esc is False
      and "ready_again" in drain(ev))

e, ev = make(mode="toggle")
for flags in (0x40, 0, 0x40, 0):
    e._mac_event(vt.MAC_FLAGS_CHANGED, Ev(12, code=61, flags=flags))
    if flags:
        state = e.recording
check("tap mode: first tap starts, second tap stops", not e.recording)

e, ev = make()
e.paused = True
p = e._mac_event(vt.MAC_FLAGS_CHANGED, Ev(12, code=61, flags=0x40))
check("paused: the talk key does nothing", not e.recording and p is False)

print("-- choosing a new talk key")
e, ev = make(); drain(ev)
e.begin_capture = lambda: setattr(e, "capturing", True)
e.capturing = True
swallow = e._mac_event(vt.MAC_KEY_DOWN, Ev(10, code=0))
names = [x for x in iter(lambda: ev.get_nowait() if not ev.empty() else None, None)]
hk = [a for a in names if a[0] == "capture_done"]
check("capture takes the next key and names it (A)", swallow and hk and hk[0][1] == {"kind": "key", "vk": 0, "name": "A"})
check("...without starting a recording", not e.recording)
e._mac_event(vt.MAC_KEY_UP, Ev(11, code=0))
check("...and its key-up is swallowed, still no recording", not e.recording)
e, ev = make(); e.capturing = True
e._mac_event(vt.MAC_FLAGS_CHANGED, Ev(12, code=54, flags=0x100010))       # Right Command
got = [a for a in list(ev.queue) if a[0] == "capture_done"]
check("capture works with a modifier key (Right Command)", got and got[0][1]["name"] == "Right Command")
e, ev = make(); e.capturing = True
e._mac_event(vt.MAC_KEY_DOWN, Ev(10, code=53))
got = [a for a in list(ev.queue) if a[0] == "capture_done"]
check("Esc cancels choosing", got and got[0][1] is None and not e.capturing)
e, ev = make(); e.capturing = True
e._mac_event(vt.MAC_FLAGS_CHANGED, Ev(12, code=57, flags=0x10000))         # Caps Lock: not offered
check("Caps Lock isn't taken as a talk key", e.capturing)

print("-- mouse buttons")
e, ev = make(); e.capturing = True
e._mac_event(vt.MAC_OTHER_DOWN, Ev(25, button=3))
got = [a for a in list(ev.queue) if a[0] == "capture_done"]
check("mouse back button can be the talk key", got and got[0][1] == {"kind": "mouse", "button": "x1",
                                                                   "name": "Mouse Back Button"})
e, ev = make(hotkey={"kind": "mouse", "button": "middle", "name": "Middle Mouse"})
d = e._mac_event(vt.MAC_OTHER_DOWN, Ev(25, button=2))
check("middle button press starts and is swallowed", d is True and e.recording)
u = e._mac_event(vt.MAC_OTHER_UP, Ev(26, button=2))
check("release stops", u is True and not e.recording)
n = e._mac_event(vt.MAC_OTHER_DOWN, Ev(25, button=7))
check("unknown buttons pass through", n is False)

print("-- the tap itself")
calls = []
tap = vt.MacTap(lambda t, ev: calls.append(t) or True)
tap.tap = "TAP"
back = tap._callback(None, 0xFFFFFFFE, "EV", None)
check("macOS pausing a slow tap: it's switched back on, event passes", back == "EV" and enabled[-1] is True)
check("handler True swallows the event", tap._callback(None, 10, "EV", None) is None)
tap2 = vt.MacTap(lambda t, ev: 1 / 0)
check("a crash in the handler never blocks the key", tap2._callback(None, 10, "EV", None) == "EV")
check("a tap that couldn't start reports itself as not alive", not vt.MacTap(lambda *a: False).is_alive())

print("-- paste, app in front, permissions")
posted.clear()
vt.send_cmd_v()
check("Cmd+V = V key (code 9) down then up, with Command held",
      [(p["code"], p["down"], p["flags"]) for p in posted] == [(9, True, 0x100000), (9, False, 0x100000)])
e, ev = make()
vt.mac_trusted = lambda prompt=False: False
try:
    e.output("hello")
    raised = False
except RuntimeError:
    raised = True
check("no Accessibility: doesn't press keys, keeps it on the clipboard and says why",
      raised and "toast" in drain(ev) and not posted[2:])
vt.mac_trusted = lambda prompt=False: True
posted.clear(); e.output("hello")
check("with Accessibility it presses Cmd+V", len(posted) == 2)

AppKit = types.ModuleType("AppKit")
objc = types.ModuleType("objc")
class Pool:
    def __enter__(self): return self
    def __exit__(self, *a): return False
objc.autorelease_pool = Pool
class App:
    def __init__(self, pid, bid, name): self.p, self.b, self.n = pid, bid, name
    def processIdentifier(self): return self.p
    def bundleIdentifier(self): return self.b
    def localizedName(self): return self.n
front = {"app": App(4242, "com.microsoft.Excel", "Microsoft Excel")}
class WS:
    def frontmostApplication(self): return front["app"]
AppKit.NSWorkspace = types.SimpleNamespace(sharedWorkspace=lambda: WS())
sys.modules["AppKit"], sys.modules["objc"] = AppKit, objc
check("Excel in front reports XLMAIN (so no trailing space in cells)",
      vt.foreground_info() == (False, "XLMAIN", "Microsoft Excel"))
front["app"] = App(os.getpid(), "com.pascualrobbie.turboyapulator", "Turbo Yapulator")
check("our own window in front is recognised (copy only, no paste)", vt.foreground_info()[0] is True)
front["app"] = None
check("nothing in front: no crash", vt.foreground_info() == (False, "", ""))

print("-- permissions flow")
resets = []
vt.mac_reset_permission = lambda service: resets.append(service)
asked = []
vt.mac_trusted = lambda prompt=False: asked.append(prompt) or False
e, ev = make(); drain(ev)
started = e.start_hooks()
errs = [a for a in list(ev.queue)]
check("no Accessibility yet: asks macOS once and shows the Open step", started is False and True in asked
      and any(a[0] == "error" and a[1] == "trust" for a in errs))
e.start_hooks()
check("...and doesn't nag with macOS's dialog again", asked.count(True) == 1)
check("first launch of this version clears a stuck Accessibility entry first, once", resets == ["Accessibility"])
e2, ev2 = make(); e2.s["mac_reset_access"] = vt.VERSION; resets.clear()
e2.start_hooks()
check("...but not again on later launches", resets == [])

class FakeTap:
    def __init__(self, handler): self.handler, self.alive = handler, False
    def start(self): self.alive = True
    def is_alive(self): return self.alive
    def stop(self): self.alive = False
vt.MacTap = FakeTap
vt.mac_trusted = lambda prompt=False: True
drain(ev)
check("once allowed, the key watcher starts and the warning clears", e.start_hooks() and "hook_ok" in drain(ev)
      and isinstance(e.kb_listener, FakeTap))

# the watchdog notices permission given later
e, ev = make()
trusted = {"v": False}
vt.mac_trusted = lambda prompt=False: trusted["v"]
e.start_hooks(); drain(ev)
class Clock:
    t = 1000.0
    def monotonic(self): return Clock.t
    def time(self): return Clock.t
    def sleep(self, s):
        Clock.t += s
        if Clock.t > 1012: raise SystemExit
        if Clock.t > 1005: trusted["v"] = True
e.stream = object(); e.last_audio = 1000.0; e.last_sound = 1000.0
e.open_mic = lambda quiet=False: True
vt.time, real_time = Clock(), vt.time
try:
    try:
        _real_watchdog(e)
    except SystemExit:
        pass
finally:
    vt.time = real_time
check("watchdog starts the key watcher as soon as Accessibility is switched on",
      isinstance(e.kb_listener, FakeTap) and e.kb_listener.alive and "hook_ok" in drain(ev))

print("-- microphone permission")
status = {"v": 2}
vt.mac_mic_status = lambda: status["v"]
e, ev = make(); drain(ev); resets.clear()
def after_reset(service):
    resets.append(service); status["v"] = 0          # macOS forgets the old 'no' and will ask again
vt.mac_reset_permission = after_reset
e._mac_mic_check()
check("a 'denied' left by an older copy is cleared once, so macOS asks again", resets == ["Microphone"]
      and e.mic_status == 0 and "mic_blocked" not in drain(ev))
status["v"] = 2; e._mac_mic_check()
check("...only once per version; still denied after that = show the Open step", resets == ["Microphone"]
      and "mic_blocked" in drain(ev))
status["v"] = 3; e._mac_mic_check()
check("allowed: nothing to do", e.mic_status == 3 and drain(ev) == [])

# watchdog: waiting for an answer never reopens the mic (reopening = asking again); reopens once when allowed
e, ev = make(); drain(ev)
reopens = []
def fake_open(quiet=False):          # like the real one: re-reads the permission before opening
    reopens.append(1); e.mic_status = status["v"]; return True
e.open_mic = fake_open
e.mic_status = 0; status["v"] = 0
e.kb_listener = FakeTap(None) if "FakeTap" in globals() else None
class Clock3:
    t = 5000.0
    def monotonic(self): return Clock3.t
    def time(self): return Clock3.t
    def sleep(self, s_):
        Clock3.t += s_
        if Clock3.t > 5030: raise SystemExit
        if Clock3.t > 5020:
            status["v"] = 3
e.stream = object(); e.last_audio = 1e12; e.last_sound = 5000.0
vt.time, real_time = Clock3(), vt.time
try:
    try:
        _real_watchdog(e)
    except SystemExit:
        pass
finally:
    vt.time = real_time
check("while macOS is still asking, the mic isn't reopened (no repeat prompts)", len(reopens) <= 1)
check("once allowed, it's reopened exactly once and the warning clears", reopens == [1] and "mic_allowed" in drain(ev))
e, ev = make(); drain(ev)
e.jobs.put([np.zeros(1600, np.float32)] * 10)
time.sleep(0.5)
check("a Mac recording of pure silence (mic blocked) says so instead of 'didn't catch anything'",
      "mic_blocked" in drain(ev))

print("-- names and defaults")
check("default talk key on a Mac is Right Option", vt.key_name(61) == "Right Option")
check("key names: F13, Return, A, keypad", [vt.key_name(c) for c in (105, 36, 0, 83)] == ["F13", "Return", "A", "Keypad 1"])
check("typing keys get the 'won't type elsewhere' note, modifiers don't",
      vt.key_types_text(0) and vt.key_types_text(49) and not vt.key_types_text(61) and not vt.key_types_text(105))
check("Mac fonts stand in for Windows ones", vt.font_family("Segoe UI") == "Helvetica Neue"
      and vt.font_family("Consolas") == "Menlo" and vt.font_family("VT323") == "VT323")

print("\nALL PASS" if ok else "\nSOME FAILED")
sys.exit(0 if ok else 1)
