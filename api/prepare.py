"""Stateless web conversion. The original EPUB path stays entirely on the phone."""
import base64
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import sys
import tempfile
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from engine import extract_book
from epub import filename, make_epub
from file_imports import import_file
from importer import import_url

LIMIT = 4_000_000
WEB_TYPES = {'.pdf', '.txt', '.md', '.markdown', '.html', '.htm', '.rtf', '.docx', '.fdx', '.fountain'}


class handler(BaseHTTPRequestHandler):
    def respond(self, status, result):
        payload = json.dumps(result, ensure_ascii=False).encode()
        if len(payload) > LIMIT:
            return self.respond(413, {'error': 'This reading copy is too large for the web version. Open it in the Mac app.'})
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'private, no-store')
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        try:
            size = int(self.headers.get('Content-Length', 0))
            if not 0 < size <= LIMIT:
                return self.respond(413, {'error': 'Choose a document under 4 MB, or use the Mac app.'})
            data = self.rfile.read(size)
            with tempfile.TemporaryDirectory() as temp:
                folder = Path(temp)
                if self.headers.get_content_type() == 'application/json':
                    url = json.loads(data)['url']
                    book = import_url(url, folder, extract_book, {'ocr': 'off'})
                else:
                    name = Path(parse_qs(urlsplit(self.path).query).get('name', [''])[0]).name
                    if Path(name).suffix.lower() not in WEB_TYPES:
                        raise ValueError('Choose a supported reading file.')
                    book = import_file(name, data, folder, extract_book, {'ocr': 'off'}, lambda *args: None)
                payload = make_epub(book, folder / 'assets')
                preview = '\n\n'.join(b['text'] for b in book['blocks'] if b.get('text'))[:8000]
                self.respond(200, {'title': book['title'], 'author': book.get('author'), 'preview': preview,
                                   'filename': filename(book['title']), 'epub': base64.b64encode(payload).decode()})
        except (ValueError, KeyError, TypeError) as error:
            self.respond(400, {'error': str(error)[:400]})
        except Exception:
            self.respond(500, {'error': 'This source could not be prepared. Try a downloaded copy or open it in the Mac app.'})
