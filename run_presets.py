"""Small, validated JSON presets for repeated run searches."""

from pathlib import Path
import json
import os
import tempfile
import threading
import math
from comic_metadata import listing_key, title_metadata

PRESET_FILE = Path.home() / '.comic_downloader_presets.json'
LOCK = threading.RLock()
FILTER_FIELDS = ('series-filter', 'title-filter', 'exclude-filter', 'year-from', 'year-to',
                 'issue-from', 'issue-to', 'group-by', 'sort-by')


def load_presets():
    with LOCK:
        try:
            data = json.loads(PRESET_FILE.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return {}
        except json.JSONDecodeError as exc:
            raise ValueError(f'Could not read presets from {PRESET_FILE}: {exc.msg}') from exc
        if not isinstance(data, dict) or not all(isinstance(entry, dict) for entry in data.values()):
            raise ValueError(f'Invalid preset file: {PRESET_FILE}')
        return data


def clean_queries(queries):
    if isinstance(queries, str):
        queries = [queries]
    if not isinstance(queries, list) or not queries:
        raise ValueError('Enter at least one title.')
    unique = {}
    for query in queries:
        if not isinstance(query, str) or not query.strip():
            raise ValueError('Each search needs a title.')
        query = query.strip()
        unique.setdefault(query.casefold(), query)
    return list(unique.values())


def preset_queries(preset):
    # Presets created by the old gallery have one literal query.
    return clean_queries(preset.get('queries', preset.get('query')))


def save_preset(data, *, replace=True):
    name = data.get('name', '').strip()
    if not name:
        raise ValueError('Enter a preset name.')
    queries = preset_queries(data)
    fmt = data.get('format', 'pdf')
    if fmt not in ('pdf', 'cbz', 'cbr', 'zip', 'native'):
        raise ValueError('Unknown output format')
    fields = data.get('filters', {})
    if not isinstance(fields, dict):
        raise ValueError('Invalid filters')
    for key in ('year-from', 'year-to', 'issue-from', 'issue-to'):
        value = fields.get(key, '')
        if value not in ('', None):
            number = float(value)
            if not math.isfinite(number) or number < 0:
                raise ValueError('Invalid year or issue number')
    for prefix in ('year', 'issue'):
        first, last = fields.get(prefix + '-from'), fields.get(prefix + '-to')
        if first not in ('', None) and last not in ('', None) and float(first) > float(last):
            raise ValueError('The start of a range must be no greater than its end')
    series_keys = data.get('series_keys', [])
    if not isinstance(series_keys, list) or not all(isinstance(key, str) for key in series_keys):
        raise ValueError('Invalid series selection')
    preset = dict(name=name, query=queries[0], queries=queries, series_keys=series_keys, format=fmt,
                  dest=str(data.get('dest') or './downloads'),
                  type=data.get('type') if data.get('type') in ('all', 'single', 'collection') else 'all',
                  filters={key: str(fields[key])[:300] if fields.get(key) is not None else '' for key in FILTER_FIELDS},
                  include_undated=bool(data.get('include_undated', False)),
                  hide_owned=bool(data.get('hide_owned', False)))
    with LOCK:
        presets = load_presets()
        if not replace and name in presets:
            raise ValueError(f'A preset named "{name}" already exists. Choose another name.')
        presets[name] = preset
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=PRESET_FILE.parent,
                                             delete=False) as file:
                temporary = file.name
                json.dump(presets, file, indent=2)
            os.replace(temporary, PRESET_FILE)
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)
    return preset


def preset_matches(result, preset, owned):
    title, url, _ = result
    meta = title_metadata(title)
    if preset.get('series_keys') and meta['group_key'] not in preset['series_keys']:
        return False
    fields = preset.get('filters', {})
    if fields.get('series-filter') and meta['group_key'] != fields['series-filter']:
        return False
    lowered = title.casefold()
    if not all(term in lowered for term in fields.get('title-filter', '').casefold().split()):
        return False
    if any(term.strip() in lowered for term in fields.get('exclude-filter', '').casefold().split(',') if term.strip()):
        return False
    for prefix, start, end in (('year', meta['year_start'], meta['year_end']),
                               ('issue', meta['issue_start'], meta['issue_end'])):
        first, last = fields.get(prefix + '-from'), fields.get(prefix + '-to')
        if first in ('', None) and last in ('', None):
            continue
        if start is None:
            if prefix == 'year' and preset.get('include_undated'):
                continue
            return False
        if (first not in ('', None) and end < float(first)) or (last not in ('', None) and start > float(last)):
            return False
    return not (preset.get('hide_owned') and (url in owned or listing_key(url) in owned))
