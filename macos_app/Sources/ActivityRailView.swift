import SwiftUI
import AppKit

// MARK: - 左侧极细竖直 Activity Rail (48pt) & 隧道与服务聚合抽屉

struct ActivityRailView: View {
    @ObservedObject var vm: StudioViewModel
    let palette: StudioPalette
    let openSettings: (SettingsTab) -> Void

    private var activeTunnelCount: Int {
        var count = 0
        if vm.localGatewayRunning { count += 1 }
        if vm.portForwardRunning { count += 1 }
        count += vm.sshForwards.count
        if vm.comfyRunning { count += 1 }
        return count
    }

    private var modelHubActiveCount: Int {
        vm.loadedModelIds.count + vm.sshServeSessions.count
    }

    private var isModelHubBusy: Bool {
        vm.isDownloadingWeights || vm.isLoadingModel || vm.sshModelDownloading || vm.colabBareDownloading || vm.comfyDownloadingWeight
    }

    var body: some View {
        VStack(spacing: 6) {
            VStack(spacing: 6) {
                railTabButton(.colab)
                railTabButton(.ssh)
                railTabButton(.modelHub)
                railTabButton(.services)
                railTabButton(.monitor)
                railTabButton(.mesh)
            }
            .padding(.top, 10)

            Spacer(minLength: 8)

            Divider()
                .padding(.horizontal, 10)

            VStack(spacing: 6) {
                // 隐私录屏打码一键开关
                Button {
                    vm.maskServerURL.toggle()
                    vm.appendLocalLog(
                        source: .system,
                        level: .info,
                        message: vm.maskServerURL
                            ? L("已开启录屏/截图打码保护（隐藏邮箱与服务地址）", "Screen-share privacy masking enabled")
                            : L("已关闭录屏/截图打码保护", "Screen-share privacy masking disabled")
                    )
                } label: {
                    railUtilityIcon(
                        systemName: vm.maskServerURL ? "eye.slash.fill" : "eye",
                        isActive: vm.maskServerURL,
                        activeTint: .orange
                    )
                }
                .buttonStyle(.plain)
                .help(vm.maskServerURL
                      ? L("录屏打码：已开启（点击关闭）", "Privacy mask: ON (click to disable)")
                      : L("录屏 / 截图打码：已关闭（点击一键隐藏邮箱和隧道地址）", "Privacy mask: OFF (click to redact email & URLs)"))
                .accessibilityIdentifier("rail.privacyToggle")
                .accessibilityLabel(L("录屏打码开关", "Privacy mask toggle"))

                // 使用指南
                Button {
                    vm.openOnboardingGuide(step: 0)
                } label: {
                    railUtilityIcon(systemName: "book.pages", isActive: false)
                }
                .buttonStyle(.plain)
                .help(L("打开 EpochDesk 使用指南与入门教程 (⌘⇧/)", "Open EpochDesk Quick Start Guide (⌘⇧/)"))
                .accessibilityIdentifier("app.guideButton")
                .accessibilityLabel(L("使用指南", "User Guide"))

                // 设置
                Button {
                    openSettings(vm.settingsTab)
                } label: {
                    ZStack(alignment: .topTrailing) {
                        railUtilityIcon(systemName: "gearshape", isActive: false)
                        if !vm.costGuardWarningMessage.isEmpty {
                            Circle()
                                .fill(Color.orange)
                                .frame(width: 6.5, height: 6.5)
                                .offset(x: -4, y: 4)
                        }
                    }
                }
                .buttonStyle(.plain)
                .help(L("打开设置 (⌘,)：工作区模式、环境信息显示、账号 Token、费用保护与 MCP", "Open Settings (⌘,): workspace mode, environment display, accounts & tokens, cost guard, MCP"))
                .accessibilityIdentifier("app.settingsButton")
                .accessibilityLabel(L("打开设置", "Open Settings"))
            }
            .padding(.bottom, 10)
        }
        .frame(width: 48)
        .frame(maxHeight: .infinity)
        .background(palette.railBackground)
    }

