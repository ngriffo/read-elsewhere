"""A repeatable, original-text corpus measuring retained content and reading order.

These fixtures are authored for this test suite. No remote documents, network,
browser process, personal account, or email action is involved.
"""
from html import escape
import io
import json
from pathlib import Path
import re
import sys
from unittest.mock import MagicMock
import xml.etree.ElementTree as ET
import zipfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import browser_reader
import importer
from articles import ArticleError
from epub import make_epub
from extraction_quality import analyze_html


# Each paragraph has a distinct opening and ending, so a truncated extraction
# cannot pass by retaining a shared vocabulary or a representative sentence.
GOLD = [
    'The copper lantern burned beside the ferry. Mara placed her notebook beneath the bench and watched the last passengers cross the water. Beyond the landing, a narrow road climbed between two orchards. She intended to follow that road after sunrise, when the boatman could show her the old stone boundary.',
    'A blue ceramic bowl stood in the workshop window. Its maker had left a small crescent unglazed beneath the rim, allowing the warm clay to show through. Each visitor noticed something different about the vessel, but the apprentice cared most about the way its uneven surface held the afternoon light.',
    'The northern observatory kept its records on green paper. During a week of clear weather, the assistants measured the same cluster of stars at intervals and compared their notes over breakfast. One evening the youngest observer spotted an error in the clock, and the entire team repeated the final measurement.',
    'Three empty chairs faced the garden wall. The family carried them into the shade before preparing lunch, although no guests were expected that day. It had become their habit to leave room for a neighbour passing through the lane. By noon a retired carpenter had arrived with a basket of pears.',
    'Under the bridge, the river smelled faintly of rain. A surveyor unfolded a map and marked the waterline against a particular iron bolt. She had returned every spring for twelve years, recording changes that were too slow to notice during a single visit. This year the bank had moved noticeably eastward.',
    'A folded letter waited inside the atlas. Someone had traced a route across the desert in red pencil and circled a village whose name no longer appeared on newer maps. The librarian found the place in an earlier catalogue and copied the entry carefully, preserving the uncertain spelling of the original.',
    'The bakery opened before the market bells rang. Warm air drifted through the doorway as the owner arranged dark loaves along a wooden shelf. Outside, the fruit seller tied a striped cloth across her stall. They exchanged news about the coming storm while the street slowly filled with carts and bicycles.',
    'Behind the theatre, a small door led to the costume room. A seamstress was repairing a silver cuff with thread so fine that it nearly disappeared against the cloth. She explained that the audience would never see those stitches, yet their strength mattered every time the actor raised his arm.',
    'At the hilltop shelter, the walkers counted seven distant lights. They spread their damp coats beside the stove and shared the remaining bread while the wind pressed against the shutters. Before sleeping, each person described one detail from the journey. Their accounts differed, but together they preserved the shape of the day.',
]


def normalized(text):
    return re.sub(r'\s+', ' ', text).strip()


def assert_gold_in_order(text, paragraphs):
    text = normalized(text)
    positions = []
    for paragraph in paragraphs:
        needle = normalized(paragraph)
        assert text.count(needle) == 1, 'Expected complete paragraph exactly once: ' + paragraph[:65]
        positions.append(text.index(needle))
    assert positions == sorted(positions), 'Expected source reading order'


def html_article(paragraphs, title='Notes from a journey', before='', after='', head=''):
    return ('<html><head><title>'+escape(title)+'</title>'+head+'</head><body>'+before+
            '<article><h1>'+escape(title)+'</h1>'+''.join('<p>'+escape(p)+'</p>' for p in paragraphs)+
            '</article>'+after+'</body></html>').encode()


def text_of(book):
    return '\n'.join(b.get('text', '') for b in book['blocks'])


def exported_text(book, assets):
    payload = make_epub(book, assets)
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        # Numeric chapter order rather than lexicographic order is intentional.
        paths = sorted((p for p in archive.namelist() if re.search(r'/chapter-\d+\.xhtml$', p)),
                       key=lambda p: int(re.search(r'chapter-(\d+)', p).group(1)))
        return '\n'.join(' '.join(ET.fromstring(archive.read(p)).itertext()) for p in paths)


