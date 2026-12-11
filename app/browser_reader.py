"""Optional, isolated macOS WebKit fallback for JavaScript-rendered articles."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlsplit

_BUILD_LOCK = threading.Lock()
_RENDER_LOCK = threading.Lock()
MAX_RENDER_BYTES = 12 * 1024 * 1024


class BrowserReadError(ValueError):
    pass


def _public_url(url):
    if not isinstance(url, str) or len(url) > 8192 or any(ord(c) < 32 for c in url):
        raise BrowserReadError('Enter a valid public webpage URL.')
    try:
        parsed = urlsplit(url.strip())
        host = (parsed.hostname or '').encode('idna').decode('ascii').lower().rstrip('.')
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        if parsed.scheme not in ('http', 'https') or not host or parsed.username or parsed.password or port not in (80, 443):
            raise ValueError()
        if host == 'localhost' or host.endswith(('.local', '.internal', '.localhost')) or '.' not in host:
            raise ValueError()
    except (ValueError, UnicodeError):
        raise BrowserReadError('The web reader accepts public HTTP or HTTPS URLs only.') from None
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise BrowserReadError('The website could not be found. Check the URL and your connection.') from None
    if not addresses or any(not ipaddress.ip_address(entry[4][0].split('%')[0]).is_global for entry in addresses):
        raise BrowserReadError('The web reader cannot access local or private network addresses.')
    return url.strip()


def browser_available():
    if sys.platform != 'darwin':
        return False
    bundled = Path(__file__).with_name('readelsewhere-webreader')
    return (bundled.is_file() and os.access(bundled, os.X_OK)) or bool(shutil.which('swiftc'))


def _binary():
    if sys.platform != 'darwin':
        raise BrowserReadError('Rendered-page import is available in the Mac app.')
    bundled = Path(__file__).with_name('readelsewhere-webreader')
    if bundled.is_file() and os.access(bundled, os.X_OK):
        return bundled
    source = Path(__file__).with_name('webreader.swift')
    compiler = shutil.which('swiftc')
    if not compiler or not source.is_file():
        raise BrowserReadError('The native web reader is missing. Reinstall the complete Mac app.')
    digest = hashlib.sha256(source.read_bytes()).hexdigest()[:16]
    cache = Path(tempfile.gettempdir()) / ('readelsewhere-webreader-%s' % os.getuid())
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    if cache.is_symlink() or cache.stat().st_uid != os.getuid():
        raise BrowserReadError('The native web reader cache is not owned by this user.')
    target = cache / ('reader-' + digest)
    with _BUILD_LOCK:
        if not target.is_file():
            pending = cache / ('building-%s-%s' % (digest, os.getpid()))
            try:
                result = subprocess.run([compiler, '-O', '-target', platform.machine() + '-apple-macosx11.0',
                                         '-module-cache-path', str(cache / 'modules'), str(source), '-o', str(pending)],
                                        capture_output=True, text=True, timeout=120)
                if result.returncode:
                    raise BrowserReadError('The native web reader could not be compiled on this Mac.')
                os.replace(pending, target)
            except subprocess.TimeoutExpired:
                raise BrowserReadError('The native web reader took too long to initialize.') from None
            finally:
                pending.unlink(missing_ok=True)
    return target


def render_page(url: str, output_dir: Path, timeout=35) -> dict:
    """Render a public page in an ephemeral WebKit process, then return visible DOM.

    Cookies are not imported from Safari or any other browser. Hidden, blurred,
    and gated content is excluded. A result is not a guarantee of completeness.
    """
    url = _public_url(url)
    timeout = max(5, min(45, float(timeout)))
    binary = _binary()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    # Bounded subprocess output on disk avoids holding arbitrary page output twice.
    with _RENDER_LOCK, tempfile.TemporaryDirectory(prefix='webreader-', dir=output_dir) as temporary:
        path = Path(temporary) / 'result.json'
        errors = Path(temporary) / 'errors.log'
        try:
            with path.open('wb') as stdout, errors.open('wb') as stderr:
                result = subprocess.run([str(binary), url, str(timeout)], stdout=stdout, stderr=stderr,
                                        timeout=timeout + 5, start_new_session=True)
            if path.stat().st_size > MAX_RENDER_BYTES:
                raise BrowserReadError('The rendered page is too large to import safely.')
            try:
                content = json.loads(path.read_text(encoding='utf-8'))
            except (ValueError, UnicodeError):
                raise BrowserReadError('The native web reader could not return readable page content.') from None
            if not isinstance(content, dict):
                raise BrowserReadError('The native web reader returned an invalid result.')
            if result.returncode or content.get('error'):
                raise BrowserReadError(str(content.get('error') or 'The native web reader could not load this page.'))
            for field in ('html', 'url', 'title', 'visible_text'):
                if not isinstance(content.get(field), str):
                    raise BrowserReadError('The native web reader returned incomplete page content.')
            _public_url(content['url'])
            if not isinstance(content.get('links'), list) or not isinstance(content.get('warnings'), list):
                raise BrowserReadError('The native web reader returned invalid page metadata.')
            return content
        except subprocess.TimeoutExpired:
            raise BrowserReadError('The webpage took too long to render. It may require sign-in or block automated reading.') from None
