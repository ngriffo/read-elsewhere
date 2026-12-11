"""Public-markup source discovery and conservative extraction quality checks.

This module never fetches a URL, executes JavaScript, or reads application state.
Candidates are hints from published HTML, not promises that a whole book is free.
The caller must validate every URL again when fetching it.
"""
from __future__ import annotations

from copy import deepcopy
from html import escape
import ipaddress
import json
import re
import unicodedata
from urllib.parse import parse_qsl, urljoin, urlsplit, urlunsplit

from lxml import etree, html as lhtml


_DOCUMENT_HOSTS = (
    "scribd.com", "slideshare.net", "issuu.com", "academia.edu",
    "researchgate.net", "dokumen.pub", "archive.org", "books.google.com",
)
_TITLE_RE = re.compile(r"\s+")
_CHAPTER_LABEL = re.compile(
    r"^(?:(?:chapter|lecture|lesson|part|section|canto|book)\s+(?:\d+|[ivxlcdm]+|one|two|three|four|five|six|seven|eight|nine|ten)\b|(?:\d{1,3}|[ivxlcdm]{1,8})[.:)\-]\s+\S)",
    re.I,
)
_STUBS = {
    "no thumbnails available", "document preview", "preview this document",
    "download this document", "download to read", "read more", "show more",
    "unlock the full document", "unlock this document", "continue reading",
    "sign in to continue", "page preview", "end of preview",
}
_PREVIEW_ENDING = re.compile(
    r"^(?:end of (?:the |this )?(?:free |document |book )?preview|"
    r"you['’]?ve reached the end of (?:the |this )?preview|"
    r"preview ends here|unlock (?:the |this )?(?:full|complete) (?:document|book))\s*[.!]?$", re.I)


def _words(text):
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", str(text or "")).casefold(), re.UNICODE)


def _normalized(text):
    return " ".join(_words(text))


def _text(element):
    return _TITLE_RE.sub(" ", " ".join(element.itertext())).strip()


def _parse(value):
    parser = lhtml.HTMLParser(encoding=None, recover=True, no_network=True, remove_comments=True, remove_pis=True)
    try:
        if not value:
            return lhtml.fromstring("<html></html>", parser=parser)
        if isinstance(value, bytes):
            try:
                value = value.decode("utf-8")
            except UnicodeDecodeError:
                pass  # Let lxml honor an explicitly declared legacy encoding.
        if isinstance(value, str):
            value = re.sub(r'^\s*<\?xml[^?]*\?>', '', value, count=1)
        return lhtml.fromstring(value, parser=parser)
    except (etree.ParserError, ValueError, TypeError):
        return lhtml.fromstring("<html></html>", parser=parser)


def _absolute(base, value):
    if not isinstance(value, str) or not value.strip() or len(value) > 8192:
        return None
    if any(ord(c) < 32 for c in value):
        return None
    try:
        parsed = urlsplit(urljoin(base, value.strip()))
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        host = parsed.hostname.lower().rstrip(".")
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
            return None
        try:
            if not ipaddress.ip_address(host).is_global:
                return None
        except ValueError:
            if "." not in host:
                return None
        # Accessing .port validates malformed authorities without a network request.
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            return None
        return urlunsplit((parsed.scheme.lower(), parsed.netloc, parsed.path or "/", parsed.query, ""))
    except (ValueError, UnicodeError):
        return None


def _same_site(first, second):
    try:
        a = (urlsplit(first).hostname or "").lower().removeprefix("www.")
        b = (urlsplit(second).hostname or "").lower().removeprefix("www.")
        return bool(a and b and (a == b or b.endswith("." + a)))
    except ValueError:
        return False


def same_article_page(first, second):
    """Allow explicit pagination, never a neighboring story or changed query."""
    a, b = urlsplit(first), urlsplit(second)
    if (a.hostname or "").lower().removeprefix("www.") != (b.hostname or "").lower().removeprefix("www."):
        return False
    first_path, second_path = a.path.rstrip('/'), b.path.rstrip('/')
    def explicit_page_base(value):
        return re.sub(r'/page/\d+$', '', value)
    same_path = (first_path == second_path
                 or explicit_page_base(first_path) == explicit_page_base(second_path)
                 or re.fullmatch(re.escape(first_path) + r'/(?:page/)?\d+', second_path) is not None
                 or re.fullmatch(re.escape(second_path) + r'/(?:page/)?\d+', first_path) is not None)
    def query(value):
        return sorted((key, val) for key, val in parse_qsl(value, keep_blank_values=True)
                      if key.lower() not in ("page", "pg", "pageno", "page_number", "start", "offset"))
    return same_path and query(a.query) == query(b.query)


