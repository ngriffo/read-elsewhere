"""EPUB integrity, edit preservation, and local API boundary tests.

No test sends email, touches Keychain, or fetches a real website.
"""
import io
import json
from pathlib import Path
import posixpath
import sys
import time
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET
import zipfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from epub import make_epub
from server import App, Handler, demo_pdf, VERSION

XHTML = {'h':'http://www.w3.org/1999/xhtml'}
OPF = {'o':'http://www.idpf.org/2007/opf','dc':'http://purl.org/dc/elements/1.1/'}


def archive(payload):
    return zipfile.ZipFile(io.BytesIO(payload))


def content_text(z):
    paths=sorted(p for p in z.namelist() if '/chapter-' in p and p.endswith('.xhtml'))
    return '\n'.join(' '.join(ET.fromstring(z.read(p)).itertext()) for p in paths)


def assert_epub_integrity(z):
    first=z.infolist()[0]
    assert first.filename=='mimetype'
    assert first.compress_type==zipfile.ZIP_STORED
    assert z.read('mimetype')==b'application/epub+zip'
    for name in z.namelist():
        if name.endswith(('.xml','.opf','.xhtml','.ncx')):
            ET.fromstring(z.read(name))
    opf=ET.fromstring(z.read('EPUB/package.opf'))
    manifest={n.attrib['id']:n for n in opf.findall('o:manifest/o:item',OPF)}
    for item in manifest.values():
        target='EPUB/'+unquote(item.attrib['href'])
        assert target in z.namelist(), target
    for item in opf.findall('o:spine/o:itemref',OPF):
        assert item.attrib['idref'] in manifest
    nav=ET.fromstring(z.read('EPUB/nav.xhtml'))
    for a in nav.findall('.//h:a',XHTML):
        uri=urlsplit(a.attrib['href'])
        target='EPUB/'+unquote(uri.path)
        assert target in z.namelist()
        if uri.fragment:
            document=ET.fromstring(z.read(target))
            assert any(n.attrib.get('id')==uri.fragment for n in document.iter())


@pytest.fixture
def app(tmp_path):
    value=App(tmp_path/'config')
    yield value
    value.close()


def imported(app, options=None):
    job_id=app.job('Reading.pdf', options or {'ocr':'off'}, demo_pdf())
    deadline=time.monotonic()+30
    while app.jobs[job_id]['status']=='processing' and time.monotonic()<deadline:
        time.sleep(.01)
    assert app.jobs[job_id]['status']=='complete', app.jobs[job_id]
    return app.get_book(job_id)


def test_epub_metadata_navigation_and_xml(tmp_path):
    book={'title':'A & B <A Book> "edition"\x00','author':'A. O\'Neil & Co.','language':'en-US',
          'source_url':'https://example.org/essay?a=1&b=2',
          'blocks':[{'id':'1','kind':'paragraph','text':'A short preface.','page':1},
                    {'id':'2','kind':'heading','level':1,'text':'First <chapter>','page':1},
                    {'id':'3','kind':'paragraph','text':'Use x < y & preserve m², café and 日本語.','page':1},
                    {'id':'4','kind':'heading','level':2,'text':'A subsection','page':2},
                    {'id':'5','kind':'heading','level':1,'text':'Second chapter','page':3},
                    {'id':'6','kind':'quote','text':'The final words remain intact.','page':3}]}
    z=archive(make_epub(book,tmp_path))
    assert_epub_integrity(z)
    opf=ET.fromstring(z.read('EPUB/package.opf'))
    assert opf.find('o:metadata/dc:title',OPF).text=='A & B <A Book> "edition"'
    assert opf.find('o:metadata/dc:source',OPF).text==book['source_url']
    assert 'm², café and 日本語' in content_text(z)
    assert 'The final words remain intact.' in content_text(z)
    title=ET.fromstring(z.read('EPUB/title.xhtml'))
    assert title.find('.//h:a',XHTML).attrib['href']==book['source_url']


def test_edit_export_preserves_text_and_original(app):
    entry=imported(app)
    original=[dict(b) for b in entry['book']['blocks']]
    edits=[dict(b) for b in original]
    para=next(b for b in edits if b['kind']=='paragraph')
    para['text']='Corrected paragraph with <markup> & symbols: m².'
    payload,name,title=app.export(entry,{'title':'Revised & readable','author':'Reader','blocks':edits})
    z=archive(payload); assert_epub_integrity(z)
    exported=content_text(z)
    assert para['text'] in exported
    for block in edits:
        if block['kind']!='image':
            assert block['text'] in exported
    assert entry['book']['blocks']==original
    assert name=='Revised  readable.epub'
    assert title=='Revised & readable'


def test_facsimile_replaces_only_selected_page(app):
    entry=imported(app)
    payload,_,_=app.export(entry,{'facsimile_pages':[2]})
    z=archive(payload);assert_epub_integrity(z)
    text=content_text(z)
    page2=[b['text'] for b in entry['book']['blocks'] if b['page']==2 and b.get('text')]
    assert all(t not in text for t in page2)
    assert any('original-page-2.png' in p for p in z.namelist())
    for block in entry['book']['blocks']:
        if block['page']!=2 and block.get('text'):
            assert block['text'] in text


