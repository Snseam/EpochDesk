import SwiftUI
import AppKit

// MARK: - StudioViewModel 扩展：机器自动监控、Colab 机型订阅、SSH 多机监控与通知推送 (machine_monitor.py)

extension StudioViewModel {
    var machineMonitorScriptPath: String {
        LocalRuntimePaths.resolveBundledOrRepoFile("machine_monitor.py")
    }

    var hasActiveMachineMonitorWatch: Bool {
        guard monitorConfig.enabled else { return false }
        let isColabReady = cliLoggedIn || (monitorColabSnapshot?.logged_in == true)
        let hasColabWatch = isColabReady && (
            monitorConfig.colab.monitor_active_runtime || !monitorConfig.colab.subscribed_gpus.isEmpty
        )
        let hasSSHWatch = monitorConfig.ssh_hosts.contains(where: \.enabled)
        let hasProcWatch = !monitorConfig.watched_processes.isEmpty
        return hasColabWatch || hasSSHWatch || hasProcWatch
    }

    var hasExplicitMachineMonitorSubscription: Bool {
        guard monitorConfig.enabled else { return false }
        return !monitorConfig.colab.subscribed_gpus.isEmpty
            || monitorConfig.ssh_hosts.contains(where: \.enabled)
            || !monitorConfig.watched_processes.isEmpty
    }

    // MARK: - CLI 调用与定时调度

    func runMachineMonitorCommand(
        _ args: [String],
        timeoutSec: TimeInterval = 45,
        extraEnv: [String: String] = [:],
        stdinData: Data? = nil
    ) async -> String {
        let script = machineMonitorScriptPath
        guard FileManager.default.fileExists(atPath: script) else { return "" }
        let pyBin = await ensureBridgePythonBin(installIfMissing: false)
            ?? LocalRuntimePaths.findSystemPython3()
            ?? "/usr/bin/python3"
        return await withCheckedContinuation { continuation in
            DispatchQueue.global(qos: .userInitiated).async {
                guard let raw = Self.runProcessCapturingStdout(
                    executablePath: pyBin,
                    arguments: [script] + args,
                    timeoutSec: timeoutSec,
                    extraEnv: extraEnv,
                    stdinData: stdinData
                ) else {
                    continuation.resume(returning: "")
                    return
                }
                continuation.resume(returning: Self.extractJSONPayload(from: raw))
            }
        }
    }

    private func enqueueMonitorMutation<T>(
        _ operation: @escaping @MainActor () async -> T
    ) async -> T {
        let previous = monitorMutationTail
        let task = Task<T, Never> { @MainActor in
            await previous?.value
            return await operation()
        }
        let tail = Task<Void, Never> { @MainActor in
            _ = await task.value
        }
        monitorMutationTail = tail
        let result = await task.value
        if monitorMutationTail == tail {
            monitorMutationTail = nil
        }
        return result
    }

    private func decodeMonitorPayload(from out: String) -> MonitorPayload? {
        guard let data = out.data(using: .utf8) else { return nil }
        return try? JSONDecoder().decode(MonitorPayload.self, from: data)
    }

    private func monitorServerHTTP(
        path: String,
        method: String = "GET",
        bodyData: Data? = nil,
        timeoutSec: TimeInterval = 45
    ) async -> MonitorPayload? {
        guard researchServerRunning,
              let url = URL(string: "\(researchServerBaseURL)\(path)") else { return nil }
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.timeoutInterval = timeoutSec
        if let bodyData {
            req.httpBody = bodyData
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse,
              (200...299).contains(http.statusCode) else {
            return nil
        }
        return try? JSONDecoder().decode(MonitorPayload.self, from: data)
    }

    func rescheduleMachineMonitorTimer() {
        stopMachineMonitorPolling()
        guard monitorConfig.enabled else { return }
        let interval = TimeInterval(max(15, monitorConfig.poll_interval_sec))
        monitorPollTimer = Timer.scheduledTimer(withTimeInterval: interval, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self, self.hasActiveMachineMonitorWatch else { return }
                await self.pollMachineMonitor(manual: false)
            }
        }
        monitorPollTimer?.tolerance = 2.0
    }

    func stopMachineMonitorPolling() {
        monitorPollTimer?.invalidate()
        monitorPollTimer = nil
    }

    // MARK: - 状态加载与轮询

