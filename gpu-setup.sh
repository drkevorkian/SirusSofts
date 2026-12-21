#!/bin/bash
# Gen Two: supported driver packages, Wayland readiness, and optional local smoke test.
set -euo pipefail
export LC_ALL=C
die(){ printf 'STOP: %s\n' "$*" >&2; exit 1; }
need(){ command -v "$1" >/dev/null || die "Missing tool: $1"; }
driver=x11-drivers/nvidia-drivers-580.196.07
stage=${1:-plan}
[ "$#" -le 1 ] || [ "$stage" = amd-test ] || die 'Expected one stage.'
case "$stage" in
  plan|drivers|verify|amd-test) ;;
  *) die 'Use: bash gpu-setup.sh plan|drivers|verify|amd-test [llama-cli model.gguf]';;
esac
running=$(uname -r)
[ -r /etc/gentoo-release ] || die 'This workflow is for Gentoo.'
case "$running" in *-gentoo-dist-hardened) ;; *) die "Unexpected running kernel: $running";; esac
check_source(){
    local release build
    [ -r /usr/src/linux/include/config/kernel.release ] || die 'Selected kernel build tree is unavailable.'
    read -r release < /usr/src/linux/include/config/kernel.release
    [ "$release" = "$running" ] || die "Selected source $release differs from running $running."
    build=$(readlink -e "/lib/modules/$running/build") || die 'Running kernel build link is unavailable.'
    [ "$(readlink -e /usr/src/linux)" = "$build" ] || die 'Selected source is not the running kernel build tree.'
}
check_module(){
    need modinfo
    local vm ver flags
    vm=$(modinfo -k "$running" -F vermagic nvidia) || die 'NVIDIA module not found for the running kernel.'
    [ "${vm%% *}" = "$running" ] || die 'NVIDIA module vermagic does not match the running kernel.'
    ver=$(modinfo -k "$running" -F version nvidia) || die 'Cannot read the module version.'
    [ "$ver" = "${driver##*drivers-}" ] || die "Unexpected NVIDIA module version: $ver"
    read -r flags < "/var/db/pkg/$driver/USE" || die 'Installed NVIDIA package metadata unavailable.'
    case " $flags " in *' kernel-open '*) die 'Open NVIDIA kernel modules do not support this GPU.';; esac
    printf 'PASS: NVIDIA %s module matches %s\n' "$ver" "$running"
}
case "$stage" in
plan|drivers)
    [ "$#" -le 1 ] || die 'Unexpected arguments.'
    check_source
    need portageq; need emerge
    mesa=$(portageq best_version / media-libs/mesa)
    [[ "$mesa" =~ ^media-libs/mesa-[0-9][0-9A-Za-z._-]*$ ]] || die 'No exact installed Mesa version found.'
    atoms=("=$driver" "=$mesa")
    if [ -r "/var/db/pkg/$driver/USE" ] && (check_module >/dev/null 2>&1); then atoms=("=$mesa"); fi
    preview=$(emerge --color=n --pretend --verbose --oneshot "${atoms[@]}") || die 'Portage preview failed; no install.'
    printf '%s\n' "$preview"
    if [ "${#atoms[@]}" -gt 1 ]; then
        line=$(printf '%s\n' "$preview" | grep -F "$driver" | tail -1)
        [[ "$line" =~ [[:space:]\"'(']-kernel-open[[:space:]\"')'] ]] || die 'Preview did not confirm proprietary kernel modules.'
        [[ "$line" =~ [[:space:]\"'(']modules[[:space:]\"')'] ]] || die 'Preview did not confirm module build.'
    fi
    if [ "$stage" = plan ]; then
        printf '\nPREVIEW ONLY: no driver, kernel or display changes. Run the drivers stage when ready.\n'
        exit 0
    fi
    [ "$(id -u)" -eq 0 ] || die 'Run the drivers stage with sudo.'
    printf '\nReview Portage’s prompt. Mesa is reinstalled in place; amdgpu stays loaded.\n'
    emerge --ask --verbose --oneshot "${atoms[@]}"
    check_module
    printf 'No reboot or service restart performed. Review Gentoo package messages before rebooting.\n'
    ;;
verify)
    [ "$#" -eq 1 ] || die 'Unexpected arguments.'
    check_module
    need lspci
    info=$(lspci -nnk -d 10de:1c02)
    grep -q 'Kernel driver in use: nvidia$' <<< "$info" || die 'The GTX 1060 has not bound to NVIDIA yet. Keep the X11 fallback.'
    modeset=/sys/module/nvidia_drm/parameters/modeset
    [ -e "$modeset" ] || die 'NVIDIA DRM module or its modeset parameter is not present.'
    [ -r "$modeset" ] || die 'NVIDIA DRM modeset is unreadable as this user. Check with: sudo cat /sys/module/nvidia_drm/parameters/modeset'
    read -r mode < "$modeset" || die 'Could not read NVIDIA DRM modeset.'
    [ "$mode" = Y ] || die 'NVIDIA DRM modeset is not enabled; do not retry Wayland yet.'
    need nvidia-smi
    nvidia-smi --query-gpu=name,driver_version --format=csv,noheader
    printf 'Current session: %s. Wayland can be tested separately at login; X11 remains available.\n' "${XDG_SESSION_TYPE:-unknown}"
    ;;
amd-test)
    [ "$#" -eq 3 ] || die 'Use: bash gpu-setup.sh amd-test /path/to/llama-cli /path/to/local.gguf'
    [ "$(id -u)" -ne 0 ] || die 'Run the test as your normal user.'
    cli=$2; model=$3
    [[ "$cli" = /* && "${cli##*/}" = llama-cli && -f "$cli" && -x "$cli" ]] || die 'Give the absolute path to your existing llama-cli.'
    [[ "$model" = /* && "$model" = *.gguf && -f "$model" && -r "$model" ]] || die 'Give the absolute path to a readable local GGUF.'
    [ "$(stat -Lc %s "$model")" -le 8589934592 ] || die 'Use a smaller local model (8 GiB file maximum).'
    need timeout; need pgrep; need lspci
    lspci -nnk -d 1002:67df | grep -q 'Kernel driver in use: amdgpu$' || die 'The AMD Polaris device is not bound to amdgpu.'
    if pgrep -x llama-server >/dev/null || pgrep -x llama-cli >/dev/null; then
        die 'A local llama process is already running. This script will not stop it.'
    fi
    devices=$(timeout -k 3s 15s "$cli" --list-devices 2>&1) || die 'llama-cli could not enumerate devices.'
    mapfile -t matches < <(printf '%s\n' "$devices" |
      sed -nE '/(RX[[:space:]]*(4[789]0|5[789]0)([^[:digit:]]|$)|POLARIS10|Ellesmere)/I s/^[[:space:]]*(Vulkan[0-9]+):.*/\1/p' | sort -u)
    [ "${#matches[@]}" -eq 1 ] || die 'No unique AMD Polaris Vulkan device; refusing CPU or NVIDIA fallback.'
    device=${matches[0]}
    printf 'Selected %s. Four GPU layers, four new tokens, 512 context, 60-second limit. This can still expose the known reboot fault.\n' "$device"
    read -r -p 'Type AMD to run the local GPU test: ' answer
    [ "$answer" = AMD ] || die 'Test not started.'
    log=$(mktemp)
    trap 'rm -f -- "$log"' EXIT
    timeout -k 5s 60s "$cli" --device "$device" --split-mode none -m "$model" \
      -ngl 4 -c 512 -n 4 -t 2 --no-conversation -p 'Reply with OK.' 2>&1 | tee "$log"
    grep -Eq 'offloaded [1-9][0-9]*/[0-9]+ layers to GPU' "$log" || die 'The command did not verify GPU offload.'
    printf 'PASS: one small AMD-only inference completed with reported GPU offload; sustained stability not tested.\n'
    ;;
esac
