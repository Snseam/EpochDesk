import SwiftUI
import AppKit
import GhosttyTerminal

// MARK: - 内嵌终端（libghostty）：右侧面板里的会话，可弹出为中间标签页

func shellSingleQuoted(_ value: String) -> String {
    "'" + value.replacingOccurrences(of: "'", with: "'\\''") + "'"
}

enum RightPanelMode: String {
    case logs
    case terminal
}

enum TerminalPreset: String, CaseIterable, Identifiable {
    case claude
    case codex
    case shell
    case ssh

    var id: String { rawValue }

    var title: String {
        switch self {
        case .claude: return "Claude Code"
        case .codex: return "Codex"
        case .shell: return L("本机 Shell", "Local Shell")
        case .ssh: return "SSH"
        }
    }

    var symbol: String {
        switch self {
        case .claude: return "sparkles"
        case .codex: return "chevron.left.forwardslash.chevron.right"
        case .shell: return "terminal"
        case .ssh: return "network"
        }
    }

    /// Program run inside the user's login shell; nil opens the login shell itself.
    var program: String? {
        switch self {
        case .claude: return "claude"
        case .codex: return "codex"
        case .shell, .ssh: return nil
        }
    }
}

enum TerminalLaunch {
    static let fontSize: Float = 12
    private static let userShell = "\"${SHELL:-/bin/zsh}\""

    /// Ghostty runs `command` through bash. Run the script in the user's interactive login
    /// shell (so PATH from .zprofile/.zshrc finds claude and codex), then stay in that shell:
    /// a missing binary or a dropped SSH connection leaves a prompt instead of a dead surface.
    static func loginShellCommand(running script: String) -> String {
        "\(userShell) -lic " + shellSingleQuoted("\(script); exec \(userShell) -l")
    }
}

private struct ResearchWorkspaceSummary: Decodable {
    let active: String?
    let active_path: String?
}

private struct SSHShellArgvResponse: Decodable {
    let ok: Bool?
    let argv: [String]?
}

// MARK: - 会话与会话中心

@MainActor
final class TerminalSession: ObservableObject, TerminalSurfaceTitleDelegate, TerminalSurfaceCloseDelegate {
    let id = UUID()
    let preset: TerminalPreset
    let view: TerminalView
    @Published private(set) var title: String
    var onCloseRequest: (() -> Void)?

    init(preset: TerminalPreset, title: String, options: TerminalSurfaceOptions) {
        self.preset = preset
        self.title = title
        view = TerminalView(frame: .zero)
        view.configuration = options
        view.controller = TerminalController.shared
        view.setAccessibilityIdentifier("terminal.surface.\(preset.rawValue)")
        view.setAccessibilityLabel(L("终端：\(title)", "Terminal: \(title)"))
        view.delegate = self
    }

    func terminalDidChangeTitle(_ title: String) {
        let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, trimmed != self.title else { return }
        self.title = trimmed
    }

    /// ⌘W and the program exiting both end the session; there is no confirmation while it is still running.
    func terminalDidClose(processAlive _: Bool) {
        onCloseRequest?()
    }
}

/// Owns every terminal session for the app's lifetime. A session's TerminalView is created once
/// and only re-parented between the right panel and a center tab: replacing its configuration or
/// releasing the view would end the process.
@MainActor
final class TerminalCenter: ObservableObject {
    static let shared = TerminalCenter()
    static let panelWidthRange: ClosedRange<CGFloat> = 300...1000
    private static let panelWidthKey = "rightPanelWidth"

    @Published private(set) var sessions: [TerminalSession] = []
    @Published private(set) var tabbedSessionIDs: Set<UUID> = []
    @Published var activePanelSessionID: UUID?
    @Published var panelMode: RightPanelMode = .logs
    @Published var isPanelVisible = true
    @Published var isLaunching = false
    @Published var panelWidth: CGFloat
    weak var viewModel: StudioViewModel?

    private init() {
        let saved = UserDefaults.standard.double(forKey: Self.panelWidthKey)
        panelWidth = saved > 0 ? CGFloat(saved) : 352
    }

    func persistPanelWidth() {
        UserDefaults.standard.set(Double(panelWidth), forKey: Self.panelWidthKey)
    }

