"""Read Elsewhere's loopback-only server and command-line entry point."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
import subprocess
from pathlib import Path
import re
import shutil
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit
import uuid
import webbrowser

import pymupdf
from engine import extract_book, ocr_status
from epub import make_epub, filename
from importer import import_url, SourceChoiceRequired
from mail_delivery import get_preferences, save_preferences, deliver, DeliveryError, mail_accounts
from file_imports import import_file, file_kind
from text_blocks import normalize_blocks
from covers import ensure_cover, store_cover, cover_path, MAX_COVER_BYTES
from source_fetch import fetch_resource

ROOT = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
VERSION = '1.5.4'
SAMPLE_URL = 'http://www.lynchnet.com/lh/lhpremiere.html'
MAX_UPLOAD = 100 * 1024 * 1024
# MuPDF has process-global state: keep all PDF work on one dedicated worker.
PDF_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix='readelsewhere-pdf')


def pdf_call(function, *args, **kwargs):
    return PDF_WORKER.submit(function, *args, **kwargs).result()


def transfer_epub(reader, payload, title, directory, volumes=Path('/Volumes')):
    name = filename(title)
    if reader == 'books':
        try:
            path = Path(tempfile.mkdtemp(dir=directory)) / name
            path.write_bytes(payload)
            subprocess.run(['/usr/bin/open', '-b', 'com.apple.iBooks', str(path)], check=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            raise DeliveryError('Could not open Apple Books. Save the EPUB and open it in Books.') from None
        return {'status': 'opened', 'message': 'Opened in Apple Books.'}

    try:
        devices = [volume for volume in volumes.iterdir()
                   if not volume.is_symlink() and (volume / '.kobo' / 'KoboReader.sqlite').is_file()]
        if len(devices) != 1:
            raise DeliveryError('Connect one Kobo by USB, tap Connect on its screen, then try again.')
        path = devices[0] / name
        with path.open('xb') as stream:
            try:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            except OSError:
                path.unlink(missing_ok=True)
                raise
    except FileExistsError:
        raise DeliveryError('That title is already on your Kobo. Change the title to save a second copy.') from None
    except OSError:
        raise DeliveryError('Could not copy the EPUB. Check your Kobo connection and free space.') from None
    return {'status': 'copied', 'message': 'Copied to Kobo. Eject it in Finder before unplugging.'}


class App:
    def __init__(self, data_dir=None):
        self.temp = tempfile.TemporaryDirectory(prefix='readelsewhere-')
        self.root = Path(self.temp.name)
        self.config_dir = Path(data_dir or Path.home() / 'Library' / 'Application Support' / 'ReadElsewhere')
        legacy_dir = Path.home() / 'Library' / 'Application Support' / 'Leafline'
        if data_dir is None and not self.config_dir.exists() and legacy_dir.is_dir():
            shutil.copytree(legacy_dir, self.config_dir)
        self.jobs = {}
        self.books = {}
        self.lock = threading.RLock()
        self.executor = ThreadPoolExecutor(max_workers=2)
        self.closed = False

    def convert_pdf(self, path, assets, options, progress):
        def convert():
            with pymupdf.open(path) as doc:
                if len(doc) > 1500:
                    raise ValueError('Please split PDFs longer than 1,500 pages before importing.')
            book = extract_book(path, assets, options, progress)
            # A sparse opening page in a multi-page PDF is a useful cover.
            # Never reintroduce a page omitted by the user's selected range.
            if 1 in book.get('selected_pages', []) and book.get('page_count', 0) > 1:
                with pymupdf.open(path) as doc:
                    page = doc[0]
                    words = page.get_text().split()
                    if len(words) <= 100 and (words or page.get_images() or page.get_drawings()):
                        scale = min(1600 / page.rect.width, 2560 / page.rect.height)
                        pixels = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
                        book['cover'] = store_cover(pixels.tobytes('png'), assets, 'pdf')
            return book
        return pdf_call(convert)

    def job(self, source, options=None, pdf_data=None, text_data=None, send_on_ready=False, original_url=None, sample=False, file_data=None):
        with self.lock:
            active = sum(j['status'] == 'processing' for j in self.jobs.values())
            if active >= 3:
                raise ValueError('Three imports are already queued. Please wait for one to finish.')
            job_id = uuid.uuid4().hex
            directory = self.root / job_id
            directory.mkdir()
            assets = directory / 'assets'
            assets.mkdir()
            self.jobs[job_id] = {'status': 'processing', 'current': 0, 'total': 1, 'message': 'Preparing your reading copy…'}
        def progress(current, total, message):
            with self.lock:
                self.jobs[job_id].update(current=current, total=total, message=message)
        def run():
            try:
                if text_data is not None:
                    title = str(text_data.get('title', '')).strip()[:500] or 'Pasted article'
                    paragraphs = [p.strip() for p in re.split(r'\n\s*\n', text_data['text']) if p.strip()]
                    blocks = [{'id': 'text-%d' % i, 'kind': 'paragraph', 'text': p, 'page': 1} for i, p in enumerate(paragraphs)]
                    book = {'title': title, 'author': '', 'language': 'en', 'source_name': 'Pasted text', 'source_type': 'article', 'source_url': '', 'page_count': 1, 'blocks': blocks, 'warnings': [], 'stats': {'words': len(text_data['text'].split()), 'paragraphs': len(blocks), 'pages': 1, 'images': 0}}
                elif file_data is not None:
                    book = import_file(source, file_data, directory, self.convert_pdf, options or {}, progress)
                elif pdf_data is not None:
                    path = directory / 'source.pdf'
                    path.write_bytes(pdf_data)
                    book = self.convert_pdf(path, assets, options or {}, progress)
                    book['source_name'] = source
                    book['source_type'] = 'pdf'
                    if not book.get('title') or book['title'] in ('source', 'source.pdf', 'Untitled'):
                        book['title'] = Path(source).stem
                else:
                    book = import_url(source, directory, self.convert_pdf, options or {}, progress, original_url)
                normalize_blocks(book)
                if sample:
                    book.update(title='David Lynch Keeps His Head', author='David Foster Wallace')
                book['id'] = job_id
                book['cover'] = ensure_cover(book, assets)
                auto_send_requested = False
                # Every prepared source waits for the user's explicit Send action.
                entry = {'book': book, 'directory': directory, 'assets': assets, 'export_lock': threading.Lock(),
                         'auto_send_requested': auto_send_requested, 'sends': {}, 'send_active': None, 'deleted': False,
                         'default_cover': deepcopy(book['cover']), 'cover_candidates': {}, 'cover_search_generation': 0}
                if file_data is not None and Path(source).suffix.lower() == '.epub':
                    original_epub = directory / 'original.epub'
                    original_epub.write_bytes(file_data)
                    entry['original_epub'] = original_epub
                with self.lock:
                    self.books[job_id] = entry
                    self.jobs[job_id].update(status='complete', book_id=job_id, message='Ready to read', current=1, total=1,
                                             auto_send_requested=auto_send_requested)
            except SourceChoiceRequired as choice:
                with self.lock:
                    self.jobs[job_id].update(status='needs_source', title=choice.title, reason=choice.reason, requested_url=choice.requested_url, candidates=choice.candidates)
                shutil.rmtree(directory, ignore_errors=True)
            except Exception as exc:
                with self.lock:
                    self.jobs[job_id].update(status='error', error=str(exc) or 'Import failed. Please try another source.')
                shutil.rmtree(directory, ignore_errors=True)
        self.executor.submit(run)
        return job_id

    def get_book(self, book_id):
        with self.lock:
            if book_id not in self.books:
                raise KeyError('Book not found. Please import it again.')
            return self.books[book_id]

    def render(self, entry, page, scale=1.5, export=False):
        if entry['book'].get('source_type') != 'pdf':
            raise ValueError('This source is a web article, not a PDF.')
        if page < 1 or page > entry['book']['page_count']:
            raise ValueError('Page number is out of range.')
        name = ('original-page-' if export else 'preview-page-') + str(page) + '.png'
        target = entry['assets'] / name
        if not target.exists():
            def render():
                with pymupdf.open(entry['directory'] / 'source.pdf') as document:
                    source = document[page - 1]
                    # Bound both memory and output size for unusually large pages.
                    bounded = min(scale, 2200 / max(source.rect.width, source.rect.height))
                    source.get_pixmap(matrix=pymupdf.Matrix(bounded, bounded), alpha=False).save(target)
            pdf_call(render)
        return target

    def export(self, entry, edits):
        book = deepcopy(entry['book'])
        for field in ('title', 'author', 'language'):
            if field in edits:
                if not isinstance(edits[field], str) or len(edits[field]) > 1000:
                    raise ValueError('Invalid book metadata.')
                book[field] = edits[field]
        original = {b['id']: b for b in book['blocks']}
        if 'blocks' in edits:
            if not isinstance(edits['blocks'], list) or len(edits['blocks']) > len(original):
                raise ValueError('Invalid book edits.')
            blocks = []
            seen = set()
            for incoming in edits['blocks']:
                if not isinstance(incoming, dict):
                    raise ValueError('Invalid paragraph edit.')
                block_id = incoming.get('id')
                if not isinstance(block_id, str):
                    raise ValueError('Invalid paragraph identifier.')
                if block_id not in original or block_id in seen:
                    raise ValueError('An edited block is invalid. Please reload the source.')
                seen.add(block_id)
                block = deepcopy(original[block_id])
                if block['kind'] != 'image':
                    kind = incoming.get('kind', block['kind'])
                    if kind not in ('paragraph', 'heading', 'list', 'quote'):
                        raise ValueError('Invalid paragraph type.')
                    text = incoming.get('text', block.get('text', ''))
                    if not isinstance(text, str):
                        raise ValueError('The edited text is invalid. Reopen Edit text and paste plain text.')
                    block.update(kind=kind, text=text, level=max(1, min(3, int(incoming.get('level') or 1))))
                blocks.append(block)
            book['blocks'] = blocks
        normalize_blocks(book)
        pages = edits.get('facsimile_pages', [])
        if not isinstance(pages, list) or any(type(p) is not int or p < 1 or p > book['page_count'] for p in pages):
            raise ValueError('Invalid original-page selection.')
        if pages and book.get('source_type') != 'pdf':
            raise ValueError('Original-page export applies only to PDFs.')
        if book.get('selected_pages') and any(p not in book['selected_pages'] for p in pages):
            raise ValueError('Choose an imported page for original-page export.')
        with entry['export_lock']:
            payload = make_epub(book, entry['assets'], pages, lambda p: self.render(entry, p, 2, True).name)
        return payload, filename(book.get('title', 'Book')), book.get('title', 'Book')

    def attachment(self, entry, edits):
        book = entry['book']
        if 'original_epub' in entry:
            with entry['export_lock']:
                same_metadata = all(
                    field not in edits or edits[field] == (book.get(field) or default).strip()
                    for field, default in [('title', 'Untitled'), ('author', ''), ('language', 'en')]
                )
                if (same_metadata and edits.get('blocks', book['blocks']) == book['blocks']
                        and edits.get('facsimile_pages', []) == []
                        and book['cover'] == entry['default_cover']):
                    return entry['original_epub'].read_bytes(), book['source_name'], book['title']
        return self.export(entry, edits)

    def send(self, entry, request):
        """One mail handoff per operation, including retries after lost replies."""
        operation_id = request.get('operation_id')
        if not isinstance(operation_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', operation_id):
            raise ValueError('The send request is missing its identifier. Reload this reading copy before sending.')
        automatic = request.get('automatic') is True
        reader = request.get('reader', 'kindle')
        edits = {key: value for key, value in request.items() if key not in ('operation_id', 'automatic', 'reader')}
        fingerprint = json.dumps({'reader': reader, 'edits': edits, 'automatic': automatic, 'cover': entry['book'].get('cover', {}).get('asset')}, sort_keys=True, ensure_ascii=False)
        with self.lock:
            if self.closed or entry.get('deleted') or self.books.get(entry['book']['id']) is not entry:
                raise ValueError('This reading copy is no longer open. Import it again before sending.')
            sends = entry.setdefault('sends', {})
            existing = sends.get(operation_id)
            if existing:
                if existing['fingerprint'] != fingerprint:
                    raise ValueError('This send identifier belongs to different edits. Start a new send.')
                return deepcopy(existing['result'])
            if entry.get('send_active'):
                raise ValueError('A send is already in progress for this reading copy. Wait for its result before sending again.')
            record = {'fingerprint': fingerprint, 'result': {'ok': True, 'status': 'in_progress',
                      'operation_id': operation_id, 'message': 'Sending…'}}
            sends[operation_id] = record
            entry['send_active'] = operation_id

        handoff_started = False
        try:
            if automatic:
                result = {'ok': False, 'status': 'review_required', 'message': 'Review this reading copy before sending.'}
            else:
                payload, name, title = self.attachment(entry, edits)
                with self.lock:
                    if self.closed or entry.get('deleted'):
                        raise ValueError('This reading copy was closed before delivery started.')
                    handoff_started = True
                if reader != get_preferences(self.config_dir).get('reader', 'kindle'):
                    raise DeliveryError('Reader changed. Check Settings and try again.')
                if reader in ('books', 'kobo'):
                    delivery = transfer_epub(reader, payload, title, entry['directory'])
                else:
                    delivery = deliver(payload, name, title, self.config_dir)
                result = {'ok': True, **delivery}
        except DeliveryError as error:
            message = str(error)
            uncertain = handoff_started and bool(re.search(r'duplicate|could not be confirmed|did not finish', message, re.I))
            result = {'ok': False, 'status': 'uncertain' if uncertain else 'error', 'message': message}
        except Exception as error:
            result = {'ok': False, 'status': 'uncertain' if handoff_started else 'error',
                      'message': ('Delivery could not be confirmed. Check your reader and Mail Outbox before sending again.'
                                  if handoff_started else str(error) if isinstance(error, ValueError)
                                  else 'The reading copy could not be prepared for delivery. Export it and try again.')}
        result['operation_id'] = operation_id
        with self.lock:
            record['result'] = deepcopy(result)
            entry['send_active'] = None
            entry['book']['delivery'] = deepcopy(result)
        return result

    def cover_candidate(self, entry, candidate_id):
        with self.lock:
            candidate = entry.get('cover_candidates', {}).get(candidate_id)
            if not candidate or entry.get('deleted'):
                raise ValueError('This cover result has expired. Search again.')
            candidate = deepcopy(candidate)
        if not candidate.get('cover'):
            response = fetch_resource(candidate['image_url'], max_bytes=MAX_COVER_BYTES, accept='image/jpeg,image/png,image/webp,image/gif')
            if response['kind'] != 'image':
                raise ValueError('That source did not return a cover image.')
            with entry['export_lock']:
                with self.lock:
                    current = entry.get('cover_candidates', {}).get(candidate_id)
                    if entry.get('deleted') or not current or current.get('image_url') != candidate['image_url']:
                        raise ValueError('This cover result has expired. Search again.')
                cover = store_cover(response['data'], entry['assets'], 'web')
                cover.update(source_url=candidate.get('source_url', ''), source_name=candidate.get('source_name', ''))
                with self.lock:
                    current['cover'] = cover
                candidate['cover'] = cover
        return candidate['cover']

    def set_cover(self, entry, data=None, candidate_id=None, reset=False, asset=None, background=False):
        selected = self.cover_candidate(entry, candidate_id) if candidate_id else None
        with entry['export_lock']:
            with self.lock:
                if entry.get('deleted') or self.closed:
                    raise ValueError('This reading copy is no longer open.')
                if entry.get('send_active'):
                    raise ValueError('Wait for the current send before changing its cover.')
                if asset is not None:
                    if not isinstance(asset, str) or Path(asset).name != asset or not any(
                            b.get('kind') == 'image' and b.get('asset') == asset for b in entry['book'].get('blocks', [])):
                        raise ValueError('Choose an image from this reading copy.')
                    path = (entry['assets'] / asset).resolve()
                    if path.parent != entry['assets'].resolve() or not path.is_file() or path.stat().st_size > MAX_COVER_BYTES:
                        raise ValueError('This image cannot be used as a cover.')
                    selected = store_cover(path.read_bytes(), entry['assets'])
                    if background:
                        selected = ensure_cover({**entry['book'], 'cover': {
                            'source': 'generated', 'background_asset': selected['asset']}}, entry['assets'])
                if reset:
                    selected = deepcopy(entry.get('default_cover'))
                    selected = ensure_cover({**entry['book'], 'cover': selected}, entry['assets'])
                elif selected is None:
                    selected = store_cover(data, entry['assets'])
                cover_path(selected, entry['assets'])
                entry['book']['cover'] = selected
                return deepcopy(selected)

    def close(self):
        with self.lock:
            self.closed = True
        self.executor.shutdown(wait=True)
        self.temp.cleanup()


class Handler(BaseHTTPRequestHandler):
    server_version = 'ReadElsewhere/' + VERSION

    @property
    def app(self):
        return self.server.app

    def log_message(self, fmt, *args):
        # Do not write source URLs, email addresses, or credentials to access logs.
        pass

    def reply(self, status, data, content_type='application/json', headers=None):
        if content_type == 'application/json':
            data = json.dumps(data, ensure_ascii=False).encode('utf-8')
        elif isinstance(data, str):
            data = data.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def guard(self, mutation=False):
        expected = {'127.0.0.1:%d' % self.server.server_port, 'localhost:%d' % self.server.server_port}
        if self.headers.get('Host') not in expected:
            raise PermissionError('Read Elsewhere accepts local requests only.')
        origin = self.headers.get('Origin')
        if origin and origin not in {'http://' + host for host in expected}:
            raise PermissionError('This request did not come from Read Elsewhere.')
        if mutation and self.headers.get('X-ReadElsewhere') != '1':
            raise PermissionError('Please use the Read Elsewhere app to make this request.')

    def body(self, limit=12 * 1024 * 1024):
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            raise ValueError('Invalid upload size.')
        if not 0 < length <= limit:
            raise ValueError('The upload is empty or too large (maximum %d MB).' % (limit // 1024 // 1024))
        self.connection.settimeout(60)
        data = self.rfile.read(length)
        if len(data) != length:
            raise ValueError('The upload was interrupted. Please try again.')
        return data

    def json_body(self):
        if self.headers.get_content_type() != 'application/json':
            raise ValueError('Expected a JSON request.')
        result = json.loads(self.body())
        if not isinstance(result, dict):
            raise ValueError('Invalid request.')
        return result

    def handle_request(self, method):
        try:
            self.guard(method != 'GET')
            url = urlsplit(self.path)
            path = url.path
            if method == 'GET' and path == '/api/health':
                status = ocr_status()
                self.reply(200, {'version': VERSION, 'ocr_available': status.get('available', False), 'ocr_engine': status.get('engine', ''), 'ocr': status})
            elif path == '/api/settings' and method == 'GET':
                settings = get_preferences(self.app.config_dir)
                self.reply(200, settings)
            elif path == '/api/mail-accounts' and method == 'POST':
                self.reply(200, {'addresses': mail_accounts()})
            elif path == '/api/settings' and method == 'PUT':
                settings = save_preferences(self.app.config_dir, self.json_body())
                storage = settings.get('password_storage', 'session')
                self.reply(200, {'ok': True, **settings, 'message': 'Settings saved.'})
            elif path == '/api/books' and method == 'POST':
                query = parse_qs(url.query)
                source = Path(query.get('filename', ['Book.pdf'])[0]).name[:250]
                data = self.body(MAX_UPLOAD)
                kind = file_kind(source, data)
                options = {k: query.get(k, [default])[0] for k, default in [('layout', 'auto'), ('ocr', 'auto')]}
                for key in ('remove_headers', 'dehyphenate', 'include_images'):
                    options[key] = query.get(key, ['true'])[0] == 'true'
                for key in ('start_page', 'end_page'):
                    options[key] = int(query.get(key, ['0' if key == 'end_page' else '1'])[0])
                self.reply(202, {'job_id': self.app.job(source, options if kind == 'pdf' else {}, file_data=data)})
            elif path == '/api/articles' and method == 'POST':
                data = self.json_body()
                link = data.get('url', '')
                if not isinstance(link, str) or not link.strip():
                    raise ValueError('Paste an article URL first.')
                original_url = data.get('original_url')
                if original_url is not None and (not isinstance(original_url, str) or len(original_url) > 8192 or urlsplit(original_url).scheme not in ('https', 'http')):
                    raise ValueError('Invalid original source URL.')
                self.reply(202, {'job_id': self.app.job(link.strip(), send_on_ready=data.get('send_on_ready') is True, original_url=original_url)})
            elif path == '/api/text' and method == 'POST':
                data = self.json_body()
                content = data.get('text', '')
                if not isinstance(content, str) or not 20 <= len(content.strip()) <= 1000000:
                    raise ValueError('Paste between 20 characters and 1 million characters of text.')
                self.reply(202, {'job_id': self.app.job('Pasted text', text_data=data, send_on_ready=data.get('send_on_ready') is True)})
            elif path == '/api/sample' and method == 'POST':
                self.reply(202, {'job_id': self.app.job(SAMPLE_URL, sample=True)})
            elif path == '/api/demo' and method == 'GET':
                self.reply(202, {'job_id': self.app.job('The Art of Slow Reading.pdf', pdf_data=demo_pdf())})
            elif path.startswith('/api/jobs/') and method == 'GET':
                with self.app.lock:
                    job = deepcopy(self.app.jobs.get(path.split('/')[-1]))
                if job is None:
                    raise KeyError('Import not found.')
                self.reply(200, job)
            elif re.fullmatch(r'/api/books/[a-f0-9]{32}(?:/.*)?', path):
                parts = path.strip('/').split('/')
                entry = self.app.get_book(parts[2])
                action = '/'.join(parts[3:])
                if method == 'GET' and not action:
                    self.reply(200, entry['book'])
                elif method == 'DELETE' and not action:
                    with self.app.lock:
                        entry['deleted'] = True
                        self.app.books.pop(parts[2], None)
                    # Let in-flight exports finish before removing their assets.
                    with entry['export_lock']:
                        shutil.rmtree(entry['directory'], ignore_errors=True)
                    self.reply(200, {'ok': True})
                elif method == 'GET' and re.fullmatch(r'pages/[0-9]+\.png', action):
                    with entry['export_lock']:
                        image = self.app.render(entry, int(parts[-1][:-4]))
                        self.reply(200, image.read_bytes(), 'image/png')
                elif method == 'GET' and action.startswith('assets/'):
                    name = unquote(parts[-1])
                    if Path(name).name != name:
                        raise ValueError('Invalid image.')
                    allowed = {b.get('asset') for b in entry['book']['blocks'] if b.get('kind') == 'image'}
                    if name not in allowed:
                        raise KeyError('Image not found.')
                    image = entry['assets'] / name
                    self.reply(200, image.read_bytes(), mimetypes.guess_type(name)[0] or 'image/png')
                elif method == 'GET' and action == 'cover':
                    query = parse_qs(url.query, keep_blank_values=True)
                    with entry['export_lock']:
                        if entry.get('deleted'):
                            raise ValueError('This reading copy is no longer open.')
                        preview = deepcopy(entry['book'])
                        for field in ('title', 'author'):
                            if field in query:
                                preview[field] = query[field][0][:1000]
                        cover = ensure_cover(preview, entry['assets'])
                        image = cover_path(cover, entry['assets'])
                        self.reply(200, image.read_bytes(), mimetypes.guess_type(image.name)[0])
                elif method == 'GET' and action == 'cover-search':
                    from cover_search import search_covers
                    query = parse_qs(url.query)
                    text = query.get('q', [entry['book'].get('isbn') or entry['book']['title']])[0]
                    author = query.get('author', [''])[0]
                    with self.app.lock:
                        entry['cover_search_generation'] += 1
                        generation = entry['cover_search_generation']
                    candidates = search_covers(text, author)[:8]
                    with self.app.lock:
                        if entry.get('deleted') or generation != entry['cover_search_generation']:
                            raise ValueError('This cover search was replaced by a newer search.')
                        entry['cover_candidates'] = {str(c['id']): c for c in candidates}
                    self.reply(200, {'candidates': candidates})
                elif method == 'GET' and action.startswith('cover-candidates/'):
                    candidate_id = action.split('/', 1)[1]
                    cover = self.app.cover_candidate(entry, candidate_id)
                    with entry['export_lock']:
                        image = cover_path(cover, entry['assets'])
                        self.reply(200, image.read_bytes(), 'image/jpeg')
                elif method == 'POST' and action == 'cover':
                    if self.headers.get_content_type() == 'application/json':
                        selection = self.json_body()
                        if 'asset' in selection:
                            cover = self.app.set_cover(entry, asset=selection['asset'],
                                                       background=selection.get('background') is True)
                        else:
                            candidate_id = selection.get('candidate_id')
                            if not isinstance(candidate_id, str) or not candidate_id:
                                raise ValueError('Choose a cover from the search results.')
                            cover = self.app.set_cover(entry, candidate_id=candidate_id)
                    else:
                        cover = self.app.set_cover(entry, data=self.body(MAX_COVER_BYTES))
                    self.reply(200, {'cover': cover})
                elif method == 'DELETE' and action == 'cover':
                    self.reply(200, {'cover': self.app.set_cover(entry, reset=True)})
                elif method == 'POST' and action in ('export', 'send'):
                    edits = self.json_body()
                    if action == 'export':
                        data, name, title = self.app.attachment(entry, edits)
                        from urllib.parse import quote
                        self.reply(200, data, 'application/epub+zip', {'Content-Disposition': "attachment; filename=book.epub; filename*=UTF-8''" + quote(name)})
                    else:
                        self.reply(200, self.app.send(entry, edits))
                else:
                    raise KeyError('Not found.')
            elif method == 'GET' and path in ('/', '/index.html', '/style.css', '/app.js', '/static/style.css', '/static/app.js', '/static/icon.png'):
                file = ROOT / 'static' / ('index.html' if path == '/' else Path(path).name)
                self.reply(200, file.read_bytes(), mimetypes.guess_type(file.name)[0] + '; charset=utf-8')
            else:
                raise KeyError('Not found.')
        except (BrokenPipeError, ConnectionResetError):
            pass
        except PermissionError as exc:
            self.reply(403, {'error': str(exc)})
        except KeyError as exc:
            self.reply(404, {'error': str(exc).strip("'")})
        except (ValueError, TypeError) as exc:
            self.reply(400, {'error': str(exc) or 'Invalid request.'})
        except Exception:
            self.reply(500, {'error': 'Something went wrong. Please retry or import the source again.'})

    def do_GET(self): self.handle_request('GET')
    def do_POST(self): self.handle_request('POST')
    def do_PUT(self): self.handle_request('PUT')
    def do_DELETE(self): self.handle_request('DELETE')


def demo_pdf():
    return pdf_call(_demo_pdf)


def _demo_pdf():
    document = pymupdf.open()
    texts = [
        ('The art of slow reading', 'A book is an invitation to pay attention. A sentence asks very little of us: only that we give it a moment, and then another. Read slowly enough, and familiar words begin to feel new.\n\nThis little sample lets you try Read Elsewhere before importing a book of your own. The running header and page numbers belong to the paper edition. In the reading copy, they should quietly disappear.\n\nGood conversion starts with the shape of an idea. Lines of type become paragraphs again; paragraphs become a continuous reading experience. The screen can change, but the writing should stay itself.'),
        ('Make room for the page', 'The best reading tools get out of the way. A comfortable type size, a clear chapter title, and a little breathing room are often enough.\n\nTry changing a paragraph in the preview. Your edit becomes part of the exported book. If a page contains an intricate diagram, you can keep the original page instead.\n\nWhen the copy looks right, download the EPUB or send it to your Kindle using your configured email account. The next chapter is yours.'),
        ('A place for the details', 'Some pages need to retain their original shape. A mathematical proof, a poem, or a carefully drawn table may lose meaning when its lines are rearranged.\n\nRead Elsewhere lets you make that decision page by page. Review the source beside the reading copy, and preserve the original where it helps.\n\nNow close the laptop, pick up your reader, and return to the words.')]
    for number, (heading, prose) in enumerate(texts, 1):
        page = document.new_page(width=420, height=595)
        page.insert_text((42, 26), 'THE READING ROOM', fontsize=8, color=(.4,.4,.4))
        page.insert_text((42, 88), heading, fontsize=21, fontname='tiro')
        page.insert_textbox(pymupdf.Rect(42, 120, 378, 530), prose, fontsize=12, fontname='tiro', lineheight=1.45)
        page.insert_text((206, 575), str(number), fontsize=9)
    document.set_metadata({'title': 'The Art of Slow Reading', 'author': 'Read Elsewhere sample'})
    data = document.tobytes()
    document.close()
    return data


def main():
    parser = argparse.ArgumentParser(description='Read Elsewhere — PDF and articles to EPUB')
    parser.add_argument('--port', type=int, default=8768)
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--data-dir')
    parser.add_argument('--ready-file')
    args = parser.parse_args()
    app = App(args.data_dir)
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    server.daemon_threads = True
    server.app = app
    url = 'http://127.0.0.1:%d' % server.server_port
    if args.ready_file:
        Path(args.ready_file).write_text(url)
    print('Read Elsewhere is ready at ' + url, flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        app.close()


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '--unpack-kindle':
        from kindle_reader import unpack
        sys.exit(unpack(Path(sys.argv[2]), Path(sys.argv[3])))
    main()
