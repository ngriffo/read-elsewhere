"""EPUB reading-order and content-preservation regressions, with local fixtures."""
import io
from pathlib import Path
import sys
import xml.etree.ElementTree as ET
import zipfile

from PIL import Image
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from articles import ArticleError
from epub import make_epub
from importer import read_epub


def epub(chapters, resources=None, extra_spine=''):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="OPS/book.opf"/></rootfiles></container>')
        manifest = ''.join('<item id="c%d" href="chapter%d.xhtml" media-type="application/xhtml+xml"/>' % (i, i) for i in range(len(chapters)))
        spine = ''.join('<itemref idref="c%d"/>' % i for i in range(len(chapters)))
        if extra_spine:
            manifest += '<item id="unsupported" href="page.svg" media-type="image/svg+xml"/>'
            spine += '<itemref idref="unsupported"/>'
        archive.writestr('OPS/book.opf', '<package><metadata><title>Reading copy</title><creator>Author</creator><language>en</language></metadata><manifest>' + manifest + '</manifest><spine>' + spine + '</spine></package>')
        for i, body in enumerate(chapters):
            archive.writestr('OPS/chapter%d.xhtml' % i, '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Page title</title></head><body>' + body + '</body></html>')
        for name, data in (resources or {}).items():
            archive.writestr('OPS/' + name, data)
    return output.getvalue()


def read(payload, tmp_path):
    return read_epub(payload, tmp_path / 'assets', 'https://example.org/book.epub')


def texts(book):
    return [b['text'] for b in book['blocks'] if b.get('text')]


def png():
    result = io.BytesIO()
    Image.new('RGB', (4, 4), '#c6b28e').save(result, format='PNG')
    return result.getvalue()


def test_epub_keeps_mixed_container_text_inline_tails_and_line_breaks(tmp_path):
    body = ('<h1>Chapter one</h1><div>Opening <em>important</em> prose.'
            '<p>A paragraph <span>with nested <strong>emphasis</strong></span> and its tail.<br/>Next line.</p>'
            'Text after the paragraph.<section>Text directly in a section.</section>Final div tail.</div>'
            '<h5>A small heading</h5><h6>A smaller heading</h6>'
            '<p>Another paragraph.</p><pre>line one\n  indented line two</pre>')
    book = read(epub([body]), tmp_path)
    assert texts(book) == [
        'Chapter one', 'Opening important prose.', 'A paragraph with nested emphasis and its tail.\nNext line.',
        'Text after the paragraph.', 'Text directly in a section.', 'Final div tail.',
        'A small heading', 'A smaller heading', 'Another paragraph.', 'line one\n  indented line two',
    ]
    assert not book['warnings']
    assert [b['level'] for b in book['blocks'] if b['kind'] == 'heading'] == [1, 3, 3]
    exported = make_epub(book, tmp_path / 'assets')
    with zipfile.ZipFile(io.BytesIO(exported)) as archive:
        chapters = [ET.fromstring(archive.read(n)) for n in archive.namelist() if '/chapter-' in n]
    output_text = ''.join(''.join(c.itertext()) for c in chapters)
    assert 'Text directly in a section.' in output_text
    assert 'Next line.' in output_text


def test_lists_definition_lists_tables_and_quotes_keep_every_text_once(tmp_path):
    body = ('<ul><li>First item<ul><li>Nested item</li></ul>Outer tail</li><li><p>Second item</p></li></ul>'
            '<dl><dt>A term</dt><dd>Its definition.</dd></dl>'
            '<blockquote><p>Quoted first paragraph.</p><p>Quoted second paragraph.</p></blockquote>'
            '<table><caption>Observed values</caption><thead><tr><th>Name</th><th>Value</th></tr></thead>'
            '<tbody><tr><td>Alpha</td><td>One</td></tr><tr><td>Beta</td><td>Two</td></tr></tbody></table>')
    book = read(epub([body]), tmp_path)
    assert texts(book) == ['First item', 'Nested item', 'Outer tail', 'Second item', 'A term', 'Its definition.',
                           'Quoted first paragraph.', 'Quoted second paragraph.', 'Observed values',
                           'Name | Value', 'Alpha | One', 'Beta | Two']
    assert [b['text'] for b in book['blocks'] if b['kind'] == 'quote'] == ['Quoted first paragraph.', 'Quoted second paragraph.']
    assert [w['code'] for w in book['warnings']] == ['epub_layout']


