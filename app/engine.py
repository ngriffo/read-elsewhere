"""Conservative, local PDF reconstruction for ReadElsewhere.

PDFs describe paint positions, not paragraphs. This module preserves uncertain
content as source images and reports it rather than pretending every PDF reflows.
"""
from __future__ import annotations

import collections
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import unicodedata
from dataclasses import dataclass
from typing import Optional

import pymupdf as fitz

_OCR_LOCK = threading.Lock()
_LANGUAGES = {"eng": "en-US", "fra": "fr-FR", "deu": "de-DE", "spa": "es-ES", "ita": "it-IT", "por": "pt-BR", "jpn": "ja-JP", "kor": "ko-KR", "chi_sim": "zh-Hans", "chi_tra": "zh-Hant"}
_LIST = re.compile(r"^(?:[•●▪◦‣⁃*]|[-–]\s|\(?\d{1,3}[.)]\s|[a-z][.)]\s)")
_CHAPTER = re.compile(
    r"^(?:(?:chapter|part|book|section)\s+(?:\d+|[ivxlcdm]+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty)\b"
    r"|appendix(?:\s+(?:[a-z]|\d+))?(?:\s*$|\s*[:.\-—])"
    r"|(?:prologue|epilogue|contents|introduction|conclusion|references|bibliography)\s*$)", re.I)
_PAGE_NUMBER = re.compile(r"^(?:page\s+)?(?:\d{1,5}|[ivxlcdm]{1,8})(?:\s*(?:/|of)\s*\d+)?$", re.I)


@dataclass
class Line:
    text: str
    bbox: tuple
    size: float
    bold: bool = False
    block: int = 0
    col: int = 0
    italic: bool = False
    equation: bool = False


def _clean(text):
    # Preserve superscripts and mathematical alphabets; only expand typographic
    # ligatures instead of applying compatibility normalization to every glyph.
    text = unicodedata.normalize("NFC", text).translate(str.maketrans({"ﬀ":"ff", "ﬁ":"fi", "ﬂ":"fl", "ﬃ":"ffi", "ﬄ":"ffl", "ﬅ":"st", "ﬆ":"st"})).replace("\u00ad", "").replace("\u00a0", " ")
    return re.sub(r"[ \t]+", " ", "".join(c for c in text if c >= " " or c == "\t")).strip()


def _area(box):
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def _intersection(a, b):
    return _area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))


def _contained(line, box):
    return _intersection(line.bbox, box) >= _area(line.bbox) * .65


def _font_size(lines):
    counts = collections.Counter()
    for line in lines:
        if line.text:
            counts[round(line.size * 2) / 2] += len(line.text)
    return counts.most_common(1)[0][0] if counts else 11.0


def _extract_lines(page):
    flags = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES & ~fitz.TEXT_PRESERVE_LIGATURES
    data = page.get_text("dict", flags=flags)
    lines = []
    rotated = False
    for index, block in enumerate(data["blocks"]):
        if block.get("type") != 0:
            continue
        for row in block.get("lines", []):
            if abs(row.get("dir", (1, 0))[1]) > .1:
                rotated = True
            spans = row.get("spans", [])
            text = ""
            previous = None
            for span in spans:
                value = span.get("text", "")
                if previous and text and value and not text[-1].isspace() and not value[0].isspace():
                    # A missing space between different-font spans is frequent in PDFs.
                    if span["bbox"][0] - previous["bbox"][2] > max(1, span["size"] * .13):
                        text += " "
                text += value
                previous = span
            text = _clean(text)
            if not text:
                continue
            weight = sum(max(1, len(s["text"])) for s in spans)
            size = sum(s["size"] * max(1, len(s["text"])) for s in spans) / max(1, weight)
            bold = sum(max(1, len(s["text"])) for s in spans if s.get("flags", 0) & 16) > weight * .5
            italic = sum(max(1, len(s["text"])) for s in spans if s.get("flags", 0) & 2) > weight * .5
            math_weight = sum(max(1, len(s["text"])) for s in spans if re.search(r"(?:math|cmmi|cmsy|cmex|symbol|stix)", s.get("font", ""), re.I))
            math_symbols = len(re.findall(r"[∑∏∫√≈≠±≤≥∂∞∇∈∉∪∩⊂⊃∀∃]", text))
            equation = len(text) < 160 and (math_weight > weight * .35 or math_symbols >= 2)
            lines.append(Line(text, tuple(row["bbox"]), size, bold, index, italic=italic, equation=equation))
    return lines, rotated


