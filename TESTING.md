# Verification — Read Elsewhere

Current pre-publication deterministic run: **286 passed, 3 native/integration checks deselected**.

Earlier 1.2.0 integrated run: **271 passed**, including native Vision OCR and both WebKit checks. No tests skipped. Six warnings came from bundled third-party dependencies.

These checks establish specific behavior, not universal accuracy on every website or PDF.

## Conversion and extraction

The deterministic corpus uses original prose and checks the source words or entire paragraphs exactly once, in order, including endings. It does not merely compare against saved converter output.

| Area | Verified behavior |
| --- | --- |
| PDF text | Page ranges, paragraph boundaries, repeated headers, numeric footnotes, mixed fonts, lists, retained compound hyphens, and one/two-column reading order |
| PDF layout | Full-width headings between columns, tables and illustrations retained once, rotation warnings, and exact page-image fallback |
| Articles | Main-text extraction, short articles, unrestricted structured content, restricted content rejection, and removal of surrounding navigation |
| Pagination | Explicit same-article page links preserve all paragraphs and endings; missing pages, loops, unrelated next articles, and over-limit collections are rejected |
| Books | Ordered chapter assembly and rejection of missing chapters; related recommendations do not become chapters |
| Document hosts | Description-only pages and explicit previews rejected; declared page totals compared with visible text-bearing pages |
| Source formats | Actual response type checked; an EPUB link returning a login form is not a book; a failed full-document download does not silently become an abstract |
| EPUB input | Mixed container text, inline tails, line breaks, small headings, lists, definitions, quotations, tables, images, and reading order; missing resources produce review warnings |
| Covers | Embedded cover metadata, generated title covers, image validation, upload/reset, search-result selection, stale-request protection, and exact-edition ISBN lookup |
| EPUB output | XML, ZIP packaging, metadata, manifest, spine, navigation targets, edited text, Unicode, images, and selected facsimile pages |
| Network boundaries | Private targets, DNS rebinding, redirects, compression, response limits, and document type detection |

Native Vision OCR passed the host integration test on a controlled scan. Earlier runs also demonstrated unavailable/timeout behavior, so OCR remains experimental; fallback pages are preserved as images. This is not an OCR accuracy benchmark.

The optional WebKit integration checks exercise JavaScript-rendered content and access-gate exclusion in isolated test pages. Real source testing also exercised the Scribd preview and a normal public web page.

## EPUB conformance

[EPUBCheck 5.4.0](https://github.com/w3c/epubcheck) reported **zero errors and zero warnings** for seven generated reading copies:

- Reflowed PDF sample.
- PDF with one original page preserved as an image.
- Unicode text, quotations, lists, multiple chapters, and navigation.
- Imported EPUB with mixed markup and an image, exported again.
- The complete three-lecture Steiner reading copy from the selected archive.
- A Project Gutenberg book imported from its landing page and exported again.
- A public Python.org article.

Four additional cover fixtures—generated, embedded, guide/SVG wrapper, and cover-only—also passed with zero errors or warnings.

Validation uses a portable Java runtime in the development workspace. Java and EPUBCheck are not required by the app.

## Real-source check

The supplied Steiner Scribd link exposed a partial preview, not a complete 31-page document. The importer offered public reading-copy candidates. Choosing the Rudolf Steiner Archive collection imported all **three lectures**, approximately **19,000 words**, with separate lecture headings and source attribution.

This validates that selected public edition, not identity with every page of the Scribd upload.

The Gutenberg landing-page check imported **Alice’s Adventures in Wonderland** via its advertised EPUB: **29,580 words**, its original embedded cover, and the book’s ending retained. The Python.org article check imported **255 words** without the surrounding site navigation. Both exports passed EPUBCheck.

## Cover discovery

Live Open Library title search returned eight choices for Pride and Prejudice. ISBN 9780451524935 resolved to an edition of 1984, with its edition-specific cover. An Amazon product URL returned a security-check page and correctly produced the catalog-search/upload fallback. The app does not bypass that page.

## Delivery and remaining checks

Mail and SMTP tests use mocks. They cover settings, recipient validation, credentials, attachment construction, and failures without sending a real message. Retry tests verify one handoff per operation and preserve uncertain results. Abandoned conversion jobs do not auto-send. Actual Apple Mail permission, Amazon acceptance, and arrival/readability on the Paperwhite remain to be tested with the user's account and device.

Further real-world checking should include long scanned books, poor photographs, multi-script OCR, mathematical texts, complicated footnotes, and the user's common websites. The app's review warnings and original-page option remain useful for these cases.

## Run

From this source folder with development dependencies installed:

```sh
python -m pytest tests -q
```

On macOS, the OCR test needs access to native Vision. In a restricted execution sandbox, use the deterministic subset:

```sh
python -m pytest tests -q -k 'not native_ocr and not native and not integration'
```

The two WebKit checks are opt-in and were enabled in the final integrated run:

```sh
LEAFLINE_NATIVE_WEB_TESTS=1 python -m pytest tests/test_browser_reader.py -q
```

## Recent native-app checks

Article image extraction was tested against a public magazine article: all six images were embedded, surrounding prose was retained, and the EPUB passed EPUBCheck with no errors or warnings. Automated regressions cover inline image text, PNG/JPEG/GIF/WebP, duplicate resources, unavailable images, and local EPUB assets.

Native UI checks verified clipboard cover pasting and right-click **Use as cover**. The latter uses an image already in the reading copy, preserves it in the article, and rejects references outside that book. Cover tests also verify changing or abandoning a selection does not apply stale results. Imports always stop for review before sending.
