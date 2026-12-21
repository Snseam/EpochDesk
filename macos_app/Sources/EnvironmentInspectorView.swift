import SwiftUI
import AppKit

// MARK: - 可配置远端环境与库版本展示（顶栏速览徽章 + 弹窗详情 + 左栏折叠信息卡）

struct TopBarEnvBadgesView: View {
    @ObservedObject var vm: StudioViewModel
    @State private var showPopover: Bool = false

    private var activeEnv: RemoteEnvironmentInfo? {
        if vm.computeBackend == .ssh {
            guard let env = vm.sshEnvInfo, env.host == vm.selectedSSHHostAlias else { return nil }
            return env
        }
        return vm.colabEnvInfo
    }

    private var isProbing: Bool {
        vm.computeBackend == .ssh ? vm.isProbingSSHEnv : vm.isProbingColabEnv
    }

    private var isConnected: Bool {
        vm.computeBackend == .ssh ? vm.sshConnected : vm.isColabEnvAvailable
    }

    var body: some View {
        if vm.showTopBarEnvBadges && isConnected {
            Button {
                showPopover.toggle()
            } label: {
                HStack(spacing: 4) {
                    if isProbing && activeEnv == nil {
                        ProgressView()
                            .controlSize(.mini)
                        Text(L("探测环境", "Probing"))
                            .font(.system(size: 10, weight: .medium))
                            .foregroundStyle(.secondary)
                    } else if let env = activeEnv {
                        if !env.effectiveCUDA.isEmpty {
                            envMiniBadge("CUDA \(env.effectiveCUDA)", tint: Color(red: 0.16, green: 0.72, blue: 0.42))
                        }
                        if vm.showEnvCoreFrameworks, !env.torchVersion.isEmpty {
                            envMiniBadge("Torch \(shortSemver(env.torchVersion))", tint: Color(red: 0.92, green: 0.48, blue: 0.18))
                        }
                        if vm.showEnvCoreFrameworks, let py = env.python_version, !py.isEmpty {
                            envMiniBadge("Py \(shortSemver(py))", tint: Color(red: 0.30, green: 0.56, blue: 0.96))
                        }
                    } else {
                        envMiniBadge(L("环境", "Env"), tint: .secondary)
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help(L("点击查看完整 CUDA、驱动与 Python 库版本（可在设置中自定义显示项）", "Click for full CUDA, driver & Python library versions (configurable in Settings)"))
            .popover(isPresented: $showPopover, arrowEdge: .bottom) {
                EnvInspectorPopoverView(vm: vm)
            }
        }
    }

    private func envMiniBadge(_ text: String, tint: Color) -> some View {
        Text(text)
            .font(.system(size: 10, weight: .semibold, design: .monospaced))
            .foregroundStyle(tint)
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .background(Capsule().fill(tint.opacity(0.12)))
            .overlay(Capsule().strokeBorder(tint.opacity(0.28), lineWidth: 0.7))
            .lineLimit(1)
            .fixedSize()
    }
}

private func shortSemver(_ raw: String) -> String {
    let base = raw.split(separator: "+").first.map(String.init) ?? raw
    let parts = base.split(separator: ".")
    if parts.count >= 2 {
        return "\(parts[0]).\(parts[1])"
    }
    return base
}

struct EnvInspectorPopoverView: View {
    @ObservedObject var vm: StudioViewModel
    @State private var copied = false

    private var env: RemoteEnvironmentInfo? {
        vm.activeBackendEnvInfo
    }

    private var isProbing: Bool {
        vm.computeBackend == .ssh ? vm.isProbingSSHEnv : vm.isProbingColabEnv
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "cpu.fill")
                    .foregroundStyle(Color.accentColor)
                VStack(alignment: .leading, spacing: 1) {
                    Text(L("远端运行环境与库版本", "Remote Runtime & Library Versions"))
                        .font(.system(size: 13, weight: .bold))
                    Text(vm.computeBackend == .ssh
                         ? "SSH · \(vm.selectedSSHHostAlias)\(vm.sshSelectedCondaEnv.isEmpty ? "" : " (\(vm.sshSelectedCondaEnv))")"
                         : (vm.isConnected
                            ? "Colab · \(vm.displayGpuName)"
                            : "Colab · \(L("轻量实例 (\(vm.activeVMCount) 台)", "Bare VM (\(vm.activeVMCount))"))"))
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Button {
                    Task { await vm.refreshActiveBackendEnv(force: true) }
                } label: {
                    if isProbing {
                        ProgressView().controlSize(.small)
                    } else {
                        Image(systemName: "arrow.clockwise")
                            .font(.system(size: 11.5, weight: .semibold))
                    }
                }
                .buttonStyle(.borderless)
                .disabled(isProbing)
                .help(L("重新探测环境与库版本", "Re-probe environment & libraries"))
            }

            Divider()

            if let env {
                ScrollView {
                    EnvDetailsBodyView(vm: vm, env: env, compact: false)
                }
                .frame(maxHeight: 340)

                Divider()

                HStack(spacing: 8) {
                    if let ts = env.probed_at, !ts.isEmpty {
                        Text(L("探测于 \(ts)", "Probed \(ts)"))
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button(copied ? L("已复制 Markdown", "Copied MD") : L("复制环境快照", "Copy Markdown")) {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(vm.formatEnvMarkdownSnapshot(env), forType: .string)
                        copied = true
                        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { copied = false }
                    }
                    .controlSize(.small)
                    .buttonStyle(.borderedProminent)
                }
            } else {
                Text(isProbing
                     ? L("正在探测远端 CUDA、Python 与常用库版本...", "Probing remote CUDA, Python & libraries...")
                     : L("暂未获取环境信息，点击右上角刷新探测。", "No environment snapshot yet. Click refresh above."))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .padding(.vertical, 16)
            }
        }
        .padding(14)
        .frame(width: 380)
    }
}

struct SidebarEnvInspectorCard: View {
    @ObservedObject var vm: StudioViewModel
    let backend: ComputeBackendMode
    @State private var isExpanded: Bool = true
    @State private var copied: Bool = false

    private var isConnected: Bool {
        backend == .ssh ? vm.sshConnected : vm.isColabEnvAvailable
    }

    private var env: RemoteEnvironmentInfo? {
        if backend == .ssh {
            guard let info = vm.sshEnvInfo, info.host == vm.selectedSSHHostAlias else { return nil }
            return info
        }
        return vm.colabEnvInfo
    }

    private var isProbing: Bool {
        backend == .ssh ? vm.isProbingSSHEnv : vm.isProbingColabEnv
    }

    var body: some View {
        if vm.showSidebarEnvCard {
            SidebarCard(
                title: L("运行环境与库版本", "Runtime & Libraries"),
                icon: "shippingbox.and.arrow.backward",
                badge: env.flatMap { $0.effectiveCUDA.isEmpty ? nil : "CUDA \($0.effectiveCUDA)" }
            ) {
                VStack(alignment: .leading, spacing: 7) {
                    HStack(spacing: 6) {
                        Button {
                            withAnimation(.easeInOut(duration: 0.15)) {
                                isExpanded.toggle()
                            }
                        } label: {
                            HStack(spacing: 4) {
                                Image(systemName: isExpanded ? "chevron.down" : "chevron.right")
                                    .font(.system(size: 9.5, weight: .bold))
                                Text(summaryHeadline)
                                    .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                                    .lineLimit(1)
                                    .truncationMode(.tail)
                            }
                            .foregroundStyle(.secondary)
                        }
                        .buttonStyle(.plain)

                        Spacer()

                        if let env {
                            Button {
                                NSPasteboard.general.clearContents()
                                NSPasteboard.general.setString(vm.formatEnvMarkdownSnapshot(env), forType: .string)
                                copied = true
                                DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) { copied = false }
                            } label: {
                                Image(systemName: copied ? "checkmark" : "doc.on.doc")
                                    .font(.system(size: 10.5))
                                    .foregroundStyle(copied ? Color.green : Color.secondary)
                            }
                            .buttonStyle(.plain)
                            .help(L("复制环境版本 Markdown 快照", "Copy environment snapshot as Markdown"))
                        }

                        Button {
                            Task {
                                if backend == .ssh {
                                    await vm.probeSSHEnvironment(force: true)
                                } else {
                                    await vm.probeColabEnvironment(force: true)
                                }
                            }
                        } label: {
                            if isProbing {
                                ProgressView().controlSize(.mini)
                            } else {
                                Image(systemName: "arrow.clockwise")
                                    .font(.system(size: 10.5))
                            }
                        }
                        .buttonStyle(.plain)
                        .disabled(!isConnected || isProbing)
                        .help(L("刷新环境探测（仅按需探测，不影响轮询）", "Refresh environment probe (on-demand only)"))
                    }

                    if isExpanded {
                        if let env, isConnected {
                            EnvDetailsBodyView(vm: vm, env: env, compact: true)
                        } else if isConnected && isProbing {
                            HStack(spacing: 6) {
                                ProgressView().controlSize(.small)
                                Text(L("正在探测远端 CUDA 与 Python 库...", "Probing remote CUDA & Python libraries..."))
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                            }
                            .padding(.vertical, 4)
                        } else {
                            Text(L(
                                "连接后自动探测一次 CUDA、驱动、PyTorch 及常用 AI 库版本；可在「设置 → 通用」开关各项显示或添加自定义包名。",
                                "Auto-probes CUDA, driver, PyTorch & ML libs once on connect. Customize visible sections & packages in Settings → General."
                            ))
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                        }
                    }
                }
            }
        }
    }

    private var summaryHeadline: String {
        guard isConnected, let env else {
            return L("等待连接探测", "Awaiting connection")
        }
        var parts: [String] = []
        if let py = env.python_version, !py.isEmpty { parts.append("Py \(shortSemver(py))") }
        if !env.torchVersion.isEmpty { parts.append("Torch \(shortSemver(env.torchVersion))") }
        if !env.effectiveCUDA.isEmpty { parts.append("CU \(env.effectiveCUDA)") }
        return parts.isEmpty ? L("环境已探测", "Probed") : parts.joined(separator: " · ")
    }
}

struct EnvDetailsBodyView: View {
    @ObservedObject var vm: StudioViewModel
    let env: RemoteEnvironmentInfo
    let compact: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: compact ? 7 : 10) {
            // 1. 硬件与底层驱动（由 showEnvHardwareExtended 控制，但在 Popover 中若无核心项也展示 CUDA）
            if vm.showEnvHardwareExtended || !compact {
                let hwItems = buildHardwareChips()
                if !hwItems.isEmpty {
                    envGroup(title: L("驱动与硬件能力", "Driver & GPU Capability"), items: hwItems, tint: Color(red: 0.16, green: 0.72, blue: 0.42))
                }
            }

            // 2. Python 与核心框架
            if vm.showEnvCoreFrameworks {
                let coreItems = buildCoreItems()
                if !coreItems.isEmpty {
                    envGroup(title: L("核心框架", "Core ML Stack"), items: coreItems, tint: Color(red: 0.92, green: 0.48, blue: 0.18))
                }
            }

            // 3. 生态常用库
            if vm.showEnvEcosystemLibs {
                let eco = (env.eco_libs ?? []).filter { !$0.version.isEmpty }.map { ($0.name, $0.version) }
                if !eco.isEmpty {
                    envGroup(title: L("AI 生态库", "AI Ecosystem"), items: eco, tint: Color(red: 0.25, green: 0.56, blue: 0.96))
                }
            }

            // 4. 用户自定义监测包
            let custom = (env.custom_libs ?? []).filter { !$0.version.isEmpty }.map { ($0.name, $0.version) }
            if !custom.isEmpty {
                envGroup(title: L("自定义监测库", "Custom Packages"), items: custom, tint: Color.purple)
            }

            // 5. 可用推理引擎 (SSH 特别有用)
            if let engines = env.serving_engines, !engines.isEmpty {
                let engineItems = engines.map { ($0, L("已装", "Ready")) }
                envGroup(title: L("可用部署引擎", "Installed Serving Engines"), items: engineItems, tint: Color.teal)
            }
        }
    }

    private func buildCoreItems() -> [(String, String)] {
        var coreItems: [(String, String)] = []
        if let py = env.python_version, !py.isEmpty {
            let condaTag = (env.conda_env?.isEmpty == false) ? " (\(env.conda_env!))" : ""
            coreItems.append(("Python", "\(py)\(condaTag)"))
        }
        if !env.effectiveCUDA.isEmpty {
            coreItems.append(("CUDA", env.effectiveCUDA))
        }
        if let cudnn = env.cudnn_version, !cudnn.isEmpty {
            coreItems.append(("cuDNN", cudnn))
        }
        for lib in env.core_libs ?? [] where !lib.version.isEmpty {
            coreItems.append((lib.name, lib.version))
        }
        return coreItems
    }

    private func buildHardwareChips() -> [(String, String)] {
        var items: [(String, String)] = []
        if let drv = env.driver_version, !drv.isEmpty { items.append(("Driver", drv)) }
        if let cuDrv = env.cuda_driver, !cuDrv.isEmpty { items.append(("CUDA Driver", cuDrv)) }
        if let cuTk = env.cuda_toolkit, !cuTk.isEmpty { items.append(("nvcc", cuTk)) }
        if let cc = env.compute_cap, !cc.isEmpty {
            var caps: [String] = ["sm_\(cc.replacingOccurrences(of: ".", with: ""))"]
            if env.supports_bf16 == true { caps.append("BF16") }
            if env.supports_fp8 == true { caps.append("FP8") }
            items.append(("Arch", caps.joined(separator: "·")))
        }
        if let os = env.os_name, !os.isEmpty { items.append(("OS", os)) }
        if let cpu = env.cpu_cores, cpu > 0 { items.append(("CPU", "\(cpu)c")) }
        if let ep = env.hf_endpoint, !ep.isEmpty { items.append(("HF_ENDPOINT", ep)) }
        return items
    }

    private func envGroup(title: String, items: [(String, String)], tint: Color) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.system(size: 9.5, weight: .semibold))
                .foregroundStyle(.secondary)
            LazyVGrid(
                columns: [GridItem(.adaptive(minimum: compact ? 118 : 155), spacing: 5)],
                alignment: .leading,
                spacing: 4
            ) {
                ForEach(Array(items.enumerated()), id: \.offset) { _, pair in
                    HStack(spacing: 4) {
                        Text(pair.0)
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                        Spacer(minLength: 2)
                        Text(pair.1)
                            .font(.system(size: 10, weight: .semibold, design: .monospaced))
                            .foregroundStyle(tint)
                            .lineLimit(1)
                            .truncationMode(.tail)
                    }
                    .padding(.horizontal, 6)
                    .padding(.vertical, 3)
                    .background(
                        RoundedRectangle(cornerRadius: 5)
                            .fill(Color.primary.opacity(0.045))
                    )
                    .help("\(pair.0): \(pair.1)")
                }
            }
        }
    }
}
