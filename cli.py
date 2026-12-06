import argparse
import os
import json
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin
import sys
import re
import concurrent.futures
import zipfile
import tempfile
from pathlib import Path
from datetime import datetime
import threading
import csv
from hashlib import sha256
import time
from urllib.parse import urlsplit

from cover_picker import browse_covers
from covers import image_candidates
from comic_metadata import classify_title, title_metadata, organize_results, listing_key
from download_support import validate_comic, unwrap_comic
from pdf_writer import write_image_pdf
from run_presets import load_presets, save_preset, preset_matches, preset_queries, clean_queries
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from rich.console import Console
from rich.table import Table
from rich.text import Text
from rich.progress import (
    Progress, BarColumn, DownloadColumn,
    TransferSpeedColumn, TimeRemainingColumn, TextColumn
)

console = Console()

HEADERS    = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}
HISTORY_FILE = Path.home() / ".comic_downloader_history.json"
_history_lock = threading.RLock()
_download_lock = threading.Lock()
_download_locks = {}
_pdf_conversion_lock = threading.Lock()

# Each worker reuses its own connections without sharing mutable session state.
_search_threads = threading.local()


def search_session():
    """Use independent retrying sessions for concurrent search-page requests."""
    if not hasattr(_search_threads, 'session'):
        session = requests.Session()
        session.headers.update(HEADERS)
        retry = Retry(total=2, backoff_factor=0.5, status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=('GET',), respect_retry_after_header=False)
        session.mount('https://', HTTPAdapter(max_retries=retry))
        session.mount('http://', HTTPAdapter(max_retries=retry))
        _search_threads.session = session
    return _search_threads.session

# ── History ────────────────────────────────────────────────────────────────────

def load_history() -> list:
    """Load download history from disk."""
    if HISTORY_FILE.exists():
        try:
            data = json.loads(HISTORY_FILE.read_text(encoding='utf-8'))
            return [entry for entry in data if isinstance(entry, dict)] if isinstance(data, list) else []
        except Exception:
            return []
    return []

def save_history(history: list):
    """Persist history to disk."""
    temporary = None
    with _history_lock:
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=HISTORY_FILE.parent,
                                             delete=False) as file:
                temporary = file.name
                json.dump(history, file, indent=2)
            os.replace(temporary, HISTORY_FILE)
        except Exception as e:
            console.print(f"[yellow][!] Could not save history: {e}[/yellow]")
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)

def add_to_history(title: str, url: str, filename: str, dest: str, size_bytes: int):
    """Append a completed download entry to history."""
    with _history_lock:
        history = [entry for entry in load_history() if not (
            entry.get('url') == url and entry.get('dest') == str(Path(dest).expanduser().resolve()))]
        history.append({
            'title': title, 'url': url, 'filename': filename,
            'dest': str(Path(dest).expanduser().resolve()),
            'date': datetime.now().strftime('%Y-%m-%d %H:%M'),
            'size_mb': round(size_bytes / 1_048_576, 2) if size_bytes else 0,
        })
        save_history(history)


def owned_urls():
    """A history record counts as owned only while its file exists and is nonempty."""
    owned = set()
    for entry in load_history():
        try:
            path = Path(entry['dest']).expanduser() / entry['filename']
            if path.is_file() and path.stat().st_size > 0 and not path.name.endswith('.part'):
                owned.add(entry['url'])
        except (KeyError, OSError, TypeError):
            pass
    return owned

def show_history(limit: int = 30):
    """Display the last N downloads in a rich table."""
    history = load_history()
    if not history:
        console.print("[yellow]No download history yet.[/yellow]")
        return

    recent = list(reversed(history))[:limit]

    table = Table(title="Past Downloads", show_lines=True, border_style="dim")
    table.add_column("#",        style="dim",     width=4,  justify="right")
    table.add_column("Title",    style="cyan",    no_wrap=False)
    table.add_column("File",     style="green",   no_wrap=True)
    table.add_column("Size",     style="magenta", justify="right")
    table.add_column("Date",     style="yellow")

    for i, entry in enumerate(recent, start=1):
        table.add_row(
            str(i),
            Text(entry.get("title", "—")),
            Text(entry.get("filename", "—")),
            f"{entry.get('size_mb', 0):.1f} MB",
            entry.get("date",     "—"),
        )

    console.print(table)
    console.print(
        f"[dim]Showing last {len(recent)} of {len(history)} downloads. "
        f"History file: {HISTORY_FILE}[/dim]"
    )

