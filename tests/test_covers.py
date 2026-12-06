import io
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from bs4 import BeautifulSoup
from PIL import Image
import requests

import cli
import cover_picker
import json
import shutil
import subprocess
import run_presets
from covers import CoverStore, image_candidates, page_cover_candidates


def cover_bytes():
    data = io.BytesIO()
    Image.new('RGB', (100, 150), 'blue').save(data, 'PNG')
    return data.getvalue()


class DiscoveryTests(unittest.TestCase):
    def test_lazy_responsive_relative_and_placeholder_sources(self):
        soup = BeautifulSoup('''<img src="/loading.gif" data-lazy-src="/cover.jpg"
            data-srcset="//cdn.example/large.jpg 800w, /small.jpg 200w">
            <img src="data:image/gif;base64,AAAA"><img src="/cover.jpg">''', 'html.parser')
        self.assertEqual(image_candidates(soup, 'https://example.org/post/'), [
            'https://example.org/cover.jpg', 'https://cdn.example/large.jpg',
            'https://example.org/small.jpg'])

    def test_search_titles_and_featured_image(self):
        soup = BeautifulSoup('''<article><img src="/avatar.jpg">
            <h2 class="entry-title"><a href="/comic/">A &amp; B</a></h2>
            <div class="post-image"><img data-original="/cover.jpg"></div>
            </article>''', 'html.parser')
        self.assertEqual(cli.parse_articles(soup, 'https://example.org/'), [
            ('A & B', 'https://example.org/comic/', 'https://example.org/cover.jpg')])

    def test_page_metadata_and_content_ignore_navigation(self):
        soup = BeautifulSoup('''<img src="/logo.png">
            <meta property="og:image" content="//cdn.example/cover.jpg">
            <article><div class="entry-content"><img src="/alternative.jpg"></div></article>''',
            'html.parser')
        self.assertEqual(page_cover_candidates(soup, 'https://example.org/comic/'), [
            'https://cdn.example/cover.jpg', 'https://example.org/alternative.jpg'])

    def test_gallery_escapes_titles_and_uses_local_covers(self):
        html = cover_picker.generate_gallery_html([('<bad "title">', 'https://example.org/comic/', None)],
            ['<query>'], {'https://example.org/comic': '<query>'}, {}, set(), [])
        self.assertIn('src="/covers/1"', html)
        self.assertIn('alt="&lt;bad &quot;title&quot;&gt;"', html)
        self.assertIn('&lt;query&gt;', html)
        self.assertIn('Retry cover', html)
        self.assertNotIn('<bad "title">', html)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = CoverStore(self.temp.name)
        self.page = 'https://example.org/comic/'
        self.thumb = 'https://cdn.example/thumbnail.jpg'

    def test_cache_survives_new_store_and_offline_fetch(self):
        with patch.object(self.store, '_get', return_value=(cover_bytes(), self.thumb)) as fetch:
            first = self.store.get(self.page, self.thumb)
            fetch.assert_called_once_with(self.thumb, self.page, self.store.MAX_BYTES)
        store = CoverStore(self.temp.name)
        with patch.object(store, '_get', side_effect=AssertionError('No network needed')):
            self.assertEqual(store.get(self.page), first)

    def test_html_200_instead_of_image_falls_back_to_comic_page(self):
        html = b'<meta property="og:image" content="/real.png">'
        with patch.object(self.store, '_get', side_effect=[
            (b'<html>Access denied</html>', self.thumb), (html, self.page),
            (cover_bytes(), self.page + 'real.png')]) as fetch:
            data = self.store.get(self.page, self.thumb)
        self.assertIsNotNone(data)
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(fetch.call_args.args[0], 'https://example.org/real.png')

    def test_missing_thumbnail_resolves_from_page(self):
        with patch.object(self.store, '_get', side_effect=[
            (b'<article><img data-src="/cover.png"></article>', self.page),
            (cover_bytes(), 'https://example.org/cover.png')]):
            self.assertIsNotNone(self.store.get(self.page))

    def test_failure_is_not_cached_and_later_retry_recovers(self):
        with patch.object(self.store, '_get', side_effect=requests.ConnectionError()):
            self.assertIsNone(self.store.get(self.page, self.thumb))
        self.assertEqual(list(Path(self.temp.name).iterdir()), [])
        with patch.object(self.store, '_get', return_value=(cover_bytes(), self.thumb)):
            self.assertIsNotNone(self.store.get(self.page, self.thumb))

    def test_corrupt_cache_is_replaced(self):
        with patch.object(self.store, '_get', return_value=(cover_bytes(), self.thumb)):
            self.store.get(self.page, self.thumb)
        path = next(Path(self.temp.name).glob('*.jpg'))
        path.write_bytes(b'corrupt')
        with patch.object(self.store, '_get', return_value=(cover_bytes(), self.thumb)) as fetch:
            data = self.store.get(self.page, self.thumb)
        fetch.assert_called_once()
        self.assertEqual(path.read_bytes(), data)

    def test_cache_write_failure_still_returns_cover(self):
        path = Path(self.temp.name) / 'a-file'
        path.write_text('not a directory')
        store = CoverStore(path)
        with patch.object(store, '_get', return_value=(cover_bytes(), self.thumb)):
            self.assertIsNotNone(store.get(self.page, self.thumb))

    def test_concurrent_requests_fetch_same_cover_once(self):
        with patch.object(self.store, '_get', return_value=(cover_bytes(), self.thumb)) as fetch:
            with cli.concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
                results = list(executor.map(lambda _: self.store.get(self.page, self.thumb), range(5)))
        fetch.assert_called_once()
        self.assertTrue(all(results))

    def test_small_placeholder_is_rejected(self):
        data = io.BytesIO()
        Image.new('RGB', (1, 1)).save(data, 'PNG')
        with self.assertRaises(ValueError):
            self.store._image(data.getvalue())


