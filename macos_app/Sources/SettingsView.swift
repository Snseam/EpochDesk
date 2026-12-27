import SwiftUI
import AppKit

// MARK: - 设置窗口：低频配置集中在这里，主界面左栏只保留高频操作和一行摘要

enum SettingsTab: String, CaseIterable, Identifiable {
    case general
    case account
    case colab
    case monitor
    case mesh
    case agent
    case catalog

    var id: String { rawValue }

    var title: String {
        switch self {
        case .general: return L("通用", "General")
        case .account: return L("账号", "Accounts")
        case .colab: return "Colab"
        case .monitor: return L("监控与通知", "Monitor & Alerts")
        case .mesh: return L("节点与组网", "Mesh")
        case .agent: return L("Agent 与 API", "Agent & API")
        case .catalog: return L("模型目录", "Models")
        }
    }

    var icon: String {
        switch self {
        case .general: return "gearshape"
        case .account: return "person.crop.circle"
        case .colab: return "cpu"
        case .monitor: return "bell.badge"
        case .mesh: return "point.3.connected.trianglepath.dotted"
        case .agent: return "terminal"
        case .catalog: return "square.stack.3d.up"
        }
    }
}

enum SettingsWindow {
    static let id = "settings"
}

struct SettingsMenuButton: View {
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        Button(L("设置…", "Settings…")) {
            openWindow(id: SettingsWindow.id)
        }
        .keyboardShortcut(",", modifiers: .command)
    }
}

extension StudioViewModel {
    static let gpuFallbackChainPresets = ["T4,L4", "G4,A100,L4", "H100,G4,A100", "G4,H100,A100,L4", "A100,L4,T4"]

    func effectiveGPUChainLabel(_ fallbackPreset: String) -> String {
        var chain = [wakeGPUChoice]
        for raw in fallbackPreset.split(separator: ",") {
            let gpu = raw.trimmingCharacters(in: .whitespaces).uppercased()
            if !gpu.isEmpty && !chain.contains(gpu) {
                chain.append(gpu)
            }
        }
        return chain.joined(separator: " → ")
    }

    var fallbackSummaryText: String {
        guard gpuFallbackEnabled else {
            return L("缺货回退：关闭，只试 \(wakeGPUChoice)", "Fallback: off, \(wakeGPUChoice) only")
        }
        let chain = effectiveGPUChainLabel(gpuFallbackChain)
        return L("缺货回退：\(chain)（仅即时唤醒）", "Fallback: \(chain) (wake only)")
    }

    var costGuardSummaryText: String {
        let month = String(format: "%.1f/%.0f CU", monthlyCUUsed, monthlyCUWarnThreshold)
        guard costGuardEnabled else {
            return L("费用保护：关闭 · 本月 \(month)", "Cost guard: off · month \(month)")
        }
        let cap = sessionCULimit > 0
            ? L("单次 \(Int(sessionCULimit))", "cap \(Int(sessionCULimit))")
            : L("单次不限", "no cap")
        let floor = balanceFloorCU > 0
            ? L("底线 \(Int(balanceFloorCU))", "floor \(Int(balanceFloorCU))")
            : L("无底线", "no floor")
        return L("费用保护：\(cap) · \(floor) · 本月 \(month)", "Cost guard: \(cap) · \(floor) · month \(month)")
    }

    var gatewayDisplayKey: String {
        apiKeyEnabled ? apiAccessKey : "sk-no-key-required"
    }

    var activeLLMRepoId: String {
        if selectedModelId == "qwen38_27b_gguf" { return "unsloth/Qwen3.8-27B-GGUF" }
        if selectedModelId == "qwen38_27b" { return "Qwen/Qwen3.8-27B" }
        if loadedModelIds.contains("qwen38_27b_gguf") && !loadedModelIds.contains("qwen38_27b") {
            return "unsloth/Qwen3.8-27B-GGUF"
        }
        return "Qwen/Qwen3.8-27B"
    }
}

// MARK: - 科研示例：源码仓库直接用 examples/，安装版复制一份到可编辑目录

enum QuickstartExamples {
    static let bundledItems = ["examples", "research_sdk.py", "GETTING_STARTED.md"]
    static let optionalBundledItems = ["GETTING_STARTED_CN.md"]

    static var userCopyDir: URL {
        LocalRuntimePaths.appSupportDir.appendingPathComponent("quickstart", isDirectory: true)
    }

    @MainActor
    static func reveal() {
        do {
            NSWorkspace.shared.activateFileViewerSelecting(try locate())
        } catch {
            let alert = NSAlert()
            alert.messageText = L("无法打开科研示例", "Cannot open the research examples")
            alert.informativeText = error.localizedDescription
            alert.runModal()
        }
    }

    static func locate() throws -> [URL] {
        let fm = FileManager.default
        if let repo = LocalRuntimePaths.repoRootIfPresent,
           fm.fileExists(atPath: repo.appendingPathComponent("examples").path) {
            return [repo.appendingPathComponent("examples"), repo.appendingPathComponent("GETTING_STARTED.md")]
        }
        let dest = userCopyDir
        try copyBundledItemsIfMissing(to: dest)
        return [dest.appendingPathComponent("examples"), dest.appendingPathComponent("GETTING_STARTED.md")]
    }

    static func copyBundledItemsIfMissing(to dest: URL) throws {
        let fm = FileManager.default
        guard let resources = Bundle.main.resourceURL,
              fm.fileExists(atPath: resources.appendingPathComponent("examples").path) else {
            throw QuickstartError.missingFromBundle(Bundle.main.bundlePath)
        }
        do {
            try fm.createDirectory(at: dest, withIntermediateDirectories: true)
            for name in bundledItems where !fm.fileExists(atPath: dest.appendingPathComponent(name).path) {
                try fm.copyItem(at: resources.appendingPathComponent(name), to: dest.appendingPathComponent(name))
            }
            for name in optionalBundledItems where !fm.fileExists(atPath: dest.appendingPathComponent(name).path) {
                let src = resources.appendingPathComponent(name)
                if fm.fileExists(atPath: src.path) {
                    try fm.copyItem(at: src, to: dest.appendingPathComponent(name))
                }
            }
        } catch {
            throw QuickstartError.copyFailed(dest.path, error.localizedDescription)
        }
    }
}

enum QuickstartError: LocalizedError {
    case missingFromBundle(String)
    case copyFailed(String, String)

    var errorDescription: String? {
        switch self {
        case .missingFromBundle(let appPath):
            return L(
                "App 包里没有 examples 目录（\(appPath)）。请用最新的 macos_app/build_macos_app.sh 重新构建，或直接使用源码仓库里的 examples/。",
                "The app bundle has no examples folder (\(appPath)). Rebuild with the latest macos_app/build_macos_app.sh, or use examples/ from the source repo."
            )
        case .copyFailed(let destPath, let reason):
            return L(
                "复制科研示例到 \(destPath) 失败：\(reason)。请检查这个目录的写权限，或删除它后再试一次。",
                "Copying the research examples to \(destPath) failed: \(reason). Check that the folder is writable, or delete it and try again."
            )
        }
    }
}

// MARK: - 窗口外壳与公共小部件

struct SettingsView: View {
    @ObservedObject var vm: StudioViewModel
    @ObservedObject var i18n = LanguageManager.shared

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 4) {
                ForEach(SettingsTab.allCases) { tab in
                    SettingsTabButton(tab: tab, isSelected: vm.settingsTab == tab) {
                        vm.settingsTab = tab
                    }
                }
            }
            .padding(.vertical, 8)
            .frame(maxWidth: .infinity)

            Divider()

            Group {
                switch vm.settingsTab {
                case .general: GeneralSettingsTab(vm: vm)
                case .account: AccountSettingsTab(vm: vm)
                case .colab: ColabSettingsTab(vm: vm)
                case .monitor: MonitorSettingsTab(vm: vm)
                case .mesh: MeshSettingsTab(vm: vm)
                case .agent: AgentSettingsTab(vm: vm)
                case .catalog: CatalogSettingsTab(vm: vm)
                }
            }
            .formStyle(.grouped)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .frame(width: 700, height: 690)
        .navigationTitle("\(L("设置", "Settings")) – \(vm.settingsTab.title)")
        .id(i18n.lang)
    }
}

struct SettingsTabButton: View {
    let tab: SettingsTab
    let isSelected: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            VStack(spacing: 3) {
                Image(systemName: tab.icon)
                    .font(.system(size: 17))
                    .frame(height: 20)
                Text(tab.title)
                    .font(.system(size: 11, weight: isSelected ? .semibold : .regular))
                    .lineLimit(1)
                    .minimumScaleFactor(0.85)
            }
            .foregroundStyle(isSelected ? Color.accentColor : Color.secondary)
            .frame(width: 92, height: 48)
            .background(
                RoundedRectangle(cornerRadius: 7)
                    .fill(isSelected ? Color.primary.opacity(0.07) : Color.clear)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier("settings.tab.\(tab.rawValue)")
        .accessibilityLabel(tab.title)
        .accessibilityAddTraits(isSelected ? .isSelected : [])
    }
}

