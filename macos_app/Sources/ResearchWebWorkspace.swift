import SwiftUI
import AppKit
import WebKit

// MARK: - 科研驾驶舱 WKWebView 多标签工作区（原生 JS 桥接 + 外部工具槽 + 明暗主题同步）

final class WeakScriptMessageHandler: NSObject, WKScriptMessageHandler {
    weak var delegate: WKScriptMessageHandler?
    init(_ delegate: WKScriptMessageHandler) {
        self.delegate = delegate
    }
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        delegate?.userContentController(userContentController, didReceive: message)
    }
}

@MainActor
final class ResearchWebViewController: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
    static let shared = ResearchWebViewController()

    private var webViews: [UUID: WKWebView] = [:]
    private var loadedURLs: [UUID: String] = [:]
    private var lastReloadNonces: [UUID: Int] = [:]
    private var appliedThemes: [UUID: String] = [:]
    private var appliedLanguages: [UUID: String] = [:]
    private var webContentTerminations: [UUID: [Date]] = [:]
    private var failedTabs: Set<UUID> = []
    weak var viewModel: StudioViewModel?
    var currentTheme: String = "dark"
    var currentLanguage: String = LanguageManager.shared.lang.rawValue

    func webView(for tab: ResearchBrowserTab, viewModel: StudioViewModel, isDark: Bool) -> WKWebView {
        self.viewModel = viewModel
        let theme = isDark ? "dark" : "light"
        let lang = LanguageManager.shared.lang.rawValue
        self.currentTheme = theme
        self.currentLanguage = lang

        if let existing = webViews[tab.id] {
            if loadedURLs[tab.id] != tab.urlString, let url = URL(string: tab.urlString) {
                loadedURLs[tab.id] = tab.urlString
                appliedThemes.removeValue(forKey: tab.id)
                appliedLanguages.removeValue(forKey: tab.id)
                existing.load(URLRequest(url: url))
            } else if lastReloadNonces[tab.id] != tab.reloadNonce {
                lastReloadNonces[tab.id] = tab.reloadNonce
                appliedThemes.removeValue(forKey: tab.id)
                appliedLanguages.removeValue(forKey: tab.id)
                reloadTab(tab.id, urlString: tab.urlString)
            } else {
                var jsParts: [String] = []
                if appliedThemes[tab.id] != theme {
                    jsParts.append("window.setEpochDeskTheme?.('\(theme)');")
                    appliedThemes[tab.id] = theme
                }
                if appliedLanguages[tab.id] != lang {
                    jsParts.append("window.setEpochDeskLang?.('\(lang)');")
                    appliedLanguages[tab.id] = lang
                }
                if !jsParts.isEmpty {
                    existing.evaluateJavaScript(jsParts.joined(separator: " "), completionHandler: nil)
                }
            }
            return existing
        }

        let config = WKWebViewConfiguration()
        let contentController = WKUserContentController()
        contentController.add(WeakScriptMessageHandler(self), name: "epochdeskNative")
        config.userContentController = contentController
        config.preferences.javaScriptCanOpenWindowsAutomatically = true
        config.defaultWebpagePreferences.allowsContentJavaScript = true

        let wv = WKWebView(frame: .zero, configuration: config)
        wv.navigationDelegate = self
        wv.uiDelegate = self
        wv.allowsBackForwardNavigationGestures = true
        wv.setValue(false, forKey: "drawsBackground")

        webViews[tab.id] = wv
        loadedURLs[tab.id] = tab.urlString
        lastReloadNonces[tab.id] = tab.reloadNonce

        if let url = URL(string: tab.urlString) {
            wv.load(URLRequest(url: url))
        }
        return wv
    }

    func pruneClosedTabs(keeping ids: Set<UUID>) {
        for key in Array(webViews.keys) where !ids.contains(key) {
            if let wv = webViews.removeValue(forKey: key) {
                wv.configuration.userContentController.removeScriptMessageHandler(forName: "epochdeskNative")
                wv.stopLoading()
            }
            loadedURLs.removeValue(forKey: key)
            lastReloadNonces.removeValue(forKey: key)
            appliedThemes.removeValue(forKey: key)
            appliedLanguages.removeValue(forKey: key)
            webContentTerminations.removeValue(forKey: key)
            failedTabs.remove(key)
        }
    }

    func applyThemeToAllWebViews(isDark: Bool) {
        let theme = isDark ? "dark" : "light"
        currentTheme = theme
        let js = "window.setEpochDeskTheme?.('\(theme)');"
        for (id, wv) in webViews where appliedThemes[id] != theme {
            appliedThemes[id] = theme
            wv.evaluateJavaScript(js, completionHandler: nil)
        }
    }

    func applyLanguageToAllWebViews(lang: AppLanguage) {
        currentLanguage = lang.rawValue
        let js = "window.setEpochDeskLang?.('\(currentLanguage)');"
        for (id, wv) in webViews where appliedLanguages[id] != currentLanguage {
            appliedLanguages[id] = currentLanguage
            wv.evaluateJavaScript(js, completionHandler: nil)
        }
    }

    func needsRecovery(for tabId: UUID) -> Bool {
        guard let wv = webViews[tabId] else { return false }
        if failedTabs.contains(tabId) {
            return true
        }
        guard let url = wv.url else { return true }
        return url.scheme?.lowercased() == "about"
    }

    private func resolveTargetURL(for webView: WKWebView, error: NSError? = nil) -> String? {
        if let failingStr = error?.userInfo[NSURLErrorFailingURLStringErrorKey] as? String,
           !failingStr.isEmpty {
            return failingStr
        }
        if let failingURL = error?.userInfo[NSURLErrorFailingURLErrorKey] as? URL,
           !failingURL.absoluteString.isEmpty {
            return failingURL.absoluteString
        }
        let tabID = webViews.first(where: { $0.value === webView })?.key
        if let loaded = tabID.flatMap({ loadedURLs[$0] }), !loaded.isEmpty {
            return loaded
        }
        if let currentURL = webView.url,
           currentURL.scheme?.lowercased() != "about",
           !currentURL.absoluteString.isEmpty {
            return currentURL.absoluteString
        }
        return nil
    }

    func reloadTab(_ id: UUID, urlString: String) {
        guard let wv = webViews[id] else { return }
        let targetURL = (!urlString.isEmpty ? urlString : nil) ?? resolveTargetURL(for: wv)
        if let targetURL, let url = URL(string: targetURL),
           wv.url == nil || wv.url?.scheme?.lowercased() == "about" {
            wv.load(URLRequest(url: url))
        } else {
            wv.reload()
        }
    }

    // MARK: - WKNavigationDelegate

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        currentLanguage = LanguageManager.shared.lang.rawValue
        let js = "window.setEpochDeskTheme?.('\(currentTheme)'); window.setEpochDeskLang?.('\(currentLanguage)');"
        if let id = webViews.first(where: { $0.value === webView })?.key {
            if let scheme = webView.url?.scheme?.lowercased(), scheme != "about" {
                failedTabs.remove(id)
            }
            appliedThemes[id] = currentTheme
            appliedLanguages[id] = currentLanguage
        }
        webView.evaluateJavaScript(js, completionHandler: nil)
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        let nsErr = error as NSError
        // 忽略取消导航错误 (-999)
        guard nsErr.code != NSURLErrorCancelled else { return }
        let portStr = "\(viewModel?.researchServerPort ?? StudioViewModel.defaultResearchServerPort)"
        let tabID = webViews.first(where: { $0.value === webView })?.key
        guard let failedURL = resolveTargetURL(for: webView, error: nsErr) else { return }
        if failedURL.contains("127.0.0.1:\(portStr)") || failedURL.contains("localhost:\(portStr)") {
            if let tabID { failedTabs.insert(tabID) }
            let html = Self.researchConnectingHTML(
                isDark: currentTheme == "dark",
                targetURL: failedURL,
                errorText: error.localizedDescription,
                autoReload: true
            )
            webView.loadHTMLString(html, baseURL: nil)
        }
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        let nsErr = error as NSError
        guard nsErr.code != NSURLErrorCancelled else { return }
        let portStr = "\(viewModel?.researchServerPort ?? StudioViewModel.defaultResearchServerPort)"
        let tabID = webViews.first(where: { $0.value === webView })?.key
        guard let failedURL = resolveTargetURL(for: webView, error: nsErr) else { return }
        if failedURL.contains("127.0.0.1:\(portStr)") || failedURL.contains("localhost:\(portStr)") {
            if let tabID { failedTabs.insert(tabID) }
            viewModel?.appendLocalLog(
                source: .research,
                level: .warning,
                message: L(
                    "科研驾驶舱页面加载失败，已展示恢复重连页：\(error.localizedDescription)",
                    "Research Cockpit navigation failed; showing recovery page: \(error.localizedDescription)"
                )
            )
            let html = Self.researchConnectingHTML(
                isDark: currentTheme == "dark",
                targetURL: failedURL,
                errorText: error.localizedDescription,
                autoReload: true
            )
            webView.loadHTMLString(html, baseURL: nil)
        }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        guard let id = webViews.first(where: { $0.value === webView })?.key else {
            webView.reload()
            return
        }
        let portStr = "\(viewModel?.researchServerPort ?? StudioViewModel.defaultResearchServerPort)"
        let targetURL = resolveTargetURL(for: webView)
            ?? "http://127.0.0.1:\(portStr)"
        let isCockpitPort = targetURL.contains("127.0.0.1:\(portStr)") || targetURL.contains("localhost:\(portStr)")
        appliedThemes.removeValue(forKey: id)
        appliedLanguages.removeValue(forKey: id)

        let now = Date()
        var recent = (webContentTerminations[id] ?? []).filter { now.timeIntervalSince($0) < 30.0 }
        recent.append(now)
        webContentTerminations[id] = recent

        if recent.count < 3 {
            viewModel?.appendLocalLog(
                source: .research,
                level: .warning,
                message: L(
                    "科研工作区渲染进程异常终止（30 秒内第 \(recent.count) 次），正在自动重新加载页面...",
                    "Research WebView content process terminated (#\(recent.count) in 30s); auto-reloading page..."
                )
            )
            if let url = URL(string: targetURL) {
                webView.load(URLRequest(url: url))
            } else {
                webView.reload()
            }
        } else {
            failedTabs.insert(id)
            let errText = L(
                "网页渲染进程在 30 秒内连续异常重启 \(recent.count) 次，已暂停自动刷新以防死循环；请点击下方按钮手动重连。",
                "Web content process crashed \(recent.count) times within 30s; paused auto-reload to avoid a loop. Click below to reconnect manually."
            )
            viewModel?.appendLocalLog(source: .research, level: .error, message: errText)
            let pausedHeading = isCockpitPort
                ? L("科研驾驶舱页面已暂停自动恢复", "Research Cockpit Recovery Paused")
                : L("页面已暂停自动恢复", "Page Recovery Paused")
            let html = Self.researchConnectingHTML(
                isDark: currentTheme == "dark",
                targetURL: targetURL,
                errorText: errText,
                heading: pausedHeading,
                isLocalCockpit: isCockpitPort,
                autoReload: false
            )
            webView.loadHTMLString(html, baseURL: nil)
        }
    }

    // MARK: - WKUIDelegate (拦截 window.open 在科研多标签中打开)

    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        if let url = navigationAction.request.url?.absoluteString, !url.isEmpty {
            let title = navigationAction.request.url?.host ?? "External Tool"
            viewModel?.openResearchTab(title: title, url: url)
        }
        return nil
    }

    // WKWebView ignores <input type="file"> unless the UI delegate shows the open panel itself;
    // allowsDirectories covers the importer's TensorBoard logdir picker (webkitdirectory).
    func webView(
        _ webView: WKWebView,
        runOpenPanelWith parameters: WKOpenPanelParameters,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping ([URL]?) -> Void
    ) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = !parameters.allowsDirectories
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        let response = panel.runModal()
        completionHandler(response == .OK ? panel.urls : nil)
    }

    // MARK: - WKScriptMessageHandler ("epochdeskNative")

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "epochdeskNative" else { return }
        var bodyDict: [String: Any]?
        if let dict = message.body as? [String: Any] {
            bodyDict = dict
        } else if let str = message.body as? String,
                  let data = str.data(using: .utf8),
                  let parsed = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            bodyDict = parsed
        }
        guard let dict = bodyDict,
              let action = (dict["action"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines),
              !action.isEmpty else {
            return
        }
        let payload = (dict["payload"] as? [String: Any]) ?? [:]
        handleNativeAction(action, payload: payload)
    }

    private func handleNativeAction(_ action: String, payload: [String: Any]) {
        guard let vm = viewModel else { return }
        switch action {
        case "open_tab":
            let url = (payload["url"] as? String) ?? ""
            let title = (payload["title"] as? String) ?? ""
            guard !url.isEmpty else { return }
            vm.openResearchTab(title: title.isEmpty ? url : title, url: url)

        case "reveal_in_finder":
            guard let rawPath = payload["path"] as? String, !rawPath.isEmpty else { return }
            let expanded = (rawPath as NSString).expandingTildeInPath
            let url = URL(fileURLWithPath: expanded)
            var isDir: ObjCBool = false
            if FileManager.default.fileExists(atPath: expanded, isDirectory: &isDir) {
                if isDir.boolValue {
                    NSWorkspace.shared.open(url)
                } else {
                    NSWorkspace.shared.activateFileViewerSelecting([url])
                }
            } else {
                let parent = url.deletingLastPathComponent()
                NSWorkspace.shared.open(parent)
            }

        case "copy_text":
            let text = (payload["text"] as? String) ?? ""
            guard !text.isEmpty else { return }
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
            vm.showResearchToast(L("已复制到剪贴板", "Copied to clipboard"))

        case "open_terminal_ssh":
            let host = ((payload["host"] as? String) ?? vm.selectedSSHHostAlias).trimmingCharacters(in: .whitespacesAndNewlines)
            let extraCmd = (payload["command"] as? String) ?? ""
            Task { @MainActor in
                await vm.openTerminal(.ssh, sshHost: host, remoteCommand: extraCmd)
            }

        case "send_to_terminal":
            Self.sendToTerminal(payload: payload, vm: vm)

        case "notify":
            let title = (payload["title"] as? String) ?? "EpochDesk"
            let body = (payload["body"] as? String) ?? ""
            Self.postMacOSNotification(title: title, body: body)
            vm.showResearchToast("\(title)\(body.isEmpty ? "" : ": \(body)")")

        case "wake_gpu":
            Task { @MainActor in
                await vm.wakeColabHeadless()
            }

        case "stop_gpu":
            Task { @MainActor in
                await vm.disconnectRemoteColab()
            }

        default:
            break
        }
    }

    private static func sendToTerminal(payload: [String: Any], vm: StudioViewModel) {
        let text = (payload["text"] as? String) ?? ""
        guard !text.isEmpty else { return }
        if TerminalCenter.shared.paste(text) {
            vm.showResearchToast(L("已粘贴到终端，确认无误后按回车执行", "Pasted into the terminal — check it, then press Return to run"))
        } else {
            vm.showResearchToast(L("还没有打开的终端：先在右侧「终端」里新建一个会话", "No terminal is open — start a session under Terminal in the right panel"))
        }
    }

    private static func sanitizeNotificationText(_ text: String, maxLength: Int) -> String {
        var cleaned = ""
        cleaned.reserveCapacity(min(text.count, maxLength))
        for scalar in text.unicodeScalars {
            if scalar == "\r" || scalar == "\n" || scalar == "\t"
                || CharacterSet.controlCharacters.contains(scalar)
                || scalar == "\u{2028}" || scalar == "\u{2029}" {
                cleaned.append(" ")
            } else {
                cleaned.unicodeScalars.append(scalar)
            }
        }
        let trimmed = cleaned.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.count > maxLength else { return trimmed }
        return String(trimmed.prefix(max(1, maxLength - 1))) + "…"
    }

    static func postMacOSNotification(title: String, body: String) {
        let cleanTitle = sanitizeNotificationText(title, maxLength: 200)
        let cleanBody = sanitizeNotificationText(body, maxLength: 400)
        DispatchQueue.global(qos: .utility).async {
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
            proc.arguments = [
                "-e", "on run argv",
                "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
                "-e", "end run",
                "--",
                cleanTitle,
                cleanBody,
            ]
            proc.standardOutput = FileHandle.nullDevice
            proc.standardError = FileHandle.nullDevice
            try? proc.run()
        }
    }

    private static func escapeHTML(_ text: String) -> String {
        text
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
            .replacingOccurrences(of: "'", with: "&#39;")
    }

    private static func encodeJSStringLiteral(_ text: String) -> String {
        let encoded: String
        if let data = try? JSONSerialization.data(withJSONObject: text, options: [.fragmentsAllowed]),
           let json = String(data: data, encoding: .utf8) {
            encoded = json
        } else {
            let fallback = text
                .replacingOccurrences(of: "\\", with: "\\\\")
                .replacingOccurrences(of: "\"", with: "\\\"")
                .replacingOccurrences(of: "\n", with: "\\n")
                .replacingOccurrences(of: "\r", with: "\\r")
            encoded = "\"\(fallback)\""
        }
        return encoded
            .replacingOccurrences(of: "<", with: "\\u003c")
            .replacingOccurrences(of: ">", with: "\\u003e")
            .replacingOccurrences(of: "&", with: "\\u0026")
            .replacingOccurrences(of: "\u{2028}", with: "\\u2028")
            .replacingOccurrences(of: "\u{2029}", with: "\\u2029")
    }

    private static func researchConnectingHTML(
        isDark: Bool,
        targetURL: String,
        errorText: String,
        heading: String = L("正在连接本地科研驾驶舱服务", "Connecting to Research Cockpit"),
        isLocalCockpit: Bool = true,
        autoReload: Bool = true
    ) -> String {
        let bg = isDark ? "#0d1117" : "#f5f7fb"
        let card = isDark ? "#161b22" : "#ffffff"
        let fg = isDark ? "#e6edf3" : "#1f2328"
        let sub = isDark ? "#8b949e" : "#57606a"
        let border = isDark ? "#30363d" : "#d0d7de"
        let safeURL = escapeHTML(targetURL)
        let jsTargetURL = encodeJSStringLiteral(targetURL)
        let safeHeading = escapeHTML(heading)
        let safeError = escapeHTML(errorText)
        let subtitle: String
        if autoReload {
            subtitle = L("如果 <code>research_server.py</code> 正在首次启动中，页面将在 2 秒后自动重连。",
                         "If <code>research_server.py</code> is starting up, this page will reconnect automatically in 2 seconds.")
        } else if isLocalCockpit {
            subtitle = escapeHTML(L("请检查本地服务状态后，点击下方按钮手动重新加载。",
                                    "Check local server status and click the button below to reload manually."))
        } else {
            subtitle = escapeHTML(L("点击下方按钮手动重新加载该页面。",
                                    "Click the button below to reload this page manually."))
        }
        let retryLabel = escapeHTML(L("立即重试连接", "Retry Connection Now"))
        let autoTimerJS = autoReload ? "setTimeout(() => { window.location.replace(targetURL); }, 2200);" : ""
        return """
        <!doctype html>
        <html>
        <head>
        <meta charset="utf-8" />
        <style>
          body { margin:0; font-family:-apple-system,BlinkMacSystemFont,'SF Pro Display',sans-serif; background:\(bg); color:\(fg); display:flex; align-items:center; justify-content:center; min-height:100vh; }
          .box { width:min(520px,88vw); background:\(card); border:1px solid \(border); border-radius:14px; padding:26px; text-align:center; }
          h2 { margin:0 0 8px; font-size:18px; }
          p { margin:6px 0; font-size:13px; color:\(sub); line-height:1.55; }
          code { font-family:ui-monospace,SFMono-Regular,monospace; font-size:12px; }
          button { margin-top:14px; background:#2563eb; color:#fff; border:none; border-radius:8px; padding:8px 16px; font-size:13px; font-weight:600; cursor:pointer; }
        </style>
        </head>
        <body>
          <div class="box">
            <h2>\(safeHeading)</h2>
            <p>\(escapeHTML(L("目标地址：", "Target URL: ")))<code>\(safeURL)</code></p>
            <p>\(subtitle)</p>
            <p style="font-size:11.5px;opacity:0.75;">\(safeError)</p>
            <button id="retry-btn">\(retryLabel)</button>
          </div>
          <script>
            const targetURL = \(jsTargetURL);
            document.getElementById('retry-btn')?.addEventListener('click', () => {
              window.location.replace(targetURL);
            });
            \(autoTimerJS)
          </script>
        </body>
        </html>
        """
    }
}

