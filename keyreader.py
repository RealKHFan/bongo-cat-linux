#!/usr/bin/env python3
"""
keyreader.py - Bongo Cat key bridge, Linux side.

Reads key presses straight from /dev/input (your user must be in the 'input'
group), turns each press into an anonymous paw tap and sends it to
keybridge.exe, which runs inside Bongo Cat's Proton prefix and replays it so
Bongo Cat reacts while you type in other apps.

Only WHICH HALF of the keyboard you hit is forwarded, never the actual key.
Each key that is down gets its own letter from that side's pool, so pressing
30 keys at once counts as 30 taps instead of 2.

Controllers are read the same way: buttons, d-pad and triggers on the left
of the pad tap the left paw, the rest the right paw. They're read from the
real controller, so they count even while a game uses Steam Input (which
hides the controller from everything but the focused game). Steam Input's
own copy of the controller (28de:11ff) is skipped so nothing counts twice.

No extra Python packages needed (pure standard library).

    python3 keyreader.py --test      # show detected keyboards + live taps, no Bongo Cat needed
"""
import argparse
import collections
import errno
import fcntl
import os
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time

EV_KEY = 0x01
EV_REL = 0x02
EV_ABS = 0x03
EVENT_FMT = "llHHi"                     # struct input_event (timeval, type, code, value)
EVENT_SIZE = struct.calcsize(EVENT_FMT)
LONG_BITS = struct.calcsize("l") * 8

KEY_A, KEY_Z, KEY_SPACE = 30, 44, 57
BTN_LEFT, BTN_TASK = 0x110, 0x117       # mouse buttons 272..279

# ---- controllers (linux/input-event-codes.h)
BTN_JOYSTICK, BTN_DEAD = 0x120, 0x12F   # flight sticks, generic pads
BTN_SOUTH, BTN_THUMBR = 0x130, 0x13E    # gamepads: A B C X Y Z, bumpers, triggers, ...
BTN_TL, BTN_TR, BTN_TL2, BTN_TR2 = 0x136, 0x137, 0x138, 0x139
BTN_SELECT, BTN_START, BTN_MODE, BTN_THUMBL = 0x13A, 0x13B, 0x13C, 0x13D
BTN_DPAD_UP, BTN_DPAD_RIGHT = 0x220, 0x223
BTN_TRIGGER_HAPPY1, BTN_TRIGGER_HAPPY40 = 0x2C0, 0x2E7   # back paddles, extra buttons
ABS_Z, ABS_RX, ABS_RY, ABS_RZ = 0x02, 0x03, 0x04, 0x05
ABS_GAS, ABS_BRAKE = 0x09, 0x0A
ABS_HAT0X, ABS_HAT3Y = 0x10, 0x17

PAD_LEFT = {BTN_TL, BTN_TL2, BTN_SELECT, BTN_THUMBL}   # everything else: right paw
TRIGGER_PRESS, TRIGGER_RELEASE = 0.25, 0.10   # share of the trigger's travel
PAD_DUPLICATE_S = 0.025   # same button on two pads this close together = one press
ECHO_S = 0.050            # a virtual key/click this soon after a pad press = Steam's echo

# Steam Input's virtual controller: a copy of a real one, for the focused game only
STEAM_VIRTUAL_PAD = (0x28DE, 0x11FF)

# Linux key codes on the LEFT half of a normal keyboard (everything else = right)
LEFT_KEYS = {
    1,                      # Esc
    41, 2, 3, 4, 5, 6,      # ` 1 2 3 4 5
    15, 16, 17, 18, 19, 20,  # Tab Q W E R T
    58, 30, 31, 32, 33, 34,  # Caps A S D F G
    42, 86, 44, 45, 46, 47, 48,  # LShift <> Z X C V B
    29, 125, 56,            # LCtrl LMeta LAlt
    59, 60, 61, 62, 63, 64,  # F1..F6
}

