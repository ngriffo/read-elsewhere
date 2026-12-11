import json
import socket
import sys
from pathlib import Path
from unittest.mock import MagicMock
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import articles
import delivery

STORY = '''<html><head><title>A walk through the forest</title></head><body>
<nav>SALE SALE SALE BUY NOW ABOUT NEWS CONTACT</nav><article><h1>A walk through the forest</h1>
<p>On a morning in early spring, we took a walk beneath the trees. The footpath was quiet, and each branch cast a long shadow over the forest floor. We stopped beside a stream to listen to the birds. A small bridge carried the path into the next valley, where we could see the distant mountains through the bright green leaves.</p>
<h2>The path home</h2><p>Later in the afternoon, the clouds began to gather overhead. We packed away our picnic and followed the same winding trail back toward the village. The rain arrived just as we reached the door. This is a second paragraph with enough detail for the article extraction algorithm to identify it reliably as the main body of the document.</p>
<ul><li>Bring a warm coat.</li><li>Carry drinking water.</li></ul></article><footer>Terms and conditions Privacy Policy Cookie settings</footer></body></html>'''


def settings():
    return dict(host='smtp.example.com',port=587,security='starttls',username='person@example.com',password='test-secret',sender='person@example.com',kindle_address='reader@kindle.com')


def test_article_main_text_and_structure():
    book = articles.extract_html(STORY, 'https://example.com/story')
    text = '\n'.join(b['text'] for b in book['blocks'])
    assert book['source_type'] == 'article'
    assert book['source_url'] == 'https://example.com/story'
    assert 'forest floor' in text and 'rain arrived' in text
    assert 'SALE SALE' not in text and 'Cookie settings' not in text
    assert any(b['kind'] == 'heading' and b['text'] == 'The path home' for b in book['blocks'])
    assert any(b['kind'] == 'list' for b in book['blocks'])


@pytest.mark.parametrize('url', ['file:///etc/passwd','http://localhost/a','https://thing.local/a','https://user:password@example.com/a','http://127.0.0.1/a','http://169.254.169.254/latest','http://example.com:8888/'])
def test_rejects_unsafe_urls(url):
    with pytest.raises(articles.ArticleError):
        articles._validated_target(url)


def test_blocks_dns_rebinding_and_mixed_private_records(monkeypatch):
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**kw:[(socket.AF_INET,socket.SOCK_STREAM,6,'',('93.184.216.34',443)),(socket.AF_INET,socket.SOCK_STREAM,6,'',('10.0.0.1',443))])
    with pytest.raises(articles.ArticleError):
        articles._validated_target('https://example.com/story')


def test_pins_public_ip_preserving_tls_hostname(monkeypatch):
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**kw:[(socket.AF_INET,socket.SOCK_STREAM,6,'',('93.184.216.34',443))])
    response = MagicMock(status=200)
    response.getheader.side_effect=lambda name,default=None: {'Content-Type':'text/html'}.get(name,default)
    response.read.return_value=STORY.encode()
    connection=MagicMock()
    connection.getresponse.return_value=response
    ctor=MagicMock(return_value=connection)
    monkeypatch.setattr(articles.http.client,'HTTPSConnection',ctor)
    html,url=articles.fetch_html('https://example.com/story')
    assert html==STORY.encode()
    assert ctor.call_args.args[0]=='example.com'
    create=MagicMock()
    monkeypatch.setattr(socket,'create_connection',create)
    connection._create_connection(('attacker.example',443))
    assert create.call_args.args[0]==('93.184.216.34',443)


def test_redirect_cannot_reach_localhost(monkeypatch):
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**kw:[(socket.AF_INET,socket.SOCK_STREAM,6,'',('93.184.216.34',443))])
    response=MagicMock(status=302)
    response.getheader.return_value='http://localhost/private'
    connection=MagicMock()
    connection.getresponse.return_value=response
    monkeypatch.setattr(articles.http.client,'HTTPSConnection',MagicMock(return_value=connection))
    with pytest.raises(articles.ArticleError):
        articles.fetch_html('https://example.com/story')
    connection.close.assert_called()


def test_short_empty_page_errors():
    with pytest.raises(articles.ArticleError):
        articles.extract_html('<html><body>Login to continue</body></html>','https://example.com')


