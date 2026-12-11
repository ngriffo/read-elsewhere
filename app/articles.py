"""Public-web article extraction, with bounded and SSRF-safe fetching.

Fetching resolves each redirect and pins the socket to a validated public IP;
TLS certificate checking still uses the original hostname. No browser cookies or
credentials are sent. Dynamic or authenticated pages can be pasted into ReadElsewhere.
"""
from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import ssl
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable, Optional

MAX_HTML_BYTES = 15 * 1024 * 1024
TIMEOUT = 20
MAX_REDIRECTS = 5


class ArticleError(ValueError):
    """An actionable import error suitable for display in the app."""


def _validated_target(url: str):
    if not isinstance(url, str) or len(url) > 8192 or any(ord(c) < 32 for c in url):
        raise ArticleError("Enter a valid public http:// or https:// article URL.")
    try:
        parsed = urllib.parse.urlsplit(url.strip())
        if parsed.scheme not in ("https", "http") or not parsed.hostname:
            raise ValueError()
        if parsed.username is not None or parsed.password is not None:
            raise ArticleError("Links containing usernames or passwords are not supported.")
        hostname = parsed.hostname.encode("idna").decode("ascii").rstrip(".")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except (ValueError, UnicodeError) as exc:
        if isinstance(exc, ArticleError):
            raise
        raise ArticleError("Enter a valid public http:// or https:// article URL.") from None
    if port not in (80, 443):
        raise ArticleError("Article URLs must use the standard web ports (80 or 443).")
    if hostname == "localhost" or hostname.endswith((".localhost", ".local", ".internal")) or "." not in hostname:
        raise ArticleError("Only public websites can be imported; local network addresses are blocked.")
    try:
        addresses = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError:
        raise ArticleError("That website could not be found. Check the URL and your internet connection.") from None
    validated = []
    for entry in addresses:
        address = entry[4][0].split("%", 1)[0]
        ip = ipaddress.ip_address(address)
        mapped = getattr(ip, "ipv4_mapped", None)
        if not ip.is_global or (mapped is not None and not mapped.is_global):
            raise ArticleError("Only public websites can be imported; local network addresses are blocked.")
        if address not in validated:
            validated.append(address)
    if not validated:
        raise ArticleError("That website did not resolve to a public address.")
    return parsed, hostname, port, validated


def fetch_html(url: str):
    """Return (HTML bytes, final public URL), following a bounded redirect chain."""
    current = url.strip()
    context = ssl.create_default_context()
    try:
        import certifi
        context.load_verify_locations(certifi.where())
    except ImportError:
        pass
    for redirect in range(MAX_REDIRECTS + 1):
        parsed, hostname, port, addresses = _validated_target(current)
        path = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
        path = urllib.parse.quote(path, safe="/%?=&:@!$'()*+,;~-._")
        response = None
        connection = None
        # Try a second public address only if connecting to the first fails.
        for address in addresses[:2]:
            connection = (http.client.HTTPSConnection(hostname, port, timeout=TIMEOUT, context=context)
                          if parsed.scheme == "https" else http.client.HTTPConnection(hostname, port, timeout=TIMEOUT))
            # http.client retains hostname for Host and TLS SNI, but never resolves it again.
            connection._create_connection = lambda target, timeout=TIMEOUT, source_address=None, _ip=address: socket.create_connection((_ip, port), timeout, source_address)
            try:
                connection.request("GET", path, headers={
                    "User-Agent": "ReadElsewhere/1.0 (personal article reader)",
                    "Accept": "text/html,application/xhtml+xml,text/plain;q=0.8",
                    "Accept-Encoding": "identity",
                })
                response = connection.getresponse()
                break
            except (OSError, http.client.HTTPException):
                connection.close()
        if response is None:
            raise ArticleError("Could not connect securely to that website. Try another link or paste the article text.")
        try:
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader("Location")
                if not location or redirect == MAX_REDIRECTS:
                    raise ArticleError("That link redirects too many times. Paste the article’s final URL.")
                current = urllib.parse.urljoin(current, location)
                continue
            if response.status in (401, 402, 403):
                raise ArticleError("This website requires sign-in or blocks automated reading. Open it in your browser and paste the article text you can access.")
            if response.status == 429:
                raise ArticleError("This website is limiting requests. Wait a little and try again.")
            if response.status >= 400:
                raise ArticleError("The website returned an error (HTTP %s). Check that the article still opens in your browser." % response.status)
            content_type = response.getheader("Content-Type", "").lower().split(";", 1)[0].strip()
            if content_type == "application/pdf":
                raise ArticleError("This link points to a PDF. Download it, then use the PDF import tab.")
            if content_type and content_type not in ("text/html", "application/xhtml+xml", "text/plain"):
                raise ArticleError("This link does not contain a readable web article. Try a direct article URL.")
            length = response.getheader("Content-Length")
            if length and length.isdigit() and int(length) > MAX_HTML_BYTES:
                raise ArticleError("That page is too large to import (15 MB limit). Try a direct article URL.")
            if response.getheader("Content-Encoding", "identity").lower() not in ("identity", ""):
                raise ArticleError("This website returned an unsupported compressed response. Paste the article text instead.")
            try:
                data = response.read(MAX_HTML_BYTES + 1)
            except (OSError, http.client.HTTPException):
                raise ArticleError("The article download was interrupted. Try importing it again.") from None
            if len(data) > MAX_HTML_BYTES:
                raise ArticleError("That page is too large to import (15 MB limit). Try a direct article URL.")
            if data.lstrip().startswith(b"%PDF-"):
                raise ArticleError("This link points to a PDF. Download it, then use the PDF import tab.")
            return data, current
        finally:
            connection.close()
    raise ArticleError("Could not resolve the article URL.")


