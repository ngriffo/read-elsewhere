'use strict';
const $ = id => document.getElementById(id);
const clone = value => JSON.parse(JSON.stringify(value));
const state = {book:null, original:null, page:1, editing:false, facsimile:new Set(), generation:0, busy:false, sending:false, sendOperation:null, settings:{configured:false,method:'apple_mail',auto_send:false}, sourceRequest:null, coverBusy:false, coverVersion:0, coverTimer:null, coverMutationSerial:0, coverSearchSerial:0, coverCandidateButtons:[]};
const views = ['welcome','processing','source-choice','workspace'];
function announce(text){$('live-status').textContent=text;}
function showError(message){$('error-message').textContent=message;$('error-banner').hidden=false;announce(message);}
function showView(name){for(const id of views)$(id).hidden=id!==name;}
async function request(url, options={}){
  if(options.method&&options.method.toUpperCase()!=='GET')options={...options,headers:{...(options.headers||{}),'X-ReadElsewhere':'1'}};
  const response=await fetch(url,options);
  if(!response.ok){let message;try{const data=await response.json();message=data.error||data.detail||data.message;}catch(_){message=null;}throw new Error(typeof message==='string'?message:`Request failed (${response.status}).`);}
  return response;
}
function bookURL(suffix=''){return `/api/books/${encodeURIComponent(state.book.id)}${suffix}`;}
function newSendID(){return typeof crypto.randomUUID==='function'?crypto.randomUUID():Array.from(crypto.getRandomValues(new Uint8Array(16)),byte=>byte.toString(16).padStart(2,'0')).join('');}
function isPDF(){return state.book?.source_type==='pdf';}
function autoSend(){return false;}
function readerAction(){
  const labels = {kindle:'Send to Kindle', kobo:'Send to Kobo', pocketbook:'Send to PocketBook',
                  books:'Open in Apple Books', epub:'Save EPUB'};
  return labels[state.settings.reader] || labels.kindle;
}
function updateImportActions(){
  $('open-settings').textContent='Settings';
  $('send-kindle').textContent=readerAction();
  $('export').hidden=state.settings.reader==='epub';
  $('export-success').querySelector('a').hidden=(state.settings.reader || 'kindle')!=='kindle';
}
async function refreshSettings(){const result=await(await request('/api/settings')).json();state.settings=result.settings||result;updateImportActions();return state.settings;}
async function importPreferences(){try{await refreshSettings();}catch(_){state.settings={...state.settings,configured:false};updateImportActions();}return autoSend();}
function startProgress(message){state.busy=true;const generation=++state.generation;$('error-banner').hidden=true;showView('processing');$('processing-message').textContent=message;$('processing-detail').textContent='';$('progress').value=0;announce(message);return generation;}
function pdfSettings(){
  const start=Number($('start-page').value||1),end=Number($('end-page').value||0);
  if(!Number.isInteger(start)||start<1||!Number.isInteger(end)||end<0||(end&&end<start))throw new Error('Choose a valid page range.');
  return new URLSearchParams({layout:$('layout').value,remove_headers:String($('remove-headers').checked),dehyphenate:String($('dehyphenate').checked),include_images:String($('include-images').checked),ocr:$('ocr').checked?'auto':'off',start_page:String(start),end_page:String(end)});
}
async function beginFile(file,demo=false){
  if(state.busy)return;let query;
  try{if(!demo&&!file)return;query=demo||/\.pdf$/i.test(file.name)?pdfSettings():new URLSearchParams();if(!demo){if(!/\.(pdf|epub|txt|html?|docx|md|markdown|rtf|fdx|fountain|azw|azw3|azw4|mobi|prc|pdb|lit|lrf|fb2|fbz|odt|htmlz|txtz|pml|pmlz|rb|snb|tcr|chm|djvu|cbz|cbr|cb7|cbc|kepub)$/i.test(file.name))throw new Error('Unsupported file type. Export it as EPUB, DOCX, PDF, FDX, or text and try again.');if(!file.size||file.size>100*1024*1024)throw new Error('Choose a non-empty file under 100 MB.');query.set('filename',file.name);}}
  catch(error){showError(error.message);return;}
  const generation=startProgress(demo?'Opening sample…':'Reading file…');
  try{
    const send=demo?false:await importPreferences();query.set('send_on_ready',String(send));
    const response=await request(demo?'/api/demo':`/api/books?${query}`,demo?{}:{method:'POST',headers:{'Content-Type':file.type||'application/octet-stream'},body:file});
    const job=await response.json();if(!job.job_id)throw new Error('The import could not start.');await pollJob(job.job_id,generation);
  }catch(error){if(generation===state.generation){showView('welcome');showError(error.message);}}
  finally{if(generation===state.generation){state.busy=false;$('file-input').value='';}}
}
async function beginSample(){
  if(state.busy)return;
  const generation=startProgress('Opening the David Lynch article…');
  try{
    const job=await(await request('/api/sample',{method:'POST'})).json();
    if(!job.job_id)throw new Error('The sample could not start.');
    await pollJob(job.job_id,generation);
  }catch(error){if(generation===state.generation){showView('welcome');showError(error.message);}}
  finally{if(generation===state.generation)state.busy=false;}
}
async function beginURL(value,originalURL){
  if(state.busy)return;let url;
  try{url=new URL(value.trim());if(!['http:','https:'].includes(url.protocol))throw new Error();}catch(_){showError('Enter a complete http or https URL.');return;}
  const generation=startProgress('Reading source…');
  try{
    const send=await importPreferences();const payload={url:url.href,send_on_ready:send};if(originalURL)payload.original_url=originalURL;
    const job=await(await request('/api/articles',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})).json();
    if(!job.job_id)throw new Error('The import could not start.');await pollJob(job.job_id,generation);
  }catch(error){if(generation===state.generation){showView('welcome');showError(error.message);}}
  finally{if(generation===state.generation)state.busy=false;}
}
async function pollJob(id,generation){
  while(generation===state.generation){
    const job=await(await request(`/api/jobs/${encodeURIComponent(id)}`)).json();
    if(generation!==state.generation)return;
    if(job.status==='error')throw new Error(job.error||job.message||'Conversion failed.');
    $('processing-message').textContent=job.message||'Preparing…';
    if(job.total){const percent=Math.min(99,Math.max(1,Math.round((job.current||0)/job.total*100)));$('progress').value=percent;$('processing-detail').textContent=`${percent}%`;}
    else{$('progress').removeAttribute('value');$('processing-detail').textContent='';}
    if(job.status==='needs_source'){showSourceChoice(job);return;}
    if(job.status==='complete'){
      if(!job.book_id)throw new Error('The converted document could not be found.');
      const book=await(await request(`/api/books/${encodeURIComponent(job.book_id)}`)).json();
      if(generation!==state.generation)return;
      loadBook(book);
      // Preparation always stops here for review; sending requires its own click.
      return;
    }
    await new Promise(resolve=>setTimeout(resolve,650));
  }
}
function showSourceChoice(job){
  state.sourceRequest=job.requested_url||$('article-url').value.trim();
  $('source-choice-document').textContent=job.title||'';$('source-choice-reason').textContent=job.reason||'The original page did not provide usable text.';
  const list=$('source-candidates');list.replaceChildren();
  for(const candidate of job.candidates||[]){
    let url;try{url=new URL(candidate.url);if(!['https:','http:'].includes(url.protocol))continue;}catch(_){continue;}
    const row=document.createElement('button');row.type='button';row.className='source-candidate';
    const title=document.createElement('span');title.className='candidate-title';title.textContent=candidate.title||url.hostname;
    const source=document.createElement('span');source.className='candidate-source';source.textContent=[candidate.source_host||url.hostname,candidate.source_kind].filter(Boolean).join(' · ');
    row.append(title,source);row.addEventListener('click',()=>{if(!state.busy)beginURL(url.href,state.sourceRequest);});list.append(row);
  }
  if(!list.children.length){const empty=document.createElement('p');empty.textContent='No reading copy was found.';list.append(empty);}
  showView('source-choice');announce('Choose a reading copy.');window.scrollTo({top:0,behavior:'smooth'});
}
function pageBounds(){if(!state.book)return{first:1,last:1};const pages=state.book.selected_pages;if(Array.isArray(pages)&&pages.length)return{first:Math.min(...pages),last:Math.max(...pages)};return{first:Number(state.book.start_page)||1,last:Number(state.book.end_page)||state.book.page_count||1};}
function pageBlocks(){return isPDF()?state.book.blocks.filter(block=>Number(block.page||1)===state.page):state.book.blocks;}
function loadBook(book){
  resetCoverState();state.book=book;book.page_count=book.page_count||1;book.blocks=book.blocks||[];state.original=clone(book);state.page=pageBounds().first;state.editing=false;state.facsimile=new Set();state.sendOperation=null;state.sending=false;$('send-kindle').disabled=false;
  $('book-title').value=book.title||'Untitled';$('book-author').value=book.author||'';$('book-language').value=book.language||'en';$('book-heading').textContent=$('book-title').value;
  const parts=[];if(isPDF())parts.push(`${book.page_count} pages`);if(book.stats?.words)parts.push(`${Number(book.stats.words).toLocaleString()} words`);if(Number(book.import_info?.chapters)>1)parts.push(`${book.import_info.chapters} chapters`);
  $('book-summary').textContent=parts.join(' · ');$('page-total').textContent=`of ${book.page_count}`;$('page-number').min=pageBounds().first;$('page-number').max=pageBounds().last;
  $('export-success').hidden=true;$('delivery-status').hidden=true;$('toggle-edit').textContent='Edit text';$('toggle-edit').setAttribute('aria-pressed','false');$('send-kindle').textContent=readerAction();
  configureSource();showView('workspace');renderWarnings();renderPage();refreshCoverPreview();updateCoverControls();if(book.delivery)renderDelivery(book.delivery);window.scrollTo({top:0,behavior:'smooth'});announce('Preview ready.');
}