struct SettingsFootnote: View {
    let text: String

    init(_ text: String) {
        self.text = text
    }

    var body: some View {
        Text(text)
            .font(.caption)
            .foregroundStyle(.secondary)
            .fixedSize(horizontal: false, vertical: true)
    }
}

struct CopyButton: View {
    let title: String
    let text: String
    @State private var copied = false

    var body: some View {
        Button(copied ? L("已复制", "Copied") : title) {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
            copied = true
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                copied = false
            }
        }
    }
}

struct OAuthCodeInputRow: View {
    @ObservedObject var vm: StudioViewModel

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                TextField(
                    L("授权码", "Auth Code"),
                    text: $vm.oauthCodeText,
                    prompt: Text(L("粘贴浏览器显示的授权码或回调链接", "Paste auth code or callback URL from browser"))
                )
                .textFieldStyle(.roundedBorder)
                .labelsHidden()
                .disabled(vm.isSubmittingOAuthCode)
                .onSubmit { Task { await vm.submitGoogleOAuthCode() } }
                .accessibilityIdentifier("colab.oauthCodeField")
                Button(vm.isSubmittingOAuthCode ? L("验证中…", "Verifying…") : L("确认", "Confirm")) {
                    Task { await vm.submitGoogleOAuthCode() }
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.small)
                .disabled(vm.isSubmittingOAuthCode || vm.oauthCodeText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                Button(L("取消", "Cancel")) {
                    vm.showOAuthCodeInput = false
                    vm.oauthCodeText = ""
                    vm.oauthErrorMessage = ""
                }
                .controlSize(.small)
                .disabled(vm.isSubmittingOAuthCode)
            }
            if !vm.oauthErrorMessage.isEmpty {
                Text(vm.oauthErrorMessage)
                    .font(.caption2)
                    .foregroundStyle(.red)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
        }
    }
}

// MARK: - 通用

struct GeneralSettingsTab: View {
    @ObservedObject var vm: StudioViewModel
    @ObservedObject var i18n = LanguageManager.shared

    var body: some View {
        Form {
            Section {
                Picker(L("工作区模式", "Workspace mode"), selection: $vm.centerWorkspaceMode) {
                    Text(L("科研驾驶舱（默认）", "Research Cockpit (Default)")).tag(CenterWorkspaceMode.research)
                    Text(L("创作模式（多模态画布）", "Creative Studio (Multimodal)")).tag(CenterWorkspaceMode.creative)
                }
                .pickerStyle(.radioGroup)
                .accessibilityIdentifier("workspace.modePicker")
            } header: {
                Text(L("工作区", "Workspace"))
            } footer: {
                SettingsFootnote(L(
                    "科研驾驶舱提供实验追踪、实时曲线、假设笔记与 PDF/Markdown 文献阅读器；创作模式提供提示词与图/视频/ComfyUI 交互画布。模型中心（HuggingFace & 魔搭社区）在两种模式下均可从左侧边栏直接打开。快捷键 ⌘⇧M。",
                    "Research Cockpit offers experiment tracking, live charts, notes and PDF/Markdown reader; Creative Studio provides multimodal prompt & ComfyUI canvas. Model Hub (HF & ModelScope) is always available from the left rail. Shortcut: ⌘⇧M."
                ))
            }

            Section {
                Picker(L("界面语言", "Language"), selection: $i18n.lang) {
                    Text("简体中文").tag(AppLanguage.zh)
                    Text("English").tag(AppLanguage.en)
                }
                .accessibilityIdentifier("settings.languagePicker")
            } footer: {
                SettingsFootnote(L("随时可以按 ⌘⇧L 切换。", "Press ⌘⇧L to switch at any time."))
            }

            Section {
                Toggle(L("顶栏显示环境速览徽章（CUDA / Torch / Python）", "Top-bar compact environment badges (CUDA / Torch / Python)"), isOn: $vm.showTopBarEnvBadges)
                    .accessibilityIdentifier("settings.env.topBarBadgesToggle")
                Toggle(L("左侧栏显示「运行环境与库版本」折叠卡", "Show collapsible Runtime & Libraries card in sidebar"), isOn: $vm.showSidebarEnvCard)
                    .accessibilityIdentifier("settings.env.sidebarCardToggle")
                Toggle(L("显示硬件与驱动扩展信息（Driver / Compute Cap / BF16·FP8 / OS）", "Show extended hardware info (Driver / Compute Cap / BF16·FP8 / OS)"), isOn: $vm.showEnvHardwareExtended)
                Toggle(L("显示深度学习核心框架（Python / CUDA / PyTorch / Triton / FlashAttn）", "Show core ML stack (Python / CUDA / PyTorch / Triton / FlashAttn)"), isOn: $vm.showEnvCoreFrameworks)
                Toggle(L("显示 AI 生态常用库（transformers / diffusers / vLLM / peft / modelscope 等）", "Show AI ecosystem libraries (transformers / diffusers / vLLM / peft / modelscope)"), isOn: $vm.showEnvEcosystemLibs)
                Toggle(L("连接实例时自动在运行日志记录环境快照", "Log environment summary on connect"), isOn: $vm.logEnvSummaryOnConnect)

                TextField(
                    L("自定义监测库", "Custom packages"),
                    text: $vm.customEnvPackages,
                    prompt: Text(L("逗号分隔，如 trl, verl, ray, wandb", "Comma-separated, e.g. trl, verl, ray, wandb"))
                )
                .font(.system(size: 12, design: .monospaced))

                HStack {
                    Spacer()
                    Button(L("立即刷新远端环境探测", "Re-probe Remote Environment")) {
                        Task { await vm.refreshActiveBackendEnv(force: true) }
                    }
                    .controlSize(.small)
                    .disabled(!(vm.computeBackend == .ssh ? vm.sshConnected : vm.isColabEnvAvailable))
                }
            } header: {
                Text(L("可选信息显示（CUDA 与库版本）", "Optional Environment & Library Display"))
            } footer: {
                SettingsFootnote(L(
                    "仅在连接实例、切换 Conda 环境或手动刷新时探测一次（基于 importlib.metadata，不加载 PyTorch，不拖慢轮询速度）。关闭全部开关后界面保持零干扰。",
                    "Probed once on connect, Conda switch, or manual refresh (via importlib.metadata without importing PyTorch, zero impact on polling)."
                ))
            }

            Section {
                Toggle(L("录屏 / 截图打码", "Redact for recordings & screenshots"), isOn: $vm.maskServerURL)
                    .accessibilityIdentifier("colab.serverURLMaskToggle")
            } header: {
                Text(L("隐私", "Privacy"))
            } footer: {
                SettingsFootnote(L(
                    "开启后，服务地址和 Google 账号邮箱在界面上会打码（也可直接点击最左侧竖栏底部的眼睛图标一键切换）。",
                    "Masks server URLs and Google account emails in the UI (also toggleable from the eye button at the bottom of the left rail)."
                ))
            }

            Section {
                LabeledContent(L("科研示例与上手指南", "Research examples & guide")) {
                    Button(L("在 Finder 中显示", "Show in Finder")) {
                        QuickstartExamples.reveal()
                    }
                    .accessibilityIdentifier("settings.openExamplesButton")
                }
            } header: {
                Text(L("上手", "Getting Started"))
            } footer: {
                SettingsFootnote(L(
                    "四个能在 Colab T4 上跑通的论文复现案例（ResNet、PPO、FlashAttention、LoRA），附一键脚本 colab.sh 和上手指南 GETTING_STARTED.md。菜单「帮助 → 打开科研示例」也能打开。",
                    "Four paper reproductions that run on a Colab T4 (ResNet, PPO, FlashAttention, LoRA), with the colab.sh helper and GETTING_STARTED.md. Also under Help → Open Research Examples."
                ))
            }
        }
    }
}

// MARK: - 账号

struct AccountSettingsTab: View {
    @ObservedObject var vm: StudioViewModel