def _vision_binary():
    bundled = Path(__file__).with_name("readelsewhere-ocr")
    if bundled.is_file() and os.access(str(bundled), os.X_OK):
        return bundled
    source = Path(__file__).with_name("ocr.swift")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()[:16]
    cache = Path(tempfile.gettempdir()) / "readelsewhere-vision"
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    binary = cache / ("ocr-" + digest)
    with _OCR_LOCK:
        if not binary.exists():
            compiler = shutil.which("swiftc")
            if not compiler:
                raise RuntimeError("Apple's command line tools are needed for local OCR (xcode-select --install).")
            pending = cache / ("building-%s-%s" % (digest, os.getpid()))
            try:
                result = subprocess.run([compiler, str(source), "-o", str(pending), "-module-cache-path", str(cache / "modules")], capture_output=True, text=True, timeout=150)
                if result.returncode:
                    raise RuntimeError("Native OCR could not be initialized: " + result.stderr.strip()[-250:])
                os.replace(str(pending), str(binary))
            finally:
                pending.unlink(missing_ok=True)
    return binary


def _ocr(page, asset_dir, language):
    scale = min(3.0, 3200 / max(page.rect.width, page.rect.height))
    path = asset_dir / ("ocr-input-%04d.png" % (page.number + 1))
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    pix.save(str(path))
    try:
        if sys.platform == "darwin":
            binary = _vision_binary()
            result = subprocess.run([str(binary), str(path), _LANGUAGES.get(language, language or "auto")], capture_output=True, text=True, timeout=90)
            if result.returncode:
                raise RuntimeError(result.stderr.strip() or "macOS Vision OCR failed")
            rows = json.loads(result.stdout)
            lines = []
            for i, row in enumerate(rows):
                x0, y0, x1, y1 = row["box"]
                box = (x0 * page.rect.width, y0 * page.rect.height, x1 * page.rect.width, y1 * page.rect.height)
                lines.append(Line(_clean(row["text"]), box, max(5.0, (box[3] - box[1]) * .9), block=i))
            confidence = statistics.mean(r["confidence"] for r in rows) if rows else 0
            return lines, confidence, "macOS Vision"
        if shutil.which("tesseract"):
            result = subprocess.run(["tesseract", str(path), "stdout", "-l", language or "eng", "tsv"], capture_output=True, text=True, timeout=120)
            if result.returncode:
                raise RuntimeError(result.stderr.strip()[-250:])
            import csv
            import io
            grouped = collections.OrderedDict()
            confidences = []
            for row in csv.DictReader(io.StringIO(result.stdout), delimiter="\t"):
                text = row.get("text", "").strip()
                if row.get("level") != "5" or not text:
                    continue
                key = (row["block_num"], row["par_num"], row["line_num"])
                grouped.setdefault(key, []).append(row)
                confidences.append(float(row["conf"]) / 100)
            lines = []
            for i, words in enumerate(grouped.values()):
                x0 = min(float(w["left"]) for w in words) / scale
                y0 = min(float(w["top"]) for w in words) / scale
                x1 = max(float(w["left"]) + float(w["width"]) for w in words) / scale
                y1 = max(float(w["top"]) + float(w["height"]) for w in words) / scale
                lines.append(Line(_clean(" ".join(w["text"] for w in words)), (x0, y0, x1, y1), (y1-y0)*.9, block=i))
            return lines, statistics.mean(confidences) if confidences else 0, "Tesseract"
        raise RuntimeError("Install Tesseract to recognize scanned pages on this computer.")
    finally:
        path.unlink(missing_ok=True)


def ocr_status():
    if sys.platform == "darwin":
        bundled = Path(__file__).with_name("readelsewhere-ocr")
        return {"available": (bundled.is_file() and os.access(str(bundled), os.X_OK)) or bool(shutil.which("swiftc")), "engine": "macOS Vision"}
    return {"available": bool(shutil.which("tesseract")), "engine": "Tesseract"}


