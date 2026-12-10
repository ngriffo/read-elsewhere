# Read Elsewhere

A personal Mac app for converting PDFs, articles, and books to EPUB.

## Open

Build the Mac app using [BUILDING.md](BUILDING.md), then open **Read Elsewhere.app**. If you have a shared **Read Elsewhere-macOS.zip**, unzip it first. The app includes Python, its conversion libraries, native OCR, and a WebKit reader. It works independently of Codex and ChatGPT. The supplied build is for Apple Silicon Macs and is locally signed, not Apple-notarized.

The interface opens in its own native Mac window. Click the Dock icon to reopen the window; choose **Read Elsewhere → Quit Read Elsewhere** to stop the app. Closing the window leaves the app running. PDF and cover selection use native file pickers; EPUB exports use a Save dialog. External links, such as Amazon setup, open in your browser. Requires macOS 11.3 or later.

## Convert

Paste a URL, choose a PDF, or paste text. URL import recognizes articles, direct PDF/EPUB downloads, published reading formats, and small chapter collections. It can render public JavaScript pages when needed.

When a page offers only a description, login screen, or incomplete preview, the app looks for public reading copies by title and lets you choose one. A matched edition can differ from the original. It does not use your browser cookies or bypass restricted access.

Review the result and export **EPUB**. PDF pages appear beside the extracted text. You can edit text or preserve an individual page as an image. Image pages retain their layout but do not reflow.

PDF options include column layout, repeated-header removal, dehyphenation, illustrations, page ranges, and OCR. Native OCR is experimental: it has both succeeded and failed in host testing. An OCR failure preserves the scan as an image and stops further OCR attempts for that import. Turn OCR off for immediate image fallback.

Keep the app open while converting. Preview edits last for the current app session; export before refreshing or quitting. Original files are never modified.

## Covers

Embedded EPUB covers and likely PDF cover pages are preserved. Otherwise the app generates a title-and-author cover using Futura when available, with a bundled-library fallback. Use **Choose cover** for a local image, **Find cover** for title/author/ISBN search or a public book-page URL, **Paste cover** for a copied image, and **Reset** to restore the default. Right-click an image in the reading preview and choose **Use as cover** to select it directly. Clicking the cover enlarges it.

Catalog search uses Open Library. ISBN lookup uses that specific edition when a cover is available. Amazon and publisher links work when the public page exposes cover metadata; blocked pages fall back to title/ISBN search or an upload. The exported EPUB embeds the selected image as its cover. Kindle's final thumbnail behavior still needs a device test.

## Kindle delivery

Delivery is implemented but still needs a real account/device test. Open **Set up Kindle**, enter your **@kindle.com** address, then choose **Connect Apple Mail**. Allow the macOS Mail permission and select a sending address. Add the displayed sender to Amazon’s approved personal-document senders, then choose **Save & send test**. Settings are saved on that Mac; they are not included in the shared app. The app reads account addresses only when Connect Apple Mail is clicked, and does not read messages. A test is handed to Mail; verify its arrival on your Kindle.

Every import stops at the preview. Review the text and cover, then click **Send to Kindle**. Preparing a source never sends it, even if an older installation had automatic sending enabled. SMTP settings remain available under **Advanced**; SMTP passwords use Keychain where available.

An accepted email is not confirmation of arrival on the device. Alternatively, export the EPUB and use [Amazon Send to Kindle](https://www.amazon.com/sendtokindle). The EPUB is intended for Send to Kindle, not direct USB transfer to a Paperwhite.

## Limits

PDF layout recovery uses heuristics. Complex pages may need image preservation. Inline emphasis and linked footnotes are not reconstructed. Article images are downloaded and embedded, with warnings for unavailable or unsupported images. Interactive content is omitted; web tables become text rows. EPUB resources that cannot be preserved produce review warnings.

Imports are bounded at 100 MB, 1,500 PDF pages, 15 MB of HTML, and 40 collection chapters, and 10 article pages. Recognized collections fail explicitly when a chapter is missing. These bounds and checks do not guarantee complete extraction from every site or publisher layout.

## Local data

Conversion runs on your Mac. URL imports contact the source, linked reading pages, and article image hosts. When extraction is incomplete, title-based discovery contacts public search services. Choosing Find cover contacts Open Library or the public book-page URL you enter, then downloads candidate cover images. Email delivery contacts Mail or your configured SMTP server. No AI service or analytics is used.

Settings remain in `~/Library/Application Support/Leafline/` for compatibility with earlier builds. `kindle.json` stores delivery preferences; `settings.json` stores optional SMTP settings. The Keychain service is `com.leafline.smtp`. Temporary books are removed on normal app exit.

## Development

See `BUILDING.md` for rebuilding. From this source folder:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt pytest
.venv/bin/python server.py
.venv/bin/python -m pytest tests -q -k 'not native_ocr and not native and not integration'
```

See `TESTING.md` for verified coverage and outstanding checks. Automated mail tests use mocks and do not send messages or store real credentials.

Source is provided under AGPLv3; see `LICENSE`. The application bundle includes source and dependency notices. PyMuPDF/MuPDF is available under AGPLv3 or a separate commercial license.
