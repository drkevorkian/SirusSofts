#!/bin/bash
# Read-only local graphics report; run as the logged-in Plasma user.
set -uo pipefail
export LC_ALL=C
shopt -s nullglob
section(){ printf '\n=== %s ===\n' "$1"; }
have(){ command -v "$1" >/dev/null 2>&1; }
run(){ timeout -k 2s 6s "$@" </dev/null 2>/dev/null; }
bounded(){ cut -c1-220 | head -30; }
[ "$(id -u)" -ne 0 ] || { echo 'STOP: run inside your desktop as the normal user, not sudo.'; exit 2; }
have timeout || { echo 'STOP: timeout not available; no probes started.'; exit 2; }

section "Active session"
printf 'Kernel: %s\nSession type: %s\n' "$(uname -r)" "${XDG_SESSION_TYPE:-unreported}"
[ -n "${DISPLAY:-}" ] && echo 'X display available' || echo 'No X display in this shell'
[ -n "${WAYLAND_DISPLAY:-}" ] && echo 'Wayland socket set' || echo 'No Wayland socket in this shell'
for var in KWIN_DRM_DEVICES __GLX_VENDOR_LIBRARY_NAME DRI_PRIME GBM_BACKEND LIBGL_ALWAYS_SOFTWARE; do
    [[ -v $var ]] && printf '%s=%s\n' "$var" "${!var}" | bounded
done
ps -eo pid,ppid,tty,comm | awk 'NR==1 || $4 ~ /^(X|Xorg|Xwayland|sddm[^ ]*|kwin_x11|kwin_wayland|plasmashell)$/' | bounded

section "Kernel driver and NVIDIA runtime"
if have lspci; then
    run lspci -nnk | grep -EA4 'VGA compatible|3D controller|Display controller' | bounded || :
fi
if have nvidia-smi; then
    run nvidia-smi --query-gpu=pci.bus_id,name,driver_version,display_active --format=csv,noheader | bounded ||
        echo 'nvidia-smi returned an error or timed out'
else
    echo 'nvidia-smi unavailable'
fi
for name in modeset fbdev; do
    file=/sys/module/nvidia_drm/parameters/$name
    if [[ ! -e "$file" ]]; then value=absent
    elif [[ ! -r "$file" ]]; then value='not readable as this user'
    else read -r value <"$file" || value='read failed'
    fi
    printf 'nvidia_drm %s: %s\n' "$name" "$value"
done

section "PCI-to-DRM mapping and outputs"
for d in /sys/class/drm/card[0-9]*; do
    card=${d##*/}
    [[ "$card" =~ ^card[0-9]+$ && -e "$d/device" ]] || continue
    pci=$(readlink -f "$d/device") || continue
    drv=$(readlink "$d/device/driver") || drv=unknown
    printf '%s %s %s\n' "$card" "${pci##*/}" "${drv##*/}"
    for p in "$d"-*/status; do
        [ -r "$p" ] || continue
        read -r state <"$p" || continue
        conn=${p%/status}; printf '  %s %s\n' "${conn##*/}" "$state"
    done
done

section "Actual OpenGL renderer used by an X client"
if [[ "${DISPLAY:-}" =~ ^:[0-9]+(\.[0-9]+)?$ ]] && have glxinfo; then
    out=$(run glxinfo -B) || out=
    printf '%s\n' "$out" | grep -Ei 'direct rendering:|Accelerated:|OpenGL (vendor|renderer|core profile version|version) string' | bounded || echo 'No GLX renderer reported.'
    renderer=$(printf '%s\n' "$out" | grep -i -m1 '^OpenGL renderer string:' || :)
    case "${renderer,,}" in
      *llvmpipe*|*softpipe*|*swrast*) echo 'Finding: this X client uses software drawing.';;
      *nvidia*) echo 'Finding: this X client uses NVIDIA OpenGL.';;
      *radeon*|*amd*) echo 'Finding: this X client uses AMD OpenGL.';;
      *) echo 'Finding: client renderer not classified.';;
    esac
else
    echo 'No native local X display or glxinfo unavailable; nothing installed.'
fi

section "KWin compositor (separate from GLX client)"
qdbus=
for command in qdbus6 qdbus-qt6 /usr/lib64/qt6/bin/qdbus qdbus; do
    if have "$command"; then qdbus=$command; break; fi
done
addr=${DBUS_SESSION_BUS_ADDRESS:-}
if [ -z "$addr" ] && [ -S "/run/user/$(id -u)/bus" ]; then
    addr="unix:path=/run/user/$(id -u)/bus"
