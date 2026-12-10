#!/bin/bash
set -euo pipefail
LEAFLINE_ROOT="$(cd -- "$(dirname -- "$0")" && pwd)"
cd "$LEAFLINE_ROOT"
# Prefer a current Python; retain macOS's Python 3.9 as a supported fallback.
LEAFLINE_PYTHON=""
for candidate in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    LEAFLINE_PYTHON="$(command -v "$candidate")"
    break
  fi
done
if [ -z "$LEAFLINE_PYTHON" ]; then
  printf '%s\n' 'Python 3.9 or newer is required for the source version. Use the standalone Read Elsewhere.app instead, or install Python from python.org.'
  read -r -p 'Press Return to close. '
  exit 1
fi
if [ ! -x "$LEAFLINE_ROOT/.venv/bin/python" ]; then
  "$LEAFLINE_PYTHON" -m venv "$LEAFLINE_ROOT/.venv"
fi
if ! "$LEAFLINE_ROOT/.venv/bin/python" -c 'import pymupdf, trafilatura, certifi, PIL' >/dev/null 2>&1; then
  printf '%s\n' 'Installing Read Elsewhere’s conversion libraries (first launch only)…'
  "$LEAFLINE_ROOT/.venv/bin/python" -m pip install -r "$LEAFLINE_ROOT/requirements.txt"
fi
printf '%s\n' 'Read Elsewhere is opening in your browser. Keep this window open while using the source version. Press Control-C to quit.'
exec "$LEAFLINE_ROOT/.venv/bin/python" "$LEAFLINE_ROOT/server.py" --port 0
