"""Interactive sampling profile: local operator, not request-controlled."""
import http.server
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'gentoo'))
import input_server as ai


class SamplingTests(unittest.TestCase):
    def test_default_wire_parameters(self):
        self.assertEqual(ai.DEFAULT_SAMPLING.parameters(), {'temperature': 0.55})

    def test_bad_values_are_rejected(self):
        for opts in ({'temperature': True}, {'temperature': float('nan')},
                     {'temperature': 10**400}, {'temperature': -0.1},
                     {'top_p': 0}, {'top_p': float('inf')},
                     {'min_p': '0.2'}, {'top_k': 201}, {'top_k': True},
                     {'seed': -1}, {'seed': 2**31}, {'seed': False}):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                ai.SamplingProfile(**opts)

    def test_profile_is_immutable(self):
        profile = ai.SamplingProfile(seed=42)
        with self.assertRaises(AttributeError):
            profile.seed = 0
        copy = profile.parameters()
        copy['seed'] = 0
        self.assertEqual(profile.seed, 42)

    def test_real_loopback_completion_request(self):
        seen = []
        class EngineHandler(http.server.BaseHTTPRequestHandler):
            def reply(self, payload):
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def do_GET(self):
                self.reply({'data':[{'id':ai.DEFAULT_MODEL}]})
            def do_POST(self):
                seen.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                self.reply({'choices':[{'message':{'content':'synthetic'}}]})
            def log_message(self, *args):
                pass
        server = http.server.HTTPServer(('127.0.0.1',0), EngineHandler)
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(thread.join,3)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}'
        messages = [{'role':'user','content':'synthetic'}]
        self.assertEqual(ai.chat(url,messages),'synthetic')
        profile = ai.SamplingProfile(0.3,40,0.95,0.02,42)
        self.assertEqual(ai.chat(url,messages,sampling_profile=profile,max_tokens=128),'synthetic')
        self.assertEqual(seen[0],{'model':ai.DEFAULT_MODEL,'messages':messages,
                                  'temperature':0.55,'stream':False})
        self.assertEqual(seen[1],{**seen[0],**profile.parameters(),'max_tokens':128})

    def test_job_submission_does_not_override_local_profile(self):
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'queue.sqlite'
            secret=Path(td)/'secret'
            secret.write_text('x'*32)
            ai.init_db(db)
            profile=ai.SamplingProfile(0.3,seed=42)
            engine=ai.Engine(db,secret,sampling_profile=profile)
            server=ai.http.server.ThreadingHTTPServer(('127.0.0.1',0),ai.Handler)
            server.engine=engine
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                request=Request(f'http://127.0.0.1:{server.server_port}/api/in/jobs',
                    data=json.dumps({'messages':[{'role':'user','content':'synthetic'}],
                                   'target':'auto','temperature':1.9,'sampling_profile':{'seed':99}
                                   }).encode(),headers={'Content-Type':'application/json'},method='POST')
                with urlopen(request,timeout=3) as reply:
                    self.assertEqual(reply.status,202)
                    job=json.load(reply)['job_id']
                with patch.object(ai,'choose_worker',side_effect=[('amd',ai.AMD),('nvidia',ai.NVIDIA)]), \
                     patch.object(ai,'worker_context_size',side_effect=[2048,1024]), \
                     patch.object(ai,'worker_prompt_tokens',return_value=128), \
                     patch.object(ai,'chat',side_effect=[TimeoutError(),'synthetic']) as chat:
                    self.assertTrue(engine.run_one())
                    self.assertEqual([c.kwargs['sampling_profile'] for c in chat.call_args_list],
                                     [profile,profile])
                    self.assertEqual([c.kwargs["max_tokens"] for c in chat.call_args_list],
                                     [1888, 864])
                with ai.db_connect(db) as con:
                    self.assertEqual(con.execute('SELECT state FROM jobs WHERE id=?',(job,)).fetchone()[0],
                                     'completed')
            finally:
                server.shutdown()
                server.server_close()
                thread.join(3)

    def test_invalid_cli_config_fails_before_db(self):
        with patch.object(sys,'argv',['input_server.py','--sampling-temperature','nan']), \
             patch.object(ai,'init_db') as initialize, self.assertRaises(SystemExit) as error:
            ai.main()
        self.assertEqual(error.exception.code,2)
        initialize.assert_not_called()