@pytest.fixture(autouse=True)
def isolated_sources(monkeypatch):
    monkeypatch.setattr(browser_reader, 'browser_available', lambda: False)
    monkeypatch.setattr(browser_reader, 'render_page', MagicMock(side_effect=AssertionError('Unexpected browser execution')))
    monkeypatch.setattr(importer, 'discover_public_sources', MagicMock(return_value=[]))


def fixture_fetch(monkeypatch, fixtures):
    calls = []
    def fetch(url, **kwargs):
        calls.append(url)
        assert url in fixtures, 'Unexpected source fetch: '+url
        data, kind = fixtures[url]
        return {'url': url, 'data': data, 'kind': kind, 'filename': url.rsplit('/', 1)[-1] or 'article.html'}
    monkeypatch.setattr(importer, 'fetch_resource', fetch)
    return calls


def test_long_article_retains_nine_complete_paragraphs_without_sidebar_pollution(monkeypatch, tmp_path):
    url = 'https://journal.example.org/field-notes'
    junk = '<aside><p>UNRELATED-SIDEBAR: A promotional story about subscriptions and shopping.</p></aside>'
    before = '<nav>' + ''.join('<a href="/category/%d">Category %d</a>' % (i, i) for i in range(70)) + '</nav>'
    html = html_article(GOLD, before=before, after=junk+'<footer>UNRELATED-FOOTER: newsletter and membership.</footer>')
    fixture_fetch(monkeypatch, {url: (html, 'html')})
    result = importer.import_url(url, tmp_path, MagicMock())
    assert_gold_in_order(text_of(result), GOLD)
    assert 'UNRELATED-' not in text_of(result)
    assert_gold_in_order(exported_text(result, tmp_path/'assets'), GOLD)


def test_published_structured_body_keeps_every_paragraph_and_author(monkeypatch, tmp_path):
    url = 'https://journal.example.org/structured-essay'
    payload = {'@type': 'Article', 'headline': 'Notes from a journey', 'isAccessibleForFree': True,
               'author': {'name': 'Test Author'}, 'articleBody': '\n\n'.join(GOLD)}
    html = ('<html><head><title>Notes from a journey</title><script type="application/ld+json">'+json.dumps(payload)+
            '</script></head><body><main><p>Loading this essay in the browser.</p></main></body></html>').encode()
    fixture_fetch(monkeypatch, {url: (html, 'html')})
    result = importer.import_url(url, tmp_path, MagicMock())
    assert_gold_in_order(text_of(result), GOLD)
    assert result['author'] == 'Test Author'
    assert 'Loading this essay' not in text_of(result)


def test_restricted_structured_body_never_becomes_a_complete_import(monkeypatch, tmp_path):
    url = 'https://journal.example.org/restricted-essay'
    payload = {'@type': 'Article', 'isAccessibleForFree': False, 'articleBody': '\n\n'.join(GOLD)}
    teaser = GOLD[0]
    html = html_article([teaser], head='<script type="application/ld+json">'+json.dumps(payload)+'</script>')
    fixture_fetch(monkeypatch, {url: (html, 'html')})
    with pytest.raises(ArticleError, match='restricted|preview'):
        importer.import_url(url, tmp_path, MagicMock())


def test_three_chapter_book_retains_every_opening_and_ending_through_epub(monkeypatch, tmp_path):
    index = 'https://library.example.org/journey/index.html'
    urls = ['https://library.example.org/journey/chapter-%d.html' % i for i in range(1, 4)]
    toc = ('<html><head><title>A three-part journey</title></head><body><h1>A three-part journey</h1>'
           '<nav aria-label="Table of contents"><ol>'+''.join('<li><a href="'+url+'">Chapter %d</a></li>' % i for i, url in enumerate(urls, 1))+'</ol></nav></body></html>').encode()
    fixtures = {index: (toc, 'html')}
    fixtures.update({url: (html_article(GOLD[i*3:i*3+3], 'Chapter %d' % (i+1)), 'html') for i, url in enumerate(urls)})
    calls = fixture_fetch(monkeypatch, fixtures)
    result = importer.import_url(index, tmp_path, MagicMock())
    assert result['import_info']['chapters'] == 3
    assert calls == [index] + urls
    assert_gold_in_order(text_of(result), GOLD)
    assert_gold_in_order(exported_text(result, tmp_path/'assets'), GOLD)


