"""Deterministic cover-discovery checks; no requests, images, or accounts."""
import json
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import cover_search as covers
from articles import ArticleError


def install(monkeypatch, payload, kind='json', final_url=None):
    calls = []
    def fetch(url, **kwargs):
        calls.append((url, kwargs))
        data = json.dumps(payload).encode() if kind == 'json' else payload.encode() if isinstance(payload, str) else payload
        return {'data': data, 'kind': kind, 'url': final_url or url}
    monkeypatch.setattr(covers, 'fetch_resource', fetch)
    return calls


def catalog_entry(number=1, **changes):
    return {'key': '/works/OL%dW' % number, 'title': 'The Copper Lantern', 'author_name': ['Élise Martin'],
            'cover_i': 100+number, 'first_publish_year': 2024, **changes}


def test_title_author_search_uses_only_requested_metadata_and_returns_public_provenance(monkeypatch):
    calls = install(monkeypatch, {'docs': [catalog_entry()]})
    result = covers.search_covers('The Copper Lantern', 'Élise Martin')
    params = parse_qs(urlsplit(calls[0][0]).query)
    assert params['title'] == ['The Copper Lantern']
    assert params['author'] == ['Élise Martin']
    assert params['limit'] == ['8']
    assert len(calls) == 1  # No image prefetch or author-page crawling.
    assert calls[0][1]['max_bytes'] == 5 * 1024 * 1024
    assert result[0]['author'] == 'Élise Martin'
    assert result[0]['image_url'] == 'https://covers.openlibrary.org/b/id/101-L.jpg?default=false'
    assert result[0]['source_url'] == 'https://openlibrary.org/works/OL1W'
    assert result[0]['source_name'] == 'Open Library' and result[0]['year'] == 2024
    assert len(result[0]['id']) == 24


@pytest.mark.parametrize('isbn, normalized', [('ISBN-13: 978-0-451-52493-5', '9780451524935'), ('0-451-52493-4', '0451524934')])
def test_isbn_query_is_exact_and_does_not_add_title_or_author(monkeypatch, isbn, normalized):
    calls = install(monkeypatch, {'key': '/books/OL123M', 'title': '1984', 'covers': [234], 'by_statement': 'George Orwell', 'publish_date': '1961'})
    result = covers.search_covers(isbn, 'An unrelated author')
    assert calls[0][0] == 'https://openlibrary.org/isbn/'+normalized+'.json'
    assert len(calls) == 1
    assert result[0]['image_url'] == 'https://covers.openlibrary.org/b/id/234-L.jpg?default=false'
    assert result[0]['source_url'] == 'https://openlibrary.org/books/OL123M'
    assert result[0]['author'] == 'George Orwell' and result[0]['year'] == 1961


def test_isbn_without_edition_cover_does_not_substitute_work_cover(monkeypatch):
    calls = install(monkeypatch, {'key': '/books/OL123M', 'title': '1984', 'covers': [-1], 'works': [{'key': '/works/OL123W'}]})
    assert covers.search_covers('9780451524935') == []
    assert len(calls) == 1


def test_isbn_author_lookup_is_bounded_to_one_extra_metadata_request(monkeypatch):
    calls = []
    def fetch(url, **kwargs):
        calls.append(url)
        payload = {'name': 'George Orwell'} if '/authors/' in url else {
            'key': '/books/OL123M', 'title': '1984', 'covers': [234], 'authors': [{'key': '/authors/OL1A'}, {'key': '/authors/OL2A'}]}
        return {'data': json.dumps(payload).encode(), 'url': url, 'kind': 'json'}
    monkeypatch.setattr(covers, 'fetch_resource', fetch)
    result = covers.search_covers('9780451524935')
    assert result[0]['author'] == 'George Orwell'
    assert calls == ['https://openlibrary.org/isbn/9780451524935.json', 'https://openlibrary.org/authors/OL1A.json']


def test_unknown_isbn_returns_no_candidates(monkeypatch):
    def fetch(*args, **kwargs):
        raise ArticleError('This source returned HTTP 404.')
    monkeypatch.setattr(covers, 'fetch_resource', fetch)
    assert covers.search_covers('9780451524935') == []


