# Private Continuous Research relay

The normal public application tunnel (Ubuntu loopback 18485 to Gentoo
18082) deliberately denies every signed research administration route.
Do not remove that denial to fix the CMS panel. The separate output
tunnel and NVIDIA worker are unrelated.

This release adds an opt-in research administration listener in the
existing input process. It shares its existing queue and research controller;
it does not create another scheduler, worker, database, or model instance.

## Deployment contract (operator action required)

1. Confirm the proposed Gentoo loopback TCP port 18089 and Ubuntu loopback
   TCP port 18489 are unused. Inspect the actual installed input launcher
   and current CMS revision. Retain the current CPU affinity, database,
   model, routing flags and existing input/output tunnel configuration.
2. Back up the actual router and CMS sources and launcher. Install the
   reviewed compatible input source and add `--research-admin-port 18089`
   to the existing input launcher. The listener is opt-in and loopback-only;
   a bind failure reports unavailable without turning off public chat.
3. Set up a separate, host-key-pinned SSH identity for the sole reverse
   forwarding `127.0.0.1:18489:127.0.0.1:18089`. Keep `GatewayPorts no`
   and restrict that dedicated user's forwarding to remote and
   `PermitListen 127.0.0.1:18489`; no shells, PTY, agent, X11, or other
   forwardings. Validate the effective SSH configuration before reloading
   it, preserve existing key-only logins, and use the private operator
   channel to enroll its public key. Do not reuse or broaden a public
   application tunnel key. Do not expose either relay port through a
   public reverse proxy or firewall.
4. Retain the existing research-admin HMAC key provisioned independently
   on both systems, with the exact private file modes and service
   ownership specified in CONTINUOUS_RESEARCH_DEPLOYMENT.md. Never print
   the secret, and synchronize host clocks. The same signed research
   routes and nonce replay protection remain mandatory. The CMS requires
   its administrator session before calculating the signature.
5. The updated CMS uses the dedicated fixed loopback relay port 18489
   for these seven administration routes only. Install the CMS change
   using the existing supported updater; no browser-facing relay URL.
6. Verify unsigned private requests are rejected, signed public-listener
   requests remain forbidden, and a signed private status request succeeds.
   Check the CMS Continuous Research panel, then evidence and procedure
   panels. Confirm local inference and queue checkpoints remain intact.
   A software test or listening port is not an acceptance of production
   SSH enrollment or end-to-end operation.

Rollback: stop/remove only the newly enrolled relay, remove the opt-in
flag, restore the saved compatible source and restart the input process
under the original launcher. Recover the CMS source using its normal
backup/upgrade mechanism. Do not delete or reset the research database,
research key, NVIDIA worker service, or existing tunnel configuration.