def _article_pagination_anchor(node):
    if _related_link(node):
        return False
    for parent in node.iterancestors():
        marker = " ".join(parent.get(key, "") for key in ("class", "id", "aria-label"))
        navigation = parent.tag == "nav" or parent.get("role") == "navigation" or re.search(r"\b(?:pagination|pager)\b", marker, re.I)
        if navigation and (re.search(r"\b(?:pagination|pager|article pages)\b", marker, re.I)
                           or any(a.tag in ("article", "main") for a in parent.iterancestors())):
            return True
    return False


def _is_document_host(url):
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    suffix = next((name for name in _DOCUMENT_HOSTS if host == name or host.endswith("." + name)), None)
    if not suffix:
        return False
    path = parsed.path.lower()
    # A host can also publish normal short articles; classify its document routes.
    if suffix == "scribd.com":
        return bool(re.match(r"/(?:document|doc|book|read|embeds)(?:/|$)", path))
    if suffix == "archive.org":
        return bool(re.match(r"/(?:details|stream|download)(?:/|$)", path))
    if suffix == "researchgate.net":
        return path.startswith("/publication/")
    if suffix == "issuu.com":
        return "/docs/" in path
    if suffix == "academia.edu":
        return bool(re.match(r"/\d+(?:/|$)", path))
    return not bool(re.match(r"/(?:blog|about|help|support)(?:/|$)", path))


def _hidden(node):
    for element in [node] + list(node.iterancestors()):
        if element.get("hidden") is not None or element.get("aria-hidden", "").lower() == "true":
            return True
        style = re.sub(r"\s+", "", element.get("style", "").lower())
        if "display:none" in style or "visibility:hidden" in style:
            return True
        if re.search(r"(?:^|;)opacity:0(?:\.0+)?(?:!important)?(?:;|$)", style):
            return True
        blur = re.search(r"(?:^|;)filter:[^;]*blur\(([0-9.]+)", style)
        if blur:
            try:
                if float(blur.group(1)) > 0:
                    return True
            except ValueError:
                pass
    return False


def _related_link(node):
    """Recommendations are not evidence that this page is a book's contents."""
    for element in node.iterancestors():
        if isinstance(element.tag, str) and element.tag.lower() in ("aside", "footer"):
            return True
        marker = " ".join(element.get(key, "") for key in ("id", "class", "aria-label"))
        if re.search(r"(?:^|[\s_-])(?:related|recommended|recommendations|also-like)(?:$|[\s_-])", marker, re.I):
            return True
    return False


def _page_marker(node):
    if not isinstance(node.tag, str):
        return False
    classes = set(node.get("class", "").split())
    return (node.get("data-page-number") is not None or node.get("data-page-num") is not None
            or ("page" in classes and node.get("data-page") is not None)
            or ("newpage" in classes and node.get("id", "").lower().startswith("page")))


def _visible_document_pages(tree):
    """Count text-bearing page containers, deduplicating their nested layers."""
    pages = {}
    for node in tree.iter():
        if not isinstance(node.tag, str) or _hidden(node):
            continue
        classes = set(node.get("class", "").split())
        if not _page_marker(node) and not classes.intersection({"text_layer", "text-layer", "textLayer"}):
            continue
        wrappers = [parent for parent in node.iterancestors() if _page_marker(parent)]
        page = wrappers[-1] if wrappers else node
        if len(_words(_text(_parse(_clean_fragment(page))))) < 3:
            continue
        key = next((page.get(attr) for attr in ("data-page-number", "data-page-num", "data-page", "id") if page.get(attr)), None)
        pages[key if key is not None else page] = page
    return len(pages)


def _clean_fragment(node):
    copy = deepcopy(node)
    for child in list(copy.iterdescendants()):
        if not isinstance(child.tag, str):
            continue
        if child.tag.lower() in ("script", "style", "noscript", "template", "nav", "footer", "aside", "form", "button", "iframe") or _hidden(child):
            parent = child.getparent()
            if parent is not None:
                child.drop_tree()  # Preserve visible prose in the removed node's tail.
    return lhtml.tostring(copy, encoding="unicode", method="html")


