import argparse
import os
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin
import sys
import re
import concurrent.futures
import zipfile
import tempfile
from pathlib import Path

HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}

def parse_articles(soup) -> list:
    """Helper to extract comic titles and links from a soup object."""
    results = []
    for article in soup.find_all('article'):
        h1 = article.find('h1')
        img_tag = article.find('img')
        
        img_url = None
        if img_tag:
            img_url = img_tag.get('data-src') or img_tag.get('src')
            
        if h1:
            a_tag = h1.find('a')
            if a_tag and a_tag.has_attr('href'):
                title = a_tag.text.strip()
                link = a_tag['href']
                results.append((title, link, img_url))
    return results

def fetch_single_page_results(query: str, page: int) -> list:
    """Fetches and parses a single search page."""
    search_url = f"https://getcomics.org/page/{page}/?s={requests.utils.quote(query)}"
    try:
        response = requests.get(search_url, headers=HEADERS, timeout=15)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, 'html.parser')
        return parse_articles(soup)
    except Exception:
        return []

def search_comics_all(query: str) -> list:
    """
    Searches getcomics.org for the given query.
    Finds the total number of pagination pages and fetches them all concurrently.
    """
    print(f"[*] Fetching page 1 for '{query}'...")
    first_url = f"https://getcomics.org/?s={requests.utils.quote(query)}"
    
    try:
        response = requests.get(first_url, headers=HEADERS, timeout=15)
        response.raise_for_status()
    except requests.exceptions.RequestException as e:
        print(f"[!] Failed to fetch search results: {e}")
        sys.exit(1)
        
    soup = BeautifulSoup(response.text, 'html.parser')
    results = parse_articles(soup)
    
    # Try to find the max page number from pagination links
    max_page = 1
    page_numbers = soup.find_all('a', class_='page-numbers')
    for a in page_numbers:
        text = a.text.replace(',', '').strip()
        if text.isdigit():
            max_page = max(max_page, int(text))
            
    if max_page > 1:
        print(f"[*] Found {max_page} total pages. Fetching remaining pages in the background...")
        # Use ThreadPoolExecutor to fetch the rest concurrently
        # Using 8 workers to balance speed and avoiding rate limits
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            future_to_page = {
                executor.submit(fetch_single_page_results, query, p): p 
                for p in range(2, max_page + 1)
            }
            
            completed = 0
            for future in concurrent.futures.as_completed(future_to_page):
                completed += 1
                try:
                    page_results = future.result()
                    results.extend(page_results)
                    print(f"\r[*] Fetched {completed}/{max_page - 1} additional pages...", end="", flush=True)
                except Exception:
                    pass
        print()  # Newline after progress bar
        
    return results

def open_cover_preview(results: list):
    """Generates an HTML cover gallery and opens it in the default browser."""
    import webbrowser

    cards_html = ""
    for idx, (title, url, img_url) in enumerate(results, start=1):
        cover = img_url if img_url else ""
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
      background: #111;
      color: #eee;
      font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
      padding: 24px;
    }}
    h1 {{
      text-align: center;
      margin-bottom: 24px;
      font-size: 1.4rem;
      color: #aaa;
      letter-spacing: 0.05em;
      text-transform: uppercase;
    }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
      gap: 20px;
    }}
    .card {{
      background: #1e1e1e;
      border-radius: 10px;
      overflow: hidden;
      border: 1px solid #333;
      transition: transform 0.2s, border-color 0.2s;
    }}
    .card:hover {{
      transform: translateY(-4px);
      border-color: #e74c3c;
    }}
    .card img {{
      width: 100%;
      display: block;
      aspect-ratio: 2/3;
      object-fit: cover;
    }}
    .number {{
      font-size: 0.75rem;
      color: #e74c3c;
      font-weight: 700;
      padding: 8px 10px 4px;
      letter-spacing: 0.05em;
    }}
    .title {{
      font-size: 0.78rem;
      color: #ccc;
      padding: 4px 10px 10px;
      line-height: 1.4;
    }}
  </style>
</head>
<body>
  <h1>🎨 Comic Covers — enter numbers in your terminal to download</h1>
  <div class="grid">{cards_html}</div>