def _crop(page, rect, asset_dir, prefix):
    rect = fitz.Rect(rect) & page.rect
    if rect.is_empty or rect.width < 1 or rect.height < 1:
        return None
    name = "%s-%04d-%s.png" % (prefix, page.number + 1, hashlib.sha1(str(tuple(rect)).encode()).hexdigest()[:10])
    scale = min(2.5, 2200 / max(rect.width, rect.height))
    page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=rect, alpha=False).save(str(asset_dir / name))
    return name


def _header_key(text):
    return re.sub(r"\d+", "#", _clean(text).casefold())


def _protected_margin_line(line, body_size):
    # A numbered note or list item is content even when its wording repeats at
    # the foot of several pages. Digit normalization must not erase its values.
    note_prefix = re.match(r"^(?:\d{1,3}[.)]?\s+|[¹²³⁴⁵⁶⁷⁸⁹⁰*†‡]\s*)\S", line.text)
    return _heading(line, body_size) or bool(_LIST.match(line.text)) or bool(note_prefix)


def _remove_margins(pages, body_size):
    seen = collections.defaultdict(set)
    for item in pages:
        for line in item["lines"]:
            at_top = line.bbox[3] < item["height"] * .09
            at_bottom = line.bbox[1] > item["height"] * .91
            if (at_top or at_bottom) and len(line.text) < 110 and line.size <= body_size * 1.2 and not _protected_margin_line(line, body_size):
                seen[("top" if at_top else "bottom", _header_key(line.text))].add(item["page"])
    threshold = max(2, math.ceil(len(pages) * .3))
    repeated = {key for key, indices in seen.items() if len(indices) >= threshold}
    removed = 0
    for item in pages:
        kept = []
        for line in item["lines"]:
            side = "top" if line.bbox[3] < item["height"] * .09 else ("bottom" if line.bbox[1] > item["height"] * .91 else "")
            page_number = side and _PAGE_NUMBER.fullmatch(line.text) and line.size <= body_size * 1.2
            if not _protected_margin_line(line, body_size) and (page_number or (side, _header_key(line.text)) in repeated):
                removed += 1
            else:
                kept.append(line)
        item["lines"] = kept
    return removed


def _media_regions(page, lines, asset_dir, include_images, warnings, recognized_scan=False):
    if not include_images:
        return []
    regions = []
    # Preserve the visual layout of ruled tables, including their text exactly once.
    try:
        tables = page.find_tables().tables
        for table in tables:
            if table.row_count >= 2 and table.col_count >= 2 and _area(table.bbox) > 900:
                regions.append((tuple(table.bbox), "Table from source page %d" % (page.number+1), "table"))
    except Exception:
        pass  # Text extraction remains available when table analysis is unsupported.
    try:
        for info in page.get_image_info():
            box = tuple(info["bbox"])
            if _area(box) < 500 or min(box[2]-box[0], box[3]-box[1]) < 12:
                continue
            if _area(box) > _area(tuple(page.rect)) * .8 and (recognized_scan or sum(len(l.text) for l in lines) > 120):
                continue  # Scan's text layer or a full-page decorative background.
            if any(_intersection(box, r[0]) > min(_area(box), _area(r[0])) * .65 for r in regions):
                continue
            regions.append((box, "Illustration from source page %d" % (page.number+1), "illustration"))
    except Exception:
        pass
    for line in lines:
        if line.equation and not any(_intersection(line.bbox, r[0]) > _area(line.bbox) * .6 for r in regions):
            regions.append((line.bbox, "Equation from source page %d" % (page.number+1), "equation"))
    # Keep substantial vector diagrams. Rules and page frames are intentionally excluded.
    try:
        drawings = page.get_drawings()
        if len(drawings) >= 3:
            for rect in page.cluster_drawings():
                box = tuple(rect)
                if rect.width < 60 or rect.height < 35 or _area(box) < 2500 or _area(box) > _area(tuple(page.rect)) * .6:
                    continue
                count = sum(1 for d in drawings if _intersection(tuple(d["rect"]), box) > _area(tuple(d["rect"])) * .8 and _area(tuple(d["rect"])) > 5)
                if count < 3:
                    continue
                contained = [l for l in lines if _contained(l, box)]
                if sum(len(l.text) for l in contained) > 900:
                    continue
                if any(_intersection(box, r[0]) > min(_area(box), _area(r[0])) * .25 for r in regions):
                    continue
                regions.append((box, "Diagram from source page %d" % (page.number+1), "diagram"))
    except Exception:
        pass
    media = []
    for box, alt, kind in regions:
        # Slight padding avoids clipping table rules and figure borders.
        expanded = (box[0]-2, box[1]-2, box[2]+2, box[3]+2)
        asset = _crop(page, expanded, asset_dir, kind)
        if asset:
            media.append({"kind": "image", "text": "", "page": page.number+1, "asset": asset, "alt": alt, "bbox": list(expanded), "media_type": kind})
    if any(r[2] == "table" for r in regions):
        warnings.append({"page": page.number+1, "code": "table_image", "message": "A table is preserved as an image so its rows and columns stay aligned. Check its size in the preview."})
    if any(r[2] == "equation" for r in regions):
        warnings.append({"page": page.number+1, "code": "equation_image", "message": "A mathematical expression is preserved as an image to retain its notation."})
    return media