def _jsonld_objects(value, restricted=False):
    if isinstance(value, list):
        for item in value:
            yield from _jsonld_objects(item, restricted)
    elif isinstance(value, dict):
        restricted = restricted or str(value.get("isAccessibleForFree", "")).lower() == "false"
        yield value, restricted
        for key, child in value.items():
            if key not in ("articleBody", "description") and isinstance(child, (dict, list)):
                yield from _jsonld_objects(child, restricted)



def _author_names(value, references=None):
    """Read published author names, including JSON-LD arrays and @id references."""
    if isinstance(value, list):
        names = [_author_names(item, references) for item in value[:20]]
        return ", ".join(dict.fromkeys(name for name in names if name))[:500]
    if isinstance(value, dict):
        if not value.get('name') and references and value.get('@id') in references:
            value = references[value['@id']]
        value = value.get('name') or ' '.join(str(value.get(k, '')) for k in ('givenName', 'familyName'))
    if not isinstance(value, str):
        return ''
    value = re.sub(r"^\s*(?:written\s+by|author\s*:|by)\s+", '', value, flags=re.I)
    value = _TITLE_RE.sub(' ', value).strip()
    if not value or len(value) > 500 or re.search(r'https?://|www\.|@|<|>', value):
        return ''
    return value


def _opening_author(root, eligible):
    """A short name directly below the displayed title on legacy article pages.

    Only inspect the title block before prose starts; names in references,
    quotations, affiliations and navigation are not article credits.
    """
    titles = root.getroottree().xpath('//title/text()')
    keys = {_normalized(t) for t in titles if t.strip()}
    title_seen = False
    for node in root.iter():
        if not isinstance(node.tag, str) or not eligible(node):
            continue
        if node.tag not in ('h1', 'h2', 'h3', 'p', 'b', 'strong', 'div', 'span', 'a', 'font', 'address'):
            continue
        # Containers repeat their children's text. Examine the smallest blocks.
        if node.xpath('.//h1|.//h2|.//h3|.//p|.//b|.//strong|.//div|.//span|.//a|.//font'):
            continue
        value = _text(node)
        if not value:
            continue
        if not title_seen:
            if _normalized(value) in keys or node.tag == 'h1':
                title_seen = True
            continue
        # The first visible block after the title must itself be a credit.
        if node.tag == 'address':
            # HTML address directly under a title conventionally credits its
            # writer; later lines and comma suffixes identify date/affiliation.
            value = (node.text or '').split(',')[0].strip() or value
        value = re.sub(r'[⁰¹²³⁴⁵⁶⁷⁸⁹*†‡]+$', '', value).strip()
        words = value.split()
        rejected = re.search(r'\b(?:abstract|summary|introduction|conclusion|chapter|section|contents|university|institute|department|transactions|journal|press|copyright|translated|edited|published|updated|research|study|overview|history|download|subscribe)\b', value, re.I)
        if (not 2 <= len(words) <= 8 or len(value) > 100 or rejected
                or words[0].casefold() in {'a', 'an', 'the', 'our', 'this', 'these', 'how', 'why', 'what'}):
            return ''
        particles = {'de', 'del', 'da', 'di', 'van', 'von', 'der', 'den', 'le', 'la', 'and', '&'}
        for word in words:
            if word in particles:
                continue
            if not word[0].isupper() or not all(c.isalpha() or c in ".’'-" for c in word):
                return ''
        return _author_names(value)
    return ''


