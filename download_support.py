"""Validate completed comic files and publish downloads atomically."""

from pathlib import Path
import os
import zipfile
import shutil
import tempfile

IMAGE_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.avif')
COMIC_EXTENSIONS = ('.cbz', '.cbr', '.zip', '.rar', '.pdf')


def validate_comic(path, _depth=0):
    path = Path(path)
    try:
        with path.open('rb') as file:
            magic = file.read(8)
            if magic.startswith(b'PK\x03\x04'):
                with zipfile.ZipFile(path) as archive:
                    names = archive.namelist()
                    if archive.testzip() is not None:
                        return False
                    if any(name.lower().endswith(IMAGE_EXTENSIONS) for name in names):
                        return True
                    nested = [name for name in names if name.lower().endswith(COMIC_EXTENSIONS)]
                    if not nested or _depth >= 3:
                        return False
                    for name in nested:
                        with tempfile.NamedTemporaryFile() as temporary, archive.open(name) as source:
                            shutil.copyfileobj(source, temporary)
                            temporary.flush()
                            if not validate_comic(temporary.name, _depth + 1):
                                return False
                    return True
            if magic.startswith(b'Rar!\x1a\x07'):
                import rarfile
                with rarfile.RarFile(path) as archive:
                    return any(not entry.isdir() and entry.filename.lower().endswith(
                        ('.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.avif')) for entry in archive.infolist())
            if magic.startswith(b'%PDF-'):
                file.seek(max(0, path.stat().st_size - 1024))
                return b'%%EOF' in file.read()
    except Exception:
        return False
    return False


def unwrap_comic(path, fmt='native', _depth=0):
    """Unpack a single-comic ZIP wrapper into a reader-ready file."""
    path = Path(path)
    if _depth >= 3 or not zipfile.is_zipfile(path):
        return path
    with zipfile.ZipFile(path) as archive:
        names = [entry.filename for entry in archive.infolist() if not entry.is_dir()]
        if any(name.lower().endswith(IMAGE_EXTENSIONS) for name in names):
            return path
        nested = [name for name in names if name.lower().endswith(COMIC_EXTENSIONS)]
        if len(nested) != 1:
            return path
        name = nested[0]
        extension = Path(name).suffix.lower()
        extension = {'.zip': '.cbz', '.rar': '.cbr'}.get(extension, extension)
        if fmt == 'zip':
            extension = {'.cbz': '.zip', '.cbr': '.rar'}.get(extension, extension)
        output = path.with_suffix(extension)
        # Use a unique temporary name, including when outer and inner extensions match.
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
                temporary = file.name
                with archive.open(name) as source:
                    shutil.copyfileobj(source, file)
            if not validate_comic(temporary):
                raise ValueError('The inner comic archive is incomplete or invalid')
            os.replace(temporary, output)
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)
    if output != path:
        path.unlink()
    return unwrap_comic(output, fmt, _depth + 1)


def save_stream(chunks, destination, expected_size=None, advance=None):
    """Never expose a partial response as the final comic filename."""
    destination = Path(destination)
    partial = destination.with_name(destination.name + '.part')
    count = 0
    with partial.open('wb') as file:
        for chunk in chunks:
            if not chunk:
                continue
            file.write(chunk)
            count += len(chunk)
            if advance:
                advance(len(chunk))
        file.flush()
        os.fsync(file.fileno())
    if expected_size is not None and count != expected_size:
        raise ValueError(f'Incomplete download: expected {expected_size} bytes, received {count}')
    if not validate_comic(partial):
        raise ValueError('The response is not a valid comic archive or complete PDF')
    os.replace(partial, destination)
    return count
