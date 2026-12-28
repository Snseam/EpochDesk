import SwiftUI
import AppKit
import AVKit
import UniformTypeIdentifiers
import ObjectiveC.runtime

// MARK: - 主界面视图（左：控制栏 | 中：创作与网关工作台 | 右：独立全高运行日志）

struct MainStudioView: View {
    @ObservedObject var vm: StudioViewModel
    @ObservedObject var i18n = LanguageManager.shared
    @Environment(\.colorScheme) var colorScheme
    @Environment(\.openWindow) var openWindow
    @State var showNegativePrompt: Bool = false
    @State var openaiSnippetTab: Int = 0
    @State var anthropicSnippetTab: Int = 0
    @ObservedObject var terminals = TerminalCenter.shared
    @State private var pendingGuideAction: (() -> Void)?

    var isTaskStreaming: Bool {
        vm.isWakingColab
            || vm.isQueuingColab
            || vm.isDownloadingWeights
            || vm.isLoadingModel
            || vm.isUnloadingModel
            || vm.isGenerating
            || vm.comfyStarting
            || vm.comfyDownloadingWeight
            || vm.comfySyncingDrive
            || vm.comfyQueueRunning > 0
            || vm.sshModelDownloading
            || vm.colabBareDownloading
            || vm.sshServeLaunching
            || vm.sshExecRunning
    }

    var body: some View {
        let palette = StudioPalette(colorScheme: colorScheme)

        GeometryReader { geo in
            HStack(spacing: 0) {
                // 左侧 + 中间区：顶部统一 40pt 标题栏（红绿灯 + 品牌 + 抽屉开关 + 算力状态 + 可选环境徽章）
                VStack(spacing: 0) {
                    unifiedTopHeader(palette: palette)
                    Rectangle()
                        .fill(palette.splitDivider)
                        .frame(height: 1)

                    HStack(spacing: 0) {
                        // 1. 最左侧 48pt 竖直 Activity Rail（Colab / SSH / 模型中心 / 隧道服务 + 底部隐私/指南/设置）
                        ActivityRailView(vm: vm, palette: palette, openSettings: openSettings)

                        Rectangle()
                            .fill(palette.splitDivider)
                            .frame(width: 1)

                        // 2. 可折叠左侧上下文抽屉 (316pt，⌘B 或再次点击当前 Rail 图标即可收起)
                        if vm.isLeftDrawerVisible {
                            leftContextDrawer(palette: palette)
                                .frame(width: 316)
                                .background(palette.sidebarBackground)
                                .transition(.move(edge: .leading).combined(with: .opacity))

                            Rectangle()
                                .fill(palette.splitDivider)
                                .frame(width: 1)
                        }

                        // 3. 中间主工作区画布（模式切换已迁入「设置 → 通用」，快捷键 ⌘⇧M）
                        Group {
                            if vm.centerWorkspaceMode == .research {
                                ResearchWebWorkspaceView(vm: vm, palette: palette)
                                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                            } else {
                                workspacePanel(palette: palette)
                                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                                    .accessibilityElement(children: .contain)
                                    .accessibilityIdentifier("creative.workspace")
                                    .accessibilityLabel(L("创作模式工作区", "Creative workspace"))
                            }
                        }
                        .frame(minWidth: 540, maxWidth: .infinity, maxHeight: .infinity)
                        .background(palette.workspaceCanvas)
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)

                // 4. 右侧独立全高面板：结构化运行日志 / 内嵌终端（左缘可拖动改宽度）
                if terminals.isPanelVisible {
                    rightPanelColumn(palette: palette, containerWidth: geo.size.width)
                }
            }
        }
        .id(i18n.lang)
        .ignoresSafeArea(.container, edges: .top)
        .background(TitlebarConfigurator(headerHeight: 40))
        .sheet(isPresented: $vm.showOnboardingGuide, onDismiss: {
            let action = pendingGuideAction
            pendingGuideAction = nil
            action?()
        }) {
            OnboardingGuideSheet(
                vm: vm,
                openSettings: openSettings,
                onSelectAction: { action in
                    pendingGuideAction = action
                }
            )
        }
        .sheet(isPresented: $vm.showAddCustomModelSheet) {
            AddCustomHFModelMacSheet(vm: vm)
        }
        .sheet(isPresented: $vm.showColabQueueConfirm) {
            ColabQueueConfirmSheet(vm: vm)
        }
        .sheet(isPresented: $vm.showMeshConsentSheet) {
            MeshRelayConsentSheet(vm: vm, openSettings: openSettings)
        }
        .sheet(isPresented: $vm.showMeshInviteSheet) {
            MeshInviteQRModal(vm: vm)
        }
        .sheet(isPresented: $vm.showMeshJoinSheet) {
            MeshJoinNodeSheet(vm: vm)
        }
        .onAppear {
            EpochDeskMenuBarController.shared.openMainWindow = { [openWindow] in
                openWindow(id: MainWindow.id)
            }
            Task {
                await vm.ensureResearchServerRunning()
                await vm.loadMeshState()
            }
            if !UserDefaults.standard.bool(forKey: "hasSeenOnboardingGuide_v1") {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) {
                    vm.openOnboardingGuide(step: 0)
                }
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .openEpochDeskGuide)) { _ in
            vm.openOnboardingGuide(step: 0)
        }
        .alert(L("释放所有 Colab 实例？", "Release All Colab Instances?"), isPresented: $vm.showDisconnectConfirm) {
            Button(L("取消", "Cancel"), role: .cancel) {}
            Button(L("释放", "Release"), role: .destructive) {
                Task { await vm.disconnectRemoteColab() }
            }
        } message: {
            Text(L(
                "账号下所有运行中的 Colab GPU 实例将被销毁，计费立即归零。",
                "All active Colab GPU runtimes under your account will be terminated and CU billing will stop immediately."
            ))
        }
    }

    // MARK: - 一体化统一 40pt 顶栏（红绿灯完美避让 + 抽屉折叠 + 算力胶囊 + 可选环境版本徽章）

