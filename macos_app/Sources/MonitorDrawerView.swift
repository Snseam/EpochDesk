import SwiftUI
import AppKit

// MARK: - Rail 第 5 项：机器自动监控与订阅抽屉（Colab 机型库存/实例 + SSH 多机 + 进程盯住 + 告警流）

struct MonitorDrawerView: View {
    private struct IndexedGPUProcess: Identifiable {
        let gpuIndex: Int
        let proc: SSHGPUProcessInfo
        var id: String { "\(gpuIndex)_\(proc.pid)" }
    }

    @ObservedObject var vm: StudioViewModel
    let palette: StudioPalette
    let openSettings: (SettingsTab) -> Void
    @State private var queueTargetGPU: String = ""

    private var effectiveQueuePickerGPU: String {
        queueTargetGPU.isEmpty ? vm.wakeGPUChoice : queueTargetGPU
    }

    private var subscribedSSHHosts: [SSHHostSubscription] {
        vm.monitorConfig.ssh_hosts.filter(\.enabled)
    }

    private var unsubscribedSSHHosts: [SSHHostConfig] {
        let activeAliases = Set(subscribedSSHHosts.map(\.alias))
        return vm.sshHosts.filter { !activeAliases.contains($0.alias) }
    }

    private var onlineSubscribedSSHCount: Int {
        let activeAliases = Set(subscribedSSHHosts.map(\.alias))
        return vm.monitorSSHSnapshots.filter { activeAliases.contains($0.alias) && $0.ok && $0.connected }.count
    }

    private var showLocalMonitorCards: Bool {
        vm.selectedMonitorNodeId == "all" || vm.selectedMonitorNodeId == "local"
    }

    private var visibleRemoteEnvelopes: [FederatedNodeEnvelope] {
        if vm.selectedMonitorNodeId == "local" { return [] }
        if vm.selectedMonitorNodeId == "all" { return vm.remoteMeshNodes }
        return vm.remoteMeshNodes.filter { $0.node.node_id == vm.selectedMonitorNodeId }
    }

    private var visibleRemoteAlerts: [FederatedAlertItem] {
        let remotes = vm.meshFederated.alerts.filter { !$0.is_local_node }
        if vm.selectedMonitorNodeId == "local" { return [] }
        if vm.selectedMonitorNodeId == "all" { return remotes }
        return remotes.filter { $0.source_node_id == vm.selectedMonitorNodeId }
    }

    var body: some View {
        VStack(spacing: 12) {
            monitorTopControlBar
            if vm.hasRemoteMeshNodes {
                MultiNodeScopeBar(vm: vm, palette: palette)
            }
            if showLocalMonitorCards {
                colabMonitorCard
            }
            ForEach(visibleRemoteEnvelopes) { env in
                RemoteColabMonitorCard(envelope: env, palette: palette)
            }
            if showLocalMonitorCards {
                sshMonitorCard
            }
            ForEach(visibleRemoteEnvelopes) { env in
                RemoteSSHMonitorCard(envelope: env, palette: palette)
            }
            if showLocalMonitorCards && !vm.monitorConfig.watched_processes.isEmpty {
                watchedProcessesCard
            }
            alertTimelineCard
        }
        .onAppear {
            if queueTargetGPU.isEmpty {
                queueTargetGPU = vm.wakeGPUChoice
            }
            if vm.sshHosts.isEmpty {
                Task { await vm.refreshSSHHosts() }
            }
            if vm.meshStatus.config.enabled || vm.hasRemoteMeshNodes {
                Task { await vm.refreshMeshFederated() }
            }
        }
    }

    // MARK: - 顶部主控条