function cancelCoverRefresh(){if(state.coverTimer){clearTimeout(state.coverTimer);state.coverTimer=null;}}
function updateCoverControls(){
  const disabled=!state.book||state.coverBusy||state.sending;
  for(const id of ['choose-cover','paste-cover','find-cover','reset-cover','cover-search-submit'])$(id).disabled=disabled;
  for(const button of state.coverCandidateButtons)button.disabled=disabled;
}
function resetCoverState(){
  closeImageMenu();
  cancelCoverRefresh();state.coverBusy=false;state.coverMutationSerial++;state.coverSearchSerial++;state.coverCandidateButtons=[];$('cover-file').value='';$('export').disabled=false;
  if($('cover-dialog').open)$('cover-dialog').close();
  if($('cover-lightbox').open)$('cover-lightbox').close();
}
function refreshCoverPreview(){
  cancelCoverRefresh();if(!state.book)return;
  const bookID=state.book.id,generation=state.generation,version=++state.coverVersion;
  const query=new URLSearchParams({title:$('book-title').value.trim()||'Untitled',author:$('book-author').value.trim(),v:String(version)});
  const image=$('cover-preview'),error=$('cover-preview-error');
  const current=()=>state.generation===generation&&state.book?.id===bookID&&state.coverVersion===version;
  image.alt=`Cover of ${$('book-title').value.trim()||'Untitled'}`;image.hidden=false;error.hidden=true;image.setAttribute('aria-busy','true');
  image.onload=()=>{if(current())image.setAttribute('aria-busy','false');};
  image.onerror=()=>{if(current()){image.hidden=true;error.hidden=false;image.setAttribute('aria-busy','false');}};
  image.src=`/api/books/${encodeURIComponent(bookID)}/cover?${query}`;
}
function scheduleCoverPreview(){
  cancelCoverRefresh();if(!state.book)return;const bookID=state.book.id,generation=state.generation;
  state.coverTimer=setTimeout(()=>{state.coverTimer=null;if(state.generation===generation&&state.book?.id===bookID)refreshCoverPreview();},350);
}
async function changeCover(options){
  if(!state.book||state.coverBusy||state.sending)return false;
  const bookID=state.book.id,generation=state.generation,serial=++state.coverMutationSerial;
  const active=()=>state.generation===generation&&state.book?.id===bookID&&state.coverMutationSerial===serial;
  state.coverBusy=true;cancelCoverRefresh();updateCoverControls();$('send-kindle').disabled=true;$('export').disabled=true;$('error-banner').hidden=true;
  try{
    const result=await(await request(`/api/books/${encodeURIComponent(bookID)}/cover`,options)).json();
    if(!active())return false;
    if(!result.cover)throw new Error('The cover could not be updated.');
    state.book.cover=result.cover;state.sendOperation=null;markChanged();refreshCoverPreview();announce('Cover updated.');return true;
  }catch(error){
    if(active()){showError(error.message);if($('cover-dialog').open){$('cover-search-status').textContent=error.message;$('cover-search-status').hidden=false;}}
    return false;
  }finally{if(active()){state.coverBusy=false;updateCoverControls();$('send-kindle').disabled=state.sending;$('export').disabled=false;$('cover-file').value='';}}
}
async function chooseCoverFile(file){
  if(!file||!state.book||state.coverBusy||state.sending)return false;
  const extension=file.name?.split('.').pop().toLowerCase();
  const type=file.type||({png:'image/png',jpg:'image/jpeg',jpeg:'image/jpeg',webp:'image/webp'})[extension];
  if(!['image/png','image/jpeg','image/webp'].includes(type)){showError('Choose a PNG, JPEG, or WebP image.');$('cover-file').value='';return false;}
  if(!file.size||file.size>15*1024*1024){showError('Choose a non-empty cover image under 15 MB.');$('cover-file').value='';return false;}
  return changeCover({method:'POST',headers:{'Content-Type':type},body:file});
}
async function pasteCover(){
  if(!state.book||state.coverBusy||state.sending)return;
  const bookID=state.book.id,generation=state.generation;
  if(window.webkit?.messageHandlers?.pasteCover){
    window.webkit.messageHandlers.pasteCover.postMessage({bookID,generation});return;
  }
  try{
    const items=await navigator.clipboard.read();
    for(const item of items){
      const type=item.types.find(t=>['image/png','image/jpeg','image/webp'].includes(t));
      if(type){const file=await item.getType(type);if(state.book?.id===bookID&&state.generation===generation)await chooseCoverFile(file);return;}
    }
    showError('Copy an image first, then paste it here.');
  }catch(_){showError('Click the cover area and press ⌘V to paste an image.');}
}
async function pasteCoverEvent(event){
  const file=[...(event.clipboardData?.items||[])].find(item=>item.kind==='file'&&item.type.startsWith('image/'))?.getAsFile();
  if(!file)return;
  event.preventDefault();event.stopPropagation();
  if(await chooseCoverFile(file))$('cover-lightbox').close();
}
async function resetCover(){return changeCover({method:'DELETE'});}
function renderCoverCandidates(candidates){
  const root=$('cover-results');root.replaceChildren();state.coverCandidateButtons=[];
  for(const candidate of candidates){
    if(typeof candidate.id!=='string'||!candidate.id)continue;
    const row=document.createElement('div');row.className='cover-result';row.setAttribute('role','listitem');
    const button=document.createElement('button');button.type='button';button.className='cover-candidate';
    const title=String(candidate.title||'Untitled'),author=String(candidate.author||'');
    button.setAttribute('aria-label',`Use cover: ${title}${author?' by '+author:''}`);
    const image=document.createElement('img');image.src=bookURL(`/cover-candidates/${encodeURIComponent(candidate.id)}`);image.alt='';image.loading='lazy';
    image.addEventListener('error',()=>{image.removeAttribute('src');image.alt='Cover unavailable';});
    const label=document.createElement('span');label.className='cover-result-title';label.textContent=title;button.append(image,label);
    if(author||candidate.year){const detail=document.createElement('span');detail.className='cover-result-detail';detail.textContent=[author,candidate.year].filter(Boolean).join(' · ');button.append(detail);}
    const bookID=state.book.id,generation=state.generation;
    button.addEventListener('click',async()=>{
      if(state.generation!==generation||state.book?.id!==bookID)return;
      if(await changeCover({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({candidate_id:candidate.id})})&&state.generation===generation&&state.book?.id===bookID)$('cover-dialog').close();
    });
    row.append(button);state.coverCandidateButtons.push(button);
    let url;try{url=new URL(candidate.source_url);}catch(_){url=null;}
    if(url&&['http:','https:'].includes(url.protocol)){const source=document.createElement('a');source.className='cover-result-source';source.href=url.href;source.target='_blank';source.rel='noopener noreferrer';source.textContent=candidate.source_name||url.hostname;row.append(source);}
    root.append(row);
  }
  updateCoverControls();return state.coverCandidateButtons.length;
}
async function searchCovers(){
  if(!state.book||state.coverBusy||state.sending)return;
  const query=$('cover-query').value.trim();if(!query){$('cover-search-status').textContent='Enter a title, ISBN, or URL.';$('cover-search-status').hidden=false;return;}
  const bookID=state.book.id,generation=state.generation,serial=++state.coverSearchSerial;
  const active=()=>state.generation===generation&&state.book?.id===bookID&&state.coverSearchSerial===serial&&$('cover-dialog').open;
  $('cover-results').replaceChildren();state.coverCandidateButtons=[];$('cover-search-status').textContent='Searching…';$('cover-search-status').hidden=false;
  try{
    const sameTitle=query.toLocaleLowerCase()===$('book-title').value.trim().toLocaleLowerCase();
    const params=new URLSearchParams({q:query,author:sameTitle?$('book-author').value.trim():''});
    const result=await(await request(`/api/books/${encodeURIComponent(bookID)}/cover-search?${params}`)).json();
    if(!active())return;
    const count=renderCoverCandidates(Array.isArray(result.candidates)?result.candidates:[]);
    $('cover-search-status').textContent=count?'':'No catalog covers found. Try an ISBN or a publisher book-page URL.';$('cover-search-status').hidden=count>0;announce(`${count} ${count===1?'cover':'covers'} found.`);
  }catch(error){if(active()){$('cover-search-status').textContent=error.message;$('cover-search-status').hidden=false;announce(error.message);}}
}
function openCoverSearch(){
  if(!state.book||state.coverBusy||state.sending)return;
  $('cover-query').value=$('book-title').value.trim();$('cover-results').replaceChildren();state.coverCandidateButtons=[];$('cover-search-status').hidden=true;
  if(!$('cover-dialog').open)$('cover-dialog').showModal();$('cover-query').focus();searchCovers();
}

