import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import run_presets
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
        with patch.object(cli, 'browse_covers', return_value=(None, None)), \
             patch.object(cli, 'search_comics_all', return_value=results), \
             patch('builtins.input', side_effect=['all', 'y']), \
             patch.object(cli, 'download_many', return_value=[]) as download, \
             patch.object(cli, 'owned_urls', return_value=set()), patch.object(cli, 'console'):
            self.assertTrue(cli.run_search(['Batman'], dict(type='single', dest='out', format='pdf')))
        download.assert_called_once_with([results[0]], 'out', fmt='pdf')


class PullListTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.library = Path(temp.name) / 'presets.json'
        self.enterContext(patch.object(run_presets, 'PRESET_FILE', self.library))
        self.gallery = self.enterContext(patch.object(cli, 'browse_covers', return_value=(None, None)))
        self.output = self.enterContext(patch.object(cli, 'console'))
        self.owned = self.enterContext(patch.object(cli, 'owned_urls', return_value=set()))
        self.download = self.enterContext(patch.object(cli, 'download_many', return_value=[]))
        self.bat = ('Batman #1 (2026)', 'https://example.org/bat/', None)
        self.zat = ('Zatanna #2 (2026)', 'https://example.org/zat/', None)
        self.other = ('Batman Beyond #1 (2026)', 'https://example.org/beyond/', None)
        self.results = {'Batman': [self.bat, self.other], 'Zatanna': [
            (self.bat[0], 'https://example.org/bat#top', None), self.zat]}
        self.search = self.enterContext(patch.object(cli, 'search_comics_all',
            side_effect=lambda query, pages: self.results[query]))

    def invoke(self, *args, inputs=()):
        with patch.object(cli.sys, 'argv', ['cli.py', *args]), patch('builtins.input', side_effect=inputs):
            return cli.main()

    def test_single_checkout_across_queries_with_duplicate_url_and_invalid_range(self):
        self.assertEqual(self.invoke('-s', 'Batman', '-s', 'Zatanna', inputs=['1,4', '1,3', 'y']), 0)
        self.download.assert_called_once_with([self.bat, self.zat], './downloads', fmt='pdf')

    def test_interactive_follow_and_reopen_by_number_finds_new_issues(self):
        self.invoke(inputs=['', 'Batman, Zatanna', 'follow 1,3', 'Pull list', 'q', 'q'])
        self.download.assert_not_called()
        self.assertEqual(run_presets.load_presets()['Pull list']['queries'], ['Batman', 'Zatanna'])
        new = ('Batman #2 (2026)', 'https://example.org/bat2', None)
        self.results['Batman'].append(new)
        self.owned.return_value = {self.bat[1].rstrip('/'), self.zat[1]}
        self.invoke(inputs=['2', '1', 'new', '', '0'])
        self.download.assert_called_once_with([new], './downloads', fmt='pdf')

    def test_save_search_without_fetch_then_run_with_overrides(self):
        self.invoke('-s', 'Batman', 'Zatanna', 'batman', '--save-preset', 'Wednesday',
                    '-d', 'library', '-f', 'native', '--filter', 'single')
        self.search.assert_not_called()
        self.invoke('--preset', 'Wednesday', '--all', '-d', 'elsewhere')
        self.gallery.assert_not_called()
        self.download.assert_called_once_with([self.bat, self.other, self.zat], 'elsewhere', fmt='native')
        self.assertEqual(run_presets.load_presets()['Wednesday']['dest'], 'library')

    def test_old_single_query_preset_preserves_literal_comma_and_owned_filter(self):
        self.library.write_text(json.dumps({'Old': dict(query='Batman, Inc.', dest='old', format='cbz',
                                                       type='single', hide_owned=True)}))
        self.results['Batman, Inc.'] = [self.bat, self.other]
        self.owned.return_value = {self.bat[1].rstrip('/')}
        self.invoke('--preset', 'Old', '--all')
        self.download.assert_called_once_with([self.other], 'old', fmt='cbz')

    def test_failed_search_preserves_other_terms_and_reports_partial_failure(self):
        def search(query, pages):
            if query == 'Batman':
                raise requests.ConnectionError('offline')
            return [self.zat]
        self.search.side_effect = search
        self.assertEqual(self.invoke('-s', 'Batman', 'Zatanna', '--all'), 1)
        self.download.assert_called_once_with([self.zat], './downloads', fmt='pdf')

    def test_no_visible_results_never_falls_back_to_other_types(self):
        self.invoke('-s', 'Batman', '--filter', 'collection', '--all')
        self.download.assert_not_called()

    def test_all_owned_or_cancelled_never_starts_download(self):
        self.owned.return_value = {self.bat[1], self.other[1]}
        self.invoke('-s', 'Batman', '--new')
        self.invoke('-s', 'Batman', inputs=['1-2', 'q'])
        self.download.assert_not_called()

    def test_interactive_save_and_return_to_selection(self):
        self.invoke(inputs=['Batman, Zatanna', 'save My list', '2-3,2', 'y', 'q'])
        self.assertEqual(run_presets.load_presets()['My list']['queries'], ['Batman', 'Zatanna'])
        self.download.assert_called_once_with([self.other, self.zat], './downloads', fmt='pdf')
        self.assertEqual(cli.parse_titles('"Batman, Inc.", Zatanna'), ['Batman, Inc.', 'Zatanna'])

    def test_gallery_selection_across_search_titles_maps_to_one_download_batch(self):
        self.gallery.return_value = (([1, 3], dict(format='native', dest='Comics')), None)
        self.invoke('-s', 'Batman', 'Zatanna')
        self.gallery.assert_called_once()
        rows, queries, origins = self.gallery.call_args.args[:3]
        self.assertEqual(rows, [self.bat, self.other, self.zat])
        self.assertEqual(queries, ['Batman', 'Zatanna'])
        self.assertEqual(list(origins.values()), ['Batman', 'Batman', 'Zatanna'])
        self.download.assert_called_once_with([self.bat, self.zat], 'Comics', fmt='native')
