"""Assemble "Turbo Yapulator.app" for macOS from Linux, as one universal app (Apple Silicon + Intel).

usage: mac_bundle.py <repo> <arm64 python> <x86_64 python> <arm64 site-packages> <x86_64 site-packages> <out.app>

How the app starts: Contents/MacOS/"Turbo Yapulator" is the Python executable itself (so macOS treats
the bundle as the app for permissions, the Dock and the microphone prompt). Opened from Finder it gets
no arguments, so a startup hook in site-packages (turbo_yapulator_boot.pth) points its stdin at
Contents/Resources/start.py, which runs Contents/Resources/app/turbo_yapulator.py.

Universal binaries: every Mach-O file that exists for both chips is joined into one "fat" file
(the same thing Apple's lipo does). Nothing inside a Mach-O is changed, so the Apple Silicon
code signatures that came with Python and the wheels stay valid. Then every binary is checked:
both chips present where needed, Apple Silicon slices signed, and every library it loads found.
"""
import os
import plistlib
import shutil
import struct
import sys

APP = "Turbo Yapulator"
BUNDLE_ID = "com.pascualrobbie.turboyapulator"
FAT_MAGIC, MH_MAGIC_64 = 0xCAFEBABE, 0xFEEDFACF
CPU_ARM64, CPU_X86_64 = 0x0100000C, 0x01000007
ARCH_NAMES = {CPU_ARM64: "arm64", CPU_X86_64: "x86_64"}
LC_LOAD_DYLIB, LC_LOAD_WEAK_DYLIB, LC_REEXPORT_DYLIB, LC_RPATH = 0xC, 0x80000018, 0x8000001F, 0x8000001C
LC_CODE_SIGNATURE, LC_BUILD_VERSION, LC_VERSION_MIN_MACOSX = 0x1D, 0x32, 0x24

# parts of the Python runtime the app doesn't need
DROP = ["bin", "include", "share", "BUILD", "lib/pkgconfig", "lib/libpython3.12.dylib",
        "lib/python3.12/test", "lib/python3.12/idlelib", "lib/python3.12/ensurepip", "lib/python3.12/lib2to3",
        "lib/python3.12/turtledemo", "lib/python3.12/tkinter/test", "lib/python3.12/unittest/test",
        "lib/python3.12/config-3.12-darwin", "lib/python3.12/site-packages"]
DROP_SP = ["bin", "hf_xet", "av", "av.libs", "numpy/_core/tests", "numpy/tests", "numpy/linalg/tests",
           "numpy/fft/tests", "numpy/random/tests", "numpy/ma/tests", "numpy/lib/tests", "numpy/polynomial/tests",
           "numpy/f2py", "numpy/typing/tests", "numpy/testing/tests", "onnxruntime/tools",
           "onnxruntime/transformers", "onnxruntime/quantization", "onnxruntime/datasets", "onnxruntime/backend",
           "PyObjCTools/TestSupport.py"]
DROP_SP_GLOBS = ("hf_xet-", "av-")

BOOT_PTH = "import _turbo_yapulator_boot\n"
BOOT_PY = '''"""Runs at Python start-up inside Turbo Yapulator.app (from turbo_yapulator_boot.pth).

The app's executable is Python itself. Opened from Finder it gets no arguments and would read a
program from its (empty) standard input, so standard input is pointed at Contents/Resources/start.py.
When Python is started any other way (with a script, or by hand in Terminal) nothing changes."""
import os
import sys


def _boot():
    exe = os.path.realpath(sys.executable)
    if not exe.endswith("/Contents/MacOS/Turbo Yapulator"):
        return
    try:
        if os.isatty(0):
            return
    except OSError:
        pass
    start = os.path.join(os.path.dirname(os.path.dirname(exe)), "Resources", "start.py")
    try:
        fd = os.open(start, os.O_RDONLY)
        os.dup2(fd, 0)
        os.close(fd)
    except OSError:
        pass


_boot()
'''
START_PY = '''import os, runpy, sys
_contents = os.path.dirname(os.path.dirname(os.path.realpath(sys.executable)))
_app = os.path.join(_contents, "Resources", "app", "turbo_yapulator.py")
sys.argv = [_app]
sys.path.insert(0, os.path.dirname(_app))
runpy.run_path(_app, run_name="__main__")
'''


