"""Apple Mail integration is mocked throughout; no Mail, Keychain, or SMTP use."""
import json
from pathlib import Path
import stat
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import mail_delivery as md


@pytest.fixture(autouse=True)
def isolate_mail(monkeypatch):
    monkeypatch.setattr(md.sys, 'platform', 'darwin')
    monkeypatch.setattr(md, 'load_settings', MagicMock(return_value={}))
    monkeypatch.setattr(md, 'save_settings', MagicMock())
    monkeypatch.setattr(md, 'send_epub', MagicMock(side_effect=AssertionError('Unmocked SMTP call')))
    monkeypatch.setattr(md.subprocess, 'run', MagicMock(side_effect=AssertionError('Unmocked Apple Mail call')))


def test_single_address_setup_defaults_to_apple_mail_and_private_file(tmp_path):
    directory = tmp_path / 'config'
    initial = md.get_preferences(directory)
    assert initial['method'] == 'apple_mail' and initial['configured'] is False
    saved = md.save_preferences(directory, {'kindle_address': 'reader@kindle.com'})
    assert saved['method'] == 'apple_mail' and saved['configured'] is True
    assert saved['kindle_address'] == 'reader@kindle.com'
    path = directory / 'kindle.json'
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    stored = json.loads(path.read_text())
    assert set(stored) == {'method', 'kindle_address', 'auto_send'}
    md.save_settings.assert_not_called()
    md.subprocess.run.assert_not_called()


@pytest.mark.parametrize('address', ['reader@example.org', 'reader@kindle.com\nBcc:intruder@example.org', 'reader@kindle.com.evil.org', ''])
def test_invalid_or_injected_addresses_are_rejected(tmp_path, address):
    with pytest.raises(md.DeliveryError):
        md.save_preferences(tmp_path, {'kindle_address': address})
    md.subprocess.run.assert_not_called()


def test_smtp_remains_explicit_optional_method(monkeypatch, tmp_path):
    supplied = {'method': 'smtp', 'kindle_address': 'reader@kindle.com', 'host': 'smtp.example.org', 'password': 'private-test-secret'}
    md.save_preferences(tmp_path, supplied)
    md.save_settings.assert_called_once()
    assert md.save_settings.call_args.args[1]['password'] == 'private-test-secret'
    assert 'private-test-secret' not in (tmp_path / 'kindle.json').read_text()
    monkeypatch.setattr(md, 'get_preferences', lambda *a, **kw: supplied)
    smtp = MagicMock(return_value={'status': 'accepted'})
    apple = MagicMock(side_effect=AssertionError('Wrong delivery transport'))
    monkeypatch.setattr(md, 'send_epub', smtp)
    monkeypatch.setattr(md, 'send_with_mail', apple)
    assert md.deliver(b'epub', 'book.epub', 'Book', tmp_path)['status'] == 'accepted'
    smtp.assert_called_once()


def test_title_and_filename_are_arguments_never_apple_script_source(monkeypatch):
    title = 'Book" & do shell script "touch /tmp/not-run"\nSecond line'
    seen = {}
    def run(args, **kwargs):
        seen['args'] = args
        seen['kwargs'] = kwargs
        attachment = Path(args[-1])
        assert attachment.name == 'book.epub'
        assert attachment.read_bytes() == b'EPUB test bytes'
        assert '\n' not in args[3]
        assert kwargs['input'] == md.MAIL_SCRIPT
        assert title not in kwargs['input']
        assert kwargs.get('shell', False) is False
        return SimpleNamespace(returncode=0, stdout='queued', stderr='')
    monkeypatch.setattr(md.subprocess, 'run', run)
    result = md.send_with_mail(b'EPUB test bytes', '../../book.epub', title, {'kindle_address': 'reader@kindle.com'})
    assert seen['args'][:3] == ['/usr/bin/osascript', '-', 'reader@kindle.com']
    assert not Path(seen['args'][-1]).exists()
    assert result['status'] == 'queued' and result['method'] == 'apple_mail'


@pytest.mark.parametrize('stderr,expected', [
    ('secret-account@example.org private token permission (-1743)', 'Automation'),
    ('READELSEWHERE_NO_ACCOUNT private token', 'Add your email account'),
    ('Unknown private token', 'Mail could not send'),
])
def test_mail_failures_are_actionable_without_server_details(monkeypatch, stderr, expected):
    monkeypatch.setattr(md.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=1, stderr=stderr, stdout=''))
    with pytest.raises(md.DeliveryError) as caught:
        md.send_with_mail(b'epub', 'book.epub', 'Book', {'kindle_address': 'reader@kindle.com'})
    assert expected in str(caught.value)
    assert 'private token' not in str(caught.value) and 'secret-account' not in str(caught.value)


def test_timeout_warns_about_duplicate_send_and_cleans_attachment(monkeypatch):
    seen = []
    def timeout(args, **kwargs):
        seen.append(Path(args[-1]))
        raise subprocess.TimeoutExpired(args, 60, stderr='sensitive details')
    monkeypatch.setattr(md.subprocess, 'run', timeout)
    with pytest.raises(md.DeliveryError, match='Outbox.*duplicate') as caught:
        md.send_with_mail(b'epub', 'book.epub', 'Book', {'kindle_address': 'reader@kindle.com'})
    assert 'sensitive details' not in str(caught.value)
    assert not seen[0].exists()


