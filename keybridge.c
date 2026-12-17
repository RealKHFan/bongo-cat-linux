/*
 * keybridge.exe - Bongo Cat bridge, Windows side.
 *
 * Runs INSIDE Bongo Cat's Proton prefix (bongo-launch.sh starts it through
 * PROTON_REMOTE_DEBUG_CMD, so it shares Bongo Cat's wineserver).
 *
 * Why it exists: on Linux, Wine only receives input while one of its own
 * windows is focused, so Bongo Cat can't "hear" you typing in Firefox,
 * Discord, etc. keyreader.py (Linux side) reads your keyboard and sends
 * anonymous taps here over 127.0.0.1; this program replays them with
 * SendInput() so Bongo Cat's global input hooks see them.
 *
 * Protocol (one byte per event):
 *   'A'..'Z'  tap this letter          'a'..'z'  that letter was let go
 *   '2'       a mouse click, replayed as a paw tap (default)
 *   '1'       a mouse click, replayed as a real click ('real' mode only)
 *   '0'       mouse button let go
 * Anything else is ignored, so nothing but plain letters and a plain left
 * click can ever be injected (no F-keys, no modifiers, no Alt+F4).
 *
 * Why clicks become paw taps by default: Bongo Cat is a Unity game reading raw
 * mouse input, so a replayed click reaches its interface at Wine's last known
 * cursor position - wherever your mouse last was over the cat, e.g. on a
 * chest - no matter where your real mouse is. Paw taps count exactly the same
 * on the counter and never touch the interface.
 *
 * Each tap is a real down -> hold -> up cycle with a minimum hold time, so a
 * game that samples key state once a frame still sees it, and taps queued on
 * the same letter are played out one after another instead of merging. That
 * is why keyreader.py spreads your typing over 26 letters: 30 keys at once
 * become 30 separate taps instead of 2.
 *
 * If Wine itself is receiving real input (you clicked on / are typing into
 * the Bongo Cat window), forwarding pauses briefly so taps aren't counted
 * twice.
 *
 * Click fix (BONGO_FORCE_CLICKABLE=1): with Bongo Cat's Transparency Fix (F3)
 * on, the see-through parts are real holes in the window, so the extra
 * "click-through" flag Bongo Cat sets isn't needed - but on Wayland Bongo Cat
 * can't see the mouse to switch it off again, so the cat can never be
 * clicked. This clears that flag on Bongo Cat's colour-keyed window: the cat
 * itself becomes clickable, the see-through area still passes clicks through.
 *
 * Build:  x86_64-w64-mingw32-gcc -O2 -s -mwindows -o keybridge.exe keybridge.c -lws2_32
 */
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <tlhelp32.h>
#include <dbghelp.h>
#include <psapi.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdarg.h>
#include <wchar.h>
#include <string.h>

#define DEFAULT_PORT      47811
#define BRIDGE_MAGIC      ((ULONG_PTR)0x0B0C0CA7u)  /* tags our own injected events */
#define RELAY_MAGIC       ((ULONG_PTR)0x0B0C0CA8u)  /* tags real mouse input we re-send */
#define RELAY_MAX          512
#define KEY_GRACE_MS      1500   /* pause keys after real typing into Wine */
#define MOUSE_GRACE_MS     400   /* pause clicks after a real click in Wine */
#define MOUSE_ARM_MS        60   /* let a real click land before replaying ours */
#define FIX_LOG_MS       60000   /* how often to report click-fix activity */
#define TICK_MS              5   /* worker thread resolution */
#define HOLD_MS             55   /* how long an injected tap stays down */
#define GAP_MS              35   /* gap before the same letter taps again (>2 frames) */
#define MAX_QUEUED           8   /* per letter, so a key-mash can't run away */
#define MAX_HIDDEN          16   /* windows we can shield during a click */
#define MAX_CATS             4   /* colour-keyed Bongo Cat windows we track */
#define FIX_SCAN_MS        500   /* full window scan; known cat windows: every tick */
#define PROBE_MS           250   /* input probe (diagnostics only), see below */
#define MAX_PROBE_CLICKS     8   /* clicks remembered between two probe ticks */
#define MAX_PROBE_LOGS      30   /* "click at" lines per minute */
#define STACK_TRIGGER     L"dump-stack"  /* create this file next to keybridge.exe for a snapshot */
#define MAX_FRAMES          24
#define GAME_EXE           L"BongoCat.exe"
#define GAME_CHECK_MS     1000   /* how often to look at Bongo Cat's process */
#define GAME_GONE_MS      5000   /* quit this long after Bongo Cat is gone (a restart is faster) */

static volatile LONG g_last_real_key = 0;    /* GetTickCount() of last real key Wine saw */
static volatile LONG g_last_real_click = 0;  /* ... and last real mouse click */
static volatile LONG g_real_downs = 0;       /* real button presses not yet matched to a paw tap */
static FILE *g_log = NULL;
static unsigned short g_port = DEFAULT_PORT;
static BOOL g_force_clickable = FALSE;
static BOOL g_real_mouse = FALSE;
static CRITICAL_SECTION g_lock;

/* input probe: filled by the hooks, read by the worker */
static CRITICAL_SECTION g_probe_lock;
static POINT g_probe_pts[MAX_PROBE_CLICKS];
static int g_probe_n;
static volatile LONG g_real_clicks_min = 0;  /* real clicks Wine got this minute */
static volatile LONG g_real_keys_min = 0;    /* ... and real key presses */
static volatile LONG g_real_fkey = 0;        /* last F1-F12 Wine got, 0 = none */

/* Low-level hooks form a chain, newest first, and the first hook's answer
 * decides whether a click or key reaches any window. Bongo Cat installs its
 * own hook after keybridge starts, so it sits in front. In the broken state
 * real clicks and keys reached neither Bongo Cat's windows nor keybridge's
 * hook while everything else worked - what happens when a hook in front
 * blocks them. So keybridge re-installs its hooks every few seconds to stay
 * first, still hands everything down the chain (Bongo Cat keeps counting),
 * and lets real input through even when a hook behind it says block. */
#define REHOOK_MS         3000
static HHOOK g_kb_hook, g_mouse_hook;

/* Mouse relay. In the broken state Bongo Cat still gets your clicks, but at
 * one frozen spot: Unity's idea of where the mouse is stopped moving, while
 * the clicks Wine passes on carry the right positions. Input injected inside
 * Wine (how the taps arrive) still works there. With the relay on, the hook
 * holds back each real mouse event and the worker sends the same event
 * again through injection - a click with a move to its spot first. Switched
 * on and off by creating "relay-on" / "relay-off" next to keybridge.exe. */
typedef struct { WPARAM wp; POINT pt; DWORD data; } RelayEvent;
static CRITICAL_SECTION g_relay_lock;
static RelayEvent g_relay_q[RELAY_MAX];
static int g_relay_n;
static volatile LONG g_relay_on = 0;
static volatile LONG g_real_moves_min = 0;      /* real mouse moves Wine got */
static volatile LONG g_relayed_clicks_min = 0, g_relayed_moves_min = 0;

/* Raw input monitor. Unity's input system reads raw input, which Proton makes
 * in a separate desktop process from X11's raw events - not from the window
 * messages the hooks see. keybridge registers for raw input in the
 * background (RIDEV_INPUTSINK) and counts what arrives, so the log shows
 * whether real raw movement still reaches Bongo Cat when its pointer
 * freezes. Its own injected events carry its marker and are left out. */
