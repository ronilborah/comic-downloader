import concurrent.futures
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import zipfile
import subprocess
import sys
import shutil

from PIL import Image
import requests

import cli
from download_support import save_stream, validate_comic, unwrap_comic
import run_presets
from pdf_writer import write_image_pdf


def comic_zip():
    image = io.BytesIO()
    Image.new('RGB', (50, 75), 'blue').save(image, 'JPEG')
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        archive.writestr('001.jpg', image.getvalue())
    return data.getvalue()


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        history = patch.object(cli, 'HISTORY_FILE', self.folder / 'history.json')
        history.start()
        self.addCleanup(history.stop)
        self.page = 'https://example.org/comic/'
        self.data = comic_zip()
        sleeper = patch('network_download.time.sleep')
        sleeper.start()
        self.addCleanup(sleeper.stop)

    def session(self, chunks=None):
        page = MagicMock()
        page.__enter__.return_value = page
        page.text = '<a href="/download.cbz">Download Now</a>'
        page.url = self.page
        response = MagicMock()
        response.__enter__.return_value = response
        response.status_code = 200
        response.headers = {'content-length': str(len(self.data))}
        response.url = 'https://example.org/download.cbz'
        response.iter_content.side_effect = lambda **kwargs: iter(chunks if chunks is not None else [self.data])
        session = MagicMock()
        session.get.side_effect = lambda url, **kwargs: page if url == self.page else response
        return session

    def download(self, session, fmt='native'):
        with patch.object(cli, 'search_session', return_value=session), patch.object(cli, 'console'):
            return cli.download_file(self.page, str(self.folder), 'Batman #1 (2016)',
                                     progress=MagicMock(), task_id=1, fmt=fmt)

    def test_success_is_validated_published_and_recorded(self):
        result = self.download(self.session([self.data[:2], self.data[2:]]))
        self.assertEqual(result['status'], 'downloaded')
        self.assertTrue(validate_comic(result['path']))
        self.assertFalse(Path(result['path'] + '.part').exists())
        history = cli.load_history()
        self.assertEqual(history[0]['filename'], Path(result['path']).name)
        self.assertEqual(cli.owned_urls(), {self.page})

    def test_default_success_never_resolves_viking(self):
        session = self.session()
        page = session.get(self.page)
        page.text = '<a href="/dls/viking">VIKINGFILE</a><a href="/direct">Download Now</a>'
        file = self.folder / 'comic.cbz'
        file.write_bytes(self.data)
        with patch('network_download.transfer', return_value=file) as transfer, patch('link_resolver.resolve_viking') as viking:
            result = self.download(session)
        self.assertEqual(result['status'], 'downloaded')
        self.assertEqual(transfer.call_count, 1)
        self.assertEqual(transfer.call_args.args[1], 'https://example.org/direct')
        self.assertIsNone(transfer.call_args.kwargs['referer'])
        viking.assert_not_called()

    def test_default_403_then_labelled_viking_redirect(self):
        session = self.session()
        page = session.get(self.page)
        page.text = '<a href="/dls/viking">VIKINGFILE</a><a href="/direct">Download Now</a>'
        file = self.folder / 'comic.cbz'
        file.write_bytes(self.data)
        response = requests.Response()
        response.status_code = 403
        error = requests.HTTPError('Forbidden', response=response)
        calls = []
        def transfer(*args, **kwargs):
            calls.append(args[1])
            if len(calls) == 1:
                raise error
            return file
        def resolve(session, url):
            self.assertEqual(calls, ['https://example.org/direct'])
            self.assertEqual(url, 'https://example.org/dls/viking')
            return 'https://cdn.example.org/file', 'https://vikingfile.com/f/id'
        with patch('network_download.transfer', side_effect=transfer), patch('link_resolver.resolve_viking', side_effect=resolve) as viking:
            result = self.download(session)
        self.assertEqual(result['status'], 'downloaded')
        self.assertEqual(calls, ['https://example.org/direct', 'https://cdn.example.org/file'])
        viking.assert_called_once()

    def test_permanent_403_is_not_retried_automatically(self):
        response = requests.Response()
        response.status_code = 403
        with patch('network_download.transfer', side_effect=requests.HTTPError('Forbidden', response=response)) as transfer:
            result = self.download(self.session())
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(transfer.call_count, 1)

    def test_viking_is_used_when_default_button_is_missing(self):
        session = self.session()
        session.get(self.page).text = '<a href="/dls/viking">VIKINGFILE</a>'
        file = self.folder / 'comic.cbz'
        file.write_bytes(self.data)
        with patch('network_download.transfer', return_value=file) as transfer, patch('link_resolver.resolve_viking', return_value=('https://cdn.example.org/file', 'https://vikingfile.com/f/id')) as viking:
            result = self.download(session)
        self.assertEqual(result['status'], 'downloaded')
        viking.assert_called_once_with(session, 'https://example.org/dls/viking')
        self.assertEqual(transfer.call_args.args[1], 'https://cdn.example.org/file')

    def test_default_403_tries_pixeldrain_of_same_edition_not_noir(self):
        session = self.session()
        session.get(self.page).text = '''<p>Batman #1<br>Language : English | Image Format : JPG | Year : 2016</p>
        <a href="/direct">Download Now</a><a href="/dls/pixel">PIXELDRAIN</a>
        <p>Batman Noir #1<br>Language : English | Image Format : JPG | Year : 2016</p>
        <a href="/noir">Download Now</a><a href="/dls/noirpixel">PIXELDRAIN</a>'''
        file = self.folder / 'comic.cbz'
        file.write_bytes(self.data)
        denied = requests.Response()
        denied.status_code = 403
        with patch('network_download.transfer', side_effect=[requests.HTTPError('Forbidden', response=denied), file]) as transfer, patch('link_resolver.resolve_pixeldrain', return_value=('https://pixeldrain.com/api/file/id?download', 'https://pixeldrain.com/u/id')) as pixel:
            result = self.download(session)
        self.assertEqual(result['status'], 'downloaded')
        pixel.assert_called_once_with(session, 'https://example.org/dls/pixel', self.page)
        self.assertEqual([call.args[1] for call in transfer.call_args_list], ['https://example.org/direct', 'https://pixeldrain.com/api/file/id?download'])

    def test_truncation_is_not_published_or_recorded(self):
        result = self.download(self.session([self.data[:100]]))
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(list(self.folder.glob('*.cbz')), [])
        self.assertEqual(len(list(self.folder.glob('*.part'))), 1)
        self.assertEqual(cli.load_history(), [])

    def test_existing_invalid_file_is_replaced(self):
        file = self.folder / 'Batman #1 (2016).cbz'
        file.write_bytes(b'incomplete legacy download')
        result = self.download(self.session())
        self.assertEqual(result['status'], 'downloaded')
        self.assertEqual(file.read_bytes(), self.data)

    def test_existing_valid_file_is_downloaded_again(self):
        file = self.folder / 'Batman #1 (2016).cbz'
        with zipfile.ZipFile(file, 'w') as archive:
            archive.writestr('old.jpg', b'previous copy')
        self.assertTrue(validate_comic(file))
        result = self.download(self.session())
        self.assertEqual(result['status'], 'downloaded')
        self.assertEqual(file.read_bytes(), self.data)

    def test_existing_pdf_is_replaced_by_fresh_download_and_conversion(self):
        file = self.folder / 'Batman #1 (2016).pdf'
        old = b'%PDF-1.7\nprevious copy\n%%EOF\n'
        file.write_bytes(old)
        result = self.download(self.session(), 'pdf')
        self.assertEqual(result['status'], 'downloaded')
        self.assertTrue(validate_comic(file))
        self.assertNotEqual(file.read_bytes(), old)

    @unittest.skipIf(sys.platform == 'win32', 'Requires Unix file-descriptor limits')
    def test_large_conversion_under_low_open_file_limit(self):
        file = self.folder / 'large.cbz'
        with zipfile.ZipFile(io.BytesIO(self.data)) as archive:
            jpeg = archive.read('001.jpg')
        with zipfile.ZipFile(file, 'w') as archive:
            for number in range(100):
                archive.writestr(f'{number:03}.jpg', jpeg)
        script = '''import sys, resource
import cli
from download_support import validate_comic
soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
resource.setrlimit(resource.RLIMIT_NOFILE, (min(64, soft), hard))
result = cli.convert_to_pdf(sys.argv[1])
assert result is not None and validate_comic(result), "Conversion failed under low descriptor limit"
'''
        result = subprocess.run([sys.executable, '-c', script, str(file)],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_conversion_failure_closes_source_images_and_preserves_archive(self):
        file = self.folder / 'broken.cbz'
        with zipfile.ZipFile(io.BytesIO(self.data)) as archive:
            jpeg = archive.read('001.jpg')
        with zipfile.ZipFile(file, 'w') as archive:
            archive.writestr('001.jpg', jpeg)
            archive.writestr('002.jpg', b'broken image')
        opened = []
        real_open = Image.open
        def track_open(*args, **kwargs):
            image = real_open(*args, **kwargs)
            opened.append(image.fp)
            return image
        with patch.object(Image, 'open', side_effect=track_open), patch.object(cli, 'console'):
            result = cli.convert_to_pdf(file)
        self.assertIsNone(result)
        self.assertTrue(all(handle.closed for handle in opened))
        self.assertTrue(file.exists())
        self.assertFalse(file.with_suffix('.pdf').exists())

    def test_failed_refresh_does_not_skip_or_destroy_existing_copy(self):
        file = self.folder / 'Batman #1 (2016).cbz'
        file.write_bytes(self.data)
        result = self.download(self.session([self.data[:100]]))
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(file.read_bytes(), self.data)
        self.assertEqual(cli.load_history(), [])

    def test_html_response_is_rejected(self):
        session = self.session([b'<html>Access denied</html>'])
        result = self.download(session)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(list(self.folder.glob('*.cbz')), [])
        self.assertEqual(cli.load_history(), [])

    def test_failed_conversion_records_archive_and_allows_retry(self):
        with patch.object(cli, 'convert_to_pdf', return_value=None):
            result = self.download(self.session(), 'pdf')
        self.assertEqual(result['status'], 'failed')
        history = cli.load_history()
        self.assertEqual(history[0]['filename'], 'Batman #1 (2016).cbz')
        self.assertFalse((self.folder / 'Batman #1 (2016).pdf').exists())
        result = self.download(self.session(), 'pdf')
        self.assertEqual(result['status'], 'downloaded')
        self.assertTrue(validate_comic(result['path']))
        self.assertEqual(cli.load_history()[0]['filename'], 'Batman #1 (2016).pdf')

    def test_threaded_history_updates_preserve_all_entries(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda number: cli.add_to_history(str(number), f'https://example.org/{number}',
                                                          f'{number}.cbz', str(self.folder), 100), range(40)))
        self.assertEqual(len(cli.load_history()), 40)
        json.loads(cli.HISTORY_FILE.read_text())

    def test_deleted_and_empty_files_are_not_owned(self):
        file = self.folder / 'missing.cbz'
        cli.add_to_history('Missing', self.page, file.name, str(self.folder), 100)
        self.assertEqual(cli.owned_urls(), set())
        file.touch()
        self.assertEqual(cli.owned_urls(), set())

    def test_stream_failure_preserves_existing_destination(self):
        file = self.folder / 'old.cbz'
        file.write_bytes(self.data)
        def chunks():
            yield self.data[:50]
            raise requests.ConnectionError('interrupted')
        with self.assertRaises(requests.ConnectionError):
            save_stream(chunks(), file, len(self.data))
        self.assertEqual(file.read_bytes(), self.data)

    def test_non_comic_zip_and_truncated_pdf_fail_validation(self):
        file = self.folder / 'file.zip'
        with zipfile.ZipFile(file, 'w') as archive:
            archive.writestr('index.html', '<html>not a comic</html>')
        self.assertFalse(validate_comic(file))

        file.write_bytes(b'%PDF-1.7 truncated')
        self.assertFalse(validate_comic(file))

    def test_single_comic_wrapper_is_validated_and_unpacked(self):
        file = self.folder / 'wrapper.cbz'
        with zipfile.ZipFile(file, 'w') as archive:
            archive.writestr('folder/inner.cbz', self.data)
            archive.writestr('readme.txt', 'Included comic')
        self.assertTrue(validate_comic(file))
        result = unwrap_comic(file)
        self.assertEqual(result.read_bytes(), self.data)
        self.assertTrue(validate_comic(result))

    def test_corrupt_nested_comic_is_rejected(self):
        file = self.folder / 'bad.zip'
        with zipfile.ZipFile(file, 'w') as archive:
            archive.writestr('inner.cbz', b'not an archive')
        self.assertFalse(validate_comic(file))
        with self.assertRaises(ValueError):
            unwrap_comic(file)
        self.assertTrue(file.exists())

    def test_wrapped_pdf_is_returned_without_conversion(self):
        file = self.folder / 'wrapper.cbz'
        pdf = b'%PDF-1.7\nexample\n%%EOF\n'
        with zipfile.ZipFile(file, 'w') as archive:
            archive.writestr('comic.pdf', pdf)
        self.assertTrue(validate_comic(file))
        result = unwrap_comic(file)
        self.assertEqual(result.suffix, '.pdf')
        self.assertEqual(result.read_bytes(), pdf)
        self.assertFalse(file.exists())

    def test_download_unwraps_single_inner_archive(self):
        original = self.data
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as archive:
            archive.writestr('comic/inner.cbz', original)
        self.data = data.getvalue()
        result = self.download(self.session())
        self.assertEqual(result['status'], 'downloaded')
        self.assertEqual(Path(result['path']).read_bytes(), original)

    def test_different_editions_with_same_title_keep_both_files(self):
        first = self.download(self.session())
        first_path = Path(first['path'])
        self.page = 'https://example.org/variant/'
        second = self.download(self.session())
        self.assertNotEqual(first_path, Path(second['path']))
        self.assertTrue(first_path.is_file())
        self.assertTrue(Path(second['path']).is_file())
        self.assertEqual(self.download(self.session())['path'], second['path'])


class PDFWriterTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('pdfinfo'), 'Requires pdfinfo for independent PDF validation')
    def test_mixed_images_generate_a_readable_pdf_and_preserve_jpeg(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            paths = [root / '001.jpg', root / '002.png', root / '003.jpg']
            with Image.new('RGB', (100, 150), 'blue') as image:
                image.save(paths[0], 'JPEG')
            with Image.new('RGBA', (200, 300), (255, 0, 0, 128)) as image:
                image.save(paths[1], 'PNG')
            with Image.new('L', (100, 150), 128) as image:
                image.save(paths[2], 'JPEG')
            output = root / 'comic.pdf'
            write_image_pdf(paths, output)
            info = subprocess.run(['pdfinfo', str(output)], capture_output=True, text=True, timeout=10)
            self.assertEqual(info.returncode, 0, info.stderr)
            self.assertRegex(info.stdout, r'Pages:\s+3')
            self.assertIn(paths[0].read_bytes(), output.read_bytes())
            self.assertTrue(validate_comic(output))


class PresetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patcher = patch.object(run_presets, 'PRESET_FILE', Path(self.temp.name) / 'presets.json')
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_round_trip_and_update_keeps_other_presets(self):
        preset = dict(name='Batman', query='Batman', format='native', dest='~/Comics', type='single',
                      filters={'series-filter': 'batman|', 'year-from': '2016', 'year-to': '2017',
                               'issue-from': '1', 'issue-to': '12', 'exclude-filter': 'annual'}, hide_owned=True)
        run_presets.save_preset(preset)
        run_presets.save_preset(dict(name='Hellblazer', query='Hellblazer'))
        preset['format'] = 'pdf'
        saved = run_presets.save_preset(preset)
        self.assertEqual(run_presets.load_presets()['Batman'], saved)
        self.assertIn('Hellblazer', run_presets.load_presets())
        self.assertTrue(run_presets.preset_matches(('Batman #2 (2017)', 'url', None), saved, set()))
        self.assertFalse(run_presets.preset_matches(('Batman Annual #2 (2017)', 'url', None), saved, set()))
        self.assertFalse(run_presets.preset_matches(('Batman #2 (2024)', 'url', None), saved, set()))
        self.assertFalse(run_presets.preset_matches(('Batman #2 (2017)', 'url', None), saved, {'url'}))

    def test_invalid_preset_does_not_write(self):
        for data in (dict(name='', query='Batman'), dict(name='Run', query='Batman', format='exe'),
                     dict(name='Run', query='Batman', filters={'issue-from': 'NaN'}),
                     dict(name='Run', query='Batman', filters={'year-from': '2024', 'year-to': '2016'})):
            with self.assertRaises(ValueError):
                run_presets.save_preset(data)
        self.assertFalse(run_presets.PRESET_FILE.exists())


class BatchCommandTests(unittest.TestCase):
    def test_search_to_download_then_refresh_saved_list(self):
        # Exercise the real parser, selector, transfers and history against an in-memory catalog.
        from urllib.parse import parse_qs, urlsplit
        from requests.structures import CaseInsensitiveDict

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = io.StringIO()
            self.enterContext(patch.object(cli, 'console', cli.Console(file=output)))
            self.enterContext(patch.object(run_presets, 'PRESET_FILE', root / 'presets.json'))
            self.enterContext(patch.object(cli, 'HISTORY_FILE', root / 'history.json'))
            issue_numbers = {'Batman': [1], 'Zatanna': [1]}
            transfers = []
            archive = comic_zip()

            def get(url, **kwargs):
                parts = urlsplit(url)
                if parts.query:
                    series = parse_qs(parts.query)['s'][0]
                    articles = [f'<article><h2><a href="/{series}/{i}">{series} #{i}</a></h2></article>'
                                for i in issue_numbers[series]]
                    body = ''.join(articles).encode()
                elif parts.path.startswith('/file/'):
                    transfers.append(parts.path)
                    body = archive
                else:
                    body = f'<a href="/file{parts.path}">Download Now</a>'.encode()
                response = requests.Response()
                response.url = url
                response.status_code = 200
                response.headers = CaseInsensitiveDict({'Content-Length': str(len(body))})
                response._content = body
                response._content_consumed = True
                return response

            session = MagicMock()
            session.get.side_effect = get
            self.enterContext(patch.object(cli, 'search_session', return_value=session))
            self.enterContext(patch.object(cli, 'browse_covers', return_value=(None, None)))
            self.enterContext(patch('builtins.input', side_effect=['save Weekly', '1,2', 'y']))
            with patch.object(sys, 'argv', ['cli.py', '-s', 'Batman', 'Zatanna', '-d', directory, '-f', 'native']):
                self.assertEqual(cli.main(), 0)
            self.assertEqual(sorted(transfers), ['/file/Batman/1', '/file/Zatanna/1'])
            issue_numbers['Batman'].append(2)
            transfers.clear()
            with patch.object(sys, 'argv', ['cli.py', '--preset', 'Weekly', '--new']):
                self.assertEqual(cli.main(), 0)
            self.assertEqual(transfers, ['/file/Batman/2'])
            self.assertEqual(len(cli.load_history()), 3)
            self.assertIn('3 matches · 1 missing', output.getvalue())
            for filename in ['Batman #1.cbz', 'Batman #2.cbz', 'Zatanna #1.cbz']:
                self.assertEqual((root / filename).read_bytes(), archive)
