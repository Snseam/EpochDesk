import SwiftUI
import AppKit

// MARK: - 结构化运行日志模型（本地事件流 + 云端实时流独立分层，杜绝轮询覆盖）

enum LogSource: String, CaseIterable, Identifiable {
    case system = "system"
    case research = "research"
    case colab = "colab"
    case ssh = "ssh"
    case modelHub = "model_hub"
    case tunnel = "tunnel"
    case costGuard = "cost_guard"

    var id: String { rawValue }

    var shortLabel: String {
        switch self {
        case .system: return L("系统", "SYS")
        case .research: return L("科研", "RES")
        case .colab: return "Colab"
        case .ssh: return "SSH"
        case .modelHub: return L("模型", "HUB")
        case .tunnel: return L("隧道", "NET")
        case .costGuard: return L("费用", "CU")
        }
    }

    var badgeColor: Color {
        switch self {
        case .system: return Color(white: 0.65)
        case .research: return Color(red: 0.22, green: 0.82, blue: 0.68)
        case .colab: return Color(red: 0.38, green: 0.65, blue: 0.99)
        case .ssh: return Color(red: 0.72, green: 0.54, blue: 0.98)
        case .modelHub: return Color(red: 0.24, green: 0.80, blue: 0.94)
        case .tunnel: return Color(red: 0.56, green: 0.68, blue: 0.98)
        case .costGuard: return Color(red: 0.98, green: 0.66, blue: 0.28)
        }
    }

    static func infer(from rawLine: String) -> (source: LogSource, cleaned: String) {
        let trimmed = rawLine.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.hasPrefix("[Research]") {
            return (.research, String(trimmed.dropFirst("[Research]".count)).trimmingCharacters(in: .whitespaces))
        }
        if trimmed.hasPrefix("[SSH Forward]") {
            return (.tunnel, String(trimmed.dropFirst("[SSH Forward]".count)).trimmingCharacters(in: .whitespaces))
        }
        if trimmed.hasPrefix("[SSH") || trimmed.hasPrefix("[tmux:") || trimmed.contains("[SSH ") {
            return (.ssh, trimmed)
        }
        if trimmed.hasPrefix("[Cost Guard]") {
            return (.costGuard, String(trimmed.dropFirst("[Cost Guard]".count)).trimmingCharacters(in: .whitespaces))
        }
        if trimmed.hasPrefix("[LocalGW]") || trimmed.hasPrefix("[Tunnel]") {
            return (.tunnel, trimmed)
        }
        if trimmed.hasPrefix("[ModelHub]") || trimmed.hasPrefix("[HF]") || trimmed.hasPrefix("[ModelScope]")
            || trimmed.hasPrefix("[模型目录]") || trimmed.hasPrefix("[Model Catalog]") {
            return (.modelHub, trimmed)
        }
        if trimmed.hasPrefix("[Agent Skill]") || trimmed.hasPrefix("[System]") {
            return (.system, trimmed)
        }
        return (.colab, trimmed)
    }
}

enum LogLevel: String {
    case info
    case success
    case warning
    case error

    static func infer(from text: String) -> LogLevel {
        let lower = text.lowercased()
        if text.contains("失败") || text.contains("错误") || text.contains("异常")
            || text.contains("ERROR") || lower.contains("failed") || lower.contains("error:")
            || lower.contains("exception") || lower.contains("traceback") || lower.contains("stderr]") {
            return .error
        }
        if text.contains("警告") || text.contains("注意") || text.contains("预警")
            || lower.contains("warning") || lower.contains("warn:") || lower.contains("timeout") {
            return .warning
        }
        if text.contains("%") || text.contains("已装载") || text.contains("成功") || text.contains("完成")
            || text.contains("就绪") || text.contains("在线")
            || lower.contains("loaded") || lower.contains("succeeded") || lower.contains("successfully")
            || lower.contains("completed") || lower.contains("ready") || lower.contains("connected") {
            return .success
        }
        return .info
    }

