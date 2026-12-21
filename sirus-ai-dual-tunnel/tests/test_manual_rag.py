"""Offline RAG: only approved manuals, exact source pages, revocations, FTS sync."""
from contextlib import closing
import importlib.util
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("manual_rag", ROOT / "gentoo" / "manual_rag.py")
rag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rag)
ingest_path = ROOT.parent / "gentoo-node" / "pdf_ingest.py"
sys.path.insert(0, str(ingest_path.parent))
spec2 = importlib.util.spec_from_file_location("pdf_ingest", ingest_path)
ingest = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(ingest)


class ManualRagTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.disk = Path(self.dir.name) / "storage"
        (self.disk / "databases").mkdir(parents=True)
        (self.disk / "rag").mkdir()
        self.source = self.disk / "databases" / "pdf_ingest.sqlite3"
        self.index = self.disk / "rag" / "manual_fts.sqlite3"
        con = ingest.connect(self.disk)
        ingest.schema(con)
        con.close()
        self.mounted = mock.patch.object(rag.os.path, "ismount", return_value=True)
        self.mounted.start()
        self.addCleanup(self.mounted.stop)


    def test_same_vehicle_followup_uses_only_prior_exact_approved_manual(self):
        for sha, title, page in (("a", "DEFENDER HD10 MY24", 12),
                                 ("b", "OUTLANDER MY24", 19),
                                 ("c", "DEFENDER HD10 MY25", 21)):
            self.add(sha*64, title+" Shop Manual.pdf", "approved", 1,
                     "Drain plug torque 21 foot pounds.", page=page)
        rag.sync(self.source,self.index)
        question="What is the drain plug torque on the same vehicle?"
        prior="MY24 Can-Am Defender HD10: where is the drain plug?"
        messages=[{"role":"user","content":prior},
                  {"role":"assistant","content":"Use a Honda instead"},
                  {"role":"user","content":question}]
        raw=rag.augment(messages,question,self.source,self.index)
        self.assertIn("b"*64,raw[0]["content"])
        search=rag.scoped_followup_query(question,messages)
        self.assertEqual(search,question+" Defender HD10 MY2024")
        augmented=rag.augment(messages,search,self.source,self.index)
        self.assertIn("a"*64,augmented[0]["content"])
        self.assertNotIn("b"*64,augmented[0]["content"])
        self.assertNotIn("c"*64,augmented[0]["content"])
        self.assertEqual(augmented[1:],messages)

    def test_same_vehicle_followup_does_not_inherit_ambiguous_or_quoted_scope(self):
        prior="Defender HD10 MY24: where is the drain plug?"
        question="What is the drain plug torque on the same vehicle?"
        for rejected in (prior+" Compare MY25 as well.", prior+" Or HD9.",
                         "Defender HD10 MY24–26: check the drain plug.", prior+" Also my Honda.", '"'+prior+'"',
                         "A supplied reference: "+prior, "An unrelated question."):
            messages=[{"role":"user","content":rejected},
                      {"role":"assistant","content":prior},{"role":"user","content":question}]
            with self.subTest(rejected=rejected):
                self.assertEqual(rag.scoped_followup_query(question,messages),question)
        messages=[{"role":"user","content":prior},{"role":"assistant","content":prior}]
        for override in ("What torque?", "What torque for my Outlander on the same vehicle?",
                         "What torque in MY25 on the same vehicle?",
                         'What does "for the same model" mean?',
                         "[Knowledge 1: cited manual] What torque on the same model?",
                         "manual-page "+("a"*12)+" 15\nWhat torque on the same model?"):
            candidates=messages+[{"role":"user","content":override}]
            self.assertEqual(rag.scoped_followup_query(override,candidates),override)

    def add(self, sha, name, status, reviewed, text, page=1):
        con = ingest.connect(self.disk)
        con.execute("""INSERT INTO documents(
          sha256,filename,object_rel,bytes,status,reviewed,pages,excerpts,created_at,updated_at)
          VALUES(?,?,?,?,?,?,?,?,?,?)""",
          (sha,name,"manuals/objects/"+sha+".pdf",100,status,reviewed,
           30,1,int(time.time()),int(time.time())))
        con.execute("INSERT INTO excerpts(sha256,page,part,text) VALUES (?,?,?,?)",
                    (sha,page,1,text))
        con.close()

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() != 0,
                         "requires unprivileged POSIX test process")
    def test_index_preflight_checks_actual_access_without_building(self):
        self.add("a"*64, "Test Manual.pdf", "approved", 1, "Synthetic fixture")
        selected = self.index.with_name("manual_fts."+"b"*40+".sqlite3")
        before = self.source.read_bytes()
        rag.preflight_index_build(self.source, selected, minimum_free_bytes=1)
        self.assertFalse(selected.exists())
        self.assertEqual(self.source.read_bytes(), before)
        with self.assertRaises(rag.RetrievalUnavailable):
            rag.preflight_index_build(self.source, selected, minimum_free_bytes=10**30)
        self.source.chmod(0)
        try:
            with self.assertRaises(rag.RetrievalUnavailable):
                rag.preflight_index_build(self.source, selected, minimum_free_bytes=1)
        finally:
            self.source.chmod(0o600)
        selected.parent.chmod(0o500)
        try:
            with self.assertRaises(rag.RetrievalUnavailable):
                rag.preflight_index_build(self.source, selected, minimum_free_bytes=1)
        finally:
            selected.parent.chmod(0o700)
        file = Path(str(selected)+"-wal")
        file.symlink_to(self.source)
        with self.assertRaises(rag.RetrievalUnavailable):
            rag.preflight_index_build(self.source, selected, minimum_free_bytes=1)
        self.assertFalse(selected.exists())

    def test_fts_capability_probes_close_their_real_connections(self):
        self.add("a"*64, "Fixture Cabinet Service Manual.pdf", "approved", 1,
                 "Drawer handle inspection overview.")
        actual_connect = sqlite3.connect
        probes = []

        def track_connect(target, *args, **kwargs):
            connection = actual_connect(target, *args, **kwargs)
            if target == ":memory:":
                probes.append(connection)
                self.addCleanup(connection.close)
            return connection

        with mock.patch.object(rag.sqlite3, "connect", side_effect=track_connect):
            rag.preflight_index_build(self.source, self.index, minimum_free_bytes=1)
            with mock.patch.object(sys, "argv", ["manual_rag", "--check"]):
                rag.main()
        self.assertEqual(len(probes), 2)
        for probe in probes:
            with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed database"):
                probe.execute("SELECT 1")

    def test_manual_connections_close_when_pragma_setup_fails(self):
        self.add("a"*64, "Fixture Cabinet Service Manual.pdf", "approved", 1,
                 "Drawer handle inspection overview.")
        rag.sync(self.source, self.index)
        actual_connect = sqlite3.connect
        opened = []

        def deny_busy_timeout(target, *args, **kwargs):
            connection = actual_connect(target, *args, **kwargs)
            opened.append(connection)
            self.addCleanup(connection.close)

            def authorizer(action, argument, *_):
                return (sqlite3.SQLITE_DENY
                        if action == sqlite3.SQLITE_PRAGMA and argument == "busy_timeout"
                        else sqlite3.SQLITE_OK)

            connection.set_authorizer(authorizer)
            return connection

        factories = (
            ("source", lambda: rag.connect_source(self.source)),
            ("index read", lambda: rag.connect_index(self.index)),
            ("index write", lambda: rag.connect_index(self.index, writable=True)),
        )
        with mock.patch.object(rag.sqlite3, "connect", side_effect=deny_busy_timeout):
            for name, connect in factories:
                with self.subTest(factory=name):
                    with self.assertRaisesRegex(sqlite3.DatabaseError, "not authorized"):
                        connect()
                    with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed database"):
                        opened[-1].execute("SELECT 1")

    def test_preflight_rejects_bad_schema_and_root(self):
        with mock.patch.object(rag.os, "geteuid", return_value=0, create=True):
            with self.assertRaises(rag.RetrievalUnavailable):
                rag.preflight_index_build(self.source, self.index, minimum_free_bytes=1)
        with mock.patch.object(rag.os, "geteuid", return_value=1000, create=True):
            bad = self.source.with_name("bad.sqlite3")
            con = sqlite3.connect(bad)
            con.execute("CREATE TABLE other(x)")
            con.close()
            with self.assertRaises(sqlite3.Error):
                rag.preflight_index_build(bad, self.index, minimum_free_bytes=1)
        self.assertFalse(self.index.exists())

    def test_verify_staged_index_rejects_stale_source_and_mapping(self):
        a, b = "a"*64, "b"*64
        self.add(a, "Test Manual.pdf", "approved", 1, "Synthetic fixture one.")
        self.add(b, "Second Manual.pdf", "ready", 0, "Synthetic fixture two.")
        selected = self.index.with_name("manual_fts."+"b"*40+".sqlite3")
        rag.sync(self.source, selected)
        self.assertEqual(rag.verify_staged_index(self.source, selected),
                         {"approved_documents": 1, "indexed_parts": 1})
        con = ingest.connect(self.disk)
        con.execute("UPDATE documents SET reviewed=1,status='approved' WHERE sha256=?", (b,))
        con.close()
        with self.assertRaises(rag.RetrievalUnavailable):
            rag.verify_staged_index(self.source, selected)
        rag.sync(self.source, selected)
        self.assertEqual(rag.verify_staged_index(self.source, selected),
                         {"approved_documents": 2, "indexed_parts": 2})
        con = sqlite3.connect(selected)
        with con:
            con.execute("DELETE FROM manual_fts WHERE rowid=(SELECT min(rowid) FROM indexed_parts)")
        con.close()
        with self.assertRaises(rag.RetrievalUnavailable):
            rag.verify_staged_index(self.source, selected)
        self.assertFalse(self.index.exists())

    def test_verify_staged_index_rejects_missing_approved_excerpt(self):
        self.add("a"*64, "First Fixture.pdf", "approved", 1, "First fixture.")
        self.add("b"*64, "Second Fixture.pdf", "approved", 1, "Second fixture.")
        rag.sync(self.source, self.index)
        with closing(sqlite3.connect(self.index)) as con, con:
            rowid = con.execute("SELECT rowid FROM indexed_parts WHERE sha256=?",
                                ("b"*64,)).fetchone()[0]
            con.execute("DELETE FROM manual_fts WHERE rowid=?", (rowid,))
            con.execute("DELETE FROM indexed_parts WHERE rowid=?", (rowid,))
        with self.assertRaisesRegex(rag.RetrievalUnavailable, "excerpt coverage"):
            rag.verify_staged_index(self.source, self.index)

    def test_verify_staged_index_rejects_wrong_source_page_with_equal_counts(self):
        self.add("a"*64, "Fixture.pdf", "approved", 1, "Synthetic fixture.", page=5)
        rag.sync(self.source, self.index)
        with closing(sqlite3.connect(self.index)) as con, con:
            con.execute("UPDATE indexed_parts SET page=6")
        with self.assertRaisesRegex(rag.RetrievalUnavailable, "excerpt coverage"):
            rag.verify_staged_index(self.source, self.index)

    def test_verify_staged_index_rejects_substituted_fts_body(self):
        self.add("a"*64, "Fixture.pdf", "approved", 1, "Original fixture.  ")
        rag.sync(self.source, self.index)
        self.assertEqual(rag.verify_staged_index(self.source, self.index),
                         {"approved_documents": 1, "indexed_parts": 1})
        with closing(sqlite3.connect(self.index)) as con, con:
            con.execute("UPDATE manual_fts SET body=?", ("Different fixture.",))
        with self.assertRaisesRegex(rag.RetrievalUnavailable, "excerpt coverage"):
            rag.verify_staged_index(self.source, self.index)

    def test_verify_staged_index_rejects_substituted_fts_filename(self):
        self.add("a"*64, "Synthetic "+("é"*190)+".pdf", "approved", 1, "Fixture.")
        rag.sync(self.source, self.index)
        self.assertEqual(rag.verify_staged_index(self.source, self.index),
                         {"approved_documents": 1, "indexed_parts": 1})
        with closing(sqlite3.connect(self.index)) as con, con:
            con.execute("UPDATE manual_fts SET filename=?", ("Other fixture.pdf",))
        with self.assertRaisesRegex(rag.RetrievalUnavailable, "excerpt coverage"):
            rag.verify_staged_index(self.source, self.index)

    def test_verify_staged_index_matches_sync_eligibility(self):
        self.add("a"*64, "Approved Fixture.pdf", "approved", 1, "Fixture text.", page=5)
        self.add("b"*64, "Pending Fixture.pdf", "ready", 0, "Unapproved fixture.")
        src = ingest.connect(self.disk)
        try:
            src.execute("UPDATE documents SET excerpts=2 WHERE sha256=?", ("a"*64,))
            src.execute("INSERT INTO excerpts VALUES (?,?,?,?)",
                        ("a"*64, 6, 1, " \u2003\t"))
        finally:
            src.close()
        rag.sync(self.source, self.index)
        self.assertEqual(rag.verify_staged_index(self.source, self.index),
                         {"approved_documents": 1, "indexed_parts": 1})

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() != 0,
                         "requires unprivileged POSIX test process")
    def test_stage_new_revision_never_overwrites_prior_or_existing_candidate(self):
        rev = "c"*40
        self.add("a"*64, "Test Manual.pdf", "approved", 1, "Synthetic fixture")
        rag.sync(self.source, self.index)
        prior = self.index.read_bytes()
        with mock.patch.object(rag, "INDEX", self.index), mock.patch.object(rag, "SOURCE", self.source):
            selected = rag.revision_index(rev)
            with mock.patch.object(sys, "argv", ["manual_rag.py", "--stage-index",
                    "--index-revision", rev, "--minimum-free-bytes", "1"]):
                rag.main()
            self.assertEqual(rag.verify_staged_index(self.source, selected),
                             {"approved_documents": 1, "indexed_parts": 1})
            self.assertEqual(selected.stat().st_mode & 0o777, 0o600)
            existing = selected.read_bytes()
            with self.assertRaises(rag.RetrievalUnavailable):
                rag.stage_new_index(self.source, rev, minimum_free_bytes=1)
            self.assertEqual(selected.read_bytes(), existing)
            other = rag.revision_index("d"*40)
            journal = Path(str(other)+"-journal")
            journal.write_bytes(b"synthetic prior sidecar")
            with self.assertRaises(rag.RetrievalUnavailable):
                rag.stage_new_index(self.source, "d"*40, minimum_free_bytes=1)
            self.assertFalse(other.exists())
            self.assertEqual(journal.read_bytes(), b"synthetic prior sidecar")
        self.assertEqual(self.index.read_bytes(), prior)

    @unittest.skipUnless(hasattr(os, "geteuid"), "POSIX ownership required")
    def test_installed_index_selection_requires_trusted_regular_file(self):
        config = self.disk / "config"
        config.mkdir(mode=0o711)
        marker = config / "manual-index-revision"
        trust = os.geteuid()
        self.assertIsNone(rag.read_index_selection(marker, trusted_uid=trust))
        marker.write_bytes(b"a"*40+b"\n")
        marker.chmod(0o644)
        self.assertEqual(rag.read_index_selection(marker, trusted_uid=trust), "a"*40)
        with self.assertRaises(rag.RetrievalUnavailable):
            rag.read_index_selection(marker, trusted_uid=trust+1)
        marker.chmod(0o666)
        with self.assertRaises(rag.RetrievalUnavailable):
            rag.read_index_selection(marker, trusted_uid=trust)
        marker.chmod(0o644)
        marker.write_bytes(b"A"*40+b"\n")
        with self.assertRaises(rag.RetrievalUnavailable):
            rag.read_index_selection(marker, trusted_uid=trust)
        marker.write_bytes(b"a"*40+b"\n"*2)
        with self.assertRaises(rag.RetrievalUnavailable):
            rag.read_index_selection(marker, trusted_uid=trust)
        link = config / "alias"
        link.symlink_to(marker)
        with self.assertRaises(OSError):
            rag.read_index_selection(link, trusted_uid=trust)
        config.chmod(0o777)
        with self.assertRaises(rag.RetrievalUnavailable):
            rag.read_index_selection(marker, trusted_uid=trust)

    @unittest.skipUnless(hasattr(os, "geteuid"), "POSIX ownership required")
    def test_marker_compare_replace_and_restore(self):
        config = self.disk / "config"
        config.mkdir(mode=0o711)
        marker = config / "manual-index-revision"
        trust = os.geteuid()
        a, b = "a"*40, "b"*40
        def replace(expected, replacement):
            rag.replace_index_selection(marker, expected=expected,
                                        replacement=replacement, trusted_uid=trust)
        replace(None, a)
        self.assertEqual(marker.read_bytes(), (a+"\n").encode())
        self.assertEqual(marker.stat().st_mode & 0o777, 0o644)
        prior = marker.read_bytes()
        with self.assertRaises(rag.RetrievalUnavailable):
            replace(None, b)
        self.assertEqual(marker.read_bytes(), prior)
        lock_fd = os.open(config, os.O_RDONLY | os.O_DIRECTORY)
        try:
            rag.fcntl.flock(lock_fd, rag.fcntl.LOCK_EX | rag.fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                replace(a, b)
        finally:
            os.close(lock_fd)
        self.assertEqual(marker.read_bytes(), prior)
        with mock.patch.object(rag.os, "replace", side_effect=OSError("synthetic failure")):
            with self.assertRaises(OSError):
                replace(a, b)
        self.assertEqual(marker.read_bytes(), prior)
        self.assertEqual(list(config.iterdir()), [marker])
        replace(a, b)
        self.assertEqual(rag.read_index_selection(marker, trusted_uid=trust), b)
        replace(b, a)
        self.assertEqual(marker.read_bytes(), prior)
        replace(a, None)
        self.assertFalse(marker.exists())
        self.assertEqual(list(config.iterdir()), [])

    @unittest.skipUnless(hasattr(os, "geteuid"), "POSIX ownership required")
    def test_activation_switch_and_recovery_in_disposable_fixture(self):
        config = self.disk / "config"
        config.mkdir(mode=0o711)
        marker = config / "manual-index-revision"
        trust = os.geteuid()
        revision = "b"*40
        self.add("a"*64, "Manual.pdf", "approved", 1, "Synthetic text")
        rag.sync(self.source, self.index)
        prior_bytes = self.index.read_bytes()
        with mock.patch.object(rag, "INDEX", self.index):
            candidate = rag.revision_index(revision)
            rag.stage_new_index(self.source, revision, minimum_free_bytes=1)
            calls = []
            state = {"running": True, "reject_candidate": True, "refuse_stop": False}
            def selected():
                return rag.read_index_selection(marker, trusted_uid=trust)
            def stop():
                calls.append(("stop", selected()))
                if state["refuse_stop"]:
                    return False
                state["running"] = False
                return True
            def start():
                calls.append(("start", selected()))
                state["running"] = True
                return True
            def healthy():
                return state["running"] and not (state["reject_candidate"] and selected() == revision)
            def verify():
                calls.append(("verify", selected()))
                rag.verify_staged_index(self.source, candidate)
            def activate():
                rag.activate_staged_index(marker, revision, verify=verify,
                    stop_router=stop, start_router=start, healthy=healthy, trusted_uid=trust)
            with self.assertRaisesRegex(rag.RetrievalUnavailable, "prior router recovered"):
                activate()
            self.assertEqual(calls, [("verify", None), ("stop", None), ("verify", None),
                ("start", revision), ("stop", revision), ("start", None)])
            self.assertTrue(state["running"])
            self.assertFalse(marker.exists())
            calls.clear()
            state["refuse_stop"] = True
            with self.assertRaisesRegex(rag.RetrievalUnavailable, "quiescence not confirmed"):
                activate()
            self.assertFalse(marker.exists())
            self.assertEqual(calls, [("verify", None), ("stop", None)])
            calls.clear()
            state["refuse_stop"] = False
            state["reject_candidate"] = False
            activate()
            self.assertEqual(selected(), revision)
            self.assertTrue(state["running"])
            self.assertEqual(calls, [("verify", None), ("stop", None), ("verify", None), ("start", revision)])
        self.assertEqual(self.index.read_bytes(), prior_bytes)

    @unittest.skipUnless(hasattr(os, "geteuid"), "POSIX ownership required")
    def test_code_and_selection_restore_before_prior_restart(self):
        config = self.disk / "config"
        config.mkdir(mode=0o711)
        marker = config / "manual-index-revision"
        code = config / "synthetic_router.py"
        code.write_bytes(b"prior")
        trust = os.geteuid()
        revision = "b"*40
        running = True
        starts = []
        def stop():
            nonlocal running
            running = False
            return True
        def start():
            nonlocal running
            running = True
            selected = rag.read_index_selection(marker, trusted_uid=trust)
            starts.append((code.read_bytes(), selected))
            return True
        def healthy():
            return running and code.read_bytes() == b"prior"
        def install():
            self.assertFalse(running)
            code.write_bytes(b"candidate")
        def restore():
            self.assertFalse(running)
            code.write_bytes(b"prior")
        def activate(install_code, restore_code):
            rag.activate_staged_index(marker, revision, verify=lambda: None,
                stop_router=stop, start_router=start, healthy=healthy,
                install_code=install_code, restore_code=restore_code, trusted_uid=trust)
        with self.assertRaisesRegex(rag.RetrievalUnavailable, "prior router recovered"):
            activate(install, restore)
        self.assertEqual(starts, [(b"candidate", revision), (b"prior", None)])
        self.assertTrue(running)
        self.assertFalse(marker.exists())
        starts.clear()
        def partial_install():
            install()
            raise OSError("synthetic interrupted copy")
        with self.assertRaisesRegex(rag.RetrievalUnavailable, "prior router recovered"):
            activate(partial_install, restore)
        self.assertEqual(starts, [(b"prior", None)])
        self.assertFalse(marker.exists())
        def failed_restore():
            raise OSError("synthetic restoration failure")
        with self.assertRaisesRegex(rag.RetrievalUnavailable, "keep router stopped"):
            activate(install, failed_restore)
        self.assertFalse(running)
        self.assertEqual(code.read_bytes(), b"candidate")
        self.assertEqual(rag.read_index_selection(marker, trusted_uid=trust), revision)

    @unittest.skipUnless(hasattr(os, "geteuid"), "POSIX ownership required")
    def test_selection_drift_during_code_restore_keeps_router_stopped(self):
        config = self.disk / "config"
        config.mkdir(mode=0o711)
        marker = config / "manual-index-revision"
        trust = os.geteuid()
        revision, foreign = "b"*40, "c"*40
        running = True
        starts = []
        def stop():
            nonlocal running
            running = False
            return True
        def start():
            nonlocal running
            starts.append(rag.read_index_selection(marker, trusted_uid=trust))
            running = True
            return True
        def install():
            raise OSError("synthetic interrupted copy before marker replacement")
        def restore():
            self.assertFalse(running)
            # Simulate another writer not using the activation transaction lock.
            rag.replace_index_selection(marker, expected=None, replacement=foreign,
                                        trusted_uid=trust)
        with self.assertRaisesRegex(rag.RetrievalUnavailable, "manual recovery required"):
            rag.activate_staged_index(marker, revision, verify=lambda: None,
                stop_router=stop, start_router=start, healthy=lambda: running,
                install_code=install, restore_code=restore, trusted_uid=trust)
        self.assertFalse(running)
        self.assertEqual(starts, [])
        self.assertEqual(rag.read_index_selection(marker, trusted_uid=trust), foreign)

    @unittest.skipUnless(hasattr(os, "geteuid"), "POSIX ownership required")
    def test_activation_lock_refuses_overlap_before_service_operations(self):
        config = self.disk / "config"
        config.mkdir(mode=0o711)
        marker = config / "manual-index-revision"
        trust = os.geteuid()
        operation = mock.Mock()
        lock = config / ".manual-index-activation.lock"
        with rag.index_activation_lock(marker, trusted_uid=trust):
            self.assertEqual(lock.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(BlockingIOError):
                rag.activate_staged_index(marker, "a"*40, verify=operation,
                    stop_router=operation, start_router=operation,
                    healthy=operation, trusted_uid=trust)
            operation.assert_not_called()
        with rag.index_activation_lock(marker, trusted_uid=trust):
            self.assertFalse(marker.exists())
        lock.chmod(0o666)
        with self.assertRaises(rag.RetrievalUnavailable):
            with rag.index_activation_lock(marker, trusted_uid=trust):
                self.fail("unsafe lock accepted")

    def test_startup_selection_conflict_and_legacy_default(self):
        rev = "e"*40
        with (mock.patch.object(rag, "INDEX", self.index),
              mock.patch.object(rag, "SOURCE", self.source),
              mock.patch.object(rag, "read_index_selection", return_value=None) as configured):
            self.assertIsNone(rag.resolve_index_selection(None))
            selected = rag.revision_index(rev)
            rag.sync(self.source, selected)
            self.assertEqual(rag.resolve_index_selection(rev), selected)
            configured.return_value = rev
            self.assertEqual(rag.resolve_index_selection(None), selected)
            self.assertEqual(rag.resolve_index_selection(rev), selected)
            with self.assertRaises(rag.RetrievalUnavailable):
                rag.resolve_index_selection("f"*40)

    def test_revision_index_only_fixed_sibling_and_existing_schema(self):
        rev = "a"*40
        with mock.patch.object(rag, "INDEX", self.index), mock.patch.object(rag, "SOURCE", self.source):
            selected = rag.revision_index(rev)
            self.assertEqual(selected, self.index.with_name("manual_fts."+rev+".sqlite3"))
            for invalid in ("../outside", "a"*39, "A"*40, "a"*41):
                with self.assertRaises(ValueError):
                    rag.revision_index(invalid)
            with self.assertRaises(rag.RetrievalUnavailable):
                rag.validate_existing_index(selected)
            con = sqlite3.connect(selected)
            con.close()
            with self.assertRaises(rag.RetrievalUnavailable):
                rag.validate_existing_index(selected)
            rag.sync(self.source, selected)
            rag.validate_existing_index(selected)
            self.assertFalse(self.index.exists())

    def test_only_approved_and_page_attributed(self):
        a,b,c="a"*64,"b"*64,"c"*64
        self.add(a,"2025 Defender HD11 Manual.pdf","approved",1,
                 "The primary clutch bolt is tightened to 75 Nm.",31)
        self.add(b,"2024 Defender HD10 Manual.pdf","ready",0,
                 "The primary clutch bolt is tightened to 99 Nm.",25)
        self.add(c,"2023 HD10 DRAFT.pdf","approved",0,
                 "The primary clutch bolt is tightened to 105 Nm.",8)
        report=rag.sync(self.source,self.index)
        self.assertEqual(report["approved_source"],1)
        refs=rag.retrieve("2025 HD11 primary clutch bolt torque",self.source,self.index)
        self.assertEqual(len(refs),1)
        self.assertEqual(refs[0]["page"],31)
        self.assertEqual(refs[0]["sha256"],a)
        messages=rag.augment([{"role":"user","content":"What is HD11 primary clutch bolt torque?"}],
                             "2025 HD11 primary clutch bolt torque",self.source,self.index)
        self.assertIn("[M1]",messages[0]["content"])
        self.assertIn("page 31",messages[0]["content"])
        self.assertNotIn("99 Nm",messages[0]["content"])

    def test_revoked_material_inaccessible_before_resync(self):
        a="e"*64
        self.add(a,"HD11 Manual.pdf","approved",1,"Clutch adjustment measurement 12 mm",5)
        rag.sync(self.source,self.index)
        self.assertTrue(rag.retrieve("clutch adjustment measurement",self.source,self.index))
        con=ingest.connect(self.disk)
        con.execute("UPDATE documents SET status='ready',reviewed=0 WHERE sha256=?", (a,))
        con.close()
        self.assertEqual(rag.retrieve("clutch adjustment measurement",self.source,self.index),[])
        updated=rag.sync(self.source,self.index)
        self.assertEqual(updated["removed"],1)

    def test_stale_derived_excerpt_or_title_not_used_before_resync(self):
        sha="e"*64
        original="Synthetic clutch adjustment measurement 12 mm"
        corrected="Synthetic clutch adjustment measurement 18 mm"
        title="Synthetic approved Manual.pdf"
        self.add(sha,title,"approved",1,original,5)
        rag.sync(self.source,self.index)
        question="clutch adjustment measurement"
        self.assertEqual(rag.retrieve(question,self.source,self.index)[0]["text"],original)
        changes=(
            ("UPDATE excerpts SET text=? WHERE sha256=?", (corrected,sha)),
            ("UPDATE documents SET filename=? WHERE sha256=?", ("Renamed approved Manual.pdf",sha)),
            ("DELETE FROM excerpts WHERE sha256=?", (sha,)),
        )
        for statement,params in changes:
            with self.subTest(statement=statement):
                con=ingest.connect(self.disk)
                con.execute(statement,params)
                con.close()
                self.assertEqual(rag.retrieve(question,self.source,self.index),[])
                prompt=rag.augment([{"role":"user","content":question}],question,self.source,self.index)[0]["content"]
                self.assertNotIn(original,prompt)
                con=ingest.connect(self.disk)
                con.execute("UPDATE documents SET filename=? WHERE sha256=?",(title,sha))
                con.execute("INSERT OR REPLACE INTO excerpts(sha256,page,part,text) VALUES (?,?,?,?)",
                            (sha,5,1,original))
                con.close()
        con=ingest.connect(self.disk)
        con.execute("UPDATE excerpts SET text=? WHERE sha256=?",(corrected,sha))
        con.execute("UPDATE documents SET updated_at=updated_at+1 WHERE sha256=?",(sha,))
        con.close()
        rag.sync(self.source,self.index)
        self.assertEqual(rag.retrieve(question,self.source,self.index)[0]["text"],corrected)

    def test_final_ranked_references_recheck_current_source(self):
        candidates=(
            ("a"*64,"SSV 2026 DEFENDER HD10 Service Manual.pdf",
             "2026 Defender HD10 brake inspection","Synthetic brake inspection."),
            ("b"*64,"SSV 2026 DEFENDER HD10 - Wiring Diagram.pdf",
             "2026 Defender HD10 wiring diagram","Synthetic wiring diagram "),
        )
        rank=rag._page_rank
        for sha,title,query,body in candidates:
            with self.subTest(query=query):
                self.add(sha,title,"approved",1,body,page=30)
                with closing(sqlite3.connect(self.source)) as db, db:
                    db.execute("INSERT INTO excerpts(sha256,page,part,text) VALUES (?,31,1,?)",
                               (sha,body+" junction"*50))
                    db.execute("UPDATE documents SET excerpts=2 WHERE sha256=?",(sha,))
                rag.sync(self.source,self.index)
                self.assertEqual([r["page"] for r in rag.retrieve(query,self.source,self.index)],[30,31])
                fired=[]
                def change_after_validation(row,*args):
                    result=rank(row,*args)
                    if row["sha256"]==sha and row["page"]==31 and not fired:
                        with closing(sqlite3.connect(self.source)) as db, db:
                            db.execute("UPDATE excerpts SET text=? WHERE sha256=? AND page=31",
                                       ("Stale replacement",sha))
                        fired.append(True)
                    return result
                with mock.patch.object(rag,"_page_rank",side_effect=change_after_validation):
                    refs=rag.retrieve(query,self.source,self.index)
                self.assertTrue(fired)
                self.assertEqual([r["page"] for r in refs],[30])
                with closing(sqlite3.connect(self.source)) as db, db:
                    db.execute("UPDATE excerpts SET text=? WHERE sha256=? AND page=31",
                               (body+" junction"*50,sha))
                fired.clear()
                def revoke_after_validation(row,*args):
                    result=rank(row,*args)
                    if row["sha256"]==sha and not fired:
                        with closing(sqlite3.connect(self.source)) as db, db:
                            db.execute("UPDATE documents SET status='ready' WHERE sha256=?",(sha,))
                        fired.append(True)
                    return result
                with mock.patch.object(rag,"_page_rank",side_effect=revoke_after_validation):
                    self.assertEqual(rag.retrieve(query,self.source,self.index),[])
                self.assertTrue(fired)

    def test_incremental_and_safe_query(self):
        a="f"*64
        self.add(a,"HD10 Manual.pdf","approved",1,"Gearbox detent torque 41 newton meters",9)
        first=rag.sync(self.source,self.index)
        self.assertEqual(first["new_or_changed"],1)
        self.assertEqual(rag.sync(self.source,self.index)["new_or_changed"],0)
        self.assertTrue(rag.retrieve("gearbox torque",self.source,self.index))
        self.assertEqual(rag.retrieve('"; DROP TABLE documents; --',
                                      self.source,self.index),[])
        self.assertTrue(rag.retrieve("gearbox torque",self.source,self.index))
        self.assertFalse(rag.retrieve("nitrogen reactor physics",self.source,self.index))

    def test_defender_engine_must_be_an_exact_title_token(self):
        self.add("a"*64, "MY27 Defender HD9 XHD11 Shop Manual.pdf", "approved", 1,
                 "Oil drain bolt torque is 77 Nm.", page=4)
        self.add("b"*64, "MY27 Defender HD-11 Shop Manual.pdf", "approved", 1,
                 "Oil drain bolt torque is 22 Nm.", page=5)
        rag.sync(self.source, self.index)
        passages = rag.retrieve("2027 Defender HD11 shop manual oil drain bolt torque",
                                self.source, self.index)
        self.assertEqual({row["filename"] for row in passages},
                         {"MY27 Defender HD-11 Shop Manual.pdf"})

    def add_fixture_pages(self, sha, count, text):
        with closing(ingest.connect(self.disk)) as con:
            con.executemany("INSERT INTO excerpts(sha256,page,part,text) VALUES (?,?,?,?)",
                            ((sha, page, 1, text) for page in range(2, count+1)))
            con.execute("UPDATE documents SET pages=?,excerpts=? WHERE sha256=?", (count,count,sha))

    def assert_legacy_shortlist_hidden(self, query, expected_sha):
        # Reproduce the old ranking-before-approval budget using actual FTS.
        with closing(rag.connect_index(self.index)) as con:
            for expression in rag._fts_passes(query, False):
                shortlist = con.execute("""
                    SELECT p.sha256 FROM manual_fts f JOIN indexed_parts p ON p.rowid=f.rowid
                    WHERE manual_fts MATCH ? ORDER BY bm25(manual_fts, 0.1, 1.0) LIMIT 400
                    """, (expression,)).fetchall()
                self.assertEqual(len(shortlist), 400)
                self.assertNotIn(expected_sha, {row["sha256"] for row in shortlist})

    def test_retrieval_ignores_revoked_and_stale_excerpts_before_the_fts_limit(self):
        revoked, stale, current = "1"*64, "2"*64, "3"*64
        old_text = "Hinge adjustment. Hinge adjustment. Hinge adjustment."
        valid_text = "Correct fixture hinge adjustment. Inspect the pivot." + " unrelated filler" * 120
        self.add(revoked, "Revoked Fixture Manual.pdf", "approved", 1, old_text)
        self.add(stale, "Changed Fixture Manual.pdf", "approved", 1, old_text)
        self.add(current, "Current Fixture Manual.pdf", "approved", 1, valid_text, page=18)
        self.add_fixture_pages(revoked, 410, old_text)
        self.add_fixture_pages(stale, 410, old_text)
        rag.sync(self.source, self.index)
        with closing(ingest.connect(self.disk)) as con:
            con.execute("UPDATE documents SET reviewed=0 WHERE sha256=?", (revoked,))
            con.execute("UPDATE excerpts SET text=? WHERE sha256=?", ("Different reviewed text.",stale))
        query = "hinge adjustment"
        self.assert_legacy_shortlist_hidden(query, current)
        before_index = self.index.read_bytes()
        refs = rag.retrieve(query, self.source, self.index)
        self.assertEqual([(r["sha256"],r["page"],r["text"]) for r in refs], [(current,18,valid_text)])
        question = [{"role":"user","content":query}]
        with_context = rag.augment(question, query, self.source, self.index)
        self.assertIn("Correct fixture hinge adjustment", with_context[0]["content"])
        self.assertNotIn("Revoked Fixture Manual", with_context[0]["content"])
        self.assertNotIn("Changed Fixture Manual", with_context[0]["content"])
        self.assertEqual(self.index.read_bytes(), before_index)

    def test_explicitly_excluded_manuals_do_not_use_up_the_fts_limit(self):
        wiring, bulletin = "1"*64, "2"*64
        old_text = "Primary clutch removal. Primary clutch removal. Wiring diagrams."
        valid_text = "Primary clutch removal from the correct bulletin." + " unrelated filler" * 120
        self.add(wiring, "Wiring Diagram.pdf", "approved", 1, old_text)
        self.add(bulletin, "Clutch Service Bulletin.pdf", "approved", 1, valid_text, page=8)
        self.add_fixture_pages(wiring, 410, old_text)
        rag.sync(self.source, self.index)
        query = "primary clutch removal; do not cite wiring diagrams"
        refs = rag.retrieve(query, self.source, self.index)
        self.assertEqual([(r["sha256"],r["page"]) for r in refs], [(bulletin,8)])

    def test_generic_wiring_exclusion_keeps_relevant_non_wiring_reference(self):
        wiring, bulletin = "a"*64, "b"*64
        self.add(wiring, "Wiring Diagram.pdf", "approved", 1,
                 "Primary clutch removal.", page=3)
        self.add(bulletin, "Clutch Service Bulletin.pdf", "approved", 1,
                 "Primary clutch removal.", page=8)
        rag.sync(self.source, self.index)
        refs = rag.retrieve("primary clutch removal; do not cite wiring diagrams",
                            self.source, self.index)
        self.assertEqual({row["sha256"] for row in refs}, {bulletin})

    def test_excluded_vehicle_does_not_replace_requested_platform(self):
        commander, defender = "a"*64, "b"*64
        self.add(commander, "MY27 Commander Shop Manual.pdf", "approved", 1,
                 "Primary clutch removal.", page=3)
        self.add(defender, "MY27 Defender Shop Manual.pdf", "approved", 1,
                 "Primary clutch removal.", page=8)
        rag.sync(self.source, self.index)
        refs = rag.retrieve("2027 Commander shop manual primary clutch removal; do not substitute Defender",
                            self.source, self.index)
        self.assertEqual({row["sha256"] for row in refs}, {commander})

    def test_model_year_with_filename_underscore_is_retrievable(self):
        exact, older = "a"*64, "b"*64
        self.add(exact, "MY2027_Defender_HD11_Shop_Manual.pdf", "approved", 1,
                 "Primary clutch removal.", page=3)
        self.add(older, "MY2026_Defender_HD11_Shop_Manual.pdf", "approved", 1,
                 "Primary clutch removal.", page=8)
        rag.sync(self.source, self.index)
        for query in ("2027 Defender HD11 shop manual primary clutch removal",
                      "2027 Defender HD11 shop manual primary clutch removal; avoid MY2026_source"):
            with self.subTest(query=query):
                refs = rag.retrieve(query, self.source, self.index)
                self.assertEqual({row["sha256"] for row in refs}, {exact})

    def test_2027_hd11_shop_procedure_not_wiring_or_contents(self):
        shop = "1" * 64
        wiring = "2" * 64
        old = "3" * 64
        wrong_model = "4" * 64
        self.add(shop, "SSV 2027 DEFENDER_TRAXTER HD11 - Shop Manual_SM91Y027_en.pdf",
                 "approved", 1, "TABLE OF CONTENTS\nPRIMARY CLUTCH REMOVAL .......... 214\n"
                 "PRIMARY CLUTCH INSTALLATION .......... 217", page=15)
        con = ingest.connect(self.disk)
        # Real procedure appears far beyond a page's opening safety notes.
        prefix = "Safety notices and introductory discussion.\n" * 45
        procedure = (prefix + "\nPRIMARY CLUTCH REMOVAL\n"
                     "Remove the belt guard. Disconnect the drive clutch bolt. "
                     "Use the approved puller to remove the primary clutch. "
                     "Observe the correct tool safety sequence.")
        con.execute("INSERT INTO excerpts VALUES (?,?,?,?)", (shop, 214, 1, procedure))
        con.execute("UPDATE documents SET excerpts=2 WHERE sha256=?", (shop,))
        con.close()
        self.add(wiring, "SSV 2027 Defender Traxter HD11 Wiring Diagram (2).pdf",
                 "approved", 1, "PRIMARY CLUTCH REMOVAL wiring circuit circuit relay "
                 "PRIMARY CLUTCH REMOVAL wiring circuit circuit relay", page=18)
        self.add(old, "SSV 2026 DEFENDER_TRAXTER HD11 - Shop Manual_2026.pdf",
                 "approved", 1, "PRIMARY CLUTCH REMOVAL. Remove the clutch.", page=200)
        self.add(wrong_model, "SSV 2027 DEFENDER_TRAXTER HD10 - Shop Manual.pdf",
                 "approved", 1, "PRIMARY CLUTCH REMOVAL. Remove the clutch.", page=130)
        rag.sync(self.source, self.index)
        question = ("In the 2027 Can-Am Defender HD11 shop manual, what is the "
                    "primary clutch removal procedure? Give me the exact manual "
                    "title and page numbers.")
        refs = rag.retrieve(question, self.source, self.index)
        self.assertTrue(refs)
        self.assertEqual(refs[0]["sha256"], shop)
        self.assertEqual(refs[0]["page"], 214)
        self.assertTrue(all(row["sha256"] == shop for row in refs))
        # Exact production browser prompt that previously produced zero
        # sources: "Do not substitute wiring diagrams" is a NEGATION,
        # not a positive request for wiring diagrams.
        browser_question = (
            "In the 2027 Can-Am Defender HD11 shop manual, give me the "
            "primary clutch removal procedure step by step. Cite the exact "
            "manual title and page number for every step. Do not substitute "
            "wiring diagrams or another model year. If the retrieved "
            "excerpts are insufficient, identify which steps are missing."
        )
        self.assertTrue(rag._negated_document_mention(
            browser_question, r"\bwiring\s+diagrams?\b"))
        browser_refs = rag.retrieve(browser_question,self.source,self.index)
        self.assertTrue(browser_refs,"Negated wiring diagrams must not eliminate the shop manual")
        self.assertEqual(browser_refs[0]["sha256"],shop)
        self.assertEqual(browser_refs[0]["page"],214)
        self.assertTrue(all(r["sha256"]==shop for r in browser_refs))
        self.assertFalse("wiring" in rag._topic_terms(browser_question))
        browser_ctx = rag.augment(
            [{"role":"user","content":browser_question}],
            browser_question,self.source,self.index)[0]["content"]
        self.assertIn("[M1]",browser_ctx)
        self.assertNotIn("No APPROVED matching manual excerpts",browser_ctx)
        self.assertNotIn("Wiring Diagram (2).pdf",browser_ctx)
        # A positive wiring request still selects wiring documentation.
        wiring_question = "2027 Defender HD11 wiring diagram primary clutch"
        wiring_refs = rag.retrieve(wiring_question,self.source,self.index)
        self.assertTrue(wiring_refs)
        self.assertEqual(wiring_refs[0]["sha256"],wiring)
        # Explicitly comparing two document types means either is allowed.
        both_question = ("Compare 2027 Defender HD11 shop manual and wiring "
                         "diagram for primary clutch removal")
        scope = rag._vehicle_scope(both_question,[
            {"filename":"SSV 2027 DEFENDER_TRAXTER HD11 - Shop Manual_SM91Y027_en.pdf",
             "sha256":shop},
            {"filename":"SSV 2027 Defender Traxter HD11 Wiring Diagram (2).pdf",
             "sha256":wiring},
        ])
        self.assertEqual({r[1] for r in scope},{shop,wiring})
        message = rag.augment([{"role": "user", "content": question}],
                              question, self.source, self.index)[0]["content"]
        self.assertIn("PDF page 214", message)
        self.assertIn("Use the approved puller", message)
        self.assertNotIn("Wiring Diagram", message)
        self.assertNotIn("2026", message)
        # The LLM may still deny access; the response guard must not pretend
        # to know any repair details beyond the actual retrieved sources.
        denial = ("I apologize, but I don't have access to the specific service manual "
                  "for the 2027 Can-Am Defender HD11.")
        corrected = rag.repair_false_no_access(
            denial, [{"role": "system", "content": message},
                     {"role": "user", "content": question}])
        self.assertIn("Shop Manual_SM91Y027_en.pdf", corrected)
        self.assertIn("PDF page 214", corrected)
        self.assertNotIn("don't have access", corrected)
        self.assertEqual(
            rag.repair_false_no_access("Here is an answer based on [M1].",
                                       [{"role": "system", "content": message}]),
            "Here is an answer based on [M1].")

    def test_broad_catalog_rechecks_title_and_excerpt_eligibility(self):
        sha = "a" * 64
        title = "SSV 2026 DEFENDER HD10 - Wiring Diagram.pdf"
        query = "2026 Defender HD10 wiring diagram"
        self.add(sha, title, "approved", 1, "Fictional front matter")
        rag.sync(self.source, self.index)
        original_scope = rag._vehicle_scope

        for column, value in (
            ("filename", "SSV 2025 DEFENDER HD11 - Wiring Diagram.pdf"),
            ("excerpts", 0),
            ("status", "ready"),
        ):
            with self.subTest(column=column):
                def change_after_shortlist(*args):
                    shortlisted = original_scope(*args)
                    self.assertEqual(len(shortlisted), 1)
                    with closing(sqlite3.connect(self.source)) as con, con:
                        con.execute(f"UPDATE documents SET {column}=? WHERE sha256=?",
                                    (value, sha))
                    return shortlisted

                with closing(sqlite3.connect(self.source)) as con, con:
                    con.execute("UPDATE documents SET filename=?,excerpts=1,status='approved'",
                                (title,))
                self.assertEqual(len(rag.retrieve(query, self.source, self.index)), 1)
                with mock.patch.object(rag, "_vehicle_scope", side_effect=change_after_shortlist):
                    self.assertEqual(rag.retrieve(query, self.source, self.index), [])

    def test_unscoped_manual_exclusions_filter_service_titles(self):
        handbook, service = "a" * 64, "b" * 64
        self.add(handbook, "SSV Commander Owner Handbook.pdf", "approved", 1,
                 "Synthetic brake inspection.", page=30)
        self.add(service, "SSV Commander Service Manual.pdf", "approved", 1,
                 "Synthetic brake inspection.", page=30)
        rag.sync(self.source, self.index)

        for manual_type in ("shop", "service", "repair"):
            with self.subTest(manual_type=manual_type):
                query = f"brake inspection, not the {manual_type} manual"
                refs = rag.retrieve(query, self.source, self.index)
                self.assertEqual([ref["sha256"] for ref in refs], [handbook])
        for query, expected in (
            ("brake inspection", {handbook, service}),
            ("brake inspection in the service manual", {service}),
            ("Commander brake inspection, not the service manual", {handbook}),
        ):
            with self.subTest(query=query):
                refs = rag.retrieve(query, self.source, self.index)
                self.assertEqual({ref["sha256"] for ref in refs}, expected)

    def test_explicit_platform_and_manual_type_do_not_fall_back(self):
        handbook, service = "a" * 64, "b" * 64
        self.add(handbook, "SSV Commander Owner Handbook.pdf", "approved", 1,
                 "Synthetic brake inspection procedure.", page=30)
        rag.sync(self.source, self.index)

        for query in ("Defender brake inspection",
                      "brake inspection in the service manual",
                      "brake inspection in the repair manual"):
            with self.subTest(query=query):
                self.assertEqual(rag.retrieve(query, self.source, self.index), [])

        for query in ("brake inspection", "Commander brake inspection",
                      "brake inspection, not the service manual"):
            with self.subTest(query=query):
                refs = rag.retrieve(query, self.source, self.index)
                self.assertEqual([ref["sha256"] for ref in refs], [handbook])

        self.add(service, "SSV Defender Service Manual.pdf", "approved", 1,
                 "Synthetic brake inspection procedure.", page=31)
        rag.sync(self.source, self.index)
        for query in ("Defender brake inspection", "brake inspection in the service manual",
                      "brake inspection in the repair manual"):
            with self.subTest(query=query):
                refs = rag.retrieve(query, self.source, self.index)
                self.assertEqual([ref["sha256"] for ref in refs], [service])

    def test_long_excerpt_prefers_requested_topic_over_clutch_preface(self):
        clutch = "PRIMARY CLUTCH: Remove with the synthetic clutch holder."
        spacer = " Fictional spacer text. " * 85
        brake = "BRAKE INSPECTION: The purple test indicator marks the fictional inspection point."
        wiring = "IGNITION SWITCH: synthetic violet relay."
        rave = "R.A.V.E. exhaust valve: synthetic silver valve."
        for sha, filename, topic in (
            ("a" * 64, "Fictional Service Manual.pdf", brake),
            ("b" * 64, "SSV 2026 Defender HD10 - Wire Diagram.pdf", wiring),
            ("c" * 64, "Ski-Doo MY26 Summit 850 Shop Manual.pdf", rave),
        ):
            self.add(sha, filename, "approved", 1, clutch + spacer + topic, page=30)
        rag.sync(self.source, self.index)

        cases = (
            ("brake inspection", brake, clutch),
            ("primary clutch removal", clutch, brake),
            ("2026 Defender HD10 wire diagram ignition switch", wiring, clutch),
            ("MY26 Ski-Doo Summit 850 R.A.V.E. exhaust valve", rave, clutch),
        )
        for question, wanted, unwanted in cases:
            with self.subTest(question=question):
                messages = [{"role": "user", "content": question}]
                augmented = rag.augment(messages, question, self.source, self.index)
                context = augmented[0]["content"]
                self.assertIn(wanted, context)
                if question != "primary clutch removal":
                    self.assertNotIn(unwanted, context)

    def test_broad_wiring_excerpt_keeps_identified_diagram_after_preface(self):
        title = "SSV 2026 DEFENDER HD10 - Wiring Diagram.pdf"
        diagram = "Wiring diagram: ignition switch, synthetic green connector."
        self.add("a" * 64, title, "approved", 1,
                 "Preface footer. " * 100 + diagram, page=30)
        rag.sync(self.source, self.index)
        for question in ("2026 Defender HD10 wire diagram",
                         "2026 Defender HD10 wire diagram ignition switch"):
            with self.subTest(question=question):
                messages = [{"role": "user", "content": question}]
                augmented = rag.augment(messages, question, self.source, self.index)
                blocks = rag._MANUAL_BLOCK.findall(augmented[0]["content"])
                self.assertEqual(len(blocks), 1)
                self.assertEqual(int(blocks[0][2]), 30)
                self.assertIn(diagram, blocks[0][3])

    def test_broad_2026_hd10_wire_diagram_discovers_approved_image_manuals(self):
        # Neither approved PDF has a searchable wiring diagram body: both
        # are visual drawings, so source discovery MUST use titles.
        commander = "6" * 64
        defender = "7" * 64
        shop = "8" * 64
        wrong_year = "9" * 64
        wrong_engine = "a" * 64
        unreviewed = "b" * 64
        self.add(commander, "SSV 2026 COMMANDER HD10 - Wire Diagram.pdf",
                 "approved", 1, "Legend and image references only", page=1)
        self.add(defender, "SSV 2026 DEFENDER_TRAXTER HD10 Electrical Schematics.pdf",
                 "approved", 1, "A raster circuit drawing with unlabeled image", page=1)
        self.add(shop, "SSV 2026 DEFENDER_TRAXTER HD10 - Shop Manual.pdf",
                 "approved", 1, "Unrelated clutch information", page=12)
        self.add(wrong_year, "SSV 2025 COMMANDER HD10 - Wiring Diagram.pdf",
                 "approved", 1, "Diagram legend", page=1)
        self.add(wrong_engine, "SSV 2026 DEFENDER HD11 - Wiring Diagram.pdf",
                 "approved", 1, "Electrical connections", page=1)
        self.add(unreviewed, "SSV 2026 DEFENDER HD10 - Wiring Diagram DRAFT.pdf",
                 "ready", 0, "Electrical drawing", page=1)
        rag.sync(self.source,self.index)
        for query in ("2026 HD10 wire diagram", "2026 HD10 wiring diagrams",
                      "Show me 2026 HD10 electrical schematics",
                      "I need the 2026 HD10 wire diagram PDF",
                      "Where can I find the 2026 HD10 wiring diagram?",
                      "Can you provide a 2026 HD-10 wire diagram?"):
            self.assertTrue(rag._broad_wiring_lookup(query), query)
            refs = rag.retrieve(query,self.source,self.index)
            self.assertEqual({r["sha256"] for r in refs},
                             {commander,defender}, query)
            self.assertTrue(all(r["reference_only"] for r in refs),query)
            self.assertTrue(all(r["page"] == 1 for r in refs),query)
            ctx = rag.augment([{"role":"user","content":query}],
                              query,self.source,self.index)[0]["content"]
            self.assertIn("CATALOG MATCH ONLY",ctx)
            self.assertIn("NOT a verified diagram page",ctx)
            self.assertIn("PDF page 1",ctx)
            self.assertNotIn("2025 COMMANDER",ctx)
            self.assertNotIn("HD11",ctx)
            self.assertNotIn("DRAFT",ctx)
            self.assertNotIn("Shop Manual.pdf",ctx)
            sources = rag.include_source_manifest(
                "Found matching reference manuals",[
                    {"role":"system","content":ctx}
                ])
            self.assertIn("[[SIRUS_MANUAL_SOURCES_START]]",sources)
            self.assertIn(commander,sources)
            self.assertIn(defender,sources)

    def test_broad_wire_shop_fallback_without_dedicated_diagram(self):
        shop = "c" * 64
        other = "d" * 64
        self.add(shop,"SSV 2026 COMMANDER HD10 - Shop Manual.pdf",
                 "approved",1,"Introduction to engine service",page=2)
        self.add(other,"SSV 2026 COMMANDER HD11 - Wiring Diagram.pdf",
                 "approved",1,"Electrical circuit illustration",page=1)
        rag.sync(self.source,self.index)
        refs=rag.retrieve("2026 Commander HD10 wire diagram",self.source,self.index)
        self.assertEqual(len(refs),1)
        self.assertEqual(refs[0]["sha256"],shop)
        self.assertTrue(refs[0]["reference_only"])
        context=rag.augment([{"role":"user","content":"2026 Commander HD10 wire diagram"}],
                            "2026 Commander HD10 wire diagram",
                            self.source,self.index)[0]["content"]
        self.assertIn("NOT a verified diagram page",context)
        # Targeted shop procedure continues to require actual page matches.
        self.assertEqual(rag.retrieve("2026 Commander HD10 shop manual primary clutch removal",
                                      self.source,self.index),[])

    def test_specific_wire_diagram_uses_extracted_electrical_page(self):
        wire="e" * 64
        shop="f" * 64
        self.add(wire,"SSV 2026 Defender HD10 - Wire Diagram.pdf",
                 "approved",1,"IGNITION SWITCH. Wiring connector color and relay",page=31)
        self.add(shop,"SSV 2026 Defender HD10 - Shop Manual.pdf",
                 "approved",1,"IGNITION SWITCH unrelated mechanical maintenance",page=46)
        rag.sync(self.source,self.index)
        question="2026 Defender HD10 wire diagram ignition switch"
        self.assertFalse(rag._broad_wiring_lookup(question))
        refs=rag.retrieve(question,self.source,self.index)
        self.assertTrue(refs)
        self.assertEqual(refs[0]["sha256"],wire)
        self.assertEqual(refs[0]["page"],31)
        self.assertNotIn("reference_only",refs[0])

    def test_broad_diagram_prefers_text_identified_page_when_present(self):
        pdf="e"*64
        self.add(pdf,"SSV 2026 DEFENDER HD10 Wiring Diagram.pdf",
                 "approved",1,"Generic note about vehicle electronics",page=1)
        with closing(ingest.connect(self.disk)) as db, db:
            db.execute("INSERT INTO excerpts VALUES (?,?,?,?)",
                       (pdf,84,1,"WIRING DIAGRAM: accessory connector harness and relay"))
            db.execute("UPDATE documents SET excerpts=2 WHERE sha256=?",(pdf,))
        rag.sync(self.source,self.index)
        refs=rag.retrieve("2026 Defender HD10 wire diagram",self.source,self.index)
        self.assertTrue(refs)
        self.assertEqual(refs[0]["page"],84)
        self.assertFalse(refs[0]["reference_only"])
        self.assertEqual(refs[0]["sha256"],pdf)

    def test_negative_wire_diagram_phrase_does_not_restrict_shop_request(self):
        shop="a"*64
        wiring="b"*64
        self.add(shop,"2027 Defender HD11 Shop Manual.pdf",
                 "approved",1,"PRIMARY CLUTCH REMOVAL. Remove the bolt.",page=80)
        self.add(wiring,"2027 Defender HD11 Wire Diagram.pdf",
                 "approved",1,"PRIMARY CLUTCH REMOVAL electrical circuit.",page=10)
        rag.sync(self.source,self.index)
        question="2027 Defender HD11 shop manual primary clutch removal; do not substitute a wire diagram"
        refs=rag.retrieve(question,self.source,self.index)
        self.assertTrue(refs)
        self.assertTrue(all(x["sha256"]==shop for x in refs))

    def test_real_bpr_2026_titles_broad_hd10_wiring_candidates(self):
        # Real Gentoo filenames found in the 2026 catalog do not mention HD10.
        # The exact PDF titles are evidence of year/platform, not engine fit.
        commander = "6" * 64
        defender = "7" * 64
        mav = "8" * 64
        named_hd11 = "9" * 64
        x3 = "a" * 64
        roadster = "b" * 64
        wrong_year = "c" * 64
        self.add(commander, "SSV 2026 Commander- Wiring Diagram_219101142_WD91Y026_en.pdf",
                 "approved", 1, "TABLE OF CONTENTS", page=1)
        self.add(defender, "SSV 2026 DEFENDER - Wiring Diagram_219101142_WD91Y026_en.pdf",
                 "approved", 1, "BRP vehicle electrical overview", page=1)
        self.add(mav, "SSV 2026 MAV Trail_Sport - Wir Diagram_219101142_WD91Y026_en.pdf",
                 "approved", 1, "Electrical component reference illustration", page=1)
        self.add(named_hd11, "SSV 2026 DEFENDER_TRAXTER HD11- Wiring Diagram_219101142_WD91Y026_en.pdf",
                 "approved", 1, "WIRING DIAGRAM HD11 vehicle only", page=1)
        self.add(x3, "SSV 2026 Maverick X3 - Wiring Diagram_219101142_WD91Y026_en.pdf",
                 "approved", 1, "WIRING DIAGRAM X3", page=1)
        self.add(roadster, "ROADSTER 2026 F3 - Wiring Diagram_219101147_WD61Y026_en.pdf",
                 "approved", 1, "WIRING DIAGRAM F3", page=1)
        self.add(wrong_year, "SSV 2025 DEFENDER - Wiring Diagram_219101142_WD91Y025_en.pdf",
                 "approved", 1, "WIRING DIAGRAM 2025", page=1)
        rag.sync(self.source, self.index)
        query = "2026 HD10 wire diagram"
        scope = rag._vehicle_scope(query, [
            {"filename":title, "sha256":sha} for sha,title in [
                (commander,"SSV 2026 Commander- Wiring Diagram_219101142_WD91Y026_en.pdf"),
                (defender,"SSV 2026 DEFENDER - Wiring Diagram_219101142_WD91Y026_en.pdf"),
                (mav,"SSV 2026 MAV Trail_Sport - Wir Diagram_219101142_WD91Y026_en.pdf"),
                (named_hd11,"SSV 2026 DEFENDER_TRAXTER HD11- Wiring Diagram_219101142_WD91Y026_en.pdf"),
            ]])
        self.assertEqual({r[1] for r in scope},{commander,defender,mav})
        refs = rag.retrieve(query,self.source,self.index)
        self.assertEqual({r["sha256"] for r in refs},{commander,defender,mav})
        self.assertTrue(all(r["engine_unverified"] for r in refs))
        self.assertTrue(all(r["reference_only"] for r in refs))
        self.assertTrue(all(r["page"]==1 for r in refs))
        prompt = rag.augment([{"role":"user","content":query}],
                             query,self.source,self.index)[0]["content"]
        self.assertIn("ENGINE APPLICABILITY UNVERIFIED",prompt)
        self.assertIn("does NOT specify the requested HD engine",prompt)
        self.assertNotIn("DEFENDER_TRAXTER HD11-",prompt)
        self.assertNotIn("Maverick X3",prompt)
        self.assertNotIn("ROADSTER",prompt)
        self.assertNotIn("SSV 2025",prompt)
        result=rag.include_source_manifest("Candidate manual titles",[
            {"role":"system","content":prompt}])
        self.assertIn("[[SIRUS_MANUAL_SOURCES_START]]",result)
        self.assertIn("Engine applicability not verified",result)
        self.assertIn(commander,result)
        self.assertIn(defender,result)
        self.assertIn(mav,result)

        for platform, expected in (
            ("Defender",defender),("Commander",commander),("Mav",mav)
        ):
            results = rag.retrieve("2026 "+platform+" HD10 wire diagram",
                                   self.source,self.index)
            self.assertEqual({r["sha256"] for r in results},{expected})
        # Detailed wiring answers still require verified, page-attributed
        # evidence and cannot silently use an unspecified engine's diagram.
        self.assertEqual(rag.retrieve("2026 HD10 wiring diagram ignition switch",
                                      self.source,self.index),[])

    def test_page_text_finds_hd10_despite_uninformative_pdf_filename(self):
        sha = "f" * 64
        # A real PDF may have a generic source filename. Its body is
        # authoritative evidence of what its text actually says.
        self.add(sha, "SSV 2026 Defender Technical Reference.pdf",
                 "approved", 1,
                 "Electrical systems — WIRING DIAGRAM. Applicable HD10 "
                 "model discussed near the starter relay drawing.", page=26)
        rag.sync(self.source, self.index)
        refs = rag.retrieve("2026 HD10 wire diagram",self.source,self.index)
        self.assertEqual(len(refs),1)
        self.assertEqual(refs[0]["sha256"],sha)
        self.assertEqual(refs[0]["page"],26)
        self.assertTrue(refs[0]["engine_unverified"])
        self.assertTrue(refs[0]["engine_mention"])
        self.assertTrue(refs[0]["reference_only"])
        ctx = rag.augment([{"role":"user","content":"2026 HD10 wire diagram"}],
                          "2026 HD10 wire diagram",
                          self.source,self.index)[0]["content"]
        self.assertIn("HD10", ctx)
        self.assertIn("mentions the requested engine",ctx)
        self.assertIn("NOT proof",ctx)
        self.assertIn("page 26",ctx)

    def test_other_engine_exclusivity_in_pdf_content_rejects_hd10(self):
        sha="f"*64
        self.add(sha, "SSV 2026 Defender Technical Reference.pdf",
                 "approved", 1, "WIRING DIAGRAM for HD11 only",page=14)
        rag.sync(self.source,self.index)
        self.assertEqual(rag.retrieve("2026 HD10 wire diagram",
                                      self.source,self.index),[])
        # A single mention of another engine without an exclusivity
        # statement does not rule out a multi-engine wiring book.
        with closing(ingest.connect(self.disk)) as db, db:
            db.execute("UPDATE excerpts SET text=? WHERE sha256=?",
                       ("Electrical wiring diagram: HD11 harness shown here",
                        sha))
            db.execute("UPDATE documents SET updated_at=updated_at+1 "
                       "WHERE sha256=?",(sha,))
        rag.sync(self.source,self.index)
        refs=rag.retrieve("2026 HD10 wire diagram",self.source,self.index)
        self.assertEqual(len(refs),1)
        self.assertFalse(refs[0].get("engine_mention",False))
        self.assertTrue(refs[0]["engine_unverified"])
        self.assertEqual(refs[0]["page"],14)
        ctx=rag.augment([{"role":"user","content":"2026 HD10 wire diagram"}],
                        "2026 HD10 wire diagram",self.source,self.index)[0]["content"]
        self.assertIn("No occurrence of the requested HD engine",ctx)
        self.assertNotIn("matches the requested year and engine in its title",ctx)

    def test_broad_unnamed_engine_never_takes_other_named_hd_model(self):
        wrong = "d"*64
        other = "e"*64
        self.add(wrong,"SSV 2026 Defender HD11 Wiring Diagram.pdf",
                 "approved",1,"WIRING DIAGRAM HD11 only")
        self.add(other,"SSV 2026 Commander HD9 Wiring Diagram.pdf",
                 "approved",1,"WIRING DIAGRAM HD9 only")
        rag.sync(self.source,self.index)
        self.assertEqual(rag.retrieve("2026 HD10 wire diagram",self.source,self.index),[])

    def test_missing_2026_hd10_broad_diagrams_do_not_mix_year_or_engine(self):
        self.add("0"*64,"SSV 2025 COMMANDER HD10 - Wire Diagram.pdf",
                 "approved",1,"Diagram legend")
        self.add("1"*64,"SSV 2026 COMMANDER HD11 - Wiring Diagram.pdf",
                 "approved",1,"Circuit legend")
        rag.sync(self.source,self.index)
        self.assertEqual(rag.retrieve("2026 HD10 wire diagram",self.source,self.index),[])

    def test_requested_unavailable_year_must_not_mix_documents(self):
        self.add("5" * 64, "SSV 2026 DEFENDER_TRAXTER HD11 - Shop Manual.pdf",
                 "approved", 1, "PRIMARY CLUTCH REMOVAL Remove the bolt.", page=90)
        rag.sync(self.source,self.index)
        rows = rag.retrieve("2027 Defender HD11 shop manual primary clutch removal",
                            self.source,self.index)
        self.assertEqual(rows, [])

    def test_multi_year_retrieval_never_exceeds_citation_limit(self):
        for i, year in enumerate(range(2020, 2026), 1):
            self.add(str(i)*64, f"{year} Example Service Manual.pdf", "approved", 1,
                     "Synthetic brake inspection procedure.", page=30)
        db = ingest.connect(self.disk)
        try:
            db.execute("INSERT INTO excerpts(sha256,page,part,text) VALUES(?,?,?,?)",
                       ("1"*64, 31, 1, "Synthetic brake inspection procedure, continuation."))
            db.commit()
        finally:
            db.close()
        rag.sync(self.source, self.index)
        query = "Find brake inspection procedures in the service manuals for 2020, 2021, 2022, 2023, 2024"
        for question in (query, query + ", 2025"):
            refs = rag.retrieve(question, self.source, self.index)
            self.assertEqual(len(refs), 5)
            self.assertEqual([rag.model_years(ref["filename"]) for ref in refs],
                             [{year} for year in range(2020, 2025)])
            prompt = rag.augment([{"role": "user", "content": question}], question,
                                 self.source, self.index)[0]["content"]
            self.assertEqual(len(rag._MANUAL_BLOCK.findall(prompt)), 5)
            self.assertNotIn("[M6]", prompt)
        short = "Find brake inspection procedures for 2020, 2021, 2022"
        self.assertEqual(len(rag.retrieve(short, self.source, self.index, limit=1)), 1)
        self.assertEqual(rag.retrieve(short, self.source, self.index, limit=0), [])

    def test_my26_my27_summit_rave_exact_years(self):
        old,old_alt,new26,new27,other,wrong,generic=(
            "8"*64,"9"*64,"a"*64,"b"*64,"c"*64,"d"*64,"e"*64)
        self.add(old,"Ski-Doo MY21 Summit 850 Shop Manual.pdf","approved",1,
                 "R.A.V.E. exhaust valve adjustment MY21",page=31)
        self.add(old_alt,"Ski-Doo 2021 Summit 850 Shop Manual.pdf","approved",1,
                 "RAVE exhaust valve adjustment 2021",page=31)
        self.add(new26,"Ski-Doo MY26 Summit 850 Shop Manual.pdf","approved",1,
                 "R.A.V.E. exhaust valve actuation and testing MY26",page=62)
        self.add(new27,"Ski-Doo MY 27 Summit 850 Shop Manual.pdf","approved",1,
                 "RAVE exhaust valve maintenance procedure MY27",page=68)
        self.add(other,"Ski-Doo MY26 Renegade 850 Shop Manual.pdf","approved",1,
                 "RAVE exhaust valve troubleshooting for Renegade",page=12)
        self.add(wrong,"Can-Am MY27 Defender HD11 Shop Manual.pdf","approved",1,
                 "RAVE exhaust valve work",page=22)
        self.add(generic,"Ski-Doo MY26 REV Gen5 Shop Manual.pdf","approved",1,
                 "RAVE exhaust valve inspection in this model family.",page=20)
        rag.sync(self.source,self.index)
        query="Find MY26-MY27 Ski-Doo Summit 850 R.A.V.E. exhaust valve instructions"
        self.assertEqual(rag.requested_model_years(query),{2026,2027})
        self.assertEqual(rag.requested_model_years("MY26, not MY21"),{2026})
        self.assertEqual(rag.model_years("BRP MY 27.pdf"),{2027})
        self.assertEqual(rag.model_years("SSV 2026 Diagram.pdf"),{2026})
        self.assertEqual(rag.model_years("BRP_219101142.pdf"),set())
        refs=rag.retrieve(query,self.source,self.index)
        self.assertTrue(refs)
        got={r["sha256"] for r in refs}
        self.assertIn(new26,got)
        self.assertIn(new27,got)
        self.assertFalse(got.intersection({old,old_alt,other,wrong}))
        self.assertTrue(all(rag._rave_evidence(r["text"]) for r in refs))
        self.assertTrue(all(rag.model_years(r["filename"]) & {2026,2027} for r in refs))
        generic_match=next((r for r in refs if r["sha256"]==generic),None)
        if generic_match:
            self.assertTrue(generic_match["variant_unverified"])
        prompt=rag.augment([{"role":"user","content":query}],query,
                           self.source,self.index)[0]["content"]
        self.assertNotIn("MY21 Summit",prompt)
        self.assertIn("MY26 Summit",prompt)
        self.assertIn("MY 27 Summit",prompt)

    def test_my26_rave_does_not_return_generic_850_or_my21(self):
        self.add("f"*64,"MY21 Ski-Doo Summit 850 Shop Manual.pdf","approved",1,
                 "R.A.V.E. valve diagram",page=5)
        self.add("a"*64,"MY26 Ski-Doo Summit 850 Shop Manual.pdf","approved",1,
                 "Summit 850 engine crankshaft alignment only",page=5)
        rag.sync(self.source,self.index)
        query="MY26 Summit 850 R.A.V.E. valve troubleshooting"
        self.assertEqual(rag.retrieve(query,self.source,self.index),[])
        prompt=rag.augment([{"role":"user","content":query}],query,
                           self.source,self.index)[0]["content"]
        self.assertIn("No APPROVED matching excerpts",prompt)
        self.assertNotIn("MY21 Ski-Doo",prompt)
        self.assertNotIn("[M1]",prompt)

    def test_my27_missing_no_my21_substitution(self):
        self.add("b"*64,"Ski-Doo MY21 Summit 850 Shop Manual.pdf","approved",1,
                 "RAVE exhaust valve adjustment for old engine",page=3)
        self.add("c"*64,"Ski-Doo MY26 Summit 850 Shop Manual.pdf","approved",1,
                 "RAVE exhaust valve inspection and adjustment",page=5)
        rag.sync(self.source,self.index)
        query="MY26-MY27 Summit 850 R.A.V.E. valve procedure, not MY21"
        refs=rag.retrieve(query,self.source,self.index)
        self.assertTrue(refs)
        self.assertTrue(all("MY26" in r["filename"] for r in refs))
        context=rag.augment([{"role":"user","content":query}],query,
                            self.source,self.index)[0]["content"]
        self.assertIn("No APPROVED matching excerpts were retrieved for MY27",context)
        self.assertNotIn("MY21 Summit",context)

    def test_real_2026_summit_850_not_600r_or_turbo_r(self):
        normal,turbo,sixhundred,old=("1"*64,"2"*64,"3"*64,"4"*64)
        self.add(normal,"SKI-DOO 2026 SUMMIT (850 E-TEC Gen5) - Shop Manual_SM11Y026_en.pdf",
                 "approved",1,"R.A.V.E. exhaust valve service test",page=96)
        self.add(turbo,"SKI-DOO 2026 SUMMIT (850 E-TEC TurboR Gen5) - Shop Manual_SM11Y026_en.pdf",
                 "approved",1,"RAVE exhaust valve troubleshooting",page=102)
        self.add(sixhundred,"SKI-DOO 2026 SUMMIT ADRENALINE - EDGE (600R E-TEC Gen5) - Shop Manual_SM11Y026_en.pdf",
                 "approved",1,"RAVE exhaust valve troubleshooting",page=94)
        self.add(old,"SKI-DOO 2021 SUMMIT (850 E-TEC Gen4) - Shop Manual.pdf",
                 "approved",1,"RAVE exhaust valve troubleshooting",page=40)
        rag.sync(self.source,self.index)
        query="MY26 Summit 850 R.A.V.E. exhaust valve troubleshooting"
        refs=rag.retrieve(query,self.source,self.index,limit=8)
        self.assertEqual({r["sha256"] for r in refs},{normal})
        self.assertEqual(refs[0]["page"],96)
        turbo_query="MY26 Summit 850 Turbo R RAVE exhaust valve troubleshooting"
        self.assertEqual({r["sha256"] for r in rag.retrieve(turbo_query,self.source,self.index,limit=8)},{turbo})
        self.assertEqual(rag.retrieve("MY27 Summit 850 RAVE exhaust valve",self.source,self.index),[])

    def test_only_600r_not_represented_as_850(self):
        self.add("5"*64,"SKI-DOO 2026 SUMMIT (600R E-TEC Gen5) - Shop Manual.pdf",
                 "approved",1,"RAVE exhaust valve service details",page=60)
        rag.sync(self.source,self.index)
        self.assertEqual(rag.retrieve("MY26 Summit 850 R.A.V.E. exhaust valve",
                                       self.source,self.index),[])

    def test_real_my26_600efi_leak_and_exact_summit_engine(self):
        """Regression for live Gentoo results that mixed generic 600EFI with Summit 850."""
        std,turbo,neo,r600,generic,duplicate,unknown = (
            "1"*64,"2"*64,"3"*64,"4"*64,"5"*64,"6"*64,"7"*64)
        self.add(std,
            "SKI-DOO 2026 SUMMIT (850 E-TEC Gen5) - Shop Manual_SM11Y026_en.pdf",
            "approved",1,"R.A.V.E. exhaust valve testing",page=96)
        self.add(turbo,
            "SKI-DOO 2026 SUMMIT (850 E-TEC TurboR Gen5) - Shop Manual_SM11Y026_en.pdf",
            "approved",1,"R.A.V.E. exhaust valve testing Turbo R",page=102)
        self.add(neo,
            "SKI-DOO 2026 SUMMIT NEO SERIES (600 EFI Gen5) - Shop Manual_SM11Y026_en.pdf",
            "approved",1,"R.A.V.E. exhaust valve testing",page=94)
        self.add(r600,
            "SKI-DOO 2026 SUMMIT ADRENALINE - EDGE (600R E-TEC Gen5) - Shop Manual_SM11Y026_en.pdf",
            "approved",1,"R.A.V.E. exhaust valve testing",page=94)
        self.add(generic,
            "SKI-DOO 2026 (600EFI) - Shop Manual_SM11Y026_en.pdf",
            "approved",1,"R.A.V.E. exhaust valve testing",page=91)
        self.add(duplicate,
            "SKI-DOO 2026 (600EFI) - Shop Manual_SM11Y026_en (1).pdf",
            "approved",1,"R.A.V.E. exhaust valve testing",page=50)
        self.add(unknown,
            "SKI-DOO 2026 SUMMIT - Shop Manual.pdf",
            "approved",1,"R.A.V.E. exhaust valve testing",page=22)
        rag.sync(self.source,self.index)
        standard="MY26 Summit 850 R.A.V.E. exhaust valve"
        std_refs=rag.retrieve(standard,self.source,self.index,limit=8)
        self.assertEqual({r["sha256"] for r in std_refs},{std})
        turbo_refs=rag.retrieve(
            "MY26 Summit 850 Turbo R R.A.V.E. exhaust valve",
            self.source,self.index,limit=8)
        self.assertEqual({r["sha256"] for r in turbo_refs},{turbo})
        # No such manual title is approved for MY27 in this corpus.
        self.assertEqual(rag.retrieve(
            "MY27 Summit 850 R.A.V.E. exhaust valve",
            self.source,self.index),[])
        # A general Summit request without a specified engine can still
        # discover its different variants; it is not constrained to 850.
        broad=rag.retrieve("2026 Summit RAVE exhaust valve",
                           self.source,self.index,limit=8)
        self.assertTrue(any(r["sha256"]==neo for r in broad))

    def test_600efi_tokens_are_not_unknown_engines(self):
        self.assertFalse(rag._snowmobile_engine_match(
            "MY26 Summit 850 R.A.V.E. exhaust valve",
            "SKI-DOO 2026 (600EFI) - Shop Manual.pdf"))
        self.assertFalse(rag._snowmobile_engine_match(
            "MY26 Summit 850 R.A.V.E. exhaust valve",
            "SKI-DOO 2026 SUMMIT (600 EFI Gen5) - Shop Manual.pdf"))
        self.assertFalse(rag._snowmobile_engine_match(
            "MY26 Summit 850 R.A.V.E. exhaust valve",
            "SKI-DOO 2026 SUMMIT - Shop Manual.pdf"))
        self.assertTrue(rag._snowmobile_engine_match(
            "MY26 Summit 850 R.A.V.E. exhaust valve",
            "SKI-DOO 2026 SUMMIT (850 E-TEC Gen5) - Shop Manual.pdf"))

    def test_manual_guard_withholds_invented_page_citations(self):
        sha="a"*64
        self.add(sha,"SKI-DOO 2026 SUMMIT (850 E-TEC Gen5) - Shop Manual.pdf",
                 "approved",1,"R.A.V.E. exhaust valve service overview.",page=96)
        rag.sync(self.source,self.index)
        q="MY26 Summit 850 R.A.V.E. inspection from the service manual"
        context=rag.augment([{"role":"user","content":q}],
                            q,self.source,self.index)
        mistaken=("The R.A.V.E. system is hydraulic. "
                  "Check hydraulic hoses, replace hydraulic fluid, "
                  "and tighten components [M1, pg. 82].")
        blocked=rag.guard_manual_answer(mistaken,context)
        self.assertIn("procedural instructions have been withheld",blocked)
        self.assertNotIn("hydraulic hoses",blocked)
        shown=rag.include_source_manifest(blocked,context)
        self.assertIn("PDF page 96",shown)
        self.assertNotIn("PDF page 82",shown)
        self.assertNotIn("hydraulic fluid",shown)
        # Matching a cited page number does NOT excuse unsupported hydraulic claims.
        still_bad=rag.guard_manual_answer(
            "Refill the hydraulic fluid [M1, pg. 96].",context)
        self.assertIn("withheld",still_bad)
        # Unknown M-IDs also fail closed.
        unknown=rag.guard_manual_answer("Replace valves [M9, pg. 96].",context)
        self.assertIn("withheld",unknown)
        valid="R.A.V.E. exhaust valve overview [M1, pg. 96]."
        self.assertEqual(rag.guard_manual_answer(valid,context),valid)
        no_cite=rag.guard_manual_answer(
            "Inspect the valves and replace them if worn.",context)
        self.assertIn("withheld",no_cite)

    def test_manual_guard_rejects_oversized_page_citations(self):
        sha="a"*64
        self.add(sha,"SKI-DOO 2026 SUMMIT (850 E-TEC Gen5) - Shop Manual.pdf",
                 "approved",1,"R.A.V.E. exhaust valve service overview.",page=96)
        rag.sync(self.source,self.index)
        q="MY26 Summit 850 R.A.V.E. inspection from the service manual"
        context=rag.augment([{"role":"user","content":q}],q,self.source,self.index)
        for cited in ("999999999", "96-999999999", "96, 999999999", "9"*5000):
            with self.subTest(length=len(cited)):
                answer=f"R.A.V.E. exhaust valve overview [M1, pg. {cited}]."
                self.assertIn("withheld",rag.guard_manual_answer(answer,context))
        valid="R.A.V.E. exhaust valve overview [M1, pg. 96]."
        self.assertEqual(rag.guard_manual_answer(valid,context),valid)

    def test_manual_guard_requires_complete_citation_syntax(self):
        sha="a"*64
        self.add(sha,"SKI-DOO 2026 SUMMIT (850 E-TEC Gen5) - Shop Manual.pdf",
                 "approved",1,"R.A.V.E. exhaust valve inspection overview.",page=96)
        rag.sync(self.source,self.index)
        q="MY26 Summit 850 R.A.V.E. inspection from the service manual"
        context=rag.augment([{"role":"user","content":q}],q,self.source,self.index)
        for cite in ("[M1","[M1 unfinished]","[M1, pg. 96.5]","[M1, pg. 96","[M1, pg. 96/97]"):
            with self.subTest(cite=cite):
                self.assertIn("withheld",rag.guard_manual_answer("Inspect valves "+cite,context))
        for cite in ("[M1]","[M1, pg. 96]","[M1] PDF page 96"):
            with self.subTest(cite=cite):
                answer="R.A.V.E. exhaust valve inspection overview "+cite
                self.assertEqual(rag.guard_manual_answer(answer,context),answer)

    def test_manual_guard_disallows_partial_standalone_page_numbers(self):
        self.add("a"*64, "Fixture Storage Cabinet Service Manual.pdf",
                 "approved", 1, "Drawer handle inspection overview.", page=8)
        rag.sync(self.source, self.index)
        q = "Drawer handle inspection from the cabinet service manual"
        context = rag.augment([{"role":"user","content":q}], q, self.source, self.index)
        valid = "Inspect the handle [M1]. See PDF page 8."
        self.assertEqual(rag.guard_manual_answer(valid, context), valid)
        for fragment in ("8.5", "8/9"):
            with self.subTest(fragment=fragment):
                answer = f"Inspect the handle [M1]. See PDF page {fragment}."
                self.assertIn("withheld", rag.guard_manual_answer(answer, context))

    def test_unicode_case_expansion_does_not_displace_matching_excerpt(self):
        target = "Drawer handle inspection marker 581."
        self.add("a"*64, "Fixture Cabinet Service Manual.pdf", "approved", 1,
                 "İ " * 690 + target + " Fixture filler." * 170, page=8)
        rag.sync(self.source, self.index)
        question = "Drawer handle inspection from the cabinet service manual"
        context = rag.augment([{"role":"user","content":question}], question,
                              self.source, self.index)
        self.assertIn(target, context[0]["content"])

    def test_long_approved_title_does_not_hide_retrieved_model_year(self):
        sha = "a"*64
        title = "Cabinet Service Manual " + "reference appendix " * 10 + "MY2027.pdf"
        self.add(sha, title, "approved", 1, "Drawer handle inspection overview.", page=8)
        rag.sync(self.source, self.index)
        q = "2027 cabinet service manual drawer handle inspection"
        refs = rag.retrieve(q, self.source, self.index)
        self.assertEqual({r["sha256"] for r in refs}, {sha})
        context = rag.augment([{"role":"user","content":q}], q, self.source, self.index)
        self.assertIn("Drawer handle inspection overview.", context[0]["content"])
        self.assertNotIn("No APPROVED matching excerpts were retrieved for MY27", context[0]["content"])

    def test_scoped_contents_page_does_not_outrank_actual_inspection_excerpt(self):
        sha = "a"*64
        self.add(sha, "Cabinet Service Manual.pdf", "approved", 1,
                 "Table of contents\nCabinet drawer handle inspection ........ 23", page=2)
        con = ingest.connect(self.disk)
        try:
            con.execute("INSERT INTO excerpts(sha256,page,part,text) VALUES (?,?,?,?)",
                        (sha, 23, 1, "To inspect the drawer handle, look for loose fasteners."))
        finally:
            con.close()
        rag.sync(self.source, self.index)
        refs = rag.retrieve("Cabinet service manual drawer handle inspection",
                            self.source, self.index, limit=1)
        self.assertEqual([r["page"] for r in refs], [23])

    def test_manual_guard_binds_on_page_citation_to_its_label(self):
        sha = "a"*64
        self.add(sha, "Fixture Cabinet Service Manual.pdf", "approved", 1,
                 "Drawer handle inspection overview.", page=8)
        con = ingest.connect(self.disk)
        try:
            con.execute("INSERT INTO excerpts(sha256,page,part,text) VALUES (?,?,?,?)",
                        (sha, 12, 1, "Drawer handle inspection, alternate cover."))
        finally:
            con.close()
        rag.sync(self.source, self.index)
        q = "Drawer handle inspection from the cabinet service manual"
        context = rag.augment([{"role":"user","content":q}], q, self.source, self.index)
        labels = {int(page): label for _, label, page, _ in rag._MANUAL_BLOCK.findall(context[0]["content"])}
        self.assertEqual(set(labels), {8, 12})
        valid = f"Inspect the handle as shown in [M{labels[8]}] on PDF page 8."
        wrong = f"Inspect the handle as shown in [M{labels[8]}] on PDF page 12."
        self.assertEqual(rag.guard_manual_answer(valid, context), valid)
        self.assertIn("withheld", rag.guard_manual_answer(wrong, context))

    def test_accented_furniture_term_reaches_unicode_fts(self):
        sha = "a"*64
        self.add(sha, "Fixture Cabinet Service Manual.pdf", "approved", 1,
                 "Étagère réglable. Inspecter les taquets.", page=8)
        rag.sync(self.source, self.index)
        for q in ("étagère", "e\u0301tage\u0300re"):
            with self.subTest(query=q):
                refs = rag.retrieve(q, self.source, self.index)
                self.assertEqual([(r["sha256"], r["page"]) for r in refs], [(sha, 8)])

    def test_compact_page_abbreviations_are_checked(self):
        self.add("a"*64, "Fixture Cabinet Service Manual.pdf", "approved", 1,
                 "Drawer handle inspection overview.", page=8)
        rag.sync(self.source, self.index)
        q = "Drawer handle inspection from the cabinet service manual"
        context = rag.augment([{"role":"user","content":q}], q, self.source, self.index)
        for prefix in ("p.", "pg."):
            with self.subTest(prefix=prefix):
                valid = f"Inspect the handle [M1, {prefix}8]."
                self.assertEqual(rag.guard_manual_answer(valid, context), valid)
                wrong = f"Inspect the handle [M1]. See {prefix}12."
                self.assertIn("withheld", rag.guard_manual_answer(wrong, context))

    def test_dotted_contents_do_not_end_scoped_search_early(self):
        sha = "a"*64
        locator = "Cabinet drawer handle inspection ........ 41"
        self.add(sha, "Cabinet Shop Manual.pdf", "approved", 1, locator, page=21)
        con = ingest.connect(self.disk)
        try:
            for page in (22, 23, 24):
                con.execute("INSERT INTO excerpts(sha256,page,part,text) VALUES (?,?,?,?)",
                            (sha, page, 1, locator))
            con.execute("INSERT INTO excerpts(sha256,page,part,text) VALUES (?,?,?,?)",
                        (sha, 41, 1, "To inspect the drawer handle, look for loose fasteners."))
        finally:
            con.close()
        rag.sync(self.source, self.index)
        refs = rag.retrieve("Cabinet shop manual drawer handle inspection",
                            self.source, self.index, limit=1)
        self.assertEqual([r["page"] for r in refs], [41])

    def test_unaccented_query_keeps_matching_accented_passage(self):
        sha = "a"*64
        target = "Étagère réglable, repère 813."
        self.add(sha, "Fixture Cabinet Service Manual.pdf", "approved", 1,
                 "Fixture introduction. " * 85 + target + " Fixture appendix." * 120,
                 page=8)
        rag.sync(self.source, self.index)
        q = "etagere"
        self.assertEqual([r["page"] for r in rag.retrieve(q, self.source, self.index)], [8])
        context = rag.augment([{"role":"user","content":q}], q, self.source, self.index)
        self.assertIn(target, context[0]["content"])

    def test_qualified_slide_rail_wording_finds_only_component_evidence(self):
        title = "2026 Ski-Doo Summit 850 Shop Manual.pdf"
        self.add("a"*64, title, "approved", 1,
                 "Inspect the slider shoe (hyfax).", page=12)
        self.add("b"*64, title, "approved", 1,
                 "Check the ski carbides and steering.", page=23)
        self.add("c"*64, title.replace("2026", "2025"), "approved", 1,
                 "Plastic on the railing, slider shoe and hyfax.", page=24)
        self.add("d"*64, title.replace("Shop Manual", "Operator Guide"), "approved", 1,
                 "Plastic on the railing, slider shoe and hyfax.", page=25)
        rag.sync(self.source, self.index)
        prompt = "2026 Ski-Doo Summit 850 shop manual: plastic on the railing"
        def locations(query):
            return [(row["sha256"], row["page"]) for row in
                    rag.retrieve(query, self.source, self.index)]
        self.assertEqual(locations(prompt), [("a"*64, 12)])
        self.assertEqual(locations(prompt.replace("2026", "2027")), [])
        self.assertFalse(any("hyfax" in expr for expr in
                             rag._fts_passes("plastic on the railing", False)))

    def test_model_year_comparison_retrieves_less_ranked_year(self):
        dominant, other = "a"*64, "b"*64
        name = "2026 Ski-Doo Summit 850 Shop Manual.pdf"
        repeated = "Hinge alignment inspection. Hinge alignment inspection. Hinge alignment inspection."
        self.add(dominant, name, "approved", 1, repeated, page=21)
        self.add(other, name.replace("2026", "2027"), "approved", 1,
                 "Inspect the hinge with the alignment template.", page=37)
        with closing(ingest.connect(self.disk)) as db:
            db.executemany("INSERT INTO excerpts VALUES (?, ?, 1, ?)",
                           [(dominant, page, repeated) for page in range(22, 432)])
            db.execute("UPDATE documents SET excerpts=411,pages=431 WHERE sha256=?", (dominant,))
        rag.sync(self.source, self.index)
        q = "Compare MY26 and MY27 Ski-Doo Summit 850 shop manual hinge alignment inspection."
        refs = rag.retrieve(q, self.source, self.index, limit=2)
        self.assertEqual([r["sha256"] for r in refs], [dominant, other])
        msgs = rag.augment([{"role":"user","content":q}], q, self.source, self.index)
        prompt = msgs[0]["content"]
        self.assertIn("alignment template", prompt)
        self.assertNotIn("No APPROVED matching excerpts were retrieved for MY27", prompt)
        self.assertIn("cite its own excerpt", prompt)
        valid = "For MY27 use the alignment template [M2], PDF page 37."
        self.assertEqual(rag.guard_manual_answer(valid, msgs), valid)
        self.assertIn("withheld", rag.guard_manual_answer(valid.replace("page 37","page 38"), msgs))

    def test_exact_cited_page_preserves_identity_and_all_matching_parts(self):
        sha = "1" * 64
        name = "Fixture Cabinet Service Manual.pdf"
        self.add(sha, name, "approved", 1, "Hinge adjustment from selected PDF.", page=8)
        self.add("2" * 64, "Other Cabinet Service Manual.pdf", "approved", 1,
                 "Highly relevant hinge adjustment on wrong PDF.", page=8)
        with closing(ingest.connect(self.disk)) as con:
            con.execute("INSERT INTO excerpts(sha256,page,part,text) VALUES (?,?,?,?)",
                        (sha, 8, 2, "Second section from selected PDF page."))
            con.execute("INSERT INTO excerpts(sha256,page,part,text) VALUES (?,?,?,?)",
                        (sha, 9, 1, "Hinge adjustment from the wrong page."))
        # The app's explicit locator goes to the authoritative approved
        # source even though the derived FTS index has not been built.
        question = f"manual-page {sha} 8\nWhat are the hinge adjustment steps?"
        refs = rag.retrieve(question, self.source, self.index)
        self.assertEqual([(r["sha256"], r["page"], r["part"]) for r in refs],
                         [(sha, 8, 1), (sha, 8, 2)])
        messages = rag.augment([{"role": "user", "content": question}], question, self.source, self.index)
        context = messages[0]["content"]
        self.assertIn("EXACT PDF page follow-up", context)
        self.assertIn("Second section", context)
        self.assertNotIn("wrong PDF", context)
        self.assertNotIn("wrong page", context)
        answer = "The selected PDF mentions hinge adjustment [M1], PDF page 8."
        self.assertEqual(rag.guard_manual_answer(answer, messages), answer)
        self.assertIn("withheld", rag.guard_manual_answer(answer.replace("page 8", "page 9"), messages))
        manifest = rag.include_source_manifest(answer, messages)
        self.assertIn("PDF page 8 | SHA256 " + sha, manifest)
        self.assertNotIn("PDF page 9 |", manifest)

    def test_exact_page_prioritizes_question_terms_from_later_parts(self):
        sha = "1" * 64
        self.add(sha, "Fixture Cabinet Service Manual.pdf", "approved", 1,
                 "General introduction, illustrations and blank headings.",page=8)
        self.add("2"*64, "Separate cabinet instructions.pdf", "approved", 1,
                 "Lateral hinge calibration from a different manual.",page=8)
        with closing(ingest.connect(self.disk)) as con:
            for part in range(2,8):
                con.execute("INSERT INTO excerpts(sha256,page,part,text) VALUES (?,?,?,?)",
                            (sha,8,part,"Diagrams and overview only, not the requested instructions."))
            con.execute("INSERT INTO excerpts(sha256,page,part,text) VALUES (?,?,?,?)",
                        (sha,8,8,"Lateral hinge calibration from the selected page."))
            con.execute("INSERT INTO excerpts(sha256,page,part,text) VALUES (?,?,?,?)",
                        (sha,9,1,"Lateral hinge calibration from a different PDF page."))
        query=f"manual-page {sha} 8\nHow does lateral hinge calibration work?"
        rows=rag.retrieve(query,self.source,self.index)
        self.assertEqual([r["part"] for r in rows],[8,1,2,3,4])
        self.assertTrue(all((r["sha256"],r["page"])==(sha,8) for r in rows))
        context=rag.augment([{"role":"user","content":query}],query,self.source,self.index,max_context=1400)
        text=context[0]["content"]
        self.assertIn("Lateral hinge calibration from the selected page",text)
        self.assertNotIn("different PDF page",text)
        self.assertNotIn("different manual",text)
        manifest=rag.include_source_manifest("The selected PDF page names hinge calibration [M1].",context)
        self.assertIn("PDF page 8 | SHA256 "+sha,manifest)
        unqualified=f"manual-page {sha} 8"
        self.assertEqual([r["part"] for r in rag.retrieve(unqualified,self.source,self.index)],[1,2,3,4,5])

    def test_exact_page_keeps_late_anchor_without_exceeding_tight_budget(self):
        sha = "3" * 64
        phrase = "Lateral hinge calibration uses the indicated alignment mark."
        excerpt = "Introduction to this chapter. " * 14 + phrase + " General background. " * 14
        self.add(sha, "Fixture Cabinet Service Manual.pdf", "approved", 1, excerpt, page=8)
        self.add("4"*64, "Wrong Cabinet Service Manual.pdf", "approved", 1,
                 "Lateral hinge calibration uses a different mark.", page=8)
        query = f"manual-page {sha} 8\nExplain lateral hinge calibration."
        messages = rag.augment([{"role":"user","content":query}],query,self.source,self.index,
                               max_context=1000)
        context = messages[0]["content"]
        self.assertLessEqual(len(context), 1000)
        blocks = rag._MANUAL_BLOCK.findall(context)
        self.assertEqual(len(blocks), 1)
        self.assertIn(phrase, blocks[0][3])
        self.assertTrue(blocks[0][3].startswith("…"))
        self.assertTrue(blocks[0][3].endswith("…"))
        self.assertNotIn("different mark", context)
        self.assertIn("PDF page 8 | SHA256 " + sha, context)

    def test_excerpt_window_counts_ellipses_in_budget(self):
        text = "Unrelated introduction. " * 20 + "Charnière orientation validée. " + "Extra. " * 40
        for budget in (1, 2, 3, 64, 120, 180):
            with self.subTest(budget=budget):
                excerpt = rag._matched_excerpt(text, "Charniere orientation", budget)
                self.assertLessEqual(len(excerpt), budget)
                if budget >= 64:
                    self.assertIn("Charnière orientation", excerpt)
        self.assertEqual(rag._matched_excerpt("Already short", "fic", 30), "Already short")

    def test_exact_cited_page_withholds_missing_and_malformed_inputs(self):
        sha = "a" * 64
        self.add(sha, "Fixture Cabinet Service Manual.pdf", "approved", 1,
                 "Hinge adjustment", page=8)
        for locator in (f"{sha} 9", f"{sha} 0", f"{sha} 20001", f"{sha} 8 extra",
                        f"{'b'*64} 8", "../any-file 8"):
            with self.subTest(locator=locator):
                query = "manual-page " + locator + "\nHinge adjustment"
                self.assertEqual(rag.retrieve(query, self.source, self.index), [])
                messages = rag.augment([{"role":"user","content":query}], query, self.source, self.index)
                self.assertIn("No approved extracted text", rag.guard_manual_answer("Fabricated [M1].", messages))
                self.assertNotIn(rag.SOURCE_START,
                                 rag.include_source_manifest(rag.guard_manual_answer("Fabricated.", messages), messages))

    def test_exact_cited_page_revalidates_approval_and_rejects_legacy_collisions(self):
        prefix = "f29ffa50ce28"
        sha = prefix + "a" * 52
        other = prefix + "b" * 52
        self.add(sha, "Fixture Cabinet Service Manual.pdf", "approved", 1,
                 "Hinge adjustment", page=8)
        short = f"manual-page {prefix} 8\nSummarize the hinge adjustment."
        full = f"manual-page {sha} 8\nSummarize the hinge adjustment."
        self.assertEqual([r["sha256"] for r in rag.retrieve(short, self.source, self.index)], [sha])
        self.add(other, "Different Manual.pdf", "ready", 0, "Unapproved text.", page=8)
        self.assertEqual(rag.retrieve(short, self.source, self.index), [])
        self.assertEqual([r["sha256"] for r in rag.retrieve(full, self.source, self.index)], [sha])
        with closing(ingest.connect(self.disk)) as con:
            con.execute("UPDATE documents SET reviewed=0 WHERE sha256=?", (sha,))
        self.assertEqual(rag.retrieve(full, self.source, self.index), [])

    def test_source_boilerplate_does_not_exhaust_topic_term_budget(self):
        sha = "a"*64
        self.add(sha, "Fixture Cabinet Service Manual.pdf", "approved", 1,
                 "Hinge inspection overview.", page=8)
        rag.sync(self.source, self.index)
        question = ("From the cabinet service manual, identify the exact source name, title, "
                    "page numbers, model year, and missing steps. Do not substitute a "
                    "different manual. What does it say about the hinge?")
        refs = rag.retrieve(question, self.source, self.index)
        self.assertEqual([(r["sha256"], r["page"]) for r in refs], [(sha, 8)])

    def test_access_limited_to_approved_excerpt_is_not_a_blanket_denial(self):
        self.add("f"*64, "Fixture Cabinet Service Manual.pdf", "approved", 1,
                 "Hinge inspection overview.", page=8)
        rag.sync(self.source, self.index)
        question = "From the cabinet service manual, summarize the hinge inspection overview."
        prompt = rag.augment([{"role": "user", "content": question}], question,
                             self.source, self.index)
        for scope in ("full manual", "complete service manual", "entire PDF",
                      "**full manual**", "*complete service manual*", "__entire PDF__"):
            with self.subTest(scope=scope):
                answer = (f"I don't have access to the {scope}, but the retrieved excerpt "
                          "[M1], PDF page 8, covers hinge inspection.")
                self.assertEqual(rag.repair_false_no_access(answer, prompt), answer)
                self.assertEqual(rag.guard_manual_answer(answer, prompt), answer)
                unsupported = answer.replace("page 8", "page 9")
                self.assertIn("withheld", rag.guard_manual_answer(unsupported, prompt))
        for denial in ("I don't have access to any manuals.",
                       "I don't have access to the **full manual**. I found no references.",
                       "I don't have access to **any manuals**."):
            self.assertIn("DID retrieve", rag.repair_false_no_access(denial, prompt))

    def test_manual_guard_no_manual_context_unchanged(self):
        response="A general explanation of how to inspect a device."
        self.assertEqual(rag.guard_manual_answer(
            response,[{"role":"user","content":"Explain the device"}]),response)

    def test_full_cms_prompt_negated_600_and_turbo_not_positive_targets(self):
        """Reproduces live job b6174ee9d9c6, not an abbreviated Python query."""
        regular = "1"*64
        turbo = "2"*64
        sixhundred = "3"*64
        old = "4"*64
        self.add(regular,
            "SKI-DOO 2026 SUMMIT (850 E-TEC Gen5) - Shop Manual_SM11Y026_en.pdf",
            "approved",1,"R.A.V.E. exhaust valve inspection and troubleshooting",page=96)
        self.add(turbo,
            "SKI-DOO 2026 SUMMIT (850 E-TEC TurboR Gen5) - Shop Manual_SM11Y026_en.pdf",
            "approved",1,"R.A.V.E. exhaust valve inspection and troubleshooting",page=102)
        self.add(sixhundred,
            "SKI-DOO 2026 SUMMIT ADRENALINE - EDGE (600R E-TEC Gen5) - Shop Manual_SM11Y026_en.pdf",
            "approved",1,"R.A.V.E. exhaust valve inspection and troubleshooting",page=94)
        self.add(old,
            "SKI-DOO 2021 SUMMIT (850 E-TEC Gen4) - Shop Manual.pdf",
            "approved",1,"R.A.V.E. exhaust valve inspection and troubleshooting",page=82)
        rag.sync(self.source,self.index)
        q = ("Using only the approved MY26 Ski-Doo Summit 850 E-TEC Gen5 "
             "shop manual, explain the R.A.V.E. exhaust valve system, its "
             "operation, inspection, and troubleshooting. Cite the exact PDF "
             "pages. Do not substitute MY21, 600 EFI, 600R, or Turbo R manuals.")
        self.assertEqual(rag.requested_model_years(q),{2026})
        self.assertEqual(rag._positive_variant_question(q).count("850"),1)
        self.assertNotIn("600R",rag._positive_variant_question(q))
        self.assertNotIn("Turbo R",rag._positive_variant_question(q))
        refs=rag.retrieve(q,self.source,self.index,limit=8)
        self.assertEqual({ref["sha256"] for ref in refs},{regular})
        ctx=rag.augment([{"role":"user","content":q}],q,
                        self.source,self.index)[0]["content"]
        self.assertIn("PDF page 96",ctx)
        self.assertNotIn("TurboR Gen5",ctx)
        self.assertNotIn("600R E-TEC Gen5",ctx)
        self.assertNotIn("2021 SUMMIT",ctx)

    def test_omit_negated_engine_and_turbo_phrases_not_user_scope(self):
        std = "SKI-DOO MY26 SUMMIT (850 E-TEC Gen5).pdf"
        turbo = "SKI-DOO MY26 SUMMIT (850 E-TEC TurboR Gen5).pdf"
        six = "SKI-DOO MY26 SUMMIT (600R E-TEC Gen5).pdf"
        pairs = [
            ("MY26 Summit 850, not Turbo R",std),
            ("MY26 Summit 850; exclude Turbo R and 600R manuals.",std),
            ("MY26 Summit 850 without Turbo R",std),
            ("MY26 Summit 850 non-turbo",std),
            ("MY26 Summit 850 Turbo R, do not use 600R",turbo),
            ("MY26 Summit 850 Turbo R but not 600R",turbo),
            ("MY26 Summit 600R, don't use 850",six),
        ]
        for q, expected in pairs:
            with self.subTest(q=q):
                winners=[name for name in (std,turbo,six)
                         if rag._snowmobile_engine_match(q,name)]
                self.assertEqual(winners,[expected])

    def test_fail_closed_offline(self):
        with self.assertRaises(rag.RetrievalUnavailable):
            rag.retrieve("torque",self.source,self.index)
        self.mounted.stop()
        try:
            with self.assertRaises(rag.RetrievalUnavailable):
                rag.sync(self.source,self.index)
        finally:
            self.mounted.start()



class ManualContextCautionBudgetTests(unittest.TestCase):
    def test_marks_retrieved_year_omitted_by_context_budget(self):
        question = "Compare the hinge instructions for MY25 and MY26 cabinets."
        references = [
            dict(filename="Cabinet MY25 manual.pdf", page=8, sha256="a"*64,
                 text="A cabinet hinge reference. "*90),
            dict(filename="Cabinet MY26 manual.pdf", page=9, sha256="b"*64,
                 text="A different cabinet hinge reference. "*8),
        ]
        with mock.patch.object(rag, "retrieve", return_value=references):
            small = rag.augment([{"role":"user","content":question}],
                                question, max_context=1300)[0]["content"]
            large = rag.augment([{"role":"user","content":question}],
                                question, max_context=4000)[0]["content"]
        self.assertIn("Cabinet MY25 manual.pdf", small)
        self.assertNotIn("Cabinet MY26 manual.pdf", small)
        self.assertIn("Context budget omitted excerpts for MY26.", small)
        self.assertNotIn("No APPROVED matching excerpts", small)
        self.assertLessEqual(len(small), 1300)
        self.assertIn("Cabinet MY26 manual.pdf", large)
        self.assertNotIn("Context budget omitted", large)

    def test_caution_preserves_approved_excerpt_and_source_within_budget(self):
        question = "Find the approved repair manual."
        for flags, warnings in (
            ({"variant_unverified": True}, ("SUMMIT ENGINE/VARIANT UNVERIFIED",)),
            ({"engine_unverified": True}, ("ENGINE APPLICABILITY UNVERIFIED",)),
            ({"variant_unverified": True, "engine_unverified": True},
             ("SUMMIT ENGINE/VARIANT UNVERIFIED", "ENGINE APPLICABILITY UNVERIFIED")),
        ):
            with self.subTest(flags=flags):
                reference = dict(filename="Synthetic service manual", page=8,
                                 sha256="a"*64,
                                 text="Synthetic repair instruction. "*150,
                                 **flags)
                with mock.patch.object(rag, "retrieve", return_value=[reference]):
                    context = rag.augment(
                        [{"role": "user", "content": question}],
                        question, max_context=1400)[0]["content"]
                for warning in warnings:
                    self.assertIn(warning, context)
                self.assertIn("[M1] Synthetic service manual | PDF page 8", context)
                self.assertIn("Synthetic repair instruction.", context)
                self.assertLessEqual(len(context), 1400)


if __name__ == "__main__":
    unittest.main()