def _text(element):
    return re.sub(r"\s+", " ", "".join(element.itertext())).strip()


def _clean(value):
    return "".join(c for c in unicodedata.normalize("NFC", value or "") if ord(c) >= 32 or c in "\n\t")


def extract_html(html, url: str = "") -> dict:
    """Extract main article text. Does not execute scripts or fetch any resources."""
    import trafilatura
    from copy import deepcopy
    from lxml import html as html_parser, etree
    # Trafilatura can discard prose after an inline <img>. Split image-bearing
    # paragraphs into ordered text/image paragraphs before readability extraction.
    try:
        document = html_parser.fromstring(html, parser=html_parser.HTMLParser(
            remove_comments=True, remove_pis=True, no_network=True))
    except (ValueError, etree.ParserError):
        raise ArticleError("No readable article was found on that page.") from None
    # Government scans often wrap an entire book in one preformatted block.
    # Preserve its blank-line paragraph boundaries before readability runs.
    for pre in list(document.xpath('//pre')):
        value = ''.join(pre.itertext())
        if len(value) > 100000 and not pre.xpath('.//code'):
            pre.tag = 'div'
            for child in list(pre):
                pre.remove(child)
            pre.text = None
            for chunk in re.split(r'\n[ \t]*\n', value):
                if chunk.strip():
                    paragraph = etree.SubElement(pre, 'p')
                    paragraph.text = chunk
    for paragraph in list(document.xpath('//p[.//img]')):
        parent = paragraph.getparent()
        if parent is None:
            continue
        fragments, pending = [], []
        def flush():
            if ''.join(pending).strip():
                fragment = etree.Element('p')
                fragment.text = ''.join(pending)
                fragments.append(fragment)
            pending.clear()
        def split(element):
            if element.text:
                pending.append(element.text)
            for child in element:
                if child.tag == 'img':
                    flush()
                    fragment = etree.Element('p')
                    picture = deepcopy(child)
                    picture.tail = None
                    fragment.append(picture)
                    fragments.append(fragment)
                else:
                    split(child)
                if child.tail:
                    pending.append(child.tail)
        split(paragraph)
        flush()
        if fragments:
            fragments[-1].tail = paragraph.tail
            index = parent.index(paragraph)
            for offset, fragment in enumerate(fragments):
                parent.insert(index + offset, fragment)
            parent.remove(paragraph)
    xml = trafilatura.extract(
        document, url=url or None, output_format="xml", include_comments=False,
        include_tables=True, include_formatting=True, include_links=False,
        include_images=True, with_metadata=True, favor_precision=True,
    )
    if not xml:
        raise ArticleError("No readable article was found. This may be a login, paywall, or JavaScript-only page. Paste the article text you can access instead.")
    root = ET.fromstring(xml)
    main = root.find("main")
    if main is None:
        raise ArticleError("No readable article text was found on that page.")
    blocks = []
    warnings = []

    def append(kind, text, **kwargs):
        text = _clean(text).strip()
        if text:
            blocks.append(dict(id="a-%d" % (len(blocks) + 1), kind=kind, text=text, page=1, **kwargs))

    def walk(node):
        tag = node.tag
        if tag == "graphic":
            source = urllib.parse.urljoin(url, node.get("src", ""))
            if node.get("src"):
                blocks.append(dict(id="a-%d" % (len(blocks) + 1), kind="image",
                                   text="", page=1, image_url=source,
                                   alt=_clean(node.get("alt") or node.get("title") or "Illustration")))
        elif any(child.tag == "graphic" for child in node.iter() if child is not node) and tag in ("p", "quote", "code", "item", "head", "cell"):
            # Images can occur inside a paragraph, with prose on either side.
            # Flush text at each image so neither the image nor its tail disappears.
            pending = []
            def inline(element):
                if element.text:
                    pending.append(element.text)
                for child in element:
                    if child.tag == "graphic":
                        append("paragraph", "".join(pending))
                        pending.clear()
                        walk(child)
                    else:
                        inline(child)
                    if child.tail:
                        pending.append(child.tail)
            inline(node)
            append("paragraph", "".join(pending))
        elif tag == "head":
            match = re.search(r"[1-6]", node.get("rend", "h2"))
            append("heading", _text(node), level=int(match.group()) if match else 2)
        elif tag == "list":
            for index, item in enumerate(node.findall("item"), 1):
                prefix = "%d. " % index if node.get("rend") == "ol" else "• "
                append("list", prefix + _text(item))
        elif tag == "table":
            for row in node.findall("row"):
                append("paragraph", " | ".join(_text(cell) for cell in row if _text(cell)))
            warnings.append({"page": 1, "code": "article_table", "message": "A table was converted to text rows. Check its reading order against the original article."})
        elif tag in ("p", "quote", "code", "item", "cell"):
            append("paragraph", _text(node))
        elif list(node):
            for child in node:
                walk(child)
        else:
            append("paragraph", _text(node))

    walk(main)
    total_text = " ".join(block["text"] for block in blocks)
    if len(total_text) < 120 or len(total_text.split()) < 20:
        raise ArticleError("Too little article text was found. This may be a login, paywall, or JavaScript-only page. Paste the article text you can access instead.")
    title = _clean(root.get("title", "")).strip()
    if not title:
        title = next((b["text"] for b in blocks if b["kind"] == "heading"), "Web article")
    # Main extraction can contain a short paywall teaser; keep it reviewable, never imply completeness.
    if len(total_text.split()) < 150:
        warnings.append({"page": 1, "code": "short_article", "message": "Only a short passage was extracted. Check that the complete article is present before sending."})
    warnings.append({"page": 1, "code": "article_review", "message": "Check the preview against the original article for completeness. Interactive content is not included."})
    return {
        "title": title[:500], "author": _clean(root.get("author", ""))[:500],
        "language": root.get("language", "en") or "en", "source_name": urllib.parse.urlsplit(url).hostname or "Pasted article",
        "source_url": url, "source_type": "article", "page_count": 1,
        "blocks": blocks, "warnings": warnings,
        "stats": {"words": len(total_text.split()), "paragraphs": sum(b["kind"] in ("paragraph", "list") for b in blocks), "images": 0, "pages": 1},
    }


