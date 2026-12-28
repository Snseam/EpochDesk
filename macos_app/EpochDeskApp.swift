import SwiftUI
import AppKit
import AVKit
import UniformTypeIdentifiers
import ObjectiveC.runtime

// MARK: - macOS 应用程序入口

enum MainWindow {
    static let id = "main"
}

@main
struct EpochDeskApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var appDelegate
    @ObservedObject private var i18n = LanguageManager.shared
    @StateObject private var sharedVM = StudioViewModel()

    init() {
        EpochDeskKeychain.migrateLegacyPlaintextIfNeeded()
        CatalogConfigStore.ensureDefaultConfigsSeeded()
        SleekScrollBarInstaller.install()
    }

    var body: some Scene {
        WindowGroup("EpochDesk", id: MainWindow.id) {
            MainStudioView(vm: sharedVM)
                .frame(minWidth: 1300, minHeight: 860)
                .tint(Color(red: 0.063, green: 0.725, blue: 0.506))
                .onAppear {
                    appDelegate.viewModel = sharedVM
                    EpochDeskMenuBarController.shared.attach(to: sharedVM)
                }
        }
        .defaultSize(width: 1480, height: 900)
        .windowStyle(.hiddenTitleBar)
        .commands {
            CommandGroup(replacing: .appSettings) {
                SettingsMenuButton()
            }
            CommandGroup(after: .sidebar) {
                Button(L("展开 / 收起左侧边栏", "Toggle Left Drawer")) {
                    sharedVM.toggleLeftDrawer()
                }
                .keyboardShortcut("b", modifiers: [.command])

                Button(L("切换工作区模式（科研 / 创作）", "Switch Workspace Mode (Research / Creative)")) {
                    sharedVM.toggleWorkspaceMode()
                }
                .keyboardShortcut("m", modifiers: [.command, .shift])

                Divider()

                Button("Colab") {
                    withAnimation(.easeInOut(duration: 0.16)) {
                        sharedVM.selectRailTab(.colab)
                    }
                }
                .keyboardShortcut("1", modifiers: [.command])

                Button(L("SSH 机器", "SSH Host")) {
                    withAnimation(.easeInOut(duration: 0.16)) {
                        sharedVM.selectRailTab(.ssh)
                    }
                }
                .keyboardShortcut("2", modifiers: [.command])

                Button(L("模型中心", "Model Hub")) {
                    withAnimation(.easeInOut(duration: 0.16)) {
                        sharedVM.selectRailTab(.modelHub)
                    }
                }
                .keyboardShortcut("3", modifiers: [.command])

                Button(L("隧道与服务", "Tunnels & Services")) {
                    withAnimation(.easeInOut(duration: 0.16)) {
                        sharedVM.selectRailTab(.services)
                    }
                }
                .keyboardShortcut("4", modifiers: [.command])

                Button(L("监控订阅", "Machine Monitor")) {
                    withAnimation(.easeInOut(duration: 0.16)) {
                        sharedVM.selectRailTab(.monitor)
                    }
                }
                .keyboardShortcut("5", modifiers: [.command])

                Button(L("节点组网", "Mesh & Nodes")) {
                    withAnimation(.easeInOut(duration: 0.16)) {
                        sharedVM.selectRailTab(.mesh)
                    }
                }
                .keyboardShortcut("6", modifiers: [.command])

                Divider()

                Button(L("切换语言 (中文 / English)", "Switch Language (中文 / English)")) {
                    LanguageManager.shared.toggle()
                }
                .keyboardShortcut("l", modifiers: [.command, .shift])
            }
            CommandGroup(replacing: .help) {
                Button(L("EpochDesk 新手引导与使用指南", "EpochDesk Quick Start & User Guide")) {
                    NotificationCenter.default.post(name: .openEpochDeskGuide, object: nil)
                }
                .keyboardShortcut("/", modifiers: [.command, .shift])
                Button(L("打开科研示例", "Open Research Examples")) {
                    QuickstartExamples.reveal()
                }
            }
        }

        Window(L("设置", "Settings"), id: SettingsWindow.id) {
            SettingsView(vm: sharedVM)
                .tint(Color(red: 0.063, green: 0.725, blue: 0.506))
        }
        .windowResizability(.contentSize)
        .defaultPosition(.center)
        .commandsRemoved()
    }
}

class AppDelegate: NSObject, NSApplicationDelegate {
    weak var viewModel: StudioViewModel?

    func applicationDidFinishLaunching(_ notification: Notification) {
        SleekScrollBarInstaller.install()
        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        // 当云端实例仍在计费、SSH 主机在线、本地按需网关、SSH 端口转发或机器订阅监控运行中时，关闭主窗口后保持菜单栏常驻提醒
        if let vm = viewModel, (vm.isConnected || vm.sshConnected || vm.activeVMCount > 0 || vm.displayBurnRate > 0.01 || vm.localGatewayRunning || vm.portForwardRunning || vm.hasExplicitMachineMonitorSubscription) {
            return false
        }
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        TerminalCenter.shared.persistPanelWidth()
        viewModel?.flushPendingHubTokenSaves()
        viewModel?.stopLocalGateway()
        viewModel?.stopPortForwarding()
        viewModel?.stopResearchServer()
        viewModel?.stopSSHStatusPolling()
        viewModel?.stopMachineMonitorPolling()
        viewModel?.stopMeshPolling()
    }
}