def test_real_short_article_is_kept_even_when_description_matches(monkeypatch, tmp_path):
    url = 'https://writer.example.org/a-small-observation'
    short = GOLD[1]
    html = html_article([short], head='<meta name="description" content="'+escape(short, quote=True)+'">')
    fixture_fetch(monkeypatch, {url: (html, 'html')})
    result = importer.import_url(url, tmp_path, MagicMock())
    assert_gold_in_order(text_of(result), [short])


@pytest.mark.parametrize('container', [
    ('<aside aria-label="Related reading">', '</aside>'),
    ('<section class="recommended-reading">', '</section>'),
    ('<div id="related-stories">', '</div>'),
])
def test_related_chapter_links_do_not_replace_the_requested_article(monkeypatch, tmp_path, container):
    url = 'https://writer.example.org/book/current.html'
    related = (container[0]+'<h2>You may also like</h2>'
               '<a href="recommended-1.html">Chapter 2: Another story</a>'
               '<a href="recommended-2.html">Chapter 3: A different story</a>'+container[1])
    html = html_article(GOLD[:3], after=related)
    calls = fixture_fetch(monkeypatch, {url: (html, 'html')})
    result = importer.import_url(url, tmp_path, MagicMock())
    assert calls == [url]
    assert result['import_info']['method'] == 'html'
    assert_gold_in_order(text_of(result), GOLD[:3])


def test_document_link_returning_a_login_screen_is_not_a_book(monkeypatch, tmp_path):
    url = 'https://publisher.example.org/download/book.epub'
    login_text = ('Sign in to your account to continue reading. Your membership gives you access to a library of books and essays. '
                  'Choose your account and enter your password below. If you have forgotten your password you can request a reset link. '
                  'You can manage your membership, view your account history, and update your contact details after signing in.')
    html = html_article([login_text], title='Sign in to continue', after='<form><input name="email"><input type="password" name="password"><button>Sign in</button></form>')
    fixture_fetch(monkeypatch, {url: (html, 'html')})
    with pytest.raises(ArticleError, match='sign.in|access|login|preview'):
        importer.import_url(url, tmp_path, MagicMock())


def test_article_with_sidebar_login_remains_readable(monkeypatch, tmp_path):
    url = 'https://writer.example.org/journey'
    widget = '<aside><h2>Sign in</h2><form><input type="password"><button>Sign in</button></form></aside>'
    fixture_fetch(monkeypatch, {url: (html_article(GOLD, after=widget), 'html')})
    result = importer.import_url(url, tmp_path, MagicMock())
    assert_gold_in_order(text_of(result), GOLD)


def test_epub_roundtrip_keeps_nine_paragraphs_once_in_source_order(monkeypatch, tmp_path):
    input_assets = tmp_path/'input-assets'; input_assets.mkdir()
    original = {'title': 'Nine field notes', 'author': 'Test Author', 'language': 'en', 'blocks':
                [{'id': str(i), 'kind': 'paragraph', 'text': p, 'page': 1} for i, p in enumerate(GOLD)]}
    data = make_epub(original, input_assets)
    url = 'https://library.example.org/notes.epub'
    fixture_fetch(monkeypatch, {url: (data, 'epub')})
    result = importer.import_url(url, tmp_path/'imported', MagicMock())
    assert_gold_in_order(text_of(result), GOLD)
    assert_gold_in_order(exported_text(result, tmp_path/'imported'/'assets'), GOLD)


def test_failed_full_pdf_does_not_turn_rendered_abstract_into_full_work(monkeypatch, tmp_path):
    url = 'https://journal.example.org/papers/field-notes'
    pdf_url = 'https://journal.example.org/papers/field-notes.pdf'
    html = html_article(GOLD[:3], title='Field notes: an abstract',
                        head='<meta name="citation_pdf_url" content="'+pdf_url+'">')
    def fetch(target, **kwargs):
        if target == pdf_url:
            raise ArticleError('The PDF could not be opened.')
        assert target == url
        return {'url': url, 'data': html, 'kind': 'html', 'filename': 'field-notes.html'}
    monkeypatch.setattr(importer, 'fetch_resource', fetch)
    monkeypatch.setattr(browser_reader, 'browser_available', lambda: True)
    monkeypatch.setattr(browser_reader, 'render_page', lambda *args, **kwargs: {'url': url, 'html': html})
    with pytest.raises(ArticleError, match='abstract|linked document'):
        importer.import_url(url, tmp_path, MagicMock())