    var panelSessions: [TerminalSession] {
        sessions.filter { !tabbedSessionIDs.contains($0.id) }
    }

    var activePanelSession: TerminalSession? {
        let candidates = panelSessions
        return candidates.first { $0.id == activePanelSessionID } ?? candidates.last
    }

    func session(id: UUID?) -> TerminalSession? {
        guard let id else { return nil }
        return sessions.first { $0.id == id }
    }

    func add(_ session: TerminalSession) {
        session.onCloseRequest = { [weak self, id = session.id] in
            // Ghostty reports this from inside its own callback; free the surface afterwards.
            Task { @MainActor [weak self] in
                self?.terminate(id)
            }
        }
        sessions.append(session)
        showInPanel(session.id)
    }

    func showInPanel(_ id: UUID) {
        activePanelSessionID = id
        panelMode = .terminal
        isPanelVisible = true
    }

    /// Detaching the controller frees the Ghostty surface at once, which hangs up its process.
    /// Releasing the view is not enough: AppKit can keep it alive after it leaves the window.
    func terminate(_ id: UUID) {
        guard let index = sessions.firstIndex(where: { $0.id == id }) else { return }
        let session = sessions.remove(at: index)
        session.view.controller = nil
        session.view.removeFromSuperview()
        if tabbedSessionIDs.remove(id) != nil {
            viewModel?.dropTerminalTab(sessionID: id)
        }
        if activePanelSessionID == id {
            activePanelSessionID = panelSessions.last?.id
        }
    }

    func moveToTab(_ id: UUID) {
        guard let session = session(id: id), let vm = viewModel else { return }
        tabbedSessionIDs.insert(id)
        if activePanelSessionID == id {
            activePanelSessionID = panelSessions.last?.id
        }
        vm.openTerminalTab(sessionID: id, title: session.title)
    }

    func dockToPanel(_ id: UUID) {
        guard tabbedSessionIDs.remove(id) != nil else { return }
        viewModel?.dropTerminalTab(sessionID: id)
        showInPanel(id)
    }

    /// Bracketed paste only, never Enter: the user reads the text and runs it themselves.
    func paste(_ text: String) -> Bool {
        guard let session = activePanelSession ?? sessions.last else {
            panelMode = .terminal
            isPanelVisible = true
            return false
        }
        if tabbedSessionIDs.contains(session.id) {
            viewModel?.activateTerminalTab(sessionID: session.id)
        } else {
            showInPanel(session.id)
        }
        let pasted = session.view.paste(text: text)
        DispatchQueue.main.async {
            session.view.acquireProgrammaticFocus()
        }
        return pasted
    }
}

// MARK: - 启动会话（本机预设 / SSH）与中间标签页

extension StudioViewModel {
    func openTerminal(_ preset: TerminalPreset, sshHost: String = "", remoteCommand: String = "") async {
        let center = TerminalCenter.shared
        center.viewModel = self
        guard !center.isLaunching else { return }
        center.isLaunching = true
        defer { center.isLaunching = false }

        if preset == .ssh {
            guard let launch = await sshTerminalLaunch(host: sshHost, remoteCommand: remoteCommand) else { return }
            center.add(TerminalSession(preset: preset, title: launch.title, options: launch.options))
        } else {
            let options = await localTerminalOptions(preset)
            center.add(TerminalSession(preset: preset, title: preset.title, options: options))
        }
    }

    func openTerminalTab(sessionID: UUID, title: String) {
        centerWorkspaceMode = .research
        let tab = ResearchBrowserTab(id: UUID(), title: title, urlString: "", terminalSessionID: sessionID)
        researchTabs.append(tab)
        activeResearchTabId = tab.id
    }

    func activateTerminalTab(sessionID: UUID) {
        guard let tab = researchTabs.first(where: { $0.terminalSessionID == sessionID }) else { return }
        centerWorkspaceMode = .research
        activeResearchTabId = tab.id
    }

    func dropTerminalTab(sessionID: UUID) {
        guard let tab = researchTabs.first(where: { $0.terminalSessionID == sessionID }) else { return }
        researchTabs.removeAll { $0.id == tab.id }
        if activeResearchTabId == tab.id {
            activeResearchTabId = researchTabs.last?.id ?? ResearchBrowserTab.cockpitTabId
        }
    }

