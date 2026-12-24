# Sirus IP refresh
A dedicated IPv4-only OpenSSH listener on TCP 22422 lets an explicitly enrolled local
Linux controller refresh only its own public IPv4 allowlist for normal TCP 22.
It does not open port 22 to the internet, share Sentinel keys, allow root
login, run a caller-supplied command, or forward connections. No public IP or
private key is written to this repository. Each target gets its own client key.

**Do not deploy until the existing console works.** The provider firewall
must separately permit the dedicated TCP 22422 endpoint if applicable.
Starlink CGNAT is handled by the server-observed connection address.
A separate local path (IONOS console) remains the recovery path if either
server or network fails. This design does not guarantee uninterrupted SSH
sessions after an ISP address change; it allows new sessions after refresh.

## One step at a time
From a trusted local Linux controller (ordinary user), clone the reviewed
branch, then run `bash fix/ip-client.sh key sirussofts.org`. The emitted
Ed25519 PUBLIC key is the only key to transfer to the server. Never transfer
the private key. Repeat for each enrolled host using its own DNS name.

On the Ubuntu target (root, existing PuTTY or independent IONOS console),
clone the same reviewed branch. Run `bash fix/ip-server.sh --plan`. Verify
the hostname, then separately run `bash fix/ip-server.sh --install`, provide
the target-specific client public key and confirm the explicit prompt.
The installer validates the dedicated host key, effective SSH configuration
and sudo rule in a private temporary staging directory before creating host
objects. It does not restart normal SSH or change port-22 rules during
installation. The installer prints the dedicated server PUBLIC host key and
fingerprint; transfer this to the local controller using
the already trusted console.

On the same controller: `bash fix/ip-client.sh enroll sirussofts.org`, enter
the independently observed server host public key, then run
`bash fix/ip-client.sh refresh`. Expected: `PASS <host>: SSH address current` for each enrolled host.
Verify ordinary PuTTY SSH before continuing. Only then
`bash fix/ip-client.sh schedule` (every five minutes by default, including midnight/noon;
use `schedule --twice-daily` only if a longer recovery delay is acceptable). Use local America/Denver timezone, verify cron
is running and call refresh manually after an ISP change if necessary.
Additional enrolled hosts share the schedule but never share keys. The
controller stores keys and pinned host identities per destination in private
local directories. An empty or invalid enrollment, wrong acknowledgment,
timeout, or unreadable crontab fails explicitly. A failed target does not
prevent the other enrolled targets from being refreshed.

The controller must remain powered on and connected through the same public
egress as PuTTY. A different ISP or client source address is not automatically
authorized. A provider-level source allowlist must separately permit the
refresh endpoint or this design cannot repair access. The five-minute cadence
is an expected retry interval, not a guarantee of zero downtime. Verify the
native cron service and the SSH login separately.

A private WireGuard overlay is the alternative if the operator prefers a
stable management address and no extra public SSH daemon. Its authenticated
peer endpoint can roam as the ISP address changes; it still requires a UDP
provider rule, distinct keys, separately verified client routing and its own
native qualification. Neither architecture should reuse the application
tunnels or grant cross-host access. See the [official WireGuard quick
start](https://www.wireguard.com/quickstart/) and [roaming design](https://www.wireguard.com/papers/wireguard.pdf).
This branch implements the explicitly requested IP refresh, not a VPN.
No login or authorization through SirusSofts or Sentinel is necessary.

The root helper validates the observed global IPv4, checks UFW is active,
adds the new exact managed entry before removing any old managed entry and
leaves all pre-existing untagged rules untouched. Older manually added
addresses are never removed automatically. The temporary recovery rule may
remain until a new managed address is verified; review it explicitly once
ordinary SSH is proven with a managed address. Refresh acknowledgment alone
is not proof of successful ordinary SSH login.

## Stop/recovery
If installation fails after creating dedicated objects, the transaction tries
to disable its own service, remove only its uniquely verified tagged IPv4
transport rule, and remove only objects it created. An uncertain account,
firewall state, or replaced object stops automatic rollback. Hard termination
(e.g. SIGKILL or power loss) can also leave partial state. A new plan refuses
existing objects instead of overwriting them. If the result says rollback
incomplete, retain the working console and inspect only the dedicated
service and tagged rule; do not repeatedly rerun or alter main sshd.
To disable this dedicated listener:
`systemctl disable --now sirus-ip-sync`. Inspect `ufw status numbered`
and remove only the transport rule tagged sirus-ip-sync-transport if it was
created by this installer. Keep existing port-22 access intact.
Do not remove a legacy or managed port-22 entry until new login is proven.

Offline tests: `python3 -B fix/test-ip-sync.py` and
`python3 -B fix/test-ip-client.py` (temporary keys, mocked network and cron),
`python3 -B fix/test-ip-install.py` (temporary relocated host, mocked service,
account and firewall operations; real key generation), shell syntax checks, and
`sshd -T` with disposable key. Ubuntu UFW/systemd and local cron native
acceptance is still required; no live firewall changes were performed by tests.
