"""Cover pixels, metadata updates, API selection, and failed-fetch behavior."""
import io
import json
from pathlib import Path
import sys
import time
from unittest.mock import patch

from PIL import Image, ImageChops
import pytest
import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from covers import ensure_cover, store_cover, cover_path, COVER_SIZE, MAX_COVER_BYTES
from server import App
from test_app import request


def png(colour='navy'):
    output = io.BytesIO()
    Image.new('RGB', (120, 190), colour).save(output, 'PNG')
    return output.getvalue()


def test_generated_cover_uses_title_author_and_updates_only_generated(tmp_path):
    book = {'title': 'The River at Dusk', 'author': 'A Reader'}
    first = ensure_cover(book, tmp_path)
    assert first['source'] == 'generated'
    with Image.open(cover_path(first, tmp_path)) as picture:
        assert picture.size == COVER_SIZE
        assert picture.getpixel((0, 0)) == (255, 255, 255)
        assert ImageChops.difference(picture, Image.new('RGB', picture.size, 'white')).getbbox()
    second = ensure_cover({**book, 'title': 'A Different Title', 'cover': first}, tmp_path)
    assert second['asset'] != first['asset']
    uploaded = store_cover(png(), tmp_path)
    composed = ensure_cover({**book, 'cover': uploaded}, tmp_path)
    assert composed['original_asset'] == uploaded['asset']
    assert composed['footer_author'] == book['author']


@pytest.mark.parametrize('title', ['W' * 1000, '日本語の本と世界の物語', 'A ' * 500])
def test_long_and_multilingual_cover_stays_inside_image(tmp_path, title):
    cover = ensure_cover({'title': title, 'author': 'Author'}, tmp_path)
    with Image.open(cover_path(cover, tmp_path)) as picture:
        bounds = ImageChops.difference(picture, Image.new('RGB', picture.size, 'white')).getbbox()
        assert bounds and bounds[0] >= 150 and bounds[2] <= 1450
        assert bounds[1] >= 240 and bounds[3] <= 2450


def test_cover_upload_strips_transparency_and_metadata(tmp_path):
    output = io.BytesIO()
    picture = Image.new('RGBA', (100, 160), (0, 0, 0, 0))
    picture.putpixel((50, 80), (0, 0, 0, 255))
    picture.save(output, 'PNG')
    cover = store_cover(output.getvalue(), tmp_path)
    with Image.open(cover_path(cover, tmp_path)) as result:
        assert result.format == 'JPEG' and result.mode == 'RGB'
        assert result.getpixel((0, 0)) == (255, 255, 255)
        assert not result.getexif()


@pytest.mark.parametrize('payload', [b'not an image', b'<svg/>', b'X' * (MAX_COVER_BYTES + 1)])
def test_bad_cover_cannot_replace_existing_asset(tmp_path, payload):
    original = store_cover(png(), tmp_path)
    with pytest.raises(ValueError):
        store_cover(payload, tmp_path)
    assert cover_path(original, tmp_path).is_file()


def test_cover_path_does_not_escape_assets(tmp_path):
    with pytest.raises(ValueError):
        cover_path({'asset': '../outside.jpg'}, tmp_path)


def test_pdf_cover_uses_sparse_opening_page_but_not_excluded_page(tmp_path):
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((80, 160), 'The Original Cover', fontsize=30)
    page = document.new_page()
    page.insert_text((60, 100), 'This chapter begins on the second page of the original book.', fontsize=12)
    path = tmp_path / 'source.pdf'
    document.save(path)
    document.close()
    app = App(tmp_path / 'config')
    try:
        complete = app.convert_pdf(path, tmp_path / 'all-assets', {'ocr': 'off'}, None)
        assert complete['cover']['source'] == 'pdf'
        partial = app.convert_pdf(path, tmp_path / 'partial-assets', {'ocr': 'off', 'start_page': 2, 'end_page': 2}, None)
        assert not partial.get('cover')
    finally:
        app.close()


@pytest.fixture
def app_book(tmp_path):
    app = App(tmp_path / 'settings')
    job = app.job('Text', text_data={'title': 'A Reading Copy', 'text': 'One complete original paragraph for testing covers and metadata without any network access.'})
    deadline = time.monotonic() + 10
    while app.jobs[job]['status'] == 'processing' and time.monotonic() < deadline:
        time.sleep(.01)
    assert app.jobs[job]['status'] == 'complete', app.jobs[job]
    yield app, app.get_book(job)
    app.close()


def test_cover_http_upload_preview_reset_and_request_guard(app_book):
    app, entry = app_book
    path = '/api/books/' + entry['book']['id'] + '/cover'
    original = entry['book']['cover']['asset']
    status, _ = request(app, 'POST', path, png(), {'Content-Type': 'image/png'})
    assert status == 403
    status, data = request(app, 'POST', path, png(), {'Content-Type': 'image/png', 'X-ReadElsewhere': '1'})
    assert status == 200 and json.loads(data)['cover']['source'] == 'upload'
    status, data = request(app, 'GET', path)
    assert status == 200 and data.startswith(b'\xff\xd8')
    status, data = request(app, 'DELETE', path, headers={'X-ReadElsewhere': '1'})
    assert status == 200 and json.loads(data)['cover']['asset'] == original