def clear_history():
    """Wipe all download history."""
    save_history([])
    console.print("[green][+] History cleared.[/green]")

# ── Search / parsing ───────────────────────────────────────────────────────────

def parse_articles(soup, base_url='https://getcomics.org/') -> list:
    """Extract comic titles, links, and cover images from a soup object."""
    results = []
    for article in soup.find_all('article'):
        h1 = article.find(['h1', 'h2', 'h3'], class_=re.compile(r'(post|entry)-title')) or article.find(['h1', 'h2', 'h3'])
        cover_container = article.select_one('.post-image, .entry-thumbnail, .post-thumbnail') or article
        candidates = image_candidates(cover_container, base_url)
        img_url = candidates[0] if candidates else None

        if h1:
            a_tag = h1.find('a')
            if a_tag and a_tag.has_attr('href'):
                results.append((a_tag.text.strip(), urljoin(base_url, a_tag['href']), img_url))
    return results

def fetch_single_page_results(query: str, page: int) -> list:
    """Fetch and parse one search-result page."""
    url = f"https://getcomics.org/page/{page}/?s={requests.utils.quote(query)}"
    with search_session().get(url, timeout=(5, 15)) as r:
        r.raise_for_status()
        return parse_articles(BeautifulSoup(r.text, 'html.parser'), r.url)

def search_comics_all(query: str, page_pool=None) -> list:
    """
    Search getcomics.org and return all results across every pagination page,
    fetching pages 2+ concurrently.
    """
    first_url = f"https://getcomics.org/?s={requests.utils.quote(query)}"
    response = search_session().get(first_url, timeout=(5, 15))
    try:
        # WordPress can return 404 for a search with zero matches.
        if response.status_code == 404:
            return []
        response.raise_for_status()
        soup = BeautifulSoup(response.text, 'html.parser')
        results = parse_articles(soup, response.url)
    finally:
        response.close()
    page_results = {1: results}

    # Detect total page count
    max_page = 1
    for a in soup.find_all('a', class_='page-numbers'):
        text = a.text.replace(',', '').strip()
        if text.isdigit():
            max_page = max(max_page, int(text))
        page_link = re.search(r'/page/(\d+)(?:/|\?|$)|[?&]paged=(\d+)', a.get('href', ''))
        if page_link:
            max_page = max(max_page, int(page_link.group(1) or page_link.group(2)))

    if max_page > 1:
        if page_pool is None:
            with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
                return _remaining_pages(query, max_page, page_results, pool)
        return _remaining_pages(query, max_page, page_results, page_pool)
    return organize_results(results)


def _remaining_pages(query, max_page, page_results, pool):
    failed_pages = []
    futures = {pool.submit(fetch_single_page_results, query, page): page for page in range(2, max_page + 1)}
    for future in concurrent.futures.as_completed(futures):
        try:
            page_results[futures[future]] = future.result()
        except requests.RequestException:
            failed_pages.append(futures[future])
    if failed_pages:
        pages = ', '.join(map(str, sorted(failed_pages)))
        console.print(Text(f'{query} — could not fetch pages {pages}. Showing the available results.', style='yellow'))
    results = [item for page in sorted(page_results) for item in page_results[page]]
    return organize_results(results)

# ── Filename / PDF helpers ─────────────────────────────────────────────────────

def sanitize_filename(name: str) -> str:
    """Remove characters that are invalid in filenames."""
    return re.sub(r'[\\/*?:"<>|\x00-\x1f]', "", name).strip(' .')


def edition_basename(dest, base, url):
    """Keep distinct listings with the same printable title in distinct files."""
    for entry in load_history():
        if entry.get('dest') != str(dest) or not entry.get('filename') or not entry.get('url'):
            continue
        if (Path(entry['filename']).stem.casefold() == base.casefold()
                and listing_key(entry['url']) != listing_key(url)):
            suffix = sha256(listing_key(url).encode()).hexdigest()[:12]
            return f'{base} ({suffix})'
    return base

