#!/usr/bin/env bash
# One-time local release enrollment. Does not update Jarvis or start workers.
set -Eeuo pipefail
fail(){ echo "FAIL: $*" >&2; exit 1; }
mode="${1:---check}"
[[ $# -le 1 && "$mode" =~ ^(--check|--plan|--install|--enable)$ ]] || fail 'Usage: --check|--plan|--install|--enable'
here="$(cd "$(dirname "$0")" && pwd)"
python3 -B "$here/remote_bridge.py" --check
python3 -B "$here/remote_runner.py" --check
python3 -B "$here/source_authority.py" --check
[[ "$mode" != --check ]] || exit 0
[[ $(id -u) == 0 && -f /etc/gentoo-release ]] || fail 'Gen Two root required'
for cmd in rc-service rc-update runuser openssl useradd install; do command -v "$cmd" >/dev/null || fail "Missing $cmd"; done
base=/opt/sirus-release
conf=/etc/sirus-remote-release
state=/var/lib/sirus-remote-release
auth=/var/lib/sirus-release-authority
for d in "$base" "$conf" "$state" "$auth"; do [[ ! -L "$d" ]] || fail "Unsafe destination: $d"; done
# Read actual launcher rather than assuming a legacy installed runtime path.
PYTHONPATH="$here" python3 -B - <<'PY'
from gentoo_native import runtime_root,DB
from source_executor import ALLOWED
from pathlib import Path
print("PASS actual input source root:",runtime_root())
print("PASS expected data path:",DB)
for name,(path,restart,health) in ALLOWED["gentoo-home"].items():
    p=Path(path)
    if not p.is_file() or p.is_symlink():raise SystemExit("STOP missing node component: "+name)
PY
if [[ "$mode" == --plan ]]; then
    echo 'PASS read-only plan. Separate source authority, delivery bridge and root executor.'
    echo 'No inference, source, model, database, SSH or tunnel changes during enrollment.'
    echo 'Install stages service files; enable only after coordinator enrollment and permission.'
    exit 0
fi
[[ -t 0 && -t 1 ]] || fail 'Interactive root approval required'
if [[ "$mode" == --enable ]]; then
    read -r -p 'Type ENABLE GEN TWO REMOTE RELEASES: ' approval
    [[ "$approval" == 'ENABLE GEN TWO REMOTE RELEASES' ]] || fail 'Declined'
    for svc in sirus-release-authority sirus-remote-release-bridge sirus-remote-release-runner; do
        [[ -f "/etc/init.d/$svc" && ! -L "/etc/init.d/$svc" ]] || fail "Missing $svc"
        rc-update add "$svc" default
        rc-service "$svc" start
        rc-service "$svc" status
    done
    echo 'PASS release transport services enabled; no source installation requested.'
    exit 0
fi
read -r -p 'Type INSTALL GEN TWO RELEASE CONTROLLER: ' approval
[[ "$approval" == 'INSTALL GEN TWO RELEASE CONTROLLER' ]] || fail 'Declined'
# First-install-only. Partial setup is a visible recovery gate, not auto-adoption.
for d in "$base" "$conf" "$state" "$auth"; do
    [[ ! -e "$d" && ! -L "$d" ]] || fail "Existing enrollment requires reviewed migration: $d"
done
for svc in sirus-release-authority sirus-remote-release-bridge sirus-remote-release-runner; do
    [[ ! -e "/etc/init.d/$svc" && ! -L "/etc/init.d/$svc" ]] || fail "Existing service: $svc"
done
for account in sirusrelease sirusbridge; do
    ! id "$account" >/dev/null 2>&1 || fail "Existing $account requires reviewed migration"
done
useradd --system --user-group --home-dir /nonexistent --shell /sbin/nologin sirusrelease
useradd --system --user-group --home-dir /nonexistent --shell /sbin/nologin sirusbridge
install -d -m 0755 -o root -g root "$base" "$conf" "$state"
install -d -m 0700 -o sirusrelease -g sirusrelease "$auth"
install -d -m 0700 -o sirusbridge -g sirusbridge "$state/inbox"
install -d -m 0750 -o root -g sirusbridge "$state/outbox"
install -d -m 0700 -o root -g root "$state/state" /var/lib/sirussofts /var/lib/sirussofts/source-releases
for file in remote_bridge.py remote_runner.py remote_protocol.py gentoo_native.py org_native.py source_authority.py source_executor.py source_bundles.py site_transaction.py; do
    install -m 0644 -o root -g root "$here/$file" "$base/$file"
done
printf '%s\n' '{"host":"gentoo-home"}' > "$conf/host.json";chmod 0644 "$conf/host.json"
# Derive a scoped channel secret from the existing authorized node identity.
# Secret bytes are written only to a local private file, never printed.
umask 077
runuser -u sirusnode -- python3 -B - > "$conf/channel.key" <<'PY'
import hashlib,hmac,json,os,stat,sys
from pathlib import Path
p=Path('/etc/sirus-gentoo-node/config.json')
d=json.loads(p.read_text())
if d.get('node_id')!='gentoo-home' or d.get('coordinator_url')!='https://sirussofts.com/node-heartbeat.php':
    raise SystemExit('Existing Gen Two coordinator identity differs')
key=Path(d['key_file'])
if not key.is_absolute() or not key.is_relative_to('/etc/sirus-gentoo-node') or key.resolve()!=key:
    raise SystemExit('Unexpected node key path')
s=key.lstat()
if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.geteuid() or s.st_nlink!=1 or s.st_mode&0o077 or s.st_size!=32:
    raise SystemExit('Unsafe existing node key')
sys.stdout.buffer.write(hmac.new(key.read_bytes(),b'Sirus release channel v1:gentoo-home',hashlib.sha256).digest())
PY
chown sirusbridge:sirusbridge "$conf/channel.key";chmod 0600 "$conf/channel.key"
openssl genpkey -algorithm ED25519 -out "$conf/receipt.pem"
chmod 0600 "$conf/receipt.pem"
openssl pkey -in "$conf/receipt.pem" -pubout -outform DER -out "$conf/receipt.der"
python3 - "$conf/receipt.der" "$conf/receipt.pub" <<'PY'
import sys
from pathlib import Path
raw=Path(sys.argv[1]).read_bytes()
prefix=bytes.fromhex("302a300506032b6570032100")
if len(raw)!=len(prefix)+32 or not raw.startswith(prefix):raise SystemExit('unexpected Ed25519 public key format')
Path(sys.argv[2]).write_bytes(raw[len(prefix):])
print("GEN TWO RECEIPT PUBLIC KEY:",raw[len(prefix):].hex())
PY
chmod 0644 "$conf/receipt.pub"
for svc in sirus-release-authority sirus-remote-release-bridge sirus-remote-release-runner; do
    install -m 0755 -o root -g root "$here/openrc/$svc" "/etc/init.d/$svc"
done
echo 'PASS staged Gen Two release controller; no services started or workload changed.'
echo 'Enroll the public receipt key on Ubuntu, then use --enable.'
