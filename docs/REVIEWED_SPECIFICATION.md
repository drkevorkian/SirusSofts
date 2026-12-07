# Reviewing an exact manual specification

`gentoo/reviewed_specification.py` adds an opt-in check for a single
`Label: decimal unit` line in a reviewed, approved PDF excerpt.
It does not change the existing chat answer format or automatically promote
retrieved excerpts. The live chat and packaging are not wired to this API.

A trusted operator workflow must choose the complete set of applicable reviewed
records and supply the independently determined machine, model year, and manual
revision. A reviewed record binds that scope and specification label to the
document digest, page, part, exact excerpt digest, and excerpt line. Compute the
excerpt digest with SHA-256 over the exact UTF-8 text returned by the ingest
database. Check the original manual's applicability and relevant surrounding
conditions when creating a record; never create one from an LLM citation,
filename match, or plain FTS hit.

The local post-check is `manual_rag.verify_reviewed_specification(claim,
scope=scope, reviewed=records)`. It opens the ingest database read-only and
rechecks approval and excerpt identity in one fresh read snapshot. Applicable
records that disagree, changed or revoked excerpts, and missing evidence do not
verify. Callers should withhold a proposed value unless the result is
`Verdict.VERIFIED`. Source coordinates are returned only on verification.

The narrow grammar rejects malformed values, prose, ranges, tolerances, and unit
inference. Decimal trailing zeros are equivalent; units must match literally.
This is an exact recorded-value check, not semantic entailment, proof of corpus
completeness, or procedural/mechanical safety validation. Conflicts can only be
detected among applicable records the trusted workflow supplied. Unsupported
formats should be reviewed manually rather than broadened by inference.

Run the synthetic checks without proprietary manuals:

```bash
python3 -m unittest discover -s sirus-ai-dual-tunnel/tests -p test_reviewed_specification.py
```
