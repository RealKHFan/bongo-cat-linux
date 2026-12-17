#!/usr/bin/env python3
"""
mousecatcher.py - makes Bongo Cat clickable on Wayland.

The problem: Bongo Cat lets clicks pass through its window and only turns
clickable when it sees the mouse over the cat. On Wayland, Proton games can
only see the mouse while it is over an X11/Proton window, so the cat never
notices you and stays click-through. (That's why it worked with the Steam
window behind it: Steam is an X11 window too.)

The fix: while the cat is click-through, this script puts an invisible X11
window exactly over the cat's pixels. When your mouse touches it, Bongo Cat
can see the mouse, makes itself clickable like on Windows, and the invisible
window immediately gets out of the way.

Needs Bongo Cat's Transparency Fix (F3) on: the cat's outline is read from the
window shape that Transparency Fix creates.

Pure Python standard library (ctypes + the system's libX11/libXext).
    python3 mousecatcher.py --test     # just report what it finds, don't catch
"""
import argparse
import ctypes
import ctypes.util
import os
import select
import signal
import sys
import time

APPID = os.environ.get("SteamAppId") or os.environ.get("SteamGameId") or "3419430"


def log(msg):
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


# ---------------------------------------------------------------- Xlib bindings

def _load(names):
    for n in names:
        try:
            return ctypes.CDLL(n)
        except OSError:
            continue
    found = ctypes.util.find_library(names[0].split(".so")[0][3:])
    return ctypes.CDLL(found) if found else None


xlib = _load(["libX11.so.6", "libX11.so"])
xext = _load(["libXext.so.6", "libXext.so"])

Window = ctypes.c_ulong
Atom = ctypes.c_ulong
Display_p = ctypes.c_void_p


class XRectangle(ctypes.Structure):
    _fields_ = [("x", ctypes.c_short), ("y", ctypes.c_short),
                ("width", ctypes.c_ushort), ("height", ctypes.c_ushort)]


class XClassHint(ctypes.Structure):
    # raw pointers (not c_char_p) so we can XFree the exact memory Xlib gave us
    _fields_ = [("res_name", ctypes.c_void_p), ("res_class", ctypes.c_void_p)]


class XWindowAttributes(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int),
                ("width", ctypes.c_int), ("height", ctypes.c_int),
                ("border_width", ctypes.c_int), ("depth", ctypes.c_int),
                ("visual", ctypes.c_void_p), ("root", Window),
                ("class_", ctypes.c_int), ("bit_gravity", ctypes.c_int),
                ("win_gravity", ctypes.c_int), ("backing_store", ctypes.c_int),
                ("backing_planes", ctypes.c_ulong), ("backing_pixel", ctypes.c_ulong),
                ("save_under", ctypes.c_int), ("colormap", ctypes.c_ulong),
                ("map_installed", ctypes.c_int), ("map_state", ctypes.c_int),
                ("all_event_masks", ctypes.c_long), ("your_event_mask", ctypes.c_long),
                ("do_not_propagate_mask", ctypes.c_long), ("override_redirect", ctypes.c_int),
                ("screen", ctypes.c_void_p)]


class XSetWindowAttributes(ctypes.Structure):
    _fields_ = [("background_pixmap", ctypes.c_ulong), ("background_pixel", ctypes.c_ulong),
                ("border_pixmap", ctypes.c_ulong), ("border_pixel", ctypes.c_ulong),
                ("bit_gravity", ctypes.c_int), ("win_gravity", ctypes.c_int),
                ("backing_store", ctypes.c_int), ("backing_planes", ctypes.c_ulong),
                ("backing_pixel", ctypes.c_ulong), ("save_under", ctypes.c_int),
                ("event_mask", ctypes.c_long), ("do_not_propagate_mask", ctypes.c_long),
                ("override_redirect", ctypes.c_int), ("colormap", ctypes.c_ulong),
                ("cursor", ctypes.c_ulong)]


class XVisualInfo(ctypes.Structure):
    _fields_ = [("visual", ctypes.c_void_p), ("visualid", ctypes.c_ulong),
                ("screen", ctypes.c_int), ("depth", ctypes.c_int), ("class_", ctypes.c_int),
                ("red_mask", ctypes.c_ulong), ("green_mask", ctypes.c_ulong),
                ("blue_mask", ctypes.c_ulong), ("colormap_size", ctypes.c_int),
                ("bits_per_rgb", ctypes.c_int)]


class XEvent(ctypes.Union):
    _fields_ = [("type", ctypes.c_int), ("pad", ctypes.c_long * 24)]


class XClientMessageEvent(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong), ("send_event", ctypes.c_int),
                ("display", ctypes.c_void_p), ("window", Window), ("message_type", Atom),
                ("format", ctypes.c_int), ("l", ctypes.c_long * 5)]


class XButtonEvent(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong), ("send_event", ctypes.c_int),
                ("display", ctypes.c_void_p), ("window", Window), ("root", Window),
                ("subwindow", Window), ("time", ctypes.c_ulong), ("x", ctypes.c_int),
                ("y", ctypes.c_int), ("x_root", ctypes.c_int), ("y_root", ctypes.c_int),
                ("state", ctypes.c_uint), ("button", ctypes.c_uint), ("same_screen", ctypes.c_int)]


# constants
InputOutput, InputOnly, TrueColor, AllocNone = 1, 2, 4, 0
CWBackPixel, CWBorderPixel, CWOverrideRedirect, CWEventMask, CWColormap = 1 << 1, 1 << 3, 1 << 9, 1 << 11, 1 << 13
EnterWindowMask, PointerMotionMask, ButtonPressMask = 1 << 4, 1 << 6, 1 << 2
ButtonReleaseMask, GrabModeAsync, CurrentTime = 1 << 3, 1, 0
KeyPressMask = 1 << 0
ButtonRelease, ClientMessage, SubstructureNotifyMask, Button1Mask = 5, 33, 1 << 19, 1 << 8
GRAB_RESULTS = {0: "free", 1: "TAKEN by another X11 program", 2: "unknown (invalid time)",
                3: "unknown (not viewable)", 4: "FROZEN by another X11 program"}