    var textColor: Color {
        switch self {
        case .error: return Color(red: 0.98, green: 0.46, blue: 0.46)
        case .warning: return Color(red: 0.98, green: 0.76, blue: 0.36)
        case .success: return Color(red: 0.38, green: 0.90, blue: 0.58)
        case .info: return Color(white: 0.87)
        }
    }
}

enum LogFilterChannel: String, CaseIterable, Identifiable {
    case all = "all"
    case colab = "colab"
    case ssh = "ssh"
    case modelHub = "model_hub"
    case local = "local"

    var id: String { rawValue }

    var title: String {
        switch self {
        case .all: return L("全部", "All")
        case .colab: return "Colab"
        case .ssh: return "SSH"
        case .modelHub: return L("模型", "Models")
        case .local: return L("服务", "Local")
        }
    }

    func matches(_ source: LogSource) -> Bool {
        switch self {
        case .all: return true
        case .colab: return source == .colab || source == .costGuard
        case .ssh: return source == .ssh
        case .modelHub: return source == .modelHub
        case .local: return source == .system || source == .research || source == .tunnel || source == .costGuard
        }
    }
}

struct ConsoleLogEntry: Identifiable, Equatable {
    let id: UUID
    let timestamp: String
    let source: LogSource
    let level: LogLevel
    let message: String
    let isRemoteStream: Bool

    init(
        id: UUID = UUID(),
        timestamp: String = ConsoleLogEntry.nowTimestamp(),
        source: LogSource,
        level: LogLevel? = nil,
        message: String,
        isRemoteStream: Bool = false
    ) {
        self.id = id
        self.timestamp = timestamp
        self.source = source
        self.message = stripEmoji(message)
        self.level = level ?? LogLevel.infer(from: self.message)
        self.isRemoteStream = isRemoteStream
    }

    var plainExportLine: String {
        let rendered = localizeConsoleLine(message)
        if timestamp.isEmpty {
            return "[\(source.shortLabel)] \(rendered)"
        }
        return "[\(timestamp)] [\(source.shortLabel)] \(rendered)"
    }

    private static let timeFormatter: DateFormatter = {
        let df = DateFormatter()
        df.dateFormat = "HH:mm:ss"
        return df
    }()

    static func nowTimestamp() -> String {
        timeFormatter.string(from: Date())
    }
}

// MARK: - 升级版右侧运行日志视图

struct EnhancedRunLogPanel: View {
    @ObservedObject var vm: StudioViewModel
    let palette: StudioPalette
    let isTaskStreaming: Bool

    @State private var selectedChannel: LogFilterChannel = .all
    @State private var errorsOnly: Bool = false
    @State private var autoFollowBottom: Bool = true
    @State private var copiedEntryId: UUID? = nil

    var body: some View {
        let all = vm.combinedConsoleEntries
        let errCount = all.reduce(0) { $0 + ($1.level == .error ? 1 : 0) }
        let filtered = all.filter { entry in
            guard selectedChannel.matches(entry.source) else { return false }
            if errorsOnly && entry.level != .error { return false }
            return true
        }

        VStack(alignment: .leading, spacing: 8) {
            // 1. 场景感知的状态与进度横条
            contextStatusBanner

            // 2. 来源过滤 + 仅看错误 + 自动滚底锁
            filterToolbar(errorCount: errCount)

            // 3. 深色结构化日志视口（空态干净无假日志）
            logStreamViewport(hasAnyEntries: !all.isEmpty, filteredEntries: filtered)
        }
        .padding(12)
    }