    var body: some View {
        Form {
            currentAccountSection
            if vm.cliLoggedIn {
                savedAccountsSection
            }
            Section {
                SecureField("HF Token", text: $vm.hfToken, prompt: Text("hf_xxxxxxxxxxxxxxxx"))
                    .accessibilityIdentifier("settings.account.hfTokenField")
                HStack(spacing: 6) {
                    TextField(
                        L("镜像地址 (HF_ENDPOINT)", "Mirror (HF_ENDPOINT)"),
                        text: $vm.hfMirrorURL,
                        prompt: Text("https://hf-mirror.com（留空默认官方 + 自动回退）")
                    )
                    .font(.system(size: 11.5, design: .monospaced))
                    Button("hf-mirror") {
                        vm.hfMirrorURL = "https://hf-mirror.com"
                    }
                    .controlSize(.small)
                    if !vm.hfMirrorURL.isEmpty {
                        Button(L("清除", "Clear")) {
                            vm.hfMirrorURL = ""
                        }
                        .controlSize(.small)
                    }
                }
            } header: {
                Text("Hugging Face")
            } footer: {
                SettingsFootnote(L(
                    "Token 加密存于 macOS 钥匙串，用于高速下载与访问受限仓库；国内 SSH 机器可填 hf-mirror 镜像加速。",
                    "Token is stored in macOS Keychain for faster downloads & gated repos. Set a custom HF_ENDPOINT mirror for domestic SSH hosts."
                ))
            }

            Section {
                HStack(spacing: 8) {
                    SecureField("ModelScope Token", text: $vm.modelScopeToken, prompt: Text(L("可选，用于拉取私有/受限魔搭模型", "Optional, for gated/private ModelScope repos")))
                        .accessibilityIdentifier("settings.account.msTokenField")
                    Button(L("获取 Token", "Get Token")) {
                        if let u = URL(string: "https://modelscope.cn/my/myaccesstoken") {
                            NSWorkspace.shared.open(u)
                        }
                    }
                    .controlSize(.small)
                }
            } header: {
                Text(L("魔搭社区 (ModelScope)", "ModelScope"))
            } footer: {
                SettingsFootnote(L(
                    "公开魔搭模型无需 Token 即可直接检索与高速拉取；填入 Token（加密存于钥匙串）后可访问需要授权的仓库。",
                    "Public ModelScope models work without a token; add a Keychain-stored token to download gated or private repos."
                ))
            }
        }
        .task {
            guard vm.cliLoggedIn, !vm.isRefreshingMultiAccounts else { return }
            await vm.refreshMultiAccountDashboard(queryLiveBalances: true)
        }
    }

    var currentAccountSection: some View {
        Section {
            LabeledContent(L("当前账号", "Current account")) {
                Text(vm.displayAccountLabel)
                    .foregroundStyle(vm.cliLoggedIn ? Color.green : Color.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
            if vm.showOAuthCodeInput {
                OAuthCodeInputRow(vm: vm)
            }
            HStack {
                if vm.cliLoggedIn {
                    Button(vm.isStartingOAuth ? L("打开授权页…", "Opening…") : L("添加 / 切换其他账号…", "Add / Switch Account…")) {
                        Task { await vm.startGoogleOAuthLogin(switchingAccount: true) }
                    }
                    .disabled(vm.isStartingOAuth)
                    .accessibilityIdentifier("settings.account.addButton")
                    Spacer()
                    Button(L("退出当前账号", "Sign Out"), role: .destructive) {
                        Task { await vm.logoutGoogleAccount() }
                    }
                    .accessibilityIdentifier("settings.account.signOutButton")
                } else {
                    Button(vm.isStartingOAuth ? L("打开授权页…", "Opening…") : L("绑定 Google 账号", "Bind Google Account")) {
                        Task { await vm.startGoogleOAuthLogin() }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(vm.isStartingOAuth)
                    .accessibilityIdentifier("settings.account.bindButton")
                }
            }
        } header: {
            Text("Google")
        } footer: {
            SettingsFootnote(L(
                "用开通了 Colab Pro 或 AI Ultra 的 Google 账号授权。授权过的账号凭证加密备份在 macOS 钥匙串里，可以一键切换。",
                "Authorize a Google account with Colab Pro or AI Ultra. Authorized credentials are backed up in the macOS Keychain for one-click switching."
            ))
        }
    }

    var savedAccountsSection: some View {
        Section {
            LabeledContent(L("全部账号总余额", "Combined balance")) {
                HStack(spacing: 8) {
                    Text(String(format: "%.2f CU", vm.totalMultiAccountCU))
                        .monospacedDigit()
                    Button {
                        Task { await vm.refreshMultiAccountDashboard(queryLiveBalances: true) }
                    } label: {
                        if vm.isRefreshingMultiAccounts {
                            ProgressView().controlSize(.small)
                        } else {
                            Label(L("刷新全部余额", "Refresh All"), systemImage: "arrow.clockwise")
                        }
                    }
                    .controlSize(.small)
                    .disabled(vm.isRefreshingMultiAccounts)
                    .accessibilityIdentifier("settings.account.refreshAllButton")
                }
            }
            LabeledContent(L("全局实时消耗", "Global burn rate")) {
                Text(String(
                    format: L("%.2f CU/h · %d 台实例", "%.2f CU/h · %d VMs"),
                    vm.totalMultiAccountBurnRate, vm.totalMultiAccountActiveVMs
                ))
                .monospacedDigit()
                .foregroundStyle(vm.totalMultiAccountBurnRate > 0 ? Color.orange : Color.primary)
            }
            if vm.savedGoogleAccounts.isEmpty {
                Text(L("还没有保存的账号。", "No saved accounts yet."))
                    .foregroundStyle(.secondary)
            } else {
                ForEach(vm.savedGoogleAccounts) { acct in
                    SavedAccountRow(vm: vm, account: acct)
                }
            }
        } header: {
            Text(L("已保存账号（\(vm.savedGoogleAccounts.count)）", "Saved accounts (\(vm.savedGoogleAccounts.count))"))
        }
    }
}

struct SavedAccountRow: View {
    @ObservedObject var vm: StudioViewModel
    let account: GoogleAccountBalanceItem

    var isCurrent: Bool {
        account.active == true || account.email.lowercased() == vm.accountEmail.lowercased()
    }

    var detailText: String {
        if let err = account.error, !err.isEmpty {
            return "⚠️ \(err)"
        }
        let bal = account.paid_balance ?? 0.0
        return String(
            format: L(
                "余额 %.2f CU（约 G4 %.1fh / A100 %.1fh）· 速率 %.2f CU/h · %d 台实例",
                "Balance %.2f CU (~%.1fh G4 / %.1fh A100) · %.2f CU/h · %d VMs"
            ),
            bal, bal / 10.05, bal / 5.37, account.burn_rate_hourly ?? 0.0, account.active_assignments ?? 0
        )
    }

    var body: some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(vm.maskedEmail(account.email))
                        .font(.system(size: 12.5, weight: .semibold))
                    if isCurrent {
                        Text(L("当前使用", "Active"))
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(Capsule().fill(Color.green))
                    }
                }
                Text(detailText)
                    .font(.caption)
                    .foregroundStyle(account.error?.isEmpty == false ? Color.orange : Color.secondary)
                    .monospacedDigit()
            }
            Spacer()
            if !isCurrent {
                Button(L("切换使用", "Switch")) {
                    Task { await vm.switchToSavedGoogleAccount(account.email) }
                }
                .controlSize(.small)
            }
            Button(role: .destructive) {
                Task { await vm.removeSavedGoogleAccount(account.email) }
            } label: {
                Image(systemName: "trash")
            }
            .buttonStyle(.borderless)
            .help(L("从已保存账号和钥匙串中移除", "Remove from saved accounts & Keychain"))
            .accessibilityLabel(L("移除账号 \(vm.maskedEmail(account.email))", "Remove account \(vm.maskedEmail(account.email))"))
        }
        .padding(.vertical, 2)
    }
}

// MARK: - Colab

struct ColabSettingsTab: View {
    @ObservedObject var vm: StudioViewModel

    var body: some View {
        Form {
            fallbackSection
            queueSection
            costGuardSection
            ColabServerSection(vm: vm)
            PortForwardSettingsSection(vm: vm)
        }
    }

    var fallbackSection: some View {
        Section {
            Toggle(L("缺货时自动降级回退其他机型", "Auto-fallback to other GPUs when out of stock"), isOn: $vm.gpuFallbackEnabled)
                .accessibilityIdentifier("colab.fallbackToggle")
            Picker(L("回退顺序", "Fallback order"), selection: $vm.gpuFallbackChain) {
                ForEach(StudioViewModel.gpuFallbackChainPresets, id: \.self) { preset in
                    Text(vm.effectiveGPUChainLabel(preset)).tag(preset)
                }
            }
            .disabled(!vm.gpuFallbackEnabled)
            .accessibilityIdentifier("colab.fallbackChainPicker")
        } header: {
            Text(L("缺货降级回退（仅即时唤醒）", "Out-of-Stock Fallback (Immediate Wake Only)"))
        } footer: {
            SettingsFootnote(L(
                "仅对「唤醒实例并部署」生效：先试左栏选中的 \(vm.wakeGPUChoice)，缺货时按此顺序单轮依次尝试；若只想死等某一款显卡，请使用下方的「单机型持续排队」。",
                "Applies only to immediate 'Wake & Deploy': tries \(vm.wakeGPUChoice) first, then falls back in this order for a single pass. To wait exclusively for one GPU without downgrading, use Single-GPU Queue below."
            ))
        }
    }

