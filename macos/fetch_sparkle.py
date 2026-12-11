"""Fetch the pinned official Sparkle distribution, checking its SHA-256 first."""
import hashlib
from pathlib import Path
import subprocess
import sys

VERSION = '2.10.1'
SHA256 = '1a856d2a9edb8e628de88121d7be04cf0e2167f8641650b78fca00b14244cf27'


def fetch(destination):
    destination = Path(destination).resolve()
    archive = destination.parent / ('Sparkle-' + VERSION + '.tar.xz')
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not archive.exists() or hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        pending = archive.with_suffix('.download')
        subprocess.run(['curl', '-fLsS', '--retry', '2', '--max-time', '120',
            'https://github.com/sparkle-project/Sparkle/releases/download/' + VERSION + '/' + archive.name,
            '-o', str(pending)], check=True)
        if hashlib.sha256(pending.read_bytes()).hexdigest() != SHA256:
            pending.unlink()
            raise ValueError('Sparkle download failed its checksum check.')
        pending.replace(archive)
    # Re-extract the verified archive rather than trusting an old framework cache.
    destination.mkdir(parents=True, exist_ok=True)
    subprocess.run(['tar', '-xJf', str(archive), '-C', str(destination)], check=True)
    return destination

if __name__ == '__main__':
    fetch(sys.argv[1])
