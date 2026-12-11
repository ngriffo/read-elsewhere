"""Exercise real cover UI functions with deterministic DOM/I/O, never networking."""
from pathlib import Path
import shutil
import subprocess

import pytest

HARNESS = r'''
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const elements=new Map();
class Element {
  constructor(tag='div'){this.tagName=tag;this.value='';this.textContent='';this.hidden=false;this.disabled=false;this.open=false;this.children=[];this.attributes={};this.events={};this.classList={toggle(){},add(){},remove(){}};}
  setAttribute(key,value){this.attributes[key]=String(value);}
  getAttribute(key){return this.attributes[key];}
  removeAttribute(key){delete this.attributes[key];if(key==='src')this.src='';}
  append(...values){this.children.push(...values);}
  replaceChildren(...values){this.children=[...values];}
  addEventListener(name,fn){this.events[name]=fn;}
  focus(){}
  showModal(){this.open=true;}
  close(){this.open=false;this.events.close?.();}
}
function el(id){if(!elements.has(id))elements.set(id,new Element());return elements.get(id);}
let timerID=0;const timers=new Map();
const sandbox={document:{getElementById:el,createElement:tag=>new Element(tag),createTextNode:text=>({textContent:text}),body:new Element('body')},window:{scrollTo(){}},URL,URLSearchParams,
  setTimeout:fn=>{timers.set(++timerID,fn);return timerID;},clearTimeout:id=>timers.delete(id),
  crypto:{randomUUID:()=> 'unique-operation-id'},fetch:()=>{throw new Error('Unexpected network request');}};
vm.createContext(sandbox);
const source=fs.readFileSync(process.argv[1],'utf8');
vm.runInContext(source.slice(0,source.indexOf("$('settings-form').addEventListener"))+
  '\nglobalThis.api={state,usePreviewImage,pasteCoverEvent,pasteCover,chooseCoverFile,changeCover,resetCover,refreshCoverPreview,scheduleCoverPreview,resetCoverState,searchCovers,renderCoverCandidates,openCoverSearch,loadBook,sendKindle,exportBook};',sandbox);
const a=sandbox.api,state=a.state;
const response=value=>({ok:true,json:async()=>value});
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return{promise,resolve};};
const book=id=>({id,title:'A River & A Road',author:'A. Reader',language:'en',page_count:1,source_type:'text',cover:{asset:id+'.png',source:'generated'},blocks:[{id:'p',kind:'paragraph',text:'A complete readable paragraph.',page:1}]});
function prepare(id){a.resetCoverState();state.book=book(id);state.sending=false;state.sendOperation=null;el('book-title').value=state.book.title;el('book-author').value=state.book.author;el('book-language').value='en';el('cover-preview').src='';el('error-banner').hidden=true;el('send-kindle').disabled=false;el('export').disabled=false;}
function runTimers(){const pending=[...timers.values()];timers.clear();for(const fn of pending)fn();}
const file={name:'cover.png',type:'image/png',size:4096};
const cases={
  async paste_image_and_ignore_text(){
    prepare('alpha');let calls=0,prevented=false;
    sandbox.fetch=async()=>{calls++;return response({cover:{asset:'pasted.png',source:'uploaded'}});};
    const event={clipboardData:{items:[{kind:'file',type:'image/png',getAsFile:()=>file}]},preventDefault(){prevented=true;},stopPropagation(){}};
    await a.pasteCoverEvent(event);assert.equal(calls,1);assert.equal(prevented,true);assert.equal(state.book.cover.asset,'pasted.png');
    prevented=false;event.clipboardData.items=[{kind:'string',type:'text/plain'}];await a.pasteCoverEvent(event);assert.equal(calls,1);assert.equal(prevented,false);
    const messages=[];sandbox.window.webkit={messageHandlers:{pasteCover:{postMessage:value=>messages.push(value)}}};await a.pasteCover();assert.equal(messages[0].bookID,'alpha');assert.equal(messages[0].generation,state.generation);
  },
  async upload_validation(){
    prepare('alpha');const calls=[];sandbox.fetch=async(url,options)=>{calls.push({url,options});return response({cover:{asset:'custom.png',source:'uploaded'}});};
    state.sendOperation={id:'previous'};assert.equal(await a.chooseCoverFile(file),true);
    assert.equal(calls.length,1);assert.equal(calls[0].url,'/api/books/alpha/cover');
    assert.equal(calls[0].options.body,file);assert.equal(calls[0].options.headers['Content-Type'],'image/png');assert.equal(calls[0].options.headers['X-ReadElsewhere'],'1');
    assert.equal(state.book.cover.asset,'custom.png');assert.equal(state.sendOperation,null);
    const preview=new URL(el('cover-preview').src,'http://localhost');assert.equal(preview.searchParams.get('title'),'A River & A Road');assert.equal(preview.searchParams.get('author'),'A. Reader');
    assert.equal(await a.chooseCoverFile({...file,type:'image/gif'}),false);assert.match(el('error-message').textContent,/PNG, JPEG, or WebP/);
    assert.equal(await a.chooseCoverFile({...file,size:16*1024*1024}),false);assert.match(el('error-message').textContent,/15 MB/);assert.equal(calls.length,1);
  },
  async abandoned_upload(){
    prepare('old');const pending=deferred();const calls=[];sandbox.fetch=(url,options)=>{calls.push(url);return pending.promise;};
    const operation=a.chooseCoverFile(file);assert.equal(state.coverBusy,true);assert.equal(el('export').disabled,true);
    state.generation++;a.loadBook(book('new'));state.sendOperation={id:'new-operation'};el('cover-preview').src='new-preview';assert.equal(el('export').disabled,false);
    pending.resolve(response({cover:{asset:'old-upload.png',source:'uploaded'}}));assert.equal(await operation,false);
    assert.equal(state.book.cover.asset,'new.png');assert.equal(state.sendOperation.id,'new-operation');assert.equal(el('cover-preview').src,'new-preview');assert.equal(state.coverBusy,false);
    assert.deepEqual(calls,['/api/books/old/cover']);
  },
  async reset_and_duplicate_click(){
    prepare('alpha');const pending=deferred();const calls=[];sandbox.fetch=(url,options)=>{calls.push({url,options});return pending.promise;};
    state.sendOperation={id:'previous'};const first=a.resetCover();assert.equal(await a.resetCover(),false);assert.equal(calls.length,1);assert.equal(calls[0].options.method,'DELETE');assert.equal(calls[0].options.headers['X-ReadElsewhere'],'1');
    pending.resolve(response({cover:{asset:'embedded.png',source:'embedded'}}));assert.equal(await first,true);assert.equal(state.book.cover.asset,'embedded.png');assert.equal(state.sendOperation,null);
    state.sendOperation={id:'keep-on-failure'};sandbox.fetch=async()=>({ok:false,json:async()=>({error:'Invalid image'})});
    assert.equal(await a.chooseCoverFile(file),false);assert.equal(state.book.cover.asset,'embedded.png');assert.equal(state.sendOperation.id,'keep-on-failure');assert.equal(el('export').disabled,false);
  },
  async metadata_debounce_and_preview_errors(){
    prepare('alpha');a.scheduleCoverPreview();el('book-title').value='Latest title';a.scheduleCoverPreview();el('book-author').value='Latest author';assert.equal(timers.size,1);runTimers();
    let url=new URL(el('cover-preview').src,'http://localhost');assert.equal(url.searchParams.get('title'),'Latest title');assert.equal(url.searchParams.get('author'),'Latest author');
    const previousError=el('cover-preview').onerror;const previousURL=el('cover-preview').src;a.refreshCoverPreview();assert.notEqual(el('cover-preview').src,previousURL);previousError();assert.equal(el('cover-preview').hidden,false);
    el('cover-preview').onerror();assert.equal(el('cover-preview').hidden,true);assert.equal(el('cover-preview-error').hidden,false);a.refreshCoverPreview();assert.equal(el('cover-preview-error').hidden,true);
    a.scheduleCoverPreview();state.generation++;prepare('new');el('cover-preview').src='untouched';runTimers();assert.equal(el('cover-preview').src,'untouched');
  },
  async search_ignores_stale_responses(){
    prepare('alpha');el('cover-dialog').showModal();const first=deferred(),second=deferred(),calls=[];
    sandbox.fetch=(url)=>{calls.push(url);return calls.length===1?first.promise:second.promise;};
    el('cover-query').value='First title';const one=a.searchCovers();el('cover-query').value='Second title';const two=a.searchCovers();
    second.resolve(response({candidates:[{id:'fresh',title:'Fresh cover',author:'Writer',source_url:'https://example.org/new',source_name:'Example'}]}));await two;
    first.resolve(response({candidates:[{id:'stale',title:'Stale cover'}]}));await one;
    assert.equal(state.coverCandidateButtons.length,1);assert.match(state.coverCandidateButtons[0].attributes['aria-label'],/Fresh cover/);
    const url=new URL(calls[1],'http://localhost');assert.equal(url.searchParams.get('q'),'Second title');assert.equal(url.searchParams.get('author'),'');
    const img=state.coverCandidateButtons[0].children[0];assert.equal(img.src,'/api/books/alpha/cover-candidates/fresh');
    const third=deferred();sandbox.fetch=()=>third.promise;el('cover-query').value='Abandoned';const three=a.searchCovers();state.generation++;prepare('new');third.resolve(response({candidates:[{id:'old',title:'Old book result'}]}));await three;assert.equal(state.coverCandidateButtons.length,0);
  },
  async candidate_selection_and_source_links(){
    prepare('alpha');el('cover-dialog').showModal();
    const candidates=[{id:'candidate-1',title:'A real cover',author:'A Writer',year:1999,image_url:'https://remote.example/never-direct.png',source_url:'https://example.org/book',source_name:'Catalogue'},{id:'candidate-2',title:'Another cover',source_url:'javascript:alert(1)'}];
    assert.equal(a.renderCoverCandidates(candidates),2);assert.equal(el('cover-results').children[0].children.length,2);assert.equal(el('cover-results').children[1].children.length,1);
    assert.equal(el('cover-results').children[0].children[1].rel,'noopener noreferrer');assert.equal(state.coverCandidateButtons[0].children[0].src,'/api/books/alpha/cover-candidates/candidate-1');
    const calls=[];sandbox.fetch=async(url,options)=>{calls.push({url,options});return response({cover:{asset:'selected.png',source:'selected'}});};state.sendOperation={id:'old'};
    await state.coverCandidateButtons[0].events.click();assert.equal(calls.length,1);assert.deepEqual(JSON.parse(calls[0].options.body),{candidate_id:'candidate-1'});assert.equal(calls[0].options.headers['X-ReadElsewhere'],'1');assert.equal(el('cover-dialog').open,false);assert.equal(state.book.cover.asset,'selected.png');assert.equal(state.sendOperation,null);
  },
  async lookup_only_after_find_click(){
    const calls=[];sandbox.fetch=async(url)=>{calls.push(url);return response({candidates:[]});};a.loadBook(book('alpha'));assert.equal(calls.length,0);assert.match(el('cover-preview').src,/\/api\/books\/alpha\/cover\?/);
    a.openCoverSearch();await Promise.resolve();await Promise.resolve();await Promise.resolve();assert.equal(calls.length,1);assert.match(calls[0],/\/cover-search\?/);assert.equal(el('cover-dialog').open,true);
  },
  async preview_background_selection(){
    prepare('alpha');let payload;
    sandbox.fetch=async(url,options)=>{payload=JSON.parse(options.body);return response({cover:{source:'generated',asset:'composed.jpg',background_asset:'image.jpg'}});};
    const selection={asset:'article.png',bookID:'alpha',generation:state.generation};
    assert.equal(await a.usePreviewImage(selection,true),true);
    assert.equal(payload.background,true);assert.equal(payload.asset,'article.png');
    assert.equal(state.book.cover.background_asset,'image.jpg');
    state.generation++;assert.equal(await a.usePreviewImage(selection,true),false);
  },
  async sending_and_export_wait_for_cover_update(){
    prepare('alpha');state.coverBusy=true;let called=false;sandbox.fetch=async()=>{called=true;throw new Error('Should wait');};await a.sendKindle();await a.exportBook();assert.equal(called,false);
  }
};
(async()=>{await cases[process.argv[2]]();process.stdout.write('cover UI passed\n');})().catch(error=>{console.error(error);process.exitCode=1;});
'''


@pytest.mark.skipif(not shutil.which('node'), reason='Node is needed for cover UI regressions')
@pytest.mark.parametrize('case', [
    'paste_image_and_ignore_text', 'upload_validation', 'abandoned_upload', 'reset_and_duplicate_click',
    'metadata_debounce_and_preview_errors', 'search_ignores_stale_responses',
    'candidate_selection_and_source_links', 'lookup_only_after_find_click',
    'sending_and_export_wait_for_cover_update', 'preview_background_selection',
])
def test_cover_ui_async_contract(case):
    script = Path(__file__).resolve().parents[1] / 'app' / 'static' / 'app.js'
    result = subprocess.run([shutil.which('node'), '-e', HARNESS, str(script), case], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert 'cover UI passed' in result.stdout
