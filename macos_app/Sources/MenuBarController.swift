import AppKit
import Combine
import SwiftUI

// MARK: - macOS 菜单栏常驻状态栏控制器（实时显示 CU 燃烧速率、预算告警与一键释放实例）

@MainActor
final class EpochDeskMenuBarController: NSObject, NSMenuDelegate {
    static let shared = EpochDeskMenuBarController()

    private var statusItem: NSStatusItem?
    private let statusMenu = NSMenu()
    private var lastSymbolName: String = ""
    private var lastButtonTitle: String? = nil
    private weak var vm: StudioViewModel?
    private var cancellables: Set<AnyCancellable> = []
    var openMainWindow: (() -> Void)?

    func attach(to viewModel: StudioViewModel) {
        self.vm = viewModel
        if statusItem == nil {
            let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
            statusMenu.delegate = self
            item.menu = statusMenu
            statusItem = item
        }
        cancellables.removeAll()

        viewModel.objectWillChange
            .debounce(for: .milliseconds(250), scheduler: RunLoop.main)
            .sink { [weak self] _ in
                self?.refreshMenuBar()
            }
            .store(in: &cancellables)

        refreshMenuBar()
    }

    func refreshMenuBar() {
        guard let statusItem, let vm, let button = statusItem.button else { return }
        let rate = vm.displayBurnRate
        let isBurning = rate > 0.01 || vm.activeVMCount > 0 || vm.isConnected
        let isQueuing = vm.isQueuingColab
        let isQueue412 = isQueuing && vm.colabQueueBlockedBy412
        let activeSSHAliases = Set(vm.monitorConfig.ssh_hosts.filter(\.enabled).map(\.alias))
        let subscribedSSHSnapshots = vm.monitorSSHSnapshots.filter { activeSSHAliases.contains($0.alias) }
        let onlineSSH = subscribedSSHSnapshots.filter { $0.ok && $0.connected }
        let unreadCount = vm.monitorUnreadCount
        let hasCostWarning = !vm.costGuardWarningMessage.isEmpty
        let hasWarning = hasCostWarning || unreadCount > 0 || isQueue412

        let symbolName: String
        if hasWarning {
            symbolName = "exclamationmark.triangle.fill"
        } else if isBurning {
            symbolName = "bolt.fill"
        } else if isQueuing {
            symbolName = "hourglass"
        } else if !onlineSSH.isEmpty {
            symbolName = "server.rack"
        } else if vm.localGatewayRunning {
            symbolName = "network"
        } else {
            symbolName = "cloud"
        }

        let unreadSuffix = unreadCount > 0 ? " (!\(unreadCount))" : ""
        let newTitle: String
        if isBurning {
            let shortGpu = Self.shortGpuLabel(vm.gpuName, fallback: vm.wakeGPUChoice)
            let sshTag = onlineSSH.isEmpty ? "" : " · \(onlineSSH.count) SSH"
            newTitle = String(format: " %@ · %.2f CU/h%@%@", shortGpu, rate, sshTag, unreadSuffix)
        } else if isQueuing {
            let gpuTag = vm.colabQueueTargetGPU.isEmpty ? vm.wakeGPUChoice : vm.colabQueueTargetGPU
            let prefix = L("排队", "Queue")
            let suffix412 = isQueue412 ? " 412" : ""
            newTitle = " \(prefix) \(gpuTag) #\(vm.colabQueueAttempt)\(suffix412)\(unreadSuffix)"
        } else if let topSSH = onlineSSH.first {
            let sshSummary = Self.shortSSHBarSummary(topSSH, totalOnline: onlineSSH.count)
            newTitle = " \(sshSummary)\(unreadSuffix)"
        } else if vm.localGatewayRunning {
            newTitle = " GW:\(vm.localGatewayPort)\(unreadSuffix)"
        } else if unreadCount > 0 {
            newTitle = " !\(unreadCount)"
        } else {
            newTitle = ""
        }

        if symbolName != lastSymbolName {
            lastSymbolName = symbolName
            let img = NSImage(systemSymbolName: symbolName, accessibilityDescription: "EpochDesk")
            img?.isTemplate = true
            button.image = img
            button.imagePosition = .imageLeading
        }
        if newTitle != lastButtonTitle {
            lastButtonTitle = newTitle
            button.title = newTitle
        }
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        guard let vm else { return }
        let rate = vm.displayBurnRate
        let isBurning = rate > 0.01 || vm.activeVMCount > 0 || vm.isConnected
        let activeSSHAliases = Set(vm.monitorConfig.ssh_hosts.filter(\.enabled).map(\.alias))
        let subscribedSSHSnapshots = vm.monitorSSHSnapshots.filter { activeSSHAliases.contains($0.alias) }
        let unreadCount = vm.monitorUnreadCount
        let hasCostWarning = !vm.costGuardWarningMessage.isEmpty

        // 1. 实时算力与扣费摘要
        let statusTitle: String
        if isBurning {
            statusTitle = String(
                format: L("运行中: %@ | 速率 %.2f CU/h", "Running: %@ | %.2f CU/h"),
                Self.shortGpuLabel(vm.gpuName, fallback: vm.wakeGPUChoice),
                rate
            )
        } else {
            statusTitle = L("当前空闲（0.00 CU/h）", "Idle (0.00 CU/h)")
        }
        let headerItem = NSMenuItem(title: statusTitle, action: nil, keyEquivalent: "")
        headerItem.isEnabled = false
        menu.addItem(headerItem)

        let balanceStr = String(
            format: L("账户余额: %.2f CU | 本次已用: %.2f CU", "Balance: %.2f CU | Session: %.2f CU"),
            vm.displayRemainingCU,
            vm.sessionCUUsed
        )
        let balanceItem = NSMenuItem(title: balanceStr, action: nil, keyEquivalent: "")
        balanceItem.isEnabled = false
        menu.addItem(balanceItem)

        let guardStr: String
        if vm.costGuardEnabled && (vm.sessionCULimit > 0 || vm.balanceFloorCU > 0) {
            let remoteTag = vm.remoteCostGuardActive ? L(" · 云端双保险", " · Remote Guard") : ""
            guardStr = String(
                format: L("预算守护: 单次 %.0f CU | 底线 %.0f CU | 本月 %.1f CU%@", "Cost Guard: Cap %.0f | Floor %.0f | Month %.1f CU%@"),
                vm.sessionCULimit,
                vm.balanceFloorCU,
                vm.monthlyCUUsed,
                remoteTag
            )
        } else {
            guardStr = String(
                format: L("本月累计: %.1f CU（预算止损未启用）", "Monthly Spend: %.1f CU (Cost Guard off)"),
                vm.monthlyCUUsed
            )
        }
        let guardItem = NSMenuItem(title: guardStr, action: nil, keyEquivalent: "")
        guardItem.isEnabled = false
        menu.addItem(guardItem)

        if vm.cliLoggedIn && !vm.accountEmail.isEmpty {
            let acctItem = NSMenuItem(
                title: L("当前账号: \(vm.displayAccountLabel)", "Account: \(vm.displayAccountLabel)"),
                action: nil,
                keyEquivalent: ""
            )
            if vm.savedGoogleAccounts.count > 1 {
                let sub = NSMenu()
                for acct in vm.savedGoogleAccounts {
                    let isCur = (acct.active == true || acct.email.lowercased() == vm.accountEmail.lowercased())
                    let balTag = acct.paid_balance.map { String(format: " (%.1f CU)", $0) } ?? ""
                    let item = NSMenuItem(
                        title: "\(isCur ? "✓ " : "")\(acct.email)\(balTag)",
                        action: #selector(handleSwitchAccount(_:)),
                        keyEquivalent: ""
                    )
                    item.representedObject = acct.email
                    item.target = self
                    item.isEnabled = !isCur
                    sub.addItem(item)
                }
                acctItem.submenu = sub
            } else {
                acctItem.isEnabled = false
            }
            menu.addItem(acctItem)
        }

        if hasCostWarning {
            let warnItem = NSMenuItem(title: "⚠️ " + vm.costGuardWarningMessage, action: nil, keyEquivalent: "")
            warnItem.isEnabled = false
            menu.addItem(warnItem)
        }

        if unreadCount > 0 {
            let alertItem = NSMenuItem(
                title: L("🔔 未读监控告警 (\(unreadCount)) — 点击查看", "🔔 Unread Monitor Alerts (\(unreadCount)) — View"),
                action: #selector(handleOpenMonitorTab),
                keyEquivalent: ""
            )
            alertItem.target = self
            menu.addItem(alertItem)
        }

        // 1.4 单机型持续排队状态与快捷取消
        if vm.isQueuingColab {
            menu.addItem(.separator())
            let gpuTag = vm.colabQueueTargetGPU.isEmpty ? vm.wakeGPUChoice : vm.colabQueueTargetGPU
            let detail = vm.colabQueueBlockedBy412
                ? L("HTTP 412 并发受限", "HTTP 412 Quota Blocked")
                : L("第 \(vm.colabQueueAttempt) 次 · \(vm.colabQueueElapsedText)", "#\(vm.colabQueueAttempt) · \(vm.colabQueueElapsedText)")
            let qStatusItem = NSMenuItem(
                title: L("⏳ 单机型排队: \(gpuTag) (\(detail))", "⏳ Single-GPU Queue: \(gpuTag) (\(detail))"),
                action: nil,
                keyEquivalent: ""
            )
            qStatusItem.isEnabled = false
            menu.addItem(qStatusItem)

            if vm.colabQueueBlockedBy412 {
                let releaseContinueItem = NSMenuItem(
                    title: L("释放旧实例并继续排队 (\(gpuTag))", "Release Old & Continue Queue (\(gpuTag))"),
                    action: #selector(handleReleaseAndContinueQueue),
                    keyEquivalent: ""
                )
                releaseContinueItem.target = self
                menu.addItem(releaseContinueItem)
            }

            let cancelQueueItem = NSMenuItem(
                title: L("取消单机型排队", "Cancel Single-GPU Queue"),
                action: #selector(handleCancelColabQueue),
                keyEquivalent: ""
            )
            cancelQueueItem.target = self
            menu.addItem(cancelQueueItem)
        }

        // 1.5 Colab 机型订阅状态
        let subscribedGPUs = vm.monitorConfig.colab.subscribed_gpus
        if !subscribedGPUs.isEmpty {
            menu.addItem(.separator())
            let colabSubHeader = NSMenuItem(
                title: L("Colab 机型订阅", "Colab GPU Subscriptions"),
                action: nil,
                keyEquivalent: ""
            )
            colabSubHeader.isEnabled = false
            menu.addItem(colabSubHeader)

            let snap = vm.monitorColabSnapshot
            let hasStock = (snap?.logged_in == true && snap?.ok == true)
            let parts = subscribedGPUs.map { gpu -> String in
                if !hasStock { return "\(gpu) ·" }
                return (snap?.isGPUAvailable(gpu) == true) ? "\(gpu) ✓" : "\(gpu) ✗"
            }
            let stockItem = NSMenuItem(
                title: "  " + parts.joined(separator: "   "),
                action: #selector(handleOpenMonitorTab),
                keyEquivalent: ""
            )
            stockItem.target = self
            menu.addItem(stockItem)
        }

        // 1.6 已订阅 SSH 主机状态
        if !subscribedSSHSnapshots.isEmpty {
            menu.addItem(.separator())
            let sshSubHeader = NSMenuItem(
                title: L("已订阅 SSH 主机", "Subscribed SSH Hosts"),
                action: nil,
                keyEquivalent: ""
            )
            sshSubHeader.isEnabled = false
            menu.addItem(sshSubHeader)

            for snap in subscribedSSHSnapshots {
                let item = NSMenuItem(
                    title: Self.sshMenuItemTitle(snap),
                    action: #selector(handleSelectSubscribedSSHHost(_:)),
                    keyEquivalent: ""
                )
                item.representedObject = snap.alias
                item.target = self
                menu.addItem(item)
            }
        }

        menu.addItem(.separator())

        // 2. 快捷操作
        let showItem = NSMenuItem(
            title: L("打开 EpochDesk 主窗口", "Show EpochDesk Window"),
            action: #selector(handleShowMainWindow),
            keyEquivalent: ""
        )
        showItem.target = self
        menu.addItem(showItem)

        let gatewayTitle = vm.localGatewayRunning
            ? L("停止本地按需网关 (LLM:\(vm.localGatewayPort) / Comfy:\(vm.comfyGatewayPort))", "Stop Local Gateway (LLM:\(vm.localGatewayPort) / Comfy:\(vm.comfyGatewayPort))")
            : L("启动本地按需网关 (LLM:\(vm.localGatewayPort) / Comfy:\(vm.comfyGatewayPort))", "Start Local Gateway (LLM:\(vm.localGatewayPort) / Comfy:\(vm.comfyGatewayPort))")
        let gatewayItem = NSMenuItem(
            title: gatewayTitle,
            action: #selector(handleToggleLocalGateway),
            keyEquivalent: ""
        )
        gatewayItem.target = self
        menu.addItem(gatewayItem)

        let comfyGwItem = NSMenuItem(
            title: L("打开 ComfyUI 按需入口 (:\(vm.comfyGatewayPort))", "Open ComfyUI On-Demand (:\(vm.comfyGatewayPort))"),
            action: #selector(handleOpenComfyGateway),
            keyEquivalent: ""
        )
        comfyGwItem.target = self
        menu.addItem(comfyGwItem)

        let fwdTitle = vm.portForwardRunning
            ? L("停止本地 SSH 端口转发", "Stop Local SSH Port Forwarding")
            : L("启动本地 SSH 端口转发（免公网）", "Start Local SSH Port Forwarding")
        let fwdItem = NSMenuItem(
            title: fwdTitle,
            action: #selector(handleTogglePortForwarding),
            keyEquivalent: ""
        )
        fwdItem.target = self
        menu.addItem(fwdItem)

        let reloadCfgItem = NSMenuItem(
            title: L("热重载外部模型/工作流配置", "Reload External Model & Workflow Configs"),
            action: #selector(handleReloadCatalogs),
            keyEquivalent: ""
        )
        reloadCfgItem.target = self
        menu.addItem(reloadCfgItem)

        menu.addItem(.separator())

        let releaseTitle = isBurning
            ? L("🛑 立即释放全部 Colab 实例（停止扣费）", "🛑 Release All Colab Instances Now")
            : L("检查并释放残留实例", "Check & Release Any Residual Instances")
        let releaseItem = NSMenuItem(
            title: releaseTitle,
            action: #selector(handleReleaseAll),
            keyEquivalent: ""
        )
        releaseItem.target = self
        menu.addItem(releaseItem)

        menu.addItem(.separator())

        let quitItem = NSMenuItem(
            title: L("退出 EpochDesk", "Quit EpochDesk"),
            action: #selector(handleQuit),
            keyEquivalent: "q"
        )
        quitItem.target = self
        menu.addItem(quitItem)
    }