class HTTPTests(unittest.TestCase):
    def test_gallery_handler_without_socket(self):
        handler = cover_picker.GalleryHandler.__new__(cover_picker.GalleryHandler)
        handler.request_version = 'HTTP/1.1'
        handler.requestline = 'GET /covers/1 HTTP/1.1'
        handler.command = 'GET'
        handler.server = SimpleNamespace(results=[('Comic', 'https://example.org/comic/', None)],
                                         cover_store=unittest.mock.Mock())
        for result, status, cache in ((b'image', b'200 OK', b'no-store'),
                                     (None, b'503 Service Unavailable', b'no-store')):
            handler.path = '/covers/1?retry=123'
            handler.wfile = io.BytesIO()
            handler.server.cover_store.get.return_value = result
            handler.do_GET()
            headers, body = handler.wfile.getvalue().split(b'\r\n\r\n', 1)
            self.assertIn(status, headers)
            self.assertIn(cache, headers)
            self.assertEqual(body, result or b'Cover unavailable. Please retry.')
        handler.path = '/covers/0'
        handler.wfile = io.BytesIO()
        handler.do_GET()
        self.assertIn(b'404 Unknown comic', handler.wfile.getvalue())

    def test_streamed_fetch_sends_referrer_and_limits_response_size(self):
        store = CoverStore('/unused')
        response = unittest.mock.MagicMock()
        response.__enter__.return_value = response
        response.url = 'https://cdn.example/cover.jpg'
        response.iter_content.return_value = iter([b'ab', b'cd'])
        session = unittest.mock.Mock()
        session.get.return_value = response
        with patch.object(store, '_session', return_value=session):
            data, url = store._get(response.url, 'https://example.org/comic/', 4)
            self.assertEqual(data, b'abcd')
            session.get.assert_called_once_with(url, headers={'Referer': 'https://example.org/comic/'},
                                                timeout=(5, 10), stream=True)
            response.iter_content.return_value = iter([b'abcde'])
            with self.assertRaises(ValueError):
                store._get(url, 'https://example.org/comic/', 4)

    def test_actual_http_retry_referrer_and_gallery_route(self):
        attempts = []
        data = cover_bytes()

        class Upstream(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                attempts.append(self.headers.get('Referer'))
                self.send_response(503 if len(attempts) == 1 else 200)
                self.end_headers()
                self.wfile.write(b'temporary error' if len(attempts) == 1 else data)

        try:
            upstream = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
        except PermissionError:
            self.skipTest('This environment does not permit local server sockets')
        self.addCleanup(upstream.server_close)
        self.addCleanup(upstream.shutdown)
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        url = f'http://127.0.0.1:{upstream.server_port}/cover.png'
        page = f'http://127.0.0.1:{upstream.server_port}/comic/'
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(cover_picker, 'CoverStore', return_value=CoverStore(directory)):
                gallery = cover_picker.GalleryServer([('Comic', page, url)], ['test'], {}, '')
                threading.Thread(target=gallery.serve_forever, daemon=True).start()
                port = gallery.server_port
            try:
                response = requests.get(f'http://127.0.0.1:{port}/covers/1?retry=1', timeout=10)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers['Content-Type'], 'image/jpeg')
                Image.open(io.BytesIO(response.content)).verify()
                self.assertEqual(attempts, [page, page])
                self.assertEqual(requests.get(f'http://127.0.0.1:{port}/covers/0').status_code, 404)
                with patch.object(gallery.cover_store, 'get', return_value=None):
                    response = requests.get(f'http://127.0.0.1:{port}/covers/1?retry=2')
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.headers['Cache-Control'], 'no-store')
            finally:
                gallery.shutdown()
                gallery.server_close()


    @unittest.skipUnless(shutil.which('node'), 'Node is required for the gallery interaction test')
    def test_gallery_interactions(self):
        results = [
            ('Batman #1 (2016)', 'https://example.org/one/', None),
            ('Batman #10 (2016)', 'https://example.org/ten/', None),
            ('Batman #2 (2016)', 'https://example.org/two/', None),
            ('Batman #1 (2024)', 'https://example.org/relaunch/', None),
            ('Batman #3', 'https://example.org/undated/', None),
            ('Batman #1–6 (2016–2017)', 'https://example.org/bundle/', None),
            ('Superman #1 (2016)', 'https://example.org/superman/', None),
        ]
        origins = {cli.listing_key(url): 'Batman' for _, url, _ in results}
        html = cover_picker.generate_gallery_html(results, ['Batman'], origins, {}, set(), [])
        payload = dict(html=html, cards=[dict(index=str(i), title=title, type=cli.classify_title(title))
                                        for i, (title, _, _) in enumerate(results, 1)])
        script = Path(__file__).parent / 'test_gallery.js'
        result = subprocess.run(['node', str(script)], input=json.dumps(payload),
                                text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_tab_confirms_a_combined_batch_and_saves_all_search_terms(self):
        terms = ['Hush', 'Zatanna']
        rows = [(term + ' #1', 'https://example.org/' + term, None) for term in terms]
        origins = {row[1]: term for row, term in zip(rows, terms)}
        formats = dict(format='native', dest='~/Comics')
        def select_covers(url):
            origin = url.rstrip('/')
            html = requests.get(url, timeout=3).text
            self.assertIn('Hush #1', html)
            self.assertIn('Zatanna #1', html)
            def submit(path, payload):
                return requests.post(origin + path, json=payload, headers={'Origin': origin}, timeout=3)
            self.assertTrue(submit('/presets', dict(name='Pull list', **formats)).ok)
            self.assertEqual(submit('/submit', dict(indices=[3], settings=formats)).status_code, 400)
            self.assertTrue(submit('/submit', dict(indices=[2, 1, 2], settings=formats)).ok)
            return True
        with tempfile.TemporaryDirectory() as tmp, patch.object(run_presets, 'PRESET_FILE', Path(tmp) / 'presets.json'), \
             patch('webbrowser.open_new_tab', side_effect=select_covers) as opener:
            selected, _ = cover_picker.browse_covers(rows, terms, origins, formats, set(), [], cli.console)
            if not opener.called:
                self.skipTest('Loopback sockets unavailable')
            opener.assert_called_once()
            self.assertEqual(selected, ([1, 2], formats))
            self.assertEqual(run_presets.load_presets()['Pull list']['queries'], terms)


if __name__ == '__main__':
    unittest.main()