    func unifiedTopHeader(palette: StudioPalette) -> some View {
        HStack(spacing: 10) {
            // 品牌标识
            HStack(spacing: 6) {
                EpochDeskLogoMark(size: 20, cornerRadius: 5)

                Text("EpochDesk")
                    .font(.system(size: 13.5, weight: .bold, design: .rounded))
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                    .fixedSize()
            }

            // 左侧抽屉展开/收起按钮 (⌘B)
            Button {
                vm.toggleLeftDrawer()
            } label: {
                Image(systemName: "sidebar.left")
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(vm.isLeftDrawerVisible ? Color.accentColor : Color.secondary)
            }
            .buttonStyle(.borderless)
            .help(vm.isLeftDrawerVisible
                  ? L("收起左侧控制面板 (⌘B)", "Hide left drawer (⌘B)")
                  : L("展开左侧控制面板 (⌘B)", "Show left drawer (⌘B)"))
            .accessibilityIdentifier("workspace.leftDrawerToggle")

            Rectangle()
                .fill(palette.splitDivider)
                .frame(width: 1, height: 15)

            // 当前活跃算力状态胶囊（点击直接展开对应算力抽屉）
            let anyConnected = (vm.computeBackend == .ssh) ? vm.sshConnected : vm.isConnected
            let statusText = workspaceStatusText()
            Button {
                withAnimation(.easeInOut(duration: 0.16)) {
                    vm.selectRailTab(vm.computeBackend == .ssh ? .ssh : .colab, allowCollapse: false)
                }
            } label: {
                HStack(spacing: 6) {
                    StatusDot(color: anyConnected ? .green : .secondary.opacity(0.45))
                    Text(statusText)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 3)
                .background(Capsule().fill(Color.primary.opacity(0.045)))
            }
            .buttonStyle(.plain)
            .layoutPriority(1)
            .help(statusText)
            .accessibilityElement(children: .combine)
            .accessibilityIdentifier("workspace.computeStatus")

            // 可选环境速览徽章（CUDA / Torch / Python，由设置开关控制，点击弹出完整详情）
            TopBarEnvBadgesView(vm: vm)

            Spacer(minLength: 8)

            if vm.centerWorkspaceMode == .creative {
                creativeToolbarButtons
            }

            Button {
                withAnimation(.easeInOut(duration: 0.18)) {
                    terminals.isPanelVisible.toggle()
                }
            } label: {
                Image(systemName: "sidebar.right")
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(terminals.isPanelVisible ? Color.accentColor : Color.secondary)
            }
            .controlSize(.small)
            .help(terminals.isPanelVisible
                  ? L("收起右侧面板（运行日志 / 终端，终端进程不中断）", "Hide right panel (Run Logs / Terminal; terminals keep running)")
                  : L("展开右侧面板（运行日志 / 终端）", "Show right panel (Run Logs / Terminal)"))
            .accessibilityIdentifier("workspace.logPanelToggle")
            .accessibilityLabel(terminals.isPanelVisible
                  ? L("收起右侧面板", "Hide right panel")
                  : L("展开右侧面板", "Show right panel"))
        }
        .padding(.leading, 76)
        .padding(.trailing, 14)
        .frame(height: 40)
        .background(
            palette.workspaceCardFill
                .overlay(WindowDragHandle())
        )
    }

    @ViewBuilder
    var creativeToolbarButtons: some View {
        Menu {
            let matching = PRESET_TEMPLATES.filter {
                $0.category == vm.activeModelSpec.modality
                    || (vm.activeModelSpec.modality == .video && $0.category == .videoAudio)
            }
            ForEach(matching.isEmpty ? PRESET_TEMPLATES : matching) { tpl in
                Button(tpl.name) {
                    vm.visualPrompt = tpl.visual
                    if !tpl.soundscape.isEmpty { vm.soundscapePrompt = tpl.soundscape }
                    if !tpl.music.isEmpty { vm.musicPrompt = tpl.music }
                }
            }
        } label: {
            Label(L("示例模板", "Templates"), systemImage: "text.badge.plus")
                .font(.system(size: 12, weight: .medium))
        }
        .controlSize(.small)
        .fixedSize()
        .help(L("填入当前模型精选提示词模板", "Insert curated prompt templates for the active model"))
        .accessibilityIdentifier("creative.templatesMenu")
        .accessibilityLabel(L("示例模板", "Templates"))

        Button {
            NSWorkspace.shared.open(vm.localSaveDir)
        } label: {
            Label(L("本地输出目录", "Output Folder"), systemImage: "folder")
                .font(.system(size: 12, weight: .medium))
        }
        .controlSize(.small)
        .fixedSize()
        .help(L("打开本地保存的视频与图像文件夹", "Open local folder for saved videos & images"))
        .accessibilityIdentifier("creative.outputFolderButton")
        .accessibilityLabel(L("本地输出目录", "Output Folder"))
    }

    func workspaceStatusText() -> String {
        if vm.computeBackend == .ssh {
            return sshWorkspaceStatusText()
        }
        guard vm.isConnected else {
            return L("Colab · 已选 \(vm.wakeGPUChoice) · 未连接", "Colab · \(vm.wakeGPUChoice) selected · Not connected")
        }
        let ramTag = vm.ramTotalGB > 0
            ? L(" · 内存 \(fmt(vm.ramUsedGB, 1))/\(fmt(vm.ramTotalGB, 0))G", " · RAM \(fmt(vm.ramUsedGB, 1))/\(fmt(vm.ramTotalGB, 0))G")
            : ""
        let diskTag = vm.diskTotalGB > 0
            ? L(" · 磁盘可用 \(fmt(vm.diskFreeGB, 1))/\(fmt(vm.diskTotalGB, 0))G", " · Disk Free \(fmt(vm.diskFreeGB, 1))/\(fmt(vm.diskTotalGB, 0))G")
            : ""
        return L("\(vm.displayGpuName) · 显存 \(fmt(vm.vramUsedGB, 1))/\(fmt(vm.vramTotalGB, 0))G\(ramTag)\(diskTag)",
                 "\(vm.displayGpuName) · VRAM \(fmt(vm.vramUsedGB, 1))/\(fmt(vm.vramTotalGB, 0))G\(ramTag)\(diskTag)")
    }

    func sshWorkspaceStatusText() -> String {
        let host = vm.sshHosts.first(where: { $0.alias == vm.selectedSSHHostAlias })
        let hostName = host?.displayName ?? vm.selectedSSHHostAlias
        guard !hostName.isEmpty else {
            return L("SSH · 未选择主机", "SSH · No host selected")
        }
        guard vm.sshConnected else {
            return L("SSH · \(hostName) · 未连接", "SSH · \(hostName) · Not connected")
        }
        let gpuCount = vm.sshGPUs.count
        let vUsed = vm.sshGPUs.reduce(0.0) { $0 + (($1.vram_used_mb ?? 0) / 1024.0) }
        let vTot = vm.sshGPUs.reduce(0.0) { $0 + (($1.vram_total_mb ?? 0) / 1024.0) }
        return L("SSH · \(hostName) · \(gpuCount)卡 · 显存 \(fmt(vUsed, 1))/\(fmt(vTot, 0))G",
                 "SSH · \(hostName) · \(gpuCount) GPU · VRAM \(fmt(vUsed, 1))/\(fmt(vTot, 0))G")
    }