</body>
</html>"""

    with tempfile.NamedTemporaryFile(
        mode='w', suffix='.html', delete=False, encoding='utf-8'
    ) as f:
        f.write(html)
        tmp_path = f.name

    webbrowser.open(f'file://{tmp_path}')
    print("[*] Cover preview opened in your browser.")

def interactive_search(query: str) -> list:
    """
    Handles fetching all pages of results and user interactive selection.
    """
    all_results = search_comics_all(query)
    
    if not all_results:
        print("[-] No results found.")
        sys.exit(0)
        
    # Open cover gallery in browser for high-res preview
    open_cover_preview(all_results)

    print("\n--- Search Results ---")
    for idx, (title, url, img_url) in enumerate(all_results, start=1):
        print(f"{idx}. {title}")
        
    print("-" * 22)
    print(f"Total found: {len(all_results)} comics.")
    print("Enter numbers to download (e.g. '1', '1,3', '1-4', 'all').")
    print("Type 'q' or 'quit' to cancel.")
    
    while True:
        choice = input("\nSelection: ").strip().lower()
        
        if not choice:
            continue
                
        if choice in ['q', 'quit', 'exit']:
            print("[-] Exiting.")
            sys.exit(0)
            
        if choice == 'all':
            return all_results
            
        # Parse numeric selection
        selected_indices = set()
        parts = choice.split(',')
        valid = True
        
        for part in parts:
            part = part.strip()
            if not part:
                continue
            if '-' in part:
                try:
                    start, end = map(int, part.split('-'))
                    selected_indices.update(range(start, end + 1))
                except ValueError:
                    print(f"[!] Invalid range format: {part}")
                    valid = False
            elif part.isdigit():
                selected_indices.add(int(part))
            else:
                print(f"[!] Invalid input: {part}")
                valid = False
                
        if not valid:
            continue
                
        selected_items = []
        for idx in sorted(selected_indices):
            if 1 <= idx <= len(all_results):
                selected_items.append(all_results[idx - 1])
            else:
                print(f"[!] Index {idx} is out of range.")
                
        if selected_items:
            return selected_items

def sanitize_filename(name: str) -> str:
    """Removes invalid characters from filenames."""
    return re.sub(r'[\\/*?:"<>|]', "", name).strip()

def convert_to_pdf(archive_path: str):
    archive_path = Path(archive_path)
    ext = archive_path.suffix.lower()
    if ext not in ['.zip', '.cbz', '.cbr', '.rar']:
        return

    print(f"[*] Processing archive: {archive_path.name}")
    
    try:
        from PIL import Image
    except ImportError:
        print("[!] Pillow is required for PDF conversion. Please run: pip install Pillow")
        return

    with tempfile.TemporaryDirectory() as temp_dir:
        # Extraction
        if ext in ['.zip', '.cbz']:
            try:
                with zipfile.ZipFile(archive_path, 'r') as zf:
                    zf.extractall(temp_dir)
            except Exception as e:
                print(f"[!] Failed to extract {archive_path.name}: {e}")
                return
        elif ext in ['.cbr', '.rar']:
            try:
                import rarfile
                import shutil
                if shutil.which("unar"):
                    rarfile.UNRAR_TOOL = "unar"
                with rarfile.RarFile(archive_path, 'r') as rf:
                    rf.extractall(temp_dir)
            except ImportError:
                print("[!] rarfile is required for .cbr support. Please run: pip install rarfile")
                return
            except Exception as e:
                print(f"[!] Failed to extract {archive_path.name}: {e}")
                return

        # Find images
        image_files = []
        for root, dirs, files in os.walk(temp_dir):
            for file in files:
                if file.lower().endswith(('.png', '.jpg', '.jpeg', '.webp', '.bmp', '.gif')):
                    image_files.append(os.path.join(root, file))
        
        if not image_files:
            print("[!] No images found in the archive.")
            return

        # Sort images alphanumerically
        def natural_sort_key(s):
            return [int(text) if text.isdigit() else text.lower()
                    for text in re.split('([0-9]+)', s)]
        
        image_files.sort(key=natural_sort_key)
        
        print(f"[*] Compiling {len(image_files)} images into PDF...")
        try:
            images = []
            first_image = None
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
                first_image.save(
                    pdf_path, 
                    "PDF", 
                    resolution=100.0, 
                    save_all=True, 
                    append_images=images
                )
                print(f"[+] Created PDF: {pdf_path.name}")
                
                # Cleanup images in memory
                first_image.close()
                for img in images:
                    img.close()
                    
                # Delete original archive
                try:
                    os.remove(archive_path)
                    print(f"[*] Deleted original archive: {archive_path.name}")
                except Exception as e:
                    print(f"[!] Could not delete original archive: {e}")
        except Exception as e:
            print(f"[!] Failed to create PDF: {e}")

def download_file(url: str, dest_folder: str, title: str = None):
    """
    Scrapes the given URL for a 'Download Now' link and downloads the file.
    """
    if not os.path.exists(dest_folder):
        os.makedirs(dest_folder)
        
    comic_name = title if title else url
    print(f"\n[*] Fetching page for: {comic_name}")
    
    try:
        response = requests.get(url, headers=HEADERS, timeout=10)
        response.raise_for_status()
    except requests.exceptions.RequestException as e:
        print(f"[!] Failed to fetch the page: {e}")
        return
    
    soup = BeautifulSoup(response.text, 'html.parser')
    
    # Generic logic to find a download link
    download_link = None
    
    # Check anchor text and title attributes
    for a_tag in soup.find_all('a', href=True):
        text = a_tag.text.lower()
        title_attr = a_tag.get('title', '').lower()
        if 'download now' in text or 'download now' in title_attr:
            download_link = a_tag['href']
            break
            
    # Check for image buttons acting as download links
    if not download_link:
        for img in soup.find_all('img'):
            if 'download' in img.get('alt', '').lower():
                parent = img.find_parent('a')
                if parent and parent.has_attr('href'):
                    download_link = parent['href']
                    break
                    
    if not download_link:
        print(f"[!] Could not find a 'Download Now' link on {url}.")
        return
        
    full_url = urljoin(url, download_link)
    print(f"[*] Found download link: {full_url}")
    
    print(f"[*] Resolving and downloading file...")
    try:
        # Stream the request to get headers without downloading everything into memory
        with requests.get(full_url, stream=True, headers=HEADERS, timeout=15) as r:
            r.raise_for_status()
            
            # Determine filename from Content-Disposition header
            local_filename = None
            content_disposition = r.headers.get('content-disposition')
            if content_disposition:
                fname_match = re.findall(r'filename="?([^"]+)"?', content_disposition)
                if fname_match:
                    local_filename = fname_match[0]
            
            # Fallback filename if not provided by header
            if not local_filename:
                if title:
                    local_filename = sanitize_filename(title) + ".cbz"
                else:
                    # Fallback to URL part
                    local_filename = full_url.split('/')[-1]
                    if not local_filename or '?' in local_filename:
                        local_filename = 'downloaded_file.cbz'
                        
            file_path = os.path.join(dest_folder, local_filename)
            print(f"[*] Saving to: {file_path}")
            
            with open(file_path, 'wb') as f:
                for chunk in r.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
        print("[+] Download completed successfully!")
        convert_to_pdf(file_path)
    except requests.exceptions.RequestException as e:
        print(f"[!] Failed to download the file: {e}")

def interactive_mode():
    """
    Fully interactive mode: guides the user through search → select → download
    with no flags or arguments needed.
    """
    print("=" * 40)
    print("  🎨  Comic Downloader  ")
    print("=" * 40)
    print("  Commands at any prompt:")
    print("    q / quit  → exit")
    print("    url <URL> → jump straight to a direct download")
    print("=" * 40)
    print()

    while True:
        # --- Step 1: get query or URL ---
        try:
            raw = input("Search for a comic (or 'url <URL>' to download directly): ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\n[-] Exiting.")
            sys.exit(0)

        if not raw:
            continue

        if raw.lower() in ('q', 'quit', 'exit'):
            print("[-] Exiting.")
            sys.exit(0)

        # Direct URL shortcut
        if raw.lower().startswith("url "):
            direct_url = raw[4:].strip()
            if not direct_url:
                print("[!] Please provide a URL after 'url'.")
                continue
            try:
                dest = input(f"Download folder [./downloads]: ").strip() or "./downloads"
            except (KeyboardInterrupt, EOFError):
                print("\n[-] Exiting.")
                sys.exit(0)
            download_file(direct_url, dest)
            break

        # --- Step 2: search ---
        query = raw
        selected_items = interactive_search(query)

        if not selected_items:
            print("[-] No valid selections made.")
            again = input("\nSearch again? [Y/n]: ").strip().lower()
            if again in ('n', 'no', 'q', 'quit'):
                print("[-] Exiting.")
                sys.exit(0)
            continue

        # --- Step 3: destination folder ---
        try:
            dest = input(f"\nDownload folder [./downloads]: ").strip() or "./downloads"
        except (KeyboardInterrupt, EOFError):
            print("\n[-] Exiting.")
            sys.exit(0)

        # --- Step 4: download ---
        print(f"\n[*] Starting download of {len(selected_items)} item(s) to '{dest}'...")
        for title, target_url, _ in selected_items:
            download_file(target_url, dest, title=title)

        print("\n[+] All done!")
        try:
            again = input("\nSearch for another comic? [y/N]: ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            print()
            sys.exit(0)
        if again not in ('y', 'yes'):
            sys.exit(0)


def main():
    parser = argparse.ArgumentParser(
        description="Comic Downloader — search and download comics from getcomics.org.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python cli.py                    # interactive mode (no args needed!)\n"
            "  python cli.py -s 'batman'        # search directly\n"
            "  python cli.py <url>              # download from a direct URL\n"
            "  python cli.py -s 'batman' -d ~/Comics  # custom download folder\n"
        )
    )

    parser.add_argument("url", nargs="?", help="Direct URL of the comic page to download.")
    parser.add_argument("-s", "--search", metavar="QUERY", help="Search query to find comics.")
    parser.add_argument("-d", "--dest", default="./downloads", metavar="FOLDER",
                        help="Destination folder (default: ./downloads).")

    args = parser.parse_args()

    if args.search:
        selected_items = interactive_search(args.search)
        if not selected_items:
            print("[-] No valid selections made. Exiting.")
            sys.exit(0)
        print(f"\n[*] Starting bulk download of {len(selected_items)} item(s)...")
        for title, target_url, _ in selected_items:
            download_file(target_url, args.dest, title=title)

    elif args.url:
        download_file(args.url, args.dest)

    else:
        # No arguments → drop into interactive mode
        interactive_mode()

if __name__ == "__main__":
    main()
