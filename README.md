# Turbo Yapulator

Push-to-talk dictation for Windows. Hold a key, talk, let go, and the words are pasted into whatever window has focus. They also stay on the clipboard. Speech recognition runs on the user's own PC with [faster-whisper](https://github.com/SYSTRAN/faster-whisper), so it's free, private, and works offline once the model is downloaded.

## Features (v1.0.0)
- **Talk key:** any key or mouse side button, blocked from other apps while bound. Hold-to-talk or tap-to-toggle. Esc cancels.
- **Pasting:** text goes to the clipboard, then Ctrl+V is sent in one burst to the focused app. The status line names the app. If the app's own window is in front, the text is only copied.
- **System tray:** the icon changes colour while listening or writing. The menu has Open, Pause talk key, Start with Windows and Quit. Close-to-tray, start hidden at login, single instance.
- **Themes:** six of them (Midnight, Deep Sea, Lava, Hacker, Bubblegum, Daylight), switched live.
- **Speech engine:** CPU `small.en` by default. **GPU boost** downloads NVIDIA cuBLAS and cuDNN for `large-v3-turbo` on CUDA.
- **Window:** compact, with Home, Settings and Help tabs.

## Layout
| Path | What |
|---|---|
| `app/turbo_yapulator.py` | The whole app: engine (mic, hotkey hooks, Whisper, paste) + UI (CustomTkinter) + tray (pystray) |
| `app/*.png, *.ico` | Window and tray icons (made by `tools/make_icon.py`, `tools/make_tray_icons.py`) |
| `launcher/` | `Turbo Yapulator.exe`: a tiny C launcher that runs the bundled Python with no console window |
| `tools/build_release.sh` | One-command release build (cross-compiles from Linux) |
| `tools/check_dlls.py` | Fails the build if any bundled binary needs a DLL that isn't shipped |
| `tests/test_engine.py` | Hotkey hook, recording, paste routing, pause and clipboard logic (no Windows needed) |
| `tests/preview_ui.py` | Renders the real UI with a fake mic/model/tray and screenshots every theme and tab |
| `docs/` | End-user `Read me.txt` and `CHANGELOG.txt` (shipped in the zip) |
| `requirements-windows*.txt`, `constraints-windows.txt` | Exact Windows package versions |

## Build a release
On Ubuntu 24.04:
```bash
sudo apt install mingw-w64 zip python3-pip python3.12
tools/build_release.sh           # -> dist/Turbo Yapulator vX.Y.Z.zip
```
The script fetches a Windows CPython 3.12 through `uv`, which uses python-build-standalone. It then installs the win_amd64 wheels, compiles the launcher with the version from `VERSION`, assembles and trims the folder, checks every DLL dependency, and zips the result.

## Run the tests
```bash
python3 -m venv .venv && .venv/bin/pip install faster-whisper==1.2.1 customtkinter numpy sounddevice pynput pyperclip pystray pillow
.venv/bin/python tests/test_engine.py
DISPLAY=:99 .venv/bin/python tests/preview_ui.py   # needs an X server (e.g. Xvfb) + xdotool + ImageMagick
```

## Making a new version
1. Bump `VERSION` **and** `VERSION = "..."` in `app/turbo_yapulator.py`. The build refuses to run if they differ.
2. Add a `vX.Y.Z` entry at the top of `docs/CHANGELOG.txt`.
3. Commit, then `git tag -a vX.Y.Z -m "vX.Y.Z"`.
4. Run `tools/build_release.sh` and ship `dist/Turbo Yapulator vX.Y.Z.zip`.

## Where things live on the user's PC
- Data from the earlier "Voice Typer" name is moved over on first run (`migrate_old_data`).
- Settings: `%APPDATA%\Turbo Yapulator\settings.json`
- Models, GPU libraries and the log: `%LOCALAPPDATA%\Turbo Yapulator\`
