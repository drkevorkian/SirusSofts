#!/usr/bin/env bash
set -euo pipefail
umask 027
[[ $EUID == 0 ]] || { echo 'Run with sudo'; exit 1; }
. /etc/os-release
[[ ${ID:-} == ubuntu ]] || { echo 'Ubuntu required'; exit 1; }
[[ ${1:-} == --apply ]] || { echo 'Plan: install nginx and unattended-upgrades; configure empty HTTP decoy and metadata logs. Run with --apply on a dedicated VPS.'; exit 0; }
apt-get update
apt-get install -y nginx unattended-upgrades
cat > /etc/nginx/conf.d/sirus-decoy-log.conf <<'CONF'
log_format sirus_decoy escape=json '{"time":"$time_iso8601","source":"$remote_addr","method":"$request_method","status":$status,"bytes":$body_bytes_sent}';
CONF
cat > /etc/nginx/sites-available/sirus-decoy <<'CONF'
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name sirussofts.org www.sirussofts.org;
    server_tokens off;
    access_log /var/log/nginx/sirus-decoy.log sirus_decoy;
    error_log /var/log/nginx/sirus-decoy-error.log crit;
    client_max_body_size 1k;
    client_header_timeout 10s;
    client_body_timeout 10s;
    location / { return 404; }
}
CONF
if [[ -L /etc/nginx/sites-enabled/default ]]; then unlink /etc/nginx/sites-enabled/default; fi
ln -sfn /etc/nginx/sites-available/sirus-decoy /etc/nginx/sites-enabled/sirus-decoy
nginx -t
systemctl enable --now nginx
systemctl reload nginx
systemctl enable --now apt-daily-upgrade.timer
printf '%s\n' 'HTTP decoy ready. Configure DNS for .org only; keep production .com unchanged.' 'Restrict SSH at the IONOS firewall to your administration IP. Allow TCP 80. HTTPS is not configured.' 'Inspect logs: sudo tail -f /var/log/nginx/sirus-decoy.log'
