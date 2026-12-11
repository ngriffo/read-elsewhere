"""Real local imports, Kindle fixtures, and error paths; no mail is sent."""
import io
import json
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import Mock
import zipfile

import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import file_imports as fi
import server
from epub import make_epub
from test_app import request, assert_epub_integrity, content_text

FIXTURES = Path(__file__).parent / 'fixtures'
PROSE = 'The first sentence stays at the beginning. The final sentence stays at the end.'


def import_bytes(tmp_path, name, data):
    return fi.import_file(name, data, tmp_path, Mock(side_effect=AssertionError('Unexpected PDF conversion')), {}, lambda *a: None)


def docx():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as z:
        z.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr('_rels/.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>'+PROSE+'</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>Left cell</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Right cell</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>')
        z.writestr('docProps/core.xml','<core xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Word title</dc:title><dc:creator>Word author</dc:creator></core>')
    return stream.getvalue()


@pytest.mark.parametrize('name,data', [
    ('Reading.txt',PROSE.encode()), ('Reading.TXT',PROSE.encode('utf-16')),
    ('Reading.html',('<html><head><title>HTML title</title><meta name="author" content="HTML author"></head><body><p>'+PROSE+'</p><script>privateScript()</script></body></html>').encode()),
    ('Reading.md',('# A heading\n\n'+PROSE).encode()),
    ('Reading.rtf',('{\\rtf1\\ansi '+PROSE+'}').encode()),
    ('Reading.fountain',('INT. ROOM - DAY\n\n'+PROSE).encode()),
    ('Reading.fdx',('<FinalDraft><Content><Paragraph Type="Scene Heading"><Text>INT. ROOM - DAY</Text></Paragraph><Paragraph Type="Action"><Text>'+PROSE+'</Text></Paragraph></Content></FinalDraft>').encode()),
    ('Reading.docx',docx()),
])
def test_native_files_preserve_text_and_export(tmp_path, name, data):
    book=import_bytes(tmp_path,name,data)
    assert PROSE in ' '.join(b['text'] for b in book['blocks'])
    assert book['source_name']==name and not book['source_url']
    with zipfile.ZipFile(io.BytesIO(make_epub(book,tmp_path/'assets'))) as z:
        assert_epub_integrity(z)
        assert PROSE in content_text(z)
        assert 'privateScript' not in content_text(z)
    if name.endswith('.docx'):
        assert (book['title'],book['author'])==('Word title','Word author')
        text=' '.join(b['text'] for b in book['blocks'])
        assert text.index('Left cell') < text.index('Right cell')
    if name.endswith('.html'):
        assert (book['title'],book['author'])==('HTML title','HTML author')


@pytest.mark.parametrize('suffix',['mobi','azw3','azw','prc'])
def test_real_kindle_files_preserve_author_cover_and_text(tmp_path,suffix,monkeypatch):
    monkeypatch.setattr(fi,'calibre_path',lambda:None)
    source='mobi' if suffix in ('mobi','prc') else 'azw3'
    book=import_bytes(tmp_path,'reading.'+suffix,(FIXTURES/('reading.'+source)).read_bytes())
    assert book['author']=='Example Author'
    assert book['title']=='The Small Reading Test'
    assert book.get('cover'), book
    assert PROSE in ' '.join(b['text'] for b in book['blocks'])
    with zipfile.ZipFile(io.BytesIO(make_epub(book,tmp_path/'assets'))) as z:
        assert_epub_integrity(z)
        assert PROSE in content_text(z)


@pytest.mark.parametrize('name,data,message',[
    ('bad.pdf',b'no PDF','PDF'),('bad.epub',b'no zip','EPUB'),
    ('bad.azw3',b'not mobi','MOBI/AZW3'),('bad.docx',b'not zip','Word'),
    ('bad.fdx',b'<not-final-draft/>','Final Draft'),
    ('bad.rtf',b'plain text','RTF'),('empty.txt',b'   ','no readable'),
    ('binary.txt',b'abc\x00def','binary'),('unsupported.doc',b'x','Export this document'),
])
def test_specific_file_errors(tmp_path,name,data,message):
    with pytest.raises(ValueError,match=message): import_bytes(tmp_path,name,data)


def test_html_never_reads_sibling_images(tmp_path):
    (tmp_path/'secret.png').write_bytes(b'not an image')
    book=import_bytes(tmp_path,'x.html',('<p>'+PROSE+'</p><img src="../secret.png">').encode())
    assert not any(b['kind']=='image' for b in book['blocks'])
    assert book['warnings']


