/*
 * ALDET — Academic Literature Data Extractor (Windows launcher, ALDET.exe)
 *
 * A small native Win32 program that makes ALDET start like any desktop app:
 *
 *   - Shows a branded splash window right away and keeps it up until the
 *     ALDET main window appears (no console window, ever).
 *   - First run: finds Python 3.10+ (offers to install it with winget if it is
 *     missing), creates a private environment (.venv_win) and installs the
 *     packages from _internal\requirements.txt, with live progress shown in the
 *     splash window. Full output goes to _internal\logs\launcher.log.
 *   - Later runs: a marker file in the environment (hash of requirements.txt)
 *     makes startup instant; if requirements.txt changes, components are
 *     updated automatically.
 *   - If the app fails to start, offers a one-click repair.
 *   - Clicking ALDET.exe while ALDET is already open brings that window forward.
 *
 * _internal\bin\build_release.py builds it with MinGW-w64; see that file.
 */

#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#define WIN32_LEAN_AND_MEAN

#include <windows.h>
#include <shellapi.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

#ifndef ALDET_VERSION_LABEL
#define ALDET_VERSION_LABEL L""
#endif

#define BUF 2048
#define APP_ID L"ALDET.AcademicLiteratureDataExtractor"
#define SPLASH_CLASS L"ALDET.Splash"
#define APP_TITLE_PREFIX L"ALDET v"
#define APP_TITLE_PART L"Academic Literature Data Extractor"
#define PYTHON_WINGET_ID L"Python.Python.3.12"
#define PYTHON_DOWNLOAD_URL L"https://www.python.org/downloads/windows/"

#define WM_APP_LAUNCHED (WM_APP + 1)
#define WM_APP_FAIL (WM_APP + 2)
#define WM_APP_QUIT (WM_APP + 3)
#define WM_APP_ASK (WM_APP + 4)

#define TIMER_ANIM 1
#define TIMER_WATCH 2

#define RGBHEX(h) RGB(((h) >> 16) & 0xFF, ((h) >> 8) & 0xFF, (h) & 0xFF)

/* ------------------------------------------------------------------ state */

static wchar_t g_root[BUF];
static wchar_t g_venv[64];       /* ".venv" or ".venv_win" once known */
static HWND g_hwnd;
static HICON g_icon;
static int g_dpi = 96;
static HFONT g_font_title, g_font_sub, g_font_ver, g_font_status, g_font_detail;

static CRITICAL_SECTION g_cs;
static wchar_t g_status[256] = L"Starting ALDET\x2026";
static wchar_t g_detail[256] = L"";
static BOOL g_setup_mode;        /* first-time setup / update in progress */

static int g_alpha;              /* splash fade, 0..255 */
static BOOL g_fading_out;
static DWORD g_anim_start;

static HANDLE g_child;           /* the running ALDET GUI (pythonw) */
static DWORD g_launch_tick;
static BOOL g_force_repair;
static BOOL g_repair_done;
static HANDLE g_log = INVALID_HANDLE_VALUE;
static char g_pkg[128];          /* package pip is currently fetching */
static char g_pip_error[512];    /* last "ERROR:" line from pip */

typedef struct {
    const wchar_t *text;
    UINT flags;
    int result;
} AskRequest;

/* ---------------------------------------------------------------- helpers */

static void fmtw(wchar_t *out, size_t n, const wchar_t *f, ...)
{
    va_list a;
    va_start(a, f);
    _vsnwprintf(out, n, f, a);
    va_end(a);
    out[n - 1] = L'\0';
}

static int S(int v) { return MulDiv(v, g_dpi, 96); }

static BOOL file_exists(const wchar_t *path)
{
    DWORD attr = GetFileAttributesW(path);
    return attr != INVALID_FILE_ATTRIBUTES && !(attr & FILE_ATTRIBUTE_DIRECTORY);
}

static void set_status(const wchar_t *status, const wchar_t *detail)
{
    EnterCriticalSection(&g_cs);
    if (status)
        fmtw(g_status, 256, L"%ls", status);
    if (detail)
        fmtw(g_detail, 256, L"%ls", detail);
    LeaveCriticalSection(&g_cs);
}

static int ask(const wchar_t *text, UINT flags)
{
    AskRequest req = { text, flags, 0 };
    SendMessageW(g_hwnd, WM_APP_ASK, 0, (LPARAM)&req);
    return req.result;
}

static void post_fail(const wchar_t *msg)
{
    PostMessageW(g_hwnd, WM_APP_FAIL, 0, (LPARAM)_wcsdup(msg));
}

/* ------------------------------------------------------------------ logging */

static void log_bytes(const char *data, DWORD len)
{
    DWORD written;
    if (g_log != INVALID_HANDLE_VALUE && len)
        WriteFile(g_log, data, len, &written, NULL);
}

static void log_line(const wchar_t *fmt_str, ...)
{
    wchar_t w[BUF * 2];
    char u[BUF * 6];
    va_list a;
    int n;

    if (g_log == INVALID_HANDLE_VALUE)
        return;
    va_start(a, fmt_str);
    _vsnwprintf(w, BUF * 2, fmt_str, a);
    va_end(a);
    w[BUF * 2 - 1] = L'\0';
    n = WideCharToMultiByte(CP_UTF8, 0, w, -1, u, sizeof(u), NULL, NULL);
    if (n > 1) {
        log_bytes(u, (DWORD)(n - 1));
        log_bytes("\r\n", 2);
    }
}

