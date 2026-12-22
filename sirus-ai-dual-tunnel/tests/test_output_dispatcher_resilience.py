"""Synthetic local coverage for durable input-router output delivery."""
from contextlib import contextmanager
from email.message import Message
from io import BytesIO
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import threading
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'gentoo'))
import input_server as ai


class DispatcherTests(unittest.TestCase):
    @contextmanager
    def open_db(self, path):
        with self.db:
            yield self.db

    def setUp(self):
        self.db = sqlite3.connect(':memory:', isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TABLE outbox (
          job_id TEXT NOT NULL, seq INTEGER NOT NULL, type TEXT NOT NULL,
          content TEXT NOT NULL, worker TEXT NOT NULL DEFAULT '',
          acked INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(job_id,seq)
        )''')
        self.db.execute("INSERT INTO outbox VALUES ('history',1,'queued','','',1)")
        replace = patch.object(ai, 'db_connect', side_effect=self.open_db)
        replace.start()
        self.addCleanup(replace.stop)
        with patch.multiple(ai, init_continuous_schema=lambda path: None,
                            init_evidence_schema=lambda path: None,
                            init_admin_auth_schema=lambda path: None):
            ai.init_db('synthetic')
            ai.init_db('synthetic')
        self.engine = object.__new__(ai.Engine)
        self.engine.db = 'synthetic'
        self.engine.secret = 'test'
        self.engine.gpu_percent = 90
        self.engine.stop = threading.Event()
        self.engine.output_dispatch_status = ai.OutputDispatchStatus()

    def add(self, job, seq):
        ai.add_event(self.db, job, seq, 'queued')

    @contextmanager
    def receiving(self, request, *, timeout):
        self.sent.append(json.loads(request.data))
        body = b'{"ok":true}'
        headers = Message()
        headers['Content-Type'] = 'application/json'
        headers['Content-Length'] = str(len(body))
        yield SimpleNamespace(status=200, headers=headers, read=BytesIO(body).read)

    def test_fifo_pending_index_preserves_enqueue_order_and_old_history(self):
        self.add('z-job', 1)
        self.add('a-job', 1)
        self.add('z-job', 2)
        plan = ' '.join(row[3] for row in self.db.execute('''EXPLAIN QUERY PLAN
            SELECT job_id,seq,type,content,worker FROM outbox INDEXED BY
            outbox_fifo_pending WHERE acked=0 ORDER BY rowid LIMIT 1'''))
        self.assertIn('outbox_fifo_pending', plan)
        self.assertNotIn('TEMP B-TREE', plan)
        self.sent = []
        with patch.object(ai.LOCAL_OPENER, 'open', side_effect=self.receiving):
            self.assertEqual(self.engine._dispatch_once(), ('draining', True))
            self.assertEqual(self.engine._dispatch_once(), ('draining', True))
            self.assertEqual(self.engine._dispatch_once(), ('idle', False))
        self.assertEqual([(p['job_id'], p['seq']) for p in self.sent],
                         [('z-job', 1), ('a-job', 1), ('z-job', 2)])
        self.assertEqual(self.db.execute('SELECT count(*) FROM outbox WHERE acked=1')
                         .fetchone(), (4,))

    def test_dispatch_loop_recovers_from_transient_sqlite_reads(self):
        self.add('job', 1)
        self.sent = []
        reads = 0

        @contextmanager
        def flapping(path):
            nonlocal reads
            reads += 1
            if reads <= 2:
                raise sqlite3.OperationalError('synthetic temporary read failure')
            with self.open_db(path) as db:
                yield db

        waits = []

        def wait(delay):
            waits.append((delay, self.engine.output_dispatch_status.snapshot()))
            if len(waits) == 3:
                self.engine.stop.set()
            return self.engine.stop.is_set()

        with patch.object(ai, 'db_connect', side_effect=flapping), \
             patch.object(ai.LOCAL_OPENER, 'open', side_effect=self.receiving), \
             patch.object(self.engine.stop, 'wait', side_effect=wait):
            self.engine.dispatch_loop()
        self.assertEqual([delay for delay, _ in waits], [1, 2, 1])
        self.assertEqual([status['state'] for _, status in waits],
                         ['database_unavailable', 'database_unavailable', 'idle'])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.db.execute("SELECT acked FROM outbox WHERE job_id='job'")
                         .fetchone(), (1,))

    def test_failed_local_ack_retries_the_same_durable_event(self):
        self.add('job', 1)
        self.sent = []
        calls = 0

        @contextmanager
        def failing_ack(path):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise sqlite3.OperationalError('synthetic temporary acknowledgement failure')
            with self.open_db(path) as db:
                yield db

        with patch.object(ai, 'db_connect', side_effect=failing_ack), \
             patch.object(ai.LOCAL_OPENER, 'open', side_effect=self.receiving):
            self.assertEqual(self.engine._dispatch_once(), ('database_unavailable', None))
            self.assertEqual(self.db.execute("SELECT acked FROM outbox WHERE job_id='job'")
                             .fetchone(), (0,))
            self.assertEqual(self.engine._dispatch_once(), ('idle', False))
        self.assertEqual(self.sent[0], self.sent[1])
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.db.execute("SELECT acked FROM outbox WHERE job_id='job'")
                         .fetchone(), (1,))

    def test_delivery_failure_keeps_backlog_until_confirmed(self):
        self.add('job', 1)
        self.sent = []
        with patch.object(ai.LOCAL_OPENER, 'open', side_effect=OSError('synthetic outage')):
            self.assertEqual(self.engine._dispatch_once(), ('delivery_unavailable', True))
        self.assertEqual(self.db.execute("SELECT acked FROM outbox WHERE job_id='job'")
                         .fetchone(), (0,))
        with patch.object(ai.LOCAL_OPENER, 'open', side_effect=self.receiving):
            self.assertEqual(self.engine._dispatch_once(), ('idle', False))

    def test_real_gateway_conflict_retains_backlog_and_stored_original(self):
        spec=importlib.util.spec_from_file_location('fixture_gateway',Path(__file__).resolve().parents[1]/'ubuntu/gateway.py')
        gateway=importlib.util.module_from_spec(spec);spec.loader.exec_module(gateway)
        job='a'*32
        ai.add_event(self.db,job,3,'completed','new draft','nvidia')
        with TemporaryDirectory() as directory,gateway.GatewayServer(('127.0.0.1',0),gateway.Handler) as server:
            server.db=Path(directory)/'gateway.sqlite3';server.secret=self.engine.secret
            gateway.init_db(server.db)
            with gateway.connect(server.db) as db:
                db.execute('INSERT INTO events VALUES(?,?,?,?,?,?)',(job,3,'completed','retained draft','nvidia',1))
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            try:
                with patch.object(ai,'OUT',f'http://127.0.0.1:{server.server_port}/internal/push'):
                    self.assertEqual(self.engine._dispatch_once(),('delivery_unavailable',True))
                    self.assertEqual(self.db.execute('SELECT acked FROM outbox WHERE job_id=?',(job,)).fetchone(),(0,))
                    with gateway.connect(server.db) as db:
                        self.assertEqual(db.execute('SELECT kind,content,worker,created_at FROM events WHERE job_id=?',(job,)).fetchone(),('completed','retained draft','nvidia',1))
                    # A separately selected identical replay still settles an acknowledgement.
                    self.db.execute('UPDATE outbox SET content=? WHERE job_id=?',('retained draft',job))
                    self.assertEqual(self.engine._dispatch_once(),('idle',False))
                    self.assertEqual(self.db.execute('SELECT acked FROM outbox WHERE job_id=?',(job,)).fetchone(),(1,))
            finally:
                server.shutdown();thread.join(timeout=2)

    def test_ack_does_not_mark_a_changed_local_event_delivered(self):
        self.add('job',1);self.sent=[]
        @contextmanager
        def changed(request,*,timeout):
            with self.receiving(request,timeout=timeout) as response:
                self.db.execute("UPDATE outbox SET content='changed fixture' WHERE job_id='job'")
                yield response
        with patch.object(ai.LOCAL_OPENER,'open',side_effect=changed):
            self.assertEqual(self.engine._dispatch_once(),('delivery_unavailable',True))
        self.assertEqual(self.db.execute("SELECT acked,content FROM outbox WHERE job_id='job'").fetchone(),(0,'changed fixture'))

    def test_http_200_does_not_ack_until_gateway_confirms_storage(self):
        self.add('job', 1)
        cases = (
            ('text/html', b'<h1>proxy error</h1>', None),
            ('application/json', b'', None),
            ('application/json', b'{"ok":', None),
            ('application/json', b'{"ok":false}', None),
            ('application/json', b'{"ok":1}', None),
            ('application/json', b'{"ok":false,"ok":true}', None),
            ('application/json', b'{"ok":true}' + b' ' * ai.MAX_OUTPUT_ACK_BYTES, None),
            ('application/json', b'{"ok":true}', 30),
            ('application/json; charset=utf-8', b'{"ok":true}', None),
        )
        received = []

        class Receiver(ai.http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                received.append(self.rfile.read(int(self.headers['Content-Length'])))
                content_type, body, size = cases[len(received) - 1]
                self.send_response(200)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(body) if size is None else size))
                self.end_headers()
                self.wfile.write(body)

        with ai.http.server.ThreadingHTTPServer(('127.0.0.1', 0), Receiver) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.object(ai, 'OUT', 'http://127.0.0.1:%d/internal/push' % server.server_port):
                    for case in cases[:-1]:
                        with self.subTest(response=case):
                            self.assertEqual(self.engine._dispatch_once(), ('delivery_unavailable', True))
                            self.assertEqual(self.db.execute("SELECT acked FROM outbox WHERE job_id='job'")
                                             .fetchone(), (0,))
                    self.assertEqual(self.engine._dispatch_once(), ('idle', False))
                self.assertEqual(self.db.execute("SELECT acked FROM outbox WHERE job_id='job'")
                                 .fetchone(), (1,))
                self.assertEqual(len(received), len(cases))
                self.assertEqual(received, [received[0]] * len(cases))
            finally:
                server.shutdown()
                thread.join(timeout=2)

    def test_stale_health_does_not_present_last_backlog_as_current(self):
        status = self.engine.output_dispatch_status
        self.assertEqual(status.snapshot(),
                         {'state': 'starting', 'ready': False, 'backlog': None})
        with patch.object(ai.time, 'monotonic', return_value=20):
            status.record('draining', True)
            self.assertEqual(status.snapshot(),
                             {'state': 'draining', 'ready': True, 'backlog': True})
        with patch.object(ai.time, 'monotonic', return_value=55):
            self.assertEqual(status.snapshot(),
                             {'state': 'stale', 'ready': False, 'backlog': None})

    def test_http_inventory_keeps_contract_but_reports_degraded_readiness(self):
        with ai.http.server.ThreadingHTTPServer(('127.0.0.1', 0), ai.Handler) as server:
            server.engine = self.engine
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = 'http://127.0.0.1:%d' % server.server_port
            try:
                with patch.object(ai, 'worker_healthy', return_value=True), \
                     patch.object(ai, 'local_model_ids', return_value=['local-model']):
                    self.engine.output_dispatch_status.record('delivery_unavailable', True)
                    with urlopen(base + '/api/in/health', timeout=2) as response:
                        bad = json.load(response)
                        self.assertEqual(response.status, 200)
                    self.assertEqual(bad['status'], 'degraded')
                    self.assertFalse(bad['ready'])
                    self.assertTrue(bad['output_dispatcher']['backlog'])
                    self.assertTrue(bad['local_only'])
                    self.assertEqual(bad['models']['amd'], ['local-model'])
                    with urlopen(base + '/healthz', timeout=2) as response:
                        live = json.load(response)
                        self.assertEqual(response.status, 200)
                    self.assertEqual(live['status'], 'ok')
                    self.assertFalse(live['ready'])
                    self.engine.output_dispatch_status.record('idle', False)
                    with urlopen(base + '/api/in/health', timeout=2) as response:
                        healthy = json.load(response)
                    self.assertEqual(healthy['status'], 'ok')
                    self.assertTrue(healthy['ready'])
                    self.assertFalse(healthy['output_dispatcher']['backlog'])
                    self.engine.gpu_only = True
                    with patch.object(ai, 'local_model_ids',
                                      side_effect=lambda url: ['local-model'] if url == ai.CPU else []):
                        with urlopen(base + '/api/in/health', timeout=2) as response:
                            cpu_only = json.load(response)
                    self.assertFalse(cpu_only['ready'])
                    self.assertEqual(cpu_only['models']['cpu'], ['local-model'])
            finally:
                server.shutdown()
                thread.join(timeout=2)


if __name__ == '__main__':
    unittest.main()
