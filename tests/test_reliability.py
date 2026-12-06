import io
import json
import shutil
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import zipfile

from bs4 import BeautifulSoup
from PIL import Image
import requests
from requests.structures import CaseInsensitiveDict

from network_download import transfer, InvalidDownload
from folder_merge import merge_folders, issue_name
from link_resolver import download_links, download_mirrors, resolve_viking, resolve_pixeldrain
from pdf_writer import write_image_pdf
from pdf_merge import merge_pdfs, poppler_pages


def archive_bytes(color='blue'):
    image, archive = io.BytesIO(), io.BytesIO()
    Image.new('RGB', (10, 20), color).save(image, 'JPEG')
    with zipfile.ZipFile(archive, 'w') as output:
        output.writestr('001.jpg', image.getvalue())
    return archive.getvalue()


def response(data, status=200, headers=None, failure=False):
    result = MagicMock()
    result.__enter__.return_value = result
    result.status_code = status
    result.headers = CaseInsensitiveDict(headers or {'Content-Length': str(len(data)), 'ETag': '"one"'})
    def chunks(**kwargs):
        yield data
        if failure:
            raise requests.ConnectionError('Hotspot disconnected')
    result.iter_content.side_effect = chunks
    return result


class ResumeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.data = archive_bytes()
        self.base = self.folder / 'Wonder Woman #1'
        self.session = MagicMock()

    def run_transfer(self, **kwargs):
        return transfer(self.session, 'https://host/file', self.base, source='https://site/listing',
                        referer='https://site', sleep=lambda _: None, **kwargs)

    def test_disconnect_resumes_at_saved_offset(self):
        cut = 100
        self.session.get.side_effect = [response(self.data[:cut], headers={'Content-Length': str(len(self.data)), 'ETag': '"one"'}, failure=True),
                                       response(self.data[cut:], 206, {'Content-Range': f'bytes {cut}-{len(self.data)-1}/{len(self.data)}', 'ETag': '"one"'})]
        output = self.run_transfer()
        self.assertEqual(output.read_bytes(), self.data)
        headers = self.session.get.call_args_list[1].kwargs['headers']
        self.assertEqual(headers['Range'], 'bytes=100-')
        self.assertEqual(headers['If-Range'], '"one"')
        self.assertEqual(list(self.folder.glob('*.part*')), [])

    def test_legacy_direct_request_does_not_add_a_referer(self):
        self.session.get.return_value = response(self.data)
        output = transfer(self.session, 'https://host/file', self.base,
                          source='listing', referer=None, attempts=1)
        self.assertEqual(output.read_bytes(), self.data)
        self.assertNotIn('Referer', self.session.get.call_args.kwargs['headers'])

    def test_host_json_error_is_reported_without_retrying_a_403(self):
        denied = response(b'', 403, {'Content-Type': 'application/json'})
        denied.url = 'https://pixeldrain.com/api/file/id'
        denied.json.return_value = {'message': 'Complete the captcha on the download page'}
        self.session.get.return_value = denied
        with self.assertRaisesRegex(requests.HTTPError, 'Complete the captcha'):
            self.run_transfer()
        self.assertEqual(self.session.get.call_count, 1)

    def test_partial_survives_restart_and_expired_download_url(self):
        self.session.get.return_value = response(self.data[:100], headers={'Content-Length': str(len(self.data)), 'ETag': '"one"'}, failure=True)
        with self.assertRaises(requests.ConnectionError):
            self.run_transfer(attempts=1)
        other_session = MagicMock()
        other_session.get.return_value = response(self.data[100:], 206, {'Content-Range': f'bytes 100-{len(self.data)-1}/{len(self.data)}', 'ETag': '"one"'})
        output = transfer(other_session, 'https://host/fresh-signed-url', self.base,
                          source='https://site/listing', referer='https://site', attempts=1)
        self.assertEqual(output.read_bytes(), self.data)
        self.assertEqual(other_session.get.call_args.kwargs['headers']['Range'], 'bytes=100-')

    def test_ignored_range_restarts_without_appending(self):
        self.session.get.side_effect = [response(self.data[:100], headers={'Content-Length': str(len(self.data)), 'ETag': '"one"'}, failure=True), response(self.data)]
        self.assertEqual(self.run_transfer().read_bytes(), self.data)

    def test_wrong_range_or_changed_entity_restarts_safely(self):
        for wrong_headers in ({'Content-Range': f'bytes 99-{len(self.data)-1}/{len(self.data)}', 'ETag': '"one"'},
                              {'Content-Range': f'bytes 100-{len(self.data)-1}/{len(self.data)}', 'ETag': '"changed"'}):
            self.session.reset_mock()
            self.session.get.side_effect = [response(self.data[:100], headers={'Content-Length': str(len(self.data)), 'ETag': '"one"'}, failure=True),
                                           response(self.data[100:], 206, wrong_headers), response(self.data)]
            self.assertEqual(self.run_transfer().read_bytes(), self.data)
            self.assertNotIn('Range', self.session.get.call_args.kwargs['headers'])

    def test_html_cannot_replace_existing_comic(self):
        final = self.base.with_name(self.base.name + '.cbz')
        final.write_bytes(self.data)
        self.session.get.return_value = response(b'<html>Bad mirror</html>')
        with self.assertRaises(InvalidDownload):
            self.run_transfer()
        self.assertEqual(final.read_bytes(), self.data)

    def test_retry_waits_and_preserves_original(self):
        final = self.base.with_name(self.base.name + '.cbz')
        final.write_bytes(self.data)
        self.session.get.side_effect = requests.ConnectionError('Offline')
        sleeps = []
        with self.assertRaises(requests.ConnectionError):
            transfer(self.session, 'https://host/file', self.base, source='listing', referer='site', attempts=4, sleep=sleeps.append)
        self.assertEqual(sleeps, [2, 4, 8])
        self.assertEqual(final.read_bytes(), self.data)

    def test_full_partial_with_416_is_validated(self):
        self.session.get.return_value = response(self.data, failure=True)
        with self.assertRaises(requests.ConnectionError):
            self.run_transfer(attempts=1)
        self.session.get.return_value = response(b'', 416, {'Content-Range': f'bytes */{len(self.data)}'})
        self.assertEqual(self.run_transfer().read_bytes(), self.data)


class FolderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def image(self, folder, name, color='blue'):
        folder.mkdir(parents=True, exist_ok=True)
        Image.new('RGB', (10, 20), color).save(folder / name)

    def test_issue_names_and_root_outputs_natural_order(self):
        for issue in (1, 2):
            folder = self.root / f'Wonder Woman {issue}'
            for page in (10, 2, 1):
                self.image(folder, f'Wonder Woman {issue}-{page}.jpg')
        results = merge_folders([self.root])
        self.assertEqual([r['status'] for r in results], ['complete', 'complete'])
        for issue in (1, 2):
            output = self.root / f'Wonder Woman {issue}.pdf'
            self.assertEqual(poppler_pages(output), 3)
            self.assertEqual(len(list((self.root / f'Wonder Woman {issue}').glob('*.jpg'))), 3)
        repeated = merge_folders([self.root])
        self.assertEqual(len(repeated), 2)
        self.assertTrue((self.root / 'Wonder Woman 1 (2).pdf').exists())

    def test_numeric_pages_use_issue_folder_and_one_bad_folder_does_not_stop_others(self):
        self.image(self.root / 'Issue 1', '001.jpg')
        bad = self.root / 'Issue 2'
        bad.mkdir()
        (bad / '001.jpg').write_bytes(b'broken')
        self.image(self.root / 'Issue 3', '001.jpg')
        results = merge_folders([self.root])
        self.assertEqual([r['status'] for r in results], ['complete', 'failed', 'complete'])
        self.assertFalse((self.root / 'Issue 2.pdf').exists())
        self.assertEqual(issue_name(Path('001.jpg'), self.root / 'Issue 1' / 'images'), 'Issue 1')
        self.assertEqual(issue_name(Path('page-001.jpg'), self.root / 'Issue 1'), 'Issue 1')

    def test_pdf_and_image_pages_can_be_merged_together(self):
        from pdf_writer import write_image_pdf
        folder = self.root / 'Issue 1'
        self.image(folder, 'Issue 1-01.jpg')
        write_image_pdf([folder / 'Issue 1-01.jpg'], folder / 'Issue 1-02.pdf')
        result = merge_folders([self.root])[0]
        self.assertEqual(poppler_pages(result['path']), 2)

    def test_repeating_merge_of_a_single_image_folder_does_not_duplicate_pages(self):
        self.image(self.root, 'Wonder Woman 1-01.jpg')
        first = merge_folders([self.root])[0]
        second = merge_folders([self.root])[0]
        self.assertEqual(poppler_pages(first['path']), 1)
        self.assertEqual(poppler_pages(second['path']), 1)

    def test_nested_issue_archives_convert_as_a_bundle(self):
        import cli
        bundle = self.root / 'Wonder Woman #1-2.zip'
        with zipfile.ZipFile(bundle, 'w') as archive:
            archive.writestr('Wonder Woman 02.cbz', archive_bytes('red'))
            archive.writestr('Wonder Woman 01.cbz', archive_bytes('blue'))
        with patch.object(cli, 'console'):
            result = cli.convert_to_pdf(bundle)
        self.assertIsNotNone(result)
        self.assertEqual(poppler_pages(result), 2)
        self.assertFalse(bundle.exists())

    def test_broken_issue_in_bundle_keeps_original_archive(self):
        import cli
        bundle = self.root / 'broken.zip'
        with zipfile.ZipFile(bundle, 'w') as archive:
            archive.writestr('01.cbz', archive_bytes())
            archive.writestr('02.cbz', b'bad archive')
        with patch.object(cli, 'console'):
            self.assertIsNone(cli.convert_to_pdf(bundle))
        self.assertTrue(bundle.exists())
        self.assertFalse(bundle.with_suffix('.pdf').exists())


