import AppKit
import Combine
import SwiftUI

// MARK: - macOS 菜单栏常驻状态栏控制器（实时显示 CU 燃烧速率、预算告警与一键释放实例）

@MainActor
final class EasyColabMenuBarController: NSObject {
    static let shared = EasyColabMenuBarController()

    private var statusItem: NSStatusItem?
    private weak var vm: StudioViewModel?
    private var cancellables: Set<AnyCancellable> = []

    func attach(to viewModel: StudioViewModel) {
        self.vm = viewModel
        if statusItem == nil {
            statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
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
        guard let statusItem, let vm else { return }
        let rate = vm.displayBurnRate
        let isBurning = rate > 0.01 || vm.activeVMCount > 0 || vm.isConnected
        let hasWarning = !vm.costGuardWarningMessage.isEmpty

        if let button = statusItem.button {
            let symbolName: String
            if hasWarning {
                symbolName = "exclamationmark.triangle.fill"
            } else if isBurning {
                symbolName = "bolt.fill"
            } else if vm.localGatewayRunning {
                symbolName = "network"
            } else {
                symbolName = "cloud"
            }
            let img = NSImage(systemSymbolName: symbolName, accessibilityDescription: "EpochDesk")
            img?.isTemplate = true
            button.image = img
            button.imagePosition = .imageLeading

            if isBurning {
                let shortGpu = Self.shortGpuLabel(vm.gpuName, fallback: vm.wakeGPUChoice)
                button.title = String(format: " %@ · %.2f CU/h", shortGpu, rate)
            } else if vm.localGatewayRunning {
                button.title = " GW:\(vm.localGatewayPort)"
            } else {
                button.title = ""
            }
        }

        let menu = NSMenu()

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

        if hasWarning {
            let warnItem = NSMenuItem(title: "⚠️ " + vm.costGuardWarningMessage, action: nil, keyEquivalent: "")
            warnItem.isEnabled = false
            menu.addItem(warnItem)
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

        statusItem.menu = menu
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

    @objc private func handleShowMainWindow() {
        NSApp.activate(ignoringOtherApps: true)
        if let win = NSApp.windows.first(where: { $0.canBecomeMain }) {
            win.makeKeyAndOrderFront(nil)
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

    @objc private func handleQuit() {
        NSApp.terminate(nil)
    }
}