def _ordered(lines, media, width, layout):
    mid = width / 2
    useful = [l for l in lines if len(l.text) > 15 and l.bbox[2]-l.bbox[0] > width*.15]
    left = [l for l in useful if l.bbox[2] < mid+8]
    right = [l for l in useful if l.bbox[0] > mid-8]
    overlap = 0
    if left and right:
        overlap = min(max(l.bbox[3] for l in left), max(l.bbox[3] for l in right)) - max(min(l.bbox[1] for l in left), min(l.bbox[1] for l in right))
    columns = layout == "two" or (layout == "auto" and len(left) >= 3 and len(right) >= 3 and len(left)+len(right) >= len(useful)*.65 and overlap > 40)
    items = list(lines) + media
    box = lambda item: item.bbox if isinstance(item, Line) else item["bbox"]
    if not columns:
        return sorted(items, key=lambda item: (round(box(item)[1], 1), box(item)[0])), False
    # Full-width headings/figures separate column bands, each read left then right.
    spanning = sorted([i for i in items if box(i)[0] < mid-10 and box(i)[2] > mid+10], key=lambda i: box(i)[1])
    regular = [i for i in items if not any(i is span for span in spanning)]
    result = []
    def append_band(band):
        for col in (0, 1):
            selected = [i for i in band if (0 if (box(i)[0]+box(i)[2])/2 < mid else 1) == col]
            for item in sorted(selected, key=lambda i: (box(i)[1], box(i)[0])):
                if isinstance(item, Line):
                    item.col = col
                result.append(item)
    for span in spanning:
        before = [i for i in regular if (box(i)[1]+box(i)[3])/2 < (box(span)[1]+box(span)[3])/2]
        append_band(before)
        regular = [i for i in regular if not any(i is b for b in before)]
        result.append(span)
    append_band(regular)
    return result, True


def _heading(line, body):
    text = line.text
    if len(text) > 180 or _LIST.match(text):
        return False
    if line.size >= body * 1.24 and len(text) < 150:
        return True
    if _CHAPTER.match(text) and len(text) <= 80 and not text.endswith((",", ";")):
        return True
    if line.bold and line.size >= body*.98 and len(text) <= 75 and not text.endswith((".", ",", ";", ":")):
        return True
    return False


def _join_text(previous, following, dehyphenate):
    if re.search(r"[^\W\d_]\-$", previous, re.UNICODE) and following and following[0].islower():
        if dehyphenate:
            return previous[:-1] + following, 1
        return previous + following, 0
    return previous + " " + following, 0


