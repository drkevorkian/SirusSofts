# Jarvis knowledge handoff and Projects update

Admin → AI **Send Knowledge to Jarvis** replaces the RAG download button.
LoRA and evaluation downloads remain. There is no automatic review or approval.
No public inference route, remote shell or Sentinel integration is added.
The admin/CSRF-protected action sends a complete reviewed, enabled-profile
snapshot. The publisher key authenticates the request and matching receipt.
The JSONL byte length, record count and SHA-256 must match; incomplete, empty
or oversized batches leave the previous file in place. The current reader
limits are 3,000 references and 16 MiB. The approval count is not the export count.

Projects cards take descriptions from synced public GitHub repositories, clamp
the preview to three lines and show the full text on the detail page. Private
GitHub descriptions remain hidden; existing curated CMS copy stays available.

## Combined release sequence (operator-run, not an unattended install)

1. Preserve the current site release, Gen Two input configuration and validated
   knowledge file. Stage the reviewed CMS tree and Gen Two receiver together.
   Do not rerun the first-time Gentoo installer over the existing input service.
2. On Gen Two, stage knowledge.py, knowledge_batch.py and knowledge_handoff.py
   together. Use a non-root account with a private 0700 directory, a 0600 key
   and a fixed absolute destination. If it shares a 0600 file with the reader,
   use the reader's service account. Entry point, using operator-chosen paths
   and an unused dedicated private port:

       python3 /absolute/reviewed/runtime/knowledge_handoff.py --port "$GEN2_PRIVATE_PORT" --key-file /absolute/private/knowledge-publisher.key --destination /absolute/private/approved-knowledge.jsonl

3. Provision a dedicated authenticated encrypted relay between the CMS host's
   loopback and Gen Two's receiver loopback. Both ends must stay off the public
   web proxy. Do not reuse the Sentinel, research admin or public inference
   tunnel or key; do not grant the CMS a shell or open a LAN/public port.
   The relay is not created by this source update. Provision identical dedicated
   raw 32-byte keys through the owner's secure channel, mode 0600, on both
   hosts. Name the CMS copy knowledge-publisher.key in its configured private
   root. Set SIRUS_AI_KNOWLEDGE_RELAY_PORT in the CMS PHP runtime to its local
   relay port; PHP needs cURL. If unconfigured the button fails closed.
4. Verify the relay with a synthetic approved reference and disposable Gen Two
   destination. Require the matching signed receipt, and prove a rejected batch
   leaves the old content untouched. Confirm the input service's existing
   --knowledge-file or SIRUS_AI_KNOWLEDGE_FILE points to the intended destination.
   If not, validate the seed file and change the reader only in the approved
   update window. Do not transfer real references until the owner intends to.
5. Apply the combined CMS update only after the private route is ready and the
   owner approves. Verify Projects at desktop and mobile widths and that the
   relay is not accessible from the public site.

Rollback: remove the CMS relay setting or stop its dedicated relay, restore
the prior release and input configuration, and atomically restore the last
validated file if needed. A lost response can leave a publish unconfirmed after
the file was replaced; verify receiver state before retrying.
