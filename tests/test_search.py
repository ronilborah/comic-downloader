import json
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import MagicMock, patch

import requests

import cli
from comic_metadata import organize_results, title_metadata


class MetadataTests(unittest.TestCase):
    def test_series_issue_year_and_relaunch(self):
        meta = title_metadata('Batman Vol. 3 #12 (2016)')
        self.assertEqual(meta['series'], 'Batman')
        self.assertEqual(meta['series_volume'], 3)
        self.assertEqual(meta['issue_start'], 12)
        self.assertEqual(meta['year_start'], 2016)
        self.assertEqual(cli.classify_title('Batman Vol. 3 #12 (2016)'), 'single')

    def test_bundles_and_year_ranges(self):
        meta = title_metadata('Hellblazer #1–300 (1988–2013)')
        self.assertEqual((meta['issue_start'], meta['issue_end']), (1, 300))
        self.assertEqual((meta['year_start'], meta['year_end']), (1988, 2013))
        self.assertEqual(meta['series'], 'Hellblazer')
        self.assertEqual(cli.classify_title('Hellblazer #1–300 (1988–2013)'), 'collection')

    def test_trade_volumes_group_under_series(self):
        meta = title_metadata('Batman Vol. 02 – City of Owls (2013)')
        self.assertEqual(meta['series'], 'Batman')
        self.assertEqual(meta['book_number'], 2)
        self.assertIsNone(meta['series_volume'])

    def test_title_numbers_are_not_guessed_as_years(self):
        meta = title_metadata('Spider-Man 2099 #1 (2024)')
        self.assertEqual(meta['series'], 'Spider-Man 2099')
        self.assertEqual(meta['year_start'], 2024)
        meta = title_metadata('2000 AD #2400')
        self.assertEqual(meta['series'], '2000 AD')
        self.assertIsNone(meta['year_start'])

    def test_ongoing_decimal_and_unusual_series(self):
        meta = title_metadata('52 Issue 1.5 (2006-present)')
        self.assertEqual(meta['series'], '52')
        self.assertEqual(meta['issue_start'], 1.5)
        self.assertEqual(meta['year_end'], 9999)

    def test_deduplicate_without_merging_different_download_pages(self):
        results = organize_results([
            ('Batman #10 (2016)', 'https://example.org/10/', None),
            ('Batman #2 (2016)', 'https://example.org/2/', None),
            ('Batman #10 (2016)', 'https://example.org/10/#content', 'cover.jpg'),
            ('Batman #2 (2016)', 'https://example.org/2-variant/', None),
            ('Batman #1 (1940)', 'https://example.org/old/', None),
        ])
        self.assertEqual([result[0] for result in results], [
            'Batman #1 (1940)', 'Batman #2 (2016)', 'Batman #2 (2016)', 'Batman #10 (2016)'])
        self.assertEqual(results[-1][2], 'cover.jpg')


class SearchTests(unittest.TestCase):
    def response(self):
        response = MagicMock()
        response.text = '''<article><h1><a href="/one/">Batman #1 (2016)</a></h1></article>
            <a class="page-numbers">3</a>'''
        response.url = 'https://example.org/search/'
        return response

    def test_concurrent_pagination_is_stable_and_deduplicated(self):
        session = MagicMock()
        session.get.return_value = self.response()
        def page_results(query, page):
            if page == 2:
                return [('Batman #10 (2016)', 'https://example.org/ten/', None)]
            return [('Batman #2 (2016)', 'https://example.org/two/', None),
                    ('Batman #1 (2016)', 'https://example.org/one/#top', 'cover.jpg')]
        with patch.object(cli, 'search_session', return_value=session), \
             patch.object(cli, 'fetch_single_page_results', side_effect=page_results), \
             patch.object(cli.console, 'print'):
            results = cli.search_comics_all('Batman')
        self.assertEqual([result[0] for result in results], [
            'Batman #1 (2016)', 'Batman #2 (2016)', 'Batman #10 (2016)'])
        self.assertEqual(results[0][2], 'cover.jpg')

    def test_failed_page_is_reported_and_successes_retained(self):
        session = MagicMock()
        session.get.return_value = self.response()
        def page_results(query, page):
            if page == 2:
                raise requests.ConnectionError('offline')
            return [('Batman #3 (2016)', 'https://example.org/three/', None)]
        with patch.object(cli, 'search_session', return_value=session), \
             patch.object(cli, 'fetch_single_page_results', side_effect=page_results), \
             patch.object(cli.console, 'print') as output:
            results = cli.search_comics_all('Batman')
        self.assertEqual(len(results), 2)
        self.assertTrue(any('could not fetch pages 2' in str(call) for call in output.call_args_list))

    def test_search_session_retries_temporaries(self):
        retry = cli.search_session().get_adapter('https://').max_retries
        self.assertEqual(retry.total, 2)
        self.assertIn(429, retry.status_forcelist)
        self.assertIn(503, retry.status_forcelist)

    def test_terminal_all_respects_type_filter_and_renders_groups(self):
        results = [('Batman #1 (2016)', 'https://example.org/one/', None),
                   ('Batman Vol. 1 (2017)', 'https://example.org/trade/', None)]
        event = MagicMock()
        event.wait.return_value = False
        with patch.object(cli, 'search_comics_all', return_value=results), \
             patch.object(cli, 'start_selection_server', return_value=(9999, MagicMock())), \
             patch.object(cli, '_selection_event', event), \
             patch.object(cli.select, 'select', return_value=([None], [], [])), \
             patch.object(cli.sys.stdin, 'readline', return_value='all\n'), \
             patch('webbrowser.open'), patch.object(cli, 'console'):
            chosen = cli.interactive_search('Batman', 'single')
        self.assertEqual(chosen, [results[0]])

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
        html = cli.generate_gallery_html(results, 'Batman')
        payload = dict(html=html, cards=[dict(index=str(i), title=title, type=cli.classify_title(title))
                                        for i, (title, _, _) in enumerate(results, 1)])
        script = Path(__file__).parent / 'test_gallery.js'
        result = subprocess.run(['node', str(script)], input=json.dumps(payload),
                                text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
