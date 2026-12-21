import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'gentoo'))
import local_google_index as idx
import live_web_search as web


def card(url,title,snippet,extra=''):
    return f'<div class="MjjYud"><a href="{url}"><h3>{title}</h3></a>{extra}<div class="VwiC3b">{snippet}</div></div>'


class GoogleIndexTests(unittest.TestCase):
    def test_only_recognized_organic_cards(self):
        good=card('https://course.example.edu/cpp','Programming C++','Learn how to program C++')
        ad1=card('https://ads.example.com','Sponsored company','Program C++','<span>Sponsored</span>')
        ad2=card('https://www.googleadservices.com/pagead/aclk?x=foo','Ad link','Program C++')
        ad3='<div data-text-ad="1">'+card('https://ads2.example.com','Another company','Program C++')+'</div>'
        unrelated=card('https://outside.example.com','Outside search','Program C++')
        results=idx.parse_snapshot(unrelated+'<div id="rso">'+ad1+ad2+ad3+good+'</div>')
        self.assertEqual([r['url'] for r in results],['https://course.example.edu/cpp'])
        with self.assertRaises(ValueError):
            idx.parse_snapshot('<div id="rso">'+ad1+ad2+ad3+'</div>')

    def test_google_redirect_is_decoded_not_fetched(self):
        p='<div id="rso">'+card('/url?q=https%3A%2F%2Fwww.w3schools.com%2Fcpp%2F','C++ tutorial','How to program C++')+'</div>'
        self.assertEqual(idx.parse_snapshot(p)[0]['url'],'https://www.w3schools.com/cpp/')

    def test_snapshot_preview_and_real_index_ranks_edu(self):
        with tempfile.TemporaryDirectory() as d:
            db=Path(d)/'search.sqlite3'
            hits=[
                {'url':'https://www.w3schools.com/cpp/','title':'C++ programming','snippet':'Program C++ and programming using examples'},
                {'url':'https://school.example.edu/cs','title':'Program C++','snippet':'University course program C++'},
                {'url':'https://example.com/.edu','title':'Program C++','snippet':'Commercial C++ program'},
                {'url':'https://unrelated.example.edu/course','title':'Astronomy','snippet':'NASA course'},
                {'url':'https://other.example.edu/csharp','title':'Program C#','snippet':'Program C#'}]
            self.assertEqual(idx.import_rows(db,hits),5)
            self.assertEqual(idx.import_rows(db,hits[:1]),5)
            rows=idx.search('how to program C++',db)
            self.assertEqual([x['url'] for x in rows],
                ['https://school.example.edu/cs','https://www.w3schools.com/cpp/','https://example.com/.edu'])
            self.assertEqual(idx.search('unknown topic',db),[])
            self.assertTrue(all('imported_day' in row for row in rows))
            self.assertEqual(idx.rank_tier('https://education.edu.example.com/x'),2)
            self.assertEqual(idx.rank_tier('https://bootcamp.coloradostate.edu/cpp'),0)
            self.assertEqual(idx.rank_tier('https://faculty.ksu.edu.sa/course'),0)
            for domain in ('microsoft.com','developers.google.com','codecademy.com','w3schools.com'):
                self.assertEqual(idx.rank_tier('https://'+domain+'/cpp'),1)

    def test_manual_json_requires_organic_assertion(self):
        row={'title':'Public data','snippet':'Verified public placement','url':'https://example.edu/a','organic':True}
        doc={'source':'operator-reviewed-google-snapshot','results':[row]}
        self.assertEqual(len(idx.reviewed_json(json.dumps(doc))),1)
        row['organic']=False
        with self.assertRaises(ValueError):idx.reviewed_json(json.dumps(doc))

    def test_local_mode_never_calls_network_and_labels_sources(self):
        hits=[{'title':'Public data','snippet':'Imported source','url':'https://example.edu/a','imported_day':'2026-12-21'}]
        with mock.patch.object(web,'local_enabled',return_value=True), mock.patch.object(web,'enabled',return_value=False), mock.patch.object(idx,'search',return_value=hits), mock.patch.object(web._OPENER,'open') as request:
            self.assertEqual(web.search('public data',':memory:'),hits)
            self.assertIn('not live search',web.source_manifest(hits))
            self.assertIn('2026-12-21',web.prompt('public data',hits)[1]['content'])
            request.assert_not_called()
        with mock.patch.object(web,'local_enabled',return_value=True),mock.patch.object(web,'enabled',return_value=True):
            with self.assertRaisesRegex(RuntimeError,'cannot both'):web.search('public data',':memory:')


if __name__=='__main__':
    unittest.main()