function configureSource(){
  const pdf=isPDF();$('workspace').classList.toggle('article-mode',!pdf);$('pdf-source').hidden=!pdf;$('article-source').hidden=pdf;$('page-preservation').hidden=!pdf;$('source-kind').textContent=pdf?'PDF':String(state.book.source_type||'Text').toUpperCase();
  if(!pdf){const link=$('article-source-link');let url;try{url=new URL(state.book.source_url||state.book.import_info?.source_url);}catch(_){url=null;}
    if(url&&['https:','http:'].includes(url.protocol)){link.href=url.href;link.textContent=`${url.hostname}${url.pathname==='/'?'':url.pathname}`;link.hidden=false;$('source-origin').textContent='';}
    else{link.hidden=true;link.removeAttribute('href');$('source-origin').textContent=state.book.source_name||'Pasted text';}
  }
}
function renderWarnings(){
  const root=$('warnings');root.replaceChildren();
  for(const warning of state.book.warnings||[]){
    if(warning.code==='article_review')continue;const item=document.createElement('div');item.className='warning-item';const text=document.createElement('span');text.textContent=warning.message||'Review this page.';item.append(text);
    if(warning.page&&isPDF()){const button=document.createElement('button');button.type='button';button.className='text-button';button.textContent=`Page ${warning.page}`;button.addEventListener('click',()=>goPage(Number(warning.page)));item.append(button);}root.append(item);
  }
}
function renderPage(){
  if(!state.book)return;const page=state.page;$('page-number').value=page;$('previous-page').disabled=page<=pageBounds().first;$('next-page').disabled=page>=pageBounds().last;$('source-error').hidden=true;
  const source=$('source-image');source.hidden=false;source.alt=`Original PDF page ${page}`;if(isPDF())source.src=bookURL(`/pages/${page}.png`);else source.removeAttribute('src');
  const preserved=state.facsimile.has(page);$('preserve-page').checked=preserved;$('preview-type').textContent=preserved?'Image':state.editing?'Editing':'Text';$('reader-label').textContent='Preview';$('toggle-edit').disabled=preserved;$('restore-page').disabled=preserved;renderReader();
  $('page-block-count').textContent=preserved?'Original page':`${pageBlocks().length} blocks`;
}
function imageFor(block){const image=document.createElement('img');image.src=bookURL(`/assets/${encodeURIComponent(block.asset||'')}`);image.alt=block.alt||'Illustration';image.loading='lazy';image.tabIndex=0;image.title='Right-click to use as cover';
  image.addEventListener('contextmenu',event=>{event.preventDefault();openImageMenu(block,image,event.clientX,event.clientY);});
  image.addEventListener('keydown',event=>{if(event.key==='ContextMenu'||(event.shiftKey&&event.key==='F10')){event.preventDefault();const box=image.getBoundingClientRect();openImageMenu(block,image,box.left,box.top);}});
  return image;}
