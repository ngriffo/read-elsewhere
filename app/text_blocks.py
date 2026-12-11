"""Bound reading blocks without losing source characters or changing their order."""
import re


def split_text(text, limit=16000):
    while len(text) > limit:
        window = text[:limit]
        # Prefer paragraph, sentence, then word boundaries. Keep whitespace so
        # joining the chunks reproduces the original text exactly.
        cut = 0
        for pattern in (r'\n\s*\n', r'[.!?][\s]+', r'\s+'):
            matches = list(re.finditer(pattern, window))
            if matches and matches[-1].end() >= limit // 2:
                cut = matches[-1].end()
                break
        cut = cut or limit  # A huge unbroken token still must be bounded.
        yield text[:cut]
        text = text[cut:]
    if text:
        yield text


def normalize_blocks(book):
    used = {b['id'] for b in book.get('blocks', [])}
    blocks = []
    for block in book.get('blocks', []):
        text = block.get('text', '')
        if block['kind'] == 'image' or len(text) <= 16000:
            blocks.append(block)
            continue
        for index, chunk in enumerate(split_text(text)):
            part = dict(block, text=chunk)
            if index:
                key = '%s-part-%d' % (block['id'], index)
                while key in used:
                    key += '-split'
                used.add(key)
                part['id'] = key
            blocks.append(part)
    book['blocks'] = blocks
    if 'stats' in book:
        book['stats']['paragraphs'] = sum(b['kind'] in ('paragraph', 'list') for b in blocks)