def extract_article(url: str, asset_dir: Path, progress: Optional[Callable] = None) -> dict:
    if progress:
        progress(0, 2, "Fetching the article…")
    html, final_url = fetch_html(url)
    if progress:
        progress(1, 2, "Removing navigation and finding the article…")
    book = extract_html(html, final_url)
    from source_fetch import fetch_resource
    download_article_images(book, asset_dir, fetch_resource)
    if progress:
        progress(2, 2, "Article ready to review")
    return book


def download_article_images(book, asset_dir, fetcher):
    """Embed extracted article images using the same public-only fetch boundary.

    Decode and re-encode raster images, dropping remote references on failure.
    Limits apply across the whole book, including paginated articles/chapters.
    """
    import hashlib
    import io
    import warnings
    from PIL import Image, ImageOps

    asset_dir = Path(asset_dir)
    asset_dir.mkdir(parents=True, exist_ok=True)
    cache, kept = {}, []
    downloaded = 0
    failed = 0
    for block in book.get("blocks", []):
        source = block.get("image_url")
        if block.get("kind") != "image" or not source:
            kept.append(block)
            continue
        if source not in cache:
            cache[source] = None
            try:
                if len(cache) > 60 or downloaded >= 30 * 1024 * 1024:
                    raise ValueError("Image budget exceeded")
                response = fetcher(source, max_bytes=min(8 * 1024 * 1024, 30 * 1024 * 1024 - downloaded),
                                   accept="image/jpeg,image/png,image/gif,image/webp")
                data = response["data"]
                downloaded += len(data)
                if response.get("kind") != "image":
                    raise ValueError("Not an image")
                with warnings.catch_warnings():
                    warnings.simplefilter("error", Image.DecompressionBombWarning)
                    with Image.open(io.BytesIO(data)) as original:
                        if original.width * original.height > 25_000_000:
                            raise ValueError("Image dimensions too large")
                        original.load()
                        picture = ImageOps.exif_transpose(original).convert("RGBA")
                        picture.thumbnail((2400, 3200))
                        name = "article-%s.png" % hashlib.sha256(data).hexdigest()[:24]
                        picture.save(asset_dir / name, "PNG")
                        cache[source] = name
            except (ArticleError, OSError, ValueError, Image.DecompressionBombWarning, Image.DecompressionBombError):
                pass
        if cache[source]:
            block = {k: v for k, v in block.items() if k != "image_url"}
            block["asset"] = cache[source]
            kept.append(block)
        else:
            failed += 1
    book["blocks"] = kept
    book.setdefault("stats", {})["images"] = sum(b.get("kind") == "image" for b in kept)
    if failed:
        book.setdefault("warnings", []).append({"page": 1, "code": "article_images_missing",
            "message": "%d article image(s) could not be included. They may be unavailable, blocked, or exceed the image limits." % failed})