let imageMenuSelection=null;
function closeImageMenu(){ $('image-menu').hidden=true;imageMenuSelection=null; }
function openImageMenu(block,image,x,y){
  if(!state.book||state.coverBusy||state.sending)return;
  imageMenuSelection={asset:block.asset,bookID:state.book.id,generation:state.generation,image};
  const menu=$('image-menu');menu.hidden=false;
  menu.style.left=Math.max(8,Math.min(x,window.innerWidth-menu.offsetWidth-8))+'px';
  menu.style.top=Math.max(8,Math.min(y,window.innerHeight-menu.offsetHeight-8))+'px';
  $('image-use-cover').focus();
}
async function usePreviewImage(selection,background=false){
  if(!selection||state.book?.id!==selection.bookID||state.generation!==selection.generation)return false;
  return changeCover({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({asset:selection.asset,background})});
}

function renderReader(){
  const root=$('reader');root.replaceChildren();root.scrollTop=0;
  if(state.facsimile.has(state.page)){const image=document.createElement('img');image.className='facsimile-image';image.src=bookURL(`/pages/${state.page}.png`);image.alt=`Original page ${state.page}`;root.append(image);return;}
  const blocks=pageBlocks();if(!blocks.length){const empty=document.createElement('p');empty.className='empty-page';empty.textContent=isPDF()?'No text extracted. Keep this page as an image to include it.':'No text extracted.';root.append(empty);return;}
  for(const block of blocks){if(state.editing){root.append(editorFor(block));continue;}let element;
    if(block.kind==='image'){element=document.createElement('figure');element.append(imageFor(block));if(block.text){const caption=document.createElement('figcaption');caption.textContent=block.text;element.append(caption);}}
    else{element=document.createElement(block.kind==='heading'?(Number(block.level)>1?'h3':'h2'):block.kind==='quote'?'blockquote':'p');if(block.kind==='list')element.className='book-list';element.textContent=block.text||'';}root.append(element);
  }
}
function editorFor(block){
  const card=document.createElement('div');card.className='edit-card';const bar=document.createElement('div');bar.className='edit-card-toolbar';
  if(block.kind==='image'){const label=document.createElement('span');label.textContent='Image';bar.append(label);}
  else{const kind=document.createElement('select');kind.setAttribute('aria-label','Block type');for(const[value,label]of[['paragraph','Paragraph'],['heading','Heading'],['list','List / verse'],['quote','Quote']]){const option=document.createElement('option');option.value=value;option.textContent=label;kind.append(option);}kind.value=block.kind;kind.addEventListener('change',()=>{block.kind=kind.value;if(kind.value==='heading')block.level=1;markChanged();});bar.append(kind);}
  const remove=document.createElement('button');remove.type='button';remove.textContent='Remove';remove.setAttribute('aria-label',`Remove ${block.kind} block`);remove.addEventListener('click',()=>{const index=state.book.blocks.findIndex(b=>b.id===block.id);if(index>=0)state.book.blocks.splice(index,1);renderPage();markChanged();announce('Block removed. Restore text to undo.');});bar.append(remove);card.append(bar);
  if(block.kind==='image')card.append(imageFor(block));else{const input=document.createElement('textarea');input.value=block.text||'';input.rows=Math.min(12,Math.max(3,Math.ceil(input.value.length/46)));input.setAttribute('aria-label',`${block.kind} text on page ${block.page||1}`);input.addEventListener('input',()=>{block.text=input.value;markChanged();});card.append(input);}return card;
}
function goPage(page){if(!state.book||!Number.isFinite(page))return;const bounds=pageBounds();state.page=Math.max(bounds.first,Math.min(bounds.last,Math.floor(page)));renderPage();}
function markChanged(){$('export-success').hidden=true;$('delivery-status').hidden=true;$('send-kindle').textContent=readerAction();}
function exportPayload(){const title=$('book-title').value.trim(),language=$('book-language').value.trim()||'en';if(!title)throw new Error('Enter a title.');if(!/^[a-zA-Z]{2,8}(?:-[a-zA-Z0-9]{1,8})*$/.test(language))throw new Error('Enter a language code such as en or fr.');return{title,author:$('book-author').value.trim(),language,blocks:state.book.blocks,facsimile_pages:[...state.facsimile].sort((a,b)=>a-b)};}
async function exportBook(){
  if(!state.book||state.coverBusy)return;const button=$('export').hidden ? $('send-kindle') : $('export');
  if(button.disabled)return;
  const label=button.textContent;
  button.disabled=true;button.textContent='Exporting…';$('error-banner').hidden=true;
  try{const payload=exportPayload();const response=await request(bookURL('/export'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});const blob=await response.blob();const url=URL.createObjectURL(blob);const link=document.createElement('a');link.href=url;link.download=`${payload.title.replace(/[<>:"/\\|?*\u0000-\u001f]/g,'').slice(0,150)||'book'}.epub`;document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);if(window.readElsewhereNative){announce('Choose where to save the EPUB.');}else{$('export-success').hidden=false;announce('EPUB downloaded.');}}
  catch(error){showError(error.message);}finally{button.disabled=false;button.textContent=label;}
}
function renderDelivery(result){
  const delivery=result.delivery||result;const area=$('delivery-status');area.hidden=false;area.classList.toggle('delivery-error',['error','uncertain'].includes(delivery.status)||delivery.ok===false);
  area.textContent=delivery.message||(delivery.status==='queued'?'Queued in Apple Mail.':delivery.status==='error'?'Sending failed.':delivery.status==='accepted'?'Accepted by your mail server.':'Delivery status is unavailable.');
  if(['queued','sent','accepted','uncertain'].includes(delivery.status))$('send-kindle').textContent='Send again';announce(area.textContent);
}
function sendPayload() {
  if (state.book.import_info?.method !== 'local_epub') return exportPayload();
  const edits = {};
  for (const [field, fallback] of [['title', 'Untitled'], ['author', ''], ['language', 'en']]) {
    const value = $('book-' + field).value.trim();
    if (value !== (state.original[field] || fallback).trim()) edits[field] = value;
  }
  if (edits.title === '') throw new Error('Enter a title.');
  if ('language' in edits) {
    edits.language ||= 'en';
    if (!/^[a-zA-Z]{2,8}(?:-[a-zA-Z0-9]{1,8})*$/.test(edits.language)) throw new Error('Enter a language code such as en or fr.');
  }
  if (JSON.stringify(state.book.blocks) !== JSON.stringify(state.original.blocks)) edits.blocks = state.book.blocks;
  return edits;
}

