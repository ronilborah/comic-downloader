from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import MagicMock, patch

from bs4 import BeautifulSoup

import cli
from cover_picker import GalleryServer
from listing_details import parse_listing
from link_resolver import MirrorsExhausted, resolve_mediafire


PAGE = 'https://example.org/orbit/'
HTML = '''<article><section class="post-contents"><h2>The Story – Orbit</h2>
<p><b>Orbit :</b> A return to Earth. Collects Orbit Vol. 2 #1–4, #6.5 and Zero #0.
Also includes Orbit Annual #2.</p><h2>Free Comics Download</h2>
<p>Orbit – Color<br>Language : English | Year : 2025 | Size : 80 MB</p>
<div class="aio-button-center"><a href="/dls/default">Download Now</a></div>
<a href="/dls/p1">PIXELDRAIN</a>
<p>Orbit – B&amp;W<br>Language : English | Year : 2025 | Size : 40 MB</p>
<a href="/dls/p2">PIXELDRAIN</a><a href="/dls/mega">MEGA</a>
<p>Notes :</p><a class="aio-red" href="/help">Help</a></section></article>'''


class ListingTests(unittest.TestCase):
    def test_description_issue_ranges_and_buttons_stay_with_their_editions(self):
        details = parse_listing(BeautifulSoup(HTML, 'html.parser'), PAGE, 'Orbit')
        self.assertTrue(details['description'].startswith('A return'))
        self.assertNotIn('Download', details['description'])
        self.assertEqual(details['collects'], ['Orbit Vol. 2 #1–4, #6.5 and Zero #0', 'Orbit Annual #2'])
        self.assertEqual(details['editions']['Orbit – B&W']['Size'], '40 MB')
        self.assertEqual([o['kind'] for o in details['options']], ['direct', 'pixeldrain', 'pixeldrain', 'browser'])
        self.assertNotEqual(details['options'][1]['id'], details['options'][2]['id'])
        self.assertEqual(details['options'][2]['edition'], 'Orbit – B&W')

    def test_explicit_bullets_and_no_guessed_range(self):
        soup = BeautifulSoup('<p>Collects:</p><ul><li>Orbit #1–5</li><li>Star Annual #2</li></ul>', 'html.parser')
        self.assertEqual(parse_listing(soup, PAGE, 'Orbit')['collects'], ['Orbit #1–5; Star Annual #2'])
        soup = BeautifulSoup('<p>The hero last seen in Orbit #1 has returned.</p>', 'html.parser')
        details = parse_listing(soup, PAGE, 'Orbit Omnibus #1–5')
        self.assertEqual(details['collects'], [])
        self.assertEqual(details['book_format'], 'Omnibus')

    def test_details_cached_per_card_and_choice_verified_against_that_card(self):
        gallery = GalleryServer.__new__(GalleryServer)
        gallery.results = [('Orbit', PAGE, None), ('Moon', PAGE + 'moon', None)]
        gallery.details = {}
        gallery.detail_slots = threading.Semaphore(4)
        gallery.detail_locks = [threading.Lock(), threading.Lock()]
        gallery.cover_store = MagicMock()
        gallery.cover_store.fetch_page.return_value = (HTML, PAGE)
        with ThreadPoolExecutor(max_workers=2) as workers:
            details, duplicate = workers.map(gallery.get_details, [1, 1])
        self.assertIs(details, duplicate)
        gallery.cover_store.fetch_page.assert_called_once_with(PAGE)
        identifier = details['options'][2]['id']
        selected = gallery.selected_sources([1, 2], {'1': identifier})
        self.assertEqual(selected[PAGE]['url'], 'https://example.org/dls/p2')
        self.assertEqual(selected[PAGE]['variant'], 'Orbit – B&W')
        for selections, sources in [([2], {'1': identifier}), ([2], {'2': identifier}),
                                    ([1], {'1': 'https://other.example/file'})]:
            with self.assertRaises(ValueError):
                gallery.selected_sources(selections, sources)

    def test_explicit_link_failure_does_not_switch_hosts(self):
        selected = dict(kind='direct', url='https://example.org/mirror', label='Mirror download')
        with TemporaryDirectory() as folder, patch('cli.search_session') as session, \
             patch('network_download.transfer', side_effect=ValueError('unavailable')) as transfer:
            with self.assertRaisesRegex(MirrorsExhausted, 'Mirror download'):
                cli._download_file(PAGE, folder, 'Orbit', MagicMock(), 1, 'native', selected)
            session.return_value.get.assert_not_called()
            transfer.assert_called_once()
            self.assertEqual(transfer.call_args.args[1], selected['url'])

    def test_alternative_edition_uses_chosen_resolver_and_filename(self):
        with TemporaryDirectory() as folder, patch('cli.search_session'), \
             patch('link_resolver.resolve_pixeldrain', return_value=('https://cdn/file', PAGE)) as resolver, \
             patch('network_download.transfer') as transfer, patch('cli.add_to_history') as history:
            out = Path(folder) / 'Orbit B&W.pdf'
            out.write_bytes(b'%PDF-1.7\n%%EOF')
            transfer.return_value = out
            selected = dict(kind='pixeldrain', url=PAGE + 'pixel', label='PIXELDRAIN', variant='Orbit B&W')
            result = cli._download_file(PAGE, folder, 'Orbit', MagicMock(), 1, 'native', selected)
            resolver.assert_called_once()
            self.assertEqual(transfer.call_args.args[1:3], ('https://cdn/file', Path(folder).resolve() / 'Orbit B&W'))
            self.assertIn('#edition-', history.call_args.args[1])
            self.assertEqual(result['status'], 'downloaded')

    def test_browser_host_is_handed_off_without_recording_a_completed_file(self):
        with TemporaryDirectory() as folder, patch('webbrowser.open_new_tab', return_value=True) as browser, \
             patch('cli.add_to_history') as history, patch('network_download.transfer') as transfer:
            source = dict(kind='browser', url=PAGE + 'mega', label='MEGA')
            result = cli._download_file(PAGE, folder, 'Orbit', MagicMock(), 1, 'pdf', source)
            browser.assert_called_once_with(source['url'])
            self.assertEqual(result['status'], 'manual')
            history.assert_not_called()
            transfer.assert_not_called()

    def test_mediafire_resolves_the_file_button(self):
        session = MagicMock()
        response = session.get.return_value.__enter__.return_value
        response.headers = {'Content-Type': 'text/html'}
        response.url = 'https://mediafire.com/file/abc'
        response.text = '<a href="/ads">Click</a><a id="downloadButton" href="https://cdn.example/file">Download</a>'
        self.assertEqual(resolve_mediafire(session, PAGE, PAGE), ('https://cdn.example/file', response.url))
