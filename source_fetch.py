"""Bounded public-resource downloads and optional public-source discovery.

No browser cookies, credentials, or private document text are sent. Discovery
searches title/author metadata and returns choices; it never substitutes a book.
"""
from __future__ import annotations

from email.message import Message
import http.client
import ipaddress
import io
import re
import socket
import ssl
import time
import unicodedata
from urllib.parse import quote, urlencode, unquote, urljoin, urlsplit, urlunsplit, parse_qs
import xml.etree.ElementTree as ET
import zipfile
import zlib

from articles import ArticleError, _validated_target

MAX_RESOURCE_BYTES = 100 * 1024 * 1024
MAX_HTML_BYTES = 15 * 1024 * 1024
TIMEOUT = 20
MAX_REDIRECTS = 5
DEFAULT_ACCEPT = 'text/html,application/xhtml+xml,application/pdf,application/epub+zip,text/plain;q=0.9,*/*;q=0.2'


class SourceError(ArticleError):
    pass


def canonical_host(url):
    """Normalize a hostname for comparisons, without weakening DNS validation."""
    try:
        host = (urlsplit(url).hostname or '').encode('idna').decode('ascii').lower().rstrip('.')
    except (ValueError, UnicodeError):
        return ''
    return host[4:] if host.startswith('www.') else host


def _decompress_read(response, encoding, limit, deadline):
    encoding = (encoding or 'identity').strip().lower()
    if encoding not in ('identity', '', 'gzip', 'x-gzip', 'deflate'):
        raise SourceError('This server returned an unsupported compression format. Try its reader or download link.')
    decoder = None
    if encoding in ('gzip', 'x-gzip'):
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif encoding == 'deflate':
        decoder = zlib.decompressobj(zlib.MAX_WBITS)
    output = bytearray()
    received = 0
    first = True
    while True:
        if time.monotonic() > deadline:
            raise SourceError('The download took too long. Please try again.')
        chunk = response.read(min(65536, limit + 1 - min(received, limit)))
        if not chunk:
            break
        received += len(chunk)
        if received > limit:
            raise SourceError('This resource is larger than the download limit.')
        if decoder is None:
            decoded = chunk
        else:
            try:
                decoded = decoder.decompress(chunk, limit + 1 - len(output))
            except zlib.error:
                # Some servers label raw RFC1951 streams as deflate.
                if encoding == 'deflate' and first:
                    decoder = zlib.decompressobj(-zlib.MAX_WBITS)
                    try:
                        decoded = decoder.decompress(chunk, limit + 1 - len(output))
                    except zlib.error:
                        raise SourceError('The server returned a damaged compressed download.') from None
                else:
                    raise SourceError('The server returned a damaged compressed download.') from None
        first = False
        output.extend(decoded)
        if len(output) > limit or (decoder is not None and decoder.unconsumed_tail):
            raise SourceError('This resource expands beyond the download limit.')
    if decoder is not None:
        if not decoder.eof:
            raise SourceError('The compressed download was incomplete. Please try again.')
        if decoder.unused_data:
            raise SourceError('The server returned an unsupported multipart compressed stream.')
        output.extend(decoder.flush(limit + 1 - len(output)))
    if len(output) > limit:
        raise SourceError('This resource expands beyond the download limit.')
    return bytes(output)


