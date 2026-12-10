"""Small, standards-based EPUB 3 writer. No external service required."""
from datetime import datetime, timezone
from pathlib import Path
from copy import deepcopy
from html import escape
import io
import mimetypes
import re
import uuid
import zipfile

from covers import ensure_cover


def clean(value):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", str(value or ""))


def x(value):
    return escape(clean(value), quote=True)


def filename(title):
    return (re.sub(r'[^\w .-]', '', clean(title)).strip(' .')[:120] or 'Book') + '.epub'


def make_epub(book, asset_dir, facsimile_pages=None, render_page=None):
    """Return EPUB bytes; render_page(page) returns a local asset basename."""
    asset_dir = Path(asset_dir).resolve()
    title = clean(book.get('title')) or 'Untitled'
    author = clean(book.get('author'))
    language = clean(book.get('language')) or 'en'
    if not re.fullmatch(r'[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*', language):
        language = 'en'
    blocks = deepcopy(book.get('blocks', []))
    facsimile = set(facsimile_pages or [])
    if facsimile:
        if not render_page:
            raise ValueError('Original-page export is only available for PDFs.')
        kept = []
        pages = sorted(set(b.get('page', 1) for b in blocks) | facsimile)
        for page in pages:
            if page in facsimile:
                kept.append({'kind': 'image', 'asset': render_page(page), 'alt': 'Original page %s' % page, 'page': page})
            else:
                kept.extend(b for b in blocks if b.get('page', 1) == page)
        blocks = kept
    if not blocks:
        raise ValueError('This book has no content to export.')
    cover = ensure_cover(book, asset_dir)
    cover_name = str(cover.get('asset', ''))
    cover_path = (asset_dir / cover_name).resolve()
    cover_media = mimetypes.guess_type(cover_name)[0]
    if (not cover_name or Path(cover_name).name != cover_name or cover_path.parent != asset_dir
            or not cover_path.is_file() or cover_media not in ('image/png', 'image/jpeg', 'image/gif')):
        raise ValueError('The cover image could not be prepared. Choose another cover and try again.')
    # Join only very likely prose continuations across a physical page break.
    merged = []
    for block in blocks:
        previous = merged[-1] if merged else None
        text = clean(block.get('text'))
        if (previous and previous.get('kind') == block.get('kind') == 'paragraph'
            and block.get('page') == previous.get('end_page', previous.get('page', 0)) + 1
            and re.search(r'[a-z,;]$', previous.get('text', ''))
            and re.match(r'^[a-z]', text)):
            previous['text'] = previous['text'].rstrip() + ' ' + text
            previous['end_page'] = block['page']
        else:
            merged.append(block)
    assets = {cover_name: (cover_path, cover_media)}
    sections = []
    body = []
    toc = []
    heading_count = 0
    section_no = 1
    cover_only = False
    for block in merged:
        kind = block.get('kind', 'paragraph')
        text = clean(block.get('text'))
        if kind == 'heading':
            level = max(1, min(3, int(block.get('level') or 1)))
            if level == 1 and body:
                sections.append('\n'.join(body))
                body = []
                section_no += 1
            heading_count += 1
            anchor = 'heading-%d' % heading_count
            body.append('<h%d id="%s">%s</h%d>' % (level, anchor, x(text), level))
            toc.append(('chapter-%d.xhtml#%s' % (section_no, anchor), text))
        elif kind == 'image':
            name = str(block.get('asset', ''))
            if block.get('role') == 'cover' and name == cover_name:
                cover_only = True
                continue
            if Path(name).name != name or not name:
                raise ValueError('Invalid image reference.')
            path = (asset_dir / name).resolve()
            if path.parent != asset_dir or not path.is_file():
                raise ValueError('An image is missing. Please import the source again.')
            media = mimetypes.guess_type(name)[0]
            if media not in ('image/png', 'image/jpeg', 'image/gif', 'image/svg+xml'):
                raise ValueError('Unsupported image format.')
            assets[name] = (path, media)
            body.append('<figure><img src="assets/%s" alt="%s"/></figure>' % (x(name), x(block.get('alt', 'Illustration'))))
        elif text.strip():
            if kind == 'list':
                body.append('<ul><li>%s</li></ul>' % x(re.sub(r'^\s*[•●▪]\s*', '', text)))
            elif kind == 'quote':
                body.append('<blockquote><p>%s</p></blockquote>' % x(text))
            else:
                body.append('<p>%s</p>' % x(text).replace('\n', '<br/>'))
    if body:
        sections.append('\n'.join(body))
    if not sections and not cover_only:
        raise ValueError('This book has no readable content.')
    if not toc:
        toc = [('chapter-1.xhtml', title)] if sections else [('cover.xhtml', 'Cover')]
    identifier = 'urn:uuid:' + str(uuid.uuid4())
    modified = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    source = book.get('source_url', '')
    source_xml = '<dc:source>%s</dc:source>' % x(source) if source else ''
    isbn = re.sub(r'[\s-]', '', str(book.get('isbn', ''))).upper()
    if re.fullmatch(r'(?:[0-9]{9}[0-9X]|[0-9]{13})', isbn):
        source_xml += '<dc:identifier id="isbn">urn:isbn:%s</dc:identifier>' % isbn
    manifest = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
                '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
                '<item id="style" href="style.css" media-type="text/css"/>',
                '<item id="cover-page" href="cover.xhtml" media-type="application/xhtml+xml"/>',
                '<item id="title" href="title.xhtml" media-type="application/xhtml+xml"/>']
    spine = ['<itemref idref="cover-page"/>', '<itemref idref="title"/>']
    for index in range(1, len(sections) + 1):
        manifest.append('<item id="c%d" href="chapter-%d.xhtml" media-type="application/xhtml+xml"/>' % (index, index))
        spine.append('<itemref idref="c%d"/>' % index)
    for index, (name, (_, media)) in enumerate(assets.items()):
        asset_id = 'cover-image' if name == cover_name else 'a%d' % index
        properties = ' properties="cover-image"' if name == cover_name else ''
        manifest.append('<item id="%s" href="assets/%s" media-type="%s"%s/>' % (asset_id, x(name), media, properties))
    opf = '''<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="book-id">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="book-id">%s</dc:identifier><dc:title>%s</dc:title><dc:creator>%s</dc:creator><dc:language>%s</dc:language>%s<meta property="dcterms:modified">%s</meta><meta name="cover" content="cover-image"/></metadata><manifest>%s</manifest><spine toc="ncx">%s</spine></package>''' % (identifier, x(title), x(author or 'Unknown'), x(language), source_xml, modified, ''.join(manifest), ''.join(spine))
    def document(content, name=title):
        return '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE html>\n<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" lang="%s" xml:lang="%s"><head><title>%s</title><link rel="stylesheet" type="text/css" href="style.css"/></head><body>%s</body></html>' % (x(language), x(language), x(name), content)
    nav = document('<nav epub:type="toc" id="toc"><h1>Contents</h1><ol>' + ''.join('<li><a href="%s">%s</a></li>' % (x(href), x(label)) for href, label in toc) + '</ol></nav>', 'Contents')
    ncx = '<?xml version="1.0" encoding="UTF-8"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><head><meta name="dtb:uid" content="%s"/></head><docTitle><text>%s</text></docTitle><navMap>%s</navMap></ncx>' % (identifier, x(title), ''.join('<navPoint id="n%d" playOrder="%d"><navLabel><text>%s</text></navLabel><content src="%s"/></navPoint>' % (i,i,x(label),x(href)) for i,(href,label) in enumerate(toc, 1)))
    title_content = '<section epub:type="titlepage"><h1>%s</h1>%s' % (x(title), '<p class="author">%s</p>' % x(author) if author else '')
    if source:
        title_content += '<p class="source">Source: <a href="%s">%s</a></p>' % (x(source), x(source))
    title_content += '</section>'
    result = io.BytesIO()
    with zipfile.ZipFile(result, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('mimetype', 'application/epub+zip', compress_type=zipfile.ZIP_STORED)
        archive.writestr('META-INF/container.xml', '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="EPUB/package.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        archive.writestr('EPUB/package.opf', opf)
        archive.writestr('EPUB/nav.xhtml', nav)
        archive.writestr('EPUB/toc.ncx', ncx)
        archive.writestr('EPUB/cover.xhtml', document('<section epub:type="cover" class="cover"><img src="assets/%s" alt="%s"/></section>' % (x(cover_name), x('Cover of ' + title)), 'Cover'))
        archive.writestr('EPUB/title.xhtml', document(title_content))
        archive.writestr('EPUB/style.css', 'body{font-family:serif;line-height:1.5;margin:5%;}p{margin:0 0 .8em;text-align:left;}h1,h2,h3{line-height:1.2;page-break-after:avoid;}h1{margin-top:1.5em;}img{max-width:100%;max-height:95vh;height:auto;}figure{margin:1em 0;text-align:center;page-break-inside:avoid;}li{margin-bottom:.4em;}blockquote{margin:1em 1.2em;}a{overflow-wrap:break-word;}.author{font-size:1.2em;}.source{font-size:.85em;overflow-wrap:anywhere;}.cover{margin:0;text-align:center;page-break-after:always;}.cover img{display:block;margin:0 auto;}')
        for index, content in enumerate(sections, 1):
            archive.writestr('EPUB/chapter-%d.xhtml' % index, document(content))
        for name, (path, _) in assets.items():
            archive.write(path, 'EPUB/assets/' + name)
    return result.getvalue()
