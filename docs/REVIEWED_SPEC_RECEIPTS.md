# Local manual specification receipts

This is an opt-in review workflow, not an automatic approval facility. It builds
on the exact scalar verifier. It does not alter chat, promotion, or deployment.

1. On an isolated, approved local manual corpus, create a dedicated receipt
   directory with mode `0700` for one machine, model year, and document revision.
   Keep the directory owned by the reviewer. The same identity runs verification.
2. Run `python3 sirus-ai-dual-tunnel/gentoo/reviewed_spec_receipt.py --help`.
   Supply the exact machine, model year, revision, field, decimal and literal
   unit **before** the `preview` command. Select the document SHA-256, page,
   part and 1-based excerpt line. The local JSON preview contains the excerpt
   and a confirmation checksum. Keep it private.
3. Independently check the original manual's applicability, surrounding
   conditions, and exact field. Repeat the same inputs with `issue`, specifying
   the private directory, a new `.json` filename, and the checksum from the
   preview. The issuer reloads and checks the exact current excerpt before
   writing. No existing receipt is replaced and no source excerpt is recorded
   in the receipt.
4. To check a proposed specification, pass its exact scope and field with
   `verify --directory PATH`. The verifier enumerates the bounded directory
   itself, rechecks the selected field against all applicable receipts, and
   returns a structured verdict. A missing, revoked, malformed, disagreeing,
   or inaccessible record cannot establish verification.

## Read an exact value without guessing one

For the same owner-only catalog, supply the exact machine, model year, revision,
and field to `lookup`; leave out `--value` and `--unit`:

```bash
python3 sirus-ai-dual-tunnel/gentoo/reviewed_spec_receipt.py \
  --machine 'Example Machine' --model-year 2024 --revision 'Rev 2' \
  --label 'Example reference value' lookup --directory /path/to/private-receipts
```

The command prints one JSON record. It includes a normalized decimal string,
the literal unit and the reviewed source coordinates only when **verified**.
Other outcomes contain only a verdict and exit nonzero. It does not query a
model, infer an equivalent unit, or fall back to a nearby field or revision.
It is not a chat or network endpoint. The example uses a fictitious machine
and field.

The checksum binds the preview to the issued receipt. It is **not** a proof of
identity, a signature, or a protection against an operator or another process
with the same OS identity. Receipts are local files, not verified third-party
imports. Do not enable an API, let the model select source files, or share this
directory with ingestion and chat processes. Limits are 256 directory entries
and 16 receipts per field. Remove old staging files and invalid receipts
through the local owner workflow. Verification only covers the explicitly
reviewed catalog, not every source in the corpus.

Run the regression tests on a write-capable local test sandbox:

```bash
python3 -m unittest discover -s sirus-ai-dual-tunnel/tests -p test_reviewed_spec_receipt.py
```
