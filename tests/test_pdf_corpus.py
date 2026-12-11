"""Independent PDF ground-truth corpus, generated without native OCR.

The expected words and paragraph markers below are the source material, not
snapshots of the converter's output. These cases verify content coverage, reading
order, and image fidelity across controlled layouts. They do not establish
accuracy on arbitrary publisher PDFs or OCR accuracy.
"""
import collections
import io
from pathlib import Path
import re
import sys
import unicodedata

import pymupdf as fitz
from PIL import Image, ImageChops, ImageDraw
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import engine


def tokens(text):
    return re.findall(r"\w+(?:[-']\w+)*", unicodedata.normalize('NFC', text).casefold())


def text_of(book):
    return '\n'.join(block.get('text', '') for block in book['blocks'] if block['kind'] != 'image')


def assert_source_tokens(book, expected):
    actual = tokens(text_of(book)); source = tokens(expected)
    missing = collections.Counter(source) - collections.Counter(actual)
    added = collections.Counter(actual) - collections.Counter(source)
    assert not missing, 'Source tokens lost: %r' % missing
    assert not added, 'Unexpected or duplicated tokens: %r' % added
    assert actual == source, 'Source token reading order changed'


def assert_markers_in_order(book, markers):
    text = text_of(book)
    positions = [text.index(marker) for marker in markers]
    assert positions == sorted(positions), 'Paragraph/column markers changed order'
    assert all(text.count(marker) == 1 for marker in markers)


def save_extract(doc, tmp_path, name='corpus', **options):
    path = tmp_path / (name + '.pdf')
    doc.save(path)
    doc.close()
    assets = tmp_path / (name + '-assets')
    settings = {'ocr': 'off'}
    settings.update(options)
    return engine.extract_book(path, assets, settings), path, assets


def line(page, at, text, size=12, font='helv'):
    # Corpus construction itself must not place text outside the source page.
    assert at[0] + fitz.get_text_length(text, fontname=font, fontsize=size) < page.rect.width - 10
    page.insert_text(at, text, fontsize=size, fontname=font)


@pytest.mark.parametrize('width,height,size', [(420, 595, 11), (612, 792, 12), (720, 960, 14)])
def test_clean_prose_source_coverage_across_pages(tmp_path, width, height, size):
    doc = fitz.open(); expected=[]; markers=[]
    for number in range(1,4):
        page=doc.new_page(width=width,height=height)
        line(page,(40,30),'FIELD NOTES',9)
        line(page,(width/2,height-20),str(number),9)
        for paragraph in range(1,4):
            marker='Passage%d%d' % (number,paragraph); markers.append(marker)
            prose=(marker+' records the colour of the morning sky. '
                   'The observer follows the river through quiet fields and writes down every change. '
                   'These details belong together in one paragraph.')
            rect=fitz.Rect(40,90+(paragraph-1)*120,width-40,195+(paragraph-1)*120)
            assert page.insert_textbox(rect,prose,fontsize=size,fontname='helv',lineheight=1.25)>=0
            expected.append(prose)
    book,_,_=save_extract(doc,tmp_path)
    assert_source_tokens(book,' '.join(expected))
    assert_markers_in_order(book,markers)
    # Paragraph boundaries are source evidence, not arbitrary PDF line endings.
    paragraphs=[b for b in book['blocks'] if b['kind']=='paragraph']
    assert len(paragraphs)==9
    assert all(sum(marker in b['text'] for marker in markers)==1 for b in paragraphs)


@pytest.mark.parametrize('width', [600,720])
def test_columns_with_full_width_headings_form_separate_reading_bands(tmp_path,width):
    doc=fitz.open();page=doc.new_page(width=width,height=800)
    heading='Observations across the river basin'
    line(page,(60,80),heading,19)
    expected=[heading];markers=[]
    for band,start in enumerate((150,370),1):
        if band==2:
            middle='A second set of observations'
            line(page,(width/2-135,300),middle,17)
            expected.append(middle)
        # Paint rows across the page, unlike their intended column reading order.
        lefts=[];rights=[]
        for row in range(4):
            left='L%d%d The water moved quietly.'%(band,row)
            right='R%d%d The reeds grew steadily.'%(band,row)
            line(page,(40,start+row*18),left,10)
            line(page,(width/2+30,start+row*18),right,10)
            lefts.append(left);rights.append(right)
        expected.extend(lefts+rights)
        markers.extend([s.split()[0] for s in lefts+rights])
    book,_,_=save_extract(doc,tmp_path)
    assert_source_tokens(book,' '.join(expected))
    assert_markers_in_order(book,markers)