    private static func shortGpuLabel(_ gpuName: String, fallback: String) -> String {
        let up = gpuName.uppercased()
        if up.contains("PRO 6000") || up.contains("BLACKWELL") || up.contains("G4") { return "G4" }
        if up.contains("H100") { return "H100" }
        if up.contains("A100") { return "A100" }
        if up.contains("L4") { return "L4" }
        if up.contains("T4") { return "T4" }
        return fallback
    }

    private static func truncateAlias(_ alias: String, maxLength: Int = 12) -> String {
        guard alias.count > maxLength else { return alias }
        return String(alias.prefix(max(1, maxLength - 1))) + "…"
    }

    private static func shortSSHBarSummary(_ snap: SSHHostLiveSnapshot, totalOnline: Int) -> String {
        let shortAlias = truncateAlias(snap.alias, maxLength: 12)
        let gpus = snap.gpus ?? []
        let extra = totalOnline > 1 ? " +\(totalOnline - 1)" : ""
        if gpus.isEmpty {
            return "\(shortAlias) \(L("在线", "online"))\(extra)"
        }
        let maxUtil = gpus.compactMap(\.util_pct).max() ?? 0.0
        if let cost = snap.hourly_cost, cost > 0 {
            let sym = MonitorFormatting.currencySymbol(snap.currency)
            return String(format: "%@ %.0f%% · %@%.2f/h%@", shortAlias, maxUtil, sym, cost, extra)
        }
        if let idleCount = snap.idle_gpu_count, idleCount > 0 {
            return "\(shortAlias) \(idleCount)/\(gpus.count) \(L("空闲", "idle"))\(extra)"
        }
        return String(format: "%@ %.0f%%%@", shortAlias, maxUtil, extra)
    }