def _resource_kind(data, declared):
    prefix = data[:4096].lstrip(b'\xef\xbb\xbf\x00\t\r\n ')
    for signature, media in ((b'\x89PNG\r\n\x1a\n', 'image/png'), (b'\xff\xd8\xff', 'image/jpeg'),
                             (b'GIF87a', 'image/gif'), (b'GIF89a', 'image/gif')):
        if data.startswith(signature):
            return 'image', media
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image', 'image/webp'
    if b'%PDF-' in data[:1024]:
        return 'pdf', 'application/pdf'
    if prefix.startswith(b'PK\x03\x04'):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                entry = archive.getinfo('mimetype')
                if entry.file_size < 1000 and archive.read(entry).strip() == b'application/epub+zip':
                    return 'epub', 'application/epub+zip'
        except (zipfile.BadZipFile, KeyError, RuntimeError, OSError):
            pass
        raise SourceError('This ZIP file is not a readable EPUB. Use a PDF, EPUB, article, or text link.')
    if re.match(br'(?is)(?:<!doctype\s+html|<html\b|<head\b|<body\b)', prefix):
        return 'html', 'text/html'
    if declared in ('application/pdf', 'application/epub+zip'):
        raise SourceError('The server did not return the promised document. It may require sign-in or a different download link.')
    if declared in ('text/html', 'application/xhtml+xml'):
        return 'html', 'text/html'
    if declared in ('application/rss+xml', 'application/atom+xml', 'application/xml', 'text/xml'):
        return 'xml', declared
    if declared in ('application/json', 'text/json') or declared.endswith('+json'):
        return 'json', 'application/json'
    if declared == 'text/plain' or (not declared and b'\x00' not in prefix):
        return 'text', 'text/plain'
    if declared == 'application/octet-stream' and prefix and b'\x00' not in prefix:
        try:
            prefix.decode('utf-8')
            return 'text', 'text/plain'
        except UnicodeDecodeError:
            pass
    raise SourceError('This link does not contain a supported PDF, EPUB, web article, or text file.')


def _filename(disposition, url, kind):
    message = Message()
    message['Content-Disposition'] = disposition or ''
    name = message.get_filename() or unquote(urlsplit(url).path.rsplit('/', 1)[-1]) or 'Reading copy'
    name = str(name).replace('\\', '/').rsplit('/', 1)[-1]
    name = re.sub(r'[\x00-\x1f\x7f<>:"|?*]', '', name).strip(' .')[:180] or 'Reading copy'
    suffix = {'pdf': '.pdf', 'epub': '.epub', 'text': '.txt', 'html': '.html', 'xml': '.xml', 'json': '.json', 'image': '.img'}[kind]
    if not name.lower().endswith(suffix):
        name += suffix
    return name


