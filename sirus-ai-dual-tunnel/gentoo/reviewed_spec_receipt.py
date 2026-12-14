"""Local, explicit review receipt creation and verification for exact scalar specs."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from decimal import Decimal
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat

from reviewed_specification import (
    Applicability, MAX_EXCERPT_CHARS, MAX_RECORDS, ReviewedSource, Specification,
    Verdict, Verification, verify_specification,
)

_SCHEMA = "sirus.reviewed-specification/1"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}\.json")
_MAX_RECEIPT_BYTES = 4096
_MAX_CATALOG_ENTRIES = 256


@dataclass(frozen=True)
class Review:
    claim: Specification
    source: ReviewedSource
    excerpt: str
    confirmation: str


@dataclass(frozen=True)
class Lookup:
    verification: Verification
    specification: Specification | None = None


def _claim_for(claim, source):
    if (type(claim) is not Specification or type(source) is not ReviewedSource
            or claim.applicability != source.applicability or claim.label != source.label):
        raise ValueError("Claim and reviewed locator must share exact applicability and label")


def _receipt(claim, source):
    _claim_for(claim, source)
    return {"schema": _SCHEMA, "claim": asdict(claim), "source": asdict(source)}


def _canonical(record):
    return json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def prepare_review(db, claim, *, document, page, part, line):
    """Read a narrowly parseable approved excerpt and bind an explicit review."""
    locator = ReviewedSource(claim.applicability, claim.label, document, page, part,
                             "0" * 64, line)
    if db.in_transaction:
        raise ValueError("Review requires a fresh corpus connection")
    rows = db.execute("""
        SELECT CASE WHEN length(CAST(e.text AS BLOB)) <= ? THEN e.text END
        FROM excerpts e JOIN documents d ON d.sha256=e.sha256
        WHERE e.sha256=? AND e.page=? AND e.part=?
          AND d.status='approved' AND d.reviewed=1 AND d.excerpts>0 LIMIT 2
    """, (MAX_EXCERPT_CHARS * 4, locator.document_sha256, page, part)).fetchall()
    if len(rows) != 1 or not isinstance(rows[0][0], str) or len(rows[0][0]) > MAX_EXCERPT_CHARS:
        raise ValueError("Approved excerpt unavailable")
    passage = rows[0][0]
    reviewed = ReviewedSource(claim.applicability, claim.label, document, page, part,
                              sha256(passage.encode()).hexdigest(), line)
    if verify_specification(db, claim, scope=claim.applicability,
                            reviewed=(reviewed,)).verdict is not Verdict.VERIFIED:
        raise ValueError("Exact field did not verify")
    return Review(claim, reviewed, passage, sha256(_canonical(_receipt(claim, reviewed))).hexdigest())


@contextmanager
def _private_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise ValueError("Receipt directory must be owner-only mode 0700")
        yield fd
    finally:
        os.close(fd)


def _name(name):
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ValueError("A local receipt filename ending in .json is required")
    return name


def issue_receipt(db, claim, *, document, page, part, line, directory, filename, confirm):
    """Write a new local owner-only receipt after explicit operator confirmation.

    The confirmation detects review/issue changes; it is not an authentication
    token or signature. Filesystem ownership is the trust boundary.
    """
    filename = _name(filename)
    review = prepare_review(db, claim, document=document, page=page, part=part, line=line)
    if (not isinstance(confirm, str) or not re.fullmatch(r"[a-f0-9]{64}", confirm)
            or not hmac.compare_digest(confirm, review.confirmation)):
        raise ValueError("Review confirmation did not match")
    payload = _canonical(_receipt(review.claim, review.source)) + b"\n"
    tmp = ".review-" + secrets.token_hex(16)
    with _private_directory(directory) as dfd:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=dfd)
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(tmp, filename, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
            os.fsync(dfd)
        finally:
            os.unlink(tmp, dir_fd=dfd)
    return review.source


def _pairs(items):
    result = {}
    for name, value in items:
        if name in result:
            raise ValueError("Duplicate receipt field")
        result[name] = value
    return result


def _read(dfd, filename):
    fd = os.open(_name(filename), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                 dir_fd=dfd)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid()
                or stat.S_IMODE(st.st_mode) != 0o600 or st.st_nlink != 1
                or st.st_size > _MAX_RECEIPT_BYTES):
            raise ValueError("Receipt must be an owner-only regular file")
        data = stream.read(_MAX_RECEIPT_BYTES + 1)
    if len(data) > _MAX_RECEIPT_BYTES:
        raise ValueError("Receipt too large")
    data = json.loads(data.decode("utf-8"), object_pairs_hook=_pairs)
    if (type(data) is not dict or data.keys() != {"schema", "claim", "source"}
            or data["schema"] != _SCHEMA):
        raise ValueError("Unsupported receipt schema")
    def typed(field, cls):
        values = data[field]
        if type(values) is not dict or type(values.get("applicability")) is not dict:
            raise ValueError("Invalid receipt fields")
        other = values.copy()
        other["applicability"] = Applicability(**other["applicability"])
        return cls(**other)
    claim, source = typed("claim", Specification), typed("source", ReviewedSource)
    _claim_for(claim, source)
    return claim, source


def _catalog_names(dfd):
    with os.scandir(dfd) as entries:
        result = []
        for i, entry in enumerate(entries):
            if i >= _MAX_CATALOG_ENTRIES:
                raise ValueError("Receipt catalog entry limit exceeded")
            if re.fullmatch(r"\.review-[0-9a-f]{32}", entry.name):
                # An unpublished receipt is not an accepted operator record.
                continue
            result.append(_name(entry.name))
        return tuple(sorted(result))


def _stamp(dfd):
    st = os.fstat(dfd)
    return st.st_mtime_ns, st.st_ctime_ns


def _resolve_catalog(db, *, scope, label, directory, claim=None):
    try:
        with _private_directory(directory) as dfd:
            stamp = _stamp(dfd)
            reviewed = []
            first = None
            for filename in _catalog_names(dfd):
                recorded, source = _read(dfd, filename)
                if recorded.applicability != scope:
                    return Lookup(Verification(Verdict.OUT_OF_SCOPE))
                if recorded.label != label:
                    continue
                if (len(reviewed) >= MAX_RECORDS
                        or verify_specification(db, recorded, scope=scope,
                                                reviewed=(source,)).verdict is not Verdict.VERIFIED):
                    return Lookup(Verification(Verdict.UNAVAILABLE))
                reviewed.append(source)
                if first is None:
                    first = recorded
            if _stamp(dfd) != stamp:
                return Lookup(Verification(Verdict.UNAVAILABLE))
            proposal = claim if claim is not None else first
            if proposal is None:
                return Lookup(Verification(Verdict.NO_EVIDENCE))
            result = verify_specification(db, proposal, scope=scope, reviewed=tuple(reviewed))
            if _stamp(dfd) != stamp:
                return Lookup(Verification(Verdict.UNAVAILABLE))
            if result.verdict is not Verdict.VERIFIED:
                return Lookup(result)
            decimal = Decimal(proposal.value)
            value = format(decimal, "f") if decimal else "0"
            if "." in value:
                value = value.rstrip("0").rstrip(".")
            return Lookup(result, Specification(scope, label, value, proposal.unit))
    except (OSError, TypeError, ValueError, UnicodeError, RecursionError):
        return Lookup(Verification(Verdict.UNAVAILABLE))


def verify_receipts(db, claim, *, scope, directory):
    """Check a proposal against the owner's entire bounded catalog."""
    if type(claim) is not Specification or type(scope) is not Applicability or claim.applicability != scope:
        return Verification(Verdict.OUT_OF_SCOPE)
    return _resolve_catalog(db, scope=scope, label=claim.label, directory=directory,
                            claim=claim).verification