static volatile LONG g_raw_rel_moves_min = 0, g_raw_abs_moves_min = 0;
static volatile LONG g_raw_clicks_min = 0, g_raw_keys_min = 0;
static volatile LONG g_raw_abs_x = -1, g_raw_abs_y = -1;  /* last absolute raw move, 0..65535 */
static volatile LONG g_blocked_clicks_min = 0;  /* real clicks/moves a later hook blocked */
static volatile LONG g_blocked_keys_min = 0;
static volatile LONG g_block_seen = 0;

static void logmsg(const char *fmt, ...)
{
    SYSTEMTIME t;
    va_list ap;
    if (!g_log) return;
    GetLocalTime(&t);
    fprintf(g_log, "[%02u:%02u:%02u] ", t.wHour, t.wMinute, t.wSecond);
    va_start(ap, fmt);
    vfprintf(g_log, fmt, ap);
    va_end(ap);
    fputc('\n', g_log);
    fflush(g_log);
}

static void open_log(void)
{
    WCHAR path[MAX_PATH + 16];
    DWORD n = GetModuleFileNameW(NULL, path, MAX_PATH);
    if (n == 0 || n >= MAX_PATH) return;
    WCHAR *dot = wcsrchr(path, L'.');
    if (dot) wcscpy(dot, L".log"); else wcscat(path, L".log");
    g_log = _wfopen(path, L"w");
}

/* ---- Low-level hooks: notice when Wine gets REAL input (its window is focused) ---- */

static LRESULT CALLBACK kb_hook(int code, WPARAM wp, LPARAM lp)
{
    if (code == HC_ACTION) {
        const KBDLLHOOKSTRUCT *k = (const KBDLLHOOKSTRUCT *)lp;
        if (k->dwExtraInfo != BRIDGE_MAGIC && !(k->flags & LLKHF_INJECTED)) {
            LONG now = (LONG)GetTickCount();
            InterlockedExchange(&g_last_real_key, now ? now : 1);
            if (wp == WM_KEYDOWN || wp == WM_SYSKEYDOWN) {
                InterlockedIncrement(&g_real_keys_min);
                if (k->vkCode >= VK_F1 && k->vkCode <= VK_F12)
                    InterlockedExchange(&g_real_fkey, (LONG)(k->vkCode - VK_F1 + 1));
            }
            if (CallNextHookEx(NULL, code, wp, lp) != 0) {   /* a hook behind us said block */
                if (wp == WM_KEYDOWN || wp == WM_SYSKEYDOWN) InterlockedIncrement(&g_blocked_keys_min);
                InterlockedExchange(&g_block_seen, 1);
            }
            return 0;                                         /* real keys always go through */
        }
    }
    return CallNextHookEx(NULL, code, wp, lp);
}

/* a real (not injected) click, for the double-count guard and the input probe */
static void note_real_mouse(WPARAM wp, const MSLLHOOKSTRUCT *m)
{
    LONG now = (LONG)GetTickCount();
    InterlockedExchange(&g_last_real_click, now ? now : 1);
    if (wp == WM_LBUTTONDOWN || wp == WM_RBUTTONDOWN ||
        wp == WM_MBUTTONDOWN || wp == WM_XBUTTONDOWN) {
        InterlockedIncrement(&g_real_downs);
        InterlockedIncrement(&g_real_clicks_min);
        EnterCriticalSection(&g_probe_lock);
        if (g_probe_n < MAX_PROBE_CLICKS) g_probe_pts[g_probe_n++] = m->pt;
        LeaveCriticalSection(&g_probe_lock);
    }
}

static LRESULT CALLBACK raw_proc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp)
{
    if (msg == WM_INPUT) {
        RAWINPUT raw;
        UINT size = sizeof(raw);
        if (GetRawInputData((HRAWINPUT)lp, RID_INPUT, &raw, &size, sizeof(RAWINPUTHEADER)) != (UINT)-1) {
            if (raw.header.dwType == RIM_TYPEMOUSE) {
                const RAWMOUSE *m = &raw.data.mouse;
                ULONG_PTR extra = m->ulExtraInformation;
                if (extra != BRIDGE_MAGIC && extra != RELAY_MAGIC) {
                    if (m->usFlags & MOUSE_MOVE_ABSOLUTE) {
                        InterlockedIncrement(&g_raw_abs_moves_min);
                        InterlockedExchange(&g_raw_abs_x, m->lLastX);
                        InterlockedExchange(&g_raw_abs_y, m->lLastY);
                    } else if (m->lLastX || m->lLastY) {
                        InterlockedIncrement(&g_raw_rel_moves_min);
                    }
                    if (m->usButtonFlags & (RI_MOUSE_LEFT_BUTTON_DOWN | RI_MOUSE_RIGHT_BUTTON_DOWN |
                                            RI_MOUSE_MIDDLE_BUTTON_DOWN | RI_MOUSE_BUTTON_4_DOWN |
                                            RI_MOUSE_BUTTON_5_DOWN))
                        InterlockedIncrement(&g_raw_clicks_min);
                }
            } else if (raw.header.dwType == RIM_TYPEKEYBOARD) {
                const RAWKEYBOARD *k = &raw.data.keyboard;
                if (k->ExtraInformation != BRIDGE_MAGIC && !(k->Flags & RI_KEY_BREAK))
                    InterlockedIncrement(&g_raw_keys_min);
            }
        }
    }
    return DefWindowProcW(hwnd, msg, wp, lp);
}

static void start_raw_monitor(HINSTANCE hinst)
{
    WNDCLASSW wc;
    RAWINPUTDEVICE rid[2];
    HWND w;

    ZeroMemory(&wc, sizeof(wc));
    wc.lpfnWndProc = raw_proc;
    wc.hInstance = hinst;
    wc.lpszClassName = L"BongoBridgeRawMonitor";
    if (!RegisterClassW(&wc)) return;
    w = CreateWindowExW(0, wc.lpszClassName, L"", 0, 0, 0, 0, 0, HWND_MESSAGE, NULL, hinst, NULL);
    if (!w) {
        logmsg("raw input monitor: no window (%lu)", GetLastError());
        return;
    }
    rid[0].usUsagePage = 0x01; rid[0].usUsage = 0x02;      /* mouse */
    rid[0].dwFlags = RIDEV_INPUTSINK; rid[0].hwndTarget = w;
    rid[1].usUsagePage = 0x01; rid[1].usUsage = 0x06;      /* keyboard */
    rid[1].dwFlags = RIDEV_INPUTSINK; rid[1].hwndTarget = w;
    if (!RegisterRawInputDevices(rid, 2, sizeof(RAWINPUTDEVICE)))
        logmsg("raw input monitor: can't register (%lu)", GetLastError());
}

