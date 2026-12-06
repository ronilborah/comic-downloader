"""Validated, atomic PDF merging with bounded source-file handles."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


def check_backend():
    if shutil.which('pdfunite') and shutil.which('pdfinfo'):
        return 'poppler'
    try:
        import pypdf
        return 'pypdf'
    except ImportError as exc:
        raise ValueError('PDF merging needs pypdf (pip install pypdf), or Poppler (brew install poppler on macOS).') from exc


def poppler_pages(path):
    result = subprocess.run(['pdfinfo', str(path)], capture_output=True, text=True, check=True, timeout=120)
    if re.search(r'^Encrypted:\s+yes', result.stdout, re.M):
        raise ValueError(f'Encrypted PDF: {path}')
    match = re.search(r'^Pages:\s+(\d+)', result.stdout, re.M)
    if not match or int(match[1]) < 1:
        raise ValueError(f'Empty or unreadable PDF: {path}')
    return int(match[1])


def merge_pdfs(paths, destination):
    """Publish exclusively after page-count validation; never overwrite user files."""
    paths, destination = [Path(p).resolve() for p in paths], Path(destination).resolve()
    if not paths:
        raise ValueError('No source PDFs')
    backend = check_backend()
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix='.merge-') as directory:
        temporary = Path(directory) / 'merged.pdf'
        if backend == 'poppler':
            expected = sum(poppler_pages(path) for path in paths)
            current, level = paths, 0
            # pdfunite holds its inputs open: limit every invocation to 24 files.
            while len(current) > 24:
                next_level = []
                for index in range(0, len(current), 24):
                    chunk = Path(directory) / f'{level}-{index}.pdf'
                    subprocess.run(['pdfunite', *map(str, current[index:index+24]), str(chunk)],
                                   capture_output=True, check=True, timeout=1800)
                    next_level.append(chunk)
                current, level = next_level, level + 1
            subprocess.run(['pdfunite', *map(str, current), str(temporary)],
                           capture_output=True, check=True, timeout=1800)
            actual = poppler_pages(temporary)
        else:
            from pypdf import PdfReader, PdfWriter
            writer = PdfWriter()
            try:
                expected = 0
                for path in paths:
                    with path.open('rb') as source:
                        reader = PdfReader(source, strict=True)
                        if reader.is_encrypted or not len(reader.pages):
                            raise ValueError(f'Unreadable or empty PDF: {path}')
                        expected += len(reader.pages)
                        writer.append(reader, import_outline=False)
                with temporary.open('wb') as output:
                    writer.write(output)
                with temporary.open('rb') as source:
                    actual = len(PdfReader(source).pages)
            finally:
                writer.close()
        if actual != expected:
            raise ValueError(f'Merged PDF page count {actual} differs from expected {expected}')
        os.link(temporary, destination)