    /// Local sessions start in the active research workspace and carry the variables
    /// research_sdk.py and the MCP server read, so `claude` / `codex` log to the same place.
    private func localTerminalOptions(_ preset: TerminalPreset) async -> TerminalSurfaceOptions {
        let workspace = await fetchActiveResearchWorkspace()
        var env = ["EPOCHDESK_RESEARCH_URL": researchServerBaseURL]
        if let name = workspace?.active, !name.isEmpty {
            env["EPOCHDESK_RESEARCH_WORKSPACE"] = name
        }
        var cwd = NSHomeDirectory()
        if let path = workspace?.active_path, FileManager.default.fileExists(atPath: path) {
            cwd = path
        }
        return TerminalSurfaceOptions(
            fontSize: TerminalLaunch.fontSize,
            workingDirectory: cwd,
            envVars: env,
            command: preset.program.map { TerminalLaunch.loginShellCommand(running: $0) }
        )
    }

    private func fetchActiveResearchWorkspace() async -> ResearchWorkspaceSummary? {
        guard let url = URL(string: "\(researchServerBaseURL)/api/workspaces") else { return nil }
        var req = URLRequest(url: url)
        req.timeoutInterval = 1.5
        guard let (data, _) = try? await URLSession.shared.data(for: req) else { return nil }
        return try? JSONDecoder().decode(ResearchWorkspaceSummary.self, from: data)
    }

    private func sshTerminalLaunch(host requested: String, remoteCommand: String) async -> (title: String, options: TerminalSurfaceOptions)? {
        let host = (requested.isEmpty ? selectedSSHHostAlias : requested).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !host.isEmpty else {
            showResearchToast(L(
                "请先在左侧「SSH 机器」里选择主机，再打开 SSH 终端。",
                "Pick a host under “SSH Host” in the sidebar before opening an SSH terminal."
            ))
            return nil
        }
        var args = ["shell_argv", "--host", host]
        if host == selectedSSHHostAlias {
            args += ["--cwd", sshWorkingDir, "--conda-env", sshSelectedCondaEnv, "--cuda-devices", sshCudaVisibleDevices]
        }
        if !remoteCommand.isEmpty {
            args += ["--remote-cmd", remoteCommand]
        }
        let out = await runSSHBridgeCommand(args, timeoutSec: 20)
        guard let argv = try? JSONDecoder().decode(SSHShellArgvResponse.self, from: Data(out.utf8)).argv,
              !argv.isEmpty else {
            let message = L(
                "无法生成 \(host) 的 SSH 命令：ssh_bridge.py shell_argv 没有返回结果。请检查本机 Python 环境，或在左侧重新连接该主机后再试。",
                "Could not build the SSH command for \(host): ssh_bridge.py shell_argv returned nothing. Check the local Python setup, or reconnect the host in the sidebar and try again."
            )
            showResearchToast(message)
            liveConsoleLines.append("[SSH Terminal] \(message)")
            return nil
        }
        // Remote machines rarely have Ghostty's terminfo; xterm-256color keeps tmux, vim and less usable there.
        let sshLine = "TERM=xterm-256color " + argv.map(shellSingleQuoted).joined(separator: " ")
        let options = TerminalSurfaceOptions(
            fontSize: TerminalLaunch.fontSize,
            workingDirectory: NSHomeDirectory(),
            command: TerminalLaunch.loginShellCommand(running: sshLine)
        )
        let title = remoteCommand.isEmpty ? "SSH · \(host)" : "SSH · \(host) · \(remoteCommand)"
        return (title, options)
    }
}

// MARK: - 视图

/// Hosts a session's long-lived TerminalView; moving the view between hosts keeps its process.
struct TerminalHostView: NSViewRepresentable {
    let session: TerminalSession
    var cornerRadius: CGFloat = 8

    func makeNSView(context: Context) -> NSView {
        let container = NSView(frame: .zero)
        container.wantsLayer = true
        container.layer?.cornerRadius = cornerRadius
        container.layer?.masksToBounds = true
        attach(to: container)
        return container
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        attach(to: nsView)
    }

