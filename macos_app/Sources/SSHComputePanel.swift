import SwiftUI
import AppKit

extension SSHHostConfig {
    var displayName: String {
        let cleanAlias = alias.trimmingCharacters(in: .whitespacesAndNewlines)
        if !cleanAlias.isEmpty && cleanAlias != hostname && !Self.isIPAddressLiteral(cleanAlias) {
            return cleanAlias
        }
        if let user, !user.isEmpty {
            return user
        }
        return hostname
    }

    var pickerTitle: String {
        let name = displayName
        return name == hostname ? name : "\(name) · \(hostname)"
    }

    var addressSummary: String {
        let userPart = (user?.isEmpty == false) ? "\(user!)@" : ""
        let portPart = (port != nil && port != 22) ? ":\(port!)" : ""
        return "\(userPart)\(hostname)\(portPart)"
    }

    private static func isIPAddressLiteral(_ text: String) -> Bool {
        var v4 = in_addr()
        var v6 = in6_addr()
        return inet_pton(AF_INET, text, &v4) == 1 || inet_pton(AF_INET6, text, &v6) == 1
    }
}

// MARK: - 左侧栏 SSH 远程机器算力面板（调用 ssh_bridge.py，与 Colab 后端独立保活）

struct SSHComputePanelView: View {
    @ObservedObject var vm: StudioViewModel
    let palette: StudioPalette

    @State private var showHostEditor: Bool = false
    @State private var editingHost: SSHHostConfig? = nil
    @State private var quickCommand: String = ""
    @State private var runInTmux: Bool = false
    @State private var tmuxSessionName: String = "train"
    @State private var customLocalPort: String = ""
    @State private var customRemotePort: String = ""

    private var selectedHostObj: SSHHostConfig? {
        vm.sshHosts.first(where: { $0.alias == vm.selectedSSHHostAlias })
    }

    private var reverseResearchForward: SSHForwardItem? {
        vm.sshForwards.first(where: {
            $0.host == vm.selectedSSHHostAlias && $0.mode == "remote" && $0.remote_port == vm.researchServerPort
        })
    }

    var body: some View {
        VStack(spacing: 12) {
            DrawerNodeContextPicker(vm: vm, selectedNodeId: $vm.selectedSSHDrawerNodeId)

            if vm.selectedSSHDrawerNodeId != "local",
               let remoteEnv = vm.remoteMeshNodes.first(where: { $0.node.node_id == vm.selectedSSHDrawerNodeId }) {
                RemoteSSHMonitorCard(envelope: remoteEnv, palette: palette)
            } else {
            // 1. SSH 主机管理与连接卡片
            SidebarCard(
                title: L("SSH 远程算力主机", "SSH Remote GPU Host"),
                icon: "server.rack",
                badge: vm.sshConnected ? L("已连接", "Connected") : L("未连接", "Disconnected")
            ) {
                hostConnectionSection
            }

            // 2. 多卡 GPU 监控与 CUDA_VISIBLE_DEVICES 选择
            SidebarCard(
                title: L("多卡 GPU 与显存监控", "Multi-GPU & VRAM Monitor"),
                icon: "cpu",
                badge: vm.sshGPUs.isEmpty ? nil : "\(vm.sshGPUs.count) GPU"
            ) {
                multiGPUSection
            }

            // 2.5 可选运行环境与库版本信息卡（受设置开关控制）
            SidebarEnvInspectorCard(vm: vm, backend: .ssh)

            // 3. 运行环境、费率估算与快捷命令
            SidebarCard(
                title: L("环境与快捷执行", "Environment & Quick Exec"),
                icon: "terminal.fill"
            ) {
                environmentAndExecSection
            }

            // 4. 双向端口转发 (-L 正向工具槽 / -R 8790 科研回传)
            SidebarCard(
                title: L("双向端口转发 (-L / -R)", "Port Forwarding (-L / -R)"),
                icon: "arrow.left.arrow.right.circle",
                badge: vm.sshForwards.isEmpty ? nil : "\(vm.sshForwards.count)"
            ) {
                portForwardSection
            }

            // 5. tmux 会话与 SLURM 作业
            SidebarCard(
                title: L("tmux 会话 & SLURM 作业", "tmux Sessions & SLURM"),
                icon: "rectangle.split.2x2",
                badge: (vm.sshTmuxSessions.count + vm.sshSlurmJobs.count) > 0
                    ? "\(vm.sshTmuxSessions.count + vm.sshSlurmJobs.count)"
                    : nil
            ) {
                tmuxAndSlurmSection
            }
            }
        }
        .sheet(isPresented: $showHostEditor) {
            SSHHostEditorSheet(
                existing: editingHost,
                onSave: { host in
                    Task {
                        await vm.saveSSHHost(host)
                        showHostEditor = false
                    }
                },
                onDelete: { alias in
                    Task {
                        await vm.deleteSSHHost(alias: alias)
                        showHostEditor = false
                    }
                },
                onCancel: {
                    showHostEditor = false
                }
            )
        }
        .onAppear {
            if vm.sshHosts.isEmpty {
                Task { await vm.refreshSSHHosts() }
            }
        }
    }

