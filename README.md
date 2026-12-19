

![Read Elsewhere’s blank main page](docs/home.jpg)

![Alice's Adventures in Wonderland with its original cover and opening chapter](docs/alice.jpg)

<pre>
  --------------------------------------------------------

  READ ELSEWHERE, by <a href="https://nicholasgriffo.com">Nicholas Griffo</a>

  <a href="https://github.com/ngriffo/read-elsewhere/releases/latest/download/Read.Elsewhere-macOS.zip">[ APPLE SILICON DOWNLOAD ]</a>
  <a href="https://read-elsewhere.vercel.app">[ OPEN IN BROWSER / INTEL MAC + PHONE ]</a>

  Web: prepare a link or upload a document under 4 MB.
  Links and uploaded documents are processed on Vercel.
  An existing EPUB stays on your device for sharing.

  Mac app requires Apple Silicon and macOS 11.3+.
  Intel Mac? <a href="https://read-elsewhere.vercel.app/">Use the web version on Vercel</a>.
  Version 1.5.3 was the final Intel release.

  FIRST OPEN .............................................

  01. Download and unzip. Move the app to Applications.
  02. Double-click Read Elsewhere.app.
  03. "Apple could not verify" is expected: this free app
      is not notarized. Click Done (or Cancel), not Trash.
  04. Open System Settings &gt; Privacy &amp; Security.
      Scroll to Security. Click Open Anyway for this app.
  05. Authenticate if asked, then click Open.

  Older macOS: System Preferences &gt; Security &amp; Privacy
  &gt; General &gt; Open Anyway.

  Open Anyway appears after the first blocked launch.
  After that, open this copy normally. No Terminal needed.
  <a href="https://support.apple.com/en-us/102445">[ APPLE'S INSTRUCTIONS ]</a>

  UPDATES ................................................

  Updates download automatically and install when you quit.
  Or use Read Elsewhere &gt; Check for Updates.
  Older copies need one manual download to get this feature.

  USE ....................................................

  Choose your reader once in Settings. Paste a link or drop
  a file, then review and send. Unedited EPUBs stay intact.

  Mac: Kindle or PocketBook by email, Kobo by USB, Apple
  Books, or Save EPUB. Web: share or download the EPUB.


  FILES ..................................................

  PDF, EPUB, MOBI, AZW/AZW3/AZW4, PRC, DOCX, TXT, HTML,
  Markdown, RTF, FDX, Fountain. No extra app needed.
  Other legacy formats (FB2, LIT, LRF, and more) use
  Calibre if installed in Applications.
  Protected books need an unprotected copy.
  Screenplays are reflowed; original page layout may change.

  KINDLE SETUP ...........................................

  01. Add your Kindle address. Connect Apple Mail.
  02. On <a href="https://www.amazon.com/mycd">Amazon</a>, open Preferences &gt; Personal Document
      Settings &gt; Approved Personal Document E-mail List.
      Add your Apple Mail sending address (not @kindle.com).
      Required once: Amazon blocks unapproved senders.
  03. If you already sent a book, click Send again.
  04. Check email for Amazon's "Verify your Send to Kindle
      document request". Click Verify Request if asked.
      Delivery waits for this, even with an approved sender.

  COVERS .................................................

  Choose, paste, or find an image. Or right-click an
  article image and choose "Use as cover". Custom images
  put the author at the bottom left of the cover page.
  Edit the Author field, or clear it for image only.


  "Use as cover background" puts an article image behind
  the Futura title and author at 50% opacity.

  [ ORIGINAL WEBPAGE ]              [ READ ELSEWHERE ]
</pre>

<p>
  <a href="docs/lynch-source.jpg"><img src="docs/lynch-source.jpg" width="38%" alt="The original LynchNet article with dense, full-width text"></a>
  <a href="docs/screenshot.jpg"><img src="docs/screenshot.jpg" width="38%" alt="The same article in Read Elsewhere, with a film collage behind the cover title in the sidebar"></a>
</p>

<pre>
  NOTES ..................................................

  Save your EPUB before quitting. Complex PDFs may need
  corrections. Conversion is local; web imports, cover
  searches, updates, and email need a connection. No analytics.

  SOURCE .................................................

  app/      converter + interface
  macos/    native window + build helpers
  tests/    regression checks

  Build: ./build-mac.sh
  Needs Python 3.9+ and Xcode command-line tools.
  Friends only need the download above.

  --------------------------------------------------------
  <a href="LICENSE">[ AGPL-3.0 ]</a>                                  end of file
</pre>
