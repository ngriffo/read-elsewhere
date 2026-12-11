"""Check the packaged engine on the machine it was built for; never send mail."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.parse
import io
import zipfile
import plistlib

bundle = Path(sys.argv[1]).resolve()
architecture = sys.argv[2]
info=plistlib.loads((bundle/'Contents/Info.plist').read_bytes())
assert info['SUFeedURL'].endswith('/appcast-'+architecture+'.xml')
assert info['SUAutomaticallyUpdate'] and info['SURequireSignedFeed']
assert (bundle/'Contents/Frameworks/Sparkle.framework/Sparkle').exists()
engine = bundle / 'Contents/Resources/readelsewhere-server/readelsewhere-server'
for executable in [bundle / 'Contents/MacOS/readelsewhere', engine,
                   engine.parent / '_internal/readelsewhere-ocr',
                   engine.parent / '_internal/readelsewhere-webreader']:
    archs = subprocess.check_output(['lipo', '-archs', str(executable)], text=True).split()
    assert architecture in archs, (executable, archs)
with tempfile.TemporaryDirectory() as folder:
    ready = Path(folder) / 'ready'
    process = subprocess.Popen([str(engine), '--no-browser', '--port', '0',
                                '--ready-file', str(ready), '--data-dir', folder])
    try:
        deadline = time.monotonic() + 60
        while not ready.exists():
            assert process.poll() is None, 'Bundled engine exited'
            assert time.monotonic() < deadline, 'Bundled engine did not start'
            time.sleep(.1)
        base = ready.read_text().strip()
        def request(path, data=None):
            req = urllib.request.Request(base + path, data=None if data is None else json.dumps(data).encode(),
                headers={'Content-Type': 'application/json', 'X-ReadElsewhere': '1'})
            with urllib.request.urlopen(req, timeout=30) as response:
                payload = response.read()
                return json.loads(payload) if 'json' in response.headers.get('Content-Type', '') else payload
        assert request('/api/health')['ocr_available']
        assert not request('/api/settings')['configured']
        job = request('/api/text', {'title': 'Bundle check', 'text': 'A reading copy prepared locally to check the packaged EPUB export.'})['job_id']
        deadline = time.monotonic() + 30
        while True:
            status = request('/api/jobs/' + job)
            if status['status'] == 'complete':
                break
            assert status['status'] == 'processing', status
            assert time.monotonic() < deadline
            time.sleep(.1)
        payload = request('/api/books/' + job + '/export', {})
        with zipfile.ZipFile(io.BytesIO(payload)) as epub:
            assert epub.testzip() is None
            assert epub.read('mimetype') == b'application/epub+zip'
        # Exercise the frozen parsers, including the separate Kindle worker.
        # Source-level tests cannot catch missing PyInstaller modules or data.
        fixtures = Path(__file__).resolve().parents[1] / 'tests/fixtures'
        prose = 'The first sentence stays at the beginning. The final sentence stays at the end.'
        samples = {
            'reading.epub': payload,
            'reading.txt': prose.encode(),
            'reading.html': ('<html><body><p>'+prose+'</p></body></html>').encode(),
            'reading.md': ('# Reading\n\n'+prose+'\n\n| A | B |\n|---|---|\n| One | Two |').encode(),
            'reading.rtf': ('{\\rtf1 '+prose+'}').encode(),
            'reading.fountain': ('INT. ROOM - DAY\n\n'+prose).encode(),
            'reading.fdx': ('<FinalDraft><Content><Paragraph><Text>'+prose+'</Text></Paragraph></Content></FinalDraft>').encode(),
        }
        word = io.BytesIO()
        with zipfile.ZipFile(word, 'w') as z:
            z.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
            z.writestr('_rels/.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
            z.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>'+prose+'</w:t></w:r></w:p></w:body></w:document>')
        samples['reading.docx'] = word.getvalue()
        for suffix in ('mobi', 'azw3'):
            samples['reading.'+suffix] = (fixtures/('reading.'+suffix)).read_bytes()
        for filename, data in samples.items():
            upload = urllib.request.Request(base+'/api/books?filename='+urllib.parse.quote(filename), data=data,
                headers={'Content-Type':'application/octet-stream', 'X-ReadElsewhere':'1'})
            with urllib.request.urlopen(upload, timeout=30) as response:
                job = json.load(response)['job_id']
            deadline = time.monotonic()+90
            while True:
                status = request('/api/jobs/'+job)
                if status['status']=='complete':
                    break
                assert status['status']=='processing', (filename, status)
                assert time.monotonic()<deadline, filename
                time.sleep(.1)
            exported = request('/api/books/'+job+'/export', {})
            with zipfile.ZipFile(io.BytesIO(exported)) as epub:
                assert epub.testzip() is None
                body = b' '.join(epub.read(n) for n in epub.namelist() if n.endswith('.xhtml'))
                expected = b'A reading copy prepared locally' if filename.endswith('.epub') else prose.encode()
                assert expected in body, filename
            print('Packaged import passed:', filename)
        print('Packaged app passed: architecture, startup, OCR availability, clean settings, file imports and EPUB export.')
    finally:
        process.terminate()
        process.wait(timeout=15)
