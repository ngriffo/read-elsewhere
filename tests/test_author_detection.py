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