    private var monitorTopControlBar: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 8) {
                Toggle(isOn: Binding(
                    get: { vm.monitorConfig.enabled },
                    set: { newValue in
                        var next = vm.monitorConfig
                        next.enabled = newValue
                        Task { await vm.saveMonitorConfig(next) }
                    }
                )) {
                    Text(L("自动监控", "Auto Monitor"))
                        .font(.system(size: 12, weight: .bold))
                }
                .toggleStyle(.switch)
                .controlSize(.mini)
                .accessibilityIdentifier("monitor.masterToggle")

                Spacer(minLength: 4)

                Button {
                    Task {
                        await vm.pollMachineMonitor(manual: true)
                        if vm.meshStatus.config.enabled || vm.hasRemoteMeshNodes {
                            await vm.refreshMeshFederated()
                        }
                    }
                } label: {
                    if vm.isMonitorPolling {
                        ProgressView()
                            .controlSize(.mini)
                            .frame(width: 14, height: 14)
                    } else {
                        Image(systemName: "arrow.clockwise")
                            .font(.system(size: 11.5, weight: .semibold))
                    }
                }
                .buttonStyle(.bordered)
                .controlSize(.mini)
                .disabled(vm.isMonitorPolling)
                .help(L("立即轮询一次 Colab 与已订阅 SSH 主机状态", "Poll Colab and subscribed SSH hosts now"))
                .accessibilityIdentifier("monitor.refreshNowButton")
                .accessibilityLabel(L("立即刷新监控状态", "Refresh monitor status now"))

                Button {
                    openSettings(.monitor)
                } label: {
                    Image(systemName: "gearshape")
                        .font(.system(size: 11.5, weight: .semibold))
                }
                .buttonStyle(.bordered)
                .controlSize(.mini)
                .help(L("监控规则与通知设置（含 Webhook）", "Monitor rules & notification settings (including Webhook)"))
                .accessibilityIdentifier("monitor.openSettingsButton")
                .accessibilityLabel(L("打开监控规则与通知设置", "Open monitor settings"))
            }

            HStack(spacing: 6) {
                StatusDot(color: vm.monitorConfig.enabled
                          ? (vm.hasActiveMachineMonitorWatch ? palette.brandAccent : .orange)
                          : .secondary.opacity(0.45))
                Text(
                    vm.monitorLastPollAt.isEmpty
                        ? L("尚未轮询 · 周期 \(max(15, vm.monitorConfig.poll_interval_sec))s",
                            "Not polled yet · every \(max(15, vm.monitorConfig.poll_interval_sec))s")
                        : L("上次轮询 \(MonitorFormatting.shortTimestamp(vm.monitorLastPollAt)) · 每 \(max(15, vm.monitorConfig.poll_interval_sec))s",
                            "Last poll \(MonitorFormatting.shortTimestamp(vm.monitorLastPollAt)) · every \(max(15, vm.monitorConfig.poll_interval_sec))s")
                )
                .font(.system(size: 10, design: .monospaced))
                .foregroundStyle(.secondary)
                .lineLimit(1)
                Spacer()
                if vm.monitorUnreadCount > 0 {
                    Text(L("\(vm.monitorUnreadCount) 未读", "\(vm.monitorUnreadCount) unread"))
                        .font(.system(size: 9.5, weight: .bold, design: .monospaced))
                        .foregroundStyle(.red)
                        .lineLimit(1)
                        .fixedSize(horizontal: true, vertical: false)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background(Capsule().fill(Color.red.opacity(0.14)))
                }
            }
        }
        .padding(11)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 10)
                .fill(palette.sidebarCardFill)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10)
                .strokeBorder(palette.cardBorder, lineWidth: 0.8)
        )
    }

    // MARK: - Card 1: Colab 机型订阅与运行监控

    private var colabMonitorCard: some View {
        let snap = vm.monitorColabSnapshot
        let activeVMs = snap?.active_assignments ?? vm.activeVMCount
        let isRuntimeActive = activeVMs > 0 || vm.isConnected
        let subCount = vm.monitorConfig.colab.subscribed_gpus.count
        let cardBadge: String? = isRuntimeActive
            ? L("运行中", "Running")
            : (subCount > 0 ? L("\(subCount) 订阅", "\(subCount) sub") : nil)

        return SidebarCard(
            title: L("Colab 机型订阅与运行监控", "Colab GPU Watch & Runtime"),
            icon: "cloud.bolt",
            badge: cardBadge
        ) {
            VStack(alignment: .leading, spacing: 9) {
                Toggle(isOn: Binding(
                    get: { vm.monitorConfig.colab.monitor_active_runtime },
                    set: { newVal in
                        var next = vm.monitorConfig
                        next.colab.monitor_active_runtime = newVal
                        Task { await vm.saveMonitorConfig(next) }
                    }
                )) {
                    Text(L("监控运行中实例（空闲 / 掉线 / 进程 / 余额）", "Monitor active runtime (idle / reclaim / proc / balance)"))
                        .font(.system(size: 11, weight: .medium))
                        .fixedSize(horizontal: false, vertical: true)
                }
                .toggleStyle(.switch)
                .controlSize(.mini)
                .accessibilityIdentifier("monitor.colabRuntimeToggle")

                VStack(alignment: .leading, spacing: 5) {
                    HStack {
                        Text(L("账号资格监控（eligibleGpus）", "Account Eligibility Watch (eligibleGpus)"))
                            .font(.system(size: 10.5, weight: .semibold))
                            .foregroundStyle(.secondary)
                        Spacer()
                        if snap?.logged_in == true {
                            Text(L("绿点=账号有资格", "Green=eligible"))
                                .font(.system(size: 9.5))
                                .foregroundStyle(.secondary)
                        }
                    }

                    let columns = [
                        GridItem(.flexible(), spacing: 6),
                        GridItem(.flexible(), spacing: 6),
                        GridItem(.flexible(), spacing: 6),
                    ]
                    LazyVGrid(columns: columns, spacing: 6) {
                        ForEach(MonitorFormatting.colabGPUChoices, id: \.self) { gpu in
                            colabGPUChip(gpu: gpu, snapshot: snap)
                        }
                    }
                }

                VStack(alignment: .leading, spacing: 2) {
                    Toggle(isOn: Binding(
                        get: { vm.monitorConfig.colab.auto_wake_on_available },
                        set: { newVal in
                            var next = vm.monitorConfig
                            next.colab.auto_wake_on_available = newVal
                            Task { await vm.saveMonitorConfig(next) }
                        }
                    )) {
                        Text(L(
                            "账号具备所选机型资格时自动唤醒（严格单机型，不降级）",
                            "Auto-wake when account is eligible for selected GPU (strict single GPU, no fallback)"
                        ))
                        .font(.system(size: 11, weight: .medium))
                        .fixedSize(horizontal: false, vertical: true)
                    }
                    .toggleStyle(.switch)
                    .controlSize(.mini)
                    .disabled(vm.monitorConfig.colab.subscribed_gpus.isEmpty)
                    .accessibilityIdentifier("monitor.colabAutoWakeToggle")

                    Text(L("触发一次后自动关闭（严格不降级），避免循环唤醒与额外扣费。", "Triggers once (strict no-fallback) then auto-disables to avoid wake loops."))
                        .font(.system(size: 9.5))
                        .foregroundStyle(.secondary)
                }

                Divider()

                VStack(alignment: .leading, spacing: 6) {
                    HStack(spacing: 5) {
                        Image(systemName: "hourglass")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(Color.accentColor)
                        Text(L("单机型持续排队（不降级）", "Single-GPU Queue (No Fallback)"))
                            .font(.system(size: 10.5, weight: .semibold))
                            .foregroundStyle(.secondary)
                        Spacer()
                    }

                    if vm.isQueuingColab {
                        ColabQueueLiveCard(vm: vm, palette: palette)
                    } else {
                        HStack(spacing: 6) {
                            Picker(L("排队机型", "Queue GPU"), selection: Binding(
                                get: { effectiveQueuePickerGPU },
                                set: { queueTargetGPU = $0 }
                            )) {
                                ForEach(MonitorFormatting.colabGPUChoices, id: \.self) { gpu in
                                    Text(gpu).tag(gpu)
                                }
                            }
                            .labelsHidden()
                            .controlSize(.small)
                            .frame(width: 92)
                            .accessibilityIdentifier("monitor.queueGpuPicker")
                            .accessibilityLabel(L("选择单机型排队目标显卡", "Select target GPU for Single-GPU Queue"))

                            Button {
                                vm.requestStartColabQueue(gpu: effectiveQueuePickerGPU)
                            } label: {
                                HStack(spacing: 4) {
                                    Image(systemName: "play.fill")
                                        .font(.system(size: 9))
                                    Text(L("开始排队", "Start Queue"))
                                        .font(.system(size: 11, weight: .semibold))
                                }
                                .frame(maxWidth: .infinity)
                            }
                            .controlSize(.small)
                            .buttonStyle(.borderedProminent)
                            .disabled(!vm.cliLoggedIn || vm.isWakingColab)
                            .accessibilityIdentifier("monitor.startQueueButton")
                            .accessibilityLabel(L("开始单机型排队等待 \(effectiveQueuePickerGPU)", "Start Single-GPU Queue for \(effectiveQueuePickerGPU)"))
                        }

                        Text(L(
                            "按间隔实测抢占目标机型（每 \(vm.colabQueueIntervalSec)s · 最长 \(vm.colabQueueMaxWaitLabel(minutes: vm.colabQueueMaxWaitMinutes))），绝不降级到其他卡。",
                            "Actively probes target GPU every \(vm.colabQueueIntervalSec)s (max \(vm.colabQueueMaxWaitLabel(minutes: vm.colabQueueMaxWaitMinutes))), never falling back."
                        ))
                        .font(.system(size: 9.5))
                        .foregroundStyle(.secondary)
                    }
                }

                if snap?.logged_in == true || vm.cliLoggedIn {
                    Divider()
                    colabLiveSummarySection(snap: snap, isRuntimeActive: isRuntimeActive, activeVMs: activeVMs)
                } else {
                    Divider()
                    HStack(spacing: 6) {
                        Text(L("绑定 Google 账号后可实时监测 Colab 机型与实例", "Bind Google account to monitor Colab stock & runtimes"))
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                        Spacer()
                        Button(L("去绑定", "Bind")) {
                            withAnimation(.easeInOut(duration: 0.16)) {
                                vm.selectRailTab(.colab)
                            }
                        }
                        .controlSize(.mini)
                    }
                }
            }
        }
    }

    private func colabGPUChip(gpu: String, snapshot: ColabMonitorSnapshot?) -> some View {
        let subscribed = vm.isColabGPUSubscribed(gpu)
        let hasLiveStockInfo = (snapshot?.logged_in == true && snapshot?.ok == true)
        let available = hasLiveStockInfo ? (snapshot?.isGPUAvailable(gpu) ?? false) : false
        let dotColor: Color = hasLiveStockInfo
            ? (available ? palette.brandAccent : Color.secondary.opacity(0.35))
            : Color.secondary.opacity(0.28)

        return Button {
            Task { await vm.toggleColabGPUSubscription(gpu) }
        } label: {
            HStack(spacing: 4) {
                Circle()
                    .fill(dotColor)
                    .frame(width: 6, height: 6)
                Text(gpu)
                    .font(.system(size: 11, weight: subscribed ? .bold : .medium, design: .monospaced))
                    .foregroundStyle(subscribed ? palette.brandAccent : .primary)
                Spacer(minLength: 0)
                if subscribed {
                    Image(systemName: "checkmark.circle.fill")
                        .font(.system(size: 10))
                        .foregroundStyle(palette.brandAccent)
                }
            }
            .padding(.horizontal, 7)
            .padding(.vertical, 5)
            .frame(maxWidth: .infinity)
            .background(
                RoundedRectangle(cornerRadius: 7)
                    .fill(subscribed ? palette.brandAccent.opacity(0.14) : Color.primary.opacity(0.035))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 7)
                    .strokeBorder(subscribed ? palette.brandAccent.opacity(0.65) : palette.cardBorder, lineWidth: 0.9)
            )
        }
        .buttonStyle(.plain)
        .help(
            L(
                "\(gpu)：\(subscribed ? "已订阅（点击取消）" : "点击订阅有卡通知")\(hasLiveStockInfo ? (available ? " · 当前可分配" : " · 当前无可用配额") : "")",
                "\(gpu): \(subscribed ? "Subscribed (click to remove)" : "Click to subscribe")\(hasLiveStockInfo ? (available ? " · Eligible now" : " · Not eligible now") : "")"
            )
        )
        .accessibilityIdentifier("monitor.colabGpuChip.\(gpu)")
    }

    @ViewBuilder
    private func colabLiveSummarySection(
        snap: ColabMonitorSnapshot?,
        isRuntimeActive: Bool,
        activeVMs: Int
    ) -> some View {
        let balance = snap?.paid_balance ?? vm.displayRemainingCU
        let burnRate = snap?.burn_rate_hourly ?? vm.displayBurnRate

        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Label("\(fmt(balance, 1)) CU", systemImage: "creditcard")
                    .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                    .foregroundStyle(balance <= vm.monitorConfig.rules.colab_balance_floor_cu ? Color.orange : Color.primary)
                    .lineLimit(1)
                    .fixedSize(horizontal: true, vertical: false)
                Text("·")
                    .foregroundStyle(.secondary)
                Text("\(fmt(burnRate, 2)) CU/h")
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundStyle(burnRate > 0.01 ? Color.orange : Color.secondary)
                    .lineLimit(1)
                    .fixedSize(horizontal: true, vertical: false)
                Spacer()
                Text(L("\(activeVMs) 实例", "\(activeVMs) VM"))
                    .font(.system(size: 10, weight: .medium, design: .monospaced))
                    .foregroundStyle(isRuntimeActive ? palette.brandAccent : .secondary)
                    .lineLimit(1)
                    .fixedSize(horizontal: true, vertical: false)
            }

            if isRuntimeActive {
                let colabGPUs = snap?.gpus ?? []
                if !colabGPUs.isEmpty {
                    ForEach(colabGPUs) { gpu in
                        colabRuntimeGPURow(gpu: gpu, idleSeconds: snap?.idle_seconds)
                    }
                } else if vm.isConnected {
                    HStack(spacing: 6) {
                        StatusDot(color: palette.brandAccent)
                        Text(vm.displayGpuName)
                            .font(.system(size: 10.5, weight: .semibold))
                            .lineLimit(1)
                        Spacer()
                        if vm.vramTotalGB > 0 {
                            Text(String(format: "VRAM %.1f/%.0fG", vm.vramUsedGB, vm.vramTotalGB))
                                .font(.system(size: 10, design: .monospaced))
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                                .fixedSize(horizontal: true, vertical: false)
                        }
                    }
                    .padding(.horizontal, 7)
                    .padding(.vertical, 5)
                    .background(RoundedRectangle(cornerRadius: 7).fill(Color.primary.opacity(0.035)))
                }

                if let diskFree = snap?.disk_free_gb ?? (vm.diskTotalGB > 0 ? vm.diskFreeGB : nil),
                   let diskTotal = snap?.disk_total_gb ?? (vm.diskTotalGB > 0 ? vm.diskTotalGB : nil),
                   diskTotal > 0 {
                    Text(String(format: L("磁盘可用 %.1f / %.0f GB", "Disk free %.1f / %.0f GB"), diskFree, diskTotal))
                        .font(.system(size: 9.5, design: .monospaced))
                        .foregroundStyle(diskFree < vm.monitorConfig.rules.disk_min_free_gb ? Color.orange : Color.secondary)
                }
            }

            if let err = snap?.error, !err.isEmpty {
                Text(err)
                    .font(.system(size: 9.5))
                    .foregroundStyle(.orange)
                    .lineLimit(2)
            }
        }
    }

    private func colabRuntimeGPURow(gpu: SSHGPUInfo, idleSeconds: Double?) -> some View {
        let usedGB = (gpu.vram_used_mb ?? 0) / 1024.0
        let totalGB = max(0.0, (gpu.vram_total_mb ?? 0) / 1024.0)
        let util = gpu.util_pct ?? 0
        let temp = gpu.temp_c ?? 0
        let showIdle = (idleSeconds ?? 0) >= 60

        return VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 5) {
                Text(gpu.name ?? "GPU \(gpu.index)")
                    .font(.system(size: 10.5, weight: .semibold))
                    .lineLimit(1)
                Spacer()
                if showIdle, let idleSec = idleSeconds {
                    idlePill(MonitorFormatting.idleDurationText(idleSec))
                }
                Text(String(format: "%.0f%% · %.1f/%.0fG%@", util, usedGB, totalGB, temp > 0 ? String(format: " · %.0f°C", temp) : ""))
                    .font(.system(size: 9.5, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .fixedSize(horizontal: true, vertical: false)
            }

            if let procs = gpu.processes, !procs.isEmpty {
                ForEach(procs.prefix(3)) { proc in
                    processWatchRow(backend: "colab", target: "colab", gpuIndex: gpu.index, proc: proc)
                }
            }
        }
        .padding(.horizontal, 7)
        .padding(.vertical, 5)
        .background(RoundedRectangle(cornerRadius: 7).fill(Color.primary.opacity(0.035)))
    }

    // MARK: - Card 2: SSH 多机订阅监控

    private var sshMonitorCard: some View {
        let badgeText: String? = subscribedSSHHosts.isEmpty
            ? nil
            : "\(onlineSubscribedSSHCount)/\(subscribedSSHHosts.count)"

        return SidebarCard(
            title: L("SSH 多机订阅监控", "SSH Multi-Host Watch"),
            icon: "server.rack",
            badge: badgeText
        ) {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 6) {
                    if !unsubscribedSSHHosts.isEmpty {
                        Menu {
                            ForEach(unsubscribedSSHHosts) { host in
                                Button {
                                    Task { await vm.toggleSSHHostSubscription(alias: host.alias) }
                                } label: {
                                    let costTag: String = {
                                        if let c = host.hourly_cost, c > 0 {
                                            return String(format: " · %@%.2f/h", MonitorFormatting.currencySymbol(host.currency), c)
                                        }
                                        return ""
                                    }()
                                    Text("\(host.alias) (\(host.hostname))\(costTag)")
                                }
                            }
                        } label: {
                            Label(L("订阅主机", "Subscribe Host"), systemImage: "plus.circle.fill")
                                .font(.system(size: 11, weight: .semibold))
                        }
                        .controlSize(.small)
                        .accessibilityIdentifier("monitor.subscribeSSHMenu")
                    } else if vm.sshHosts.isEmpty {
                        Button {
                            Task { await vm.refreshSSHHosts() }
                        } label: {
                            Label(L("扫描 SSH 主机", "Scan SSH Hosts"), systemImage: "arrow.clockwise")
                                .font(.system(size: 10.5, weight: .medium))
                        }
                        .controlSize(.mini)
                    } else {
                        Text(L("已发现的 SSH 主机均已订阅", "All discovered SSH hosts subscribed"))
                            .font(.system(size: 10))
                            .foregroundStyle(.secondary)
                    }

                    Spacer()

                    Button {
                        withAnimation(.easeInOut(duration: 0.16)) {
                            vm.selectRailTab(.ssh)
                        }
                    } label: {
                        Text(L("管理主机", "Manage"))
                            .font(.system(size: 10.5, weight: .medium))
                    }
                    .buttonStyle(.link)
                }

                if subscribedSSHHosts.isEmpty {
                    Text(L("尚未订阅 SSH 主机。点击「+ 订阅主机」或在 SSH 面板点铃铛即可后台监控多台机器。", "No SSH hosts subscribed yet. Add one above or click the bell in the SSH tab to monitor multiple hosts."))
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                } else {
                    VStack(spacing: 7) {
                        ForEach(subscribedSSHHosts) { sub in
                            let snap = vm.monitorSSHSnapshots.first(where: { $0.alias == sub.alias })
                            let cfg = vm.sshHosts.first(where: { $0.alias == sub.alias })
                            subscribedSSHHostCard(sub: sub, snap: snap, cfg: cfg)
                        }
                    }
                }
            }
        }
    }

    private func subscribedSSHHostCard(
        sub: SSHHostSubscription,
        snap: SSHHostLiveSnapshot?,
        cfg: SSHHostConfig?
    ) -> some View {
        let isOnline = (snap?.ok == true && snap?.connected == true)
        let fails = snap?.consecutive_failures ?? 0
        let dotColor: Color = isOnline
            ? palette.brandAccent
            : (fails >= max(1, vm.monitorConfig.rules.offline_consecutive_fails) ? .red : .orange)
        let rate = snap?.hourly_cost ?? cfg?.hourly_cost ?? 0.0
        let sym = MonitorFormatting.currencySymbol(snap?.currency ?? cfg?.currency)
        let gpus = snap?.gpus ?? []
        var seenProcIDs = Set<String>()
        var collectedProcs: [IndexedGPUProcess] = []
        for gpu in gpus {
            for proc in (gpu.processes ?? []) {
                let item = IndexedGPUProcess(gpuIndex: gpu.index, proc: proc)
                if seenProcIDs.insert(item.id).inserted {
                    collectedProcs.append(item)
                }
            }
        }

        return VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 5) {
                StatusDot(color: dotColor)
                Text(sub.alias)
                    .font(.system(size: 11.5, weight: .bold))
                    .lineLimit(1)
                if rate > 0 {
                    Text(String(format: "%@%.2f/h", sym, rate))
                        .font(.system(size: 9.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(.orange)
                        .lineLimit(1)
                        .fixedSize(horizontal: true, vertical: false)
                        .padding(.horizontal, 4.5)
                        .padding(.vertical, 1)
                        .background(Capsule().fill(Color.orange.opacity(0.12)))
                }
                Spacer(minLength: 2)
                Button(L("切换", "Switch")) {
                    vm.selectedSSHHostAlias = sub.alias
                    withAnimation(.easeInOut(duration: 0.16)) {
                        vm.selectRailTab(.ssh)
                    }
                }
                .controlSize(.mini)
                .help(L("切换到 \(sub.alias) 并打开 SSH 面板", "Switch to \(sub.alias) in SSH tab"))

                Button {
                    Task { await vm.toggleSSHHostSubscription(alias: sub.alias) }
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                }
                .buttonStyle(.plain)
                .help(L("取消订阅 \(sub.alias)", "Unsubscribe \(sub.alias)"))
                .accessibilityLabel(L("取消订阅 SSH 主机 \(sub.alias)", "Unsubscribe SSH host \(sub.alias)"))
            }

            if isOnline {
                if gpus.isEmpty {
                    Text(L("在线 · 未报告 NVIDIA GPU", "Online · no NVIDIA GPU reported"))
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                } else {
                    let avgUtil = gpus.reduce(0.0) { $0 + ($1.util_pct ?? 0.0) } / Double(gpus.count)
                    let usedGB = gpus.reduce(0.0) { $0 + (($1.vram_used_mb ?? 0.0) / 1024.0) }
                    let totalGB = gpus.reduce(0.0) { $0 + (($1.vram_total_mb ?? 0.0) / 1024.0) }
                    let maxTemp = gpus.compactMap(\.temp_c).max() ?? 0.0
                    let idleCount = snap?.idle_gpu_count ?? 0
                    let idleSec = snap?.idle_seconds ?? 0.0

                    HStack(spacing: 5) {
                        Text(String(
                            format: "%d GPU · %.0f%% · %.1f/%.0fG%@",
                            gpus.count,
                            avgUtil,
                            usedGB,
                            totalGB,
                            maxTemp > 0 ? String(format: " · %.0f°C", maxTemp) : ""
                        ))
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundStyle(maxTemp >= vm.monitorConfig.rules.temp_threshold_c ? Color.red : Color.secondary)
                        .lineLimit(1)

                        Spacer(minLength: 2)

                        if idleSec >= 60 {
                            idlePill(MonitorFormatting.idleDurationText(idleSec))
                        } else if idleCount > 0 {
                            idlePill(L("\(idleCount) 空闲", "\(idleCount) idle"))
                        }
                    }

                    if !collectedProcs.isEmpty {
                        VStack(alignment: .leading, spacing: 2.5) {
                            ForEach(collectedProcs.prefix(3)) { item in
                                processWatchRow(
                                    backend: "ssh",
                                    target: sub.alias,
                                    gpuIndex: item.gpuIndex,
                                    proc: item.proc
                                )
                            }
                        }
                    }
                }
            } else {
                Text(
                    snap?.error?.isEmpty == false
                        ? snap!.error!
                        : (snap == nil
                           ? L("等待首次监控轮询…", "Waiting for first monitor poll…")
                           : L("主机离线或未建立连接", "Host offline or disconnected"))
                )
                .font(.system(size: 9.5))
                .foregroundStyle(fails > 0 ? .orange : .secondary)
                .lineLimit(2)
            }
        }
        .padding(8)
        .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.035)))
        .overlay(
            RoundedRectangle(cornerRadius: 8)
                .strokeBorder(palette.cardBorder, lineWidth: 0.8)
        )
    }

    private func processWatchRow(
        backend: String,
        target: String,
        gpuIndex: Int,
        proc: SSHGPUProcessInfo
    ) -> some View {
        let watching = vm.isWatchingProcess(backend: backend, target: target, pid: proc.pid)
        return HStack(spacing: 4) {
            Text("G\(gpuIndex) · PID \(proc.pid) · \(Int(proc.mem_mb ?? 0))M · \(proc.cmd ?? "")")
                .font(.system(size: 9.5, design: .monospaced))
                .foregroundStyle(.secondary)
                .lineLimit(1)
                .truncationMode(.tail)
            Spacer(minLength: 2)
            Button {
                Task {
                    await vm.toggleWatchGPUProcess(
                        backend: backend,
                        target: target,
                        gpuIndex: gpuIndex,
                        proc: proc
                    )
                }
            } label: {
                HStack(spacing: 2.5) {
                    Image(systemName: watching ? "eye.fill" : "eye")
                        .font(.system(size: 9.5, weight: .semibold))
                    Text(watching ? L("已盯住", "Watching") : L("盯住", "Watch"))
                        .font(.system(size: 9, weight: .semibold))
                }
                .foregroundStyle(watching ? palette.brandAccent : .secondary)
                .padding(.horizontal, 5)
                .padding(.vertical, 1.5)
                .background(
                    Capsule().fill(watching ? palette.brandAccent.opacity(0.14) : Color.primary.opacity(0.06))
                )
            }
            .buttonStyle(.plain)
            .help(watching
                  ? L("点击取消盯住 PID \(proc.pid)", "Click to unwatch PID \(proc.pid)")
                  : L("盯住该进程：结束或崩溃时通知", "Watch process: notify on exit"))
        }
    }

    private func idlePill(_ text: String) -> some View {
        Text(text)
            .font(.system(size: 9, weight: .semibold))
            .foregroundStyle(palette.brandAccent)
            .lineLimit(1)
            .fixedSize(horizontal: true, vertical: false)
            .padding(.horizontal, 5)
            .padding(.vertical, 1)
            .background(Capsule().fill(palette.brandAccent.opacity(0.14)))
    }

    // MARK: - Card 3: 已盯住的进程

    private var watchedProcessesCard: some View {
        SidebarCard(
            title: L("已盯住的进程", "Watched Processes"),
            icon: "eye.circle",
            badge: "\(vm.monitorConfig.watched_processes.count)"
        ) {
            VStack(spacing: 6) {
                ForEach(vm.monitorConfig.watched_processes) { item in
                    HStack(spacing: 6) {
                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 4) {
                                Text(item.backend.lowercased() == "colab" ? "Colab" : "SSH · \(item.target)")
                                    .font(.system(size: 10, weight: .bold))
                                    .foregroundStyle(item.backend.lowercased() == "colab" ? Color.blue : Color.purple)
                                Text("GPU\(item.gpu_index) · PID \(item.pid)")
                                    .font(.system(size: 10, design: .monospaced))
                                    .foregroundStyle(.secondary)
                            }
                            Text(item.cmd.isEmpty ? (item.user.isEmpty ? "PID \(item.pid)" : item.user) : item.cmd)
                                .font(.system(size: 9.5, design: .monospaced))
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                                .truncationMode(.tail)
                        }
                        Spacer(minLength: 2)
                        Text(item.alive ? L("运行中", "Alive") : L("已结束", "Exited"))
                            .font(.system(size: 9, weight: .semibold))
                            .foregroundStyle(item.alive ? palette.brandAccent : .orange)
                            .lineLimit(1)
                            .fixedSize(horizontal: true, vertical: false)
                            .padding(.horizontal, 5)
                            .padding(.vertical, 1.5)
                            .background(Capsule().fill((item.alive ? palette.brandAccent : Color.orange).opacity(0.14)))

                        Button {
                            Task { await vm.unwatchProcess(id: item.id) }
                        } label: {
                            Image(systemName: "xmark")
                                .font(.system(size: 9.5, weight: .semibold))
                                .foregroundStyle(.secondary)
                        }
                        .buttonStyle(.plain)
                        .help(L("移除进程监控", "Stop watching process"))
                        .accessibilityLabel(L("停止盯住进程 PID \(item.pid)", "Stop watching process PID \(item.pid)"))
                    }
                    .padding(.horizontal, 7)
                    .padding(.vertical, 5)
                    .background(RoundedRectangle(cornerRadius: 7).fill(Color.primary.opacity(0.035)))
                }
            }
        }
    }

    // MARK: - Card 4: 监控告警记录

    private var alertTimelineCard: some View {
        SidebarCard(
            title: L("监控告警记录", "Alert Timeline"),
            icon: "bell.badge",
            badge: vm.monitorUnreadCount > 0 ? "\(vm.monitorUnreadCount)" : nil
        ) {
            VStack(alignment: .leading, spacing: 7) {
                HStack(spacing: 8) {
                    Button(L("全部已读", "Mark All Read")) {
                        Task { await vm.acknowledgeMonitorAlerts() }
                    }
                    .controlSize(.mini)
                    .disabled(vm.monitorUnreadCount == 0)

                    Button(L("清空", "Clear")) {
                        Task { await vm.clearMonitorAlerts() }
                    }
                    .controlSize(.mini)
                    .disabled(vm.monitorAlerts.isEmpty)

                    Spacer()
                }

                if vm.monitorAlerts.isEmpty && visibleRemoteAlerts.isEmpty {
                    Text(L("暂无监控告警记录。", "No monitor alerts yet."))
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .padding(.vertical, 2)
                } else {
                    LazyVStack(spacing: 6) {
                        if showLocalMonitorCards {
                            ForEach(vm.monitorAlerts.prefix(25)) { alert in
                                alertRow(alert)
                            }
                        }
                        ForEach(visibleRemoteAlerts.prefix(25)) { rAlert in
                            remoteAlertRow(rAlert)
                        }
                    }
                }
            }
        }
    }

    private func remoteAlertRow(_ alert: FederatedAlertItem) -> some View {
        let severity = alertSeverityStyle(alert.level)
        return HStack(alignment: .top, spacing: 7) {
            Image(systemName: severity.icon)
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(severity.color)
                .padding(.top, 1.5)

            VStack(alignment: .leading, spacing: 2.5) {
                HStack(spacing: 4) {
                    Text(alert.source_node_name)
                        .font(.system(size: 9, weight: .bold))
                        .foregroundStyle(Color.accentColor)
                        .padding(.horizontal, 4.5)
                        .padding(.vertical, 1)
                        .background(Capsule().fill(Color.accentColor.opacity(0.14)))
                    let targetText = alert.target.isEmpty ? alert.backend.uppercased() : "\(alert.backend.uppercased()) · \(alert.target)"
                    Text(targetText)
                        .font(.system(size: 9, weight: .bold, design: .monospaced))
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(MonitorFormatting.shortTimestamp(alert.created_at))
                        .font(.system(size: 9, design: .monospaced))
                        .foregroundStyle(.secondary)
                }
                Text(alert.title.isEmpty ? alert.rule : alert.title)
                    .font(.system(size: 11, weight: .semibold))
                    .lineLimit(1)
                if !alert.message.isEmpty {
                    Text(alert.message)
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .lineLimit(2)
                }
            }
        }
        .padding(7)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 7).fill(Color.primary.opacity(0.03)))
    }

    private func alertRow(_ alert: MonitorAlertItem) -> some View {
        let severity = alertSeverityStyle(alert.level)
        return Button {
            if !alert.acknowledged {
                Task { await vm.acknowledgeMonitorAlerts(id: alert.id) }
            }
        } label: {
            HStack(alignment: .top, spacing: 7) {
                Image(systemName: severity.icon)
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(severity.color)
                    .padding(.top, 1.5)

                VStack(alignment: .leading, spacing: 2.5) {
                    HStack(spacing: 4) {
                        let targetText = alert.target.isEmpty ? alert.backend.uppercased() : "\(alert.backend.uppercased()) · \(alert.target)"
                        Text(targetText)
                            .font(.system(size: 9, weight: .bold, design: .monospaced))
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 4)
                            .padding(.vertical, 0.5)
                            .background(RoundedRectangle(cornerRadius: 3.5).fill(Color.primary.opacity(0.06)))
                        Spacer(minLength: 2)
                        Text(MonitorFormatting.relativeOrShortTime(alert.created_at))
                            .font(.system(size: 9, design: .monospaced))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                            .fixedSize(horizontal: true, vertical: false)
                        if !alert.acknowledged {
                            Circle()
                                .fill(Color.red)
                                .frame(width: 6, height: 6)
                        }
                    }

                    Text(alert.title)
                        .font(.system(size: 11, weight: alert.acknowledged ? .medium : .bold))
                        .foregroundStyle(.primary)
                        .multilineTextAlignment(.leading)

                    if !alert.body.isEmpty {
                        Text(alert.body)
                            .font(.system(size: 10))
                            .foregroundStyle(.secondary)
                            .multilineTextAlignment(.leading)
                            .lineLimit(3)
                    }
                }
            }
            .padding(7)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 7)
                    .fill(alert.acknowledged ? Color.primary.opacity(0.025) : severity.color.opacity(0.08))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 7)
                    .strokeBorder(alert.acknowledged ? palette.cardBorder.opacity(0.6) : severity.color.opacity(0.32), lineWidth: 0.8)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(alert.acknowledged ? L("已读告警", "Acknowledged alert") : L("点击标记为已读", "Click to acknowledge"))
    }

    private func alertSeverityStyle(_ level: String) -> (icon: String, color: Color) {
        switch level.lowercased() {
        case "critical", "error":
            return ("exclamationmark.octagon.fill", .red)
        case "warning", "warn":
            return ("exclamationmark.triangle.fill", .orange)
        case "success", "ok", "resolved":
            return ("checkmark.circle.fill", palette.brandAccent)
        default:
            return ("info.circle.fill", .blue)
        }
    }
}