def _visible_author(tree, document_host=False):
    # Hosted document accounts generally identify the uploader, not the writer.
    if document_host:
        return ''
    roots = tree.xpath('//article[.//h1]') or tree.xpath('//main') or [tree]
    root = roots[0]
    def eligible(node):
        for ancestor in [node, *node.iterancestors()]:
            marker = ' '.join((ancestor.get('class', ''), ancestor.get('id', '')))
            if ancestor.tag in ('aside', 'nav', 'footer', 'blockquote', 'figure') or re.search(r'comment|related|recommend|uploader', marker, re.I):
                return False
        return not _hidden(node)
    # Scholarly HTML separates names from affiliation/contact/footnote spans.
    scholarly = []
    for node in root.xpath('.//*[contains(concat(" ",normalize-space(@class)," ")," ltx_personname ")]'):
        if not eligible(node) or not any('ltx_role_author' in p.get('class', '').split() for p in node.iterancestors()):
            continue
        clean = deepcopy(node)
        for child in list(clean.xpath('.//sup|.//*[contains(concat(" ",normalize-space(@class)," ")," ltx_note ")]')):
            if child.getparent() is not None:
                child.drop_tree()
        name = _author_names(_text(clean))
        if name:
            scholarly.append(name)
    if scholarly:
        return _author_names(scholarly)
    candidates = root.xpath('.//*[@rel="author" or @itemprop="author" or @itemprop="creator" or @property="schema:author"]')
    candidates += root.xpath('.//*[@class or @id]')
    names = []
    for node in candidates:
        marker = ' '.join((node.get('class', ''), node.get('id', '')))
        semantic = node.get('rel') == 'author' or node.get('itemprop') in ('author', 'creator') or node.get('property') == 'schema:author'
        if not semantic and not re.search(r'(?:^|[ _-])(?:byline|author-name|author)(?:$|[ _-])', marker, re.I):
            continue
        if not eligible(node):
            continue
        named = node.xpath('.//*[@itemprop="name" or @property="schema:name"]')
        value = _text(named[0] if named else node)
        if len(value) <= 160 and len(value.split()) <= 16:
            name = _author_names(value)
            if name:
                names.append(name)
    if names:
        return _author_names(names)
    # Plain "By ..." headings and short opening paragraphs on older pages.
    for node in root.xpath('.//h1|.//h2|.//h3|.//p')[:12]:
        value = _text(node)
        if eligible(node) and len(value) <= 120 and re.match(r'^(?:written\s+by|by|author:)\s+\S', value, re.I):
            return _author_names(value)
    for node in root.xpath('.//p|.//pre')[:12]:
        if not eligible(node):
            continue
        value = _text(node)[:1800] if node.tag == 'pre' else _text(node)[:250]
        attribution = re.search(r"\b(?i:lectures?\s+(?:given|delivered)\s+by|(?:book|essay|article|research|report)\s+(?:written\s+)?by)\s+([A-ZÀ-ÖØ-Þ][\w’'.-]*(?:\s+(?:[A-ZÀ-ÖØ-Þ][\w’'.-]*|von|van|de|del|da)){1,5})(?=\s+(?:at|in|on|was|is|published)\b|[,.;]|$)", value)
        if attribution:
            return _author_names(attribution.group(1))
    # A closing writer biography corroborated by the opening deck is a credit,
    # unlike an isolated person mentioned in the middle of the article.
    paragraphs = [node for node in root.xpath('.//p') if eligible(node)]
    opening = ' '.join(_text(node) for node in paragraphs[:3])[:1500]
    for node in paragraphs[-3:]:
        value = _text(node)
        bio = re.match(r"^([A-ZÀ-ÖØ-Þ][\w’'.-]*(?:\s+(?:[A-ZÀ-ÖØ-Þ][\w’'.-]*|van|von|de)){1,5}) is (?:the |an? )?author of\b", value)
        if bio and re.search(r'\b' + re.escape(bio.group(1)) + r'\b', opening):
            return _author_names(bio.group(1))
    return _opening_author(root, eligible)


