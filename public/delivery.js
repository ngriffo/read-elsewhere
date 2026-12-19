const scopes = ['Mail.Send'];
const appleMobile = /iPhone|iPad|iPod/.test(navigator.userAgent) ||
  (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
const labels = {kindle:'Send to Kindle', kobo:'Send to Kobo', pocketbook:'Send to PocketBook',
                books:'Open in Apple Books', epub:'Save EPUB'};
const help = {
  kindle: 'Choose Kindle in the share sheet.',
  kobo: 'Save to your linked Kobo cloud folder or copy the EPUB to your Kobo by USB.',
  pocketbook: 'Choose PocketBook in the share sheet or email the EPUB to your @pbsync.com address.',
  books: 'Choose Books in the share sheet or open the downloaded EPUB in Books.',
  epub: ''
};
const choice = el('reader-choice');
let reader = 'kindle';
let mail;
const addresses = {kindle:'', pocketbook:''};
try {
  const saved = localStorage.getItem('readelsewhere.reader');
  if (Object.hasOwn(labels, saved)) reader = saved;
  for (const key of Object.keys(addresses)) {
    addresses[key] = localStorage.getItem('readelsewhere.'+key) || '';
  }
} catch {}

function readerFields() {
  const target = choice.value;
  const kindle = target === 'kindle';
  const email = !appleMobile && (kindle || target === 'pocketbook');
  el('mail-fields').hidden = el('address').disabled = !email;
  el('address').value = addresses[target] || '';
  el('address').placeholder = kindle ? 'name@kindle.com' : 'name@pbsync.com';
  el('address').setCustomValidity('');
  el('connect').hidden = !mail || !email;
  el('reader-help').textContent = email ? 'Optional for email delivery.' : help[target];
}
function updateReaderAction() {
  el('send').textContent = labels[reader];
  el('save').hidden = reader === 'epub';
  el('hint').textContent = '';
  el('send').disabled = false;
  const usesShare = reader !== 'epub' && (appleMobile || !addresses[reader]);
  el('share').hidden = usesShare || !attachment || !navigator.canShare?.({files:[attachment]});
}
el('openSettings').onclick = () => {
  choice.value = reader;
  readerFields();
  el('settings').showModal();
};
choice.onchange = readerFields;
el('address').oninput = () => el('address').setCustomValidity('');
el('preferences').onsubmit = event => {
  event.preventDefault();
  const target = choice.value;
  const address = el('address').value.trim();
  if (!el('address').disabled) {
    const valid = target === 'kindle' ? /^[^\s@]+@(?:free\.)?kindle\.com$/i : /^[^\s@]+@pbsync\.com$/i;
    if (address && !valid.test(address)) {
      el('address').setCustomValidity('Enter a valid '+el('address').placeholder+' address.');
      el('address').reportValidity();
      return;
    }
    addresses[target] = address;
  }
  reader = target;
  try {
    if (!el('address').disabled) localStorage.setItem('readelsewhere.'+reader, address);
    localStorage.setItem('readelsewhere.reader', reader);
    el('status').textContent = '';
  } catch { el('status').textContent = 'Settings saved for this visit.'; }
  updateReaderAction();
  el('settings').close();
};
async function initializeMail() {
  const config = await (await fetch('/api/mail-config')).json();
  if (!config.clientId) return;
  await new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = '/vendor/msal.js';
    script.onload = resolve;
    script.onerror = reject;
    document.head.append(script);
  });
  const client = new msal.PublicClientApplication({
    auth:{clientId:config.clientId, authority:'https://login.microsoftonline.com/consumers',
          redirectUri:location.origin+'/mail-callback.html'},
    cache:{cacheLocation:'localStorage'}
  });
  await client.initialize();
  mail = client;
  if (el('settings').open) el('connect').hidden = el('address').disabled;
}
if (!appleMobile) initializeMail().catch(() => {});
el('connect').onclick = async () => {
  try {
    const result = await mail.loginPopup({scopes, prompt:'select_account'});
    mail.setActiveAccount(result.account);
    el('status').textContent = 'Connected '+result.account.username+'.';
  } catch { el('status').textContent = 'Hotmail connection was not completed.'; }
};
el('send').onclick = async () => {
  if (!attachment) return;
  const file = attachment;
  const recipient = addresses[reader];
  if (reader === 'epub') {
    el('save').click();
    return;
  }
  if (appleMobile || !recipient) {
    if (navigator.canShare?.({files:[file]})) {
      el('hint').textContent = help[reader];
      await el('share').onclick();
    } else {
      el('save').click();
      el('hint').textContent = reader === 'kindle' ? 'Upload the EPUB at amazon.com/sendtokindle.' : help[reader];
    }
    return;
  }
  if (!mail || file.size >= 2900000) {
    let copied = false;
    try { await navigator.clipboard.writeText(recipient); copied = true; } catch {}
    const destination = copied ? 'paste your copied reader address' : 'enter '+recipient;
    el('hint').textContent = navigator.canShare?.({files:[file]})
      ? 'Tap Share EPUB → Mail, then '+destination+' and send.'
      : 'Tap Save EPUB, attach it in Mail, then '+destination+' and send.';
    el('status').textContent = '';
    return;
  }
  el('send').disabled = true;
  el('back').disabled = el('openSettings').disabled = true;
  let submitted = false;
  try {
    let account = mail.getActiveAccount();
    if (!account) {
      const result = await mail.loginPopup({scopes});
      account = result.account;
      mail.setActiveAccount(account);
    }
    let token;
    try { token = await mail.acquireTokenSilent({scopes,account}); }
    catch { token = await mail.acquireTokenPopup({scopes,account}); }
    const contentBytes = await new Promise((resolve,reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result.split(',')[1]);
      reader.onerror = reject;
      reader.readAsDataURL(file);
    });
    submitted = true;
    const response = await fetch('https://graph.microsoft.com/v1.0/me/sendMail', {
      method:'POST',headers:{Authorization:'Bearer '+token.accessToken,'Content-Type':'application/json'},
      body:JSON.stringify({message:{subject:file.name,body:{contentType:'Text',content:''},
        toRecipients:[{emailAddress:{address:recipient}}],
        attachments:[{'@odata.type':'#microsoft.graph.fileAttachment',name:file.name,
          contentType:'application/epub+zip',contentBytes}]}})
    });
    if (response.status !== 202) throw Error();
    el('status').textContent = 'Hotmail accepted the EPUB for '+recipient+'.';
  } catch {
    el('send').disabled = false;
    el('status').textContent = submitted ? 'Send unconfirmed. Check Sent Items before retrying.' : 'Connect Hotmail in Settings and try again.';
  } finally { el('back').disabled = el('openSettings').disabled = false; }
};