    private static func sshMenuItemTitle(_ snap: SSHHostLiveSnapshot) -> String {
        let isOnline = snap.ok && snap.connected
        let dot = isOnline ? "●" : "○"
        let rateTag: String = {
            if let cost = snap.hourly_cost, cost > 0 {
                return String(format: " · %@%.2f/h", MonitorFormatting.currencySymbol(snap.currency), cost)
            }
            return ""
        }()
        guard isOnline else {
            return "\(dot) \(snap.alias) · \(L("离线", "Offline"))\(rateTag)"
        }
        let gpus = snap.gpus ?? []
        guard !gpus.isEmpty else {
            return "\(dot) \(snap.alias) · \(L("在线", "Online"))\(rateTag)"
        }
        let avgUtil = gpus.reduce(0.0) { $0 + ($1.util_pct ?? 0.0) } / Double(gpus.count)
        let usedGB = gpus.reduce(0.0) { $0 + (($1.vram_used_mb ?? 0.0) / 1024.0) }
        let totalGB = gpus.reduce(0.0) { $0 + (($1.vram_total_mb ?? 0.0) / 1024.0) }
        let maxTemp = gpus.compactMap(\.temp_c).max() ?? 0.0
        let tempTag = maxTemp > 0 ? String(format: " · %.0f°C", maxTemp) : ""
        return String(format: "%@ %@ · %.0f%% · %.1f/%.0fG%@%@", dot, snap.alias, avgUtil, usedGB, totalGB, tempTag, rateTag)
    }

