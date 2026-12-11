"""Renderer boundary tests; native integration is opt-in, with no account access."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import browser_reader


def public_dns(monkeypatch):
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))])


@pytest.mark.parametrize('url', ['file:///etc/passwd', 'data:text/html,test', 'http://localhost/',
                                 'https://host.local/', 'https://user:secret@example.com/',
                                 'https://example.com:8888/', 'https://example.com/\nwrong'])
def test_renderer_rejects_unsupported_urls(url):
    with pytest.raises(browser_reader.BrowserReadError):
        browser_reader._public_url(url)


def test_renderer_rejects_mixed_private_dns(monkeypatch):
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **kw: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.0.0.1', 443)),
    ])
    with pytest.raises(browser_reader.BrowserReadError):
        browser_reader._public_url('https://example.com/')


def test_renderer_returns_visibility_metadata_and_removes_temporary_output(tmp_path, monkeypatch):
    public_dns(monkeypatch)
    monkeypatch.setattr(browser_reader, '_binary', lambda: Path('/test/reader'))
    content = {'url': 'https://example.com/story', 'title': 'Story', 'html': '<article><p>Readable.</p></article>',
               'visible_text': 'Readable.', 'links': [], 'warnings': [], 'access_limited': False,
               'visible_document_pages': 2, 'reported_page_count': 10}
    def run(args, **kwargs):
        assert args == ['/test/reader', 'https://example.com/story', '12.0']
        assert kwargs['timeout'] == 17
        kwargs['stdout'].write(json.dumps(content).encode())
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(subprocess, 'run', run)
    result = browser_reader.render_page('https://example.com/story', tmp_path, timeout=12)
    assert result == content
    assert not list(tmp_path.iterdir())


def test_renderer_timeout_is_actionable_and_cleans_output(tmp_path, monkeypatch):
    public_dns(monkeypatch)
    monkeypatch.setattr(browser_reader, '_binary', lambda: Path('/test/reader'))
    def run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs['timeout'])
    monkeypatch.setattr(subprocess, 'run', run)
    with pytest.raises(browser_reader.BrowserReadError, match='too long'):
        browser_reader.render_page('https://example.com/story', tmp_path, timeout=5)
    assert not list(tmp_path.iterdir())


def test_renderer_validates_redirected_final_url(tmp_path, monkeypatch):
    public_dns(monkeypatch)
    monkeypatch.setattr(browser_reader, '_binary', lambda: Path('/test/reader'))
    def run(args, **kwargs):
        kwargs['stdout'].write(json.dumps({'html': '', 'visible_text': '', 'title': 'bad',
                                        'url': 'file:///etc/passwd', 'links': [], 'warnings': []}).encode())
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(subprocess, 'run', run)
    with pytest.raises(browser_reader.BrowserReadError, match='public HTTP'):
        browser_reader.render_page('https://example.com/', tmp_path)


@pytest.mark.skipif(os.environ.get('READELSEWHERE_NATIVE_WEB_TESTS') != '1', reason='Opt-in native WebKit integration')
def test_native_webkit_renders_javascript_without_hidden_or_blurred_text(tmp_path):
    source = tmp_path / 'dynamic.html'
    source.write_text('''<!doctype html><html><head><title>Dynamic reading fixture</title></head><body>
    <nav>Navigation should not become part of the article.</nav><p>31 pages</p><main><div class="newpage" id="page1"><article class="text_layer" id="story"></article></div></main>
    <script>setTimeout(() => { document.getElementById('story').innerHTML =
    '<h1>A dynamically loaded chapter</h1><p>The chapter arrived after JavaScript ran. This public paragraph is visible in the browser and should be available for comfortable reading. It contains enough words to test the settling logic without any outside network request.</p><p style="display:none">HIDDEN SECRET</p><p aria-hidden="true">ARIA SECRET</p><p style="filter:blur(5px)">BLURRED SECRET</p><a href="https://example.com/source">Original source</a>'; }, 250);</script>
    </body></html>''', encoding='utf-8')
    executable = Path(os.environ.get('READELSEWHERE_WEBREADER_BINARY') or browser_reader._binary())
    result = subprocess.run([str(executable), '--fixture', str(source), '15'], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr + result.stdout
    data = json.loads(result.stdout)
    assert 'The chapter arrived after JavaScript ran.' in data['visible_text']
    assert 'SECRET' not in data['visible_text']
    assert 'Navigation should' not in data['visible_text']
    assert not data['access_limited']
    assert data['links'] == [{'url': 'https://example.com/source', 'text': 'Original source'}]
    assert data['visible_document_pages'] == 1
    assert data['reported_page_count'] == 31
    assert any('some document pages' in warning for warning in data['warnings'])


@pytest.mark.skipif(os.environ.get('READELSEWHERE_NATIVE_WEB_TESTS') != '1', reason='Opt-in native WebKit integration')
def test_native_webkit_does_not_extract_behind_access_gate(tmp_path):
    source = tmp_path / 'gated.html'
    source.write_text('''<!doctype html><html><body><main><article><h1>A restricted document</h1>
    <p>This text behind a gate must not be imported as a complete book.</p></article></main>
    <div role="dialog" aria-modal="true" style="position:fixed;inset:0;background:white">Subscribe to continue reading the full document</div>
    </body></html>''', encoding='utf-8')
    executable = Path(os.environ.get('READELSEWHERE_WEBREADER_BINARY') or browser_reader._binary())
    result = subprocess.run([str(executable), '--fixture', str(source), '15'], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr + result.stdout
    data = json.loads(result.stdout)
    assert data['access_limited']
    assert not data['visible_text']