    var queueSection: some View {
        Section {
            Picker(L("尝试间隔", "Retry interval"), selection: $vm.colabQueueIntervalSec) {
                Text("15s").tag(15)
                Text("30s").tag(30)
                Text("60s").tag(60)
                Text("120s").tag(120)
            }
            .accessibilityIdentifier("colab.queueIntervalPicker")

            Picker(L("最长等待", "Max wait"), selection: $vm.colabQueueMaxWaitMinutes) {
                Text(L("15 分钟", "15 min")).tag(15)
                Text(L("30 分钟", "30 min")).tag(30)
                Text(L("1 小时", "1 hour")).tag(60)
                Text(L("2 小时", "2 hours")).tag(120)
                Text(L("不限", "Unlimited")).tag(0)
            }
            .accessibilityIdentifier("colab.queueMaxWaitPicker")

            Picker(L("抢到后模式", "Post-acquire mode"), selection: $vm.colabQueueDeployMode) {
                Text(L("完整服务 (app.py)", "Full Server (app.py)")).tag("app")
                Text(L("纯算力裸机 (Bare)", "Bare Compute Runtime")).tag("bare")
            }
            .accessibilityIdentifier("colab.queueDeployModePicker")

            Toggle(
                L("默认排队前释放其他旧实例以腾出并发配额", "Release existing non-matching runtimes before queueing by default"),
                isOn: $vm.colabQueueReleaseExistingDefault
            )
            .accessibilityIdentifier("colab.queueReleaseExistingDefaultToggle")
        } header: {
            Text(L("单机型持续排队（不降级）", "Single-GPU Continuous Queue (No Fallback)"))
        } footer: {
            SettingsFootnote(L(
                "默认关闭「释放旧实例」，绝不未经确认强杀正在运行任务的机器；若排队中遇到 HTTP 412 并发配额受限，排队面板会实时提醒并提供一键释放旧实例继续排队。",
                "Off by default so running jobs are never killed unexpectedly. If HTTP 412 concurrency limit occurs while queueing, the live queue panel will alert you and offer a 1-click release option."
            ))
        }
    }

    var costGuardSection: some View {
        Section {
            Picker(L("闲置自动释放", "Idle auto-release"), selection: Binding(
                get: { vm.idleTimeoutMinutes },
                set: { newVal in Task { await vm.updateIdleTimeoutConfig(newVal) } }
            )) {
                Text(L("15 分钟", "15 min")).tag(15)
                Text(L("30 分钟", "30 min")).tag(30)
                Text(L("60 分钟", "60 min")).tag(60)
                Text(L("关闭", "Off")).tag(0)
            }
            .accessibilityIdentifier("colab.idleTimeoutPicker")
            Toggle(L("单次会话 CU 上限", "Session CU cap"), isOn: $vm.costGuardEnabled)
                .accessibilityIdentifier("colab.costGuardToggle")
            Picker(L("单次上限", "Cap per session"), selection: $vm.sessionCULimit) {
                Text(L("关闭", "Off")).tag(0.0)
                ForEach([15.0, 30.0, 50.0, 100.0], id: \.self) { cap in
                    Text("\(Int(cap)) CU").tag(cap)
                }
            }
            .disabled(!vm.costGuardEnabled)
            .accessibilityIdentifier("colab.sessionCapPicker")
            Picker(L("账户余额底线", "Balance floor"), selection: $vm.balanceFloorCU) {
                Text(L("关闭", "Off")).tag(0.0)
                ForEach([20.0, 50.0, 100.0, 200.0], id: \.self) { floor in
                    Text("\(Int(floor)) CU").tag(floor)
                }
            }
            .disabled(!vm.costGuardEnabled)
            .accessibilityIdentifier("colab.balanceFloorPicker")
            LabeledContent(L("本月已耗", "Used this month")) {
                Text(String(format: "%.1f CU", vm.monthlyCUUsed))
                    .monospacedDigit()
                    .foregroundStyle(vm.monthlyCUUsed >= vm.monthlyCUWarnThreshold ? Color.orange : Color.primary)
            }
            Picker(L("本月预警线", "Monthly warning"), selection: $vm.monthlyCUWarnThreshold) {
                ForEach([800.0, 1500.0, 1800.0, 2000.0], id: \.self) { line in
                    Text("\(Int(line)) CU").tag(line)
                }
            }
            .accessibilityIdentifier("colab.monthlyWarnPicker")
            Label(
                vm.remoteCostGuardActive
                    ? L("云端 Runtime 双保险已激活，Mac 休眠或断网也会止损", "Runtime-side guard active, survives Mac sleep or disconnect")
                    : L("开启后，唤醒实例时会在云端 Runtime 部署独立的止损守护", "When on, waking deploys an independent guard on the runtime"),
                systemImage: vm.remoteCostGuardActive ? "checkmark.shield.fill" : "shield.lefthalf.filled"
            )
            .font(.caption)
            .foregroundStyle(vm.remoteCostGuardActive ? Color.green : Color.secondary)
        } header: {
            Text(L("费用保护", "Cost Guard"))
        } footer: {
            SettingsFootnote(L(
                "闲置看门狗在没有任务时按时释放实例，防止忘关机。单次上限和余额底线是唤醒时一并下发的硬上限。",
                "The idle watchdog releases an unused runtime on time. The session cap and balance floor are hard limits sent along when you wake."
            ))
        }
    }
}

struct ColabServerSection: View {
    @ObservedObject var vm: StudioViewModel

    var body: some View {
        Section {
            Group {
                if vm.maskServerURL {
                    SecureField(
                        L("服务地址", "Server URL"),
                        text: $vm.colabServerURL,
                        prompt: Text(L("已开启打码保护", "URL redacted"))
                    )
                } else {
                    TextField(
                        L("服务地址", "Server URL"),
                        text: $vm.colabServerURL,
                        prompt: Text("https://xxxx.gradio.live")
                    )
                }
            }
            .font(.system(size: 12, design: .monospaced))
            .onSubmit { Task { await vm.checkColabStatus() } }
            .accessibilityIdentifier("colab.serverURLField")
            .accessibilityLabel(L("Colab 服务地址（Gradio URL）", "Colab server URL (Gradio)"))
            LabeledContent(L("用户名", "Username"), value: "epochdesk")
            LabeledContent(L("管理密码", "Admin password")) {
                HStack(spacing: 6) {
                    SecureField(L("管理密码", "Admin password"), text: $vm.adminPassword)
                        .labelsHidden()
                        .accessibilityIdentifier("colab.adminPasswordField")
                        .accessibilityLabel(L("管理密码", "Admin password"))
                    CopyButton(title: L("复制密码", "Copy"), text: vm.adminPassword)
                        .accessibilityIdentifier("colab.copyPasswordButton")
                }
            }
        } header: {
            Text(L("服务地址（创作模式）", "Server (Creative mode)"))
        } footer: {
            SettingsFootnote(L(
                "点「唤醒实例并部署」会自动填好。自己运行 Colab 笔记本时，把输出的 gradio 地址粘到这里按回车即可连接。在浏览器里打开 Gradio 或 ComfyUI 时用这组用户名和密码登录。",
                "Filled in automatically by Wake & Deploy. If you run the Colab notebook yourself, paste its gradio URL here and press Return to connect. Use this username and password to sign in to Gradio or ComfyUI in the browser."
            ))
        }
    }
}

struct PortForwardSettingsSection: View {
    @ObservedObject var vm: StudioViewModel
    @State private var newLabel = ""
    @State private var newLocalPort = ""
    @State private var newRemotePort = ""

    var newPorts: (local: Int, remote: Int)? {
        guard let local = Int(newLocalPort.trimmingCharacters(in: .whitespaces)),
              let remote = Int(newRemotePort.trimmingCharacters(in: .whitespaces)) else { return nil }
        return (local, remote)
    }

    var body: some View {
        Section {
            Toggle(L("优先本地 SSH 转发（免公网）", "Prefer local SSH forward (no public tunnel)"), isOn: $vm.preferLocalSSHForward)
                .accessibilityIdentifier("colab.preferLocalSSHForwardToggle")
            HStack(spacing: 8) {
                Button {
                    Task {
                        if vm.portForwardRunning {
                            vm.stopPortForwarding()
                        } else {
                            await vm.startPortForwarding(switchServerURLToLocal: vm.preferLocalSSHForward)
                        }
                    }
                } label: {
                    Label(
                        vm.portForwardRunning ? L("停止转发", "Stop Forward") : L("启动 SSH 转发", "Start SSH Forward"),
                        systemImage: vm.portForwardRunning ? "stop.circle.fill" : "lock.shield.fill"
                    )
                }
                .buttonStyle(.borderedProminent)
                .tint(vm.portForwardRunning ? .red : .accentColor)
                .accessibilityIdentifier("colab.portForwardButton")
                Text(vm.portForwardStatusText)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.tail)
            }
            ForEach(vm.portForwardRules) { rule in
                PortForwardRuleRow(vm: vm, rule: rule)
            }
            HStack(spacing: 6) {
                TextField(L("名称", "Name"), text: $newLabel, prompt: Text(L("新规则名称", "New rule name")))
                    .labelsHidden()
                    .textFieldStyle(.roundedBorder)
                    .accessibilityIdentifier("colab.newRuleNameField")
                TextField(L("本地端口", "Local port"), text: $newLocalPort, prompt: Text(L("本地端口", "Local")))
                    .labelsHidden()
                    .textFieldStyle(.roundedBorder)
                    .font(.system(size: 12, design: .monospaced))
                    .frame(width: 80)
                    .accessibilityIdentifier("colab.newRuleLocalPortField")
                TextField(L("远端端口", "Remote port"), text: $newRemotePort, prompt: Text(L("远端端口", "Remote")))
                    .labelsHidden()
                    .textFieldStyle(.roundedBorder)
                    .font(.system(size: 12, design: .monospaced))
                    .frame(width: 80)
                    .accessibilityIdentifier("colab.newRuleRemotePortField")
                Button(L("添加规则", "Add Rule")) {
                    guard let ports = newPorts else { return }
                    vm.addPortForwardRule(label: newLabel, localPort: ports.local, remotePort: ports.remote)
                    newLabel = ""
                    newLocalPort = ""
                    newRemotePort = ""
                }
                .disabled(newPorts == nil)
                .accessibilityIdentifier("colab.addPortForwardRuleButton")
            }
        } header: {
            Text(L("SSH 端口转发", "SSH Port Forwarding"))
        } footer: {
            SettingsFootnote(L(
                "把 Colab 上的端口经 SSH 映射到本机 127.0.0.1，不走公网隧道。勾选的规则在启动转发时一起建立；运行中左栏会显示「端口转发中」和停止按钮。",
                "Maps Colab ports to 127.0.0.1 on this Mac over SSH, without a public tunnel. Checked rules start together; while running, the sidebar shows a stop button."
            ))
        }
    }
}