MotionNotify, EnterNotify, ButtonPress = 6, 7, 4
IsViewable = 2
ShapeBounding, ShapeInput, ShapeSet, Unsorted = 0, 2, 0, 0
AnyPropertyType, Success = 0, 0

_x_errors = [0]
ErrorHandler = ctypes.CFUNCTYPE(ctypes.c_int, Display_p, ctypes.c_void_p)


@ErrorHandler
def _on_x_error(_dpy, _ev):
    _x_errors[0] += 1      # e.g. BadWindow when Bongo Cat closes mid-query: ignore
    return 0


def _setup_prototypes():
    x, e = xlib, xext
    x.XOpenDisplay.restype = Display_p
    x.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x.XDefaultRootWindow.restype = Window
    x.XDefaultRootWindow.argtypes = [Display_p]
    x.XDefaultScreen.argtypes = [Display_p]
    x.XInternAtom.restype = Atom
    x.XInternAtom.argtypes = [Display_p, ctypes.c_char_p, ctypes.c_int]
    x.XGetWindowProperty.argtypes = [Display_p, Window, Atom, ctypes.c_long, ctypes.c_long,
                                     ctypes.c_int, Atom, ctypes.POINTER(Atom),
                                     ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong),
                                     ctypes.POINTER(ctypes.c_ulong),
                                     ctypes.POINTER(ctypes.c_void_p)]
    x.XFree.argtypes = [ctypes.c_void_p]
    x.XGetClassHint.argtypes = [Display_p, Window, ctypes.POINTER(XClassHint)]
    x.XQueryTree.argtypes = [Display_p, Window, ctypes.POINTER(Window), ctypes.POINTER(Window),
                             ctypes.POINTER(ctypes.POINTER(Window)), ctypes.POINTER(ctypes.c_uint)]
    x.XGetWindowAttributes.argtypes = [Display_p, Window, ctypes.POINTER(XWindowAttributes)]
    x.XTranslateCoordinates.argtypes = [Display_p, Window, Window, ctypes.c_int, ctypes.c_int,
                                        ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
                                        ctypes.POINTER(Window)]
    x.XMatchVisualInfo.argtypes = [Display_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.POINTER(XVisualInfo)]
    x.XCreateColormap.restype = ctypes.c_ulong
    x.XCreateColormap.argtypes = [Display_p, Window, ctypes.c_void_p, ctypes.c_int]
    x.XCreateWindow.restype = Window
    x.XCreateWindow.argtypes = [Display_p, Window, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
                                ctypes.c_uint, ctypes.c_uint, ctypes.c_int, ctypes.c_uint,
                                ctypes.c_void_p, ctypes.c_ulong,
                                ctypes.POINTER(XSetWindowAttributes)]
    x.XStoreName.argtypes = [Display_p, Window, ctypes.c_char_p]
    x.XMapRaised.argtypes = [Display_p, Window]
    x.XUnmapWindow.argtypes = [Display_p, Window]
    x.XFetchName.argtypes = [Display_p, Window, ctypes.POINTER(ctypes.c_void_p)]
    x.XDestroyWindow.argtypes = [Display_p, Window]
    x.XMoveResizeWindow.argtypes = [Display_p, Window, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_uint, ctypes.c_uint]
    x.XFlush.argtypes = [Display_p]
    x.XSync.argtypes = [Display_p, ctypes.c_int]
    x.XPending.argtypes = [Display_p]
    x.XNextEvent.argtypes = [Display_p, ctypes.POINTER(XEvent)]
    x.XConnectionNumber.argtypes = [Display_p]
    x.XCloseDisplay.argtypes = [Display_p]
    x.XGrabPointer.argtypes = [Display_p, Window, ctypes.c_int, ctypes.c_uint, ctypes.c_int,
                               ctypes.c_int, Window, ctypes.c_ulong, ctypes.c_ulong]
    x.XUngrabPointer.argtypes = [Display_p, ctypes.c_ulong]
    x.XGrabKeyboard.argtypes = [Display_p, Window, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_ulong]
    x.XUngrabKeyboard.argtypes = [Display_p, ctypes.c_ulong]
    x.XGetInputFocus.argtypes = [Display_p, ctypes.POINTER(Window), ctypes.POINTER(ctypes.c_int)]
    x.XQueryPointer.argtypes = [Display_p, Window, ctypes.POINTER(Window), ctypes.POINTER(Window),
                                ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
                                ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
                                ctypes.POINTER(ctypes.c_uint)]
    x.XSendEvent.argtypes = [Display_p, Window, ctypes.c_int, ctypes.c_long, ctypes.c_void_p]
    x.XSelectInput.argtypes = [Display_p, Window, ctypes.c_long]
    x.XSetErrorHandler.argtypes = [ErrorHandler]
    x.XSetErrorHandler.restype = ctypes.c_void_p
    e.XShapeQueryExtension.argtypes = [Display_p, ctypes.POINTER(ctypes.c_int),
                                       ctypes.POINTER(ctypes.c_int)]
    e.XShapeGetRectangles.restype = ctypes.POINTER(XRectangle)
    e.XShapeGetRectangles.argtypes = [Display_p, Window, ctypes.c_int,
                                      ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
    e.XShapeCombineRectangles.argtypes = [Display_p, Window, ctypes.c_int, ctypes.c_int,
                                          ctypes.c_int, ctypes.POINTER(XRectangle), ctypes.c_int,
                                          ctypes.c_int, ctypes.c_int]


# ---------------------------------------------------------------- X helpers

class X:
    def __init__(self):
        self.dpy = xlib.XOpenDisplay(None)
        if not self.dpy:
            raise RuntimeError("cannot open X display %r" % os.environ.get("DISPLAY"))
        xlib.XSetErrorHandler(_on_x_error)
        ev, er = ctypes.c_int(), ctypes.c_int()
        if not xext.XShapeQueryExtension(self.dpy, ctypes.byref(ev), ctypes.byref(er)):
            raise RuntimeError("X server has no SHAPE extension")
        self.root = xlib.XDefaultRootWindow(self.dpy)
        self.screen = xlib.XDefaultScreen(self.dpy)
        self.a_client_list = xlib.XInternAtom(self.dpy, b"_NET_CLIENT_LIST", 0)

    def client_list(self):
        """Managed top-level windows (from the window manager), or a tree walk as fallback."""
        typ, fmt = Atom(), ctypes.c_int()
        n, after, data = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_void_p()
        wins = []
        if xlib.XGetWindowProperty(self.dpy, self.root, self.a_client_list, 0, 4096, 0,
                                   AnyPropertyType, ctypes.byref(typ), ctypes.byref(fmt),
                                   ctypes.byref(n), ctypes.byref(after),
                                   ctypes.byref(data)) == Success and data.value:
            arr = ctypes.cast(data, ctypes.POINTER(Window))
            wins = [arr[i] for i in range(n.value)]
            xlib.XFree(data)
        if not wins:   # no window manager list: walk the tree (root > frame > wrapper > client)
            level = [self.root]
            for _ in range(3):
                level = [c for w in level for c in self.children(w)]
                wins.extend(level)
        return wins

    def children(self, win):
        root, parent = Window(), Window()
        kids, n = ctypes.POINTER(Window)(), ctypes.c_uint()
        if not xlib.XQueryTree(self.dpy, win, ctypes.byref(root), ctypes.byref(parent),
                               ctypes.byref(kids), ctypes.byref(n)):
            return []
        out = [kids[i] for i in range(n.value)]
        if n.value:
            xlib.XFree(kids)
        return out

    def wm_class(self, win):
        hint = XClassHint()
        if not xlib.XGetClassHint(self.dpy, win, ctypes.byref(hint)):
            return ""
        parts = []
        for p in (hint.res_name, hint.res_class):
            if p:
                parts.append(ctypes.string_at(p).decode(errors="replace"))
                xlib.XFree(p)
        return " ".join(parts)

    def geometry(self, win):
        """(abs_x, abs_y, width, height, viewable) or None."""
        attr = XWindowAttributes()
        if not xlib.XGetWindowAttributes(self.dpy, win, ctypes.byref(attr)):
            return None
        ax, ay, child = ctypes.c_int(), ctypes.c_int(), Window()
        if not xlib.XTranslateCoordinates(self.dpy, win, self.root, 0, 0,
                                          ctypes.byref(ax), ctypes.byref(ay), ctypes.byref(child)):
            return None
        return ax.value, ay.value, attr.width, attr.height, attr.map_state == IsViewable

    def offset_in(self, child, parent):
        ox, oy, dummy = ctypes.c_int(), ctypes.c_int(), Window()
        if not xlib.XTranslateCoordinates(self.dpy, child, parent, 0, 0,
                                          ctypes.byref(ox), ctypes.byref(oy), ctypes.byref(dummy)):
            return None
        return ox.value, oy.value

    def grab_test(self):
        """Who owns X11's mouse and keyboard? Takes each for an instant and lets go.
        X11 lets one program claim all input (a "grab"); while another program
        holds one, every other X11 window - Bongo Cat included - gets nothing.
        Returns {"mouse": code, "keyboard": code}, codes as in GRAB_RESULTS."""
        m = xlib.XGrabPointer(self.dpy, self.root, 0, ButtonPressMask | ButtonReleaseMask,
                              GrabModeAsync, GrabModeAsync, 0, 0, CurrentTime)
        if m == 0:
            xlib.XUngrabPointer(self.dpy, CurrentTime)
        k = xlib.XGrabKeyboard(self.dpy, self.root, 0, GrabModeAsync, GrabModeAsync, CurrentTime)
        if k == 0:
            xlib.XUngrabKeyboard(self.dpy, CurrentTime)
        xlib.XSync(self.dpy, 0)
        return {"mouse": m, "keyboard": k}

    def stacking(self):
        """KDE's stacking order of managed windows, bottom first (_NET_CLIENT_LIST_STACKING)."""
        typ, fmt = Atom(), ctypes.c_int()
        n, after, data = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_void_p()
        atom = xlib.XInternAtom(self.dpy, b"_NET_CLIENT_LIST_STACKING", 0)
        wins = []
        if xlib.XGetWindowProperty(self.dpy, self.root, atom, 0, 4096, 0, AnyPropertyType,
                                   ctypes.byref(typ), ctypes.byref(fmt), ctypes.byref(n),
                                   ctypes.byref(after), ctypes.byref(data)) == Success and data.value:
            arr = ctypes.cast(data, ctypes.POINTER(Window))
            wins = [arr[i] for i in range(n.value)]
            xlib.XFree(data)
        return wins

    def click_owner(self, x, y):
        """The top-level window X itself hands a click at screen point (x, y) to.
        Xwayland goes by X's own stacking order and input shapes for this, which
        can differ from the order KDE shows on screen."""
        for w in reversed(self.children(self.root)):     # XQueryTree lists bottom to top
            attr = XWindowAttributes()
            if not xlib.XGetWindowAttributes(self.dpy, w, ctypes.byref(attr)) \
                    or attr.map_state != IsViewable:
                continue
            lx, ly = x - attr.x - attr.border_width, y - attr.y - attr.border_width
            if not (0 <= lx < attr.width and 0 <= ly < attr.height):
                continue
            if any(rx <= lx < rx + rw and ry <= ly < ry + rh
                   for rx, ry, rw, rh in self.shape(w, ShapeInput)):
                return w
        return self.root

    def attrs(self, win):
        attr = XWindowAttributes()
        return attr if xlib.XGetWindowAttributes(self.dpy, win, ctypes.byref(attr)) else None

    def deliver_path(self, top, x, y):
        """Windows from `top` down to the deepest one under screen point (x, y),
        the way X looks for the window that gets a click."""
        path = [top]
        a = self.attrs(top)
        if a is None:
            return path
        ox, oy = a.x + a.border_width, a.y + a.border_width     # top's inside, in screen coords
        win = top
        while True:
            for c in reversed(self.children(win)):
                ca = self.attrs(c)
                if ca is None or ca.map_state != IsViewable:
                    continue
                lx, ly = x - ox - ca.x - ca.border_width, y - oy - ca.y - ca.border_width
                if 0 <= lx < ca.width and 0 <= ly < ca.height and any(
                        rx <= lx < rx + rw and ry <= ly < ry + rh
                        for rx, ry, rw, rh in self.shape(c, ShapeInput)):
                    path.append(c)
                    ox, oy = ox + ca.x + ca.border_width, oy + ca.y + ca.border_width
                    win = c
                    break
            else:
                return path

    def listener(self, path, mask):
        """The window in `path` (deepest first) that X hands an event of `mask` to:
        the first one somebody selected it on. None if it can't reach anyone."""
        for w in reversed(path):
            a = self.attrs(w)
            if a is None:
                continue
            if a.all_event_masks & mask:
                return w
            if a.do_not_propagate_mask & mask:
                return None
        return None

    def ancestors(self, win):
        """win's chain up to (not including) the root, top-level first."""
        chain = []
        while win and win != self.root and len(chain) < 32:
            chain.insert(0, win)
            root, parent = Window(), Window()
            kids, n = ctypes.POINTER(Window)(), ctypes.c_uint()
            if not xlib.XQueryTree(self.dpy, win, ctypes.byref(root), ctypes.byref(parent),
                                   ctypes.byref(kids), ctypes.byref(n)):
                break
            if n.value:
                xlib.XFree(kids)
            win = parent.value
        return chain or [win]

    def pointer(self):
        """(top-level window under the pointer or 0, x, y, button mask) as X sees it."""
        root, child = Window(), Window()
        rx, ry, wx, wy, mask = ctypes.c_int(), ctypes.c_int(), ctypes.c_int(), ctypes.c_int(), ctypes.c_uint()
        xlib.XQueryPointer(self.dpy, self.root, ctypes.byref(root), ctypes.byref(child),
                           ctypes.byref(rx), ctypes.byref(ry), ctypes.byref(wx), ctypes.byref(wy),
                           ctypes.byref(mask))
        return child.value, rx.value, ry.value, mask.value

    def input_focus(self):
        win, revert = Window(), ctypes.c_int()
        xlib.XGetInputFocus(self.dpy, ctypes.byref(win), ctypes.byref(revert))
        return win.value

    def client_of(self, win):
        """The window carrying WM_CLASS: win itself or a child (window manager frames)."""
        if win == self.root or self.wm_class(win):
            return win
        for c in self.children(win):
            if self.wm_class(c):
                return c
        return win

    def describe(self, win):
        if win == self.root:
            return "nothing (the desktop)"
        cls = self.wm_class(win)
        pid = self.window_pid(win)
        return "%s%s" % (cls or "unnamed window 0x%x" % win, " (pid %d)" % pid if pid else "")

    def window_name(self, win):
        name = ctypes.c_void_p()
        if xlib.XFetchName(self.dpy, win, ctypes.byref(name)) and name.value:
            text = ctypes.string_at(name.value).decode("utf-8", "replace")
            xlib.XFree(name)
            return text
        return ""

    def cages(self, known=0):
        """Wine's cursor cages that are up, as (id, x, y, w, h). `known` is the id
        keybridge wrote for Bongo Cat's prefix; without it, any unnamed invisible
        input-only window counts (Wine gives its cage no name)."""
        if known:
            a = self.attrs(known)
            if a and a.map_state == IsViewable:
                return [(known, a.x, a.y, a.width, a.height)]
            return []
        return [c for c in self.input_only_windows()
                if not self.window_name(c[0]) and not self.wm_class(c[0])]

    def take_down(self, win):
        xlib.XUnmapWindow(self.dpy, win)
        xlib.XSync(self.dpy, 0)

    def input_only_windows(self):
        """Mapped invisible input-only top-level windows, (id, x, y, w, h). Wine maps
        one over the area it holds the cursor in while it grabs the mouse."""
        found = []
        for w in self.children(self.root):
            a = self.attrs(w)
            if a and a.map_state == IsViewable and a.class_ == InputOnly and a.override_redirect:
                found.append((w, a.x, a.y, a.width, a.height))
        return found

    def window_pid(self, win):
        """_NET_WM_PID of a window, or 0."""
        typ, fmt = Atom(), ctypes.c_int()
        n, after, data = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_void_p()
        atom = xlib.XInternAtom(self.dpy, b"_NET_WM_PID", 0)
        pid = 0
        if xlib.XGetWindowProperty(self.dpy, win, atom, 0, 1, 0, AnyPropertyType,
                                   ctypes.byref(typ), ctypes.byref(fmt), ctypes.byref(n),
                                   ctypes.byref(after), ctypes.byref(data)) == Success and data.value:
            if n.value and fmt.value == 32:
                pid = ctypes.cast(data, ctypes.POINTER(ctypes.c_ulong))[0]
            xlib.XFree(data)
        return pid

    def shape(self, win, kind):
        n, order = ctypes.c_int(), ctypes.c_int()
        p = xext.XShapeGetRectangles(self.dpy, win, kind, ctypes.byref(n), ctypes.byref(order))
        rects = []
        if p:
            rects = [(p[i].x, p[i].y, p[i].width, p[i].height) for i in range(n.value)
                     if p[i].width and p[i].height]
            xlib.XFree(p)
        return rects


def click_report(x, wm_class="steam_app_" + APPID):
    """Lines saying which window X gives clicks on Bongo Cat to, and the stacking
    order of the windows covering the cat's screen in X and in KDE."""
    lines = []
    cats = [w for w in x.client_list() if wm_class in x.wm_class(w)]
    for cat in cats:
        geo = x.geometry(cat)
        if not geo or not geo[4]:
            continue
        cx, cy, width, height, _ = geo
        outline = sorted(clip(x.shape(cat, ShapeBounding), width, height),
                         key=lambda r: r[2] * r[3], reverse=True)
        if not outline or outline[0] == (0, 0, width, height):
            outline = [(0, 0, width, height)]
        points = [(cx + r[0] + r[2] // 2, cy + r[1] + r[3] // 2) for r in outline[:3]]
        for px, py in points:
            top = x.click_owner(px, py)
            owner = x.client_of(top)
            ok = wm_class in x.wm_class(owner)
            lines.append("a click on the cat at %d,%d goes to: %s%s" % (
                px, py, "Bongo Cat (good)" if ok else x.describe(owner),
                "" if ok else "  <-- NOT Bongo Cat: X stacks that window above the cat"))
            if ok:
                path = x.deliver_path(top, px, py)
                got = x.listener(path, ButtonPressMask)
                lines.append("   ... X hands it to window 0x%x%s" % (path[-1], (
                    "; listening for clicks: 0x%x (good)" % got) if got else
                    "; NOBODY in Bongo Cat listens for clicks there, so X drops it  <-- problem"))
        focus = x.input_focus()
        if focus > 1:
            chain = x.ancestors(focus)                  # top-level first, focus last
            mine = any(wm_class in x.wm_class(w) for w in chain) or \
                wm_class in x.wm_class(x.client_of(chain[0]))
            if mine:
                got = x.listener(chain, KeyPressMask)
                lines.append("keyboard focus: Bongo Cat window 0x%x; listening for keys: %s" % (
                    focus, "yes (good)" if got else "NO  <-- problem"))
            else:
                lines.append("keyboard focus: %s (click the cat first to check Bongo Cat's keys)"
                             % x.describe(x.client_of(chain[0])))

        def overlaps(w):
            g = x.geometry(w)
            return g and g[4] and g[0] < cx + width and cx < g[0] + g[2] \
                and g[1] < cy + height and cy < g[1] + g[3]
        x_order = [x.client_of(w) for w in reversed(x.children(x.root))]
        x_order = [w for w in dict.fromkeys(x_order) if x.wm_class(w) and overlaps(w)]
        kde_order = [w for w in reversed(x.stacking()) if overlaps(w)]
        lines.append("windows over the cat's screen, top first, as X stacks them: "
                     + (", ".join(x.wm_class(w).split()[-1] for w in x_order[:8]) or "?"))
        if kde_order:
            lines.append("... and as KDE stacks them:                     "
                         + ", ".join(x.wm_class(w).split()[-1] for w in kde_order[:8]))
    if not lines:
        lines.append("Bongo Cat's window not found (is it running and visible?)")
    return lines


def watch_pointer(x, seconds, wm_class="steam_app_" + APPID, out=print):
    """Live view of what X itself sees of the mouse: which window the pointer is
    over and which buttons are held. If KDE never passes a click on the cat on
    to X, the buttons stay "none" while the pointer is over the cat."""
    out("Move the mouse onto the cat, hold the LEFT button for 2 seconds, let go,")
    out("then wait. Watching for %d seconds..." % seconds)
    start = time.monotonic()
    last = None
    over_cat = pressed_on_cat = False
    names = ((1 << 8, "left"), (1 << 9, "middle"), (1 << 10, "right"))
    while time.monotonic() - start < seconds:
        child, px, py, mask = x.pointer()
        owner = x.client_of(child) if child else 0
        cat = bool(owner) and wm_class in x.wm_class(owner)
        who = "Bongo Cat" if cat else (x.describe(owner) if owner else
                                       "no X11 window (a normal Linux app or the desktop)")
        held = ", ".join(n for bit, n in names if mask & bit) or "none"
        if (who, held) != last:
            out("%5.1fs  pointer over: %s at %d,%d | buttons X sees: %s"
                % (time.monotonic() - start, who, px, py, held))
            last = (who, held)
        over_cat |= cat
        pressed_on_cat |= cat and bool(mask & (1 << 8))
        time.sleep(0.05)
    if pressed_on_cat:
        out("-> X saw your click on the cat: the click gets lost later, in X or Wine")
    elif over_cat:
        out("-> X saw the pointer over the cat but NEVER a button: KDE/Xwayland keeps the click")
    else:
        out("-> X never saw the pointer over the cat")


def poke_cat(x, wm_class="steam_app_" + APPID, log_path=None, out=print):
    """Ask Bongo Cat's window directly, through X, whether it still reads its X
    events: a ping it should answer, then a fake click sent to the program that
    created the window, then one sent to whoever listens for clicks on it.
    keybridge.log shows whether Wine got each click."""
    log_path = log_path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "keybridge.log")
    cats = [w for w in x.client_list() if wm_class in x.wm_class(w)]
    cats = [w for w in cats if (x.geometry(w) or (0, 0, 0, 0, False))[4]]
    if not cats:
        out("Bongo Cat's window not found (is it running and visible?)")
        return
    cat = cats[0]
    cx, cy, width, height, _ = x.geometry(cat)
    outline = sorted(clip(x.shape(cat, ShapeBounding), width, height),
                     key=lambda r: r[2] * r[3], reverse=True) or [(0, 0, width, height)]
    lx, ly = outline[0][0] + outline[0][2] // 2, outline[0][1] + outline[0][3] // 2

    # 1) ping: Wine answers by sending the same message to the root window
    a_protocols = xlib.XInternAtom(x.dpy, b"WM_PROTOCOLS", 0)
    a_ping = xlib.XInternAtom(x.dpy, b"_NET_WM_PING", 0)
    token = int(time.time()) & 0x7FFFFFFF
    xlib.XSelectInput(x.dpy, x.root, SubstructureNotifyMask)
    ping = XClientMessageEvent(type=ClientMessage, send_event=1, window=cat,
                               message_type=a_protocols, format=32)
    ping.l[0], ping.l[1], ping.l[2] = a_ping, token, cat
    xlib.XSendEvent(x.dpy, cat, 0, 0, ctypes.byref(ping))
    xlib.XFlush(x.dpy)
    start, answered = time.monotonic(), None
    ev = XEvent()
    fd = xlib.XConnectionNumber(x.dpy)
    while answered is None and time.monotonic() - start < 3.0:
        while xlib.XPending(x.dpy):
            xlib.XNextEvent(x.dpy, ctypes.byref(ev))
            if ev.type == ClientMessage:
                cm = ctypes.cast(ctypes.byref(ev), ctypes.POINTER(XClientMessageEvent)).contents
                if cm.message_type == a_protocols and cm.l[0] == a_ping and cm.l[1] == token:
                    answered = time.monotonic() - start
        if answered is None:
            select.select([fd], [], [], 0.05)
    xlib.XSelectInput(x.dpy, x.root, 0)
    out("ping to Bongo Cat's window: %s" % (
        "answered in %d ms (it still reads its X events)" % (answered * 1000) if answered is not None
        else "NO answer within 3 s  <-- it doesn't read its X events at all"))

    # 2) and 3) fake clicks on the cat
    def log_size():
        try:
            return os.path.getsize(log_path)
        except OSError:
            return None

    def new_click_lines(since):
        if since is None:
            return None
        try:
            with open(log_path, "r", errors="replace") as f:
                f.seek(since)
                return [l.strip() for l in f if "click at" in l]
        except OSError:
            return None

    for label, mask in (("to the program that created the window", 0),
                        ("to whoever listens for clicks on it", ButtonPressMask | ButtonReleaseMask)):
        before = log_size()
        for etype, state in ((ButtonPress, 0), (ButtonRelease, Button1Mask)):
            b = XButtonEvent(type=etype, send_event=1, window=cat, root=x.root, subwindow=0,
                             time=0, x=lx, y=ly, x_root=cx + lx, y_root=cy + ly,
                             state=state, button=1, same_screen=1)
            xlib.XSendEvent(x.dpy, cat, 0, mask, ctypes.byref(b))
            xlib.XFlush(x.dpy)
            time.sleep(0.08)
        time.sleep(1.5)                       # keybridge notes clicks within a quarter second
        lines = new_click_lines(before)
        if lines is None:
            out("fake click %s: sent (no keybridge.log to check)" % label)
        elif lines:
            out("fake click %s: Wine got it - %s" % (label, lines[-1].split("] ", 1)[-1]))
        else:
            out("fake click %s: Wine did NOT get it" % label)
        time.sleep(1.0)


CAGE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "clip-window")


def read_cage_id():
    """The X11 id of Wine's cursor cage window in Bongo Cat's prefix, as keybridge
    wrote it, or 0 (older keybridge, or Bongo Cat not running)."""
    try:
        with open(CAGE_FILE) as f:
            return int(f.read().strip(), 16)
    except (OSError, ValueError):
        return 0


def unclip(x, seconds, out=print):
    """Watch for Wine's cursor cage for a while and take it down each time it is up.
    Wine puts the cage up while it holds the cursor for a focused window; X then
    gives that window's thread every mouse event, and when that goes wrong
    Bongo Cat gets none at all."""
    known = read_cage_id()
    out("for the next %d s: click Bongo Cat, then try a headpat, the menu and F3" % seconds)
    if not known:
        out("(keybridge didn't say which window is Wine's cage - watching any unnamed one)")
    freed, deadline = 0, time.monotonic() + seconds
    while time.monotonic() < deadline:
        for w, wx, wy, ww, wh in x.cages(known):
            before = x.grab_test()["mouse"]
            x.take_down(w)
            after = x.grab_test()["mouse"]
            freed += 1
            if freed <= 10:
                out("Wine's cursor cage was up: window 0x%x at %d,%d %dx%d, mouse %s"
                    % (w, wx, wy, ww, wh, GRAB_RESULTS.get(before, before)))
                out("  took it down -> mouse %s" % GRAB_RESULTS.get(after, after))
        time.sleep(0.2)
    if freed:
        out("took the cage down %d times. Did the cat react to the mouse after that?" % freed)
    else:
        g = x.grab_test()["mouse"]
        out("Wine's cursor cage never went up (mouse now %s)" % GRAB_RESULTS.get(g, g))
    return 0


def request_stacks(out=print, timeout=20.0):
    """Ask keybridge.exe for a snapshot of where Bongo Cat's threads are waiting
    and print it. keybridge looks for the trigger file every 2 seconds."""
    here = os.path.dirname(os.path.abspath(__file__))
    log_path, trigger = os.path.join(here, "keybridge.log"), os.path.join(here, "dump-stack")
    try:
        start = os.path.getsize(log_path)
    except OSError:
        out("no keybridge.log - is Bongo Cat running with the bridge?")
        return 1
    open(trigger, "w").close()
    out("asked keybridge for a snapshot, waiting...")
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        time.sleep(0.5)
        with open(log_path, "r", errors="replace") as f:
            f.seek(start)
            lines = f.read().splitlines()
        if any("stack snapshot done" in l or "stack snapshot: " in l for l in lines):
            for l in lines:
                if "stack" in l:
                    out(l)
            return 0
    try:
        os.remove(trigger)
    except OSError:
        pass
    out("no snapshot after %d s: this keybridge.exe may be older than the snapshot feature,"
        " or Bongo Cat's window wasn't found yet" % timeout)
    return 1


# ---------------------------------------------------------------- the catcher window

class Catcher:
    """One invisible window covering one Bongo Cat window's visible pixels."""

    def __init__(self, x, target):
        self.x = x
        self.target = target
        self.win = None
        self.mapped = False
        self.shape_key = None
        self.waiting_until = 0.0     # after the mouse touched us: give Bongo Cat time to react
        self.cooldown_until = 0.0
        self.backoff = 1.0

    def _create(self):
        dpy = self.x.dpy
        vinfo = XVisualInfo()
        attrs = XSetWindowAttributes()
        attrs.override_redirect = 1
        attrs.event_mask = EnterWindowMask | PointerMotionMask | ButtonPressMask
        mask = CWOverrideRedirect | CWEventMask
        if xlib.XMatchVisualInfo(dpy, self.x.screen, 32, TrueColor, ctypes.byref(vinfo)):
            # 32-bit visual: fully transparent pixels, but still receives the mouse
            attrs.colormap = xlib.XCreateColormap(dpy, self.x.root, vinfo.visual, AllocNone)
            attrs.background_pixel = 0
            attrs.border_pixel = 0
            mask |= CWColormap | CWBackPixel | CWBorderPixel
            self.win = xlib.XCreateWindow(dpy, self.x.root, 0, 0, 1, 1, 0, 32, InputOutput,
                                          vinfo.visual, mask, ctypes.byref(attrs))
        else:
            self.win = xlib.XCreateWindow(dpy, self.x.root, 0, 0, 1, 1, 0, 0, InputOnly,
                                          None, mask, ctypes.byref(attrs))
        xlib.XStoreName(dpy, self.win, b"bongo-mousecatcher")

    def place(self, gx, gy, rects):
        """Cover exactly the given rects (relative to the target window at gx, gy)."""
        if self.win is None:
            self._create()
        x0 = min(r[0] for r in rects); y0 = min(r[1] for r in rects)
        x1 = max(r[0] + r[2] for r in rects); y1 = max(r[1] + r[3] for r in rects)
        key = (gx, gy, tuple(rects))
        if key == self.shape_key:
            return
        self.shape_key = key
        xlib.XMoveResizeWindow(self.x.dpy, self.win, gx + x0, gy + y0, x1 - x0, y1 - y0)
        arr = (XRectangle * len(rects))(*[XRectangle(r[0] - x0, r[1] - y0, r[2], r[3])
                                          for r in rects])
        for kind in (ShapeBounding, ShapeInput):
            xext.XShapeCombineRectangles(self.x.dpy, self.win, kind, 0, 0, arr, len(rects),
                                         ShapeSet, Unsorted)

    def show(self):
        if not self.mapped:
            xlib.XMapRaised(self.x.dpy, self.win)
            self.mapped = True

    def hide(self):
        if self.mapped:
            xlib.XUnmapWindow(self.x.dpy, self.win)
            self.mapped = False

    def destroy(self):
        if self.win is not None:
            xlib.XDestroyWindow(self.x.dpy, self.win)
            self.win = None

    def touched(self, now):
        """Mouse reached the cat. Stay put (so Bongo Cat can see the mouse) until
        Bongo Cat makes itself clickable - update() then steps aside."""
        if not self.waiting_until:
            self.waiting_until = now + 0.6

    def update(self, now, geo, bound, clickable):
        gx, gy, _, _, viewable = geo
        if not viewable or not bound:
            self.hide()
            return
        if clickable:                    # Bongo Cat noticed the mouse: job done
            self.hide()
            self.waiting_until = 0.0
            self.backoff = 1.0
            return
        if self.waiting_until:
            if now < self.waiting_until:
                return
            # Bongo Cat didn't become clickable (e.g. Gaming Mode is on): back off
            self.hide()
            self.waiting_until = 0.0
            self.cooldown_until = now + self.backoff
            self.backoff = min(self.backoff * 2, 30.0)
            return
        if now < self.cooldown_until:
            return
        self.place(gx, gy, bound)
        self.show()


# ---------------------------------------------------------------- main loop

def clip(rects, width, height):
    """Wine's shape mask can stick out past the window edge; keep only the part inside."""
    out = []
    for x, y, w, h in rects:
        x0, y0 = max(x, 0), max(y, 0)
        x1, y1 = min(x + w, width), min(y + h, height)
        if x1 > x0 and y1 > y0:
            out.append((x0, y0, x1 - x0, y1 - y0))
    return out


def main():
    ap = argparse.ArgumentParser(description="Let Bongo Cat notice the mouse on Wayland.")
    ap.add_argument("--wm-class", default="steam_app_" + APPID,
                    help="WM_CLASS text identifying Bongo Cat's windows")
    ap.add_argument("--parent-pid", type=int, default=0)
    ap.add_argument("--test", action="store_true", help="only report what is found")
    ap.add_argument("--grabs", action="store_true",
                    help="only check whether another X11 program has taken the mouse or keyboard")
    ap.add_argument("--clicks", action="store_true",
                    help="only show which window X gives clicks on the cat to")
    ap.add_argument("--watch", type=int, nargs="?", const=20, metavar="SECONDS",
                    help="watch what X sees of the mouse for a while (default 20 s)")
    ap.add_argument("--poke", action="store_true",
                    help="ping Bongo Cat's window and send it fake clicks, to see whether it reads them")
    ap.add_argument("--unclip", type=int, nargs="?", const=30, metavar="SECONDS",
                    help="for a while (default 30 s), take down Wine's cursor cage whenever "
                         "it goes up over Bongo Cat, and report it")
    ap.add_argument("--stacks", action="store_true",
                    help="ask keybridge for a snapshot of where Bongo Cat's threads are waiting")
    ap.add_argument("--log", help=argparse.SUPPRESS)
    args = ap.parse_args()

    if args.stacks:
        return request_stacks()

    if not xlib or not xext:
        log("libX11/libXext not found - mouse fix disabled")
        return 1
    _setup_prototypes()
    try:
        x = X()
    except RuntimeError as e:
        log("%s - mouse fix disabled" % e)
        return 1

    if args.poke:
        poke_cat(x, args.wm_class, args.log)
        xlib.XCloseDisplay(x.dpy)
        return 0

    if args.unclip:
        unclip(x, args.unclip)
        xlib.XCloseDisplay(x.dpy)
        return 0

    if args.watch:
        watch_pointer(x, args.watch, args.wm_class)
        xlib.XCloseDisplay(x.dpy)
        return 0

    if args.clicks:
        for line in click_report(x, args.wm_class):
            print(line)
        xlib.XCloseDisplay(x.dpy)
        return 0

    if args.grabs:
        g = x.grab_test()
        for what in ("mouse", "keyboard"):
            print("%-9s %s" % (what + ":", GRAB_RESULTS.get(g[what], "code %d" % g[what])))
        if 1 in g.values() or 4 in g.values():
            print("-> another X11 program has claimed input; Bongo Cat gets none until it lets go")
        known = read_cage_id()
        cages = x.cages(known)
        for w, wx, wy, ww, wh in cages:
            print("Wine's cursor cage is up: window 0x%x at %d,%d %dx%d%s"
                  % (w, wx, wy, ww, wh, "" if known else " (an unnamed invisible window)"))
        if not cages:
            print("Wine's cursor cage: not up")
        xlib.XCloseDisplay(x.dpy)
        return 0

    running = True

    def stop(*_):
        nonlocal running
        running = False
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    log("mousecatcher started (looking for WM_CLASS '%s')" % args.wm_class)
    fd = xlib.XConnectionNumber(x.dpy)
    catchers = {}          # target window -> Catcher
    targets = []
    last_list = 0.0
    last_report = {}
    ev = XEvent()
    cage_id, last_cage_check, cages_taken = 0, 0.0, 0

    while running:
        now = time.monotonic()
        if args.parent_pid and not os.path.exists("/proc/%d" % args.parent_pid):
            log("launcher exited, stopping")
            break

        # handle mouse events on our catcher windows
        while xlib.XPending(x.dpy):
            xlib.XNextEvent(x.dpy, ctypes.byref(ev))
            if ev.type in (EnterNotify, MotionNotify, ButtonPress):
                for c in catchers.values():
                    if c.mapped:
                        c.touched(now)

        # Wine's cursor cage: Bongo Cat never needs the cursor held, and a cage left
        # up (after Sunshine changes the monitors) starves it of all mouse input
        if not args.test and now - last_cage_check > 0.5:
            last_cage_check = now
            cage_id = read_cage_id()
            for w, wx, wy, ww, wh in (x.cages(cage_id) if cage_id else []):
                x.take_down(w)
                cages_taken += 1
                if cages_taken <= 5 or cages_taken % 100 == 0:
                    log("took down Wine's cursor cage (%d so far): it held the cursor in %dx%d at %d,%d"
                        % (cages_taken, ww, wh, wx, wy))

        # find Bongo Cat's windows every 2 s
        if now - last_list > 2.0:
            last_list = now
            targets = [w for w in x.client_list() if args.wm_class in x.wm_class(w)]
            for w in list(catchers):
                if w not in targets:
                    catchers.pop(w).destroy()

        for w in targets:
            geo = x.geometry(w)
            if geo is None:
                continue
            _, _, width, height, viewable = geo
            bound = clip(x.shape(w, ShapeBounding), width, height)
            inp = clip(x.shape(w, ShapeInput), width, height)
            full = [(0, 0, width, height)]
            shaped = bool(bound) and bound != full
            if not shaped:
                # some Wine versions draw into a child window: look for its outline there
                for child in x.children(w):
                    off = x.offset_in(child, w)
                    cgeo = x.geometry(child)
                    if not off or not cgeo:
                        continue
                    crects = clip(x.shape(child, ShapeBounding), cgeo[2], cgeo[3])
                    if crects and crects != [(0, 0, cgeo[2], cgeo[3])]:
                        bound = clip([(r[0] + off[0], r[1] + off[1], r[2], r[3]) for r in crects],
                                     width, height)
                        shaped = bool(bound)
                        break
            clickable = bool(inp)
            state = (viewable, shaped, clickable)
            if last_report.get(w) != state:
                last_report[w] = state
                log("window 0x%x: %dx%d %s, %s, %s" % (
                    w, width, height, "visible" if viewable else "hidden",
                    "cat outline found (%d rects)" % len(bound) if shaped
                    else "no outline (turn on Transparency Fix / F3)",
                    "clickable" if clickable else "click-through"))
            if args.test:
                continue
            c = catchers.get(w)
            if c is None:
                c = catchers[w] = Catcher(x, w)
            c.update(now, geo, bound if shaped else None, clickable)

        xlib.XFlush(x.dpy)
        busy = any(c.waiting_until for c in catchers.values())
        select.select([fd], [], [], 0.02 if busy else 0.1)   # react fast while handing over

    for c in catchers.values():
        c.destroy()
    xlib.XSync(x.dpy, 0)
    xlib.XCloseDisplay(x.dpy)
    log("mousecatcher stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