def convert_to_pdf(archive_path: str):
    # Keep download threads concurrent while avoiding multiple large raster sets.
    with _pdf_conversion_lock:
        try:
            return _convert_to_pdf(archive_path)
        except Exception as exc:
            console.print(f'[red][!] PDF conversion failed; archive preserved: {exc}[/red]')
            return None


def _convert_to_pdf(archive_path: str, _depth=0):
    """Convert a CBZ/CBR/ZIP archive to a PDF, then delete the original."""
    archive_path = unwrap_comic(Path(archive_path))
    if _depth > 3:
        raise ValueError('Comic archives are nested too deeply')
    if archive_path.suffix.lower() == '.pdf':
        return archive_path
    ext = archive_path.suffix.lower()
    if ext not in ('.zip', '.cbz', '.cbr', '.rar'):
        return

    console.print(f"[*] Converting [bold]{archive_path.name}[/bold] to PDF...")

    try:
        from PIL import Image
    except ImportError:
        console.print("[red][!] Pillow is required for PDF conversion. Run: pip install Pillow[/red]")
        return

    with tempfile.TemporaryDirectory() as temp_dir:
        if ext in ('.zip', '.cbz'):
            try:
                with zipfile.ZipFile(archive_path, 'r') as zf:
                    zf.extractall(temp_dir)
            except Exception as e:
                console.print(f"[red][!] Failed to extract {archive_path.name}: {e}[/red]")
                return
        elif ext in ('.cbr', '.rar'):
            try:
                import rarfile, shutil
                if shutil.which("unar"):
                    rarfile.UNAR_TOOL = "unar"
                    rarfile.tool_setup(unrar=False, unar=True, force=True)
                with rarfile.RarFile(archive_path, 'r') as rf:
                    rf.extractall(temp_dir)
            except ImportError:
                console.print("[red][!] rarfile required for .cbr. Run: pip install rarfile[/red]")
                return
            except Exception as e:
                console.print(f"[red][!] Failed to extract {archive_path.name}: {e}[/red]")
                return

        image_files, nested_comics = [], []
        for root, _, files in os.walk(temp_dir):
            for file in files:
                if file.startswith('.') or '__MACOSX' in Path(root).parts:
                    continue
                if file.lower().endswith(('.png', '.jpg', '.jpeg', '.webp', '.bmp', '.gif')):
                    image_files.append(os.path.join(root, file))
                elif file.lower().endswith(('.cbz', '.cbr', '.zip', '.rar', '.pdf')):
                    nested_comics.append(Path(root) / file)

        if nested_comics and not image_files:
            from folder_merge import natural_key
            from pdf_merge import merge_pdfs
            # An issue bundle contains archives instead of loose image pages.
            # Its sources are temporary copies; a failed conversion preserves the bundle.
            converted_parts = []
            for nested in sorted(nested_comics, key=natural_key):
                pdf = nested if nested.suffix.lower() == '.pdf' else _convert_to_pdf(nested, _depth + 1)
                if pdf is None:
                    raise ValueError(f'Could not convert bundled issue {nested.name}')
                converted_parts.append(pdf)
            output = archive_path.with_suffix('.pdf')
            with tempfile.TemporaryDirectory(dir=output.parent, prefix='.bundle-merge-') as scratch:
                temporary = Path(scratch) / 'bundle.pdf'
                merge_pdfs(converted_parts, temporary)
                os.replace(temporary, output)
            archive_path.unlink()
            return output

        if not image_files:
            console.print("[red][!] No images found in archive.[/red]")
            return

        def natural_sort_key(s):
            return [int(t) if t.isdigit() else t.lower() for t in re.split('([0-9]+)', s)]

        image_files.sort(key=natural_sort_key)
        console.print(f"[dim][*] Compiling {len(image_files)} images into PDF...[/dim]")

        partial_pdf = None
        try:
            pdf_path = archive_path.with_suffix('.pdf')
            if image_files:
                partial_pdf = pdf_path.with_name(pdf_path.name + '.part')
                write_image_pdf(image_files, partial_pdf)
                if not validate_comic(partial_pdf):
                    raise ValueError('PDF conversion produced an incomplete file')
                os.replace(partial_pdf, pdf_path)
                console.print(f"[green][+] PDF created:[/green] {pdf_path.name}")
                try:
                    os.remove(archive_path)
                    console.print(f"[dim][*] Deleted original archive: {archive_path.name}[/dim]")
                except Exception as e:
                    console.print(f"[yellow][!] Could not delete archive: {e}[/yellow]")
                return pdf_path
        except Exception as e:
            console.print(f"[red][!] Failed to create PDF: {e}[/red]")
        finally:
            if partial_pdf is not None:
                partial_pdf.unlink(missing_ok=True)

