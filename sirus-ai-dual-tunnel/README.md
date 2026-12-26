# SirusSofts AI — independent persistent input and output tunnels

**Status:** installable, locally tested package; **not deployed to either live server**. Nothing in this bundle changes your running CPU `sirus-ai` service unless an operator explicitly runs an installer. Neither your existing Gentoo web tunnel nor `/Gentoo/live` is replaced. No command-line text editing is required.

## Intended end-to-end topology

```text
 Browser: https://sirussofts.com/Gentoo/AI/
       |
       | HTTPS + independent HTTP Basic authentication
       v
 Ubuntu VPS (Hestia Nginx; existing domain and certificate)
       |  /Gentoo/AI/ → 127.0.0.1:18483 (static chat UI + SSE result reader)
       |
       |  /Gentoo/AI/api/in/* → 127.0.0.1:18485 (INPUT SSH -R listening on Ubuntu)
       |     [SSH connection 1: restricted user sirus-ai-in, keepalive 15s]
       |                       |
       |                       v
       |             Gentoo 127.0.0.1:18082: durable task queue
       |                       |      ↳ NVIDIA CUDA:127.0.0.1:18486 (optional)
       |                       |      ↳ AMD Vulkan: 127.0.0.1:18487 (optional)
       |                       |      ↳ CPU llama:  127.0.0.1:18482 (existing)
       |                       v
       |             Gentoo SQLite durable output queue
       |                       |
       |                       v
       |             Gentoo 127.0.0.1:18084 (OUTPUT SSH -L)
       |     [SSH connection 2: restricted user sirus-ai-out, keepalive 15s]
       |                       |
       v                       v
 Ubuntu 127.0.0.1:18483: authenticated private result collector
       |
       v
 Browser SSE over HTTPS: completed answer and GPU/CPU worker indicator
```

Both SSH connections **originate on Gentoo** because it is behind NAT/Starlink. The connections serve opposite **application directions**: requests flow *into* Gentoo over `-R`, responses are pushed *out* from Gentoo over `-L`. They are distinct SSH processes, credentials, ports, and OpenRC services. Both use the existing independently pinned Ubuntu SSH Ed25519 host key; **no `StrictHostKeyChecking=no`**.

Each tunnel has `ServerAliveInterval=15`, `ServerAliveCountMax=3`, `ExitOnForwardFailure=yes`, bounded reconnect backoff (up to 60s), and OpenRC supervision with `respawn_period=30`. A signed output heartbeat travels across the actual OUTPUT tunnel every 15 seconds and the frontend reports it offline if no heartbeat is received for 40 seconds. The Ubuntu output receiver itself is supervised by systemd. Gentoo persists each job and undelivered result in SQLite and retries delivery until the receiving gateway acknowledges it. **No tunnel can stay physically open during a power/network outage**; the goal is automatic recovery and no loss of completed results, not impossible zero-interruption guarantees.

Output delivery accepts an identical replay of a retained job/sequence as a
normal acknowledgement. A differing kind, content or worker returns HTTP 409
without changing the original event or acknowledging the sender's pending row.
The sender also verifies that its selected local event is still the same when
recording the acknowledgement. A conflict is degraded delivery, not job failure
or permission to discard history; inspect both retained records privately before
recovery. Upgrade and verify the receiver first, then the separately reviewed
sender, when approved; the successful acknowledgement format is unchanged.

### Important limitations

- **Not publicly accessible until installed and tested**. A created frontend is not a live production deployment.
- This first version uses an **independent Nginx Basic Auth** login named `sirusadmin` (you choose its password interactively), not the CMS admin session. Do not remove authentication.
- Conversations are saved **locally in the browser**. The SQLite output receiver retains response events; browser-side conversation history does not yet sync across computers.
- The model answer is delivered after each inference finishes, not token-by-token. The output event channel itself uses server-sent events and heartbeat comments.
- GPU workers are optional, require working Gentoo NVIDIA CUDA and AMD Vulkan drivers/tools, and must be validated before being enabled. With GPU workers online, the *task router* targets GPU for 90% of auto-selected jobs, not a guaranteed 90% GPU utilization or GPU FLOPs. GPU offload layers are adjustable in the generated worker services through script changes only after testing. Existing CPU service is the always-available fallback if the model is running.
- The same 7B model can run on CPU, NVIDIA and AMD independently if both GPU backends succeed. They do **not** combine VRAM. RTX/GTX cooling, GPU driver support, power supply and VRAM headroom require live checks.
- Operators should first perform deployment on a test/staging instance or maintenance window, review sshd/Hestia changes, have a separate working SSH session and IONOS rescue console available, and use the rollback copy if needed.