@pytest.mark.parametrize('ending', ['', '<p>End of preview</p>'])
def test_document_host_one_visible_page_of_thirty_one_is_not_complete(monkeypatch, tmp_path, ending):
    url = 'https://www.scribd.com/document/123/a-whole-work'
    page = '<div class="newpage" id="page1"><div class="text_layer">'+''.join('<p>'+p+'</p>' for p in GOLD[:5])+'</div></div>'
    html = ('<html><head><title>A whole work</title><meta name="document:pages" content="31"></head><body>'+page+ending+'</body></html>').encode()
    fixture_fetch(monkeypatch, {url: (html, 'html')})
    metadata = analyze_html(html, url)
    assert metadata['visible_document_pages'] == 1
    with pytest.raises(ArticleError, match='preview|1 of 31'):
        importer.import_url(url, tmp_path, MagicMock())


def test_explicit_preview_ending_is_rejected_even_without_published_page_count(monkeypatch, tmp_path):
    url = 'https://www.scribd.com/document/123/field-notes'
    html = html_article(GOLD, after='<p>End of preview</p>')
    fixture_fetch(monkeypatch, {url: (html, 'html')})
    with pytest.raises(ArticleError, match='preview'):
        importer.import_url(url, tmp_path, MagicMock())


def test_complete_visible_document_pages_retain_all_paragraphs(monkeypatch, tmp_path):
    url = 'https://www.scribd.com/document/123/field-notes'
    pages = ''.join('<div class="newpage" id="page%d"><div class="text_layer">%s</div></div>'
                    % (i+1, ''.join('<p>'+p+'</p>' for p in GOLD[i*3:i*3+3])) for i in range(3))
    html = ('<html><head><title>Field notes</title><meta name="document:pages" content="3"></head><body>'+pages+'</body></html>').encode()
    fixture_fetch(monkeypatch, {url: (html, 'html')})
    assert analyze_html(html, url)['visible_document_pages'] == 3
    result = importer.import_url(url, tmp_path, MagicMock())
    assert_gold_in_order(text_of(result), GOLD)


@pytest.mark.parametrize('hidden_style', ['display:none', 'opacity:0', 'filter:blur(3px)'])
def test_multiple_text_layers_and_hidden_pages_do_not_inflate_page_coverage(monkeypatch, tmp_path, hidden_style):
    url = 'https://www.scribd.com/document/123/field-notes'
    visible = '<div class="newpage" id="page1">'+''.join('<div class="text_layer"><p>'+p+'</p></div>' for p in GOLD[:3])+'</div>'
    hidden = ''.join('<div class="newpage" id="page%d" style="%s"><div class="text_layer"><p>%s</p></div></div>' % (i, hidden_style, GOLD[i]) for i in (2, 3))
    html = ('<html><head><title>Field notes</title><meta name="document:pages" content="3"></head><body>'+visible+hidden+'</body></html>').encode()
    fixture_fetch(monkeypatch, {url: (html, 'html')})
    assert analyze_html(html, url)['visible_document_pages'] == 1
    with pytest.raises(ArticleError, match='1 of 3'):
        importer.import_url(url, tmp_path, MagicMock())


def test_article_page_metadata_does_not_require_document_viewer_wrappers(monkeypatch, tmp_path):
    url = 'https://writer.example.org/journey'
    html = html_article(GOLD, head='<meta name="document:pages" content="31">',
                        after='<footer>End of preview</footer>')
    fixture_fetch(monkeypatch, {url: (html, 'html')})
    result = importer.import_url(url, tmp_path, MagicMock())
    assert_gold_in_order(text_of(result), GOLD)