# ── Download ───────────────────────────────────────────────────────────────────

class ConversionError(ValueError):
    """A preserved archive can be converted again without redownloading it."""


def _download_file(url, dest_folder, title, progress, task_id, fmt, source=None):
    dest = Path(dest_folder).expanduser().resolve()
    dest.mkdir(parents=True, exist_ok=True)
    out = progress.console if progress else console
    from link_resolver import download_mirrors, resolve_viking, resolve_pixeldrain, resolve_mediafire, MirrorsExhausted
    from network_download import transfer
    page_url = url
    history_url = url
    filename_title = title
    if source:
        if source['kind'] == 'browser':
            import webbrowser
            try:
                opened = webbrowser.open_new_tab(source['url'])
            except (OSError, webbrowser.Error):
                opened = False
            action = 'Finish this download in' if opened else 'Open this link to download with'
            out.print(Text(f"{title} — {action} {source['label']}: {source['url']}", style='yellow'))
            return dict(status='manual', title=title, url=url)
        links = [source]
        if source.get('variant'):
            filename_title = source['variant']
            edition_id = sha256(filename_title.encode()).hexdigest()[:12]
            history_url = url.split('#')[0] + '#edition-' + edition_id
    else:
        with search_session().get(url, timeout=(5, 15)) as page:
            page.raise_for_status()
            soup = BeautifulSoup(page.text, 'html.parser')
            page_url = page.url
        links = download_mirrors(soup, page_url, title)
    if not links:
        raise MirrorsExhausted('No Download Now, VikingFile, or Pixeldrain link found for this edition. Open the source page to check available hosts.')
    base = sanitize_filename(filename_title or Path(urlsplit(url).path).stem or 'downloaded_file') or 'downloaded_file'
    with _download_lock:
        lock = _download_locks.setdefault((dest, base.casefold()), threading.Lock())
    with lock:
        base = edition_basename(dest, base, url)
        errors, retryable = [], False
        path = None
        for index, mirror in enumerate(links):
            link, kind = mirror['url'], mirror['kind']
            try:
                # The original direct request sent no Referer. Resolve VikingFile
                # only after direct candidates have failed (or none were listed).
                name = source['label'] if source else {'direct': 'Download Now', 'viking': 'VikingFile fallback', 'pixeldrain': 'Pixeldrain fallback'}[kind]
                out.print(Text(f'{base} — trying {name}…', style='dim'))
                if kind == 'viking':
                    full_url, referer = resolve_viking(search_session(), link)
                elif kind == 'mediafire':
                    full_url, referer = resolve_mediafire(search_session(), link, page_url)
                elif kind == 'pixeldrain':
                    full_url, referer = resolve_pixeldrain(search_session(), link, page_url)
                else:
                    full_url, referer = link, None
                def update(count, total):
                    if progress and task_id is not None:
                        progress.update(task_id, total=total, completed=count, description=base[:50])
                path = transfer(search_session(), full_url, dest / base, source=link,
                                referer=referer, fmt=fmt, update=update,
                                notice=lambda message: out.print(Text(message, style='yellow')))
                break
            except (requests.RequestException, ValueError) as exc:
                status = getattr(getattr(exc, 'response', None), 'status_code', None)
                retryable |= isinstance(exc, requests.RequestException) and status not in (400, 401, 403, 404, 410, 451)
                errors.append(f'{name}: {exc}')
                if index + 1 < len(links):
                    out.print(Text(f'{name} failed; trying the next mirror.', style='yellow'))
        if path is None:
            raise MirrorsExhausted('; '.join(errors), retryable=retryable)
        final = unwrap_comic(path, fmt)
        if fmt == 'pdf' and final.suffix.lower() != '.pdf':
            converted = convert_to_pdf(final)
            if not converted:
                add_to_history(filename_title or base, history_url, final.name, str(dest), final.stat().st_size)
                raise ConversionError('Archive downloaded, but PDF conversion failed; the archive is preserved')
            final = Path(converted)
        add_to_history(filename_title or base, history_url, final.name, str(dest), final.stat().st_size)
        out.print(Text(f'Downloaded: {final.name}', style='green'))
        return dict(status='downloaded', url=url, title=title or base, path=str(final))


