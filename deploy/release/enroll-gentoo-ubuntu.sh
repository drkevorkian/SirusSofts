#!/usr/bin/env bash
# Run only on the production Ubuntu coordinator after local Gen Two enrollment.
set -Eeuo pipefail
fail(){ echo "FAIL: $*" >&2; exit 1; }
mode="${1:---check}"
[[ $# -le 1 && "$mode" =~ ^(--check|--plan|--enroll)$ ]] || fail 'Usage: --check|--plan|--enroll'
[[ "$mode" != --check ]] || { echo 'PASS Gentoo coordinator enrollment interface'; exit 0; }
[[ $(id -u) == 0 ]] || fail 'Ubuntu root required'
. /etc/os-release
[[ "${ID:-}" == ubuntu ]] || fail 'Ubuntu coordinator only'
id sirusweb >/dev/null || fail 'Hestia website user missing'
dir=/etc/sirus-release-enrollment
node=/home/sirusweb/web/sirussofts.com/private/sirus-cms/nodes/keys/gentoo-home.key
[[ -f "$node" && ! -L "$node" && "$(stat -c '%U:%a:%s:%h' "$node")" == sirusweb:600:32:1 ]] || fail 'Existing Gen Two identity unavailable or unsafe'
[[ ! -L "$dir" ]] || fail 'Unsafe enrollment directory'
if [[ -e "$dir" ]]; then
    [[ -d "$dir" && "$(stat -c '%U:%G:%a' "$dir")" == root:sirusweb:750 ]] || fail 'Existing enrollment directory differs'
fi
for name in gentoo-home.channel.key gentoo-home.receipt.pub; do
    [[ ! -e "$dir/$name" && ! -L "$dir/$name" ]] || fail 'Existing enrollment requires reviewed recovery'
done
if [[ "$mode" == --plan ]]; then
    echo 'PASS existing Gen Two identity and private coordinator destination.'
    echo 'Enroll only the Gen Two public receipt key. No source or service changes.'
    exit 0
fi
[[ -t 0 && -t 1 ]] || fail 'Interactive root terminal required'
read -r -p 'Paste the 64-character GEN TWO RECEIPT PUBLIC KEY: ' public
[[ "$public" =~ ^[a-f0-9]{64}$ ]] || fail 'Invalid Ed25519 public key'
read -r -p 'Type ENROLL GEN TWO RELEASE CHANNEL: ' approval
[[ "$approval" == 'ENROLL GEN TWO RELEASE CHANNEL' ]] || fail 'Declined'
install -d -m 0750 -o root -g sirusweb "$dir"
umask 077
stage="$(mktemp -d "$dir/.enrollment.XXXXXX")"
trap 'rm -f -- "$stage/channel" "$stage/public"; rmdir -- "$stage"' EXIT
runuser -u sirusweb -- python3 -B - "$node" > "$stage/channel" <<'PYTHON'
import hashlib,hmac,os,stat,sys
fd=os.open(sys.argv[1],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
with os.fdopen(fd,"rb") as stream:
    st=os.fstat(stream.fileno())
    if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.geteuid() or st.st_nlink!=1 or stat.S_IMODE(st.st_mode)!=0o600 or st.st_size!=32:
        raise SystemExit("Existing node identity unsafe")
    raw=stream.read(33)
    if len(raw)!=32:raise SystemExit("Unexpected key size")
sys.stdout.buffer.write(hmac.new(raw,b'Sirus release channel v1:gentoo-home',hashlib.sha256).digest())
PYTHON
python3 -B - "$public" > "$stage/public" <<'PYTHON'
import sys
sys.stdout.buffer.write(bytes.fromhex(sys.argv[1]))
PYTHON
for name in channel public; do
    [[ "$(stat -c %s "$stage/$name")" == 32 ]] || fail 'Invalid staged enrollment size'
    chown root:sirusweb "$stage/$name"
    chmod 0640 "$stage/$name"
done
# Publish receipt key first. Both are required for the broker to admit requests.
ln "$stage/public" "$dir/gentoo-home.receipt.pub"
ln "$stage/channel" "$dir/gentoo-home.channel.key"
echo 'PASS Gen Two receipt and scoped channel enrolled; no update was applied.'
