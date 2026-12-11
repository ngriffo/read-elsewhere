"""Import and automatic-delivery boundaries; all network and delivery is mocked."""
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest.mock import MagicMock
import zipfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import importer
import browser_reader
import server
from articles import ArticleError
from epub import make_epub


WORDS = ('On a morning in early spring we walked beneath the trees and followed the quiet footpath toward the valley. '
         'Every branch cast a long shadow over the forest floor while birds called from the canopy. '
         'We stopped beside the clear stream to examine the stones and listen to the sound of flowing water. '
         'Later in the afternoon clouds gathered above the distant hills and we packed away our picnic. '
         'The same winding trail carried us home through fields and gardens to the little village. '
         'Rain arrived just as we reached the door where a warm fire and supper were waiting. '
         'That evening we wrote down the names of the places we had visited so that we could return another day.')
STORY = ('<html><head><title>A walk through the valley</title></head><body><nav>Home shop search</nav>'
         '<article><h1>A walk through the valley</h1><p>' + WORDS + '</p></article></body></html>').encode()


def book(title='A reading copy', text=WORDS, warnings=None):
    return {'title': title, 'author': 'A writer', 'language': 'en', 'source_name': 'example.org',
            'source_type': 'article', 'page_count': 1, 'warnings': warnings or [],
            'blocks': [{'id': 'p1', 'kind': 'paragraph', 'text': text, 'page': 1}],
            'stats': {'words': len(text.split())}}


def resource(url, data=STORY, kind='html', filename='reading.html'):
    return {'url': url, 'data': data, 'kind': kind, 'filename': filename, 'content_type': 'text/html'}


@pytest.fixture(autouse=True)
def no_external_actions(monkeypatch):
    monkeypatch.setattr(browser_reader, 'browser_available', lambda: False)
    monkeypatch.setattr(browser_reader, 'render_page', MagicMock(side_effect=AssertionError('Unexpected browser call')))
    monkeypatch.setattr(importer, 'fetch_resource', MagicMock(side_effect=AssertionError('Unmocked network request')))
    monkeypatch.setattr(importer, 'discover_public_sources', MagicMock(return_value=[]))
    monkeypatch.setattr(server, 'get_preferences', lambda *a, **k: {'configured': False})
    monkeypatch.setattr(server, 'deliver', MagicMock(side_effect=AssertionError('Unexpected delivery')))


def test_usable_html_keeps_main_text_and_source_without_browser(monkeypatch, tmp_path):
    url = 'https://example.org/story'
    monkeypatch.setattr(importer, 'fetch_resource', lambda target, **kw: resource(target))
    result = importer.import_url(url, tmp_path, MagicMock())
    assert result['import_info']['method'] == 'html'
    assert result['requested_url'] == result['source_url'] == url
    text = ' '.join(b['text'] for b in result['blocks'])
    assert 'forest floor' in text and 'Home shop search' not in text
    assert len(text.split()) > 100
    importer.discover_public_sources.assert_not_called()


def test_direct_pdf_download_is_converted_automatically(monkeypatch, tmp_path):
    url = 'https://example.org/download/42'
    data = b'%PDF-1.7\nsynthetic-test-payload'
    monkeypatch.setattr(importer, 'fetch_resource', lambda target, **kw: resource(target, data, 'pdf', 'Reading.pdf'))
    def convert(path, assets, options, progress):
        assert path.read_bytes() == data
        assert path == tmp_path / 'source.pdf'
        assert assets == tmp_path / 'assets' and assets.is_dir()
        assert options['ocr'] == 'off'
        return book()
    result = importer.import_url(url, tmp_path, convert, {'ocr': 'off'})
    assert result['source_type'] == 'pdf' and result['source_name'] == 'Reading.pdf'
    assert result['import_info']['method'] == 'pdf'