def download_file(url, dest_folder, title=None, progress=None, task_id=None, fmt='pdf', source=None):
    """Always download anew; only validated completed files replace existing copies."""
    if progress is None:
        with Progress(TextColumn('{task.description}', style='bold cyan', markup=False), BarColumn(), DownloadColumn(),
                      TransferSpeedColumn(), TimeRemainingColumn(), console=console) as own:
            tid = own.add_task((title or 'Downloading')[:48], total=None)
            return download_file(url, dest_folder, title, own, tid, fmt, source)
    out = progress.console if progress else console
    error = ''
    try:
        for attempt in range(3):
            try:
                return _download_file(url, dest_folder, title, progress, task_id, fmt, source)
            except ConversionError as exc:
                error = str(exc)
                break
            except (requests.RequestException, OSError, ValueError) as exc:
                error = str(exc)
                from link_resolver import MirrorsExhausted
                if isinstance(exc, MirrorsExhausted) and not exc.retryable:
                    break
                if attempt < 2:
                    out.print(Text(f'Retrying {title or url} ({attempt + 1}/2): {error}', style='yellow'))
                    if isinstance(exc, requests.RequestException):
                        time.sleep(2 ** (attempt + 1))
        out.print(Text(f'Failed: {title or url} — {error}', style='red'))
        return dict(status='failed', url=url, title=title or url, error=error)
    finally:
        if progress and task_id is not None:
            progress.update(task_id, description=(title or url)[:40])
            progress.stop_task(task_id)


def download_many(items, dest_folder, max_workers=3, fmt='pdf', sources=None):
    """Download a selection and return explicit outcomes, including failed items."""
    results = []
    with Progress(TextColumn('{task.description}', style='bold cyan', markup=False), BarColumn(), DownloadColumn(),
                  TransferSpeedColumn(), TimeRemainingColumn(), console=console) as progress:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {}
            for title, url, _ in items:
                tid = progress.add_task(title[:48], total=None)
                future = executor.submit(download_file, url, dest_folder, title, progress, tid, fmt, (sources or {}).get(url))
                futures[future] = (title, url)
            for future in concurrent.futures.as_completed(futures):
                title, url = futures[future]
                try:
                    results.append(future.result())
                except Exception as exc:
                    results.append(dict(status='failed', title=title, url=url, error=str(exc)))
    counts = {status: sum(result['status'] == status for result in results)
              for status in ('downloaded', 'failed')}
    console.print(f"Downloads: {counts['downloaded']} completed, {counts['failed']} failed.")
    manual = sum(result['status'] == 'manual' for result in results)
    if manual:
        console.print(f'{manual} to finish on the selected host in your browser.')
    for result in results:
        if result['status'] == 'failed':
            console.print(Text(f"  {result['title']} — {result['error']}", style='red'))
    return results


FORMATS = ('pdf', 'cbz', 'cbr', 'zip', 'native')
TYPES = ('all', 'single', 'collection')


def search_list(queries, settings, owned):
    """Collect stable, globally numbered matches in the user's search order."""
    rows, origins = [], {}
    failed = False
    console.print(Text('Searching for ' + ' · '.join(queries), style='bold'))
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pages, \
         concurrent.futures.ThreadPoolExecutor(max_workers=3) as searches:
        jobs = [(query, searches.submit(search_comics_all, query, pages)) for query in queries]
        for query, job in jobs:
            try:
                results = job.result()
            except requests.RequestException as exc:
                console.print(Text(f'{query} — search failed: {exc}', style='red'))
                failed = True
                continue
            table = Table(title=Text(query, style='bold cyan'), title_justify='left', box=None)
            table.add_column('#', justify='right', style='cyan')
            table.add_column('Comic')
            table.add_column('Type', style='dim')
            table.add_column('Library', style='green')
            duplicates = 0
            for item in results:
                title, url, _ = item
                kind = classify_title(title)
                if settings['type'] != 'all' and kind != settings['type']:
                    continue
                if not preset_matches(item, settings, owned):
                    continue
                key = listing_key(url)
                if key in origins:
                    duplicates += 1
                    continue
                origins[key] = query
                rows.append(item)
                table.add_row(str(len(rows)), Text(title), kind, 'Downloaded' if key in owned else '—')
            if table.row_count:
                console.print(table)
            elif not duplicates:
                console.print(Text(f'{query} — no matches with these settings.', style='yellow'))
            if duplicates:
                console.print(Text(f'{query} — {duplicates} already listed above.', style='dim'))
    return rows, origins, failed