// MARK: - 共享组件：单机型持续排队实时状态卡（Colab 面板 & 监控抽屉复用）

struct ColabQueueLiveCard: View {
    @ObservedObject var vm: StudioViewModel
    let palette: StudioPalette

    private var targetGPU: String {
        vm.colabQueueTargetGPU.isEmpty ? vm.wakeGPUChoice : vm.colabQueueTargetGPU
    }

    private var stateBadge: (label: String, color: Color) {
        if vm.colabQueueBlockedBy412 || vm.colabQueueState == "blocked_412" {
            return (L("配额受限 412", "Quota 412"), .orange)
        }
        switch vm.colabQueueState {
        case "acquired":
            return (L("已抢到卡", "Acquired"), .green)
        case "deploying":
            return (
                vm.colabQueueActiveDeployMode == "bare"
                    ? L("配置纯算力环境", "Preparing bare runtime")
                    : L("部署云端服务", "Deploying cloud server"),
                Color.accentColor
            )
        case "ready":
            return (L("已就绪", "Ready"), .green)
        case "timeout":
            return (L("已超时", "Timeout"), .orange)
        case "error":
            return (L("异常", "Error"), .red)
        default:
            return (L("排队中", "Queuing"), Color.accentColor)
        }
    }

    private var maxWaitDisplay: String {
        if vm.colabQueueMaxWaitSec <= 0 {
            return L("不限", "∞")
        }
        return vm.colabQueueMaxWaitLabel(minutes: max(1, vm.colabQueueMaxWaitSec / 60))
    }