def test_isbn_missing_author_can_use_catalog_name_without_substituting_its_cover(monkeypatch):
    calls = []
    def fetch(url, **kwargs):
        calls.append(url)
        payload = {'docs': [{'author_name': ['George Orwell'], 'cover_i': 999}]} if '/search.json?' in url else {
            'key': '/books/OL123M', 'title': '1984', 'covers': [234]}
        return {'data': json.dumps(payload).encode(), 'url': url, 'kind': 'json'}
    monkeypatch.setattr(covers, 'fetch_resource', fetch)
    result = covers.search_covers('9780451524935')
    assert result[0]['author'] == 'George Orwell'
    assert result[0]['image_url'].endswith('/234-L.jpg?default=false')
    assert len(calls) == 2
    assert parse_qs(urlsplit(calls[1]).query)['fields'] == ['author_name']


def test_invalid_isbn_has_actionable_error_without_network(monkeypatch):
    calls = install(monkeypatch, {'docs': []})
    with pytest.raises(ArticleError, match='check digit'):
        covers.search_covers('9780451524936')
    assert not calls


def test_results_are_bounded_deduplicated_and_skip_absent_or_malicious_metadata(monkeypatch):
    entries = [catalog_entry(cover_i=None), catalog_entry(key='https://127.0.0.1/private'),
               catalog_entry(), catalog_entry(), *[catalog_entry(i) for i in range(2, 30)]]
    calls = install(monkeypatch, {'docs': entries})
    result = covers.search_covers('The Copper Lantern')
    assert len(result) == 8 and len({r['image_url'] for r in result}) == 8
    assert len(calls) == 1


def test_no_catalog_cover_returns_empty_choices(monkeypatch):
    install(monkeypatch, {'docs': [catalog_entry(cover_i=-1), catalog_entry(cover_i=None)]})
    assert covers.search_covers('An uncatalogued reading copy') == []


@pytest.mark.parametrize('payload', [[], {'docs': {}}, {'docs': 'broken'}])
def test_malformed_catalog_response_is_actionable(monkeypatch, payload):
    install(monkeypatch, payload)
    with pytest.raises(ArticleError, match='catalog'):
        covers.search_covers('A book')


def test_amazon_uses_published_high_resolution_cover_not_a_guessed_endpoint(monkeypatch):
    image = 'https://m.media-amazon.com/images/I/published-cover.jpg'
    html = ('<html><head><title>Amazon.com: A book</title><meta property="og:image" content="/generic.jpg"></head>'
            '<body><span id="productTitle">The Copper Lantern</span><img id="landingImage" '
            'data-old-hires="'+image+'" src="https://m.media-amazon.com/images/I/thumbnail.jpg"></body></html>')
    calls = install(monkeypatch, html, 'html')
    result = covers.search_covers('https://www.amazon.com/dp/0000000000')
    assert result[0]['image_url'] == image
    assert result[0]['title'] == 'The Copper Lantern' and result[0]['source_name'] == 'Amazon'
    assert len(calls) == 1


def test_amazon_dynamic_image_metadata_selects_largest_published_image(monkeypatch):
    html = '<html><head><title>A book</title></head><body><img id="imgBlkFront" data-a-dynamic-image=\'{"https://m.media-amazon.com/small.jpg":[100,150],"https://m.media-amazon.com/large.jpg":[1000,1500]}\'></body></html>'
    install(monkeypatch, html, 'html')
    assert covers.search_covers('https://amazon.com/dp/0000000000')[0]['image_url'].endswith('/large.jpg')


def test_blank_hi_res_metadata_does_not_become_the_html_page_url(monkeypatch):
    install(monkeypatch, '<html><head><title>A book</title></head><body><img id="landingImage" data-old-hires="" src="https://m.media-amazon.com/cover.jpg"></body></html>', 'html')
    result = covers.search_covers('https://amazon.com/dp/0000000000')
    assert [c['image_url'] for c in result] == ['https://m.media-amazon.com/cover.jpg']


def test_publisher_metadata_resolves_relative_image_to_final_public_page(monkeypatch):
    html = '<html><head><title>Élise à Montréal</title><meta name="author" content="Élise Martin"><meta property="og:image" content="../images/cover.jpg"><meta name="twitter:image" content="../images/cover.jpg"></head></html>'
    install(monkeypatch, html, 'html', final_url='https://publisher.example.org/books/lantern')
    result = covers.search_covers('https://publisher.example.org/old-book')
    assert len(result) == 1
    assert result[0]['image_url'] == 'https://publisher.example.org/images/cover.jpg'
    assert result[0]['source_url'] == 'https://publisher.example.org/books/lantern'
    assert result[0]['title'] == 'Élise à Montréal'


