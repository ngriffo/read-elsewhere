"""Local reading files, without following links or reading sibling files."""
from pathlib import Path
from html import escape
import io
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile

from articles import ArticleError
from importer import read_epub

KINDLE = {'.azw', '.azw3', '.azw4', '.mobi', '.prc'}
NATIVE = {'.pdf', '.epub', '.txt', '.html', '.htm', '.docx', '.md', '.markdown', '.rtf', '.fdx', '.fountain'} | KINDLE
LEGACY = {'.pdb', '.lit', '.lrf', '.fb2', '.fbz',
          '.odt', '.htmlz', '.txtz', '.pml', '.pmlz', '.rb', '.snb', '.tcr', '.chm', '.djvu',
          '.cbz', '.cbr', '.cb7', '.cbc', '.kepub'}
EXTENSIONS = NATIVE | LEGACY
SUPPORTED = 'PDF, EPUB, Word (.docx), text, HTML, Markdown, RTF, Final Draft (.fdx), Fountain, or a supported ebook'


def calibre_path():
    candidates = [Path('/Applications/calibre.app/Contents/MacOS/ebook-convert'),
                  Path.home() / 'Applications/calibre.app/Contents/MacOS/ebook-convert']
    command = shutil.which('ebook-convert')
    if command:
        candidates.append(Path(command))
    return next((str(p) for p in candidates if p.is_file() and os.access(p, os.X_OK)), None)


def bounded_archive(data):
    archive = zipfile.ZipFile(io.BytesIO(data))
    if len(archive.infolist()) > 10000 or sum(i.file_size for i in archive.infolist()) > 200 * 1024 * 1024:
        archive.close()
        raise ValueError('This document is too large when unpacked. Split it into smaller files.')
    return archive


def html_book(markup, assets, title, author='', images=None):
    """Reuse the EPUB reader to retain every local document paragraph in order."""
    from lxml import html, etree
    try:
        document = html.document_fromstring(markup, parser=html.HTMLParser(remove_comments=True, remove_pis=True, no_network=True))
    except (etree.ParserError, ValueError):
        raise ValueError('This document contains no readable text.') from None
    # Old Mobipocket HTML uses undeclared mbp:pagebreak and similar prefixes.
    # HTML accepts them, but the EPUB reader correctly requires well-formed XML.
    for node in document.iter():
        if isinstance(node.tag, str) and ':' in node.tag and not node.tag.startswith('{'):
            node.tag = node.tag.split(':')[-1]
        for key in list(node.attrib):
            if ':' in key and not key.startswith('{') and not key.startswith('xmlns:'):
                node.set(key.replace(':', '-'), node.attrib.pop(key))
    titles = document.xpath('//title/text()')
    authors = document.xpath('//meta[translate(@name,"AUTHOR","author")="author"]/@content')
    title = titles[0] if titles else title
    author = authors[0] if authors else author
    content = etree.tostring(document, encoding='utf-8', method='xml')
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as archive:
        archive.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="package.opf"/></rootfiles></container>')
        archive.writestr('package.opf', '<package xmlns:dc="http://purl.org/dc/elements/1.1/"><metadata><dc:title>%s</dc:title><dc:creator>%s</dc:creator></metadata><manifest><item id="body" href="body.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="body"/></spine></package>' % (escape(title), escape(author)))
        archive.writestr('body.xhtml', content)
        for name, data in (images or {}).items():
            archive.writestr(name, data)
    return read_epub(stream.getvalue(), assets, '')