static LRESULT CALLBACK mouse_hook(int code, WPARAM wp, LPARAM lp)
{
    if (code == HC_ACTION) {
        const MSLLHOOKSTRUCT *m = (const MSLLHOOKSTRUCT *)lp;
        if (m->dwExtraInfo != BRIDGE_MAGIC && !(m->flags & LLMHF_INJECTED)) {
            BOOL down = wp == WM_LBUTTONDOWN || wp == WM_RBUTTONDOWN ||
                        wp == WM_MBUTTONDOWN || wp == WM_XBUTTONDOWN;
            if (wp == WM_MOUSEMOVE) InterlockedIncrement(&g_real_moves_min);
            if (g_relay_on) {
                BOOL queued = FALSE;
                if (wp != WM_MOUSEMOVE && wp != WM_MOUSEWHEEL && wp != WM_MOUSEHWHEEL)
                    note_real_mouse(wp, m);
                EnterCriticalSection(&g_relay_lock);
                if (g_relay_n < RELAY_MAX) {
                    g_relay_q[g_relay_n].wp = wp;
                    g_relay_q[g_relay_n].pt = m->pt;
                    g_relay_q[g_relay_n].data = m->mouseData;
                    g_relay_n++;
                    queued = TRUE;
                }
                LeaveCriticalSection(&g_relay_lock);
                if (queued) return 1;        /* held back; the worker sends it again */
            }
            if (CallNextHookEx(NULL, code, wp, lp) != 0) {   /* a hook behind us said block */
                if (down) InterlockedIncrement(&g_blocked_clicks_min);
                InterlockedExchange(&g_block_seen, 1);
            }
            if (wp != WM_MOUSEMOVE && wp != WM_MOUSEWHEEL && wp != WM_MOUSEHWHEEL)
                note_real_mouse(wp, m);
            return 0;                                         /* real mouse input always goes through */
        }
    }
    return CallNextHookEx(NULL, code, wp, lp);
}

static BOOL recently(volatile LONG *stamp, DWORD window_ms)
{
    LONG last = *stamp;
    if (last == 0) return FALSE;
    return (DWORD)GetTickCount() - (DWORD)last < window_ms;
}

/* ---- Injection ---- */

static void send_key(WORD vk, BOOL up)
{
    INPUT in;
    ZeroMemory(&in, sizeof(in));
    in.type = INPUT_KEYBOARD;
    in.ki.wVk = vk;
    in.ki.wScan = (WORD)MapVirtualKeyW(vk, MAPVK_VK_TO_VSC);
    in.ki.dwFlags = up ? KEYEVENTF_KEYUP : 0;
    in.ki.dwExtraInfo = BRIDGE_MAGIC;
    if (SendInput(1, &in, sizeof(in)) != 1)
        logmsg("SendInput failed (error %lu)", GetLastError());
}

static void send_click(BOOL up)
{
    INPUT in;
    ZeroMemory(&in, sizeof(in));
    in.type = INPUT_MOUSE;
    in.mi.dwFlags = up ? MOUSEEVENTF_LEFTUP : MOUSEEVENTF_LEFTDOWN;
    in.mi.dwExtraInfo = BRIDGE_MAGIC;
    if (SendInput(1, &in, sizeof(in)) != 1)
        logmsg("SendInput (mouse) failed (error %lu)", GetLastError());
}

/* ---- Shielding windows during an injected click -------------------------
 * An injected click is seen by Bongo Cat's global mouse hook no matter what,
 * but it would ALSO land on whatever window sits under Wine's cursor - which
 * on Wayland is usually Bongo Cat itself, so the click could press its
 * buttons. While the injected click is in flight we set the standard
 * click-through flag on Bongo Cat's windows, so the click reaches the hook
 * and then falls through to nothing. Real clicks are unaffected: the shield
 * is up for about one frame.
 */
static HWND g_hidden[MAX_HIDDEN];
static int g_hidden_count;
static DWORD g_self_pid;

static BOOL CALLBACK shield_window(HWND hwnd, LPARAM unused)
{
    DWORD pid = 0;
    LONG_PTR ex;
    (void)unused;
    if (g_hidden_count >= MAX_HIDDEN) return FALSE;
    if (!IsWindowVisible(hwnd)) return TRUE;
    GetWindowThreadProcessId(hwnd, &pid);
    if (pid == g_self_pid) return TRUE;
    ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
    if (ex & WS_EX_TRANSPARENT) return TRUE;      /* already passes clicks through */
    SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex | WS_EX_TRANSPARENT);
    g_hidden[g_hidden_count++] = hwnd;
    return TRUE;
}

static void shield_up(void)
{
    g_hidden_count = 0;
    EnumWindows(shield_window, 0);
}

static void shield_down(void)
{
    int i;
    for (i = 0; i < g_hidden_count; i++) {
        if (IsWindow(g_hidden[i])) {
            LONG_PTR ex = GetWindowLongPtrW(g_hidden[i], GWL_EXSTYLE);
            SetWindowLongPtrW(g_hidden[i], GWL_EXSTYLE, ex & ~WS_EX_TRANSPARENT);
        }
    }
    g_hidden_count = 0;
}

/* ---- Tap scheduler ------------------------------------------------------
 * One slot per letter plus one for the mouse. A slot plays out queued taps as
 * down -> hold HOLD_MS -> up -> wait GAP_MS -> next, so every tap is a clean
 * state change even for a game that only samples input once a frame.
 */
typedef struct {
    int queued;        /* taps still owed */
    BOOL down;
    DWORD stamp;       /* when the current phase started */
    DWORD armed;       /* when the oldest queued tap arrived (mouse only) */
} Slot;

static Slot g_keys[26];
static Slot g_mouse;

/* clicks replayed as paw taps: held back MOUSE_ARM_MS so a real click on the
   cat itself (which Wine sees directly) can cancel them - no double counting */
static int g_mpaw_pending;
static DWORD g_mpaw_armed;
static BOOL g_mpaw_right;
static LONG g_taps_done;

static void queue_tap(Slot *s)
{
    if (s->queued >= MAX_QUEUED) return;
    if (s->queued == 0) s->armed = GetTickCount();
    s->queued++;
}

static void pump_slot(Slot *s, DWORD now, int index)   /* index -1 = mouse */
{
    if (s->down) {
        if (now - s->stamp < HOLD_MS) return;
        if (index >= 0) {
            send_key((WORD)('A' + index), TRUE);
        } else {
            send_click(TRUE);
            shield_down();
        }
        s->down = FALSE;
        s->stamp = now;
        return;
    }
    if (s->queued <= 0 || now - s->stamp < GAP_MS) return;
    if (index >= 0) {
        if (recently(&g_last_real_key, KEY_GRACE_MS)) { s->queued = 0; return; }
        send_key((WORD)('A' + index), FALSE);
    } else {
        /* Wait a moment before clicking. If you clicked the cat itself, Wine
           gets that click for real at almost the same instant; this makes
           sure the real one always lands first so we can drop ours instead
           of counting the click twice. */
        if (now - s->armed < MOUSE_ARM_MS) return;
        if (recently(&g_last_real_click, MOUSE_GRACE_MS)) { s->queued = 0; return; }
        shield_up();
        send_click(FALSE);
    }
    s->queued--;
    s->down = TRUE;
    s->stamp = now;
    g_taps_done++;
}

static void release_all(void)
{
    int i;
    DWORD now = GetTickCount();
    for (i = 0; i < 26; i++) {
        g_keys[i].queued = 0;
        if (g_keys[i].down) { send_key((WORD)('A' + i), TRUE); g_keys[i].down = FALSE; g_keys[i].stamp = now; }
    }
    g_mouse.queued = 0;
    if (g_mouse.down) { send_click(TRUE); shield_down(); g_mouse.down = FALSE; g_mouse.stamp = now; }
}

static void handle_byte(unsigned char c)
{
    EnterCriticalSection(&g_lock);
    if (c >= 'A' && c <= 'Z')      queue_tap(&g_keys[c - 'A']);
    else if (c == '1')             { if (g_real_mouse) queue_tap(&g_mouse); }
    else if (c == '2' && g_mpaw_pending < MAX_QUEUED) {
        if (g_mpaw_pending == 0) g_mpaw_armed = GetTickCount();
        g_mpaw_pending++;
    }
    /* lowercase letters and '0' are "let go" hints; the tap cycle already ends
       by itself, so there is nothing to do and nothing can stay stuck down. */
    LeaveCriticalSection(&g_lock);
}

