"""Embedded EPUB cover preservation and exported cover structure."""
import io
from pathlib import Path
import sys
import xml.etree.ElementTree as ET
from unittest.mock import MagicMock
import zipfile

from PIL import Image
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import importer
from covers import ensure_cover, store_cover
from epub import make_epub

OPF = {'o': 'http://www.idpf.org/2007/opf', 'dc': 'http://purl.org/dc/elements/1.1/'}
XHTML = {'h': 'http://www.w3.org/1999/xhtml'}
BODY = 'The complete reading text stays intact, including its final sentence.'


def picture(color='#bd2929'):
    output = io.BytesIO()
    Image.new('RGB', (48, 72), color).save(output, 'PNG')
    return output.getvalue()


def source_epub(chapters=None, resources=None, manifest='', metadata='', guide=''):
    chapters = chapters or [('chapter.xhtml', '<p>' + BODY + '</p>')]
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="OPS/package.opf"/></rootfiles></container>')
        chapter_items = ''.join('<item id="c%d" href="%s" media-type="application/xhtml+xml"/>' % (i, name)
                                for i, (name, _) in enumerate(chapters))
        spine = ''.join('<itemref idref="c%d"/>' % i for i in range(len(chapters)))
        archive.writestr('OPS/package.opf',
            '<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">'
            '<metadata><dc:title>Original title</dc:title><dc:creator>Original author</dc:creator><dc:language>en</dc:language>'
            + metadata + '</metadata><manifest>' + chapter_items + manifest + '</manifest><spine>' + spine + '</spine>' + guide + '</package>')
        for name, content in chapters:
            archive.writestr('OPS/' + name, '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>Page</title></head><body>' + content + '</body></html>')
        for name, payload in (resources or {}).items():
            archive.writestr('OPS/' + name, payload)
    return output.getvalue()


def read(payload, tmp_path):
    return importer.read_epub(payload, tmp_path / 'assets', 'https://example.org/book.epub')


def assert_exported_cover(payload):
    archive = zipfile.ZipFile(io.BytesIO(payload))
    package = ET.fromstring(archive.read('EPUB/package.opf'))
    manifest = {item.get('id'): item for item in package.findall('o:manifest/o:item', OPF)}
    covers = [item for item in manifest.values() if 'cover-image' in item.get('properties', '').split()]
    assert len(covers) == 1
    cover_item = covers[0]
    legacy = package.find('o:metadata/o:meta[@name="cover"]', OPF)
    assert legacy is not None and legacy.get('content') == cover_item.get('id')
    first = package.find('o:spine/o:itemref', OPF)
    assert manifest[first.get('idref')].get('href') == 'cover.xhtml'
    cover_page = ET.fromstring(archive.read('EPUB/cover.xhtml'))
    images = cover_page.findall('.//h:img', XHTML)
    assert len(images) == 1 and images[0].get('src') == cover_item.get('href')
    referenced = []
    for name in archive.namelist():
        if name.endswith('.xhtml'):
            doc = ET.fromstring(archive.read(name))
            referenced.extend(node.get('src') for node in doc.findall('.//h:img', XHTML))
    assert referenced.count(cover_item.get('href')) == 1
    with Image.open(io.BytesIO(archive.read('EPUB/' + cover_item.get('href')))) as image:
        image.load()
        assert min(image.size) >= 16
    return archive, cover_item


def test_epub3_original_cover_is_preserved_and_cover_page_text_is_not_dropped(tmp_path):
    payload = source_epub(
        [('front.xhtml', '<section epub:type="cover"><h1>A printed cover heading</h1><img src="art/front.png"/></section>'),
         ('chapter.xhtml', '<p>' + BODY + '</p><img src="art/diagram.png"/>')],
        {'art/front.png': picture(), 'art/diagram.png': picture('#2939bd')},
        '<item id="original-cover" href="art/front.png" media-type="image/png" properties="cover-image"/>')
    book = read(payload, tmp_path)
    assert book['cover']['source'] == 'embedded'
    assert [b['text'] for b in book['blocks'] if b.get('text')] == ['A printed cover heading', BODY]
    assert book['stats']['images'] == 1  # The diagram stays; the dedicated cover is separate.
    assert not book['warnings']
    with Image.open(tmp_path / 'assets' / book['cover']['asset']) as image:
        assert image.size == (48, 72)
        red, green, blue = image.getpixel((24, 36))
        assert red > 170 and green < 60 and blue < 60
    archive, _ = assert_exported_cover(make_epub(book, tmp_path / 'assets'))
    body = ''.join(''.join(ET.fromstring(archive.read(name)).itertext()) for name in archive.namelist() if '/chapter-' in name)
    assert 'A printed cover heading' in body and BODY in body