def _paragraphs(items, body_size, page_number, dehyphenate):
    result = []
    run = []
    repaired = 0
    def flush():
        nonlocal run, repaired
        if not run:
            return
        text = run[0].text
        for line in run[1:]:
            text, count = _join_text(text, line.text, dehyphenate)
            repaired += count
        bbox = [min(l.bbox[0] for l in run), min(l.bbox[1] for l in run), max(l.bbox[2] for l in run), max(l.bbox[3] for l in run)]
        result.append({"kind": "list" if _LIST.match(text) else "paragraph", "text": text, "page": page_number, "bbox": bbox})
        run = []
    for item in items:
        if isinstance(item, dict):
            flush()
            result.append(item)
            continue
        # A wrapped word can begin with a heading keyword (e.g. a compound's
        # second half). Its nearby, same-font continuation is still prose.
        continuation = bool(run and re.search(r"[^\W\d_]\-$", run[-1].text, re.UNICODE)
                            and item.text[:1].islower() and item.col == run[-1].col
                            and 0 <= item.bbox[1]-run[-1].bbox[1] <= run[-1].size*2
                            and abs(item.size-run[-1].size) < body_size*.15)
        if _heading(item, body_size) and not continuation:
            flush()
            result.append({"kind": "heading", "level": 1 if item.size >= body_size*1.5 or _CHAPTER.match(item.text) else 2, "text": item.text, "page": page_number, "bbox": list(item.bbox)})
            continue
        if run:
            prev = run[-1]
            gap = item.bbox[1] - prev.bbox[1]
            new_indent = item.bbox[0] - min(l.bbox[0] for l in run)
            hard_break = (item.col != prev.col or gap < -3 or gap > max(prev.size, item.size) * 2.0 or abs(item.size-prev.size) > body_size*.25 or _LIST.match(item.text))
            paragraph_break = (new_indent > body_size * .9 and prev.text.endswith((".", "!", "?", '"', '”')))
            block_break = item.block != prev.block and prev.text.endswith((".", "!", "?", ":", ";", '”', '"')) and gap > body_size * 1.1
            if hard_break or paragraph_break or block_break:
                flush()
        run.append(item)
    flush()
    return result, repaired