    private func attach(to container: NSView) {
        let terminal = session.view
        guard terminal.superview !== container else { return }
        container.subviews.forEach { $0.removeFromSuperview() }
        terminal.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(terminal)
        NSLayoutConstraint.activate([
            terminal.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            terminal.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            terminal.topAnchor.constraint(equalTo: container.topAnchor),
            terminal.bottomAnchor.constraint(equalTo: container.bottomAnchor)
        ])
        DispatchQueue.main.async {
            terminal.acquireProgrammaticFocus()
        }
    }
}

struct TerminalNewSessionMenu: View {
    @ObservedObject var vm: StudioViewModel
    @ObservedObject var terminals = TerminalCenter.shared

    var body: some View {
        Menu {
            ForEach(TerminalPreset.allCases) { preset in
                Button {
                    Task { await vm.openTerminal(preset) }
                } label: {
                    Label(Self.menuTitle(preset, host: vm.selectedSSHHostAlias), systemImage: preset.symbol)
                }
                .disabled(preset == .ssh && vm.selectedSSHHostAlias.isEmpty)
            }
        } label: {
            Image(systemName: terminals.isLaunching ? "hourglass" : "plus")
                .font(.system(size: 11.5, weight: .semibold))
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .fixedSize()
        .disabled(terminals.isLaunching)
        .help(L("新建终端会话（Claude Code / Codex / 本机 Shell / SSH）", "New terminal session (Claude Code / Codex / Local Shell / SSH)"))
        .accessibilityIdentifier("terminal.newSessionMenu")
        .accessibilityLabel(L("新建终端会话", "New terminal session"))
    }

    static func menuTitle(_ preset: TerminalPreset, host: String) -> String {
        guard preset == .ssh else { return preset.title }
        return host.isEmpty ? L("SSH（先在左侧选择主机）", "SSH (pick a host first)") : "SSH · \(host)"
    }
}

struct TerminalPanelView: View {
    @ObservedObject var vm: StudioViewModel
    @ObservedObject var terminals = TerminalCenter.shared
    let palette: StudioPalette

    var body: some View {
        VStack(spacing: 8) {
            if let active = terminals.activePanelSession {
                sessionBar(active: active)
                TerminalHostView(session: active)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                emptyState
            }
        }
        .padding(12)
    }

    private func sessionBar(active: TerminalSession) -> some View {
        HStack(spacing: 6) {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 4) {
                    ForEach(Array(terminals.panelSessions.enumerated()), id: \.element.id) { index, session in
                        TerminalSessionChipView(
                            session: session,
                            index: index,
                            isActive: session.id == active.id,
                            palette: palette,
                            onSelect: { terminals.activePanelSessionID = session.id },
                            onTerminate: { terminals.terminate(session.id) }
                        )
                    }
                }
            }
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("terminal.sessionBar")
            .accessibilityLabel(L("终端会话", "Terminal sessions"))

            Button {
                terminals.moveToTab(active.id)
            } label: {
                Image(systemName: "macwindow")
                    .font(.system(size: 11.5, weight: .medium))
            }
            .buttonStyle(.borderless)
            .help(L("把当前终端移到中间标签页（进程不中断）", "Move this terminal to a center tab (the process keeps running)"))
            .accessibilityIdentifier("terminal.moveToTabButton")
            .accessibilityLabel(L("移到中间标签页", "Move to center tab"))
        }
    }

    private var emptyState: some View {
        VStack(spacing: 12) {
            Spacer(minLength: 0)
            Image(systemName: "terminal")
                .font(.system(size: 26, weight: .regular))
                .foregroundStyle(.secondary)
            Text(L("内嵌终端", "Embedded Terminal"))
                .font(.system(size: 13, weight: .semibold))
            Text(L(
                "在应用里运行 Claude Code、Codex、本机 Shell 或 SSH。本机会话从当前科研工作区目录启动，并带上 EPOCHDESK_RESEARCH_URL 和 EPOCHDESK_RESEARCH_WORKSPACE。",
                "Run Claude Code, Codex, a local shell or SSH inside the app. Local sessions start in the active research workspace with EPOCHDESK_RESEARCH_URL and EPOCHDESK_RESEARCH_WORKSPACE set."
            ))
            .font(.system(size: 11.5))
            .foregroundStyle(.secondary)
            .multilineTextAlignment(.center)
            .fixedSize(horizontal: false, vertical: true)
            LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 8) {
                ForEach(TerminalPreset.allCases) { preset in
                    launchButton(preset)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 6)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("terminal.emptyState")
    }

    private func launchButton(_ preset: TerminalPreset) -> some View {
        Button {
            Task { await vm.openTerminal(preset) }
        } label: {
            Label(TerminalNewSessionMenu.menuTitle(preset, host: vm.selectedSSHHostAlias), systemImage: preset.symbol)
                .lineLimit(1)
                .frame(maxWidth: .infinity)
        }
        .controlSize(.regular)
        .disabled(terminals.isLaunching || (preset == .ssh && vm.selectedSSHHostAlias.isEmpty))
        .accessibilityIdentifier("terminal.new.\(preset.rawValue)")
        .accessibilityLabel(L("新建 \(preset.title) 终端", "New \(preset.title) terminal"))
    }
}

