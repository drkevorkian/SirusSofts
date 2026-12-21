#!/bin/bash
# One-shot Gen Two Wayland diagnostic. No root, no inference, no system changes.
set -euo pipefail
umask 077
stop(){ printf 'STOP: %s\n' "$*" >&2; exit 1; }
[ "$#" -eq 0 ] || stop 'Run without arguments.'
[ "$(id -u)" -ne 0 ] || stop 'Run as your normal user, not with sudo.'
vt=$(tty) || stop 'Run from the full-screen text console.'
[[ "$vt" =~ ^/dev/tty[1-9][0-9]*$ ]] || stop 'Log out of X11 first. Run on the full-screen console, not Konsole or SSH.'
[ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] || stop 'An existing graphical session is in this shell.'
pci=0000:05:00.0
device=$(readlink -e "/dev/dri/by-path/pci-$pci-card") || stop 'The GTX 1060 DRM node is not present.'
[[ "$device" =~ ^/dev/dri/card[0-9]+$ && -c "$device" ]] || stop 'The mapped device is not a DRM card.'
sys=/sys/bus/pci/devices/$pci
[ "$(cat "$sys/vendor")" = 0x10de ] && [ "$(cat "$sys/device")" = 0x1c02 ] || stop 'PCI address no longer identifies the GTX 1060.'
driver=$(readlink "$sys/driver") || stop 'The GTX 1060 has no driver.'
[ "${driver##*/}" = nvidia ] || stop 'The GTX 1060 is not bound to NVIDIA.'
card=${device##*/}
grep -qsx connected /sys/class/drm/"$card"-*/status || stop 'No connected monitor was reported on the GTX 1060.'
command -v startplasma-wayland >/dev/null || stop 'Plasma Wayland launcher was not found.'
command -v dbus-run-session >/dev/null || stop 'dbus-run-session was not found.'
log=$(mktemp "$HOME/wayland.XXXXXX")
printf 'Wayland test on %s; KWin DRM modifiers off for this session. Log: %s\n' "$device" "$log"
printf 'GPU=%s PCI=%s VT=%s kernel=%s modifiers=off\n' "$device" "$pci" "$vt" "$(uname -r)" >"$log"
export KWIN_DRM_DEVICES="$device" KWIN_DRM_USE_MODIFIERS=0
export QT_LOGGING_RULES='kwin_*.debug=true'
dbus-run-session -- startplasma-wayland 2>&1 | tee -a "$log"
