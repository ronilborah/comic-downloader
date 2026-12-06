"""Collect issue-folder pages into individual PDFs in the selected parent."""
import os
import json
from pathlib import Path
import re
import tempfile

from download_support import IMAGE_EXTENSIONS
from pdf_merge import merge_pdfs
from pdf_writer import write_image_pdf


def natural_key(path):
    return [int(part) if part.isdigit() else part.casefold() for part in re.split(r'(\d+)', str(path))]


def issue_name(first, folder):
    stem = first.stem
    # Strip a separated trailing page number, preserving the comic's issue number.
    stem = re.sub(r'(?i)[\s_.-]+(?:page[\s_.-]*)?\d+$', '', stem)
    if re.fullmatch(r'(?i)(?:(?:page|image|scan)[\s_.-]*)?\d+', first.stem) or not stem:
        stem = folder.name
        if stem.casefold() in ('images', 'pages', 'jpg', 'jpeg', 'png'):
            stem = folder.parent.name
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', '', stem).strip(' .') or folder.name


def merge_folders(roots, report=None):
    outcomes = []
    seen = set()
    for raw in roots:
        root = Path(raw).expanduser().resolve()
        if root in seen:
            continue
        seen.add(root)
        if not root.is_dir():
            outcomes.append(dict(status='failed', folder=str(root), error='Not a folder'))
            continue
        record = root / '.comic-merge.json'
        try:
            outputs = json.loads(record.read_text())
            outputs = set(outputs) if isinstance(outputs, list) and all(isinstance(x, str) for x in outputs) else set()
        except (OSError, ValueError):
            outputs = set()
        groups = []
        for directory, children, names in os.walk(root, followlinks=False):
            children[:] = sorted([name for name in children if not name.startswith('.') and name != '__MACOSX'], key=natural_key)
            folder = Path(directory)
            pages = sorted([folder / name for name in names if not name.startswith('.') and
                            not (folder / name).is_symlink() and
                            not (folder == root and name in outputs) and
                            Path(name).suffix.lower() in (*IMAGE_EXTENSIONS, '.pdf')], key=natural_key)
            if pages:
                groups.append((folder, pages))
        # Parent-level PDFs are usually outputs from a previous merge.
        if any(folder != root for folder, _ in groups):
            groups = [(folder, pages) for folder, pages in groups if folder != root or
                      any(page.suffix.lower() != '.pdf' for page in pages)]
        if not groups:
            outcomes.append(dict(status='failed', folder=str(root), error='No image or PDF pages found'))
        for folder, pages in groups:
            try:
                first = next((page for page in pages if page.suffix.lower() != '.pdf'), pages[0])
                name = issue_name(first, folder)
                with tempfile.TemporaryDirectory(dir=root, prefix='.issue-merge-') as scratch:
                    inputs, images = [], []
                    def flush():
                        if images:
                            part = Path(scratch) / f'{len(inputs):05d}.pdf'
                            write_image_pdf(images, part)
                            inputs.append(part)
                            images.clear()
                    for page in pages:
                        if page.suffix.lower() == '.pdf':
                            flush()
                            inputs.append(page)
                        else:
                            images.append(page)
                    flush()
                    index = 1
                    while True:
                        output = root / (name + (f' ({index})' if index > 1 else '') + '.pdf')
                        try:
                            merge_pdfs(inputs, output)
                            break
                        except FileExistsError:
                            index += 1
                result = dict(status='complete', folder=str(folder), path=str(output), sources=len(pages))
                outputs.add(output.name)
                temporary_record = record.with_suffix('.tmp')
                temporary_record.write_text(json.dumps(sorted(outputs)))
                os.replace(temporary_record, record)
            except Exception as exc:
                result = dict(status='failed', folder=str(folder), error=str(exc))
            outcomes.append(result)
            if report:
                report(result)
    return outcomes


def interactive_merge(path):
    roots = [path.strip().strip('"\'')]
    def report(result):
        if result['status'] == 'complete':
            print(f"Created: {result['path']}")
        else:
            print(f"Failed: {result['folder']}: {result['error']}")
    results = merge_folders(roots, report)
    if results:
        print(f"Merged {sum(r['status'] == 'complete' for r in results)} issue folders; "
              f"{sum(r['status'] == 'failed' for r in results)} failed. Source files retained.")
    return results
