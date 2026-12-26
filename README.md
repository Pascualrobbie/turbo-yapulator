<div align="center">

# Turbo Yapulator

**Hold a key. Yap. Let go.** Your words get typed wherever your cursor is.

Push-to-talk dictation for Windows and Mac that runs entirely on your own computer.
It's free, private, and works offline. Powered by a genuine retro encabulator.

![Turbo Yapulator in the Modern, Atomic Terminal and Comic Book themes](docs/screenshots/hero.png)

</div>

---

## What it does

Click into any text box: Discord, Chrome, Word, Excel, a game chat, Unity, anything. Then **hold Right Ctrl and talk**. When you let go, your words are typed right there, with punctuation and capital letters added for you. The text also stays on your clipboard, so you can paste it again anywhere.

- 🎙️ **Any talk key.** Pick any keyboard key or a mouse side button. Use hold-to-talk, or tap to start and tap again to stop. **Esc** cancels.
- 🔒 **Private.** Speech recognition ([Whisper](https://github.com/openai/whisper)) runs locally. Your audio never leaves your PC.
- 🧲 **Lives in the system tray.** Close the window and it keeps running by the clock. The icon turns **red** while it's listening. (On a Mac it stays in the Dock.)
- 🍎 **Mac version too.** One app for Apple Silicon and Intel Macs. Hold **Right Option** and talk.
- 🎨 **15 themes with personality.** Each one has its own font, sounds and wording, and comes in several colours. Atomic Terminal, Arcade, Typewriter, Top Secret and more.
- 🐢 **Runs on modest PCs.** No graphics card needed. On a slower PC, **Settings > Speed > Fast** switches to a smaller model that's about 3x quicker.
- ⚡ **GPU boost.** Got an NVIDIA card? One click switches to a bigger, faster, more accurate model.
- 📋 **Knows where your text went.** "Pasted into Excel", for example. A Copy button keeps your last dictation handy.

## How it works

```mermaid
flowchart LR
    A["🎙️ Hold your talk key"] --> B["Mic audio<br/>(only kept while held)"]
    B --> C["Whisper speech-to-text<br/>on your own PC"]
    C --> D["📋 Text goes on<br/>your clipboard"]
    D --> E["⌨️ Ctrl+V into the app<br/>you're typing in"]
```

1. While the app is open, it listens for your **talk key** and keeps the key to itself, so it never reaches other apps.
2. When you press the key, it starts recording. It also keeps a third of a second from just *before* you pressed, so your first word isn't clipped.
3. When you let go, the recording goes through **[faster-whisper](https://github.com/SYSTRAN/faster-whisper)** on your CPU (`small.en`, or `base.en` with Speed set to Fast), or on your NVIDIA GPU (`large-v3-turbo`) with GPU boost. Silence is skipped automatically. The app uses one thread per real CPU core and the fastest number format your CPU or graphics card supports.
4. The text is put on your **clipboard** and pasted with **Ctrl+V** into whatever window has focus. If the app's own window is in front, the text is only copied, because there's nothing to paste into.

## Themes

![All 15 themes](docs/screenshots/themes.png)

A theme changes more than colours: each one has its own font, sound effects, corner shapes and way of talking. Atomic Terminal types its status out on a green screen, Arcade keeps a hi-score for your fastest dictation, Top Secret blacks out your last dictation until you hover over it, and Encabulator explains what it's doing in technobabble.

Every theme also comes in several colours. Here's Atomic Terminal:

![Atomic Terminal in green, amber, orange, red, blue, pink and white](docs/screenshots/atomic-colors.png)

Pick a **Theme** and a **Color** in **Settings**. The change is instant, and each theme remembers the colour you gave it.

## Settings, help and the tray

![Settings, Help and Paused](docs/screenshots/tabs.png)

The tray icon shows what the app is doing at a glance:

![Tray icon states](docs/screenshots/tray-icons.png)

**Click** the tray icon to open the window. **Right-click** it to pause the talk key (handy for gaming), toggle Start with Windows, restart, or quit.

## Download and install

Pick the download for your computer on the [**Releases**](../../releases) page:

| Computer | Download | Latest |
|---|---|---|
| Windows 10 or 11 | `Turbo.Yapulator.vX.Y.Z.zip` | [v1.1.0](../../releases/tag/v1.1.0) |
| Mac (macOS 11 or newer, Apple Silicon or Intel) | `Turbo.Yapulator.vX.Y.Z.Mac.zip` | [v1.2.0 Mac](../../releases/tag/v1.2.0-mac) |

### Windows

1. Download **`Turbo.Yapulator.vX.Y.Z.zip`** from the [Windows release](../../releases/tag/v1.1.0).
2. Unzip the whole folder somewhere permanent, for example `Documents\Turbo Yapulator`.
3. Double-click **`Turbo Yapulator.exe`**. Nothing else needs to be installed, because Python is built in.
   - Windows may say *"Windows protected your PC"*, because the app isn't from a known publisher. Click **More info**, then **Run anyway**.
4. The first time, it downloads the speech model (about 500 MB). After that it works offline.

**Requirements:** Windows 10 or 11 (64-bit) and a microphone. An NVIDIA GPU is optional.

### Mac

1. Download **`Turbo.Yapulator.vX.Y.Z.Mac.zip`** from the [Mac release](../../releases/tag/v1.2.0-mac) and unzip it.
2. Drag **Turbo Yapulator.app** into **Applications**.
3. Open **Terminal**, paste these lines and press Return. The app isn't signed by Apple, so macOS blocks it until you do; the last two lines clear permissions an older version may have left stuck:
   ```bash
   xattr -cr /Applications/Turbo\ Yapulator.app
   tccutil reset Accessibility com.pascualrobbie.turboyapulator
   tccutil reset Microphone com.pascualrobbie.turboyapulator
   ```
4. Open the app. Allow the **Microphone**, and switch on **Accessibility** when it asks (its **Open** button takes you there). Accessibility is how it hears your talk key and pastes for you.
5. Hold **Right Option** and talk. The first time, it downloads the speech model (about 500 MB).

**Requirements:** macOS 11 (Big Sur) or newer, Apple Silicon or Intel, and a microphone. Full steps are in `READ ME FIRST.txt` inside the zip.

## FAQ

<details>
<summary><b>Nothing showed up where I was typing</b></summary>

Click into the text box first, then talk. If the Turbo Yapulator window itself was in front, the text was copied instead, so press **Ctrl+V** where you want it. Your last dictation is always on the Home tab with a **Copy** button.
</details>

<details>
<summary><b>I can't see the tray icon</b></summary>

Windows 11 hides new tray icons. Click the **^** arrow by the clock, then drag the Turbo Yapulator icon onto the taskbar.
</details>

<details>
<summary><b>Some apps won't take the text</b></summary>

Windows only lets apps running as Administrator receive text from apps that also run as Administrator. Right-click `Turbo Yapulator.exe` and choose **Run as administrator**.
</details>

<details>
<summary><b>It's acting weird after sleep</b></summary>

Since v1.1 the app reconnects the talk key and mic by itself when the PC wakes up, and keeps its window at the right size. If anything still looks off, right-click the tray icon and choose **Restart**. If it ever freezes, just open it again: it offers to close the stuck copy and start fresh.
</details>

<details>
<summary><b>I need my talk key back for a moment</b></summary>

Right-click the tray icon and choose **Pause talk key**. It works like a normal key until you resume.
</details>

<details>
<summary><b>Where are my settings and files?</b></summary>

- Settings: `%APPDATA%\Turbo Yapulator\settings.json`
- Speech models, GPU files and the log: `%LOCALAPPDATA%\Turbo Yapulator\`

Delete those folders to remove everything.
</details>

## What's new

See [`docs/CHANGELOG.txt`](docs/CHANGELOG.txt).

---

## For developers

<details>
<summary>Project layout, building a release, and tests</summary>

### Layout
| Path | What |
|---|---|
| `app/turbo_yapulator.py` | The whole app: engine (mic, low-level key/mouse hooks, Whisper, paste), UI (CustomTkinter), tray (pystray) |
| `app/*.png, *.ico` | Window and tray icons (`tools/make_icon.py`, `tools/make_tray_icons.py`) |
| `launcher/` | `Turbo Yapulator.exe`: a tiny C launcher that runs the bundled Python with no console window |
| `tools/build_release.sh` | One-command release build (cross-compiles from Linux) |
| `tools/check_dlls.py` | Fails the build if any bundled binary needs a DLL that isn't shipped |
| `tools/make_notices.py`, `licenses/` | Builds `THIRD-PARTY-NOTICES.txt` from what's actually bundled (license texts the wheels don't ship are in `licenses/`) |
| `app/fonts/` | Theme fonts (SIL Open Font License, Special Elite: Apache 2.0), loaded privately by the app |
| `tools/make_readme_images.py` | Builds the README images from the two preview scripts' screenshots |
| `tests/test_engine.py` | Hotkey hooks, recording, paste routing, pause, clipboard and data-migration tests (no Windows needed) |
| `tests/preview_ui.py` | Renders the real UI with a fake mic, model and tray, and screenshots tabs and tray behaviour |
| `tests/preview_themes.py` | Screenshots every theme (home, listening, settings) and every Atomic Terminal colour |
| `docs/` | End-user `Read me.txt` and `CHANGELOG.txt` (shipped in the zip) and the README images |

### Build a release (Ubuntu 24.04)
```bash
sudo apt install mingw-w64 zip python3-pip python3.12
tools/build_release.sh           # -> dist/Turbo Yapulator vX.Y.Z.zip
```
The script does the following:
1. Fetches a Windows CPython 3.12 (python-build-standalone, via `uv`).
2. Installs the pinned `win_amd64` wheels.
3. Compiles the launcher with the version from `VERSION`.
4. Trims the folder and checks every DLL dependency.
5. Zips the result.

### Build the Mac app (also on Ubuntu)
```bash
pip install cairocffi pillow
tools/build_mac.sh               # -> dist/Turbo Yapulator vX.Y.Z Mac.zip (universal: Apple Silicon + Intel)
```
`tools/mac_bundle.py` uses macOS Python builds and wheels for both chips, joins each pair of binaries
into one universal file (like Apple's `lipo`, without changing their signatures), writes `Info.plist`
and the icon, then checks every binary: both chips present, Apple Silicon parts signed, every library
found. The app's executable is Python itself; a startup hook runs `Contents/Resources/start.py`.
It isn't signed by Apple, so first-time users run `xattr -cr` once (see `docs/Read me (Mac).txt`).

### Tests
```bash
python3 -m venv .venv && .venv/bin/pip install faster-whisper==1.2.1 customtkinter numpy sounddevice pynput pyperclip pystray pillow
.venv/bin/python tests/test_engine.py
.venv/bin/python tests/test_mac.py     # the macOS code paths, with stand-ins for Quartz/AppKit
DISPLAY=:99 .venv/bin/python tests/preview_ui.py   # needs an X server (e.g. Xvfb), xdotool and ImageMagick
DISPLAY=:99 .venv/bin/python tests/preview_themes.py   # the theme fonts must be visible to fontconfig (copy app/fonts to ~/.fonts)
DISPLAY=:99 .venv/bin/python tests/preview_mac.py      # the Mac-only screens
```

### New version
1. Bump `VERSION` **and** `VERSION = "..."` in `app/turbo_yapulator.py`. The build refuses to run if they differ.
2. Add a `vX.Y.Z` entry at the top of `docs/CHANGELOG.txt`.
3. Commit, then run `git tag -a vX.Y.Z -m "vX.Y.Z"`.
4. Run `tools/build_release.sh` and attach `dist/Turbo Yapulator vX.Y.Z.zip` to a GitHub Release.

</details>

## Built with

[faster-whisper](https://github.com/SYSTRAN/faster-whisper) / [CTranslate2](https://github.com/OpenNMT/CTranslate2), [CustomTkinter](https://github.com/TomSchimansky/CustomTkinter), [pystray](https://github.com/moses-palmer/pystray), [pynput](https://github.com/moses-palmer/pynput), [sounddevice](https://github.com/spatialaudio/python-sounddevice) and [python-build-standalone](https://github.com/astral-sh/python-build-standalone). Each keeps its own license. The full list and license texts ship with the app in `THIRD-PARTY-NOTICES.txt` (also under **Help → Licenses**).

## License

© 2026 Pascualrobbie. All rights reserved.
The source is public so you can see how it works. No license is granted to copy, modify or redistribute it.