static void open_log(void)
{
    wchar_t path[BUF];
    SYSTEMTIME t;

    if (g_log != INVALID_HANDLE_VALUE)
        return;
    fmtw(path, BUF, L"%ls\\_internal\\logs", g_root);
    CreateDirectoryW(path, NULL);
    fmtw(path, BUF, L"%ls\\_internal\\logs\\launcher.log", g_root);
    g_log = CreateFileW(path, GENERIC_WRITE, FILE_SHARE_READ, NULL, OPEN_ALWAYS,
                        FILE_ATTRIBUTE_NORMAL, NULL);
    if (g_log == INVALID_HANDLE_VALUE)
        return;
    SetFilePointer(g_log, 0, NULL, FILE_END);
    GetLocalTime(&t);
    log_line(L"\r\n===== ALDET launcher %ls  %04d-%02d-%02d %02d:%02d:%02d =====",
             ALDET_VERSION_LABEL, t.wYear, t.wMonth, t.wDay, t.wHour, t.wMinute, t.wSecond);
}

/* ---------------------------------------------------------------- processes */

/* Runs a hidden process and waits for it; returns its exit code or -1. */
static long run_hidden(const wchar_t *cmdline)
{
    wchar_t cmd[BUF * 2];
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    DWORD code = 0;

    fmtw(cmd, BUF * 2, L"%ls", cmdline);
    ZeroMemory(&si, sizeof(si));
    ZeroMemory(&pi, sizeof(pi));
    si.cb = sizeof(si);
    if (!CreateProcessW(NULL, cmd, NULL, NULL, FALSE, CREATE_NO_WINDOW, NULL, g_root, &si, &pi))
        return -1;
    WaitForSingleObject(pi.hProcess, INFINITE);
    GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return (long)code;
}

/* Turns one line of pip output into a friendly progress detail. */
static void on_output_line(char *line)
{
    wchar_t detail[256];
    char *p = line;
    char *end;

    while (*p == ' ' || *p == '\t')
        p++;

    if (strncmp(p, "Collecting ", 11) == 0) {
        size_t i = 0;
        p += 11;
        while (p[i] && i < sizeof(g_pkg) - 1 && !strchr(" <>=!~[;(", p[i])) {
            g_pkg[i] = p[i];
            i++;
        }
        g_pkg[i] = '\0';
        fmtw(detail, 256, L"Fetching %hs\x2026", g_pkg);
        set_status(NULL, detail);
    } else if (strncmp(p, "Downloading ", 12) == 0 && g_pkg[0]) {
        char size[32] = "";
        char *open = strrchr(p, '(');
        if (open && (end = strchr(open, ')')) && end - open - 1 < (int)sizeof(size)) {
            memcpy(size, open + 1, (size_t)(end - open - 1));
            size[end - open - 1] = '\0';
            fmtw(detail, 256, L"Downloading %hs (%hs)\x2026", g_pkg, size);
        } else {
            fmtw(detail, 256, L"Downloading %hs\x2026", g_pkg);
        }
        set_status(NULL, detail);
    } else if (strncmp(p, "Installing collected packages", 29) == 0) {
        set_status(NULL, L"Installing components\x2026");
    } else if (strncmp(p, "Successfully installed", 22) == 0) {
        set_status(NULL, L"Finishing up\x2026");
    } else if (strncmp(p, "ERROR", 5) == 0) {
        strncpy(g_pip_error, p, sizeof(g_pip_error) - 1);
        g_pip_error[sizeof(g_pip_error) - 1] = '\0';
    }
}

/* Runs a hidden process, logs its output and feeds it to on_output_line. */
static long run_logged(const wchar_t *cmdline)
{
    wchar_t cmd[BUF * 2];
    SECURITY_ATTRIBUTES sa = { sizeof(sa), NULL, TRUE };
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    HANDLE rd = NULL, wr = NULL;
    char buf[4096];
    char line[1024];
    size_t ll = 0;
    DWORD n, code = 0, i;

    log_line(L"> %ls", cmdline);
    if (!CreatePipe(&rd, &wr, &sa, 0))
        return -1;
    SetHandleInformation(rd, HANDLE_FLAG_INHERIT, 0);

    fmtw(cmd, BUF * 2, L"%ls", cmdline);
    ZeroMemory(&si, sizeof(si));
    ZeroMemory(&pi, sizeof(pi));
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdOutput = wr;
    si.hStdError = wr;
    si.hStdInput = NULL;

    if (!CreateProcessW(NULL, cmd, NULL, NULL, TRUE, CREATE_NO_WINDOW, NULL, g_root, &si, &pi)) {
        log_line(L"  (could not start, error %lu)", GetLastError());
        CloseHandle(rd);
        CloseHandle(wr);
        return -1;
    }
    CloseHandle(wr);

    while (ReadFile(rd, buf, sizeof(buf), &n, NULL) && n > 0) {
        log_bytes(buf, n);
        for (i = 0; i < n; i++) {
            char c = buf[i];
            if (c == '\n' || c == '\r') {
                line[ll] = '\0';
                if (ll)
                    on_output_line(line);
                ll = 0;
            } else if (ll < sizeof(line) - 1) {
                line[ll++] = c;
            }
        }
    }
    if (ll) {
        line[ll] = '\0';
        on_output_line(line);
    }
    CloseHandle(rd);

    WaitForSingleObject(pi.hProcess, INFINITE);
    GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    log_line(L"  (exit code %lu)", code);
    return (long)code;
}

