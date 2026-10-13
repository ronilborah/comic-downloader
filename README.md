# Comic Downloader

A CLI tool to search and download comics from [getcomics.org](https://getcomics.org), with a visual cover preview, real-time progress bars, and a persistent download history.

---

## Features

- **Full-text search** — searches all result pages concurrently
- **Cover preview** — opens a browser gallery so you can browse covers before downloading
- **Reliable cover loading** — fetches covers locally with referrer headers and retries, recognizes lazy/responsive images, and checks the comic page for alternative covers. Successful covers are cached in `.cover_cache/` for future searches; unavailable covers have a Retry button. The first covers load immediately and the rest load as you scroll.
- **Organized search** — groups results by series or year, sorts issues numerically, and filters by series, title keywords, year range, and issue range. Select a whole visible group or all filtered results to download a run. Terminal results also show series groups and years.
- **Resilient search** — retries temporary search failures, removes duplicate listings, keeps a stable result order, and reports any pages it could not retrieve.
- **Progress bar** — shows filename, download speed, size, and ETA live
- **Download history** — tracks every download; view or clear it any time
- **Skip duplicates** — automatically skips files you've already downloaded
- **Auto PDF conversion** — converts CBZ/CBR/ZIP archives to PDF after download (optional)
- **Flexible output formats** — choose to keep archives in their native formats (`.cbz`, `.cbr`, `.zip`) or convert to `.pdf`
- **Rich terminal output** — colored, structured output throughout

---

## Installation

```bash
# 1. Clone the repo
git clone https://github.com/your-username/comic-downloader.git
cd comic-downloader

# 2. Create a virtual environment (optional but recommended)
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt
```

> **macOS only — CBR/RAR support:** Install `unar` for RAR extraction:
> ```bash
> brew install unar
> ```

---

## Usage

### Interactive mode (recommended — no flags needed)

```bash
python cli.py
```

You'll be guided step by step:
1. Enter a search query (or a direct URL, or `history`)
2. A browser window opens with cover art for every result
3. Pick what to download: `1`, `1,3`, `1-4`, or `all`
4. Confirm the download folder (default: `./downloads`)
5. Files download with a live progress bar, then auto-convert to PDF

To find a particular run in the browser gallery:

1. Choose the **Series** (numbered relaunch volumes are separated when the title identifies them).
2. Set **From year / Through year**, then switch to **Single Issues** or **Collections** as appropriate.
3. Optionally set **From issue / Through issue** or narrow titles with writer/story keywords.
4. Use **Select visible** or **Select group**, then review **Download Selected**.

Series and years come from listing titles, not a verified run database. Undated titles show **Unknown year**; a checkbox includes them when filtering by year. Date and issue ranges match overlapping bundles, which may contain material outside your chosen range. Collections and single issues can cover the same material. Selections remain selected when you change filters, and the header counts selected items hidden by the current filters.

---

### Search directly

```bash
python cli.py -s "batman"
python cli.py -s "batman" -d ~/Comics   # custom folder
```

### Download from a direct URL

```bash
python cli.py https://getcomics.org/dc/batman-vol-1/
```

### View download history

```bash
python cli.py --history
```

Or inside interactive mode: type `history` at the search prompt.

### Clear download history

```bash
python cli.py --clear-history
```

Or inside interactive mode: type `clear-history`.

---

## Interactive commands

These can be typed at the **search prompt** inside interactive mode:

| Command           | Action                              |
|-------------------|-------------------------------------|
| `q` / `quit`      | Exit the program                    |
| `history`         | Show past download table            |
| `clear-history`   | Wipe all history                    |
| `url <URL>`       | Download directly from a URL        |

---

## Selection syntax

After results are shown, pick what to download:

| Input     | Meaning                        |
|-----------|--------------------------------|
| `1`       | Download item #1               |
| `1,3,5`   | Download items 1, 3, and 5     |
| `1-4`     | Download items 1 through 4     |
| `all`     | Download everything            |
| `q`       | Cancel and go back             |

---

## Options

```
usage: python cli.py [-h] [-s QUERY] [-d FOLDER] [-f {pdf,cbz,cbr,zip,native}] [--history] [--clear-history] [url]

positional arguments:
  url                 Direct URL of the comic page to download

options:
  -s, --search QUERY      Search for comics by title
  -d, --dest   FOLDER     Download folder (default: ./downloads)
  -f, --format FORMAT     Output file format: pdf, cbz, cbr, zip, native (default: pdf)
  --history               Show past download history
  --clear-history         Clear all download history
```

---

## Requirements

| Package        | Purpose                          |
|----------------|----------------------------------|
| `requests`     | HTTP requests                    |
| `beautifulsoup4` | HTML parsing                   |
| `Pillow`       | Image processing / PDF creation  |
| `rarfile`      | CBR/RAR archive extraction       |
| `rich`         | Progress bars, colors, tables    |

---

## History file

Downloads are recorded in `~/.comic_downloader_history.json`. Each entry stores:
- Title, source URL, filename, destination folder
- Download date and file size (MB)

---

## License

MIT