def test_scholarly_landing_page_uses_advertised_full_pdf_not_abstract(monkeypatch, tmp_path):
    landing = 'https://journal.example.org/article/42'
    pdf = 'https://journal.example.org/files/published-paper.pdf'
    html = ('<html><head><title>A complete published paper</title><meta name="citation_pdf_url" content="'+pdf+'"></head>'
            '<body><article><h1>A complete published paper</h1><h2>Abstract</h2><p>'+WORDS+'</p><p>'+WORDS[::-1]+'</p>'
            '<a href="'+pdf+'">Published PDF</a></article></body></html>').encode()
    def fetch(url, **kwargs):
        if url == landing:
            return resource(url, html)
        assert url == pdf
        return resource(pdf, b'%PDF-1.7 synthetic full paper', 'pdf', 'published-paper.pdf')
    monkeypatch.setattr(importer, 'fetch_resource', fetch)
    converter = MagicMock(return_value=book('Full paper', 'Full paper body, not just the abstract.'))
    result = importer.import_url(landing, tmp_path, converter)
    converter.assert_called_once()
    assert result['import_info']['method'] == 'pdf'
    assert result['source_url'] == pdf and result['requested_url'] == landing
    assert 'Full paper body' in result['blocks'][0]['text']


def test_document_description_becomes_source_choice_not_ready_book(monkeypatch, tmp_path):
    url = 'https://www.scribd.com/document/12345/Some-Book'
    description = ' '.join(WORDS.split()[:75])
    html = ('<html><head><title>Some Book</title><meta name="description" content="'+description+'"></head>'
            '<body><h1>Some Book</h1><p>'+description+'</p><p>No thumbnails available</p></body></html>').encode()
    monkeypatch.setattr(importer, 'fetch_resource', lambda target, **kw: resource(target, html))
    choices = [{'url': 'https://library.example.org/book', 'title': 'Some Book', 'match_score': .99}]
    monkeypatch.setattr(importer, 'discover_public_sources', MagicMock(return_value=choices))
    with pytest.raises(importer.SourceChoiceRequired) as caught:
        importer.import_url(url, tmp_path, MagicMock())
    assert caught.value.requested_url == url and caught.value.candidates == choices
    assert 'description' in caught.value.reason.casefold()


def collection_setup(monkeypatch, failure=False):
    index = 'https://example.org/book/index.html'
    chapters = [{'url': 'https://example.org/book/one.html', 'label': 'Chapter 1'},
                {'url': 'https://example.org/book/two.html', 'label': 'Chapter 2'}]
    main = book('Whole work', 'Table of contents and introduction. ' + WORDS)
    meta = {'title': 'Whole work', 'chapter_links': chapters, 'document_host': False}
    def fetch(url, **kwargs):
        if failure and url == chapters[1]['url']:
            raise ArticleError('The second chapter is unavailable.')
        return resource(url)
    def extract(data, url):
        if url == index:
            return deepcopy(main), deepcopy(meta), {'status': 'usable'}
        title = 'First body' if url == chapters[0]['url'] else 'Second body'
        return book(title, title + '. ' + WORDS), {'title': title}, {'status': 'usable'}
    monkeypatch.setattr(importer, 'fetch_resource', fetch)
    monkeypatch.setattr(importer, '_extract', extract)
    return index, chapters


def test_collection_imports_all_chapters_in_order(monkeypatch, tmp_path):
    url, chapters = collection_setup(monkeypatch)
    result = importer.import_url(url, tmp_path, MagicMock())
    assert result['import_info']['method'] == 'chapters'
    assert result['stats']['chapters'] == 2
    text = '\n'.join(b['text'] for b in result['blocks'])
    assert text.index('Chapter 1') < text.index('First body') < text.index('Chapter 2') < text.index('Second body')
    assert 'Table of contents and introduction' not in text
    assert len({b['id'] for b in result['blocks']}) == len(result['blocks'])


def test_failed_chapter_cannot_be_replaced_by_rendered_table_of_contents(monkeypatch, tmp_path):
    url, _ = collection_setup(monkeypatch, failure=True)
    monkeypatch.setattr(browser_reader, 'browser_available', lambda: True)
    monkeypatch.setattr(browser_reader, 'render_page', lambda *a, **kw: {'url': url, 'html': STORY, 'access_limited': False, 'truncated': False})
    with pytest.raises(ArticleError, match='chapter|partial'):
        importer.import_url(url, tmp_path, MagicMock())