/* ------------------------------------------------------------ environment */

static void venv_file(wchar_t *out, const wchar_t *venv, const wchar_t *rel)
{
    fmtw(out, BUF, L"%ls\\%ls\\%ls", g_root, venv, rel);
}

static BOOL venv_usable(const wchar_t *venv)
{
    wchar_t a[BUF], b[BUF];
    venv_file(a, venv, L"Scripts\\python.exe");
    venv_file(b, venv, L"Scripts\\pythonw.exe");
    return file_exists(a) && file_exists(b);
}

/* FNV-1a hash of requirements.txt, so an updated file triggers an update. */
static void requirements_hash(char out[17])
{
    wchar_t path[BUF];
    unsigned long long h = 1469598103934665603ULL;
    unsigned char buf[4096];
    DWORD n, i;
    HANDLE f;

    fmtw(path, BUF, L"%ls\\_internal\\requirements.txt", g_root);
    f = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (f != INVALID_HANDLE_VALUE) {
        while (ReadFile(f, buf, sizeof(buf), &n, NULL) && n > 0) {
            for (i = 0; i < n; i++) {
                if (buf[i] == '\r')
                    continue; /* same hash for CRLF and LF copies */
                h ^= buf[i];
                h *= 1099511628211ULL;
            }
        }
        CloseHandle(f);
    }
    snprintf(out, 17, "%016llx", h);
}

/* 1 = marker matches, 0 = marker differs, -1 = no marker */
static int marker_state(const wchar_t *venv, const char *hash)
{
    wchar_t path[BUF];
    char buf[32] = "";
    DWORD n = 0;
    HANDLE f;

    venv_file(path, venv, L"aldet_ready.txt");
    f = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (f == INVALID_HANDLE_VALUE)
        return -1;
    ReadFile(f, buf, sizeof(buf) - 1, &n, NULL);
    CloseHandle(f);
    buf[n] = '\0';
    return strncmp(buf, hash, 16) == 0 ? 1 : 0;
}

