#!/bin/bash
# Local display diagnostics only. No writes, package operations, or service changes.
export LC_ALL=C
section(){ printf '\n=== %s ===\n' "$1"; }
section "GPU drivers"
lspci -nnk 2>/dev/null | grep -EA4 'VGA compatible|3D controller|Display controller' || :
section "Display processes and virtual terminals"
ps -eo pid,ppid,tty,comm | awk 'NR==1 || $4 ~ /^(X|Xorg|Xwayland|sddm[^ ]*|kwin_wayland|weston)$/'
section "Active X options (auth arguments omitted)"
for pid in $(ps -C X,Xorg -o pid=); do
    [ -r "/proc/$pid/cmdline" ] || continue
    tr '\000' '\n' < "/proc/$pid/cmdline" |
      awk '/^-config$/{if(getline) print "X configuration: " $0;next} /^vt[0-9]+$/{print "X virtual terminal: " $0}'
done
section "SDDM and X configuration selectors"
grep -HnEi '^[[:space:]]*(ServerArguments|DisplayServer)[[:space:]]*=' \
  /etc/sddm.conf /etc/sddm.conf.d/*.conf /usr/lib/sddm/sddm.conf.d/*.conf 2>/dev/null |
  sed -E 's/[[:cntrl:]]/?/g' | head -20
grep -HniE '^[[:space:]]*(Driver|BusID|Option[[:space:]]+"PrimaryGPU")' \
  /etc/X11/xorg.conf /etc/X11/sirus-r9-sddm.conf /etc/X11/xorg.conf.d/*.conf 2>/dev/null |
  sed -E 's/[[:cntrl:]]/?/g' | head -20
section "DRM cards and physical outputs"
for card in /sys/class/drm/card[0-9]*; do
    [ -e "$card/device" ] || continue
    name=${card##*/}
    case "$name" in *-*) continue;; esac
    dev=$(readlink -f "$card/device") || continue
    driver=$(readlink "$card/device/driver" 2>/dev/null) || driver=unknown
    printf '%s PCI=%s driver=%s\n' "$name" "${dev##*/}" "${driver##*/}"
    for f in "$card"-*/status; do
        [ -r "$f" ] || continue
        connector=${f%/status}
        read -r state < "$f" || continue
        printf '  %s %s\n' "${connector##*/}" "$state"
    done
done
section "Xorg relevant log tail"
for log in /var/log/Xorg.0.log /var/lib/sddm/.local/share/xorg/Xorg.0.log; do
    [ -r "$log" ] || continue
    stat -c '%n modified %y' "$log"
    grep -E '(\(EE\)|Output .* connected|PrimaryGPU|Using config file)' "$log" |
      grep -vF 'warning, (EE) error' | tail -15
done
printf '\nDONE: read-only display diagnostics\n'