@pytest.mark.parametrize('style', ['head', 'article-nav'])
def test_paginated_article_retains_all_nine_paragraphs_through_last_page(monkeypatch, tmp_path, style):
    urls = ['https://journal.example.org/journey?page=%d' % i for i in range(1, 4)]
    fixtures = {}
    for i, url in enumerate(urls):
        head = '<link rel="next" href="?page=%d">' % (i+2) if i < 2 and style == 'head' else ''
        html = html_article(GOLD[i*3:i*3+3], head=head)
        if i < 2 and style == 'article-nav':
            html = html.replace(b'</article>', ('<nav><a rel="next" href="?page=%d">Next page</a></nav></article>' % (i+2)).encode())
        fixtures[url] = (html, 'html')
    calls = fixture_fetch(monkeypatch, fixtures)
    result = importer.import_url(urls[0], tmp_path, MagicMock())
    assert calls == urls
    assert result['page_count'] == 3
    assert result['import_info']['method'] == 'paginated_article'
    assert_gold_in_order(text_of(result), GOLD)
    assert_gold_in_order(exported_text(result, tmp_path/'assets'), GOLD)


@pytest.mark.parametrize('failure', ['missing', 'cycle', 'too-many'])
def test_paginated_article_failure_never_imports_only_initial_pages(monkeypatch, tmp_path, failure):
    base = 'https://journal.example.org/journey'
    count = 11 if failure == 'too-many' else 2
    calls = []
    def fetch(url, **kwargs):
        calls.append(url)
        page = int(url.rsplit('=', 1)[-1])
        if failure == 'missing' and page == 2:
            raise ArticleError('The next page is unavailable.')
        next_page = 1 if failure == 'cycle' and page == 2 else page+1
        head = '<link rel="next" href="?page=%d">' % next_page if page < count or failure == 'cycle' else ''
        return {'url': url, 'kind': 'html', 'data': html_article(GOLD[:3], head=head), 'filename': 'article.html'}
    monkeypatch.setattr(importer, 'fetch_resource', fetch)
    # Rendering page one must not conceal a missing later page.
    monkeypatch.setattr(browser_reader, 'browser_available', lambda: True)
    monkeypatch.setattr(browser_reader, 'render_page', lambda *args, **kwargs: {'url': base+'?page=1', 'html': html_article(GOLD[:3])})
    with pytest.raises(ArticleError, match='partial article'):
        importer.import_url(base+'?page=1', tmp_path, MagicMock())
    assert len(calls) == (10 if failure == 'too-many' else 2)


@pytest.mark.parametrize('link', [
    '<link rel="next" href="/another-article">',
    '<link rel="next" href="https://other.example.org/journey?page=2">',
    '<link rel="next" href="?story=another&page=2">',
])
def test_next_article_or_external_link_is_not_followed(monkeypatch, tmp_path, link):
    url = 'https://journal.example.org/journey'
    calls = fixture_fetch(monkeypatch, {url: (html_article(GOLD, head=link), 'html')})
    result = importer.import_url(url, tmp_path, MagicMock())
    assert calls == [url]
    assert_gold_in_order(text_of(result), GOLD)


def test_unicode_without_charset_declaration_remains_exact(monkeypatch, tmp_path):
    url = 'https://journal.example.org/multilingual'
    paragraph = 'À Montréal, Élise écrit : « Le café coûte trois euros. » Ελληνικά: καλημέρα. 日本語: 静かな庭。 العربية: صباح الخير. '
    prose = [paragraph+GOLD[0], GOLD[1], GOLD[2]]
    html = html_article(prose, title='Élise à Montréal — 静かな庭')
    fixture_fetch(monkeypatch, {url: (html, 'html')})
    result = importer.import_url(url, tmp_path, MagicMock())
    assert_gold_in_order(text_of(result), prose)
    assert_gold_in_order(exported_text(result, tmp_path/'assets'), prose)
    assert result['title'] == 'Élise à Montréal — 静かな庭'


def test_removed_controls_preserve_following_paragraph_text(monkeypatch, tmp_path):
    url = 'https://journal.example.org/journey'
    html = html_article(GOLD).replace(b'copper lantern', b'copper <button>Share this</button>lantern')
    fixture_fetch(monkeypatch, {url: (html, 'html')})
    result = importer.import_url(url, tmp_path, MagicMock())
    assert_gold_in_order(text_of(result), GOLD)
    assert 'Share this' not in text_of(result)


