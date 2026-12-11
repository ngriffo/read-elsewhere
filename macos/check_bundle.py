"""Check the packaged engine on the machine it was built for; never send mail."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.request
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
        print('Packaged app passed: architecture, startup, OCR availability, clean settings, EPUB export.')
    finally:
        process.terminate()
        process.wait(timeout=15)