# ------------------------------------------------------------------ Mach-O
def macho_kind(path):
    try:
        with open(path, "rb") as f:
            head = f.read(8)
    except OSError:
        return None
    if len(head) < 8:
        return None
    if struct.unpack("<I", head[:4])[0] == MH_MAGIC_64:
        return "thin"
    magic, n = struct.unpack(">II", head)
    if magic == FAT_MAGIC and 0 < n < 10:          # (Java class files share the magic, but not small counts)
        return "fat"
    return None


def slices(data):
    """[(cputype, cpusubtype, bytes)] for a thin or fat Mach-O."""
    if struct.unpack("<I", data[:4])[0] == MH_MAGIC_64:
        cpu, sub = struct.unpack("<II", data[4:12])
        return [(cpu, sub, data)]
    _, n = struct.unpack(">II", data[:8])
    out = []
    for i in range(n):
        cpu, sub, off, size, _align = struct.unpack(">IIIII", data[8 + 20 * i: 28 + 20 * i])
        out.append((cpu, sub, data[off:off + size]))
    return out


def make_fat(parts):
    """Join thin Mach-O files into one fat file (x86_64 first, like lipo)."""
    parts = sorted(parts, key=lambda p: p[0] != CPU_X86_64)
    align = 1 << 14
    header = struct.pack(">II", FAT_MAGIC, len(parts))
    offset = -(-(8 + 20 * len(parts)) // align) * align
    entries, body = b"", []
    for cpu, sub, blob in parts:
        entries += struct.pack(">IIIII", cpu, sub, offset, len(blob), 14)
        body.append((offset, blob))
        offset = -(-(offset + len(blob)) // align) * align
    out = bytearray(header + entries)
    for off, blob in body:
        out += b"\0" * (off - len(out))
        out += blob
    return bytes(out)


def load_commands(blob):
    ncmds = struct.unpack("<I", blob[16:20])[0]
    pos, out = 32, []
    for _ in range(ncmds):
        cmd, size = struct.unpack("<II", blob[pos:pos + 8])
        out.append((cmd, blob[pos:pos + size]))
        pos += size
    return out


def lc_string(lc, offset_at):
    off = struct.unpack("<I", lc[offset_at:offset_at + 4])[0]
    return lc[off:].split(b"\0", 1)[0].decode()


def slice_info(blob):
    libs, rpaths, signed, minos = [], [], False, None
    for cmd, lc in load_commands(blob):
        if cmd in (LC_LOAD_DYLIB, LC_LOAD_WEAK_DYLIB, LC_REEXPORT_DYLIB):
            libs.append((lc_string(lc, 8), cmd == LC_LOAD_WEAK_DYLIB))
        elif cmd == LC_RPATH:
            rpaths.append(lc_string(lc, 8))
        elif cmd == LC_CODE_SIGNATURE:
            signed = True
        elif cmd == LC_BUILD_VERSION:
            v = struct.unpack("<I", lc[12:16])[0]
            minos = (v >> 16, (v >> 8) & 0xFF)
        elif cmd == LC_VERSION_MIN_MACOSX:
            v = struct.unpack("<I", lc[8:12])[0]
            minos = (v >> 16, (v >> 8) & 0xFF)
    return libs, rpaths, signed, minos


# ------------------------------------------------------------------ assembly
def copy_tree(src, dst):
    for root, dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        os.makedirs(os.path.join(dst, rel), exist_ok=True)
        for f in files:
            s = os.path.join(root, f)
            d = os.path.join(dst, rel, f)
            if os.path.islink(s):
                s = os.path.realpath(s)
                if not os.path.exists(s):
                    continue
            shutil.copy2(s, d)


def stage(python, site_packages, out):
    """One chip's Contents/ folder: executable, runtime libraries, packages."""
    os.makedirs(os.path.join(out, "MacOS"))
    shutil.copy2(os.path.join(python, "bin", "python3.12"), os.path.join(out, "MacOS", APP))
    copy_tree(os.path.join(python, "lib"), os.path.join(out, "lib"))
    for d in DROP:
        if not d.startswith("lib/"):
            continue                       # only lib/ is copied in the first place
        p = os.path.join(out, d)
        if os.path.isdir(p):
            shutil.rmtree(p)
        elif os.path.exists(p):
            os.remove(p)
    sp = os.path.join(out, "lib", "python3.12", "site-packages")
    copy_tree(site_packages, sp)
    for d in DROP_SP:
        p = os.path.join(sp, d)
        if os.path.isdir(p):
            shutil.rmtree(p)
        elif os.path.exists(p):
            os.remove(p)
    for name in os.listdir(sp):
        if name.startswith(DROP_SP_GLOBS) and name.endswith(".dist-info"):
            shutil.rmtree(os.path.join(sp, name))
    for root, dirs, files in os.walk(out):
        for d in [d for d in dirs if d == "__pycache__"]:
            shutil.rmtree(os.path.join(root, d))
            dirs.remove(d)
        for f in files:
            if f.endswith(".pyi") or f == ".DS_Store":
                os.remove(os.path.join(root, f))


def merge(arm, x86, out):
    """Union of both trees; Mach-O files that differ become fat files."""
    rels = set()
    for base in (arm, x86):
        for root, _, files in os.walk(base):
            for f in files:
                rels.add(os.path.relpath(os.path.join(root, f), base))
    report = {"fat": 0, "same": 0, "arm_only": [], "x86_only": [], "text_diff": []}
    for rel in sorted(rels):
        a, x, o = os.path.join(arm, rel), os.path.join(x86, rel), os.path.join(out, rel)
        os.makedirs(os.path.dirname(o), exist_ok=True)
        if os.path.exists(a) and os.path.exists(x):
            da, dx = open(a, "rb").read(), open(x, "rb").read()
            if da == dx:
                shutil.copy2(a, o)
                report["same"] += 1
                continue
            if macho_kind(a) and macho_kind(x):
                parts = {}
                for src in (da, dx):
                    for cpu, sub, blob in slices(src):
                        parts.setdefault(cpu, (cpu, sub, blob))
                with open(o, "wb") as f:
                    f.write(make_fat(list(parts.values())))
                shutil.copymode(a, o)
                report["fat"] += 1
                continue
            shutil.copy2(a, o)                       # text that differs by chip: keep the Apple Silicon one
            report["text_diff"].append(rel)
        elif os.path.exists(a):
            shutil.copy2(a, o)
            report["arm_only"].append(rel)
        else:
            shutil.copy2(x, o)
            report["x86_only"].append(rel)
    return report


def check(contents):
    """Every binary: which chips, signed (Apple Silicon), libraries it loads all present, minimum macOS."""
    machos = {}
    for root, _, files in os.walk(contents):
        for f in files:
            p = os.path.join(root, f)
            if not os.path.islink(p) and macho_kind(p):
                machos[p] = {cpu: slice_info(blob) for cpu, _, blob in slices(open(p, "rb").read())}
    exe_dir = os.path.join(contents, "MacOS")
    problems, minos = [], {CPU_ARM64: (0, 0), CPU_X86_64: (0, 0)}
    system_prefixes = ("/usr/lib/", "/System/Library/")
    for p, per_cpu in machos.items():
        rel = os.path.relpath(p, contents)
        for cpu, (libs, rpaths, signed, mos) in per_cpu.items():
            if cpu not in ARCH_NAMES:
                continue
            if mos and mos > minos[cpu]:
                minos[cpu] = mos
            if cpu == CPU_ARM64 and not signed:
                problems.append(f"{rel} [arm64]: not signed (Apple Silicon would refuse to run it)")
            loader = os.path.dirname(p)
            rp = [r.replace("@loader_path", loader).replace("@executable_path", exe_dir) for r in rpaths]
            for lib, weak in libs:
                if lib.startswith(system_prefixes):
                    continue
                cands = []
                if lib.startswith("@loader_path/"):
                    cands = [os.path.join(loader, lib[13:])]
                elif lib.startswith("@executable_path/"):
                    cands = [os.path.join(exe_dir, lib[17:])]
                elif lib.startswith("@rpath/"):
                    cands = [os.path.join(r, lib[7:]) for r in rp]
                else:
                    cands = [lib]
                hit = next((c for c in cands if os.path.exists(c)), None)
                if hit is None:
                    if not weak:
                        problems.append(f"{rel} [{ARCH_NAMES[cpu]}]: can't find {lib}")
                    continue
                hit = os.path.realpath(hit)
                if hit in machos and cpu not in machos[hit]:
                    problems.append(f"{rel} [{ARCH_NAMES[cpu]}]: {os.path.relpath(hit, contents)} "
                                    f"has no {ARCH_NAMES[cpu]} version")
    exe = machos.get(os.path.join(exe_dir, APP), {})
    for cpu in ARCH_NAMES:
        if cpu not in exe:
            problems.append(f"MacOS/{APP}: no {ARCH_NAMES[cpu]} version")
    return machos, problems, minos


def icon(repo, resources):
    sys.path.insert(0, os.path.join(repo, "tools"))
    from PIL import Image
    import make_icon
    tmp = os.path.join(resources, "_icon1024.png")
    make_icon.draw(1024, tmp, mac=True)
    img = Image.open(tmp)
    img.save(os.path.join(resources, "icon.icns"))
    os.remove(tmp)


def info_plist(version, min_os):
    return {
        "CFBundleName": APP, "CFBundleDisplayName": APP, "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleExecutable": APP, "CFBundleIconFile": "icon", "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": version, "CFBundleVersion": version,
        "CFBundleInfoDictionaryVersion": "6.0", "CFBundleDevelopmentRegion": "en",
        "LSMinimumSystemVersion": min_os, "LSApplicationCategoryType": "public.app-category.productivity",
        "LSArchitecturePriority": ["arm64", "x86_64"],
        "NSHighResolutionCapable": True, "NSSupportsAutomaticGraphicsSwitching": True,
        "NSMicrophoneUsageDescription": "Turbo Yapulator listens while you hold your talk key and turns your "
                                        "speech into text, right here on this Mac.",
        "ATSApplicationFontsPath": "app/fonts",
        "LSEnvironment": {"PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1", "LANG": "en_US.UTF-8"},
        "NSHumanReadableCopyright": "© 2026 Pascualrobbie. All rights reserved.",
    }


def main():
    repo, py_arm, py_x86, sp_arm, sp_x86, out_app = sys.argv[1:7]
    version = open(os.path.join(repo, "VERSION")).read().strip()
    work = out_app + ".work"
    shutil.rmtree(work, ignore_errors=True)
    shutil.rmtree(out_app, ignore_errors=True)
    stage(py_arm, sp_arm, os.path.join(work, "arm64"))
    stage(py_x86, sp_x86, os.path.join(work, "x86_64"))
    contents = os.path.join(out_app, "Contents")
    report = merge(os.path.join(work, "arm64"), os.path.join(work, "x86_64"), contents)
    shutil.rmtree(work)

    sp = os.path.join(contents, "lib", "python3.12", "site-packages")
    os.makedirs(os.path.join(sp, "av"))
    with open(os.path.join(sp, "av", "__init__.py"), "w") as f:
        f.write("# Placeholder: Turbo Yapulator gives Whisper raw microphone audio, so faster-whisper's\n"
                "# audio-file decoder (PyAV) is never used.\n"
                "def __getattr__(name):\n"
                "    raise ImportError(\"audio-file decoding isn't included in Turbo Yapulator\")\n")
    with open(os.path.join(sp, "turbo_yapulator_boot.pth"), "w") as f:
        f.write(BOOT_PTH)
    with open(os.path.join(sp, "_turbo_yapulator_boot.py"), "w") as f:
        f.write(BOOT_PY)

    res = os.path.join(contents, "Resources")
    app_dir = os.path.join(res, "app")
    os.makedirs(app_dir)
    shutil.copy2(os.path.join(repo, "app", "turbo_yapulator.py"), app_dir)
    shutil.copytree(os.path.join(repo, "app", "fonts"), os.path.join(app_dir, "fonts"))
    with open(os.path.join(res, "start.py"), "w") as f:
        f.write(START_PY)
    icon(repo, res)
    with open(os.path.join(contents, "PkgInfo"), "w") as f:
        f.write("APPL????")

    machos, problems, minos = check(contents)
    need = max(minos.values())
    min_os = f"{max(need[0], 11)}.{need[1] if need[0] >= 11 else 0}"
    with open(os.path.join(contents, "Info.plist"), "wb") as f:
        plistlib.dump(info_plist(version, min_os), f)

    fat = sum(1 for v in machos.values() if len(v) > 1)
    print(f"  {len(machos)} binaries ({fat} universal); merged {report['fat']} into universal files, "
          f"{report['same']} files identical for both chips")
    print(f"  Apple Silicon only: {len(report['arm_only'])} files, Intel only: {len(report['x86_only'])} files")
    for rel in report["x86_only"][:12] + report["arm_only"][:12]:
        print("    only one chip:", rel)
    print(f"  text files that differ by chip (kept Apple Silicon's): {len(report['text_diff'])}")
    for rel in report["text_diff"]:
        print("    ", rel)
    print(f"  minimum macOS: {min_os} (Apple Silicon needs {minos[CPU_ARM64][0]}.{minos[CPU_ARM64][1]}, "
          f"Intel needs {minos[CPU_X86_64][0]}.{minos[CPU_X86_64][1]})")
    if problems:
        print("PROBLEMS:")
        for p in problems:
            print("  ", p)
        sys.exit(1)
    print("  every binary checked: both chips where needed, Apple Silicon parts signed, all libraries found")


if __name__ == "__main__":
    main()