def test_oversized_attachment_never_opens_mail(monkeypatch):
    monkeypatch.setattr(md, 'MAX_ATTACHMENT_BYTES', 4)
    with pytest.raises(md.DeliveryError, match='too large'):
        md.send_with_mail(b'12345', 'book.epub', 'Book', {'kindle_address': 'reader@kindle.com'})
    md.subprocess.run.assert_not_called()


def test_selected_mail_sender_persists_and_is_passed_as_argument(monkeypatch, tmp_path):
    saved = md.save_preferences(tmp_path, {'kindle_address': 'reader@kindle.com', 'mail_sender': 'reader@example.com'})
    assert saved['mail_sender'] == 'reader@example.com'
    seen = []
    def run(args, **kwargs):
        seen.append(args)
        return SimpleNamespace(returncode=0, stdout='queued', stderr='')
    monkeypatch.setattr(md.subprocess, 'run', run)
    md.send_with_mail(b'epub', 'book.epub', 'Book', saved)
    assert seen[0][-2] == 'reader@example.com'


def test_account_discovery_deduplicates_addresses_and_rejects_noise(monkeypatch):
    monkeypatch.setattr(md.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=0, stdout='a@example.com\na@example.com\ninvalid\nb@example.com\n', stderr=''))
    assert md.mail_accounts() == ['a@example.com', 'b@example.com']


@pytest.mark.parametrize('stderr,expected', [('-1743 private detail', 'Automation'), ('private detail', 'Could not read Mail')])
def test_account_discovery_failure_is_actionable(monkeypatch, stderr, expected):
    monkeypatch.setattr(md.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=1, stdout='', stderr=stderr))
    with pytest.raises(md.DeliveryError, match=expected):
        md.mail_accounts()


def test_account_discovery_empty_explains_setup(monkeypatch):
    monkeypatch.setattr(md.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=0, stdout='', stderr=''))
    with pytest.raises(md.DeliveryError, match='Add Account'):
        md.mail_accounts()


def test_sender_cannot_inject_headers(tmp_path):
    with pytest.raises(md.DeliveryError):
        md.save_preferences(tmp_path, {'kindle_address': 'reader@kindle.com', 'mail_sender': 'reader@example.com\nBcc: other@example.com'})


def test_account_route_requires_local_mutation_header(monkeypatch, tmp_path):
    import server
    from test_app import request
    lookup = MagicMock(return_value=['sender@example.com'])
    monkeypatch.setattr(server, 'mail_accounts', lookup)
    app = server.App(tmp_path)
    try:
        assert request(app, 'POST', '/api/mail-accounts')[0] == 403
        lookup.assert_not_called()
        status, body = request(app, 'POST', '/api/mail-accounts', headers={'X-ReadElsewhere': '1'})
        assert status == 200 and json.loads(body)['addresses'] == ['sender@example.com']
        lookup.assert_called_once()
    finally:
        app.close()


def test_reader_switch_preserves_addresses_and_routes_mail(tmp_path):
    md.save_preferences(tmp_path, {'kindle_address': 'first@kindle.com'})
    md.save_preferences(tmp_path, {'reader': 'pocketbook', 'pocketbook_address': 'second@pbsync.com'})
    md.subprocess.run.side_effect = None
    md.subprocess.run.return_value = SimpleNamespace(returncode=0)
    md.deliver(b'epub', 'book.epub', 'Book', tmp_path)
    assert md.subprocess.run.call_args.args[0][2] == 'second@pbsync.com'
    md.save_preferences(tmp_path, {'reader': 'kobo'})
    saved = md.get_preferences(tmp_path)
    assert saved['reader'] == 'kobo'
    assert saved['kindle_address'] == 'first@kindle.com'
    assert saved['pocketbook_address'] == 'second@pbsync.com'
    with pytest.raises(md.DeliveryError):
        md.deliver(b'epub', 'book.epub', 'Book', tmp_path)
    md.subprocess.run.assert_called_once()


def test_kobo_never_overwrites_a_book(tmp_path):
    from server import transfer_epub
    device = tmp_path / 'KOBOeReader'
    (device / '.kobo').mkdir(parents=True)
    (device / '.kobo' / 'KoboReader.sqlite').touch()
    transfer_epub('kobo', b'original', 'Book', tmp_path, tmp_path)
    with pytest.raises(md.DeliveryError, match='already'):
        transfer_epub('kobo', b'changed', 'Book', tmp_path, tmp_path)
    assert (device / 'Book.epub').read_bytes() == b'original'


def test_books_receives_epub(tmp_path):
    from server import transfer_epub
    md.subprocess.run.side_effect = None
    transfer_epub('books', b'original', 'Book', tmp_path)
    command = md.subprocess.run.call_args.args[0]
    assert command[:3] == ['/usr/bin/open', '-b', 'com.apple.iBooks']
    assert Path(command[3]).read_bytes() == b'original'
