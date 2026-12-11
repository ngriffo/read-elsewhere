"""896 generated layout combinations: each case asserts metadata AND source text."""
from html import escape
import json
from pathlib import Path
import sys
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from importer import _extract

NAMES=['Jane Doe','J. C. R. Licklider','José García','Mary O’Connor','Jean-Paul Sartre','Ursula K. Le Guin','Ludwig van Beethoven','Łukasz Kaiser']
TITLES=['River Survey','3 Years of Research','Café & Memory','A < B: Notes']
PROSE=('A copper lantern stood beside the river while the surveyors recorded each change in the landscape. '
       'They compared the new measurements with an earlier notebook and described the difference carefully. ')*6

@pytest.mark.parametrize('name',NAMES)
@pytest.mark.parametrize('title',TITLES)
@pytest.mark.parametrize('layout',['meta','jsonld','byline','rel','microdata','rdfa','legacy'])
@pytest.mark.parametrize('noise',['none','navigation','related','hidden'])
def test_layout_combinations(name,title,layout,noise):
    title_html=escape(title); person=escape(name)
    head=''; credit=''
    if layout=='meta': head='<meta name="citation_author" content="'+person+'">'
    elif layout=='jsonld': head='<script type="application/ld+json">'+json.dumps({'@type':'Article','headline':title,'author':{'name':name}})+'</script>'
    elif layout=='byline': credit='<p class="byline">By '+person+'</p>'
    elif layout=='rel': credit='<a rel="author">'+person+'</a>'
    elif layout=='microdata': credit='<span itemprop="author"><span itemprop="name">'+person+'</span></span>'
    elif layout=='rdfa': credit='<a property="schema:author"><span property="schema:name">'+person+'</span></a>'
    else: credit='<p><b>'+person+'</b><br>Example Institute<br>1960</p>'
    clutter={'none':'','navigation':'<nav><a rel="author">Wrong Person</a></nav>', 'related':'<aside class="related"><h1>Other Story</h1><a rel="author">Wrong Person</a></aside>', 'hidden':'<div hidden><a rel="author">Wrong Person</a></div>'}[noise]
    source='<html><head><meta charset="utf-8"><title>'+title_html+' - Example Journal</title>'+head+'</head><body>'+clutter+'<article><h1>'+title_html+'</h1>'+credit+'<p>'+PROSE+'</p></article></body></html>'
    book,_,report=_extract(source.encode(),'https://example.org/article')
    assert report['status']=='usable'
    assert book['title']==title
    assert book['author']==name
    assert PROSE.strip() in ' '.join(b['text'] for b in book['blocks'])
