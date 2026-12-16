#!/usr/bin/env bash
# Bongo Cat on Linux - installer. Also use it to update: your config.env is kept.
# Run it from the downloaded folder:   bash install.sh
set -uo pipefail

SRC="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
DEST="$HOME/.local/share/bongo-bridge"
NEED_RELOGIN=0

step() { printf '\n\033[1;36m[%s] %s\033[0m\n' "$1" "$2"; }
ok()   { printf '   \033[1;32mOK\033[0m  %s\n' "$*"; }
warn() { printf '   \033[1;33m!!\033[0m  %s\n' "$*"; }
die()  { printf '\n\033[1;31mERROR:\033[0m %s\n' "$*"; exit 1; }
ask()  { local a; read -rp "   $1 [Y/n] " a; [[ ! "$a" =~ ^[Nn] ]]; }

[ "$(id -u)" -eq 0 ] && die "Run this as your normal user, not with sudo. It will ask for your password when needed."

# ---------------------------------------------------------------------------
step 1/4 "Copying the bridge to $DEST"
for f in bongo-launch.sh keyreader.py mousecatcher.py keep-cat-on-top.py prelaunch.py bongo-diagnose.py keybridge.c config.env uninstall.sh build-helper.sh README.md; do
    [ -f "$SRC/$f" ] || die "Missing $f. Download the whole repository and run install.sh from inside that folder."
done
[ -f "$SRC/keybridge.exe" ] || die "Missing keybridge.exe. Build it first with:  bash build-helper.sh"
mkdir -p "$DEST"
install -m 755 "$SRC/bongo-launch.sh" "$SRC/keyreader.py" "$SRC/mousecatcher.py" \
        "$SRC/keep-cat-on-top.py" "$SRC/prelaunch.py" "$SRC/bongo-diagnose.py" \
        "$SRC/uninstall.sh" "$SRC/build-helper.sh" "$DEST/"
install -m 644 "$SRC/keybridge.exe" "$SRC/keybridge.c" "$SRC/README.md" "$DEST/"
if [ -f "$DEST/config.env" ]; then
    ok "kept your existing config.env"
    # One-time updates for settings files older than format 3. Done once only,
    # so a choice you make afterwards is never overwritten again.
    if ! grep -qE '^CONFIG_VERSION=([3-9]|[1-9][0-9]+)$' "$DEST/config.env"; then
        # "real" clicks were the default until Nov 2026, but Bongo Cat then also
        # presses its own buttons (opening chests) - switch to paw taps.
        if grep -q '^MOUSE_CLICKS=\(real\|1\)$' "$DEST/config.env"; then
            sed -i 's/^MOUSE_CLICKS=\(real\|1\)$/MOUSE_CLICKS=paw/' "$DEST/config.env"
            ok "mouse clicks now count as paw taps (replayed real clicks kept opening chests)"
        elif grep -q '^MOUSE_CLICKS=0$' "$DEST/config.env"; then
            sed -i 's/^MOUSE_CLICKS=0$/MOUSE_CLICKS=paw/' "$DEST/config.env"
            ok "mouse clicks switched on as paw taps"
        elif ! grep -q '^MOUSE_CLICKS=' "$DEST/config.env"; then
            printf '\n# What your mouse clicks in other apps do: paw / real / off\nMOUSE_CLICKS=paw\n' \
                >> "$DEST/config.env"
        fi
        printf '\n# Settings format version; install.sh uses it to update old settings once.\nCONFIG_VERSION=3\n' \
            >> "$DEST/config.env"
    fi
    if ! grep -q '^CONTROLLER=' "$DEST/config.env"; then
        cat >> "$DEST/config.env" <<'CFG'

# Controllers: buttons, d-pad and triggers tap the paws, also while a game
# uses Steam Input (Bongo Cat's own controller support misses those).
#   auto = on, unless Bongo Cat's own Controller Support is switched on (default)
#   on   = always count the controller here
#   off  = never
CONTROLLER=auto
CFG
        ok "added CONTROLLER=auto (controllers now count, even with Steam Input)"
    fi
    if ! grep -q '^HIDE_CONTROLLERS=' "$DEST/config.env"; then
        cat >> "$DEST/config.env" <<'CFG'

# Hide controllers from Bongo Cat itself. It froze (no animation, menu dead)
# whenever a controller disappeared, e.g. every time you closed a game that
# uses Steam Input. The bridge above still counts your controller.
#   auto = hide them, unless Bongo Cat's own Controller Support is on (default)
#   off  = let Bongo Cat see controllers
HIDE_CONTROLLERS=auto
CFG
        ok "added HIDE_CONTROLLERS=auto (stops Bongo Cat freezing when you close a game)"
    fi
    if ! grep -q '^TRANSPARENCY_FIX=' "$DEST/config.env"; then
        cat >> "$DEST/config.env" <<'CFG'