    // MARK: - 1. 主机选择与连接

    @ViewBuilder
    private var hostConnectionSection: some View {
        HStack(spacing: 6) {
            if vm.sshHosts.isEmpty {
                Text(L("未发现 SSH 主机（可点击 + 添加）", "No SSH hosts found (click + to add)"))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
            } else {
                Picker(L("主机", "Host"), selection: $vm.selectedSSHHostAlias) {
                    ForEach(vm.sshHosts) { h in
                        Text(h.pickerTitle).tag(h.alias)
                    }
                }
                .labelsHidden()
                .frame(maxWidth: .infinity)
                .help(selectedHostObj?.addressSummary ?? "")
                .accessibilityIdentifier("ssh.hostPicker")
                .accessibilityLabel(L("SSH 主机", "SSH host"))
            }

            Button {
                Task { await vm.refreshSSHHosts() }
            } label: {
                Image(systemName: "arrow.clockwise")
            }
            .controlSize(.small)
            .help(L("重新扫描 ~/.ssh/config 与自定义主机", "Reload ~/.ssh/config & custom hosts"))
            .accessibilityIdentifier("ssh.reloadHostsButton")
            .accessibilityLabel(L("重新扫描 SSH 主机", "Reload SSH hosts"))

            Button {
                editingHost = nil
                showHostEditor = true
            } label: {
                Image(systemName: "plus")
            }
            .controlSize(.small)
            .help(L("新增自定义 SSH 主机", "Add custom SSH host"))
            .accessibilityIdentifier("ssh.addHostButton")
            .accessibilityLabel(L("新增 SSH 主机", "Add SSH host"))

            if let cur = selectedHostObj {
                let isSubscribed = vm.isSSHHostSubscribed(cur.alias)
                Button {
                    editingHost = cur
                    showHostEditor = true
                } label: {
                    Image(systemName: "pencil")
                }
                .controlSize(.small)
                .help(L("编辑当前主机配置 / 租卡单价", "Edit host config & hourly rate"))
                .accessibilityIdentifier("ssh.editHostButton")
                .accessibilityLabel(L("编辑 SSH 主机", "Edit SSH host"))

                Button {
                    Task { await vm.toggleSSHHostSubscription(alias: cur.alias) }
                } label: {
                    Image(systemName: isSubscribed ? "bell.fill" : "bell")
                        .foregroundStyle(isSubscribed ? palette.brandAccent : Color.secondary)
                }
                .controlSize(.small)
                .help(isSubscribed
                      ? L("已订阅 \(cur.alias) 自动监控（点击取消订阅）", "Subscribed to \(cur.alias) auto-monitor (click to unsubscribe)")
                      : L("订阅 \(cur.alias) 自动监控（空闲 / 掉线 / 进程结束 / 费用提醒）", "Subscribe \(cur.alias) to auto-monitor (idle / offline / process exit / cost alerts)"))
                .accessibilityIdentifier("ssh.subscribeHostButton")
                .accessibilityLabel(isSubscribed ? L("取消订阅 SSH 主机监控", "Unsubscribe SSH host monitoring") : L("订阅 SSH 主机监控", "Subscribe SSH host monitoring"))
            }
        }

        HStack(spacing: 6) {
            Button {
                Task {
                    if vm.sshConnected {
                        await vm.disconnectSSHHost()
                    } else {
                        await vm.connectSSHHost()
                    }
                }
            } label: {
                HStack(spacing: 5) {
                    if vm.sshConnecting {
                        ProgressView().controlSize(.small)
                    } else {
                        Image(systemName: vm.sshConnected ? "bolt.slash.fill" : "bolt.fill")
                            .font(.caption)
                    }
                    Text(
                        vm.sshConnecting
                            ? L("连接中...", "Connecting...")
                            : (vm.sshConnected ? L("断开连接", "Disconnect") : L("连接主机 (ControlMaster)", "Connect Host"))
                    )
                    .fontWeight(.medium)
                }
                .frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            .tint(vm.sshConnected ? .red : .accentColor)
            .controlSize(.small)
            .disabled(vm.selectedSSHHostAlias.isEmpty || vm.sshConnecting)
            .accessibilityIdentifier("ssh.connectButton")
            .accessibilityLabel(vm.sshConnected ? L("断开 SSH 主机", "Disconnect SSH host") : L("连接 SSH 主机", "Connect SSH host"))

            Button {
                Task { await vm.openTerminal(.ssh) }
            } label: {
                Image(systemName: "terminal")
            }
            .controlSize(.small)
            .disabled(vm.selectedSSHHostAlias.isEmpty)
            .help(L(
                "在内嵌终端打开 SSH 会话（复用 ControlMaster，带上工作目录、conda 环境和选中的 GPU）",
                "Open an SSH session in the embedded terminal (reuses ControlMaster; applies working dir, conda env and selected GPUs)"
            ))
            .accessibilityIdentifier("ssh.openTerminalButton")
            .accessibilityLabel(L("在内嵌终端打开 SSH 会话", "Open SSH session in the embedded terminal"))
        }

        if !vm.sshStatusMessage.isEmpty {
            HStack(spacing: 5) {
                StatusDot(color: vm.sshConnected ? .green : .orange)
                Text(vm.sshStatusMessage)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
            }
        }

        if let host = selectedHostObj, let cost = host.hourly_cost, cost > 0 {
            let curSym = (host.currency ?? "CNY").uppercased() == "USD" ? "$" : "¥"
            let elapsedHr = vm.sshConnected ? Double(vm.sshUptimeSeconds) / 3600.0 : 0.0
            let estSpend = elapsedHr * cost
            HStack(spacing: 6) {
                Image(systemName: "yensign.circle")
                    .font(.caption2)
                    .foregroundStyle(.orange)
                Text(String(format: L("租卡费率: %@%.2f/h", "Rate: %@%.2f/h"), curSym, cost))
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                Spacer()
                Text(String(format: L("本次约 %@%.2f", "Est. %@%.2f"), curSym, estSpend))
                    .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                    .foregroundStyle(vm.sshConnected ? .orange : .secondary)
            }
        }
    }

    // MARK: - 2. 多卡 GPU 监控 & CUDA_VISIBLE_DEVICES

    @ViewBuilder
    private var multiGPUSection: some View {
        HStack(spacing: 6) {
            Text(vm.sshCudaVisibleDevices.isEmpty
                 ? L("点击 GPU 卡片选择 CUDA_VISIBLE_DEVICES", "Click GPU cards to set CUDA_VISIBLE_DEVICES")
                 : "CUDA_VISIBLE_DEVICES=\(vm.sshCudaVisibleDevices)")
                .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                .foregroundStyle(vm.sshCudaVisibleDevices.isEmpty ? Color.secondary : Color.accentColor)
                .lineLimit(1)
            Spacer()
            if !vm.sshGPUs.isEmpty {
                Button(L("选空闲卡", "Pick Idle")) {
                    vm.selectIdleSSHGPUs()
                }
                .controlSize(.mini)
            }
            Button {
                Task { await vm.pollSSHHostStatus() }
            } label: {
                Image(systemName: "arrow.clockwise")
                    .font(.caption2)
            }
            .buttonStyle(.borderless)
            .disabled(!vm.sshConnected)
            .help(L("刷新远端 GPU / RAM / 磁盘 / tmux / SLURM 状态", "Refresh remote GPU, RAM, Disk, tmux & SLURM"))
        }

        if vm.sshGPUs.isEmpty {
            Text(vm.sshConnected
                 ? L("未检测到 NVIDIA GPU 或正在首次拉取遥测...", "No NVIDIA GPU reported or loading telemetry...")
                 : L("连接 SSH 主机后自动显示多卡显存、温度、利用率与占用进程", "Connect an SSH host to inspect GPUs, VRAM, temperature & active processes"))
                .font(.caption2)
                .foregroundStyle(.secondary)
                .padding(.vertical, 4)
        } else {
            VStack(spacing: 6) {
                ForEach(vm.sshGPUs) { gpu in
                    let isSelected = vm.sshSelectedGPUIndices.contains(gpu.index)
                    let usedMB = gpu.vram_used_mb ?? 0
                    let totalMB = max(1, gpu.vram_total_mb ?? 1)
                    let ratio = min(1.0, max(0.0, usedMB / totalMB))
                    let util = gpu.util_pct ?? 0
                    let isIdle = ratio < 0.12 && util < 15

                    VStack(alignment: .leading, spacing: 4) {
                        VStack(alignment: .leading, spacing: 4) {
                            HStack(spacing: 6) {
                                Image(systemName: isSelected ? "checkmark.circle.fill" : "circle")
                                    .font(.caption)
                                    .foregroundStyle(isSelected ? Color.accentColor : Color.secondary)
                                Text("GPU \(gpu.index)")
                                    .font(.system(size: 11, weight: .bold, design: .monospaced))
                                Text(gpu.name ?? "NVIDIA GPU")
                                    .font(.system(size: 11, weight: .medium))
                                    .lineLimit(1)
                                    .truncationMode(.tail)
                                Spacer()
                                if isIdle {
                                    Text(L("空闲", "Idle"))
                                        .font(.system(size: 9.5, weight: .semibold))
                                        .foregroundStyle(.green)
                                        .padding(.horizontal, 5)
                                        .padding(.vertical, 1)
                                        .background(Capsule().fill(Color.green.opacity(0.14)))
                                }
                                Text(String(format: "%.0f%% · %.0f°C", util, gpu.temp_c ?? 0))
                                    .font(.system(size: 10, design: .monospaced))
                                    .foregroundStyle(.secondary)
                            }

                            GeometryReader { geo in
                                ZStack(alignment: .leading) {
                                    RoundedRectangle(cornerRadius: 3)
                                        .fill(Color.primary.opacity(0.08))
                                    RoundedRectangle(cornerRadius: 3)
                                        .fill(ratio > 0.85 ? Color.red : (ratio > 0.55 ? Color.orange : Color.accentColor))
                                        .frame(width: geo.size.width * ratio)
                                }
                            }
                            .frame(height: 5)

                            HStack {
                                Text(String(format: "VRAM %.1f / %.1f GB", usedMB / 1024.0, totalMB / 1024.0))
                                    .font(.system(size: 10, design: .monospaced))
                                    .foregroundStyle(.secondary)
                                Spacer()
                                if let pw = gpu.power_w, pw > 0 {
                                    Text(String(format: "%.0fW", pw))
                                        .font(.system(size: 10, design: .monospaced))
                                        .foregroundStyle(.secondary)
                                }
                            }
                        }
                        .contentShape(Rectangle())
                        .onTapGesture {
                            vm.toggleSSHGPUSelection(gpu.index)
                        }

                        if let procs = gpu.processes, !procs.isEmpty {
                            let targetAlias = vm.selectedSSHHostAlias
                            VStack(alignment: .leading, spacing: 2) {
                                ForEach(procs.prefix(3)) { p in
                                    let isWatching = vm.isWatchingProcess(backend: "ssh", target: targetAlias, pid: p.pid)
                                    HStack(spacing: 4) {
                                        Text("• \(p.user ?? "?") (PID \(p.pid)) · \(Int(p.mem_mb ?? 0))MB · \(p.cmd ?? "")")
                                            .font(.system(size: 9.5, design: .monospaced))
                                            .foregroundStyle(.secondary)
                                            .lineLimit(1)
                                            .truncationMode(.tail)
                                        Spacer(minLength: 2)
                                        Button {
                                            Task {
                                                await vm.toggleWatchGPUProcess(
                                                    backend: "ssh",
                                                    target: targetAlias,
                                                    gpuIndex: gpu.index,
                                                    proc: p
                                                )
                                            }
                                        } label: {
                                            Image(systemName: isWatching ? "eye.fill" : "eye")
                                                .font(.system(size: 10, weight: .semibold))
                                                .foregroundStyle(isWatching ? palette.brandAccent : Color.secondary)
                                                .frame(minWidth: 20, minHeight: 18)
                                                .background(
                                                    RoundedRectangle(cornerRadius: 4)
                                                        .fill(isWatching ? palette.brandAccent.opacity(0.14) : Color.clear)
                                                )
                                                .contentShape(Rectangle())
                                        }
                                        .buttonStyle(.plain)
                                        .help(isWatching
                                              ? L("正在盯住 PID \(p.pid)（点击取消）", "Watching PID \(p.pid) (click to unwatch)")
                                              : L("盯住该进程：结束或崩溃时通知", "Watch process: notify on exit"))
                                        .accessibilityIdentifier("ssh.watchProc.\(gpu.index).\(p.pid)")
                                        .accessibilityLabel(
                                            isWatching
                                                ? L("取消盯住 PID \(p.pid)", "Unwatch PID \(p.pid)")
                                                : L("盯住 PID \(p.pid)", "Watch PID \(p.pid)")
                                        )
                                    }
                                }
                            }
                        }
                    }
                    .padding(7)
                    .background(
                        RoundedRectangle(cornerRadius: 8)
                            .fill(isSelected ? Color.accentColor.opacity(0.10) : Color.primary.opacity(0.035))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 8)
                            .strokeBorder(isSelected ? Color.accentColor.opacity(0.55) : palette.cardBorder, lineWidth: 0.9)
                    )
                }
            }
        }

        if vm.sshRamTotalGB > 0 || vm.sshDiskTotalGB > 0 {
            HStack(spacing: 8) {
                if vm.sshRamTotalGB > 0 {
                    Text(String(format: "RAM %.1f/%.0fG", vm.sshRamUsedGB, vm.sshRamTotalGB))
                }
                Spacer()
                if vm.sshDiskTotalGB > 0 {
                    Text(String(format: L("磁盘可用 %.1f/%.0fG", "Disk Free %.1f/%.0fG"), vm.sshDiskFreeGB, vm.sshDiskTotalGB))
                }
            }
            .font(.system(size: 10.5, design: .monospaced))
            .foregroundStyle(.secondary)
        }
    }

