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
import http.server
import select
from html import escape
from urllib.parse import urlsplit

from covers import CoverStore, image_candidates
from comic_metadata import title_metadata, organize_results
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
CHUNK_SIZE = 65536   # 64 KB — 8× the old default; fewer Python iterations per MB
HISTORY_FILE = Path.home() / ".comic_downloader_history.json"

# Persistent session: reuses TCP connections across all requests
SESSION = requests.Session()
SESSION.headers.update(HEADERS)
_search_threads = threading.local()


def search_session():
    """Use independent retrying sessions for concurrent search-page requests."""
    if not hasattr(_search_threads, 'session'):
        session = requests.Session()
        session.headers.update(HEADERS)
        retry = Retry(total=2, backoff_factor=0.5, status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=('GET',), respect_retry_after_header=False)
        session.mount('https://', HTTPAdapter(max_retries=retry))
        _search_threads.session = session
    return _search_threads.session

# ── History ────────────────────────────────────────────────────────────────────

def load_history() -> list:
    """Load download history from disk."""
    if HISTORY_FILE.exists():
        try:
            return json.loads(HISTORY_FILE.read_text(encoding='utf-8'))
        except Exception:
            return []
    return []

def save_history(history: list):
    """Persist history to disk."""
    try:
        HISTORY_FILE.write_text(json.dumps(history, indent=2), encoding='utf-8')
    except Exception as e:
        console.print(f"[yellow][!] Could not save history: {e}[/yellow]")

def add_to_history(title: str, url: str, filename: str, dest: str, size_bytes: int):
    """Append a completed download entry to history."""
    history = load_history()
    history.append({
        "title":   title,
        "url":     url,
        "filename": filename,
        "dest":    dest,
        "date":    datetime.now().strftime("%Y-%m-%d %H:%M"),
        "size_mb": round(size_bytes / 1_048_576, 2) if size_bytes else 0,
    })
    save_history(history)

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
            entry.get("title",    "—"),
            entry.get("filename", "—"),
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

# ── Issue type classifier ──────────────────────────────────────────────────────

_SINGLE_ISSUE_RE = re.compile(
    r'#\s*\d+'          # contains #N  (the canonical single-issue marker)
    r'|\bIssue\s+\d+'   # or "Issue 5"
    r'|\bPart\s+\d+\b', # or "Part 2"
    re.IGNORECASE,
)

_COLLECTION_RE = re.compile(
    r'\bVol\.?\s*\d+'          # Vol. 1 / Vol 1
    r'|\bVolume\s+\d+'          # Volume 1
    r'|\bTPB\b'                 # Trade Paperback
    r'|\bHardcover\b'
    r'|\bHC\b'
    r'|\bOmnibus\b'
    r'|\bCompendium\b'
    r'|\bComplete\b'
    r'|\bDeluxe\b'
    r'|\bAnnual\b'              # Annuals are one-shots, treated as collections
    r'|\bSpecial\b'
    r'|\bSaga\b'                # "Batman Saga" collections
    r'|\bCollection\b'
    r'|\bv\d+\b'               # short vol abbreviation: v1, v02
    r'|\b\d+-\d+\b',           # issue-range e.g. "Batman 1-12"
    re.IGNORECASE,
)


def classify_title(title: str) -> str:
    """Return 'single' if the title looks like a single issue, 'collection' otherwise."""
    issues = title_metadata(title)
    if issues['issue_start'] is not None:
        return 'single' if issues['issue_start'] == issues['issue_end'] else 'collection'
    if _COLLECTION_RE.search(title):
        return 'collection'
    if _SINGLE_ISSUE_RE.search(title):
        return 'single'
    return 'collection'  # default unknown → treat as collection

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

def search_comics_all(query: str) -> list:
    """
    Search getcomics.org and return all results across every pagination page,
    fetching pages 2+ concurrently.
    """
    console.print(f"[*] Searching for [bold cyan]{query!r}[/bold cyan]...")
    first_url = f"https://getcomics.org/?s={requests.utils.quote(query)}"

    try:
        response = search_session().get(first_url, timeout=(5, 15))
        response.raise_for_status()
    except requests.exceptions.RequestException as e:
        console.print(f"[red][!] Failed to fetch search results: {e}[/red]")
        sys.exit(1)

    soup    = BeautifulSoup(response.text, 'html.parser')
    results = parse_articles(soup, response.url)
    response.close()
    page_results = {1: results}
    failed_pages = []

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
        console.print(f"[*] Found [bold]{max_page}[/bold] pages — fetching remaining pages...")
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            futures = {
                executor.submit(fetch_single_page_results, query, p): p
                for p in range(2, max_page + 1)
            }
            completed = 0
            for future in concurrent.futures.as_completed(futures):
                completed += 1
                try:
                    page_results[futures[future]] = future.result()
                except requests.RequestException:
                    failed_pages.append(futures[future])
                print(f"\r[*] Checked {completed}/{max_page - 1} additional pages...", end="", flush=True)
        print()

    if failed_pages:
        console.print(f"[yellow][!] Incomplete results: could not fetch pages {', '.join(map(str, sorted(failed_pages)))} after retries. Search again to retry.[/yellow]")
    results = [item for page in sorted(page_results) for item in page_results[page]]
    return organize_results(results)

# ── Global State for browser selection ─────────────────────────────────────────
_current_search_results = []
_current_search_query = ""
_selected_indices = None
_selection_event = threading.Event()

class SelectionServerHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Suppress request logs to keep terminal clean
        pass

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/':
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.end_headers()
            html = generate_gallery_html(self.server.results, self.server.query, self.server.filter_type)
            self.wfile.write(html.encode('utf-8'))
        elif re.fullmatch(r'/covers/\d+', path):
            index = int(path.rsplit('/', 1)[1]) - 1
            if not 0 <= index < len(self.server.results):
                self.send_error(404, 'Unknown comic')
                return
            _, page_url, thumbnail_url = self.server.results[index]
            data = self.server.cover_store.get(page_url, thumbnail_url)
            self.send_response(200 if data else 503)
            self.send_header('Content-Type', 'image/jpeg' if data else 'text/plain')
            self.send_header('Cache-Control', 'private, max-age=86400' if data else 'no-store')
            body = data if data else b'Cover unavailable. Please retry.'
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass  # Closing the tab should not interrupt cover caching.
        else:
            self.send_error(404, "Not Found")

    def do_POST(self):
        if self.path == '/submit':
            try:
                content_length = int(self.headers.get('Content-Length', 0))
                post_data = self.rfile.read(content_length)
                data = json.loads(post_data.decode('utf-8'))
                
                global _selected_indices
                _selected_indices = data.get('indices', [])
                _selection_event.set()
                
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"status": "success"}).encode('utf-8'))
            except Exception as e:
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(e)}).encode('utf-8'))
        else:
            self.send_error(404, "Not Found")

