"""Cover discovery, validated image fetching, and a persistent local cache."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import os
import re
import tempfile
import threading
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from PIL import Image, UnidentifiedImageError
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


def image_candidates(container, base_url):
    """Prefer real/lazy cover sources over responsive thumbnails and placeholders."""
    candidates = []
    for img in container.find_all('img'):
        sources = []
        for attr in ('data-src', 'data-lazy-src', 'data-original', 'data-original-src'):
            sources.append(img.get(attr))
        for attr in ('data-srcset', 'data-lazy-srcset', 'srcset'):
            entries = []
            for part in (img.get(attr) or '').split(','):
                fields = part.strip().split()
                if fields:
                    size = re.search(r'[\d.]+', fields[-1]) if len(fields) > 1 else None
                    entries.append((float(size.group()) if size else 0, fields[0]))
            sources.extend(url for _, url in sorted(entries, reverse=True))
        sources.append(img.get('src'))
        for source in sources:
            if not source:
                continue
            url = urljoin(base_url, source.strip())
            path = urlparse(url).path.lower()
            if urlparse(url).scheme not in ('http', 'https'):
                continue
            if any(word in path for word in ('placeholder', 'spacer', 'blank.', 'loading.', 'lazyload.')):
                continue
            if url not in candidates:
                candidates.append(url)
    return candidates


def page_cover_candidates(soup, base_url):
    """Use a post's featured image/social metadata, avoiding navigation images."""
    candidates = []
    for selector in ('meta[property="og:image"]', 'meta[property="og:image:secure_url"]',
                     'meta[name="twitter:image"]', 'meta[property="twitter:image"]'):
        for tag in soup.select(selector):
            url = urljoin(base_url, tag.get('content') or '')
            if tag.get('content') and urlparse(url).scheme in ('http', 'https'):
                candidates.append(url)
    for selector in ('article .post-image', 'article .entry-thumbnail',
                     'article .post-thumbnail', 'article .entry-content', 'article'):
        container = soup.select_one(selector)
        if container:
            candidates.extend(image_candidates(container, base_url))
    return list(dict.fromkeys(candidates))


class CoverStore:
    MAX_BYTES = 12 * 1024 * 1024

    def __init__(self, cache_dir):
        self.cache_dir = Path(cache_dir)
        self._threads = threading.local()
        self._workers = threading.BoundedSemaphore(6)
        self._lock = threading.Lock()
        self._key_locks = {}

    def _session(self):
        if not hasattr(self._threads, 'session'):
            session = requests.Session()
            session.headers['User-Agent'] = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'
            retry = Retry(total=2, backoff_factor=0.4,
                          status_forcelist=(429, 500, 502, 503, 504),
                          allowed_methods=('GET',), respect_retry_after_header=False)
            session.mount('https://', HTTPAdapter(max_retries=retry))
            session.mount('http://', HTTPAdapter(max_retries=retry))
            self._threads.session = session
        return self._threads.session

    def _get(self, url, referer, limit):
        with self._session().get(url, headers={'Referer': referer},
                                 timeout=(5, 10), stream=True) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_content(65536):
                data.extend(chunk)
                if len(data) > limit:
                    raise ValueError('Cover response is too large')
            return bytes(data), response.url

    def fetch_page(self, page_url):
        return self._get(page_url, page_url, 3 * 1024 * 1024)

    @staticmethod
    def _image(data):
        # Decode the actual body: an HTTP 200 challenge page is not a cover.
        with Image.open(BytesIO(data)) as image:
            if image.width < 32 or image.height < 32:
                raise ValueError('Placeholder image')
            if image.width * image.height > 25_000_000:
                raise ValueError('Cover dimensions are too large')
            image.load()
            image.thumbnail((900, 1350))
            output = BytesIO()
            image.convert('RGB').save(output, 'JPEG', quality=88)
            return output.getvalue()

    def get(self, page_url, thumbnail_url=None):
        key = sha256(page_url.encode('utf-8')).hexdigest()
        path = self.cache_dir / f'{key}.jpg'
        with self._lock:
            key_lock = self._key_locks.setdefault(key, threading.Lock())
        with key_lock:
            try:
                data = path.read_bytes()
                self._image(data)
                return data
            except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
                pass

            with self._workers:
                tried = set()

                def fetch(url):
                    if not url or url in tried or urlparse(url).scheme not in ('http', 'https'):
                        return None
                    tried.add(url)
                    try:
                        data, _ = self._get(url, page_url, self.MAX_BYTES)
                        return self._image(data)
                    except (requests.RequestException, OSError, ValueError,
                            UnidentifiedImageError, Image.DecompressionBombError):
                        return None

                data = fetch(urljoin(page_url, thumbnail_url)) if thumbnail_url else None
                if data is None:
                    try:
                        body, final_url = self.fetch_page(page_url)
                        soup = BeautifulSoup(body, 'html.parser')
                        for url in page_cover_candidates(soup, final_url)[:8]:
                            data = fetch(url)
                            if data is not None:
                                break
                    except (requests.RequestException, ValueError):
                        pass
                if data is None:
                    return None  # Failures are never cached; Retry can recover later.

                # Cache failures (e.g. a read-only disk) must not prevent display.
                temporary = None
                try:
                    self.cache_dir.mkdir(parents=True, exist_ok=True)
                    with tempfile.NamedTemporaryFile(dir=self.cache_dir, delete=False) as file:
                        temporary = file.name
                        file.write(data)
                    os.replace(temporary, path)
                except OSError:
                    pass
                finally:
                    if temporary and os.path.exists(temporary):
                        try:
                            os.unlink(temporary)
                        except OSError:
                            pass
                return data
