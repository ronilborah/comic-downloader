"""Find preferred mirrors and resolve VikingFile's generated download button."""
import re
from difflib import SequenceMatcher
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup


def download_links(soup, page_url):
    return [mirror['url'] for mirror in download_mirrors(soup, page_url)]


def _edition_links(soup, title=None):
    """Separate metadata paragraphs so alternate editions never become mirrors."""
    boundaries = []
    for paragraph in soup.find_all(['p', 'h3', 'h4']):
        text = paragraph.get_text(' ', strip=True)
        if re.search(r'Language\s*:', text, re.I) and re.search(r'(Image\s*Format|Year)\s*:', text, re.I):
            label = re.split(r'Language\s*:', text, flags=re.I)[0].strip()
            if not label:
                previous = paragraph.find_previous(['p', 'h2', 'h3', 'h4'])
                label = previous.get_text(' ', strip=True) if previous else ''
            boundaries.append((paragraph, label))
    if not boundaries:
        return soup.find_all('a', href=True)
    indices = {id(node): index for index, (node, _) in enumerate(boundaries)}
    groups = [[] for _ in boundaries]
    current = None
    for node in soup.descendants:
        if id(node) in indices:
            current = indices[id(node)]
        if current is not None and getattr(node, 'name', None) == 'a' and node.get('href'):
            groups[current].append(node)
    def normalized(value):
        value = re.sub(r'\((?:19|20)\d{2}(?:\s*[-–]\s*\d{4})?\)', '', value)
        return ' '.join(re.findall(r'\w+', value.casefold()))
    chosen = 0
    if title:
        def variants(value):
            value = normalized(value)
            return {word for word in ('noir', 'facsimile', 'webp') if word in value.split()}
        eligible = [index for index, (_, label) in enumerate(boundaries) if variants(label) == variants(title)]
        if not eligible:
            return []
        chosen = eligible[0]
        scores = [SequenceMatcher(None, normalized(title), normalized(label)).ratio() for _, label in boundaries]
        best = max(eligible, key=scores.__getitem__)
        if scores[best] >= .8:
            chosen = best
    return groups[chosen]


def download_mirrors(soup, page_url, title=None):
    """Match the legacy button first, image buttons second, VikingFile last.

    Retain the mirror label: GetComics often hides host URLs behind /dls/.
    A Download Now button always gets a normal HTTP attempt before any resolver.
    """
    direct, images, viking, pixeldrain = [], [], [], []
    for anchor in _edition_links(soup, title):
        label = ' '.join([anchor.get_text(' ', strip=True), anchor.get('title', ''),
                          *[img.get('alt', '') for img in anchor.find_all('img')]]).lower()
        url = urljoin(page_url, anchor['href'])
        if urlsplit(url).scheme not in ('https', 'http'):
            continue
        button_label = ' '.join((anchor.get_text(' ', strip=True) + ' ' + anchor.get('title', '')).lower().split())
        if 'download now' in button_label:
            direct.append(dict(url=url, kind='direct'))
        elif 'viking' in label or is_viking(url):
            viking.append(dict(url=url, kind='viking'))
        elif 'pixeldrain' in label or (urlsplit(url).hostname or '').lower() in ('pixeldrain.com', 'www.pixeldrain.com'):
            pixeldrain.append(dict(url=url, kind='pixeldrain'))
        elif any('download' in img.get('alt', '').lower() for img in anchor.find_all('img')):
            images.append(dict(url=url, kind='direct'))
    mirrors, seen = [], set()
    # Legacy behavior chooses one primary button, or an image button when absent.
    # Extra Download Now buttons may be variants, rather than equivalent mirrors.
    for mirror in (direct[:1] or images[:1]) + viking[:1] + pixeldrain[:1]:
        if (mirror['url'], mirror['kind']) not in seen:
            mirrors.append(mirror)
            seen.add((mirror['url'], mirror['kind']))
    return mirrors


def resolve_mediafire(session, url, referer):
    """Follow the host's file button when the listing links to a landing page."""
    with session.get(url, headers={'Referer': referer}, stream=True, timeout=(10, 30)) as response:
        response.raise_for_status()
        if 'attachment' in response.headers.get('Content-Disposition', '').lower():
            return response.url, referer
        if 'text/html' not in response.headers.get('Content-Type', '').lower():
            return response.url, referer
        soup = BeautifulSoup(response.text, 'html.parser')
        button = soup.select_one('a#downloadButton[href]')
        if button:
            href = urljoin(response.url, button['href'])
            if urlsplit(href).scheme in ('http', 'https') and href != response.url:
                return href, response.url
        raise ValueError(f'MediaFire requires a browser to finish this download: {response.url}')