def pick_rows(choice, rows, owned):
    if choice == 'all':
        return list(rows)
    if choice == 'new':
        return [item for item in rows if listing_key(item[1]) not in owned]
    indexes = set()
    for part in choice.split(','):
        match = re.fullmatch(r'\s*([0-9]+)(?:\s*-\s*([0-9]+))?\s*', part)
        if not match:
            raise ValueError('Use numbers or ranges, for example 1,3-5.')
        start = int(match[1])
        end = int(match[2] or start)
        if not 1 <= start <= end <= len(rows):
            raise ValueError(f'Choose numbers from 1 to {len(rows)}, with ranges in ascending order.')
        indexes.update(range(start - 1, end))
    return [rows[index] for index in sorted(indexes)]


def store_list(name, queries, settings, *, replace=False):
    saved = save_preset(dict(settings, name=name, queries=queries), replace=replace)
    console.print(Text(f'Saved “{saved["name"]}” — ' + ' · '.join(saved['queries']), style='green'))


def review(rows, queries, settings, owned, first_line=None):
    console.print('Pick issues by number (1,3-5), all, or new for missing downloads.')
    console.print('To keep this search, type save NAME. To follow specific series, type follow 1,3.')
    while True:
        raw = first_line if first_line is not None else input('Selection (q to cancel) > ')
        first_line = None
        raw = raw.strip()
        if not raw:
            continue
        command, _, argument = raw.partition(' ')
        command = command.lower()
        if command in ('q', 'quit', 'exit'):
            return []
        try:
            if command == 'save':
                store_list(argument, queries, settings)
                continue
            if command == 'follow':
                sample = pick_rows(argument.lower(), rows, owned)
                if not sample:
                    raise ValueError('Choose an issue from each series you want to follow.')
                series = {}
                for title, _, _ in sample:
                    meta = title_metadata(title)
                    series[meta['group_key']] = meta['series']
                console.print(Text('Following series — ' + ' · '.join(dict.fromkeys(series.values()))))
                name = input('Preset name (Enter to cancel) > ').strip()
                if name:
                    store_list(name, list(series.values()), dict(settings, series_keys=list(series)))
                continue
            chosen = pick_rows(raw.lower(), rows, owned)
        except (ValueError, OSError) as exc:
            console.print(Text(str(exc), style='yellow'))
            continue
        if not chosen:
            console.print('All matching comics are already downloaded.')
            return []
        console.print(Text(f'\n{len(chosen)} selected · {settings["format"]} · {settings["dest"]}', style='bold'))
        for title, _, _ in chosen:
            console.print(Text('  ' + title))
        confirm = input('Download this selection? [Y/n/q] ').strip().lower()
        if confirm in ('', 'y', 'yes'):
            return chosen
        if confirm in ('q', 'quit'):
            return []