    @objc private func handleOpenMonitorTab() {
        handleShowMainWindow()
        vm?.selectRailTab(.monitor)
    }

    @objc private func handleSelectSubscribedSSHHost(_ sender: NSMenuItem) {
        guard let vm, let alias = sender.representedObject as? String else { return }
        handleShowMainWindow()
        vm.selectedSSHHostAlias = alias
        vm.selectRailTab(.ssh)
    }

    @objc private func handleShowMainWindow() {
        NSApp.unhide(nil)
        NSApp.activate(ignoringOtherApps: true)
        if let win = NSApp.windows.first(where: { win in
            let rawID = win.identifier?.rawValue ?? ""
            let isSettings = rawID == SettingsWindow.id
                || rawID.hasPrefix("\(SettingsWindow.id)-")
                || win.title.contains(L("设置", "Settings"))
                || win.title.contains("设置")
                || win.title.contains("Settings")
            return !isSettings && win.canBecomeMain && (win.isVisible || win.isMiniaturized)
        }) {
            if win.isMiniaturized {
                win.deminiaturize(nil)
            }
            win.makeKeyAndOrderFront(nil)
        } else {
            openMainWindow?()
        }
    }

    @objc private func handleToggleLocalGateway() {
        guard let vm else { return }
        Task { @MainActor in
            if vm.localGatewayRunning {
                vm.stopLocalGateway()
            } else {
                await vm.startLocalGateway()
            }
        }
    }

