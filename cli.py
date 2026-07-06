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

from rich.console import Console
from rich.table import Table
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

    table = Table(title="📚  Past Downloads", show_lines=True, border_style="dim")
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

# ── Search / parsing ───────────────────────────────────────────────────────────

def parse_articles(soup) -> list:
    """Extract comic titles, links, and cover images from a soup object."""
    results = []
    for article in soup.find_all('article'):
        h1      = article.find('h1')
        img_tag = article.find('img')

        img_url = None
        if img_tag:
            img_url = img_tag.get('data-src') or img_tag.get('src')

        if h1:
            a_tag = h1.find('a')
            if a_tag and a_tag.has_attr('href'):
                results.append((a_tag.text.strip(), a_tag['href'], img_url))
    return results

def fetch_single_page_results(query: str, page: int) -> list:
    """Fetch and parse one search-result page."""
    url = f"https://getcomics.org/page/{page}/?s={requests.utils.quote(query)}"
    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        r.raise_for_status()
        return parse_articles(BeautifulSoup(r.text, 'html.parser'))
    except Exception:
        return []

def search_comics_all(query: str) -> list:
    """
    Search getcomics.org and return all results across every pagination page,
    fetching pages 2+ concurrently.
    """
    console.print(f"[*] Searching for [bold cyan]{query!r}[/bold cyan]...")
    first_url = f"https://getcomics.org/?s={requests.utils.quote(query)}"

    try:
        response = requests.get(first_url, headers=HEADERS, timeout=15)
        response.raise_for_status()
    except requests.exceptions.RequestException as e:
        console.print(f"[red][!] Failed to fetch search results: {e}[/red]")
        sys.exit(1)

    soup    = BeautifulSoup(response.text, 'html.parser')
    results = parse_articles(soup)

    # Detect total page count
    max_page = 1
    for a in soup.find_all('a', class_='page-numbers'):
        text = a.text.replace(',', '').strip()
        if text.isdigit():
            max_page = max(max_page, int(text))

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
                    results.extend(future.result())
                    print(f"\r[*] Fetched {completed}/{max_page - 1} additional pages...", end="", flush=True)
                except Exception:
                    pass
        print()

    return results