# Bongo Cat's Transparency Fix (the F3 setting). Pressing Stop in Steam counts
# as a crash, and the game then switches the fix off on its next start.
#   on   = switch it back on before every start (default, recommended)
#   keep = only stop the game from resetting it; your own F3 choice stays
#   off  = leave the game's settings completely alone
TRANSPARENCY_FIX=on
CFG
        ok "added TRANSPARENCY_FIX=on (fixes the black box after the Nov 2026 update)"
    fi
    if ! grep -q '^CLICK_MODE=' "$DEST/config.env"; then
        cat >> "$DEST/config.env" <<'CFG'

# How the cat becomes clickable on Wayland (needs Bongo Cat's Transparency Fix, F3):
#   always = the cat can always be clicked, the see-through area passes clicks on (default)
#   hover  = like on Windows: only while the mouse is over it. Respects Gaming Mode,
#            but doesn't work during Bongo Cat's first-time setup
#   off    = don't help
CLICK_MODE=always
CFG
        ok "added the new CLICK_MODE setting to your config.env"
    fi
else
    install -m 644 "$SRC/config.env" "$DEST/"
fi
ok "files installed"
if command -v python3 >/dev/null 2>&1; then
    ok "python3 found"
else
    warn "python3 not found - install it with your package manager, or the typing bridge won't run"
fi

# ---------------------------------------------------------------------------
step 2/4 "Keyboard access for the typing bridge ('input' group)"
if id -nG | grep -qw input; then
    ok "you're already in the 'input' group"
elif id -nG "$USER" | grep -qw input; then
    ok "you were added to 'input' already"
    warn "it only takes effect after you log out and back in (or reboot)"
    NEED_RELOGIN=1
else
    echo "   The bridge reads your keyboard directly, which needs the 'input' group."
    echo "   Note: any program running as you can then read keystrokes too."
    if ask "Add $USER to the 'input' group now? (asks for your password)"; then
        # Fedora Atomic distros (Bazzite, Bluefin, Silverblue...) keep system
        # groups in /usr/lib/group; copy the entry to /etc/group first or
        # usermod can't find it. Other distros already have it in /etc/group.
        if ! grep -q '^input:' /etc/group; then
            if grep -q '^input:' /usr/lib/group 2>/dev/null; then
                grep -E '^input:' /usr/lib/group | sudo tee -a /etc/group >/dev/null \
                    || die "Couldn't update /etc/group"
            else
                die "No 'input' group found on this system."
            fi
        fi
        sudo usermod -aG input "$USER" \
            || die "usermod failed. On a Steam Deck, set a password first with:  passwd"
        ok "added - log out and back in (or reboot) before playing"
        NEED_RELOGIN=1
    else
        warn "skipped - the cat will only react while its own window is focused"
    fi
fi

# ---------------------------------------------------------------------------
step 3/4 "Checking which Steam you use"
FLATPAK_STEAM="$HOME/.var/app/com.valvesoftware.Steam"
if [ -d "$HOME/.steam/steam/steamapps" ] || [ -d "$HOME/.local/share/Steam/steamapps" ]; then
    ok "normal (non-Flatpak) Steam"
elif [ -d "$FLATPAK_STEAM" ] && command -v flatpak >/dev/null 2>&1; then
    warn "Flatpak Steam found. It can't see $DEST unless you allow it (Flatpak support is untested)."
    if ask "Allow Flatpak Steam to use the bridge folder?"; then
        flatpak override --user --filesystem="$DEST" com.valvesoftware.Steam \
            && ok "done - restart Steam before launching Bongo Cat" \
            || warn "flatpak override failed"
    fi
else
    warn "couldn't find your Steam folder - start Steam once if you haven't yet"
fi

# ---------------------------------------------------------------------------
step 4/4 "Your Steam launch options"
launcher="$DEST/bongo-launch.sh"
[[ "$launcher" == *" "* ]] && launcher="\"$launcher\""
line="$launcher %command%"
echo
echo "   Paste this into Bongo Cat > Properties > General > Launch Options"
echo "   (replace anything that's already there):"
echo
printf '      \033[1m%s\033[0m\n' "$line"
echo
if command -v wl-copy >/dev/null 2>&1 && printf '%s' "$line" | wl-copy 2>/dev/null; then
    ok "also copied to your clipboard"
elif command -v xclip >/dev/null 2>&1 && printf '%s' "$line" | xclip -selection clipboard 2>/dev/null; then
    ok "also copied to your clipboard"
fi
printf '%s\n' "$line" > "$DEST/LAUNCH-OPTIONS.txt"
ok "saved to $DEST/LAUNCH-OPTIONS.txt in case you lose it"

echo
echo "   What's left:"
n=1
if [ "$NEED_RELOGIN" = 1 ]; then
    echo "   $n. Log out and back in (or reboot)."; n=$((n+1))
fi
echo "   $n. Bongo Cat > Properties > Compatibility > force Proton Experimental."; n=$((n+1))
echo "   $n. Paste the launch options above (skip if they're already set)."; n=$((n+1))
echo "   $n. Launch Bongo Cat and press F3 as soon as the cat appears (see README.md)."
echo
echo "   On KDE, if the cat keeps hiding behind other windows:"
echo "     python3 $DEST/keep-cat-on-top.py"
echo