def fetch_resource(url, max_bytes=MAX_RESOURCE_BYTES, accept=DEFAULT_ACCEPT):
    """Download a public resource; identify its format from content and headers."""
    if not isinstance(max_bytes, int) or not 1 <= max_bytes <= MAX_RESOURCE_BYTES:
        raise ValueError('max_bytes must be between 1 and 100 MB.')
    if not isinstance(url, str):
        raise SourceError('Enter a public http or https URL.')
    current = url.strip()
    context = ssl.create_default_context()
    try:
        import certifi
        context.load_verify_locations(certifi.where())
    except ImportError:
        pass
    deadline = time.monotonic() + 90
    for redirect in range(MAX_REDIRECTS + 1):
        parsed, hostname, port, addresses = _validated_target(current)
        path = quote(urlunsplit(('', '', parsed.path or '/', parsed.query, '')), safe="/%?=&:@!$'()*+,;~-._")
        response = None
        connection = None
        for address in addresses[:2]:
            connection = (http.client.HTTPSConnection(hostname, port, timeout=TIMEOUT, context=context)
                          if parsed.scheme == 'https' else http.client.HTTPConnection(hostname, port, timeout=TIMEOUT))
            # Pin the resolved address while retaining hostname for TLS SNI/Host.
            connection._create_connection = lambda target, timeout=TIMEOUT, source_address=None, _ip=address, _port=port: socket.create_connection((_ip, _port), timeout, source_address)
            try:
                connection.request('GET', path, headers={'User-Agent': 'ReadElsewhere/1.2 (personal reading app)', 'Accept': accept, 'Accept-Encoding': 'gzip, deflate'})
                response = connection.getresponse()
                break
            except (OSError, http.client.HTTPException):
                connection.close()
        if response is None:
            raise SourceError('Could not connect to this source. Check your connection or try its main reading page.')
        try:
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader('Location')
                if not location or redirect == MAX_REDIRECTS:
                    raise SourceError('This link redirects too many times. Use its final public URL.')
                current = urljoin(current, location)
                continue
            if response.status in (401, 402, 403):
                raise SourceError('This source requires sign-in or blocks automated reading.')
            if response.status == 429:
                raise SourceError('This source is limiting requests. Please try again later.')
            if response.status >= 400:
                raise SourceError('This source returned HTTP %d.' % response.status)
            declared = (response.getheader('Content-Type', '') or '').split(';', 1)[0].strip().lower()
            limit = min(max_bytes, MAX_HTML_BYTES) if declared not in ('application/pdf', 'application/epub+zip', 'application/octet-stream', 'application/zip') else max_bytes
            length = response.getheader('Content-Length', '') or ''
            if length.isdigit() and int(length) > limit:
                raise SourceError('This resource is too large (maximum %d MB for this format).' % (limit // 1024 // 1024))
            try:
                data = _decompress_read(response, response.getheader('Content-Encoding', 'identity'), limit, deadline)
            except (OSError, http.client.HTTPException):
                raise SourceError('The download was interrupted. Please try again.') from None
            kind, content_type = _resource_kind(data, declared)
            if kind not in ('pdf', 'epub') and len(data) > MAX_HTML_BYTES:
                raise SourceError('This text page is larger than the 15 MB import limit.')
            return {'data': data, 'url': current, 'content_type': content_type, 'filename': _filename(response.getheader('Content-Disposition'), current, kind), 'kind': kind}
        finally:
            connection.close()
    raise SourceError('Could not resolve the source URL.')


_STOP = set('a an the of and or to in on by for with from at as is its it this that pdf epub document download online free read book text'.split())
_EXCLUDED_HOSTS = ('scribd.com', 'slideshare.net', 'pinterest.com', 'facebook.com', 'instagram.com', 'amazon.com', 'ebay.com', 'annas-archive.org', 'annas-archive.se', 'annas-archive.li', 'libgen.is', 'libgen.rs', 'libgen.li', 'z-lib.org', 'z-library.sk', 'oceanofpdf.com', 'pdfdrive.com')
_ARCHIVES = ('gutenberg.org', 'standardebooks.org', 'archive.org', 'wikisource.org', 'rsarchive.org', 'rudolfsteinerelib.org', 'loc.gov', 'hathitrust.org', 'openlibrary.org', 'arxiv.org', 'pmc.ncbi.nlm.nih.gov')


def _tokens(value):
    value = unicodedata.normalize('NFKD', str(value)).casefold()
    value = re.sub(r'([a-z])([0-9])', r'\1 \2', value)
    return {t for t in re.findall(r'[a-z0-9]+', value) if len(t) > 1 and t not in _STOP}


def _host_matches(host, collection):
    return any(host == item or host.endswith('.' + item) for item in collection)


def _candidate(url, label, title, author, snippet=''):
    try:
        parsed = urlsplit(url)
        host = canonical_host(url)
        if parsed.scheme not in ('http', 'https') or not host or parsed.username or parsed.password:
            return None
        if parsed.port and parsed.port not in (80, 443):
            return None
        try:
            if not ipaddress.ip_address(host).is_global:
                return None
        except ValueError:
            pass
        if _host_matches(host, _EXCLUDED_HOSTS) or any(term in host for term in ('libgen', 'z-library', 'annas-archive', 'pdfdrive', 'oceanofpdf', 'scribddown')):
            return None
        if host in ('localhost', 'bing.com', 'duckduckgo.com') or host.endswith(('.local', '.internal')) or '.' not in host:
            return None
        if re.search(r'(?:^|/)(?:do)?search(?:[./?]|$)', parsed.path, re.I) or re.match(r'^search(?:ing| results)?\b', label.strip(), re.I):
            return None
        # Result URLs are validated again by fetch_resource before any fetch.
        wanted = _tokens(title) - _tokens(author)
        if not wanted:
            wanted = _tokens(title)
        haystack = _tokens(label + ' ' + unquote(parsed.path) + ' ' + snippet)
        coverage = len(wanted & haystack) / max(1, len(wanted))
        if coverage < .60 or len(wanted & haystack) < min(3, len(wanted)):
            return None
        authority = .08 if _host_matches(host, _ARCHIVES) else .035 if host.endswith(('.edu', '.gov')) else 0
        author_match = .03 if author and _tokens(author) <= haystack else 0
        part = bool(re.search(r'\b(?:lecture|chapter|part)\s+(?:[ivxlcdm]+|\d+)\b', label, re.I)) and not bool(re.search(r'\b(?:lecture|chapter|part)\s+(?:[ivxlcdm]+|\d+)\b', title, re.I))
        index = bool(re.search(r'(?:index|contents)(?:\.[a-z]+)?$', parsed.path, re.I))
        score = round(min(1.0, coverage * .89 + authority + author_match - (.055 if part else 0) + (.015 if index else 0)), 3)
        return {'url': urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, '')), 'title': re.sub(r'\s+', ' ', label).strip()[:500] or title, 'match_score': score, 'source_host': host, 'source_kind': 'collection' if index else 'part' if part else 'document'}
    except (TypeError, ValueError):
        return None