def run_search(queries, settings, *, automatic=None, retry=False):
    owned = {listing_key(url) for url in owned_urls()}
    rows, origins, failed_search = search_list(queries, settings, owned)
    if not rows:
        return not failed_search
    missing = sum(listing_key(item[1]) not in owned for item in rows)
    console.print(Text(f'{len(rows)} matches · {missing} missing from your library', style='bold'))
    if automatic:
        chosen = pick_rows(automatic, rows, owned)
        if not chosen:
            console.print('All matching comics are already downloaded.')
    else:
        history = [title_metadata(entry['title']) for entry in load_history()
                   if isinstance(entry.get('title'), str) and listing_key(entry.get('url') or '') in owned]
        selection, first_line = browse_covers(rows, queries, origins, settings, owned, history, console)
        if selection is None:
            chosen = review(rows, queries, settings, owned, first_line)
        else:
            indices, overrides = selection
            settings = dict(settings, **overrides)
            chosen = [rows[i - 1] for i in indices]
    while chosen:
        console.print(Text(f'Downloading {len(chosen)} · {settings["format"]} · {settings["dest"]}', style='bold'))
        download_options = dict(fmt=settings['format'])
        if settings.get('sources'):
            download_options['sources'] = settings['sources']
        outcomes = download_many(chosen, settings['dest'], **download_options)
        failures = [item for item in outcomes if item['status'] == 'failed']
        if not failures:
            break
        if not retry or input('Retry the failed downloads? [y/N] ').strip().lower() not in ('y', 'yes'):
            return False
        chosen = [(item['title'], item['url'], None) for item in failures]
    return not failed_search


def show_presets(presets):
    if not presets:
        console.print('No saved presets yet. Start a search and type save NAME at the selection prompt.')
        return []
    names = sorted(presets, key=str.casefold)
    table = Table(title='Saved presets', title_justify='left', box=None)
    for label in ('#', 'Name', 'Search titles'):
        table.add_column(label)
    for index, name in enumerate(names, 1):
        table.add_row(str(index), Text(name), Text(' · '.join(preset_queries(presets[name]))))
    console.print(table)
    return names


def parse_titles(line):
    try:
        return clean_queries(next(csv.reader([line], skipinitialspace=True, strict=True)))
    except csv.Error as exc:
        raise ValueError('Separate titles with commas. Put a title containing a comma in double quotes.') from exc


def edit_settings(settings):
    dest = input(f'Download folder [{settings["dest"]}] > ').strip() or settings['dest']
    fmt = input(f'Format ({", ".join(FORMATS)}) [{settings["format"]}] > ').strip().lower() or settings['format']
    kind = input(f'Issue type ({", ".join(TYPES)}) [{settings["type"]}] > ').strip().lower() or settings['type']
    if fmt not in FORMATS or kind not in TYPES:
        raise ValueError('Unknown format or issue type. Settings were kept.')
    return dict(dest=dest, format=fmt, type=kind)


def interactive_mode(settings):
    console.print('Comic Downloader', style='bold cyan')
    actions = {
        '1': ('search', 'Search comics'),
        '2': ('presets', 'Open a saved preset'),
        '3': ('url', 'Download from a URL'),
        '4': ('history', 'View download history'),
        '5': ('settings', 'Download settings'),
        '6': ('merge', 'Merge issue folders'),
        '0': ('quit', 'Quit'),
    }
    while True:
        console.print('\nWhat would you like to do?', style='bold')
        for number, (_, label) in actions.items():
            console.print(f'  {number}  {label}')
        raw = input('Choose an action [1] > ').strip()
        command = actions.get(raw or '1', (raw.lower(), ''))[0]
        try:
            if command in ('q', 'quit', 'exit'):
                return
            if command == 'search':
                titles = input('Comic titles (separate with commas) > ').strip()
                if titles:
                    run_search(parse_titles(titles), settings, retry=True)
                continue
            if command == 'help':
                console.print('Enter titles to search, or choose a command:')
                console.print('  presets             Browse and open saved lists')
                console.print('  preset NAME         Search a saved list')
                console.print('  save                Create a named list of search titles')
                console.print('  settings            Change folder, format and issue type')
                console.print('  history             Show recent downloads')
                console.print('  clear-history       Clear download history')
                console.print('  url URL             Download a comic page directly')
                console.print('  merge FOLDER        Create issue PDFs from a folder')
                console.print('  q                   Quit')
                continue
            if command == 'settings':
                settings = edit_settings(settings)
                continue
            if command == 'save':
                queries = parse_titles(input('Comic titles, separated by commas > '))
                store_list(input('Preset name > '), queries, settings)
                continue
            if command == 'presets' or command.startswith('preset '):
                presets = load_presets()
                if command == 'presets':
                    names = show_presets(presets)
                    if not names:
                        continue
                    value = input('Open preset number (Enter to go back) > ').strip()
                    if not value:
                        continue
                    if not value.isdecimal() or not 1 <= int(value) <= len(names):
                        raise ValueError('Choose a number from the preset list.')
                    name = names[int(value) - 1]
                else:
                    name = raw[7:].strip()
                if name not in presets:
                    raise ValueError('Preset not found. Type presets to see saved lists.')
                saved = presets[name]
                run_search(preset_queries(saved), dict(settings, **saved), retry=True)
            elif command == 'history':
                show_history()
            elif command == 'clear-history':
                if input('Clear download history? [y/N] ').strip().lower() in ('y', 'yes'):
                    clear_history()
            elif command == 'merge' or command.startswith('merge '):
                from folder_merge import interactive_merge
                path = raw[6:].strip() or input('Folder to merge > ').strip()
                if path:
                    interactive_merge(path)
            elif command == 'url' or command.startswith('url '):
                url = raw[4:].strip() or input('Comic page URL > ').strip()
                if url:
                    download_file(url, settings['dest'], fmt=settings['format'])
            else:
                run_search(parse_titles(raw), settings, retry=True)
        except (ValueError, OSError) as exc:
            console.print(Text(str(exc), style='red'))


