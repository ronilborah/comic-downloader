"""HTTP downloads with validated range resume and atomic publication."""
import itertools
import json
import os
from pathlib import Path
import re
import time

import requests

from download_support import validate_comic


class InvalidDownload(ValueError):
    pass


def extension(data):
    for magic, suffix in ((b'PK\x03\x04', '.cbz'), (b'Rar!\x1a\x07', '.cbr'), (b'%PDF-', '.pdf')):
        if data.startswith(magic):
            return suffix
    raise InvalidDownload('Download returned an empty response or a non-comic page')


def transfer(session, url, base, *, source, referer, fmt='native', update=None,
             notice=None, attempts=12, sleep=None):
    """Resume only the same source and HTTP entity; an ignored Range restarts safely.

    Partial files and validators survive process restarts. Completed files are
    replaced only after length and archive checks. No validator means restart.
    """
    base = Path(base)
    sleep = sleep or time.sleep
    partial = metadata = None
    state = {}
    for suffix in ('.cbz', '.cbr', '.pdf', '.zip', '.rar'):
        candidate = Path(str(base) + suffix + '.part')
        info = candidate.with_name(candidate.name + '.json')
        try:
            saved = json.loads(info.read_text())
            if saved.get('source') == source and candidate.is_file():
                partial, metadata, state = candidate, info, saved
                break
        except (OSError, ValueError):
            pass
    for attempt in range(attempts):
        offset = partial.stat().st_size if partial and partial.exists() else 0
        validator = state.get('etag') or state.get('modified')
        if not validator:
            offset = 0
        headers = {'Accept-Encoding': 'identity'}
        if referer:
            headers['Referer'] = referer
        if offset:
            headers.update(Range=f'bytes={offset}-', **{'If-Range': validator})
        try:
            with session.get(url, stream=True, timeout=(10, 30), headers=headers) as response:
                if response.status_code == 416 and offset:
                    # A prior request may have received the entire file before disconnecting.
                    total = re.fullmatch(r'bytes \*/(\d+)', response.headers.get('Content-Range', ''))
                    if total and int(total[1]) == offset and validate_comic(partial):
                        destination = partial.with_name(partial.name[:-5])
                        os.replace(partial, destination)
                        metadata.unlink(missing_ok=True)
                        return destination
                    state = {}
                    continue
                if response.status_code >= 400 and 'application/json' in response.headers.get('Content-Type', ''):
                    try:
                        payload = response.json()
                        if isinstance(payload, dict) and payload.get('message'):
                            raise requests.HTTPError(f"HTTP {response.status_code}: {payload['message']} ({response.url})", response=response)
                    except (ValueError, TypeError):
                        pass
                response.raise_for_status()
                chunks = response.iter_content(chunk_size=65536)
                total = None
                if response.status_code == 206:
                    match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', response.headers.get('Content-Range', ''))
                    if not match or int(match[1]) != offset or int(match[2]) >= int(match[3]):
                        state = {}
                        raise requests.ConnectionError('Invalid resume response; restarting safely')
                    total = int(match[3])
                    current_validator = response.headers.get('ETag') or response.headers.get('Last-Modified')
                    if offset and (current_validator and current_validator != validator or
                                   state.get('total') is not None and total != state['total']):
                        state = {}
                        raise requests.ConnectionError('Remote file changed; restarting safely')
                else:
                    offset = 0  # Server ignored Range, or If-Range detected a changed file.
                    length = response.headers.get('content-length')
                    if length and not response.headers.get('content-encoding'):
                        total = int(length)
                if offset == 0:
                    first = b''
                    while len(first) < 8:
                        chunk = next(chunks, None)
                        if chunk is None:
                            break
                        first += chunk
                    suffix = extension(first)
                    if fmt == 'zip':
                        suffix = {'.cbz': '.zip', '.cbr': '.rar'}.get(suffix, suffix)
                    partial = Path(str(base) + suffix + '.part')
                    metadata = partial.with_name(partial.name + '.json')
                    chunks = itertools.chain([first], chunks)
                etag = response.headers.get('ETag', '')
                if etag.startswith('W/'):
                    etag = ''
                state = dict(source=source, etag=etag, modified=response.headers.get('Last-Modified'), total=total)
                temporary = metadata.with_name(metadata.name + '.tmp')
                temporary.write_text(json.dumps(state))
                os.replace(temporary, metadata)
                count = offset
                if update:
                    update(count, total)
                with partial.open('ab' if offset else 'wb') as output:
                    for chunk in chunks:
                        if chunk:
                            output.write(chunk)
                            count += len(chunk)
                            if update:
                                update(count, total)
                    output.flush()
                    os.fsync(output.fileno())
                if total is not None and count != total:
                    raise requests.ConnectionError(f'Incomplete download: {count}/{total} bytes')
                if not validate_comic(partial):
                    state = {}
                    metadata.unlink(missing_ok=True)
                    raise InvalidDownload('Downloaded archive or PDF is corrupt; partial retained for inspection')
                destination = partial.with_name(partial.name[:-5])
                os.replace(partial, destination)
                metadata.unlink(missing_ok=True)
                return destination
        except requests.RequestException as exc:
            status = getattr(getattr(exc, 'response', None), 'status_code', None)
            if status and status not in (408, 429, 500, 502, 503, 504):
                raise
            if attempt == attempts - 1:
                raise
            delay = min(30, 2 ** (attempt + 1))
            if notice:
                notice(f'Connection interrupted; retry {attempt + 1}/{attempts - 1} in {delay}s. Partial file retained.')
            sleep(delay)
    raise requests.ConnectionError('Download could not be completed')