def kindle_book(name, data, directory, assets, pdf_converter, options, progress):
    # KindleUnpack identifies Palm containers by their bytes, not the suffix.
    if len(data) < 78 or data[60:68] not in (b'BOOKMOBI', b'TEXtREAd'):
        raise ValueError('This is not a supported MOBI/AZW3 file. It may use a newer Kindle format; try an EPUB or unprotected MOBI/AZW3 copy.')
    source = directory / 'kindle.mobi'
    output = directory / 'kindle-unpacked'
    source.write_bytes(data)
    if getattr(sys, 'frozen', False):
        command = [sys.executable, '--unpack-kindle', str(source), str(output)]
    else:
        command = [sys.executable, str(Path(__file__).with_name('kindle_reader.py')), str(source), str(output)]
    with (directory / 'kindle.log').open('w+b') as log:
        try:
            result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=75)
        except subprocess.TimeoutExpired:
            raise ValueError('This Kindle file took too long to read. Try a fresh EPUB copy.') from None
        log.seek(0)
        message = log.read(16384).decode('utf-8', 'replace')
    if result.returncode:
        if 'protected or encrypted' in message:
            raise ValueError('This ebook is protected or encrypted. Import an unprotected copy.')
        raise ValueError('This Kindle file could not be read. Try downloading a fresh MOBI, AZW3, or EPUB copy.')
    epub = output / 'mobi8/kindle.epub'
    html = output / 'mobi7/book.html'
    pdf = output / 'kindle.001.pdf'
    if epub.is_file():
        return read_epub(epub.read_bytes(), assets, '')
    if pdf.is_file():
        target = directory / 'source.pdf'
        shutil.copyfile(pdf, target)
        book = pdf_converter(target, assets, options, progress)
        book['source_type'] = 'pdf'
        return book
    if html.is_file():
        title, author = Path(name).stem, ''
        opf = output / 'mobi7/content.opf'
        if opf.is_file():
            metadata = ET.fromstring(opf.read_bytes())
            for node in metadata.iter():
                tag = node.tag.rsplit('}', 1)[-1].lower()
                if tag == 'title' and node.text:
                    title = node.text
                if tag == 'creator' and node.text:
                    author = node.text
        images = {}
        for path in (output / 'mobi7').rglob('*'):
            if path.is_file() and path.suffix.lower() in ('.png', '.jpg', '.jpeg', '.gif'):
                images[path.relative_to(html.parent).as_posix()] = path.read_bytes()
        book = html_book(html.read_bytes(), assets, title, author, images)
        # Old MOBI stores its cover in OPF metadata rather than the HTML body.
        if opf.is_file():
            from covers import store_cover
            cover_id = next((n.get('content') for n in metadata.iter() if n.get('name') == 'cover'), None)
            href = next((n.get('href') for n in metadata.iter() if cover_id and n.get('id') == cover_id), None)
            if href and href in images:
                book['cover'] = store_cover(images[href], assets, 'embedded')
        return book
    raise ValueError('No readable content was found in this Kindle file.')


def legacy_book(name, data, directory, assets):
    executable = calibre_path()
    if not executable:
        raise ValueError('This %s file needs Calibre’s free conversion engine. Install Calibre in Applications, then drop the file here again. You do not need to open Calibre.' % Path(name).suffix.upper().lstrip('.'))
    source = directory / ('input' + Path(name).suffix.lower())
    target = directory / 'converted.epub'
    source.write_bytes(data)
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen', CALIBRE_CONFIG_DIRECTORY=str(directory / 'calibre-config'))
    for key in list(env):
        if key.startswith(('PYTHON', '_PYI', '_MEIPASS')):
            env.pop(key, None)
    with (directory / 'conversion.log').open('w+b') as log:
        try:
            result = subprocess.run([executable, str(source), str(target)], cwd=directory,
                                    env=env, stdout=log, stderr=subprocess.STDOUT, timeout=120)
        except subprocess.TimeoutExpired:
            raise ValueError('This ebook took too long to convert. Try exporting it as EPUB from Calibre.') from None
        log.seek(0)
        message = log.read(1024 * 1024).decode('utf-8', 'replace')
    if result.returncode or not target.is_file():
        if re.search(r'\bDRM\b|encrypted|locked', message, re.I):
            raise ValueError('This ebook is protected or encrypted. Import an unprotected copy.')
        raise ValueError('This ebook could not be converted. It may be damaged or use an unsupported variant. Try opening it in Calibre and exporting an EPUB.')
    if target.stat().st_size > 100 * 1024 * 1024:
        raise ValueError('The converted ebook exceeds 100 MB. Split it into smaller books.')
    return read_epub(target.read_bytes(), assets, '')


def file_kind(name, data):
    suffix = Path(name).suffix.lower()
    if suffix not in EXTENSIONS:
        if suffix in ('.doc', '.pages', '.scriv', '.scrivx', '.fadein', '.celtx'):
            raise ValueError('Export this document from its original app as DOCX, FDX, Fountain, PDF, or text, then import that file.')
        raise ValueError('Choose a %s file.' % SUPPORTED)
    if suffix == '.pdf' and b'%PDF-' not in data[:1024]:
        raise ValueError('That file does not appear to be a PDF.')
    return suffix[1:]


def decode_text(data):
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        text = data.decode('utf-16')
    else:
        try:
            text = data.decode('utf-8-sig')
        except UnicodeDecodeError:
            from charset_normalizer import from_bytes
            match = from_bytes(data).best()
            if match is None:
                raise ValueError('Could not read this text encoding. Save the file as UTF-8 and try again.')
            text = str(match)
    if any(ord(c) < 32 and c not in '\n\r\t\f' for c in text):
        raise ValueError('This looks like a binary file, not a text document.')
    if not text.strip():
        raise ValueError('This file contains no readable text.')
    return text