    private var contextStatusBanner: some View {
        HStack(alignment: .top, spacing: 8) {
            Image(systemName: bannerIcon)
                .font(.system(size: 12.5, weight: .semibold))
                .foregroundStyle(bannerTint)
                .padding(.top, 1)

            VStack(alignment: .leading, spacing: 4) {
                Text(vm.contextAwareBannerText)
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(.primary)
                    .lineLimit(3)
                    .fixedSize(horizontal: false, vertical: true)

                if vm.isDownloadingWeights || vm.isLoadingModel {
                    ProgressView(value: vm.modelTaskProgress)
                        .progressViewStyle(.linear)
                        .controlSize(.small)
                } else if vm.isGenerating && vm.progressValue > 0 {
                    ProgressView(value: vm.progressValue)
                        .progressViewStyle(.linear)
                        .controlSize(.small)
                } else if vm.isWakingColab || vm.isQueuingColab || vm.sshConnecting || vm.sshModelDownloading || vm.colabBareDownloading || vm.sshServeLaunching {
                    ProgressView()
                        .progressViewStyle(.linear)
                        .controlSize(.small)
                }
            }

            Spacer(minLength: 4)

            bannerQuickAction
        }
        .padding(10)
        .background(
            RoundedRectangle(cornerRadius: 9)
                .fill(palette.sidebarCardFill)
                .overlay(
                    RoundedRectangle(cornerRadius: 9)
                        .strokeBorder(palette.cardBorder, lineWidth: 1)
                )
        )
    }

    private var bannerIcon: String {
        if vm.isQueuingColab {
            return vm.colabQueueBlockedBy412 ? "exclamationmark.triangle.fill" : "hourglass"
        }
        if isTaskStreaming { return "bolt.horizontal.circle.fill" }
        if vm.computeBackend == .ssh {
            return vm.sshConnected ? "checkmark.circle.fill" : "server.rack"
        }
        return vm.isConnected ? "checkmark.circle.fill" : "cloud"
    }

    private var bannerTint: Color {
        if vm.isQueuingColab && vm.colabQueueBlockedBy412 { return Color.orange }
        if isTaskStreaming || vm.isQueuingColab { return Color.accentColor }
        let connected = vm.computeBackend == .ssh ? vm.sshConnected : vm.isConnected
        return connected ? Color.green : Color.secondary
    }

    @ViewBuilder
    private var bannerQuickAction: some View {
        if vm.isWakingColab {
            Button(L("取消", "Cancel")) {
                vm.cancelColabWake()
            }
            .controlSize(.mini)
            .buttonStyle(.bordered)
            .accessibilityIdentifier("runLog.cancelWakeButton")
            .accessibilityLabel(L("取消 Colab 唤醒部署", "Cancel Colab wake deployment"))
        } else if vm.isQueuingColab {
            Button(L("取消", "Cancel")) {
                vm.cancelColabGPUQueue()
            }
            .controlSize(.mini)
            .buttonStyle(.bordered)
            .accessibilityIdentifier("runLog.cancelQueueButton")
            .accessibilityLabel(L("取消单机型排队", "Cancel Single-GPU Queue"))
        } else if !isTaskStreaming {
            if vm.computeBackend == .colab && !vm.isConnected && vm.cliLoggedIn {
                Button(L("唤醒", "Wake")) {
                    Task { await vm.wakeColabHeadless() }
                }
                .controlSize(.mini)
                .buttonStyle(.borderedProminent)
            } else if vm.computeBackend == .ssh && !vm.sshConnected && !vm.selectedSSHHostAlias.isEmpty {
                Button(L("连接", "Connect")) {
                    Task { await vm.connectSSHHost() }
                }
                .controlSize(.mini)
                .buttonStyle(.borderedProminent)
            }
        }
    }