    // MARK: - 3. 运行环境与快捷命令执行

    @ViewBuilder
    private var environmentAndExecSection: some View {
        HStack(spacing: 6) {
            Text(L("目录", "CWD"))
                .font(.caption2)
                .foregroundStyle(.secondary)
                .frame(width: 34, alignment: .leading)
            TextField("/workspace", text: $vm.sshWorkingDir)
                .textFieldStyle(.roundedBorder)
                .font(.system(size: 11, design: .monospaced))
        }

        HStack(spacing: 6) {
            Text("Conda")
                .font(.caption2)
                .foregroundStyle(.secondary)
                .frame(width: 34, alignment: .leading)
            Picker("Conda", selection: $vm.sshSelectedCondaEnv) {
                Text(L("默认环境", "Default")).tag("")
                ForEach(vm.sshCondaEnvs, id: \.self) { env in
                    Text(env).tag(env)
                }
            }
            .labelsHidden()
            .controlSize(.small)
            .frame(maxWidth: .infinity)
            .compatOnChange(of: vm.sshSelectedCondaEnv) { _ in
                if vm.sshConnected {
                    Task { await vm.probeSSHEnvironment(force: true) }
                }
            }
        }

        HStack(spacing: 6) {
            TextField(L("输入远端命令 (如 nvidia-smi / python train.py)", "Remote command (e.g. python train.py)"), text: $quickCommand)
                .textFieldStyle(.roundedBorder)
                .font(.system(size: 11, design: .monospaced))
                .onSubmit { runQuickCmd() }

            Button {
                runQuickCmd()
            } label: {
                if vm.sshExecRunning {
                    ProgressView().controlSize(.small)
                } else {
                    Text(L("运行", "Run"))
                }
            }
            .buttonStyle(.borderedProminent)
            .controlSize(.small)
            .disabled(!vm.sshConnected || quickCommand.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || vm.sshExecRunning)
        }

        HStack(spacing: 6) {
            Toggle(isOn: $runInTmux) {
                Text(L("放入后台 tmux", "Run in tmux"))
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
            .toggleStyle(.checkbox)
            .controlSize(.mini)

            if runInTmux {
                TextField("session", text: $tmuxSessionName)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(size: 10.5, design: .monospaced))
                    .frame(width: 110)
            }
            Spacer()
        }
    }

