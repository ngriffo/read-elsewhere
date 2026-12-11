import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import pymupdf as fitz
from engine import extract_book


def make_text_page(doc, number):
    page = doc.new_page(width=600, height=800)
    page.insert_text((70, 38), 'THE LONG VOYAGE', fontsize=9)
    page.insert_text((285, 775), str(number), fontsize=9)
    page.insert_text((70, 100), 'Chapter %d' % number, fontsize=20)
    page.insert_text((70, 150), 'A reader opened the book and began an extraor-', fontsize=12)
    page.insert_text((70, 166), 'dinary journey across a distant and unfamiliar sea.', fontsize=12)
    page.insert_text((70, 200), 'This is a separate paragraph with a clear ending.', fontsize=12)
    return page


def test_prose_headers_and_hyphens(tmp_path):
    doc = fitz.open()
    for number in range(1, 4):
        make_text_page(doc, number)
    path = tmp_path / 'book.pdf'
    doc.save(path)
    book = extract_book(path, tmp_path/'assets', {'ocr':'off'})
    text = '\n'.join(b['text'] for b in book['blocks'])
    assert 'THE LONG VOYAGE' not in text
    assert 'extraordinary' in text
    assert book['stats']['headers_removed'] == 6
    assert book['stats']['hyphens_repaired'] == 3
    assert len([b for b in book['blocks'] if b['kind']=='heading']) == 3
    assert all('page' in b and 'id' in b for b in book['blocks'])


def test_columns(tmp_path):
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((70, 80), 'An introduction across both columns', fontsize=20)
    for i in range(5):
        page.insert_text((40, 150+i*18), 'LEFT %d text stays in its column' % i, fontsize=11)
        page.insert_text((330, 150+i*18), 'RIGHT %d text stays in its column' % i, fontsize=11)
    path = tmp_path/'columns.pdf'
    doc.save(path)
    book = extract_book(path, tmp_path/'assets', {'ocr':'off'})
    text = '\n'.join(b['text'] for b in book['blocks'])
    assert text.index('LEFT 4') < text.index('RIGHT 0')
    assert book['stats']['two_column_pages'] == 1


def test_table_is_preserved_once(tmp_path):
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((60, 80), 'The measured results', fontsize=20)
    for x in [60, 250, 440]:
        page.draw_line((x, 150), (x, 270))
    for y in [150, 190, 230, 270]:
        page.draw_line((60, y), (440, y))
    for row in range(3):
        page.insert_text((70, 175+40*row), 'Result %d' % row, fontsize=12)
        page.insert_text((270, 175+40*row), str(100+row), fontsize=12)
    page.insert_text((60, 330), 'Text after the table is preserved as text.', fontsize=12)
    path = tmp_path/'table.pdf'; doc.save(path)
    book = extract_book(path, tmp_path/'assets', {'ocr':'off'})
    assert len([b for b in book['blocks'] if b.get('media_type')=='table']) == 1
    text = '\n'.join(b['text'] for b in book['blocks'])
    assert 'Result 0' not in text
    assert 'Text after the table' in text
    assert all((tmp_path/'assets'/b['asset']).exists() for b in book['blocks'] if b['kind']=='image')


def test_scan_off_uses_image(tmp_path):
    source = fitz.open(); page=source.new_page(width=600,height=800)
    page.insert_text((60,100),'This scan should be preserved without OCR.',fontsize=20)
    scan=fitz.open(); page=scan.new_page(width=600,height=800)
    page.insert_image(page.rect,stream=source[0].get_pixmap(matrix=fitz.Matrix(2,2)).tobytes('png'))
    path=tmp_path/'scan.pdf'; scan.save(path)
    book=extract_book(path,tmp_path/'assets',{'ocr':'off'})
    assert book['stats']['image_fallback_pages']==1
    assert book['blocks'][0]['kind']=='image'


