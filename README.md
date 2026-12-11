# Read Elsewhere

Articles and PDFs → EPUB or Kindle.

**[Download for Mac](https://github.com/ngriffo/read-elsewhere/releases/latest/download/Read.Elsewhere-macOS.zip)** · Apple Silicon · macOS 11.3+

Unzip and open **Read Elsewhere.app**. Paste a link or drop a PDF, review, then save or send. No installation tools or subscriptions needed.

To send to Kindle, add your Kindle address, connect Apple Mail, and approve your sending address with Amazon once.

The app isn't Apple-notarized; macOS may ask you to approve opening it. Save your EPUB before quitting. Complex PDFs may need corrections in the preview.

<details>
<summary>Source and development</summary>

```sh
./build-mac.sh
```

Building requires Python 3.9+ and Xcode command-line tools. The finished app includes its dependencies.

`app/` — converter and interface. `macos/` — native window and build helpers. `tests/` — regression tests.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pytest
.venv/bin/python app/server.py
.venv/bin/python -m pytest tests -q -k 'not native and not integration'
```

AGPL-3.0. See [LICENSE](LICENSE).
</details>
