# Update SirusSofts from Gentoo

This updates **existing SirusSofts installations**, not Linux packages:
the local Gentoo AI input router, the existing Sirus node agent on Calculate,
the existing Sentinel monitor on Calculate, and the Ubuntu Hestia CMS and AI
output gateway. It does not install new services, alter SSH configuration, or
provision accounts or keys. The Calculate
node agent is the existing unprivileged telemetry and fixed-work client; the
updater does not enable new services or change its configuration.

## One-time setup

- On Gentoo, use your own operator login rather than a Sirus service account.
  Use a direct SSH alias for Ubuntu and one for Calculate. Verify both SSH
  host-key fingerprints out of band first; the script refuses unknown or
  changed keys. Ubuntu uses existing admin or interactive sudo access.
- On Calculate, independently review and install the same updater from a trusted
  console as root, at a root-owned path:

  ```sh
  install -o root -g root -m 0755 update-three-servers.sh /usr/local/sbin/sirus-update-three
  ```

  Use a dedicated non-admin SSH account (example: `sirusupdate`) and dedicated
  key for this endpoint. Do not give it another SSH key, interactive admin
  access, group privileges, or write access to the updater or approval file.
  Use an administrator-managed authorized-keys file for the account so the
  account cannot alter its own key restrictions. Add this forced-command key
  to that file after substituting the actual public key:

  ```text
  restrict,command="/usr/bin/sudo -n -- /usr/local/sbin/sirus-update-three --calculate-helper" ssh-ed25519 PUBLIC_KEY_HERE
  ```

  If sudo is already installed, validate this narrowly scoped rule with
  `visudo -f /etc/sudoers.d/sirus-calculate-update`:

  ```sudoers
  sirusupdate ALL=(root) NOPASSWD: /usr/local/sbin/sirus-update-three --calculate-helper
  ```

  Adjust the sudo binary path if your installation differs. Don't enable root
  SSH or weaken host verification for this updater. The Gentoo SSH alias for
  Calculate should select this account and its own key with `IdentitiesOnly yes`.

- Independently install the reviewed Sentinel monitor upgrade helper from the
  Sentinel repository on Calculate, using its private operator instructions.
  It must be root-owned at `/usr/local/sbin/sirus-upgrade-sentinel-monitor`.
  Do not copy a Sentinel repository credential to Gentoo or Ubuntu.

## Each update

On the Calculate console, independently approve the exact reviewed
40-character commit. As root, set `SHA` to that value and record it:

```sh
(umask 077; file=$(mktemp /etc/.sirus-approved.XXXXXXXX) &&
 printf '%s\n' "$SHA" > "$file" &&
 mv -T -- "$file" /etc/sirus-calculate-update.approved-sha)
```

On Calculate, separately stage and approve the reviewed Sentinel monitor
using its private operator instructions. The two approved revisions need not
be the same. From the **Gentoo** admin terminal, set `SENTINEL_SHA` to the approved
Sentinel revision, then use both pins and your aliases:

```sh
bash update-three-servers.sh --plan  "$SHA" "$SENTINEL_SHA" ubuntu calculate
bash update-three-servers.sh --check "$SHA" "$SENTINEL_SHA" ubuntu calculate
bash update-three-servers.sh --apply "$SHA" "$SENTINEL_SHA" ubuntu calculate
```

`--plan` is local only. `--check` contacts both hosts, fetches official
`main` into disposable root-only directories on the three machines and runs
checks; it does not install files or restart services. It fails if `main` no
longer matches the approved SHA. `--apply` rechecks all three, prompts before
making changes, and preserves the existing upstream confirmation prompts.
Run in a maintenance window; use provider console access for Ubuntu recovery.
The Sentinel phase updates the existing monitor program only. Optional Sentinel
services require their own reviewed release paths.

Each host uses its own protected SSH channel and the upstream rollback where
available. Calculate retains a private copy of the previous client and checks
the OpenRC service after restart; this is not an end-to-end heartbeat test.
If a stage fails, no later host is updated, but an earlier host or an earlier
Ubuntu step may already have changed. Do not re-run blindly: review the
printed stage and backup paths first. Remove the approval file on Calculate
after the rollout window to close that authority until the next update.

No staging environment or live host has been certified by this script.
