import AppKit
import Darwin
import WebKit
import Sparkle

// A transparent native drag strip, independent of WebKit's text selection.
final class WindowDragStrip: NSView {
    override var mouseDownCanMoveWindow: Bool { true }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func hitTest(_ point: NSPoint) -> NSView? {
        let local = convert(point, from: superview)
        // Leave the standard window controls to AppKit.
        if local.x < 88 { return nil }
        return super.hitTest(point)
    }
    override func mouseDown(with event: NSEvent) {
        if event.clickCount == 2 { window?.performZoom(nil) }
        else { window?.performDrag(with: event) }
    }
    override func draw(_ dirtyRect: NSRect) {
        NSColor.gray.withAlphaComponent(0.055).setFill()
        let scale = window?.backingScaleFactor ?? 2
        NSRect(x: 0, y: bounds.minY, width: bounds.width, height: 1 / scale).fill()
    }
}

final class ReadElsewhereDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate, WKScriptMessageHandler {
    private let updaterController = SPUStandardUpdaterController(startingUpdater: false, updaterDelegate: nil, userDriverDelegate: nil)
    private var server: Process?
    private var timer: Timer?
    private var serverURL: URL?
    private var temporaryDirectory: URL?
    private var logHandle: FileHandle?
    private var quitting = false
    private var checks = 0
    private var window: NSWindow!
    private var webView: WKWebView!
    private var loading: NSTextField?
    private var downloads: [ObjectIdentifier: (WKDownload, URL, URL)] = [:]

    func applicationDidFinishLaunching(_ notification: Notification) {
        installMenu()
        createWindow()
        startServer()
        updaterController.startUpdater()
    }