static void write_marker(const wchar_t *venv, const char *hash)
{
    wchar_t path[BUF];
    DWORD w;
    HANDLE f;

    venv_file(path, venv, L"aldet_ready.txt");
    f = CreateFileW(path, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (f != INVALID_HANDLE_VALUE) {
        WriteFile(f, hash, 16, &w, NULL);
        CloseHandle(f);
    }
}

static void delete_marker(const wchar_t *venv)
{
    wchar_t path[BUF];
    venv_file(path, venv, L"aldet_ready.txt");
    DeleteFileW(path);
}

static BOOL gui_imports_ok(const wchar_t *venv)
{
    wchar_t py[BUF], cmd[BUF * 2];
    venv_file(py, venv, L"Scripts\\python.exe");
    fmtw(cmd, BUF * 2, L"\"%ls\" -c \"import PySide6.QtWidgets\"", py);
    return run_hidden(cmd) == 0;
}

/* Fills out with a command prefix for a Python >= 3.10 (e.g. "C:\...\py.exe" -3). */
static BOOL python_ok(const wchar_t *prefix)
{
    wchar_t cmd[BUF * 2];
    fmtw(cmd, BUF * 2, L"%ls -c \"import sys; sys.exit(0 if sys.version_info[:2] >= (3, 10) else 3)\"", prefix);
    return run_hidden(cmd) == 0;
}

static BOOL find_base_python(wchar_t *out)
{
    static const wchar_t *versions[] = { L"314", L"313", L"312", L"311", L"310" };
    wchar_t p[BUF], base[BUF];
    int i, j;

    if (SearchPathW(NULL, L"py.exe", NULL, BUF, p, NULL)) {
        fmtw(out, BUF, L"\"%ls\" -3", p);
        if (python_ok(out))
            return TRUE;
    }
    if (SearchPathW(NULL, L"python.exe", NULL, BUF, p, NULL)) {
        fmtw(out, BUF, L"\"%ls\"", p);
        if (python_ok(out))
            return TRUE;
    }
    /* Default install folders: found even when Python is not on PATH
       (for example right after it was installed by this launcher). */
    for (j = 0; j < 3; j++) {
        const wchar_t *var = j == 0 ? L"LOCALAPPDATA" : j == 1 ? L"ProgramFiles" : L"ProgramFiles(x86)";
        if (!GetEnvironmentVariableW(var, base, BUF))
            continue;
        for (i = 0; i < (int)(sizeof(versions) / sizeof(versions[0])); i++) {
            if (j == 0)
                fmtw(p, BUF, L"%ls\\Programs\\Python\\Python%ls\\python.exe", base, versions[i]);
            else
                fmtw(p, BUF, L"%ls\\Python%ls\\python.exe", base, versions[i]);
            if (!file_exists(p))
                continue;
            fmtw(out, BUF, L"\"%ls\"", p);
            if (python_ok(out))
                return TRUE;
        }
    }
    return FALSE;
}

/* Returns 1 when Python is available, 0 on failure, -1 if the user cancelled. */
static int ensure_python(wchar_t *py, wchar_t *err)
{
    wchar_t winget[BUF], cmd[BUF * 2];
    int answer;

    if (find_base_python(py))
        return 1;

    if (!SearchPathW(NULL, L"winget.exe", NULL, BUF, winget, NULL)) {
        answer = ask(L"ALDET needs Python 3.10 or newer, which was not found on this computer.\n\n"
                     L"Open the Python download page now? After installing Python, "
                     L"open ALDET again.",
                     MB_YESNO | MB_ICONINFORMATION);
        if (answer == IDYES)
            ShellExecuteW(NULL, L"open", PYTHON_DOWNLOAD_URL, NULL, NULL, SW_SHOWNORMAL);
        return -1;
    }

    answer = ask(L"ALDET needs Python 3.10 or newer, which was not found on this computer.\n\n"
                 L"Install Python 3.12 automatically now? It is installed for your user only "
                 L"(no administrator rights needed) and takes a few minutes.\n\n"
                 L"Yes: install now\nNo: open the Python download page instead",
                 MB_YESNOCANCEL | MB_ICONINFORMATION);
    if (answer == IDNO) {
        ShellExecuteW(NULL, L"open", PYTHON_DOWNLOAD_URL, NULL, NULL, SW_SHOWNORMAL);
        return -1;
    }
    if (answer != IDYES)
        return -1;

    set_status(L"Installing Python", L"Downloading Python 3.12 from Microsoft's winget repository\x2026");
    fmtw(cmd, BUF * 2,
         L"\"%ls\" install --id " PYTHON_WINGET_ID L" --exact --scope user --silent "
         L"--accept-package-agreements --accept-source-agreements",
         winget);
    run_logged(cmd);

    if (find_base_python(py))
        return 1;
    fmtw(err, BUF, L"Python could not be installed automatically.\n\n"
                   L"Please install Python 3.10 or newer from python.org, then open ALDET again.");
    return 0;
}

static BOOL pip_install(const wchar_t *venv, wchar_t *err)
{
    wchar_t py[BUF], cmd[BUF * 2];

    venv_file(py, venv, L"Scripts\\python.exe");
    g_pip_error[0] = '\0';

    fmtw(cmd, BUF * 2, L"\"%ls\" -m pip install --upgrade pip", py);
    run_logged(cmd); /* best effort */

    fmtw(cmd, BUF * 2, L"\"%ls\" -m pip install -r \"%ls\\_internal\\requirements.txt\"", py, g_root);
    if (run_logged(cmd) != 0) {
        if (g_pip_error[0])
            fmtw(err, BUF, L"ALDET could not install its components.\n\n%hs\n\n"
                           L"Check your internet connection and try again.", g_pip_error);
        else
            fmtw(err, BUF, L"ALDET could not install its components.\n\n"
                           L"Check your internet connection and try again.");
        return FALSE;
    }
    if (!gui_imports_ok(venv)) {
        fmtw(err, BUF, L"The ALDET interface (PySide6) was installed but cannot be loaded.");
        return FALSE;
    }
    return TRUE;
}

/* Full first-time setup into .venv_win. */
static int fresh_setup(const char *hash, wchar_t *err)
{
    wchar_t py[BUF], cmd[BUF * 2];
    int r;

    g_setup_mode = TRUE;
    open_log();

    set_status(L"Setting up ALDET \x00B7 step 1 of 3", L"Looking for Python\x2026");
    r = ensure_python(py, err);
    if (r != 1)
        return r;

    set_status(L"Setting up ALDET \x00B7 step 2 of 3", L"Creating ALDET's private Python environment\x2026");
    fmtw(cmd, BUF * 2, L"%ls -m venv --clear \"%ls\\.venv_win\"", py, g_root);
    if (run_logged(cmd) != 0 || !venv_usable(L".venv_win")) {
        fmtw(err, BUF, L"ALDET could not create its Python environment (.venv_win).");
        return 0;
    }
    fmtw(g_venv, 64, L".venv_win");

    set_status(L"Setting up ALDET \x00B7 step 3 of 3", L"Downloading components\x2026");
    if (!pip_install(g_venv, err))
        return 0;
    write_marker(g_venv, hash);
    log_line(L"Setup finished.");
    return 1;
}

/* Returns 1 when ready to launch, 0 on failure (err filled), -1 if cancelled. */
static int prepare_environment(wchar_t *err)
{
    char hash[17];
    int marker;

    requirements_hash(hash);
    g_venv[0] = L'\0';
    if (venv_usable(L".venv"))
        fmtw(g_venv, 64, L".venv");
    else if (venv_usable(L".venv_win"))
        fmtw(g_venv, 64, L".venv_win");

    if (!g_venv[0])
        return fresh_setup(hash, err);

    if (g_force_repair) {
        delete_marker(g_venv);
        if (wcscmp(g_venv, L".venv_win") == 0)
            return fresh_setup(hash, err);
    }

    marker = marker_state(g_venv, hash);
    if (marker == 1)
        return 1;
    if (marker == -1 && !g_force_repair) {
        /* Environment made by an older launcher or ALDET.bat: adopt it if it works. */
        set_status(NULL, L"Checking components\x2026");
        if (gui_imports_ok(g_venv)) {
            write_marker(g_venv, hash);
            return 1;
        }
    }

    g_setup_mode = TRUE;
    open_log();
    set_status(L"Updating ALDET components", L"This may take a few minutes\x2026");
    if (pip_install(g_venv, err)) {
        write_marker(g_venv, hash);
        return 1;
    }
    if (wcscmp(g_venv, L".venv_win") == 0)
        return fresh_setup(hash, err);
    return 0;
}

static BOOL launch_gui(wchar_t *err)
{
    wchar_t pyw[BUF], cmd[BUF * 2], logpath[BUF];
    SECURITY_ATTRIBUTES sa = { sizeof(sa), NULL, TRUE };
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    HANDLE out;

    set_status(L"Starting ALDET\x2026", L"");
    venv_file(pyw, g_venv, L"Scripts\\pythonw.exe");
    fmtw(cmd, BUF * 2, L"\"%ls\" \"%ls\\_internal\\src\\gui_app.py\"", pyw, g_root);

    fmtw(logpath, BUF, L"%ls\\_internal\\logs", g_root);
    CreateDirectoryW(logpath, NULL);
    fmtw(logpath, BUF, L"%ls\\_internal\\logs\\gui_startup.log", g_root);
    out = CreateFileW(logpath, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa,
                      CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);

    ZeroMemory(&si, sizeof(si));
    ZeroMemory(&pi, sizeof(pi));
    si.cb = sizeof(si);
    if (out != INVALID_HANDLE_VALUE) {
        si.dwFlags = STARTF_USESTDHANDLES;
        si.hStdOutput = out;
        si.hStdError = out;
        si.hStdInput = NULL;
    }

    AllowSetForegroundWindow(ASFW_ANY);
    if (!CreateProcessW(NULL, cmd, NULL, NULL, out != INVALID_HANDLE_VALUE, CREATE_NO_WINDOW,
                        NULL, g_root, &si, &pi)) {
        if (out != INVALID_HANDLE_VALUE)
            CloseHandle(out);
        fmtw(err, BUF, L"Could not start the ALDET interface (%ls).", pyw);
        return FALSE;
    }
    if (out != INVALID_HANDLE_VALUE)
        CloseHandle(out);
    CloseHandle(pi.hThread);
    g_child = pi.hProcess;
    return TRUE;
}

static DWORD WINAPI worker(LPVOID unused)
{
    wchar_t err[BUF];
    int r;

    (void)unused;
    err[0] = L'\0';
    r = prepare_environment(err);
    if (r == -1) {
        PostMessageW(g_hwnd, WM_APP_QUIT, 0, 0);
        return 0;
    }
    if (r == 0 || !launch_gui(err)) {
        post_fail(err[0] ? err : L"ALDET could not be prepared.");
        return 0;
    }
    PostMessageW(g_hwnd, WM_APP_LAUNCHED, 0, 0);
    return 0;
}

static void start_worker(void)
{
    HANDLE t = CreateThread(NULL, 0, worker, NULL, 0, NULL);
    if (t)
        CloseHandle(t);
}

/* ------------------------------------------------------------- app window */

static BOOL CALLBACK find_app_cb(HWND h, LPARAM lp)
{
    wchar_t title[256], cls[64];

    if (!IsWindowVisible(h) || GetWindow(h, GW_OWNER))
        return TRUE;
    if (!GetWindowTextW(h, title, 256) || wcsncmp(title, APP_TITLE_PREFIX, wcslen(APP_TITLE_PREFIX)) != 0)
        return TRUE;
    if (!wcsstr(title, APP_TITLE_PART))
        return TRUE;
    GetClassNameW(h, cls, 64);
    if (wcsncmp(cls, L"Qt", 2) != 0)
        return TRUE;
    *(HWND *)lp = h;
    return FALSE;
}

static HWND find_app_window(void)
{
    HWND found = NULL;
    EnumWindows(find_app_cb, (LPARAM)&found);
    return found;
}

static void bring_forward(HWND h)
{
    if (IsIconic(h))
        ShowWindow(h, SW_RESTORE);
    SetForegroundWindow(h);
}

/* Last few non-empty lines of the GUI startup log, for error messages. */
static void gui_log_tail(wchar_t *out, size_t n)
{
    wchar_t path[BUF];
    char buf[1200];
    DWORD got = 0;
    LARGE_INTEGER size;
    HANDLE f;
    char *p;
    int lines = 0;

    out[0] = L'\0';
    fmtw(path, BUF, L"%ls\\_internal\\logs\\gui_startup.log", g_root);
    f = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, 0, NULL);
    if (f == INVALID_HANDLE_VALUE)
        return;
    if (GetFileSizeEx(f, &size) && size.QuadPart > (LONGLONG)sizeof(buf) - 1) {
        LARGE_INTEGER off;
        off.QuadPart = size.QuadPart - (LONGLONG)(sizeof(buf) - 1);
        SetFilePointerEx(f, off, NULL, FILE_BEGIN);
    }
    ReadFile(f, buf, sizeof(buf) - 1, &got, NULL);
    CloseHandle(f);
    buf[got] = '\0';

    /* keep only the last line (usually the Python error) */
    while (got && (buf[got - 1] == '\n' || buf[got - 1] == '\r' || buf[got - 1] == ' '))
        buf[--got] = '\0';
    p = buf + got;
    while (p > buf) {
        if (p[-1] == '\n' && ++lines == 1)
            break;
        p--;
    }
    MultiByteToWideChar(CP_UTF8, 0, p, -1, out, (int)n);
    out[n - 1] = L'\0';
}

