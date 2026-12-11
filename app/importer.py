"""Bounded, source-aware URL import. No site-specific document URLs are hardcoded."""
from copy import deepcopy
from html import escape
import io
import json
from pathlib import Path
import posixpath
import re
from urllib.parse import urlsplit, urljoin, quote
import xml.etree.ElementTree as ET
import zipfile
import hashlib

from articles import ArticleError, extract_html, download_article_images
from extraction_quality import analyze_html, quality_report, same_article_page
from source_fetch import fetch_resource, discover_public_sources


class SourceChoiceRequired(ArticleError):
    def __init__(self, title, reason, requested_url, candidates):
        super().__init__(reason)
        self.title, self.reason = title, reason
        self.requested_url, self.candidates = requested_url, candidates


def _words(book):
    return sum(len(b.get('text', '').split()) for b in book.get('blocks', []))


def _title(value):
    value = re.split(r'\s+[|]\s+', str(value or ''))[0]
    return re.sub(r'\s+[-–—]\s+(?:Scribd|PDF|Rudolf Steiner Archive).*$', '', value, flags=re.I).strip()


def _heading_key(value):
    value = re.sub(r'\bGA\s*\d+\s*$', '', str(value), flags=re.I)
    value = re.sub(r'GA\s*\d+\s*$', '', value, flags=re.I)
    value = re.sub(r'^\d+[.\s]+', '', value)
    return re.sub(r'[^\w]+', '', value.casefold())


def _extract(data, url, pagination_base=None):
    meta = analyze_html(data, url, pagination_base=pagination_base)
    candidates = [meta.get(k) for k in ('document_text_html', 'structured_text_html', 'article_html')]
    candidates.append(data)
    best = None
    for content in candidates:
        if not content:
            continue
        try:
            book = extract_html(content, url)
        except ArticleError:
            continue
        if meta.get('display_title'):
            book['title'] = meta['display_title']
        elif not book.get('title') or book['title'] in ('Web article', 'Pasted article'):
            book['title'] = _title(meta.get('title')) or book['title']
        if meta.get('author'):
            book['author'] = meta['author']
        report = quality_report(book, data, url)
        if report['status'] == 'usable':
            # Prefer scoped article/document markup over global page navigation.
            if content is not data and _words(book) >= 80:
                return book, meta, report
            if best is None or best[2]['status'] != 'usable' or _words(book) > _words(best[0]):
                best = (book, meta, report)
        elif best is None:
            best = (book, meta, report)
    return best or (None, meta, {'status': 'empty', 'reason': 'The page did not expose readable text.', 'word_count': 0})


