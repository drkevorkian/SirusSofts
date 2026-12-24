# Sirus IP refresh
A dedicated OpenSSH listener on TCP 22422 lets an explicitly enrolled local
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
The normal SSH session is not restarted. The installer prints the new
dedicated server PUBLIC host key; transfer this to the local controller using
the already trusted console.

On the same controller: `bash fix/ip-client.sh enroll sirussofts.org`, enter
the independently observed server host public key, then run
`bash fix/ip-client.sh refresh`. Expected: PASS SSH address current.
Verify ordinary PuTTY SSH before continuing. Only then
`bash fix/ip-client.sh schedule` (midnight/noon by default; 5-minute
option for faster recovery). Use local America/Denver timezone, verify cron
is running and call refresh manually after an ISP change if necessary.
Additional enrolled hosts share the schedule but never share keys.
No login or authorization through SirusSofts or Sentinel is necessary.

The root helper validates the observed global IPv4, checks UFW is active,
adds the new exact managed entry before removing any old managed entry and
leaves all pre-existing untagged rules untouched. Older manually added
addresses should be reviewed separately after the new flow works.

## Stop/recovery
If installation fails, do not repeatedly rerun it or alter main sshd.
Leave the working console open. To disable this dedicated listener:
`systemctl disable --now sirus-ip-sync`. Inspect `ufw status numbered`
and remove only the transport rule tagged sirus-ip-sync-transport if it was
created by this installer. Keep existing port-22 access intact.
Do not remove a legacy or managed port-22 entry until new login is proven.

Offline test: `python3 -B fix/test-ip-sync.py`, shell syntax checks, and
`sshd -T` with disposable key. Ubuntu UFW/systemd and local cron native
acceptance is still required; no live firewall changes were performed by tests.