struct ResearchWebViewRepresentable: NSViewRepresentable {
    let tab: ResearchBrowserTab
    let vm: StudioViewModel
    let isDark: Bool

    func makeNSView(context: Context) -> NSView {
        let container = NSView(frame: .zero)
        container.setAccessibilityElement(true)
        container.setAccessibilityRole(.group)
        container.setAccessibilityIdentifier("research.webViewContainer")
        container.setAccessibilityLabel(L("科研驾驶舱网页视图", "Research Cockpit web view"))
        attachWebView(to: container)
        return container
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        attachWebView(to: nsView)
    }

    private func attachWebView(to container: NSView) {
        let wv = ResearchWebViewController.shared.webView(for: tab, viewModel: vm, isDark: isDark)
        if wv.superview !== container {
            container.subviews.forEach { $0.removeFromSuperview() }
            wv.setAccessibilityIdentifier("research.webView")
            wv.translatesAutoresizingMaskIntoConstraints = false
            container.addSubview(wv)
            NSLayoutConstraint.activate([
                wv.leadingAnchor.constraint(equalTo: container.leadingAnchor),
                wv.trailingAnchor.constraint(equalTo: container.trailingAnchor),
                wv.topAnchor.constraint(equalTo: container.topAnchor),
                wv.bottomAnchor.constraint(equalTo: container.bottomAnchor)
            ])
        }
    }
}

