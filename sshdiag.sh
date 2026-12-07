#!/bin/bash
# Read-only SSH diagnostics; never changes authentication or firewall settings.
export LC_ALL=C
[ "$(id -u)" = 0 ] || { echo "Run as root in the provider console"; exit 1; }
section(){ printf '\n===== %s =====\n' "$1"; }
section "SSH SERVICE"
systemctl is-active ssh
sshd -t && echo "Config syntax OK"
section "ROOT SSH POLICY (loopback context)"
sshd -T -C user=root,host=localhost,addr=127.0.0.1 | grep -E '^(permitrootlogin|passwordauthentication|pubkeyauthentication|kbdinteractiveauthentication|authenticationmethods|allowusers|denyusers|allowgroups|denygroups|port|authorizedkeysfile) '
section "SSH LISTENERS"
ss -lntp | grep -E 'sshd|:22[[:space:]]'
section "ROOT ACCOUNT"
passwd -S root
stat -c '%A %U:%G %n' /root /root/.ssh /root/.ssh/authorized_keys 2>/dev/null
section "FIREWALL"
if command -v ufw >/dev/null; then ufw status verbose; fi
section "FAIL2BAN"
if command -v fail2ban-client >/dev/null; then fail2ban-client status; fi
section "RECENT SSH OUTCOMES (counts only)"
journalctl -u ssh --since '30 minutes ago' --no-pager -o cat | awk '
/Failed password/ {p++}
/Failed publickey/ {k++}
/Accepted publickey/ {a++}
/Accepted password/ {b++}
/not allowed|Authentication refused/ {r++}
END {printf "Failed password: %d\nFailed publickey: %d\nAccepted publickey: %d\nAccepted password: %d\nPolicy refusals: %d\n",p,k,a,b,r}'
echo "Done. No changes made."
