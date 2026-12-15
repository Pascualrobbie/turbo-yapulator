/* Turbo Yapulator.exe - starts the bundled Python app with no console window.
 *
 * Folder layout it expects (all next to the exe):
 *   runtime\python312.dll ...   a private copy of Python
 *   app\turbo_yapulator.py      the app itself
 */
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <windows.h>
#include <shellapi.h>
#include <stdlib.h>
#include <wchar.h>

typedef int(__cdecl *PyMainFn)(int, wchar_t **);

#define PATHLEN 4096

static void fail(const wchar_t *msg)
{
    MessageBoxW(NULL, msg, L"Turbo Yapulator", MB_ICONERROR | MB_OK);
}

static int exists(const wchar_t *path)
{
    return GetFileAttributesW(path) != INVALID_FILE_ATTRIBUTES;
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR cmdline, int show)
{
    static wchar_t exe[PATHLEN], dir[PATHLEN], runtime[PATHLEN], dll[PATHLEN], dll3[PATHLEN], script[PATHLEN];
    (void)inst; (void)prev; (void)cmdline; (void)show;

    DWORD n = GetModuleFileNameW(NULL, exe, PATHLEN);
    if (n == 0 || n >= PATHLEN) {
        fail(L"Couldn't work out where Turbo Yapulator is installed.");
        return 1;
    }
    wcscpy(dir, exe);
    wchar_t *slash = wcsrchr(dir, L'\\');
    if (slash) *slash = 0;

    _snwprintf(runtime, PATHLEN, L"%ls\\runtime", dir);
    _snwprintf(dll, PATHLEN, L"%ls\\python312.dll", runtime);
    _snwprintf(dll3, PATHLEN, L"%ls\\python3.dll", runtime);
    _snwprintf(script, PATHLEN, L"%ls\\app\\turbo_yapulator.py", dir);

    if (!exists(dll) || !exists(script)) {
        fail(L"Some of Turbo Yapulator's files are missing.\n\n"
             L"Unzip the whole folder first (don't run it from inside the zip), and keep "
             L"Turbo Yapulator.exe next to its \"app\" and \"runtime\" folders.");
        return 1;
    }

    /* Use only our private Python, whatever else is installed on this PC. */
    SetEnvironmentVariableW(L"PYTHONHOME", runtime);
    SetEnvironmentVariableW(L"PYTHONPATH", NULL);
    SetEnvironmentVariableW(L"PYTHONSTARTUP", NULL);
    SetEnvironmentVariableW(L"PYTHONNOUSERSITE", L"1");
    SetEnvironmentVariableW(L"PYTHONUTF8", L"1");

    /* Let Python's extension modules find python3.dll etc. in the runtime folder. */
    AddDllDirectory(runtime);
    LoadLibraryExW(dll3, NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
    HMODULE py = LoadLibraryExW(dll, NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
    if (!py) {
        fail(L"Couldn't load Turbo Yapulator's built-in Python.\n\n"
             L"Try re-extracting the folder. If it keeps happening, install the latest "
             L"Microsoft Visual C++ Redistributable (x64).");
        return 1;
    }
    PyMainFn py_main = (PyMainFn)(void (*)(void))GetProcAddress(py, "Py_Main");
    if (!py_main) {
        fail(L"Turbo Yapulator's built-in Python looks damaged. Try re-extracting the folder.");
        return 1;
    }

    int argc = 0;
    wchar_t **argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    wchar_t **args = (wchar_t **)calloc((size_t)argc + 3, sizeof(wchar_t *));
    int k = 0;
    args[k++] = exe;
    args[k++] = script;
    for (int i = 1; argv && i < argc; i++)
        args[k++] = argv[i];
    args[k] = NULL;

    return py_main(k, args);
}
