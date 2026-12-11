import io
import sys
import zipfile
from pathlib import Path
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from articles import ArticleError, extract_html, download_article_images
from epub import make_epub
from test_articles_delivery import STORY


def image_bytes(format='PNG'):
    out = io.BytesIO()
    Image.new('RGB', (120, 80), 'red').save(out, format)
    return out.getvalue()


def test_inline_images_preserve_order_and_surrounding_text():
    source = STORY.replace('The footpath was quiet,', 'Before the image.<img src="pics/photo.jpg" alt="Forest">After the image. The footpath was quiet,')
    book = extract_html(source, 'https://example.com/archive/story.html')
    blocks = book['blocks']
    index = next(i for i, b in enumerate(blocks) if b['kind'] == 'image')
    assert blocks[index]['image_url'] == 'https://example.com/archive/pics/photo.jpg'
    assert blocks[index]['alt'] == 'Forest'
    assert blocks[index - 1]['text'].endswith('Before the image.')
    assert blocks[index + 1]['text'].startswith('After the image.')


@pytest.mark.parametrize('format', ['PNG', 'JPEG', 'GIF', 'WEBP'])
def test_images_are_local_valid_epub_assets(tmp_path, format):
    book = extract_html(STORY, 'https://example.com/story')
    block = dict(kind='image', image_url='https://example.com/photo', text='', alt='Picture', page=1)
    book['blocks'].insert(1, dict(block))
    book['blocks'].append(dict(block))
    calls = []
    def fetch(url, **options):
        calls.append(url)
        assert options['max_bytes'] <= 8 * 1024 * 1024
        return {'kind': 'image', 'data': image_bytes(format)}
    download_article_images(book, tmp_path, fetch)
    assert len(calls) == 1
    assert book['stats']['images'] == 2
    assert not any('image_url' in b for b in book['blocks'])
    name = book['blocks'][1]['asset']
    with zipfile.ZipFile(io.BytesIO(make_epub(book, tmp_path))) as epub:
        with Image.open(io.BytesIO(epub.read('EPUB/assets/' + name))) as image:
            assert image.size == (120, 80)
        chapters = ''.join(epub.read(n).decode() for n in epub.namelist() if 'chapter-' in n and n.endswith('.xhtml'))
        assert chapters.count('assets/' + name) == 2


@pytest.mark.parametrize('failure', ['blocked', 'html', 'corrupt'])
def test_unavailable_images_warn_without_breaking_text(tmp_path, failure):
    book = extract_html(STORY, 'https://example.com/story')
    original = list(book['blocks'])
    book['blocks'].insert(1, dict(kind='image', image_url='http://127.0.0.1/private', text=''))
    def fetch(url, **kwargs):
        if failure == 'blocked':
            raise ArticleError('Only public addresses allowed')
        return {'kind': 'html' if failure == 'html' else 'image', 'data': b'not an image'}
    download_article_images(book, tmp_path, fetch)
    assert book['blocks'] == original
    assert book['stats']['images'] == 0
    assert any(w['code'] == 'article_images_missing' for w in book['warnings'])
    make_epub(book, tmp_path)
