#!/bin/bash
# Run on Gentoo from an operator account, not from the Sirus service account.
set -euo pipefail
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
usage() {
    cat <<'HELP'
Usage: bash update-three-servers.sh [--plan|--check|--apply] SIRUS_SHA SENTINEL_SHA UBUNTU CALCULATE

Run ON Gentoo. Use two distinct SSH aliases with already verified host keys.
Use the full reviewed SirusSofts main and separately approved Sentinel SHAs.
--plan   Print the plan locally (default; no SSH).
--check  Check Gentoo locally and both remote hosts without applying changes.
--apply  Check all three first, then update them one at a time.

Gentoo: existing AI input router. Calculate: existing Sirus node agent.
Ubuntu: Hestia CMS, then existing AI gateway. Calculate also updates the Sentinel monitor.
No operating-system upgrades or new services.
Calculate requires a restricted SSH key and its own pinned SHA approval.
See the setup guide. Never configure the public VPS as an SSH jump host.
HELP
}

worker() (
set -Eeuo pipefail
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
role=$1 phase=$2 sha=$3
[[ $(id -u) == 0 && $sha =~ ^[0-9a-f]{40}$ ]] || fail 'Root and a full approved SHA are required.'
[[ $phase == --plan || $phase == --apply ]] || fail 'Unexpected phase.'
case "$role" in
    sentinel)
        helper=/usr/local/sbin/sirus-upgrade-sentinel-monitor
        for path in /usr /usr/local /usr/local/sbin "$helper"; do
            [[ ! -L $path && $(stat -c '%u' -- "$path") == 0 ]] ||
                fail 'Missing or unsafe local Sentinel update helper.'
            perms=$(stat -c '%a' -- "$path")
            (( (8#$perms & 0022) == 0 )) || fail 'Unsafe local Sentinel helper permissions.'
        done
        [[ -f $helper && -x $helper ]] || fail 'Install the separately reviewed Sentinel helper locally.'
        exec "$helper" "$phase" "$sha"
        ;;
    ubuntu) grep -qx 'ID=ubuntu' /etc/os-release || fail 'Expected Ubuntu.' ;;
    gentoo|calculate) [[ -f /etc/gentoo-release ]] || fail 'Expected a Gentoo-family host.' ;;
    *) fail 'Unknown server role.' ;;
