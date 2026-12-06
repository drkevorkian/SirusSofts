#!/usr/bin/env bash
# Read-only diagnostic collector. Run on each host separately, as root.
set -u
umask 077
export LC_ALL=C
if [[ $EUID -ne 0 ]]; then echo 'Run with sudo or from a root shell.' >&2; exit 1; fi
role=${1:-}
case "$role" in gentoo|vps) ;; *) echo "Usage: $0 gentoo|vps" >&2; exit 2;; esac
out=$(mktemp "$PWD/sirus-security-${role}-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX.log") || exit 1
chmod 600 "$out"
exec 3>&1
exec >"$out" 2>&1
section() { printf '\n===== %s =====\n' "$*"; }
run() { printf '\n$'; printf ' %q' "$@"; printf '\n'; if ! command -v "$1" >/dev/null 2>&1; then echo '[not installed]'; return 0; fi; timeout 25s "$@"; local r=$?; if ((r)); then printf '[exit %s]\n' "$r"; fi; return 0; }
section 'Collection context'
printf 'Role: %s\nUTC: %s\n' "$role" "$(date -u +%FT%TZ)"
run uname -srvm
run cat /etc/os-release
run uptime
section 'Interfaces, routes and listening sockets (addresses included)'
run ip -brief address
run ip route show table all
run ip -6 route show table all
run ss -lntup
run ss -ntp state established
section 'Firewall and forwarding'
run nft -nn list ruleset
if command -v iptables-save >/dev/null; then run iptables-save; fi
if command -v ip6tables-save >/dev/null; then run ip6tables-save; fi
run sysctl net.ipv4.ip_forward net.ipv6.conf.all.forwarding net.ipv4.conf.all.rp_filter
section 'Linux hardening and audit counters (no audit event bodies)'
run aa-status
run auditctl -s
run auditctl -l
if [[ -r /etc/audit/auditd.conf ]]; then grep -Ei '^\s*(flush|freq|num_logs|max_log_file|max_log_file_action|space_left|space_left_action|admin_space_left|admin_space_left_action|disk_full_action|disk_error_action|q_depth|overflow_action)\s*=' /etc/audit/auditd.conf || true; fi
run sysctl kernel.dmesg_restrict kernel.kptr_restrict kernel.yama.ptrace_scope kernel.unprivileged_bpf_disabled kernel.perf_event_paranoid fs.protected_symlinks fs.protected_hardlinks
run fail2ban-client status
section 'SSH daemon effective policy (selected directives only)'
ssh_policy() { if command -v sshd >/dev/null; then timeout 15s sshd -T "$@" 2>&1 | grep -Ei '^(permitrootlogin|passwordauthentication|kbdinteractiveauthentication|pubkeyauthentication|authenticationmethods|allowtcpforwarding|allowstreamlocalforwarding|allowagentforwarding|gatewayports|permitopen|permitlisten|permittunnel|x11forwarding|disableforwarding|permittty|maxauthtries|maxsessions|loglevel|hostkeyalgorithms|kexalgorithms|ciphers|macs|allowusers|denyusers|allowgroups|denygroups|authorizedkeysfile)\b' || true; fi; }
ssh_policy
# Representative Match User evaluations, not a claim about actual peer address.
for acct in sirus-ai-in sirus-ai-out sirus-tunnel; do
  if id "$acct" >/dev/null 2>&1; then
    printf '\n-- Representative Match User: %s (loopback test context) --\n' "$acct"
    ssh_policy -C "user=$acct,host=localhost,addr=127.0.0.1,laddr=127.0.0.1,lport=22"
  fi
done
section 'Service state and executable privileges (no environment or raw command lines)'
if command -v rc-status >/dev/null; then run rc-status -a; fi
if command -v systemctl >/dev/null && [[ -d /run/systemd/system ]]; then
  systemctl list-units --all --type=service --no-legend --no-pager | grep -Ei 'sirus|ssh|nginx|apache|audit|apparmor|nft|fail2ban' || true
  while read -r unit; do
    [[ -n $unit ]] || continue
    run systemctl show "$unit" -p Id -p ActiveState -p User -p Group -p MainPID -p NoNewPrivileges -p ProtectSystem -p ProtectHome -p PrivateTmp -p PrivateDevices -p CapabilityBoundingSet -p AmbientCapabilities -p RestrictAddressFamilies -p FragmentPath
  done < <(systemctl list-units --all --type=service --no-legend --plain --no-pager | awk '$1 ~ /sirus/ {print $1}')