    func rightPanelColumn(palette: StudioPalette, containerWidth: CGFloat) -> some View {
        let leftTotalWidth: CGFloat = 49 + (vm.isLeftDrawerVisible ? 317 : 0)
        let range = TerminalCenter.panelWidthRange
        let maxWidth = max(range.lowerBound, min(range.upperBound, containerWidth - leftTotalWidth - 540 - 2))
        return HStack(spacing: 0) {
            Rectangle()
                .fill(palette.splitDivider)
                .frame(width: 1)

            VStack(spacing: 0) {
                logPanelTopHeader(palette: palette)
                Rectangle()
                    .fill(palette.splitDivider)
                    .frame(height: 1)
                if terminals.panelMode == .terminal {
                    TerminalPanelView(vm: vm, palette: palette)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    EnhancedRunLogPanel(vm: vm, palette: palette, isTaskStreaming: isTaskStreaming)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
            .background(palette.logPanelBackground)
        }
        .frame(width: min(terminals.panelWidth, maxWidth) + 1)
        .overlay(alignment: .leading) {
            RightPanelResizeHandle(maxWidth: maxWidth)
        }
    }

    func logPanelTopHeader(palette: StudioPalette) -> some View {
        HStack(spacing: 8) {
            Picker("", selection: $terminals.panelMode) {
                Text(L("运行日志", "Run Logs")).tag(RightPanelMode.logs)
                Text(L("终端", "Terminal")).tag(RightPanelMode.terminal)
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .controlSize(.small)
            .fixedSize()
            .accessibilityIdentifier("rightPanel.modePicker")
            .accessibilityLabel(L("右侧面板（运行日志 / 终端）", "Right panel (Run Logs / Terminal)"))

            if terminals.panelMode == .terminal {
                Spacer()
                TerminalNewSessionMenu(vm: vm)
            } else {
                logHeaderControls
            }
        }
        .padding(.horizontal, 14)
        .frame(height: 40)
        .background(
            palette.logHeaderBackground
                .overlay(WindowDragHandle())
        )
    }

    @ViewBuilder
    var logHeaderControls: some View {
        HStack(spacing: 4) {
            Circle()
                .fill(isTaskStreaming ? Color.green : Color.secondary.opacity(0.45))
                .frame(width: 5.5, height: 5.5)
            Text(isTaskStreaming
                 ? L("实时传输", "Live")
                 : L("\(vm.combinedConsoleEntries.count) 条", "\(vm.combinedConsoleEntries.count)"))
                .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                .foregroundStyle(isTaskStreaming ? Color.green : .secondary)
        }
        .padding(.horizontal, 7)
        .padding(.vertical, 2)
        .background(Capsule().fill(Color.primary.opacity(0.06)))

        Spacer()

        Button {
            copyToPasteboard(
                vm.exportAllLogsPlainText,
                tip: L("已复制全部运行日志到剪贴板", "Copied all run logs to clipboard")
            )
        } label: {
            Image(systemName: "doc.on.doc")
                .font(.system(size: 11.5, weight: .medium))
        }
        .buttonStyle(.borderless)
        .help(L("复制全部日志", "Copy all logs"))

        Button {
            vm.clearAllConsoleLogs()
        } label: {
            Image(systemName: "trash")
                .font(.system(size: 11.5, weight: .medium))
        }
        .buttonStyle(.borderless)
        .help(L("清空当前日志", "Clear console logs"))
    }

    // MARK: - 左侧上下文抽屉（按 Activity Rail 选中项动态切换）

    func leftContextDrawer(palette: StudioPalette) -> some View {
        VStack(spacing: 0) {
            // 抽屉紧凑标题条
            HStack(spacing: 6) {
                Image(systemName: vm.activeRailTab.activeIcon)
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(Color.accentColor)
                Text(vm.activeRailTab.title)
                    .font(.system(size: 12, weight: .bold))
                Spacer()
                if vm.activeRailTab == .colab || vm.activeRailTab == .ssh {
                    Button {
                        withAnimation(.easeInOut(duration: 0.16)) {
                            vm.selectRailTab(.modelHub)
                        }
                    } label: {
                        HStack(spacing: 3) {
                            Image(systemName: "shippingbox")
                                .font(.system(size: 9.5, weight: .semibold))
                            Text(L("模型中心", "Models"))
                                .font(.system(size: 10, weight: .semibold))
                        }
                        .foregroundStyle(Color.accentColor)
                        .padding(.horizontal, 6.5)
                        .padding(.vertical, 2.5)
                        .background(Capsule().fill(Color.accentColor.opacity(0.11)))
                    }
                    .buttonStyle(.plain)
                    .help(L("打开 HuggingFace / 魔搭社区一键拉取与部署面板 (⌘3)", "Open HF & ModelScope Model Hub (⌘3)"))
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)

            Rectangle()
                .fill(palette.splitDivider.opacity(0.65))
                .frame(height: 1)

            ScrollView {
                VStack(spacing: 12) {
                    switch vm.activeRailTab {
                    case .colab:
                        colabDrawerCards(palette: palette)
                    case .ssh:
                        SSHComputePanelView(vm: vm, palette: palette)
                    case .modelHub:
                        ModelHubDrawerView(vm: vm, palette: palette, openSettings: openSettings)
                    case .services:
                        ServicesDrawerView(vm: vm, palette: palette, openSettings: openSettings)
                    case .monitor:
                        MonitorDrawerView(vm: vm, palette: palette, openSettings: openSettings)
                    case .mesh:
                        MeshDrawerView(vm: vm, palette: palette, openSettings: openSettings)
                    }
                }
                .padding(.horizontal, 12)
                .padding(.top, 10)
                .padding(.bottom, 14)
            }
            .compatScrollIndicatorMargins(.vertical, 6)
        }
    }

    @ViewBuilder
    func colabDrawerCards(palette: StudioPalette) -> some View {
        DrawerNodeContextPicker(vm: vm, selectedNodeId: $vm.selectedColabDrawerNodeId)

        if vm.selectedColabDrawerNodeId != "local",
           let remoteEnv = vm.remoteMeshNodes.first(where: { $0.node.node_id == vm.selectedColabDrawerNodeId }) {
            RemoteColabMonitorCard(envelope: remoteEnv, palette: palette)
        } else {
            SidebarCard(
                title: L("Colab 算力实例", "Colab Compute Instance"),
                icon: "cpu",
                badge: vm.isConnected ? L("在线", "Online") : L("离线", "Offline")
            ) {
                colabConnectionRows
            }

            SidebarCard(
                title: L("算力额度与自动休眠", "Compute Quota & Auto-Sleep"),
                icon: "gauge.with.dots.needle.33percent"
            ) {
                usageRows
            }

            // 可选：远端 CUDA / PyTorch / 库版本折叠卡（由设置开关控制）
            SidebarEnvInspectorCard(vm: vm, backend: .colab)

            // 创作模式下保留当前模型的参数调整卡（模型清单本身已常驻在 Rail「模型中心」）
            if vm.centerWorkspaceMode == .creative {
                SidebarCard(
                    title: vm.activeModelSpec.modality == .comfyUI
                        ? L("ComfyUI 云盘持久化与控制", "ComfyUI Persistence & Controls")
                        : (vm.activeModelSpec.modality == .llmVLM
                           ? L("推理与对话参数", "Reasoning & Chat Params")
                           : L("规格与采样参数", "Specs & Sampling Params")),
                    icon: vm.activeModelSpec.modality == .comfyUI ? "externaldrive.badge.icloud" : "slider.horizontal.3"
                ) {
                    adaptiveParamRows
                }
            }
        }
    }

    func openSettings(_ tab: SettingsTab) {
        vm.settingsTab = tab
        openWindow(id: SettingsWindow.id)
    }

    func settingsSummaryRow(icon: String, text: String, tab: SettingsTab, identifier: String) -> some View {
        Button {
            openSettings(tab)
        } label: {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Image(systemName: icon)
                    .font(.system(size: 10, weight: .semibold))
                Text(text)
                    .font(.caption)
                    .lineLimit(2)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 4)
                Image(systemName: "chevron.right")
                    .font(.system(size: 9, weight: .semibold))
            }
            .foregroundStyle(.secondary)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(L("在设置的 \(tab.title) 页修改", "Change in Settings → \(tab.title)"))
        .accessibilityIdentifier(identifier)
        .accessibilityLabel(text)
        .accessibilityHint(L("打开设置的 \(tab.title) 页", "Opens Settings → \(tab.title)"))
    }

    @ViewBuilder
    var colabConnectionRows: some View {
        HStack(spacing: 6) {
            Text(L("Google 账号", "Google Account"))
                .font(.callout)
                .foregroundStyle(.secondary)
            Spacer(minLength: 4)
            Text(vm.displayAccountLabel)
                .font(.system(size: 11.5, weight: .medium))
                .foregroundStyle(vm.cliLoggedIn ? Color.green : Color.secondary)
                .lineLimit(1)
                .truncationMode(.middle)
                .help(vm.accountEmail.isEmpty ? L("当前 Google 账号状态", "Google account connection status") : vm.displayAccountLabel)

            if vm.cliLoggedIn {
                Menu {
                    Button {
                        Task { await vm.refreshOfficialColabAccountUsage() }
                    } label: {
                        Label(L("刷新账号余额与状态", "Refresh Balance & Status"), systemImage: "arrow.clockwise")
                    }
                    Divider()
                    if !vm.savedGoogleAccounts.isEmpty {
                        Section(L("已保存账号（一键切换）", "Saved Accounts")) {
                            ForEach(vm.savedGoogleAccounts) { acct in
                                Button {
                                    Task { await vm.switchToSavedGoogleAccount(acct.email) }
                                } label: {
                                    let activeMark = (acct.active == true || acct.email.lowercased() == vm.accountEmail.lowercased()) ? "✓ " : ""
                                    let balTag = acct.paid_balance.map { String(format: " · %.1f CU", $0) } ?? ""
                                    Text("\(activeMark)\(vm.maskedEmail(acct.email))\(balTag)")
                                }
                            }
                        }
                        Divider()
                    }
                    Button {
                        openSettings(.account)
                    } label: {
                        Label(L("管理账号…", "Manage Accounts…"), systemImage: "person.2.badge.gearshape")
                    }
                } label: {
                    Label(L("账号", "Account"), systemImage: "person.crop.circle")
                }
                .controlSize(.small)
                .fixedSize()
                .help(L("刷新余额、一键切换已保存的 Google 账号；添加、退出和多账号余额在「管理账号…」里", "Refresh balance or switch saved Google accounts; add, sign out and the multi-account balances are under Manage Accounts…"))
                .accessibilityIdentifier("colab.accountMenu")
                .accessibilityLabel(L("Google 账号菜单", "Google account menu"))
            } else {
                Button(vm.isStartingOAuth ? L("打开授权页…", "Opening…") : L("绑定", "Bind")) {
                    Task { await vm.startGoogleOAuthLogin() }
                }
                .controlSize(.small)
                .disabled(vm.isStartingOAuth)
                .accessibilityIdentifier("colab.bindAccountButton")
                .accessibilityLabel(L("绑定 Google 账号", "Bind Google account"))
            }
        }

        if vm.showOAuthCodeInput {
            OAuthCodeInputRow(vm: vm)
        }

        if vm.cliLoggedIn {
            HStack(spacing: 6) {
                Text(L("目标机型", "GPU"))
                    .font(.callout)
                    .foregroundStyle(.secondary)
                Spacer(minLength: 4)
                Picker(L("机型", "GPU"), selection: $vm.wakeGPUChoice) {
                    Text("G4 · PRO 6000").tag("G4")
                    Text("H100 · 80GB").tag("H100")
                    Text("A100 · 80GB").tag("A100")
                    Text("L4 · 24GB").tag("L4")
                    Text("T4 · 16GB").tag("T4")
                }
                .labelsHidden()
                .frame(width: 156)
                .disabled(vm.isWakingColab)
                .help(L(
                    "第一次建议 T4（16GB，约 2.2 CU/小时）；跑大模型选 G4 (NVIDIA RTX PRO 6000 Blackwell · 96GB 显存)",
                    "T4 (16GB, about 2.2 CU/h) is a good first choice; pick G4 (NVIDIA RTX PRO 6000 Blackwell · 96GB VRAM) for large models"
                ))
                .accessibilityIdentifier("colab.gpuPicker")
                .accessibilityLabel(L("Colab GPU 机型", "Colab GPU type"))
            }

            let switchingGPU = vm.isConnected
                && vm.connectedCanonicalGPUChoice != nil
                && vm.connectedCanonicalGPUChoice != vm.wakeGPUChoice

            HStack(spacing: 5) {
                Button {
                    Task { await vm.wakeColabHeadless() }
                } label: {
                    HStack(spacing: 4) {
                        if vm.isWakingColab {
                            ProgressView().controlSize(.mini)
                        } else {
                            Image(systemName: switchingGPU ? "arrow.triangle.2.circlepath" : "bolt.fill")
                                .font(.caption2)
                        }
                        Text(vm.isWakingColab
                             ? L("唤醒部署中...", "Deploying...")
                             : (switchingGPU
                                ? L("切换为 \(vm.wakeGPUChoice)", "Switch to \(vm.wakeGPUChoice)")
                                : L("唤醒实例并部署", "Wake & Deploy")))
                            .fontWeight(.medium)
                            .lineLimit(1)
                            .minimumScaleFactor(0.85)
                    }
                    .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.small)
                .disabled(vm.isWakingColab)
                .accessibilityIdentifier("colab.wakeButton")
                .accessibilityLabel(switchingGPU
                    ? L("切换为 \(vm.wakeGPUChoice) 实例并部署", "Switch to \(vm.wakeGPUChoice) runtime & deploy")
                    : L("唤醒 \(vm.wakeGPUChoice) 实例并部署", "Wake \(vm.wakeGPUChoice) runtime & deploy"))

                if vm.isWakingColab {
                    Button(L("取消", "Cancel")) {
                        vm.cancelColabWake()
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .fixedSize()
                    .help(L("立即终止当前唤醒部署流程并解除按钮锁定", "Terminate current wake deployment and unlock controls"))
                    .accessibilityIdentifier("colab.cancelWakeButton")
                    .accessibilityLabel(L("取消唤醒部署", "Cancel wake deployment"))
                } else if !vm.isQueuingColab {
                    Button {
                        vm.requestStartColabQueue(gpu: vm.wakeGPUChoice)
                    } label: {
                        HStack(spacing: 3) {
                            Image(systemName: "hourglass")
                                .font(.caption2)
                            Text(L("排队等 \(vm.wakeGPUChoice)", "Queue \(vm.wakeGPUChoice)"))
                                .lineLimit(1)
                                .minimumScaleFactor(0.85)
                        }
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .fixedSize()
                    .help(L(
                        "单机型持续排队等待 \(vm.wakeGPUChoice)，严格不降级到其他机型",
                        "Continuously queue for \(vm.wakeGPUChoice) without downgrading to another GPU"
                    ))
                    .accessibilityIdentifier("colab.queueButton")
                    .accessibilityLabel(L("排队等 \(vm.wakeGPUChoice)", "Queue \(vm.wakeGPUChoice)"))
                }
            }

            if vm.isQueuingColab {
                ColabQueueLiveCard(vm: vm, palette: StudioPalette(colorScheme: colorScheme))
                    .padding(.top, 2)
            }

            settingsSummaryRow(
                icon: "arrow.triangle.branch",
                text: vm.fallbackSummaryText,
                tab: .colab,
                identifier: "colab.fallbackSummary"
            )
            .padding(.top, 2)

            colabMonitorSubscriptionStrip

            if vm.portForwardRunning {
                portForwardRunningChip
            }
        }

        if vm.centerWorkspaceMode == .creative {
            creativeServerAccessRows
        }

        VStack(alignment: .leading, spacing: 6) {
            if vm.isConnected || vm.centerWorkspaceMode == .creative {
                HStack(spacing: 6) {
                    StatusDot(color: vm.isConnected ? .green : .orange)
                    Text(vm.displayGpuName)
                        .font(.caption.weight(.semibold))
                        .lineLimit(1)
                    Spacer(minLength: 4)
                    if vm.drivePersisted {
                        Text(L("云盘持久化", "Drive Persisted"))
                            .font(.system(size: 10, weight: .medium))
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 5)
                            .padding(.vertical, 1.5)
                            .background(Capsule().fill(Color.primary.opacity(0.055)))
                    }
                    if vm.vramTotalGB > 0 || vm.ramTotalGB > 0 || vm.diskTotalGB > 0 {
                        Button {
                            withAnimation(.easeInOut(duration: 0.18)) {
                                vm.combinedTelemetryChartMode.toggle()
                            }
                        } label: {
                            HStack(spacing: 3) {
                                Image(systemName: vm.combinedTelemetryChartMode ? "rectangle.split.1x2" : "chart.xyaxis.line")
                                    .font(.system(size: 9.5, weight: .semibold))
                                Text(vm.combinedTelemetryChartMode ? L("分项", "Split") : L("同屏", "Combined"))
                                    .font(.system(size: 10, weight: .medium))
                            }
                            .foregroundStyle(Color.accentColor)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(
                                Capsule()
                                    .fill(Color.accentColor.opacity(0.11))
                            )
                        }
                        .buttonStyle(.plain)
                        .help(vm.combinedTelemetryChartMode
                              ? L("切换为显存/内存/硬盘独立折线面积图", "Switch to separate VRAM / RAM / Disk area charts")
                              : L("切换为显存/内存/硬盘三线同屏对比图", "Switch to combined 3-line telemetry comparison chart"))
                    }
                }
            }

            if vm.vramTotalGB > 0 || vm.ramTotalGB > 0 || vm.diskTotalGB > 0 {
                if vm.combinedTelemetryChartMode {
                    CombinedMultiMetricChartCard(
                        vramUsed: vm.vramUsedGB,
                        vramTotal: vm.vramTotalGB,
                        vramSamples: vm.vramHistoryPct,
                        ramUsed: vm.ramUsedGB,
                        ramTotal: vm.ramTotalGB,
                        ramSamples: vm.ramHistoryPct,
                        diskUsed: vm.diskUsedGB,
                        diskTotal: vm.diskTotalGB,
                        diskSamples: vm.diskHistoryPct
                    )
                    .help(L("三线实时对比：显存 VRAM / 系统内存 RAM / 硬盘 Disk", "Live 3-metric comparison: VRAM / System RAM / Disk"))
                } else {
                    VStack(spacing: 5.5) {
                        if vm.vramTotalGB > 0 {
                            SingleMetricLineChartCard(
                                title: L("显存 VRAM", "VRAM"),
                                usedGB: vm.vramUsedGB,
                                freeGB: vm.vramFreeGB,
                                totalGB: vm.vramTotalGB,
                                samples: vm.vramHistoryPct,
                                accentColor: Color(red: 0.33, green: 0.53, blue: 0.98),
                                isWarning: vm.vramFreeGB < 8.0,
                                isCritical: vm.vramFreeGB < 3.0
                            )
                            .help(L("悬停查看历史显存占用曲线", "Hover to inspect historical GPU VRAM usage"))
                        }
                        if vm.ramTotalGB > 0 {
                            SingleMetricLineChartCard(
                                title: L("内存 RAM", "System RAM"),
                                usedGB: vm.ramUsedGB,
                                freeGB: vm.ramFreeGB,
                                totalGB: vm.ramTotalGB,
                                samples: vm.ramHistoryPct,
                                accentColor: Color(red: 0.10, green: 0.76, blue: 0.53),
                                isWarning: vm.ramFreeGB < 10.0,
                                isCritical: vm.ramFreeGB < 5.0
                            )
                            .help(L("悬停查看系统内存与热备占用曲线", "Hover to inspect system RAM & hot-standby usage"))
                        }
                        if vm.diskTotalGB > 0 {
                            SingleMetricLineChartCard(
                                title: L("硬盘 Disk", "Disk"),
                                usedGB: vm.diskUsedGB,
                                freeGB: vm.diskFreeGB,
                                totalGB: vm.diskTotalGB,
                                samples: vm.diskHistoryPct,
                                accentColor: Color(red: 0.05, green: 0.73, blue: 0.88),
                                isWarning: vm.diskFreeGB < 20.0,
                                isCritical: vm.diskFreeGB < 10.0
                            )
                            .help(L("悬停查看本地实例 NVMe 磁盘空间曲线", "Hover to inspect instance NVMe disk usage"))
                        }
                    }
                }

                if vm.shmTotalGB >= 1.0 || vm.driveTotalGB > 0 {
                    HStack(spacing: 6) {
                        if vm.shmTotalGB >= 1.0 {
                            Text(L(
                                "内存盘可用 \(fmt(vm.shmFreeGB, 1))/\(fmt(vm.shmTotalGB, 0))G",
                                "/dev/shm Free \(fmt(vm.shmFreeGB, 1))/\(fmt(vm.shmTotalGB, 0))G"
                            ))
                        }
                        Spacer()
                        if vm.driveTotalGB > 0 {
                            Text(L(
                                "云盘可用 \(fmt(vm.driveFreeGB, 1))G",
                                "Drive Free \(fmt(vm.driveFreeGB, 1))G"
                            ))
                        }
                    }
                    .font(.system(size: 10.5))
                    .foregroundStyle(.secondary.opacity(0.85))
                    .monospacedDigit()
                    .padding(.horizontal, 2)
                }
            }
        }
        .padding(.top, 2)
    }

    var colabMonitorSubscriptionStrip: some View {
        let subscribed = vm.monitorConfig.colab.subscribed_gpus
        return HStack(spacing: 6) {
            Image(systemName: subscribed.isEmpty ? "bell" : "bell.badge.fill")
                .font(.system(size: 10, weight: .semibold))
                .foregroundStyle(subscribed.isEmpty ? Color.secondary : Color.accentColor)

            if subscribed.isEmpty {
                Text(L("未订阅有卡提醒", "No GPU watch"))
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            } else {
                HStack(spacing: 4) {
                    ForEach(subscribed.prefix(2), id: \.self) { gpu in
                        let avail = vm.monitorColabSnapshot?.isGPUAvailable(gpu) == true
                        HStack(spacing: 3) {
                            if vm.monitorColabSnapshot?.logged_in == true {
                                Circle()
                                    .fill(avail ? Color.green : Color.secondary.opacity(0.45))
                                    .frame(width: 5, height: 5)
                            }
                            Text(gpu)
                                .font(.system(size: 9.5, weight: .semibold, design: .monospaced))
                                .lineLimit(1)
                        }
                        .fixedSize(horizontal: true, vertical: false)
                        .padding(.horizontal, 4.5)
                        .padding(.vertical, 1.5)
                        .background(Capsule().fill(Color.accentColor.opacity(0.12)))
                        .foregroundStyle(Color.accentColor)
                    }
                    if subscribed.count > 2 {
                        Text("+\(subscribed.count - 2)")
                            .font(.system(size: 9.5, design: .monospaced))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                            .fixedSize(horizontal: true, vertical: false)
                    }
                }
            }

            Spacer(minLength: 4)

            Button {
                withAnimation(.easeInOut(duration: 0.16)) {
                    vm.selectRailTab(.monitor)
                }
            } label: {
                Text(subscribed.isEmpty ? L("订阅机型 / 监控", "Watch / Monitor") : L("监控", "Monitor"))
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(Color.accentColor)
                    .lineLimit(1)
                    .fixedSize(horizontal: true, vertical: false)
            }
            .buttonStyle(.plain)
            .help(L("打开监控订阅面板（⌘5）：订阅 Colab 机型有卡提醒与 SSH 多机监控", "Open Monitor tab (⌘5): subscribe to Colab GPUs and SSH hosts"))
            .accessibilityIdentifier("colab.openMonitorButton")
        }
        .padding(.horizontal, 7)
        .padding(.vertical, 5)
        .background(RoundedRectangle(cornerRadius: 7).fill(Color.primary.opacity(0.035)))
    }

    var portForwardRunningChip: some View {
        HStack(spacing: 6) {
            Circle()
                .fill(Color.green)
                .frame(width: 6, height: 6)
            Text(L("端口转发中", "Tunnel On"))
                .font(.caption.weight(.medium))
            Text(vm.portForwardStatusText)
                .font(.system(size: 10, design: .monospaced))
                .foregroundStyle(.secondary)
                .lineLimit(1)
                .truncationMode(.tail)
            Spacer(minLength: 4)
            Button(L("停止", "Stop")) {
                vm.stopPortForwarding()
            }
            .controlSize(.mini)
            .accessibilityIdentifier("colab.portForwardStopButton")
            .accessibilityLabel(L("停止 SSH 端口转发", "Stop SSH port forwarding"))
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("colab.portForwardStatus")
    }

    var creativeServerAccessRows: some View {
        HStack(spacing: 6) {
            Button {
                openSettings(.colab)
            } label: {
                Text(vm.colabServerURL.isEmpty
                     ? L("未设置服务地址，点此去设置", "No server URL, set it in Settings")
                     : vm.maskedURLDisplay(vm.colabServerURL))
                    .font(.system(size: 11.5, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .buttonStyle(.plain)
            .help(L("服务地址、管理密码在「设置 → Colab」里修改", "Edit the server URL and admin password in Settings → Colab"))
            .accessibilityIdentifier("colab.serverURLSummary")
            .accessibilityLabel(L("Colab 服务地址：\(vm.maskedURLDisplay(vm.colabServerURL))", "Colab server URL: \(vm.maskedURLDisplay(vm.colabServerURL))"))

            Button(vm.isConnected ? L("刷新", "Refresh") : L("连接", "Connect")) {
                Task { await vm.checkColabStatus() }
            }
            .controlSize(.small)
            .accessibilityIdentifier("colab.connectButton")
            .accessibilityLabel(vm.isConnected ? L("刷新 Colab 服务连接", "Refresh Colab server connection") : L("连接 Colab 服务", "Connect to Colab server"))
        }
    }

    @ViewBuilder
    var usageRows: some View {
        HStack(spacing: 0) {
            metricColumn(
                title: vm.officialCUBalance != nil ? L("账户余额", "CU Balance") : L("预计余额", "Est. Balance"),
                value: "\(fmt(vm.displayRemainingCU)) CU",
                highlight: .primary
            )
            Divider().frame(height: 28)
            metricColumn(
                title: L("扣费速率", "Burn Rate"),
                value: "\(fmt(vm.displayBurnRate)) CU/h",
                highlight: vm.displayBurnRate > 0 ? .orange : .secondary
            )
            Divider().frame(height: 28)
            metricColumn(
                title: L("本次运行", "Uptime"),
                value: vm.formattedUptime,
                highlight: .secondary
            )
        }
        .padding(.vertical, 4)

        if vm.isConnected && vm.idleTimeoutMinutes > 0 {
            Text(vm.formattedIdleRemaining)
                .font(.caption2)
                .foregroundStyle(.secondary)
        }

        VStack(alignment: .leading, spacing: 5) {
            settingsSummaryRow(
                icon: vm.remoteCostGuardActive ? "checkmark.shield.fill" : "shield.lefthalf.filled",
                text: vm.costGuardSummaryText,
                tab: .colab,
                identifier: "colab.costGuardSummary"
            )

            if !vm.costGuardWarningMessage.isEmpty {
                HStack(spacing: 5) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .font(.caption2)
                    Text(vm.costGuardWarningMessage)
                        .font(.caption2)
                        .lineLimit(2)
                }
                .foregroundStyle(.orange)
                .padding(.horizontal, 6)
                .padding(.vertical, 4)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 6).fill(Color.orange.opacity(0.12)))
            }
        }

        Button(role: .destructive) {
            vm.showDisconnectConfirm = true
        } label: {
            HStack(spacing: 5) {
                Image(systemName: "power")
                    .font(.caption)
                Text(vm.activeVMCount > 0
                     ? L("释放全部实例 (\(vm.activeVMCount) 台运行中)", "Release All Instances (\(vm.activeVMCount) Running)")
                     : L("释放全部实例", "Release All Instances"))
            }
            .frame(maxWidth: .infinity)
        }
        .controlSize(.small)
        .accessibilityIdentifier("colab.releaseAllButton")
    }

    func metricColumn(title: String, value: String, highlight: Color) -> some View {
        VStack(spacing: 2) {
            Text(title)
                .font(.caption2)
                .foregroundStyle(.secondary)
            Text(value)
                .font(.system(size: 12, weight: .semibold, design: .rounded))
                .foregroundStyle(highlight)
                .monospacedDigit()
                .lineLimit(1)
        }
        .frame(maxWidth: .infinity)
    }

    @ViewBuilder
    var adaptiveParamRows: some View {
        switch vm.activeModelSpec.modality {
        case .comfyUI:
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text(L("持久化架构", "Persistence"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(vm.displayComfyPersistenceLabel)
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(vm.comfyDrivePersisted ? Color.green : Color.secondary)
                }

                HStack {
                    Text(L("已存节点 / 权重", "Saved Nodes / Weights"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(L(
                        "\(vm.comfyCustomNodesCount) 个节点 · \(vm.comfyModelsCount) 个权重",
                        "\(vm.comfyCustomNodesCount) nodes · \(vm.comfyModelsCount) weights"
                    ))
                        .font(.caption.weight(.medium))
                        .monospacedDigit()
                }

                HStack {
                    Text(L("画布执行队列", "Execution Queue"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(L(
                        "运行 \(vm.comfyQueueRunning) · 排队 \(vm.comfyQueuePending)",
                        "Running \(vm.comfyQueueRunning) · Pending \(vm.comfyQueuePending)"
                    ))
                        .font(.caption.weight(.medium))
                        .foregroundStyle(vm.comfyQueueRunning > 0 ? Color.green : .secondary)
                        .monospacedDigit()
                }

                Toggle(L("启动前释放其它常驻模型显存", "Unload other VRAM models before starting"), isOn: $vm.comfyUnloadOthersOnStart)
                    .font(.caption)

                HStack(spacing: 6) {
                    Button {
                        Task { await vm.syncRemoteComfyUIToDrive() }
                    } label: {
                        HStack(spacing: 4) {
                            if vm.comfySyncingDrive {
                                ProgressView().controlSize(.mini)
                            } else {
                                Image(systemName: "arrow.triangle.2.circlepath.icloud")
                            }
                            Text(vm.comfySyncingDrive ? L("同步中...", "Syncing...") : L("立即同步云盘", "Sync to Drive"))
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .controlSize(.small)
                    .disabled(!vm.isConnected || vm.comfySyncingDrive)

                    Button {
                        Task { await vm.freeRemoteComfyUIVRAM() }
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "memorychip")
                            Text(L("清缓存显存", "Free VRAM Cache"))
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .controlSize(.small)
                    .disabled(!vm.isConnected || !vm.comfyRunning)
                }
            }

        case .llmVLM:
            Toggle(L("启用深度思考链 (Thinking Mode)", "Enable Thinking Chain (Thinking Mode)"), isOn: $vm.enableThinking)
                .font(.callout)

            if vm.enableThinking {
                VStack(alignment: .leading, spacing: 4) {
                    HStack {
                        Text(L("思考深度 (Reasoning Effort)", "Reasoning Effort"))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Spacer()
                        Text(vm.reasoningEffort.uppercased())
                            .font(.system(size: 10, weight: .bold, design: .monospaced))
                            .foregroundStyle(Color.accentColor)
                    }
                    HStack(spacing: 4) {
                        ForEach([
                            ("low", L("精简", "Low")),
                            ("medium", L("均衡", "Med")),
                            ("high", L("深入", "High")),
                            ("xhigh", L("极深", "XHigh"))
                        ], id: \.0) { (key, title) in
                            let active = vm.reasoningEffort == key
                            Button {
                                vm.reasoningEffort = key
                            } label: {
                                Text(title)
                                    .font(.system(size: 10.5, weight: active ? .bold : .medium))
                                    .frame(maxWidth: .infinity)
                                    .padding(.vertical, 3.5)
                                    .background(
                                        RoundedRectangle(cornerRadius: 5)
                                            .fill(active ? Color.accentColor.opacity(0.18) : Color.primary.opacity(0.05))
                                    )
                                    .overlay(
                                        RoundedRectangle(cornerRadius: 5)
                                            .strokeBorder(active ? Color.accentColor.opacity(0.65) : Color.clear, lineWidth: 1)
                                    )
                                    .foregroundStyle(active ? Color.accentColor : Color.secondary)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }

            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 5) {
                    Text(L("上下文窗口 (最高 256K)", "Context Window (Up to 256K)"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    TextField(
                        "K",
                        value: Binding(
                            get: { vm.contextLengthK },
                            set: { vm.contextLengthK = $0.clamped(to: 4...256) }
                        ),
                        format: .number
                    )
                    .textFieldStyle(.roundedBorder)
                    .controlSize(.small)
                    .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                    .multilineTextAlignment(.trailing)
                    .frame(width: 50)
                    .onSubmit {
                        Task { await vm.syncContextLengthToColab(announce: true) }
                    }
                    Text("K")
                        .font(.caption.weight(.semibold))
                    Stepper(
                        "",
                        value: Binding(
                            get: { vm.contextLengthK },
                            set: { newK in
                                vm.contextLengthK = newK.clamped(to: 4...256)
                                Task { await vm.syncContextLengthToColab(announce: true) }
                            }
                        ),
                        in: 4...256,
                        step: 4
                    )
                    .labelsHidden()
                    .controlSize(.small)
                }

                Slider(
                    value: Binding(
                        get: { Double(vm.contextLengthK) },
                        set: { vm.contextLengthK = Int(($0 / 4.0).rounded() * 4.0).clamped(to: 4...256) }
                    ),
                    in: 4...256,
                    onEditingChanged: { editing in
                        if !editing {
                            Task { await vm.syncContextLengthToColab(announce: true) }
                        }
                    }
                )

                HStack(spacing: 4) {
                    ForEach([8, 16, 32, 64, 128, 256], id: \.self) { k in
                        let active = vm.contextLengthK == k
                        Button {
                            vm.contextLengthK = k
                            Task { await vm.syncContextLengthToColab(announce: true) }
                        } label: {
                            Text("\(k)K")
                                .font(.system(size: 10, weight: active ? .bold : .medium, design: .monospaced))
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 3)
                                .background(
                                    RoundedRectangle(cornerRadius: 5)
                                        .fill(active ? Color.accentColor.opacity(0.18) : Color.primary.opacity(0.05))
                                )
                                .overlay(
                                    RoundedRectangle(cornerRadius: 5)
                                        .strokeBorder(active ? Color.accentColor.opacity(0.65) : Color.clear, lineWidth: 1)
                                )
                                .foregroundStyle(active ? Color.accentColor : Color.secondary)
                        }
                        .buttonStyle(.plain)
                    }
                }

                Text(L(
                    "总容量 \(vm.contextLengthTokens) Tokens" + (vm.loadedContextLengthTokens > 0 ? " · 当前已加载 \(vm.loadedContextLengthTokens / 1024)K" : ""),
                    "Capacity \(vm.contextLengthTokens) tokens" + (vm.loadedContextLengthTokens > 0 ? " · Loaded \(vm.loadedContextLengthTokens / 1024)K" : "")
                ))
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .monospacedDigit()
            }

            VStack(alignment: .leading, spacing: 3) {
                HStack {
                    Text(L("最大输出长度 (含思考链)", "Max Output Tokens (incl. Thinking)"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text("\(Int(vm.maxNewTokens)) Tokens")
                        .font(.caption.weight(.medium))
                        .monospacedDigit()
                }
                Slider(
                    value: Binding(
                        get: { vm.maxNewTokens },
                        set: { vm.maxNewTokens = (($0 / 512).rounded() * 512).clamped(to: 1024...65536) }
                    ),
                    in: 1024...65536
                )
            }

            VStack(alignment: .leading, spacing: 3) {
                HStack {
                    Text(L("采样温度 (Temperature)", "Temperature"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text("\(fmt(vm.temperature, 2)) · Top-P \(fmt(vm.topP, 2)) · Top-K 20")
                        .font(.caption.weight(.medium))
                        .monospacedDigit()
                }
                Slider(value: $vm.temperature, in: 0.1...1.5)
            }

            Button {
                vm.chatHistory.removeAll()
            } label: {
                HStack(spacing: 4) {
                    Image(systemName: "trash")
                        .font(.caption)
                    Text(L("清空多轮对话历史", "Clear Chat History"))
                }
                .frame(maxWidth: .infinity)
            }
            .controlSize(.small)
            .disabled(vm.chatHistory.isEmpty || vm.isGenerating)

        case .image:
            VStack(alignment: .leading, spacing: 4) {
                Text(L("输出画幅", "Output Aspect & Resolution"))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Picker(L("画幅", "Resolution"), selection: $vm.selectedImageResolution) {
                    ForEach(vm.activeImageResolutions) { opt in
                        Text(opt.label).tag(opt)
                    }
                }
                .labelsHidden()
                .frame(maxWidth: .infinity)
            }

            if vm.isMiniMaxH3ImageModel {
                HStack {
                    Text(L("采样步数", "Sampling Steps"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(L("6 步 (PDD 蒸馏固定)", "6 steps (PDD Distilled)"))
                        .font(.caption.weight(.medium))
                        .foregroundStyle(.primary)
                        .monospacedDigit()
                }
                .padding(.vertical, 2)
            } else {
                VStack(alignment: .leading, spacing: 3) {
                    HStack {
                        Text(L("采样步数", "Sampling Steps"))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Spacer()
                        Text(L("\(Int(vm.inferenceSteps)) 步", "\(Int(vm.inferenceSteps)) steps"))
                            .font(.caption.weight(.medium))
                            .monospacedDigit()
                    }
                    Slider(
                        value: Binding(
                            get: { vm.inferenceSteps },
                            set: { vm.inferenceSteps = $0.rounded().clamped(to: 4...50) }
                        ),
                        in: 4...50
                    )
                }
            }

            if vm.selectedModelId == "z_image_turbo" && vm.taskModeId == "i2i_edit" {
                VStack(alignment: .leading, spacing: 3) {
                    HStack {
                        Text(L("重绘幅度", "Denoising Strength"))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Spacer()
                        Text(fmt(vm.denoisingStrength, 2))
                            .font(.caption.weight(.medium))
                            .monospacedDigit()
                    }
                    Slider(value: $vm.denoisingStrength, in: 0.20...1.0)
                }
            }

            seedAndBatchControls(unitLabelZh: "张")

        case .videoAudio, .video:
            VStack(alignment: .leading, spacing: 4) {
                Text(L("视频分辨率", "Video Resolution"))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Picker(L("分辨率", "Resolution"), selection: $vm.selectedVideoResolution) {
                    ForEach(VIDEO_RESOLUTIONS) { opt in
                        Text(opt.label).tag(opt)
                    }
                }
                .labelsHidden()
                .frame(maxWidth: .infinity)
            }

            VStack(alignment: .leading, spacing: 5) {
                HStack {
                    Text(L("视频总帧数 (4~15 秒)", "Total Frames (4–15s)"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(L(
                        "\(Int(vm.numFrames)) 帧 · 约 \(fmt(vm.numFrames / vm.fps, 1)) 秒",
                        "\(Int(vm.numFrames)) frames · ~\(fmt(vm.numFrames / vm.fps, 1))s"
                    ))
                        .font(.caption.weight(.medium))
                        .monospacedDigit()
                }
                Slider(
                    value: Binding(
                        get: { vm.numFrames },
                        set: { vm.numFrames = (((($0 - 5) / 17).rounded() * 17) + 5).clamped(to: 90...362) }
                    ),
                    in: 90...362
                )
                HStack(spacing: 4) {
                    ForEach([(90, "4s"), (124, "5s"), (192, "8s"), (243, "10s"), (294, "12s"), (362, "15s")], id: \.0) { frames, tag in
                        let isSel = Int(vm.numFrames) == frames
                        Button {
                            vm.numFrames = Double(frames)
                        } label: {
                            Text(tag)
                                .font(.system(size: 10, weight: isSel ? .semibold : .regular, design: .monospaced))
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 2.5)
                                .background(
                                    RoundedRectangle(cornerRadius: 5, style: .continuous)
                                        .fill(isSel ? Color.accentColor.opacity(0.18) : Color.secondary.opacity(0.10))
                                )
                                .overlay(
                                    RoundedRectangle(cornerRadius: 5, style: .continuous)
                                        .stroke(isSel ? Color.accentColor.opacity(0.55) : Color.clear, lineWidth: 1)
                                )
                                .foregroundStyle(isSel ? Color.accentColor : Color.secondary)
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            VStack(alignment: .leading, spacing: 3) {
                HStack {
                    Text(L("采样步数", "Sampling Steps"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(L("\(Int(vm.inferenceSteps)) 步", "\(Int(vm.inferenceSteps)) steps"))
                        .font(.caption.weight(.medium))
                        .monospacedDigit()
                }
                Slider(
                    value: Binding(
                        get: { vm.inferenceSteps },
                        set: { vm.inferenceSteps = (($0 / 5).rounded() * 5).clamped(to: 10...60) }
                    ),
                    in: 10...60
                )
            }

            seedAndBatchControls(unitLabelZh: "条")
        }
    }

    @ViewBuilder
    func seedAndBatchControls(unitLabelZh: String) -> some View {
        HStack {
            Text(L("随机种子", "Seed"))
                .font(.caption)
                .foregroundStyle(.secondary)
            Spacer()
            TextField(L("种子", "Seed"), value: $vm.seed, format: .number.grouping(.never))
                .textFieldStyle(.roundedBorder)
                .controlSize(.small)
                .frame(width: 96)
                .disabled(vm.randomizeSeed)
            Toggle(L("随机", "Random"), isOn: $vm.randomizeSeed)
                .toggleStyle(.checkbox)
                .font(.caption)
        }

        HStack(spacing: 8) {
            Text(L("批量连抽", "Batch Size"))
                .font(.caption)
                .foregroundStyle(.secondary)
            Spacer(minLength: 8)
            HStack(spacing: 2) {
                ForEach([1, 2, 3, 4], id: \.self) { count in
                    let isSelected = vm.batchCount == count
                    Button {
                        withAnimation(.easeInOut(duration: 0.14)) {
                            vm.batchCount = count
                        }
                    } label: {
                        Text(L("\(count) \(unitLabelZh)", "\(count)×"))
                            .font(.system(size: 11.5, weight: isSelected ? .semibold : .regular))
                            .foregroundStyle(isSelected ? Color.white : Color.primary)
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 4)
                            .background(
                                RoundedRectangle(cornerRadius: 6)
                                    .fill(isSelected ? Color.accentColor : Color.clear)
                            )
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(2)
            .frame(width: 192)
            .background(
                RoundedRectangle(cornerRadius: 8)
                    .fill(Color.primary.opacity(colorScheme == .dark ? 0.12 : 0.06))
            )
        }
    }
}