/// Invisible strip over the right panel's left edge; dragging it resizes the panel.
struct RightPanelResizeHandle: View {
    @ObservedObject var terminals = TerminalCenter.shared
    let maxWidth: CGFloat
    @State private var dragStartWidth: CGFloat?
    @State private var cursorPushed = false

    var body: some View {
        Color.clear
            .frame(width: 7)
            .frame(maxHeight: .infinity)
            .contentShape(Rectangle())
            .onHover { inside in setResizeCursor(inside) }
            .onDisappear {
                setResizeCursor(false)
                if dragStartWidth != nil {
                    dragStartWidth = nil
                    terminals.persistPanelWidth()
                }
            }
            .gesture(
                DragGesture(minimumDistance: 1, coordinateSpace: .global)
                    .onChanged { value in
                        let start = dragStartWidth ?? min(terminals.panelWidth, maxWidth)
                        dragStartWidth = start
                        let proposed = start - value.translation.width
                        terminals.panelWidth = min(max(proposed, TerminalCenter.panelWidthRange.lowerBound), maxWidth)
                    }
                    .onEnded { _ in
                        dragStartWidth = nil
                        terminals.persistPanelWidth()
                    }
            )
            .accessibilityElement()
            .accessibilityIdentifier("rightPanel.resizeHandle")
            .accessibilityLabel(L("拖动调整右侧面板宽度", "Drag to resize the right panel"))
            .accessibilityValue("\(Int(min(terminals.panelWidth, maxWidth)))")
    }

    private func setResizeCursor(_ inside: Bool) {
        if inside && !cursorPushed {
            NSCursor.resizeLeftRight.push()
            cursorPushed = true
        } else if !inside && cursorPushed {
            NSCursor.pop()
            cursorPushed = false
        }
    }
}

private struct TerminalSessionChipView: View {
    @ObservedObject var session: TerminalSession
    let index: Int
    let isActive: Bool
    let palette: StudioPalette
    let onSelect: () -> Void
    let onTerminate: () -> Void

    var body: some View {
        HStack(spacing: 5) {
            Button(action: onSelect) {
                HStack(spacing: 4) {
                    Image(systemName: session.preset.symbol)
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(isActive ? Color.accentColor : Color.secondary)
                    Text(session.title)
                        .font(.system(size: 11, weight: isActive ? .semibold : .medium))
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                .frame(maxWidth: 150, alignment: .leading)
            }
            .buttonStyle(.plain)
            .accessibilityIdentifier("terminal.sessionTab.\(index)")
            .accessibilityLabel(L("终端会话：\(session.title)", "Terminal session: \(session.title)"))
            .accessibilityAddTraits(isActive ? .isSelected : [])

            Button(action: onTerminate) {
                Image(systemName: "xmark")
                    .font(.system(size: 8.5, weight: .bold))
                    .foregroundStyle(.secondary)
            }
            .buttonStyle(.plain)
            .help(L("结束这个终端会话", "End this terminal session"))
            .accessibilityIdentifier("terminal.sessionClose.\(index)")
            .accessibilityLabel(L("结束终端会话 \(session.title)", "End terminal session \(session.title)"))
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 4)
        .background(RoundedRectangle(cornerRadius: 6).fill(isActive ? palette.sidebarCardFill : Color.clear))
        .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(isActive ? palette.cardBorder : Color.clear, lineWidth: 0.8))
    }
}