/* ---- Click fix ---- */

static int g_fixed_now;
static HWND g_logged_hwnd;

/* Bongo Cat's colour-keyed windows. Asking Wine about another program's
   windows costs a round trip to the wine server each time, so only these few
   are checked every tick; a full scan for new ones runs every FIX_SCAN_MS. */
static HWND g_cats[MAX_CATS];
static int g_cat_count;

static void remember_cat(HWND hwnd)
{
    int i;
    for (i = 0; i < g_cat_count; i++)
        if (g_cats[i] == hwnd) return;
    if (g_cat_count < MAX_CATS) g_cats[g_cat_count++] = hwnd;
}

static BOOL CALLBACK fix_window(HWND hwnd, LPARAM unused)
{
    DWORD pid = 0;
    COLORREF key = 0;
    BYTE alpha = 0;
    DWORD flags = 0;
    LONG_PTR ex;
    (void)unused;

    if (!IsWindowVisible(hwnd)) return TRUE;
    GetWindowThreadProcessId(hwnd, &pid);
    if (pid == g_self_pid) return TRUE;

    ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
    if (!(ex & WS_EX_LAYERED)) return TRUE;

    if (!GetLayeredWindowAttributes(hwnd, &key, &alpha, &flags) || !(flags & LWA_COLORKEY))
        return TRUE;   /* only with Transparency Fix on - otherwise the whole window would block clicks */

    remember_cat(hwnd);
    if (!(ex & WS_EX_TRANSPARENT)) return TRUE;   /* already clickable */
    SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex & ~WS_EX_TRANSPARENT);
    g_fixed_now++;
    if (hwnd != g_logged_hwnd) {
        g_logged_hwnd = hwnd;
        logmsg("click fix: made window %p clickable (Transparency Fix colour %06lx)",
               (void *)hwnd, (unsigned long)key);
    }
    return TRUE;
}

/* ---- Geometry log: where Wine thinks the screens and the cat are ---- */

static BOOL CALLBACK log_monitor(HMONITOR mon, HDC dc, LPRECT r, LPARAM n)
{
    MONITORINFO mi;
    (void)dc;
    mi.cbSize = sizeof(mi);
    if (GetMonitorInfoW(mon, &mi))
        logmsg("screen %d: %ld,%ld  %ldx%ld%s", (int)(++*(int *)n), r->left, r->top,
               r->right - r->left, r->bottom - r->top,
               (mi.dwFlags & MONITORINFOF_PRIMARY) ? "  (primary)" : "");
    return TRUE;
}

static void log_screens(void)
{
    int n = 0;
    EnumDisplayMonitors(NULL, NULL, log_monitor, (LPARAM)&n);
}

/* the cheap per-tick check: one question to Wine per known cat window */
static void fix_known_cats(void)
{
    int i;
    for (i = 0; i < g_cat_count; i++) {
        LONG_PTR ex = GetWindowLongPtrW(g_cats[i], GWL_EXSTYLE);
        if (!ex) {                                 /* window is gone: forget it */
            g_cats[i--] = g_cats[--g_cat_count];
            continue;
        }
        if (ex & WS_EX_TRANSPARENT) fix_window(g_cats[i], 0);
    }
}

static void log_cat_windows(void)
{
    static RECT last[MAX_CATS];
    RECT r;
    int i;
    for (i = 0; i < g_cat_count; i++) {
        if (!GetWindowRect(g_cats[i], &r) || EqualRect(&r, &last[i])) continue;
        last[i] = r;
        logmsg("cat window %d: %ld,%ld  %ldx%ld", i + 1, r.left, r.top,
               r.right - r.left, r.bottom - r.top);
    }
}

/* ---- Input probe (diagnostics only, changes nothing) ---------------------
 * After another game closes, Bongo Cat can stop reacting to the mouse and F3
 * while KDE still hands it the clicks. These lines show where Wine sends each
 * click, which state Bongo Cat's window is in, and which Wine windows sit
 * above it, so bongo-diagnose.py's report shows the cause.
 */

static BOOL is_cat(HWND w)
{
    HWND root;
    int i;
    if (!w) return FALSE;
    root = GetAncestor(w, GA_ROOT);
    for (i = 0; i < g_cat_count; i++)
        if (g_cats[i] == w || g_cats[i] == root) return TRUE;
    return FALSE;
}

static void describe(HWND w, DWORD cat_pid, char *out, size_t n)
{
    char cls[64];
    DWORD pid = 0;
    if (!w) { snprintf(out, n, "none"); return; }
    if (is_cat(w)) { snprintf(out, n, "the cat"); return; }
    if (w == GetDesktopWindow()) { snprintf(out, n, "the desktop"); return; }
    cls[0] = 0;
    GetClassNameA(w, cls, sizeof(cls));
    GetWindowThreadProcessId(w, &pid);
    if (pid == cat_pid)
        snprintf(out, n, "another Bongo Cat window %p '%s'", (void *)w, cls);
    else
        snprintf(out, n, "window %p '%s' of program %lu", (void *)w, cls, (unsigned long)pid);
}

typedef struct {
    HWND cat;
    RECT rect;
    DWORD cat_pid;
    int count;
    size_t len;
    char buf[640];
} AboveScan;

static BOOL CALLBACK above_cat(HWND w, LPARAM lp)
{
    AboveScan *a = (AboveScan *)lp;
    RECT r, both;
    char d[112];
    int k;
    if (w == a->cat) return FALSE;                  /* EnumWindows goes top to bottom: done */
    if (!IsWindowVisible(w) || !GetWindowRect(w, &r) || !IntersectRect(&both, &r, &a->rect))
        return TRUE;
    if (++a->count > 6) return FALSE;
    describe(w, a->cat_pid, d, sizeof(d));
    if (a->len >= sizeof(a->buf)) return FALSE;
    k = snprintf(a->buf + a->len, sizeof(a->buf) - a->len, "%s%s at %ld,%ld %ldx%ld%s",
                 a->count > 1 ? "; " : "", d, r.left, r.top, r.right - r.left, r.bottom - r.top,
                 (GetWindowLongPtrW(w, GWL_EXSTYLE) & WS_EX_TRANSPARENT) ? " (click-through)" : "");
    if (k > 0) a->len += (size_t)k;
    return TRUE;
}

/* Windows that stopped answering. In the broken state Bongo Cat's window part
 * still answers sent messages and pings but never reads clicks or keys - what
 * a thread does while it waits for another window to answer a message it
 * sent. Wine calls a window hung when messages wait for it and its thread
 * hasn't looked for more than 5 seconds; the one Bongo Cat waits on should
 * show up here. */
static void exe_name(DWORD pid, char *out, size_t n)
{
    HANDLE snap;
    PROCESSENTRY32W pe;

    snprintf(out, n, "program %lu", (unsigned long)pid);
    snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snap == INVALID_HANDLE_VALUE) return;
    pe.dwSize = sizeof(pe);
    if (Process32FirstW(snap, &pe)) {
        do {
            if (pe.th32ProcessID == pid) {
                if (!WideCharToMultiByte(CP_UTF8, 0, pe.szExeFile, -1, out, (int)n, NULL, NULL))
                    snprintf(out, n, "program %lu", (unsigned long)pid);
                break;
            }
        } while (Process32NextW(snap, &pe));
    }
    CloseHandle(snap);
}

typedef struct {
    DWORD tids[16];
    int count;
    size_t len;
    char buf[700];
} HungScan;