def test_mixed_font_spans_keep_words_and_continuation_in_one_paragraph(tmp_path):
    doc=fitz.open();page=doc.new_page(width=600,height=800)
    spans=[('Silas noticed the ','helv'),('amber window','hebo'),(' before dusk and','helv')]
    x=60
    for text,font in spans:
        line(page,(x,120),text,12,font)
        x+=fitz.get_text_length(text,fontname=font,fontsize=12)
    continuation='wondered who had lit the room upstairs.'
    line(page,(60,136),continuation,12,'heit')
    book,_,_=save_extract(doc,tmp_path)
    expected=''.join(s[0] for s in spans)+' '+continuation
    assert_source_tokens(book,expected)
    assert len(book['blocks'])==1
    assert book['blocks'][0]['kind']=='paragraph'


@pytest.mark.parametrize('continuation', [
    'book of your own. The running header belongs to the paper edition.',
    'section of the river that bends behind the quiet village.',
    'chapter of her life without giving up the work she loved.',
    'introduction to the topic was part of their ordinary conversation.',
])
def test_heading_words_inside_wrapped_prose_do_not_split_paragraphs(tmp_path, continuation):
    doc=fitz.open();page=doc.new_page(width=600,height=800)
    opening='This paragraph continues with an ordinary'
    ending='The final sentence belongs to this same paragraph.'
    for index,text in enumerate([opening,continuation,ending]):
        line(page,(60,120+index*16),text,12)
    book,_,_=save_extract(doc,tmp_path)
    assert_source_tokens(book,opening+' '+continuation+' '+ending)
    assert len(book['blocks'])==1
    assert book['blocks'][0]['kind']=='paragraph'


def test_numbered_chapters_and_standalone_section_names_remain_headings(tmp_path):
    doc=fitz.open();page=doc.new_page(width=600,height=800)
    items=[('Chapter One',100),('The opening paragraph contains its own complete sentence.',145),
           ('Book IV',225),('Another paragraph begins beneath the numbered heading.',270),
           ('References',350),('A citation belongs under this unnumbered section heading.',395)]
    for text,y in items: line(page,(60,y),text,12)
    book,_,_=save_extract(doc,tmp_path)
    assert [b['text'] for b in book['blocks'] if b['kind']=='heading']==['Chapter One','Book IV','References']
    assert_source_tokens(book,' '.join(text for text,_ in items))


def test_numerical_footnotes_in_bottom_margin_keep_their_values(tmp_path):
    doc=fitz.open();expected=[]
    for number,value in enumerate((15,24,39),1):
        page=doc.new_page(width=600,height=800)
        body='Experiment%d describes the conditions before the measurement was recorded.'%number
        note='%d The measured interval was %d seconds.'%(number,value)
        line(page,(60,120),body,12)
        line(page,(60,750),note,9)
        line(page,(290,780),str(number),9)
        expected.extend((body,note))
    book,_,_=save_extract(doc,tmp_path)
    assert_source_tokens(book,' '.join(expected))
    notes=[b for b in book['blocks'] if 'measured interval' in b.get('text','')]
    assert len(notes)==3
    assert all('describes the conditions' not in b['text'] for b in notes)


def test_bullets_and_numbered_steps_keep_item_boundaries_and_order(tmp_path):
    doc=fitz.open();page=doc.new_page(width=600,height=800)
    items=['- Amber: collect the first sample.',
           '- Birch: label the sealed container.',
           '1. Cedar: enter the date in the register.',
           '2. Dogwood: place the sample in storage.']
    for row,item in enumerate(items): line(page,(60,120+row*28),item,12)
    book,_,_=save_extract(doc,tmp_path)
    assert_source_tokens(book,' '.join(items))
    blocks=[b for b in book['blocks'] if b.get('text')]
    assert len(blocks)==4
    assert all(b['kind']=='list' for b in blocks)
    assert_markers_in_order(book,['Amber:','Birch:','Cedar:','Dogwood:'])


@pytest.mark.parametrize('compound', ['well-known','cross-section','long-term'])
def test_intentional_compound_hyphens_survive_when_repair_is_disabled(tmp_path,compound):
    doc=fitz.open();page=doc.new_page(width=600,height=800)
    first,second=compound.split('-')
    line(page,(60,120),'The report describes a '+first+'-',12)
    line(page,(60,136),second+' feature of the observed landscape.',12)
    book,_,_=save_extract(doc,tmp_path,dehyphenate=False)
    expected='The report describes a '+compound+' feature of the observed landscape.'
    assert_source_tokens(book,expected)


