#!/usr/bin/env bash
# SirusSofts recovery diagnostics. Read-only; no changes to SSH or firewall.
set -u
export LC_ALL=C
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 077

if (( EUID != 0 )); then
  echo 'Run as root (or use sudo bash fixit.sh).'
  exit 1
fi

run() {
  printf '\n--- %s ---\n' "$*"
  if command -v "$1" >/dev/null 2>&1; then
    "$@" 2>&1 || printf '[Command returned nonzero status]\n'
  else
    printf '[Unavailable: %s]\n' "$1"
  fi
}
identity() {
  run hostname
  run hostname -f
  run ip -br address
  run ip route
}
sshcheck() {
  run systemctl is-active ssh.service ssh.socket
  run sshd -t
  printf '\n--- Global SSH settings (Match rules may differ) ---\n'
  if command -v sshd >/dev/null 2>&1; then
    sshd -T 2>&1 | grep -Ei '^(port|listenaddress|permitrootlogin|passwordauthentication|pubkeyauthentication|authenticationmethods|allowusers|denyusers|allowgroups|denygroups|usepam|sshd:|/)' || true
  else
    echo '[sshd unavailable]'
  fi
  run ss -lntp
}
firewall() {
  run fail2ban-client status
  run fail2ban-client status sshd
  run ufw status verbose
  run nft list ruleset
  run iptables -S
  run ip6tables -S
}
logs() {
  run journalctl -u ssh.service -u ssh.socket -u sshd.service -u fail2ban.service --since '2 hours ago' -n 80 --no-pager
}
case "${1:-all}" in
  all|ssh|fw|log|id) ;;
  *) echo 'Usage: bash fixit.sh [all|ssh|fw|log|id]'; exit 2 ;;
esac
report=$(mktemp /tmp/sirus-fixit.XXXXXXXX) || exit 1
{
  echo 'SirusSofts SSH recovery diagnostics (read-only)'
  run date -Is
  case "${1:-all}" in
    all) identity; sshcheck; firewall; logs ;;
    ssh) sshcheck ;;
    fw) firewall ;;
    log) logs ;;
    id) identity ;;
  esac
  echo 'Check the IONOS cloud firewall separately; it is not visible here.'
  echo 'Review locally; output may contain IP addresses and account names.'
} | tee "$report"
printf '\nLocal report: %s\n' "$report"
