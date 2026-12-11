"""Metadata contracts from contrasting public-page layouts, using original prose."""
import sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from extraction_quality import analyze_html
from importer import _extract

PROSE=('The survey team followed the river and measured each bend before returning to camp. '
       'Their notes recorded the landscape and the weather over many seasons. ')*25

def doc(header, title='River Survey', head='', body=''):
    return '<html><head><title>'+title+'</title>'+head+'</head><body>'+header+'<p>'+PROSE+'</p>'+body+'</body></html>'

@pytest.mark.parametrize('header,expected',[
    ('<h1>River Survey</h1><address>Jane Doe, River Institute<br>March 1960</address>','Jane Doe'),
    ('<h1>River Survey</h1><p><a property="schema:author"><span property="schema:name">Jane Doe</span></a></p><p>Illustrated by Other Person</p>','Jane Doe'),
    ('<h1>River Survey</h1><a rel="author">Jane Doe</a><a rel="author">José García</a>','Jane Doe, José García'),
    ('<h1>River Survey</h1><span itemprop="author"><span itemprop="name">Jane Doe</span></span><span itemprop="author"><span itemprop="name">John Smith</span></span>','Jane Doe, John Smith'),
    ('<h1>River Survey</h1><p>By Jane Doe</p><p>Translated by Other Person</p>','Jane Doe'),
    ('<h1>River Survey</h1><p>Translated by Other Person</p>',''),
    ('<h1>River Survey</h1><p>Edited by Other Person</p>',''),
    ('<h1>River Survey</h1><p>Published by River Press</p>',''),
    ('<h1>River Survey</h1><blockquote><b>Famous Person</b><p>A quoted observation.</p></blockquote>',''),
])
def test_contextual_credits(header,expected):
    assert analyze_html(doc(header),'https://example.org/essay')['author']==expected

@pytest.mark.parametrize('declaration',['<?xml version="1.0" encoding="utf-8"?>',''])
def test_xhtml_metadata_survives_xml_declaration(declaration):
    source=declaration+doc('<h1>River Survey</h1><a property="schema:author"><span property="schema:name">Jane Doe</span></a>')
    info=analyze_html(source.encode(),'https://example.org/book')
    assert info['author']=='Jane Doe'
    assert info['title']=='River Survey'


def test_scholarly_authors_exclude_notes_affiliations_and_email():
    authors=''.join('<span class="ltx_creator ltx_role_author"><span class="ltx_personname">'+name+'<span class="ltx_note"><sup>1</sup>Equal contribution</span></span><span class="ltx_author_notes">Affiliation: Research Lab Email: contact@example.org</span></span>' for name in ['Jane Doe','John Smith','José García'])
    source=doc('<article><h1>River Survey</h1><div class="ltx_authors">'+authors+'</div>',body='</article>')
    book,_,_=_extract(source,'https://example.org/paper')
    assert book['author']=='Jane Doe, John Smith, José García'


def test_metadata_preserves_name_punctuation_over_reader_guess():
    book,_,_=_extract(doc('<h1>River Survey</h1>',head='<meta name="citation_author" content="Copeland, B. Jack">'),'https://example.org/paper')
    assert book['author']=='Copeland, B. Jack'

@pytest.mark.parametrize('title', ['3 Years of Research', '1984: A Novel', 'River Survey'])
def test_visible_title_wins_over_site_suffix(title):
    book,_,_=_extract(doc('<h1>'+title+'</h1>',title=title+' - Example Magazine'),'https://example.org/article')
    assert book['title']==title


def test_editorial_headline_is_not_replaced_by_different_seo_title():
    book,_,_=_extract(doc('<article><h1>At the Water’s Edge</h1><p>By Jane Doe</p>', title='Why rivers change over time | Essays',body='</article>'),'https://example.org/article')
    assert book['title']=='At the Water’s Edge'


def test_old_table_layout_preserves_prose_and_title():
    source=doc('<table><tr><td>Navigation</td><td><img alt="River Survey" src="title.gif"><br>March 1960<br>'+PROSE+'<br><br>'+PROSE+'</td></tr></table>')
    book,_,report=_extract(source,'https://example.org/essay')
    assert book['title']=='River Survey'
    assert report['status']=='usable'
    assert PROSE.strip() in ' '.join(b['text'] for b in book['blocks'])

@pytest.mark.parametrize('opening,expected',[
    ('IN WHICH NOVELIST Jane Doe VISITS THE RIVER.','Jane Doe'),
    ('A report about the river.',''),
])
def test_closing_biography_requires_opening_corroboration(opening,expected):
    source=doc('<h1>River Survey</h1><p>'+opening+'</p>',body='<p>Jane Doe is the author of Two Journeys and The River.</p>')
    assert analyze_html(source,'https://example.org/story')['author']==expected
