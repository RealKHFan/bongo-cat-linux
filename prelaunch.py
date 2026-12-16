#!/usr/bin/env python3
"""
prelaunch.py - runs before every Bongo Cat start (bongo-launch.sh calls it).

Why: since the November 2026 update, Bongo Cat checks at startup whether the
previous session quit cleanly, and if not, it switches its Transparency Fix
off. On Linux the game is closed with Steam's "Stop" button, which always
counts as an unclean quit - so every start came up with a black box, an
invisible cat, or a cat that can't be clicked.

What it does: in Bongo Cat's saved settings (the Wine registry file user.reg
in its Proton prefix) it marks the last session as cleanly closed and, unless
you turned that off in config.env, switches the Transparency Fix back on.
Nothing else in the file is touched. It only runs while the prefix is idle.

It also hides controllers from Bongo Cat (HIDE_CONTROLLERS in config.env).
Bongo Cat froze whenever a controller disappeared, which happens every time
you close a game that uses Steam Input: Steam removes that game's virtual
controller. Bongo Cat's own controller support is off by default and the
bridge reads controllers on the Linux side, so Bongo Cat doesn't need to see
them. This sets three switches of Wine's controller driver in the prefix's
system.reg; your keyboard and mouse are not affected. Skipped while Bongo
Cat's own Controller Support is on.

    python3 prelaunch.py                    # normal use (prefix from Steam's env)
    python3 prelaunch.py --prefix PATH      # point it at a prefix by hand
    python3 prelaunch.py --dry-run          # show what would change
    python3 prelaunch.py --hide-controllers off   # undo the controller hiding
"""
import argparse
import glob
import os
import re
import sys
import time



def log(msg):
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


def unity_name(key):
    """Unity stores PlayerPrefs as '<key>_h<djb2-xor hash of key>'."""
    h = 5381
    for c in key.encode():
        h = ((h * 33) ^ c) & 0xFFFFFFFF
    return "%s_h%d" % (key, h)


SESSION_OPEN = unity_name("WINDOW_SESSION_OPEN")      # 1 while the game runs
TRANSPARENCY_FIX = unity_name("Transparency Fix")     # the F3 setting


def wineserver_running(pfx):
    """True if a wineserver still has this prefix open. Editing user.reg then
    would be pointless: the server writes its own copy back when it exits.

    Wine versions keep their lock files in different places, so instead we look
    for a running wineserver process that holds the prefix directory open."""
    target = os.path.realpath(pfx)
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/%s/comm" % pid) as f:
                if not f.read().startswith("wineserver"):
                    continue
            for fd in os.listdir("/proc/%s/fd" % pid):
                try:
                    if os.path.realpath(os.readlink("/proc/%s/fd/%s" % (pid, fd))) == target:
                        return True
                except OSError:
                    continue
        except OSError:
            continue                       # process ended, or not ours to inspect
    return False


def set_dword(lines, start, end, name, value):
    """Set "name"=dword:value inside lines[start:end]. Returns (lines, changed, old)."""
    want = '"%s"=dword:%08x' % (name, value)
    pattern = re.compile(r'^"%s"=' % re.escape(name))
    for i in range(start, end):
        if pattern.match(lines[i]):
            old = lines[i]
            if old == want:
                return lines, False, old
            lines[i] = want
            return lines, True, old
    # not there yet: add it after the header line and its #time line
    pos = start
    while pos < end and lines[pos].startswith("#"):
        pos += 1
    lines.insert(pos, want)
    return lines, True, None


# Bongo Cat's own "Controller Support" switch. Its Player.log says it plainly
# on every start ("SDL enabled: False"), so that is checked first. Without a log,
# fall back to the saved settings: the switch's exact name isn't documented, so
# an on/off value counts if its name mentions one of these words and none of
# the ones that mark a different setting (a "tutorial seen" flag, say).
CONTROLLER_WORDS = ("sdl", "controller", "gamepad", "joystick")
NOT_THE_SWITCH = ("seen", "shown", "tutorial", "hint", "popup", "notif", "prompt",
                  "deadzone", "sensitiv", "vibrat", "rumble", "layout", "icon")