## 1 — Stage the reviewed bundle on Gentoo

Download the ZIP and extract it normally in your preferred graphical file manager. Copy the folder onto Gentoo, or use the SirusSofts feature branch when this bundle has been incorporated into the repository. On Gentoo, in the extracted folder:

```bash
bash gentoo/install.sh --check
sudo bash gentoo/install.sh --plan
sudo bash gentoo/install.sh --install
```

The installer requires the currently running `sirus-ai` and `/etc/sirus-gentoo-node/tunnel.json` from the existing deployment. It creates two new keypairs, a 32-byte random secret, a durable input queue and three OpenRC services. It starts the input service, but **does not open either new tunnel or change existing services yet**. The Gentoo model stays at `127.0.0.1:18482`.

The new keys and token are in `/etc/sirus-ai-dual/` (mode-protected). **Transfer only the two `.pub` files and the `secret`, never either private SSH key.** For example, using already-authorized administrator SSH from Gentoo and the already pinned host key:

```bash
sudo scp -o StrictHostKeyChecking=yes \
  -o UserKnownHostsFile=/etc/sirus-gentoo-node/tunnel_known_hosts \
  /etc/sirus-ai-dual/input_ed25519.pub \
  /etc/sirus-ai-dual/output_ed25519.pub \
  /etc/sirus-ai-dual/secret \
  root@74.208.40.187:/root/
```

If root SSH login is disallowed, transfer to an authorized administrative account using its approved host-key verification and then move the three files to `/root/` on Ubuntu using `sudo`. Do not weaken SSH validation or paste private keys into chat.

## 2 — Stage the same reviewed bundle on Ubuntu (Hestia VPS)

Place the same extracted folder (or the reviewed pinned Git revision) on Ubuntu. In that folder:

```bash
bash ubuntu/install.sh --check
sudo bash ubuntu/install.sh --plan
sudo bash ubuntu/install.sh --install
```

The Ubuntu installer checks for Hestia ownership of `sirussofts.com`, validates the two public keys, checks the shared output token, creates independent restricted `sirus-ai-in` and `sirus-ai-out` SSH users, and creates a **private backup** of `/etc/ssh/sshd_config` before appending dedicated `Match User` restrictions. It validates SSH before reloading it. It also creates a service for the Ubuntu output receiver, protected `htpasswd` credentials (entered without echoing), and *only* two domain-owned Nginx route fragments:

- `nginx.ssl.conf_sirusai` maps `/Gentoo/AI/` to the local frontend/output receiver and `/Gentoo/AI/api/in/` to the separate **input** tunnel.
- `nginx.conf_sirusai` redirects HTTP requests for the AI path to HTTPS. The private ingest path under `/Gentoo/AI/internal/` is explicitly denied from the web.

The existing `/Gentoo/`, `/Gentoo/live`, CMS, TLS certificates, original `sirus-tunnel` account, Hestia firewall, and web domains are not intentionally modified. Hestia must actively include the custom fragments; the installer checks that with `nginx -T` before reloading.

**Authentication username:** `sirusadmin`. The password is set during the Ubuntu install. Do not put it in command history or GitHub.

## 3 — Start both persistent SSH tunnels on Gentoo

After Ubuntu's installer reports PASS:

```bash
sudo bash gentoo/install.sh --activate
sudo rc-service sirus-ai-input status
sudo rc-service sirus-ai-input-tunnel status
sudo rc-service sirus-ai-output-tunnel status
```

Activation verifies the locally pinned SSH key configuration, starts two independent keepalive connections, checks connectivity to the Ubuntu **output receiver** through the actual `-L` path, and registers both OpenRC services for boot. If the output path cannot be reached, autostart is not enabled until it is fixed.

Verification:

On **Gentoo**:

```bash
curl -fsS http://127.0.0.1:18082/api/in/health
curl -fsS http://127.0.0.1:18084/api/out/health
```

On **Ubuntu**:

```bash
curl -fsS http://127.0.0.1:18485/api/in/health
curl -fsS http://127.0.0.1:18483/api/out/health
curl -I https://sirussofts.com/Gentoo/AI/
```