def extract_book(pdf_path: Path, asset_dir: Path, options: Optional[dict] = None, progress=None):
    """Extract PDF pages into editable text/image blocks and local PNG assets.

    The callback receives (current, total, message). Errors for invalid/encrypted
    files raise ValueError; recoverable OCR/layout problems are book warnings.
    """
    options = dict(options or {})
    pdf_path, asset_dir = Path(pdf_path), Path(asset_dir)
    asset_dir.mkdir(parents=True, exist_ok=True)
    notify = progress or (lambda current, total, message: None)
    try:
        doc = fitz.open(str(pdf_path))
    except Exception as error:
        raise ValueError("This file could not be opened as a PDF.") from error
    try:
        if not doc.is_pdf:
            raise ValueError("Please choose a PDF file.")
        if doc.needs_pass:
            raise ValueError("This PDF is password protected. Save an unlocked copy before converting it.")
        if doc.page_count == 0:
            raise ValueError("This PDF has no pages.")
        if doc.page_count > 3000:
            raise ValueError("This PDF has more than 3,000 pages. Split it into smaller books first.")
        start = max(1, int(options.get("start_page") or 1))
        end = min(doc.page_count, int(options.get("end_page") or doc.page_count))
        if start > end:
            raise ValueError("The selected page range is empty.")
        layout = options.get("layout", "auto")
        if layout not in ("auto", "single", "two"):
            layout = "auto"
        language = options.get("language", "eng")
        warnings, pages = [], []
        ocr_failure_reason = None
        stats = {"pages": end-start+1, "ocr_pages": 0, "image_fallback_pages": 0, "headers_removed": 0, "hyphens_repaired": 0, "two_column_pages": 0, "images": 0, "words": 0}
        for index in range(start-1, end):
            page = doc[index]
            notify(index-start+2, (end-start+1)*2, "Reading page %d of %d" % (index+1, end))
            lines, rotated = _extract_lines(page)
            if rotated or page.rotation:
                warnings.append({"page": index+1, "code": "rotated_text", "message": "This page contains rotated text. Check reading order, or preserve the page as an image."})
            text_length = sum(len(l.text) for l in lines)
            try:
                coverage = sum(_area(i["bbox"]) for i in page.get_image_info()) / max(1, _area(tuple(page.rect)))
            except Exception:
                coverage = 0
            scan = text_length < 25 or (text_length < 120 and coverage > .6)
            fallback = False
            recognized_scan = False
            if scan and options.get("ocr", "auto") != "off" and ocr_failure_reason is None:
                notify(index-start+2, (end-start+1)*2, "Recognizing text on page %d" % (index+1))
                try:
                    recognized, confidence, engine = _ocr(page, asset_dir, language)
                    if sum(len(l.text) for l in recognized) > text_length:
                        lines = recognized
                        recognized_scan = True
                        stats["ocr_pages"] += 1
                        warnings.append({"page": index+1, "code": "ocr_review", "message": "Text was recognized with %s. Proofread names, numbers, and punctuation." % engine})
                        if confidence < .7:
                            warnings.append({"page": index+1, "code": "ocr_uncertain", "message": "OCR confidence is low on this page. Compare the text with the original carefully."})
                    if sum(len(l.text) for l in lines) < 15:
                        fallback = True
                except Exception as error:
                    fallback = True
                    ocr_failure_reason = str(error)[:240] or "The OCR service did not respond."
                    warnings.append({"page": index+1, "code": "ocr_unavailable", "message": "OCR was unavailable. This page and any remaining scanned pages in this import will be preserved as images; OCR will not be retried for this book. " + ocr_failure_reason})
            elif scan:
                fallback = True
            if fallback:
                asset = _crop(page, tuple(page.rect), asset_dir, "page")
                media = [{"kind": "image", "text": "", "page": index+1, "asset": asset, "alt": "Original page %d" % (index+1), "bbox": list(page.rect), "media_type": "page"}]
                lines = []
                stats["image_fallback_pages"] += 1
                warnings.append({"page": index+1, "code": "page_image", "message": "This page is preserved as an image because reliable text could not be extracted."})
            else:
                media = _media_regions(page, lines, asset_dir, options.get("include_images", True), warnings, recognized_scan)
                lines = [l for l in lines if not any(_contained(l, m["bbox"]) for m in media)]
            bad_chars = sum(l.text.count("\ufffd") for l in lines)
            if bad_chars:
                warnings.append({"page": index+1, "code": "encoding", "message": "The PDF contains characters that could not be decoded. Check this page against the source."})
            row_groups = collections.Counter(round(l.bbox[1] / 4) for l in lines if len(l.text) < 80)
            if sum(count >= 3 for count in row_groups.values()) >= 3:
                warnings.append({"page": index+1, "code": "complex_layout", "message": "This page has several aligned text columns, which may be an unruled table. Check reading order, or preserve the page as an image."})
            pages.append({"page": index+1, "lines": lines, "media": media, "width": page.rect.width, "height": page.rect.height})
        body_size = _font_size([l for p in pages for l in p["lines"]])
        if options.get("remove_headers", True):
            stats["headers_removed"] = _remove_margins(pages, body_size)
        blocks = []
        for offset, item in enumerate(pages):
            notify(end-start+2+offset, (end-start+1)*2, "Rebuilding paragraphs on page %d" % item["page"])
            ordered, columns = _ordered(item["lines"], item["media"], item["width"], layout)
            if columns:
                stats["two_column_pages"] += 1
            rebuilt, repaired = _paragraphs(ordered, body_size, item["page"], options.get("dehyphenate", True))
            stats["hyphens_repaired"] += repaired
            for block in rebuilt:
                block["id"] = "p%d-b%d" % (item["page"], len(blocks)+1)
                blocks.append(block)
        stats["images"] = sum(b["kind"] == "image" for b in blocks)
        stats["words"] = sum(len(b.get("text", "").split()) for b in blocks)
        metadata = doc.metadata or {}
        title = _clean(metadata.get("title", ""))
        if not title or title.casefold() in ("untitled", "microsoft word", "document"):
            headings = [b["text"] for b in blocks if b["kind"] == "heading" and b["page"] <= start+1 and len(b["text"]) < 100]
            title = headings[0] if headings else pdf_path.stem.replace("_", " ")
        return {"title": title, "author": _clean(metadata.get("author", "")), "language": {"eng":"en", "fra":"fr", "deu":"de", "spa":"es", "ita":"it", "por":"pt", "jpn":"ja", "kor":"ko", "chi_sim":"zh-Hans", "chi_tra":"zh-Hant"}.get(language, "en"), "source_name": pdf_path.name, "page_count": doc.page_count, "start_page": start, "end_page": end, "selected_pages": list(range(start, end+1)), "blocks": blocks, "warnings": warnings, "stats": stats}
    finally:
        doc.close()
