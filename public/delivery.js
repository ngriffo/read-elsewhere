const storageKey = 'readelsewhere.kindle';
const scopes = ['Mail.Send'];
let savedAddress = '';
let mail;
try { savedAddress = localStorage.getItem(storageKey) || ''; } catch {}
el('address').value = savedAddress;
if (savedAddress) el('openSettings').textContent = 'Kindle settings';
el('preferences').onsubmit = event => {
  event.preventDefault();
  const next = el('address').value.trim();
  if (!/^[^\s@]+@(?:free\.)?kindle\.com$/i.test(next)) {
    el('status').textContent = 'Enter your @kindle.com address.';
    return;
  }
  savedAddress = next;
  try {
    localStorage.setItem(storageKey, next);
    el('status').textContent = 'Kindle address saved on this device.';
  } catch { el('status').textContent = 'Address saved for this visit.'; }
  el('settings').close();
  el('openSettings').textContent = 'Kindle settings';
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
  el('connect').hidden = false;
}
const appleMobile = /iPhone|iPad|iPod/.test(navigator.userAgent) ||
  (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
if (appleMobile) {
  el('iphoneSetup').hidden = false;
  el('preferences').hidden = true;
  el('openSettings').textContent = 'Kindle setup';
} else {
  initializeMail().catch(() => {});
}
el('connect').onclick = async () => {
  try {
    const result = await mail.loginPopup({scopes, prompt:'select_account'});
    mail.setActiveAccount(result.account);
    el('status').textContent = 'Connected '+result.account.username+'.';
  } catch { el('status').textContent = 'Hotmail connection was not completed.'; }
};
el('send').onclick = async () => {
  if (!attachment) return;
  if (appleMobile) {
    if (!navigator.canShare?.({files:[attachment]})) {
      el('hint').textContent = 'Save the EPUB, then share it from Files to the Send EPUB to Kindle shortcut.';
      return;
    }
    el('hint').textContent = 'Choose Send EPUB to Kindle. First time? Add the shortcut in Kindle setup.';
    try {
      await navigator.share({files:[attachment]});
    } catch (error) {
      if (error.name !== 'AbortError') el('status').textContent = 'Save the EPUB and share it from Files.';
    }
    return;
  }
  if (!savedAddress) {
    el('settings').showModal();
    el('address').focus();
    el('status').textContent = 'Save your Kindle address, then tap Send to Kindle.';
    return;
  }
  const file = attachment;
  const recipient = savedAddress;
  if (!mail || file.size >= 2900000) {
    let copied = false;
    try { await navigator.clipboard.writeText(recipient); copied = true; } catch {}
    const destination = copied ? 'paste your copied Kindle address' : 'enter '+recipient;
    el('hint').textContent = navigator.canShare?.({files:[file]})
      ? 'Tap Share EPUB → Mail, then '+destination+' and send.'
      : 'Tap Save EPUB, attach it in Mail, then '+destination+' and send.';
    el('status').textContent = '';
    return;
  }
  el('send').disabled = true;
  el('back').disabled = true;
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
    el('status').textContent = submitted ? 'Send unconfirmed. Check Sent Items before retrying.' : 'Connect Hotmail in Kindle settings and try again.';
  } finally { el('back').disabled = false; }
};