def main():
    parser = argparse.ArgumentParser(description='Search for comics, pick issues, and download one batch in the terminal.',
                                     epilog='Run without arguments for the interactive prompt.')
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('url', nargs='?', help='Download this comic page directly.')
    actions.add_argument('-s', '--search', action='extend', nargs='+', metavar='TITLE',
                         help='One or more titles. Quote multi-word titles. You can repeat -s.')
    actions.add_argument('--preset', metavar='NAME', help='Run a saved list with fresh search results.')
    actions.add_argument('--presets', action='store_true', help='List saved presets and their search titles.')
    actions.add_argument('--history', action='store_true', help='Show recent downloads.')
    actions.add_argument('--clear-history', action='store_true', help='Clear download history.')
    actions.add_argument('--merge-folders', nargs='+', metavar='FOLDER', help='Merge local issue pages into PDFs.')
    parser.add_argument('--save-preset', metavar='NAME', help='Save or replace a list from -s and exit.')
    picks = parser.add_mutually_exclusive_group()
    picks.add_argument('--all', dest='automatic', action='store_const', const='all', help='Download every match without prompting.')
    picks.add_argument('--new', dest='automatic', action='store_const', const='new', help='Download only missing matches without prompting.')
    parser.add_argument('-d', '--dest', metavar='FOLDER', help='Download folder (default ./downloads).')
    parser.add_argument('-f', '--format', choices=FORMATS, help='Output format (default pdf).')
    parser.add_argument('--filter', choices=TYPES, help='Limit results by issue type (default all).')
    args = parser.parse_args()
    if args.save_preset is not None and (not args.search or args.automatic):
        parser.error('--save-preset requires -s and runs separately from downloads')
    if args.automatic and not (args.search or args.preset):
        parser.error('--all and --new require -s or --preset')
    settings = dict(dest='./downloads', format='pdf', type='all')
    try:
        if args.history:
            show_history()
            return 0
        if args.clear_history:
            clear_history()
            return 0
        if args.merge_folders:
            from folder_merge import merge_folders
            results = merge_folders(args.merge_folders, lambda r: print(r.get('path') or r.get('error')))
            return int(any(r['status'] == 'failed' for r in results))
        if args.presets:
            show_presets(load_presets())
            return 0
        if args.preset is not None:
            saved = load_presets().get(args.preset)
            if saved is None:
                parser.error('Preset not found. Use --presets to list saved names.')
            settings.update(saved)
        for key, value in [('dest', args.dest), ('format', args.format), ('type', args.filter)]:
            if value is not None:
                settings[key] = value
        if args.search or args.preset is not None:
            queries = clean_queries(args.search) if args.search else preset_queries(settings)
            if args.save_preset is not None:
                store_list(args.save_preset, queries, settings, replace=True)
            else:
                return int(not run_search(queries, settings, automatic=args.automatic))
        elif args.url:
            return int(download_file(args.url, settings['dest'], fmt=settings['format'])['status'] == 'failed')
        else:
            interactive_mode(settings)
    except (ValueError, OSError) as exc:
        parser.exit(1, f'{exc}\n')
    except (KeyboardInterrupt, EOFError):
        console.print('\nCancelled.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
