const el = id => document.getElementById(id);
let attachment, downloadURL, busy = false;
function tab(files) {
  el('urlPanel').hidden = files;
  el('upload').hidden = !files;
  el('urlTab').setAttribute('aria-pressed', String(!files));
  el('fileTab').setAttribute('aria-pressed', String(files));
}
el('urlTab').onclick = () => tab(false);
el('fileTab').onclick = () => tab(true);
function review(file, title, author, preview, cover) {
  attachment = file;
  const image = el('bookCover');
  image.hidden = !cover;
  if (cover) image.src = 'data:image/jpeg;base64,' + cover;
  else image.removeAttribute('src');
  downloadURL = URL.createObjectURL(file);
  el('save').href = downloadURL;
  el('save').download = file.name;
  el('title').textContent = title;
  el('author').textContent = author || '';
  el('preview').textContent = preview || '';
  const canShare = navigator.canShare?.({files:[file]});
  el('share').hidden = !canShare;
  el('hint').textContent = '';
  el('send').disabled = false;
  el('home').hidden = true;
  el('review').hidden = false;
}
async function prepare(file) {
  if (busy) return;
  el('status').textContent = '';
  if (file && /\.epub$/i.test(file.name)) {
    review(file, file.name, '', 'Original EPUB');
    return;
  }
  busy = true;
  el('status').textContent = 'Preparing…';
  try {
    if (file && file.size > 4000000) throw Error('Choose a document under 4 MB, or use the Mac app.');
    const response = await fetch('/api/prepare' + (file ? '?name='+encodeURIComponent(file.name) : ''), {
      method:'POST', headers:{'Content-Type':file ? 'application/octet-stream' : 'application/json'},
      body:file || JSON.stringify({url:el('article-url').value})
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw Error(data.error || 'This source could not be prepared. Try the Mac app.');
    const bytes = Uint8Array.from(atob(data.epub), ch => ch.charCodeAt(0));
    review(new File([bytes], data.filename, {type:'application/epub+zip'}),data.title,data.author,data.preview,data.cover);
    el('status').textContent = '';
  } catch (error) { el('status').textContent = error.message; }
  finally { busy = false; }
}
el('link').onsubmit = event => {event.preventDefault(); prepare();};
el('file').onchange = event => {if (event.target.files.length) prepare(event.target.files[0]);};
el('upload').ondragover = event => event.preventDefault();
el('upload').ondrop = event => {event.preventDefault(); if(event.dataTransfer.files.length) prepare(event.dataTransfer.files[0]);};
el('share').onclick = async () => {
  try {await navigator.share({files:[attachment]});}
  catch(error) {if(error.name !== 'AbortError') el('status').textContent = 'Use Save EPUB, then share the saved file.';}
};
el('back').onclick = () => {
  URL.revokeObjectURL(downloadURL); attachment = null;
  el('file').value = ''; el('review').hidden = true; el('home').hidden = false; el('status').textContent = '';
};

el('sample').onclick = () => {
  if (busy) return;
  tab(false);
  el('article-url').value = 'http://www.lynchnet.com/lh/lhpremiere.html';
  prepare();
};
el('pasteForm').onsubmit = event => {
  event.preventDefault();
  const title = el('pasteTitle').value.trim() || 'Pasted text';
  prepare(new File([el('pasteBody').value], title + '.txt', {type:'text/plain'}));
};
function setTheme(dark) {
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  el('theme').textContent = dark ? 'Light' : 'Dark';
}
let initialDark = matchMedia('(prefers-color-scheme: dark)').matches;
try {
  const saved = localStorage.getItem('readelsewhere.theme');
  if (saved) initialDark = saved === 'dark';
} catch {}
setTheme(initialDark);
el('theme').onclick = () => {
  setTheme(document.documentElement.dataset.theme !== 'dark');
  try { localStorage.setItem('readelsewhere.theme', document.documentElement.dataset.theme); } catch {}
};
el('openSettings').onclick = () => el('settings').showModal();
el('closeSettings').onclick = () => el('settings').close();