def read_epub(data, assets, source_url):
    """Read an unencrypted EPUB for review without extracting archive paths."""
    from urllib.parse import unquote
    from PIL import Image, UnidentifiedImageError
    from covers import store_cover

    assets = Path(assets)
    assets.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if len(archive.infolist()) > 10000 or sum(i.file_size for i in archive.infolist()) > 200 * 1024 * 1024:
            raise ArticleError('This EPUB is too large to inspect safely.')
        if 'META-INF/encryption.xml' in archive.namelist():
            raise ArticleError('This EPUB contains encrypted resources. Use an unprotected reading copy.')
        try:
            container = ET.fromstring(archive.read('META-INF/container.xml'))
            rootfile = next(e for e in container.iter() if e.tag.rsplit('}', 1)[-1] == 'rootfile').get('full-path')
            package = ET.fromstring(archive.read(rootfile))
        except (KeyError, ET.ParseError, StopIteration):
            raise ArticleError('This file is not a valid EPUB.') from None
        elements = list(package.iter())
        title = next((e.text for e in elements if e.tag.rsplit('}', 1)[-1] == 'title'), 'Book')
        author = next((e.text for e in elements if e.tag.rsplit('}', 1)[-1] == 'creator'), '')
        language = next((e.text for e in elements if e.tag.rsplit('}', 1)[-1] == 'language'), 'en')
        items = {e.get('id'): e for e in elements if e.tag.rsplit('}', 1)[-1] == 'item'}
        blocks = []
        warnings = []
        members = set(archive.namelist())

        def warn(message, code='epub_content'):
            value = {'page': 1, 'code': code, 'message': message}
            if value not in warnings:
                warnings.append(value)

        def local_path(base_name, reference):
            uri = urlsplit(reference or '')
            if uri.scheme or uri.netloc or not uri.path:
                return None
            return posixpath.normpath(posixpath.join(posixpath.dirname(base_name), unquote(uri.path)))

        def tag_name(node):
            return node.tag.rsplit('}', 1)[-1].lower() if isinstance(node.tag, str) else ''

        def hidden(node):
            if node.get('hidden') is not None or node.get('aria-hidden', '').lower() == 'true':
                return True
            style = re.sub(r'\s+', '', node.get('style', '').lower())
            return bool(re.search(r'(?:^|;)(?:display:none|visibility:(?:hidden|collapse)|opacity:0(?:\.0*)?)(?:!important)?(?:;|$)', style))

        ignored = {'head', 'script', 'style', 'nav', 'template', 'noscript'}
        cover = None
        cover_raster = None
        cover_wrappers = set()
        cover_pages = {local_path(rootfile, element.get('href', '')) for element in elements
                       if tag_name(element) == 'reference' and 'cover' in element.get('type', '').lower().split()}
        cover_pages.discard(None)
        cover_candidates = [local_path(rootfile, item.get('href', '')) for item in items.values()
                            if 'cover-image' in item.get('properties', '').split()]
        for element in elements:
            if tag_name(element) == 'meta' and element.get('name', '').lower() == 'cover':
                item = items.get(element.get('content'))
                if item is not None:
                    cover_candidates.append(local_path(rootfile, item.get('href', '')))
        cover_candidates.extend(sorted(cover_pages))

        def wrapper_images(node, base_name):
            """Recognize a plain local image or an SVG containing one image."""
            if hidden(node) or tag_name(node) in ignored:
                return []
            tag = tag_name(node)
            if tag == 'img':
                return [local_path(base_name, node.get('src', ''))]
            if tag == 'svg':
                # Rasterizing arbitrary SVG would require rendering scripts,
                # fonts, external resources and overlays. Only unwrap a simple
                # image container whose appearance is the raster itself.
                if any(tag_name(child) not in {'svg', 'image', 'title', 'desc'} for child in node.iter()):
                    return []
                if any(any(child.get(key) for key in ('transform', 'filter', 'mask', 'clip-path'))
                       or re.search(r'(?:opacity|filter|transform|clip-path|mask)\s*:', child.get('style', ''), re.I)
                       for child in node.iter()):
                    return []
                images = [child for child in node.iter() if tag_name(child) == 'image']
                if len(images) != 1:
                    return []
                child = images[0]
                if hidden(child):
                    return []
                if child.get('x', '0') not in ('0', '0.0', '0px') or child.get('y', '0') not in ('0', '0.0', '0px'):
                    return []
                href = child.get('href') or child.get('{http://www.w3.org/1999/xlink}href', '')
                return [local_path(base_name, href)]
            return [path for child in node for path in wrapper_images(child, base_name)]

        def load_cover(path, seen=None):
            seen = set(seen or ())
            if not path or path not in members or path in seen or len(seen) >= 3:
                return None
            seen.add(path)
            payload = archive.read(path)
            try:
                return store_cover(payload, assets, source='embedded'), path, set()
            except ValueError:
                pass
            try:
                wrapper = ET.fromstring(payload)
            except ET.ParseError:
                return None
            if tag_name(wrapper) not in ('html', 'svg'):
                return None
            paths = set(wrapper_images(wrapper, path)) - {None}
            if len(paths) != 1:
                return None
            result = load_cover(next(iter(paths)), seen)
            if result:
                selected, raster, wrappers = result
                return selected, raster, wrappers | {path}
            return None

        for candidate in dict.fromkeys(cover_candidates):
            selected = load_cover(candidate)
            if selected:
                cover, cover_raster, cover_wrappers = selected
                break
        if cover_candidates and not cover:
            warn('The original cover could not be read. A title cover will be used instead.', 'epub_cover')

        def visible_text(node):
            if tag_name(node) in ignored | {'svg', 'img'} or hidden(node):
                return ''
            return (node.text or '') + ''.join(visible_text(child) + (child.tail or '') for child in node)

        containers = {'html', 'body', 'article', 'section', 'main', 'div', 'aside', 'header', 'footer',
                      'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'ul', 'ol', 'blockquote', 'pre',
                      'figure', 'figcaption', 'table', 'thead', 'tbody', 'tfoot', 'tr', 'dl', 'dt', 'dd', 'hr'}
        for reference in [e for e in elements if e.tag.rsplit('}', 1)[-1] == 'itemref']:
            item = items.get(reference.get('idref'))
            item_path = local_path(rootfile, item.get('href', '')) if item is not None else None
            if item is None or item.get('media-type') != 'application/xhtml+xml':
                if item_path and item_path in cover_pages | cover_wrappers:
                    continue
                warn('An EPUB reading-order item could not be imported. Compare this copy with the original before sending.')
                continue
            name = item_path
            try:
                doc = ET.fromstring(archive.read(name))
            except (KeyError, ET.ParseError):
                if name in cover_pages:
                    warn('The original cover page could not be read. A title cover will be used instead.', 'epub_cover')
                    continue
                raise ArticleError('An EPUB chapter is missing or malformed.') from None
            page_images = set(wrapper_images(doc, name)) - {None}
            is_cover_page = (name in cover_pages | cover_wrappers or any(
                'cover' in node.get('{http://www.idpf.org/2007/ops}type', '').split() for node in doc.iter())
                or bool(cover and not visible_text(doc).strip() and page_images
                        and page_images.issubset({cover_raster} | cover_wrappers)))

            # A shared inline buffer keeps text and child tails in reading order.
            # Block boundaries flush it; inline tags never swallow their text.
            chapter_start = len(blocks)
            buffer = []
            context = ['paragraph', 1, False]

            def flush():
                text = ''.join(buffer)
                if not context[2]:
                    text = re.sub(r' *\n *', '\n', text)
                text = text.strip()
                buffer.clear()
                if text:
                    blocks.append({'kind': context[0], 'text': text, 'page': 1, 'level': context[1]})

            def append_text(text):
                if text:
                    buffer.append(text if context[2] else re.sub(r'\s+', ' ', text))

            def read_image(node):
                path = local_path(name, node.get('src', ''))
                if is_cover_page and cover and path in {cover_raster} | cover_wrappers:
                    return
                suffix = Path(path).suffix.lower() if path else ''
                if suffix not in ('.png', '.jpg', '.jpeg', '.gif'):
                    if is_cover_page:
                        warn('The original cover could not be read. A title cover will be used instead.', 'epub_cover')
                    else:
                        warn('An unsupported illustration%s was omitted. Compare the images with the original before sending.' % (' (SVG)' if suffix == '.svg' else ''))
                    return
                if path not in members:
                    warn('An illustration is missing from the EPUB. Compare the images with the original before sending.',
                         'epub_cover' if is_cover_page else 'epub_content')
                    return
                payload = archive.read(path)
                try:
                    with Image.open(io.BytesIO(payload)) as picture:
                        picture.verify()
                except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
                    warn('An illustration could not be read. Compare the images with the original before sending.',
                         'epub_cover' if is_cover_page else 'epub_content')
                    return
                filename = hashlib.sha256(payload).hexdigest()[:20] + suffix
                (assets / filename).write_bytes(payload)
                blocks.append({'kind': 'image', 'text': '', 'page': 1, 'asset': filename,
                               'alt': node.get('alt') or 'Illustration'})

            def walk(node):
                tag = tag_name(node)
                if tag in ignored or hidden(node):
                    return
                if tag == 'br':
                    buffer.append('\n')
                    return
                if tag == 'svg':
                    flush()
                    if is_cover_page and cover and set(wrapper_images(node, name)) == {cover_raster}:
                        return
                    warn('An inline SVG illustration was omitted. Compare the images with the original before sending.',
                         'epub_cover' if is_cover_page else 'epub_content')
                    return
                if tag == 'img':
                    flush()
                    read_image(node)
                    return
                if tag in ('audio', 'video', 'object', 'embed', 'iframe', 'canvas', 'math'):
                    warn('An EPUB contains media or notation that may need the original layout. Review this copy before sending.')
                if tag == 'table':
                    warn('A table was converted to text rows. Check its reading order before sending.', 'epub_layout')
                previous = context[:]
                is_block = tag in containers
                if is_block:
                    flush()
                    if re.fullmatch(r'h[1-6]', tag):
                        context[:] = ['heading', min(3, int(tag[1])), False]
                    elif tag == 'li':
                        context[:] = ['list', 1, False]
                    elif tag == 'blockquote':
                        context[:] = ['quote', 1, False]
                    elif tag == 'pre':
                        context[:] = ['paragraph', 1, True]
                    elif context[0] == 'heading':
                        context[:] = ['paragraph', 1, False]
                append_text(node.text)
                seen_cell = False
                for child in node:
                    if tag == 'tr' and tag_name(child) in ('td', 'th') and not hidden(child):
                        if seen_cell:
                            buffer.append(' | ')
                        seen_cell = True
                    walk(child)
                    append_text(child.tail)
                if is_block:
                    flush()
                    context[:] = previous
            walk(doc)
            flush()

            # Compare an independent visible-text traversal with emitted text.
            # Layout whitespace may change; words and their order must not.
            expected = re.sub(r'\s+', '', visible_text(doc))
            actual = re.sub(r'\s+', '', ''.join(block.get('text', '') for block in blocks[chapter_start:]))
            # Table column separators are generated solely to aid reading.
            if expected != actual and expected.replace('|', '') != actual.replace('|', ''):
                warn('Some EPUB chapter text may be missing or reordered. Compare this copy with the original before sending.')
        if cover and not any(b['kind'] == 'image' or (b['kind'] != 'heading' and b.get('text', '').strip()) for b in blocks):
            blocks.append({'kind': 'image', 'asset': cover['asset'], 'source': 'embedded', 'role': 'cover',
                           'alt': 'Cover of ' + (title or 'Book'), 'page': 1, 'text': ''})
        for i, block in enumerate(blocks):
            block['id'] = 'epub-%d' % i
        if not any(b['kind'] == 'image' or (b['kind'] != 'heading' and b.get('text', '').strip()) for b in blocks):
            raise ArticleError('No readable chapters were found in this EPUB.')
        book = {'title': title or 'Book', 'author': author or '', 'language': language or 'en', 'source_name': urlsplit(source_url).hostname,
                'source_url': source_url, 'source_type': 'article', 'page_count': 1, 'blocks': blocks, 'warnings': warnings,
                'stats': {'words': sum(len(b['text'].split()) for b in blocks), 'images': sum(b['kind'] == 'image' for b in blocks)}}
        if cover:
            book['cover'] = cover
        for element in elements:
            if tag_name(element) != 'identifier':
                continue
            value = (element.text or '').strip()
            scheme = next((v for k, v in element.attrib.items() if k.rsplit('}', 1)[-1] == 'scheme'), '')
            if scheme.upper() not in ('ISBN', 'ISBN-10', 'ISBN-13') and not value.lower().startswith('urn:isbn:'):
                continue
            isbn = re.sub(r'[\s-]', '', re.sub(r'^urn:isbn:', '', value, flags=re.I)).upper()
            if re.fullmatch(r'(?:[0-9]{9}[0-9X]|[0-9]{13})', isbn):
                book['isbn'] = isbn
                break
        return book