def open_cover_preview(results: list):
    """Generate an HTML cover gallery and open it in the default browser."""
    import webbrowser

    cards_html = ""
    for idx, (title, url, img_url) in enumerate(results, start=1):
        cover   = img_url or ""
        img_tag = f'<img src="{cover}" alt="{title}" onerror="this.style.display=\'none\'">'
        cards_html += f"""
        <div class="card">
            <div class="number">#{idx}</div>
            {img_tag}
            <div class="title">{title}</div>
        </div>"""

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>Comic Search Results</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      background: #111; color: #eee;
      font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
      padding: 24px;
    }}
    h1 {{ text-align:center; margin-bottom:24px; font-size:1.4rem; color:#aaa;
          letter-spacing:.05em; text-transform:uppercase; }}
    .grid {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(180px,1fr)); gap:20px; }}
    .card {{ background:#1e1e1e; border-radius:10px; overflow:hidden;
             border:1px solid #333; transition:transform .2s,border-color .2s; }}
    .card:hover {{ transform:translateY(-4px); border-color:#e74c3c; }}
    .card img {{ width:100%; display:block; aspect-ratio:2/3; object-fit:cover; }}
    .number {{ font-size:.75rem; color:#e74c3c; font-weight:700;
               padding:8px 10px 4px; letter-spacing:.05em; }}
    .title  {{ font-size:.78rem; color:#ccc; padding:4px 10px 10px; line-height:1.4; }}
  </style>
</head>
<body>
  <h1>🎨 Comic Covers — enter numbers in your terminal to download</h1>
  <div class="grid">{cards_html}</div>
</body>
</html>"""

    with tempfile.NamedTemporaryFile(mode='w', suffix='.html', delete=False, encoding='utf-8') as f:
        f.write(html)
        tmp_path = f.name

    webbrowser.open(f'file://{tmp_path}')
    console.print("[dim][*] Cover preview opened in your browser.[/dim]")

def interactive_search(query: str) -> list:
    """
    Run the full search → display → selection flow for a given query.
    Returns the list of selected (title, url, img_url) tuples.
    """
    all_results = search_comics_all(query)

    if not all_results:
        console.print("[yellow][-] No results found.[/yellow]")
        return []

    open_cover_preview(all_results)

    console.print()
    console.rule("[bold]Search Results[/bold]")
    for idx, (title, url, _) in enumerate(all_results, start=1):
        console.print(f"  [dim]{idx:>3}.[/dim] {title}")
    console.rule(style="dim")
    console.print(f"[bold]{len(all_results)}[/bold] comics found. "
                  "Select by number, range, or [cyan]all[/cyan]. "
                  "Type [red]q[/red] to cancel.")

    while True:
        try:
            choice = input("\nSelection: ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            console.print("\n[yellow][-] Cancelled.[/yellow]")
            sys.exit(0)

        if not choice:
            continue
        if choice in ('q', 'quit', 'exit'):
            console.print("[yellow][-] Cancelled.[/yellow]")
            sys.exit(0)
        if choice == 'all':
            return all_results

        # Parse "1", "1,3", "1-4", combinations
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

            # Resolve filename from Content-Disposition header
            local_filename = None
            cd = r.headers.get('content-disposition', '')
            if cd:
                m = re.findall(r'filename="?([^"]+)"?', cd)
                if m:
                    local_filename = m[0]

            if not local_filename:
                local_filename = (
                    sanitize_filename(title) + ".cbz" if title
                    else full_url.split('/')[-1] or 'downloaded_file.cbz'
                )
                if '?' in local_filename:
                    local_filename = 'downloaded_file.cbz'

            file_path = os.path.join(dest_folder, local_filename)

            # Skip already-downloaded files
            if os.path.exists(file_path):
                out.print(f"[yellow][~] Already exists — skipping:[/yellow] {local_filename}")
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
                    for chunk in r.iter_content(chunk_size=CHUNK_SIZE):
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
        add_to_history(
            title=title or local_filename,
            url=url,
            filename=local_filename,
            dest=dest_folder,
            size_bytes=downloaded_bytes,
        )
        convert_to_pdf(file_path)

    except requests.exceptions.RequestException as e:
        out.print(f"[red][!] Download failed for '{comic_name}': {e}[/red]")


def download_many(items: list, dest_folder: str, max_workers: int = 3):
    """
    Download *items* concurrently (up to *max_workers* at a time), showing all
    progress bars simultaneously in a single Rich panel.

    Falls back to the simple single-file path when only one item is selected.
    """
    if len(items) == 1:
        title, url, _ = items[0]
        console.print(f"\n[*] Fetching: [bold cyan]{title}[/bold cyan]")
        download_file(url, dest_folder, title=title)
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
                futures[executor.submit(download_file, url, dest_folder, title, progress, tid)] = title

            for future in concurrent.futures.as_completed(futures):
                try:
                    future.result()
                except Exception as e:
                    progress.console.print(
                        f"[red][!] Unexpected error for '{futures[future]}': {e}[/red]"
                    )

# ── Interactive mode ───────────────────────────────────────────────────────────

def interactive_mode():
    """
    Fully guided interactive flow: search → select → folder → download.
    No flags or arguments needed.
    """
    console.print()
    console.rule("[bold red]🎨  Comic Downloader[/bold red]")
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
            except (KeyboardInterrupt, EOFError):
                console.print("\n[yellow][-] Exiting.[/yellow]")
                sys.exit(0)
            download_file(direct_url, dest)
            continue

        # Search flow
        selected_items = interactive_search(raw)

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
        except (KeyboardInterrupt, EOFError):
            console.print("\n[yellow][-] Exiting.[/yellow]")
            sys.exit(0)

        download_many(selected_items, dest)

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
    parser.add_argument("--history",       action="store_true", help="Show past download history.")
    parser.add_argument("--clear-history", action="store_true", help="Clear all download history.")

    args = parser.parse_args()

    if args.history:
        show_history()

    elif args.clear_history:
        clear_history()

    elif args.search:
        selected_items = interactive_search(args.search)
        if not selected_items:
            console.print("[yellow][-] No valid selections. Exiting.[/yellow]")
            sys.exit(0)
        download_many(selected_items, args.dest)

    elif args.url:
        download_file(args.url, args.dest)

    else:
        interactive_mode()


if __name__ == "__main__":
    main()