/* ---------------------------------------------------------------- painting */

static HFONT make_font(int pt_tenths, int weight)
{
    return CreateFontW(-MulDiv(pt_tenths, g_dpi, 720), 0, 0, 0, weight, FALSE, FALSE, FALSE,
                       DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, CLEARTYPE_QUALITY,
                       DEFAULT_PITCH | FF_SWISS, L"Segoe UI");
}

static void fill(HDC dc, int x, int y, int w, int h, COLORREF c)
{
    RECT r = { x, y, x + w, y + h };
    HBRUSH b = CreateSolidBrush(c);
    FillRect(dc, &r, b);
    DeleteObject(b);
}

static COLORREF mix(COLORREF a, COLORREF b, int t /* 0..255 */)
{
    return RGB((GetRValue(a) * (255 - t) + GetRValue(b) * t) / 255,
               (GetGValue(a) * (255 - t) + GetGValue(b) * t) / 255,
               (GetBValue(a) * (255 - t) + GetBValue(b) * t) / 255);
}

/* Horizontal cyan-to-green gradient, drawn in thin slices (no msimg32 needed). */
static void gradient(HDC dc, int x, int y, int w, int h, int full_x, int full_w)
{
    int i, step = 2;
    for (i = 0; i < w; i += step) {
        int t = full_w > 0 ? ((x + i - full_x) * 255) / full_w : 0;
        if (t < 0) t = 0;
        if (t > 255) t = 255;
        fill(dc, x + i, y, (i + step <= w) ? step : w - i, h, mix(RGBHEX(0x0891B2), RGBHEX(0x10B981), t));
    }
}

