"""Write THIRD-PARTY-NOTICES.txt for a built app folder.

usage: make_notices.py "<dist/Turbo Yapulator>" <repo/licenses>
       make_notices.py --mac "<Turbo Yapulator.app/Contents>" <repo/licenses>   (writes into Contents/Resources)

Lists every bundled component with its version and license, then appends the full
license texts: from each package's own metadata where it ships them, otherwise
from the repo's licenses/ folder (fetched from the projects' official repos).
"""
import email.parser
import glob
import os
import sys

MAC = sys.argv[1] == "--mac"
args = sys.argv[2:] if MAC else sys.argv[1:]
APP_DIR, LIC_DIR = os.path.abspath(args[0]), os.path.abspath(args[1])
if MAC:                      # APP_DIR is Turbo Yapulator.app/Contents
    RUNTIME = os.path.join(APP_DIR, "lib")
    SP = os.path.join(RUNTIME, "python3.12", "site-packages")
    OUT_DIR = os.path.join(APP_DIR, "Resources")
else:
    RUNTIME = os.path.join(APP_DIR, "runtime")
    SP = os.path.join(RUNTIME, "Lib", "site-packages")
    OUT_DIR = APP_DIR
APP = "Turbo Yapulator"

# packages that don't ship their license text in the wheel -> file in licenses/
EXTRA_TEXTS = {
    "ctranslate2": ["ctranslate2-MIT.txt"],
    "tokenizers": ["tokenizers-Apache-2.0.txt"],
    "onnxruntime": [os.path.join(SP, "onnxruntime", "LICENSE")],
    # pyobjc-core's wheel has no license file; it's the same MIT license as the rest of PyObjC
    "pyobjc_core": sorted(glob.glob(os.path.join(SP, "pyobjc_framework_cocoa-*.dist-info", "licenses", "LICENSE.txt")))[:1],
}
SOURCE_URLS = {
    "pynput": "https://github.com/moses-palmer/pynput",
    "pystray": "https://github.com/moses-palmer/pystray",
}


