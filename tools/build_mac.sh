#!/usr/bin/env bash
# Build the macOS app on Linux (tested on Ubuntu 24.04):
#   dist/mac/Turbo Yapulator.app            one universal app (Apple Silicon + Intel), macOS 11 or newer
#   dist/Turbo Yapulator vX.Y.Z Mac.zip     what you hand to people
# Needs: python3 with pip, python3.12 (to precompile), zip, cairocffi + Pillow (icon), internet (PyPI + GitHub).
# The app is ad-hoc signed (rcodesign), not signed by Apple, so people run one Terminal command once
# (see "docs/Read me (Mac).txt"). Ad-hoc signing is what lets macOS remember its permissions.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
APP_NAME="Turbo Yapulator"
APPVER="$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$ROOT/app/turbo_yapulator.py")"
[ "$VERSION" = "$APPVER" ] || { echo "VERSION file ($VERSION) and app/turbo_yapulator.py ($APPVER) disagree"; exit 1; }

B="$ROOT/build/mac"; DIST="$ROOT/dist"; OUT="$DIST/mac"
PIP="python3 -m pip"; $PIP --version >/dev/null
mkdir -p "$B"

echo "==> 1/5  macOS Python runtimes (python-build-standalone 3.12, Apple Silicon + Intel)"
for A in aarch64 x86_64; do
  KEY="cpython-3.12.16-macos-$A-none"            # pinned, same Python as the Windows build
  if [ ! -d "$B/py/$KEY" ]; then
    $PIP install --quiet uv 2>/dev/null || $PIP install --quiet --break-system-packages uv
    python3 -m uv python install --no-bin --install-dir "$B/py" "$KEY"
  fi
done

echo "==> 2/5  macOS packages"
for A in arm64 x86_64; do
  PL="--platform macosx_11_0_$A"
  for v in 10_15 10_14 10_13 10_12 10_11 10_10 10_9; do PL="$PL --platform macosx_${v}_$A"; done
  for v in 11_0 10_15 10_14 10_13 10_12 10_11 10_10 10_9 10_6; do PL="$PL --platform macosx_${v}_universal2"; done
  W="$PL --python-version 3.12 --implementation cp --only-binary=:all:"
  rm -rf "$B/sp-$A"
  $PIP install --quiet --target "$B/sp-$A" $W -c "$ROOT/constraints-mac.txt" -r "$ROOT/requirements-mac.txt"
  $PIP install --quiet --target "$B/sp-$A" $W --no-deps -r "$ROOT/requirements-mac-nodeps.txt"
done

echo "==> 3/5  Assemble $APP_NAME.app ($VERSION)"
rm -rf "$OUT"; mkdir -p "$OUT"
python3 "$ROOT/tools/mac_bundle.py" "$ROOT" "$B/py/cpython-3.12.16-macos-aarch64-none" \
  "$B/py/cpython-3.12.16-macos-x86_64-none" "$B/sp-arm64" "$B/sp-x86_64" "$OUT/$APP_NAME.app"
C="$OUT/$APP_NAME.app/Contents"
python3.12 -m compileall -q -j 2 --invalidation-mode unchecked-hash "$C/lib/python3.12" "$C/Resources/app" \
  >/dev/null 2>&1 || true
python3 "$ROOT/tools/make_notices.py" --mac "$C" "$ROOT/licenses"
cp "$C/Resources/THIRD-PARTY-NOTICES.txt" "$OUT/"
cp "$ROOT/docs/Read me (Mac).txt" "$OUT/READ ME FIRST.txt"
cp "$ROOT/docs/CHANGELOG.txt" "$OUT/"

echo "==> 4/5  Sign (ad-hoc, every binary, Info.plist and resources sealed) and check the signature"
RCS_VER=0.29.0
RCS_SHA=dbe85cedd8ee4217b64e9a0e4c2aef92ab8bcaaa41f20bde99781ff02e600002
RCS="$B/rcodesign-$RCS_VER/rcodesign"
if [ ! -x "$RCS" ]; then
  mkdir -p "$B/rcodesign-$RCS_VER"
  curl -sSL -o "$B/rcodesign.tgz" \
    "https://github.com/indygreg/apple-platform-rs/releases/download/apple-codesign%2F$RCS_VER/apple-codesign-$RCS_VER-x86_64-unknown-linux-musl.tar.gz"
  echo "$RCS_SHA  $B/rcodesign.tgz" | sha256sum -c --quiet
  tar xzf "$B/rcodesign.tgz" -C "$B/rcodesign-$RCS_VER" --strip-components=1
fi
"$RCS" sign "$OUT/$APP_NAME.app" >/dev/null
python3 "$ROOT/tools/mac_verify_sig.py" "$OUT/$APP_NAME.app"

echo "==> 5/5  Zip"
ZIP="$DIST/$APP_NAME v$VERSION Mac.zip"
rm -f "$ZIP"
(cd "$OUT" && zip -r -9 -q -X "$ZIP" "$APP_NAME.app" "READ ME FIRST.txt" "CHANGELOG.txt" "THIRD-PARTY-NOTICES.txt")
echo "Done: $ZIP ($(du -h "$ZIP" | cut -f1))"
