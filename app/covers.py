"""Local, bounded cover images and a plain typographic fallback."""
import hashlib
import io
import os
from pathlib import Path
import re
import tempfile
import warnings

from PIL import Image, ImageDraw, ImageFont, ImageOps

MAX_COVER_BYTES = 15 * 1024 * 1024
MAX_COVER_PIXELS = 40_000_000
COVER_SIZE = (1600, 2560)


def _write(path, data):
    descriptor, temporary = tempfile.mkstemp(prefix='.cover-', dir=str(path.parent))
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def store_cover(data, assets, source='upload'):
    if not isinstance(data, bytes) or not data or len(data) > MAX_COVER_BYTES:
        raise ValueError('Choose a cover image smaller than 15 MB.')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as original:
                if original.format not in ('PNG', 'JPEG', 'WEBP', 'GIF'):
                    raise ValueError('Choose a PNG, JPEG, or WebP cover.')
                if original.width * original.height > MAX_COVER_PIXELS or min(original.size) < 16:
                    raise ValueError('Choose a cover between 16 pixels and 40 megapixels.')
                original.load()
                picture = ImageOps.exif_transpose(original).convert('RGBA')
        picture.thumbnail((2000, 3200), Image.Resampling.LANCZOS)
        background = Image.new('RGB', picture.size, 'white')
        background.paste(picture, mask=picture.getchannel('A'))
        output = io.BytesIO()
        background.save(output, 'JPEG', quality=92, optimize=True)
    except ValueError:
        raise
    except Exception:
        raise ValueError('The cover image could not be read. Choose a PNG, JPEG, or WebP image.') from None
    payload = output.getvalue()
    name = 'cover-' + hashlib.sha256(payload).hexdigest()[:24] + '.jpg'
    assets = Path(assets)
    assets.mkdir(parents=True, exist_ok=True)
    _write(assets / name, payload)
    return {'asset': name, 'source': source}


def cover_path(cover, assets):
    if not isinstance(cover, dict):
        raise ValueError('Invalid cover image.')
    name = cover.get('asset', '')
    if not isinstance(name, str) or Path(name).name != name or not name or Path(name).suffix.lower() not in ('.jpg', '.jpeg', '.png'):
        raise ValueError('Invalid cover image.')
    root = Path(assets).resolve()
    path = (root / name).resolve()
    if path.parent != root or not path.is_file():
        raise ValueError('The cover is missing. Choose a cover again.')
    return path


def _font(size, text, heading=True):
    broad = any(ord(c) > 0x24f for c in text)
    paths = ([] if not broad else [('/System/Library/Fonts/Supplemental/Arial Unicode.ttf', 0)]) + [
        ('/System/Library/Fonts/Supplemental/Futura.ttc', 4 if heading else 0),
        ('/System/Library/Fonts/Supplemental/Arial Bold.ttf', 0),
        ('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf', 0),
    ]
    for path, index in paths:
        try:
            return ImageFont.truetype(path, size, index=index)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _clean(value, default=''):
    return re.sub(r'\s+', ' ', ''.join(c for c in str(value or '') if c.isprintable())).strip()[:1000] or default


def _lines(text, draw, font, width):
    lines, current = [], ''
    for word in text.split():
        if draw.textlength(word, font=font) > width:
            if current:
                lines.append(current)
                current = ''
            for character in word:
                if current and draw.textlength(current + character, font=font) > width:
                    lines.append(current)
                    current = ''
                current += character
        elif current and draw.textlength(current + ' ' + word, font=font) > width:
            lines.append(current)
            current = word
        else:
            current = (current + ' ' + word).strip()
    if current:
        lines.append(current)
    return lines


