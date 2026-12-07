"""Deterministic, opt-in verification of reviewed one-line specifications.

The caller supplies a trusted scope and its complete applicable, human-reviewed
record set. Neither model text nor retrieval results can create those records.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from hashlib import sha256
import re
import sqlite3

MAX_RECORDS = 16
MAX_EXCERPT_CHARS = 8192
_HEX = re.compile(r"[0-9a-f]{64}")
_LABEL = re.compile(r"[A-Za-z][A-Za-z0-9 /()-]{0,79}")
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._+/-]{0,79}")
_NUMBER = re.compile(r"-?[0-9]{1,12}(?:\.[0-9]{1,8})?")
_UNITS = frozenset({"N·m", "Nm", "lbf·ft", "lb-ft", "mm", "cm", "in", "V",
                    "mV", "A", "mA", "kPa", "MPa", "bar", "psi", "L", "mL",
                    "g", "kg", "°C", "°F", "rpm"})


@dataclass(frozen=True)
class Applicability:
    machine: str
    model_year: int
    revision: str

    def __post_init__(self):
        if (not isinstance(self.machine, str) or not _IDENTIFIER.fullmatch(self.machine)
                or self.machine != self.machine.strip()
                or type(self.model_year) is not int or not 1900 <= self.model_year <= 2200
                or not isinstance(self.revision, str) or not _IDENTIFIER.fullmatch(self.revision)
                or self.revision != self.revision.strip()):
            raise ValueError("Exact machine, model year, and revision required")


@dataclass(frozen=True)
class Specification:
    applicability: Applicability
    label: str
    value: str
    unit: str

    def __post_init__(self):
        if (type(self.applicability) is not Applicability
                or not isinstance(self.label, str) or not _LABEL.fullmatch(self.label)
                or self.label != self.label.strip()
                or not isinstance(self.value, str) or not _NUMBER.fullmatch(self.value)
                or not isinstance(self.unit, str) or self.unit not in _UNITS):
            raise ValueError("A specification requires a canonical label, decimal and unit")


@dataclass(frozen=True)
class ReviewedSource:
    applicability: Applicability
    label: str
    document_sha256: str
    page: int
    part: int
    excerpt_sha256: str
    line: int  # 1-based within the exact reviewed excerpt

    def __post_init__(self):
        if (type(self.applicability) is not Applicability
                or not isinstance(self.label, str) or not _LABEL.fullmatch(self.label)
                or self.label != self.label.strip()
                or any(not isinstance(x, str) or not _HEX.fullmatch(x) for x in
                       (self.document_sha256, self.excerpt_sha256))
                or type(self.page) is not int or not 1 <= self.page <= 100_000
                or type(self.part) is not int or not 0 <= self.part <= 100_000
                or type(self.line) is not int or not 1 <= self.line <= MAX_EXCERPT_CHARS):
            raise ValueError("Invalid reviewed source locator")


class Verdict(str, Enum):
    VERIFIED = "verified"
    NO_EVIDENCE = "no_evidence"
    OUT_OF_SCOPE = "out_of_scope"
    UNAVAILABLE = "unavailable"
    CONFLICT = "conflict"
    MISMATCH = "mismatch"


@dataclass(frozen=True)
class Verification:
    verdict: Verdict
    sources: tuple[ReviewedSource, ...] = ()


def _read_specification(db: sqlite3.Connection, source: ReviewedSource) -> tuple[Decimal, str] | None:
    # One statement checks current approval and loads only the pinned excerpt.
    rows = db.execute("""
        SELECT CASE WHEN length(CAST(e.text AS BLOB)) <= ? THEN e.text END
        FROM excerpts AS e JOIN documents AS d ON d.sha256 = e.sha256
        WHERE e.sha256 = ? AND e.page = ? AND e.part = ?
          AND d.status = 'approved' AND d.reviewed = 1 AND d.excerpts > 0
        LIMIT 2
    """, (MAX_EXCERPT_CHARS * 4, source.document_sha256,
          source.page, source.part)).fetchall()
    if len(rows) != 1 or not isinstance(rows[0][0], str):
        return None
    excerpt = rows[0][0]
    if len(excerpt) > MAX_EXCERPT_CHARS or sha256(excerpt.encode()).hexdigest() != source.excerpt_sha256:
        return None
    lines = excerpt.splitlines()
    if source.line > len(lines):
        return None
    line = lines[source.line - 1]
    # An exact, standalone field; prose, ranges, tolerances and conversions
    # are deliberately not inferred. Escape the trusted label as literal text.
    m = re.fullmatch(re.escape(source.label) + r": (" + _NUMBER.pattern + r") (\S+)", line)
    if m is None or m[2] not in _UNITS:
        return None
    return Decimal(m[1]), m[2]


def verify_specification(
    db: sqlite3.Connection,
    claim: Specification,
    *,
    scope: Applicability,
    reviewed: tuple[ReviewedSource, ...],
) -> Verification:
    """Verify an exact scalar from a fresh, consistent read of the ingest DB.

    Do not use a model-supplied list of locators or a pre-existing transaction;
    either could suppress a known conflict or obscure an approval change. This
    result is scoped to the records supplied, not to the entire corpus.
    """
    if type(claim) is not Specification or type(scope) is not Applicability or claim.applicability != scope:
        return Verification(Verdict.OUT_OF_SCOPE)
    if (type(reviewed) is not tuple or len(reviewed) > MAX_RECORDS
            or any(type(r) is not ReviewedSource for r in reviewed)):
        return Verification(Verdict.UNAVAILABLE)
    relevant = tuple(dict.fromkeys(r for r in reviewed
                                   if r.applicability == scope and r.label == claim.label))
    if not relevant:
        return Verification(Verdict.NO_EVIDENCE)
    try:
        if db.in_transaction:
            return Verification(Verdict.UNAVAILABLE)
        db.execute("BEGIN")
        try:
            values = [_read_specification(db, r) for r in relevant]
        finally:
            db.rollback()
    except (sqlite3.Error, UnicodeError, AttributeError):
        return Verification(Verdict.UNAVAILABLE)
    if None in values:
        return Verification(Verdict.UNAVAILABLE)
    if len(set(values)) != 1:
        return Verification(Verdict.CONFLICT)
    if values[0] != (Decimal(claim.value), claim.unit):
        return Verification(Verdict.MISMATCH)
    return Verification(Verdict.VERIFIED, relevant)
