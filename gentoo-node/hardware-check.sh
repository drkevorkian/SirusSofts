#!/usr/bin/env bash
# Read-only Gentoo hardware/freeze diagnostic. No services or settings changed.
set -u
umask 077
export LC_ALL=C
seconds="${1:-60}"
if [[ "$seconds" == --help || "$seconds" == -h ]]; then
  echo "Usage: sudo bash gentoo-node/hardware-check.sh [monitor-seconds (0-3600)]"
  echo "Default 60 seconds; 0 takes a snapshot without monitoring."
  exit 0
fi
if [[ $# -gt 1 || ! "$seconds" =~ ^[0-9]{1,4}$ ]] || (( 10#$seconds > 3600 )); then
  echo "Invalid duration; use 0-3600 seconds." >&2
  exit 2
fi
seconds=$((10#$seconds))
[[ $EUID == 0 ]] || { echo "Run with sudo." >&2; exit 1; }
[[ -f /etc/gentoo-release ]] || { echo "Gentoo only." >&2; exit 1; }
for cmd in dmesg timeout grep tee mktemp; do
  command -v "$cmd" >/dev/null || { echo "Missing $cmd" >&2; exit 1; }
done
report=$(mktemp "/var/tmp/sirus-hardware-$(date +%Y%m%d-%H%M%S)-XXXXXXXX.log") || exit 1
work=$(mktemp -d) || exit 1
trap 'rm -rf -- "$work"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
exec > >(tee "$report") 2>&1
section(){ printf '\n=== %s ===\n' "$*"; }
run(){
  if command -v "$1" >/dev/null; then
    timeout 20s "$@" || echo "NOTE: $1 returned $? (or timed out)"
  else
    echo "NOTE: $1 unavailable"
  fi
}
errors='mce:|machine check|\[Hardware Error\]|EDAC.*(error|CE|UE)|AER:|PCIe Bus Error|ring.*timeout|GPU reset|amdgpu.*(fault|timeout|error|reset)|soft lockup|hard lockup|watchdog.*(lockup|timeout)|oom-kill|Out of memory|kernel panic|BUG:'
section "Boot and platform"
date -Is
uname -sr
run uptime
run who -b
run last -x -n 12
run lscpu -e=CPU,CORE,SOCKET,NODE,ONLINE
run free -h
section "BIOS and memory (SMBIOS reported; not live voltage)"
if command -v dmidecode >/dev/null; then
  timeout 20s dmidecode -t bios -t memory 2>&1 |
    grep -E '^[[:space:]]*(Vendor:|Version:|Release Date:|Size:|Locator:|Type:|Speed:|Configured Memory Speed:|Configured Voltage:|Minimum Voltage:|Maximum Voltage:)' ||
    echo "No matching SMBIOS fields"
else
  echo "dmidecode unavailable"
fi
section "PCI topology and GPU power states"
run lspci -tv
for dev in /sys/bus/pci/devices/*; do
  [[ -r "$dev/class" ]] || continue
  read -r class < "$dev/class"
  [[ $class == 0x03* ]] || continue
  printf '%s\n' "${dev##*/}"
  for field in vendor device current_link_speed current_link_width power/control power/runtime_status; do
    if [[ -r "$dev/$field" ]]; then
      printf '  %s: ' "$field"
      timeout 2s cat "$dev/$field" || true
    fi
  done
done
section "Temperatures and power"
run sensors
section "SirusSofts service status"
for svc in sirus-ai-input sirus-ai-amd sirus-ai-amd2 sirus-pdf-ingest sirus-gentoo-node sirus-gentoo-dashboard sirus-ai-input-tunnel sirus-ai-output-tunnel sirus-gentoo-tunnel; do
  run rc-service "$svc" status
done
section "Inference CPU affinity"
if command -v pgrep >/dev/null && command -v taskset >/dev/null; then
  for pid in $(pgrep -x llama-server || true); do
    run taskset -pc "$pid"
  done
fi
section "Current boot kernel hardware errors"
if dmesg --ctime > "$work/dmesg" 2>"$work/dmesg.err"; then
  grep -Ei "$errors" "$work/dmesg" | tail -n 120 || true
  printf 'Current boot hardware-error records (matching lines, not unique incidents): '
  grep -Eic "$errors" "$work/dmesg" || true
  printf 'Current boot corrected-error announcements: '
  grep -Eic 'Corrected error, no action required' "$work/dmesg" || true
else
  cat "$work/dmesg.err"
fi
section "Persistent syslog hardware errors (may include previous boots)"
if [[ -r /var/log/messages ]]; then
  grep -Ei "$errors" /var/log/messages | tail -n 100 || true
else
  echo "/var/log/messages unavailable"
fi
section "Previous crash records"
if [[ -d /sys/fs/pstore ]]; then
  ls -l /sys/fs/pstore
fi
section "Decode previously observed AMD SMCA bank 27 signature"
if command -v rasdaemon >/dev/null; then
  run rasdaemon -p --smca --status 0xd82000000002080b --ipid 0x0001002e00000500 --family 25 --model 33 --bank 27
else
  echo "rasdaemon unavailable; no packages installed automatically"
fi
section "Live kernel error monitor (${seconds}s)"
if (( seconds > 0 )); then
  echo "Monitoring NEW messages only. No output until an error appears."
  timeout "${seconds}s" dmesg --follow-new --ctime 2>"$work/live.err" |
    grep --line-buffered -Ei "$errors" | tee "$work/live"
  monitor_status=${PIPESTATUS[0]}
  if (( monitor_status == 124 )); then
    if [[ -s "$work/live" ]]; then
      echo "RESULT: Hardware/kernel error messages observed during monitor."
    else
      echo "RESULT: No matching NEW messages during monitor (not proof of stability)."
    fi
    printf 'New corrected-error announcements: '
    grep -Eic 'Corrected error, no action required' "$work/live" || true
  else
    echo "RESULT: Monitor ended early (exit $monitor_status); absence of errors is inconclusive."
  fi
  [[ ! -s "$work/live.err" ]] || cat "$work/live.err"
else
  echo "Skipped by request."
fi
section "Final temperatures"
run sensors
printf '\nReport: %s\n' "$report"
echo "No settings or services changed. Review report before sharing."