# Letters each side of the keyboard taps with. Between them they use A-Z once
# each, so up to 26 keys can be down at the same time and still be counted
# separately. The letter is just the next free one in the pool - it carries no
# information about which key you actually pressed.
LEFT_POOL = "QWERTASDFGZXCV"
RIGHT_POOL = "YUIOPHJKLBNM"

# Marks a held mouse button internally. Deliberately not a single letter, so
# it can't be confused with the tap slot "M", which is a normal right-hand key.
MOUSE_TOKEN = "mouse"


def log(msg):
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


def notify(msg):
    """Desktop popup so problems aren't hidden in a log file."""
    if shutil.which("notify-send"):
        try:
            subprocess.Popen(["notify-send", "-a", "Bongo Cat bridge", "Bongo Cat bridge", msg],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass


# ---------------------------------------------------------------- device discovery

def _bitmap(text):
    val = 0
    for word in text.split():
        val = (val << LONG_BITS) | int(word, 16)
    return val


def _has_any(bits, lo, hi):
    return bool(bits >> lo & ((1 << (hi - lo + 1)) - 1))


def find_devices(want_mouse, want_pads=False, proc_path="/proc/bus/input/devices"):
    """Return {'/dev/input/eventN': (kind, name, info)}.

    kind is 'keyboard', 'mouse', 'pad', or 'steam-pad' (Steam Input's copy of a
    controller, which is reported so it can be logged, but never read).
    info: {'virtual': bool, 'keys': bitmap, 'abs': bitmap}.
    """
    found = {}
    try:
        with open(proc_path) as f:
            blocks = f.read().split("\n\n")
    except OSError:
        return found
    for block in blocks:
        name, handlers, ev, keys, absbits = "", [], 0, 0, 0
        vendor = product = 0
        virtual = False
        for line in block.splitlines():
            if line.startswith("N: Name="):
                name = line[8:].strip().strip('"')
            elif line.startswith("I: "):
                for field in line[3:].split():
                    k, _, v = field.partition("=")
                    if k == "Vendor":
                        vendor = int(v, 16)
                    elif k == "Product":
                        product = int(v, 16)
            elif line.startswith("S: Sysfs="):
                # uinput devices (Steam Input, Sunshine, ...). Bluetooth pads and
                # keyboards sit under /devices/virtual/misc/uhid and are real.
                virtual = line[9:].strip().startswith("/devices/virtual/input/")
            elif line.startswith("H: Handlers="):
                handlers = line[12:].split()
            elif line.startswith("B: EV="):
                ev = int(line[6:].strip(), 16)
            elif line.startswith("B: KEY="):
                keys = _bitmap(line[7:])
            elif line.startswith("B: ABS="):
                absbits = _bitmap(line[7:])
        event = next((h for h in handlers if h.startswith("event")), None)
        if not event or not (ev >> EV_KEY) & 1:
            continue
        path = "/dev/input/" + event
        info = {"virtual": virtual, "keys": keys, "abs": absbits}
        has_letters = all((keys >> k) & 1 for k in (KEY_A, KEY_Z, KEY_SPACE))
        has_buttons = (keys >> BTN_LEFT) & 1 and (ev >> EV_REL) & 1
        is_pad = _has_any(keys, BTN_JOYSTICK, BTN_THUMBR)
        if has_letters:
            found[path] = ("keyboard", name, info)
        elif want_mouse and has_buttons:
            found[path] = ("mouse", name, info)
        elif want_pads and is_pad:
            steam = (vendor, product) == STEAM_VIRTUAL_PAD and virtual
            found[path] = ("steam-pad" if steam else "pad", name, info)
    return found


# ---------------------------------------------------------------- tap logic

class Paws:
    """Turns physical presses into anonymous tap bytes.

    Every key that is down at the same time gets its OWN letter out of the
    pool for its side of the keyboard. That matters: Bongo Cat counts a tap
    per key, so if everything mapped to one letter per side (as this used to
    do), mashing 30 keys at once would only ever count as 2 taps.

    Which letter you get says nothing about which key you pressed - it is
    just the next free one in the pool - so only the side of the keyboard
    ever leaves this machine.
    """

    def __init__(self, send, mouse_mode="paw"):
        self.send = send
        self.mouse_mode = mouse_mode          # "off" | "paw" | "real"
        self.free = {"L": collections.deque(LEFT_POOL),
                     "R": collections.deque(RIGHT_POOL)}
        self.active = {}                      # (device, code) -> letter, or "M"
        self.held = {}                        # letter -> how many keys share it
        self.space_toggle = False

    @staticmethod
    def side_of(letter):
        return "L" if letter in LEFT_POOL else "R"

    def side_for(self, code):
        if code == KEY_SPACE:                 # space alternates, like real bongoing
            self.space_toggle = not self.space_toggle
            return "L" if self.space_toggle else "R"
        return "L" if code in LEFT_KEYS else "R"

    def take(self, side):
        """Next free letter: own side first, then the other side, then share."""
        for s in (side, "R" if side == "L" else "L"):
            if self.free[s]:
                return self.free[s].popleft()
        # 27+ keys held down at once: share a letter rather than drop the tap
        return (LEFT_POOL if side == "L" else RIGHT_POOL)[0]

    def press(self, dev, kind, code, side=None):
        key = (dev, code)
        if key in self.active:
            return
        is_mouse = kind == "mouse" or (kind == "keyboard" and BTN_LEFT <= code <= BTN_TASK)
        if is_mouse:
            if self.mouse_mode == "off":
                return
            # "paw" (default): keybridge turns it into a paw tap, and cancels it
            # if Wine saw the click itself because you clicked the cat.
            # "real": replayed as an actual click (see config.env for the risk).
            self.active[key] = MOUSE_TOKEN
            self.held[MOUSE_TOKEN] = self.held.get(MOUSE_TOKEN, 0) + 1
            self.send("1" if self.mouse_mode == "real" else "2")
            return
        if side is None:
            side = self.side_for(code)
        letter = self.take(side)
        self.active[key] = letter
        self.held[letter] = self.held.get(letter, 0) + 1
        self.send(letter)                     # uppercase = tap

    def release(self, dev, code):
        letter = self.active.pop((dev, code), None)
        if letter is None:
            return
        self.held[letter] = self.held.get(letter, 1) - 1
        if self.held[letter] > 0:
            return
        del self.held[letter]
        if letter == MOUSE_TOKEN:
            self.send("0")
            return
        self.send(letter.lower())
        self.free[self.side_of(letter)].append(letter)   # back of the queue, so it rests a while

    def drop_device(self, dev):
        for key in [k for k in self.active if k[0] == dev]:
            self.release(*key)

    def reset(self):
        self.active.clear()
        self.held.clear()
        self.free = {"L": collections.deque(LEFT_POOL),
                     "R": collections.deque(RIGHT_POOL)}


# ---------------------------------------------------------------- controllers

BUTTON_NAMES = {
    0x130: "bottom face button (A / Cross)", 0x131: "right face button (B / Circle)",
    0x132: "C button", 0x133: "top face button", 0x134: "left face button", 0x135: "Z button",
    BTN_TL: "LB / L1", BTN_TR: "RB / R1", BTN_TL2: "LT / L2", BTN_TR2: "RT / R2",
    BTN_SELECT: "Select / Back", BTN_START: "Start / Menu", BTN_MODE: "Guide / PS / Home",
    BTN_THUMBL: "left stick click", BTN_THUMBR: "right stick click",
    0x220: "d-pad up", 0x221: "d-pad down", 0x222: "d-pad left", 0x223: "d-pad right",
}


def is_pad_button(code):
    return (BTN_JOYSTICK <= code <= BTN_THUMBR or BTN_DPAD_UP <= code <= BTN_DPAD_RIGHT
            or BTN_TRIGGER_HAPPY1 <= code <= BTN_TRIGGER_HAPPY40)


def button_name(code):
    if code in BUTTON_NAMES:
        return BUTTON_NAMES[code]
    if BTN_TRIGGER_HAPPY1 <= code <= BTN_TRIGGER_HAPPY40:
        return "extra button %d (paddle)" % (code - BTN_TRIGGER_HAPPY1 + 1)
    return "button %d" % (code - BTN_JOYSTICK + 1)


def abs_range(fd, axis):
    """(min, max) of an axis, from the kernel (EVIOCGABS). None if unknown."""
    buf = bytearray(24)                              # struct input_absinfo: 6 x s32
    request = (2 << 30) | (24 << 16) | (ord("E") << 8) | (0x40 + axis)
    try:
        fcntl.ioctl(fd, request, buf, True)
    except OSError:
        return None
    _, lo, hi = struct.unpack_from("3i", buf)
    return (lo, hi) if hi > lo else None


class Gamepads:
    """Turns controller buttons, d-pad and triggers into paw taps.

    Left of the pad (d-pad, LB/LT, Select, left stick click) taps the left
    paw, the rest the right paw. Like keys, every button that is down at the
    same time gets its own tap slot, so pressing several at once counts each.
    Sticks don't count, matching Bongo Cat's own controller support.
    """

    def __init__(self, paws, test=False):
        self.paws = paws
        self.test = test
        self.pads = {}            # path -> {"triggers": {axis: [side, (lo, hi), down]}, "hats": {}}
        self.last_press = {}      # button id -> (time, path) of the last counted press
        self.last_any = -1e18     # time of the last counted press, for echo suppression
        self.toggle = False

    def add(self, path, fd, info):
        """Start tracking a pad; returns the trigger axes it will count."""
        keys, absbits = info["keys"], info["abs"]
        digital = bool((keys >> BTN_TL2) & 1 or (keys >> BTN_TR2) & 1)
        right_stick = bool((absbits >> ABS_RX) & 1 and (absbits >> ABS_RY) & 1)
        candidates = []
        if not digital:                   # analog triggers only when there are no digital ones
            if right_stick:               # else ABS_Z/RZ are usually the right stick
                candidates += [(ABS_Z, "L"), (ABS_RZ, "R")]
            candidates += [(ABS_BRAKE, "L"), (ABS_GAS, "R")]
        triggers = {}
        for axis, side in candidates:
            if (absbits >> axis) & 1:
                triggers[axis] = [side, abs_range(fd, axis) or (0, 255), False]
        self.pads[path] = {"triggers": triggers, "hats": {}}
        return triggers

    def remove(self, path):
        self.pads.pop(path, None)

    def side_for(self, code):
        if code in PAD_LEFT or BTN_DPAD_UP <= code <= BTN_DPAD_RIGHT:
            return "L"
        if BTN_SOUTH <= code <= BTN_THUMBR:
            return "R"
        self.toggle = not self.toggle     # joystick buttons, paddles: alternate
        return "L" if self.toggle else "R"

    def press(self, path, bid, side, t, label):
        prev = self.last_press.get(bid)
        if prev and prev[1] != path and abs(t - prev[0]) < PAD_DUPLICATE_S:
            return                        # a second device reporting the same press: a copy
        self.last_press[bid] = (t, path)
        self.last_any = t
        if self.test:
            log("controller  %s -> %s paw" % (label, "left" if side == "L" else "right"))
        self.paws.press(path, "pad", bid, side)

    def release(self, path, bid):
        self.paws.release(path, bid)

    def handle(self, path, etype, code, value, t):
        pad = self.pads.get(path)
        if pad is None:
            return
        if etype == EV_KEY and is_pad_button(code):
            if value == 1:
                self.press(path, code, self.side_for(code), t, button_name(code))
            elif value == 0:
                self.release(path, code)
        elif etype == EV_ABS and ABS_HAT0X <= code <= ABS_HAT3Y:
            new = (value > 0) - (value < 0)
            old = pad["hats"].get(code, 0)
            if new == old:
                return
            pad["hats"][code] = new
            if old:
                self.release(path, 0x1000 + code * 2 + (old > 0))
            if new:
                horizontal = (code - ABS_HAT0X) % 2 == 0
                direction = ("right" if new > 0 else "left") if horizontal else \
                            ("down" if new > 0 else "up")
                self.press(path, 0x1000 + code * 2 + (new > 0), "L", t, "d-pad " + direction)
        elif etype == EV_ABS and code in pad["triggers"]:
            trig = pad["triggers"][code]
            side, (lo, hi), down = trig
            level = (value - lo) / float(hi - lo)
            if not down and level >= TRIGGER_PRESS:
                trig[2] = True
                self.press(path, 0x2000 + code, side, t, "LT / L2" if side == "L" else "RT / R2")
            elif down and level <= TRIGGER_RELEASE:
                trig[2] = False
                self.release(path, 0x2000 + code)

    def is_echo(self, t):
        """Steam Input can turn pad buttons into key presses or clicks on its own
        virtual keyboard/mouse. Those arrive just after the pad press."""
        return 0 <= t - self.last_any < ECHO_S


# ---------------------------------------------------------------- connection

class Link:
    def __init__(self, port, test_mode):
        self.port = port
        self.test = test_mode
        self.sock = None
        self.next_try = 0.0
        self.on_reset = None

    def ensure(self):
        if self.test or self.sock or time.monotonic() < self.next_try:
            return
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.5)
        try:
            s.connect(("127.0.0.1", self.port))
        except OSError:
            s.close()
            self.next_try = time.monotonic() + 1.0
            return
        s.setblocking(False)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sock = s
        log("connected to keybridge.exe on 127.0.0.1:%d" % self.port)
        if self.on_reset:
            self.on_reset()

    def send(self, ch):
        if self.test:
            if ch.isupper() or ch in ("1", "2"):
                what = {"1": "mouse click (real)", "2": "mouse click (paw tap)"}.get(ch) or (
                    "left paw " if ch in LEFT_POOL else "right paw") + "  (slot %s)" % ch
                log("tap  %s" % what)
            return
        if not self.sock:
            return
        try:
            self.sock.send(ch.encode())
        except OSError:
            self.drop()

    def drop(self):
        if self.sock:
            log("lost connection to keybridge.exe, will retry")
            self.sock.close()
            self.sock = None
            self.next_try = time.monotonic() + 1.0
            if self.on_reset:
                self.on_reset()   # reset held state