def test_collection_above_chapter_limit_is_not_imported_as_a_toc(monkeypatch, tmp_path):
    url = 'https://library.example.org/book/index.html'
    toc = ''.join('<a href="chapter-%d.html">Chapter %d</a>' % (i, i) for i in range(1, 42))
    calls = fixture_fetch(monkeypatch, {url: (html_article(GOLD[:3], after=toc), 'html')})
    with pytest.raises(ArticleError, match='40-chapter limit'):
        importer.import_url(url, tmp_path, MagicMock())
    assert calls == [url]


def test_paginated_chapter_cannot_be_imported_as_a_complete_chapter(monkeypatch, tmp_path):
    url = 'https://library.example.org/book/index.html'
    chapter = 'https://library.example.org/book/chapter-1.html'
    toc = '<a href="chapter-1.html">Chapter 1</a><a href="chapter-2.html">Chapter 2</a>'
    fixture_fetch(monkeypatch, {url: (html_article(GOLD[:1], after=toc), 'html'),
                               chapter: (html_article(GOLD[:3], head='<link rel="next" href="?page=2">'), 'html')})
    with pytest.raises(ArticleError, match='partial work'):
        importer.import_url(url, tmp_path, MagicMock())


@pytest.mark.parametrize('method', ['reader', 'rendered'])
def test_fallback_with_remaining_article_pages_cannot_claim_completeness(monkeypatch, tmp_path, method):
    url = 'https://journal.example.org/journey'
    reader = url+'/print'
    shell = '<html><head><title>A journey</title></head><body>'
    if method == 'reader':
        shell += '<a href="print">Printer-friendly version</a>'
    shell += '</body></html>'
    candidate = html_article(GOLD[:3], head='<link rel="next" href="?page=2">')
    fixture_fetch(monkeypatch, {url: (shell.encode(), 'html'), reader: (candidate, 'html'),
                               'https://journal.example.org/print': (candidate, 'html')})
    if method == 'rendered':
        monkeypatch.setattr(browser_reader, 'browser_available', lambda: True)
        monkeypatch.setattr(browser_reader, 'render_page', lambda *args, **kwargs: {'url': url, 'html': candidate})
    with pytest.raises(ArticleError):
        importer.import_url(url, tmp_path, MagicMock())


def test_unavailable_full_pdf_cannot_fall_back_to_reader_abstract(monkeypatch, tmp_path):
    url = 'https://journal.example.org/paper'
    pdf = url+'.pdf'
    reader = url+'/print'
    html = html_article(GOLD[:3], head='<meta name="citation_pdf_url" content="'+pdf+'">',
                        after='<a href="'+reader+'">Printer-friendly version</a>')
    fixture_fetch(monkeypatch, {url: (html, 'html'), pdf: (b'%PDF-unreadable', 'pdf'),
                               reader: (html_article(GOLD[:3]), 'html')})
    converter = MagicMock(side_effect=ArticleError('The PDF is unavailable.'))
    with pytest.raises(ArticleError, match='linked document'):
        importer.import_url(url, tmp_path, converter)


def test_numeric_next_article_identifier_is_not_a_pagination_path(monkeypatch, tmp_path):
    url = 'https://journal.example.org/articles/123'
    html = html_article(GOLD, head='<link rel="next" href="/articles/124">')
    calls = fixture_fetch(monkeypatch, {url: (html, 'html')})
    result = importer.import_url(url, tmp_path, MagicMock())
    assert calls == [url]
    assert_gold_in_order(text_of(result), GOLD)


def test_path_pagination_keeps_original_article_identity(monkeypatch, tmp_path):
    urls = ['https://journal.example.org/journey', 'https://journal.example.org/journey/2', 'https://journal.example.org/journey/3']
    fixtures = {}
    for i, url in enumerate(urls):
        head = '<link rel="next" href="/journey/%d">' % (i+2) if i < 2 else ''
        fixtures[url] = (html_article(GOLD[i*3:i*3+3], head=head), 'html')
    calls = fixture_fetch(monkeypatch, fixtures)
    result = importer.import_url(urls[0], tmp_path, MagicMock())
    assert calls == urls
    assert_gold_in_order(text_of(result), GOLD)