struct PortForwardRuleRow: View {
    @ObservedObject var vm: StudioViewModel
    let rule: PortForwardRule

    var body: some View {
        HStack(spacing: 6) {
            Toggle(rule.label, isOn: Binding(
                get: { rule.enabled },
                set: { _ in vm.togglePortForwardRule(rule) }
            ))
            .toggleStyle(.checkbox)
            Spacer()
            Text(verbatim: "127.0.0.1:\(rule.localPort) → :\(rule.remotePort)")
                .font(.system(size: 11, design: .monospaced))
                .foregroundStyle(.secondary)
            if vm.portForwardRunning && rule.enabled {
                Button(L("在中栏打开", "Open in Tab")) {
                    vm.openResearchTab(title: rule.label, url: rule.localURLString)
                }
                .controlSize(.small)
                .help(L("在中间科研驾驶舱多标签中打开 \(rule.localURLString)", "Open \(rule.localURLString) in a Research Cockpit tab"))
                Button {
                    if let url = URL(string: rule.localURLString) {
                        NSWorkspace.shared.open(url)
                    }
                } label: {
                    Image(systemName: "arrow.up.forward.square")
                }
                .buttonStyle(.borderless)
                .help(rule.localURLString)
                .accessibilityLabel(L("在浏览器打开 \(rule.label)", "Open \(rule.label) in browser"))
            }
            Button {
                vm.removePortForwardRule(rule)
            } label: {
                Image(systemName: "trash")
                    .foregroundStyle(.secondary)
            }
            .buttonStyle(.borderless)
            .help(L("删除这条规则", "Delete this rule"))
            .accessibilityLabel(L("删除规则 \(rule.label)", "Delete rule \(rule.label)"))
        }
    }
}

// MARK: - Agent 与 API

struct AgentSettingsTab: View {
    @ObservedObject var vm: StudioViewModel
    @State private var skillInstallResult = ""

    var localProxyEnv: String {
        """
        export ANTHROPIC_BASE_URL="\(vm.localGatewayBaseURL)"
        export ANTHROPIC_API_KEY="\(vm.gatewayDisplayKey)"
        export ANTHROPIC_MODEL="\(vm.activeLLMRepoId)"
        """
    }

    var body: some View {
        Form {
            mcpSection
            localProxySection
        }
    }

    var mcpSection: some View {
        Section {
            ScrollView([.horizontal, .vertical]) {
                Text(vm.mcpClientConfigJSON)
                    .font(.system(size: 11, design: .monospaced))
                    .textSelection(.enabled)
                    .padding(8)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .frame(height: 150)
            .background(RoundedRectangle(cornerRadius: 6).fill(Color.primary.opacity(0.05)))
            .accessibilityIdentifier("settings.agent.mcpConfigText")
            HStack(spacing: 8) {
                CopyButton(title: L("复制 MCP JSON 配置", "Copy MCP JSON"), text: vm.mcpClientConfigJSON)
                    .buttonStyle(.borderedProminent)
                    .accessibilityIdentifier("settings.agent.copyMCPButton")
                Button(L("安装 Agent Skill (~/.claude)", "Install Agent Skill")) {
                    vm.installAgentSkillToClaude()
                    skillInstallResult = vm.statusMessage
                }
                .help(L("把 EpochDesk GPU 调度 Skill 写入 ~/.claude/skills/epochdesk-gpu/SKILL.md", "Writes the EpochDesk GPU skill to ~/.claude/skills/epochdesk-gpu/SKILL.md"))
                .accessibilityIdentifier("settings.agent.installSkillButton")
                CopyButton(title: L("复制 Skill 模板", "Copy Skill MD"), text: vm.agentSkillMarkdown)
                    .accessibilityIdentifier("settings.agent.copySkillButton")
            }
            if !skillInstallResult.isEmpty {
                Text(skillInstallResult)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
                    .accessibilityIdentifier("settings.agent.skillInstallResult")
            }
        } header: {
            Text(L("MCP 与 Agent Skill", "MCP & Agent Skill"))
        } footer: {
            SettingsFootnote(L(
                "把这段 JSON 粘进 Claude Code、Cursor 或 Codex 的 MCP 配置，Agent 就能唤醒和释放 GPU、在 Colab 上执行命令、收发文件、切换账号，还能查询科研驾驶舱里的实验。",
                "Paste this JSON into the MCP config of Claude Code, Cursor or Codex. The agent can then wake and release GPUs, run commands on Colab, move files, switch accounts and query experiments in the Research Cockpit."
            ))
        }
    }

    var localProxySection: some View {
        Section {
            HStack(spacing: 8) {
                Circle()
                    .fill(vm.localGatewayRunning ? Color.green : Color.secondary.opacity(0.45))
                    .frame(width: 7, height: 7)
                Text(vm.localGatewayStatusText)
                    .foregroundStyle(vm.localGatewayRunning ? Color.primary : Color.secondary)
                    .lineLimit(1)
                Spacer()
                Button {
                    Task {
                        if vm.localGatewayRunning {
                            vm.stopLocalGateway()
                        } else {
                            await vm.startLocalGateway()
                        }
                    }
                } label: {
                    Label(
                        vm.localGatewayRunning ? L("停止本地代理", "Stop Proxy") : L("启动本地代理", "Start Proxy"),
                        systemImage: vm.localGatewayRunning ? "stop.circle.fill" : "play.circle.fill"
                    )
                }
                .buttonStyle(.borderedProminent)
                .tint(vm.localGatewayRunning ? .red : .accentColor)
                .accessibilityIdentifier("settings.agent.localProxyButton")
            }
            Picker(L("空闲释放", "Idle release"), selection: $vm.localGatewayIdleMinutes) {
                Text(L("10 分钟", "10 min")).tag(10)
                Text(L("20 分钟", "20 min")).tag(20)
                Text(L("30 分钟", "30 min")).tag(30)
                Text(L("关闭", "Off")).tag(0)
            }
            .accessibilityIdentifier("settings.agent.proxyIdlePicker")
            SettingsEndpointRow(label: "OpenAI", value: "\(vm.localGatewayBaseURL)/v1")
            SettingsEndpointRow(label: "Anthropic", value: vm.localGatewayBaseURL)
            SettingsEndpointRow(label: "ComfyUI", value: vm.comfyGatewayBaseURL)
            CopyButton(title: L("复制本地 Claude Code 环境变量", "Copy Local Proxy Env"), text: localProxyEnv)
                .accessibilityIdentifier("settings.agent.copyProxyEnvButton")
        } header: {
            Text(L("本地按需冷启动代理", "On-Demand Local Proxy"))
        } footer: {
            SettingsFootnote(L(
                "OpenAI / Anthropic 请求打到本机代理时自动唤醒 Colab GPU（支持缺货回退）并转发流式响应，空闲超时后自动释放实例。",
                "Requests to this local proxy wake a Colab GPU on demand (with fallback), stream the response back, and release the runtime after the idle timeout."
            ))
        }
    }
}

struct SettingsEndpointRow: View {
    let label: String
    let value: String

    var body: some View {
        LabeledContent(label) {
            HStack(spacing: 8) {
                Text(value)
                    .font(.system(size: 11.5, design: .monospaced))
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .textSelection(.enabled)
                CopyButton(title: L("复制", "Copy"), text: value)
                    .controlSize(.small)
                    .accessibilityLabel(L("复制 \(label) 地址", "Copy \(label) URL"))
                    .accessibilityIdentifier("settings.agent.copyEndpoint.\(label.lowercased())")
            }
        }
    }
}

// MARK: - 模型目录

struct CatalogSettingsTab: View {
    @ObservedObject var vm: StudioViewModel
    @State private var confirmRestore = false