    private func filterToolbar(errorCount: Int) -> some View {
        HStack(spacing: 4) {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 4) {
                    ForEach(LogFilterChannel.allCases) { channel in
                        let selected = selectedChannel == channel
                        Button {
                            selectedChannel = channel
                        } label: {
                            Text(channel.title)
                                .font(.system(size: 10, weight: selected ? .bold : .medium))
                                .foregroundStyle(selected ? Color.accentColor : Color.secondary)
                                .padding(.horizontal, 7)
                                .padding(.vertical, 3)
                                .background(
                                    Capsule().fill(selected ? Color.accentColor.opacity(0.15) : Color.primary.opacity(0.05))
                                )
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            if errorCount > 0 || errorsOnly {
                Button {
                    errorsOnly.toggle()
                } label: {
                    HStack(spacing: 3) {
                        Circle()
                            .fill(Color.red)
                            .frame(width: 5, height: 5)
                        Text(errorsOnly ? L("报错(\(errorCount))", "Err(\(errorCount))") : "\(errorCount)")
                            .font(.system(size: 10, weight: .semibold, design: .monospaced))
                    }
                    .foregroundStyle(errorsOnly ? .white : .red)
                    .padding(.horizontal, 6)
                    .padding(.vertical, 3)
                    .background(
                        Capsule().fill(errorsOnly ? Color.red : Color.red.opacity(0.14))
                    )
                }
                .buttonStyle(.plain)
                .help(L("仅显示错误日志", "Filter errors only"))
            }

            Button {
                autoFollowBottom.toggle()
            } label: {
                Image(systemName: autoFollowBottom ? "arrow.down.to.line.compact" : "pause.circle")
                    .font(.system(size: 10.5, weight: .semibold))
                    .foregroundStyle(autoFollowBottom ? Color.accentColor : Color.orange)
                    .frame(width: 22, height: 20)
                    .background(
                        RoundedRectangle(cornerRadius: 5)
                            .fill(Color.primary.opacity(0.05))
                    )
            }
            .buttonStyle(.plain)
            .help(autoFollowBottom
                  ? L("自动跟随最新日志（点击暂停滚动便于排查）", "Auto-scrolling to latest (click to pause)")
                  : L("已暂停自动滚动（点击恢复跟随最新日志）", "Auto-scroll paused (click to follow latest)"))
        }
    }

    private func logStreamViewport(hasAnyEntries: Bool, filteredEntries: [ConsoleLogEntry]) -> some View {
        ScrollViewReader { proxy in
            ZStack(alignment: .bottomTrailing) {
                ScrollView {
                    if filteredEntries.isEmpty {
                        emptyLogState(hasAnyEntries: hasAnyEntries)
                    } else {
                        LazyVStack(alignment: .leading, spacing: 4.5) {
                            ForEach(filteredEntries) { entry in
                                logRow(entry)
                                    .id(entry.id)
                            }
                            Color.clear
                                .frame(height: 1)
                                .id("LOG_BOTTOM_ANCHOR")
                        }
                        .padding(10)
                    }
                }
                .environment(\.colorScheme, .dark)
                .compatScrollIndicatorMargins(.all, 4)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(
                    RoundedRectangle(cornerRadius: 10)
                        .fill(palette.logTerminalFill)
                        .overlay(
                            RoundedRectangle(cornerRadius: 10)
                                .strokeBorder(Color.white.opacity(0.08), lineWidth: 1)
                        )
                )
                .clipShape(RoundedRectangle(cornerRadius: 10))
                .onAppear {
                    if autoFollowBottom && !filteredEntries.isEmpty {
                        proxy.scrollTo("LOG_BOTTOM_ANCHOR", anchor: .bottom)
                    }
                }
                .compatOnChange(of: filteredEntries.count) { _ in
                    if autoFollowBottom && !filteredEntries.isEmpty {
                        proxy.scrollTo("LOG_BOTTOM_ANCHOR", anchor: .bottom)
                    }
                }
                .compatOnChange(of: filteredEntries.last?.id) { _ in
                    if autoFollowBottom && !filteredEntries.isEmpty {
                        proxy.scrollTo("LOG_BOTTOM_ANCHOR", anchor: .bottom)
                    }
                }

                if !autoFollowBottom && !filteredEntries.isEmpty {
                    Button {
                        autoFollowBottom = true
                        withAnimation(.easeOut(duration: 0.16)) {
                            proxy.scrollTo("LOG_BOTTOM_ANCHOR", anchor: .bottom)
                        }
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "arrow.down")
                                .font(.system(size: 9.5, weight: .bold))
                            Text(L("回到底部", "Latest"))
                                .font(.system(size: 10, weight: .semibold))
                        }
                        .foregroundStyle(.white)
                        .padding(.horizontal, 9)
                        .padding(.vertical, 5)
                        .background(Capsule().fill(Color.accentColor.opacity(0.92)))
                        .shadow(color: .black.opacity(0.35), radius: 4, y: 2)
                    }
                    .buttonStyle(.plain)
                    .padding(10)
                }
            }
        }
    }