def test_legacy_missing_engine_has_next_step(tmp_path,monkeypatch):
    monkeypatch.setattr(fi,'calibre_path',lambda:None)
    with pytest.raises(ValueError,match='Install Calibre in Applications'):
        import_bytes(tmp_path,'book.lit',b'example')


def test_kindle_timeout_has_next_step(tmp_path,monkeypatch):
    def timeout(*a,**kw):raise subprocess.TimeoutExpired(a[0],75)
    monkeypatch.setattr(fi.subprocess,'run',timeout)
    with pytest.raises(ValueError,match='too long'):
        import_bytes(tmp_path,'book.azw3',(FIXTURES/'reading.azw3').read_bytes())


def test_kindle_drm_has_specific_error(tmp_path,monkeypatch):
    def protected(*a,**kw):
        kw['stdout'].write(b'This ebook is protected or encrypted. Import an unprotected copy.')
        return subprocess.CompletedProcess(a[0],1)
    monkeypatch.setattr(fi.subprocess,'run',protected)
    with pytest.raises(ValueError,match='protected or encrypted'):
        import_bytes(tmp_path,'book.azw3',(FIXTURES/'reading.azw3').read_bytes())


@pytest.mark.parametrize('suffix',['txt','epub','azw3','mobi','docx','md','rtf','fdx'])
def test_upload_review_export_never_sends(tmp_path,monkeypatch,suffix):
    mail=Mock(side_effect=AssertionError('Must not send on import'))
    monkeypatch.setattr(server,'deliver',mail)
    if suffix in ('azw3','mobi'):data=(FIXTURES/('reading.'+suffix)).read_bytes()
    elif suffix=='epub':data=make_epub({'title':'Test','author':'Example','blocks':[{'id':'p','kind':'paragraph','page':1,'text':PROSE}]},tmp_path)
    elif suffix=='docx':data=docx()
    elif suffix=='rtf':data=('{\\rtf1 '+PROSE+'}').encode()
    elif suffix=='fdx':data=('<FinalDraft><Content><Paragraph><Text>'+PROSE+'</Text></Paragraph></Content></FinalDraft>').encode()
    else:data=PROSE.encode()
    app=server.App(tmp_path/'settings')
    try:
        status,body=request(app,'POST','/api/books?filename=Reading.'+suffix+'&send_on_ready=true',data,{'Content-Type':'application/octet-stream','X-ReadElsewhere':'1'})
        assert status==202,body
        job=json.loads(body)['job_id']
        deadline=time.monotonic()+30
        while app.jobs[job]['status']=='processing' and time.monotonic()<deadline:time.sleep(.02)
        assert app.jobs[job]['status']=='complete',app.jobs[job]
        assert not app.jobs[job]['auto_send_requested']
        status,body=request(app,'POST','/api/books/'+job+'/export',b'{}',{'Content-Type':'application/json','X-ReadElsewhere':'1'})
        assert status==200,body
        with zipfile.ZipFile(io.BytesIO(body)) as z: assert_epub_integrity(z)
        mail.assert_not_called()
    finally:app.close()


def test_send_original_epub_until_edited(tmp_path, monkeypatch):
    source = io.BytesIO(make_epub({'title': 'Original', 'author': 'Writer',
        'blocks': [{'id': 'p', 'kind': 'paragraph', 'page': 1, 'text': PROSE}]}, tmp_path))
    with zipfile.ZipFile(source, 'a') as archive:
        archive.writestr('publisher/extra.css', 'p { line-height: 1.3 }')
    original = source.getvalue()
    delivery = Mock(return_value={'status': 'sent'})
    monkeypatch.setattr(server, 'deliver', delivery)
    app = server.App(tmp_path / 'settings')
    try:
        job = app.job('Publisher.EPUB', file_data=original)
        deadline = time.monotonic() + 30
        while app.jobs[job]['status'] == 'processing' and time.monotonic() < deadline:
            time.sleep(.02)
        entry = app.get_book(job)
        book = entry['book']
        edits = {key: book[key] for key in ('title', 'author', 'language', 'blocks')}
        for i, changes in enumerate([{}, {'title': 'Changed'}, {'author': 'Editor'},
                                     {'language': 'fr'}, {'blocks': [dict(book['blocks'][0], text='Revised passage.')]}, {}]):
            result = app.send(entry, {**edits, **changes, 'facsimile_pages': [],
                                      'operation_id': 'delivery-attempt-%d' % i})
            assert result['ok'], result
            data, name = delivery.call_args.args[:2]
            assert (data == original) == (not changes)
            if not changes:
                assert name == 'Publisher.EPUB'
        entry['book']['cover'] = {**book['cover'], 'source': 'changed'}
        assert app.attachment(entry, edits)[0] != original
    finally:
        app.close()