    private var existingAcceleratorsText: String {
        let names = vm.colabQueueExistingSessions.compactMap { session -> String? in
            if let acc = session.accelerator?.trimmingCharacters(in: .whitespacesAndNewlines), !acc.isEmpty {
                return acc
            }
            if let variant = session.variant?.trimmingCharacters(in: .whitespacesAndNewlines), !variant.isEmpty {
                return variant
            }
            return nil
        }
        return names.joined(separator: ", ")
    }

    var body: some View {
        let badge = stateBadge
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                if vm.colabQueueBlockedBy412 {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(.orange)
                } else {
                    ProgressView()
                        .controlSize(.mini)
                        .frame(width: 12, height: 12)
                }

                Text(targetGPU)
                    .font(.system(size: 11.5, weight: .bold, design: .monospaced))
                    .foregroundStyle(.primary)

                Text(badge.label)
                    .font(.system(size: 9.5, weight: .bold))
                    .foregroundStyle(badge.color)
                    .padding(.horizontal, 5.5)
                    .padding(.vertical, 1.5)
                    .background(Capsule().fill(badge.color.opacity(0.14)))
                    .lineLimit(1)
                    .fixedSize(horizontal: true, vertical: false)

                Spacer(minLength: 4)

                Button(L("取消排队", "Cancel")) {
                    vm.cancelColabGPUQueue()
                }
                .controlSize(.mini)
                .buttonStyle(.bordered)
                .accessibilityIdentifier("colab.queueCancelButton")
                .accessibilityLabel(L("取消 \(targetGPU) 单机型排队", "Cancel Single-GPU Queue for \(targetGPU)"))
            }

