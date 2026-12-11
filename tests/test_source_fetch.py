import gzip
import io
from pathlib import Path
import socket
import sys
import time
from unittest.mock import MagicMock
import zipfile
import zlib

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import source_fetch as sf


def response(data, headers=None, status=200):
    result = MagicMock(status=status)
    headers = headers or {'Content-Type': 'text/html'}
    result.getheader.side_effect = lambda key, default=None: headers.get(key, default)
    result.read.side_effect = io.BytesIO(data).read
    return result


def install(monkeypatch, replies):
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))])
    connections = []
    for reply in replies:
        conn = MagicMock()
        conn.getresponse.return_value = reply
        connections.append(conn)
    ctor = MagicMock(side_effect=connections)
    monkeypatch.setattr(sf.http.client, 'HTTPSConnection', ctor)
    monkeypatch.setattr(sf.http.client, 'HTTPConnection', ctor)
    return ctor, connections


@pytest.mark.parametrize('encoding', ['gzip', 'deflate', 'raw-deflate'])
def test_compressed_html_is_decoded_and_pinned(monkeypatch, encoding):
    plain = b'<html><body><article>A real readable article.</article></body></html>'
    body = gzip.compress(plain) if encoding == 'gzip' else zlib.compress(plain)
    if encoding == 'raw-deflate':
        body = body[2:-4]
    ctor, connections = install(monkeypatch, [response(body, {'Content-Type': 'text/html', 'Content-Encoding': 'gzip' if encoding == 'gzip' else 'deflate'})])
    result = sf.fetch_resource('https://example.com/read')
    assert result['data'] == plain and result['kind'] == 'html'
    assert ctor.call_args.args[0] == 'example.com'
    create = MagicMock()
    monkeypatch.setattr(socket, 'create_connection', create)
    connections[0]._create_connection(('attacker.invalid', 443))
    assert create.call_args.args[0] == ('93.184.216.34', 443)


def test_compression_bomb_rejected():
    with pytest.raises(sf.SourceError, match='expands'):
        sf._decompress_read(response(gzip.compress(b'x' * 1000000)), 'gzip', 10000, time.monotonic() + 5)


def test_truncated_compression_rejected():
    with pytest.raises(sf.SourceError, match='incomplete'):
        sf._decompress_read(response(gzip.compress(b'hello')[:-5]), 'gzip', 1000, time.monotonic() + 5)


def test_public_redirect_cannot_reach_localhost(monkeypatch):
    install(monkeypatch, [response(b'', {'Location': 'http://localhost/private'}, 302)])
    with pytest.raises(sf.ArticleError):
        sf.fetch_resource('https://example.com/book')


def test_pdf_magic_and_safe_content_disposition(monkeypatch):
    install(monkeypatch, [response(b'%PDF-1.7\n example', {'Content-Type': 'application/octet-stream', 'Content-Disposition': 'attachment; filename="../../book.pdf"'})])
    result = sf.fetch_resource('https://example.com/download?id=3')
    assert result['kind'] == 'pdf' and result['filename'] == 'book.pdf'


def test_real_epub_identification(monkeypatch):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as z:
        z.writestr('mimetype', 'application/epub+zip')
    install(monkeypatch, [response(stream.getvalue(), {'Content-Type': 'application/octet-stream'})])
    assert sf.fetch_resource('https://example.com/download')['kind'] == 'epub'


def test_pdf_header_cannot_disguise_login_page(monkeypatch):
    install(monkeypatch, [response(b'<!doctype html><html><body>Sign in</body></html>', {'Content-Type': 'application/pdf'})])
    assert sf.fetch_resource('https://example.com/book.pdf')['kind'] == 'html'


def test_html_limit_applies_even_to_octet_stream(monkeypatch):
    monkeypatch.setattr(sf, 'MAX_HTML_BYTES', 64)
    install(monkeypatch, [response(b'<html>' + b'x' * 100, {'Content-Type': 'application/octet-stream'})])
    with pytest.raises(sf.SourceError, match='15 MB'):
        sf.fetch_resource('https://example.com/read')


def test_search_parses_redirects_matches_titles_and_filters_bad_sources(monkeypatch):
    html = b'''<html><body><div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Frsarchive.org%2Fbook">The Wrong and Right Use of Esoteric Knowledge</a><a class="result__snippet">Rudolf Steiner. GA 178. Three lectures.</a></div><div class="result"><a class="result__a" href="https://annas-archive.org/a">The Wrong and Right Use of Esoteric Knowledge</a></div><div class="result"><a class="result__a" href="https://example.org/unrelated">A completely different book</a></div></body></html>'''
    fetch = MagicMock(return_value={'data': html})
    monkeypatch.setattr(sf, 'fetch_resource', fetch)
    found = sf.discover_public_sources('The Wrong and Right Use of Esoteric Knowledge', author='Rudolf Steiner', limit=1)
    assert len(found) == 1 and found[0]['url'] == 'https://rsarchive.org/book'
    assert found[0]['match_score'] > .9
    assert fetch.call_count == 1


def test_search_fallback_never_invents_results(monkeypatch):
    fetch = MagicMock(side_effect=[sf.SourceError('blocked'), {'data': b'<rss><channel><item><title>Wrong and Right Use of Esoteric Knowledge</title><link>https://example.org/book</link><description>Rudolf Steiner</description></item></channel></rss>'}])
    monkeypatch.setattr(sf, 'fetch_resource', fetch)
    result = sf.discover_public_sources('Wrong and Right Use of Esoteric Knowledge')
    assert result[0]['url'] == 'https://example.org/book' and fetch.call_count == 2


def test_discovery_is_metadata_only_and_bounded(monkeypatch):
    fetch = MagicMock(side_effect=sf.SourceError('blocked'))
    monkeypatch.setattr(sf, 'fetch_resource', fetch)
    assert sf.discover_public_sources('The Wrong and Right Use of Esoteric Knowledge') == []
    assert fetch.call_count == 2


def test_canonical_host_normalizes_without_suffix_confusion():
    assert sf.canonical_host('https://WWW.RSARCHIVE.ORG./a') == 'rsarchive.org'
    assert sf.canonical_host('https://rsarchive.org.evil.example') == 'rsarchive.org.evil.example'


def test_noisy_title_search_preserves_author_and_catalog_separately():
    phrase, author, catalog = sf._search_identity('Rudolf Steiner - The Wrong and Right Use of Esoteric Knowledge GA 178 | PDF', '')
    assert phrase == 'The Wrong and Right Use of Esoteric Knowledge'
    assert author == 'Rudolf Steiner' and catalog == 'GA 178'
    assert sf._search_identity('The Hidden Sea - An Adventure', '') == ('The Hidden Sea - An Adventure', '', '')


def test_collection_ranks_above_part_and_search_page_is_ignored():
    title = 'The Wrong and Right Use of Esoteric Knowledge'
    whole = sf._candidate('https://rsarchive.org/book/index.html', title, title, '')
    part = sf._candidate('https://rsarchive.org/book/lecture2.html', 'Lecture II - ' + title, title, '')
    assert whole['match_score'] > part['match_score']
    assert whole['source_kind'] == 'collection' and part['source_kind'] == 'part'
    assert sf._candidate('https://rsarchive.org/book/dosearch.html', 'Searching '+title, title, '') is None