The unauthenticated HTTPS `curl -I` should receive a `401` Basic-auth challenge; the browser prompts for a username and password. Open the intended UI at **https://sirussofts.com/Gentoo/AI/**. Both input/output connection indicators should become healthy; CPU availability is separate. Never expose `127.0.0.1:18482` from Gentoo or `127.0.0.1:18485` and `127.0.0.1:18483` from Ubuntu as public listeners.

## 4 — Optional independent NVIDIA and AMD inference workers

On Gentoo, after the dual-tunnel base system works:

```bash
sudo bash gentoo/gpu-workers.sh --check
sudo bash gentoo/gpu-workers.sh --plan
sudo bash gentoo/gpu-workers.sh --build-nvidia
sudo bash gentoo/gpu-workers.sh --enable-nvidia
sudo bash gentoo/gpu-workers.sh --build-amd
sudo bash gentoo/gpu-workers.sh --enable-amd
sudo bash gentoo/gpu-workers.sh --status
```

Each backend is built into its **own CMake build directory**, not the running CPU build. Missing NVIDIA `nvcc`/`nvidia-smi` or Vulkan ICD/tooling fails before proceeding; the script **does not** install or alter drivers on its own. CUDA selects `CUDA0`; Vulkan enumerates devices and selects a `VulkanN` whose description is AMD/Radeon to avoid accidentally using the NVIDIA GPU through Vulkan. NVIDIA starts conservatively at 16 offloaded layers because the GTX 1660 has 6 GB VRAM; AMD requests 99 offloaded layers but may need a smaller setting if the RX 590 runs out of memory. Check the log and device list before increasing offload.

The model can be present in three inference processes on separate ports, and RAM/VRAM/power must be monitored. If neither GPU is online, the frontend continues to use the existing CPU model. **The 90% setting applies to the dispatch of jobs when a GPU worker is available**, rather than a hard CPU/GPU load limiter.

## Local validation performed before packaging

```bash
python -m unittest discover -s tests -v
for f in gentoo/install.sh gentoo/gpu-workers.sh ubuntu/install.sh; do bash -n "$f"; done
python -m py_compile gentoo/input_server.py gentoo/tunnel.py ubuntu/gateway.py
```

The tests exercise the router, SSH tunnel construction with separate identities/forward directions and keepalives, and an end-to-end simulated inference/outage/recovery path in which Gentoo stores a completed answer while output is disconnected and replays the queued result after the receiver returns. This is not a substitute for live GPU-driver, OpenRC, Hestia or actual network testing.

## Cleanup/rollback planning

No existing service is overwritten. If you want to roll back the *new* integration, disable and stop the three new Gentoo services (`sirus-ai-input`, `sirus-ai-input-tunnel`, `sirus-ai-output-tunnel`), stop the two optional GPU workers, and disable the new Ubuntu `sirus-ai-gateway` service. Ubuntu's installer prints a private sshd backup path; restore it only after reviewing it and validating SSH access. Remove **only** the newly added `nginx.conf_sirusai` and `nginx.ssl.conf_sirusai` Hestia includes, run `nginx -t`, then reload Nginx. Do not delete the existing Gentoo dashboard, Live WebSocket, original SSH tunnel or CPU model. Keep SQLite state backups if you want task recovery.

## Existing Ubuntu installations with port 18482 collision

If Ubuntu already has `sirus-live-socket.service` bound to `127.0.0.1:18482`, DO NOT restart or remove that service. The new AI INPUT tunnel uses Ubuntu `127.0.0.1:18485` instead; Gentoo's existing CPU inference server remains on its OWN loopback `127.0.0.1:18482`. On an Ubuntu installation that stopped after provisioning SSH/accounts because of the earlier collision, use the reviewed `ubuntu/repair-input-port-18485.sh --check` and `--apply` script after fetching this commit. It changes only the AI SSH input user's forwarding restrictions and the AI HTTPS Nginx include. Then on Gentoo, install the updated `gentoo/tunnel.py` into `/opt/sirus-ai-dual/gentoo/tunnel.py` and restart ONLY `sirus-ai-input-tunnel`. Do not rerun the guarded first-time `--install` scripts.

## Offline specialist knowledge (optional)

The new `gentoo/knowledge.py` module reads a local, approved CMS JSONL knowledge export and injects source-cited references at each request boundary. It is OFF unless the input server is given `--knowledge-file /absolute/private/path.jsonl` (or `SIRUS_AI_KNOWLEDGE_FILE`). The web composer now allows Auto, Coding, Physics or Time specialization independent of CPU/GPU selection. No source file is transmitted to external sites. See `../docs/SIRUS_AI_KNOWLEDGE_TRAINING.md`. Existing installations require a separately reviewed, backed-up upgrade; the original installer does not overwrite deployed services.