fi
section 'Selected live processes, confinement, and SSH forwarding options'
if command -v python3 >/dev/null; then
python3 - <<'PY'
import os, re, shlex
from pathlib import Path
for p in sorted(Path('/proc').iterdir(), key=lambda x:x.name):
    if not p.name.isdigit(): continue
    try:
        raw=(p/'cmdline').read_bytes().split(b'\0')
        args=[os.fsdecode(x) for x in raw if x]
        comm=(p/'comm').read_text().strip()
        # Match known service names without emitting arguments.
        if not (re.search(r'sirus|llama|auditd|sshd', comm, re.I) or any(re.search(r'/(?:opt|etc|var/lib)/[^ ]*(?:sirus|llama)',a,re.I) for a in args) or comm=='ssh'): continue
        print(f'PID {p.name} comm={comm}')
        for line in (p/'status').read_text().splitlines():
            if line.split(':',1)[0] in {'Uid','Gid','Groups','CapInh','CapPrm','CapEff','CapBnd','CapAmb','NoNewPrivs','Seccomp','Threads'}: print(' ',line)
        try: print('  AppArmor/LSM:', (p/'attr/current').read_text().strip())
        except OSError: pass
        try: print('  executable:',os.readlink(p/'exe'))
        except OSError: pass
        if comm=='ssh':
            # Only emit recognized options. Never print raw argv, identity data or ProxyCommand.
            opts={'forwardagent','stricthostkeychecking','identitiesonly','exitonforwardfailure','gatewayports','permitlocalcommand','serveraliveinterval','serveralivecountmax','clearallforwardings','controlmaster','controlpersist','requesttty','batchmode'}
            safe_forward=re.compile(r'^[A-Za-z0-9_.:\[\]-]{1,250}$')
            i=1
            while i<len(args):
                a=args[i]; i+=1
                if a in ('-N','-T','-A','-a','-g','-n','-f','-X','-Y'): print('  ssh flag:',a)
                elif a in ('-L','-R','-D','-o') or (len(a)>2 and a[:2] in ('-L','-R','-D','-o')):
                    if len(a)==2:
                        if i==len(args): break
                        v=args[i]; i+=1
                    else: v=a[2:]
                    flag=a[:2]
                    if flag!='-o': print('  ssh forward:',flag,v if safe_forward.fullmatch(v) else '[nonstandard specification omitted]')
                    else:
                        parts=re.split(r'[=\s]+',v,maxsplit=1)
                        if len(parts)==2 and parts[0].lower() in opts and re.fullmatch(r'[A-Za-z0-9_-]{1,40}',parts[1]): print('  ssh option:',parts[0]+'='+parts[1])
        print()
    except (OSError, ValueError): continue
PY
else echo '[python3 unavailable; process details omitted]'; fi
section 'Relevant path ownership/modes only (no file contents)'
for path in /etc/sirus-ai-dual /etc/sirus-gentoo-node /opt/sirus-ai-dual /var/lib/sirus-ai-dual /etc/ssh/sshd_config /etc/ssh/sshd_config.d /var/log/audit /etc/audit; do
  if [[ -e $path ]]; then stat -c '%A %a %U:%G %F %n' "$path"; if [[ -d $path ]]; then find "$path" -maxdepth 1 -mindepth 1 -printf '%m %u:%g %y %p\n' 2>/dev/null | head -n 100; fi; fi
done
section 'Version inventory (selected packages only)'
run ssh -V
if command -v dpkg-query >/dev/null; then dpkg-query -W -f='${Package} ${Version}\n' 'openssh*' 'nginx*' 'apache2*' 'php*' 'python3' 'auditd' 'apparmor*' 'nftables' 'fail2ban' 2>/dev/null || true; fi
if [[ -d /var/db/pkg ]]; then find /var/db/pkg -mindepth 2 -maxdepth 2 -type d -printf '%P\n' | grep -Ei '(^|/)(openssh|nginx|apache|php|python|audit|apparmor|nftables|fail2ban|llama)' || true; fi
section 'End of collection'
printf 'No intentional settings changes or network probes. Addresses, usernames, filenames, firewall rules and audit rule text may be sensitive. Review privately before sharing.\n'
printf 'Report created: %s\nReview it privately, then upload the log to this conversation.\n' "$out" >&3