static void note_if_hung(HWND w, HungScan *h)
{
    char cls[64], exe[64];
    DWORD pid = 0, tid;
    int i, k;

    if (!IsHungAppWindow(w)) return;
    tid = GetWindowThreadProcessId(w, &pid);
    if (!tid) return;
    for (i = 0; i < h->count; i++)
        if (h->tids[i] == tid) return;                /* one entry per thread */
    if (h->count >= 16 || h->len >= sizeof(h->buf) - 1) return;
    h->tids[h->count++] = tid;
    cls[0] = 0;
    GetClassNameA(w, cls, sizeof(cls));
    exe_name(pid, exe, sizeof(exe));
    k = snprintf(h->buf + h->len, sizeof(h->buf) - h->len, "%s%s (thread %lu, %swindow '%s')",
                 h->count > 1 ? "; " : "", exe, (unsigned long)tid,
                 is_cat(w) ? "the cat's " : "", cls);
    if (k > 0) h->len += (size_t)k;
    if (h->len >= sizeof(h->buf)) h->len = sizeof(h->buf) - 1;
}

static BOOL CALLBACK hung_window(HWND w, LPARAM lp)
{
    note_if_hung(w, (HungScan *)lp);
    return TRUE;
}

static void scan_hung(void)
{
    static char last[700] = "none";
    HungScan h;
    HWND w = NULL;
    int guard = 0;

    ZeroMemory(&h, sizeof(h));
    EnumWindows(hung_window, (LPARAM)&h);                       /* normal windows */
    while ((w = FindWindowExW(HWND_MESSAGE, w, NULL, NULL)) != NULL && ++guard < 512)
        note_if_hung(w, &h);                                     /* message-only windows */
    if (h.count == 0) snprintf(h.buf, sizeof(h.buf), "none");
    if (strcmp(h.buf, last) != 0) {
        strcpy(last, h.buf);
        logmsg("Wine windows not answering (hung): %s", h.buf);
    }
}

/* ---- Stack snapshot, on request ---------------------------------------------
 * In the broken state the part of Bongo Cat that owns its window is waiting
 * for something and never reads clicks or keys again. To see what it waits
 * in, create the file "dump-stack" next to keybridge.exe (mousecatcher.py
 * --stacks does that): each of Bongo Cat's threads is paused for a moment,
 * where it is gets read, and it's resumed right away. Names are looked up
 * after resuming. This reads only; it changes nothing in Bongo Cat.
 */
static WCHAR g_trigger_path[MAX_PATH];

static void frame_name(HANDLE proc, DWORD64 addr, char *out, size_t n)
{
    char buf[sizeof(SYMBOL_INFO) + 200];
    SYMBOL_INFO *sym = (SYMBOL_INFO *)buf;
    WCHAR modw[64];
    char mod[64] = "?";
    DWORD64 base, disp = 0;

    base = SymGetModuleBase64(proc, addr);
    if (base && K32GetModuleBaseNameW(proc, (HMODULE)(ULONG_PTR)base, modw, 64))
        WideCharToMultiByte(CP_UTF8, 0, modw, -1, mod, sizeof(mod), NULL, NULL);
    ZeroMemory(buf, sizeof(buf));
    sym->SizeOfStruct = sizeof(SYMBOL_INFO);
    sym->MaxNameLen = 199;
    if (SymFromAddr(proc, addr, &disp, sym))
        snprintf(out, n, "%s!%s+0x%llx", mod, sym->Name, (unsigned long long)disp);
    else if (base)
        snprintf(out, n, "%s+0x%llx", mod, (unsigned long long)(addr - base));
    else
        snprintf(out, n, "0x%llx", (unsigned long long)addr);
}

/* where one thread is: walked while it's paused, named after it runs again */
static void dump_thread(HANDLE proc, DWORD tid, BOOL owns_cat)
{
    DWORD64 pcs[MAX_FRAMES];
    STACKFRAME64 f;
    CONTEXT ctx;
    HANDLE th;
    char line[2400], name[160];
    size_t len;
    int n = 0, i, k;

    th = OpenThread(THREAD_SUSPEND_RESUME | THREAD_GET_CONTEXT | THREAD_QUERY_INFORMATION, FALSE, tid);
    if (!th) return;
    if (SuspendThread(th) == (DWORD)-1) {
        CloseHandle(th);
        return;
    }
    ZeroMemory(&ctx, sizeof(ctx));
    ctx.ContextFlags = CONTEXT_FULL;
    if (GetThreadContext(th, &ctx)) {
        ZeroMemory(&f, sizeof(f));
        f.AddrPC.Offset = ctx.Rip;    f.AddrPC.Mode = AddrModeFlat;
        f.AddrFrame.Offset = ctx.Rbp; f.AddrFrame.Mode = AddrModeFlat;
        f.AddrStack.Offset = ctx.Rsp; f.AddrStack.Mode = AddrModeFlat;
        while (n < (owns_cat ? MAX_FRAMES : 8) &&
               StackWalk64(IMAGE_FILE_MACHINE_AMD64, proc, th, &f, &ctx, NULL,
                           SymFunctionTableAccess64, SymGetModuleBase64, NULL) && f.AddrPC.Offset)
            pcs[n++] = f.AddrPC.Offset;
    }
    ResumeThread(th);                         /* always, before anything slow */
    CloseHandle(th);

    len = (size_t)snprintf(line, sizeof(line), "%s thread %lu:",
                           owns_cat ? "WINDOW" : "      ", (unsigned long)tid);
    for (i = 0; i < n && len < sizeof(line) - 1; i++) {
        frame_name(proc, pcs[i], name, sizeof(name));
        k = snprintf(line + len, sizeof(line) - len, "%s%s", i ? " <- " : " ", name);
        if (k > 0) len += (size_t)k;
    }
    if (n == 0) snprintf(line + len, sizeof(line) - len, " (couldn't read)");
    logmsg("stack %s", line);
}

static void dump_stacks(DWORD pid, DWORD window_tid)
{
    THREADENTRY32 te;
    HANDLE proc, snap;
    int count = 0;

    logmsg("stack snapshot requested (Bongo Cat process %lu, its window belongs to thread %lu)",
           (unsigned long)pid, (unsigned long)window_tid);
    proc = OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, FALSE, pid);
    if (!proc) {
        logmsg("stack snapshot: can't open Bongo Cat's process (error %lu)", GetLastError());
        return;
    }
    SymSetOptions(SYMOPT_UNDNAME | SYMOPT_DEFERRED_LOADS | SYMOPT_FAIL_CRITICAL_ERRORS);
    if (!SymInitializeW(proc, NULL, TRUE)) {
        logmsg("stack snapshot: debug help unavailable (error %lu)", GetLastError());
        CloseHandle(proc);
        return;
    }
    dump_thread(proc, window_tid, TRUE);      /* the interesting one first */
    snap = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
    if (snap != INVALID_HANDLE_VALUE) {
        te.dwSize = sizeof(te);
        if (Thread32First(snap, &te)) {
            do {
                if (te.th32OwnerProcessID == pid && te.th32ThreadID != window_tid && count < 80) {
                    dump_thread(proc, te.th32ThreadID, FALSE);
                    count++;
                }
            } while (Thread32Next(snap, &te));
        }
        CloseHandle(snap);
    }
    SymCleanup(proc);
    CloseHandle(proc);
    logmsg("stack snapshot done (%d other threads)", count);
}