def test_partial_import_cannot_reinsert_excluded_pages(app):
    entry=imported(app,{'ocr':'off','start_page':2,'end_page':2})
    assert entry['book']['selected_pages']==[2]
    with pytest.raises(ValueError,match='imported page'):
        app.export(entry,{'facsimile_pages':[1]})
    z=archive(app.export(entry,{'facsimile_pages':[2]})[0])
    assert 'EPUB/assets/original-page-2.png' in z.namelist()
    assert not any('original-page-1' in p for p in z.namelist())


def test_export_rejects_unknown_duplicate_and_invalid_blocks(app):
    entry=imported(app); first=dict(entry['book']['blocks'][0])
    with pytest.raises(ValueError): app.export(entry,{'blocks':[{'id':'not-a-real-block'}]})
    with pytest.raises(ValueError): app.export(entry,{'blocks':[first,first]})
    with pytest.raises(ValueError): app.export(entry,{'blocks':[dict(first,kind='script')]})
    with pytest.raises(ValueError): app.export(entry,{'blocks':[None]})
    with pytest.raises(ValueError): app.export(entry,{'facsimile_pages':['2']})


def test_missing_and_traversal_images_fail_explicitly(tmp_path):
    book={'title':'Images','blocks':[{'id':'1','kind':'image','asset':'missing.png','page':1}]}
    with pytest.raises(ValueError,match='missing'): make_epub(book,tmp_path)
    book['blocks'][0]['asset']='../outside.png'
    with pytest.raises(ValueError,match='Invalid image'): make_epub(book,tmp_path)


class FakeSocket:
    def __init__(self, data):
        self.input=io.BytesIO(data);self.output=io.BytesIO()
    def makefile(self, mode, *args, **kwargs):
        return self.input if 'r' in mode else self.output
    def sendall(self,data): self.output.write(data)
    def settimeout(self, seconds): pass


def request(app, method, path, payload=b'', headers=None):
    values={'Host':'127.0.0.1:8768','Content-Length':str(len(payload)),'Connection':'close'}
    values.update(headers or {})
    raw=(method+' '+path+' HTTP/1.1\r\n'+'\r\n'.join(k+': '+v for k,v in values.items())+'\r\n\r\n').encode()+payload
    sock=FakeSocket(raw)
    Handler(sock,('127.0.0.1',56789),SimpleNamespace(server_port=8768,app=app))
    raw=sock.output.getvalue();header,body=raw.split(b'\r\n\r\n',1)
    return int(header.split(b' ')[1]),body


def test_http_request_boundaries(app):
    status,_=request(app,'GET','/api/health',headers={'Host':'evil.example:8768'})
    assert status==403
    status,_=request(app,'GET','/api/health',headers={'Origin':'https://evil.example'})
    assert status==403
    status,_=request(app,'POST','/api/articles',b'{"url":"https://example.org"}',{'Content-Type':'application/json'})
    assert status==403
    status,_=request(app,'POST','/api/articles',b'[]',{'Content-Type':'application/json','X-ReadElsewhere':'1'})
    assert status==400
    status,_=request(app,'POST','/api/books',b'not a PDF',{'Content-Type':'application/pdf','X-ReadElsewhere':'1'})
    assert status==400
    status,body=request(app,'GET','/api/health')
    assert status==200
    assert json.loads(body)['version']==VERSION


def test_http_malformed_edited_blocks_return_client_error(app):
    entry=imported(app)
    status,body=request(app,'POST','/api/books/'+entry['book']['id']+'/export',b'{"blocks":[null]}',{'Content-Type':'application/json','X-ReadElsewhere':'1'})
    assert status==400,body


def test_sample_import_uses_article_and_author_without_sending(app, monkeypatch):
    import server
    calls = []
    def read(url, *args, **kwargs):
        calls.append(url)
        return {'title': 'Site title', 'author': '', 'source_type': 'article',
                'source_url': url, 'page_count': 1, 'blocks': [{'id': 'p', 'kind': 'paragraph', 'text': 'Sample prose.', 'page': 1}]}
    monkeypatch.setattr(server, 'import_url', read)
    monkeypatch.setattr(server, 'deliver', lambda *args, **kwargs: pytest.fail('Sample must not send'))
    status, data = request(app, 'POST', '/api/sample', headers={'X-ReadElsewhere': '1'})
    assert status == 202
    job_id = json.loads(data)['job_id']
    deadline = time.monotonic() + 10
    while app.jobs[job_id]['status'] == 'processing' and time.monotonic() < deadline:
        time.sleep(.01)
    assert app.jobs[job_id]['status'] == 'complete'
    assert calls == [server.SAMPLE_URL]
    book = app.get_book(job_id)['book']
    assert book['title'] == 'David Lynch Keeps His Head'
    assert book['author'] == 'David Foster Wallace'
    assert book['cover']['author'] == 'David Foster Wallace'
    assert not app.jobs[job_id]['auto_send_requested']