            HStack(spacing: 5) {
                Text(vm.colabQueueAttempt > 0
                     ? L("第 \(vm.colabQueueAttempt) 次", "#\(vm.colabQueueAttempt)")
                     : L("准备第 1 次…", "Starting #1…"))
                    .font(.system(size: 10, weight: .semibold, design: .monospaced))
                    .foregroundStyle(.primary)
                Text("·")
                    .foregroundStyle(.secondary)
                Text("\(vm.colabQueueElapsedText) / \(maxWaitDisplay)")
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
                Spacer(minLength: 2)
                Text(vm.colabQueueActiveDeployMode == "bare" ? "Bare" : "app.py")
                    .font(.system(size: 9.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .padding(.horizontal, 4.5)
                    .padding(.vertical, 1)
                    .background(RoundedRectangle(cornerRadius: 4).fill(Color.primary.opacity(0.06)))
            }

            if !vm.colabQueueLastError.isEmpty && !vm.colabQueueBlockedBy412 {
                Text(vm.colabQueueLastError)
                    .font(.system(size: 10))
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if vm.colabQueueBlockedBy412 {
                VStack(alignment: .leading, spacing: 6) {
                    HStack(alignment: .top, spacing: 5) {
                        Image(systemName: "exclamationmark.octagon.fill")
                            .font(.system(size: 11))
                            .foregroundStyle(.orange)
                            .padding(.top, 1)
                        VStack(alignment: .leading, spacing: 2.5) {
                            Text(L("HTTP 412 并发实例配额受限", "HTTP 412 Concurrency Quota Limit"))
                                .font(.system(size: 10.5, weight: .bold))
                                .foregroundStyle(.orange)
                            Text(L(
                                "账号下存在其他运行中实例（默认未强杀）。可手动停止或一键释放旧实例后继续排队。",
                                "Another runtime is active under your account (not auto-killed). Release it below to continue queueing."
                            ))
                            .font(.system(size: 10))
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)

                            if !existingAcceleratorsText.isEmpty {
                                Text(L("当前占用：\(existingAcceleratorsText)", "Active: \(existingAcceleratorsText)"))
                                    .font(.system(size: 9.5, weight: .medium, design: .monospaced))
                                    .foregroundStyle(.orange)
                                    .lineLimit(2)
                            }
                        }
                    }

                    Button {
                        Task { await vm.releaseExistingAndContinueQueue() }
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "arrow.triangle.2.circlepath.circle.fill")
                                .font(.system(size: 10.5))
                            Text(L("释放旧实例并继续排队", "Release Old & Continue Queue"))
                                .font(.system(size: 10.5, weight: .semibold))
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .controlSize(.small)
                    .buttonStyle(.borderedProminent)
                    .tint(.orange)
                    .accessibilityIdentifier("colab.queueReleaseAndContinueButton")
                    .accessibilityLabel(L("释放旧实例并继续排队等待 \(targetGPU)", "Release existing runtime and continue queueing for \(targetGPU)"))
                }
                .padding(7)
                .background(RoundedRectangle(cornerRadius: 7).fill(Color.orange.opacity(0.11)))
                .overlay(
                    RoundedRectangle(cornerRadius: 7)
                        .strokeBorder(Color.orange.opacity(0.45), lineWidth: 0.9)
                )
            }
        }
        .padding(8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 8)
                .fill(vm.colabQueueBlockedBy412 ? Color.orange.opacity(0.06) : Color.accentColor.opacity(0.06))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8)
                .strokeBorder(vm.colabQueueBlockedBy412 ? Color.orange.opacity(0.55) : palette.cardBorder, lineWidth: 0.9)
        )
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("colab.queueLiveCard")
    }
}

