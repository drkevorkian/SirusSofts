import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'gentoo'))
import live_web_search as web
import input_server as ai


def hit(engine='google', url='https://example.com/test'):
    return {'title': 'Public source', 'content': 'Unreviewed evidence', 'url': url,
            'engine': engine, 'engines': [engine]}


class GoogleSearchTests(unittest.TestCase):
    def test_explicit_only_and_no_engine_override(self):
        prior = {'role': 'user', 'content': 'google: secret prior message'}
        latest = {'role': 'user', 'content': 'ordinary conversation'}
        self.assertIsNone(web.explicit_query([prior, latest]))
        self.assertEqual(web.explicit_query([prior, {'role': 'user', 'content': 'Search Google for public space research'}]), 'public space research')
        for q in ('google: !yahoo weather', 'google: !!other weather', 'google: :en weather', 'google: x\nmore'):
            with self.assertRaises(ValueError):
                web.explicit_query([{'role': 'user', 'content': q}])

    def test_only_google_and_unavailable_fail_closed(self):
        for payload in ({'results': [hit(), hit('yahoo')]},
                        {'results': [hit()], 'unresponsive_engines': [['google', 'timeout']]},
                        {'redirect_url': 'https://yahoo.com/', 'results': []}):
            with self.assertRaises(RuntimeError):
                web.normalise(payload)
        self.assertEqual(web.normalise({'results': [hit(url='http://example.com'), hit(url='https://127.0.0.1/x'), hit(), hit()]}),
                         [{'title': 'Public source', 'snippet': 'Unreviewed evidence', 'url': 'https://example.com/test'}])

    def test_request_fixed_google_no_history_and_persistent_quota(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(web, 'enabled', return_value=True), mock.patch.object(web, 'DAILY_LIMIT', 2):
            db = str(Path(tmp) / 'queue.sqlite')
            with mock.patch.object(web._OPENER, 'open') as open_:
                open_.return_value.__enter__.return_value.read.return_value = json.dumps({'results': [hit()]}).encode()
                self.assertEqual(len(web.search('public question', db)), 1)
                req = open_.call_args.args[0]
                self.assertEqual(req.full_url, web.ENDPOINT)
                self.assertEqual(parse_qs(req.data.decode())['engines'], ['google'])
                self.assertEqual(parse_qs(req.data.decode())['q'], ['public question'])
                web.search('another public topic', db)
                with self.assertRaisesRegex(RuntimeError, 'daily limit'):
                    web.search('third topic', db)
                self.assertEqual(open_.call_count, 2)
            with sqlite3.connect(db) as con:
                self.assertEqual(con.execute('SELECT count FROM google_search_quota').fetchone(), (2,))

    def test_disabled_no_provider_or_quota(self):
        with mock.patch.object(web, 'enabled', return_value=False), mock.patch.object(web, 'reserve_query') as reserve:
            with self.assertRaisesRegex(RuntimeError, 'disabled'):
                web.search('public question', ':memory:')
            reserve.assert_not_called()

    def test_queue_explicit_query_reaches_local_llm_and_manifest(self):
        with tempfile.TemporaryDirectory() as d:
            db = str(Path(d)/'input.sqlite3')
            ai.init_db(db)
            eng = ai.Engine.__new__(ai.Engine)
            eng.db = db
            eng.knowledge = mock.Mock()
            eng.gpu_percent = 100
            eng.gpu_only = True
            eng.interactive_amd2 = False
            question = {'role': 'user', 'content': 'Google: public solar research'}
            job = eng.enqueue([{'role': 'user', 'content': 'Private history'}, question], 'amd',
                              use_manuals=True, manual_query='private manual excerpt')
            sources = web.normalise({'results': [hit()]})
            with mock.patch.object(web, 'search', return_value=sources) as query, \
                 mock.patch.object(ai, 'choose_worker', return_value=('amd', ai.AMD)), \
                 mock.patch.object(ai, 'worker_context_size', return_value=2048), \
                 mock.patch.object(ai, 'worker_prompt_tokens', return_value=600), \
                 mock.patch.object(ai, 'chat', return_value='Evidence [W1]. [Book](https://www.amazon.com/dp/fake)') as chat, \
                 mock.patch.object(ai, 'augment_manuals') as manuals:
                self.assertTrue(eng.run_one())
            query.assert_called_once_with('public solar research', db)
            manuals.assert_not_called()
            eng.knowledge.augment_messages.assert_not_called()
            prompt = chat.call_args.args[1]
            self.assertIn('unreviewed', prompt[0]['content'])
            self.assertIn('Unreviewed evidence', prompt[-1]['content'])
            self.assertNotIn('Private history', str(prompt))
            with sqlite3.connect(db) as con:
                self.assertEqual(con.execute('SELECT state FROM jobs WHERE id=?', (job,)).fetchone(), ('completed',))
                answer = con.execute("SELECT content FROM outbox WHERE job_id=? AND type='completed'", (job,)).fetchone()[0]
                self.assertIn('https://example.com/test', answer)
                self.assertIn('pages not fetched', answer)
                self.assertNotIn('amazon.com',answer)
                self.assertIn('[unverified link omitted]',answer)


if __name__ == '__main__':
    unittest.main()
