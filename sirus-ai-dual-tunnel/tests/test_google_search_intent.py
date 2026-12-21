import sys,tempfile,unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'gentoo'))
import live_web_search as web
import local_google_index as idx

class IntentTests(unittest.TestCase):
    def test_query_specific_product_intent(self):
        for q in ('how to program C++','how to program a book catalog','how to implement a buy button','how to program C++ not books','what is Amazon'):
            self.assertFalse(web.product_intent(q),q)
        for q in ('how to program C++ books','best C++ programming books','find books on C++','where to buy a GPU','compare graphics cards'):
            self.assertTrue(web.product_intent(q),q)

    def test_actual_index_filters_amazon_and_book_listings_before_limit(self):
        rows=[
            {'url':'https://faculty.example.edu/book','title':'C++ Programming 10th Edition','snippet':'How to program C++ textbook'},
            {'url':'https://www.amazon.com/dp/example','title':'C++ Programming Books','snippet':'How to program C++ textbooks'},
            {'url':'https://www.amazon.co.uk/dp/example','title':'C++ Programming','snippet':'How to program C++'},
            {'url':'https://www.w3schools.com/cpp/','title':'C++ Programming Tutorial','snippet':'How to program C++ online'},
            {'url':'https://learn.microsoft.com/cpp','title':'C++ reference','snippet':'Learn how to program C++'}]
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'idx.sqlite'
            idx.import_rows(path,rows)
            got=idx.search('how to program C++',path,1)
            self.assertIn(got[0]['url'],{r['url'] for r in rows[-2:]})
            allinfo=idx.search('how to program C++',path,25)
            self.assertEqual({r['url'] for r in allinfo},{r['url'] for r in rows[-2:]})
            books=idx.search('how to program C++ books',path,25)
            self.assertTrue(web.amazon_retail(books[0]['url']))
            self.assertIn(rows[0]['url'],{r['url'] for r in books})

    def test_ungrounded_links_removed_and_verified_links_stay(self):
        good='https://www.w3schools.com/cpp/'
        answer='[Tutorial]('+good+') [Book](https://www.amazon.com/dp/FAKE) https://example.com/other. '+good
        fixed=web.ground_explicit_search_answer(answer,[{'url':good}])
        self.assertNotIn('amazon.com',fixed)
        self.assertNotIn('example.com',fixed)
        self.assertEqual(fixed.count(good),2)
        self.assertIn('[unverified link omitted]',fixed)

    def test_live_provider_filters_before_limit(self):
        def hit(url,title):
            return {'url':url,'title':title,'content':'Learn to program C++','engine':'google','engines':['google']}
        payload={'results':[hit('https://amazon.com/a','Books'),hit('https://amazon.de/a','C++'),hit('https://example.edu/a','C++ 10th Edition'),hit('https://w3schools.com/cpp/','C++ tutorial')]}
        self.assertEqual([r['url'] for r in web.normalise(payload,'how to program C++')],['https://w3schools.com/cpp/'])

if __name__=='__main__':unittest.main()