    private func railTabButton(_ tab: LeftRailTab) -> some View {
        let isSelected = vm.isLeftDrawerVisible && vm.activeRailTab == tab
        return Button {
            withAnimation(.easeInOut(duration: 0.16)) {
                vm.selectRailTab(tab, allowCollapse: true)
            }
        } label: {
            ZStack(alignment: .leading) {
                RoundedRectangle(cornerRadius: 2)
                    .fill(isSelected ? Color.accentColor : Color.clear)
                    .frame(width: 2.5, height: 20)

                ZStack(alignment: .topTrailing) {
                    Image(systemName: isSelected ? tab.activeIcon : tab.icon)
                        .font(.system(size: 16, weight: isSelected ? .semibold : .medium))
                        .foregroundStyle(isSelected ? Color.accentColor : Color.secondary)
                        .frame(width: 34, height: 34)
                        .background(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .fill(isSelected ? Color.accentColor.opacity(0.14) : Color.clear)
                        )

                    railStatusBadge(for: tab)
                }
                .frame(maxWidth: .infinity)
            }
            .frame(width: 48, height: 36)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(railTooltip(for: tab))
        .accessibilityIdentifier("rail.tab.\(tab.rawValue)")
        .accessibilityLabel(tab.title)
        .accessibilityAddTraits(isSelected ? .isSelected : [])
    }

    @ViewBuilder
    private func railStatusBadge(for tab: LeftRailTab) -> some View {
        switch tab {
        case .colab:
            if vm.isConnected {
                statusDotPill(color: .green)
            } else if vm.isWakingColab || vm.isQueuingColab || !vm.costGuardWarningMessage.isEmpty {
                statusDotPill(color: .orange)
            }
        case .ssh:
            if vm.sshConnected {
                if !vm.sshGPUs.isEmpty {
                    miniCountBadge("\(vm.sshGPUs.count)", color: .green)
                } else {
                    statusDotPill(color: .green)
                }
            } else if vm.sshConnecting {
                statusDotPill(color: .orange)
            }
        case .modelHub:
            if isModelHubBusy {
                statusDotPill(color: .cyan)
            } else if modelHubActiveCount > 0 {
                miniCountBadge("\(modelHubActiveCount)", color: Color.accentColor)
            }
        case .services:
            if activeTunnelCount > 0 {
                miniCountBadge("\(activeTunnelCount)", color: .green)
            } else if vm.researchServerRunning {
                statusDotPill(color: Color.green.opacity(0.75))
            }
        case .monitor:
            if vm.monitorUnreadCount > 0 {
                miniCountBadge(vm.monitorUnreadCount > 99 ? "99+" : "\(vm.monitorUnreadCount)", color: .red)
            } else if vm.hasActiveMachineMonitorWatch {
                statusDotPill(color: .green)
            }
        case .mesh:
            if vm.isEasyTierDownloading {
                statusDotPill(color: .cyan)
            } else if vm.onlineRemoteMeshNodeCount > 0 {
                miniCountBadge("\(vm.onlineRemoteMeshNodeCount)", color: vm.hasDegradedMeshNode ? .orange : .green)
            } else if vm.meshStatus.config.enabled {
                statusDotPill(color: vm.hasDegradedMeshNode ? .orange : Color.accentColor)
            }
        }
    }

    private func statusDotPill(color: Color) -> some View {
        Circle()
            .fill(color)
            .frame(width: 7, height: 7)
            .overlay(Circle().stroke(palette.railBackground, lineWidth: 1.2))
            .offset(x: -2, y: 3)
    }

    private func miniCountBadge(_ text: String, color: Color) -> some View {
        Text(text)
            .font(.system(size: 8.5, weight: .bold, design: .monospaced))
            .foregroundStyle(.white)
            .padding(.horizontal, 3.5)
            .padding(.vertical, 0.5)
            .background(Capsule().fill(color))
            .overlay(Capsule().stroke(palette.railBackground, lineWidth: 1))
            .offset(x: 1, y: 1)
    }

    private func railUtilityIcon(systemName: String, isActive: Bool, activeTint: Color = .accentColor) -> some View {
        Image(systemName: systemName)
            .font(.system(size: 14.5, weight: isActive ? .semibold : .medium))
            .foregroundStyle(isActive ? activeTint : Color.secondary)
            .frame(width: 34, height: 32)
            .background(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(isActive ? activeTint.opacity(0.14) : Color.clear)
            )
            .contentShape(Rectangle())
    }

    private func railTooltip(for tab: LeftRailTab) -> String {
        switch tab {
        case .colab:
            let state = vm.isConnected
                ? L("在线 · \(vm.displayGpuName)", "Online · \(vm.displayGpuName)")
                : L("离线 · 已选 \(vm.wakeGPUChoice)", "Offline · \(vm.wakeGPUChoice)")
            let bal = vm.cliLoggedIn ? " · \(fmt(vm.displayRemainingCU, 1)) CU" : ""
            return L("Colab 算力（⌘1）· \(state)\(bal)", "Colab Compute (⌘1) · \(state)\(bal)")
        case .ssh:
            let host = vm.selectedSSHHostAlias.isEmpty ? L("未选主机", "No host") : vm.selectedSSHHostAlias
            let state = vm.sshConnected ? L("已连接 · \(vm.sshGPUs.count) 卡", "Connected · \(vm.sshGPUs.count) GPUs") : L("未连接", "Disconnected")
            return L("SSH 机器（⌘2）· \(host) · \(state)", "SSH Hosts (⌘2) · \(host) · \(state)")
        case .modelHub:
            return L(
                "模型中心（⌘3）· HuggingFace & 魔搭社区 · 一键拉取与部署",
                "Model Hub (⌘3) · HuggingFace & ModelScope · Pull & Serve"
            )
        case .services:
            return L(
                "隧道与本地服务（⌘4）· 科研服务 :\(vm.researchServerPort) / 按需代理 :\(vm.localGatewayPort) / SSH 转发",
                "Tunnels & Services (⌘4) · Research :\(vm.researchServerPort) / Proxy :\(vm.localGatewayPort) / Forwards"
            )
        case .monitor:
            let state = vm.monitorConfig.enabled
                ? L("自动监控中", "Auto-monitor ON")
                : L("已暂停", "Paused")
            let subCount = vm.monitorConfig.colab.subscribed_gpus.count
                + vm.monitorConfig.ssh_hosts.filter(\.enabled).count
                + vm.monitorConfig.watched_processes.count
            let unread = vm.monitorUnreadCount > 0
                ? L(" · \(vm.monitorUnreadCount) 条未读告警", " · \(vm.monitorUnreadCount) unread")
                : ""
            return L(
                "监控订阅（⌘5）· \(state) · \(subCount) 项订阅\(unread)",
                "Machine Monitor (⌘5) · \(state) · \(subCount) active\(unread)"
            )
        case .mesh:
            let state = vm.meshStatus.config.enabled
                ? L("已启用 · \(vm.onlineRemoteMeshNodeCount) 远端在线", "Enabled · \(vm.onlineRemoteMeshNodeCount) remote online")
                : L("未启用", "Off")
            return L("节点与自组网（⌘6）· \(state)", "Mesh & Multi-Node (⌘6) · \(state)")
        }
    }
}

// MARK: - Rail 第 4 项：隧道与本地服务聚合抽屉

struct ServicesDrawerView: View {
    @ObservedObject var vm: StudioViewModel
    let palette: StudioPalette
    let openSettings: (SettingsTab) -> Void