/* screen point -> SendInput's 0..65535 over the whole virtual screen */
static void to_absolute(POINT pt, LONG *dx, LONG *dy)
{
    int vx = GetSystemMetrics(SM_XVIRTUALSCREEN), vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
    int vw = GetSystemMetrics(SM_CXVIRTUALSCREEN), vh = GetSystemMetrics(SM_CYVIRTUALSCREEN);
    if (vw < 2) vw = 2;
    if (vh < 2) vh = 2;
    *dx = (LONG)(((LONGLONG)(pt.x - vx) * 65535 + (vw - 1) / 2) / (vw - 1));
    *dy = (LONG)(((LONGLONG)(pt.y - vy) * 65535 + (vh - 1) / 2) / (vh - 1));
}

static void relay_flush(void)
{
    RelayEvent q[RELAY_MAX];
    INPUT in[2];
    int n, i;

    EnterCriticalSection(&g_relay_lock);
    n = g_relay_n;
    for (i = 0; i < n; i++) q[i] = g_relay_q[i];
    g_relay_n = 0;
    LeaveCriticalSection(&g_relay_lock);

    for (i = 0; i < n; i++) {
        DWORD flags = 0, data = 0;
        int count = 1;
        ZeroMemory(in, sizeof(in));
        switch (q[i].wp) {
        case WM_LBUTTONDOWN: flags = MOUSEEVENTF_LEFTDOWN; break;
        case WM_LBUTTONUP:   flags = MOUSEEVENTF_LEFTUP; break;
        case WM_RBUTTONDOWN: flags = MOUSEEVENTF_RIGHTDOWN; break;
        case WM_RBUTTONUP:   flags = MOUSEEVENTF_RIGHTUP; break;
        case WM_MBUTTONDOWN: flags = MOUSEEVENTF_MIDDLEDOWN; break;
        case WM_MBUTTONUP:   flags = MOUSEEVENTF_MIDDLEUP; break;
        case WM_XBUTTONDOWN: flags = MOUSEEVENTF_XDOWN; data = HIWORD(q[i].data); break;
        case WM_XBUTTONUP:   flags = MOUSEEVENTF_XUP; data = HIWORD(q[i].data); break;
        case WM_MOUSEWHEEL:  flags = MOUSEEVENTF_WHEEL; data = (DWORD)(LONG)(SHORT)HIWORD(q[i].data); break;
        case WM_MOUSEHWHEEL: flags = MOUSEEVENTF_HWHEEL; data = (DWORD)(LONG)(SHORT)HIWORD(q[i].data); break;
        default: break;                       /* WM_MOUSEMOVE: just the move below */
        }
        /* first a move to the spot (what Bongo Cat stopped getting), then the button */
        in[0].type = INPUT_MOUSE;
        to_absolute(q[i].pt, &in[0].mi.dx, &in[0].mi.dy);
        in[0].mi.dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK;
        in[0].mi.dwExtraInfo = RELAY_MAGIC;
        if (flags) {
            in[1] = in[0];
            in[1].mi.dwFlags = flags | MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK;
            in[1].mi.mouseData = data;
            count = 2;
        }
        SendInput(count, in, sizeof(INPUT));
        if (q[i].wp == WM_MOUSEMOVE) InterlockedIncrement(&g_relayed_moves_min);
        else if (flags & (MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_RIGHTDOWN | MOUSEEVENTF_MIDDLEDOWN | MOUSEEVENTF_XDOWN))
            InterlockedIncrement(&g_relayed_clicks_min);
    }
}

static WCHAR g_relay_on_path[MAX_PATH], g_relay_off_path[MAX_PATH];

static void check_relay_triggers(void)
{
    if (g_relay_on_path[0] && GetFileAttributesW(g_relay_on_path) != INVALID_FILE_ATTRIBUTES) {
        DeleteFileW(g_relay_on_path);
        InterlockedExchange(&g_relay_on, 1);
        logmsg("mouse relay ON: real mouse input is re-sent to Bongo Cat through injection");
    }
    if (g_relay_off_path[0] && GetFileAttributesW(g_relay_off_path) != INVALID_FILE_ATTRIBUTES) {
        DeleteFileW(g_relay_off_path);
        InterlockedExchange(&g_relay_on, 0);
        logmsg("mouse relay OFF");
    }
}

static void probe_tick(DWORD now, BOOL every_2s)
{
    static char last_state[400], last_above[640];
    static DWORD minute_start;
    static int logged;
    static BOOL block_logged;
    char state[400], fg[112], act[112], foc[112], cap[112], where[112];
    POINT pts[MAX_PROBE_CLICKS];
    GUITHREADINFO gi;
    DWORD pid = 0, tid;
    HWND cat;
    LONG fkey;
    int n, i;

    EnterCriticalSection(&g_probe_lock);
    n = g_probe_n;
    for (i = 0; i < n; i++) pts[i] = g_probe_pts[i];
    g_probe_n = 0;
    LeaveCriticalSection(&g_probe_lock);

    if (every_2s) check_relay_triggers();
    if (now - minute_start >= 60000) { minute_start = now; logged = 0; }
    if (InterlockedExchange(&g_block_seen, 0) && !block_logged) {
        block_logged = TRUE;
        logmsg("another input hook (Bongo Cat's own, most likely) started blocking your real"
               " clicks/keys - keybridge lets them through to Bongo Cat anyway");
    }
    fkey = InterlockedExchange(&g_real_fkey, 0);
    if (fkey) logmsg("Wine got F%ld from your keyboard", fkey);

    if (g_cat_count == 0) return;
    cat = g_cats[0];
    tid = GetWindowThreadProcessId(cat, &pid);
    if (!tid) return;

    ZeroMemory(&gi, sizeof(gi));
    gi.cbSize = sizeof(gi);
    if (GetGUIThreadInfo(tid, &gi)) {
        LONG_PTR style = GetWindowLongPtrW(cat, GWL_STYLE);
        LONG_PTR ex = GetWindowLongPtrW(cat, GWL_EXSTYLE) & ~(LONG_PTR)WS_EX_TRANSPARENT;
        describe(GetForegroundWindow(), pid, fg, sizeof(fg));
        describe(gi.hwndActive, pid, act, sizeof(act));
        describe(gi.hwndFocus, pid, foc, sizeof(foc));
        describe(gi.hwndCapture, pid, cap, sizeof(cap));
        snprintf(state, sizeof(state),
                 "foreground %s, active %s, focus %s, mouse captured by %s%s%s%s%s, style %08lx/%08lx%s",
                 fg, act, foc, cap,
                 (gi.flags & GUI_INMOVESIZE) ? ", WINDOW BEING MOVED/RESIZED" : "",
                 (gi.flags & GUI_INMENUMODE) ? ", in menu mode" : "",
                 (gi.flags & GUI_POPUPMENUMODE) ? ", popup menu open" : "",
                 (gi.flags & GUI_SYSTEMMENUMODE) ? ", system menu open" : "",
                 (unsigned long)style, (unsigned long)ex,
                 (style & WS_DISABLED) ? " (DISABLED)" : "");
        if (strcmp(state, last_state) != 0) {
            strcpy(last_state, state);
            logmsg("Bongo Cat input: %s", state);
        }
    }

    for (i = 0; i < n && logged < MAX_PROBE_LOGS; i++, logged++) {
        RECT r;
        describe(WindowFromPoint(pts[i]), pid, where, sizeof(where));
        logmsg("click at %ld,%ld%s: Wine sends it to %s", pts[i].x, pts[i].y,
               (GetWindowRect(cat, &r) && PtInRect(&r, pts[i])) ? " (on the cat's window)" : "",
               where);
    }

    if (every_2s) scan_hung();

    if (every_2s && g_trigger_path[0] &&
        GetFileAttributesW(g_trigger_path) != INVALID_FILE_ATTRIBUTES) {
        DeleteFileW(g_trigger_path);
        dump_stacks(pid, tid);
    }

    if (every_2s) {
        AboveScan a;
        ZeroMemory(&a, sizeof(a));
        a.cat = cat;
        a.cat_pid = pid;
        if (GetWindowRect(cat, &a.rect)) {
            EnumWindows(above_cat, (LPARAM)&a);
            if (a.count == 0) snprintf(a.buf, sizeof(a.buf), "none");
            if (strcmp(a.buf, last_above) != 0) {
                strcpy(last_above, a.buf);
                logmsg("Wine windows above the cat: %s", a.buf);
            }
        }
    }
}