def analyze_html(html, url, pagination_base=None):
    """Return bounded format/reader/chapter candidates and public body fragments.

    Always returns title, description, author, canonical_url, pdf_links,
    epub_links, reader_links, chapter_links, document_host, document_page_count,
    article_html, document_text_html, structured_text_html, access_restricted.
    Optional values are None (or an empty string for textual metadata).
    """
    tree = _parse(html)
    metadata = {}
    for meta in tree.xpath("//meta[@content]"):
        key = (meta.get("name") or meta.get("property") or meta.get("itemprop") or "").lower()
        if key:
            metadata.setdefault(key, meta.get("content", "").strip())
    titles = tree.xpath("//title/text()")
    title = metadata.get("og:title") or metadata.get("twitter:title") or (titles[0].strip() if titles else "")
    description = metadata.get("description") or metadata.get("og:description") or metadata.get("twitter:description") or ""
    author_values = [m.get("content", "") for m in tree.xpath("//meta[@content]")
                     if (m.get("name") or m.get("property") or m.get("itemprop") or "").lower()
                     in ("author", "citation_author", "dc.creator", "dcterms.creator", "dc:creator", "parsely-author", "article:author", "byl")]
    result = dict(title=title, author=_author_names(author_values), description=description,
                  canonical_url=None, pdf_links=[], epub_links=[], reader_links=[], chapter_links=[], pagination_links=[],
                  document_host=_is_document_host(url), document_page_count=None,
                  visible_document_pages=0, preview_ended=False,
                  article_html=None, document_text_html=None, structured_text_html=None,
                  access_restricted=False)
    result['display_title'] = ''
    title_key = _normalized(title)
    for node in tree.xpath('//h1|//b|//strong|//font'):
        if _hidden(node) or _related_link(node) or node.xpath('ancestor::nav'):
            continue
        value = _text(node)
        key = _normalized(value)
        if key and (key == title_key or (node.tag == 'h1' and len(key) >= 12 and title_key.startswith(key))):
            result['display_title'] = value
            break
    # Retain all published description variants for quality comparison.
    result["descriptions"] = list(dict.fromkeys(metadata[k] for k in ("description", "og:description", "twitter:description") if metadata.get(k)))
    title_variants = [title] + [metadata.get(k, "") for k in ("og:title", "twitter:title")] + titles
    title_variants.extend(_text(node) for node in tree.xpath("//h1") if not _hidden(node) and len(_text(node)) <= 300)
    result["titles"] = list(dict.fromkeys(value.strip() for value in title_variants if value.strip()))
    # A failed format download can redirect to an HTML login page. Require both
    # a visible password form and an authentication page heading, so an ordinary
    # article with a sidebar sign-in widget remains readable.
    password_form = any(not _hidden(node) and node.xpath("ancestor::form")
                        for node in tree.xpath('//input[translate(@type,"ABCDEFGHIJKLMNOPQRSTUVWXYZ","abcdefghijklmnopqrstuvwxyz")="password"]'))
    auth_heading = any(re.match(r"^(?:sign[ -]?in|log[ -]?in|login)\b", value.strip(), re.I)
                       for value in result["titles"])
    if password_form and auth_heading:
        result["access_restricted"] = True
    seen = {key: set() for key in ("pdf_links", "epub_links", "reader_links", "chapter_links", "pagination_links")}

    def candidate(key, target, label):
        if target and target not in seen[key] and len(result[key]) < (80 if key == "chapter_links" else 20):
            seen[key].add(target)
            result[key].append({"url": target, "label": _TITLE_RE.sub(" ", label).strip()[:240]})

    base = url
    page_base = pagination_base or url
    if not pagination_base:
        for node in tree.xpath('//link[@href]'):
            canonical = _absolute(url, node.get('href'))
            if 'canonical' in node.get('rel', '').lower().split() and canonical and same_article_page(canonical, url):
                page_base = canonical
                break
    for node in tree.xpath("//link[@href]"):
        target = _absolute(base, node.get("href"))
        rel = set(node.get("rel", "").lower().split())
        if "next" in rel and target and same_article_page(page_base, target):
            candidate("pagination_links", target, "Next article page")
        if "canonical" in rel and target and _same_site(url, target):
            result["canonical_url"] = target
            if target != _absolute(url, url):
                candidate("reader_links", target, "Canonical page")
        if "amphtml" in rel and target and _same_site(url, target):
            candidate("reader_links", target, "AMP reading page")
        media = node.get("type", "").lower().split(";", 1)[0]
        if media == "application/pdf":
            candidate("pdf_links", target, node.get("title", "PDF"))
        elif media == "application/epub+zip":
            candidate("epub_links", target, node.get("title", "EPUB"))
    for key in ("citation_pdf_url", "dc.relation.hasformat"):
        target = _absolute(base, metadata.get(key))
        if key == "citation_pdf_url" or (target and urlsplit(target).path.lower().endswith(".pdf")):
            candidate("pdf_links", target, "Published PDF")

    source_path = urlsplit(url).path or "/"
    trimmed = source_path.rstrip("/")
    leaf = trimmed.rsplit("/", 1)[-1]
    if "." in leaf or leaf.lower() in ("index", "contents", "toc", "table-of-contents"):
        chapter_prefix = trimmed.rsplit("/", 1)[0] + "/"
    else:
        chapter_prefix = trimmed + "/"
    source_absolute = _absolute(url, url)
    for anchor in tree.xpath("//a[@href]"):
        if _hidden(anchor):
            continue
        target = _absolute(base, anchor.get("href"))
        if target and "next" in anchor.get("rel", "").lower().split() and _article_pagination_anchor(anchor) and same_article_page(page_base, target):
            candidate("pagination_links", target, "Next article page")
        if not target or target == source_absolute:
            continue
        label = _text(anchor) or anchor.get("aria-label", "") or anchor.get("title", "")
        hint = " ".join((label, anchor.get("title", ""), anchor.get("download", ""))).lower()
        target_path = urlsplit(target).path.lower()
        mime = anchor.get("type", "").lower().split(";", 1)[0]
        if target_path.endswith(".pdf") or mime == "application/pdf" or re.search(r"\b(?:download|read|view|open)\b.{0,30}\bpdf\b|\bpdf\b.{0,30}\b(?:download|version|format)\b", hint):
            candidate("pdf_links", target, label or "PDF")
        elif target_path.endswith(".epub") or mime == "application/epub+zip" or re.search(r"\bepub\b", hint):
            candidate("epub_links", target, label or "EPUB")
        if _same_site(url, target):
            rel = set(anchor.get("rel", "").lower().split())
            if "canonical" in rel or re.search(r"\b(?:printer[ -]friendly|print(?:able)? (?:version|view)|reader (?:view|version)|reading view|read(?:er)? online|full text|plain text|text only)\b", hint):
                candidate("reader_links", target, label or "Reading page")
            target_case_path = urlsplit(target).path
            if _CHAPTER_LABEL.match(label.strip()) and target_case_path.startswith(chapter_prefix) and not _related_link(anchor):
                candidate("chapter_links", target, label)

    structured_bodies = []
    declared_counts = []
    for node in tree.xpath('//script[translate(@type,"ABCDEFGHIJKLMNOPQRSTUVWXYZ","abcdefghijklmnopqrstuvwxyz")="application/ld+json"]'):
        raw = node.text or ""
        if len(raw) > 2_000_000:
            continue
        try:
            structured = json.loads(raw)
        except (ValueError, TypeError):
            continue
        objects = list(_jsonld_objects(structured))
        references = {item["@id"]: item for item, _ in objects if isinstance(item.get("@id"), str)}
        for item, restricted in objects:
            types = item.get("@type", [])
            types = [types] if isinstance(types, str) else types if isinstance(types, list) else []
            article_type = any(str(t).rsplit("/", 1)[-1] in ("Article", "NewsArticle", "BlogPosting", "ScholarlyArticle", "TechArticle", "Report") for t in types)
            if restricted:
                result["access_restricted"] = True
            if article_type and not restricted and isinstance(item.get("articleBody"), str):
                body = item["articleBody"].strip()
                if len(_words(body)) >= 20:
                    structured_bodies.append(body)
            author_type = article_type or any(str(t).rsplit('/', 1)[-1] in ('Book', 'Chapter') for t in types)
            # Ignore authors attached to a different story in a recommendation list.
            item_title = item.get('headline') or item.get('name')
            title_matches = not item_title or any(_normalized(item_title) in _normalized(v) or _normalized(v) in _normalized(item_title) for v in result['titles'] if v)
            if not result["author"] and author_type and title_matches:
                result["author"] = _author_names(item.get('author') or item.get('creator'), references)
            if item.get("numberOfPages") is not None:
                declared_counts.append(item["numberOfPages"])
    for key in ("numberofpages", "citation_num_pages", "document:pages", "og:page_count", "pagecount", "page_count"):
        if metadata.get(key):
            declared_counts.append(metadata[key])
    for value in declared_counts:
        if re.fullmatch(r"\d{1,6}", str(value).strip()) and 0 < int(value) <= 100000:
            result["document_page_count"] = int(value)
            break
    if structured_bodies and not result["access_restricted"]:
        body = max(structured_bodies, key=len)
        result["structured_text_html"] = "<article>" + "".join("<p>%s</p>" % escape(p.strip()) for p in re.split(r"\n\s*\n", body) if p.strip()) + "</article>"

    if not result["author"]:
        result["author"] = _visible_author(tree, result["document_host"])

    public_nodes = []
    text_layers = []
    for node in tree.iter():
        if not isinstance(node.tag, str) or _hidden(node):
            continue
        classes = set(node.get("class", "").split())
        marker = node.get("id", "")
        is_text_layer = bool(classes & {"text_layer", "text-layer", "textLayer", "page-text", "page_text", "document-text", "document_text"}) or marker in {"document-text", "document_text"}
        if is_text_layer and len(_words(_text(node))) >= 3:
            if not any(parent in text_layers for parent in node.iterancestors()):
                text_layers.append(node)
        if node.tag.lower() in ("article", "main") or node.get("itemprop") == "articleBody" or node.get("role") == "main":
            fragment = _clean_fragment(node)
            count = len(_words(_text(_parse(fragment))))
            if count >= 20:
                public_nodes.append((count, fragment))
    if text_layers:
        result["document_text_html"] = "<article>" + "".join(_clean_fragment(node) for node in text_layers) + "</article>"
    if public_nodes:
        # The caller still runs an article extractor on this scoped public fragment.
        result["article_html"] = max(public_nodes, key=lambda item: item[0])[1]
    if result["document_host"]:
        result["visible_document_pages"] = _visible_document_pages(tree)
        result["preview_ended"] = any(
            _PREVIEW_ENDING.fullmatch(_text(node)) for node in tree.iter()
            if isinstance(node.tag, str) and node.tag.lower() not in ("script", "style", "title")
            and not _hidden(node) and len(_text(node)) <= 120)
    return result