def resolve_pixeldrain(session, url, referer):
    """Use the public file-download API after following the listing's redirect."""
    with session.get(url, stream=True, timeout=(10, 30), headers={'Referer': referer}) as response:
        response.raise_for_status()
        landing = response.url
    parsed = urlsplit(landing)
    if parsed.hostname not in ('pixeldrain.com', 'www.pixeldrain.com'):
        raise ValueError('Pixeldrain mirror did not resolve to a Pixeldrain file')
    match = re.fullmatch(r'/u/([A-Za-z0-9_-]+)/?', parsed.path)
    if match:
        return f'https://pixeldrain.com/api/file/{match[1]}?download', landing
    if re.fullmatch(r'/api/file/[A-Za-z0-9_-]+', parsed.path):
        return landing, landing
    raise ValueError('Pixeldrain mirror is a file list or unavailable page; choose the file on the source page')


class MirrorsExhausted(ValueError):
    def __init__(self, message, retryable=False):
        super().__init__(message)
        self.retryable = retryable


def is_viking(url):
    host = (urlsplit(url).hostname or '').lower()
    return host in ('vikingfile.com', 'www.vikingfile.com', 'vik1ngfile.site', 'www.vik1ngfile.site')


def resolve_viking(session, url):
    """Follow normal HTML download links first; use a browser for JavaScript buttons."""
    with session.get(url, timeout=(10, 30)) as page:
        if page.status_code == 403:
            return browser_viking(session, url)
        page.raise_for_status()
        soup = BeautifulSoup(page.text, 'html.parser')
        for anchor in soup.find_all('a', href=True):
            label = anchor.get_text(' ', strip=True).lower()
            href = urljoin(page.url, anchor['href'])
            if ('download' in label or anchor.has_attr('download')) and href != page.url and urlsplit(href).scheme in ('https', 'http'):
                return href, page.url
    return browser_viking(session, url)


def browser_viking(session, url):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise ValueError('VikingFile needs browser support. Install the project dependencies with python -m pip install -r requirements.txt.') from exc
    with sync_playwright() as playwright:
        # Chrome avoids a separate browser download when already installed.
        try:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
        except Exception:
            try:
                browser = playwright.chromium.launch(headless=True)
            except Exception as exc:
                raise ValueError('VikingFile needs Chrome, or Playwright Chromium. Install Google Chrome and retry.') from exc
        try:
            context = browser.new_context(accept_downloads=True)
            page = context.new_page()
            page.goto(url, wait_until='domcontentloaded', timeout=60000)
            # Never click advertisements or arbitrary page elements.
            button = page.get_by_role('button', name=re.compile(r'^(generate\s+(download\s+)?link|download(\s+(now|file))?)(\s*\([^)]*\))?$', re.I))
            link = page.get_by_role('link', name=re.compile(r'^download(\s+(now|file))?$', re.I))
            for step in range(3):
                target = button.first if button.count() else link.first
                if not target.count():
                    # Give asynchronously generated controls time to arrive.
                    page.get_by_text(re.compile(r'^(generate.*link|download( now| file)?)$', re.I)).first.wait_for(timeout=30000)
                    target = button.first if button.count() else link.first
                from playwright.sync_api import TimeoutError as BrowserTimeout
                try:
                    with page.expect_download(timeout=10000) as event:
                        target.click(timeout=30000)
                except BrowserTimeout:
                    # Generate-link buttons reveal a second control instead of a download.
                    if step < 2:
                        if link.count() and link.first.is_visible():
                            button = link
                        continue
                    raise ValueError('VikingFile did not offer a downloadable file; check the page manually')
                download = event.value
                result = download.url
                download.cancel()
                for cookie in context.cookies():
                    session.cookies.set(cookie['name'], cookie['value'], domain=cookie['domain'], path=cookie['path'])
                session.headers['User-Agent'] = page.evaluate('navigator.userAgent')
                return result, page.url
            raise ValueError('VikingFile did not generate a download link')
        except Exception as exc:
            raise ValueError(f'VikingFile could not generate a download link: {exc}') from exc
        finally:
            browser.close()