/* ---- Quit together with Bongo Cat -----------------------------------------
 * Proton's steam.exe only reports the game as ended once every program in
 * the prefix has ended - this one included. So once Bongo Cat's process has
 * come and gone, keybridge quits too; otherwise Steam keeps showing Bongo Cat
 * as running after Shut down. If Bongo Cat's process is never found (say the
 * exe got renamed), keybridge simply keeps running, as before.
 */
static HANDLE g_game;            /* Bongo Cat's process, while it runs */
static BOOL g_game_seen;
static DWORD g_game_gone_since;  /* GetTickCount() when it went, 0 = not gone */

/* a handle to the process if it is still running, else NULL */
static HANDLE open_running(DWORD pid)
{
    HANDLE h;
    if (!pid || pid == g_self_pid) return NULL;
    h = OpenProcess(SYNCHRONIZE, FALSE, pid);
    if (h && WaitForSingleObject(h, 0) == WAIT_OBJECT_0) {   /* already ended, only still listed */
        CloseHandle(h);
        h = NULL;
    }
    return h;
}

static HANDLE find_game(void)
{
    HANDLE snap, h = NULL;
    PROCESSENTRY32W pe;
    DWORD pid = 0;

    snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snap != INVALID_HANDLE_VALUE) {
        pe.dwSize = sizeof(pe);
        if (Process32FirstW(snap, &pe)) {
            do {
                if (_wcsicmp(pe.szExeFile, GAME_EXE) == 0 && (h = open_running(pe.th32ProcessID)))
                    break;
            } while (Process32NextW(snap, &pe));
        }
        CloseHandle(snap);
    }
    /* fallback: whoever owns the colour-keyed cat window */
    if (!h && g_cat_count > 0 && GetWindowThreadProcessId(g_cats[0], &pid))
        h = open_running(pid);
    return h;
}

static void follow_game(DWORD now)
{
    if (g_game && WaitForSingleObject(g_game, 0) == WAIT_OBJECT_0) {
        CloseHandle(g_game);
        g_game = NULL;
        g_game_gone_since = now ? now : 1;
    }
    if (g_game) return;

    g_game = find_game();
    if (g_game) {
        if (!g_game_seen)
            logmsg("found Bongo Cat's process - keybridge will quit when it does");
        g_game_seen = TRUE;
        g_game_gone_since = 0;
    } else if (g_game_seen && g_game_gone_since && now - g_game_gone_since >= GAME_GONE_MS) {
        logmsg("Bongo Cat has quit - stopping keybridge too, so Steam sees the game end");
        EnterCriticalSection(&g_lock);
        release_all();
        LeaveCriticalSection(&g_lock);
        ExitProcess(0);
    }
}

/* ---- Worker: runs the tap slots and the click fix in one thread ---- */

static DWORD WINAPI worker_thread(LPVOID unused)
{
    DWORD fix_log_start = GetTickCount();
    LONG fixes = 0;
    LONG last_logged_taps = 0;
    DWORD last_tap_log = GetTickCount();
    DWORD last_geometry = 0;
    DWORD last_scan = 0;
    DWORD last_probe = 0, last_probe_2s = 0;
    DWORD last_game_check = 0;
    (void)unused;

    log_screens();

    for (;;) {
        DWORD now = GetTickCount();
        int i;

        EnterCriticalSection(&g_lock);

        /* mouse clicks as paw taps: after the arm delay, drop them if Wine saw
           the click itself (you clicked the cat), otherwise tap a paw */
        /* each real press Wine saw (you clicked the cat) cancels exactly one
           paw tap; presses older than MOUSE_GRACE_MS no longer cancel anything,
           e.g. from a touchpad the Linux side doesn't read */
        if (g_real_downs > 0 && !recently(&g_last_real_click, MOUSE_GRACE_MS))
            InterlockedExchange(&g_real_downs, 0);
        if (g_mpaw_pending > 0 && now - g_mpaw_armed >= MOUSE_ARM_MS) {
            if (g_real_downs > 0) {
                InterlockedDecrement(&g_real_downs);
            } else {
                g_mpaw_right = !g_mpaw_right;
                queue_tap(&g_keys[(g_mpaw_right ? 'J' : 'F') - 'A']);
            }
            if (--g_mpaw_pending > 0) g_mpaw_armed = now;
        }

        for (i = 0; i < 26; i++) pump_slot(&g_keys[i], now, i);
        if (g_real_mouse) pump_slot(&g_mouse, now, -1);

        /* Click fix, every tick: Bongo Cat switches its window back to
           click-through whenever it thinks the mouse isn't over the cat, and
           on Wayland it often can't see the mouse. Undoing that within 5 ms
           (instead of 50) keeps the cat clickable almost all of the time.
           Only the known cat windows are checked per tick (see FIX_SCAN_MS).
           Skipped while a 'real' click is shielded, so it can't undo the
           shield mid-click - same thread, so the two can't overlap. */
        if (g_force_clickable && !g_mouse.down) {
            g_fixed_now = 0;
            if (now - last_scan >= FIX_SCAN_MS) {
                last_scan = now;
                EnumWindows(fix_window, 0);       /* also finds new cat windows */
            } else {
                fix_known_cats();
            }
            fixes += g_fixed_now;
        }
        if (now - fix_log_start >= FIX_LOG_MS) {
            if (fixes > 0)
                logmsg("click fix: Bongo Cat turned click-through back on %ld times in the last minute",
                       fixes);
            {
                LONG clicks = InterlockedExchange(&g_real_clicks_min, 0);
                LONG keys = InterlockedExchange(&g_real_keys_min, 0);
                LONG bclicks = InterlockedExchange(&g_blocked_clicks_min, 0);
                LONG bkeys = InterlockedExchange(&g_blocked_keys_min, 0);
                LONG moves = InterlockedExchange(&g_real_moves_min, 0);
                LONG rclicks = InterlockedExchange(&g_relayed_clicks_min, 0);
                LONG rmoves = InterlockedExchange(&g_relayed_moves_min, 0);
                if (clicks || keys || moves)
                    logmsg("Wine got %ld clicks, %ld key presses and %ld mouse moves from you in the last minute",
                           clicks, keys, moves);
                if (rclicks || rmoves)
                    logmsg("mouse relay re-sent %ld clicks and %ld moves in the last minute", rclicks, rmoves);
                {
                    LONG rrel = InterlockedExchange(&g_raw_rel_moves_min, 0);
                    LONG rabs = InterlockedExchange(&g_raw_abs_moves_min, 0);
                    LONG rcl = InterlockedExchange(&g_raw_clicks_min, 0);
                    LONG rky = InterlockedExchange(&g_raw_keys_min, 0);
                    if (rrel || rabs || rcl || rky || clicks || moves) {
                        if (rabs)
                            logmsg("raw input (what Unity reads): %ld moves (%ld absolute, last at %ld,%ld of"
                                   " 65535), %ld clicks, %ld key presses in the last minute", rrel + rabs, rabs,
                                   (long)g_raw_abs_x, (long)g_raw_abs_y, rcl, rky);
                        else
                            logmsg("raw input (what Unity reads): %ld moves, %ld clicks, %ld key presses"
                                   " in the last minute", rrel, rcl, rky);
                    }
                }
                if (bclicks || bkeys)
                    logmsg("another input hook (Bongo Cat's own, most likely) tried to block %ld of your"
                           " clicks and %ld key presses in the last minute - let them through anyway",
                           bclicks, bkeys);
            }
            fix_log_start = now;
            fixes = 0;
        }

        if (now - last_geometry >= 2000) {
            last_geometry = now;
            log_cat_windows();
        }

        if (g_taps_done != last_logged_taps && now - last_tap_log > 60000) {
            logmsg("%ld taps replayed so far", g_taps_done);
            last_logged_taps = g_taps_done;
            last_tap_log = now;
        }
        LeaveCriticalSection(&g_lock);

        /* outside the lock: only the worker touches g_cats, and taps keep flowing */
        if (g_relay_on || g_relay_n) relay_flush();
        if (now - last_probe >= PROBE_MS) {
            BOOL every_2s = now - last_probe_2s >= 2000;
            last_probe = now;
            if (every_2s) last_probe_2s = now;
            probe_tick(now, every_2s);
        }
        if (now - last_game_check >= GAME_CHECK_MS) {
            last_game_check = now;
            follow_game(now);
        }

        Sleep(TICK_MS);
    }
    return 0;
}

