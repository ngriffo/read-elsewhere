"""Reader preferences and delivery using an existing mail account."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from delivery import DeliveryError, MAX_ATTACHMENT_BYTES, load_settings, save_settings, send_epub


def _address(value):
    value = str(value or '').strip()
    if not re.fullmatch(r'[A-Za-z0-9.!#$%&\x27*+/=?^_`{|}~-]+@(?:free\.)?kindle\.com', value, re.I):
        raise DeliveryError('Enter your Kindle’s @kindle.com address.')
    return value


def pocketbook_address(value):
    address = str(value or '').strip()
    if not re.fullmatch(r'[A-Za-z0-9._+-]+@pbsync\.com', address, re.I):
        raise DeliveryError('Enter your Send-to-PocketBook address ending in @pbsync.com.')
    return address


def _saved(directory):
    try:
        saved = json.loads((directory / 'kindle.json').read_text())
    except (OSError, ValueError):
        saved = {}
    if not isinstance(saved, dict):
        saved = {}
    return saved


def get_preferences(directory, include_password=False):
    directory = Path(directory)
    saved = _saved(directory)
    reader = saved.get('reader', 'kindle')
    smtp = load_settings(directory, include_password=include_password and reader == 'kindle')
    method = saved.get('method', 'smtp' if smtp.get('host') else 'apple_mail')
    return {**smtp, 'reader': reader, 'pocketbook_address': saved.get('pocketbook_address', ''),
            'method': method, 'kindle_address': saved.get('kindle_address', smtp.get('kindle_address', '')),
            'mail_sender': saved.get('mail_sender', ''),
            'auto_send': False,
            'password_saved': smtp.get('password_configured', False),
            'configured': reader != 'kindle' or bool(saved.get('kindle_address') or smtp.get('kindle_address'))}


def save_preferences(directory, data):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    reader = data.get('reader', 'kindle')
    if reader not in ('kindle', 'kobo', 'pocketbook', 'books', 'epub'):
        raise DeliveryError('Choose a reader.')
    saved = _saved(directory)
    if reader == 'kindle':
        settings = _kindle_settings(directory, data)
        if saved.get('pocketbook_address'):
            settings['pocketbook_address'] = saved['pocketbook_address']
    else:
        settings = {**saved, 'reader': reader, 'auto_send': False}
        if reader == 'pocketbook':
            settings['pocketbook_address'] = pocketbook_address(data.get('pocketbook_address'))
    fd, name = tempfile.mkstemp(prefix='.kindle-', dir=str(directory))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w') as stream:
            json.dump(settings, stream)
        os.replace(name, directory / 'kindle.json')
    finally:
        if os.path.exists(name):
            os.unlink(name)
    return get_preferences(directory)


def _kindle_settings(directory, data):
    method = data.get('method', 'apple_mail')
    if method not in ('apple_mail', 'smtp'):
        raise DeliveryError('Choose Apple Mail or an outgoing email server.')
    address = _address(data.get('kindle_address'))
    if method == 'smtp':
        save_settings(directory, {**data, 'kindle_address': address})
    settings = {'method': method, 'kindle_address': address, 'auto_send': False}
    sender = str(data.get('mail_sender', '') or '').strip()
    if sender:
        if not re.fullmatch(r'[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+', sender) or len(sender) > 254:
            raise DeliveryError('Choose a valid sending email address.')
        settings['mail_sender'] = sender
    return settings


ACCOUNTS_SCRIPT = '''tell application "Mail"
    set addresses to ""
    repeat with mailAccount in accounts
        if enabled of mailAccount then
            set accountAddresses to get email addresses of mailAccount
            repeat with accountAddress in accountAddresses
                set addresses to addresses & ((contents of accountAddress) as text) & linefeed
            end repeat
        end if
    end repeat
    return addresses
end tell
'''


def mail_accounts():
    """Read only sending addresses, on an explicit setup action; never read messages."""
    if sys.platform != 'darwin':
        raise DeliveryError('Apple Mail requires a Mac. Use SMTP under Advanced instead.')
    try:
        result = subprocess.run(['/usr/bin/osascript', '-'], input=ACCOUNTS_SCRIPT,
                                text=True, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        raise DeliveryError('Open Apple Mail and finish account setup, then try Connect Apple Mail again.') from None
    if result.returncode:
        if '-1743' in (result.stderr or ''):
            raise DeliveryError('Allow this app to control Mail in System Settings → Privacy & Security → Automation, then connect again.')
        raise DeliveryError('Could not read Mail accounts: ' + (result.stderr or 'Unknown Mail error').strip()[:300])
    addresses = list(dict.fromkeys(value.strip() for value in result.stdout.splitlines()
                                  if re.fullmatch(r'[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+', value.strip())))
    if not addresses:
        raise DeliveryError('No sending accounts found. Add an account in Apple Mail → Add Account, then connect again.')
    return addresses


MAIL_SCRIPT = '''on run args
    set destination to item 1 of args
    set bookTitle to item 2 of args
    set senderAddress to item 3 of args
    set bookPath to item 4 of args
    tell application "Mail"
        if (count of accounts) is 0 then error "READELSEWHERE_NO_ACCOUNT"
        set outgoingBook to make new outgoing message with properties {subject:bookTitle, content:"Your reading copy from Read Elsewhere." & return & return, visible:false}
        try
            tell outgoingBook
                if senderAddress is not "" then set sender to senderAddress
                make new to recipient at end of to recipients with properties {address:destination}
                tell content
                    make new attachment with properties {file name:(POSIX file bookPath)} at after last paragraph
                end tell
            end tell
            if not (send outgoingBook) then error "READELSEWHERE_SEND_FAILED"
        on error errorMessage number errorNumber
            try
                delete outgoingBook
            end try
            error errorMessage number errorNumber
        end try
    end tell
    return "queued"
end run
'''


def send_with_mail(payload, filename, title, preferences):
    if sys.platform != 'darwin':
        raise DeliveryError('Apple Mail delivery is available on macOS. Choose an outgoing email server in Advanced setup.')
    pocketbook = preferences.get('reader') == 'pocketbook'
    destination = pocketbook_address(preferences.get('pocketbook_address')) if pocketbook else _address(preferences.get('kindle_address'))
    if len(payload) > MAX_ATTACHMENT_BYTES:
        raise DeliveryError('This EPUB is too large to email. Save it and transfer it by USB.')
    title = re.sub(r'[\x00-\x1f]', ' ', str(title))[:500] or 'Your book'
    safe_name = Path(filename).name
    if not safe_name.lower().endswith('.epub'):
        safe_name = 'book.epub'
    # Mail copies the attachment into its outgoing message before `send` returns.
    with tempfile.TemporaryDirectory(prefix='readelsewhere-mail-') as folder:
        attachment = Path(folder) / safe_name
        attachment.write_bytes(payload)
        try:
            result = subprocess.run(['/usr/bin/osascript', '-', destination, title, preferences.get('mail_sender', ''), str(attachment)],
                                    input=MAIL_SCRIPT, text=True, capture_output=True, timeout=60)
        except subprocess.TimeoutExpired:
            raise DeliveryError('Mail did not finish in time. Check its Outbox before sending again to avoid a duplicate.') from None
        except OSError:
            raise DeliveryError('Apple Mail could not be opened. Check that Mail is installed, or use Advanced email setup.') from None
    if result.returncode:
        error = result.stderr or ''
        if '-1743' in error:
            raise DeliveryError('Allow Read Elsewhere to control Mail in macOS System Settings → Privacy & Security → Automation, then send again.')
        if 'READELSEWHERE_NO_ACCOUNT' in error:
            raise DeliveryError('Add your email account to Apple Mail once, then send again. No separate Read Elsewhere email password is needed.')
        raise DeliveryError('Mail could not send the book. Check your Mail account and Outbox, or use Advanced email setup.')
    device = 'PocketBook' if pocketbook else 'Kindle'
    return {'status': 'queued', 'method': 'apple_mail', 'message': f'Queued in Apple Mail for your {device}.'}


def deliver(payload, filename, title, directory):
    preferences = get_preferences(directory, include_password=True)
    if preferences.get('reader') == 'pocketbook':
        return send_with_mail(payload, filename, title, {**preferences, 'mail_sender': ''})
    if preferences.get('reader', 'kindle') != 'kindle':
        raise DeliveryError('Choose an email reader in Settings.')
    if preferences.get('method') == 'smtp':
        return send_epub(payload, filename, title, preferences)
    return send_with_mail(payload, filename, title, preferences)