static void text(HDC dc, HFONT f, COLORREF c, int x, int y, int w, int h, const wchar_t *s)
{
    RECT r = { x, y, x + w, y + h };
    SelectObject(dc, f);
    SetTextColor(dc, c);
    DrawTextW(dc, s, -1, &r, DT_LEFT | DT_SINGLELINE | DT_VCENTER | DT_END_ELLIPSIS | DT_NOPREFIX);
}

static void paint(HWND h, HDC hdc)
{
    RECT rc;
    HDC dc;
    HBITMAP bmp, old_bmp;
    HFONT old_font;
    wchar_t status[256], detail[256];
    BOOL setup;
    int W, H, px, pw, py, seg, pos, a, b;
    DWORD period = 1700, t;
    double u;

    GetClientRect(h, &rc);
    W = rc.right;
    H = rc.bottom;
    dc = CreateCompatibleDC(hdc);
    bmp = CreateCompatibleBitmap(hdc, W, H);
    old_bmp = SelectObject(dc, bmp);
    old_font = SelectObject(dc, g_font_detail);
    SetBkMode(dc, TRANSPARENT);

    EnterCriticalSection(&g_cs);
    fmtw(status, 256, L"%ls", g_status);
    fmtw(detail, 256, L"%ls", g_detail);
    setup = g_setup_mode;
    LeaveCriticalSection(&g_cs);

    /* background, accent strip and hairline border */
    fill(dc, 0, 0, W, H, RGBHEX(0x0B1120));
    gradient(dc, 0, 0, W, S(3), 0, W);
    fill(dc, 0, S(3), 1, H, RGBHEX(0x1E293B));
    fill(dc, W - 1, S(3), 1, H, RGBHEX(0x1E293B));
    fill(dc, 0, H - 1, W, 1, RGBHEX(0x1E293B));

    /* brand block */
    if (g_icon)
        DrawIconEx(dc, S(36), S(44), g_icon, S(72), S(72), 0, NULL, DI_NORMAL);
    text(dc, g_font_title, RGBHEX(0xF8FAFC), S(128), S(40), W - S(160), S(48), L"ALDET");
    text(dc, g_font_sub, RGBHEX(0x94A3B8), S(128), S(88), W - S(160), S(24), APP_TITLE_PART);
    text(dc, g_font_ver, RGBHEX(0x38BDF8), S(128), S(112), W - S(160), S(20), ALDET_VERSION_LABEL);

    /* status */
    text(dc, g_font_status, RGBHEX(0xE2E8F0), S(36), S(184), W - S(72), S(26), status);
    text(dc, g_font_detail, RGBHEX(0x64748B), S(36), S(210), W - S(72), S(22), detail);
    if (setup)
        text(dc, g_font_detail, RGBHEX(0x475569), S(36), H - S(36), W - S(72), S(20),
             L"First-time setup \x00B7 this only happens once");

    /* indeterminate progress bar */
    px = S(36);
    pw = W - S(72);
    py = S(244);
    fill(dc, px, py, pw, S(4), RGBHEX(0x1E293B));
    seg = pw * 30 / 100;
    t = (GetTickCount() - g_anim_start) % period;
    u = (double)t / period;
    u = u * u * (3.0 - 2.0 * u); /* ease in-out */
    pos = px - seg + (int)((pw + seg) * u);
    a = pos < px ? px : pos;
    b = pos + seg > px + pw ? px + pw : pos + seg;
    if (b > a)
        gradient(dc, a, py, b - a, S(4), px, pw);

    BitBlt(hdc, 0, 0, W, H, dc, 0, 0, SRCCOPY);
    SelectObject(dc, old_font);
    SelectObject(dc, old_bmp);
    DeleteObject(bmp);
    DeleteDC(dc);
}

/* ------------------------------------------------------------ window proc */

static void begin_fade_out(void)
{
    g_fading_out = TRUE;
    KillTimer(g_hwnd, TIMER_WATCH);
}

static void show_error_and_quit(const wchar_t *msg, BOOL offer_log)
{
    wchar_t full[BUF * 2], path[BUF];

    ShowWindow(g_hwnd, SW_HIDE);
    if (offer_log) {
        fmtw(full, BUF * 2, L"%ls\n\nOpen the setup log for details?", msg);
        if (MessageBoxW(NULL, full, L"ALDET", MB_YESNO | MB_ICONERROR | MB_SETFOREGROUND) == IDYES) {
            fmtw(path, BUF, L"%ls\\_internal\\logs\\launcher.log", g_root);
            ShellExecuteW(NULL, L"open", path, NULL, NULL, SW_SHOWNORMAL);
        }
    } else {
        MessageBoxW(NULL, msg, L"ALDET", MB_OK | MB_ICONERROR | MB_SETFOREGROUND);
    }
    DestroyWindow(g_hwnd);
}

