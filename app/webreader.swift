import AppKit
import Foundation
import WebKit
import Darwin

// ReadElsewhere's isolated renderer. No Safari cookies, login state, or hidden app data.
// The fixture mode is for deterministic developer tests only.
let arguments = Array(CommandLine.arguments.dropFirst())
let fixtureMode = arguments.first == "--fixture"
let source = arguments.dropFirst(fixtureMode ? 1 : 0).first ?? ""
let timeout = min(45.0, max(5.0, Double(arguments.last ?? "") ?? 32.0))

func publicURL(_ url: URL) -> Bool {
    guard let scheme = url.scheme?.lowercased(), ["http", "https"].contains(scheme),
          url.user == nil, url.password == nil, let host = url.host?.lowercased(),
          host.contains("."), host != "localhost", !host.hasSuffix(".localhost"),
          !host.hasSuffix(".local"), !host.hasSuffix(".internal"),
          url.port == nil || [80, 443].contains(url.port!) else { return false }
    var hints = addrinfo()
    hints.ai_family = AF_UNSPEC
    hints.ai_socktype = SOCK_STREAM
    var result: UnsafeMutablePointer<addrinfo>?
    guard getaddrinfo(host, nil, &hints, &result) == 0, let first = result else { return false }
    defer { freeaddrinfo(first) }
    var cursor: UnsafeMutablePointer<addrinfo>? = first
    var sawAddress = false
    while let entry = cursor {
        defer { cursor = entry.pointee.ai_next }
        if entry.pointee.ai_family == AF_INET {
            let address = entry.pointee.ai_addr.withMemoryRebound(to: sockaddr_in.self, capacity: 1) { $0.pointee.sin_addr.s_addr.bigEndian }
            let a = Int((address >> 24) & 255), b = Int((address >> 16) & 255)
            if a == 0 || a == 10 || a == 127 || a >= 224 || (a == 169 && b == 254) ||
               (a == 172 && (16...31).contains(b)) || (a == 192 && b == 168) ||
               (a == 100 && (64...127).contains(b)) || (a == 198 && (b == 18 || b == 19)) { return false }
            sawAddress = true
        } else if entry.pointee.ai_family == AF_INET6 {
            let bytes = entry.pointee.ai_addr.withMemoryRebound(to: sockaddr_in6.self, capacity: 1) {
                withUnsafeBytes(of: $0.pointee.sin6_addr) { Array($0) }
            }
            // Public global unicast only. This also excludes IPv4-mapped private addresses.
            if bytes.count != 16 || (bytes[0] & 0xe0) != 0x20 { return false }
            sawAddress = true
        }
    }
    return sawAddress
}