def _ddg_results(data):
    from lxml import html
    root = html.fromstring(data)
    results = []
    for anchor in root.xpath('//a[contains(concat(" ",normalize-space(@class)," ")," result__a ")]'):
        href = anchor.get('href', '')
        if href.startswith('//'):
            href = 'https:' + href
        if canonical_host(href) == 'duckduckgo.com':
            href = parse_qs(urlsplit(href).query).get('uddg', [''])[0]
        label = ' '.join(anchor.itertext())
        container = anchor
        for parent in anchor.iterancestors():
            if 'result' in (parent.get('class') or '').split():
                container = parent
                break
        snippets = container.xpath('.//*[contains(concat(" ",normalize-space(@class)," ")," result__snippet ")]')
        snippet = ' '.join(snippets[0].itertext()) if snippets else ''
        results.append((href, label, snippet))
    return results


def _bing_results(data):
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return []
    return [(item.findtext('link', ''), item.findtext('title', ''), item.findtext('description', '')) for item in root.findall('./channel/item')]


def _search_identity(title, author):
    """Separate common filename metadata without guessing the work's identity."""
    phrase = re.sub(r'\s*\|\s*(?:PDF|EPUB|TXT|Scribd|Document)\b.*$', '', title, flags=re.I).strip()
    inferred = author
    if not inferred:
        pieces = re.split(r'\s+[-–—]\s+', phrase, maxsplit=1)
        if len(pieces) == 2 and len(_tokens(pieces[1])) >= 3:
            names = pieces[0].split()
            if 2 <= len(names) <= 4 and all(name[:1].isupper() and re.fullmatch(r"[\w.'’-]+", name) for name in names) and names[0].casefold() not in ('the', 'a', 'an'):
                inferred, phrase = pieces
    catalog = ''
    marker = re.search(r'\s+((?:GA|CW|ISBN(?:-1[03])?)\s*[:#-]?\s*\d[\d-]{0,16})\s*$', phrase, re.I)
    if marker:
        catalog, phrase = marker.group(1), phrase[:marker.start()].strip()
    return phrase or title, inferred, catalog


def discover_public_sources(title, author='', limit=5):
    """Find title-matched public reading sources, without fetching their content.

    Searches only supplied title/author metadata. Search-engine outages return an
    empty list so callers can show an honest fallback instead of invented links.
    """
    title = re.sub(r'\s+', ' ', str(title or '')).strip()[:350]
    author = re.sub(r'\s+', ' ', str(author or '')).strip()[:120]
    if len(_tokens(title)) < 3:
        return []
    limit = min(10, max(1, int(limit)))
    # Book hosts frequently put author and catalog codes into a filename title.
    phrase, search_author, catalog = _search_identity(title, author)
    suffix = ' '.join(part for part in (search_author, catalog) if part)
    query = '"' + phrase.replace('"', '') + '"' + (' ' + suffix if suffix else '')
    fallback_query = phrase + (' ' + suffix if suffix else '')
    providers = [
        ('https://html.duckduckgo.com/html/?' + urlencode({'q': query}), _ddg_results),
        ('https://www.bing.com/search?' + urlencode({'q': fallback_query, 'format': 'rss'}), _bing_results),
    ]
    choices = {}
    for search_url, parse in providers:
        try:
            response = fetch_resource(search_url, max_bytes=3 * 1024 * 1024, accept='text/html,application/rss+xml,application/xml;q=0.9')
            entries = parse(response['data'])
        except (ArticleError, ValueError, ET.ParseError, OSError):
            continue
        for link, label, snippet in entries[:25]:
            found = _candidate(link, label, title, author, snippet)
            if not found:
                continue
            key = (canonical_host(found['url']), urlsplit(found['url']).path.rstrip('/'), urlsplit(found['url']).query)
            if key not in choices or choices[key]['match_score'] < found['match_score']:
                choices[key] = found
        if len(choices) >= min(3, limit):
            break
    return sorted(choices.values(), key=lambda item: (-item['match_score'], len(item['url'])))[:limit]