    var body: some View {
        Form {
            Section {
                LabeledContent(L("配置目录", "Folder")) {
                    Text(CatalogConfigStore.userConfigDir.path)
                        .font(.system(size: 11, design: .monospaced))
                        .lineLimit(1)
                        .truncationMode(.middle)
                        .textSelection(.enabled)
                }
                LabeledContent(L("已加载", "Loaded")) {
                    Text(L(
                        "\(vm.allAvailableModels.count) 个模型 · \(vm.comfyPresetPacks.count) 套 ComfyUI 工作流",
                        "\(vm.allAvailableModels.count) models · \(vm.comfyPresetPacks.count) ComfyUI packs"
                    ))
                    .monospacedDigit()
                }
                HStack(spacing: 8) {
                    Button(L("在 Finder 中打开", "Show in Finder")) {
                        vm.openExternalCatalogFolder()
                    }
                    .accessibilityIdentifier("settings.catalog.openFolderButton")
                    Button(L("热重载", "Reload")) {
                        vm.reloadExternalCatalogs()
                    }
                    .accessibilityIdentifier("settings.catalog.reloadButton")
                    Spacer()
                    Button(L("恢复默认模型清单…", "Restore Defaults…"), role: .destructive) {
                        confirmRestore = true
                    }
                    .accessibilityIdentifier("settings.catalog.resetButton")
                    .confirmationDialog(
                        L("用内置清单覆盖 models.json？", "Overwrite models.json with the built-in list?"),
                        isPresented: $confirmRestore
                    ) {
                        Button(L("覆盖并恢复默认", "Overwrite and Restore"), role: .destructive) {
                            vm.restoreDefaultCatalogModels()
                        }
                        .accessibilityIdentifier("settings.catalog.confirmResetButton")
                        Button(L("取消", "Cancel"), role: .cancel) {}
                    } message: {
                        Text(L("你自己加的模型会从清单里移除，这一步不能撤销。", "Models you added will be removed from the list. This cannot be undone."))
                    }
                }
            } header: {
                Text(L("外部模型与工作流目录", "External Model & Workflow Catalog"))
            } footer: {
                SettingsFootnote(L(
                    "编辑 models.json 或 comfyui_workflows.json 后点「热重载」，不用重新编译。「恢复默认模型清单」会用内置清单覆盖 models.json，你自己加的模型会丢失。左栏「添加模型」仍可直接往清单里加。",
                    "Edit models.json or comfyui_workflows.json, then Reload; no rebuild needed. Restore Defaults overwrites models.json with the built-in list and drops models you added. You can still add models from the sidebar."
                ))
            }
        }
    }
}

// MARK: - 监控与通知

struct MonitorSettingsTab: View {
    @ObservedObject var vm: StudioViewModel
    @State private var webhookURLDraft: String = ""
    @State private var lastSyncedWebhookURL: String = ""