def import_file(name, data, directory, pdf_converter, options, progress):
    kind = file_kind(name, data)
    directory = Path(directory)
    assets = directory / 'assets'
    assets.mkdir(parents=True, exist_ok=True)
    progress(0, 1, 'Reading %s…' % kind.upper())
    if kind == 'pdf':
        path = directory / 'source.pdf'
        path.write_bytes(data)
        book = pdf_converter(path, assets, options, progress)
    elif kind == 'epub':
        try:
            book = read_epub(data, assets, '')
        except (zipfile.BadZipFile, KeyError, EOFError, RuntimeError) as exc:
            raise ArticleError('This EPUB could not be opened. Try downloading a fresh, unprotected copy.') from exc
    elif '.' + kind in KINDLE:
        book = kindle_book(name, data, directory, assets, pdf_converter, options, progress)
    elif '.' + kind in LEGACY:
        book = legacy_book(name, data, directory, assets)
    elif kind == 'docx':
        import mammoth
        try:
            with bounded_archive(data) as archive:
                author, title = '', Path(name).stem
                if 'docProps/core.xml' in archive.namelist():
                    metadata = ET.fromstring(archive.read('docProps/core.xml'))
                    author = metadata.findtext('{http://purl.org/dc/elements/1.1/}creator', '')
                    title = metadata.findtext('{http://purl.org/dc/elements/1.1/}title', '') or title
            images = {}
            def convert_image(image):
                suffix = {'image/png': '.png', 'image/jpeg': '.jpg', 'image/gif': '.gif'}.get(image.content_type, '.bin')
                key = 'image-%d%s' % (len(images), suffix)
                with image.open() as stream:
                    images[key] = stream.read()
                return {'src': key}
            result = mammoth.convert_to_html(io.BytesIO(data), external_file_access=False,
                include_embedded_style_map=False, convert_image=mammoth.images.img_element(convert_image))
            book = html_book(result.value, assets, title, author, images)
            if result.messages:
                book['warnings'].append({'page': 1, 'code': 'word_layout', 'message': 'Some Word formatting could not be preserved. Check the preview against the original.'})
        except (zipfile.BadZipFile, KeyError, ET.ParseError) as exc:
            raise ValueError('This Word file could not be opened. Save a fresh .docx copy and try again.') from exc
    elif kind == 'fdx':
        try:
            root = ET.fromstring(data)
        except ET.ParseError:
            raise ValueError('This is not a readable Final Draft XML (.fdx) file.') from None
        if root.tag != 'FinalDraft':
            raise ValueError('This is not a Final Draft screenplay.')
        content = root.find('Content')
        if content is None:
            raise ValueError('No screenplay content was found in this Final Draft file.')
        parts = []
        for para in content.iter('Paragraph'):
            text = ''.join(''.join(t.itertext()) for t in para.iter('Text'))
            if text.strip():
                tag = 'h2' if para.get('Type') == 'Scene Heading' else 'p'
                parts.append('<%s>%s</%s>' % (tag, escape(text), tag))
        book = html_book(''.join(parts), assets, Path(name).stem)
        book['warnings'].append({'page': 1, 'code': 'screenplay_layout', 'message': 'Screenplay text is reflowed for reading; original pagination and dialogue placement are not preserved.'})
    else:
        text = decode_text(data)
        if kind in ('md', 'markdown'):
            import markdown
            book = html_book(markdown.markdown(text, extensions=['tables', 'fenced_code']), assets, Path(name).stem)
        elif kind in ('html', 'htm'):
            book = html_book(text, assets, Path(name).stem)
        else:
            if kind == 'rtf':
                if not text.lstrip().startswith('{\\rtf'):
                    raise ValueError('This does not appear to be an RTF document.')
                from striprtf.striprtf import rtf_to_text
                text = rtf_to_text(text)
            if not text.strip():
                raise ValueError('This file contains no readable text.')
            blocks = [{'id': 'text-%d' % i, 'kind': 'paragraph', 'text': part.strip(), 'page': 1}
                      for i, part in enumerate(re.split(r'\n\s*\n', text)) if part.strip()]
            book = {'title': Path(name).stem, 'author': '', 'language': 'en',
                    'page_count': 1, 'blocks': blocks, 'warnings': []}
            if kind == 'fountain':
                book['warnings'].append({'page': 1, 'code': 'screenplay_layout', 'message': 'Fountain text is reflowed for reading; screenplay markup is retained.'})
        book['source_type'] = 'html' if kind in ('html', 'htm') else 'text'
    if not book.get('title') or book['title'] in ('source', 'source.pdf', 'Untitled', 'Pasted article', 'Web article'):
        book['title'] = Path(name).stem
    book.update(source_name=name, source_url='')
    if kind == 'pdf':
        book['source_type'] = 'pdf'
    book['import_info'] = {'method': 'local_' + kind, 'source_url': '', 'steps': []}
    book['stats'] = {**book.get('stats', {}),
        'words': sum(len(b.get('text', '').split()) for b in book['blocks']),
        'paragraphs': sum(b.get('kind') == 'paragraph' for b in book['blocks']),
        'images': sum(b.get('kind') == 'image' for b in book['blocks'])}
    return book
