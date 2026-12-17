#!/usr/bin/env bash
# Build the Windows release from this repo, on Linux (tested on Ubuntu 24.04):
#   dist/Turbo Yapulator/             the app folder
#   dist/Turbo Yapulator vX.Y.Z.zip   what you hand to people
# Needs: mingw-w64, zip, python3 with pip, python3.12 (to precompile), and internet (PyPI + GitHub).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
APP_NAME="Turbo Yapulator"
APPVER="$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$ROOT/app/turbo_yapulator.py")"
[ "$VERSION" = "$APPVER" ] || { echo "VERSION file ($VERSION) and app/turbo_yapulator.py ($APPVER) disagree"; exit 1; }
grep -q "^v$VERSION" "$ROOT/docs/CHANGELOG.txt" || { echo "docs/CHANGELOG.txt has no v$VERSION entry"; exit 1; }

B="$ROOT/build"; DIST="$ROOT/dist"; D="$DIST/$APP_NAME"
PIP="python3 -m pip"; $PIP --version >/dev/null
mkdir -p "$B"

PY_KEY="cpython-3.12.16-windows-x86_64-none"     # pinned
echo "==> 1/5  Windows Python runtime (python-build-standalone, includes tkinter)"
if [ ! -d "$B/winpy/$PY_KEY" ]; then
  $PIP install --quiet uv 2>/dev/null || $PIP install --quiet --break-system-packages uv
  python3 -m uv python install --install-dir "$B/winpy" "$PY_KEY"
fi
PY="$B/winpy/$PY_KEY"

echo "==> 2/5  Windows packages"
W="--platform win_amd64 --python-version 3.12 --implementation cp --only-binary=:all:"
rm -rf "$B/sp" "$B/wheels"; mkdir -p "$B/wheels"
$PIP install --quiet --target "$B/sp" $W -c "$ROOT/constraints-windows.txt" -r "$ROOT/requirements-windows.txt"
$PIP install --quiet --target "$B/sp" $W --no-deps -r "$ROOT/requirements-windows-nodeps.txt"
$PIP download --quiet --no-deps -d "$B/wheels" $W msvc-runtime==14.51.36231
rm -rf "$B/msvc"; mkdir -p "$B/msvc"; (cd "$B/msvc" && python3 -m zipfile -e "$B"/wheels/msvc_runtime-*.whl .)

echo "==> 3/5  Launcher exe ($VERSION)"
IFS=. read -r MA MI PA <<< "$VERSION"
printf '#define VER_MAJOR %s\n#define VER_MINOR %s\n#define VER_PATCH %s\n#define VER_STR "%s"\n' "$MA" "$MI" "$PA" "$VERSION" > "$B/version.h"
(cd "$ROOT/launcher" && x86_64-w64-mingw32-windres -I "$B" app.rc -O coff -o "$B/app.res.o")
x86_64-w64-mingw32-gcc -O2 -municode -mwindows -static -s -Wall -Wextra -o "$B/$APP_NAME.exe" \
  "$ROOT/launcher/launcher.c" "$B/app.res.o" -lshell32

echo "==> 4/5  Assemble"
rm -rf "$D"; mkdir -p "$D/app" "$D/runtime"
cp "$B/$APP_NAME.exe" "$D/"
cp "$ROOT"/app/turbo_yapulator.py "$ROOT"/app/icon.ico "$ROOT"/app/tray_*.png "$D/app/"
cp -r "$ROOT/app/fonts" "$D/app/"
cp "$ROOT/docs/Read me.txt" "$ROOT/docs/CHANGELOG.txt" "$D/"
cp -r "$PY"/. "$D/runtime/"
R="$D/runtime"
rm -rf "$R/include" "$R/libs" "$R/Scripts" "$R/BUILD" "$R/python" \
       "$R/Lib/test" "$R/Lib/idlelib" "$R/Lib/ensurepip" "$R/Lib/lib2to3" "$R/Lib/turtledemo" \
       "$R/Lib/tkinter/test" "$R/Lib/unittest/test" "$R/Lib/site-packages"/* \
       "$R/tcl/nmake" "$R/tcl/"*.lib "$R/tcl/"*.sh "$R/tcl/tix8.4.3"
rm -f "$R/DLLs/"_test*.pyd "$R/DLLs/_ctypes_test.pyd" "$R/DLLs/_msi.pyd"
SP="$R/Lib/site-packages"
cp -r "$B/sp"/. "$SP/"
# The 80 MB audio-file decoder isn't needed (the app feeds Whisper raw mic audio); hf_xet isn't used.
rm -rf "$SP/bin" "$SP/hf_xet" "$SP"/hf_xet-*.dist-info "$SP/av" "$SP/av.libs" "$SP"/av-*.dist-info
mkdir -p "$SP/av"
printf '%s\n' "# Placeholder: Turbo Yapulator gives Whisper raw microphone audio, so faster-whisper's" \
  "# audio-file decoder (PyAV, ~80 MB) is never used." "def __getattr__(name):" \
  "    raise ImportError(\"audio-file decoding isn't included in Turbo Yapulator\")" > "$SP/av/__init__.py"
for t in numpy/_core/tests numpy/tests numpy/linalg/tests numpy/fft/tests numpy/random/tests numpy/ma/tests \
         numpy/lib/tests numpy/polynomial/tests numpy/f2py numpy/typing/tests numpy/testing/tests \
         onnxruntime/tools onnxruntime/transformers onnxruntime/quantization onnxruntime/datasets \
         onnxruntime/backend; do rm -rf "${SP:?}/$t"; done
find "$R" -name "__pycache__" -type d -prune -exec rm -rf {} +
find "$SP" -name "*.pyi" -delete
for f in msvcp140.dll msvcp140_1.dll msvcp140_2.dll msvcp140_atomic_wait.dll msvcp140_codecvt_ids.dll concrt140.dll; do
  cp "$B"/msvc/msvc_runtime-*.data/data/$f "$R/"
done
cp "$B"/msvc/msvc_runtime-*.dist-info/licenses/LICENSE "$R/msvc-runtime-LICENSE.txt"
python3.12 -m compileall -q -j 2 --invalidation-mode unchecked-hash "$R/Lib" >/dev/null 2>&1 || true
python3 "$ROOT/tools/make_notices.py" "$D" "$ROOT/licenses"

echo "==> 5/5  Check + zip"
MISSING="$(python3 "$ROOT/tools/check_dlls.py" "$D" | grep "NOT SHIPPED" || true)"
[ -z "$MISSING" ] || { echo "$MISSING"; exit 1; }
ZIP="$DIST/$APP_NAME v$VERSION.zip"
rm -f "$ZIP"; (cd "$DIST" && zip -r -9 -q "$ZIP" "$APP_NAME")
echo "Done: $ZIP ($(du -h "$ZIP" | cut -f1))"