def generate_gallery_html(results: list, query: str, filter_type: str = 'all') -> str:
    """Generate the premium HTML cover selector page."""
    cards_html = ""
    counts = {'all': len(results), 'single': 0, 'collection': 0}
    metadata = {}
    for idx, (title, url, img_url) in enumerate(results, start=1):
        loading = 'eager' if idx <= 12 else 'lazy'
        img_tag = (f'<img src="/covers/{idx}" alt="{escape(title, quote=True)}" '
                   f'loading="{loading}" decoding="async" '
                   'onload="coverLoaded(this)" onerror="coverFailed(this)">')
        card_type = classify_title(title)
        meta = title_metadata(title)
        metadata[str(idx)] = meta
        counts[card_type] += 1
        type_badge = (
            '<span class="type-badge type-single">Issue</span>' if card_type == 'single'
            else '<span class="type-badge type-collection">Collection</span>'
        )
        cards_html += f"""
        <div class="card" data-index="{idx}" data-type="{card_type}" onclick="toggleCard(this, {idx})">
            <div class="number-badge">#{idx}</div>
            <div class="select-badge">+</div>
            {type_badge}
            <div class="card-img-container">
                {img_tag}
                <div class="cover-status" role="status">
                    <span>Loading cover…</span>
                    <button class="btn" type="button" hidden onclick="retryCover(event, this)">Retry cover</button>
                </div>
            </div>
            <div class="card-info">
                <p class="card-title">{escape(title)}</p>
                <p class="card-meta">{escape(meta['years'])}</p>
            </div>
        </div>"""

    n_single = counts['single']
    n_collection = counts['collection']
    escaped_query = escape(query, quote=True)
    metadata_json = json.dumps(metadata).replace('<', '\\u003c')
    initial_filter = json.dumps(filter_type if filter_type in counts else 'all')
    organizer_script = (Path(__file__).resolve().parent / 'gallery.js').read_text(encoding='utf-8')

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>Comic Selection: {escaped_query}</title>
  <style>
    :root {{
      --bg-primary: #0f172a;
      --bg-secondary: #1e293b;
      --bg-tertiary: #334155;
      --accent-color: #3b82f6;
      --accent-hover: #2563eb;
      --success-color: #10b981;
      --success-hover: #059669;
      --text-primary: #f8fafc;
      --text-secondary: #94a3b8;
      --border-color: #334155;
      --card-shadow: 0 10px 15px -3px rgba(0,0,0,0.3), 0 4px 6px -4px rgba(0,0,0,0.3);
    }}

    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    
    body {{
      background-color: var(--bg-primary);
      color: var(--text-primary);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      min-height: 100vh;
      display: flex;
      flex-direction: column;
    }}

    header {{
      position: sticky;
      top: 0;
      background: rgba(15, 23, 42, 0.8);
      backdrop-filter: blur(12px);
      -webkit-backdrop-filter: blur(12px);
      border-bottom: 1px solid var(--border-color);
      padding: 16px 24px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      z-index: 100;
      box-shadow: 0 4px 6px -1px rgba(0,0,0,0.1);
    }}

    .logo-container {{
      display: flex;
      flex-direction: column;
      gap: 2px;
    }}

    h1 {{
      font-size: 1.25rem;
      font-weight: 700;
      margin: 0;
      background: linear-gradient(135deg, #60a5fa, #3b82f6);
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
    }}

    .subtitle {{
      font-size: 0.75rem;
      color: var(--text-secondary);
    }}

    .controls {{
      display: flex;
      gap: 12px;
      align-items: center;
    }}

    .filter-tabs {{
      display: flex;
      gap: 6px;
      align-items: center;
    }}

    .filter-tab {{
      background: var(--bg-tertiary);
      color: var(--text-secondary);
      border: 1px solid var(--border-color);
      border-radius: 20px;
      padding: 5px 14px;
      font-size: 0.78rem;
      font-weight: 600;
      cursor: pointer;
      transition: all 0.18s ease;
      display: inline-flex;
      align-items: center;
      gap: 5px;
      white-space: nowrap;
    }}

    .filter-tab .tab-count {{
      background: rgba(255,255,255,0.1);
      border-radius: 10px;
      padding: 1px 7px;
      font-size: 0.7rem;
    }}

    .filter-tab:hover {{
      background: #475569;
      color: var(--text-primary);
    }}

    .filter-tab.active {{
      background: linear-gradient(135deg, var(--accent-color), #2563eb);
      color: #fff;
      border-color: transparent;
    }}

    .filter-tab.active .tab-count {{
      background: rgba(255,255,255,0.22);
    }}

    .select-count {{
      font-size: 0.875rem;
      color: var(--text-secondary);
      font-weight: 600;
      margin-right: 8px;
    }}

    .type-badge {{
      position: absolute;
      bottom: 8px;
      left: 8px;
      font-size: 0.65rem;
      font-weight: 700;
      padding: 2px 7px;
      border-radius: 4px;
      letter-spacing: 0.04em;
      text-transform: uppercase;
      pointer-events: none;
    }}

    .type-single {{
      background: rgba(59, 130, 246, 0.85);
      color: #fff;
    }}

    .type-collection {{
      background: rgba(168, 85, 247, 0.85);
      color: #fff;
    }}

    .card.hidden {{
      display: none;
    }}

    .btn {{
      background-color: var(--bg-tertiary);
      color: var(--text-primary);
      border: 1px solid var(--border-color);
      border-radius: 8px;
      padding: 8px 16px;
      font-size: 0.875rem;
      font-weight: 600;
      cursor: pointer;
      transition: all 0.2s ease;
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }}

    .btn:hover {{
      background-color: #475569;
      border-color: #475569;
    }}

    .btn-primary {{
      background: linear-gradient(135deg, var(--accent-color), #2563eb);
      border: none;
    }}

    .btn-primary:hover {{
      background: linear-gradient(135deg, var(--accent-hover), #1d4ed8);
    }}

    .btn-primary:disabled {{
      background: #334155;
      color: #64748b;
      cursor: not-allowed;
    }}

    .container {{
      max-width: 1400px;
      margin: 0 auto;
      padding: 24px;
      flex-grow: 1;
      width: 100%;
    }}

    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
      gap: 20px;
    }}

    .card {{
      background-color: var(--bg-secondary);
      border: 1px solid var(--border-color);
      border-radius: 12px;
      overflow: hidden;
      position: relative;
      cursor: pointer;
      transition: transform 0.2s cubic-bezier(0.4, 0, 0.2, 1), border-color 0.2s ease, box-shadow 0.2s ease;
      box-shadow: var(--card-shadow);
    }}

    .card:hover {{
      transform: translateY(-4px);
      border-color: var(--accent-color);
      box-shadow: 0 20px 25px -5px rgba(0,0,0,0.4), 0 8px 10px -6px rgba(0,0,0,0.4);
    }}

    .card.selected {{
      border-color: var(--success-color);
      box-shadow: 0 0 0 2px var(--success-color), 0 20px 25px -5px rgba(0,0,0,0.4);
    }}

    .card-img-container {{
      position: relative;
      width: 100%;
      aspect-ratio: 2/3;
      background-color: #0f172a;
    }}

    .card img {{
      width: 100%;
      height: 100%;
      object-fit: cover;
      display: block;
    }}

    .cover-status {{
      position: absolute;
      inset: 0;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: 12px;
      background: var(--bg-primary);
      color: var(--text-secondary);
      font-size: 0.85rem;
    }}

    .cover-status[hidden], .cover-status button[hidden] {{ display: none; }}

    header {{ flex-wrap: wrap; gap: 14px; }}
    .controls {{ flex-wrap: wrap; }}
    .search-tools {{ padding: 20px 24px 0; }}
    .search-fields {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; }}
    .search-fields label {{ display: flex; flex-direction: column; gap: 6px; font-size: 0.8rem; color: var(--text-secondary); }}
    .search-fields input, .search-fields select {{ width: 100%; padding: 9px; border-radius: 6px; border: 1px solid var(--border-color); background: var(--bg-secondary); color: var(--text-primary); }}
    .search-note, .card-meta {{ font-size: 0.78rem; color: var(--text-secondary); margin-top: 10px; }}
    .search-summary {{ display: flex; flex-wrap: wrap; gap: 16px; align-items: center; margin-top: 14px; }}
    .series-section {{ margin-bottom: 32px; }}
    .series-heading {{ display: flex; flex-wrap: wrap; gap: 12px; justify-content: space-between; align-items: center; padding-bottom: 12px; }}
    .series-heading h2 {{ font-size: 1.1rem; }}
    .series-heading p {{ color: var(--text-secondary); font-size: 0.8rem; margin-top: 5px; }}
    #empty-results {{ padding: 40px 0; text-align: center; color: var(--text-secondary); }}
    [hidden] {{ display: none !important; }}

    .number-badge {{
      position: absolute;
      top: 12px;
      left: 12px;
      background: rgba(15, 23, 42, 0.75);
      backdrop-filter: blur(4px);
      color: var(--text-primary);
      font-size: 0.75rem;
      font-weight: 700;
      padding: 4px 8px;
      border-radius: 6px;
      border: 1px solid var(--border-color);
    }}

    .select-badge {{
      position: absolute;
      top: 12px;
      right: 12px;
      background: var(--success-color);
      color: white;
      width: 24px;
      height: 24px;
      border-radius: 50%;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 0.875rem;
      font-weight: 700;
      box-shadow: 0 2px 4px rgba(0,0,0,0.2);
      opacity: 0;
      transform: scale(0.8);
      transition: all 0.2s cubic-bezier(0.34, 1.56, 0.64, 1);
    }}

    .card.selected .select-badge {{
      opacity: 1;
      transform: scale(1);
    }}

    .card-info {{
      padding: 12px;
    }}

    .card-title {{
      font-size: 0.8rem;
      font-weight: 600;
      line-height: 1.4;
      color: var(--text-primary);
      margin: 0;
      display: -webkit-box;
      -webkit-line-clamp: 2;
      -webkit-box-orient: vertical;
      overflow: hidden;
    }}

    /* Modal styling */
    .modal-backdrop {{
      position: fixed;
      top: 0;
      left: 0;
      right: 0;
      bottom: 0;
      background: rgba(15, 23, 42, 0.7);
      backdrop-filter: blur(8px);
      -webkit-backdrop-filter: blur(8px);
      z-index: 1000;
      display: flex;
      align-items: center;
      justify-content: center;
      opacity: 0;
      pointer-events: none;
      transition: opacity 0.2s ease;
    }}

    .modal-backdrop.open {{
      opacity: 1;
      pointer-events: auto;
    }}

    .modal {{
      background: var(--bg-secondary);
      border: 1px solid var(--border-color);
      border-radius: 16px;
      width: 90%;
      max-width: 500px;
      max-height: 80vh;
      box-shadow: 0 25px 50px -12px rgba(0,0,0,0.5);
      display: flex;
      flex-direction: column;
      transform: scale(0.95);
      transition: transform 0.2s cubic-bezier(0.34, 1.56, 0.64, 1);
    }}

    .modal-backdrop.open .modal {{
      transform: scale(1);
    }}

    .modal-header {{
      padding: 20px 24px 16px;
      border-bottom: 1px solid var(--border-color);
    }}

    .modal-title {{
      margin: 0;
      font-size: 1.15rem;
      font-weight: 700;
    }}

    .modal-body {{
      padding: 20px 24px;
      overflow-y: auto;
      flex-grow: 1;
    }}

    .selected-list {{
      list-style: none;
      padding: 0;
      margin: 0;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }}

    .selected-list li {{
      padding: 10px 14px;
      background: var(--bg-primary);
      border: 1px solid var(--border-color);
      border-radius: 8px;
      font-size: 0.85rem;
      color: var(--text-primary);
      display: flex;
      align-items: center;
      gap: 8px;
    }}

    .modal-footer {{
      padding: 16px 24px 20px;
      border-top: 1px solid var(--border-color);
      display: flex;
      justify-content: flex-end;
      gap: 12px;
    }}
  </style>
</head>
<body>
  <header>
    <div class="logo-container">
      <h1>Comic Covers Selection</h1>
      <div class="subtitle">Search: "{escaped_query}"</div>
    </div>
    <div class="filter-tabs">
      <button class="filter-tab active" id="tab-all" onclick="setFilter('all')">All <span class="tab-count">{len(results)}</span></button>
      <button class="filter-tab" id="tab-single" onclick="setFilter('single')">Single Issues <span class="tab-count">{n_single}</span></button>
      <button class="filter-tab" id="tab-collection" onclick="setFilter('collection')">Collections <span class="tab-count">{n_collection}</span></button>
    </div>
    <div class="controls">
      <span class="select-count" id="select-count">0 of {len(results)} selected</span>
      <button class="btn" onclick="selectAll()">Select visible</button>
      <button class="btn" onclick="clearSelection()">Clear</button>
      <button class="btn btn-primary" id="download-btn" disabled onclick="openConfirmation()">Download Selected</button>
    </div>
  </header>

  <section class="search-tools" aria-label="Find a comic run">
    <div class="search-fields">
      <label>Series<select id="series-filter" onchange="applyFilters()"><option value="">All series</option></select></label>
      <label>Title / writer keywords<input id="title-filter" type="search" placeholder="Filter these results" oninput="applyFilters()"></label>
      <label>From year<input id="year-from" type="number" min="1900" max="2099" placeholder="Any" oninput="applyFilters()"></label>
      <label>Through year<input id="year-to" type="number" min="1900" max="2099" placeholder="Any" oninput="applyFilters()"></label>
      <label>From issue<input id="issue-from" type="number" min="0" step="any" placeholder="Any" oninput="applyFilters()"></label>
      <label>Through issue<input id="issue-to" type="number" min="0" step="any" placeholder="Any" oninput="applyFilters()"></label>
      <label>Group by<select id="group-by" onchange="applyFilters()"><option value="series">Series</option><option value="year">Year</option><option value="none">No grouping</option></select></label>
      <label>Sort<select id="sort-by" onchange="applyFilters()"><option value="reading">Year, then issue / volume</option><option value="issue">Issue / volume number</option><option value="newest">Newest year first</option><option value="title">Title</option></select></label>
    </div>
    <div class="search-summary">
      <span id="results-summary" role="status" aria-live="polite"></span>
      <label><input id="include-undated" type="checkbox" onchange="applyFilters()"> Include unknown years in year filters</label>
      <button class="btn" onclick="resetFilters()">Reset filters</button>
    </div>
    <p class="search-note">Choose a series, year range and issue range, then Select visible. Years and series are inferred from listing titles; year ranges match when they overlap. Issue ranges include overlapping bundles. Writer keywords only match names in titles.</p>
  </section>

  <div class="container">
    <p id="empty-results" hidden>No matching comics. Try a wider year or issue range.</p>
    <div id="results">{cards_html}</div>
  </div>

  <div class="modal-backdrop" id="modal-backdrop">
    <div class="modal">
      <div class="modal-header">
        <h2 class="modal-title">Confirm Download</h2>
      </div>
      <div class="modal-body">
        <p style="margin-bottom: 16px; color: var(--text-secondary); font-size: 0.9rem;">You have selected the following comics to download. Please confirm to proceed:</p>
        <ul class="selected-list" id="selected-list"></ul>
      </div>
      <div class="modal-footer">
        <button class="btn" id="cancel-btn" onclick="closeConfirmation()">Cancel / Edit</button>
        <button class="btn btn-primary" id="confirm-btn" onclick="confirmDownload()">Confirm & Download</button>
      </div>
    </div>
  </div>

  <script>
    function coverLoaded(img) {{
      img.style.visibility = 'visible';
      const status = img.parentElement.querySelector('.cover-status');
      if (status) status.hidden = true;
    }}

    function coverFailed(img) {{
      img.style.visibility = 'hidden';
      const status = img.parentElement.querySelector('.cover-status');
      if (!status) return;
      status.hidden = false;
      status.querySelector('span').textContent = 'Cover unavailable';
      status.querySelector('button').hidden = false;
    }}

    function retryCover(event, button) {{
      event.stopPropagation();
      const status = button.parentElement;
      const img = status.parentElement.querySelector('img');
      status.querySelector('span').textContent = 'Loading cover…';
      button.hidden = true;
      img.src = img.src.split('?')[0] + '?retry=' + Date.now();
    }}

    // Images can complete before this script executes (especially cached ones).
    document.querySelectorAll('.card img').forEach(img => {{
      if (img.complete) {{
        if (img.naturalWidth > 0) coverLoaded(img);
        else coverFailed(img);
      }}
    }});

    const selectedIndices = new Set();
    const totalResults = {len(results)};
    let activeFilter = {initial_filter};
    const comicMetadata = {metadata_json};

    function visibleCards() {{
      return Array.from(document.querySelectorAll('.card:not(.hidden)'));
    }}

    function updateHeader() {{
      const count = selectedIndices.size;
      const hiddenSelected = document.querySelectorAll('.card.hidden.selected').length;
      document.getElementById('select-count').innerText = `${{count}} selected${{hiddenSelected ? ` (${{hiddenSelected}} hidden by filters)` : ''}}`;
      document.getElementById('download-btn').disabled = count === 0;
    }}

    function setFilter(type) {{
      activeFilter = type;
      // Update tab styles
      ['all','single','collection'].forEach(t => {{
        document.getElementById(`tab-${{t}}`).classList.toggle('active', t === type);
      }});
      applyFilters();
    }}

    function toggleCard(cardElement, index) {{
      if (cardElement.classList.contains('hidden')) return;
      if (selectedIndices.has(index)) {{
        selectedIndices.delete(index);
        cardElement.classList.remove('selected');
      }} else {{
        selectedIndices.add(index);
        cardElement.classList.add('selected');
      }}
      updateHeader();
    }}

    function selectAll() {{
      visibleCards().forEach(card => {{
        const idx = parseInt(card.dataset.index);
        selectedIndices.add(idx);
        card.classList.add('selected');
      }});
      updateHeader();
    }}

    function clearSelection() {{
      document.querySelectorAll('.card').forEach(card => {{
        const idx = parseInt(card.dataset.index);
        selectedIndices.delete(idx);
        card.classList.remove('selected');
      }});
      updateHeader();
    }}

    const modalBackdrop = document.getElementById('modal-backdrop');
    const selectedList = document.getElementById('selected-list');

    function openConfirmation() {{
      if (selectedIndices.size === 0) return;
      
      selectedList.innerHTML = '';
      const sorted = Array.from(selectedIndices).sort((a,b) => a-b);
      sorted.forEach(idx => {{
        const card = document.querySelector(`.card[data-index="${{idx}}"]`);
        const title = card.querySelector('.card-title').innerText;
        const li = document.createElement('li');
        li.innerText = `#${{idx}} - ${{title}}`;
        selectedList.appendChild(li);
      }});
      
      modalBackdrop.classList.add('open');
    }}

    function closeConfirmation() {{
      modalBackdrop.classList.remove('open');
    }}

    function confirmDownload() {{
      const sorted = Array.from(selectedIndices).sort((a,b) => a-b);
      
      const confirmBtn = document.getElementById('confirm-btn');
      confirmBtn.disabled = true;
      confirmBtn.innerText = 'Sending...';
      
      fetch('/submit', {{
        method: 'POST',
        headers: {{
          'Content-Type': 'application/json',
        }},
        body: JSON.stringify({{ indices: sorted }}),
      }})
      .then(response => response.json())
      .then(data => {{
        if (data.status === 'success') {{
          document.querySelector('.modal-body').innerHTML = `
            <div style="text-align: center; padding: 20px;">
              <h3>Selection Confirmed!</h3>
              <p style="color: var(--text-secondary); margin-top: 8px;">Please return to your terminal to continue the download.</p>
            </div>
          `;
          document.getElementById('cancel-btn').style.display = 'none';
          confirmBtn.innerText = 'Close Tab';
          confirmBtn.disabled = false;
          confirmBtn.onclick = () => window.close();
        }} else {{
          alert('Error sending selection. Please try again.');
          confirmBtn.disabled = false;
          confirmBtn.innerText = 'Confirm & Download';
        }}
      }})
      .catch(err => {{
        console.error(err);
        alert('Error connecting to terminal. Is your Python process still running?');
        confirmBtn.disabled = false;
        confirmBtn.innerText = 'Confirm & Download';
      }});
    }}
    {organizer_script}
  </script>
</body>
</html>"""
    return html

def start_selection_server(results: list, query: str, filter_type: str = 'all'):
    """Starts the selection HTTP server in a background thread and returns the port & server object."""
    global _current_search_results, _current_search_query, _selected_indices, _selection_event
    _current_search_results = results
    _current_search_query = query
    _selected_indices = None
    _selection_event.clear()
    
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), SelectionServerHandler)
    server.results = list(results)
    server.query = query
    server.filter_type = filter_type
    server.cover_store = CoverStore(Path(__file__).resolve().parent / '.cover_cache')
    port = server.server_address[1]
    
    def run_server():
        try:
            server.serve_forever()
        except Exception:
            pass
        finally:
            server.server_close()
            
    thread = threading.Thread(target=run_server, daemon=True)
    thread.start()
    return port, server

def interactive_search(query: str, filter_type: str = "all") -> list:
    """
    Run the full search → display → selection flow for a given query.
    Allows selection via browser or terminal.

    filter_type: 'all' | 'single' | 'collection'
      When not 'all', the terminal list is pre-filtered; the browser gallery
      still shows all results with filter tabs already active.
    """
    all_results = search_comics_all(query)

    if not all_results:
        console.print("[yellow][-] No results found.[/yellow]")
        return []

    # Classify all results for display
    classified = [(title, url, img, classify_title(title)) for title, url, img in all_results]

    # Pre-filter for terminal display (browser handles its own client-side filtering)
    if filter_type in ('single', 'collection'):
        display_results = [(t, u, i) for t, u, i, kind in classified if kind == filter_type]
        if not display_results:
            console.print(f"[yellow][-] No {'single issues' if filter_type == 'single' else 'collections'} found. Showing all results.[/yellow]")
            display_results = all_results
            filter_type = 'all'
    else:
        display_results = all_results

    # Start selection server (always using all_results so indices are stable)
    port, server = start_selection_server(all_results, query, filter_type)
    browser_url = f"http://127.0.0.1:{port}/"
    
    import webbrowser
    webbrowser.open(browser_url)
    
    console.print(f"[dim][*] Web selection gallery opened at {browser_url}[/dim]")
    
    # Terminal list — show only filtered results but with global indices preserved
    console.print()
    console.rule("[bold]Search Results[/bold]")
    group_name = None
    table = None
    for idx, (title, url, img, kind) in enumerate(classified, start=1):
        if filter_type == "all" or kind == filter_type:
            meta = title_metadata(title)
            if meta['group_key'] != group_name:
                if table is not None:
                    console.print(table)
                group_name = meta['group_key']
                table = Table(title=Text(meta['group']), title_style='bold cyan', box=None, padding=(0, 1))
                table.add_column('#', style='dim', justify='right')
                table.add_column('Title')
                table.add_column('Year', style='yellow', no_wrap=True)
                table.add_column('Type', style='dim')
            table.add_row(str(idx), Text(title), meta['years'], kind)
    if table is not None:
        console.print(table)
    console.rule(style="dim")
    
    shown = len(display_results) if filter_type != "all" else len(all_results)
    filter_note = f" ([cyan]{filter_type}[/cyan] filter active)" if filter_type != "all" else ""
    console.print(f"[bold]{shown}[/bold] comics shown{filter_note}. Total: {len(all_results)}.")
    console.print("Select by clicking covers in the browser, OR enter numbers in the terminal.")
    console.print("Selection syntax: [cyan]1[/cyan], [cyan]1,3[/cyan], [cyan]1-4[/cyan], or [cyan]all[/cyan]. Type [red]q[/red] to cancel.")
    console.print("[dim]Waiting for selection (press Enter here to type terminal selection)...[/dim]")

    selected_items = None
    
    try:
        while True:
            # Check browser selection
            if _selection_event.wait(timeout=0.1):
                if _selected_indices is not None:
                    selected_items = []
                    for idx in _selected_indices:
                        if 1 <= idx <= len(all_results):
                            selected_items.append(all_results[idx - 1])
                    
                    if selected_items:
                        console.print(f"\n[green][+] Selection received from browser: {len(selected_items)} item(s)[/green]")
                        break
                _selection_event.clear()
            
            # Check terminal stdin
            try:
                r, _, _ = select.select([sys.stdin], [], [], 0.0)
                stdin_ready = bool(r)
            except Exception:
                stdin_ready = False
                
            if stdin_ready:
                line = sys.stdin.readline()
                if not line:
                    # EOF
                    console.print("\n[yellow][-] Cancelled.[/yellow]")
                    sys.exit(0)
                choice = line.strip().lower()
                if not choice:
                    continue
                if choice in ('q', 'quit', 'exit'):
                    console.print("[yellow][-] Cancelled.[/yellow]")
                    sys.exit(0)
                if choice == 'all':
                    selected_items = display_results
                    break
                
                # Parse manual indices
                selected_indices, valid = set(), True
                for part in choice.split(','):
                    part = part.strip()
                    if not part:
                        continue
                    if '-' in part:
                        try:
                            s, e = map(int, part.split('-', 1))
                            selected_indices.update(range(s, e + 1))
                        except ValueError:
                            console.print(f"[red][!] Invalid range: {part}[/red]")
                            valid = False
                    elif part.isdigit():
                        selected_indices.add(int(part))
                    else:
                        console.print(f"[red][!] Invalid input: {part}[/red]")
                        valid = False

                if not valid:
                    continue

                selected_items = []
                for idx in sorted(selected_indices):
                    if 1 <= idx <= len(all_results):
                        selected_items.append(all_results[idx - 1])
                    else:
                        console.print(f"[red][!] Index {idx} is out of range.[/red]")

                if selected_items:
                    # Confirm selection
                    console.print(f"\nSelected {len(selected_items)} item(s):")
                    for item in selected_items:
                        console.print(f"  - {item[0]}")
                    try:
                        confirm = input("Confirm selection for download? [Y/n]: ").strip().lower()
                    except (KeyboardInterrupt, EOFError):
                        console.print("\n[yellow][-] Cancelled.[/yellow]")
                        sys.exit(0)
                    if confirm in ('', 'y', 'yes'):
                        break
                    else:
                        console.print("[yellow][-] Selection cleared. Please select again (browser or terminal).[/yellow]")
                        selected_items = None
    finally:
        server.shutdown()

    return selected_items

# ── Filename / PDF helpers ─────────────────────────────────────────────────────

def sanitize_filename(name: str) -> str:
    """Remove characters that are invalid in filenames."""
    return re.sub(r'[\\/*?:"<>|]', "", name).strip()

def convert_to_pdf(archive_path: str):
    """Convert a CBZ/CBR/ZIP archive to a PDF, then delete the original."""
    archive_path = Path(archive_path)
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
                    rarfile.UNRAR_TOOL = "unar"
                with rarfile.RarFile(archive_path, 'r') as rf:
                    rf.extractall(temp_dir)
            except ImportError:
                console.print("[red][!] rarfile required for .cbr. Run: pip install rarfile[/red]")
                return
            except Exception as e:
                console.print(f"[red][!] Failed to extract {archive_path.name}: {e}[/red]")
                return

        image_files = []
        for root, _, files in os.walk(temp_dir):
            for file in files:
                if file.lower().endswith(('.png', '.jpg', '.jpeg', '.webp', '.bmp', '.gif')):
                    image_files.append(os.path.join(root, file))

        if not image_files:
            console.print("[red][!] No images found in archive.[/red]")
            return

        def natural_sort_key(s):
            return [int(t) if t.isdigit() else t.lower() for t in re.split('([0-9]+)', s)]

        image_files.sort(key=natural_sort_key)
        console.print(f"[dim][*] Compiling {len(image_files)} images into PDF...[/dim]")

        try:
            images, first_image = [], None
            for img_path in image_files:
                img = Image.open(img_path)
                if img.mode != 'RGB':
                    img = img.convert('RGB')
                if first_image is None:
                    first_image = img
                else:
                    images.append(img)

            pdf_path = archive_path.with_suffix('.pdf')
            if first_image:
                first_image.save(pdf_path, "PDF", resolution=100.0,
                                 save_all=True, append_images=images)
                console.print(f"[green][+] PDF created:[/green] {pdf_path.name}")
                first_image.close()
                for img in images:
                    img.close()
                try:
                    os.remove(archive_path)
                    console.print(f"[dim][*] Deleted original archive: {archive_path.name}[/dim]")
                except Exception as e:
                    console.print(f"[yellow][!] Could not delete archive: {e}[/yellow]")
        except Exception as e:
            console.print(f"[red][!] Failed to create PDF: {e}[/red]")

# ── Download ───────────────────────────────────────────────────────────────────


def download_file(
    url: str,
    dest_folder: str,
    title: str = None,
    progress: Progress = None,
    task_id=None,
    fmt: str = "pdf",
):
    """
    Scrape the comic page for a 'Download Now' link, then stream the file to disk.

    When *progress* and *task_id* are supplied (concurrent mode), this function
    updates the shared progress bar instead of creating its own, and routes all
    console output through progress.console so Rich doesn't corrupt the display.
    Skips files that already exist in the destination.
    """
    os.makedirs(dest_folder, exist_ok=True)
    out = progress.console if progress else console  # thread-safe output target
    comic_name = title or url

    if not progress:
        console.print(f"\n[*] Fetching: [bold cyan]{comic_name}[/bold cyan]")

    try:
        page = SESSION.get(url, timeout=10)
        page.raise_for_status()
    except requests.exceptions.RequestException as e:
        out.print(f"[red][!] Failed to fetch page for '{comic_name}': {e}[/red]")
        return

    soup = BeautifulSoup(page.text, 'html.parser')

    # Find the download link
    download_link = None
    for a_tag in soup.find_all('a', href=True):
        text       = a_tag.text.lower()
        title_attr = a_tag.get('title', '').lower()
        if 'download now' in text or 'download now' in title_attr:
            download_link = a_tag['href']
            break

    if not download_link:
        for img in soup.find_all('img'):
            if 'download' in img.get('alt', '').lower():
                parent = img.find_parent('a')
                if parent and parent.has_attr('href'):
                    download_link = parent['href']
                    break

    if not download_link:
        out.print(f"[red][!] No 'Download Now' link found for '{comic_name}'.[/red]")
        return

    full_url = urljoin(url, download_link)

    try:
        with SESSION.get(full_url, stream=True, timeout=30) as r:
            r.raise_for_status()

            # Read first chunk to detect file type
            chunks_iterator = r.iter_content(chunk_size=CHUNK_SIZE)
            try:
                first_chunk = next(chunks_iterator)
            except StopIteration:
                first_chunk = b""

            # Resolve native extension from magic bytes
            detected_ext = None
            if first_chunk.startswith(b"PK\x03\x04"):
                detected_ext = ".cbz"
            elif first_chunk.startswith(b"Rar!\x1a\x07") or first_chunk.startswith(b"Rar!\x1a\x07\x01\x00"):
                detected_ext = ".cbr"
            elif first_chunk.startswith(b"%PDF"):
                detected_ext = ".pdf"

            # Resolve extension from Content-Disposition header
            cd_ext = None
            cd = r.headers.get('content-disposition', '')
            if cd:
                m = re.findall(r'filename="?([^"]+)"?', cd)
                if m:
                    cd_ext = Path(m[0]).suffix.lower()

            # Resolve extension from URL path
            url_ext = None
            parsed_url = full_url.split('?')[0]
            url_ext = Path(parsed_url).suffix.lower()

            native_ext = detected_ext or cd_ext or url_ext or ".cbz"
            if native_ext not in ('.zip', '.cbz', '.cbr', '.rar', '.pdf'):
                # Try content-type header fallback
                content_type = r.headers.get('content-type', '').lower()
                if 'zip' in content_type:
                    native_ext = '.cbz'
                elif 'rar' in content_type:
                    native_ext = '.cbr'
                elif 'pdf' in content_type:
                    native_ext = '.pdf'
                else:
                    native_ext = '.cbz'  # ultimate fallback

            # Map format preferences to target write extension and whether to convert to pdf
            should_convert = False
            if fmt == 'pdf':
                if native_ext == '.pdf':
                    write_ext = '.pdf'
                else:
                    write_ext = native_ext
                    should_convert = True
            elif fmt == 'cbz':
                if native_ext in ('.zip', '.cbz'):
                    write_ext = '.cbz'
                elif native_ext in ('.rar', '.cbr'):
                    write_ext = '.cbr'
                else:
                    write_ext = native_ext
            elif fmt == 'cbr':
                if native_ext in ('.rar', '.cbr'):
                    write_ext = '.cbr'
                elif native_ext in ('.zip', '.cbz'):
                    write_ext = '.cbz'
                else:
                    write_ext = native_ext
            elif fmt == 'zip':
                if native_ext in ('.zip', '.cbz'):
                    write_ext = '.zip'
                elif native_ext in ('.rar', '.cbr'):
                    write_ext = '.rar'
                else:
                    write_ext = native_ext
            else:  # fmt == 'native'
                write_ext = native_ext

            # Determine base filename (without extension)
            base_filename = None
            if cd:
                m = re.findall(r'filename="?([^"]+)"?', cd)
                if m:
                    base_filename = Path(m[0]).stem
            
            if not base_filename:
                if title:
                    base_filename = sanitize_filename(title)
                else:
                    url_segment = full_url.split('/')[-1]
                    if url_segment and '?' in url_segment:
                        url_segment = url_segment.split('?')[0]
                    base_filename = Path(url_segment).stem or 'downloaded_file'

            local_filename = f"{base_filename}{write_ext}"
            file_path = os.path.join(dest_folder, local_filename)

            # Skip already-downloaded files
            if os.path.exists(file_path):
                out.print(f"[yellow][~] Already exists — skipping:[/yellow] {local_filename}")
                if progress and task_id is not None:
                    progress.remove_task(task_id)
                return

            # Skip PDF conversion if the final PDF file already exists
            if should_convert:
                pdf_file_path = Path(file_path).with_suffix('.pdf')
                if pdf_file_path.exists():
                    out.print(f"[yellow][~] Already exists (PDF) — skipping:[/yellow] {pdf_file_path.name}")
                    if progress and task_id is not None:
                        progress.remove_task(task_id)
                    return

            total_size       = int(r.headers.get('content-length', 0)) or None
            downloaded_bytes = 0

            # Update the pre-created task's total now that we know it
            if progress and task_id is not None:
                progress.update(task_id, total=total_size,
                                description=local_filename[:50])

            def _stream(prog, tid):
                """Write chunks to disk and advance the progress bar."""
                nonlocal downloaded_bytes
                with open(file_path, 'wb') as f:
                    if first_chunk:
                        f.write(first_chunk)
                        downloaded_bytes += len(first_chunk)
                        if prog and tid is not None:
                            prog.update(tid, advance=len(first_chunk))
                    for chunk in chunks_iterator:
                        if chunk:
                            f.write(chunk)
                            downloaded_bytes += len(chunk)
                            if prog and tid is not None:
                                prog.update(tid, advance=len(chunk))

            if progress and task_id is not None:
                # Concurrent mode: use the shared progress panel
                _stream(progress, task_id)
            else:
                # Single-file mode: create a dedicated progress bar
                with Progress(
                    TextColumn("[bold cyan]{task.description}", justify="right"),
                    BarColumn(bar_width=None),
                    DownloadColumn(),
                    TransferSpeedColumn(),
                    TimeRemainingColumn(),
                    console=console,
                ) as own_progress:
                    own_task = own_progress.add_task(local_filename, total=total_size)
                    _stream(own_progress, own_task)

        out.print(f"[green][+] Downloaded:[/green] {local_filename}")
        
        # Save correct final filename to history
        final_filename = Path(local_filename).with_suffix('.pdf').name if should_convert else local_filename
        add_to_history(
            title=title or base_filename,
            url=url,
            filename=final_filename,
            dest=dest_folder,
            size_bytes=downloaded_bytes,
        )
        
        if should_convert:
            convert_to_pdf(file_path)

    except requests.exceptions.RequestException as e:
        out.print(f"[red][!] Download failed for '{comic_name}': {e}[/red]")

def download_many(items: list, dest_folder: str, max_workers: int = 3, fmt: str = "pdf"):
    """
    Download *items* concurrently (up to *max_workers* at a time), showing all
    progress bars simultaneously in a single Rich panel.

    Falls back to the simple single-file path when only one item is selected.
    """
    if len(items) == 1:
        title, url, _ = items[0]
        console.print(f"\n[*] Fetching: [bold cyan]{title}[/bold cyan]")
        download_file(url, dest_folder, title=title, fmt=fmt)
        return

    console.print(
        f"\n[*] Downloading [bold]{len(items)}[/bold] item(s) concurrently "
        f"([dim]up to {max_workers} at a time[/dim])..."
    )

    with Progress(
        TextColumn("[bold cyan]{task.description}", justify="right"),
        BarColumn(bar_width=None),
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
        console=console,
    ) as progress:
        # Pre-register every task so all labels appear immediately
        task_map = {
            (title, url): progress.add_task(
                (title[:48] + "…") if len(title) > 49 else title,
                total=None,
                start=False,
            )
            for title, url, _ in items
        }

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {}
            for title, url, _ in items:
                tid = task_map[(title, url)]
                progress.start_task(tid)
                futures[executor.submit(download_file, url, dest_folder, title, progress, tid, fmt)] = title

            for future in concurrent.futures.as_completed(futures):
                try:
                    future.result()
                except Exception as e:
                    progress.console.print(
                        f"[red][!] Unexpected error for '{futures[future]}': {e}[/red]"
                    )

def interactive_mode(default_format: str = "pdf", default_filter: str = "all"):
    """
    Fully guided interactive flow: search → select → folder → download.
    No flags or arguments needed.
    """
    console.print()
    console.rule("[bold red]Comic Downloader[/bold red]")
    console.print()
    console.print("  [dim]Commands available at any prompt:[/dim]")
    console.print("    [cyan]q[/cyan] / [cyan]quit[/cyan]       → exit")
    console.print("    [cyan]history[/cyan]        → view past downloads")
    console.print("    [cyan]clear-history[/cyan]  → wipe download history")
    console.print("    [cyan]url <URL>[/cyan]      → download directly from a URL")
    console.print()
    console.rule(style="dim")
    console.print()

    while True:
        try:
            raw = input("Search for a comic: ").strip()
        except (KeyboardInterrupt, EOFError):
            console.print("\n[yellow][-] Exiting.[/yellow]")
            sys.exit(0)

        if not raw:
            continue

        cmd = raw.lower()

        if cmd in ('q', 'quit', 'exit'):
            console.print("[yellow][-] Exiting.[/yellow]")
            sys.exit(0)

        if cmd == 'history':
            show_history()
            continue

        if cmd == 'clear-history':
            clear_history()
            continue

        # Direct URL shortcut: "url https://..."
        if cmd.startswith("url "):
            direct_url = raw[4:].strip()
            if not direct_url:
                console.print("[red][!] Provide a URL after 'url'.[/red]")
                continue
            try:
                dest = input("Download folder [./downloads]: ").strip() or "./downloads"
                fmt = input(f"Output format (pdf, cbz, cbr, zip, native) [{default_format}]: ").strip().lower() or default_format
                if fmt not in ("pdf", "cbz", "cbr", "zip", "native"):
                    console.print(f"[yellow][!] Invalid format. Defaulting to {default_format}.[/yellow]")
                    fmt = default_format
            except (KeyboardInterrupt, EOFError):
                console.print("\n[yellow][-] Exiting.[/yellow]")
                sys.exit(0)
            download_file(direct_url, dest, fmt=fmt)
            continue

        # Search flow
        # Ask for filter before searching so the terminal list is already filtered
        try:
            filter_choices = "all / single / collection"
            raw_filter = input(f"Filter results [{default_filter}] ({filter_choices}): ").strip().lower() or default_filter
            if raw_filter not in ("all", "single", "collection"):
                console.print(f"[yellow][!] Unknown filter '{raw_filter}', defaulting to '{default_filter}'.[/yellow]")
                raw_filter = default_filter
        except (KeyboardInterrupt, EOFError):
            console.print("\n[yellow][-] Exiting.[/yellow]")
            sys.exit(0)
        selected_items = interactive_search(raw, filter_type=raw_filter)

        if not selected_items:
            console.print("[yellow][-] No valid selections.[/yellow]")
            try:
                if input("\nSearch again? [Y/n]: ").strip().lower() in ('n', 'no', 'q', 'quit'):
                    sys.exit(0)
            except (KeyboardInterrupt, EOFError):
                sys.exit(0)
            continue

        try:
            dest = input("\nDownload folder [./downloads]: ").strip() or "./downloads"
            fmt = input(f"Output format (pdf, cbz, cbr, zip, native) [{default_format}]: ").strip().lower() or default_format
            if fmt not in ("pdf", "cbz", "cbr", "zip", "native"):
                console.print(f"[yellow][!] Invalid format. Defaulting to {default_format}.[/yellow]")
                fmt = default_format
        except (KeyboardInterrupt, EOFError):
            console.print("\n[yellow][-] Exiting.[/yellow]")
            sys.exit(0)

        download_many(selected_items, dest, fmt=fmt)

        console.print("\n[bold green][+] All done![/bold green]")

        try:
            again = input("\nSearch for another comic? [y/N]: ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            console.print()
            sys.exit(0)
        if again not in ('y', 'yes'):
            sys.exit(0)

# ── Entry point ────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Comic Downloader — search and download comics from getcomics.org.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python cli.py                        # interactive mode (recommended)\n"
            "  python cli.py -s 'batman'            # search directly\n"
            "  python cli.py <url>                  # download from a direct URL\n"
            "  python cli.py -s 'batman' -d ~/Comics  # custom folder\n"
            "  python cli.py --history              # view past downloads\n"
            "  python cli.py --clear-history        # wipe download history\n"
        )
    )

    parser.add_argument("url",             nargs="?", help="Direct URL of the comic page to download.")
    parser.add_argument("-s", "--search",  metavar="QUERY",  help="Search for comics by title.")
    parser.add_argument("-d", "--dest",    metavar="FOLDER", default="./downloads",
                        help="Destination folder (default: ./downloads).")
    parser.add_argument("-f", "--format",  choices=["pdf", "cbz", "cbr", "zip", "native"], default="pdf",
                        help="Output file format (default: pdf). 'native' keeps the original format.")
    parser.add_argument("--filter",        choices=["all", "single", "collection"], default="all",
                        help="Pre-filter results by type: 'single' shows only #N issues, 'collection' shows TPBs/volumes (default: all).")
    parser.add_argument("--history",       action="store_true", help="Show past download history.")
    parser.add_argument("--clear-history", action="store_true", help="Clear all download history.")

    args = parser.parse_args()

    if args.history:
        show_history()

    elif args.clear_history:
        clear_history()

    elif args.search:
        selected_items = interactive_search(args.search, filter_type=args.filter)
        if not selected_items:
            console.print("[yellow][-] No valid selections. Exiting.[/yellow]")
            sys.exit(0)
        download_many(selected_items, args.dest, fmt=args.format)

    elif args.url:
        download_file(args.url, args.dest, fmt=args.format)

    else:
        interactive_mode(default_format=args.format, default_filter=args.filter)


if __name__ == "__main__":
    main()