    private func logRow(_ entry: ConsoleLogEntry) -> some View {
        let rendered = localizeConsoleLine(entry.message)
        let isDivider = rendered.contains("───")
        return HStack(alignment: .firstTextBaseline, spacing: 6) {
            if !entry.timestamp.isEmpty {
                Text(entry.timestamp)
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(Color.white.opacity(0.35))
                    .fixedSize()
            }

            if !isDivider {
                Text(entry.source.shortLabel)
                    .font(.system(size: 9.2, weight: .bold, design: .monospaced))
                    .foregroundStyle(entry.source.badgeColor)
                    .padding(.horizontal, 4.5)
                    .padding(.vertical, 1)
                    .background(
                        RoundedRectangle(cornerRadius: 3.5)
                            .fill(entry.source.badgeColor.opacity(0.16))
                    )
                    .fixedSize()
            }

            Text(rendered)
                .font(.system(size: 11.2, design: .monospaced))
                .foregroundStyle(isDivider ? Color(red: 0.46, green: 0.80, blue: 0.98) : entry.level.textColor)
                .frame(maxWidth: .infinity, alignment: .leading)
                .textSelection(.enabled)

            if entry.level == .error {
                Button {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(entry.plainExportLine, forType: .string)
                    copiedEntryId = entry.id
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
                        if copiedEntryId == entry.id { copiedEntryId = nil }
                    }
                } label: {
                    Image(systemName: copiedEntryId == entry.id ? "checkmark" : "doc.on.doc")
                        .font(.system(size: 9.5))
                        .foregroundStyle(copiedEntryId == entry.id ? Color.green : Color.white.opacity(0.45))
                }
                .buttonStyle(.plain)
                .help(L("复制这条报错", "Copy this error line"))
            }
        }
        .padding(.vertical, 0.5)
    }

    private func emptyLogState(hasAnyEntries: Bool) -> some View {
        VStack(spacing: 8) {
            Image(systemName: !hasAnyEntries ? "text.alignleft" : "line.3.horizontal.decrease.circle")
                .font(.system(size: 22))
                .foregroundStyle(Color.white.opacity(0.28))

            Text(!hasAnyEntries
                 ? L("暂无运行日志", "No Run Logs Yet")
                 : L("当前筛选条件下暂无日志", "No Matching Logs"))
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(Color.white.opacity(0.72))

            Text(!hasAnyEntries
                 ? L("唤醒 Colab、连接 SSH 主机或在左侧模型中心拉取权重后，实时输出与任务事件将自动展示在这里。",
                     "Wake Colab, connect an SSH host, or pull models from Model Hub to stream live events here.")
                 : L("切换上方的来源筛选或关闭「仅报错」以查看全部记录。",
                     "Change the source filter above or turn off Errors-only to see all entries."))
                .font(.system(size: 11))
                .foregroundStyle(Color.white.opacity(0.42))
                .multilineTextAlignment(.center)
                .padding(.horizontal, 16)

            if hasAnyEntries {
                Button(L("显示全部日志", "Show All Logs")) {
                    selectedChannel = .all
                    errorsOnly = false
                }
                .controlSize(.small)
                .buttonStyle(.bordered)
                .padding(.top, 2)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 48)
    }
}
