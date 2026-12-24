#!/bin/bash
# Ubuntu UFW + systemd. No changes by default.
set -euo pipefail
export LC_ALL=C
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
mode="${1:---plan}"
[[ "$mode" == --plan || "$mode" == --install ]] || { echo 'Usage: bash ip-server.sh [--plan|--install]'; exit 2; }
[[ $EUID == 0 ]] || { echo 'STOP: root required'; exit 1; }
for p in /usr/sbin/sshd /usr/sbin/ufw /usr/bin/sudo /usr/sbin/visudo /usr/bin/python3 /usr/bin/ssh-keygen; do
  [[ -x "$p" ]] || { echo "STOP: missing $p"; exit 1; }
done
[[ "$(ps -p 1 -o comm=)" == systemd ]] || { echo 'STOP: not systemd'; exit 1; }
ufw status | grep -qx 'Status: active' || { echo 'STOP: UFW not active'; exit 1; }
if ufw status | grep -Eq '^22422(/tcp)?[[:space:]]'; then echo 'STOP: existing 22422 firewall rule'; exit 1; fi
if ss -H -lnt 'sport = :22422' | grep -q .; then echo 'STOP: port 22422 already in use'; exit 1; fi
for p in /etc/ssh/sirus-ip-sync /usr/local/sbin/sirus-ip-apply /usr/local/sbin/sirus-ip-receive /etc/sudoers.d/sirus-ip-sync /etc/systemd/system/sirus-ip-sync.service; do
  [[ ! -e "$p" && ! -L "$p" ]] || { echo "STOP: existing $p; review before reinstall"; exit 1; }
done
if getent passwd sirusip >/dev/null; then echo 'STOP: account sirusip already exists'; exit 1; fi
echo "PASS plan: $(hostname), independent SSH 22422, restricted key, UFW 22 unchanged."
echo 'No shell, password login, forwarding, Sirus/Sentinel access or shared keys.'
[[ "$mode" == --install ]] || exit 0
read -r -p 'Paste dedicated client Ed25519 PUBLIC key: ' key
[[ "$key" =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+$ || "$key" =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+\ [a-zA-Z0-9._@-]+$ ]] || { echo 'STOP: invalid key'; exit 1; }
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
printf '%s\n' "$key" > "$tmp"
ssh-keygen -l -f "$tmp" >/dev/null || { echo 'STOP: invalid key'; exit 1; }
read -r -p 'Type ENABLE IP SYNC to open the dedicated key-only 22422 endpoint: ' confirm
[[ "$confirm" == 'ENABLE IP SYNC' ]] || exit 1
# Keep the normal SSH daemon and its firewall rules untouched.
install -d -m 0755 -o root -g root /etc/ssh/sirus-ip-sync
ssh-keygen -q -t ed25519 -N '' -f /etc/ssh/sirus-ip-sync/hostkey
printf 'restrict %s\n' "$key" > /etc/ssh/sirus-ip-sync/client.pub
chmod 644 /etc/ssh/sirus-ip-sync/client.pub
install -m 0644 -o root -g root ip-sync.conf /etc/ssh/sirus-ip-sync/sshd_config
install -m 0755 -o root -g root ip-apply.py /usr/local/sbin/sirus-ip-apply
install -m 0755 -o root -g root ip-receive.sh /usr/local/sbin/sirus-ip-receive
useradd -r -M -d /nonexistent -s /bin/sh sirusip
printf 'sirusip ALL=(root) NOPASSWD: /usr/local/sbin/sirus-ip-apply ""\n' > "$tmp"
visudo -cf "$tmp"
install -m 0440 -o root -g root "$tmp" /etc/sudoers.d/sirus-ip-sync
install -m 0644 -o root -g root ip-sync.service /etc/systemd/system/sirus-ip-sync.service
/usr/sbin/sshd -t -f /etc/ssh/sirus-ip-sync/sshd_config
systemctl daemon-reload
systemctl enable --now sirus-ip-sync
systemctl is-active --quiet sirus-ip-sync
# Add only the new independent endpoint after daemon validation.
if ! ufw allow 22422/tcp comment sirus-ip-sync-transport; then
  systemctl disable --now sirus-ip-sync
  echo 'STOP: transport firewall change failed; normal SSH retained'
  exit 1
fi
echo 'PASS dedicated endpoint installed. Verify client before relying on it.'
echo 'Pin this dedicated server host key on the CLIENT, via trusted current console:'
cat /etc/ssh/sirus-ip-sync/hostkey.pub
ssh-keygen -lf /etc/ssh/sirus-ip-sync/hostkey.pub
