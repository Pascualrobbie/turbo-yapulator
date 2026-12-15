"""List every DLL that the bundle's .exe/.dll/.pyd files import and flag any that
are neither part of Windows nor shipped in the bundle."""
import os, re, subprocess, sys
root = sys.argv[1]
SYSTEM = re.compile(r"^(api-ms-win-.*|ext-ms-.*|kernel32|kernelbase|user32|gdi32|gdi32full|advapi32|shell32|ole32|oleaut32|"
                    r"ws2_32|wsock32|crypt32|bcrypt|ncrypt|secur32|shlwapi|comctl32|comdlg32|winmm|version|imm32|"
                    r"setupapi|cfgmgr32|dbghelp|psapi|iphlpapi|rpcrt4|ntdll|msvcrt|dwmapi|uxtheme|winhttp|wininet|"
                    r"userenv|netapi32|dnsapi|mswsock|powrprof|propsys|mfplat|mf|mfreadwrite|avrt|ksuser|dsound|"
                    r"winspool\.drv|uiautomationcore|d3d11|dxgi|d3d12|dxcore|directml|nvcuda|opengl32|imagehlp|"
                    r"wintrust|shcore|normaliz|mpr|credui|wtsapi32|oleacc|msimg32|usp10|bcryptprimitives|"
                    r"cabinet|winusb|hid|msacm32|ucrtbase|vcomp140)(\.dll)?$", re.I)
shipped = {}
for dp, _, fs in os.walk(root):
    for f in fs:
        shipped.setdefault(f.lower(), []).append(os.path.relpath(os.path.join(dp, f), root))
missing = {}
for dp, _, fs in os.walk(root):
    for f in fs:
        if not f.lower().endswith((".dll", ".pyd", ".exe")):
            continue
        p = os.path.join(dp, f)
        out = subprocess.run(["x86_64-w64-mingw32-objdump", "-p", p], capture_output=True, text=True).stdout
        for dll in re.findall(r"DLL Name: (\S+)", out):
            d = dll.lower()
            if SYSTEM.match(d) or d in shipped:
                continue
            missing.setdefault(dll, []).append(os.path.relpath(p, root))
for dll, users in sorted(missing.items()):
    print(f"NOT SHIPPED: {dll:28s} needed by {len(users)}: {users[:3]}")
print("msvcp140 copies:", [v for k, v in shipped.items() if k.startswith("msvcp140")])
print("vcruntime copies:", [v for k, v in shipped.items() if k.startswith("vcruntime")])
