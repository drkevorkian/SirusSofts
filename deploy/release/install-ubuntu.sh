#!/usr/bin/env bash
# Install a root-owned, allowlisted release controller. Does not deploy any code.
set -Eeuo pipefail
fail(){ echo "FAIL: $*" >&2; exit 1; }
mode="${1:---check}"
if [[ "$mode" == --complete ]]; then
    [[ $# == 2 && "$2" =~ ^[0-9a-f]{40}$ ]] || fail 'Usage: --complete EXACT_COMMIT'
    commit="$2"
    [[ "$(git -C "$(dirname "$0")" rev-parse HEAD)" == "$commit" ]] || fail 'Checkout revision differs'
else
    [[ $# -le 1 && ( "$mode" == --check || "$mode" == --plan || "$mode" == --install ) ]] ||
        fail 'Usage: deploy/release/install-ubuntu.sh --check|--plan|--install|--complete EXACT_COMMIT'
fi
here="$(cd "$(dirname "$0")" && pwd)"
python3 "$here/source_executor.py" --check
python3 "$here/ubuntu_controller.py" --check
python3 "$here/source_authority.py" --check
python3 "$here/source_health.py" --check
python3 "$here/bootstrap-website.py" --check
python3 - "$here/source_executor.py" "$here/ubuntu_controller.py" "$here/source_authority.py" "$here/source_bundles.py" "$here/site_transaction.py" "$here/website_adapter.py" "$here/website_native.py" "$here/cms_session_store.py" "$here/source_health.py" "$here/db_queue.py" "$here/remote_protocol.py" "$here/release_inventory.py" "$here/ubuntu_release_inventory.py" "$here/owner_release_intent.py" "$here/ubuntu_owner_bridge.py" "$here/release_mailbox_client.py" <<'PY'
import ast,sys
for name in sys.argv[1:]:
    ast.parse(open(name,encoding='utf8').read())
print("PASS release controller and executor syntax")
PY
if [[ "$mode" == --check ]]; then exit 0; fi
[[ $(id -u) == 0 ]] || fail 'Interactive Ubuntu root required'
. /etc/os-release
[[ "${ID:-}" == ubuntu ]] || fail 'Ubuntu only'
id sirusweb >/dev/null || fail 'Hestia website user missing'
# Refuse to upgrade the controller until the independently enrolled, dedicated
# application-session store is proven. Never change a shared PHP pool here.
python3 - "$here" <<'CMS_SESSION_SCOPE'
import pwd,sys
sys.path.insert(0,sys.argv[1])
from cms_session_store import require_scope
web=pwd.getpwnam("sirusweb")
require_scope(web.pw_uid,web.pw_gid)
print("PASS independently qualified CMS session pool")
CMS_SESSION_SCOPE
db=/home/sirusweb/web/sirussofts.com/private/sirus-cms/data/cms.sqlite3
nodes=/home/sirusweb/web/sirussofts.com/private/sirus-cms/nodes
[[ -f "$db" && ! -L "$db" && -d "$nodes" && ! -L "$nodes" ]] ||
    fail 'Existing CMS database/nodes directory not available'
runuser -u sirusweb -- python3 - "$db" <<'PY'
import sqlite3,sys
with sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True) as db:
    for table in ("cms_source_release_plans","cms_source_deploy_requests"):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                          (table,)).fetchone():
            raise SystemExit("FAIL: CMS Release Planner schema is not deployed: "+table)
    pending=db.execute("""SELECT count(*) FROM cms_source_deploy_requests
                          WHERE host='ubuntu-primary' AND state IN ('queued','running','interrupted')""").fetchone()[0]
    if pending:
        raise SystemExit("FAIL: existing queued deployments require review before enabling")
print("PASS CMS deployment queue schema and no unattended pending operations")
PY
target=/usr/local/libexec/sirus-release
unit=/etc/systemd/system/sirus-release-controller.service
[[ ! -L "$target" && ! -L "$unit" ]] || fail 'Unsafe target or service symlink'
if [[ -f "$unit" ]] && ! cmp -s "$unit" "$here/sirus-release-controller.service"; then
    fail 'Installed systemd unit differs from reviewed template'
fi
for script in source_executor.py ubuntu_controller.py db_queue.py source_authority.py source_bundles.py site_transaction.py website_adapter.py website_native.py cms_session_store.py source_health.py bootstrap-website.py remote_protocol.py release_inventory.py ubuntu_release_inventory.py owner_release_intent.py ubuntu_owner_bridge.py release_mailbox_client.py; do
    if [[ -e "$target/$script" || -L "$target/$script" ]]; then
        [[ -f "$target/$script" && ! -L "$target/$script" &&
           "$(stat -c %U:%G "$target/$script")" == root:root ]] ||
            fail "Existing executable ownership/link differs: $script"
    fi
done
# Dedicated, unprivileged source authority can resume a partial first install
# only when all existing account/unit/directory identities match our contract.
authunit=/etc/systemd/system/sirus-release-authority.service
authtimer=/etc/systemd/system/sirus-release-authority.timer
healthunit=/etc/systemd/system/sirus-release-health.service
mailunit=/etc/systemd/system/sirus-owner-release-mailbox.service
authdir=/var/lib/sirus-release-authority
for file in "$authunit" "$authtimer" "$healthunit" "$mailunit"; do
    [[ ! -L "$file" ]] || fail "Unsafe authority unit: $file"
done
for pair in "$authunit:sirus-release-authority.service" "$authtimer:sirus-release-authority.timer" "$healthunit:sirus-release-health.service" "$mailunit:sirus-owner-release-mailbox.service"; do
    file="${pair%%:*}"; template="${pair#*:}"
    if [[ -e "$file" ]]; then
        [[ -f "$file" && "$(stat -c %U:%G "$file")" == root:root ]] &&
            cmp -s "$file" "$here/$template" ||
            fail "Existing authority unit differs: $file"
    fi
done
if id sirusrelease >/dev/null 2>&1; then
    getent passwd sirusrelease | grep -Eq '^[^:]+:[^:]*:[0-9]+:[0-9]+:[^:]*:/nonexistent:/usr/sbin/nologin$' ||
        fail 'Existing release authority account differs'
    [[ "$(id -Gn sirusrelease)" == sirusrelease ]] ||
        fail 'Existing release authority account has other groups'
    passwd -S sirusrelease | grep -Eq '^sirusrelease (L|NP) ' ||
        fail 'Existing authority account must have no usable password'
fi
if [[ -e "$authdir" || -L "$authdir" ]]; then
    [[ -d "$authdir" && ! -L "$authdir" &&
       "$(stat -c '%U:%G:%a' "$authdir")" == sirusrelease:sirusrelease:700 ]] ||
        fail 'Existing authority directory differs'
fi
for binary in /usr/bin/php8.3 /usr/bin/node /bin/bash /usr/bin/systemctl; do
    [[ -x "$binary" ]] || fail "Required website syntax checker or service tool unavailable: $binary"
done
for dir in /home/sirusweb/web/sirussofts.com/public_html /opt/sirus-ai-dual/ubuntu/web; do
    [[ -d "$dir" && ! -L "$dir" ]] || fail "Installed website group unavailable: $dir"
done
if [[ "$mode" == --plan ]]; then
    echo 'Reviewed Ubuntu root controller will only run fixed-source releases.'
    echo "Controller installation: $target"
    echo "Systemd unit: $unit"
    echo 'Backups: /var/lib/sirussofts/source-releases (0700 root)'
    echo 'No Hestia, nginx, package manager or SSH settings change during bootstrap.'
    echo 'Later approved CMS releases run site-owner migration with private snapshot; AI frontend needs no inference restart.'
    echo 'Independent release authority uses a dedicated non-web account and fixed GitHub main.'
    echo 'No staged release will be applied by the installer itself.'
    echo 'CMS SQLite queue writes run only as the existing unprivileged sirusweb account.'
    exit 0
fi
[[ -t 0 && -t 1 ]] || fail 'Interactive terminal required'
read -r -p 'Type ENABLE CONTROLLED SOURCE DEPLOYS: ' approved
[[ "$approved" == 'ENABLE CONTROLLED SOURCE DEPLOYS' ]] ||
    fail 'Operator did not approve installation'
install -d -m 0755 -o root -g root /usr/local/libexec
install -d -m 0755 -o root -g root "$target"
install -d -m 0700 -o root -g root /var/lib/sirussofts
install -d -m 0700 -o root -g root /var/lib/sirussofts/source-releases
for script in source_executor.py ubuntu_controller.py db_queue.py source_authority.py source_bundles.py site_transaction.py website_adapter.py website_native.py cms_session_store.py source_health.py bootstrap-website.py remote_protocol.py release_inventory.py ubuntu_release_inventory.py owner_release_intent.py ubuntu_owner_bridge.py release_mailbox_client.py; do
    file="$target/$script"
    if [[ -f "$file" ]]; then
        cp -p "$file" "$file.before-controller-$(date +%s)"
    fi
    # Only the DB helper runs as sirusweb; the independent source/health
    # services and separately enrolled outbound mailbox are unprivileged.
    # Root owns every deployed script. The mailbox code contains no keys.
    file_mode=0700
    [[ "$script" == db_queue.py || "$script" == source_authority.py || "$script" == source_bundles.py || "$script" == source_health.py || "$script" == release_mailbox_client.py ]] && file_mode=0755
    install -m "$file_mode" -o root -g root "$here/$script" "$file"
done
if [[ ! -f "$unit" ]]; then
    install -m 0644 -o root -g root "$here/sirus-release-controller.service" "$unit"
fi
if ! id sirusrelease >/dev/null 2>&1; then
    useradd --system --user-group --home-dir /nonexistent --shell /usr/sbin/nologin sirusrelease
fi
install -d -m 0700 -o sirusrelease -g sirusrelease "$authdir"
install -m 0644 -o root -g root "$here/sirus-release-authority.service" "$authunit"
install -m 0644 -o root -g root "$here/sirus-release-authority.timer" "$authtimer"
install -m 0644 -o root -g root "$here/sirus-release-health.service" "$healthunit"
install -m 0644 -o root -g root "$here/sirus-owner-release-mailbox.service" "$mailunit"
# Optional mailbox stays disabled until separately enrolled and qualified.
systemctl daemon-reload
systemctl start sirus-release-authority.service
[[ -f "$authdir/current.json" && ! -L "$authdir/current.json" ]] ||
    fail 'Independent authority did not produce a manifest; controller remains disabled'
systemctl enable --now sirus-release-authority.timer
systemctl enable --now sirus-release-controller.service
systemctl restart sirus-release-controller.service
systemctl is-active --quiet sirus-release-controller.service ||
    fail 'Controller failed startup; see journalctl -u sirus-release-controller'
echo 'PASS restricted release controller started (no automatic site update triggered).'

if [[ "$mode" == --complete ]]; then
    python3 "$target/bootstrap-website.py" --complete --commit "$commit"
fi