def read(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read().strip()


def meta(dist_info):
    with open(os.path.join(dist_info, "METADATA"), encoding="utf-8", errors="replace") as f:
        m = email.parser.Parser().parsestr(f.read(), headersonly=True)
    lic = m.get("License-Expression") or ""
    if not lic:
        short = (m.get("License") or "").strip().splitlines()
        lic = short[0][:60] if short and len(short[0]) < 80 else ""
    if not lic:
        for c in m.get_all("Classifier") or []:
            if c.startswith("License ::"):
                lic = c.split("::")[-1].strip()
                break
    url = m.get("Home-page") or ""
    for pu in m.get_all("Project-URL") or []:
        label, _, link = pu.partition(",")
        if not url or label.strip().lower() in ("source", "source code", "repository", "homepage"):
            url = link.strip()
    return m.get("Name"), m.get("Version"), lic or "see text below", url


def license_files(dist_info):
    found = []
    for pattern in ("licenses/**/*", "LICENSE*", "LICENCE*", "COPYING*", "NOTICE*", "AUTHORS*"):
        for p in sorted(glob.glob(os.path.join(dist_info, pattern), recursive=True)):
            if os.path.isfile(p) and p not in found:
                found.append(p)
    return found


packages = []
for di in sorted(glob.glob(os.path.join(SP, "*.dist-info")), key=lambda p: os.path.basename(p).lower()):
    name, version, lic, url = meta(di)
    key = name.lower().replace("-", "_")
    texts = license_files(di)
    for extra in EXTRA_TEXTS.get(key, []):
        texts.append(extra if os.path.isabs(extra) else os.path.join(LIC_DIR, extra))
    packages.append((name, version, lic, SOURCE_URLS.get(key, url), texts))

others = [
    ("Python (CPython runtime)", "3.12", "PSF-2.0 (+ bundled bzip2 etc.)", "https://www.python.org",
     [os.path.join(RUNTIME, "python3.12", "LICENSE.txt") if MAC else os.path.join(RUNTIME, "LICENSE.txt")]),
    ("python-build-standalone", "", "MPL-2.0 (build scripts only)", "https://github.com/astral-sh/python-build-standalone", []),
    ("Tcl/Tk", "9.0" if MAC else "8.6", "Tcl/Tk license (BSD-style)", "https://www.tcl-lang.org",
     [os.path.join(LIC_DIR, "tcltk-license.terms.txt") if MAC else os.path.join(RUNTIME, "tcl", "tk8.6", "license.terms")]),
    ("OpenSSL (in the Python runtime)", "3.x", "Apache-2.0", "https://www.openssl.org",
     [os.path.join(LIC_DIR, "openssl-Apache-2.0.txt")]),
    ("libffi (in the Python runtime)", "", "MIT", "https://github.com/libffi/libffi",
     [os.path.join(LIC_DIR, "libffi-MIT.txt")]),
    ("zlib (in the Python runtime)", "", "Zlib", "https://zlib.net", [os.path.join(LIC_DIR, "zlib.txt")]),
    ("xz / liblzma (in the Python runtime)", "", "0BSD / public domain", "https://tukaani.org/xz/",
     [os.path.join(LIC_DIR, "xz-COPYING.txt")]),
    ("SQLite (in the Python runtime)", "", "Public domain", "https://www.sqlite.org/copyright.html", []),
    ("Silero VAD model (inside faster-whisper)", "v6", "MIT", "https://github.com/snakers4/silero-vad",
     [os.path.join(LIC_DIR, "silero-vad-MIT.txt")]),
]
if not MAC:
    others.append(("Microsoft Visual C++ runtime DLLs", "14.x", "Microsoft redistributable",
                   "https://visualstudio.microsoft.com", [os.path.join(RUNTIME, "msvc-runtime-LICENSE.txt")]))

# theme fonts in app\fonts (unmodified, from Google Fonts)
FONTS = [("VT323", "VT323-OFL.txt"), ("Press Start 2P", "PressStart2P-OFL.txt"),
         ("Share Tech Mono", "ShareTechMono-OFL.txt"), ("Special Elite", "SpecialElite-LICENSE.txt"),
         ("Saira Stencil One", "SairaStencilOne-OFL.txt"), ("Orbitron", "Orbitron-OFL.txt"),
         ("Russo One", "RussoOne-OFL.txt"), ("Silkscreen", "Silkscreen-OFL.txt"),
         ("Courier Prime", "CourierPrime-OFL.txt"), ("Black Ops One", "BlackOpsOne-OFL.txt"),
         ("Comic Neue", "ComicNeue-OFL.txt"), ("Bangers", "Bangers-OFL.txt"),
         ("MedievalSharp", "MedievalSharp-OFL.txt"), ("Architects Daughter", "ArchitectsDaughter-OFL.txt")]
for fam, lic in FONTS:
    others.append((f"{fam} font", "", "Apache-2.0" if lic.endswith("LICENSE.txt") else "SIL OFL 1.1",
                   "https://fonts.google.com/specimen/" + fam.replace(" ", "+"),
                   [os.path.join(LIC_DIR, "fonts", lic)]))

out = []
w = out.append
w(f"{APP.upper()} - THIRD-PARTY NOTICES")
w("=" * len(out[0]))
w("")
w(f"{APP} is (c) 2026 Pascualrobbie. All rights reserved.")
w("It is built on the open-source components listed below. Each one stays under its own")
w("license; the full license texts are at the end of this file.")
w("")
if not MAC:
    w("LGPL components")
    w("---------------")
    w("pynput and pystray are licensed under the GNU LGPL v3. They are included unmodified, as")
    w("plain Python source files in runtime\\Lib\\site-packages\\pynput and ...\\pystray, so you")
    w("can replace them with your own modified versions. Their full source code is in those")
    w("folders, and upstream at https://github.com/moses-palmer/pynput and")
    w("https://github.com/moses-palmer/pystray. The LGPL and GPL texts are included below.")
    w("")
w("Not included in this folder (downloaded later, only on your computer)")
w("---------------------------------------------------------------------")
w("- Whisper speech models (MIT License, OpenAI; CTranslate2 conversions by SYSTRAN /")
w("  Mobius Labs), downloaded from Hugging Face the first time the app starts.")
if not MAC:
    w("- NVIDIA cuBLAS and cuDNN, downloaded from NVIDIA's own PyPI packages only if you")
    w("  turn on GPU boost. They are covered by NVIDIA's license terms.")
w("- PyAV (audio-file decoding) is not included; the app replaces it with a small placeholder.")
w("")
w("Theme fonts")
w("-----------")
w(("The fonts in Contents/Resources/app/fonts" if MAC else "The fonts in app\\fonts")
  + " are included unmodified and are only loaded")
w("privately by this app (nothing is installed on your computer). They're under the SIL Open Font License 1.1,")
w("except Special Elite (Apache License 2.0). Their names and authors are listed below.")
w("")
w("Components included")
w("-------------------")
rows = [(n, v or "", l, u) for n, v, l, u, _ in packages] + [(n, v, l, u) for n, v, l, u, _ in others]
nw = max(len(r[0]) for r in rows)
vw = max(len(r[1]) for r in rows)
lw = min(max(len(r[2]) for r in rows), 44)
for n, v, l, u in rows:
    w(f"  {n:<{nw}}  {v:<{vw}}  {l[:lw]:<{lw}}  {u}")
w("")
w("onnxruntime also ships its own detailed notices in")
w("Contents/lib/python3.12/site-packages/onnxruntime/ThirdPartyNotices.txt." if MAC
  else "runtime\\Lib\\site-packages\\onnxruntime\\ThirdPartyNotices.txt.")
w("")
w("")
w("FULL LICENSE TEXTS")
w("==================")

missing = []
for n, v, l, u, texts in packages + others:
    w("")
    w("-" * 78)
    w(f"{n} {v}".strip() + f"  ({l})")
    w("-" * 78)
    if n.startswith("SQLite"):
        w("The SQLite source code is in the public domain. See https://www.sqlite.org/copyright.html")
        continue
    if n.startswith("python-build-standalone"):
        w("Used only to build the Python runtime; its own code is not part of the app.")
        continue
    good = [t for t in texts if os.path.isfile(t)]
    if not good:
        missing.append(n)
        w("(license text not found in this build)")
    for t in good:
        if len(good) > 1:
            w(f"[{os.path.basename(t)}]")
        w(read(t))
        w("")

NOTICES = os.path.join(OUT_DIR, "THIRD-PARTY-NOTICES.txt")
with open(NOTICES, "w", encoding="utf-8", newline="\n" if MAC else "\r\n") as f:
    f.write("\n".join(out) + "\n")
print(f"THIRD-PARTY-NOTICES.txt: {len(packages)} packages + {len(others)} other components, "
      f"{os.path.getsize(NOTICES) // 1024} KB")
if missing:
    print("MISSING LICENSE TEXT:", ", ".join(missing))
    sys.exit(1)
