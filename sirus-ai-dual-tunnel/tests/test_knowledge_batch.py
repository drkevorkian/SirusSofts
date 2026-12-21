import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gentoo"))
from knowledge import KnowledgeIndex
from knowledge_batch import install_batch, MAX_BYTES, MAX_RECORDS


def row(text, reviewed=True):
    return {"kind": "sirus-ai-document-v1", "title": "Fixture", "profile": "mechanics",
            "source": "", "text": text, "reviewed": reviewed,
            "sha256": hashlib.sha256(text.encode()).hexdigest()}


def pack(body, **override):
    fields = {"kind": "sirus-ai-knowledge-batch-v1", "size": len(body),
              "records": body.count(b"\n"), "sha256": hashlib.sha256(body).hexdigest()}
    return json.dumps(fields | override).encode() + b"\n" + body


def lines(*texts):
    return b"".join(json.dumps(row(text), ensure_ascii=False).encode() + b"\n" for text in texts)


class TestKnowledgeBatch(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.destination = Path(self.temp.name, "published.jsonl")
        self.old = lines("last good")
        self.destination.write_bytes(self.old)

    def assert_rejected(self, payload):
        with self.assertRaises(ValueError):
            install_batch(io.BytesIO(payload), self.destination)
        self.assertEqual(self.destination.read_bytes(), self.old)
        self.assertEqual(list(self.destination.parent.iterdir()), [self.destination])

    def test_complete_batch_replaces_previous_and_is_private(self):
        body = lines("révision", "вісь")
        self.assertEqual(install_batch(io.BytesIO(pack(body)), self.destination), 2)
        self.assertEqual(self.destination.read_bytes(), body)
        self.assertEqual(self.destination.stat().st_mode & 0o777, 0o600)
        self.assertEqual(len(KnowledgeIndex.from_file(self.destination).records), 2)

    def test_exact_line_truncation_preserves_prior_batch(self):
        first, second = lines("first"), lines("second")
        self.assert_rejected(pack(first + second)[:-len(second)])

    def test_modified_bytes_and_extra_bytes_are_rejected(self):
        body = lines("first")
        for b in (pack(body).replace(b'"first"', b'"other"'), pack(body) + b"\n"):
            with self.subTest():
                self.assert_rejected(b)

    def test_wrong_count_and_unapproved_record_are_rejected(self):
        self.assert_rejected(pack(lines("first"), records=2))
        self.assert_rejected(pack(json.dumps(row("unreviewed", False)).encode() + b"\n"))

    def test_empty_and_capacity_limits_preserve_prior_batch(self):
        for b in (pack(b""), pack(lines("first"), size=MAX_BYTES + 1),
                  pack(lines("first"), records=MAX_RECORDS + 1)):
            with self.subTest():
                self.assert_rejected(b)

    def test_full_record_limit_keeps_last_reference_searchable(self):
        first = lines("Repeated fixture") * (MAX_RECORDS - 1)
        last = lines("unique-last-spindle-reference")
        body = first + last
        self.assertEqual(install_batch(io.BytesIO(pack(body)), self.destination), 8192)
        self.assertEqual(self.destination.read_bytes(), body)
        index = KnowledgeIndex.from_file(self.destination)
        self.assertEqual(len(index.records), MAX_RECORDS)
        self.assertEqual(index.retrieve("unique-last-spindle-reference", "mechanics")[0]["text"],
                         "unique-last-spindle-reference")
        separate = self.destination.parent / "oversized.jsonl"
        separate.write_bytes(body + last)
        with self.assertRaisesRegex(ValueError, "8,192"):
            KnowledgeIndex.from_file(separate)
        with self.assertRaises(ValueError):
            install_batch(io.BytesIO(pack(body + last)), self.destination)
        self.assertEqual(self.destination.read_bytes(), body)

    def test_invalid_or_duplicate_manifest_is_rejected(self):
        self.assert_rejected(b"not-a-manifest\n")
        self.assert_rejected(pack(lines("first")).replace(b'"size":', b'"size": 1, "size":'))

    @unittest.skipUnless(os.environ.get("SIRUS_PHP_BATCH_FIXTURE"), "exact PHP fixture not provided")
    def test_reads_actual_php_batch(self):
        with Path(os.environ["SIRUS_PHP_BATCH_FIXTURE"]).open("rb") as fixture:
            self.assertEqual(install_batch(fixture, self.destination), 2)
        records = KnowledgeIndex.from_file(self.destination).records
        self.assertEqual([item["text"] for item in records], ["Torque fixture", "Ukrainian fixture: вісь"])


if __name__ == "__main__":
    unittest.main()