def test_hidden_descendants_and_scripts_are_excluded_without_losing_their_tails(tmp_path):
    body = ('<p>Before <span hidden="hidden">HIDDEN</span>after '
            '<script>SECRET_SCRIPT</script>script tail <style>SECRET_STYLE</style>style tail '
            '<span aria-hidden="true">ARIA_HIDDEN</span>end.</p>'
            '<div hidden="hidden"><p>HIDDEN_BLOCK</p></div>'
            '<div style="display: none !important"><p>DISPLAY_NONE</p></div>'
            '<p style="visibility: hidden">INVISIBLE</p><p style="opacity:0">TRANSPARENT</p>'
            '<template><p>TEMPLATE</p></template><nav><p>NAVIGATION</p></nav>'
            '<p>Visible ending.</p>')
    book = read(epub([body]), tmp_path)
    assert texts(book) == ['Before after script tail style tail end.', 'Visible ending.']
    assert not book['warnings']


def test_table_literal_punctuation_does_not_trigger_missing_text_warning(tmp_path):
    book = read(epub(['<table><tr><td>A | B</td><td>C</td></tr></table>']), tmp_path)
    assert texts(book) == ['A | B | C']
    assert [w['code'] for w in book['warnings']] == ['epub_layout']


def test_image_only_chapter_is_kept_in_spine_order_and_encoded_paths_resolve(tmp_path):
    payload = epub(['<div><img src="images/plate%20one.png" alt="First plate"/></div>',
                    '<p>Text before <img src="images/plate%20one.png" alt="Repeated plate"/>text after.</p>'],
                   {'images/plate one.png': png()})
    book = read(payload, tmp_path)
    assert [b['kind'] for b in book['blocks']] == ['image', 'paragraph', 'image', 'paragraph']
    assert texts(book) == ['Text before', 'text after.']
    assert book['stats']['images'] == 2
    assert len(list((tmp_path / 'assets').iterdir())) == 1
    assert not book['warnings']
    with zipfile.ZipFile(io.BytesIO(make_epub(book, tmp_path / 'assets'))) as archive:
        assert len([n for n in archive.namelist() if '/assets/' in n]) == 2
        manifest = ET.fromstring(archive.read('EPUB/package.opf'))
        assert len([n for n in manifest.iter() if 'cover-image' in n.get('properties', '').split()]) == 1


@pytest.mark.parametrize('markup,resources,phrase', [
    ('<img src="plate.svg"/>', {'plate.svg': '<svg xmlns="http://www.w3.org/2000/svg"/>'}, 'SVG'),
    ('<svg xmlns="http://www.w3.org/2000/svg"><text>Diagram label</text></svg>', {}, 'SVG'),
    ('<img src="missing.png"/>', {}, 'missing'),
    ('<img src="bad.png"/>', {'bad.png': b'not a valid PNG'}, 'could not be read'),
])
def test_unreadable_illustrations_raise_review_warning(tmp_path, markup, resources, phrase):
    book = read(epub(['<p>Readable body text.</p>' + markup], resources), tmp_path)
    assert texts(book) == ['Readable body text.']
    assert any(w['code'] == 'epub_content' and phrase in w['message'] for w in book['warnings'])
    assert book['stats']['images'] == 0


def test_non_xhtml_spine_page_is_not_silently_discarded(tmp_path):
    book = read(epub(['<p>Text chapter.</p>'], extra_spine='svg'), tmp_path)
    assert texts(book) == ['Text chapter.']
    assert any(w['code'] == 'epub_content' and 'reading-order' in w['message'] for w in book['warnings'])


def test_heading_only_book_does_not_look_like_a_complete_import(tmp_path):
    with pytest.raises(ArticleError, match='No readable chapters'):
        read(epub(['<h1>Only a title</h1><h2>Only a subtitle</h2>']), tmp_path)