# ---------------------------------------------------------------- main loop

def main():
    ap = argparse.ArgumentParser(description="Forward typing to Bongo Cat running under Proton.")
    ap.add_argument("--port", type=int, default=int(os.environ.get("BRIDGE_PORT", 47811)))
    ap.add_argument("--mouse-mode", choices=("off", "paw", "real"),
                    default=os.environ.get("BONGO_MOUSE_MODE") or "paw",
                    help="off = ignore clicks, paw = a click taps a paw, "
                         "real = replay it as an actual mouse click")
    ap.add_argument("--mouse", action="store_true",
                    help=argparse.SUPPRESS)      # old spelling of --mouse-mode paw
    ap.add_argument("--controller", choices=("on", "off"),
                    default=os.environ.get("BONGO_CONTROLLER") or "on",
                    help="count controller buttons, d-pad and triggers as paw taps")
    ap.add_argument("--note", action="append", default=[], help=argparse.SUPPRESS)
    ap.add_argument("--parent-pid", type=int, default=0, help="exit when this process exits")
    ap.add_argument("--test", action="store_true", help="print taps instead of sending them")
    args = ap.parse_args()
    mouse_mode = args.mouse_mode
    if args.mouse and mouse_mode == "off":
        mouse_mode = "paw"
    want_mouse = mouse_mode != "off"
    want_pads = args.controller == "on"

    running = True

    def stop(*_):
        nonlocal running
        running = False
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    link = Link(args.port, args.test)
    paws = Paws(link.send, mouse_mode)
    link.on_reset = paws.reset
    pads = Gamepads(paws, args.test)

    fds = {}            # fd -> (path, kind, virtual)
    skipped = set()     # paths already logged as ignored
    last_scan = 0.0
    warned = False

    log("keyreader started (port %d, mouse=%s, controller=%s, test=%s)"
        % (args.port, mouse_mode, args.controller, args.test))
    for note in args.note:
        log(note)

    while running:
        now = time.monotonic()

        if args.parent_pid and not os.path.exists("/proc/%d" % args.parent_pid):
            log("launcher exited, stopping")
            break

        # (re)scan for keyboards every 3 s - handles hot-plugging
        if now - last_scan > 3.0:
            last_scan = now
            wanted = find_devices(want_mouse, want_pads)
            open_paths = {v[0] for v in fds.values()}
            denied = []
            for path, (kind, name, info) in wanted.items():
                if path in open_paths:
                    continue
                if kind == "steam-pad":
                    if path not in skipped:
                        skipped.add(path)
                        log("ignoring %s (%s): Steam Input's copy of a real controller"
                            % (name, path))
                    continue
                try:
                    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                except PermissionError:
                    denied.append(name)
                    continue
                except OSError:
                    continue
                fds[fd] = (path, kind, info["virtual"])
                extra = ""
                if kind == "pad":
                    triggers = pads.add(path, fd, info)
                    if triggers:
                        extra = ", analog triggers %s" % " ".join(
                            "%d..%d" % tuple(t[1]) for t in triggers.values())
                    kind = "controller"
                log("listening to %s: %s (%s%s%s)" % (
                    kind, name, path, ", virtual" if info["virtual"] else "", extra))
            if denied and not fds and not warned:
                warned = True
                msg = ("Can't read your keyboard (permission denied). Run install.sh again to "
                       "join the 'input' group, then log out and back in.")
                log(msg)
                notify(msg)
            if not wanted and not warned:
                warned = True
                log("no keyboards found in /proc/bus/input/devices")

        link.ensure()

        if not fds:
            time.sleep(0.5)
            continue

        try:
            ready, _, _ = select.select(list(fds), [], [], 0.5)
        except (OSError, ValueError):
            ready = []

        for fd in ready:
            path, kind, virtual = fds[fd]
            try:
                data = os.read(fd, EVENT_SIZE * 64)
            except OSError as e:
                if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    continue
                log("device gone: %s" % path)
                paws.drop_device(path)
                pads.remove(path)
                os.close(fd)
                del fds[fd]
                continue
            for off in range(0, len(data) - EVENT_SIZE + 1, EVENT_SIZE):
                sec, usec, etype, code, value = struct.unpack_from(EVENT_FMT, data, off)
                t = sec + usec / 1e6          # kernel timestamp, same clock for every device
                if kind == "pad":
                    pads.handle(path, etype, code, value, t)
                    continue
                if etype != EV_KEY:
                    continue
                if kind == "mouse" and not (BTN_LEFT <= code <= BTN_TASK):
                    continue
                if value == 1:
                    if virtual and pads.is_echo(t):
                        continue              # Steam Input mirroring a pad press
                    paws.press(path, kind, code)
                elif value == 0:
                    paws.release(path, code)
                # value == 2 is auto-repeat: ignored

    # clean shutdown: let go of anything still held
    for key in list(paws.active):
        paws.release(*key)
    for fd in fds:
        os.close(fd)
    if link.sock:
        link.sock.close()
    log("keyreader stopped")


if __name__ == "__main__":
    sys.exit(main())