    private var trimmedWebhookDraft: String {
        webhookURLDraft.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var hasUnsavedWebhookURL: Bool {
        trimmedWebhookDraft != vm.monitorConfig.notifications.webhook_url.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var webhookURLValidationHint: String? {
        guard vm.monitorConfig.notifications.webhook_enabled else { return nil }
        if trimmedWebhookDraft.isEmpty {
            return L(
                "已开启 Webhook 远程推送，但 URL 为空，告警不会被发送。",
                "Webhook push is enabled, but the URL is empty — alerts will not be delivered."
            )
        }
        if !trimmedWebhookDraft.lowercased().hasPrefix("https://") {
            return L(
                "Webhook URL 必须以 https:// 开头，否则会被安全策略拦截。",
                "Webhook URL must start with https:// or it will be rejected."
            )
        }
        return nil
    }

    private func updateConfig(_ mutate: (inout MonitorConfig) -> Void) {
        var next = vm.monitorConfig
        mutate(&next)
        Task { await vm.saveMonitorConfig(next) }
    }

    private func commitWebhookURLDraft() {
        let trimmed = trimmedWebhookDraft
        webhookURLDraft = trimmed
        updateConfig { cfg in
            cfg.notifications.webhook_url = trimmed
        }
    }

    var body: some View {
        Form {
            pollingSection
            rulesSection
            notificationsSection
            webhookSection
        }
        .onAppear {
            let saved = vm.monitorConfig.notifications.webhook_url
            webhookURLDraft = saved
            lastSyncedWebhookURL = saved
        }
        .compatOnChange(of: vm.monitorConfig.notifications.webhook_url) { newURL in
            let prevSynced = lastSyncedWebhookURL.trimmingCharacters(in: .whitespacesAndNewlines)
            let hasLocalDraftEdit = trimmedWebhookDraft != prevSynced
            let matchesNew = trimmedWebhookDraft == newURL.trimmingCharacters(in: .whitespacesAndNewlines)
            if matchesNew || !hasLocalDraftEdit {
                webhookURLDraft = newURL
                lastSyncedWebhookURL = newURL
            }
        }
    }

    private var pollingSection: some View {
        Section {
            Toggle(L("启用自动监控", "Enable automatic monitoring"), isOn: Binding(
                get: { vm.monitorConfig.enabled },
                set: { val in updateConfig { $0.enabled = val } }
            ))
            .accessibilityIdentifier("settings.monitor.enabledToggle")

            Picker(L("轮询间隔", "Poll interval"), selection: Binding(
                get: { vm.monitorConfig.poll_interval_sec },
                set: { val in updateConfig { $0.poll_interval_sec = val } }
            )) {
                Text(L("15 秒", "15 s")).tag(15)
                Text(L("30 秒", "30 s")).tag(30)
                Text(L("60 秒", "60 s")).tag(60)
                Text(L("120 秒", "120 s")).tag(120)
                Text(L("300 秒", "300 s")).tag(300)
            }
            .disabled(!vm.monitorConfig.enabled)
            .accessibilityIdentifier("settings.monitor.pollIntervalPicker")

            Picker(L("同类告警冷却防抖", "Alert cooldown"), selection: Binding(
                get: { vm.monitorConfig.cooldown_minutes },
                set: { val in updateConfig { $0.cooldown_minutes = val } }
            )) {
                Text(L("5 分钟", "5 min")).tag(5)
                Text(L("15 分钟", "15 min")).tag(15)
                Text(L("30 分钟", "30 min")).tag(30)
                Text(L("60 分钟", "60 min")).tag(60)
            }
            .disabled(!vm.monitorConfig.enabled)
            .accessibilityIdentifier("settings.monitor.cooldownPicker")
        } header: {
            Text(L("轮询与防抖", "Polling & Cooldown"))
        } footer: {
            SettingsFootnote(L(
                "仅在存在活跃监控目标（Colab 已登录且开启监控/订阅机型、已订阅 SSH 主机或已盯住进程）时才触发后台轮询。",
                "Background polling only runs when at least one watch target is active (Colab runtime/GPU watch, subscribed SSH host, or watched process)."
            ))
        }
    }

    private var rulesSection: some View {
        Section {
            Toggle(L("GPU 空闲提醒", "GPU idle alert"), isOn: Binding(
                get: { vm.monitorConfig.rules.idle_enabled },
                set: { val in updateConfig { $0.rules.idle_enabled = val } }
            ))

            if vm.monitorConfig.rules.idle_enabled {
                Stepper(
                    value: Binding(
                        get: { Int(vm.monitorConfig.rules.idle_util_pct.rounded()) },
                        set: { val in updateConfig { $0.rules.idle_util_pct = Double(val) } }
                    ),
                    in: 1...50,
                    step: 1
                ) {
                    LabeledContent(L("空闲利用率阈值", "Idle util threshold")) {
                        Text("≤ \(Int(vm.monitorConfig.rules.idle_util_pct.rounded()))%")
                            .monospacedDigit()
                    }
                }

                Stepper(
                    value: Binding(
                        get: { Int(vm.monitorConfig.rules.idle_vram_pct.rounded()) },
                        set: { val in updateConfig { $0.rules.idle_vram_pct = Double(val) } }
                    ),
                    in: 5...50,
                    step: 5
                ) {
                    LabeledContent(L("空闲显存占用阈值", "Idle VRAM threshold")) {
                        Text("≤ \(Int(vm.monitorConfig.rules.idle_vram_pct.rounded()))%")
                            .monospacedDigit()
                    }
                }

                Picker(L("持续空闲时长", "Idle duration"), selection: Binding(
                    get: { vm.monitorConfig.rules.idle_minutes },
                    set: { val in updateConfig { $0.rules.idle_minutes = val } }
                )) {
                    Text(L("5 分钟", "5 min")).tag(5)
                    Text(L("10 分钟", "10 min")).tag(10)
                    Text(L("15 分钟", "15 min")).tag(15)
                    Text(L("30 分钟", "30 min")).tag(30)
                    Text(L("60 分钟", "60 min")).tag(60)
                }
            }

            Toggle(L("特定进程结束 / 异常退出提醒", "Watched process exit alert"), isOn: Binding(
                get: { vm.monitorConfig.rules.process_exit_enabled },
                set: { val in updateConfig { $0.rules.process_exit_enabled = val } }
            ))

            Toggle(L("主机离线 / 恢复告警", "Host offline / recovery alert"), isOn: Binding(
                get: { vm.monitorConfig.rules.offline_enabled },
                set: { val in updateConfig { $0.rules.offline_enabled = val } }
            ))
            if vm.monitorConfig.rules.offline_enabled {
                Stepper(
                    value: Binding(
                        get: { vm.monitorConfig.rules.offline_consecutive_fails },
                        set: { val in updateConfig { $0.rules.offline_consecutive_fails = val } }
                    ),
                    in: 1...10,
                    step: 1
                ) {
                    LabeledContent(L("判定离线连续失败次数", "Consecutive failures for offline")) {
                        Text(L("\(vm.monitorConfig.rules.offline_consecutive_fails) 次", "\(vm.monitorConfig.rules.offline_consecutive_fails)x"))
                            .monospacedDigit()
                    }
                }
            }

            Toggle(L("GPU 过热告警", "GPU overheat alert"), isOn: Binding(
                get: { vm.monitorConfig.rules.temp_enabled },
                set: { val in updateConfig { $0.rules.temp_enabled = val } }
            ))
            if vm.monitorConfig.rules.temp_enabled {
                Stepper(
                    value: Binding(
                        get: { Int(vm.monitorConfig.rules.temp_threshold_c.rounded()) },
                        set: { val in updateConfig { $0.rules.temp_threshold_c = Double(val) } }
                    ),
                    in: 60...98,
                    step: 1
                ) {
                    LabeledContent(L("温度阈值", "Temp threshold")) {
                        Text("\(Int(vm.monitorConfig.rules.temp_threshold_c.rounded())) °C")
                            .monospacedDigit()
                    }
                }
            }

            Toggle(L("磁盘可用空间告警", "Low disk space alert"), isOn: Binding(
                get: { vm.monitorConfig.rules.disk_enabled },
                set: { val in updateConfig { $0.rules.disk_enabled = val } }
            ))
            if vm.monitorConfig.rules.disk_enabled {
                Stepper(
                    value: Binding(
                        get: { Int(vm.monitorConfig.rules.disk_min_free_gb.rounded()) },
                        set: { val in updateConfig { $0.rules.disk_min_free_gb = Double(val) } }
                    ),
                    in: 5...200,
                    step: 5
                ) {
                    LabeledContent(L("最低可用磁盘", "Minimum free disk")) {
                        Text("\(Int(vm.monitorConfig.rules.disk_min_free_gb.rounded())) GB")
                            .monospacedDigit()
                    }
                }
            }

            Toggle(L("费用与余额预警", "Cost & balance alerts"), isOn: Binding(
                get: { vm.monitorConfig.rules.cost_enabled },
                set: { val in updateConfig { $0.rules.cost_enabled = val } }
            ))
            if vm.monitorConfig.rules.cost_enabled {
                Stepper(
                    value: Binding(
                        get: { Int(vm.monitorConfig.rules.ssh_session_cost_limit.rounded()) },
                        set: { val in updateConfig { $0.rules.ssh_session_cost_limit = Double(val) } }
                    ),
                    in: 10...500,
                    step: 10
                ) {
                    LabeledContent(L("SSH 单次费用告警阈值", "SSH session cost alert")) {
                        Text(L(
                            "\(Int(vm.monitorConfig.rules.ssh_session_cost_limit.rounded()))（按主机币种 ¥/$）",
                            "\(Int(vm.monitorConfig.rules.ssh_session_cost_limit.rounded())) (host currency ¥/$)"
                        ))
                        .monospacedDigit()
                    }
                }

                Stepper(
                    value: Binding(
                        get: { Int(vm.monitorConfig.rules.colab_balance_floor_cu.rounded()) },
                        set: { val in updateConfig { $0.rules.colab_balance_floor_cu = Double(val) } }
                    ),
                    in: 5...500,
                    step: 5
                ) {
                    LabeledContent(L("Colab 余额底线", "Colab balance floor")) {
                        Text("\(Int(vm.monitorConfig.rules.colab_balance_floor_cu.rounded())) CU")
                            .monospacedDigit()
                    }
                }
            }
        } header: {
            Text(L("监控规则", "Alert Rules"))
        }
    }

    private var notificationsSection: some View {
        Section {
            Toggle(L("macOS 系统通知", "macOS system notifications"), isOn: Binding(
                get: { vm.monitorConfig.notifications.macos_enabled },
                set: { val in updateConfig { $0.notifications.macos_enabled = val } }
            ))
            .accessibilityIdentifier("settings.monitor.macosNotifyToggle")

            Toggle(L("App 内横幅与结构化运行日志", "In-app toast banner & run logs"), isOn: Binding(
                get: { vm.monitorConfig.notifications.in_app_toast_enabled },
                set: { val in updateConfig { $0.notifications.in_app_toast_enabled = val } }
            ))
            .accessibilityIdentifier("settings.monitor.toastNotifyToggle")
        } header: {
            Text(L("本地通知", "Local Notifications"))
        }
    }

    private var webhookSection: some View {
        Section {
            Toggle(L("启用 Webhook 远程推送", "Enable Webhook remote push"), isOn: Binding(
                get: { vm.monitorConfig.notifications.webhook_enabled },
                set: { val in
                    let trimmed = trimmedWebhookDraft
                    updateConfig {
                        $0.notifications.webhook_enabled = val
                        $0.notifications.webhook_url = trimmed
                    }
                }
            ))
            .accessibilityIdentifier("settings.monitor.webhookEnabledToggle")

            Picker(L("推送渠道", "Channel"), selection: Binding(
                get: { vm.monitorConfig.notifications.webhook_channel },
                set: { val in updateConfig { $0.notifications.webhook_channel = val } }
            )) {
                Text(L("飞书 Feishu", "Feishu")).tag("feishu")
                Text("Slack").tag("slack")
                Text(L("通用 JSON", "Generic JSON")).tag("generic")
            }
            .accessibilityIdentifier("settings.monitor.webhookChannelPicker")

            HStack(spacing: 8) {
                TextField(
                    "Webhook URL",
                    text: $webhookURLDraft,
                    prompt: Text("https://open.feishu.cn/open-apis/bot/v2/hook/...")
                )
                .textFieldStyle(.roundedBorder)
                .font(.system(size: 11.5, design: .monospaced))
                .onSubmit {
                    commitWebhookURLDraft()
                }
                .accessibilityIdentifier("settings.monitor.webhookURLField")

                if hasUnsavedWebhookURL {
                    Button(L("保存", "Save")) {
                        commitWebhookURLDraft()
                    }
                    .controlSize(.small)
                    .buttonStyle(.borderedProminent)
                    .accessibilityIdentifier("settings.monitor.saveWebhookButton")
                }
            }

            if let hint = webhookURLValidationHint {
                Label(hint, systemImage: "exclamationmark.triangle.fill")
                    .font(.caption)
                    .foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }

            HStack(spacing: 8) {
                Button {
                    let urlToTest = trimmedWebhookDraft
                    let channel = vm.monitorConfig.notifications.webhook_channel
                    Task {
                        await vm.testMonitorWebhook(url: urlToTest, channel: channel)
                    }
                } label: {
                    HStack(spacing: 5) {
                        if vm.isTestingMonitorWebhook {
                            ProgressView().controlSize(.small)
                        }
                        Text(L("发送测试通知", "Send Test Notification"))
                    }
                }
                .disabled(trimmedWebhookDraft.isEmpty || vm.isTestingMonitorWebhook)
                .accessibilityIdentifier("settings.monitor.testWebhookButton")

                if !vm.monitorWebhookTestStatus.isEmpty {
                    Text(vm.monitorWebhookTestStatus)
                        .font(.caption)
                        .foregroundStyle(
                            vm.monitorWebhookTestStatus.hasPrefix("✓")
                                ? Color.green
                                : (vm.monitorWebhookTestStatus.hasPrefix("✗") ? Color.red : Color.secondary)
                        )
                        .lineLimit(2)
                }
            }
        } header: {
            Text(L("Webhook 远程推送（默认关闭、不配置）", "Webhook Remote Push (Off & Unconfigured by Default)"))
        } footer: {
            SettingsFootnote(L(
                "Webhook 为可选项，默认关闭且不内置任何地址。如需推送到飞书、Slack 或自建服务，请填写 https:// 开头的 Webhook URL，并通过「发送测试通知」验证连通性。",
                "Webhook is optional, disabled and unconfigured by default. To forward alerts to Feishu, Slack, or a custom endpoint, enter an https:// Webhook URL and verify it with Send Test Notification."
            ))
        }
    }
}

// MARK: - 设置页签：节点与自组网 (RFC-001 Phase 1 + Phase 2)

struct MeshSettingsTab: View {
    @ObservedObject var vm: StudioViewModel
    @State private var displayNameDraft: String = ""
    @State private var customPeersDraft: String = ""
    @State private var mirrorDraft: String = ""
    @State private var copiedDocker: Bool = false

    private var cfg: MeshConfig { vm.meshStatus.config }

    var body: some View {
        Form {
            Section {
                Toggle(L("启用分布式共享与自组网", "Enable Distributed Sharing & Mesh"), isOn: Binding(
                    get: { cfg.enabled },
                    set: { val in
                        var next = cfg
                        next.enabled = val
                        Task { await vm.saveMeshConfig(next) }
                    }
                ))

                HStack {
                    TextField(L("本机节点显示名称", "Node Display Name"), text: $displayNameDraft)
                    Button(L("保存", "Save")) {
                        var next = cfg
                        next.display_name = displayNameDraft.trimmingCharacters(in: .whitespacesAndNewlines)
                        Task { await vm.saveMeshConfig(next) }
                    }
                    .controlSize(.small)
                    .disabled(displayNameDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || displayNameDraft == cfg.display_name)
                }

                Picker(L("传输模式", "Transport Mode"), selection: Binding(
                    get: { cfg.transport.mode },
                    set: { newMode in
                        var next = cfg
                        next.transport.mode = newMode
                        Task { await vm.saveMeshConfig(next) }
                    }
                )) {
                    Text(L("局域网直连 (Bonjour + TLS)", "LAN Direct (Bonjour + TLS)")).tag("lan_direct")
                    Text(L("复用已有虚拟网 (Tailscale / ZeroTier)", "Existing VPN (Tailscale / ZeroTier)")).tag("external_vpn")
                    Text(L("内嵌 EasyTier 自组网 (--no-tun 免 root)", "Built-in EasyTier Mesh (--no-tun, no root)")).tag("easytier")
                }

                Toggle(L("允许局域网访问（供手机/iPad 扫码查看）", "Expose on LAN (for Mobile/iPad QR viewer)"), isOn: Binding(
                    get: { cfg.gateway.lan_expose },
                    set: { val in
                        var next = cfg
                        next.gateway.lan_expose = val
                        Task { await vm.saveMeshConfig(next) }
                    }
                ))
            } header: {
                Text(L("基础与传输模式", "General & Transport"))
            } footer: {
                SettingsFootnote(L(
                    "本机科研服务 :8790 仍严格仅限 loopback 访问；分布式共享通过独立网关 :\(cfg.gateway.port) 与 Per-Peer 令牌鉴权提供只读视图。",
                    "Local cockpit :8790 remains strictly loopback-only. Mesh sharing runs on an isolated gateway :\(cfg.gateway.port) with per-peer token auth."
                ))
            }

            Section {
                Picker(L("跨公网中继策略", "Signaling / Relay Mode"), selection: Binding(
                    get: { cfg.transport.easytier.relay_mode },
                    set: { newRelay in
                        var next = cfg
                        next.transport.easytier.relay_mode = newRelay
                        Task { await vm.saveMeshConfig(next) }
                    }
                )) {
                    Text(L("仅局域网（不经过任何外部服务器）", "LAN Only (No External Servers)")).tag("lan_only")
                    Text(L("默认社区公共信令/中继（端到端加密，需确认）", "Default Community Public Relay (E2EE, Consent Required)")).tag("community_public")
                    Text(L("自建中继服务器（完全私有控制）", "Custom Self-Hosted Relay Server")).tag("custom_self_hosted")
                }

                if cfg.transport.easytier.relay_mode == "community_public" {
                    HStack {
                        Label(
                            cfg.transport.easytier.public_relay_consent.accepted
                                ? L("已阅读并同意使用社区公共信令/中继节点", "Community public relay consent confirmed")
                                : L("尚未确认知情同意（启用前将弹窗确认）", "Consent not yet confirmed (will prompt before enabling)"),
                            systemImage: cfg.transport.easytier.public_relay_consent.accepted ? "checkmark.shield.fill" : "exclamationmark.shield"
                        )
                        .font(.caption)
                        .foregroundStyle(cfg.transport.easytier.public_relay_consent.accepted ? Color.green : Color.orange)
                        Spacer()
                        Button(L("查看说明", "Review")) {
                            vm.pendingMeshConsent = MeshPendingConsentContext(
                                peers: cfg.transport.easytier.community_peers,
                                isJoinFlow: false,
                                pendingConfig: cfg
                            )
                            vm.showMeshConsentSheet = true
                        }
                        .controlSize(.small)
                    }
                }

                if cfg.transport.easytier.relay_mode == "custom_self_hosted" {
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            TextField("tcp://relay.example.com:11010, udp://...", text: $customPeersDraft)
                                .font(.system(.body, design: .monospaced))
                            Button(L("保存节点", "Save Peers")) {
                                var next = cfg
                                next.transport.easytier.custom_peers = customPeersDraft
                                    .split(whereSeparator: { $0 == "," || $0 == "\n" })
                                    .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                                    .filter { !$0.isEmpty }
                                Task { await vm.saveMeshConfig(next) }
                            }
                            .controlSize(.small)
                        }
                        HStack {
                            Text(L("一行 Docker 自建私有中继命令：", "One-line Docker self-hosted relay command:"))
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            Spacer()
                            Button(copiedDocker ? L("已复制", "Copied") : L("复制命令", "Copy Command")) {
                                NSPasteboard.general.clearContents()
                                NSPasteboard.general.setString(vm.meshStatus.self_hosted_relay_snippet, forType: .string)
                                copiedDocker = true
                            }
                            .controlSize(.mini)
                        }
                    }
                }

                HStack {
                    TextField(L("EasyTier 下载镜像前缀（可选，留空走 GitHub）", "EasyTier Download Mirror Prefix (Optional)"), text: $mirrorDraft)
                        .font(.system(.body, design: .monospaced))
                    Button(L("保存", "Save")) {
                        var next = cfg
                        next.transport.easytier.download_mirror_base = mirrorDraft.trimmingCharacters(in: .whitespacesAndNewlines)
                        Task { await vm.saveMeshConfig(next) }
                    }
                    .controlSize(.small)
                }

                HStack {
                    let bin = vm.meshStatus.easytier.binary
                    Text(bin.installed
                         ? L("二进制已就绪：\(bin.version) (\(bin.source))", "Binary ready: \(bin.version) (\(bin.source))")
                         : L("未安装 easytier-core（首次启用自动下载并校验 SHA-256）", "easytier-core not installed (auto-downloaded & SHA-256 verified on first enable)"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Button(bin.installed ? L("重新校验下载", "Re-download") : L("立即下载", "Download Now")) {
                        Task {
                            _ = await vm.downloadEasyTierBinary(mirrorBase: mirrorDraft, force: bin.installed)
                        }
                    }
                    .controlSize(.small)
                    .disabled(vm.isEasyTierDownloading)
                }
            } header: {
                Text(L("EasyTier 自组网与中继策略 (--no-tun)", "EasyTier Mesh & Relay Policy (--no-tun)"))
            }

            Section {
                Toggle(L("对外隐藏 Colab 邮箱（保留前缀脱敏）", "Mask Colab email for remote peers"), isOn: bindingPrivacy(\.mask_colab_email))
                Toggle(L("对外隐藏 SSH 真实 IP / 域名（仅展示别名）", "Mask SSH hostname/IP for remote peers"), isOn: bindingPrivacy(\.mask_ssh_hostname_ip))
                Toggle(L("共享 Colab 余额、实例与单 GPU 排队状态", "Share Colab balance, runtime & single-GPU queue"), isOn: bindingPrivacy(\.share_colab))
                Toggle(L("共享 SSH 多卡显存、温度、功耗与进程", "Share SSH GPUs, temps, power & processes"), isOn: bindingPrivacy(\.share_ssh))
                Toggle(L("共享 Live Probe 活跃训练摘要", "Share Live Probe active training summary"), isOn: bindingPrivacy(\.share_live_probe))
                Toggle(L("共享监控告警流", "Share monitor alerts timeline"), isOn: bindingPrivacy(\.share_alerts))
            } header: {
                Text(L("隐私脱敏与共享边界（凭证永不外泄）", "Privacy Redaction & Sharing Scope (No Credentials Shared)"))
            }
        }
        .onAppear {
            displayNameDraft = cfg.display_name
            customPeersDraft = cfg.transport.easytier.custom_peers.joined(separator: ", ")
            mirrorDraft = cfg.transport.easytier.download_mirror_base
            Task { await vm.refreshMeshStatus() }
        }
    }

    private func bindingPrivacy(_ keyPath: WritableKeyPath<MeshPrivacyConfig, Bool>) -> Binding<Bool> {
        Binding(
            get: { cfg.privacy[keyPath: keyPath] },
            set: { val in
                var next = cfg
                next.privacy[keyPath: keyPath] = val
                Task { await vm.saveMeshConfig(next) }
            }
        )
    }
}