    func loadMonitorState() async {
        let startSeq = monitorActionSeq
        var payload = await monitorServerHTTP(path: "/api/monitor/state", method: "GET", timeoutSec: 10)
        if payload == nil {
            let out = await runMachineMonitorCommand(["state"], timeoutSec: 20)
            payload = decodeMonitorPayload(from: out)
        }
        guard let payload else {
            rescheduleMachineMonitorTimer()
            return
        }
        applyMonitorPayload(
            payload,
            allowConfigAndAlertOverwrite: monitorActionSeq == startSeq,
            dispatchNewAlertsAndActions: false
        )
        rescheduleMachineMonitorTimer()
    }

    func pollMachineMonitor(manual: Bool = false) async {
        guard !isMonitorPolling else { return }
        isMonitorPolling = true
        defer { isMonitorPolling = false }

        let startSeq = monitorActionSeq
        let hasWatchedColabProcess = monitorConfig.watched_processes.contains {
            $0.backend == "colab" && $0.alive
        }
        let colabDict = isConnected ? buildConnectedColabStatusDict() : nil
        let skipColabTelem = (colabDict != nil) && !hasWatchedColabProcess

        var payload: MonitorPayload? = nil
        if researchServerRunning {
            var bodyObj: [String: Any] = ["skip_colab_telemetry": skipColabTelem]
            if let colabDict {
                bodyObj["colab_status"] = colabDict
            }
            if let bodyData = try? JSONSerialization.data(withJSONObject: bodyObj) {
                payload = await monitorServerHTTP(
                    path: "/api/monitor/poll",
                    method: "POST",
                    bodyData: bodyData,
                    timeoutSec: 60
                )
            }
        }

        if payload == nil {
            var args = ["poll"]
            if let colabDict,
               let data = try? JSONSerialization.data(withJSONObject: colabDict),
               let colabStatusJSON = String(data: data, encoding: .utf8) {
                args.append("--colab-status-json=\(colabStatusJSON)")
                if skipColabTelem {
                    args.append("--skip-colab-telemetry")
                }
            }
            let out = await runMachineMonitorCommand(args, timeoutSec: 60)
            payload = decodeMonitorPayload(from: out)
        }

        guard let payload else {
            if manual {
                let msg = L("监控轮询未返回有效数据（请检查 machine_monitor.py）", "Monitor poll returned no valid payload")
                appendLocalLog(source: .system, level: .warning, message: msg)
                showResearchToast(msg)
            }
            return
        }

        if !payload.ok, let err = payload.error, !err.isEmpty, manual {
            appendLocalLog(source: .system, level: .warning, message: L("监控轮询提示：\(err)", "Monitor poll warning: \(err)"))
        }

        applyMonitorPayload(
            payload,
            allowConfigAndAlertOverwrite: monitorActionSeq == startSeq,
            dispatchNewAlertsAndActions: true
        )
    }

    private func buildConnectedColabStatusDict() -> [String: Any]? {
        guard isConnected else { return nil }
        let vramUsedMB = max(0.0, vramUsedGB * 1024.0)
        let vramTotalMB = max(0.0, vramTotalGB * 1024.0)
        let isBusy = isGenerating || isLoadingModel || isDownloadingWeights
        let estimatedUtil: Double = isBusy ? 85.0 : 0.0
        let gpuEntry: [String: Any] = [
            "index": 0,
            "name": gpuName,
            "util_pct": estimatedUtil,
            "vram_used_mb": vramUsedMB,
            "vram_total_mb": vramTotalMB,
        ]

        return [
            "ok": true,
            "connected": true,
            "logged_in": cliLoggedIn,
            "email": accountEmail,
            "gpu_name": gpuName,
            "util_pct": estimatedUtil,
            "vram_used_gb": vramUsedGB,
            "vram_total_gb": vramTotalGB,
            "vram_used_mb": vramUsedMB,
            "vram_total_mb": vramTotalMB,
            "ram_used_gb": ramUsedGB,
            "ram_total_gb": ramTotalGB,
            "disk_free_gb": diskFreeGB,
            "disk_total_gb": diskTotalGB,
            "paid_balance": officialCUBalance ?? displayRemainingCU,
            "burn_rate_hourly": displayBurnRate,
            "active_assignments": max(activeVMCount, 1),
            "is_generating": isGenerating,
            "gpus": [gpuEntry],
        ]
    }