@pytest.mark.parametrize('identifier,expected', [
    ('<dc:identifier opf:scheme="ISBN">978-0-306-40615-7</dc:identifier>', '9780306406157'),
    ('<dc:identifier>urn:isbn:0-306-40615-2</dc:identifier>', '0306406152'),
])
def test_epub2_cover_metadata_and_isbn_survive(tmp_path, identifier, expected):
    payload = source_epub(
        [('front.xhtml', '<img src="jacket.png"/>'), ('chapter.xhtml', '<p>' + BODY + '</p>')],
        {'jacket.png': picture()},
        '<item id="jacket" href="jacket.png" media-type="image/png"/>',
        '<meta name="cover" content="jacket"/>' + identifier)
    book = read(payload, tmp_path)
    assert book['cover']['source'] == 'embedded' and book['isbn'] == expected
    assert book['stats']['images'] == 0
    archive, _ = assert_exported_cover(make_epub(book, tmp_path / 'assets'))
    package = ET.fromstring(archive.read('EPUB/package.opf'))
    assert any(node.text == 'urn:isbn:' + expected for node in package.findall('o:metadata/dc:identifier', OPF))


@pytest.mark.parametrize('wrapper', [
    '<img src="art/jacket%20image.png"/>',
    '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 48 72"><image width="48" height="72" xlink:href="art/jacket%20image.png"/></svg>',
])
def test_guide_cover_xhtml_and_simple_svg_wrapper_are_recognized(tmp_path, wrapper):
    payload = source_epub(
        [('front.xhtml', wrapper), ('chapter.xhtml', '<p>' + BODY + '</p>')],
        {'art/jacket image.png': picture()},
        guide='<guide><reference type="cover" title="Cover" href="front.xhtml"/></guide>')
    book = read(payload, tmp_path)
    assert book['cover']['source'] == 'embedded'
    assert book['stats']['images'] == 0 and book['stats']['words'] == len(BODY.split())
    assert not book['warnings']
    assert_exported_cover(make_epub(book, tmp_path / 'assets'))


def test_manifest_svg_cover_can_unwrap_a_local_raster(tmp_path):
    svg = '<svg xmlns="http://www.w3.org/2000/svg"><image href="raster.png" width="48" height="72"/></svg>'
    payload = source_epub(
        [('front.xhtml', '<img src="cover.svg"/>'), ('chapter.xhtml', '<p>' + BODY + '</p>')],
        {'cover.svg': svg, 'raster.png': picture()},
        '<item id="cover-svg" href="cover.svg" media-type="image/svg+xml" properties="cover-image"/>')
    book = read(payload, tmp_path)
    assert book['cover']['source'] == 'embedded'
    assert book['stats']['images'] == 0 and not book['warnings']
    assert_exported_cover(make_epub(book, tmp_path / 'assets'))