def test_search_candidate_is_cached_selected_and_cannot_accept_arbitrary_url(app_book):
    app, entry = app_book
    entry['cover_candidates'] = {'candidate': {'id': 'candidate', 'image_url': 'https://covers.example/one.jpg', 'source_url': 'https://books.example/edition', 'source_name': 'A catalog'}}
    resource = {'kind': 'image', 'data': png('red')}
    with patch('server.fetch_resource', return_value=resource) as fetch:
        first = app.cover_candidate(entry, 'candidate')
        assert app.cover_candidate(entry, 'candidate') == first
        selected = app.set_cover(entry, candidate_id='candidate')
        assert selected['source'] == 'web' and selected['source_url'] == 'https://books.example/edition'
        assert fetch.call_count == 1
    with pytest.raises(ValueError, match='expired'):
        app.set_cover(entry, candidate_id='https://127.0.0.1/private')


def test_failed_candidate_does_not_replace_cover_and_send_blocks_changes(app_book):
    app, entry = app_book
    original = dict(entry['book']['cover'])
    entry['cover_candidates'] = {'missing': {'image_url': 'https://covers.example/missing'}}
    with patch('server.fetch_resource', return_value={'kind': 'html', 'data': b'<html>not a cover</html>'}):
        with pytest.raises(ValueError):
            app.set_cover(entry, candidate_id='missing')
    assert entry['book']['cover'] == original
    entry['send_active'] = 'active-operation'
    with pytest.raises(ValueError, match='current send'):
        app.set_cover(entry, data=png())
    assert entry['book']['cover'] == original


def test_preview_image_cover_selection_is_local_and_stays_in_article(app_book):
    app, entry = app_book
    (entry['assets'] / 'article.png').write_bytes(png('red'))
    block = {'id': 'photo', 'kind': 'image', 'asset': 'article.png', 'page': 1}
    entry['book']['blocks'].append(block)
    path = '/api/books/' + entry['book']['id'] + '/cover'
    headers = {'Content-Type': 'application/json', 'X-ReadElsewhere': '1'}
    status, data = request(app, 'POST', path, json.dumps({'asset': 'article.png'}).encode(), headers)
    assert status == 200
    selected = json.loads(data)['cover']
    assert entry['book']['cover'] == selected
    assert block in entry['book']['blocks']
    for asset in ['../article.png', 'not-in-book.png', 'https://example.org/image.png']:
        status, _ = request(app, 'POST', path, json.dumps({'asset': asset}).encode(), headers)
        assert status == 400
        assert entry['book']['cover'] == selected


def test_custom_image_author_footer_updates_without_stacking(tmp_path):
    original = store_cover(png('red'), tmp_path)
    first = ensure_cover({'cover': original, 'author': 'First Author'}, tmp_path)
    second = ensure_cover({'cover': first, 'author': 'Second Author'}, tmp_path)
    assert second['original_asset'] == original['asset']
    assert second['asset'] != first['asset']
    with Image.open(cover_path(first, tmp_path)) as a, Image.open(cover_path(second, tmp_path)) as b:
        assert a.size == b.size == (1600, 2400)
        assert a.crop((0, 2200, 1600, 2350)).convert("L").getextrema()[0] < 50
        assert a.getpixel((800, 10))[0] > 240
        assert a.getpixel((0, a.height - 1)) == (255, 255, 255)
    cleared = ensure_cover({'cover': second, 'author': ''}, tmp_path)
    assert cleared == original
    published = {**original, 'source': 'web'}
    assert ensure_cover({'cover': published, 'author': 'Name'}, tmp_path) == published


def test_background_cover_keeps_text_and_updates_metadata(app_book):
    app, entry = app_book
    (entry['assets'] / 'article.png').write_bytes(png('black'))
    block = {'id': 'photo', 'kind': 'image', 'asset': 'article.png', 'page': 1}
    entry['book']['blocks'].append(block)
    path = '/api/books/' + entry['book']['id'] + '/cover'
    headers = {'Content-Type': 'application/json', 'X-ReadElsewhere': '1'}
    status, data = request(app, 'POST', path, json.dumps({'asset': 'article.png', 'background': True}).encode(), headers)
    assert status == 200
    selected = json.loads(data)['cover']
    assert selected['source'] == 'generated' and selected['background_asset']
    assert block in entry['book']['blocks']
    with Image.open(cover_path(selected, entry['assets'])) as picture:
        assert picture.size == COVER_SIZE
        assert all(125 <= channel <= 129 for channel in picture.getpixel((0, 0)))
        assert picture.crop((180, 270, 1420, 1740)).convert('L').getextrema()[0] < 20
    edited = ensure_cover({**entry['book'], 'title': 'Changed title', 'author': 'New author'}, entry['assets'])
    assert edited['background_asset'] == selected['background_asset']
    assert edited['asset'] != selected['asset']
    with Image.open(cover_path(edited, entry['assets'])) as picture:
        assert picture.crop((180, 2070, 1380, 2342)).convert('L').getextrema()[0] < 20
    reset = app.set_cover(entry, reset=True)
    assert not reset.get('background_asset')
