#!/usr/bin/env bash
# Gentoo only. Adds services without changing sirus-ai, RAID, or the existing Gentoo tunnel.
set -Eeuo pipefail
fail(){ echo "FAIL: $*" >&2; exit 1; }
mode="${1:---check}"
[[ $# -eq 1 && ( "$mode" == --check || "$mode" == --plan || "$mode" == --install || "$mode" == --activate ) ]] || fail 'Usage: bash gentoo/install.sh --check|--plan|--install|--activate'
base="$(cd "$(dirname "$0")/.." && pwd)"
[[ -f "$base/gentoo/input_server.py" && -f "$base/gentoo/tunnel.py" ]] || fail 'Missing bundle files'
# Keep fresh installations aligned with the runtime research dependencies.
runtime_modules=(deterministic_math.py input_server.py knowledge.py tunnel.py research_loop.py continuous_research.py research_evidence.py research_admin_auth.py research_archive.py research_cold_history.py manual_rag.py manual_relationships.py manual_relationship_index.py manual_relationship_context.py manual_relationship_compare.py manual_procedure_dependencies.py procedure_review_queue.py procedure_discovery.py procedure_review_admin.py equipment_attestation.py relationship_scheduler.py feasibility_review.py web_source_summary.py web_research.py live_web_search.py local_google_index.py manual_summary.py reviewed_specification.py reviewed_spec_receipt.py reviewed_training_candidates.py)
for file in "${runtime_modules[@]}"; do
  [[ -f "$base/gentoo/$file" && ! -L "$base/gentoo/$file" ]] || fail "Missing runtime module: $file"
done
python3 -B - "$base/gentoo" "${runtime_modules[@]}" <<'PY'
import ast, pathlib, sys
root=pathlib.Path(sys.argv[1])
for name in sys.argv[2:]:
    ast.parse((root/name).read_text(encoding="utf-8"))
sys.path.insert(0,str(root))
import input_server, procedure_review_admin, reviewed_spec_receipt, reviewed_training_candidates
PY
[[ "$mode" == --check ]] && { echo 'PASS Gentoo AI components compile (no system changes)'; exit 0; }
[[ "$(id -u)" == 0 ]] || fail 'Gentoo root required'
[[ -f /etc/gentoo-release ]] || fail 'Not a Gentoo host'
[[ -f /etc/sirus-gentoo-node/tunnel.json ]] || fail 'Existing Gentoo tunnel configuration not found'
gpu_only="${SIRUS_GPU_ONLY:-0}"
[[ "$gpu_only" == 0 || "$gpu_only" == 1 ]] || fail 'SIRUS_GPU_ONLY must be 0 or 1'
if [[ "$mode" != --activate ]]; then
  if [[ "$gpu_only" == 1 ]]; then
    [[ -f /etc/init.d/sirus-ai-amd && -f /etc/init.d/sirus-ai-amd2 ]] ||
      fail 'Both independent AMD services required for GPU-only mode'
    [[ ! -e /etc/init.d/sirus-ai ]] || fail 'Review existing CPU service before selecting GPU-only mode'
    for port in 18487 18488; do
      curl -fsS --max-time 5 "http://127.0.0.1:$port/health" >/dev/null ||
        fail "GPU worker $port is not healthy"
    done
  else
    [[ -f /etc/init.d/sirus-ai ]] || fail 'Existing CPU service missing; for dual AMD use SIRUS_GPU_ONLY=1'
  fi
fi
command -v ssh-keygen >/dev/null || fail 'OpenSSH client required'
command -v rc-service >/dev/null || fail 'OpenRC required'
command -v curl >/dev/null || fail 'curl required'
if [[ "$mode" == --plan ]]; then
  if [[ "$gpu_only" == 1 ]]; then
    echo 'GPU-only: RX 590 interactive worker 18487 and eligible second AMD worker 18488; CPU inference disabled.'
  else
    echo 'Keep original CPU service on Gentoo 127.0.0.1:18482 unchanged.'
  fi
  echo 'Create input API at Gentoo 127.0.0.1:18082; output forward on Gentoo 127.0.0.1:18084.'
  echo 'Two new independently supervised SSH connections to Ubuntu, both using existing PINNED SSH host key.'
  echo 'Input:  -R Ubuntu:127.0.0.1:18485 -> Gentoo:127.0.0.1:18082'
  echo 'Output: -L Gentoo:127.0.0.1:18084 -> Ubuntu:127.0.0.1:18483'
  echo 'No existing tunnel, CPU service, GPU driver, RAID or firewall is changed.'
  echo 'New private keys and output shared secret will be created; tunnel activation is a separate step.'
  exit 0
fi
app=/opt/sirus-ai-dual
conf=/etc/sirus-ai-dual
storage=/var/lib/sirus-ai-dual
if [[ "$mode" == --install ]]; then
  for file in "$conf/input_ed25519" "$conf/output_ed25519" "$conf/secret" /etc/init.d/sirus-ai-input /etc/init.d/sirus-ai-input-tunnel /etc/init.d/sirus-ai-output-tunnel; do
    [[ ! -e "$file" && ! -L "$file" ]] || fail "Existing installation file would be overwritten: $file"
  done
  [[ ! -e "$app" ]] || fail "Existing app directory $app; review before reinstallation"
  id sirusai >/dev/null || fail 'Existing sirusai user missing'
  install -d -m 0755 "$app" "$app/gentoo"
  for file in "${runtime_modules[@]}"; do
    install -o root -g root -m 0644 "$base/gentoo/$file" "$app/gentoo/$file"
  done
  runuser -u sirusai -- python3 -B "$app/gentoo/input_server.py" --help >/dev/null ||
    fail 'Installed input service cannot import its runtime dependencies'
  install -d -o root -g root -m 0711 "$conf"
  install -d -o sirusai -g sirusai -m 0700 "$storage"
  ssh-keygen -q -t ed25519 -N '' -C sirus-ai-in -f "$conf/input_ed25519"
  ssh-keygen -q -t ed25519 -N '' -C sirus-ai-out -f "$conf/output_ed25519"
  python3 - "$conf/secret" <<'PY'
import os,secrets,sys
fd=os.open(sys.argv[1],os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
with os.fdopen(fd,'w') as file: file.write(secrets.token_hex(32)+'\n')
PY
  chown sirusai:sirusai "$conf/secret"
  chmod 0600 "$conf/secret" "$conf/input_ed25519" "$conf/output_ed25519"
  python3 - "$conf/tunnel.json" <<'PY'
import json,sys
src=json.load(open('/etc/sirus-gentoo-node/tunnel.json'))
for key in ('host','ssh_port','known_hosts'):
    if key not in src: raise SystemExit('Missing existing tunnel field '+key)
config={'host':src['host'], 'ssh_port':src['ssh_port'], 'known_hosts':src['known_hosts'],
        'input_identity':'/etc/sirus-ai-dual/input_ed25519',
        'output_identity':'/etc/sirus-ai-dual/output_ed25519'}
with open(sys.argv[1],'x') as f: json.dump(config,f,indent=2)
PY
  chmod 0600 "$conf/tunnel.json"
  cat > /etc/init.d/sirus-ai-input <<'RC'
#!/sbin/openrc-run
name="SirusSofts AI durable input queue"
supervisor=supervise-daemon
command="/usr/bin/python3"
command_args="/opt/sirus-ai-dual/gentoo/input_server.py --db /var/lib/sirus-ai-dual/input.sqlite3 --secret /etc/sirus-ai-dual/secret --gpu-percent 90 --workers 2"
command_user="sirusai:sirusai"
respawn_delay=5
respawn_period=30
respawn_max=0
depend() { need net; after sirus-ai; }
RC
  cat > /etc/init.d/sirus-ai-input-tunnel <<'RC'
#!/sbin/openrc-run
name="SirusSofts AI persistent INPUT SSH tunnel"
supervisor=supervise-daemon
command="/usr/bin/python3"
command_args="/opt/sirus-ai-dual/gentoo/tunnel.py --channel input"
respawn_delay=5
respawn_period=30
respawn_max=0
depend() { need net; }
RC
  cat > /etc/init.d/sirus-ai-output-tunnel <<'RC'
#!/sbin/openrc-run
name="SirusSofts AI persistent OUTPUT SSH tunnel"
supervisor=supervise-daemon
command="/usr/bin/python3"
command_args="/opt/sirus-ai-dual/gentoo/tunnel.py --channel output"
respawn_delay=5
respawn_period=30
respawn_max=0
depend() { need net; }
RC
  chmod 0755 /etc/init.d/sirus-ai-{input,input-tunnel,output-tunnel}
  if [[ "$gpu_only" == 1 ]]; then
    sed -i 's/--gpu-percent 90/--gpu-percent 100 --gpu-only --interactive-amd2/; s/after sirus-ai;/after sirus-ai-amd sirus-ai-amd2;/' /etc/init.d/sirus-ai-input
    install -o root -g root -m 0644 /dev/null "$conf/amd2-research.enabled"
  fi
  rc-service sirus-ai-input start
  healthy=0
  for i in $(seq 1 15); do
    if curl -fsS --max-time 5 http://127.0.0.1:18082/api/in/health >/dev/null 2>&1; then
      healthy=1; break
    fi
    sleep 2
  done
  if [[ "$healthy" != 1 ]]; then
    rc-service sirus-ai-input stop || true
    fail 'Input queue not ready; installed files retained for diagnosis, autostart not enabled'
  fi
  rc-update add sirus-ai-input default
  echo 'PASS Gentoo input queue staged and HTTP health verified.'
  echo 'NEW public SSH keys (safe to share with Ubuntu administrator):'
  cat "$conf/input_ed25519.pub" "$conf/output_ed25519.pub"
  echo 'Securely copy TWO .pub files and /etc/sirus-ai-dual/secret to Ubuntu /root/.'
  echo 'Then run the Ubuntu installer BEFORE activating the new tunnels.'
  exit 0
fi
[[ "$mode" == --activate ]] || fail 'Unexpected mode'
for f in "$conf/tunnel.json" "$conf/secret" /etc/init.d/sirus-ai-input-tunnel /etc/init.d/sirus-ai-output-tunnel; do
  [[ -f "$f" ]] || fail "Required file missing: $f"
done
python3 "$app/gentoo/tunnel.py" --channel input --check
python3 "$app/gentoo/tunnel.py" --channel output --check
rc-service sirus-ai-input-tunnel start || fail 'Input tunnel failed to start'
rc-service sirus-ai-output-tunnel start || fail 'Output tunnel failed to start'
healthy=0
for i in 1 2 3 4 5; do
  if curl --silent --fail --max-time 4 http://127.0.0.1:18084/api/out/health | grep -q '"status": "ok"'; then
    healthy=1; break
  fi
  sleep 2
done
[[ "$healthy" == 1 ]] || fail 'Output tunnel did not reach Ubuntu gateway; inspect service logs before enabling autostart'
rc-update add sirus-ai-input-tunnel default
rc-update add sirus-ai-output-tunnel default
echo 'PASS independent persistent INPUT and OUTPUT tunnels enabled with keepalives.'