static void on_watch(void)
{
    HWND app = find_app_window();
    DWORD code = 0;
    wchar_t tail[700], msg[BUF], path[BUF];

    if (app) {
        bring_forward(app);
        begin_fade_out();
        return;
    }
    if (g_child && WaitForSingleObject(g_child, 0) == WAIT_OBJECT_0) {
        GetExitCodeProcess(g_child, &code);
        CloseHandle(g_child);
        g_child = NULL;
        KillTimer(g_hwnd, TIMER_WATCH);
        if (code == 0) {
            begin_fade_out();
            return;
        }
        gui_log_tail(tail, 700);
        if (!g_repair_done) {
            fmtw(msg, BUF, L"ALDET could not start.\n\n%ls%ls"
                           L"Repair ALDET now? Its components will be downloaded and "
                           L"reinstalled (internet connection required).",
                 tail, tail[0] ? L"\n\n" : L"");
            ShowWindow(g_hwnd, SW_HIDE);
            if (MessageBoxW(NULL, msg, L"ALDET", MB_YESNO | MB_ICONWARNING | MB_SETFOREGROUND) == IDYES) {
                g_repair_done = TRUE;
                g_force_repair = TRUE;
                set_status(L"Repairing ALDET", L"Preparing\x2026");
                ShowWindow(g_hwnd, SW_SHOW);
                start_worker();
            } else {
                DestroyWindow(g_hwnd);
            }
            return;
        }
        fmtw(msg, BUF, L"ALDET could not start, even after a repair.\n\n%ls%ls"
                       L"Open the startup log for details?",
             tail, tail[0] ? L"\n\n" : L"");
        ShowWindow(g_hwnd, SW_HIDE);
        if (MessageBoxW(NULL, msg, L"ALDET", MB_YESNO | MB_ICONERROR | MB_SETFOREGROUND) == IDYES) {
            fmtw(path, BUF, L"%ls\\_internal\\logs\\gui_startup.log", g_root);
            ShellExecuteW(NULL, L"open", path, NULL, NULL, SW_SHOWNORMAL);
        }
        DestroyWindow(g_hwnd);
        return;
    }
    if (GetTickCount() - g_launch_tick > 120000)
        begin_fade_out(); /* window not recognised; don't keep the splash forever */
}

