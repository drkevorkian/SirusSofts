# GPT.md — SirusSofts installation, update and rebuild

## How ChatGPT should use this guide
Always identify the machine and whether the operator is installing fresh, updating an existing service, replacing hardware or diagnosing a failure. Give separate copyable command blocks labeled by machine and shell, even in voice conversations. Use the actual reviewed commit, not an unpinned download. Read the linked guide and relevant script before giving commands; don't invent arguments. State expected output and stop on failed prerequisites. Never ask for passwords, private SSH keys, tokens, database contents or complete private configuration in chat. Do not wipe, format disks, overwrite an existing install, or promote a candidate automatically.

## Machine roles and order
1. Production Ubuntu 24.04 VPS: Hestia-managed HTTPS/CMS, restricted tunnels and AI gateway. Never install the decoy or inference engine on this VPS.
2. Gen Two (Gentoo/OpenRC): local node, approved knowledge storage, inference engine and AI router. Configure and verify local dependencies first; then enroll the dedicated keys on the VPS before enabling tunnels.
3. Calculate (Gentoo/OpenRC): independent management/security machine. Install Sentinel according to its own private repository; only install the optional Sirus node agent if that is the intended role. Do not install Gen Two inference or duplicate private credentials on Calculate by default.
4. Optional Windows hardware telemetry is in SSINC-Client and SirusHardwareController. The separate Mac research node uses the mac-node guide; it is not the SSINC client.

## Existing Gen Two: current candidate #86 — safe operator preflight
PR #86 is pinned at `a4074dc62a2dd3604cdf17ab149a1ea588dc0bab`. The composed ten-file candidate passed 384 local Python tests. Its staged index is separate from the active one. The actual target service activation adapter and recovery are not yet qualified. The commands below do not select a new index or restart the router.

From an administrator's trusted, root-owned checkout on Gen Two (not the VPS), run:

```bash
sudo -i
git clone --branch scarlett/sirus-staged-index-and-inference-profile https://github.com/drkevorkian/SirusSofts.git /root/sirus-stage-86
cd /root/sirus-stage-86
git checkout --detach a4074dc62a2dd3604cdf17ab149a1ea588dc0bab
git rev-parse HEAD
git status --short
export SIRUS_EXPECTED_COMMIT=a4074dc62a2dd3604cdf17ab149a1ea588dc0bab
bash sirus-ai-dual-tunnel/gentoo/upgrade-in-place.sh --plan
```

Expect `PASS: Gentoo in-place AI router upgrade preflight (read-only)`. The script requires the existing input service, correct dedicated storage, approved manual DB, FTS5 and existing service-user access. On a replacement machine the old storage UUID will not match: stop and review the new storage configuration, do not remove protective checks or format disks.

Check the mounted storage and free capacity. Staging creates a new derived index, so choose a measured free-space budget sufficient for the corpus, index growth and WAL; the number is bytes.

```bash
findmnt /srv/sirussofts/storage
df -h /srv/sirussofts/storage
du -sh /srv/sirussofts/storage/rag
read -rp 'Measured minimum free bytes for staged index: ' SIRUS_INDEX_MINIMUM_FREE_BYTES
export SIRUS_INDEX_MINIMUM_FREE_BYTES
bash sirus-ai-dual-tunnel/gentoo/upgrade-in-place.sh --stage-index
bash sirus-ai-dual-tunnel/gentoo/upgrade-in-place.sh --check-staged-index
```