## Continuous autonomous research (source-only, operator opt-in)

The Gentoo input router now contains `continuous_research.py`, `research_evidence.py`, and `research_admin_auth.py`. They extend — do not replace — the existing local-only manual research loop, chat queue and private SQLite database. Default research state is disabled; source inventory, section revisions, leases, review histories and cycle checkpoints survive process restart. Evidence comparisons use exact source-extracted measurements and explicit administrator-defined applicability keys, not repeated model outputs.

New private controller and evidence GET/POST endpoints require a request-specific HMAC, timestamp and replay-protected nonce, separate from the existing SSH tunnel/output key. The Gentoo file is `/etc/sirus-ai-dual/research-admin.key` (exactly 32 binary bytes, regular file, no symlink, 0600, service-account readable). CMS has a matching private file outside the website root; it signs only allowlisted routes. The key is not generated, exported or committed by source updates. Without it, new administrator operations fail closed.

The reviewed **in-place** Gentoo upgrade now bundles all three modules. Review the pinned SHA, consistent private SQLite snapshot, SSD mount and [deployment plan](../docs/CONTINUOUS_RESEARCH_DEPLOYMENT.md) before a separately authorized apply. This code change does not restart local GPU/model services, train adapters, publish source text, or install anything automatically.


### Research progress, targeted cycles, and private history (source-only)

The private `cr_results` ledger now stores measured per-inference durations and output character counts. Source-cycle completion is committed immediately after its last successful pass. Recently revised or newly eligible sections join a durable `new_only` targeted cycle without reprocessing unchanged work ahead of the configured full revisit interval. Existing cycles and drafts survive additive SQLite migrations. The reported throughput estimate excludes source reads, queueing, retries, GPU contention, and worker allocation; it is not a measured tokens/second rate.

The dispatcher no longer re-materializes an unchanged research catalog on every claim and completion. An additive SQLite dirty marker is invalidated transactionally when source or section identity/eligibility changes, and indexed cycle-existence checks retain immediate completion. Claims still validate current eligibility, concurrency, interactive demand, resource limits and lease fencing. A disposable 309,000-job fixture measured claim plus finish at 4.362 seconds before and 0.810 seconds after (one synthetic paired measurement, not a Gen Two GPU benchmark). The existing average inference latency covers all measured passes; the last-hour completed count is a separate window. Do not infer GPU idle time from those different windows. Native throughput, source reads and inventory contention must be measured after updating the installed controller.

The Gentoo input worker accepts an additional **HMAC-authenticated** local-only history route, `POST /api/in/research/continuous/history`. It takes a validated original source ID and bounded pass offset; returns paginated private unreviewed draft history and job state metadata. The CMS `/admin/ai` displays the page history and offers an explicitly requested JSON report download of the selected eight passes. No report is written to a public directory or automatically approved, published, or used to train model weights. Because reports include raw draft notes, operators must handle them as private and possibly sensitive.

Before deployment, follow [the reviewed in-place deployment and acceptance procedure](../docs/CONTINUOUS_RESEARCH_DEPLOYMENT.md). The new signed route depends on the previously specified private 32-byte key on both hosts. No server changes were performed by these commits.


### Conservative local GPU memory admission (source-only)

Gentoo continuous research now reports logical CPU count, CPU load and host MemAvailable plus available AMD VRAM usage from Linux amdgpu DRM sysfs and NVIDIA memory usage from the fixed local `/usr/bin/nvidia-smi` binary (a one-second subprocess timeout, no shell/network). Unsupported or missing driver counters remain **unknown**, never guessed to be free. The administrative VRAM threshold is opt-in and disabled by default (`min_gpu_free_mib=0`). When nonzero, research must select a specific `amd` or `nvidia` worker, and all observed GPUs for that backend must report sufficient free VRAM. Missing metrics, low VRAM, `auto` or CPU target deny new background leases. The metric is a point-in-time estimate and is **not** a VRAM reservation, inference-preemption control, or interactive-latency guarantee. Probe work occurs outside the private SQLite claim write transaction; ordinary chat and existing worker routing remain unchanged.


### Targeted cancellation, lifecycle auditing, and reviewed quote feed (source only)

