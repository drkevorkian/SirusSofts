#!/bin/bash
# Run as the same local Linux user who owns the schedule. No SSH root key reused.
set -euo pipefail
umask 077
base="$HOME/.sirus-ip-sync"
mkdir -p "$base"
chmod 700 "$base"
mode="${1:-help}"
case "$mode" in
key)
  host="${2:?Usage: bash ip-client.sh key host}"
  [[ "$host" =~ ^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$ ]] || exit 2
  key="$base/$host"
  if [[ ! -f "$key" ]]; then
    ssh-keygen -q -t ed25519 -N '' -C sirus-ip-sync -f "$key"
  fi
  cat "$key.pub"
  ;;
enroll)
  host="${2:?Usage: bash ip-client.sh enroll host}"
  [[ "$host" =~ ^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$ ]] || exit 2
  [[ -f "$base/$host" ]] || { echo 'STOP: generate key first'; exit 1; }
  read -r -p 'Paste dedicated SERVER host PUBLIC key from trusted console: ' pub
  [[ "$pub" =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+(\ [a-zA-Z0-9._@-]+)?$ ]] || exit 2
  if [[ -e "$base/$host.known" ]]; then echo 'STOP: already pinned; review manually'; exit 1; fi
  (set -o noclobber; printf '[%s]:22422 %s\n' "$host" "$pub" > "$base/$host.known")
  ssh-keygen -l -f "$base/$host.known"
  ;;
refresh)
  failed=0
  shopt -s nullglob
  for pin in "$base"/*.known; do
    host="${pin##*/}"; host="${host%.known}"
    [[ "$host" =~ ^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$ ]] || { failed=1; continue; }
    ssh -F /dev/null -4 -T -p 22422 -i "$base/$host" -o IdentitiesOnly=yes \
      -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$pin" \
      -o GlobalKnownHostsFile=/dev/null -o ConnectTimeout=8 -o ServerAliveInterval=8 \
      -o ServerAliveCountMax=2 -o ClearAllForwardings=yes -o RequestTTY=no \
      "sirusip@$host" refresh || failed=1
  done
  exit "$failed"
  ;;
schedule)
  # Original midnight/noon requirement plus an optional faster recovery cadence.
  [[ -n "$(find "$base" -maxdepth 1 -type f -name '*.known' -print -quit)" ]] || { echo 'STOP: enroll first'; exit 1; }
  command -v crontab >/dev/null || { echo 'STOP: crontab unavailable'; exit 1; }
  read -r -p 'Refresh every 5 minutes instead of just midnight/noon? [y/N] ' answer
  cadence='0 0,12 * * *'
  [[ "$answer" == y || "$answer" == Y ]] && cadence='*/5 * * * *'
  target="$base/refresh.sh"
  [[ "$base" =~ ^/[A-Za-z0-9._/-]+$ ]] || { echo "STOP: unsupported home path"; exit 1; }
  install -m 700 "$0" "$target"
  prior=$(crontab -l 2>/dev/null || true)
  [[ "$prior" != *'# sirus-ip-sync'* ]] || { echo 'STOP: existing schedule; review manually'; exit 1; }
  { printf '%s\n' "$prior"; printf '%s /bin/bash %s refresh # sirus-ip-sync\n' "$cadence" "$target"; } | crontab -
  echo 'PASS schedule installed for current local user.'
  ;;
*) echo 'Usage: bash ip-client.sh key HOST | enroll HOST | refresh | schedule'; exit 2 ;;
esac
