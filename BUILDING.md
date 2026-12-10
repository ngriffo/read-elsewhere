# Building Read Elsewhere for Mac

The supplied **Read Elsewhere.app** contains its Python runtime, PDF/article libraries, local web interface, native macOS OCR helper, and an isolated WebKit reader for pages that load their text with JavaScript. It does not need a separate Python or browser installation, Terminal, or ChatGPT. Local PDF conversion works offline; web import and Kindle email delivery need internet access.

To rebuild from this source folder on a Mac, install Python 3.9 or newer and Apple's Xcode command-line tools, then run:

```sh
./build-mac.sh
```

The script installs dependencies into `.venv`, builds for the Mac's native architecture, and writes `Read Elsewhere.app` and `Read Elsewhere-macOS.zip` beside the source folder. It uses ad-hoc code signing, not a Developer ID certificate or Apple notarization. A copied/downloaded app may require **right-click → Open** on its first launch. The provided build targets Apple Silicon; an Intel Mac needs a build made with Intel Python on an Intel Mac.

The native launcher opens its own Mac window and remains in the Dock. Click its Dock icon to reopen the window, or choose **Quit Read Elsewhere** to stop its local server. Closing the window alone leaves the app running. Startup diagnostics are written to a temporary `Leafline-…/startup.log` file; startup errors show its exact location.

The native reader uses an ephemeral browser session. It does not import Safari cookies or bypass sign-in, subscription, or blurred-content restrictions. Its page-completeness information is passed back to the importer before an extraction is accepted.

For Apple Mail delivery, add your sending account to Mail and enter your Kindle address in Read Elsewhere. macOS may request permission for Read Elsewhere to control Mail on first use. The app's permission description is included in `Info.plist`; building the app does not request this permission or send a message. Outgoing SMTP settings remain available as an alternative.

To run the source version, double-click **Start Read Elsewhere.command**. Its first launch downloads Python dependencies; later launches use the local environment. Keep that Terminal window open while using the source version, and press Control-C to stop it.

The icon is a black **RE.** monogram on a white rounded tile, rendered in Times New Roman (Times fallback), matching the reading interface. The existing bundle identifier, internal executable names, and `Leafline` settings location are retained so saved preferences continue to work.

For automated builds, `LEAFLINE_BUILD_PYTHON`, `LEAFLINE_BUILD_DIR`, and `LEAFLINE_APP_OUTPUT` override the interpreter, intermediate directory, and final app path.

The app uses PyMuPDF (AGPL/commercial dual license), trafilatura (Apache-2.0), and other bundled dependencies. Review their licenses before redistributing a modified build. Source for this app is provided in this folder.
