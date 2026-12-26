"""Check the macOS app's code signature without a Mac.

usage: mac_verify_sig.py "<Turbo Yapulator.app>"

For every Mach-O file and every chip inside it: signed, ad-hoc but NOT "linker-signed" (macOS won't
remember permissions such as Accessibility or the microphone for linker-signed code), and every
page hash matches the file. For the main executable also: identifier = the bundle ID, Info.plist
and the sealed-resources file bound into the signature. Then every file the seal lists still has
the hash the seal says, and no file is left out of the seal.
"""
import hashlib
import os
import plistlib
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mac_bundle as mb  # noqa: E402

CS_ADHOC, CS_LINKER_SIGNED = 0x2, 0x20000
HASHES = {1: hashlib.sha1, 2: hashlib.sha256}


def signature_blobs(blob):
    for cmd, lc in mb.load_commands(blob):
        if cmd == mb.LC_CODE_SIGNATURE:
            off, size = struct.unpack("<II", lc[8:16])
            sig = blob[off:off + size]
            magic, _length, count = struct.unpack(">III", sig[:12])
            assert magic == 0xFADE0CC0, "not a code signature superblob"
            out = {}
            for i in range(count):
                typ, boff = struct.unpack(">II", sig[12 + 8 * i: 20 + 8 * i])
                blen = struct.unpack(">I", sig[boff + 4: boff + 8])[0]
                out[typ] = sig[boff: boff + blen]
            return out
    return None


def check_slice(blob, where, problems, main_bundle=None):
    blobs = signature_blobs(blob)
    if blobs is None:
        problems.append(f"{where}: not signed")
        return
    cd = blobs[0]
    (_m, _l, version, flags, hash_off, ident_off, n_special, n_code, code_limit, hash_size, hash_type,
     _plat, page_log) = struct.unpack(">IIIIIIIIIBBBB", cd[:40])
    ident = cd[ident_off:].split(b"\0", 1)[0].decode()
    if not flags & CS_ADHOC:
        problems.append(f"{where}: not ad-hoc signed (flags {flags:#x})")
    if flags & CS_LINKER_SIGNED:
        problems.append(f"{where}: only linker-signed (macOS won't keep permissions for it)")
    h = HASHES[hash_type]
    page = 1 << page_log
    for i in range(n_code):
        want = cd[hash_off + i * hash_size: hash_off + (i + 1) * hash_size]
        got = h(blob[i * page: min((i + 1) * page, code_limit)]).digest()[:hash_size]
        if want != got:
            problems.append(f"{where}: page {i} hash doesn't match")
            break

    def special(n):
        if n > n_special:
            return None
        return cd[hash_off - n * hash_size: hash_off - (n - 1) * hash_size]

    if 2 in blobs and special(2) != h(blobs[2]).digest()[:hash_size]:
        problems.append(f"{where}: requirements hash doesn't match")
    if main_bundle:
        contents = os.path.join(main_bundle, "Contents")
        if ident != mb.BUNDLE_ID:
            problems.append(f"{where}: identifier is {ident!r}, not {mb.BUNDLE_ID}")
        info = open(os.path.join(contents, "Info.plist"), "rb").read()
        if special(1) != h(info).digest()[:hash_size]:
            problems.append(f"{where}: Info.plist isn't bound to the signature")
        res = os.path.join(contents, "_CodeSignature", "CodeResources")
        if not os.path.exists(res) or special(3) != h(open(res, "rb").read()).digest()[:hash_size]:
            problems.append(f"{where}: sealed resources aren't bound to the signature")
    return ident, flags


def main():
    app = sys.argv[1]
    contents = os.path.join(app, "Contents")
    main_exe = os.path.join(contents, "MacOS", mb.APP)
    problems, n_files, n_slices = [], 0, 0
    for root, _, files in os.walk(contents):
        for f in files:
            p = os.path.join(root, f)
            if os.path.islink(p) or not mb.macho_kind(p):
                continue
            n_files += 1
            for cpu, _sub, blob in mb.slices(open(p, "rb").read()):
                n_slices += 1
                where = f"{os.path.relpath(p, app)} [{mb.ARCH_NAMES.get(cpu, cpu)}]"
                check_slice(blob, where, problems, main_bundle=app if p == main_exe else None)

    # the resource seal: every listed file still matches, nothing left out
    res_path = os.path.join(contents, "_CodeSignature", "CodeResources")
    if not os.path.exists(res_path):
        problems.append("the app has no sealed-resources file (the bundle itself isn't signed)")
        sealed = {}
    else:
        sealed = plistlib.load(open(res_path, "rb")).get("files2", {})
    for rel, entry in sealed.items():
        p = os.path.join(contents, rel)
        if not os.path.exists(p):
            problems.append(f"sealed file missing: {rel}")
        elif "hash2" in entry and hashlib.sha256(open(p, "rb").read()).digest() != entry["hash2"]:
            problems.append(f"sealed file changed after signing: {rel}")
    skip = {os.path.join("_CodeSignature", "CodeResources"), os.path.join("MacOS", mb.APP), "Info.plist"}
    unsealed = []
    for root, _, files in os.walk(contents):
        for f in files:
            rel = os.path.relpath(os.path.join(root, f), contents)
            if rel not in skip and rel not in sealed and rel != "PkgInfo" and f != ".DS_Store":   # Apple omits these
                unsealed.append(rel)
    if unsealed and sealed:
        problems.append(f"{len(unsealed)} files aren't covered by the seal, e.g. {unsealed[:3]}")

    print(f"  signature check: {n_files} binaries / {n_slices} chip slices, {len(sealed)} sealed files")
    if problems:
        print("SIGNATURE PROBLEMS:")
        for p in sorted(set(problems), key=problems.index)[:12]:
            print("  ", p)
        sys.exit(1)
    print("  every slice ad-hoc signed (not linker-signed), page hashes match; main executable is "
          f"{mb.BUNDLE_ID} with Info.plist and resources bound; seal matches every file")


if __name__ == "__main__":
    main()