def generated_cover(title, author, assets, background_asset=None):
    title, author = _clean(title, 'Untitled'), _clean(author)
    key = hashlib.sha256(('read-elsewhere-cover-futura-v3\0' + title + '\0' + author + '\0' + (background_asset or '')).encode()).hexdigest()[:24]
    cover = {'asset': 'cover-title-' + key + '.jpg', 'source': 'generated', 'title': title, 'author': author}
    assets = Path(assets)
    assets.mkdir(parents=True, exist_ok=True)
    path = assets / cover['asset']
    background_path = None
    if background_asset:
        background_path = cover_path({'asset': background_asset}, assets)
        cover['background_asset'] = background_asset
    if path.is_file():
        return cover
    picture = Image.new('RGB', COVER_SIZE, 'white')
    if background_path:
        with Image.open(background_path) as source:
            background = ImageOps.fit(source.convert('RGB'), COVER_SIZE, Image.Resampling.LANCZOS)
        picture = Image.blend(picture, background, 0.5)
    draw = ImageDraw.Draw(picture)
    display_title = title.upper()
    for size in range(300, 31, -4):
        font = _font(size, display_title)
        lines = _lines(display_title, draw, font, 1240)
        line_height = int(size * 1.04)
        words_fit = all(len(word) > 40 or draw.textlength(word, font=font) <= 1240
                        for word in display_title.split())
        if words_fit and len(lines) * line_height <= 1470:
            break
    # Extreme metadata remains complete in the EPUB; only its cover label is bounded.
    maximum = max(1, 1470 // line_height)
    if len(lines) > maximum:
        lines = lines[:maximum]
        lines[-1] = lines[-1].rstrip() + '…'
        while draw.textlength(lines[-1], font=font) > 1240:
            lines[-1] = lines[-1][:-2] + '…'
    top = 270
    for line in lines:
        draw.text((180, top), line, font=font, fill='black', anchor='lt')
        top += line_height
    if author:
        author_font = _font(52, author.upper(), heading=False)
        author_lines = _lines(author.upper(), draw, author_font, 1200)[:4]
        top = max(2070, top + 140)
        for line in author_lines:
            draw.text((180, top), line, font=author_font, fill='black', anchor='lt')
            top += 68
    output = io.BytesIO()
    picture.save(output, 'JPEG', quality=92, optimize=True)
    _write(path, output.getvalue())
    return cover


def image_cover_with_author(cover, author, assets):
    author = _clean(author)
    original = {**cover, 'asset': cover.get('original_asset', cover['asset'])}
    source_path = cover_path(original, assets)
    if not author:
        return {k: v for k, v in original.items() if k not in ('original_asset', 'footer_author')}
    key = hashlib.sha256(('image-author-v2\0' + original['asset'] + '\0' + author).encode()).hexdigest()[:24]
    result = {**cover, 'asset': 'cover-author-' + key + '.jpg',
              'original_asset': original['asset'], 'footer_author': author}
    path = Path(assets) / result['asset']
    if path.is_file():
        return result
    font = _font(52, author.upper(), heading=False)
    measure = ImageDraw.Draw(Image.new('RGB', (1600, 1)))
    lines = _lines(author.upper(), measure, font, 1240)[:4]
    author_top = 2240 - 68 * (len(lines) - 1)
    with Image.open(source_path) as source:
        image = ImageOps.contain(source.convert('RGB'), (1600, author_top - 180), Image.Resampling.LANCZOS)
    picture = Image.new('RGB', (1600, 2400), 'white')
    picture.paste(image, ((1600 - image.width) // 2, 0))
    draw = ImageDraw.Draw(picture)
    for index, line in enumerate(lines):
        draw.text((180, author_top + index * 68), line, font=font, fill='black', anchor='lt')
    output = io.BytesIO()
    picture.save(output, 'JPEG', quality=92, optimize=True)
    _write(path, output.getvalue())
    return result


def ensure_cover(book, assets):
    cover = book.get('cover')
    if cover is not None and not isinstance(cover, dict):
        raise ValueError('Invalid cover image.')
    if cover and cover.get('source') != 'generated':
        cover_path(cover, assets)
        if cover.get('source') == 'upload':
            return image_cover_with_author(cover, book.get('author'), assets)
        return dict(cover)
    return generated_cover(book.get('title'), book.get('author'), assets,
                           (cover or {}).get('background_asset'))
