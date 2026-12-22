#!/usr/bin/env python3
"""Local regression checks for output-gateway resource budgets."""
from contextlib import closing, nullcontext
import http.server
import io
import json
from pathlib import Path
import sqlite3
from threading import Thread
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ubuntu'))
import gateway


class OutputLimitsTests(unittest.TestCase):
    job = 'a' * 32

    def make_server(self):
        server = gateway.GatewayServer(
            ('127.0.0.1', 0), gateway.Handler, max_connections=2,
            max_event_streams=1, bind_and_activate=False)
        self.addCleanup(server.server_close)
        return server

    def make_handler(self, server):
        handler = object.__new__(gateway.Handler)
        handler.server = server
        handler.wfile = io.BytesIO()
        handler.headers_out = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler.json = Mock()
        return handler

    def test_health_http_roundtrip_with_gateway_server(self):
        with gateway.GatewayServer(('127.0.0.1', 0), gateway.Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with urlopen(f'http://127.0.0.1:{server.server_port}/healthz',
                             timeout=2) as response:
                    self.assertEqual(response.status, 200)
                    self.assertIn(b'output-gateway', response.read())
            finally:
                server.shutdown()
                thread.join(timeout=2)

    def test_mac_output_ack_and_readback_preserve_existing_boundaries(self):
        with TemporaryDirectory() as directory, gateway.GatewayServer(
                ('127.0.0.1', 0), gateway.Handler) as server:
            server.db = Path(directory) / 'events.sqlite3'
            server.secret = 'synthetic-gateway-test'
            gateway.init_db(server.db)
            base = f'http://127.0.0.1:{server.server_port}'
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()

            def push(seq, kind, worker, content='', token=server.secret, job=self.job):
                body = dict(job_id=job, seq=seq, type=kind, worker=worker, content=content)
                request = Request(base + '/internal/push', json.dumps(body).encode(),
                                  headers={'Content-Type':'application/json',
                                           'X-Sirus-AI-Token':token})
                with urlopen(request, timeout=2) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(json.load(response), {'ok': True})

            try:
                with self.assertRaises(HTTPError) as denied:
                    push(2, 'started', 'mac', token='')
                self.assertEqual(denied.exception.code, 403)
                with self.assertRaises(HTTPError) as unknown:
                    push(2, 'started', 'unknown')
                self.assertEqual(unknown.exception.code, 400)
                push(1, 'queued', '')
                push(2, 'started', 'mac')
                push(3, 'completed', 'mac', 'Synthetic reply')
                push(3, 'completed', 'mac', 'Synthetic reply')
                for kind, worker, content in (('completed','mac','Different reply'),
                                               ('completed','nvidia','Synthetic reply'),
                                               ('error','mac','Synthetic reply')):
                    with self.assertRaises(HTTPError) as conflict:
                        push(3, kind, worker, content)
                    self.assertEqual(conflict.exception.code,409)
                    self.assertNotIn(b'Synthetic reply',conflict.exception.read())
                with urlopen(base + '/api/out/snapshot/' + self.job + '?after=1',
                             timeout=2) as response:
                    events = json.load(response)['events']
                self.assertEqual([(e['seq'], e['type'], e['worker'], e['content'])
                                  for e in events],
                                 [(2, 'started', 'mac', ''),
                                  (3, 'completed', 'mac', 'Synthetic reply')])
                win_job = 'b' * 32
                with self.assertRaises(HTTPError) as denied:
                    push(2, 'started', 'windows', token='', job=win_job)
                self.assertEqual(denied.exception.code, 403)
                push(2, 'started', 'windows', job=win_job)
                push(3, 'completed', 'windows', 'Windows fixture', job=win_job)
                with urlopen(base + '/api/out/snapshot/' + win_job + '?after=1',
                             timeout=2) as response:
                    rows = json.load(response)['events']
                self.assertEqual([(r['worker'], r['type']) for r in rows],
                                 [('windows', 'started'), ('windows', 'completed')])
            finally:
                server.shutdown()
                thread.join(timeout=2)

    def test_connection_budget_admits_then_recovers(self):
        server = self.make_server()
        address = ('127.0.0.1', 12345)
        first, second, excess = object(), object(), object()
        with patch.object(http.server.ThreadingHTTPServer, 'process_request') as start, \
             patch.object(http.server.ThreadingHTTPServer, 'process_request_thread'), \
             patch.object(server, 'shutdown_request') as close:
            server.process_request(first, address)
            server.process_request(second, address)
            server.process_request(excess, address)
            self.assertEqual(start.call_count, 2)
            close.assert_called_once_with(excess)
            server.process_request_thread(first, address)
            server.process_request(excess, address)
            self.assertEqual(start.call_count, 3)
            server.process_request_thread(second, address)
            server.process_request_thread(excess, address)

    def test_handler_start_failure_does_not_leak_a_slot(self):
        server = self.make_server()
        with patch.object(http.server.ThreadingHTTPServer, 'process_request',
                          side_effect=RuntimeError('test start failure')):
            with self.assertRaises(RuntimeError):
                server.process_request(object(), ('127.0.0.1', 12345))
        self.assertTrue(server.connection_slots.acquire(blocking=False))
        self.assertTrue(server.connection_slots.acquire(blocking=False))
        server.connection_slots.release()
        server.connection_slots.release()

    def test_stream_cap_leaves_short_requests_and_releases_on_failure(self):
        server = self.make_server()
        handler = self.make_handler(server)
        handler.events = Mock(side_effect=OSError('test stream failure'))
        handler.path = '/api/out/events/' + self.job
        self.assertTrue(server.event_slots.acquire(blocking=False))
        handler.do_GET()
        handler.events.assert_not_called()
        self.assertEqual(handler.json.call_args.args[0], 503)
        handler.path = '/healthz'
        handler.do_GET()
        self.assertEqual(handler.json.call_args.args[0], 200)
        server.event_slots.release()
        handler.path = '/api/out/events/' + self.job
        with self.assertRaises(OSError):
            handler.do_GET()
        self.assertTrue(server.event_slots.acquire(blocking=False))
        server.event_slots.release()

    def test_multi_batch_stream_keeps_sequence_and_honors_resume_cursor(self):
        handler = self.make_handler(SimpleNamespace(db='test'))
        end = gateway.EVENT_BATCH_SIZE * 2 + 5
        after = 3
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE events (job_id, seq, kind, content, worker)')
            db.executemany('INSERT INTO events VALUES (?,?,?,?,?)', [
                (self.job, seq, 'completed' if seq == end else 'chunk', str(seq), 'cpu')
                for seq in range(1, end + 1)])
            query = Mock(wraps=db)
            with patch.object(gateway, 'connect', return_value=nullcontext(query)), \
                 patch.object(gateway.time, 'sleep') as sleep:
                handler.events(self.job, after)
            expected = list(range(after + 1, end + 1))
            ids = [int(line[4:]) for line in handler.wfile.getvalue().splitlines()
                   if line.startswith(b'id: ')]
            self.assertEqual(ids, expected)
            self.assertEqual(query.execute.call_count, 3)
            self.assertEqual([c.args[1] for c in query.execute.call_args_list], [
                (self.job, after + n * gateway.EVENT_BATCH_SIZE, gateway.EVENT_BATCH_SIZE)
                for n in range(3)])
            sleep.assert_not_called()
            handler.send_header.assert_any_call('Connection', 'close')

    def test_stream_deadline_applies_inside_a_batch(self):
        handler = self.make_handler(SimpleNamespace(db='test'))
        db = Mock()
        db.execute.return_value.fetchall.return_value = [
            (1, 'chunk', 'first', 'cpu'), (2, 'chunk', 'second', 'cpu')]
        with patch.object(gateway, 'connect', return_value=nullcontext(db)), \
             patch.object(gateway.time, 'monotonic',
                          side_effect=[0, 0, 1, gateway.EVENT_STREAM_SECONDS]):
            handler.events(self.job, 0)
        output = handler.wfile.getvalue()
        self.assertIn(b'id: 1\n', output)
        self.assertNotIn(b'id: 2\n', output)


if __name__ == '__main__':
    unittest.main()