@unittest.skipUnless(shutil.which('pdfunite') and shutil.which('pdfinfo'), 'Poppler needed for integration checks')
class MergeTests(unittest.TestCase):
    def make_pdf(self, folder, number):
        image = folder / f'{number}.jpg'
        with Image.new('RGB', (100+number, 200), (number, 0, 0)) as img:
            img.save(image)
        pdf = folder / f'{number}.pdf'
        write_image_pdf([str(image)], pdf)
        return pdf

    def test_multistage_merge_preserves_all_pages_and_order_without_overwriting(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            paths = [self.make_pdf(folder, n) for n in range(1, 31)]
            output = folder / 'merged.pdf'
            merge_pdfs(paths, output)
            info = subprocess.run(['pdfinfo', '-f', '1', '-l', '30', str(output)],
                                  text=True, capture_output=True, check=True).stdout
            self.assertIn('Pages:           30', info)
            import re
            widths = re.findall(r'Page\s+\d+ size:\s+([\d.]+)', info)
            self.assertEqual([float(w) for w in widths], [round(n * .72, 2) for n in range(101, 131)])
            original = output.read_bytes()
            with self.assertRaises(FileExistsError):
                merge_pdfs(paths[:1], output)
            self.assertEqual(output.read_bytes(), original)
            self.assertTrue(all(p.exists() for p in paths))

    def test_bad_pdf_never_publishes_output(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            broken = folder / 'broken.pdf'
            broken.write_text('not a pdf')
            with self.assertRaises(Exception):
                merge_pdfs([broken], folder / 'result.pdf')
            self.assertFalse((folder / 'result.pdf').exists())


class MirrorTests(unittest.TestCase):
    def test_primary_button_is_direct_even_when_destination_is_viking(self):
        soup = BeautifulSoup('<a href="https://vikingfile.com/f/abc">Download Now</a>', 'html.parser')
        self.assertEqual(download_mirrors(soup, 'https://site/page'), [dict(url='https://vikingfile.com/f/abc', kind='direct')])

    def test_primary_button_precedes_viking_and_suppresses_image_fallback(self):
        soup = BeautifulSoup('<a href="/viking">VikingFile</a>'
                             '<a href="/image"><img alt="Download"></a>'
                             '<a href="/primary"><strong>DOWNLOAD</strong> NOW</a>', 'html.parser')
        self.assertEqual(download_links(soup, 'https://site/page'), ['https://site/primary', 'https://site/viking'])

    def test_edition_sections_are_not_interchangeable_mirrors(self):
        soup = BeautifulSoup('''<p><strong>Absolute Wonder Woman #1</strong><br>Language : English | Image Format : JPG | Year : 2024</p>
        <a href="/standard">Download Now</a><a href="/pixel-standard">PIXELDRAIN</a>
        <p><strong>Absolute Wonder Woman Noir Edition #1</strong><br>Language : English | Image Format : JPG | Year : 2024</p>
        <a href="/noir">Download Now</a><a href="/pixel-noir">PIXELDRAIN</a>''', 'html.parser')
        standard = download_mirrors(soup, 'https://site/page', 'Absolute Wonder Woman #1 (2024)')
        self.assertEqual([m['url'] for m in standard], ['https://site/standard', 'https://site/pixel-standard'])
        noir = download_mirrors(soup, 'https://site/page', 'Absolute Wonder Woman Noir Edition #1 (2024)')
        self.assertEqual([m['url'] for m in noir], ['https://site/noir', 'https://site/pixel-noir'])

    def test_unknown_layout_does_not_try_second_download_now_as_same_edition(self):
        soup = BeautifulSoup('<a href="/standard">Download Now</a><a href="/noir">Download Now</a>', 'html.parser')
        self.assertEqual(download_links(soup, 'https://site/page'), ['https://site/standard'])

    def test_a_noir_only_section_cannot_satisfy_a_standard_edition_request(self):
        soup = BeautifulSoup('<p>Absolute Wonder Woman Noir Edition #1<br>Language : English | Year : 2024</p><a href="/noir">Download Now</a>', 'html.parser')
        self.assertEqual(download_mirrors(soup, 'https://site/page', 'Absolute Wonder Woman #1 (2024)'), [])

    def test_pixeldrain_redirect_uses_documented_file_endpoint(self):
        session = MagicMock()
        response = session.get.return_value.__enter__.return_value
        response.url = 'https://pixeldrain.com/u/Abc12345'
        self.assertEqual(resolve_pixeldrain(session, 'https://site/dls/token', 'https://site/page'),
                         ('https://pixeldrain.com/api/file/Abc12345?download', response.url))
        self.assertTrue(session.get.call_args.kwargs['stream'])

    def test_pixeldrain_homepage_redirect_cannot_be_treated_as_a_file(self):
        session = MagicMock()
        session.get.return_value.__enter__.return_value.url = 'https://getcomics.org/'
        with self.assertRaises(ValueError):
            resolve_pixeldrain(session, 'https://site/dls/expired', 'https://site/page')

    def test_direct_precedes_viking_and_unrelated_links_are_ignored(self):
        soup = BeautifulSoup('<a href="https://vikingfile.com/f/abc">VIKINGFILE</a>'
                             '<a href="/file">DOWNLOAD NOW</a><a href="/donate">Donate</a>'
                             '<a href="/file">DOWNLOAD NOW</a>', 'html.parser')
        self.assertEqual(download_links(soup, 'https://site/page'), ['https://site/file', 'https://vikingfile.com/f/abc'])

    def test_viking_can_be_the_only_mirror_or_use_image_alt(self):
        for html in ('<a href="https://vikingfile.com/f/abc">Mirror</a>',
                     '<a href="https://vikingfile.com/f/abc"><img alt="VikingFile"></a>'):
            self.assertEqual(download_links(BeautifulSoup(html, 'html.parser'), 'https://site'), ['https://vikingfile.com/f/abc'])

    def test_generated_viking_download_anchor_is_followed(self):
        session = MagicMock()
        page = session.get.return_value.__enter__.return_value
        page.url = 'https://vikingfile.com/f/abc'
        page.text = '<a href="https://cdn.vikingfile.com/file?token=abc">Download now</a>'
        self.assertEqual(resolve_viking(session, page.url), ('https://cdn.vikingfile.com/file?token=abc', page.url))

    def test_js_page_uses_browser_fallback(self):
        session = MagicMock()
        page = session.get.return_value.__enter__.return_value
        page.text = '<button>Generate link</button>'
        with patch('link_resolver.browser_viking', return_value=('https://cdn/file', 'https://vikingfile.com/f/abc')) as browser:
            resolve_viking(session, 'https://vikingfile.com/f/abc')
        browser.assert_called_once()


if __name__ == '__main__':
    unittest.main()