static LRESULT CALLBACK wnd_proc(HWND h, UINT m, WPARAM wp, LPARAM lp)
{
    switch (m) {
    case WM_TIMER:
        if (wp == TIMER_ANIM) {
            if (g_fading_out) {
                g_alpha -= 40;
                if (g_alpha <= 0) {
                    DestroyWindow(h);
                    return 0;
                }
            } else if (g_alpha < 255) {
                g_alpha = g_alpha + 32 > 255 ? 255 : g_alpha + 32;
            }
            SetLayeredWindowAttributes(h, 0, (BYTE)g_alpha, LWA_ALPHA);
            InvalidateRect(h, NULL, FALSE);
        } else if (wp == TIMER_WATCH) {
            on_watch();
        }
        return 0;
    case WM_PAINT: {
        PAINTSTRUCT ps;
        HDC hdc = BeginPaint(h, &ps);
        paint(h, hdc);
        EndPaint(h, &ps);
        return 0;
    }
    case WM_ERASEBKGND:
        return 1;
    case WM_NCHITTEST:
        return HTCAPTION; /* drag the splash anywhere */
    case WM_APP_ASK: {
        AskRequest *req = (AskRequest *)lp;
        req->result = MessageBoxW(h, req->text, L"ALDET", req->flags | MB_SETFOREGROUND);
        return 0;
    }
    case WM_APP_LAUNCHED:
        g_launch_tick = GetTickCount();
        SetTimer(h, TIMER_WATCH, 150, NULL);
        return 0;
    case WM_APP_FAIL: {
        wchar_t *msg = (wchar_t *)lp;
        show_error_and_quit(msg ? msg : L"ALDET could not start.", g_log != INVALID_HANDLE_VALUE);
        free(msg);
        return 0;
    }
    case WM_APP_QUIT:
        DestroyWindow(h);
        return 0;
    case WM_CLOSE:
        return 0; /* the splash closes itself */
    case WM_DESTROY:
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(h, m, wp, lp);
}

/* -------------------------------------------------------------- platform */

static void set_app_user_model_id(void)
{
    typedef HRESULT(WINAPI * Fn)(PCWSTR);
    HMODULE shell = GetModuleHandleW(L"shell32.dll");
    Fn fn = shell ? (Fn)(void *)GetProcAddress(shell, "SetCurrentProcessExplicitAppUserModelID") : NULL;
    if (fn)
        fn(APP_ID);
}

static void round_corners(HWND h)
{
    typedef HRESULT(WINAPI * Fn)(HWND, DWORD, LPCVOID, DWORD);
    HMODULE dwm = LoadLibraryW(L"dwmapi.dll");
    Fn fn = dwm ? (Fn)(void *)GetProcAddress(dwm, "DwmSetWindowAttribute") : NULL;
    DWORD round = 2; /* DWMWCP_ROUND, Windows 11 (ignored elsewhere) */
    if (fn)
        fn(h, 33 /* DWMWA_WINDOW_CORNER_PREFERENCE */, &round, sizeof(round));
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, LPWSTR args, int show)
{
    wchar_t path[BUF], *slash;
    WNDCLASSEXW wc;
    HANDLE mutex;
    HWND existing;
    HDC screen;
    MONITORINFO mi;
    POINT cursor;
    MSG msg;
    int W, H;
    DWORD len;

    (void)prev;
    (void)args;
    (void)show;

    set_app_user_model_id();

    /* Already open? Bring it forward instead of starting a second copy. */
    mutex = CreateMutexW(NULL, FALSE, L"Local\\ALDET.Launcher");
    if (GetLastError() == ERROR_ALREADY_EXISTS) {
        existing = FindWindowW(SPLASH_CLASS, NULL);
        if (existing)
            SetForegroundWindow(existing);
        return 0;
    }
    existing = find_app_window();
    if (existing) {
        bring_forward(existing);
        return 0;
    }

    len = GetModuleFileNameW(NULL, g_root, BUF);
    if (len == 0 || len >= BUF) {
        MessageBoxW(NULL, L"Could not determine the ALDET folder.", L"ALDET", MB_OK | MB_ICONERROR);
        return 1;
    }
    slash = wcsrchr(g_root, L'\\');
    if (slash)
        *slash = L'\0';

    fmtw(path, BUF, L"%ls\\_internal\\src\\gui_app.py", g_root);
    if (!file_exists(path)) {
        MessageBoxW(NULL,
                    L"ALDET's program files were not found next to ALDET.exe.\n\n"
                    L"Keep ALDET.exe inside the extracted ALDET folder (with its _internal folder), "
                    L"or extract the ALDET Windows archive again.",
                    L"ALDET", MB_OK | MB_ICONERROR);
        return 1;
    }

    /* Child processes: UTF-8 output, quiet non-interactive pip. */
    SetEnvironmentVariableW(L"PYTHONUTF8", L"1");
    SetEnvironmentVariableW(L"PYTHONIOENCODING", L"utf-8");
    SetEnvironmentVariableW(L"PYTHONUNBUFFERED", L"1");
    SetEnvironmentVariableW(L"PIP_NO_INPUT", L"1");
    SetEnvironmentVariableW(L"PIP_DISABLE_PIP_VERSION_CHECK", L"1");

    InitializeCriticalSection(&g_cs);

    screen = GetDC(NULL);
    g_dpi = GetDeviceCaps(screen, LOGPIXELSY);
    ReleaseDC(NULL, screen);
    if (g_dpi <= 0)
        g_dpi = 96;

    g_icon = (HICON)LoadImageW(inst, MAKEINTRESOURCEW(1), IMAGE_ICON, S(72), S(72), LR_DEFAULTCOLOR);
    g_font_title = make_font(270, FW_SEMIBOLD);
    g_font_sub = make_font(110, FW_NORMAL);
    g_font_ver = make_font(95, FW_SEMIBOLD);
    g_font_status = make_font(110, FW_SEMIBOLD);
    g_font_detail = make_font(95, FW_NORMAL);

    ZeroMemory(&wc, sizeof(wc));
    wc.cbSize = sizeof(wc);
    wc.style = CS_DROPSHADOW;
    wc.lpfnWndProc = wnd_proc;
    wc.hInstance = inst;
    wc.hIcon = LoadIconW(inst, MAKEINTRESOURCEW(1));
    wc.hIconSm = (HICON)LoadImageW(inst, MAKEINTRESOURCEW(1), IMAGE_ICON, GetSystemMetrics(SM_CXSMICON),
                                   GetSystemMetrics(SM_CYSMICON), LR_DEFAULTCOLOR);
    wc.hCursor = LoadCursorW(NULL, (LPCWSTR)IDC_ARROW);
    wc.lpszClassName = SPLASH_CLASS;
    RegisterClassExW(&wc);

    /* Center on the monitor the user is working on. */
    W = S(520);
    H = S(300);
    GetCursorPos(&cursor);
    mi.cbSize = sizeof(mi);
    GetMonitorInfoW(MonitorFromPoint(cursor, MONITOR_DEFAULTTOPRIMARY), &mi);

    g_hwnd = CreateWindowExW(WS_EX_LAYERED | WS_EX_APPWINDOW, SPLASH_CLASS, L"ALDET", WS_POPUP,
                             mi.rcWork.left + (mi.rcWork.right - mi.rcWork.left - W) / 2,
                             mi.rcWork.top + (mi.rcWork.bottom - mi.rcWork.top - H) / 2, W, H,
                             NULL, NULL, inst, NULL);
    if (!g_hwnd)
        return 1;
    round_corners(g_hwnd);
    SetLayeredWindowAttributes(g_hwnd, 0, 0, LWA_ALPHA);
    ShowWindow(g_hwnd, SW_SHOWNORMAL);
    SetForegroundWindow(g_hwnd);
    g_anim_start = GetTickCount();
    SetTimer(g_hwnd, TIMER_ANIM, 16, NULL);

    start_worker();

    while (GetMessageW(&msg, NULL, 0, 0) > 0) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }

    if (g_log != INVALID_HANDLE_VALUE)
        CloseHandle(g_log);
    if (mutex)
        CloseHandle(mutex);
    return 0;
}
