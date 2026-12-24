#!/usr/bin/env bash
# Run on the Ubuntu .com coordinator, after .org is staged. No secret output.
set -Eeuo pipefail
fail(){ echo "FAIL: $*" >&2; exit 1; }
mode="${1:---check}";[[ $# -le 1 && "$mode" =~ ^(--check|--plan|--enroll)$ ]] || fail 'Usage: --check|--plan|--enroll'
[[ "$mode" != --check ]] || { echo 'PASS independent .org enrollment interface'; exit 0; }
[[ $(id -u) == 0 ]] || fail 'Coordinator root required'
. /etc/os-release;[[ "$ID" == ubuntu ]] || fail 'Ubuntu coordinator only'
id sirusweb >/dev/null || fail 'No Hestia website account'
dir=/etc/sirus-release-enrollment
[[ ! -L "$dir" ]] || fail 'Unsafe enrollment directory'
if [[ -e "$dir" ]]; then [[ -d "$dir" && "$(stat -c '%U:%G:%a' "$dir")" == root:sirusweb:750 ]] || fail 'Existing enrollment differs'; fi
for f in ubuntu-org.channel.key ubuntu-org.receipt.pub; do [[ ! -e "$dir/$f" && ! -L "$dir/$f" ]] || fail 'Existing enrollment requires review'; done
if [[ "$mode" == --plan ]]; then echo 'PASS independent honeypot enrollment destination';exit 0;fi
[[ -t 0 && -t 1 ]] || fail 'Interactive root approval required'
read -r -p 'HONEYPOT RECEIPT PUBLIC KEY: ' public
[[ "$public" =~ ^[a-f0-9]{64}$ ]] || fail 'Invalid receipt public key'
read -rs -p 'Same scoped honeypot channel secret: ' key;echo
[[ "$key" =~ ^[a-f0-9]{64}$ ]] || fail 'Invalid channel secret'
read -r -p 'Type ENROLL HONEYPOT SECURITY CHANNEL: ' ok
[[ "$ok" == 'ENROLL HONEYPOT SECURITY CHANNEL' ]] || fail 'Declined'
install -d -m 0750 -o root -g sirusweb "$dir";umask 077
tmp="$(mktemp -d "$dir/.org-key.XXXXXX")"
trap 'rm -f -- "$tmp/channel" "$tmp/public";rmdir -- "$tmp"' EXIT
printf '%s' "$key" | python3 -B -c 'import sys;sys.stdout.buffer.write(bytes.fromhex(sys.stdin.read()))' > "$tmp/channel"
unset key
printf '%s' "$public" | python3 -B -c 'import sys;sys.stdout.buffer.write(bytes.fromhex(sys.stdin.read()))' > "$tmp/public"
for n in channel public; do [[ "$(stat -c %s "$tmp/$n")" == 32 ]] || fail 'Invalid staged key size';chown root:sirusweb "$tmp/$n";chmod 0640 "$tmp/$n";done
ln "$tmp/public" "$dir/ubuntu-org.receipt.pub"
ln "$tmp/channel" "$dir/ubuntu-org.channel.key"
echo 'PASS separate honeypot package channel enrolled; no update applied.'
