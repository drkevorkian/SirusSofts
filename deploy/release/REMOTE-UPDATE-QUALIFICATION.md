# Remote source updater qualification (not a deployment authorization)

The Update Center is the single authenticated operator workflow. Gen Two's
private dashboard links to it; it does not forward passwords or bypass CMS
authentication. The coordinator's fixed Ubuntu release controller handles
CMS and AI frontend dependency groups, plus the existing reviewed services.
Gen Two receives only expiring, host-bound update requests over a separately
enrolled channel. Its local runner validates GitHub main independently,
checks the installed preimage, and signs terminal receipts with a local key.
The production site cannot issue arbitrary commands, change model/GPU settings,
send private manuals, access Sentinel, or enroll trusted devices automatically.

## Qualification before publication

On an isolated, unprivileged checkout of this exact candidate, run
`bash deploy/release/qualify-candidate.sh`. PHP CLI with pdo_sqlite and sodium,
Python 3, OpenSSL, Bash and Node must be available. This runs only synthetic
fixtures and syntax checks. Do not run root installation scripts yet. A failed
or unavailable test is a stop gate, not a reason to skip it.

## Native bootstrap after validated publication

The existing live indexer and authenticated WebSocket may remain intact. One
controlled bootstrap must install the updated website planner/API and schema
before the controller becomes usable; it cannot install itself from the old
read-only planner. Use the approved immutable source, exact installed baseline,
private backups and health checks. Install the Ubuntu controller only after
its native plan verifies the site, paths, permissions, schema and interpreter.
The new root-installed bootstrap-website.py --plan --commit EXACT_MAIN consumes
independent fixed-source authority and the actual CMS and realtime baselines;
--apply --commit EXACT_MAIN requires a local typed confirmation. It updates
realtime first then the complete CMS group (including node-release.php), reuses
existing backup, migration and health adapters and records interrupted intent.
If CMS fails, its transaction restores previous code and the bootstrap
attempts recovery of the preceding socket change; inspect journals before
repeating any operation. Verify the authenticated browser after bootstrap. On Gen Two, inspect
`install-remote-gentoo.sh --plan`, stage only after explicit approval, then
locally enroll its public receipt key using `enroll-gentoo-ubuntu.sh --plan`
and `--enroll` on Ubuntu. Enable the Gen Two services separately after
coordinator enrollment; no request is queued by enrollment.

Require current observed inventory, one exact source plan, password-confirmed
approval and install, a verified terminal receipt, and an explicit rollback
rehearsal before calling a target operational. During a Jarvis input runtime
update the runner pauses admission, drains active jobs, stops only the input
service, restores the prior research mode after healthy restart, and restores
the previously active research relay if needed. No model/GPU service restart
is intended. A failed or interrupted transaction may require local recovery;
never requeue it automatically or assume a partial install succeeded. Preserve
its root-owned recovery journal and code backup. CMS database backups are
private and are not automatically restored over live writes.

The separately confirmed sirussofts.org host is the isolated Ubuntu 26.04
(resolute) honeypot; no Sirus or WorldCom runtime was present in the fixed
inventory. Its package-only controller has a different local authority:
APT's trusted Ubuntu security origin, exact installed/candidate version
fingerprints, fixed marked resolver plan, native health and durable journal.
The Git revision identifies the locally enrolled agent; it is not an Ubuntu
package revision. The root-signed package list is shown in the admin planner.
Approve and apply using the exact package plan digest. Third-party repositories,
non-security updates, kernel and Docker/runtime changes, new/removal/downgrade
or widened resolver changes are denied. A failed/interrupted transaction
requires local review. Package scripts may restart affected services; automatic
OS rollback or reboot is not provided. Preserve IONOS console/recovery access
before approving a package plan, and never send the scoped channel secret in
chat. Only its public receipt key may be copied through chat.

Before native enrollment, run `install-remote-org.sh --plan` against the actual
honeypot from a reviewed pinned checkout to verify the local resolver and
health, with no changes. Stage explicitly only after the operator is ready.
Enroll with `enroll-org-ubuntu.sh --enroll` on .com using the same locally held
channel secret and verified honeypot public receipt key. Then enable the .org
services separately. No request is queued automatically. Do not exercise live
package installation merely to test the transport. No Sentinel integration or
cross-trust is authorized. Do not use an unqualified staging branch for
production source authority or deployments.