struct ResearchWebWorkspaceView: View {
    @ObservedObject var vm: StudioViewModel
    let palette: StudioPalette
    @Environment(\.colorScheme) private var colorScheme
    @ObservedObject private var terminals = TerminalCenter.shared
    @ObservedObject private var i18n = LanguageManager.shared

    @State private var showCustomURLBar: Bool = false
    @State private var customTabTitle: String = ""
    @State private var customTabURL: String = "http://127.0.0.1:6006"

    private var activeTab: ResearchBrowserTab {
        vm.researchTabs.first(where: { $0.id == vm.activeResearchTabId }) ?? vm.researchTabs[0]
    }

    var body: some View {
        VStack(spacing: 0) {
            // 顶部多标签页工具栏
            HStack(spacing: 6) {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 4) {
                        ForEach(vm.researchTabs) { tab in
                            let isSelected = tab.id == activeTab.id
                            let tabKey = Self.accessibilityKey(for: tab)
                            HStack(spacing: 5) {
                                Button {
                                    vm.activeResearchTabId = tab.id
                                } label: {
                                    HStack(spacing: 5) {
                                        Image(systemName: Self.tabSymbol(for: tab))
                                            .font(.system(size: 10.5, weight: .semibold))
                                            .foregroundStyle(isSelected ? Color.accentColor : Color.secondary)
                                        if let termSession = terminals.session(id: tab.terminalSessionID) {
                                            ResearchTerminalTabTitle(session: termSession, isSelected: isSelected)
                                        } else {
                                            Text(tab.title)
                                                .font(.system(size: 11.5, weight: isSelected ? .semibold : .medium))
                                                .lineLimit(1)
                                        }
                                    }
                                }
                                .buttonStyle(.plain)
                                .accessibilityIdentifier("research.tab.\(tabKey)")
                                .accessibilityLabel(L("标签页：\(tab.title)", "Tab: \(tab.title)"))
                                .accessibilityAddTraits(isSelected ? .isSelected : [])
                                if !tab.isPinned {
                                    Button {
                                        vm.closeResearchTab(tab.id)
                                    } label: {
                                        Image(systemName: "xmark")
                                            .font(.system(size: 8.5, weight: .bold))
                                            .foregroundStyle(.secondary)
                                    }
                                    .buttonStyle(.plain)
                                    .accessibilityIdentifier("research.tabClose.\(tabKey)")
                                    .accessibilityLabel(L("关闭标签页 \(tab.title)", "Close tab \(tab.title)"))
                                }
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 5)
                            .background(
                                RoundedRectangle(cornerRadius: 7)
                                    .fill(isSelected ? palette.workspaceCardFill : Color.clear)
                            )
                            .overlay(
                                RoundedRectangle(cornerRadius: 7)
                                    .strokeBorder(isSelected ? palette.cardBorder : Color.clear, lineWidth: 0.8)
                            )
                            .contentShape(Rectangle())
                            .onTapGesture {
                                vm.activeResearchTabId = tab.id
                            }
                        }
                    }
                    .padding(.vertical, 3)
                }
                .accessibilityElement(children: .contain)
                .accessibilityIdentifier("research.tabBar")
                .accessibilityLabel(L("科研驾驶舱标签栏", "Research Cockpit tab bar"))

                // 新建外部工具 Tab 菜单
                Menu {
                    Section(L("科研外部工具快捷槽", "Quick External Tool Tabs")) {
                        Button("TensorBoard (:6006)") {
                            openExternalTool(title: "TensorBoard", port: 6006)
                        }
                        Button("JupyterLab (:8888)") {
                            openExternalTool(title: "Jupyter", port: 8888)
                        }
                        Button("Marimo (:2718)") {
                            openExternalTool(title: "Marimo", port: 2718)
                        }
                        Button("Rerun 3D (:9090)") {
                            openExternalTool(title: "Rerun", port: 9090)
                        }
                        Button("ComfyUI (:\(vm.comfyGatewayPort))") {
                            vm.openResearchTab(title: "ComfyUI", url: vm.comfyGatewayBaseURL)
                        }
                    }

                    let localSSHForwards = vm.sshForwards.filter { $0.mode == "local" }
                    if !localSSHForwards.isEmpty {
                        Section(L("当前 SSH 已转发端口", "Active SSH Local Forwards")) {
                            ForEach(localSSHForwards) { fwd in
                                let targetURL = fwd.url ?? "http://127.0.0.1:\(fwd.local_port)"
                                Button("\(fwd.host) :\(fwd.local_port) → :\(fwd.remote_port)") {
                                    vm.openResearchTab(title: "\(fwd.host):\(fwd.local_port)", url: targetURL)
                                }
                            }
                        }
                    }

                    Divider()
                    Button {
                        withAnimation(.easeInOut(duration: 0.15)) {
                            showCustomURLBar.toggle()
                        }
                    } label: {
                        Label(L("自定义外部 URL...", "Custom External URL..."), systemImage: "link.badge.plus")
                    }
                } label: {
                    Image(systemName: "plus")
                        .font(.system(size: 11.5, weight: .semibold))
                        .frame(width: 24, height: 24)
                }
                .menuStyle(.borderlessButton)
                .frame(width: 26)
                .help(L("新建科研工具 / 外部 URL 标签页（SSH 已连接时自动建立 -L 转发）", "Open new external tool or custom URL tab (auto -L forward when SSH is connected)"))
                .accessibilityIdentifier("research.newTabMenu")
                .accessibilityLabel(L("新建外部工具标签页", "New external tool tab"))

                Divider().frame(height: 16)

                // 本地科研服务状态指示灯
                Button {
                    Task { await vm.ensureResearchServerRunning(forceRestart: !vm.researchServerRunning) }
                } label: {
                    HStack(spacing: 4) {
                        Circle()
                            .fill(vm.researchServerRunning ? Color.green : Color.orange)
                            .frame(width: 6, height: 6)
                        Text(vm.researchServerRunning ? ":\(vm.researchServerPort)" : L("启动服务", "Start :\(vm.researchServerPort)"))
                            .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                            .foregroundStyle(vm.researchServerRunning ? Color.secondary : Color.orange)
                    }
                    .padding(.horizontal, 6)
                    .padding(.vertical, 3)
                    .background(Capsule().fill(Color.primary.opacity(0.05)))
                }
                .buttonStyle(.plain)
                .help(vm.researchServerStatusText)
                .accessibilityIdentifier("research.serverStatusButton")
                .accessibilityLabel(vm.researchServerRunning
                    ? L("科研驾驶舱服务运行中 :\(vm.researchServerPort)", "Research server running :\(vm.researchServerPort)")
                    : L("启动科研驾驶舱服务", "Start research server"))

                if let sessionID = activeTab.terminalSessionID {
                    Button {
                        terminals.dockToPanel(sessionID)
                    } label: {
                        Image(systemName: "sidebar.right")
                            .font(.system(size: 11.5))
                    }
                    .buttonStyle(.borderless)
                    .help(L("把这个终端移回右侧面板（进程不中断）", "Move this terminal back to the right panel (the process keeps running)"))
                    .accessibilityIdentifier("research.terminalDockButton")
                    .accessibilityLabel(L("移回右侧面板", "Move back to right panel"))
                }

                Button {
                    vm.reloadActiveResearchTab()
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 11.5))
                }
                .buttonStyle(.borderless)
                .disabled(activeTab.terminalSessionID != nil)
                .help(L("刷新当前标签页", "Reload active tab"))
                .accessibilityIdentifier("research.reloadButton")
                .accessibilityLabel(L("刷新当前标签页", "Reload active tab"))

                Button {
                    if let url = URL(string: activeTab.urlString) {
                        NSWorkspace.shared.open(url)
                    }
                } label: {
                    Image(systemName: "safari")
                        .font(.system(size: 11.5))
                }
                .buttonStyle(.borderless)
                .disabled(activeTab.terminalSessionID != nil)
                .help(L("在默认浏览器打开当前页", "Open active tab in external browser"))
                .accessibilityIdentifier("research.openInBrowserButton")
                .accessibilityLabel(L("在默认浏览器打开当前页", "Open active tab in external browser"))
            }
            .padding(.horizontal, 10)
            .frame(height: 34)
            .background(palette.sidebarBackground.opacity(0.65))

            if showCustomURLBar {
                HStack(spacing: 6) {
                    TextField(L("标签名（可选）", "Tab Title"), text: $customTabTitle)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 11.5))
                        .frame(width: 130)
                    TextField("http://127.0.0.1:6006", text: $customTabURL)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 11.5, design: .monospaced))
                        .onSubmit { openCustomTab() }
                    Button(L("打开标签", "Open")) { openCustomTab() }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.small)
                    Button(L("取消", "Cancel")) { showCustomURLBar = false }
                        .controlSize(.small)
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .background(palette.workspaceCardFill)
            }

            Rectangle()
                .fill(palette.splitDivider)
                .frame(height: 1)

            // WKWebView 主体
            ZStack(alignment: .bottomTrailing) {
                if let session = terminals.session(id: activeTab.terminalSessionID) {
                    TerminalHostView(session: session, cornerRadius: 0)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    ResearchWebViewRepresentable(
                        tab: activeTab,
                        vm: vm,
                        isDark: colorScheme == .dark
                    )
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                }

                if !vm.researchToastMessage.isEmpty {
                    Text(vm.researchToastMessage)
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 7)
                        .background(Capsule().fill(Color.black.opacity(0.78)))
                        .padding(14)
                        .transition(.opacity)
                }
            }
        }
        .onChange(of: colorScheme) { newScheme in
            ResearchWebViewController.shared.applyThemeToAllWebViews(isDark: newScheme == .dark)
        }
        .onChange(of: i18n.lang) { newLang in
            ResearchWebViewController.shared.applyLanguageToAllWebViews(lang: newLang)
        }
        .onChange(of: vm.researchTabs) { tabs in
            ResearchWebViewController.shared.pruneClosedTabs(keeping: Set(tabs.map(\.id)))
        }
    }

    private static func accessibilityKey(for tab: ResearchBrowserTab) -> String {
        if tab.id == ResearchBrowserTab.cockpitTabId {
            return "cockpit"
        }
        if tab.terminalSessionID != nil {
            return "terminal-\(tab.id.uuidString.prefix(8).lowercased())"
        }
        let slug = tab.title.lowercased().map { $0.isLetter || $0.isNumber ? String($0) : "-" }.joined()
        return slug.isEmpty ? tab.id.uuidString : slug
    }

    private static func tabSymbol(for tab: ResearchBrowserTab) -> String {
        if tab.terminalSessionID != nil {
            return "terminal"
        }
        return tab.isPinned ? "waveform.path.ecg.rectangle.fill" : "globe"
    }

    private func openExternalTool(title: String, port: Int) {
        guard vm.computeBackend == .ssh, vm.sshConnected else {
            vm.openResearchTab(title: title, url: "http://127.0.0.1:\(port)")
            return
        }
        if let existing = vm.sshForwards.first(where: {
            $0.host == vm.selectedSSHHostAlias && $0.mode == "local" && $0.remote_port == port
        }) {
            vm.openResearchTab(title: title, url: existing.url ?? "http://127.0.0.1:\(existing.local_port)")
            return
        }
        Task {
            if let fwd = await vm.startSSHForward(mode: "local", localPort: port, remotePort: port) {
                vm.openResearchTab(title: title, url: fwd.url ?? "http://127.0.0.1:\(fwd.local_port)")
            }
        }
    }

    private func openCustomTab() {
        var raw = customTabURL.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty else { return }
        if !raw.contains("://") {
            raw = "http://" + raw
        }
        let title = customTabTitle.trimmingCharacters(in: .whitespacesAndNewlines)
        vm.openResearchTab(title: title.isEmpty ? (URL(string: raw)?.host ?? raw) : title, url: raw)
        customTabTitle = ""
        showCustomURLBar = false
    }
}

private struct ResearchTerminalTabTitle: View {
    @ObservedObject var session: TerminalSession
    let isSelected: Bool

    var body: some View {
        Text(session.title)
            .font(.system(size: 11.5, weight: isSelected ? .semibold : .medium))
            .lineLimit(1)
    }
}
