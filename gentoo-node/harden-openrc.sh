#!/usr/bin/env bash
# SirusSofts Gentoo/OpenRC hardening, v1.0.3.
# Usage: sudo bash harden-openrc.sh --plan | --apply | --verify
# Repeat --apply after reboot. Never reboots, changes GPU drivers, or removes kernels.
# First activation of distribution AppArmor profiles: use local Konsole.
set -Eeuo pipefail
umask 077
export LC_ALL=C PAGER=cat SYSTEMD_PAGER=cat
PATH=/usr/sbin:/usr/bin:/sbin:/bin
mode=${1:---plan}
[[ $# -le 2 && "$mode" =~ ^--(plan|apply|verify)$ && ( $# -lt 2 || "$2" == --debug ) ]] || { echo "Usage: $0 --plan|--apply|--verify [--debug]"; exit 2; }
[[ $EUID == 0 ]] || { echo "Run with sudo bash $0 $mode"; exit 1; }
[[ -f /etc/gentoo-release && -d /run/openrc ]] || { echo "Gentoo OpenRC required"; exit 1; }
state=/var/lib/sirus-hardening
logs=/var/log/sirus-hardening
install -d -m 0700 "$state" "$logs"
# The supervising flock process owns the lock; child services never inherit it.
if [[ "${SIRUS_LOCK_WRAPPED:-}" != 1 ]]; then
    rc=0
    flock --close --nonblock --conflict-exit-code 75 "$state/lock" env SIRUS_LOCK_WRAPPED=1 bash "$0" "$@" || rc=$?
    if [[ "$rc" == 75 ]]; then
        echo "Lock busy: check for an active installer or a descriptor inherited from v1.0.2 or earlier."
        echo "Do NOT remove the lock file. Inspect: sudo fuser -v $state/lock"
        echo "If no installer is active, a normal reboot releases inherited descriptors."
        command -v fuser >/dev/null && fuser -v "$state/lock" || true
    fi
    exit "$rc"
fi
unset SIRUS_LOCK_WRAPPED
runid="$(date -u +%Y%m%dT%H%M%SZ)-$$"
log="$logs/$runid.log"
exec > >(tee -a "$log") 2>&1
stage=preflight
if [[ "${2:-}" == --debug ]]; then
    PS4='+ ${BASH_SOURCE##*/}:${LINENO}:${FUNCNAME[0]:-main}: '
    set -x
fi
trap 'rc=$?; printf "FAIL stage=%s line=%s rc=%s command=%s\nLog: %s\n" "$stage" "$LINENO" "$rc" "$BASH_COMMAND" "$log" >&2; exit "$rc"' ERR
trap 'rc=$?; printf "EXIT stage=%s rc=%s log=%s\n" "$stage" "$rc" "$log"' EXIT
die(){ echo "FAIL [$stage]: $*" >&2; exit 1; }
step(){ stage="$1"; printf "\n=== %s ===\n" "$stage"; }
backup(){
    local f="$1" dest="$state/backups/$runid$1"
    if [[ -e "$f" || -L "$f" ]]; then
        mkdir -p "$(dirname "$dest")"
        cp -a -- "$f" "$dest"
        echo "Backup: $dest"
    fi
}
service_up(){
    local svc="$1" level="$2"
    [[ -x /etc/init.d/"$svc" ]] || die "OpenRC service missing: $svc"
    if ! rc-service "$svc" status; then rc-service "$svc" start; fi
    rc-update add "$svc" "$level"
    rc-service "$svc" status
}
bash -n "$0"
kernel="$(uname -r)"
cfg="/boot/config-$kernel"
[[ "$kernel" == *-hardened ]] || die "Boot the Gentoo hardened kernel first (running $kernel)."
[[ -r "$cfg" ]] || die "Missing running kernel config: $cfg"
flags=(AUDIT AUDITSYSCALL SECURITY_APPARMOR SECURITY_YAMA SECCOMP HARDENED_USERCOPY STACKPROTECTOR_STRONG RANDOMIZE_BASE STRICT_KERNEL_RWX STRICT_MODULE_RWX INIT_ON_ALLOC_DEFAULT_ON INIT_ON_FREE_DEFAULT_ON SLAB_FREELIST_HARDENED)
for flag in "${flags[@]}"; do grep -qx "CONFIG_$flag=y" "$cfg" || die "Missing CONFIG_$flag=y"; done
echo "PASS: hardened kernel $kernel and required KSPP config flags"
lsm="$(cat /sys/kernel/security/lsm)"
echo "Active LSM: $lsm"
cat /proc/cmdline
if grep -Eq "(^|[[:space:]])(nokaslr|init_on_alloc=0|init_on_free=0)([[:space:]]|$)" /proc/cmdline; then die "Kernel command line disables required hardening"; fi
aa_active(){ [[ ",$(cat /sys/kernel/security/lsm)," == *,apparmor,* ]]; }
packages=(sys-apps/apparmor sys-apps/apparmor-utils sec-policy/apparmor-profiles sys-process/audit net-firewall/nftables net-analyzer/fail2ban app-forensics/aide app-admin/syslog-ng sys-process/cronie)
missing=()
for p in "${packages[@]}"; do
    if portageq has_version / "$p"; then echo "Installed: $p"; else missing+=("$p"); echo "Missing: $p"; fi
done
echo "SSH listeners:"
ss -Hlnpt | grep sshd || true
echo "GRUB: /etc/default/grub; generated: /boot/grub/grub.cfg"
echo "AIDE: independent /etc/aide/sirus-hardening.conf, baseline under $state"
echo "Firewall: dedicated inet sirus_hardening table; SSH listener ports allowed from all sources (no SSH config changes), DHCP/ICMP preserved."
echo "Fail2ban: 3 attempts / 10 minutes / 24 hours; loopback exempt, no LAN exemption."
echo "AppArmor: vendor-supplied policy modes; no blanket conversion to enforce."
if [[ "$mode" == --plan ]]; then
    if (( ${#missing[@]} )); then emerge -pv "${missing[@]}"; fi
    echo "PLAN only: no security configuration or service changes (private log created)."
    exit 0
fi
if [[ "$mode" == --verify ]]; then
    step verification
    bad=0
    for svc in auditd apparmor syslog-ng sirus-hardening-firewall fail2ban cronie; do
        rc-service "$svc" status || bad=1
    done
    aa_active && aa-status || bad=1
    auditctl -s || bad=1
    auditctl -l || bad=1
    nft list table inet sirus_hardening || bad=1
    fail2ban-client status sshd || bad=1
    [[ -s "$state/aide.db" && -f /etc/cron.d/sirus-hardening-aide ]] || bad=1
    if [[ -s "$logs/aide-last.log" ]]; then tail -20 "$logs/aide-last.log"; fi
    (( bad == 0 )) || die "One or more checks failed"
    echo "PASS service checks (AIDE content check is separate: aide --config=/etc/aide/sirus-hardening.conf --check)"
    exit 0
fi
step packages
if (( ${#missing[@]} )); then
    emerge -pv "${missing[@]}"
    emerge --ask --verbose --noreplace "${missing[@]}"
fi
for p in "${packages[@]}"; do portageq has_version / "$p" || die "Package missing after emerge: $p"; done
step boot-parameters
if ! aa_active || ! grep -qw 'audit=1' /proc/cmdline; then
    [[ -f /etc/default/grub && -f /boot/grub/grub.cfg ]] || die "GRUB configuration not found"
    backup /etc/default/grub
    backup /boot/grub/grub.cfg
    # Preserve existing LSMs and kernel options. Append a managed shell block,
    # avoiding repeated options and retaining original assignment expressions.
    python3 - /etc/default/grub "$lsm" <<'PY'
import pathlib, sys, re
p=pathlib.Path(sys.argv[1])
s=p.read_text()
begin="# BEGIN SIRUS HARDENING"
end="# END SIRUS HARDENING"
if s.count(begin)!=s.count(end) or s.count(begin)>1:
    raise SystemExit("Malformed managed GRUB block")
s=re.sub(re.escape(begin)+r".*?"+re.escape(end)+r"\n?", "", s, flags=re.S)
# Do not silently override custom security arguments in either GRUB variable.
if re.search(r"(?m)^\s*GRUB_CMDLINE_LINUX(?:_DEFAULT)?\s*=.*(?:\blsm=|\bapparmor=|\baudit=|\bsecurity=)",s):
    raise SystemExit("Existing security boot arguments require manual review")
lsms=[x for x in sys.argv[2].split(",") if x and x!="capability"]
if "apparmor" not in lsms:
    lsms.insert(lsms.index("bpf") if "bpf" in lsms else len(lsms),"apparmor")
if not all(re.fullmatch(r"[a-z0-9_]+",x) for x in lsms):
    raise SystemExit("Unexpected LSM name")
p.write_text(s.rstrip()+"\n\n"+begin+'\nGRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT lsm='+",".join(lsms)+' apparmor=1 audit=1"\n'+end+"\n")
PY
    if ! bash -n /etc/default/grub || ! grub-mkconfig -o /boot/grub/grub.cfg || ! grub-script-check /boot/grub/grub.cfg || ! grep -q 'apparmor=1 audit=1' /boot/grub/grub.cfg; then
        cp -a "$state/backups/$runid/etc/default/grub" /etc/default/grub
        cp -a "$state/backups/$runid/boot/grub/grub.cfg" /boot/grub/grub.cfg
        die "GRUB validation failed; previous files restored"
    fi
    echo "REBOOT REQUIRED. Run sudo reboot, log in locally to KDE, then repeat this same --apply command."
    echo "No AppArmor service enabled before reboot; original kernels retained."
    exit 0
fi
step audit
service_up auditd default
auditctl -s
[[ "$(auditctl -s | awk '$1=="enabled"{print $2}')" =~ ^[12]$ ]] || die "Kernel audit is not enabled"
auditfile=/etc/audit/audit.rules
[[ -f "$auditfile" ]] || die "Missing audit.rules"
if ! grep -q '^# BEGIN SIRUS HARDENING$' "$auditfile"; then
    [[ "$(auditctl -s | awk '$1=="enabled"{print $2}')" == 1 ]] || die "Audit disabled or immutable; review before modification"
    ! grep -Eq '^[[:space:]]*-e[[:space:]]+2' "$auditfile" || die "Existing immutable rule requires review"
    backup "$auditfile"
    watches=(/etc/passwd /etc/shadow /etc/group /etc/gshadow /etc/sudoers /etc/pam.d /etc/ssh /etc/apparmor.d /etc/default/grub /etc/init.d /etc/conf.d)
    {
        echo '# BEGIN SIRUS HARDENING'
        for f in "${watches[@]}"; do [[ ! -e "$f" ]] || printf -- '-w %s -p wa -k sirus_config\n' "$f"; done
        echo '# END SIRUS HARDENING'
    } >> "$auditfile"
fi
# Apply only managed watches; do not flush unrelated active audit rules.
while read -r w f perm access key name; do
    [[ "$w" == -w && "$name" == sirus_config ]] || continue
    current="$(auditctl -l)"
    if ! grep -Fq -- "-w $f -p wa -k sirus_config" <<<"$current"; then
        auditctl -w "$f" -p wa -k sirus_config
    fi
done < <(sed -n '/^# BEGIN SIRUS HARDENING$/,/^# END SIRUS HARDENING$/p' "$auditfile")
auditctl -l
step apparmor
aa_active || die "AppArmor not active after reboot"
if ! rc-service apparmor status; then
    # SSH environment can be removed by sudo; inspect the full process ancestry.
    ancestor=$PPID
    while [[ "$ancestor" =~ ^[0-9]+$ ]] && (( ancestor > 1 )); do
        comm="$(cat /proc/$ancestor/comm 2>/dev/null || true)"
        if [[ "$comm" == sshd* ]]; then die "Activate vendor AppArmor profiles from local Konsole, not SSH"; fi
        ancestor="$(awk '$1=="PPid:"{print $2}' /proc/$ancestor/status 2>/dev/null || true)"
    done
    [[ -z "${SSH_CONNECTION:-}" ]] || die "Activate vendor AppArmor profiles from local Konsole, not SSH"
fi
service_up apparmor boot
aa-status
step authentication-logging
[[ -f /etc/syslog-ng/syslog-ng.conf ]] || die "Missing syslog-ng config"
# Reject another running syslog daemon rather than stealing /dev/log.
for svc in sysklogd rsyslog metalog busybox-syslog; do
    if [[ -x /etc/init.d/"$svc" ]] && rc-service "$svc" status >/dev/null 2>&1; then die "Existing logging service $svc requires review"; fi
done
authlog="$logs/auth.log"
touch "$authlog"
chmod 0600 "$authlog"
syscfg=/etc/syslog-ng/syslog-ng.conf
if ! grep -q '^# BEGIN SIRUS AUTH LOG$' "$syscfg"; then
    backup "$syscfg"
    python3 - "$syscfg" "$authlog" <<'PY'
import pathlib,re,sys
p=pathlib.Path(sys.argv[1])
s=p.read_text()
sources=re.findall(r"(?ms)^\s*source\s+([A-Za-z_]\w*)\s*\{(.*?)\};",s)
local=[name for name,body in sources if re.search(r"\b(?:system|unix-stream|unix-dgram)\s*\(",body)]
if len(local)!=1:
    raise SystemExit("Cannot identify exactly one local syslog source: "+str(local))
p.write_text(s.rstrip()+f'\n\n# BEGIN SIRUS AUTH LOG\nfilter f_sirus_auth {{ facility(auth, authpriv); }};\ndestination d_sirus_auth {{ file("{sys.argv[2]}" owner("root") group("root") perm(0600)); }};\nlog {{ source({local[0]}); filter(f_sirus_auth); destination(d_sirus_auth); }};\n# END SIRUS AUTH LOG\n')
PY
    if ! syslog-ng --syntax-only; then
        cp -a "$state/backups/$runid$syscfg" "$syscfg"
        die "Invalid syslog-ng configuration; restored backup"
    fi
    if rc-service syslog-ng status >/dev/null 2>&1; then rc-service syslog-ng restart; fi
fi
service_up syslog-ng default
marker="sirus-auth-probe-$runid"
logger -p authpriv.notice -t sirus-hardening "$marker"
for i in {1..10}; do grep -Fq "$marker" "$authlog" && break; sleep 1; done
grep -Fq "$marker" "$authlog" || die "Auth probe never reached $authlog; check syslog-ng and AppArmor audit denials"
step firewall
# Allow every configured/listening SSH port. IPv4/IPv6 ICMP, DHCP replies,
# established traffic, and loopback remain available. No flushing other tables.
ports="$( { sshd -T | awk '$1=="port"{print $2}'; ss -Hlnpt | awk '/sshd/{n=split($4,a,":");print a[n]}'; } | sort -nu | paste -sd, -)"
[[ "$ports" =~ ^[0-9]+(,[0-9]+)*$ ]] || die "Cannot establish SSH listener ports"
for port in $(tr , ' ' <<<"$ports"); do (( port >= 1 && port <= 65535 )) || die "Invalid SSH port"; done
echo "SSH ports preserved: $ports"
if [[ -x /etc/init.d/nftables ]] && { rc-service nftables status >/dev/null 2>&1 || rc-update show | grep -Eq '^[[:space:]]*nftables[[:space:]]*\|'; }; then
    die "Existing native nftables service is active/enabled; do not mix firewall managers"
fi
tables="$(nft list tables)"
if grep -Ev '^(table inet (sirus_hardening|f2b-table))?$' <<<"$tables"; then die "Foreign nftables tables detected; refusing automatic firewall changes"; fi
install -d -m 0755 /etc/nftables
rules=/etc/nftables/sirus-hardening.nft
backup "$rules"
cat > "$rules" <<NFT
table inet sirus_hardening {
    chain input {
        type filter hook input priority filter; policy drop;
        iifname "lo" accept
        ct state invalid drop
        ct state established,related accept
        ip protocol icmp accept
        meta l4proto ipv6-icmp accept
        udp sport 67 udp dport 68 accept
        udp sport 547 udp dport 546 accept
        tcp dport { $ports } ct state new accept
    }
    chain forward { type filter hook forward priority filter; policy drop; }
    chain output { type filter hook output priority filter; policy accept; }
}
NFT
# A dedicated OpenRC wrapper ensures static policy is loaded at boot without
# persisting Fail2ban's transient tables or flushing unrelated nftables state.
fw=/etc/init.d/sirus-hardening-firewall
backup "$fw"
cat > "$fw" <<'RC'
#!/sbin/openrc-run
description="SirusSofts static nftables policy"
depend() {
    need localmount
    before sshd fail2ban
}
start() {
    ebegin "Loading SirusSofts nftables policy"
    local tmp rc
    tmp=$(mktemp) || return 1
    if nft list table inet sirus_hardening >/dev/null 2>&1; then
        echo 'delete table inet sirus_hardening' > "$tmp"
    fi
    cat /etc/nftables/sirus-hardening.nft >> "$tmp"
    nft -c -f "$tmp" && nft -f "$tmp"
    rc=$?
    rm -f "$tmp"
    eend "$rc"
}
stop() {
    ebegin "Removing only SirusSofts nftables policy"
    if nft list table inet sirus_hardening >/dev/null 2>&1; then
        nft delete table inet sirus_hardening
        eend $?
    else
        eend 0
    fi
}
RC
chmod 0755 "$fw"
bash -n "$fw"
# Atomic replacement, even if service was started on a previous run.
txn="$(mktemp "$state/nft.XXXXXX")"
if nft list table inet sirus_hardening >/dev/null 2>&1; then echo 'delete table inet sirus_hardening' > "$txn"; fi
cat "$rules" >> "$txn"
if ! nft -c -f "$txn"; then
    if [[ -e "$state/backups/$runid$rules" ]]; then cp -a "$state/backups/$runid$rules" "$rules"; else rm -f "$rules"; fi
    rm -f "$txn"
    die "Firewall syntax check failed, live rules untouched"
fi
nft -f "$txn"
rm -f "$txn"
service_up sirus-hardening-firewall default
nft list table inet sirus_hardening
step fail2ban
[[ -r /etc/fail2ban/action.d/nftables.conf ]] || die "Missing nftables Fail2ban action"
install -d -m 0755 /etc/fail2ban/jail.d
jail=/etc/fail2ban/jail.d/99-sirus-sshd.local
backup "$jail"
cat > "$jail" <<JAIL
[sshd]
enabled = true
backend = polling
logpath = $authlog
port = $ports
banaction = nftables
maxretry = 3
findtime = 600
bantime = 86400
ignoreip = 127.0.0.1/8 ::1
JAIL
if ! fail2ban-client -t; then
    if [[ -e "$state/backups/$runid$jail" ]]; then cp -a "$state/backups/$runid$jail" "$jail"; else rm -f "$jail"; fi
    die "Fail2ban config rejected; restored previous configuration"
fi
# OpenRC's start result is not proof that the daemon has bound its socket
# or that the SSH jail is initialized. Bound every client request and retry.
f2b_ready(){
    local i
    for ((i=1; i<=30; i++)); do
        if timeout 3 fail2ban-client ping >/dev/null 2>&1 &&
           timeout 3 fail2ban-client status sshd >/dev/null 2>&1; then
            echo "PASS: Fail2ban socket and sshd jail ready (attempt $i)"
            return 0
        fi
        sleep 1
    done
    return 1
}
f2b_diagnostics(){
    echo "=== FAIL2BAN DIAGNOSTICS ==="
    rc-service fail2ban status || true
    ps -eo pid,ppid,stat,comm | grep -Ei 'fail2ban|PID' || true
    ls -ld /run/fail2ban /var/lib/fail2ban 2>&1 || true
    ls -la /run/fail2ban/ 2>&1 || true
    ss -xlpn | grep -i fail2ban || true
    timeout 5 fail2ban-client ping || true
    timeout 5 fail2ban-client status sshd || true
    for f in /var/log/fail2ban.log /var/log/messages /var/log/daemon.log; do
        if [[ -r "$f" ]]; then
            echo "=== $f (recent Fail2ban lines) ==="
            tail -n 300 "$f" | grep -i fail2ban | tail -n 50 || true
        fi
    done
    echo "=== Recent AppArmor denials ==="
    dmesg | grep -Ei 'apparmor="DENIED"' | tail -n 30 || true
    echo "=== OpenRC init script ==="
    cat /etc/init.d/fail2ban
}
[[ -x /etc/init.d/fail2ban ]] || die "OpenRC Fail2ban service missing"
if rc-service fail2ban status >/dev/null 2>&1; then
    if timeout 5 fail2ban-client ping >/dev/null 2>&1; then
        if ! timeout 30 fail2ban-client reload; then
            f2b_diagnostics
            die "Fail2ban reload failed"
        fi
    else
        echo "OpenRC reports started but socket unavailable; checking readiness"
        if ! f2b_ready; then
            f2b_diagnostics
            echo "Attempting one OpenRC restart; no socket or PID file deletion"
            if ! rc-service fail2ban restart; then
                f2b_diagnostics
                die "Fail2ban restart failed"
            fi
        else
            if ! timeout 30 fail2ban-client reload; then
                f2b_diagnostics
                die "Fail2ban reload failed"
            fi
        fi
    fi
else
    if ! rc-service fail2ban start; then
        f2b_diagnostics
        die "Fail2ban start failed"
    fi
fi
if ! f2b_ready; then
    f2b_diagnostics
    die "Fail2ban control socket or sshd jail not ready; see diagnostics above"
fi
rc-update add fail2ban default
timeout 5 fail2ban-client status sshd
step kde-security-information
# KDE's ExtraSoftwareData protocol: each executable emits exactly two lines.
# Root checks run separately; GUI processes never invoke sudo.
install -d -m 0755 /usr/local/libexec/sirus-hardening /etc/xdg /etc/cron.d /usr/local/sbin
install -d -m 0755 /var/lib/sirus-security-info
info=/usr/local/libexec/sirus-hardening
backup "$info/report"
cat > "$info/report" <<'REPORT'
#!/bin/bash
export LC_ALL=C
key=${0##*/}
case "$key" in
    kspp) label="Gentoo KSPP";;
    apparmor) label="AppArmor";;
    auditd) label="Auditd";;
    nftables) label="nftables";;
    fail2ban) label="Fail2ban";;
    aide) label="AIDE";;
    *) printf 'Security:\nUnknown provider\n'; exit 0;;
esac
value="Not yet verified"
snapshot=/var/lib/sirus-security-info/status
if [[ -r "$snapshot" ]]; then
    boot="$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)"
    saved="$(sed -n 's/^boot=//p' "$snapshot")"
    stamp="$(sed -n 's/^time=//p' "$snapshot")"
    now="$(date +%s)"
    if [[ -n "$boot" && "$boot" == "$saved" && "$stamp" =~ ^[0-9]+$ ]] && (( now >= stamp && now-stamp <= 600 )); then
        value="$(sed -n "s/^$key=//p" "$snapshot" | head -n 1)"
        value=${value:-Not yet verified}
    else
        value="Awaiting fresh status (up to 5 minutes)"
    fi
fi
printf '%s:\n%s\n' "$label" "$value"
REPORT
chmod 0755 "$info/report"
for name in kspp apparmor auditd nftables fail2ban aide; do
    ln -sfn report "$info/$name"
done
refresh=/usr/local/sbin/sirus-security-info-refresh
backup "$refresh"
cat > "$refresh" <<'REFRESH'
#!/bin/bash
set -u
export LC_ALL=C PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 022
dir=/var/lib/sirus-security-info
tmp="$(mktemp "$dir/.status.XXXXXX")" || exit 1
trap 'rm -f "$tmp"' EXIT
kernel="$(uname -r)"
cfg=/boot/config-$kernel
kspp="Not verified"
if [[ "$kernel" == *-hardened && -r "$cfg" ]]; then
    kspp="Verified hardened kernel"
    for flag in AUDIT AUDITSYSCALL SECURITY_APPARMOR SECURITY_YAMA SECCOMP HARDENED_USERCOPY STACKPROTECTOR_STRONG RANDOMIZE_BASE STRICT_KERNEL_RWX STRICT_MODULE_RWX INIT_ON_ALLOC_DEFAULT_ON INIT_ON_FREE_DEFAULT_ON SLAB_FREELIST_HARDENED; do
        grep -qx "CONFIG_$flag=y" "$cfg" || kspp="Required kernel flag missing"
    done
    if grep -Eq '(^|[[:space:]])(nokaslr|init_on_alloc=0|init_on_free=0)([[:space:]]|$)' /proc/cmdline; then kspp="Boot override disables hardening"; fi
fi
aa="Inactive or unavailable"
if grep -qw apparmor /sys/kernel/security/lsm 2>/dev/null; then
    out="$(timeout 8 aa-status 2>/dev/null || true)"
    count="$(awk '/profiles are in enforce mode/{print $1;exit}' <<<"$out")"
    if [[ "$count" =~ ^[0-9]+$ ]]; then aa="$count enforcing profiles loaded"; else aa="Kernel active; policy status unavailable"; fi
fi
audit="Inactive or unavailable"
out="$(timeout 5 auditctl -s 2>/dev/null || true)"
enabled="$(awk '$1=="enabled"{print $2}' <<<"$out")"
pid="$(awk '$1=="pid"{print $2}' <<<"$out")"
lost="$(awk '$1=="lost"{print $2}' <<<"$out")"
if [[ "$enabled" =~ ^[12]$ && "$pid" =~ ^[1-9][0-9]*$ ]] && kill -0 "$pid" 2>/dev/null; then audit="Active; lost events: ${lost:-unknown}"; fi
fw="Managed policy inactive"
if out="$(timeout 5 nft list table inet sirus_hardening 2>/dev/null)" && grep -Eq 'hook input.*policy drop' <<<"$out"; then fw="Active; default-deny inbound"; fi
f2b="SSH jail not ready"
if timeout 5 fail2ban-client ping >/dev/null 2>&1 && timeout 5 fail2ban-client status sshd >/dev/null 2>&1; then f2b="Active; SSH jail responding"; fi
aide="Baseline missing"
if [[ -s /var/lib/sirus-hardening/aide.db ]]; then
    aide="Baseline present"
    if [[ -r /var/log/sirus-hardening/aide-last.log ]]; then
        last="$(stat -c %y /var/log/sirus-hardening/aide-last.log 2>/dev/null | cut -d. -f1)"
        aide="Baseline present; last report: ${last:-unknown}"
    fi
fi
{
    printf 'boot=%s\ntime=%s\n' "$(cat /proc/sys/kernel/random/boot_id)" "$(date +%s)"
    printf 'kspp=%s\napparmor=%s\nauditd=%s\nnftables=%s\nfail2ban=%s\naide=%s\n' "$kspp" "$aa" "$audit" "$fw" "$f2b" "$aide"
} > "$tmp"
chmod 0644 "$tmp"
mv -f "$tmp" "$dir/status"
REFRESH
chmod 0755 "$refresh"
bash -n "$refresh"
bash -n "$info/report"
kcfg=/etc/xdg/kcm-about-distrorc
backup "$kcfg"
python3 - "$kcfg" "$info" <<'PY'
import pathlib, sys, re, os, tempfile
p=pathlib.Path(sys.argv[1]); base=sys.argv[2]
s=p.read_text() if p.exists() else ""
lines=s.splitlines()
general=[i for i,l in enumerate(lines) if l.strip()=="[General]"]
if len(general)>1: raise SystemExit("Duplicate [General] sections; review KInfoCenter config")
if not general:
    lines.extend(["","[General]"])
    general=[len(lines)-1]
start=general[0]+1
end=next((i for i in range(start,len(lines)) if lines[i].lstrip().startswith("[")),len(lines))
hits=[i for i in range(start,end) if re.match(r"^\s*ExtraSoftwareData\s*=",lines[i])]
if len(hits)>1: raise SystemExit("Duplicate ExtraSoftwareData keys")
new=[base+"/"+k for k in ("kspp","apparmor","auditd","nftables","fail2ban","aide")]
if hits:
    i=hits[0]; old=lines[i].split("=",1)[1].split(";")
    lines[i]="ExtraSoftwareData="+";".join(dict.fromkeys([x for x in old if x]+new))
else:
    lines.insert(end,"ExtraSoftwareData="+";".join(new))
data="\n".join(lines).lstrip("\n")+"\n"
if data!=s:
    fd,tmp=tempfile.mkstemp(dir=p.parent,prefix=".sirus-kinfo.")
    with os.fdopen(fd,"w") as f: f.write(data)
    os.chmod(tmp,0o644)
    os.replace(tmp,p)
PY
croninfo=/etc/cron.d/sirus-security-info
backup "$croninfo"
printf 'SHELL=/bin/bash\nPATH=/usr/sbin:/usr/bin:/sbin:/bin\n*/5 * * * * root /usr/local/sbin/sirus-security-info-refresh\n' > "$croninfo"
chmod 0644 "$croninfo"
"$refresh"
for name in kspp apparmor auditd nftables fail2ban aide; do
    out="$(su -s /bin/sh nobody -c "$info/$name")"
    [[ "$(wc -l <<<"$out")" == 2 ]] || die "Invalid KDE provider: $name"
    printf '%s\n' "$out"
done
step aide
install -d -m 0755 /etc/aide /etc/cron.d /usr/local/sbin
aidecfg=/etc/aide/sirus-hardening.conf
# Never replace a trusted baseline or change its config automatically.
if [[ ! -e "$aidecfg" ]]; then
    [[ ! -e "$state/aide.db" ]] || die "Existing baseline without matching config"
    cat > "$aidecfg" <<AIDE
database_in=file:$state/aide.db
database_out=file:$state/aide.db.new
gzip_dbout=yes
report_url=stdout
SIRUS = p+i+n+u+g+s+m+c+sha512
/etc SIRUS
/boot SIRUS
/bin SIRUS
/sbin SIRUS
/lib SIRUS
/lib64 SIRUS
/usr/bin SIRUS
/usr/sbin SIRUS
/usr/lib SIRUS
/usr/lib64 SIRUS
/usr/local SIRUS
AIDE
fi
aide --config="$aidecfg" --config-check
runner=/usr/local/sbin/sirus-aide-check
backup "$runner"
cat > "$runner" <<'CHECK'
#!/usr/bin/env bash
set -u
umask 077
export LC_ALL=C
exec 8>/var/lib/sirus-hardening/aide.lock
flock -n 8 || exit 0
log=/var/log/sirus-hardening/aide-last.log
tmp=$(mktemp "${log}.XXXXXX") || exit 1
aide --config=/etc/aide/sirus-hardening.conf --check >"$tmp" 2>&1
rc=$?
mv -f "$tmp" "$log"
logger -p authpriv.notice -t sirus-aide "AIDE check exit=$rc report=$log (0=clean, 1-7=changes, other=error)"
exit "$rc"
CHECK
chmod 0750 "$runner"
bash -n "$runner"
cron=/etc/cron.d/sirus-hardening-aide
backup "$cron"
printf 'SHELL=/bin/bash\nPATH=/usr/sbin:/usr/bin:/sbin:/bin\n15 3 * * * root /usr/local/sbin/sirus-aide-check\n' > "$cron"
chmod 0644 "$cron"
service_up cronie default
if [[ ! -s "$state/aide.db" ]]; then
    [[ ! -e "$state/aide.db" && ! -e "$state/aide.db.new" ]] || die "Existing incomplete AIDE database; inspect before retry"
    echo "Creating initial SHA-512 baseline; may take time."
    aide --config="$aidecfg" --init
    [[ -s "$state/aide.db.new" ]] || die "AIDE did not produce baseline"
    chmod 0600 "$state/aide.db.new"
    mv -n "$state/aide.db.new" "$state/aide.db"
fi
echo "AIDE baseline retained; daily checks at 03:15. Never automatically accepts changes."
/usr/local/sbin/sirus-security-info-refresh
echo "KDE: close and reopen Info Center / About this System. Status refreshes every five minutes."
step complete
echo "PASS: all six security layers configured; check vendor AppArmor coverage and copy AIDE baseline to trusted offline storage."
echo "Inspect $logs/auth.log and audit logs; custom service-specific AppArmor policies are not generated."
echo "Run --verify for status. Log: $log. Backups: $state/backups/$runid"
echo "Emergency firewall removal: rc-service sirus-hardening-firewall stop; rc-update del sirus-hardening-firewall default"
