#!/bin/bash
# Run as the same local Linux user who owns the schedule. No SSH root key reused.
set -euo pipefail
export LC_ALL=C
umask 077
base="$HOME/.sirus-ip-sync"
targets="$base/targets"
die() { echo "STOP: $*" >&2; exit 1; }
private_dir() {
  [[ ! -L "$1" ]] || die "symlink directory"
  mkdir -p -- "$1"
  [[ -d "$1" && -O "$1" ]] || die "directory not owned by local user"
  chmod 700 -- "$1"
}
private_file() {
  [[ -f "$1" && ! -L "$1" && -O "$1" ]] || die "missing or unsafe enrollment file"
  [[ "$(stat -c '%a' -- "$1")" == 600 ]] || die "enrollment file must have mode 600"
}
valid_host() {
  local label
  local -a labels
  [[ "$1" =~ ^[a-z0-9][a-z0-9.-]{0,252}$ && "$1" != *..* && "$1" != *. ]] || return 1
  local IFS=.
  read -ra labels <<< "$1"
  for label in "${labels[@]}"; do
    [[ "$label" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] || return 1
  done
}
target_for() {
  host="${1,,}"
  valid_host "$host" || die "invalid target hostname"
  target="$targets/$host"
}
keypair() {
  private_file "$target/id_ed25519"
  private_file "$target/id_ed25519.pub"
  local derived stored dt db st sb
  derived=$(ssh-keygen -y -P '' -f "$target/id_ed25519") || die "invalid unattended key"
  stored=$(cat -- "$target/id_ed25519.pub")
  read -r dt db _ <<< "$derived"
  read -r st sb _ <<< "$stored"
  [[ "$dt" == ssh-ed25519 && "$st" == "$dt" && -n "$db" && "$sb" == "$db" ]] || die "key pair mismatch"
}
private_dir "$base"
private_dir "$targets"
[[ ! -L "$base/lock" ]] || die "unsafe lock"
exec 9>"$base/lock"
flock -n 9 || die "another refresh or enrollment is running"
mode="${1:-help}"
case "$mode" in
key)
  [[ $# == 2 ]] || die "usage: ip-client.sh key HOST"
  target_for "$2"
  private_dir "$target"
  if [[ ! -e "$target/id_ed25519" && ! -L "$target/id_ed25519" && ! -e "$target/id_ed25519.pub" && ! -L "$target/id_ed25519.pub" ]]; then
    ssh-keygen -q -t ed25519 -N '' -C sirus-ip-sync -f "$target/id_ed25519"
    chmod 600 -- "$target/id_ed25519.pub"
  fi
  keypair
  cat -- "$target/id_ed25519.pub"
  ;;
enroll)
  [[ $# == 2 ]] || die "usage: ip-client.sh enroll HOST"
  target_for "$2"
  [[ -d "$target" && ! -L "$target" && -O "$target" ]] || die "generate target key first"
  keypair
  pin="$target/known_hosts"
  [[ ! -e "$pin" && ! -L "$pin" ]] || die "already pinned; review before key rotation"
  read -r -p 'Paste dedicated SERVER host PUBLIC key from trusted console: ' pub
  [[ "$pub" =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+(\ [a-zA-Z0-9._@-]+)?$ ]] || die "invalid host key"
  tmp=$(mktemp "$target/pin.XXXXXX")
  trap 'rm -f -- "$tmp"' EXIT
  printf '[%s]:22422 %s\n' "$host" "$pub" > "$tmp"
  ssh-keygen -l -f "$tmp" || die "invalid server host key"
  [[ ! -e "$pin" && ! -L "$pin" ]] || die "pin already exists"
  mv -- "$tmp" "$pin"
  ;;
refresh)
  [[ $# == 1 ]] || die "usage: ip-client.sh refresh"
  failed=0
  count=0
  shopt -s nullglob
  for target in "$targets"/*; do
    [[ -d "$target" && ! -L "$target" && -O "$target" ]] || { failed=1; continue; }
    host="${target##*/}"
    valid_host "$host" || { failed=1; continue; }
    pin="$target/known_hosts"
    [[ -e "$pin" || -L "$pin" ]] || continue
    count=$((count+1))
    # One broken enrollment must not prevent other enrolled targets refreshing.
    if ! ( private_file "$pin"; keypair; ssh-keygen -l -f "$pin" >/dev/null ); then
      echo "STOP $host: invalid enrollment" >&2; failed=1; continue
    fi
    if output=$(timeout --kill-after=5s 45s ssh -F /dev/null -4 -T -p 22422 -i "$target/id_ed25519" \
      -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes \
      -o PreferredAuthentications=publickey -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no \
      -o StrictHostKeyChecking=yes -o HostKeyAlgorithms=ssh-ed25519 -o UpdateHostKeys=no \
      -o UserKnownHostsFile="$pin" -o GlobalKnownHostsFile=/dev/null -o CheckHostIP=no \
      -o ConnectTimeout=8 -o ServerAliveInterval=8 -o ServerAliveCountMax=2 \
      -o ClearAllForwardings=yes -o RequestTTY=no "sirusip@$host" refresh) &&
      [[ "$output" == 'PASS SSH address current' ]]; then
      echo "PASS $host: SSH address current"
    else
      echo "STOP $host: refresh acknowledgment missing" >&2; failed=1
    fi
  done
  (( count > 0 )) || die "no enrolled targets"
  exit "$failed"
  ;;
schedule)
  [[ $# == 1 || ( $# == 2 && "$2" == --twice-daily ) ]] || die "usage: ip-client.sh schedule [--twice-daily]"
  cadence='*/5 * * * *'
  [[ "${2:-}" != --twice-daily ]] || cadence='0 0,12 * * *'
  command -v crontab >/dev/null || die "crontab unavailable"
  [[ "$base" =~ ^/[A-Za-z0-9._/-]+$ ]] || die "unsupported home path"
  shopt -s nullglob
  pins=("$targets"/*/known_hosts)
  (( ${#pins[@]} > 0 )) || die "enroll first"
  for pin in "${pins[@]}"; do
    private_file "$pin"
    target="${pin%/*}"
    keypair
    ssh-keygen -l -f "$pin" >/dev/null || die "invalid server host key"
  done
  tmp=$(mktemp -d "$base/schedule.XXXXXX")
  trap 'rm -rf -- "$tmp"' EXIT
  if ! crontab -l > "$tmp/old" 2> "$tmp/error"; then
    [[ ! -s "$tmp/old" && "$(cat "$tmp/error")" == "no crontab for $(id -un)" ]] ||
      die "cannot safely read existing crontab"
  fi
  if grep -q '# sirus-ip-sync' "$tmp/old"; then die "existing schedule; review before replacing"; fi
  installed="$base/refresh.sh"
  [[ ! -e "$installed" && ! -L "$installed" ]] || die "existing refresh script; review before replacing"
  line="$cadence /usr/bin/env PATH=/usr/bin:/bin /bin/bash $installed refresh # sirus-ip-sync"
  { cat -- "$tmp/old"; printf '\n%s\n' "$line"; } > "$tmp/new"
  install -m 700 -- "$0" "$installed"
  if ! crontab "$tmp/new"; then
    rm -f -- "$installed"
    die "schedule installation failed"
  fi
  crontab -l > "$tmp/check" || die "cannot verify installed schedule"
  grep -Fxq "$line" "$tmp/check" || die "schedule not verified"
  echo "PASS schedule installed for current local user: $cadence"
  ;;
*) echo 'Usage: bash ip-client.sh key HOST | enroll HOST | refresh | schedule [--twice-daily]'; exit 2 ;;
esac