    @objc private func handleOpenComfyGateway() {
        guard let vm else { return }
        Task { @MainActor in
            await vm.openComfyOnDemandGatewayInBrowser()
        }
    }

    @objc private func handleTogglePortForwarding() {
        guard let vm else { return }
        Task { @MainActor in
            if vm.portForwardRunning {
                vm.stopPortForwarding()
            } else {
                await vm.startPortForwarding(switchServerURLToLocal: vm.preferLocalSSHForward)
            }
        }
    }

    @objc private func handleSwitchAccount(_ sender: NSMenuItem) {
        guard let vm, let email = sender.representedObject as? String else { return }
        Task { @MainActor in
            await vm.switchToSavedGoogleAccount(email)
        }
    }

    @objc private func handleReloadCatalogs() {
        guard let vm else { return }
        vm.reloadExternalCatalogs()
    }

    @objc private func handleReleaseAll() {
        guard let vm else { return }
        Task { @MainActor in
            await vm.disconnectRemoteColab()
        }
    }

    @objc private func handleCancelColabQueue() {
        vm?.cancelColabGPUQueue()
    }

    @objc private func handleReleaseAndContinueQueue() {
        guard let vm else { return }
        Task { @MainActor in
            await vm.releaseExistingAndContinueQueue()
        }
    }

    @objc private func handleQuit() {
        NSApp.terminate(nil)
    }
}