    private func runQuickCmd() {
        let cmd = quickCommand.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cmd.isEmpty, vm.sshConnected else { return }
        let tmuxArg = runInTmux ? tmuxSessionName.trimmingCharacters(in: .whitespacesAndNewlines) : ""
        Task {
            await vm.runSSHExec(command: cmd, tmuxSession: tmuxArg)
        }
    }

    // MARK: - 4. 双向端口转发 (-L / -R)

    @ViewBuilder
    private var portForwardSection: some View {
        // 反向 -R 8790 科研回传隧道一键开关
        HStack(spacing: 6) {
            Toggle(isOn: Binding(
                get: { reverseResearchForward != nil },
                set: { enabled in
                    Task {
                        if enabled {
                            await vm.startSSHForward(mode: "remote", localPort: vm.researchServerPort, remotePort: vm.researchServerPort)
                        } else if let rev = reverseResearchForward {
                            await vm.stopSSHForward(id: rev.id)
                        }
                    }
                }
            )) {
                VStack(alignment: .leading, spacing: 1) {
                    Text(L("自动开启科研回传隧道 (-R :\(vm.researchServerPort))", "Research Telemetry Reverse Tunnel (-R :\(vm.researchServerPort))"))
                        .font(.caption.weight(.medium))
                    Text(L("让远端训练脚本直接上报指标到本机科研驾驶舱", "Let remote training scripts log directly to local Research Cockpit"))
                        .font(.system(size: 9.5))
                        .foregroundStyle(.secondary)
                }
            }
            .toggleStyle(.switch)
            .controlSize(.mini)
            .disabled(!vm.sshConnected)
        }

        Divider().padding(.vertical, 1)

        Text(L("正向本地映射 (-L) · 常用工具见标签栏「+」", "Local forward (-L) · tools in tab bar '+'"))
            .font(.caption2)
            .foregroundStyle(.secondary)

        HStack(spacing: 4) {
            TextField(L("本地端口", "Local"), text: $customLocalPort)
                .textFieldStyle(.roundedBorder)
                .font(.system(size: 10.5, design: .monospaced))
            Text("→")
                .font(.caption2)
                .foregroundStyle(.secondary)
            TextField(L("远端端口", "Remote"), text: $customRemotePort)
                .textFieldStyle(.roundedBorder)
                .font(.system(size: 10.5, design: .monospaced))
            Button(L("转发", "Map")) {
                if let lp = Int(customLocalPort.trimmingCharacters(in: .whitespaces)),
                   let rp = Int(customRemotePort.trimmingCharacters(in: .whitespaces)) {
                    Task {
                        await vm.startSSHForward(mode: "local", localPort: lp, remotePort: rp)
                        customLocalPort = ""
                        customRemotePort = ""
                    }
                }
            }
            .controlSize(.mini)
            .disabled(!vm.sshConnected)
        }

        let hostForwards = vm.sshForwards.filter { $0.host == vm.selectedSSHHostAlias }
        if !hostForwards.isEmpty {
            VStack(spacing: 4) {
                ForEach(hostForwards) { fwd in
                    HStack(spacing: 5) {
                        Text(fwd.mode == "remote" ? "-R" : "-L")
                            .font(.system(size: 9.5, weight: .bold, design: .monospaced))
                            .foregroundStyle(fwd.mode == "remote" ? Color.orange : Color.green)
                            .padding(.horizontal, 4)
                            .padding(.vertical, 1)
                            .background(RoundedRectangle(cornerRadius: 4).fill((fwd.mode == "remote" ? Color.orange : Color.green).opacity(0.14)))

                        Text(":\(fwd.local_port) ↔ :\(fwd.remote_port)")
                            .font(.system(size: 10.5, design: .monospaced))
                        Spacer()
                        if fwd.mode == "local" {
                            Button(L("在中栏打开", "Open Tab")) {
                                let url = fwd.url ?? "http://127.0.0.1:\(fwd.local_port)"
                                vm.openResearchTab(title: "\(fwd.host):\(fwd.local_port)", url: url)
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

    // MARK: - 5. tmux 会话与 SLURM 作业

    @ViewBuilder
    private var tmuxAndSlurmSection: some View {
        if vm.sshTmuxSessions.isEmpty && vm.sshSlurmJobs.isEmpty {
            Text(vm.sshConnected
                 ? L("当前无活跃 tmux 会话或 SLURM 作业", "No active tmux sessions or SLURM jobs")
                 : L("连接后自动展示远端 tmux 与 SLURM 作业", "Connect to view remote tmux sessions & SLURM jobs"))
                .font(.caption2)
                .foregroundStyle(.secondary)
        } else {
            if !vm.sshTmuxSessions.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    Text("tmux")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.secondary)
                    ForEach(vm.sshTmuxSessions) { sess in
                        HStack(spacing: 6) {
                            Image(systemName: "terminal")
                                .font(.caption2)
                                .foregroundStyle(Color.accentColor)
                            Text(sess.name)
                                .font(.system(size: 11, weight: .medium, design: .monospaced))
                                .lineLimit(1)
                            if let w = sess.windows {
                                Text("(\(w)w)")
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                            }
                            Spacer()
                            Button(L("查看日志", "Tail")) {
                                Task { await vm.tailSSHTmuxSession(name: sess.name) }
                            }
                            .controlSize(.mini)
                            Button {
                                Task { await vm.openTerminal(.ssh, remoteCommand: "tmux attach -t \(shellSingleQuoted(sess.name))") }
                            } label: {
                                Image(systemName: "terminal")
                                    .font(.caption2)
                            }
                            .buttonStyle(.borderless)
                            .help(L("在内嵌终端 attach 该 tmux 会话", "Attach to this tmux session in the embedded terminal"))
                            .accessibilityIdentifier("ssh.tmuxAttach.\(sess.name)")
                            .accessibilityLabel(L("在内嵌终端 attach \(sess.name)", "Attach \(sess.name) in the embedded terminal"))
                        }
                        .padding(.horizontal, 6)
                        .padding(.vertical, 4)
                        .background(RoundedRectangle(cornerRadius: 6).fill(Color.primary.opacity(0.04)))
                    }
                }
            }

            if !vm.sshSlurmJobs.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    Text("SLURM")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.secondary)
                    ForEach(vm.sshSlurmJobs) { job in
                        HStack(spacing: 6) {
                            Text("#\(job.job_id)")
                                .font(.system(size: 10.5, weight: .bold, design: .monospaced))
                            Text(job.name ?? "job")
                                .font(.system(size: 10.5))
                                .lineLimit(1)
                            Spacer()
                            Text(job.state ?? "")
                                .font(.system(size: 9.5, weight: .semibold))
                                .foregroundStyle((job.state ?? "").uppercased().hasPrefix("R") ? .green : .orange)
                            Text(job.time ?? "")
                                .font(.system(size: 9.5, design: .monospaced))
                                .foregroundStyle(.secondary)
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

// MARK: - 新增 / 编辑 SSH 主机弹窗

struct SSHHostEditorSheet: View {
    let existing: SSHHostConfig?
    let onSave: (SSHHostConfig) -> Void
    let onDelete: (String) -> Void
    let onCancel: () -> Void

    @State private var alias: String = ""
    @State private var hostname: String = ""
    @State private var user: String = "root"
    @State private var port: String = "22"
    @State private var identityFile: String = ""
    @State private var proxyJump: String = ""
    @State private var defaultCwd: String = ""
    @State private var defaultConda: String = ""
    @State private var defaultModelDir: String = ""
    @State private var hourlyCost: String = "0"
    @State private var currency: String = "CNY"

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(existing == nil ? L("新增 SSH 远程算力主机", "Add SSH Remote Host") : L("编辑 SSH 主机配置", "Edit SSH Host"))
                .font(.title3.bold())

            Grid(alignment: .leading, horizontalSpacing: 10, verticalSpacing: 8) {
                GridRow {
                    Text(L("主机别名", "Alias")).font(.caption).foregroundStyle(.secondary)
                    TextField("a100-lab", text: $alias)
                        .textFieldStyle(.roundedBorder)
                        .disabled(existing != nil && existing?.source == "ssh_config")
                }
                GridRow {
                    Text(L("地址 / IP", "HostName")).font(.caption).foregroundStyle(.secondary)
                    TextField("10.0.0.12 或 gpu.example.com", text: $hostname)
                        .textFieldStyle(.roundedBorder)
                }
                GridRow {
                    Text(L("用户名 / 端口", "User / Port")).font(.caption).foregroundStyle(.secondary)
                    HStack {
                        TextField("root", text: $user).textFieldStyle(.roundedBorder)
                        TextField("22", text: $port).textFieldStyle(.roundedBorder).frame(width: 72)
                    }
                }
                GridRow {
                    Text(L("私钥路径", "IdentityFile")).font(.caption).foregroundStyle(.secondary)
                    TextField("~/.ssh/id_ed25519（可选）", text: $identityFile).textFieldStyle(.roundedBorder)
                }
                GridRow {
                    Text(L("跳板机", "ProxyJump")).font(.caption).foregroundStyle(.secondary)
                    TextField("bastion（可选）", text: $proxyJump).textFieldStyle(.roundedBorder)
                }
                GridRow {
                    Text(L("默认目录", "Default CWD")).font(.caption).foregroundStyle(.secondary)
                    TextField("/workspace（可选）", text: $defaultCwd).textFieldStyle(.roundedBorder)
                }
                GridRow {
                    Text(L("默认 Conda", "Default Conda")).font(.caption).foregroundStyle(.secondary)
                    TextField("base（可选）", text: $defaultConda).textFieldStyle(.roundedBorder)
                }
                GridRow {
                    Text(L("模型缓存目录", "Model Dir")).font(.caption).foregroundStyle(.secondary)
                    TextField("/root/autodl-tmp/models（可选）", text: $defaultModelDir).textFieldStyle(.roundedBorder)
                }
                GridRow {
                    Text(L("租卡单价", "Hourly Rate")).font(.caption).foregroundStyle(.secondary)
                    HStack {
                        TextField("0.0", text: $hourlyCost).textFieldStyle(.roundedBorder).frame(width: 90)
                        Picker("", selection: $currency) {
                            Text("CNY (¥/h)").tag("CNY")
                            Text("USD ($/h)").tag("USD")
                        }
                        .labelsHidden()
                        .frame(width: 110)
                    }
                }
            }

            Spacer()

            HStack {
                if let ex = existing, ex.source != "ssh_config" {
                    Button(L("删除主机", "Delete"), role: .destructive) {
                        onDelete(ex.alias)
                    }
                }
                Spacer()
                Button(L("取消", "Cancel")) { onCancel() }
                Button(L("保存主机", "Save")) {
                    let cleanAlias = alias.trimmingCharacters(in: .whitespacesAndNewlines)
                    let cleanHost = hostname.trimmingCharacters(in: .whitespacesAndNewlines)
                    guard !cleanAlias.isEmpty, !cleanHost.isEmpty else { return }
                    let cfg = SSHHostConfig(
                        alias: cleanAlias,
                        hostname: cleanHost,
                        user: user.trimmingCharacters(in: .whitespacesAndNewlines),
                        port: Int(port.trimmingCharacters(in: .whitespacesAndNewlines)) ?? 22,
                        identity_file: identityFile.trimmingCharacters(in: .whitespacesAndNewlines),
                        proxy_jump: proxyJump.trimmingCharacters(in: .whitespacesAndNewlines),
                        source: existing?.source ?? "custom",
                        hourly_cost: Double(hourlyCost.trimmingCharacters(in: .whitespacesAndNewlines)) ?? 0.0,
                        currency: currency,
                        default_cwd: defaultCwd.trimmingCharacters(in: .whitespacesAndNewlines),
                        default_conda: defaultConda.trimmingCharacters(in: .whitespacesAndNewlines),
                        default_model_dir: defaultModelDir.trimmingCharacters(in: .whitespacesAndNewlines)
                    )
                    onSave(cfg)
                }
                .buttonStyle(.borderedProminent)
                .disabled(alias.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || hostname.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(20)
        .frame(width: 460, height: 425)
        .onAppear {
            if let ex = existing {
                alias = ex.alias
                hostname = ex.hostname
                user = ex.user ?? "root"
                port = "\(ex.port ?? 22)"
                identityFile = ex.identity_file ?? ""
                proxyJump = ex.proxy_jump ?? ""
                defaultCwd = ex.default_cwd ?? ""
                defaultConda = ex.default_conda ?? ""
                defaultModelDir = ex.default_model_dir ?? ""
                hourlyCost = String(format: "%.2f", ex.hourly_cost ?? 0.0)
                currency = ex.currency ?? "CNY"
            }
        }
    }
}