let snapshotScript = #"""
(() => {
  const blocked = new Set(['SCRIPT','STYLE','NOSCRIPT','TEMPLATE','IFRAME','CANVAS','SVG','NAV','ASIDE','FOOTER','FORM','BUTTON','INPUT','SELECT','TEXTAREA']);
  const styleHidden = el => {
    const s = getComputedStyle(el);
    const blur = /blur\(\s*(?!0(?:px)?\s*\))/.test(s.filter || '') || /blur\(\s*(?!0(?:px)?\s*\))/.test(s.backdropFilter || '');
    return el.hidden || el.getAttribute('aria-hidden') === 'true' || s.display === 'none' ||
      ['hidden','collapse'].includes(s.visibility) || Number(s.opacity) < .05 || s.contentVisibility === 'hidden' || blur;
  };
  const available = el => {
    for (let p = el; p && p.nodeType === 1; p = p.parentElement) if (styleHidden(p)) return false;
    return el.getClientRects().length > 0 || getComputedStyle(el).display === 'contents';
  };
  const visibleBody = document.body ? document.body.innerText : '';
  const accessWords = /(?:sign\s*in|log\s*in|subscribe|subscription|unlock|purchase|buy)\b[\s\S]{0,100}(?:continue|full\s+(?:article|document|text|access)|read\s+(?:more|on)|access\s+(?:this|the))/i;
  const dialogs = Array.from(document.querySelectorAll('[role="dialog"],dialog,[aria-modal="true"],[class*="paywall"],[class*="Paywall"],[class*="access-wall"]')).filter(available);
  const accessLimited = dialogs.some(el => accessWords.test(el.innerText || ''));
  const roots = Array.from(document.querySelectorAll('article,main,[role="main"]')).filter(available);
  roots.sort((a,b) => (b.innerText || '').length - (a.innerText || '').length);
  const root = roots[0] || document.body;
  const warnings = [];
  if (accessLimited) warnings.push('The page presents an access or sign-in gate. Content behind it was not extracted.');
  let hiddenCount = 0;
  const tags = new Set(['P','DIV','SECTION','ARTICLE','MAIN','H1','H2','H3','H4','H5','H6','BLOCKQUOTE','PRE','CODE','UL','OL','LI','TABLE','THEAD','TBODY','TR','TH','TD','BR','STRONG','B','EM','I','SUP','SUB','SPAN','A','FIGCAPTION']);
  const links = [];
  let nodes = 0, characters = 0, truncated = false;
  const copy = node => {
    if (++nodes > 50000 || characters >= 2500000) { truncated = true; return null; }
    if (node.nodeType === Node.TEXT_NODE) {
      const value = node.nodeValue || '';
      const accepted = value.slice(0, 2500000 - characters);
      characters += accepted.length;
      if (accepted.length < value.length) truncated = true;
      return document.createTextNode(accepted);
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return null;
    const el = node;
    if (blocked.has(el.tagName) || el.getAttribute('role') === 'navigation' || el.getAttribute('role') === 'dialog' ||
        el.matches('[class~="ad"],[class~="ads"],[class~="advertisement"],[aria-modal="true"]')) return null;
    if (!available(el)) { hiddenCount++; return null; }
    const result = document.createElement(tags.has(el.tagName) ? el.tagName.toLowerCase() : 'div');
    if (el.tagName === 'A') {
      try {
        const url = new URL(el.getAttribute('href') || '', location.href);
        if (['http:','https:'].includes(url.protocol) && !url.username && !url.password) {
          result.setAttribute('href',url.href);
          const text = (el.innerText || '').trim();
          if (text && links.length < 150) links.push({url:url.href,text:text.slice(0,250)});
        }
      } catch (_) {}
    }
    for (const child of el.childNodes) { const converted = copy(child); if (converted) result.appendChild(converted); }
    return result;
  };
  const clean = !accessLimited && root ? copy(root) : null;
  const host = document.createElement('article');
  if (clean) host.appendChild(clean);
  // innerText on a detached element is not dependable; semantic block boundaries preserve paragraphs.
  const blocks = host.querySelectorAll('p,li,h1,h2,h3,h4,h5,h6,blockquote,pre,tr');
  const text = blocks.length ? Array.from(blocks).filter(el => !el.parentElement.closest('p,li,blockquote,pre,tr')).map(el => el.textContent.trim()).filter(Boolean).join('\n\n') : host.textContent.trim();
  const pageNodes = Array.from(document.querySelectorAll('[data-page-number],[data-page-num],.page[data-page],.newpage[id^="page"],.text_layer')).filter(el => available(el) && (el.innerText || '').trim().length > 30);
  const pageKeys = new Set(pageNodes.map(el => {
    const page = el.closest('[data-page-number],[data-page-num],.page[data-page],.newpage[id^="page"]') || el;
    return page.getAttribute('data-page-number') || page.getAttribute('data-page-num') || page.getAttribute('data-page') || page.id || String(pageNodes.indexOf(page));
  }));
  let reported = null;
  if (location.hostname.endsWith('scribd.com') || pageNodes.length) {
    const match = visibleBody.match(/\b([1-9][0-9]{0,4})\s+pages\b/i) || visibleBody.match(/page\s+\d+\s+(?:of|\/)\s*([1-9][0-9]{0,4})\b/i);
    if (match) reported = Number(match[1]);
  }
  if (reported && pageKeys.size && pageKeys.size < reported) warnings.push('Only some document pages are present in the rendered page.');
  if (hiddenCount) warnings.push('Hidden or blurred elements were excluded from extraction.');
  if (truncated) warnings.push('The page exceeded the rendered-content limit; the result is incomplete.');
  const head = document.createElement('head');
  const title = document.createElement('title'); title.textContent = document.title; head.appendChild(title);
  for (const meta of document.querySelectorAll('meta[name="author"],meta[property="og:title"],meta[name="description"],meta[property="og:description"]')) head.appendChild(meta.cloneNode());
  return {html:'<!doctype html><html>'+head.outerHTML+'<body>'+host.outerHTML+'</body></html>',url:location.href,title:document.title,visible_text:text.slice(0,2500000),links,warnings,access_limited:accessLimited,visible_document_pages:pageKeys.size,reported_page_count:reported,truncated,method:'native-rendered-dom'};
})()
"""#

final class Reader: NSObject, WKNavigationDelegate, WKUIDelegate {
    private var web: WKWebView!
    private var window: NSWindow?
    private var started = Date()
    private var loaded: Date?
    private var timer: Timer?
    private var lastSnapshot: [String: Any]?
    private var previousSize = -1
    private var stable = 0
    private var inFlight = false
    private var finished = false
    private var navigations = 0

    func start() {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        var blockedHosts = ["localhost", "127\\.[0-9.]+", "10\\.[0-9.]+", "192\\.168\\.[0-9.]+", "169\\.254\\.[0-9.]+", "0\\.[0-9.]+", "\\[::1\\]", "\\[f[cd][0-9a-f:]*\\]"]
        blockedHosts += (16...31).map { "172\\.\($0)\\.[0-9.]+" }
        blockedHosts += ["[^/]+\\.local", "[^/]+\\.localhost", "[^/]+\\.internal"]
        let ruleObjects: [[String: Any]] = blockedHosts.map { host in
            ["trigger": ["url-filter": "^https?://" + host + "[:/]", "url-filter-is-case-sensitive": false], "action": ["type": "block"]]
        }
        guard let ruleData = try? JSONSerialization.data(withJSONObject: ruleObjects), let rules = String(data: ruleData, encoding: .utf8) else { fail("Could not initialize isolated reader rules."); return }

        WKContentRuleListStore.default().compileContentRuleList(forIdentifier: "ReadElsewherePublicWebOnly-v1", encodedContentRuleList: rules) { list, error in
            guard let list = list else { self.fail("Could not initialize the isolated web reader."); return }
            config.userContentController.add(list)
            self.launch(config)
        }
        timer = Timer.scheduledTimer(withTimeInterval: 0.6, repeats: true) { _ in self.tick() }
    }

    private func launch(_ config: WKWebViewConfiguration) {
        web = WKWebView(frame: NSRect(x:0,y:0,width:1200,height:1000), configuration: config)
        web.navigationDelegate = self
        web.uiDelegate = self
        // A backing window gives WebKit normal layout without taking keyboard focus.
        window = NSWindow(contentRect:NSRect(x:-20000,y:-20000,width:1200,height:1000),styleMask:[.borderless],backing:.buffered,defer:false)
        window?.contentView = web
        window?.orderBack(nil)
        if fixtureMode {
            do { web.loadHTMLString(try String(contentsOfFile: source, encoding:.utf8), baseURL: URL(string:"https://example.invalid/")) }
            catch { fail("Could not read the developer test fixture.") }
        } else if let url = URL(string:source), publicURL(url) {
            web.load(URLRequest(url:url, cachePolicy:.reloadIgnoringLocalCacheData, timeoutInterval:timeout))
        } else { fail("The web reader accepts public HTTP or HTTPS URLs only.") }
    }

    private func tick() {
        guard !finished else { return }
        if Date().timeIntervalSince(started) >= timeout {
            if var result = lastSnapshot, !(result["visible_text"] as? String ?? "").isEmpty {
                var warnings = result["warnings"] as? [String] ?? []
                warnings.append("The page reached the rendering time limit; check that the content is complete.")
                result["warnings"] = warnings
                result["render_timed_out"] = true
                finish(result)
            } else { fail("The webpage did not finish rendering in time. It may require sign-in or block automated reading.") }
            return
        }
        guard let web = web, loaded != nil, !inFlight else { return }
        inFlight = true
        web.evaluateJavaScript(snapshotScript) { value, error in
            self.inFlight = false
            guard !self.finished else { return }
            if let result = value as? [String:Any] {
                self.lastSnapshot = result
                let size = (result["visible_text"] as? String ?? "").count
                if size == self.previousSize { self.stable += 1 } else { self.stable = 0 }
                self.previousSize = size
                let elapsed = Date().timeIntervalSince(self.loaded ?? self.started)
                if (result["access_limited"] as? Bool == true) ||
                    (elapsed >= 4 && self.stable >= 4 && size > 200) ||
                    (elapsed >= 10 && self.stable >= 5) { self.finish(result) }
            } else if error != nil && Date().timeIntervalSince(self.started) > 10 {
                self.fail("The page could not expose readable text to the isolated web reader.")
            }
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) { loaded = Date() }
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        if (error as NSError).code != NSURLErrorCancelled { fail("The webpage could not be loaded by the isolated web reader.") }
    }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { fail("The isolated web reader stopped before the page was ready.") }
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        if fixtureMode && ["about","https"].contains(url.scheme ?? "") { decisionHandler(.allow); return }
        if action.targetFrame == nil { decisionHandler(.cancel); return }
        if action.targetFrame?.isMainFrame == true {
            navigations += 1
            guard navigations <= 12 && publicURL(url) else { decisionHandler(.cancel); fail("The webpage redirected to an unsupported or non-public address."); return }
        } else if !["http","https"].contains(url.scheme ?? "") { decisionHandler(.cancel); return }
        decisionHandler(.allow)
    }
    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse, decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        if response.isForMainFrame && !(response.response.mimeType ?? "text/html").contains("html") {
            decisionHandler(.cancel); fail("The link resolves to a downloadable document rather than a webpage."); return
        }
        decisionHandler(.allow)
    }
    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) { completionHandler() }
    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) { completionHandler(false) }
    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (String?) -> Void) { completionHandler(nil) }
    private func fail(_ message:String) { finish(["error":message]) }
    private func finish(_ result:[String:Any]) {
        guard !finished else { return }
        finished = true
        timer?.invalidate()
        web?.stopLoading()
        if let data = try? JSONSerialization.data(withJSONObject:result, options:[.sortedKeys]) { FileHandle.standardOutput.write(data) }
        exit(result["error"] == nil ? 0 : 1)
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let reader = Reader()
reader.start()
app.run()