    private func applyMonitorPayload(
        _ payload: MonitorPayload,
        allowConfigAndAlertOverwrite: Bool,
        dispatchNewAlertsAndActions: Bool
    ) {
        let prevEnabled = monitorConfig.enabled
        let prevInterval = monitorConfig.poll_interval_sec

        if allowConfigAndAlertOverwrite {
            setIfChanged(&monitorConfig, payload.config)
            setIfChanged(&monitorAlerts, payload.alerts)
            setIfChanged(&monitorUnreadCount, payload.unread_count)
        } else if !payload.new_alerts.isEmpty {
            let existingIDs = Set(monitorAlerts.map(\.id))
            let fresh = payload.new_alerts.filter { !existingIDs.contains($0.id) }
            if !fresh.isEmpty {
                monitorAlerts.insert(contentsOf: fresh, at: 0)
                setIfChanged(&monitorUnreadCount, monitorAlerts.filter { !$0.acknowledged }.count)
            }
        }

        if let colabSnap = payload.colab_snapshot {
            setIfChanged(&monitorColabSnapshot, colabSnap)
            if allowConfigAndAlertOverwrite && colabSnap.ok && colabSnap.logged_in {
                setIfChanged(&cliLoggedIn, true)
                if accountEmail.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                   let snapEmail = colabSnap.email?.trimmingCharacters(in: .whitespacesAndNewlines),
                   !snapEmail.isEmpty {
                    setIfChanged(&accountEmail, snapEmail)
                }
                if let bal = colabSnap.paid_balance {
                    setIfChanged(&officialCUBalance, bal)
                }
                if let rate = colabSnap.burn_rate_hourly {
                    setIfChanged(&officialBurnRate, rate)
                }
                if let vms = colabSnap.active_assignments {
                    setIfChanged(&activeVMCount, vms)
                }
            }
        }

        let activeSSHAliases = Set(monitorConfig.ssh_hosts.filter(\.enabled).map(\.alias))
        if allowConfigAndAlertOverwrite {
            if !payload.ssh_snapshots.isEmpty || activeSSHAliases.isEmpty {
                setIfChanged(&monitorSSHSnapshots, payload.ssh_snapshots)
            }
        } else {
            let filtered = payload.ssh_snapshots.filter { activeSSHAliases.contains($0.alias) }
            if !filtered.isEmpty || activeSSHAliases.isEmpty {
                setIfChanged(&monitorSSHSnapshots, filtered)
            }
        }

        if let polledAt = payload.last_poll_at, !polledAt.isEmpty {
            setIfChanged(&monitorLastPollAt, polledAt)
        }

        if allowConfigAndAlertOverwrite && (prevEnabled != monitorConfig.enabled || prevInterval != monitorConfig.poll_interval_sec) {
            rescheduleMachineMonitorTimer()
        }

        if dispatchNewAlertsAndActions {
            dispatchMonitorAlertsAndActions(from: payload)
        }
    }

    private func dispatchMonitorAlertsAndActions(from payload: MonitorPayload) {
        for alert in payload.new_alerts {
            if monitorConfig.notifications.macos_enabled {
                ResearchWebViewController.postMacOSNotification(title: alert.title, body: alert.body)
            }
            if monitorConfig.notifications.in_app_toast_enabled {
                showResearchToast("\(alert.title): \(alert.body)")
            }
            let source: LogSource
            switch alert.backend.lowercased() {
            case "colab": source = .colab
            case "ssh": source = .ssh
            default: source = .system
            }
            let level: LogLevel
            switch alert.level.lowercased() {
            case "critical", "error": level = .error
            case "warning", "warn": level = .warning
            case "success", "ok", "resolved": level = .success
            default: level = .info
            }
            let targetTag = alert.target.isEmpty ? alert.backend : alert.target
            appendLocalLog(
                source: source,
                level: level,
                message: "[\(L("监控", "Monitor")) · \(targetTag)] \(alert.title) — \(alert.body)"
            )
        }

        if let wakeAction = payload.actions.first(where: { $0.action == "colab_auto_wake" }),
           let rawGPU = wakeAction.gpu?.trimmingCharacters(in: .whitespacesAndNewlines),
           !rawGPU.isEmpty,
           cliLoggedIn,
           monitorConfig.colab.auto_wake_on_available,
           !isWakingColab,
           !isQueuingColab,
           !isConnected {
            let gpu = rawGPU.uppercased()
            var updated = monitorConfig
            updated.colab.auto_wake_on_available = false
            monitorConfig = updated
            appendLocalLog(
                source: .colab,
                level: .success,
                message: L(
                    "订阅的 Colab 机型 \(gpu) 检测到可用卡，自动触发一次性唤醒（不降级）并关闭自动唤醒开关防止循环",
                    "Subscribed Colab GPU \(gpu) is available — triggering one-shot strict auto-wake (no fallback) and disabling auto-wake to prevent loops"
                )
            )
            Task { @MainActor [weak self] in
                guard let self else { return }
                await self.saveMonitorConfig(updated)
                guard self.cliLoggedIn,
                      !self.isWakingColab,
                      !self.isQueuingColab,
                      !self.isConnected,
                      !self.monitorConfig.colab.auto_wake_on_available else {
                    return
                }
                self.wakeGPUChoice = gpu
                await self.wakeColabHeadless(allowFallback: false)
            }
        }
    }

