"""Long source blocks remain reviewable and exportable, without losing text."""
import io
import sys
import threading
import time
import zipfile
from pathlib import Path
import xml.etree.ElementTree as ET
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from text_blocks import split_text,normalize_blocks
from server import App
from importer import _extract

@pytest.mark.parametrize('text', ['A sentence. Another sentence!\n\n'*9000, 'word '*40000, '字'*120001])
def test_split_preserves_every_character(text):
    parts=list(split_text(text))
    assert ''.join(parts)==text
    assert all(0<len(p)<=16000 for p in parts)


def test_ids_are_unique_and_images_are_not_split():
    book={'blocks':[{'id':'a','kind':'paragraph','text':'x '*50000}, {'id':'a-part-1','kind':'image','asset':'photo.jpg'}]}
    normalize_blocks(book)
    assert len({b['id'] for b in book['blocks']})==len(book['blocks'])
    assert book['blocks'][-1]=={'id':'a-part-1','kind':'image','asset':'photo.jpg'}


def test_legacy_large_block_exports_and_edits_without_mutation(tmp_path):
    app=App(tmp_path/'settings')
    text=' '.join('Record%d remains in the source.'%i for i in range(8000))
    entry={'book':{'title':'Report','author':'Jane Doe','page_count':1,'source_type':'article','blocks':[{'id':'old','kind':'paragraph','text':text,'page':1}]},'assets':tmp_path,'export_lock':threading.Lock()}
    try:
        changed=text+' A final correction.'
        payload,_,_=app.export(entry,{'blocks':[{'id':'old','text':changed}]})
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            content=' '.join(' '.join(ET.fromstring(archive.read(p)).itertext()) for p in archive.namelist() if '/chapter-' in p)
        assert ' '.join(changed.split()) in ' '.join(content.split())
        assert entry['book']['blocks'][0]['text']==text
    finally: app.close()


def test_pasted_large_text_is_split_before_preview(tmp_path):
    app=App(tmp_path/'settings')
    text='A quiet river passes through the valley. '*6000
    try:
        job=app.job('text',text_data={'title':'Long reading','text':text})
        deadline=time.monotonic()+20
        while app.jobs[job]['status']=='processing' and time.monotonic()<deadline: time.sleep(.01)
        assert app.jobs[job]['status']=='complete', app.jobs[job]
        blocks=app.get_book(job)['book']['blocks']
        assert max(len(b['text']) for b in blocks)<=16000
        assert ''.join(b['text'] for b in blocks)==text.strip()
    finally: app.close()


def test_government_preformatted_book_has_paragraphs_and_author():
    paragraphs=['Section %d. The survey team recorded the river levels and reviewed the observations carefully. '%i*20 for i in range(90)]
    source='<html><head><title>River Survey</title></head><body><pre>River Survey\n\nReport on Scientific Research by Jane Doe, Director\n\n'+'\n\n'.join(paragraphs)+'</pre></body></html>'
    book,_,_=_extract(source,'https://example.gov/report.htm')
    assert book['author']=='Jane Doe'
    assert len(book['blocks'])>80
    text=' '.join(b['text'] for b in book['blocks'])
    assert all(' '.join(p.split()) in text for p in paragraphs)
