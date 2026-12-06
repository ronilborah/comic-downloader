"""Conservative title metadata for organizing listings, not a comics database."""

import re
import unicodedata
from urllib.parse import urlsplit, urlunsplit


YEAR = r'(?:19|20)\d{2}'
YEAR_TAG = re.compile(rf'[\[(]\s*({YEAR})(?:\s*[-–—/]\s*({YEAR}|present|ongoing))?\s*[\])]', re.I)
ISSUES = re.compile(r'#\s*(\d+(?:\.\d+)?)(?:\s*[-–—]\s*#?\s*(\d+(?:\.\d+)?))?'
                    r'|\b(?:issues?|parts?)\s+(\d+(?:\.\d+)?)(?:\s*[-–—]\s*(\d+(?:\.\d+)?))?', re.I)
VOLUME = re.compile(r'\b(?:vol(?:ume)?\.?\s*|v)(\d+)\b', re.I)


def title_metadata(title):
    cleaned = re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', title)).strip()
    year_match = YEAR_TAG.search(cleaned)
    if not year_match:
        year_match = re.search(rf'\s+({YEAR})\s*$', cleaned)
    year_start = int(year_match.group(1)) if year_match else None
    year_end = year_start
    if year_match and year_match.lastindex and year_match.lastindex > 1 and year_match.group(2):
        end = year_match.group(2)
        year_end = int(end) if end.isdigit() else 9999
        if year_end < year_start:
            year_end = year_start
    without_year = (cleaned[:year_match.start()] + cleaned[year_match.end():]).strip() if year_match else cleaned
    issue = ISSUES.search(without_year)
    issue_start = float(issue.group(1) or issue.group(3)) if issue else None
    issue_end = float(issue.group(2) or issue.group(4) or issue_start) if issue else None
    volume = VOLUME.search(without_year)
    # For issues, Vol. N can identify a relaunch; for trades it is book numbering.
    series_volume = int(volume.group(1)) if volume and issue else None
    cuts = [match.start() for match in (issue, volume) if match]
    series = without_year[:min(cuts)] if cuts else without_year
    series = re.sub(r'\s*[-–—:]?\s*\b(?:TPB|HC|Hardcover|Omnibus|Compendium|Complete Collection|Deluxe Edition)\b.*$', '', series, flags=re.I)
    series = series.strip(' -–—:#') or without_year or cleaned
    series_key = re.sub(r'\s+', ' ', series).casefold()
    group = f'{series} / Vol. {series_volume}' if series_volume is not None else series
    group_key = f'{series_key}|{series_volume if series_volume is not None else ""}'
    years = 'Unknown year' if year_start is None else str(year_start)
    if year_end is not None and year_end != year_start:
        years += f'–{year_end if year_end != 9999 else "present"}'
    return dict(series=series, series_key=series_key, series_volume=series_volume,
                group=group, group_key=group_key, year_start=year_start, year_end=year_end,
                years=years, issue_start=issue_start, issue_end=issue_end,
                book_number=int(volume.group(1)) if volume and not issue else None)


def natural_key(text):
    return tuple((1, int(part)) if part.isdigit() else (0, part.casefold())
                 for part in re.split(r'(\d+)', text))


def result_sort_key(result):
    title, _, _ = result
    meta = title_metadata(title)
    number = meta['issue_start'] if meta['issue_start'] is not None else meta['book_number']
    return (natural_key(meta['series']), meta['series_volume'] or 0,
            meta['year_start'] or 9999, number if number is not None else float('inf'), natural_key(title))


def listing_key(url):
    parsed = urlsplit(url)
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip('/'), parsed.query, ''))


def organize_results(results):
    """Deduplicate page URLs and return deterministic series/year/number order."""
    unique = {}
    for title, url, cover in results:
        key = listing_key(url)
        if key not in unique:
            unique[key] = (title, url, cover)
        elif not unique[key][2] and cover:
            previous = unique[key]
            unique[key] = (previous[0], previous[1], cover)
    return sorted(unique.values(), key=result_sort_key)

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