def test_book_jsonld_published_cover_and_author(monkeypatch):
    payload = {'@graph': [{'@type': 'Book', 'name': 'The Copper Lantern', 'author': {'name': 'Élise Martin'},
                           'image': {'contentUrl': '/published-cover.jpg'}}]}
    install(monkeypatch, '<html><head><script type="application/ld+json">'+json.dumps(payload)+'</script></head></html>', 'html')
    result = covers.search_covers('https://publisher.example.org/book')
    assert result[0]['title'] == 'The Copper Lantern'
    assert result[0]['author'] == 'Élise Martin'
    assert result[0]['image_url'] == 'https://publisher.example.org/published-cover.jpg'


@pytest.mark.parametrize('url', ['http://localhost/private', 'http://127.0.0.1/x', 'https://192.168.1.1/x', 'https://user:secret@example.org/x', 'ftp://publisher.example.org/x', 'file:///tmp/cover.jpg', 'javascript:alert(1)', 'https://printer.local/x', 'https://example.org:8080/x'])
def test_invalid_or_private_page_urls_never_reach_fetch(monkeypatch, url):
    calls = install(monkeypatch, '<html></html>', 'html')
    with pytest.raises(ArticleError):
        covers.search_covers(url)
    assert not calls


@pytest.mark.parametrize('image', ['http://169.254.169.254/latest/meta-data', 'http://10.0.0.1/private', 'https://someone:secret@example.org/image', 'data:image/png;base64,abc', 'javascript:alert(1)'])
def test_private_or_nonweb_images_are_not_returned_or_fetched(monkeypatch, image):
    calls = install(monkeypatch, '<html><head><title>A book</title><meta property="og:image" content="'+image+'"></head></html>', 'html')
    with pytest.raises(ArticleError, match='usable cover image'):
        covers.search_covers('https://publisher.example.org/book')
    assert len(calls) == 1


@pytest.mark.parametrize('page', [
    '<title>Robot Check</title><form action="/errors/validateCaptcha"><input name="captchacharacters"></form>',
    '<title>Amazon Sign-In</title><form><input type="password"></form>',
    '<title>Just a moment...</title><p>Checking your browser</p>',
])
def test_amazon_or_security_block_page_is_not_used_as_cover_metadata(monkeypatch, page):
    calls = install(monkeypatch, '<html><head><meta property="og:image" content="https://images.example.org/logo.jpg"></head><body>'+page+'</body></html>', 'html')
    with pytest.raises(ArticleError, match='security check|sign-in'):
        covers.search_covers('https://amazon.com/dp/0000000000')
    assert len(calls) == 1


def test_no_page_cover_does_not_search_elsewhere_silently(monkeypatch):
    calls = install(monkeypatch, '<html><head><title>A book</title></head><body>Reading copy</body></html>', 'html')
    with pytest.raises(ArticleError, match='Search by title or ISBN'):
        covers.search_covers('https://publisher.example.org/book')
    assert len(calls) == 1


def test_network_errors_do_not_expose_server_details(monkeypatch):
    def fail(*args, **kwargs):
        raise ArticleError('private diagnostic or arbitrary server text')
    monkeypatch.setattr(covers, 'fetch_resource', fail)
    with pytest.raises(ArticleError, match='Search by title or ISBN') as error:
        covers.search_covers('https://amazon.com/dp/0000000000')
    assert 'private diagnostic' not in str(error.value)


def test_wrong_author_retries_title_only(monkeypatch):
    calls = []
    def fetch(url, **kwargs):
        params = parse_qs(urlsplit(url).query)
        calls.append(params)
        docs = [] if 'author' in params else [catalog_entry(title='Moby Dick', author_name=['Herman Melville'])]
        return {'data': json.dumps({'docs': docs}).encode(), 'kind': 'json', 'url': url}
    monkeypatch.setattr(covers, 'fetch_resource', fetch)
    result = covers.search_covers('moby dick', 'Read Elsewhere sample')
    assert result[0]['title'] == 'Moby Dick'
    assert len(calls) == 2
    assert calls[0]['author'] == ['Read Elsewhere sample']
    assert 'author' not in calls[1]