def lookup_receipts(db, *, scope, label, directory):
    """Return exact value/unit only under the same verification as a proposal."""
    try:
        # Use the shared typed validation for scope and field syntax. This
        # private validation value never participates in the actual lookup.
        Specification(scope, label, "0", "mm")
    except ValueError:
        return Lookup(Verification(Verdict.OUT_OF_SCOPE))
    return _resolve_catalog(db, scope=scope, label=label, directory=directory)


def _lookup_output(result):
    payload = {"verdict": result.verification.verdict.value}
    if result.specification is not None:
        payload["specification"] = asdict(result.specification)
        payload["sources"] = [asdict(source) for source in result.verification.sources]
    return payload


def main(argv=None):
    import manual_rag
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=manual_rag.SOURCE)
    parser.add_argument("--index", type=Path, default=manual_rag.INDEX)
    for field in ("machine", "revision", "label"):
        parser.add_argument("--" + field, required=True)
    parser.add_argument("--model-year", required=True, type=int)
    parser.add_argument("--value")
    parser.add_argument("--unit")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("preview", "issue"):
        child = commands.add_parser(name)
        child.add_argument("--document", required=True)
        for field in ("page", "part", "line"):
            child.add_argument("--" + field, required=True, type=int)
        if name == "issue":
            child.add_argument("--directory", required=True, type=Path)
            child.add_argument("--filename", required=True)
            child.add_argument("--confirm", required=True)
    for name in ("verify", "lookup"):
        child = commands.add_parser(name)
        child.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "lookup":
        if args.value is not None or args.unit is not None:
            parser.error("lookup does not take --value or --unit")
    elif args.value is None or args.unit is None:
        parser.error("preview, issue and verify require --value and --unit")
    try:
        scope = Applicability(args.machine, args.model_year, args.revision)
        claim = (None if args.command == "lookup" else
                 Specification(scope, args.label, args.value, args.unit))
        manual_rag.checked_paths(args.source, args.index)
        with closing(manual_rag.connect_source(args.source)) as db:
            if args.command == "lookup":
                result = lookup_receipts(db, scope=scope, label=args.label, directory=args.directory)
                print(json.dumps(_lookup_output(result), ensure_ascii=True))
                return 0 if result.verification.verdict is Verdict.VERIFIED else 1
            if args.command == "verify":
                result = verify_receipts(db, claim, scope=scope, directory=args.directory)
                print(json.dumps({"verdict": result.verdict.value}))
                return 0 if result.verdict is Verdict.VERIFIED else 1
            locator = dict(document=args.document, page=args.page, part=args.part, line=args.line)
            if args.command == "preview":
                review = prepare_review(db, claim, **locator)
                print(json.dumps({"confirmation": review.confirmation,
                                  "excerpt": review.excerpt, "source": asdict(review.source)},
                                 ensure_ascii=True, indent=2))
            else:
                issue_receipt(db, claim, **locator, directory=args.directory,
                              filename=args.filename, confirm=args.confirm)
                print(json.dumps({"issued": args.filename}))
    except (manual_rag.RetrievalUnavailable, OSError, sqlite3.Error, ValueError):
        parser.exit(1, "Review not completed: check the approved corpus, exact fields, and local receipt storage.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