An authenticated CMS administrator can cancel one queued or leased continuous-research job through the existing signed control endpoint. The admin form requires an explicit cancellation confirmation, and the backend validates the real CMS administrator identity and fixed-format job ID. A canceled job fences its old lease and retains prior checkpoints. Global Resume will not silently revive it, but a later full revisit cycle may schedule the same source again under a different job ID. **Cancellation does not kill an already-running model request.**

Lease heartbeat, result completion, failure reporting and inference-attempt admission
now check expiration after acquiring the SQLite write transaction. A worker whose
lease has expired can neither renew it nor publish a success or failure, even if
the write transaction waited for another writer. The existing scheduler alone
records the expired lease and applies its retry/backoff policy. This does not
cancel a previously started inference or guarantee restart/driver stability;
the operator's existing review and resource controls are unchanged.

The private research audit now records new job creation, claims, successful pass checkpoints, retries and terminal failures, stop/resume transitions, source supersession and administrator-attributed cancellation. Append-only SQLite triggers forbid editing/deleting audit events and cancellation entries. The existing signed source-history route offers separate pagination for pass outputs (eight per page) and audit events (20 per page); the CMS admin can inspect both and explicitly download a bounded private JSON report. Earlier events are preserved but missing historical transitions cannot be reconstructed. These records grow indefinitely until a separately approved retention and archive plan is implemented. They are **not** sanitized/public/training exports.

The CMS evidence panel additionally shows a dedicated, bounded human-supported source-quotation feed, excluding current non-supported and stale records. Support documents a checked original quotation, not independent correctness or service-procedure safety.


### Private SQLite snapshot and workload growth limits (source only)

A new trusted-operator CLI at `gentoo/research_archive.py` supports explicit `create`, `verify`, and `restore-copy` actions for the **entire** private Gentoo input SQLite database. SQLite's online backup API captures committed WAL writes into a separate mode-0600 snapshot in an explicitly private mode-0700 directory. SHA-256, SQLite integrity and fixed-table row counts are checked; a private manifest is published with the snapshot. It never overwrites an existing recovery file, deletes history or restarts a service. Its copy includes private chat and unreviewed model text, and is **not encrypted**; do not place it under a web root or in Git. PDF-ingest data and Ubuntu CMS storage require separate backups. See `docs/CONTINUOUS_RESEARCH_DEPLOYMENT.md` for the manual command and restore cautions.

The source now supports an opt-in `max_database_mib` growth limit (0 disables), measured from main input SQLite + WAL + SHM bytes. Once the threshold is met, **new background research scheduling is blocked** while existing chat and in-flight inference remain unaffected. The limit does not preempt, guarantee disk space or prune the database. Private process-RSS, host-RAM, queue and DB-footprint samples are recorded by minute with diagnostic retention limited to seven days; immutable research evidence/audit rows are never pruned. Previously completed unchanged revisions are deprioritized relative to new/revised work of the same administrator priority on full-cycle revisits. This is source code only and requires separate live acceptance.


### Verified cold-history lookup and offline retention preview (source only)

The separate trusted-operator `gentoo/research_cold_history.py` CLI can check a private directory of up to 64 sealed full SQLite snapshots, locate an exact historical PDF/research source or job, page through original-source pass hashes and independent audit events, and inspect historical human claim revisions with their original quote SHA, reviewer and applicability. Every operation verifies the snapshot's SHA-256, schema/counts and SQLite integrity before opening it `mode=ro&immutable=1`. Search over full snapshots does not count duplicate pass rows as independent source evidence. Generated research text is omitted unless a terminal operator explicitly supplies `--include-private-drafts`; that flag prints private unreviewed output and must not be used in shared terminal/log contexts. No HTTP route, remote service, model call or training export is created.

The CLI's metadata-only `retention-preview` counts old-revision completed-cycle research jobs eligible for *further examination*, but always sets `pruning_permitted=false`. It is not a safe-deletion or reclaimable-space estimate. Historical archives remain full copies and still grow storage; selective offload, bounded archive storage, retrieval integration, independent source-PDF backups and live restore tests are open requirements. The Gentoo in-place upgrade script allows both offline utilities to be copied only after its normal approved pinned-commit and interactive confirmation gates; no live upgrade has been performed by source commits. See `docs/CONTINUOUS_RESEARCH_DEPLOYMENT.md` for examples and privacy cautions.


### Parallel local inference pool (source increment)