@pytest.mark.parametrize('flag', ['access_limited', 'truncated', 'render_timed_out'])
def test_blocked_or_partial_browser_result_never_becomes_success(monkeypatch, tmp_path, flag):
    url = 'https://example.org/js-story'
    monkeypatch.setattr(importer, 'fetch_resource', lambda *a, **kw: resource(url, b'<html></html>'))
    def extract(data, target):
        if data == STORY:
            return book(), {'title': 'A reading copy'}, {'status': 'usable'}
        return None, {'title': 'A reading copy'}, {'status': 'empty', 'reason': 'No initial article'}
    monkeypatch.setattr(importer, '_extract', extract)
    monkeypatch.setattr(browser_reader, 'browser_available', lambda: True)
    monkeypatch.setattr(browser_reader, 'render_page', lambda *a, **kw: {'url': url, 'html': STORY, flag: True})
    with pytest.raises(ArticleError):
        importer.import_url(url, tmp_path, MagicMock())


def test_epub_roundtrip_preserves_text_and_metadata_without_archive_extraction(tmp_path):
    assets = tmp_path / 'assets'; assets.mkdir()
    original = book('A & B', 'A readable paragraph with café and <symbols> & punctuation.')
    original['author'] = 'An Author'
    payload = make_epub(original, assets)
    result = importer.read_epub(payload, assets, 'https://example.org/book.epub')
    assert result['title'] == 'A & B' and result['author'] == 'An Author'
    assert any(b.get('text') == original['blocks'][0]['text'] for b in result['blocks'])
    assert result['cover']['source'] == 'embedded'
    assert all(path.parent == assets and path.name.startswith('cover-') for path in assets.iterdir())


def malicious_epub():
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as z:
        z.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="OPS/package.opf"/></rootfiles></container>')
        z.writestr('OPS/package.opf', '<package><metadata><title>Path test</title></metadata><manifest><item id="c" href="chapter.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="c"/></spine></package>')
        z.writestr('OPS/chapter.xhtml', '<html><body><p>Safe readable content.</p><img src="../../outside.png"/></body></html>')
        z.writestr('../outside.png', b'not-a-real-image-but-no-path-extraction')
    return data.getvalue()


def test_epub_archive_paths_cannot_escape_assets_directory(tmp_path):
    assets = tmp_path / 'assets'; assets.mkdir()
    result = importer.read_epub(malicious_epub(), assets, 'https://example.org/book.epub')
    assert not (tmp_path / 'outside.png').exists()
    assert all(path.parent == assets for path in assets.iterdir())
    assert all('/' not in b['asset'] and '..' not in b['asset'] for b in result['blocks'] if b['kind'] == 'image')


def wait_job(app, job_id):
    deadline = time.monotonic() + 3
    while app.jobs[job_id]['status'] == 'processing' and time.monotonic() < deadline:
        time.sleep(.005)
    assert app.jobs[job_id]['status'] != 'processing'
    return app.jobs[job_id]


@pytest.mark.parametrize('requested,configured,warnings,expected', [
    (False, True, [], False), (True, False, [], False), (True, True, [], False),
    (True, True, [{'code': 'ocr_uncertain', 'page': 1, 'message': 'Review text'}], False),
])
def test_legacy_send_on_ready_always_requires_manual_review(monkeypatch, tmp_path, requested, configured, warnings, expected):
    monkeypatch.setattr(server, 'import_url', lambda *a, **kw: book(warnings=warnings))
    monkeypatch.setattr(server, 'get_preferences', lambda *a, **kw: {'configured': configured})
    delivery = MagicMock(return_value={'status': 'queued'})
    monkeypatch.setattr(server, 'deliver', delivery)
    app = server.App(tmp_path / 'config')
    monkeypatch.setattr(app, 'export', lambda *a, **kw: (b'epub', 'book.epub', 'Book'))
    try:
        job_id = app.job('https://example.org/article', send_on_ready=requested)
        job = wait_job(app, job_id)
        assert job['status'] == 'complete'
        assert job['auto_send_requested'] is expected
        delivery.assert_not_called()
        assert not app.books[job_id]['book'].get('delivery')
    finally:
        app.close()


