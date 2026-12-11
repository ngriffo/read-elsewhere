import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from extraction_quality import analyze_html, quality_report


DESCRIPTION = " ".join("This catalogue description explains the subject of a sample document without including the document itself." for _ in range(4))
BODY = " ".join("The first chapter begins beside a river, where a traveller describes the landscape and records a careful account of the journey." for _ in range(8))


def book(*paragraphs, title="A sample document"):
    return {"title": title, "blocks": [{"kind": "paragraph", "text": text} for text in paragraphs]}


def page(description=DESCRIPTION, body="", extra=""):
    return '<html><head><title>A sample document</title><meta name="description" content="%s">%s</head><body>%s</body></html>' % (description, extra, body)


def test_published_format_and_same_site_reader_links_only():
    document = page(extra='''<link rel="canonical" href="/book/"><link rel="amphtml" href="/book/amp">
      <meta name="citation_pdf_url" content="https://files.example.net/book.pdf">''', body='''
      <a href="/book/download?format=pdf">Download PDF</a><a href="/book/book.epub">EPUB</a>
      <a href="/book/print">Printer-friendly version</a>
      <a href="https://other.example/reader">Reader view</a><a href="javascript:evil()">Download PDF</a>
      <a href="http://127.0.0.1/private.pdf">PDF</a><a href="https://user:secret@example.com/book.pdf">PDF</a>
      <a href="/hidden.pdf" style="display:none">Hidden PDF</a>''')
    result = analyze_html(document, 'https://example.com/book/index.html')
    assert [p['url'] for p in result['pdf_links']] == ['https://files.example.net/book.pdf', 'https://example.com/book/download?format=pdf']
    assert result['epub_links'][0]['url'] == 'https://example.com/book/book.epub'
    assert {p['url'] for p in result['reader_links']} == {'https://example.com/book/', 'https://example.com/book/amp', 'https://example.com/book/print'}
    assert result['canonical_url'] == 'https://example.com/book/'


def test_chapter_candidates_are_bounded_and_published():
    document = page(body='''<a href="chapter-1.html">Chapter 1: The river</a>
      <a href="chapter-2.html">II. The village</a><a href="../other/chapter-3.html">Chapter 3: Elsewhere</a>
      <a href="https://evil.example/book/chapter-4.html">Chapter 4: Remote</a>
      <a href="/book/index.html#chapter-5">Chapter 5: Same page</a><a href="next.html">Next chapter</a>''')
    result = analyze_html(document, 'https://example.com/book/index.html')
    assert [p['url'] for p in result['chapter_links']] == ['https://example.com/book/chapter-1.html', 'https://example.com/book/chapter-2.html']


def test_public_body_fragments_exclude_controls_and_hidden_text():
    document = page(body='<main><nav>BUY SIGN IN ADVERTISE</nav><article><p>'+BODY+'</p><p hidden>Hidden secret</p></article><footer>FOOTER STUFF</footer></main>')
    result = analyze_html(document, 'https://example.com/story')
    assert BODY in result['article_html']
    assert 'BUY SIGN' not in result['article_html']
    assert 'Hidden secret' not in result['article_html']
    assert 'FOOTER STUFF' not in result['article_html']


def test_text_layers_must_be_present_and_not_hidden():
    document = page(body='<div class="text_layer"><p>'+BODY+'</p></div><div class="text_layer" aria-hidden="true">This hidden text must be excluded.</div>')
    result = analyze_html(document, 'https://www.scribd.com/document/123/example')
    assert BODY in result['document_text_html']
    assert 'hidden text' not in result['document_text_html']
    assert analyze_html(page(), 'https://www.scribd.com/document/123/example')['document_text_html'] is None


def test_published_jsonld_article_body_and_page_count():
    payload = {"@type":"Article", "articleBody":BODY, "isAccessibleForFree":True, "author":{"name":"Example Writer"}, "numberOfPages":31}
    document = page(extra='<script type="application/ld+json">'+json.dumps(payload)+'</script>')
    result = analyze_html(document, 'https://example.com/story')
    assert BODY in result['structured_text_html']
    assert result['author'] == 'Example Writer'
    assert result['document_page_count'] == 31
    assert not result['access_restricted']


def test_restricted_jsonld_body_is_never_exposed():
    payload = {"@type":"Article", "articleBody":BODY, "isAccessibleForFree":False}
    document = page(extra='<script type="application/ld+json">'+json.dumps(payload)+'</script>')
    result = analyze_html(document, 'https://example.com/story')
    assert result['structured_text_html'] is None
    assert result['access_restricted']
    nested = {"isAccessibleForFree":False, "hasPart":dict(payload, isAccessibleForFree=True)}
    result = analyze_html(page(extra='<script type="application/ld+json">'+json.dumps(nested)+'</script>'), 'https://example.com/story')
    assert result['structured_text_html'] is None


def test_scribd_description_and_viewer_shell_is_incomplete():
    result = quality_report(book(DESCRIPTION, 'A sample document', 'No thumbnails available'), page(), 'https://www.scribd.com/document/123/example')
    assert result['status'] == 'incomplete'
    assert result['description_only']


def test_long_document_description_is_not_mistaken_for_body():
    description = DESCRIPTION * 8
    result = quality_report(book(description), page(description), 'https://www.scribd.com/document/123/example')
    assert result['word_count'] > 150
    assert result['status'] == 'incomplete'


def test_description_variants_are_compared():
    description = DESCRIPTION + ' Read online or download this document.'
    document = page(description, extra='<meta property="og:description" content="'+DESCRIPTION+'">')
    assert quality_report(book(DESCRIPTION), document, 'https://www.scribd.com/document/123/example')['description_only']


def test_document_title_aliases_do_not_mask_description_only_result():
    document = page(body='<h1>An alternative title for the same sample document</h1>')
    result = quality_report(book(DESCRIPTION, 'An alternative title for the same sample document', 'No thumbnails available'), document, 'https://www.scribd.com/document/123/example')
    assert result['description_only']


def test_invalid_jsonld_type_does_not_break_public_link_discovery():
    document = page(extra='<script type="application/ld+json">{"@type":42}</script>', body='<a href="book.pdf">PDF</a>')
    assert analyze_html(document, 'https://example.com/')['pdf_links']


def test_short_normal_article_is_not_rejected_for_matching_metadata():
    result = quality_report(book(DESCRIPTION), page(), 'https://example.com/story')
    assert result['status'] == 'usable'
    assert not result['description_only']
    assert quality_report(book(DESCRIPTION), page(), 'https://blog.scribd.com/a-short-post')['status'] == 'usable'


def test_distinct_document_text_is_usable():
    result = quality_report(book(DESCRIPTION, BODY), page(), 'https://www.scribd.com/document/123/example')
    assert result['status'] == 'usable'
    assert not result['description_only']


def test_placeholder_phrase_alone_does_not_reject_real_article():
    result = quality_report(book(BODY, 'No thumbnails available'), page(), 'https://www.scribd.com/document/123/example')
    assert result['status'] == 'usable'


def test_empty_extraction_and_malformed_markup():
    assert quality_report(book('Sign in'), '', 'https://example.com')['status'] == 'empty'
    result = analyze_html(b'broken <html', 'https://example.com')
    assert result['pdf_links'] == []
    assert result['document_text_html'] is None