@pytest.mark.parametrize('resource', [None, b'not an image', b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="40" height="70"/></svg>'])
def test_missing_malformed_or_unsupported_cover_falls_back_without_losing_text(tmp_path, resource):
    payload = source_epub(resources={'cover.png': resource} if resource is not None else {},
                          manifest='<item id="cover" href="cover.png" media-type="image/png" properties="cover-image"/>')
    book = read(payload, tmp_path)
    assert not book.get('cover')
    assert [b['text'] for b in book['blocks']] == [BODY]
    assert any(w['code'] == 'epub_cover' for w in book['warnings'])
    assert ensure_cover(book, tmp_path / 'assets')['source'] == 'generated'
    assert_exported_cover(make_epub(book, tmp_path / 'assets'))


def test_remote_svg_image_is_not_fetched_or_used_as_cover(tmp_path):
    svg = '<svg xmlns="http://www.w3.org/2000/svg"><image href="https://example.org/private.png"/></svg>'
    payload = source_epub(resources={'cover.svg': svg},
                          manifest='<item id="cover" href="cover.svg" media-type="image/svg+xml" properties="cover-image"/>')
    book = read(payload, tmp_path)
    assert not book.get('cover')
    assert [b['text'] for b in book['blocks']] == [BODY]
    assert_exported_cover(make_epub(book, tmp_path / 'assets'))


def test_malformed_explicit_cover_page_does_not_discard_readable_chapters(tmp_path):
    payload = source_epub([('front.xhtml', '<img src="front.png">'), ('chapter.xhtml', '<p>' + BODY + '</p>')],
                          {'front.png': picture()},
                          guide='<guide><reference type="cover" href="front.xhtml"/></guide>')
    book = read(payload, tmp_path)
    assert [b['text'] for b in book['blocks']] == [BODY]
    assert any(w['code'] == 'epub_cover' for w in book['warnings'])
    assert_exported_cover(make_epub(book, tmp_path / 'assets'))


def test_unmarked_first_illustration_is_never_guessed_to_be_a_cover(tmp_path):
    payload = source_epub([('chapter.xhtml', '<img src="diagram.png"/><p>' + BODY + '</p>')],
                          {'diagram.png': picture('#2939bd')})
    book = read(payload, tmp_path)
    assert not book.get('cover') and book['stats']['images'] == 1
    generated = ensure_cover(book, tmp_path / 'assets')
    assert generated['source'] == 'generated'
    archive, cover_item = assert_exported_cover(make_epub(book, tmp_path / 'assets'))
    assert len([n for n in archive.namelist() if '/assets/' in n]) == 2
    assert 'cover-title-' in cover_item.get('href')


def test_an_ordinary_illustration_that_reuses_cover_image_stays_in_body(tmp_path):
    payload = source_epub([('chapter.xhtml', '<p>' + BODY + '</p><img src="front.png"/><p>Caption for this repeated illustration.</p>')],
                          {'front.png': picture()},
                          '<item id="cover" href="front.png" media-type="image/png" properties="cover-image"/>')
    book = read(payload, tmp_path)
    assert book['cover']['source'] == 'embedded'
    assert book['stats']['images'] == 1
    assert 'Caption for this repeated illustration.' in [b['text'] for b in book['blocks']]
    assert_exported_cover(make_epub(book, tmp_path / 'assets'))


def test_an_image_only_cover_book_exports_without_a_duplicate_page(tmp_path):
    payload = source_epub([('front.xhtml', '<img src="front.png"/>')], {'front.png': picture()},
                          '<item id="cover" href="front.png" media-type="image/png" properties="cover-image"/>')
    book = read(payload, tmp_path)
    assert book['blocks'][0]['role'] == 'cover'
    archive, _ = assert_exported_cover(make_epub(book, tmp_path / 'assets'))
    assert not [name for name in archive.namelist() if '/chapter-' in name]


def test_cover_roundtrip_preserves_cover_and_body_text(tmp_path):
    assets = tmp_path / 'assets'
    cover = store_cover(picture(), assets, source='upload')
    book = {'title': 'A title', 'author': 'An author', 'cover': cover,
            'blocks': [{'kind': 'paragraph', 'text': BODY, 'page': 1}]}
    original = make_epub(book, assets)
    imported = read(original, tmp_path)
    assert imported['cover']['source'] == 'embedded'
    assert BODY in [b['text'] for b in imported['blocks']]
    assert imported['stats']['images'] == 0
    assert_exported_cover(make_epub(imported, assets))


@pytest.mark.parametrize('kind', ['image', 'json'])
def test_main_import_rejects_image_or_json_without_browser_fallback(monkeypatch, tmp_path, kind):
    monkeypatch.setattr(importer, 'fetch_resource', lambda url: {'url': url, 'kind': kind, 'data': b'not reading text'})
    discovery = MagicMock(side_effect=AssertionError('No source search for an image or data file'))
    monkeypatch.setattr(importer, 'discover_public_sources', discovery)
    with pytest.raises(importer.ArticleError, match='image or a data file'):
        importer.import_url('https://example.org/resource', tmp_path, MagicMock())
    discovery.assert_not_called()
