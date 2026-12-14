"""Test active-model reasoning effort using a disposable HTTP server."""
import http.server
import json
from pathlib import Path
import sys
import threading
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'gentoo'))
import input_server as ai


class ReasoningCapabilityTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.props = {'model_alias':ai.DEFAULT_MODEL,'chat_template_caps':{
            'supports_reasoning_effort':True,'reasoning_effort_levels':['low','high']}}
        suite = self
        class Fixture(http.server.BaseHTTPRequestHandler):
            def reply(self, payload):
                body = payload if isinstance(payload,bytes) else json.dumps(payload).encode()
                self.send_response(200)
                self.send_header('Content-Length',str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def do_GET(self):
                suite.calls.append((self.path,None))
                if self.path=='/v1/models':
                    self.reply({'data':[{'id':ai.DEFAULT_MODEL}]})
                elif self.path=='/props':
                    self.reply(suite.props)
                else:
                    self.send_error(404)
            def do_POST(self):
                payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                suite.calls.append((self.path,payload))
                self.reply({'choices':[{'message':{'content':'synthetic'}}]})
            def log_message(self,*args):
                pass
        server = http.server.HTTPServer(('127.0.0.1',0),Fixture)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(thread.join,3)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url=f'http://127.0.0.1:{server.server_port}'
        self.messages=[{'role':'user','content':'synthetic'}]

    def chat(self, effort=None):
        return ai.chat(self.url,self.messages,timeout=5,
                       sampling_profile=ai.SamplingProfile(reasoning_effort=effort))

    def test_default_has_no_capability_request(self):
        self.assertEqual(self.chat(),'synthetic')
        self.assertEqual([path for path,_ in self.calls],['/v1/models','/v1/chat/completions'])
        self.assertNotIn('reasoning_effort',self.calls[-1][1])

    def test_advertised_level_reaches_selected_model(self):
        self.assertEqual(self.chat('high'),'synthetic')
        self.assertEqual([path for path,_ in self.calls],['/v1/models','/props','/v1/chat/completions'])
        self.assertEqual(self.calls[-1][1]['reasoning_effort'],'high')

    def test_unsupported_or_wrong_model_denied_before_completion(self):
        for props in ({'model_alias':'other','chat_template_caps':self.props['chat_template_caps']},
                      {'model_alias':ai.DEFAULT_MODEL,'chat_template_caps':{'supports_reasoning_effort':False}},
                      {'model_alias':ai.DEFAULT_MODEL,'chat_template_caps':{'supports_reasoning_effort':True,'reasoning_effort_levels':['low']}},
                      {'model_alias':ai.DEFAULT_MODEL,'chat_template_caps':{'supports_reasoning_effort':True,'reasoning_effort_levels':['high',42]}}):
            with self.subTest(props=props):
                self.props=props
                self.calls.clear()
                with self.assertRaises(ValueError):
                    self.chat('high')
                self.assertEqual([path for path,_ in self.calls],['/v1/models','/props'])

    def test_capability_removal_rechecked_on_next_job(self):
        self.assertEqual(self.chat('high'),'synthetic')
        self.props['chat_template_caps']['reasoning_effort_levels']=['low']
        self.calls.clear()
        with self.assertRaises(ValueError):
            self.chat('high')
        self.assertEqual([path for path,_ in self.calls],['/v1/models','/props'])

    def test_invalid_or_oversized_properties_denied(self):
        for props in (b'{',b'x'*(ai.MAX_PROPS_BYTES+1)):
            with self.subTest(size=len(props)):
                self.props=props
                self.calls.clear()
                with self.assertRaises(ValueError):
                    self.chat('high')
                self.assertEqual([path for path,_ in self.calls],['/v1/models','/props'])

    def test_invalid_effort_values_rejected_locally(self):
        for effort in ('','HIGH','high modified',False):
            with self.subTest(effort=effort), self.assertRaises(ValueError):
                ai.SamplingProfile(reasoning_effort=effort)
        self.assertEqual(self.calls,[])

if __name__=='__main__':
    unittest.main()