fi
info=
if [[ "$addr" == unix:* && "$addr" != *';'* ]]; then
    if [ -n "$qdbus" ]; then
        info=$(DBUS_SESSION_BUS_ADDRESS="$addr" run "$qdbus" org.kde.KWin /KWin org.kde.KWin.supportInformation) || info=
    fi
    if [ -z "$info" ] && have gdbus; then
        info=$(run gdbus call --address "$addr" --dest org.kde.KWin --object-path /KWin \
            --method org.kde.KWin.supportInformation | sed 's/\\n/\n/g') || info=
    fi
fi
if [ -n "$info" ]; then
    printf '%s\n' "$info" | grep -Ei '^[[:space:]]*(KWin version|Operation Mode|Compositing is|Compositing Type|OpenGL (vendor|renderer|version) string|Driver|GPU class|Kernel version)' |
      bounded || echo 'KWin returned no renderer fields.'
else
    echo 'No local KWin renderer reply. Checking only device/library evidence from the existing process.'
fi
for pid in $(pgrep -u "$(id -u)" -x 'kwin_x11|kwin_wayland' | head -4); do
    [[ "$pid" =~ ^[0-9]+$ ]] || continue
    printf 'KWin PID %s open DRM/NVIDIA device nodes (not renderer proof):\n' "$pid"
    for fd in /proc/"$pid"/fd/*; do
        node=$(readlink "$fd" 2>/dev/null) || continue
        case "$node" in
           /dev/dri/card[0-9]*|/dev/dri/renderD[0-9]*|/dev/nvidia[0-9]*)
              name=${node##*/}; pci=$(readlink -f "/sys/class/drm/$name/device" 2>/dev/null || :)
              printf '  %s %s\n' "$node" "${pci##*/}";;
        esac
    done | sort -u | bounded
    if [ -r "/proc/$pid/maps" ]; then
        grep -Eo '(libnvidia-glcore|libEGL_nvidia|libGLX_nvidia|libEGL_mesa|radeonsi_dri|swrast_dri|libgallium)[A-Za-z0-9_.-]*' \
            "/proc/$pid/maps" 2>/dev/null | sort -u | bounded || :
    fi
done
if [[ "${DISPLAY:-}" =~ ^:[0-9]+(\.[0-9]+)?$ ]] && have xrandr; then
    run xrandr --listproviders | bounded || :
fi

section "Installed graphics packages"
for p in /var/db/pkg/kde-plasma/kwin* /var/db/pkg/x11-drivers/nvidia-drivers-* \
         /var/db/pkg/media-libs/mesa-* /var/db/pkg/gui-libs/egl-gbm-* /var/db/pkg/gui-libs/egl-wayland-*; do
    [ -d "$p" ] && printf '%s\n' "${p#/var/db/pkg/}"
done

section "Explicit display overrides; no authentication arguments printed"
grep -HnEi '^[[:space:]]*(DisplayServer|ServerArguments)[[:space:]]*=.*(-config|x11|wayland)' \
    /etc/sddm.conf /etc/sddm.conf.d/*.conf 2>/dev/null |
    sed -E 's/(ServerArguments[[:space:]]*=[^[:cntrl:]]* -config [^[:space:]]+).*/\1/; s/(-auth)[[:space:]]+[^[:space:]]+/\1 [omitted]/g' | bounded || :
grep -HnE '(^|[[:space:]])(export[[:space:]]+)?KWIN_DRM_DEVICES[[:space:]]*=' \
    "$HOME"/.config/plasma-workspace/env/*.sh /etc/xdg/plasma-workspace/env/*.sh \
    /etc/environment /etc/environment.d/*.conf 2>/dev/null | bounded || :

section "Relevant X logs (timestamps identify old logs)"
for log in "$HOME"/.local/share/xorg/Xorg.0.log /var/log/Xorg.0.log; do
    [ -r "$log" ] || continue
    stat -c '%n | modified %y' "$log"
    grep -E 'NVIDIA\(0\):.*(NVIDIA GPU|PCI:|connected|Setting mode|Validated MetaModes)|LoadModule: "(nvidia|modesetting|amdgpu)"|glamor|using drv|PrimaryGPU|Output .* connected|NVIDIA GLX Module|no screens found' "$log" |
        tail -22 | bounded || :
done
printf '\nDONE: read-only report; no driver, service, session or inference changes.\n'
