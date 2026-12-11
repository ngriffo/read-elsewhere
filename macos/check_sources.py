"""Real reported failures through the frozen app's prepare/review/export API.

No mail is sent. Isolated temporary settings; source failures block release.
"""
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

SOURCES=[
    ('Licklider','https://groups.csail.mit.edu/medg/people/psz/Licklider.html','Man-Computer Symbiosis','J. C. R. Licklider','symbiosis'),
    ('Government report','https://www.govinfo.gov/content/pkg/GOVPUB-PR32_400-e7966ee70a4f7b47f862431c9776f727/html/GOVPUB-PR32_400-e7966ee70a4f7b47f862431c9776f727.htm','Science, the Endless Frontier','Vannevar Bush','scientific'),
    ('Eisenhower PDF','https://www.eisenhowerlibrary.gov/sites/default/files/file/farewell_address.pdf',None,None,'military'),
    ('Scholarly authors','https://arxiv.org/html/1706.03762v7','Attention Is All You Need','Ashish Vaswani, Noam Shazeer, Niki Parmar, Jakob Uszkoreit, Llion Jones, Aidan N. Gomez, Łukasz Kaiser, Illia Polosukhin','attention'),
]


def check(bundle):
    with tempfile.TemporaryDirectory(prefix='readelsewhere-source-check-') as folder:
        ready=Path(folder)/'ready'
        engine=Path(bundle).resolve()/'Contents/Resources/readelsewhere-server/readelsewhere-server'
        process=subprocess.Popen([str(engine),'--no-browser','--port','0','--ready-file',str(ready),'--data-dir',folder])
        try:
            deadline=time.monotonic()+60
            while not ready.exists():
                assert process.poll() is None, 'Packaged server exited'
                assert time.monotonic()<deadline, 'Packaged server startup timed out'
                time.sleep(.1)
            base=ready.read_text().strip()
            def request(path,data=None,content_type='application/json',method=None):
                body=json.dumps(data).encode() if isinstance(data,dict) else data
                req=urllib.request.Request(base+path,data=body,method=method,headers={'Content-Type':content_type,'X-ReadElsewhere':'1'})
                with urllib.request.urlopen(req,timeout=120) as response:
                    raw=response.read()
                    return json.loads(raw) if 'json' in response.headers.get('Content-Type','') else raw
            for name,url,title,author,phrase in SOURCES:
                if url.endswith('.pdf'):
                    pdf=Path(folder)/'source.pdf'
                    subprocess.run(['curl','-fsSL','--retry','2','--max-time','60',url,'-o',str(pdf)],check=True)
                    job=request('/api/books?filename=farewell_address.pdf',pdf.read_bytes(),'application/pdf')['job_id']
                else: job=request('/api/articles',{'url':url})['job_id']
                deadline=time.monotonic()+180
                while True:
                    status=request('/api/jobs/'+job)
                    if status['status']=='complete': break
                    assert status['status']=='processing', (name,status)
                    assert time.monotonic()<deadline, name+' timed out'
                    time.sleep(.2)
                book=request('/api/books/'+job)
                if title: assert book['title']==title,(name,book['title'])
                if author: assert book['author']==author,(name,book['author'])
                assert max(len(b.get('text','')) for b in book['blocks'])<=16000,name
                payload=request('/api/books/'+job+'/export',{'blocks':book['blocks']})
                with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                    assert archive.testzip() is None
                    texts=[' '.join(ET.fromstring(archive.read(n)).itertext()) for n in archive.namelist() if '/chapter-' in n]
                assert phrase in ' '.join(texts).lower(),name+' missing expected text'
                request('/api/books/'+job,method='DELETE')
                print('PASS:',name,'prepared and exported from the packaged app',flush=True)
        finally:
            process.terminate()
            process.wait(timeout=15)

if __name__=='__main__': check(sys.argv[1])