Continuous research now uses one dispatcher per configured Gentoo CPU, AMD and NVIDIA model endpoint. The existing `auto` target selects all healthy local endpoints carrying the selected model, with one research lease per worker and one in-process inference lock per endpoint. Configure background concurrency to 3 to use all three; explicit targets remain single-device. The default and existing administrator choices are not silently changed. Offline workers skip claims. Existing global admission limits, including chat queue budget, RAM, power, and explicit-GPU VRAM gating remain effective. A nonzero minimum GPU VRAM gate still requires an explicit GPU target, so auto is deliberately blocked with that gate enabled. In-flight research is not preempted; new passes are deferred according to the chat queue limit. No Mac or Ubuntu inference endpoint is added: Mac PDF extraction staging and broker health/self-test jobs are not LLM research inference. Requires a tested in-place Gentoo router upgrade and live validation of all three workers.


### Optional fourth research endpoint

See [Mac private inference enrollment](../mac-node/README.md#private-mac-cpu-inference-worker-opt-in-separate-from-heartbeat). Gentoo admits a fourth endpoint at fixed localhost port 18588 only with a root-owned opt-in marker and a healthy matching model. The Mac uses a dedicated restricted SSH reverse forward directly to Gentoo, not the public CMS broker. `auto` plus concurrency 4 distributes distinct research leases to all four healthy endpoints; Mac is research-only. Private source excerpts cross the authenticated tunnel only after operator enrollment. All results remain unreviewed and checkpointed in Gentoo. Actual Mac CPU throughput and thermal behavior remain unverified.

### Revisioned derived manual search index (local staging candidate)

The optional local `manual_rag.py --sync --index-revision COMMIT` selects
a separate fixed sibling filename using an exact 40-character lowercase source
commit. The matching router startup flag is `--manual-index-revision COMMIT`.
The operator must stage the candidate first. For an explicit revision the router
requires an existing readable index schema before initializing its queue.
The selected path is shared by interactive approved-manual retrieval and the
background FTS synchronization loop, not adjustable by HTTP submissions.
Without these flags the original default index path and behavior remain intact.

Use only in a disposable fixture until effective service-user permissions,
mount identity, integrity, disk space and quiesced OpenRC activation/rollback
have been qualified. Do not rename/copy an active SQLite database or WAL.
The other derived relationship index and review queue remain separate and
unchanged. Staging and verification are separate updater modes; no live switch
is included in this candidate.

The optional staging preflight is
`python3 -B manual_rag.py --preflight-index --index-revision COMMIT --minimum-free-bytes BYTES`
run as the existing inference service account, not root. Supply a minimum
free-space budget based on the measured corpus and previous index, including
room for growth and WAL. It checks existing permissions and read-only SQLite
schema access, index directory/sidecars and available space; it does not grant
ACLs or build the index. SQLite may maintain its WAL coordination sidecars.
The space check is a point-in-time lower bound, not a guarantee the build fits.
Permissions can change after preflight; recheck before actual activation.

After building, `python3 -B manual_rag.py --verify-index --index-revision COMMIT`
checks SQLite quick-check results, approved document revisions and consistency of
FTS/part row mappings before considering a candidate for activation. Run it
under the same service account; it fails closed if the source approval set has
changed. This is point-in-time structural validation, not a content attestation
or guarantee that a concurrent source update cannot occur. Runtime retrieval
continues to revalidate approval state. Do not switch the running service
until the installer and real quiesced rollback path have been qualified.

### Staged index operator verification (offline candidate)

The reviewed clean checkout must match the full approved commit. The
`gentoo/upgrade-in-place.sh --stage-index` mode builds a separate index as the
existing service user. `--check-staged-index` reuses that same source, commit
and user to verify an existing candidate; it does not build, select, restart,
or grant permissions. The required source and mount prerequisites are the same
as for staging. The root-level FTS capability probe uses only the isolated
system SQLite library, not checkout code. A successful check does **not**
authorize activation.

The legacy `--apply` path refuses if an explicit index selection marker exists
(including a malformed or dangling marker). It is not the staged activation
or recovery path. Do not remove a marker to work around the refusal. Use only
the separately qualified staged transaction once an actual OpenRC adapter and
target recovery procedure have been verified.

### Optional Windows chat beside the Mac

The default Mac-only launcher is unchanged. An explicitly enrolled Windows
endpoint can be selected for ordinary chat in that launcher with all three
options: `--windows-chat-cert`, `--windows-chat-key-file`, and
`--windows-chat-ready-file`. The only Windows destination is
`https://127.0.0.1:18589` through the private SSH forward; the TLS certificate
must verify for IPv4 loopback. Use a dedicated self-signed Windows certificate,
not a general issuer bundle, and enroll its public certificate from a verified
local source. Keep the private key on Windows. Provision the separate bearer key
locally or over an already trusted administrative channel, not in shell
history, chat, Git or the public VPS. The Gen Two bearer file must have no
world access or group write access, and may be root-owned with group-read
permission for the service.

An absent, stale, unsafe or not explicitly renewed root-owned availability
file keeps Windows out of routing. It is not an SSINC telemetry signal, and
does not detect games, movies, or desktop use by itself. Only renew the lease
when the owner has opted in and the workstation is eligible. Windows must
advertise the exact requested model ID for the approved model, not rename an
unrelated model to impersonate it. Gen Two always performs manual retrieval.
Manual-backed prompts default to the Mac; `--windows-approved-manuals` explicitly
lets the enrolled Windows worker receive selected approved excerpts. Do not enable
it for an unapproved device. The manual library remains on Gen Two, and separately
configured knowledge augmentation still uses the Mac. If Windows is unavailable or prompt preparation
fails, Gen Two uses the Mac. A timeout once generation may have started does
not trigger a duplicate generation.

Before activating Windows routing, independently verify the authorized Windows
TLS listener, bearer denial and success through the tunnel, availability lease
expiry and Mac fallback. Upgrade the output gateway's worker-label allowlist
before allowing any Windows output. Neither enrollment nor the options on their
own change public ingress or authorize worker-side tools. Keep the existing Mac
launcher and gateway backups until end-to-end verification is complete.

### Optional Windows hybrid GPU chat and continuous research

The explicit Gentoo `--windows-hybrid` mode requires the same three previously
enrolled Windows settings, an independently renewed root-owned 30-second
availability lease, and ordinary local research mode (not Mac-only chat).
The fixed pinned HTTPS tunnel serves automatic chat and bounded autonomous
research passes, using the existing shared endpoint lock, exact advertised
model identity, chat priority, resource admission and fenced SQLite leases.
Explicit local chat targeting remains local; private knowledge augmentation
and manual-backed chat stay local unless approved separately. A Windows
generation that may have started is never submitted to a second chat worker.
Research uses measured context capacity without slicing approved source text.
The existing local VRAM gate remains fail-closed, including on automatic
targeting; no Windows free-memory figure is fabricated.

After the reviewed JARVIS runtime has been independently deployed, the
root-only `gentoo/enable-windows-hybrid.py` activation helper can reuse the
previously enrolled Windows certificate and bearer *file paths* from the
local OpenRC launcher backup. It performs authenticated remote inference,
creates a separate renewable availability lease, drains existing work before
restarting only the input router, and enables the existing automatic research
pool with two GPU slots. It refuses unexpected installed source or settings.
The helper does not modify model files, SSH, inference workers, private
credentials, the production website or Sentinel. Preserve the previous
launcher and research settings for rollback. This is not proof of live
routing until a Windows-attributed chat and a native research lease are seen.

### Follow up on the exact page of an approved manual

In an administrator chat, **Ask about this page** on a retrieved PDF card
adds a page selector to the draft and enables manual lookup. It stays a
draft until you send it. Add your question beneath the selector. The
manual worker uses only the currently approved PDF and the specified
physical PDF page, not a new general search. It can use approved text from
that page even if the page is not yet in the derived search index. A missing
or revoked excerpt, an ambiguous older reference, or a page without
extracted text returns no manual answer; use the image-only viewer to inspect
the original page. No unseen text or page is inferred.

For older interfaces, the equivalent first line is
`manual-page <PDF SHA256 from the citation> <PDF page number>` followed by
your question on the next line. Ordinary manual searches are unchanged.

### Resume a submitted website chat after a refresh

A signed-in chat in the same browser tab reconnects to its existing request
after a refresh once Jarvis acknowledged submission. The tab keeps a short-lived
receipt (account label, conversation ID, job ID and time), not a copy of the
question, response or login credentials. Jarvis resumes polling that existing
job; refreshing does not submit the question again. Completion is still saved
by the usual server-side conversation path, and reconnecting does not require a
new inference request.

The receipt expires after an hour and is discarded when it belongs to a
different signed-in account or the job is no longer available. Guest chats and
other tabs continue to use the existing behavior. If connection failed before
the browser received a job ID, check the saved conversation before retrying.
The composer retains the question until the website gets a valid job receipt,
and an accepted receipt does not clear newer text typed while waiting. If the
receipt is missing or invalid, the browser does not automatically submit again
or display an unsaved message as accepted.

### Unicode replies through the durable output channel

Gen Two bounds newly queued answer events in UTF-8 bytes, not character
count, so long multilingual replies stay below the website's per-event
limit. A fragment never splits a Unicode code point; ordered fragments
join back to the exact original text. Short answers retain one terminal
event, and the writer commits a complete answer with its terminal state
in one transaction. The gateway protocol and existing website limits are
unchanged. This does not rewrite historical outbox events.

### Retrieval with a stale derived index

The manual search index is a ranking aid, not an approval authority. Search
eligibility now checks the current approved catalog, exact title and excerpt
text, and the requested manual scope **before** the ranked candidate limit.
Revoked manuals, changed excerpts and explicitly excluded manuals cannot
fill the shortlist and hide lower-ranked approved evidence. The resulting
PDF/title/page references are still rechecked before they are used. Both
databases are read-only during search; this does not re-index changed content
or import data from another package.

### Selecting a local chat model

For signed-in chats, the **Local LLM** selection stays in place during
inventory refreshes and when submitting a question. An administrator's
**Compute** selection only lists models reported on that target; Auto
continues to use the server's existing worker policy. If the chosen model
becomes unavailable on that target, the composer retains the choice but
blocks submission until you select an available model or target. It does
not switch your request to a different model. Unselected defaults and guest
rules are unchanged.

### Switching chats during uploads

Conversation views and attachment status belong to the selected chat. If two
opens overlap, the last selection wins, even when the earlier reply arrives
later. Wait for an ongoing attachment batch before switching chats; it always
uploads to the conversation where it began. The site does not submit a message
while its destination conversation is still loading.

For explicit model-year comparisons, the manual retriever also checks requested
years missing from the shared ranked results. It searches only the already
eligible approved manuals for each missing year and still verifies excerpt and
page identity before use. A document titled for both years can cover both
without a duplicate citation. Missing or budget-omitted year evidence is
reported rather than substituted from another year.


Continuous research admin status now reads configuration, job state/counts,
inventory, progress, result/energy summaries and resource trend in one
read-only SQLite snapshot. A concurrent queue or mode change appears on a
subsequent refresh rather than mixing old and new counters in one response.
The fixed hourly cutoffs use one report timestamp. OS/GPU probes still run
after releasing the database snapshot; their readings are separately observed
point-in-time metrics. Refresh does not change SQLite journal mode, write
resource samples or activate workers.

Private source history also reads source metadata, result counts, selected
job/pass pages and audit totals/events from a single read-only transaction.
A pass committed during the request becomes visible on the next refresh,
not as a mixture of old counts and newly completed rows. No history is
modified or WAL mode changed by browsing this page.

Continuous research claims sample time after acquiring the SQLite writer. Quiet-hour and override checks, expired-lease recovery, and the newly granted lease use that timestamp; a daily energy aggregate from another UTC day is rejected and refreshed on the next poll. Existing foreground routing is unchanged.

Private continuous-research status distinguishes durable leased rows from currently valid leases. Active worker details/counts exclude leases at or past their deadline, and `expired_leases` counts expired rows awaiting normal scheduler recovery. Status never renews or reclaims work.

A completed inventory also retires saved research snapshots whose one-off
source record is no longer present or no longer describes a supported text/URL
snapshot. Retired sections cannot be claimed, active leases are superseded,
and retained pass history and the source's prior inclusion choice are preserved.
Reading a selected snapshot also checks that its originating record still
describes a supported source; no URL is re-fetched.

When a previously missing or excluded source returns with the exact same
selected revision, unfinished superseded work in the still-open coverage
cycle resumes with its prior completed passes and a new lease token.
A stopped or disabled queue waits for explicit enable/resume. Completed,
failed, cancelled and closed-cycle jobs are not revived, and older lease
tokens cannot publish results.

Inventory scan failures expose only a bounded diagnostic: SQLite busy/locked, schema mismatch, storage/open/read-only/I/O or invalid database, or a generic category. Raw SQL messages and source paths are not returned. A transient SQLite lock is retried after five minutes while continuous research is running; other failures retain the hourly automatic interval. Paused, stopped and disabled modes do not automatically retry; explicit one-shot scans are unchanged. Existing queued research, leases and earlier committed results are not reset by a scan warning.