    @State private var copiedTag: String = ""

    private var sshReverseResearchForward: SSHForwardItem? {
        vm.sshForwards.first(where: {
            $0.host == vm.selectedSSHHostAlias && $0.mode == "remote" && $0.remote_port == vm.researchServerPort
        })
    }

    var body: some View {
        VStack(spacing: 12) {
            // 1. 本地核心服务 (:8790 科研驾驶舱 & :8787 按需代理)
            SidebarCard(
                title: L("本地核心服务", "Local Core Services"),
                icon: "desktopcomputer",
                badge: vm.researchServerRunning ? ":\(vm.researchServerPort)" : nil
            ) {
                VStack(alignment: .leading, spacing: 8) {
                    // Research Server :8790
                    HStack(spacing: 6) {
                        StatusDot(color: vm.researchServerRunning ? .green : .orange)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(L("科研驾驶舱后端", "Research Server"))
                                .font(.system(size: 11.5, weight: .semibold))
                            Text("http://127.0.0.1:\(vm.researchServerPort)")
                                .font(.system(size: 10, design: .monospaced))
                                .foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button(vm.researchServerRunning ? L("重启", "Restart") : L("启动", "Start")) {
                            Task { await vm.ensureResearchServerRunning(forceRestart: vm.researchServerRunning) }
                        }
                        .controlSize(.mini)
                    }

                    Divider()

                    // Local On-Demand API Proxy :8787
                    HStack(spacing: 6) {
                        StatusDot(color: vm.localGatewayRunning ? .green : .secondary.opacity(0.45))
                        VStack(alignment: .leading, spacing: 1) {
                            Text(L("按需冷启动代理", "On-Demand Proxy"))
                                .font(.system(size: 11.5, weight: .semibold))
                            Text(vm.localGatewayRunning
                                 ? "\(vm.localGatewayBaseURL)/v1"
                                 : L("未启动（支持 OpenAI / Anthropic）", "Stopped (OpenAI / Anthropic)"))
                                .font(.system(size: 10, design: .monospaced))
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                                .truncationMode(.middle)
                        }
                        Spacer()
                        Button(vm.localGatewayRunning ? L("停止", "Stop") : L("启动", "Start")) {
                            Task {
                                if vm.localGatewayRunning {
                                    vm.stopLocalGateway()
                                } else {
                                    await vm.startLocalGateway()
                                }
                            }
                        }
                        .controlSize(.mini)
                        .buttonStyle(.borderedProminent)
                        .tint(vm.localGatewayRunning ? .red : .accentColor)
                    }

                    if vm.localGatewayRunning {
                        HStack(spacing: 6) {
                            quickCopyPill("OpenAI", value: "\(vm.localGatewayBaseURL)/v1")
                            quickCopyPill("Anthropic", value: vm.localGatewayBaseURL)
                            quickCopyPill("ComfyUI", value: vm.comfyGatewayBaseURL)
                        }
                    }

                    HStack {
                        Spacer()
                        Button(L("Agent / MCP 配置…", "Agent & MCP Settings…")) {
                            openSettings(.agent)
                        }
                        .buttonStyle(.link)
                        .font(.caption2)
                    }
                }
            }

            // 2. Colab SSH 端口转发
            SidebarCard(
                title: L("Colab SSH 端口转发", "Colab Port Forwarding"),
                icon: "lock.shield",
                badge: vm.portForwardRunning ? L("运行中", "Active") : nil
            ) {
                VStack(alignment: .leading, spacing: 7) {
                    HStack(spacing: 6) {
                        StatusDot(color: vm.portForwardRunning ? .green : .secondary.opacity(0.45))
                        Text(vm.portForwardRunning ? vm.portForwardStatusText : L("未建立 Colab 端口转发", "No active Colab tunnel"))
                            .font(.system(size: 10.5, design: .monospaced))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                            .truncationMode(.tail)
                        Spacer()
                        Button(vm.portForwardRunning ? L("停止", "Stop") : L("启动", "Start")) {
                            Task {
                                if vm.portForwardRunning {
                                    vm.stopPortForwarding()
                                } else {
                                    await vm.startPortForwarding(switchServerURLToLocal: vm.preferLocalSSHForward)
                                }
                            }
                        }
                        .controlSize(.mini)
                        .disabled(!vm.cliLoggedIn && !vm.portForwardRunning)
                    }

                    let enabledRules = vm.portForwardRules.filter { $0.enabled }
                    if !enabledRules.isEmpty {
                        ForEach(enabledRules) { rule in
                            HStack(spacing: 5) {
                                Text(rule.label)
                                    .font(.system(size: 10.5, weight: .medium))
                                    .lineLimit(1)
                                Spacer()
                                Text(":\(rule.localPort)→:\(rule.remotePort)")
                                    .font(.system(size: 10, design: .monospaced))
                                    .foregroundStyle(.secondary)
                                if vm.portForwardRunning {
                                    Button(L("打开", "Open")) {
                                        vm.openResearchTab(title: rule.label, url: rule.localURLString)
                                    }
                                    .controlSize(.mini)
                                }
                            }
                            .padding(.horizontal, 6)
                            .padding(.vertical, 3.5)
                            .background(RoundedRectangle(cornerRadius: 6).fill(Color.primary.opacity(0.035)))
                        }
                    }

                    HStack {
                        Spacer()
                        Button(L("管理转发规则…", "Edit Rules…")) {
                            openSettings(.colab)
                        }
                        .buttonStyle(.link)
                        .font(.caption2)
                    }
                }
            }

            // 3. SSH 双向隧道 (-L / -R)
            SidebarCard(
                title: L("SSH 双向隧道 (-L / -R)", "SSH Tunnels (-L / -R)"),
                icon: "arrow.left.arrow.right.circle",
                badge: vm.sshForwards.isEmpty ? nil : "\(vm.sshForwards.count)"
            ) {
                VStack(alignment: .leading, spacing: 7) {
                    if vm.sshConnected {
                        Toggle(isOn: Binding(
                            get: { sshReverseResearchForward != nil },
                            set: { enabled in
                                Task {
                                    if enabled {
                                        await vm.startSSHForward(mode: "remote", localPort: vm.researchServerPort, remotePort: vm.researchServerPort)
                                    } else if let rev = sshReverseResearchForward {
                                        await vm.stopSSHForward(id: rev.id)
                                    }
                                }
                            }
                        )) {
                            Text(L("科研遥测回传隧道 (-R :\(vm.researchServerPort))", "Research Reverse Tunnel (-R :\(vm.researchServerPort))"))
                                .font(.caption)
                        }
                        .toggleStyle(.switch)
                        .controlSize(.mini)
                    }

                    if vm.sshForwards.isEmpty {
                        Text(vm.sshConnected
                             ? L("当前无活跃 SSH 端口转发，可在「SSH 机器」或「模型中心」自动创建。", "No active SSH port forwards.")
                             : L("连接 SSH 主机后可建立 -L / -R 端口转发。", "Connect an SSH host to manage -L / -R tunnels."))
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    } else {
                        ForEach(vm.sshForwards) { fwd in
                            HStack(spacing: 5) {
                                Text(fwd.mode == "remote" ? "-R" : "-L")
                                    .font(.system(size: 9.5, weight: .bold, design: .monospaced))
                                    .foregroundStyle(fwd.mode == "remote" ? .orange : .green)
                                    .padding(.horizontal, 4)
                                    .padding(.vertical, 1)
                                    .background(RoundedRectangle(cornerRadius: 4).fill((fwd.mode == "remote" ? Color.orange : Color.green).opacity(0.14)))
                                Text("\(fwd.host) :\(fwd.local_port)↔:\(fwd.remote_port)")
                                    .font(.system(size: 10, design: .monospaced))
                                    .lineLimit(1)
                                Spacer()
                                if fwd.mode == "local" {
                                    Button(L("打开", "Open")) {
                                        vm.openResearchTab(title: "\(fwd.host):\(fwd.local_port)", url: fwd.url ?? "http://127.0.0.1:\(fwd.local_port)")
                                    }
                                    .controlSize(.mini)
                                }
                                Button {
                                    Task { await vm.stopSSHForward(id: fwd.id) }
                                } label: {
                                    Image(systemName: "xmark.circle.fill")
                                        .font(.caption2)
                                        .foregroundStyle(.secondary)
                                }
                                .buttonStyle(.plain)
                            }
                            .padding(.horizontal, 6)
                            .padding(.vertical, 4)
                            .background(RoundedRectangle(cornerRadius: 6).fill(Color.primary.opacity(0.04)))
                        }
                    }
                }
            }

            // 4. SSH 上已部署的推理服务与 ComfyUI 快捷入口
            if !vm.sshServeSessions.isEmpty || vm.comfyRunning {
                SidebarCard(
                    title: L("在线推理与画布端点", "Active Model & Canvas Endpoints"),
                    icon: "bolt.horizontal.circle",
                    badge: "\(vm.sshServeSessions.count + (vm.comfyRunning ? 1 : 0))"
                ) {
                    VStack(alignment: .leading, spacing: 6) {
                        if vm.comfyRunning {
                            let comfyTabURL = vm.localGatewayRunning ? vm.comfyGatewayBaseURL : vm.comfyPublicURL
                            HStack(spacing: 6) {
                                StatusDot(color: .green)
                                Text("Colab ComfyUI")
                                    .font(.system(size: 11, weight: .semibold))
                                Spacer()
                                Button(L("中栏打开", "Tab")) {
                                    vm.openResearchTab(title: "ComfyUI", url: comfyTabURL)
                                }
                                .controlSize(.mini)
                                .disabled(comfyTabURL.isEmpty)
                                Button(L("浏览器", "Web")) {
                                    vm.openComfyUIInBrowser()
                                }
                                .controlSize(.mini)
                            }
                        }

                        ForEach(vm.sshServeSessions) { sess in
                            let hasLocalURL = !sess.local_url.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                            HStack(spacing: 6) {
                                StatusDot(color: .green)
                                VStack(alignment: .leading, spacing: 1) {
                                    Text("\(sess.engine.uppercased()) · \(sess.model_name)")
                                        .font(.system(size: 10.5, weight: .semibold))
                                        .lineLimit(1)
                                    Text(hasLocalURL
                                         ? sess.local_url
                                         : L("远端 :\(sess.remote_port)（未转发）", "Remote :\(sess.remote_port) (unforwarded)"))
                                        .font(.system(size: 9.5, design: .monospaced))
                                        .foregroundStyle(.secondary)
                                        .lineLimit(1)
                                }
                                Spacer()
                                if hasLocalURL {
                                    quickCopyPill(L("复制", "Copy"), value: sess.local_url)
                                    if sess.engine == SSHServeEngine.comfyui.rawValue {
                                        Button(L("打开", "Open")) {
                                            vm.openResearchTab(title: "ComfyUI (\(sess.host))", url: sess.local_url)
                                        }
                                        .controlSize(.mini)
                                    }
                                }
                                Button {
                                    Task { await vm.stopSSHServeSession(sess) }
                                } label: {
                                    Image(systemName: "stop.circle.fill")
                                        .font(.caption)
                                        .foregroundStyle(.red)
                                }
                                .buttonStyle(.plain)
                                .help(L("停止远端推理会话与端口转发", "Stop remote serving session & tunnel"))
                            }
                            .padding(.horizontal, 6)
                            .padding(.vertical, 4)
                            .background(RoundedRectangle(cornerRadius: 6).fill(Color.primary.opacity(0.04)))
                        }
                    }
                }
            }
        }
    }

    private func quickCopyPill(_ label: String, value: String) -> some View {
        let isCopied = copiedTag == "\(label):\(value)"
        return Button {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(value, forType: .string)
            copiedTag = "\(label):\(value)"
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.3) {
                if copiedTag == "\(label):\(value)" { copiedTag = "" }
            }
        } label: {
            Text(isCopied ? L("已复制", "Copied") : label)
                .font(.system(size: 9.5, weight: .semibold))
                .foregroundStyle(isCopied ? Color.green : Color.accentColor)
                .padding(.horizontal, 6)
                .padding(.vertical, 2.5)
                .background(Capsule().fill((isCopied ? Color.green : Color.accentColor).opacity(0.12)))
        }
        .buttonStyle(.plain)
    }
}