// MARK: - 单机型持续排队确认弹窗

struct ColabQueueConfirmSheet: View {
    @ObservedObject var vm: StudioViewModel

    private var targetGPU: String {
        vm.pendingQueueTargetGPU.isEmpty ? vm.wakeGPUChoice.uppercased() : vm.pendingQueueTargetGPU
    }

    private var activeRuntimeCount: Int {
        max(vm.activeVMCount, vm.isConnected ? 1 : 0, vm.colabQueueExistingSessions.count)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 10) {
                Image(systemName: "hourglass.badge.plus")
                    .font(.system(size: 20, weight: .semibold))
                    .foregroundStyle(Color.accentColor)
                VStack(alignment: .leading, spacing: 3) {
                    Text(L("启动单机型持续排队", "Start Single-GPU Continuous Queue"))
                        .font(.headline)
                    HStack(spacing: 6) {
                        Text(targetGPU)
                            .font(.system(size: 11, weight: .bold, design: .monospaced))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 7)
                            .padding(.vertical, 2)
                            .background(Capsule().fill(Color.accentColor))
                        Text(L("严格单机型不降级", "Strict single GPU · No fallback"))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }

            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text(L("尝试间隔", "Retry Interval"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text("\(vm.colabQueueIntervalSec)s")
                        .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                }
                HStack {
                    Text(L("最长等待", "Max Wait"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(vm.colabQueueMaxWaitLabel(minutes: vm.colabQueueMaxWaitMinutes))
                        .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                }
                HStack {
                    Text(L("抢到后部署模式", "Post-Acquire Mode"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(vm.colabQueueDeployMode == "bare"
                         ? L("纯算力裸机 (Bare)", "Bare Compute Runtime")
                         : L("完整服务 (app.py)", "Full Server (app.py)"))
                        .font(.system(size: 11.5, weight: .semibold))
                }
            }
            .padding(10)
            .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.045)))

            if activeRuntimeCount > 0 {
                HStack(alignment: .top, spacing: 7) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .font(.system(size: 13))
                        .foregroundStyle(.orange)
                        .padding(.top, 1)
                    Text(L(
                        "当前账号检测到 \(activeRuntimeCount) 台活跃 Colab 实例。继续排队不会强杀该实例，但若达到并发配额上限可能触发 HTTP 412。",
                        "Detected \(activeRuntimeCount) active Colab runtime(s) under this account. Queueing will not kill it by default, though hitting the concurrency quota may return HTTP 412."
                    ))
                    .font(.caption)
                    .foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
                }
                .padding(9)
                .background(RoundedRectangle(cornerRadius: 8).fill(Color.orange.opacity(0.11)))
                .overlay(
                    RoundedRectangle(cornerRadius: 8)
                        .strokeBorder(Color.orange.opacity(0.35), lineWidth: 0.8)
                )
            }

            VStack(alignment: .leading, spacing: 5) {
                Toggle(
                    L("排队前释放其他旧实例以腾出并发配额", "Release other existing instances before queueing to free concurrency quota"),
                    isOn: $vm.pendingQueueReleaseExisting
                )
                .toggleStyle(.checkbox)
                .font(.callout)
                .accessibilityIdentifier("colab.queueConfirm.releaseExistingToggle")

                Text(L(
                    "默认不强杀正在跑任务的机器；如遇 HTTP 412 并发配额受限，排队面板会提示并提供一键释放。",
                    "Running jobs are never killed by default; if HTTP 412 concurrency limit occurs, the queue panel will alert you and offer a 1-click release."
                ))
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            }

            HStack {
                Spacer()
                Button(L("取消", "Cancel"), role: .cancel) {
                    vm.showColabQueueConfirm = false
                }
                .keyboardShortcut(.cancelAction)
                .accessibilityIdentifier("colab.queueConfirm.cancelButton")

                Button(L("开始排队", "Start Queue")) {
                    let gpu = targetGPU
                    let releaseExisting = vm.pendingQueueReleaseExisting
                    vm.showColabQueueConfirm = false
                    Task {
                        await vm.startColabGPUQueue(gpu: gpu, releaseExisting: releaseExisting)
                    }
                }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.defaultAction)
                .accessibilityIdentifier("colab.queueConfirm.startButton")
            }
            .padding(.top, 4)
        }
        .padding(20)
        .frame(width: 430)
    }
}