Run each command separately and stop at the first failure. Expect `PASS: staged index ready for verification; no router activation` then `PASS: staged index verified; no router activation`. Staging writes only a separate derived index. Do not run legacy `--apply` on this candidate or bypass a revision marker. This is an acceptance preflight, not production activation. Keep the running router, old index and original tunnels unchanged. A qualified OpenRC activation/rollback adapter is a remaining code gate. See the [exact candidate README](https://github.com/drkevorkian/SirusSofts/blob/a4074dc62a2dd3604cdf17ab149a1ea588dc0bab/sirus-ai-dual-tunnel/README.md).

## Ubuntu VPS: fresh replacement (Hestia only)
Use clean Ubuntu 24.04 LTS, verified provider console access, a newly reviewed source revision, and an already authorized SSH account. Hestia owns virtual hosts, certificates and firewall; never combine its track with older direct-Nginx installers or UFW. Follow [Ubuntu 24 deployment](deploy/ubuntu24/README.md) section by section. Reviewed main baseline before this documentation commit: `34540180e5f57704904b1f0a2b25d6934bc182d2`.

```bash
sudo -i
git clone https://github.com/drkevorkian/SirusSofts.git /root/SirusSofts
cd /root/SirusSofts
git checkout --detach 34540180e5f57704904b1f0a2b25d6934bc182d2
bash deploy/ubuntu24/01-preflight.sh --strict
bash deploy/ubuntu24/02-install-hestia.sh --check
```

Follow the documented Hestia download, digest review, install, extensions, audit, panel lockdown and dedicated website account/domain steps in that order. Then plan the CMS first install:

```bash
bash deploy/ubuntu24/06-deploy-cms-hestia.sh --plan --user sirusweb --domain sirussofts.com
```

Only a blank Hestia site uses `--deploy`; an existing CMS uses the [08 upgrade procedure](deploy/ubuntu24/README.md) with a verified pin and `--plan` first. Never run a fresh installer over existing data. Keep DNS/HTTPS, private routes and administrative access verified. The complete real replacement path has not yet been exercised as a single end-to-end installation.

## Gen Two or Calculate: fresh node
Use the approved exact source revision on each intended OpenRC system. See [Gentoo node guide](gentoo-node/README.md); matching Ubuntu CMS support must be in place first. On the intended node:

```bash
bash gentoo-node/install-openrc.sh --check
sudo bash gentoo-node/install-openrc.sh --plan
```

Only on a fresh intended node, follow the guide's `--install`, private config, unique node ID and enrolled heartbeat key steps. The installer creates a key but does not start the service until enrollment. Use the documented one-time probe before enabling the OpenRC service. Calculate must use a separate identity. For the independent Sentinel controller use its own private install guide and its own key.

## Gen Two: first-time inference and AI tunnels
First provision the compatible inference binary and approved model using the LLAMA repository's build guide and the [AI dual-tunnel guide](sirus-ai-dual-tunnel/README.md). The current AI installer expects a working local Sirus inference service and an enrolled Gentoo node. In the reviewed checkout on Gen Two:

```bash
cd sirus-ai-dual-tunnel
bash gentoo/install.sh --check
sudo bash gentoo/install.sh --plan
```

Only on a new installation follow `--install`, then transfer the two dedicated public keys and shared application secret over an already authenticated private admin channel. Never copy either SSH private key or paste the application secret into chat. On the production Ubuntu checkout:
```bash
cd sirus-ai-dual-tunnel
bash ubuntu/install.sh --check
sudo bash ubuntu/install.sh --plan
```
Follow its documented `--install` only after checking existing Hestia and SSH state. On Gen Two, use the documented `--activate` only after the Ubuntu installer and private key-based connection tests pass. Verify the three separate OpenRC service statuses. Preserve unrelated tunnels. Existing installations use guarded update procedures instead of first-time installers. See [existing three-system update procedure](deploy/update-three-servers.md); it is not a fresh install and does not authorize activating #86.

## Replacement identities, rollback and records
GitHub restores reviewed source, not databases, model files, private keys, operating system settings, provider accounts or DNS. Keep independent securely held recovery information for each machine and record service/version pins, approved model digests, storage mount/UUID and public host-key fingerprints. On replacing a node, generate a new unique node identity/key pair for that role. Verify the new public host key independently through its trusted console; enroll only public SSH keys in the matching restricted accounts. For shared HMAC tokens use authorized encrypted transfer, with limited permissions and matching node ID. Test the new identity before retiring the obsolete authorization; if compromised, revoke it immediately. Never weaken host verification, enable password SSH for root, or share private SSH keys. Restore configurations and data only from independently retained verified records. Do not add a backup feature as part of this document. A finished source install is not proof of a successful live deployment. Stop on drift or missing prerequisites.

For platform-specific details see [Mac node](mac-node/README.md), [Ubuntu workstation](deploy/ubuntu-desktop/VULKAN-INFERENCE.md), [AI in-place upgrade](docs/SIRUS_AI_UPGRADE_INPLACE.md), and the separate SSINC/Hardware Controller repositories. Update this guide whenever verified commands or deployment gates change.
