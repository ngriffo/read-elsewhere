"""Run KindleUnpack in a bounded worker, separate from the app server."""
from pathlib import Path
import sys


def unpack(source, destination):
    import resource
    resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
    resource.setrlimit(resource.RLIMIT_FSIZE, (200 * 1024 * 1024,) * 2)
    from mobi.kindleunpack import unpackBook
    try:
        unpackBook(str(source), str(destination), epubver='A')
    except Exception as exc:
        message = str(exc)
        if any(word in message.lower() for word in ('encrypted', 'encryption', 'drm')):
            print('This ebook is protected or encrypted. Import an unprotected copy.', file=sys.stderr)
        else:
            print('This Kindle file could not be read. Try downloading a fresh MOBI, AZW3, or EPUB copy.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(unpack(Path(sys.argv[1]), Path(sys.argv[2])))