    // MARK: - 配置与订阅管理

    func saveMonitorConfig(_ cfg: MonitorConfig) async {
        let prevConfig = monitorConfig
        let prevEnabled = prevConfig.enabled
        let prevInterval = prevConfig.poll_interval_sec
        guard let data = try? JSONEncoder().encode(cfg) else {
            let msg = L("监控配置编码失败", "Failed to encode monitor config")
            appendLocalLog(source: .system, level: .error, message: "[Monitor] \(msg)")
            showResearchToast(msg)
            return
        }

        monitorConfig = cfg
        monitorActionSeq += 1
        let seq = monitorActionSeq

        if prevEnabled != cfg.enabled || prevInterval != cfg.poll_interval_sec {
            rescheduleMachineMonitorTimer()
        }

        let payload: MonitorPayload? = await enqueueMonitorMutation {
            if let httpPayload = await self.monitorServerHTTP(
                path: "/api/monitor/config",
                method: "POST",
                bodyData: data,
                timeoutSec: 15
            ) {
                return httpPayload
            }
            let out = await self.runMachineMonitorCommand(
                ["save_config", "--json", "-"],
                timeoutSec: 20,
                stdinData: data
            )
            return self.decodeMonitorPayload(from: out)
        }
        guard let payload, payload.ok else {
            if seq == monitorActionSeq {
                monitorConfig = prevConfig
                if prevEnabled != cfg.enabled || prevInterval != cfg.poll_interval_sec {
                    rescheduleMachineMonitorTimer()
                }
            }
            let errDetail = (payload?.error?.isEmpty == false)
                ? payload!.error!
                : L("保存监控配置失败", "Failed to save monitor config")
            appendLocalLog(source: .system, level: .error, message: "[Monitor] \(errDetail)")
            showResearchToast(errDetail)
            return
        }
        if seq == monitorActionSeq {
            applyMonitorPayload(payload, allowConfigAndAlertOverwrite: true, dispatchNewAlertsAndActions: false)
        }
    }

    func isColabGPUSubscribed(_ gpu: String) -> Bool {
        let target = gpu.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        return monitorConfig.colab.subscribed_gpus.contains { $0.uppercased() == target }
    }

    func toggleColabGPUSubscription(_ gpu: String) async {
        let clean = gpu.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !clean.isEmpty else { return }
        let prevGPUs = monitorConfig.colab.subscribed_gpus
        let nextSubscribed = !isColabGPUSubscribed(clean)

        if nextSubscribed {
            if !monitorConfig.colab.subscribed_gpus.contains(where: { $0.uppercased() == clean }) {
                monitorConfig.colab.subscribed_gpus.append(clean)
            }
        } else {
            monitorConfig.colab.subscribed_gpus.removeAll { $0.uppercased() == clean }
        }

        monitorActionSeq += 1
        let seq = monitorActionSeq
        let out = await enqueueMonitorMutation {
            await self.runMachineMonitorCommand([
                "set_colab_gpu",
                "--gpu=\(clean)",
                "--subscribed=\(nextSubscribed ? "true" : "false")",
            ], timeoutSec: 20)
        }
        let payload = decodeMonitorPayload(from: out)
        guard let payload, payload.ok else {
            if seq == monitorActionSeq {
                monitorConfig.colab.subscribed_gpus = prevGPUs
            }
            let errDetail = (payload?.error?.isEmpty == false)
                ? payload!.error!
                : L("更新 Colab \(clean) 订阅失败", "Failed to update Colab \(clean) subscription")
            appendLocalLog(source: .colab, level: .error, message: "[Monitor] \(errDetail)")
            showResearchToast(errDetail)
            return
        }
        if seq == monitorActionSeq {
            applyMonitorPayload(payload, allowConfigAndAlertOverwrite: true, dispatchNewAlertsAndActions: false)
        }
        showResearchToast(
            nextSubscribed
                ? L("已订阅 Colab \(clean) 有卡通知", "Subscribed to Colab \(clean) availability alerts")
                : L("已取消订阅 Colab \(clean)", "Unsubscribed from Colab \(clean)")
        )
    }

