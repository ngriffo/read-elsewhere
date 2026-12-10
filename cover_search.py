"""On-demand public cover metadata, with no account, keys, or image downloads.

Search: https://openlibrary.org/dev/docs/api/search
Covers: https://openlibrary.org/dev/docs/api/covers
Only an explicit caller action should invoke search_covers. Image URLs are hints;
the server must use fetch_resource again before downloading a selected image.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

from lxml import etree, html as lhtml

from articles import ArticleError
from source_fetch import fetch_resource

MAX_RESULTS = 8
MAX_METADATA_BYTES = 5 * 1024 * 1024
_FIELDS = 'key,title,author_name,first_publish_year,cover_i'


def safe_url(value, base=None):
    """Validate a public HTTP(S) URL syntactically; fetch_resource validates DNS."""
    if not isinstance(value, str) or not value.strip() or len(value) > 8192 or any(ord(c) < 32 for c in value):
        raise ArticleError('Use a public http or https book page or image URL.')
    value = urljoin(base, value.strip()) if base else value.strip()
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() not in ('http', 'https') or not parsed.hostname:
            raise ValueError()
        if parsed.username is not None or parsed.password is not None:
            raise ValueError()
        hostname = parsed.hostname.encode('idna').decode('ascii').lower().rstrip('.')
        if parsed.port is not None and parsed.port not in (80, 443):
            raise ValueError()
        if hostname == 'localhost' or hostname.endswith(('.localhost', '.local', '.internal')) or '.' not in hostname:
            raise ValueError()
        try:
            address = ipaddress.ip_address(hostname)
        except ValueError:
            address = None
        if address is not None and not address.is_global:
            raise ValueError()
        netloc = hostname + (':' + str(parsed.port) if parsed.port else '')
        return urlunsplit((parsed.scheme.lower(), netloc, parsed.path or '/', parsed.query, ''))
    except (ValueError, UnicodeError):
        raise ArticleError('Use a public http or https URL without passwords or local network addresses.') from None


def _text(value, limit=500):
    return re.sub(r'\s+', ' ', value).strip()[:limit] if isinstance(value, str) else ''


def _candidate(title, author, image_url, source_url, source_name, year=None):
    try:
        image_url, source_url = safe_url(image_url, source_url), safe_url(source_url)
    except ArticleError:
        return None
    title = _text(title)
    if not title:
        return None
    result = {'id': hashlib.sha256((source_url + '\n' + image_url).encode()).hexdigest()[:24],
              'title': title, 'author': _text(author, 300), 'image_url': image_url,
              'source_url': source_url, 'source_name': _text(source_name, 100)}
    match = re.search(r'\b([12][0-9]{3})\b', str(year or ''))
    if match:
        result['year'] = int(match.group(1))
    return result


def _isbn(query):
    compact = re.sub(r'[\s-]', '', re.sub(r'^ISBN(?:-1[03])?\s*:?\s*', '', query, flags=re.I)).upper()
    if re.fullmatch(r'\d{9}[\dX]', compact):
        if sum((10-i) * (10 if char == 'X' else int(char)) for i, char in enumerate(compact)) % 11:
            raise ArticleError('That ISBN has an invalid check digit. Check the number or search by title.')
        return compact
    if re.fullmatch(r'\d{13}', compact):
        if sum(int(char) * (1 if i % 2 == 0 else 3) for i, char in enumerate(compact)) % 10:
            raise ArticleError('That ISBN has an invalid check digit. Check the number or search by title.')
        return compact
    return None


def _catalog_search(query, author):
    isbn = _isbn(query)
    if isbn:
        return _isbn_covers(isbn)
    params = {'title': query}
    if author:
        params['author'] = author
    params.update(fields=_FIELDS, limit=MAX_RESULTS)
    try:
        response = fetch_resource('https://openlibrary.org/search.json?' + urlencode(params),
                                  max_bytes=MAX_METADATA_BYTES, accept='application/json')
        payload = json.loads(response['data'])
    except (ArticleError, ValueError, TypeError, UnicodeError, RecursionError):
        raise ArticleError('The public cover catalog could not be reached. Try again, paste a publisher or Amazon book-page URL, or choose a cover file.') from None
    if not isinstance(payload, dict) or not isinstance(payload.get('docs', []), list):
        raise ArticleError('The cover catalog returned an unreadable response. Please try again.')
    found, seen = [], set()
    for entry in payload.get('docs', [])[:40]:
        if not isinstance(entry, dict):
            continue
        cover = entry.get('cover_i')
        key = entry.get('key', '')
        if isinstance(key, str) and re.fullmatch(r'OL\d+W', key):
            key = '/works/' + key
        if not isinstance(key, str) or not re.fullmatch(r'/(?:works/OL\d+W|books/OL\d+M)', key):
            continue
        if not isinstance(cover, int) or isinstance(cover, bool) or cover <= 0 or cover in seen:
            continue
        authors = entry.get('author_name', [])
        names = ', '.join(_text(name, 150) for name in authors[:5]) if isinstance(authors, list) else ''
        candidate = _candidate(entry.get('title'), names,
                               'https://covers.openlibrary.org/b/id/%d-L.jpg?default=false' % cover,
                               'https://openlibrary.org' + key, 'Open Library', entry.get('first_publish_year'))
        if candidate:
            seen.add(cover)
            found.append(candidate)
        if len(found) == MAX_RESULTS:
            break
    return found


def _isbn_covers(isbn):
    """Use only covers attached to the exact ISBN edition, never its work cover."""
    try:
        response = fetch_resource('https://openlibrary.org/isbn/' + isbn + '.json',
                                  max_bytes=MAX_METADATA_BYTES, accept='application/json')
        edition = json.loads(response['data'])
    except ArticleError as error:
        if 'HTTP 404' in str(error):
            return []
        raise ArticleError('The ISBN cover lookup could not be reached. Try again or search by title.') from None
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise ArticleError('The ISBN catalog returned unreadable metadata. Try again or search by title.') from None
    if not isinstance(edition, dict):
        raise ArticleError('The ISBN catalog returned unreadable metadata. Try again or search by title.')
    covers = edition.get('covers', [])
    covers = list(dict.fromkeys(number for number in covers if isinstance(number, int)
                               and not isinstance(number, bool) and number > 0))[:MAX_RESULTS] if isinstance(covers, list) else []
    if not covers:
        return []
    key = edition.get('key', '')
    source_url = 'https://openlibrary.org' + key if isinstance(key, str) and re.fullmatch(r'/books/OL\d+M', key) else 'https://openlibrary.org/isbn/' + isbn
    authors = edition.get('authors', [])
    authors = authors if isinstance(authors, list) else []
    names = [_text(person.get('name'), 150) for person in authors if isinstance(person, dict) and _text(person.get('name'))]
    author = ', '.join(names[:5]) or _text(edition.get('by_statement'), 300)
    if not author:
        # One optional author metadata request keeps ISBN lookup bounded.
        author_key = next((person.get('key') for person in authors if isinstance(person, dict)
                           and isinstance(person.get('key'), str) and re.fullmatch(r'/authors/OL\d+A', person['key'])), None)
        author_url = ('https://openlibrary.org' + author_key + '.json') if author_key else (
            'https://openlibrary.org/search.json?' + urlencode({'q': 'isbn:' + isbn, 'fields': 'author_name', 'limit': 1}))
        try:
            person_response = fetch_resource(author_url, max_bytes=1024 * 1024, accept='application/json')
            person = json.loads(person_response['data'])
            if isinstance(person, dict) and author_key:
                author = _text(person.get('name'), 200)
            elif isinstance(person, dict) and isinstance(person.get('docs'), list) and person['docs']:
                entry = person['docs'][0]
                names = entry.get('author_name', []) if isinstance(entry, dict) else []
                author = ', '.join(_text(name, 150) for name in names[:5]) if isinstance(names, list) else ''
        except (ArticleError, ValueError, TypeError, UnicodeError, RecursionError):
            pass
    found = []
    for cover in covers:
        candidate = _candidate(edition.get('title'), author,
                               'https://covers.openlibrary.org/b/id/%d-L.jpg?default=false' % cover,
                               source_url, 'Open Library', edition.get('publish_date'))
        if candidate:
            found.append(candidate)
    return found


def _book_json(tree):
    """Read published Book/Product JSON-LD only; never execute embedded scripts."""
    items = []
    for script in tree.xpath('//script[translate(@type,"ABCDEFGHIJKLMNOPQRSTUVWXYZ","abcdefghijklmnopqrstuvwxyz")="application/ld+json"]')[:20]:
        if len(script.text or '') > 500000:
            continue
        try:
            queue = [(json.loads(script.text or ''), 0)]
        except (ValueError, TypeError, RecursionError):
            continue
        visited = 0
        while queue and visited < 100:
            item, depth = queue.pop(0)
            visited += 1
            if depth > 5:
                continue
            if isinstance(item, list):
                queue.extend((child, depth+1) for child in item[:30])
            elif isinstance(item, dict):
                types = item.get('@type', [])
                types = [types] if isinstance(types, str) else types if isinstance(types, list) else []
                if any(str(kind).rsplit('/', 1)[-1] in ('Book', 'Product') for kind in types):
                    items.append(item)
                queue.extend((value, depth+1) for key, value in item.items()
                             if key in ('@graph', 'mainEntity', 'itemListElement', 'item') and isinstance(value, (dict, list)))
    return items


def _page_covers(url, author):
    url = safe_url(url)
    try:
        response = fetch_resource(url, max_bytes=MAX_METADATA_BYTES, accept='text/html,application/xhtml+xml')
    except ArticleError:
        raise ArticleError('This book page could not be read publicly. Search by title or ISBN instead, or choose a cover file.') from None
    source_url = safe_url(response['url'])
    if response.get('kind') != 'html':
        raise ArticleError('Paste the public book-page URL, rather than a download link, or search by title or ISBN.')
    data = response['data']
    try:
        if isinstance(data, bytes):
            try:
                data = data.decode('utf-8')
            except UnicodeDecodeError:
                pass
        tree = lhtml.fromstring(data, parser=lhtml.HTMLParser(no_network=True, recover=True))
    except (etree.ParserError, ValueError, TypeError):
        raise ArticleError('This page has no readable cover metadata. Search by title or ISBN instead.') from None
    metadata = {}
    for node in tree.xpath('//meta[@content]')[:1000]:
        key = (node.get('property') or node.get('name') or node.get('itemprop') or '').lower()
        if key:
            metadata.setdefault(key, []).append(node.get('content', ''))
    first = lambda key: next((value for value in metadata.get(key, []) if value.strip()), '')
    title = _text(first('og:title') or first('twitter:title') or ''.join(tree.xpath('//title/text()')))
    body_start = _text(' '.join(tree.xpath('//body//text()[not(ancestor::script) and not(ancestor::style)]')), 6000)
    blocked = bool(tree.xpath('//input[@name="captchacharacters"] | //form[contains(@action,"validateCaptcha")]'))
    blocked = blocked or bool(re.fullmatch(r'(?:amazon\s+)?(?:robot check|captcha|access denied|just a moment)[.!\s]*', title, re.I))
    blocked = blocked or bool(re.search(r'enter the characters you see below|make sure you.re not a robot|type the characters you see in this image', body_start, re.I))
    password = tree.xpath('//input[translate(@type,"ABCDEFGHIJKLMNOPQRSTUVWXYZ","abcdefghijklmnopqrstuvwxyz")="password"]')
    blocked = blocked or bool(password and re.search(r'\b(?:sign[ -]?in|log[ -]?in)\b', title, re.I))
    if blocked:
        raise ArticleError('This page requires sign-in or a security check. Search by title or ISBN instead, or choose a cover file.')
    product_title = tree.xpath('//*[@id="productTitle"]')
    if product_title:
        title = _text(' '.join(product_title[0].itertext())) or title
    title = title or 'Book cover'
    author = first('author') or first('book:author') or author
    host = urlsplit(source_url).hostname or ''
    source_name = 'Amazon' if re.fullmatch(r'(?:www\.)?amazon\.(?:com|ca|co\.uk|com\.au|de|fr|it|es|co\.jp|in|com\.br|com\.mx|nl|se|pl|sg|ae|sa|com\.be|co\.za)', host) else host.removeprefix('www.')
    images = []
    # Published product images outrank a site's generic sharing banner.
    for node in tree.xpath('//img[@id="landingImage" or @id="imgBlkFront" or @id="ebooksImgBlkFront"]')[:8]:
        images.append(node.get('data-old-hires'))
        try:
            dynamic = json.loads(node.get('data-a-dynamic-image', '{}'))
            if isinstance(dynamic, dict):
                def area(pair):
                    size = pair[1]
                    return size[0] * size[1] if isinstance(size, list) and len(size) == 2 and all(isinstance(n, (int, float)) for n in size) else 0
                images.extend(key for key, _ in sorted(dynamic.items(), key=area, reverse=True)[:3])
        except (ValueError, TypeError, RecursionError):
            pass
        images.append(node.get('src'))
    for item in _book_json(tree):
        if title == 'Book cover':
            title = _text(item.get('name')) or title
        if not author:
            person = item.get('author')
            author = person.get('name', '') if isinstance(person, dict) else person if isinstance(person, str) else ''
        published = item.get('image', [])
        for item_image in published if isinstance(published, list) else [published]:
            images.append(item_image.get('contentUrl') or item_image.get('url') if isinstance(item_image, dict) else item_image)
    for key in ('og:image:secure_url', 'og:image', 'twitter:image', 'twitter:image:src'):
        images.extend(metadata.get(key, [])[:8])
    found, seen = [], set()
    for image_url in images[:80]:
        candidate = _candidate(title, author, image_url, source_url, source_name, first('book:release_date'))
        if candidate and candidate['image_url'] not in seen:
            seen.add(candidate['image_url'])
            found.append(candidate)
        if len(found) == MAX_RESULTS:
            break
    if not found:
        raise ArticleError('This page does not publish a usable cover image. Search by title or ISBN instead, or choose a cover file.')
    return found


def search_covers(query, author=''):
    """Return up to eight choices; one request, plus at most one ISBN author lookup."""
    if not isinstance(query, str) or not query.strip() or len(query) > 2000:
        raise ArticleError('Enter a book title, ISBN, or public book-page URL.')
    query, author = query.strip(), _text(author, 200)
    if any(ord(char) < 32 and char not in '\t\r\n' for char in query):
        raise ArticleError('Enter a book title, ISBN, or public book-page URL.')
    if query.lower().startswith('www.'):
        query = 'https://' + query
    if re.match(r'^[a-z][a-z0-9+.-]*://', query, re.I) or re.match(r'^(?:data|file|javascript|mailto):', query, re.I):
        return _page_covers(query, author)
    if len(query) > 500:
        raise ArticleError('Search with the book title or ISBN, rather than its full text.')
    results = _catalog_search(_text(query), author)
    if not results and author and not _isbn(query):
        results = _catalog_search(_text(query), '')
    return results