async function sendKindle(options={}){
  if(!state.book||state.sending||state.coverBusy)return;
  const reader=state.settings.reader || 'kindle';
  if(reader==='epub')return exportBook();
  const bookID=state.book.id,generation=state.generation;let automatic=options.automatic===true;
  const active=()=>state.generation===generation&&state.book?.id===bookID;
  state.sending=true;$('open-settings').disabled=true;updateCoverControls();const button=$('send-kindle');button.disabled=true;$('error-banner').hidden=true;
  let operation;
  try{
    const payload={...sendPayload(),reader},key=JSON.stringify(payload);
    operation=state.sendOperation;
    if(operation&&!operation.settled&&operation.submitted&&operation.key===key)automatic=operation.automatic;
    else{operation={id:automatic?`auto-${bookID}`:newSendID(),key,automatic,settled:false,submitted:false};state.sendOperation=operation;}
    const settings=await refreshSettings();
    if(!active())return;
    if((settings.reader || 'kindle')!==reader)throw new Error('Reader changed. Review the new destination and try again.');
    if(!settings.configured){if(!automatic)await openSettings('Add your Kindle address first.');return;}
    if(automatic&&settings.auto_send===false)return;
    button.textContent='Sending…';
    const body=JSON.stringify({...payload,operation_id:operation.id,automatic});
    while(active()){
      operation.submitted=true;
      const result=await(await request(`/api/books/${encodeURIComponent(bookID)}/send`,{method:'POST',headers:{'Content-Type':'application/json'},body})).json();
      if(!active())return;
      renderDelivery(result);
      if(result.status!=='in_progress'){operation.settled=true;break;}
      await new Promise(resolve=>setTimeout(resolve,650));
    }
  }catch(error){if(active())showError(error.message);}
  finally{if(active()){state.sending=false;$('open-settings').disabled=false;updateCoverControls();button.disabled=false;if(button.textContent==='Sending…')button.textContent=readerAction();}}
}
async function reset(){const previous=state.book?bookURL():null;state.generation++;resetCoverState();state.book=null;state.original=null;state.facsimile.clear();state.sourceRequest=null;state.sendOperation=null;state.sending=false;$('open-settings').disabled=false;state.busy=false;$('send-kindle').disabled=false;$('file-input').value='';$('error-banner').hidden=true;showView('welcome');window.scrollTo({top:0,behavior:'smooth'});$('article-url').focus();if(previous){try{await request(previous,{method:'DELETE'});}catch(_){}}}
function setImportTab(type){const article=type==='article';$('article-import').hidden=!article;$('pdf-import').hidden=article;for(const[id,selected]of[['article-tab',article],['pdf-tab',!article]]){$(id).setAttribute('aria-selected',String(selected));$(id).tabIndex=selected?0:-1;}}
function updateSettingsFields(){
  const reader=$('reader-choice').value;
  const kindle=reader==='kindle';
  $('kindle-fields').hidden=$('kindle-fields').disabled=!kindle;
  $('pocket-fields').hidden=$('pocket-address').disabled=reader!=='pocketbook';
  $('test-kindle').hidden=!kindle;
  const help={kobo:'Connect your Kobo by USB and tap Connect on its screen.',
              pocketbook:'Uses your default Apple Mail account.'};
  $('reader-help').hidden=!help[reader];
  $('reader-help').textContent=help[reader] || '';
  const smtp=$('delivery-method').value==='smtp';$('smtp-fields').hidden=!smtp;$('apple-mail-setup').hidden=smtp;$('mail-method-note').hidden=!smtp;
  for(const input of $('smtp-fields').querySelectorAll('input,select'))input.disabled=!smtp;
  for(const id of ['mail-sender','mail-host','mail-port','mail-username'])$(id).required=smtp;
  $('mail-password').required=smtp&&!state.settings.password_saved;
  $('mail-method-note').replaceChildren(document.createTextNode(smtp?'Add your sending address to ':'Uses your Apple Mail account. Add its sending address to '));
  const link=document.createElement('a');link.href='https://www.amazon.com/mycd';link.target='_blank';link.rel='noopener noreferrer';link.textContent='Amazon’s Approved Personal Document E-mail List';$('mail-method-note').append(link,document.createTextNode(' under Preferences → Personal Document Settings. Required once: Amazon blocks unapproved senders. After approving, send again. Check email for Amazon’s verification request; click Verify Request if asked.'));
}
function applySettings(data){
  const value=data.settings||data;state.settings=value;
  $('reader-choice').value=value.reader || 'kindle';
  $('pocket-address').value=value.pocketbook_address || '';
  $('kindle-address').value=value.kindle_address||'';$('delivery-method').value=value.method==='smtp'?'smtp':'apple_mail';
  const map={host:'mail-host',port:'mail-port',security:'mail-security',username:'mail-username',sender:'mail-sender'};for(const[key,id]of Object.entries(map))$(id).value=value[key]||(key==='port'?587:key==='security'?'starttls':'');
  setMailSender(value.mail_sender||'');
  $('mail-password').value='';$('mail-password').placeholder=value.password_saved?'Leave blank to keep saved password':'';$('password-note').textContent=value.password_saved?(value.password_storage==='keychain'?'Saved in macOS Keychain.':'Saved for this session only.'):'Stored in macOS Keychain when available.';updateSettingsFields();updateImportActions();
}
async function openSettings(message=''){$('settings-error').hidden=!message;$('settings-error').textContent=message;if(!$('settings-dialog').open)$('settings-dialog').showModal();try{applySettings(await refreshSettings());if(state.settings.kindle_address && $('reader-choice').value==='kindle' && $('delivery-method').value==='apple_mail')await refreshMailAccounts();}catch(error){$('settings-error').hidden=false;$('settings-error').textContent=error.message;}}
$('settings-form').addEventListener('submit',async event=>{
  event.preventDefault();const button=$('save-settings');if(button.disabled)return;
  const reader=$('reader-choice').value;
  const config={reader,pocketbook_address:$('pocket-address').value.trim()};
  if(reader==='kindle')Object.assign(config,{method:$('delivery-method').value,kindle_address:$('kindle-address').value.trim(),auto_send:false,mail_sender:$('apple-mail-sender').value});
  if(config.method==='smtp'){Object.assign(config,{host:$('mail-host').value.trim(),port:Number($('mail-port').value),security:$('mail-security').value,username:$('mail-username').value.trim(),sender:$('mail-sender').value.trim()});if($('mail-password').value)config.password=$('mail-password').value;}
  button.disabled=true;$('test-kindle').disabled=true;button.textContent='Saving…';$('settings-error').hidden=true;
  try{const result=await(await request('/api/settings',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(config)})).json();if(result.ok===false)throw new Error(result.message||'Could not save settings.');$('mail-password').value='';applySettings(result);markChanged();state.sendOperation=null;if(reader==='kindle' && event.submitter?.id==='test-kindle'){await sendSetupTest();}else{$('settings-dialog').close();announce('Settings saved.');}}
  catch(error){$('settings-error').hidden=false;$('settings-error').textContent=error.message;}finally{button.disabled=false;$('test-kindle').disabled=false;button.textContent='Save';}
});
$('article-form').addEventListener('submit',event=>{event.preventDefault();beginURL($('article-url').value);});
$('text-form').addEventListener('submit',async event=>{
  event.preventDefault();if(state.busy)return;const text=$('pasted-text').value.trim();if(text.length<20){showError('Paste at least 20 characters.');return;}const generation=startProgress('Preparing text…');
  try{const send=await importPreferences();const job=await(await request('/api/text',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({title:$('text-title').value.trim(),text,send_on_ready:send})})).json();if(!job.job_id)throw new Error('The import could not start.');await pollJob(job.job_id,generation);}
  catch(error){if(generation===state.generation){showView('welcome');showError(error.message);}}finally{if(generation===state.generation)state.busy=false;}
});
$('file-input').addEventListener('change',event=>beginFile(event.target.files[0]));
$('drop-zone').addEventListener('keydown',event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();$('file-input').click();}});
for(const name of ['dragenter','dragover'])$('drop-zone').addEventListener(name,event=>{event.preventDefault();event.stopPropagation();$('drop-zone').classList.add('dragging');});
for(const name of ['dragleave','drop'])$('drop-zone').addEventListener(name,event=>{event.preventDefault();event.stopPropagation();$('drop-zone').classList.remove('dragging');});
$('drop-zone').addEventListener('drop',event=>{if(event.dataTransfer.files.length>1){showError('Choose one file at a time.');return;}beginFile(event.dataTransfer.files[0]);});
window.addEventListener('dragover',event=>event.preventDefault());window.addEventListener('drop',event=>event.preventDefault());
for(const type of ['article','pdf']){$(`${type}-tab`).addEventListener('click',()=>setImportTab(type));$(`${type}-tab`).addEventListener('keydown',event=>{if(['ArrowLeft','ArrowRight'].includes(event.key)){event.preventDefault();const next=type==='article'?'pdf':'article';setImportTab(next);$(`${next}-tab`).focus();}});}
$('try-sample').addEventListener('click',beginSample);$('dismiss-error').addEventListener('click',()=>$('error-banner').hidden=true);$('previous-page').addEventListener('click',()=>goPage(state.page-1));$('next-page').addEventListener('click',()=>goPage(state.page+1));$('page-number').addEventListener('change',event=>goPage(Number(event.target.value)));$('page-number').addEventListener('keydown',event=>{if(event.key==='Enter')goPage(Number(event.target.value));});
$('font-size').addEventListener('input',event=>document.documentElement.style.setProperty('--preview-size',`${event.target.value}px`));$('toggle-edit').addEventListener('click',()=>{state.editing=!state.editing;$('toggle-edit').textContent=state.editing?'Done':'Edit text';$('toggle-edit').setAttribute('aria-pressed',String(state.editing));renderPage();});$('preserve-page').addEventListener('change',event=>{if(event.target.checked)state.facsimile.add(state.page);else state.facsimile.delete(state.page);markChanged();renderPage();});
$('restore-page').addEventListener('click',()=>{if(isPDF()){const restored=clone(state.original.blocks.filter(block=>Number(block.page||1)===state.page));state.book.blocks=[...state.book.blocks.filter(block=>Number(block.page)<state.page),...restored,...state.book.blocks.filter(block=>Number(block.page)>state.page)];}else state.book.blocks=clone(state.original.blocks);renderPage();markChanged();announce('Original extracted text restored.');});
$('book-title').addEventListener('input',()=>{$('book-heading').textContent=$('book-title').value||'Untitled';markChanged();scheduleCoverPreview();});$('book-author').addEventListener('input',()=>{markChanged();scheduleCoverPreview();});$('book-language').addEventListener('input',markChanged);$('export').addEventListener('click',exportBook);$('new-book').addEventListener('click',reset);$('source-choice-back').addEventListener('click',reset);$('source-image').addEventListener('error',()=>{$('source-image').hidden=true;$('source-error').hidden=false;});
$('choose-cover').addEventListener('click',()=>$('cover-file').click());$('cover-file').addEventListener('change',event=>chooseCoverFile(event.target.files[0]));$('reset-cover').addEventListener('click',resetCover);$('find-cover').addEventListener('click',openCoverSearch);$('close-cover-dialog').addEventListener('click',()=>$('cover-dialog').close());$('cover-dialog').addEventListener('close',()=>{state.coverSearchSerial++;});$('cover-search-form').addEventListener('submit',event=>{event.preventDefault();searchCovers();});
$('reader-choice').addEventListener('change',updateSettingsFields);
$('open-settings').addEventListener('click',()=>openSettings());$('close-settings').addEventListener('click',()=>$('settings-dialog').close());$('settings-dialog').addEventListener('close',()=>$('mail-password').value='');$('delivery-method').addEventListener('change',updateSettingsFields);$('mail-security').addEventListener('change',()=>{$('mail-port').value=$('mail-security').value==='ssl'?465:587;});$('send-kindle').addEventListener('click',sendKindle);
function setTheme(dark){document.documentElement.dataset.theme=dark?'dark':'light';$('theme-toggle').textContent=dark?'Light':'Dark';$('theme-toggle').setAttribute('aria-label',`Switch to ${dark?'light':'dark'} theme`);try{localStorage.setItem('readelsewhere-theme',dark?'dark':'light');}catch(_){}}
$('theme-toggle').addEventListener('click',()=>setTheme(document.documentElement.dataset.theme!=='dark'));try{setTheme(localStorage.getItem('readelsewhere-theme')==='dark');}catch(_){setTheme(false);}
(async()=>{try{const health=await(await request('/api/health')).json();$('ocr-status').textContent=health.ocr_available?'':'OCR unavailable; scanned pages will remain images.';if(!health.ocr_available){$('ocr').checked=false;$('ocr').disabled=true;}}catch(_){$('ocr-status').textContent='The local server is unavailable.';}})();
refreshSettings().catch(()=>updateImportActions());
updateSettingsFields();


