"""SQLite coverage for no-op PDF refresh, repair, and revocation."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'gentoo'))
import continuous_research as cr


class PdfInventoryRefreshTests(unittest.TestCase):
    sha = 'a' * 64
    other = 'b' * 64
    source_id = 'pdf:' + sha

    @staticmethod
    def open_db(uri):
        db = sqlite3.connect(uri, uri=True, isolation_level=None)
        db.row_factory = sqlite3.Row
        return db

    @contextmanager
    def open_ledger(self, path):
        with closing(self.open_db(self.ledger_uri)) as db, db:
            yield db

    def setUp(self):
        self.source_uri = 'file:source-' + uuid4().hex + '?mode=memory&cache=shared'
        self.ledger_uri = 'file:ledger-' + uuid4().hex + '?mode=memory&cache=shared'
        self.pdf = self.open_db(self.source_uri)
        self.ledger = self.open_db(self.ledger_uri)
        self.addCleanup(self.pdf.close)
        self.addCleanup(self.ledger.close)
        self.pdf.executescript("""
            CREATE TABLE documents (sha256 TEXT PRIMARY KEY, filename TEXT,
                status TEXT, reviewed INTEGER, pages INTEGER,
                excerpts INTEGER, updated_at INTEGER);
            CREATE TABLE excerpts (sha256 TEXT, page INTEGER, part INTEGER,
                text TEXT, PRIMARY KEY(sha256,page,part));
        """)
        for p in (
            patch.object(cr, 'connect', side_effect=self.open_ledger),
            patch.object(cr, '_manual_connection',
                         side_effect=lambda source, index: self.open_db(self.source_uri)),
        ):
            p.start()
            self.addCleanup(p.stop)
        cr.init_schema('test-ledger')
        self.ledger.executescript("""
            CREATE TABLE jobs (state TEXT, worker TEXT NOT NULL DEFAULT '');
            CREATE TABLE research_jobs (id TEXT, spec TEXT, source_text TEXT,
                source_sha256 TEXT, state TEXT);
            CREATE TABLE section_writes (operation TEXT);
            CREATE TRIGGER watch_section_insert AFTER INSERT ON cr_sections
                BEGIN INSERT INTO section_writes VALUES ('insert'); END;
            CREATE TRIGGER watch_section_update AFTER UPDATE ON cr_sections
                BEGIN INSERT INTO section_writes VALUES ('update'); END;
            CREATE TABLE source_metadata_writes (source_id TEXT);
            CREATE TRIGGER watch_metadata_update AFTER UPDATE OF
                title,revision,extraction_status,reviewed,pages,extracted_parts,
                missing_pages,eligible,present,updated ON cr_sources
                BEGIN INSERT INTO source_metadata_writes VALUES (new.id); END;
        """)
        self.research = cr.ContinuousResearch('test-ledger')

    def add(self, sha=None, status='approved', text='A' * (cr.CHUNK + 2)):
        sha = sha or self.sha
        self.pdf.execute('INSERT INTO documents VALUES (?,?,?,?,?,?,?)',
                         (sha, sha[0] + ' manual', status,
                          int(status == 'approved'), 3, int(bool(text)), 100))
        if text:
            self.pdf.execute('INSERT INTO excerpts VALUES (?,?,?,?)',
                             (sha, 2, 1, text))

    def scan(self, stamp):
        with patch.object(cr.time, 'time_ns', return_value=stamp):
            return self.research.inventory()

    def clear_observations(self):
        self.ledger.execute('DELETE FROM section_writes')
        self.ledger.execute('DELETE FROM source_metadata_writes')

    def section_writes(self):
        return self.ledger.execute('SELECT count(*) FROM section_writes').fetchone()[0]

    def metadata_writes(self):
        return self.ledger.execute('SELECT count(*) FROM source_metadata_writes').fetchone()[0]

    def source_row(self, source_id=None):
        return self.ledger.execute('SELECT * FROM cr_sources WHERE id=?',
                                   (source_id or self.source_id,)).fetchone()

    def enable_and_claim(self):
        self.ledger.execute("UPDATE cr_config SET mode='running' WHERE id=1")
        lease = self.research.claim()
        self.assertIsNotNone(lease)
        return lease

    def test_second_identical_scan_only_refreshes_generation_markers(self):
        self.add()
        self.add(self.other, status='failed', text='')
        report = self.scan(11)
        old = self.source_row()
        self.clear_observations()
        self.assertEqual(report, self.scan(22))
        self.assertEqual(report, {'sources': 2, 'sections': 2, 'unextracted_pages': 5})
        self.assertEqual(self.section_writes(), 0)
        self.assertEqual(self.metadata_writes(), 0)
        self.assertEqual(self.source_row()['updated'], old['updated'])
        self.assertEqual(self.source_row()['seen'], 22)
        self.assertEqual(self.source_row('pdf:' + self.other)['seen'], 22)
        self.assertEqual(self.ledger.execute('SELECT count(*) FROM cr_events').fetchone()[0], 2)

    def test_title_refresh_does_not_reflag_identical_sections(self):
        self.add()
        self.scan(11)
        previously = self.source_row()['revision']
        self.clear_observations()
        self.pdf.execute('UPDATE documents SET filename=? WHERE sha256=?',
                         ('Renamed manual', self.sha))
        self.scan(22)
        self.assertEqual(self.source_row()['title'], 'Renamed manual')
        self.assertEqual(self.source_row()['revision'], previously)
        self.assertEqual(self.metadata_writes(), 1)
        self.assertEqual(self.section_writes(), 0)

    def test_fresh_content_is_hashed_despite_unchanged_catalog_metadata(self):
        self.add()
        self.scan(11)
        lease = self.enable_and_claim()
        self.pdf.execute('UPDATE excerpts SET text=? WHERE sha256=?',
                         ('B' * (cr.CHUNK + 2), self.sha))
        self.scan(22)
        self.assertNotEqual(self.source_row()['revision'], lease['source_revision'])
        self.assertFalse(self.research.finish(lease, 'Unreviewed stale answer'))
        self.assertEqual(self.ledger.execute('SELECT count(*) FROM cr_results').fetchone()[0], 0)
        self.assertEqual(self.ledger.execute('SELECT count(*) FROM cr_sections').fetchone()[0], 4)
        self.assertEqual(self.ledger.execute('SELECT count(*) FROM cr_sections WHERE current=1')
                         .fetchone()[0], 2)

    def test_eligibility_changes_fence_existing_leases(self):
        self.add()
        self.scan(11)
        lease = self.enable_and_claim()
        self.pdf.execute("UPDATE documents SET status='failed',reviewed=0 WHERE sha256=?",
                         (self.sha,))
        self.scan(22)
        self.assertEqual(self.source_row()['eligible'], 0)
        self.assertFalse(self.research.finish(lease, 'Unreviewed stale answer'))
        self.assertIsNone(self.research.claim())

    def test_partial_materialization_is_repaired_at_same_content_digest(self):
        self.add()
        self.scan(11)
        previous = self.source_row()['revision']
        self.ledger.execute('DELETE FROM cr_sections WHERE byte_offset=?', (cr.CHUNK,))
        self.ledger.execute('UPDATE cr_sections SET chars=1 WHERE byte_offset=0')
        self.scan(22)
        self.assertEqual(self.source_row()['revision'], previous)
        self.assertEqual([tuple(r) for r in self.ledger.execute(
            'SELECT byte_offset,chars FROM cr_sections WHERE current=1 ORDER BY byte_offset'
        )], [(0,cr.CHUNK),(cr.CHUNK,2)])

    def test_removed_document_is_not_rewritten_and_can_reappear(self):
        self.add()
        self.scan(11)
        previous = self.source_row()['revision']
        self.pdf.execute('DELETE FROM documents WHERE sha256=?', (self.sha,))
        self.pdf.execute('DELETE FROM excerpts WHERE sha256=?', (self.sha,))
        self.scan(22)
        self.assertEqual(self.source_row()['present'], 0)
        self.assertEqual(self.ledger.execute('SELECT count(*) FROM cr_sections WHERE current=1')
                         .fetchone()[0], 0)
        self.clear_observations()
        self.scan(33)
        self.assertEqual(self.section_writes(), 0)
        self.assertEqual(self.metadata_writes(), 0)
        self.assertEqual(self.ledger.execute("SELECT count(*) FROM cr_events WHERE kind='removed'")
                         .fetchone()[0], 1)
        self.add()
        self.scan(44)
        self.assertEqual(self.source_row()['present'], 1)
        self.assertEqual(self.source_row()['revision'], previous)
        self.assertEqual(self.ledger.execute('SELECT count(*) FROM cr_sections WHERE current=1')
                         .fetchone()[0], 2)

    def test_partial_inventory_failure_does_not_mark_unseen_documents_removed(self):
        self.add()
        self.add(self.other)
        self.scan(11)
        owner = self

        class FailingCatalog:
            def __init__(self):
                self.db = owner.open_db(owner.source_uri)

            def execute(self, sql, params=()):
                if params == (owner.other,):
                    raise sqlite3.OperationalError('synthetic read outage')
                return self.db.execute(sql, params)

            def close(self):
                self.db.close()

        with patch.object(cr, '_manual_connection', return_value=FailingCatalog()):
            with self.assertRaises(sqlite3.OperationalError):
                self.scan(22)
        self.assertEqual(self.source_row()['seen'], 22)
        unseen = self.source_row('pdf:' + self.other)
        self.assertEqual((unseen['seen'], unseen['present']), (11,1))
        self.assertEqual(self.ledger.execute("SELECT count(*) FROM cr_events WHERE kind='removed'")
                         .fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
