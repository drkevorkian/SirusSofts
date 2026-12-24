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
Verify GitHub grouping and the authenticated browser. On Gen Two, inspect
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

The separate sirussofts.org host has no approved runtime adapter yet. Confirm
what it actually serves and the source, installed paths, health checks and
local authority before adding an enrollment. No Sentinel integration or
cross-trust is authorized. This staging branch must not be used as a production
source authority or deployed directly.