def test_invalid_and_password(tmp_path):
    import pytest
    path=tmp_path/'bad.pdf'; path.write_bytes(b'bad pdf')
    with pytest.raises(ValueError): extract_book(path,tmp_path/'assets')
    doc=fitz.open(); doc.new_page(); path=tmp_path/'locked.pdf'
    doc.save(path,encryption=fitz.PDF_ENCRYPT_AES_256,owner_pw='secret',user_pw='secret')
    with pytest.raises(ValueError,match='password'): extract_book(path,tmp_path/'assets')


def test_native_ocr(tmp_path):
    if sys.platform != 'darwin': return
    source = fitz.open(); page=source.new_page(width=600,height=800)
    page.insert_text((60,100),'An island beyond the horizon',fontsize=20)
    page.insert_text((60,150),'The quiet morning brought a new journey.',fontsize=14)
    page.insert_text((60,176),'We read every page before the sun went down.',fontsize=14)
    scan=fitz.open(); page=scan.new_page(width=600,height=800)
    page.insert_image(page.rect,stream=source[0].get_pixmap(matrix=fitz.Matrix(2,2)).tobytes('png'))
    path=tmp_path/'scan.pdf'; scan.save(path)
    book=extract_book(path,tmp_path/'assets',{'ocr':'auto'})
    text=' '.join(b['text'] for b in book['blocks'])
    assert book['stats']['ocr_pages']==1, book['warnings']
    assert 'quiet morning' in text, (text,book['warnings'])


def test_chapter_titles_in_margin_are_not_headers(tmp_path):
    doc = fitz.open()
    for chapter in range(1, 4):
        page=doc.new_page(width=600,height=800)
        page.insert_text((60,45),'Chapter %d' % chapter,fontsize=13)
        page.insert_text((60,120),'The surface has an area of 20 m².',fontsize=12)
        page.insert_text((60,145),'More ordinary prose establishes the body size for this page.',fontsize=12)
    path=tmp_path/'chapters.pdf';doc.save(path)
    book=extract_book(path,tmp_path/'assets',{'ocr':'off'})
    text=' '.join(b['text'] for b in book['blocks'])
    assert all('Chapter %d' % c in text for c in range(1,4))
    assert '20 m²' in text


def test_selected_page_range_is_reported(tmp_path):
    doc=fitz.open()
    for i in range(1,5): make_text_page(doc,i)
    path=tmp_path/'range.pdf';doc.save(path)
    book=extract_book(path,tmp_path/'assets',{'ocr':'off','start_page':2,'end_page':3})
    assert book['selected_pages']==[2,3]
    assert book['page_count']==4
    assert set(b['page'] for b in book['blocks'])=={2,3}


def test_ocr_failure_is_not_retried_for_remaining_scans(tmp_path, monkeypatch):
    import engine
    calls=[]
    def failed_ocr(page, asset_dir, language):
        calls.append(page.number)
        raise RuntimeError('The OCR service is unavailable.')
    monkeypatch.setattr(engine,'_ocr',failed_ocr)
    source=fitz.open();page=source.new_page(width=300,height=400)
    page.insert_text((30,80),'A scanned page retains its content.',fontsize=12)
    pixels=page.get_pixmap().tobytes('png')
    scan=fitz.open()
    for index in range(3):
        page=scan.new_page(width=300,height=400)
        page.insert_image(page.rect,stream=pixels)
    path=tmp_path/'three-scans.pdf';scan.save(path)
    book=extract_book(path,tmp_path/'assets',{'ocr':'auto'})
    assert calls==[0]
    assert book['stats']['image_fallback_pages']==3
    assert len(book['blocks'])==3
    assert all(b['kind']=='image' and (tmp_path/'assets'/b['asset']).exists() for b in book['blocks'])
    failures=[w for w in book['warnings'] if w['code']=='ocr_unavailable']
    assert len(failures)==1
    assert 'remaining scanned pages' in failures[0]['message']
    assert len([w for w in book['warnings'] if w['code']=='page_image'])==3
