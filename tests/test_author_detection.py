import json
import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from extraction_quality import analyze_html
from importer import _extract
from articles import extract_html

PROSE = 'A traveller followed the river through the valley and recorded the changing landscape carefully. ' * 30

def page(extra='', byline=''):
    return '<html><head><title>River journey</title>'+extra+'</head><body><article><h1>River journey</h1>'+byline+'<p>'+PROSE+'</p></article></body></html>'

@pytest.mark.parametrize('key', ['author','citation_author','dc.creator','dcterms.creator','dc:creator','parsely-author','article:author','byl'])
def test_published_author_metadata(key):
    b,_,_ = _extract(page('<meta name="'+key+'" content="Ursula Le Guin">'), 'https://example.org/story')
    assert b['author'] == 'Ursula Le Guin'

def test_multiple_authors_and_graph_references():
    data={'@graph':[{'@type':'Book','name':'River journey','author':[{'@id':'#one'},{'name':'Second Writer'}]}, {'@id':'#one','@type':'Person','name':'First Writer'}]}
    info=analyze_html(page('<script type="application/ld+json">'+json.dumps(data)+'</script>'),'https://example.org/book')
    assert info['author']=='First Writer, Second Writer'

@pytest.mark.parametrize('byline', ['<p class="byline">By Jane Doe</p>','<a rel="author">Jane Doe</a>', '<span itemprop="author"><span itemprop="name">Jane Doe</span></span>','<h2>Written by Jane Doe</h2>'])
def test_visible_bylines(byline):
    assert analyze_html(page(byline=byline),'https://example.org/story')['author']=='Jane Doe'

def test_ignore_related_author_and_uploader():
    related='<aside class="related"><a rel="author">Someone Else</a></aside>'
    assert analyze_html(page(byline=related),'https://example.org/story')['author']==''
    upload='<script type="application/ld+json">'+json.dumps({'@type':'MediaObject','author':{'name':'Uploader'}})+'</script>'
    assert analyze_html(page(upload, '<a rel="author">Uploader</a>'),'https://www.scribd.com/document/123/book')['author']==''

def test_comments_do_not_leak_into_prose_or_break_inline_images():
    source=page(byline='<p>Before.<!-- PRIVATE COMMENT --><img src="photo.jpg">After.</p>')
    b=extract_html(source,'https://example.org/story')
    text=' '.join(x['text'] for x in b['blocks'])
    assert 'PRIVATE COMMENT' not in text
    assert 'Before.' in text and 'After.' in text
    assert any(x['kind']=='image' for x in b['blocks'])

def test_comment_child_in_list_is_removed_before_tag_normalization():
    source=page(byline='<ul><!-- marker -->tail<li>'+PROSE+'</li></ul>')
    b=extract_html(source,'https://example.org/story')
    assert 'traveller' in ' '.join(x['text'] for x in b['blocks'])


def test_explicit_lecture_credit_is_not_translator():
    source=page(byline='<p>Three lectures given by Rudolf Steiner at Dornach in 1917. Translated by Charles Davy.</p>')
    assert analyze_html(source,'https://archive.example.org/book')['author']=='Rudolf Steiner'

@pytest.mark.parametrize('name', ['J. C. R. Licklider', 'Jane Doe', 'Ursula K. Le Guin', 'José García', 'Ludwig van Beethoven', 'Jean-Paul Sartre', 'Mary O’Connor'])
@pytest.mark.parametrize('markup', ['<p>{}</p>', '<p><b>{}</b><br>Example University<br>March 1960</p>', '<h2>{}</h2>', '<div><span>{}</span></div>'])
def test_unlabelled_author_below_title(name, markup):
    source=page(byline=markup.format(name))
    assert analyze_html(source,'https://example.org/story')['author']==name

@pytest.mark.parametrize('text', ['Summary', 'Historical Overview', 'Example University', 'Research Methods', 'Chapter One', 'March 1960', 'A New Beginning', 'The river flows through the valley.'])
def test_opening_text_is_not_a_name(text):
    assert analyze_html(page(byline='<h2>'+text+'</h2>'),'https://example.org/story')['author']==''

@pytest.mark.parametrize('wrapper', ['<aside>{}</aside>', '<nav>{}</nav>', '<div hidden>{}</div>', '<div class="related">{}</div>'])
def test_unlabelled_credit_ignores_unrelated_regions(wrapper):
    source=page(byline=wrapper.format('<p>Wrong Person</p>')+'<p>Jane Doe</p>')
    assert analyze_html(source,'https://example.org/story')['author']=='Jane Doe'

def test_legacy_paper_title_and_author_survive_import():
    source='<html><head><title>Man-Computer Symbiosis</title></head><body><center><font size=6><b>Man-Computer Symbiosis</b></font><p><b>J. C. R. Licklider</b><br>IRE Transactions on Human Factors in Electronics,<br>volume HFE-1, pages 4-11, March 1960</center><h2>Summary</h2><blockquote>'+PROSE+'</blockquote><h1>1 Introduction</h1><p>'+PROSE+'</p></body></html>'
    book,_,_=_extract(source,'https://example.org/paper')
    assert book['author']=='J. C. R. Licklider'
    assert book['title']=='Man-Computer Symbiosis'

def test_name_after_prose_is_not_author():
    assert analyze_html(page(byline='<p>'+PROSE+'</p><b>Jane Doe</b>'),'https://example.org/story')['author']==''

@pytest.mark.parametrize('head', ['<meta name="author" content="Credited Writer">', '<script type="application/ld+json">{"@type":"Article","headline":"River journey","author":{"name":"Credited Writer"}}</script>'])
def test_explicit_metadata_wins_over_inferred_credit(head):
    assert analyze_html(page(head, '<p>Another Person</p>'),'https://example.org/story')['author']=='Credited Writer'

def test_document_host_does_not_infer_uploader_from_title_block():
    assert analyze_html(page(byline='<p>Uploader Name</p>'),'https://www.scribd.com/document/123/story')['author']==''

def test_detected_author_reaches_epub_metadata(tmp_path):
    import io
    import zipfile
    import xml.etree.ElementTree as ET
    from epub import make_epub
    book,_,_=_extract(page(byline='<p><b>J. C. R. Licklider</b><br>Example University</p>'),'https://example.org/paper')
    with zipfile.ZipFile(io.BytesIO(make_epub(book,tmp_path))) as archive:
        metadata=ET.fromstring(archive.read(next(n for n in archive.namelist() if n.endswith('.opf'))))
        assert metadata.find('.//{http://purl.org/dc/elements/1.1/}creator').text=='J. C. R. Licklider'