    func isSSHHostSubscribed(_ alias: String) -> Bool {
        let clean = alias.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return false }
        return monitorConfig.ssh_hosts.contains { $0.alias == clean && $0.enabled }
    }

    func toggleSSHHostSubscription(alias: String) async {
        let clean = alias.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return }
        let prevHosts = monitorConfig.ssh_hosts
        let prevSnapshots = monitorSSHSnapshots
        let nextSubscribed = !isSSHHostSubscribed(clean)

        if let idx = monitorConfig.ssh_hosts.firstIndex(where: { $0.alias == clean }) {
            if nextSubscribed {
                monitorConfig.ssh_hosts[idx].enabled = true
            } else {
                monitorConfig.ssh_hosts.remove(at: idx)
            }
        } else if nextSubscribed {
            monitorConfig.ssh_hosts.append(SSHHostSubscription(alias: clean, enabled: true, auto_connect: false))
        }
        if !nextSubscribed {
            monitorSSHSnapshots.removeAll { $0.alias == clean }
        }

        monitorActionSeq += 1
        let seq = monitorActionSeq
        let out = await enqueueMonitorMutation {
            await self.runMachineMonitorCommand([
                "set_ssh_host",
                "--alias=\(clean)",
                "--subscribed=\(nextSubscribed ? "true" : "false")",
            ], timeoutSec: 20)
        }
        let payload = decodeMonitorPayload(from: out)
        guard let payload, payload.ok else {
            if seq == monitorActionSeq {
                monitorConfig.ssh_hosts = prevHosts
                monitorSSHSnapshots = prevSnapshots
            }
            let errDetail = (payload?.error?.isEmpty == false)
                ? payload!.error!
                : L("更新 SSH 主机 \(clean) 订阅失败", "Failed to update SSH host \(clean) subscription")
            appendLocalLog(source: .ssh, level: .error, message: "[Monitor] \(errDetail)")
            showResearchToast(errDetail)
            return
        }
        if seq == monitorActionSeq {
            applyMonitorPayload(payload, allowConfigAndAlertOverwrite: true, dispatchNewAlertsAndActions: false)
        }
        showResearchToast(
            nextSubscribed
                ? L("已订阅 SSH 主机 \(clean) 自动监控", "Subscribed to SSH host \(clean) monitoring")
                : L("已取消订阅 SSH 主机 \(clean)", "Unsubscribed from SSH host \(clean)")
        )
        if nextSubscribed && monitorConfig.enabled {
            Task { await pollMachineMonitor(manual: false) }
        }
    }

    // MARK: - 进程盯住（Process Watch）

    func isWatchingProcess(backend: String, target: String, pid: Int) -> Bool {
        monitorConfig.watched_processes.contains {
            $0.backend == backend && $0.target == target && $0.pid == pid
        }
    }

    func toggleWatchGPUProcess(
        backend: String,
        target: String,
        gpuIndex: Int,
        proc: SSHGPUProcessInfo
    ) async {
        if let existing = monitorConfig.watched_processes.first(where: {
            $0.backend == backend && $0.target == target && $0.pid == proc.pid
        }) {
            await unwatchProcess(id: existing.id)
            return
        }

        let prevWatched = monitorConfig.watched_processes
        let userStr = (proc.user?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false)
            ? proc.user!
            : "unknown"
        let cmdStr = proc.cmd ?? ""
        let tempItem = WatchedProcessItem(
            id: "\(backend):\(target):\(proc.pid)",
            backend: backend,
            target: target,
            pid: proc.pid,
            gpu_index: gpuIndex,
            user: userStr,
            cmd: cmdStr,
            added_at: "",
            last_seen_at: "",
            alive: true
        )
        monitorConfig.watched_processes.append(tempItem)
        monitorActionSeq += 1
        let seq = monitorActionSeq

        let out = await enqueueMonitorMutation {
            await self.runMachineMonitorCommand([
                "watch_process",
                "--backend=\(backend)",
                "--target=\(target)",
                "--pid=\(proc.pid)",
                "--gpu-index=\(gpuIndex)",
                "--user=\(userStr)",
                "--cmd=\(cmdStr)",
            ], timeoutSec: 20)
        }
        let payload = decodeMonitorPayload(from: out)
        guard let payload, payload.ok else {
            if seq == monitorActionSeq {
                monitorConfig.watched_processes = prevWatched
            }
            let errDetail = (payload?.error?.isEmpty == false)
                ? payload!.error!
                : L("盯住进程 PID \(proc.pid) 失败", "Failed to watch PID \(proc.pid)")
            appendLocalLog(source: backend == "colab" ? .colab : .ssh, level: .error, message: "[Monitor] \(errDetail)")
            showResearchToast(errDetail)
            return
        }
        if seq == monitorActionSeq {
            applyMonitorPayload(payload, allowConfigAndAlertOverwrite: true, dispatchNewAlertsAndActions: false)
        }
        showResearchToast(
            L("已盯住 PID \(proc.pid)（结束或崩溃时通知）", "Watching PID \(proc.pid) (will notify on exit)")
        )
    }

    func unwatchProcess(id: String) async {
        let prevWatched = monitorConfig.watched_processes
        monitorConfig.watched_processes.removeAll { $0.id == id }
        monitorActionSeq += 1
        let seq = monitorActionSeq

        let out = await enqueueMonitorMutation {
            await self.runMachineMonitorCommand(["unwatch_process", "--id=\(id)"], timeoutSec: 20)
        }
        let payload = decodeMonitorPayload(from: out)
        guard let payload, payload.ok else {
            if seq == monitorActionSeq {
                monitorConfig.watched_processes = prevWatched
            }
            let errDetail = (payload?.error?.isEmpty == false)
                ? payload!.error!
                : L("取消盯住进程失败", "Failed to stop watching process")
            appendLocalLog(source: .system, level: .error, message: "[Monitor] \(errDetail)")
            showResearchToast(errDetail)
            return
        }
        if seq == monitorActionSeq {
            applyMonitorPayload(payload, allowConfigAndAlertOverwrite: true, dispatchNewAlertsAndActions: false)
        }
    }

    // MARK: - 告警管理、主动释放标记与 Webhook 测试

    func acknowledgeMonitorAlerts(id: String? = nil) async {
        let prevAlerts = monitorAlerts
        let prevUnread = monitorUnreadCount
        if let id {
            for idx in monitorAlerts.indices where monitorAlerts[idx].id == id {
                monitorAlerts[idx].acknowledged = true
            }
        } else {
            for idx in monitorAlerts.indices {
                monitorAlerts[idx].acknowledged = true
            }
        }
        monitorUnreadCount = monitorAlerts.filter { !$0.acknowledged }.count

        monitorActionSeq += 1
        let seq = monitorActionSeq
        let args = id.map { ["ack_alerts", "--id=\($0)"] } ?? ["ack_alerts"]
        let out = await enqueueMonitorMutation {
            await self.runMachineMonitorCommand(args, timeoutSec: 15)
        }
        let payload = decodeMonitorPayload(from: out)
        guard let payload, payload.ok else {
            if seq == monitorActionSeq {
                monitorAlerts = prevAlerts
                monitorUnreadCount = prevUnread
            }
            let errDetail = (payload?.error?.isEmpty == false)
                ? payload!.error!
                : L("标记告警已读失败", "Failed to acknowledge alerts")
            appendLocalLog(source: .system, level: .error, message: "[Monitor] \(errDetail)")
            showResearchToast(errDetail)
            return
        }
        if seq == monitorActionSeq {
            applyMonitorPayload(payload, allowConfigAndAlertOverwrite: true, dispatchNewAlertsAndActions: false)
        }
    }

    func clearMonitorAlerts() async {
        let prevAlerts = monitorAlerts
        let prevUnread = monitorUnreadCount
        monitorAlerts = []
        monitorUnreadCount = 0
        monitorActionSeq += 1
        let seq = monitorActionSeq

        let out = await enqueueMonitorMutation {
            await self.runMachineMonitorCommand(["clear_alerts"], timeoutSec: 15)
        }
        let payload = decodeMonitorPayload(from: out)
        guard let payload, payload.ok else {
            if seq == monitorActionSeq {
                monitorAlerts = prevAlerts
                monitorUnreadCount = prevUnread
            }
            let errDetail = (payload?.error?.isEmpty == false)
                ? payload!.error!
                : L("清空监控告警失败", "Failed to clear monitor alerts")
            appendLocalLog(source: .system, level: .error, message: "[Monitor] \(errDetail)")
            showResearchToast(errDetail)
            return
        }
        if seq == monitorActionSeq {
            applyMonitorPayload(payload, allowConfigAndAlertOverwrite: true, dispatchNewAlertsAndActions: false)
        }
    }

    func markExpectedColabRelease() async {
        _ = await enqueueMonitorMutation {
            await self.runMachineMonitorCommand(["mark_colab_release"], timeoutSec: 10)
        }
    }

    func emitMonitorEventAlert(
        kind: String,
        level: String,
        backend: String,
        target: String,
        title: String,
        body: String
    ) async {
        monitorActionSeq += 1
        let seq = monitorActionSeq
        let args = [
            "emit_alert",
            "--kind=\(kind)",
            "--level=\(level)",
            "--backend=\(backend)",
            "--target=\(target)",
            "--title=\(title)",
            "--body=\(body)",
        ]
        let out = await enqueueMonitorMutation {
            await self.runMachineMonitorCommand(args, timeoutSec: 20)
        }
        guard let payload = decodeMonitorPayload(from: out), payload.ok else { return }
        if seq == monitorActionSeq {
            applyMonitorPayload(payload, allowConfigAndAlertOverwrite: true, dispatchNewAlertsAndActions: false)
        } else if !payload.new_alerts.isEmpty {
            let existingIDs = Set(monitorAlerts.map(\.id))
            let fresh = payload.new_alerts.filter { !existingIDs.contains($0.id) }
            if !fresh.isEmpty {
                monitorAlerts.insert(contentsOf: fresh, at: 0)
                setIfChanged(&monitorUnreadCount, monitorAlerts.filter { !$0.acknowledged }.count)
            }
        }
    }

    func testMonitorWebhook(url: String, channel: String) async {
        let trimmed = url.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            monitorWebhookTestStatus = L("请先填写 Webhook URL", "Please enter a Webhook URL first")
            return
        }
        guard !isTestingMonitorWebhook else { return }
        isTestingMonitorWebhook = true
        monitorWebhookTestStatus = L("正在发送测试通知...", "Sending test notification...")
        defer { isTestingMonitorWebhook = false }

        let out = await runMachineMonitorCommand(
            [
                "test_webhook",
                "--channel=\(channel)",
            ],
            timeoutSec: 25,
            extraEnv: ["EPOCHDESK_WEBHOOK_URL": trimmed]
        )

        guard let data = out.data(using: .utf8),
              let result = try? JSONDecoder().decode(MonitorWebhookTestResult.self, from: data) else {
            let msg = L("测试失败：未收到监控脚本有效响应", "Test failed: no valid response from monitor script")
            monitorWebhookTestStatus = msg
            appendLocalLog(source: .system, level: .warning, message: "[Webhook] \(msg)")
            return
        }

        if result.ok {
            let detail = result.message?.isEmpty == false
                ? result.message!
                : L("测试通知发送成功", "Test notification sent")
            monitorWebhookTestStatus = "✓ \(detail)"
            appendLocalLog(source: .system, level: .success, message: "[Webhook] \(detail)")
        } else {
            let detail = result.error?.isEmpty == false
                ? result.error!
                : L("发送失败", "Delivery failed")
            monitorWebhookTestStatus = "✗ \(detail)"
            appendLocalLog(source: .system, level: .error, message: "[Webhook] \(detail)")
        }
    }
}