    private func installMenu() {
        let main = NSMenu()
        let applicationItem = NSMenuItem()
        main.addItem(applicationItem)
        let menu = NSMenu(title: "Read Elsewhere")
        let open = NSMenuItem(title: "Open Read Elsewhere", action: #selector(openReadElsewhere), keyEquivalent: "o")
        open.target = self
        menu.addItem(open)
        let updates = NSMenuItem(title: "Check for Updates…", action: #selector(SPUStandardUpdaterController.checkForUpdates(_:)), keyEquivalent: "")
        updates.target = updaterController
        menu.addItem(updates)
        menu.addItem(NSMenuItem.separator())
        menu.addItem(NSMenuItem(title: "Quit Read Elsewhere", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q"))
        applicationItem.submenu = menu
        let editItem = NSMenuItem()
        let edit = NSMenu(title: "Edit")
        for (title, action, key) in [("Undo", "undo:", "z"), ("Cut", "cut:", "x"), ("Copy", "copy:", "c"), ("Paste", "paste:", "v"), ("Select All", "selectAll:", "a")] {
            edit.addItem(NSMenuItem(title: title, action: Selector(action), keyEquivalent: key))
        }
        editItem.submenu = edit; main.addItem(editItem)
        let windowItem = NSMenuItem()
        let windowMenu = NSMenu(title: "Window")
        windowMenu.addItem(NSMenuItem(title: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m"))
        windowMenu.addItem(NSMenuItem(title: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w"))
        windowItem.submenu = windowMenu; main.addItem(windowItem)
        NSApp.windowsMenu = windowMenu
        NSApp.mainMenu = main
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "pasteCover", message.frameInfo.isMainFrame,
              let origin = serverURL, let page = message.frameInfo.request.url,
              page.host == origin.host, page.port == origin.port, page.scheme == origin.scheme,
              let request = message.body as? [String: Any] else { return }
        var result = request
        if let image = NSImage(pasteboard: .general), let tiff = image.tiffRepresentation,
           let bitmap = NSBitmapImageRep(data: tiff),
           let png = bitmap.representation(using: .png, properties: [:]), png.count <= 15 * 1024 * 1024 {
            result["data"] = png.base64EncodedString()
        } else {
            result["error"] = "Copy an image first, then paste it here (maximum 15 MB)."
        }
        guard let data = try? JSONSerialization.data(withJSONObject: result),
              let json = String(data: data, encoding: .utf8) else { return }
        webView.evaluateJavaScript("window.dispatchEvent(new CustomEvent('native-cover-paste',{detail:" + json + "}));", completionHandler: nil)
    }

    private func createWindow() {
        let config = WKWebViewConfiguration()
        config.userContentController.addUserScript(WKUserScript(source: "window.readElsewhereNative = true;", injectionTime: .atDocumentStart, forMainFrameOnly: true))
        config.userContentController.add(self, name: "pasteCover")
        webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1100, height: 820),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView], backing: .buffered, defer: false)
        window.title = "Read Elsewhere"
        window.titleVisibility = .hidden
        window.titlebarAppearsTransparent = true
        window.titlebarSeparatorStyle = .none
        window.isMovableByWindowBackground = true
        window.minSize = NSSize(width: 580, height: 560)
        window.isReleasedWhenClosed = false
        let surface = NSView()
        webView.translatesAutoresizingMaskIntoConstraints = false
        surface.addSubview(webView)
        let dragStrip = WindowDragStrip()
        dragStrip.translatesAutoresizingMaskIntoConstraints = false
        surface.addSubview(dragStrip)
        NSLayoutConstraint.activate([
            webView.leadingAnchor.constraint(equalTo: surface.leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: surface.trailingAnchor),
            webView.topAnchor.constraint(equalTo: surface.topAnchor),
            webView.bottomAnchor.constraint(equalTo: surface.bottomAnchor),
            dragStrip.leadingAnchor.constraint(equalTo: surface.leadingAnchor),
            dragStrip.trailingAnchor.constraint(equalTo: surface.trailingAnchor),
            dragStrip.topAnchor.constraint(equalTo: surface.topAnchor),
            dragStrip.heightAnchor.constraint(equalToConstant: 32)
        ])
        window.contentView = surface
        window.setFrameAutosaveName("ReadElsewhereMainWindow")
        window.center()
        let label = NSTextField(labelWithString: "Opening Read Elsewhere…")
        label.translatesAutoresizingMaskIntoConstraints = false
        webView.addSubview(label)
        NSLayoutConstraint.activate([label.centerXAnchor.constraint(equalTo: webView.centerXAnchor), label.centerYAnchor.constraint(equalTo: webView.centerYAnchor)])
        loading = label
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func startServer() {
        guard let resources = Bundle.main.resourceURL else {
            showError("The app’s resources could not be found. Keep Read Elsewhere.app together as one bundle.")
            return
        }
        let executable = resources.appendingPathComponent("readelsewhere-server/readelsewhere-server")
        guard FileManager.default.isExecutableFile(atPath: executable.path) else {
            showError("The bundled conversion engine is missing. Restore the complete Read Elsewhere.app bundle.")
            return
        }
        do {
            let temporary = FileManager.default.temporaryDirectory.appendingPathComponent("ReadElsewhere-" + UUID().uuidString, isDirectory: true)
            try FileManager.default.createDirectory(at: temporary, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            temporaryDirectory = temporary
            let ready = temporary.appendingPathComponent("ready.txt")
            let log = temporary.appendingPathComponent("startup.log")
            FileManager.default.createFile(atPath: log.path, contents: nil, attributes: [.posixPermissions: 0o600])
            logHandle = try FileHandle(forWritingTo: log)
            let process = Process()
            process.executableURL = executable
            process.arguments = ["--port", "0", "--no-browser", "--ready-file", ready.path]
            process.standardOutput = logHandle
            process.standardError = logHandle
            process.currentDirectoryURL = temporary
            var environment = ProcessInfo.processInfo.environment
            environment.removeValue(forKey: "PYTHONHOME")
            environment.removeValue(forKey: "PYTHONPATH")
            environment["TMPDIR"] = temporary.path + "/"
            process.environment = environment
            process.terminationHandler = { [weak self] _ in
                DispatchQueue.main.async {
                    guard let self = self, !self.quitting else { return }
                    self.timer?.invalidate()
                    self.showError("The local conversion engine stopped. Reopen Read Elsewhere to try again.\n\nA diagnostic log is at:\n" + log.path)
                }
            }
            server = process
            try process.run()
            timer = Timer.scheduledTimer(withTimeInterval: 0.15, repeats: true) { [weak self] timer in
                guard let self = self else { timer.invalidate(); return }
                self.checks += 1
                if let text = try? String(contentsOf: ready, encoding: .utf8),
                   let url = URL(string: text.trimmingCharacters(in: .whitespacesAndNewlines)),
                   url.scheme == "http", url.host == "127.0.0.1", url.port != nil {
                    self.serverURL = url
                    timer.invalidate()
                    self.openReadElsewhere()
                } else if self.checks >= 400 {
                    timer.invalidate()
                    self.showError("Read Elsewhere took too long to start. Reopen the app to try again.\n\nA diagnostic log is at:\n" + log.path)
                }
            }
        } catch {
            showError("Read Elsewhere could not start its local conversion engine.\n\n" + error.localizedDescription)
        }
    }

    @objc private func openReadElsewhere() {
        if let url = serverURL, webView.url == nil { webView.load(URLRequest(url: url)) }
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        openReadElsewhere()
        return false
    }

    func applicationDockMenu(_ sender: NSApplication) -> NSMenu? {
        let menu = NSMenu()
        let open = NSMenuItem(title: "Open Read Elsewhere", action: #selector(openReadElsewhere), keyEquivalent: "")
        open.target = self
        menu.addItem(open)
        return menu
    }

    private func isLocal(_ url: URL) -> Bool {
        guard let origin = serverURL else { return false }
        return url.scheme == origin.scheme && url.host == origin.host && url.port == origin.port
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        loading?.removeFromSuperview(); loading = nil
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else { decisionHandler(.cancel); return }
        let localBlob = url.scheme == "blob" && URL(string: String(url.absoluteString.dropFirst(5))).map(isLocal) == true
        if isLocal(url) || localBlob {
            decisionHandler(navigationAction.shouldPerformDownload ? .download : .allow)
        } else {
            if navigationAction.navigationType == .linkActivated && ["https", "http", "mailto"].contains(url.scheme ?? "") {
                NSWorkspace.shared.open(url)
            }
            decisionHandler(.cancel)
        }
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = navigationAction.request.url, isLocal(url) { webView.load(navigationAction.request) }
        return nil
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        guard let url = frame.request.url, isLocal(url) else { completionHandler(nil); return }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.beginSheetModal(for: window) { response in completionHandler(response == .OK ? panel.urls : nil) }
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        decisionHandler(navigationResponse.canShowMIMEType ? .allow : .download)
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    private func exportStatus(_ status: String) {
        // Status values are internal constants, never content from a document.
        webView.evaluateJavaScript("window.dispatchEvent(new CustomEvent('native-export', {detail: '\(status)'}));", completionHandler: nil)
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = (suggestedFilename as NSString).lastPathComponent
        panel.allowedFileTypes = ["epub"]
        panel.canCreateDirectories = true
        panel.beginSheetModal(for: window) { [weak self] result in
            guard let self = self, result == .OK, let destination = panel.url, let directory = self.temporaryDirectory else {
                completionHandler(nil); self?.exportStatus("cancelled"); return
            }
            let temporary = directory.appendingPathComponent(UUID().uuidString + ".epub")
            self.downloads[ObjectIdentifier(download)] = (download, temporary, destination)
            completionHandler(temporary)
        }
    }

    func downloadDidFinish(_ download: WKDownload) {
        guard let (_, temporary, destination) = downloads.removeValue(forKey: ObjectIdentifier(download)) else { return }
        do {
            // NSSavePanel already confirms replacement of an existing destination.
            try Data(contentsOf: temporary).write(to: destination, options: .atomic)
            try? FileManager.default.removeItem(at: temporary)
            exportStatus("saved")
        } catch {
            exportStatus("failed")
            let alert = NSAlert(); alert.messageText = "Could not save EPUB"
            alert.informativeText = error.localizedDescription
            alert.beginSheetModal(for: window)
        }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        if let (_, temporary, _) = downloads.removeValue(forKey: ObjectIdentifier(download)) {
            try? FileManager.default.removeItem(at: temporary)
            exportStatus("failed")
        }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        showError("The app window stopped responding. Reopen Read Elsewhere to continue.")
    }

    private func showError(_ text: String) {
        quitting = true
        timer?.invalidate()
        let alert = NSAlert()
        alert.messageText = "Read Elsewhere could not stay open"
        alert.informativeText = text
        alert.alertStyle = .warning
        alert.addButton(withTitle: "Quit")
        NSApp.activate(ignoringOtherApps: true)
        alert.runModal()
        NSApp.terminate(nil)
    }

    func applicationWillTerminate(_ notification: Notification) {
        quitting = true
        timer?.invalidate()
        if let process = server, process.isRunning {
            process.interrupt()
            let deadline = Date().addingTimeInterval(2)
            while process.isRunning && Date() < deadline { Thread.sleep(forTimeInterval: 0.03) }
            if process.isRunning {
                process.terminate()
                let shutdownDeadline = Date().addingTimeInterval(1)
                while process.isRunning && Date() < shutdownDeadline { Thread.sleep(forTimeInterval: 0.03) }
                if process.isRunning { kill(process.processIdentifier, SIGKILL) }
                process.waitUntilExit()
            }
        }
        try? logHandle?.close()
        // Preserve diagnostic log if startup failed; remove successful session temp files.
        if serverURL != nil, let directory = temporaryDirectory {
            try? FileManager.default.removeItem(at: directory)
        }
    }
}

let application = NSApplication.shared
application.setActivationPolicy(.regular)
let delegate = ReadElsewhereDelegate()
application.delegate = delegate
application.run()
