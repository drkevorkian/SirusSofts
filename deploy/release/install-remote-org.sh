#!/usr/bin/env bash
# New, independent Ubuntu honeypot package-only controller, not Sirus/Sentinel.
set -Eeuo pipefail
fail(){ echo "FAIL: $*" >&2; exit 1; }
mode="${1:---check}"
[[ $# -le 1 && "$mode" =~ ^(--check|--plan|--stage|--enable)$ ]] || fail 'Usage: --check|--plan|--stage|--enable'
here="$(cd "$(dirname "$0")" && pwd)"
python3 -B "$here/remote_bridge.py" --check
python3 -B "$here/remote_runner.py" --check
[[ "$mode" != --check ]] || exit 0
[[ $(id -u) == 0 && "$(hostname)" == sirus-honeypot-01 ]] || fail 'Exact .org honeypot root required'
. /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 26.04 && "$VERSION_CODENAME" == resolute ]] || fail 'Unexpected native distribution'
for bin in /usr/bin/python3 /usr/bin/openssl /usr/bin/systemctl /usr/bin/git /usr/sbin/sshd /usr/sbin/nginx; do [[ -x "$bin" ]] || fail "Missing $bin"; done
/usr/bin/python3 -B -c 'import apt,apt_pkg' || fail 'python-apt unavailable'
base=/opt/sirus-release
conf=/etc/sirus-remote-release
state=/var/lib/sirus-remote-release
for d in "$base" "$conf" "$state"; do [[ ! -L "$d" ]] || fail "Unsafe target: $d"; done
if [[ "$mode" == --plan ]]; then
    PYTHONPATH="$here" python3 -B - <<'PY'
import org_native as o
rows=o.plan(o.new_cache(),"resolute")
if not o.healthy():raise SystemExit("STOP existing SSH/Nginx/dpkg health not verified")
for n,old,new in rows:print(n,old,"->",new)
print("PASS exact isolated security-only resolver preview; no package changes.")
PY
    echo 'No Docker, kernel, source files, firewall, SSH configuration or reboot changes.'
    echo 'Package scripts may restart affected services; automatic package rollback is not promised.'
    exit 0
fi
[[ -t 0 && -t 1 ]] || fail 'Interactive root approval required'
if [[ "$mode" == --enable ]]; then
    [[ -f "$conf/org-policy.json" && ! -L "$conf/org-policy.json" ]] || fail 'Local policy missing'
    read -r -p 'Type ENABLE HONEYPOT SECURITY UPDATE CHANNEL: ' ok
    [[ "$ok" == 'ENABLE HONEYPOT SECURITY UPDATE CHANNEL' ]] || fail 'Declined'
    systemctl daemon-reload
    systemctl enable --now sirus-org-release-runner.service sirus-org-release-bridge.service
    systemctl is-active --quiet sirus-org-release-runner.service
    systemctl is-active --quiet sirus-org-release-bridge.service
    echo 'PASS isolated package control enabled; no update requested.'
    exit 0
fi
# A root-owned exact clean reviewed Git checkout is required. No blind pull.
repo="$(cd "$here/../.." && pwd)"
commit="$(git -C "$repo" rev-parse HEAD)"
[[ "$commit" =~ ^[a-f0-9]{40}$ && -z "$(git -C "$repo" status --porcelain --untracked-files=no)" ]] || fail 'Reviewed clean source required'
printf 'Agent commit: %s\n' "$commit"
for d in "$base" "$conf" "$state"; do [[ ! -e "$d" && ! -L "$d" ]] || fail "Existing enrollment requires review: $d"; done
for svc in sirus-org-release-runner.service sirus-org-release-bridge.service; do [[ ! -e "/etc/systemd/system/$svc" && ! -L "/etc/systemd/system/$svc" ]] || fail "Existing service: $svc"; done
! id sirusbridge >/dev/null 2>&1 || fail 'Existing bridge account requires review'
echo 'This locally enables only exact trusted Ubuntu security-package plans. No automatic package rollback; maintain provider console/recovery access.'
read -r -p 'Type STAGE HONEYPOT SECURITY UPDATES: ' ok
[[ "$ok" == 'STAGE HONEYPOT SECURITY UPDATES' ]] || fail 'Declined'
echo 'Enter a locally generated 64-hex scoped channel secret; do not send it in chat.'
read -rs -p 'Channel secret: ' key; echo
[[ "$key" =~ ^[a-f0-9]{64}$ ]] || fail 'Invalid channel secret'
umask 077
useradd --system --user-group --home-dir /nonexistent --shell /usr/sbin/nologin sirusbridge
install -d -m 0755 -o root -g root "$base" "$conf" "$state"
install -d -m 0700 -o sirusbridge -g sirusbridge "$state/inbox"
install -d -m 0750 -o root -g sirusbridge "$state/outbox"
install -d -m 0700 -o root -g root "$state/state"
for f in remote_bridge.py remote_runner.py remote_protocol.py org_native.py gentoo_native.py source_authority.py source_executor.py source_bundles.py site_transaction.py; do install -m 0644 -o root -g root "$here/$f" "$base/$f"; done
printf '{"host":"ubuntu-org"}\n' > "$conf/host.json";chmod 0644 "$conf/host.json"
printf '%s' "$key" | python3 -B -c 'import sys;sys.stdout.buffer.write(bytes.fromhex(sys.stdin.read()))' > "$conf/channel.key"
unset key
chown sirusbridge:sirusbridge "$conf/channel.key";chmod 0600 "$conf/channel.key"
printf '{"host":"ubuntu-org","hostname":"sirus-honeypot-01","codename":"resolute","commit":"%s","security_updates":true,"accept_no_automatic_rollback":true}\n' "$commit" > "$conf/org-policy.json"
chmod 0600 "$conf/org-policy.json"
openssl genpkey -algorithm ED25519 -out "$conf/receipt.pem";chmod 0600 "$conf/receipt.pem"
openssl pkey -in "$conf/receipt.pem" -pubout -outform DER -out "$conf/receipt.der"
python3 - "$conf/receipt.der" <<'PY'
import sys
from pathlib import Path
b=Path(sys.argv[1]).read_bytes()
if len(b)!=44 or b[:12]!=bytes.fromhex("302a300506032b6570032100"):raise SystemExit("unexpected public key")
print("HONEYPOT RECEIPT PUBLIC KEY:",b[12:].hex())
PY
for svc in sirus-org-release-runner.service sirus-org-release-bridge.service; do install -m 0644 -o root -g root "$here/systemd/$svc" "/etc/systemd/system/$svc"; done
echo 'PASS staged honeypot controller; no services started or packages updated.'