esac
umask 077
tmp=$(mktemp -d /var/tmp/sirus-update.XXXXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_TERMINAL_PROMPT=0
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
unset GIT_DIR GIT_WORK_TREE GIT_CONFIG_COUNT GIT_CONFIG_PARAMETERS GIT_EXTERNAL_DIFF GIT_SSL_NO_VERIFY
# Applied host operations share a per-host lock; staged source is private.
if [[ $phase == --apply ]]; then
    exec 9>/run/lock/sirussofts-update.lock
    flock -n 9 || fail 'Another SirusSofts update is in progress.'
fi
git -C "$tmp" init -q --template=
git -C "$tmp" -c http.sslVerify=true fetch -q --depth=1 --no-tags \
    https://github.com/drkevorkian/SirusSofts.git refs/heads/main
[[ $(git -C "$tmp" rev-parse FETCH_HEAD) == "$sha" ]] ||
    fail 'Official main no longer matches the approved SHA. Stop and review; no floating upgrade.'
git -C "$tmp" checkout -q --detach "$sha"
cd "$tmp"
export SIRUS_EXPECTED_COMMIT=$sha
case "$role" in
    ubuntu)
        bash deploy/ubuntu24/08-upgrade-cms-hestia.sh "$phase" --user sirusweb --domain sirussofts.com
        bash sirus-ai-dual-tunnel/ubuntu/upgrade-in-place.sh "$phase"
        ;;
    gentoo)
        bash sirus-ai-dual-tunnel/gentoo/upgrade-in-place.sh "$phase"
        ;;
    calculate)
        src=gentoo-node/client.py
        app=/opt/sirus-gentoo-node
        dest=$app/client.py
        unit=/etc/init.d/sirus-gentoo-node
        for path in /opt "$app"; do
            [[ -d $path && ! -L $path && $(stat -c '%u' "$path") == 0 ]] ||
                fail 'Expected a root-owned existing Sirus node directory.'
            perms=$(stat -c '%a' "$path")
            (( (8#$perms & 0022) == 0 )) || fail 'Sirus node directory is writable by others.'
        done
        for path in "$unit" "$dest"; do
            [[ -f $path && ! -L $path && $(stat -c '%u' "$path") == 0 ]] ||
                fail 'Existing Sirus node unit or client missing or unsafe.'
            perms=$(stat -c '%a' "$path")
            (( (8#$perms & 0022) == 0 )) || fail 'Sirus node code is writable by others.'
        done
        [[ -f $src && ! -L $src ]] || fail 'Source client missing or linked.'
        grep -Fqx 'command_args="/opt/sirus-gentoo-node/client.py --config /etc/sirus-gentoo-node/config.json"' "$unit" ||
            fail 'Customized Sirus node command: review manually.'
        grep -Fqx 'command_user="sirusnode:sirusnode"' "$unit" ||
            fail 'Expected unprivileged Sirus node agent.'
        python3 -m py_compile "$src"
        rc-service sirus-gentoo-node status >/dev/null || fail 'Existing Sirus node agent is not running.'
        if [[ $phase == --plan ]]; then
            echo 'PASS: existing Calculate Sirus node agent preflight.'
            exit 0
        fi
        if cmp -s -- "$src" "$dest"; then
            echo 'PASS: Calculate node agent is already at this version.'
            exit 0
        fi
        backup=$(mktemp /var/tmp/sirus-calculate-client.XXXXXXXX)
        cp -p -- "$dest" "$backup"
        chmod 0600 "$backup"
        next=$(mktemp "$app/.client.next.XXXXXXXX")
        deploy_exit() {
            local rc=$?
            rm -f -- "$next"
            rm -rf -- "$tmp"
            exit "$rc"
        }
        trap deploy_exit EXIT
        install -o root -g root -m 0755 "$src" "$next"
        mv -fT -- "$next" "$dest"
        if ! rc-service sirus-gentoo-node restart ||
           ! rc-service sirus-gentoo-node status >/dev/null; then
            if install -o root -g root -m 0755 "$backup" "$next" &&
               mv -fT -- "$next" "$dest" &&
               rc-service sirus-gentoo-node restart &&
               rc-service sirus-gentoo-node status >/dev/null; then
                fail "Calculate node agent failed after update; prior client restored. Backup: $backup"
            fi
            fail "Calculate node agent needs manual recovery. Backup: $backup"
        fi
        printf 'PASS: Calculate Sirus node agent restarted. Private backup: %s\n' "$backup"
        ;;
esac
)

# Calculate's forced SSH endpoint invokes this exact command with no arguments.
# Read, validate, and consume data from stdin; never execute caller-sent commands.
if [[ ${1:-} == --calculate-helper ]]; then
    [[ $# == 1 && $(id -u) == 0 ]] || fail 'Calculate helper requires its exact root-owned command.'
    export PATH=/usr/sbin:/usr/bin:/sbin:/bin
    IFS= read -r -t 10 -n 64 request || fail 'No Calculate update request.'
    [[ $request =~ ^(calculate|sentinel)\ (--plan|--apply)\ ([0-9a-f]{40})$ ]] ||
        fail 'Invalid Calculate update request.'
    role=${BASH_REMATCH[1]} phase=${BASH_REMATCH[2]} sha=${BASH_REMATCH[3]}
    if [[ $role == calculate ]]; then
        approved=/etc/sirus-calculate-update.approved-sha
        [[ -f $approved && ! -L $approved && $(stat -c '%u:%a' "$approved") == 0:600 ]] ||
            fail 'No independent Calculate release approval.'
        [[ $(stat -c '%s' "$approved") == 41 && $(<"$approved") == "$sha" ]] ||
            fail 'Calculate has not approved this SirusSofts revision.'
    fi
    # The separate local Sentinel helper verifies its own SHA and export digest.
    worker "$role" "$phase" "$sha"
    exit
fi

mode=--plan
case "${1:-}" in
    -h|--help) usage; exit 0 ;;
    --plan|--check|--apply) mode=$1; shift ;;
esac
[[ $# == 4 ]] || { usage >&2; exit 2; }
sha=$1 sentinel_sha=$2 ubuntu=$3 calculate=$4
[[ $sha =~ ^[0-9a-f]{40}$ && $sentinel_sha =~ ^[0-9a-f]{40}$ ]] ||
    fail 'Use two full lowercase 40-character reviewed SHAs.'
for host in "$ubuntu" "$calculate"; do
    [[ $host =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || fail 'Use a plain SSH alias (no user@, options, or spaces).'
done
[[ $ubuntu != "$calculate" ]] || fail 'The Ubuntu and Calculate SSH aliases must be distinct.'
printf 'SirusSofts: %s\nSentinel: %s\n' "$sha" "$sentinel_sha"
printf '1. Local Gentoo: AI input router\n'
printf '2. Calculate [%s]: existing Sirus node agent\n' "$calculate"
printf '3. Calculate [%s]: Sentinel monitor\n' "$calculate"
printf '4. Ubuntu [%s]: Hestia CMS, then AI output gateway\n' "$ubuntu"
[[ $mode != --plan ]] || exit 0
[[ -t 0 && -t 1 ]] || fail 'Run --check or --apply in a Gentoo admin terminal.'
[[ -f /etc/gentoo-release ]] || fail 'Run this command on Gentoo.'


# POSIX shell quoting for the SSH login shell.
quote() {
    local value=$1
    printf "'%s'" "${value//\'/\'\\\'\'}"
}
ssh_options=(-o StrictHostKeyChecking=yes -o ForwardAgent=no -o ForwardX11=no
    -o ClearAllForwardings=yes -o PermitLocalCommand=no -o ControlPath=none
    -o ProxyJump=none -o ProxyCommand=none -o ConnectTimeout=10
    -o ServerAliveInterval=15 -o ServerAliveCountMax=2)

run_role() {
    local role=$1 phase=$2 body payload command
    printf '\n[%s] %s\n' "$role" "$phase"
    body="$(declare -f worker)"$'\n''worker "$@"'
    case "$role" in
        gentoo)
            if [[ $(id -u) == 0 ]]; then
                /bin/bash -c "$body" sirus-update gentoo "$phase" "$sha"
            else
                sudo -H -- /bin/bash -c "$body" sirus-update gentoo "$phase" "$sha"
            fi ;;
        calculate|sentinel)
            local pin=$sha
            [[ $role != sentinel ]] || pin=$sentinel_sha
            printf '%s %s %s\n' "$role" "$phase" "$pin" |
                ssh -T -o BatchMode=yes "${ssh_options[@]}" -- "$calculate" sirus-calculate-update ;;
        ubuntu)
            payload="/bin/bash -c $(quote "$body") sirus-update ubuntu $phase $sha"
            command="if [ \"\$(id -u)\" = 0 ]; then exec $payload; else exec sudo -H -- $payload; fi"
            ssh -t "${ssh_options[@]}" -- "$ubuntu" "$command" ;;
    esac
}
for phase in --plan --apply; do
    [[ $phase != --apply || $mode == --apply ]] || break
    if [[ $phase == --apply ]]; then
        read -r -p 'All checks passed. Type UPDATE SIRUS to apply this reviewed revision: ' answer
        [[ $answer == 'UPDATE SIRUS' ]] || fail 'Update declined.'
    fi
    for role in gentoo calculate sentinel ubuntu; do
        run_role "$role" "$phase" ||
            fail "$role failed during $phase. Stopped; previously updated hosts are not automatically reverted."
    done
done
printf '\nPASS: %s completed on all three hosts.\n' "$mode"