$('enlarge-cover').addEventListener('click',()=>{
  const cover=$('cover-preview');
  if(!state.book||cover.hidden||cover.getAttribute('aria-busy')==='true')return;
  const large=$('large-cover-image');large.src=cover.src;large.alt=cover.alt;
  if(!$('cover-lightbox').open)$('cover-lightbox').showModal();
});
$('close-cover-lightbox').addEventListener('click',()=>$('cover-lightbox').close());
$('cover-lightbox').addEventListener('click',event=>{
  if(event.target!==$('cover-lightbox'))return;
  const box=event.currentTarget.getBoundingClientRect();
  if(event.clientX<box.left||event.clientX>box.right||event.clientY<box.top||event.clientY>box.bottom)event.currentTarget.close();
});
$('cover-lightbox').addEventListener('close',()=>{
  $('large-cover-image').removeAttribute('src');
  if(state.book)$('enlarge-cover').focus();
});

function setMailSender(address){
  const select=$('apple-mail-sender');
  if(address&&![...select.options].some(option=>option.value===address)){
    const option=document.createElement('option');option.value=address;option.textContent=address;select.append(option);
  }
  select.value=address;select.hidden=false;
  $('approved-sender').textContent=address||'your sending address';
}
$('apple-mail-sender').addEventListener('change',()=>{
  $('approved-sender').textContent=$('apple-mail-sender').value||'your sending address';
});
async function refreshMailAccounts(){
  const button=$('connect-mail'),status=$('mail-connect-status');button.disabled=true;status.textContent='Connecting… Allow access to Mail if macOS asks.';
  try{
    const result=await(await request('/api/mail-accounts',{method:'POST'})).json();
    const previous=$('apple-mail-sender').value;$('apple-mail-sender').replaceChildren();
    const automatic=document.createElement('option');automatic.value='';automatic.textContent='Apple Mail default';$('apple-mail-sender').append(automatic);
    for(const address of result.addresses){const option=document.createElement('option');option.value=address;option.textContent=address;$('apple-mail-sender').append(option);}
    setMailSender(previous);
    status.textContent='Choose an account, then save. Use an address approved by Amazon.';
  }catch(error){status.textContent=error.message;}finally{button.disabled=false;}
}
$('connect-mail').addEventListener('click',refreshMailAccounts);
let setupTest=null;
async function sendSetupTest(){
  const message=$('settings-error');message.hidden=false;message.textContent='Preparing a test reading copy…';
  const key=JSON.stringify([state.settings.kindle_address,state.settings.method,state.settings.mail_sender,state.settings.sender]);
  if(!setupTest||setupTest.key!==key){
    const job=await(await request('/api/text',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({title:'Your Kindle is connected',text:'This is your Read Elsewhere delivery test. If you can read this on your Kindle, setup is complete. You can now paste a link into Read Elsewhere and send it directly to your Kindle.',send_on_ready:false})})).json();
    setupTest={key,job:job.job_id,operation:newSendID()};
  }
  for(let attempt=0;attempt<100;attempt++){
    const job=await(await request(`/api/jobs/${encodeURIComponent(setupTest.job)}`)).json();
    if(job.status==='error')throw new Error(job.error||'Could not prepare the test.');
    if(job.status==='complete'){
      message.textContent='Sending the test to your Kindle…';
      const result=await(await request(`/api/books/${encodeURIComponent(job.book_id)}/send`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({operation_id:setupTest.operation})})).json();
      if(result.status==='in_progress'){await new Promise(resolve=>setTimeout(resolve,650));continue;}
      if(!result.ok){if(result.status==='error')setupTest=null;throw new Error(result.message);}
      message.textContent='Test handed off for delivery. Check your Kindle in a few minutes. If Amazon emails a verification request, approve it. Your settings are saved.';return;
    }
    await new Promise(resolve=>setTimeout(resolve,650));
  }
  throw new Error('The test is still processing. Check Mail’s Outbox before trying again.');
}

