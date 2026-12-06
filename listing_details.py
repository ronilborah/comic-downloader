"""Read story copy, collected contents, and edition-specific buttons from comic listings."""
from hashlib import sha256
import re
from urllib.parse import urljoin, urlsplit

from link_resolver import is_viking

FIELDS = re.compile(r'\b(Language|Image Format|File Format|Year|Size|Pages|Publisher|Writer|Artist)\s*:', re.I)
CONTENTS = re.compile(
    r'\b(?:collect(?:s|ing)|(?:this|the) collection (?:presents|contains)|'
    r'reprints|includes|contains|material from|collected (?:issues|editions?|contents))\b\s*:?\s*', re.I)
ISSUE = re.compile(r'#\s*\d|\bissues?\s+\d', re.I)
HOSTS = re.compile(r'\b(?:vikingfile|pixeldrain|mediafire|mega|terabox|wetransfer|fileq|'
                   r'zippyshare|userscloud|cloudmail|gofile|sendcm|rapidgator|buzzheavier)\b', re.I)


def clean(value):
    return ' '.join(value.split())


def book_format(title, description):
    formats = [(r'omnibus', 'Omnibus'), (r'trade paperback|TPB', 'Trade paperback'),
               (r'hardcover|HC', 'Hardcover'), (r'compendium', 'Compendium')]
    for pattern, label in formats:
        if (re.search(r'\b(?:' + pattern + r')\b', title, re.I)
                or re.search(r'\bthis (?:new |deluxe )?(?:' + pattern + r')\b', description, re.I)):
            return label
    return ''


def story_blocks(content, title):
    blocks = []
    for tag in content.find_all(['h2', 'h3', 'p', 'li']):
        value = clean(tag.get_text(' ', strip=True))
        if tag.name.startswith('h'):
            if re.search(r'\bdownload\b', value, re.I):
                break
            if CONTENTS.fullmatch(value):
                blocks.append(value)
            continue
        if tag.find(['p', 'li']):  # Some WordPress pages have unclosed paragraph tags.
            continue
        if FIELDS.search(value) and re.search(r'\bLanguage\s*:', value, re.I):
            break
        if tag.find_parent(['aside', 'nav']) or tag.select_one('.aio-button-center') or not value:
            continue
        if re.match(r'^(?:notes|screenshots|download now)\s*[:：]?$', value, re.I):
            break
        if not blocks and value.casefold().startswith(title.casefold()):
            value = value[len(title):].lstrip(' :–—-')
        if value:
            blocks.append(value)
    return blocks


def collected_contents(blocks):
    """Keep the source's series names, ranges, and qualifiers together."""
    found = []
    for pos, block in enumerate(blocks):
        for marker in CONTENTS.finditer(block):
            rest = block[marker.end():].strip()
            if not rest and pos + 1 < len(blocks):
                lines = []
                for line in blocks[pos + 1:]:
                    if not ISSUE.search(line):
                        break
                    lines.append(line)
                rest = '; '.join(lines)
            # A full stop in Vol. 2, No. 3, or an issue like #2.5 is part of the reference.
            end = re.search(r'(?<!\bvol)(?<!\bno)(?<!\bst)(?<!\bvs)[.!?](?=\s|$)', rest, re.I)
            excerpt = (rest[:end.start()] if end else rest).strip(' :;')
            if excerpt and (ISSUE.search(excerpt) or marker[0].strip().lower().startswith(('collects', 'collecting', 'reprints'))
                            and re.search(r'\d', excerpt)):
                if not any(excerpt in previous for previous in found):
                    found.append(excerpt)
    return found


def button_option(anchor, page_url, edition):
    label = clean(anchor.get_text(' ', strip=True) or anchor.get('title', '') or
                  ' '.join(image.get('alt', '') for image in anchor.find_all('img')))
    href = urljoin(page_url, anchor.get('href', ''))
    if not label or urlsplit(href).scheme not in ('http', 'https') or href == page_url:
        return None
    button = anchor.find_parent(class_='aio-button-center') or any(
        cls.startswith('aio-') for cls in anchor.get('class', []))
    if not button and not HOSTS.search(label) and not re.fullmatch(
            r'(?:mirror\s+)?download(?: now| link| mirror)?(?:\s*\d+)?', label, re.I):
        return None
    lower = label.lower()
    if 'download now' in lower:
        kind = 'direct'
    elif 'viking' in lower or is_viking(href):
        kind = 'viking'
    elif 'pixeldrain' in lower or urlsplit(href).hostname in ('pixeldrain.com', 'www.pixeldrain.com'):
        kind = 'pixeldrain'
    elif 'mediafire' in lower:
        kind = 'mediafire'
    elif 'download' in lower and not HOSTS.search(label):
        kind = 'direct'
    else:
        kind = 'browser'
    key = sha256(f'{edition}\n{kind}\n{href}'.encode()).hexdigest()
    return dict(id=key, label=label, kind=kind, url=href, edition=edition)


def parse_listing(soup, page_url, title):
    content = soup.select_one('.post-contents, .entry-content, .post-content') or soup.find('article') or soup
    blocks = story_blocks(content, title)
    if not blocks:
        meta = soup.select_one('meta[property="og:description"], meta[name="description"]')
        if meta and meta.get('content'):
            blocks = [clean(meta['content'])]
    editions, options = {}, {}
    edition = ''
    for node in content.find_all(['p', 'h3', 'h4', 'a']):
        if node.name == 'a':
            if node.has_attr('href') and not node.find_parent(['aside', 'nav']):
                option = button_option(node, page_url, edition)
                if option:
                    options[option['id']] = option
            continue
        if node.find('p'):
            continue
        value = clean(node.get_text(' ', strip=True))
        if re.fullmatch(r'(?:notes|screenshots)\s*:?', value, re.I):
            # Screenshots can occur between two edition sections.
            if value.lower().startswith('notes'):
                break
            continue
        fields = list(FIELDS.finditer(value))
        if fields and any(f[1].lower() == 'language' for f in fields):
            edition = value[:fields[0].start()].strip(' |')
            if not edition:
                preceding = node.find_previous_sibling()
                if preceding and preceding.name in ('p', 'h3', 'h4') and not preceding.find(['a', 'p']):
                    candidate = clean(preceding.get_text(' ', strip=True))
                    if candidate and len(candidate) <= 200 and not FIELDS.search(candidate):
                        edition = candidate
            edition = edition or title
            editions[edition] = {
                field[1].title(): value[field.end():end].strip(' |')
                for field, end in zip(fields, [f.start() for f in fields[1:]] + [len(value)])
            }
    description = '\n\n'.join(blocks)
    return dict(description=description, book_format=book_format(title, description), collects=collected_contents(blocks),
                editions=editions, options=list(options.values()))