def quality_report(book, html, url):
    """Identify empty/metadata-only imports; 'usable' does not certify completeness."""
    info = analyze_html(html, url)
    blocks = book.get("blocks", []) if isinstance(book, dict) else []
    texts = [str(b.get("text", "")).strip() for b in blocks if isinstance(b, dict) and b.get("kind") != "image"]
    full_text = " ".join(texts)
    count = len(_words(full_text))
    report = dict(status="usable", reason="Text was extracted; review it against the source.", word_count=count, description_only=False)
    if count < 20:
        report.update(status="empty", reason="Too little source text was extracted to make a readable document.")
        return report
    if info["access_restricted"]:
        report.update(status="incomplete", reason="The source marks this reading copy as access-restricted; its preview was not imported as the complete text.")
        return report
    if not info["document_host"]:
        return report
    if info["preview_ended"]:
        report.update(status="incomplete", reason="The document page explicitly ends at a preview; it was not imported as the complete work.")
        return report
    expected_pages = info.get("document_page_count")
    if expected_pages and info["visible_document_pages"] < expected_pages:
        report.update(status="incomplete", expected_pages=expected_pages,
                      visible_pages=info["visible_document_pages"],
                      reason="Only %d of %d declared document pages contain visible text; the partial work was not imported."
                      % (info["visible_document_pages"], expected_pages))
        return report

    titles = {_normalized(value) for value in info["titles"]} | {_normalized(book.get("title", ""))}
    substantive = [_normalized(text) for text in texts if _normalized(text) and _normalized(text) not in titles and _normalized(text) not in _STUBS]
    body = " ".join(substantive)
    descriptions = [_normalized(value) for value in info["descriptions"] if value]
    metadata_only = bool(body and descriptions and all(any(part == description or part in description for description in descriptions) for part in substantive))
    if not metadata_only and body and descriptions:
        # Exact word sequences, not vocabulary overlap, avoid mistaking a real body
        # for its short summary. Small title/placeholder leftovers are tolerated.
        for description in descriptions:
            if len(description.split()) >= 20 and description in body:
                remainder = body.replace(description, " ")
                if len(remainder.split()) <= max(6, int(len(body.split()) * .05)):
                    metadata_only = True
                    break
    if metadata_only:
        report.update(status="incomplete", description_only=True,
                      reason="The page supplied a document description rather than the document text.")
        return report
    has_stub = any(_normalized(text) in _STUBS for text in texts)
    if not body or (has_stub and len(body.split()) < 50 and not info["document_text_html"]):
        report.update(status="incomplete", reason="Only the document viewer shell or a short preview was extracted.")
    elif info["access_restricted"] and count < 150 and not info["document_text_html"]:
        report.update(status="incomplete", reason="The page marks its article as restricted and only a short preview was extracted.")
    return report