def test_email_attachment_and_header_injection():
    msg=delivery.build_message(b'EPUB CONTENT','../book.epub','My book\nBcc: bad@example.com',settings())
    assert msg['To']=='reader@kindle.com'
    assert msg['Bcc'] is None
    part=next(msg.iter_attachments())
    assert part.get_content_type()=='application/epub+zip'
    assert part.get_payload(decode=True)==b'EPUB CONTENT'
    assert part.get_filename()=='book.epub'


@pytest.mark.parametrize('patch',[{'kindle_address':'person@example.com'},{'security':'none'},{'sender':'a@example.com\nBcc:x@y.com'}])
def test_invalid_delivery_settings(patch):
    config=settings();config.update(patch)
    with pytest.raises(delivery.DeliveryError):
        delivery.send_epub(b'book','book.epub','Book',config)


def test_tls_before_auth_and_send(monkeypatch):
    smtp=MagicMock()
    smtp.__enter__.return_value=smtp
    smtp.send_message.return_value={}
    monkeypatch.setattr(delivery.smtplib,'SMTP',MagicMock(return_value=smtp))
    result=delivery.send_epub(b'book','book.epub','Book',settings())
    calls=[c[0] for c in smtp.method_calls]
    assert calls.index('starttls') < calls.index('login') < calls.index('send_message')
    assert result['status']=='accepted'
    assert 'Amazon still needs' in result['message']


def test_auth_error_does_not_leak_secret(monkeypatch):
    smtp=MagicMock()
    smtp.__enter__.return_value=smtp
    smtp.login.side_effect=delivery.smtplib.SMTPAuthenticationError(535,b'Server includes test-secret in response')
    monkeypatch.setattr(delivery.smtplib,'SMTP',MagicMock(return_value=smtp))
    with pytest.raises(delivery.DeliveryError) as exc:
        delivery.send_epub(b'book','book.epub','Book',settings())
    assert 'test-secret' not in str(exc.value)


def test_settings_never_persist_password(tmp_path, monkeypatch):
    monkeypatch.setattr(delivery, "_write_secret", lambda *a: (_ for _ in ()).throw(OSError("unavailable")))
    directory=tmp_path/'config'
    delivery.save_settings(directory,settings())
    data=(directory/'settings.json').read_text()
    assert 'test-secret' not in data
    assert (directory/'settings.json').stat().st_mode & 0o777 == 0o600
    public=delivery.load_settings(directory)
    assert 'password' not in public
    assert public['password_configured']
    assert delivery.load_settings(directory,True)['password']=='test-secret'
    cfg=settings();cfg.pop('password')
    delivery.save_settings(directory,cfg)
    assert delivery.load_settings(directory,True)['password']=='test-secret'
    cfg['username']='someoneelse@example.com'
    delivery.save_settings(directory,cfg)
    assert not delivery.load_settings(directory)['password_configured']


def test_keychain_persists_across_sessions_without_secret_in_json(tmp_path, monkeypatch):
    vault = {}
    monkeypatch.setattr(delivery, '_write_secret', lambda key, value: vault.update({key: value}))
    monkeypatch.setattr(delivery, '_read_secret', lambda key: vault.get(key, ''))
    monkeypatch.setattr(delivery, '_delete_secret', lambda key: vault.pop(key, None))
    directory = tmp_path/'secure'
    delivery.save_settings(directory, settings())
    assert delivery.load_settings(directory)['password_storage'] == 'keychain'
    assert 'test-secret' not in (directory/'settings.json').read_text()
    delivery._PASSWORDS.clear()
    delivery._STORAGE.clear()
    assert delivery.load_settings(directory, True)['password'] == 'test-secret'
    delivery.clear_password(directory)
    assert not delivery.load_settings(directory)['password_configured']


def test_keychain_framework_symbols_load_without_reading_or_writing():
    if sys.platform != 'darwin':
        pytest.skip('Native macOS boundary only')
    keychain = delivery._MacKeychain()
    assert keychain.constant('kSecClass')
    query, refs = keychain.query('readelsewhere-unit-test-no-operation')
    assert query
    keychain.release(refs)