def controller_from_log(pfx):
    locallow = os.path.join(pfx, "drive_c", "users", "steamuser", "AppData", "LocalLow")
    logs = glob.glob(os.path.join(locallow, "*", "*", "Player.log"))
    logs.sort(key=lambda p: ("bongo" not in p.lower(), -os.path.getmtime(p)))
    for path in logs:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                found = re.findall(r"SDL enabled:\s*(True|False)", f.read(), re.I)
        except OSError:
            continue
        if found:
            return "on" if found[-1].lower() == "true" else "off"
    return None


def controller_from_registry(reg):
    try:
        with open(reg, "r", encoding="latin-1", newline="") as f:
            text = f.read()
    except OSError:
        return None
    found = None
    inside = False
    for line in text.splitlines():
        if line.startswith("["):
            inside = line.lower().split("]")[0].endswith("\\\\bongocat")
            continue
        m = re.match(r'^"(.+?)_h\d+"=dword:([0-9a-fA-F]{8})$', line) if inside else None
        if not m:
            continue
        name = m.group(1).lower()
        if not any(w in name for w in CONTROLLER_WORDS) or any(w in name for w in NOT_THE_SWITCH):
            continue
        value = int(m.group(2), 16)
        if value in (0, 1):
            found = "on" if value or found == "on" else "off"
    return found


def controller_support(pfx):
    """'on', 'off' or 'unknown': Bongo Cat's own controller support. Read-only."""
    return (controller_from_log(pfx)
            or controller_from_registry(os.path.join(pfx, "user.reg"))
            or "unknown")


# Wine's controller driver (winebus) finds controllers three ways; all three
# off means Bongo Cat sees none. Its virtual keyboard and mouse are created
# regardless of these switches.
WINEBUS_SECTION = "system\\\\currentcontrolset\\\\services\\\\winebus"
HIDE_VALUES = (("Enable SDL", 0), ("DisableHidraw", 1), ("DisableInput", 1))
HIDE_MARKER = "BongoBridgeHidesControllers"   # so "off" only undoes our own change


def read_reg(path):
    # latin-1 maps every byte 1:1, so the file is written back byte-for-byte
    with open(path, "r", encoding="latin-1", newline="") as f:
        text = f.read()
    nl = "\r\n" if "\r\n" in text else "\n"
    return text, nl, text.split(nl)


def write_reg(path, text, nl, lines):
    backup = path + ".before-bongo-bridge"
    if not os.path.exists(backup):           # one-time safety copy of the original
        with open(backup, "w", encoding="latin-1", newline="") as f:
            f.write(text)
    tmp = path + ".bongo-tmp"
    with open(tmp, "w", encoding="latin-1", newline="") as f:
        f.write(nl.join(lines))
    os.chmod(tmp, os.stat(path).st_mode & 0o7777)
    os.replace(tmp, path)


def section_bounds(lines, is_header):
    """(start, end) of the first section whose header matches, or None.
    end stops before the blank line that separates sections."""
    for start, l in enumerate(lines):
        if l.startswith("[") and is_header(l[1:].split("]")[0].lower()):
            break
    else:
        return None
    end = start + 1
    while end < len(lines) and not lines[end].startswith("["):
        end += 1
    while end > start + 1 and lines[end - 1] == "":
        end -= 1
    return start, end


def fix_user_reg(reg, transparency_fix):
    """Bongo Cat's own settings. Returns (changes, write) or None."""
    if transparency_fix == "off":
        return None
    if not os.path.isfile(reg):
        log("no user.reg yet (first start in a fresh prefix) - nothing to do")
        return None
    text, nl, lines = read_reg(reg)
    bounds = section_bounds(lines, lambda name: name.endswith("\\\\bongocat"))
    if bounds is None:
        log("Bongo Cat hasn't saved settings yet - nothing to do")
        return None
    start, end = bounds

    changes = []
    lines, changed, old = set_dword(lines, start + 1, end, SESSION_OPEN, 0)
    if changed:
        changes.append("marked last session as closed cleanly (was %s)" % (old.split("=")[-1] if old else "unset"))
        end += 0 if old else 1
    if transparency_fix == "on":
        lines, changed, old = set_dword(lines, start + 1, end, TRANSPARENCY_FIX, 1)
        if changed:
            changes.append("Transparency Fix switched on (was %s)" % (old.split("=")[-1] if old else "unset"))
    if not changes:
        log("settings already fine - nothing to change")
        return None
    return changes, lambda: write_reg(reg, text, nl, lines)