window.addEventListener('native-export',event=>{
  if(event.detail==='saved'){$('export-success').firstElementChild.textContent='EPUB saved.';$('export-success').hidden=false;announce('EPUB saved.');}
  else if(event.detail==='failed'){showError('The EPUB could not be saved. Try exporting again.');}
  else{$('export-success').hidden=true;announce('Export cancelled.');}
});

$('paste-cover').addEventListener('click',pasteCover);
for(const id of ['cover-section','cover-lightbox']){
  $(id).addEventListener('paste',pasteCoverEvent);
  $(id).addEventListener('keydown',event=>{
    if((event.metaKey||event.ctrlKey)&&event.key.toLowerCase()==='v'&&window.webkit?.messageHandlers?.pasteCover){event.preventDefault();pasteCover();}
  });
}
$('cover-section').addEventListener('click',event=>{if(event.target===$('cover-section'))$('cover-section').focus();});
window.addEventListener('native-cover-paste',async event=>{
  const d=event.detail||{};
  if(state.book?.id!==d.bookID||state.generation!==d.generation)return;
  if(d.error){showError(d.error);return;}
  const bytes=Uint8Array.from(atob(d.data),c=>c.charCodeAt(0));
  if(await chooseCoverFile(new Blob([bytes],{type:'image/png'})))$('cover-lightbox').close();
});

$('image-use-cover').addEventListener('click',async()=>{const selection=imageMenuSelection;closeImageMenu();await usePreviewImage(selection);selection?.image.focus();});
document.addEventListener('pointerdown',event=>{if(!$('image-menu').contains(event.target))closeImageMenu();});
document.addEventListener('keydown',event=>{if(event.key==='Escape'&&!$('image-menu').hidden){const image=imageMenuSelection?.image;closeImageMenu();image?.focus();}});
window.addEventListener('scroll',closeImageMenu,true);
window.addEventListener('resize',closeImageMenu);
window.addEventListener('blur',closeImageMenu);

$('image-use-background').addEventListener('click',async()=>{const selection=imageMenuSelection;closeImageMenu();await usePreviewImage(selection,true);selection?.image.focus();});