def test_source_choice_never_sends_or_saves_a_partial_book(monkeypatch, tmp_path):
    choices = [{'url': 'https://library.example.org/book', 'title': 'Book', 'match_score': .9}]
    def require_choice(*args, **kwargs):
        raise importer.SourceChoiceRequired('Book', 'Only a preview', 'https://example.org/book', choices)
    monkeypatch.setattr(server, 'import_url', require_choice)
    monkeypatch.setattr(server, 'get_preferences', lambda *a, **kw: {'configured': True})
    app = server.App(tmp_path / 'config')
    try:
        job_id = app.job('https://example.org/book', send_on_ready=True)
        job = wait_job(app, job_id)
        assert job['status'] == 'needs_source' and job['candidates'] == choices
        assert job_id not in app.books
        server.deliver.assert_not_called()
    finally:
        app.close()


def test_demo_endpoint_never_enables_auto_send(monkeypatch):
    app = SimpleNamespace(job=MagicMock(return_value='sample-id'))
    monkeypatch.setattr(server, 'demo_pdf', lambda: b'%PDF-test')
    class Socket:
        def __init__(self):
            self.input = io.BytesIO(b'GET /api/demo?send_on_ready=true HTTP/1.1\r\nHost: 127.0.0.1:8768\r\nConnection: close\r\n\r\n')
            self.output = io.BytesIO()
        def makefile(self, mode, *args, **kwargs): return self.input if 'r' in mode else self.output
        def sendall(self, data): self.output.write(data)
    sock = Socket()
    server.Handler(sock, ('127.0.0.1', 1234), SimpleNamespace(server_port=8768, app=app))
    assert b'202 Accepted' in sock.output.getvalue()
    assert app.job.call_args.kwargs.get('send_on_ready', False) is False


@pytest.mark.parametrize('suffix', ['', '/page/n3/mode/2up'])
def test_archive_public_download_uses_metadata_not_viewer(monkeypatch, tmp_path, suffix):
    url = 'https://archive.org/details/testbook' + suffix
    data = {'metadata': {'title': 'The complete book', 'creator': ['One Writer', 'Two Writer']},
            'files': [{'name': 'private.epub', 'format': 'EPUB', 'private': 'true'},
                      {'name': 'book text.txt', 'format': 'DjVuTXT'}]}
    calls = []
    def fetch(target, **kwargs):
        calls.append(target)
        if '/metadata/' in target:
            return resource(target, json.dumps(data).encode(), 'json')
        assert target == 'https://archive.org/download/testbook/book%20text.txt'
        return resource(target, WORDS.encode(), 'text', 'book.txt')
    monkeypatch.setattr(importer, 'fetch_resource', fetch)
    result = importer.import_url(url, tmp_path, MagicMock())
    assert result['title'] == 'The complete book'
    assert result['author'] == 'One Writer, Two Writer'
    assert result['requested_url'] == url
    assert len(calls) == 2


@pytest.mark.parametrize('has_alternative', [False, True])
def test_archive_restricted_never_downloads_or_imports_preview(monkeypatch, tmp_path, has_alternative):
    url = 'https://archive.org/details/testbook/page/n3/mode/2up'
    data = {'metadata': {'title': 'The Celts', 'creator': 'Jean Markale', 'access-restricted-item': 'true'},
            'files': [{'name': 'book.pdf', 'format': 'Text PDF'}]}
    fetch = MagicMock(return_value=resource(url, json.dumps(data).encode(), 'json'))
    monkeypatch.setattr(importer, 'fetch_resource', fetch)
    choices = [{'url': 'https://example.org/book', 'title': 'The Celts'}] if has_alternative else []
    search = MagicMock(return_value=choices)
    monkeypatch.setattr(importer, 'discover_public_sources', search)
    expected = importer.SourceChoiceRequired if has_alternative else ArticleError
    with pytest.raises(expected, match='restricted') as error:
        importer.import_url(url, tmp_path, MagicMock())
    assert fetch.call_count == 1
    search.assert_called_once_with('The Celts', 'Jean Markale', limit=5)
    if has_alternative:
        assert error.value.candidates == choices
    browser_reader.render_page.assert_not_called()


def test_archive_missing_metadata_does_not_import_description(monkeypatch, tmp_path):
    monkeypatch.setattr(importer, 'fetch_resource', lambda url, **kw: resource(url, b'{}', 'json'))
    with pytest.raises(ArticleError, match='preview was not imported'):
        importer.import_url('https://archive.org/details/testbook', tmp_path, MagicMock())