def fix_system_reg(pfx, hide):
    """Hide controllers from Bongo Cat, or undo that. Returns (changes, write) or None."""
    reg = os.path.join(pfx, "system.reg")
    if not os.path.isfile(reg):
        return None
    text, nl, lines = read_reg(reg)
    bounds = section_bounds(lines, lambda name: name == WINEBUS_SECTION)

    if not hide:
        if bounds is None:
            return None
        start, end = bounds
        ours = [n for n, _ in HIDE_VALUES] + [HIDE_MARKER]
        if not any(lines[i].startswith('"%s"=' % HIDE_MARKER) for i in range(start + 1, end)):
            return None                      # never hidden by us: leave it alone
        keep = [l for l in lines[start + 1:end]
                if not any(l.startswith('"%s"=' % n) for n in ours)]
        lines[start + 1:end] = keep
        return (["controllers visible to Bongo Cat again"],
                lambda: write_reg(reg, text, nl, lines))

    if bounds is None:                       # Wine creates this key; just in case it's missing
        now = int(time.time())
        if lines and lines[-1] == "":
            lines.pop()
        lines += ["", "[System\\\\CurrentControlSet\\\\Services\\\\winebus] %d" % now,
                  "#time=%x" % ((now + 11644473600) * 10000000), ""]
        bounds = section_bounds(lines, lambda name: name == WINEBUS_SECTION)
    start, end = bounds
    changed_any = False
    for name, value in HIDE_VALUES + ((HIDE_MARKER, 1),):
        lines, changed, old = set_dword(lines, start + 1, end, name, value)
        changed_any |= changed
        end += 0 if old else 1
    if not changed_any:
        return None
    return (["controllers hidden from Bongo Cat (it froze when a game's controller disappeared)"],
            lambda: write_reg(reg, text, nl, lines))


def main():
    ap = argparse.ArgumentParser(description="Keep Bongo Cat's Transparency Fix on across Steam's Stop.")
    ap.add_argument("--prefix", help="the Proton prefix (default: $STEAM_COMPAT_DATA_PATH/pfx)")
    ap.add_argument("--transparency-fix", choices=("on", "keep", "off"),
                    default=os.environ.get("BONGO_TRANSPARENCY_FIX") or "on",
                    help="on = switch it on every start (default); keep = only stop the reset; "
                         "off = leave Bongo Cat's settings alone")
    ap.add_argument("--hide-controllers", choices=("auto", "off"),
                    default=os.environ.get("BONGO_HIDE_CONTROLLERS") or "auto",
                    help="auto = hide controllers from Bongo Cat unless its own Controller "
                         "Support is on (default); off = undo that")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--query-controller", action="store_true",
                    help="only print on/off/unknown: is Bongo Cat's own Controller Support on?")
    args = ap.parse_args()

    pfx = args.prefix
    if not pfx:
        compat = os.environ.get("STEAM_COMPAT_DATA_PATH")
        if not compat:
            if args.query_controller:
                print("unknown")
                return 0
            log("STEAM_COMPAT_DATA_PATH not set - not started from Steam? nothing done")
            return 0
        pfx = os.path.join(compat, "pfx")
    reg = os.path.join(pfx, "user.reg")
    if args.query_controller:
        print(controller_support(pfx))
        return 0
    if not os.path.isdir(pfx):
        log("no prefix yet (first start) - nothing to do")
        return 0

    for _ in range(30):                     # wait up to 15 s for a closing session
        if not wineserver_running(pfx):
            break
        time.sleep(0.5)
    else:
        log("Wine is still running in this prefix - skipped (settings would be overwritten)")
        return 0

    own = controller_support(pfx)
    hide = args.hide_controllers == "auto" and own != "on"
    if args.hide_controllers == "auto" and own == "on":
        log("Bongo Cat's own Controller Support is on - controllers stay visible to it")

    for result in (fix_user_reg(reg, args.transparency_fix), fix_system_reg(pfx, hide)):
        if result is None:
            continue
        changes, write = result
        if args.dry_run:
            for c in changes:
                log("would do: " + c)
            continue
        write()
        for c in changes:
            log(c)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:                   # never block the game from starting
        log("prelaunch failed, game starts anyway: %s: %s" % (type(e).__name__, e))
        sys.exit(0)