def import_url(url, directory, pdf_converter, options=None, progress=None, original_url=None):
    directory = Path(directory)
    assets = directory / 'assets'
    assets.mkdir(parents=True, exist_ok=True)
    notify = progress or (lambda *args: None)
    requested = original_url or url
    steps = []
    visited = set()

    def stage(message):
        steps.append(message)
        notify(0, 0, message)

    def finish(book, source, method, chapters=0):
        if any(b.get('image_url') for b in book.get('blocks', [])):
            stage('Preparing article images')
            download_article_images(book, assets, fetch_resource)
        book['source_url'] = source
        book['requested_url'] = requested
        book['import_info'] = {'method': method, 'requested_url': requested, 'source_url': source, 'chapters': chapters, 'steps': steps}
        book.setdefault('warnings', [])
        if original_url and original_url != source:
            book['warnings'].insert(0, {'page': 1, 'code': 'alternate_source', 'message': 'Using the reading copy you selected from %s. Its edition may differ from the original link.' % urlsplit(source).hostname})
        return book

    class NotReadingText(ArticleError):
        pass

    def from_resource(resource):
        source, data, kind = resource['url'], resource['data'], resource['kind']
        if kind in ('image', 'json'):
            raise NotReadingText('This link is an image or a data file. Use a link to an article, PDF, EPUB, or text file.')
        if kind == 'pdf':
            stage('Converting PDF')
            path = directory / 'source.pdf'
            path.write_bytes(data)
            book = pdf_converter(path, assets, options or {}, notify)
            book.update(source_type='pdf', source_name=resource.get('filename', 'Document.pdf'))
            return finish(book, source, 'pdf')
        if kind == 'epub':
            stage('Reading EPUB')
            return finish(read_epub(data, assets, source), source, 'epub')
        if kind in ('text', 'txt'):
            from charset_normalizer import from_bytes
            match = from_bytes(data).best()
            text = str(match) if match else data.decode('utf-8', errors='replace')
            if len(text.split()) < 20:
                raise ArticleError('The text file contains too little readable content.')
            body = '<html><head><title>%s</title></head><body><article>%s</article></body></html>' % (escape(Path(resource.get('filename', 'Text')).stem), ''.join('<p>%s</p>' % escape(p) for p in re.split(r'\n\s*\n', text) if p.strip()))
            return finish(extract_html(body, source), source, 'text')
        return None

    def fetch(target):
        if target in visited or len(visited) >= 10:
            raise ArticleError('No additional readable source was found.')
        visited.add(target)
        return fetch_resource(target)

    # Archive reader URLs describe an item, not the whole text shown in its viewer.
    parsed = urlsplit(url)
    archive_match = re.match(r'^/(?:details|stream)/([A-Za-z0-9_.-]+)(?:/|$)', parsed.path)
    if parsed.hostname in ('archive.org', 'www.archive.org') and archive_match:
        identifier = archive_match.group(1)
        stage('Checking Archive.org downloads')
        try:
            response = fetch_resource('https://archive.org/metadata/' + identifier,
                                      max_bytes=8 * 1024 * 1024, accept='application/json')
            item = json.loads(response['data'])
            metadata = item.get('metadata', {})
            if not isinstance(metadata, dict) or not metadata:
                raise ValueError('Missing item metadata')
        except (ArticleError, ValueError, TypeError, AttributeError):
            raise ArticleError('Could not check this Archive.org book’s downloads. Try again later; its preview was not imported as the full book.') from None
        def text_value(value):
            if isinstance(value, list):
                return ', '.join(str(part) for part in value if isinstance(part, str))
            return str(value or '')
        title = text_value(metadata.get('title')) or identifier
        author = text_value(metadata.get('creator'))
        restricted = str(metadata.get('access-restricted-item', '')).lower() == 'true'
        formats = {'EPUB': 0, 'Text PDF': 1, 'PDF': 2, 'DjVuTXT': 3}
        files = item.get('files', [])
        if not isinstance(files, list):
            files = []
        candidates = [f for f in files if isinstance(f, dict) and f.get('format') in formats
                      and isinstance(f.get('name'), str) and f['name']
                      and str(f.get('private', '')).lower() not in ('true', '1')]
        candidates.sort(key=lambda f: formats[f['format']])
        if not restricted:
            for candidate in candidates[:4]:
                target = 'https://archive.org/download/' + identifier + '/' + quote(candidate['name'], safe='')
                stage('Opening public Archive.org download')
                try:
                    response = fetch(target)
                    if response['kind'] not in ('epub', 'pdf', 'text', 'txt'):
                        continue
                    result = from_resource(response)
                    if result:
                        result['title'] = title
                        result['author'] = author or result.get('author', '')
                        return result
                except ArticleError:
                    continue
        reason = ('This Archive.org book is restricted. Its preview is not the complete book. '
                  'Borrow or read it on Archive.org if available, or choose another public copy.' if restricted else
                  'No complete public EPUB, PDF, or text download could be read from this Archive.org item. Its preview was not imported.')
        stage('Finding public reading copies')
        choices = discover_public_sources(title, author, limit=5)
        choices = [c for c in choices if c['url'] != requested and not (
            urlsplit(c['url']).hostname in ('archive.org', 'www.archive.org') and
            re.match(r'^/(?:details|stream|download)/' + re.escape(identifier) + r'(?:/|$)', urlsplit(c['url']).path))]
        if choices:
            raise SourceChoiceRequired(title, reason, requested, choices)
        raise ArticleError(reason + ' No matching public reading copy was found. You can also import a complete, unrestricted file you already have.')

    stage('Opening source')
    initial_error = ''
    try:
        resource = fetch(url)
        direct = from_resource(resource)
        if direct:
            return direct
        html, final_url = resource['data'], resource['url']
        book, meta, report = _extract(html, final_url)
    except NotReadingText:
        raise
    except ArticleError as error:
        initial_error = str(error)
        html, final_url = b'', url
        book, meta, report = None, {}, {'status': 'empty', 'reason': initial_error}

    host = (urlsplit(final_url).hostname or '').lower().removeprefix('www.')
    landing_path = urlsplit(final_url).path.lower()
    archive_landing = ((host == 'gutenberg.org' and landing_path.startswith('/ebooks/'))
                       or (host == 'standardebooks.org' and landing_path.startswith('/ebooks/') and '/text/' not in landing_path)
                       or (host == 'archive.org' and landing_path.startswith('/details/')))
    published_pdfs = [c for c in meta.get('pdf_links', []) if c['label'] == 'Published PDF']
    preferred_formats = (meta.get('epub_links', [])[:2] + meta.get('pdf_links', [])[:2]) if archive_landing else published_pdfs[:2]
    preferred_format_failed = False
    if preferred_formats and (not book or _words(book) < 2000):
        for candidate in preferred_formats:
            stage('Opening the linked document')
            try:
                direct = from_resource(fetch(candidate['url']))
                if direct:
                    return direct
            except ArticleError:
                continue
        # A bibliographic page/abstract isn't an acceptable replacement for its book.
        preferred_format_failed = True
        report = {'status': 'incomplete', 'reason': 'The linked document could not be read; its description or abstract was not imported as the full work.'}

    # A table of contents represents a whole work, not an article to summarize.
    chapters = meta.get('chapter_links', [])
    collection_failed = len(chapters) > 40
    if collection_failed:
        report = {'status': 'incomplete', 'reason': 'This collection exceeds the 40-chapter limit. Its table of contents was not imported as the complete work.'}
    if 2 <= len(chapters) <= 40 and (not book or _words(book) < 2000):
        stage('Reading %d chapters' % len(chapters))
        pieces = []
        for index, chapter in enumerate(chapters, 1):
            notify(index, len(chapters), 'Reading chapter %d of %d' % (index, len(chapters)))
            try:
                response = fetch_resource(chapter['url'], max_bytes=15 * 1024 * 1024)
                part, part_meta, part_report = _extract(response['data'], response['url'])
                if not part or part_report['status'] != 'usable' or _words(part) < 100 or part_meta.get('pagination_links'):
                    raise ArticleError('A chapter could not be read completely.')
                pieces.append((chapter, part))
            except ArticleError:
                pieces = []
                collection_failed = True
                report = {'status': 'incomplete', 'reason': 'One or more chapters could not be read. The partial work was not imported.'}
                break
        if pieces:
            combined = deepcopy(pieces[0][1])
            combined['title'] = _title(meta.get('title')) or combined['title']
            combined['author'] = meta.get('author') or combined.get('author', '')
            combined['blocks'] = []
            combined['warnings'] = []
            for chapter, part in pieces:
                combined['blocks'].append({'kind': 'heading', 'level': 1, 'text': chapter['label'], 'page': 1})
                for block in part['blocks']:
                    if block.get('kind') == 'heading':
                        value = block.get('text', '').strip()
                        if _heading_key(value) in {_heading_key(part['title']), _heading_key(combined['title']), _heading_key(chapter['label'])}:
                            continue
                        if re.fullmatch(r'(?:lecture|chapter|part)\s+[IVXLCDM0-9]+', value, re.I):
                            continue
                    combined['blocks'].append({**block, 'page': 1})
            for i, block in enumerate(combined['blocks']):
                block['id'] = 'chapter-block-%d' % i
            combined['stats'] = {'words': _words(combined), 'chapters': len(pieces), 'images': 0}
            combined['source_name'] = urlsplit(final_url).hostname
            return finish(combined, final_url, 'chapters', len(pieces))

    pagination_failed = False
    if meta.get('pagination_links') and not collection_failed and not preferred_format_failed:
        pieces = [book] if book and report['status'] == 'usable' else []
        page_meta = meta
        page_urls = {final_url, url}
        try:
            if not pieces:
                raise ArticleError('The first article page could not be read.')
            while page_meta.get('pagination_links'):
                links = page_meta['pagination_links']
                if len(links) != 1 or len(pieces) >= 10:
                    raise ArticleError('The article exceeds the supported pagination limit or has ambiguous page links.')
                target = links[0]['url']
                if target in page_urls or not same_article_page(final_url, target):
                    raise ArticleError('The article page links form a cycle or leave this article.')
                page_urls.add(target)
                stage('Reading article page %d' % (len(pieces) + 1))
                response = fetch(target)
                if response['kind'] != 'html' or not same_article_page(final_url, response['url']):
                    raise ArticleError('A later article page did not contain the expected reading copy.')
                if response['url'] != target and response['url'] in page_urls:
                    raise ArticleError('The article page redirects form a cycle.')
                page_urls.add(response['url'])
                part, page_meta, part_report = _extract(response['data'], response['url'], pagination_base=final_url)
                if not part or part_report['status'] != 'usable':
                    raise ArticleError('A later article page could not be read completely.')
                pieces.append(part)
            combined = deepcopy(pieces[0])
            combined['blocks'] = []
            combined['warnings'] = []
            for index, part in enumerate(pieces):
                combined['warnings'].extend({**warning, 'page': index + 1} for warning in part.get('warnings', []))
                for block in part['blocks']:
                    if index and block.get('kind') == 'heading' and _heading_key(block.get('text')) == _heading_key(part['title']):
                        continue
                    combined['blocks'].append({**block, 'page': index + 1, 'id': 'article-page-block-%d' % len(combined['blocks'])})
            combined['page_count'] = len(pieces)
            combined['stats'] = {**combined.get('stats', {}), 'words': _words(combined), 'pages': len(pieces),
                                 'paragraphs': sum(b.get('kind') in ('paragraph', 'list') for b in combined['blocks'])}
            return finish(combined, final_url, 'paginated_article')
        except ArticleError as error:
            pagination_failed = True
            report = {'status': 'incomplete', 'reason': str(error) + ' The partial article was not imported.'}

    if book and report['status'] == 'usable' and not collection_failed and not pagination_failed:
        return finish(book, final_url, 'html')

    # Follow formats and reader views that the source actually advertises.
    alternatives = meta.get('epub_links', [])[:2] + meta.get('pdf_links', [])[:2] + meta.get('reader_links', [])[:2]
    for candidate in alternatives:
        stage('Checking linked reading copy')
        try:
            response = fetch(candidate['url'])
            direct = from_resource(response)
            if direct:
                return direct
            candidate_book, candidate_meta, candidate_report = _extract(response['data'], response['url'])
            if candidate_book and candidate_report['status'] == 'usable' and not collection_failed and not pagination_failed and not preferred_format_failed and not candidate_meta.get('pagination_links'):
                return finish(candidate_book, response['url'], 'reader_view')
        except ArticleError:
            continue

    # Loading scripts may reveal a public reading view missing from initial HTML.
    try:
        from browser_reader import browser_available, render_page
        if browser_available():
            stage('Loading the page in the reader')
            rendered = render_page(final_url, directory, timeout=30)
            rendered_html = rendered.get('html', '')
            render_book, render_meta, render_report = _extract(rendered_html, rendered.get('url') or final_url)
            if not meta.get('title') and render_meta.get('title'):
                meta = render_meta
            limited = rendered.get('access_limited', False) or rendered.get('truncated', False) or rendered.get('render_timed_out', False)
            if meta.get('document_host'):
                visible = rendered.get('visible_document_pages', 0)
                expected = rendered.get('reported_page_count') or meta.get('document_page_count')
                # Document viewers often expose only a preview; require page evidence.
                limited = limited or not expected or visible < expected
            if render_book and render_report['status'] == 'usable' and not limited and not collection_failed and not preferred_format_failed and not pagination_failed and not render_meta.get('pagination_links'):
                return finish(render_book, rendered.get('url') or final_url, 'rendered')
    except (ImportError, OSError, ValueError, RuntimeError):
        pass

    title = _title((book or {}).get('title') or meta.get('title'))
    if not title or title == 'Web article':
        title = re.sub(r'^\d+[-_]', '', urlsplit(url).path.rstrip('/').rsplit('/', 1)[-1]).replace('-', ' ')
    reason = report.get('reason') or initial_error or 'The source exposes only a preview or description.'
    stage('Finding public reading copies')
    candidates = discover_public_sources(title, meta.get('author', ''), limit=5)
    candidates = [c for c in candidates if c['url'] not in visited and c['url'] != requested]
    if candidates:
        raise SourceChoiceRequired(title, reason, requested, candidates)
    raise ArticleError('%s No matching public reading copy was found. The original may require access in your browser.' % reason)