/* ---- TCP server (127.0.0.1 only) ---- */

static DWORD WINAPI server_thread(LPVOID unused)
{
    WSADATA wsa;
    (void)unused;
    if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) {
        logmsg("WSAStartup failed");
        return 1;
    }

    for (;;) {
        SOCKET ls = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
        struct sockaddr_in addr;
        if (ls == INVALID_SOCKET) { logmsg("socket() failed: %d", WSAGetLastError()); Sleep(2000); continue; }

        ZeroMemory(&addr, sizeof(addr));
        addr.sin_family = AF_INET;
        addr.sin_port = htons(g_port);
        addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);

        if (bind(ls, (struct sockaddr *)&addr, sizeof(addr)) == SOCKET_ERROR ||
            listen(ls, 1) == SOCKET_ERROR) {
            logmsg("cannot listen on 127.0.0.1:%u (error %d) - retrying", g_port, WSAGetLastError());
            closesocket(ls);
            Sleep(2000);
            continue;
        }
        logmsg("listening on 127.0.0.1:%u", g_port);

        for (;;) {
            SOCKET cs = accept(ls, NULL, NULL);
            unsigned char buf[256];
            int n, i;
            if (cs == INVALID_SOCKET) { logmsg("accept() failed: %d", WSAGetLastError()); Sleep(500); continue; }
            logmsg("keyreader connected");

            while ((n = recv(cs, (char *)buf, sizeof(buf), 0)) > 0)
                for (i = 0; i < n; i++) handle_byte(buf[i]);

            EnterCriticalSection(&g_lock);
            release_all();
            LeaveCriticalSection(&g_lock);
            closesocket(cs);
            logmsg("keyreader disconnected");
        }
    }
    return 0;
}

int WINAPI WinMain(HINSTANCE hinst, HINSTANCE prev, LPSTR cmd, int show)
{
    const char *p, *fc, *rm, *kb;
    BOOL key_bridge;
    MSG msg;
    HANDLE mutex;
    (void)prev; (void)cmd; (void)show;

    mutex = CreateMutexW(NULL, TRUE, L"Local\\BongoCatKeyBridge");
    if (mutex && GetLastError() == ERROR_ALREADY_EXISTS) return 0;  /* already running */

    open_log();
    InitializeCriticalSection(&g_lock);
    InitializeCriticalSection(&g_probe_lock);
    InitializeCriticalSection(&g_relay_lock);
    {
        WCHAR *slash;
        if (GetModuleFileNameW(NULL, g_trigger_path, MAX_PATH - 16) &&
            (slash = wcsrchr(g_trigger_path, L'\\')) != NULL) {
            wcscpy(slash + 1, STACK_TRIGGER);
            wcscpy(g_relay_on_path, g_trigger_path);
            wcscpy(g_relay_off_path, g_trigger_path);
            wcscpy(wcsrchr(g_relay_on_path, L'\\') + 1, L"relay-on");
            wcscpy(wcsrchr(g_relay_off_path, L'\\') + 1, L"relay-off");
        } else
            g_trigger_path[0] = 0;
        if (getenv("BONGO_MOUSE_RELAY") && getenv("BONGO_MOUSE_RELAY")[0] == '1') {
            g_relay_on = 1;
            logmsg("mouse relay ON from the start (BONGO_MOUSE_RELAY=1)");
        }
    }
    g_self_pid = GetCurrentProcessId();

    p = getenv("BONGO_BRIDGE_PORT");
    if (p && atoi(p) > 0 && atoi(p) < 65536) g_port = (unsigned short)atoi(p);
    fc = getenv("BONGO_FORCE_CLICKABLE");
    g_force_clickable = fc && fc[0] == '1';
    rm = getenv("BONGO_REAL_MOUSE");
    g_real_mouse = rm && rm[0] == '1';
    kb = getenv("BONGO_KEY_BRIDGE");
    key_bridge = !kb || kb[0] != '0';

    logmsg("keybridge started (port %u, key bridge %s, click fix %s, mouse clicks as %s)",
           g_port, key_bridge ? "on" : "off", g_force_clickable ? "on" : "off",
           g_real_mouse ? "real clicks" : "paw taps");

    if (!(g_kb_hook = SetWindowsHookExW(WH_KEYBOARD_LL, kb_hook, hinst, 0)))
        logmsg("keyboard hook failed (%lu) - double-count guard off", GetLastError());
    if (!(g_mouse_hook = SetWindowsHookExW(WH_MOUSE_LL, mouse_hook, hinst, 0)))
        logmsg("mouse hook failed (%lu)", GetLastError());
    SetTimer(NULL, 0, REHOOK_MS, NULL);       /* keeps our hooks first, see REHOOK_MS */
    start_raw_monitor(hinst);

    if (!CreateThread(NULL, 0, worker_thread, NULL, 0, NULL)) {
        logmsg("could not start worker thread");
        return 1;
    }
    if (key_bridge && !CreateThread(NULL, 0, server_thread, NULL, 0, NULL)) {
        logmsg("could not start server thread");
        return 1;
    }

    /* Low-level hooks need a message loop on the thread that installed them. */
    while (GetMessageW(&msg, NULL, 0, 0) > 0) {
        if (msg.message == WM_TIMER && !msg.hwnd) {
            /* new hooks go to the front of the chain; drop the old ones after */
            HHOOK kb = g_kb_hook ? SetWindowsHookExW(WH_KEYBOARD_LL, kb_hook, hinst, 0) : NULL;
            HHOOK ms = g_mouse_hook ? SetWindowsHookExW(WH_MOUSE_LL, mouse_hook, hinst, 0) : NULL;
            if (kb) { UnhookWindowsHookEx(g_kb_hook); g_kb_hook = kb; }
            if (ms) { UnhookWindowsHookEx(g_mouse_hook); g_mouse_hook = ms; }
            continue;
        }
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }
    return 0;
}