@pytest.mark.parametrize('start,end',[(1,1),(2,4),(5,5)])
def test_page_range_does_not_drop_boundary_content_or_include_other_pages(tmp_path,start,end):
    doc=fitz.open();prose=[]
    for number in range(1,6):
        page=doc.new_page(width=500,height=700)
        text='Boundary%d contains the complete passage for this original page.'%number
        line(page,(40,120),text,12);prose.append(text)
    book,_,_=save_extract(doc,tmp_path,start_page=start,end_page=end)
    assert_source_tokens(book,' '.join(prose[start-1:end]))
    assert book['selected_pages']==list(range(start,end+1))
    assert set(b['page'] for b in book['blocks'])==set(range(start,end+1))


def illustration_bytes(colour):
    image=Image.new('RGB',(240,160),'white');draw=ImageDraw.Draw(image)
    draw.rectangle((15,15,225,145),fill=colour,outline='black',width=3)
    draw.line((20,130,220,30),fill='black',width=4)
    buffer=io.BytesIO();image.save(buffer,format='PNG');return buffer.getvalue()


def test_table_and_illustration_are_present_once_with_no_duplicate_table_text(tmp_path):
    doc=fitz.open();page=doc.new_page(width=600,height=800)
    before='BeforeMedia explains the measurements that follow.'
    after='AfterMedia resumes the discussion beneath the figure.'
    line(page,(60,100),before,12)
    for x in (60,260,460): page.draw_line((x,150),(x,270))
    for y in (150,190,230,270): page.draw_line((60,y),(460,y))
    cells=[('Copper','19'),('Silver','37'),('Gold','61')]
    for row,(label,value) in enumerate(cells):
        line(page,(70,175+row*40),label,12);line(page,(270,175+row*40),value,12)
    page.insert_image(fitz.Rect(160,330,400,490),stream=illustration_bytes('#30a080'))
    line(page,(60,550),after,12)
    book,_,assets=save_extract(doc,tmp_path)
    assert_source_tokens(book,before+' '+after)
    images=[b for b in book['blocks'] if b['kind']=='image']
    assert len(images)==2
    assert len({b['asset'] for b in images})==2
    for block in images:
        with Image.open(assets/block['asset']) as image:
            assert image.width>=200 and image.height>=100
            assert ImageChops.difference(image.convert('RGB'),Image.new('RGB',image.size,'white')).getbbox() is not None
    assert [b['kind'] for b in book['blocks']]==['paragraph','image','image','paragraph']


@pytest.mark.parametrize('rotation', [90,180,270])
def test_rotated_page_retains_text_and_reports_uncertain_reading_order(tmp_path,rotation):
    doc=fitz.open();page=doc.new_page(width=600,height=800)
    prose='RotatedMarker carries the complete original sentence for review.'
    line(page,(60,140),prose,12)
    page.set_rotation(rotation)
    book,_,_=save_extract(doc,tmp_path)
    assert_source_tokens(book,prose)
    assert any(w['page']==1 and w['code']=='rotated_text' for w in book['warnings'])


@pytest.mark.parametrize('ocr_mode',['off','auto'])
def test_scan_fallback_retains_every_page_as_exact_rendered_image(tmp_path,monkeypatch,ocr_mode):
    calls=[]
    def unavailable(page,*args):
        calls.append(page.number)
        raise RuntimeError('Synthetic unavailable OCR service')
    monkeypatch.setattr(engine,'_ocr',unavailable)
    doc=fitz.open()
    for colour in ('#ffaaaa','#aaffaa','#aaaaff'):
        page=doc.new_page(width=300,height=400)
        page.insert_image(page.rect,stream=illustration_bytes(colour),keep_proportion=False)
    book,path,assets=save_extract(doc,tmp_path,ocr=ocr_mode)
    assert calls==([] if ocr_mode=='off' else [0])
    assert [b['page'] for b in book['blocks']]==[1,2,3]
    assert all(b['kind']=='image' for b in book['blocks'])
    with fitz.open(path) as source:
        for block in book['blocks']:
            expected=Image.open(io.BytesIO(source[block['page']-1].get_pixmap(matrix=fitz.Matrix(2.5,2.5),alpha=False).tobytes('png'))).convert('RGB')
            with Image.open(assets/block['asset']) as actual:
                assert actual.size==expected.size
                assert ImageChops.difference(actual.convert('RGB'),expected).getbbox() is None
    assert book['stats']['image_fallback_pages']==3


def test_styled_roman_section_number_in_top_margin_is_content(tmp_path):
    doc=fitz.open();page=doc.new_page(width=600,height=800)
    line(page,(60,48),'II',14,'hebo')
    prose='The second section begins with observations from another location.'
    line(page,(60,120),prose,12)
    book,_,_=save_extract(doc,tmp_path)
    assert_source_tokens(book,'II '+prose)
    assert book['blocks'][0]['kind']=='heading'
