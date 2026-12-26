import SwiftUI
import AppKit
import AVKit
import UniformTypeIdentifiers
import ObjectiveC.runtime
import Darwin

// MARK: - StudioViewModel 扩展：Google OAuth 桥接、自定义 HF 模型热榜与详情、ComfyUI 与网关同步

final class ProcessAbortFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var aborted = false

    func markAborted() {
        lock.lock()
        aborted = true
        lock.unlock()
    }

    var isAborted: Bool {
        lock.lock()
        defer { lock.unlock() }
        return aborted
    }
}

final class KeepalivePipeLineBuffer: @unchecked Sendable {
    private let lock = NSLock()
    private var pending = Data()

    func appendAndExtractLines(_ chunk: Data) -> [String] {
        lock.lock()
        defer { lock.unlock() }
        guard !chunk.isEmpty else { return [] }
        pending.append(chunk)
        var lines: [String] = []
        var cursor = pending.startIndex
        let end = pending.endIndex
        while cursor < end, let nlIdx = pending[cursor..<end].firstIndex(of: 0x0A) {
            if nlIdx > cursor,
               let lineStr = String(data: pending[cursor..<nlIdx], encoding: .utf8)?
                .trimmingCharacters(in: .whitespacesAndNewlines),
               !lineStr.isEmpty {
                lines.append(lineStr)
            }
            cursor = pending.index(after: nlIdx)
        }
        if cursor > pending.startIndex {
            if cursor >= end {
                pending.removeAll(keepingCapacity: true)
            } else {
                pending = Data(pending[cursor..<end])
            }
        }
        return lines
    }

    func flushRemainingLine() -> String? {
        lock.lock()
        defer { lock.unlock() }
        guard !pending.isEmpty else { return nil }
        let rem = pending
        pending.removeAll()
        if let lineStr = String(data: rem, encoding: .utf8)?
            .trimmingCharacters(in: .whitespacesAndNewlines),
           !lineStr.isEmpty {
            return lineStr
        }
        return nil
    }

    func appendAndExtractPayloads(_ chunk: Data) -> [String] {
        appendAndExtractLines(chunk).compactMap { lineStr in
            guard lineStr.hasPrefix("KEEPALIVE_JSON:") else { return nil }
            return String(lineStr.dropFirst("KEEPALIVE_JSON:".count))
        }
    }
}

extension StudioViewModel {
    // MARK: - 本地 colab_bridge.py 交互与零配置环境自举
    func ensureBridgePythonBin(installIfMissing: Bool) async -> String? {
        if let cached = cachedBridgePythonBin, FileManager.default.isExecutableFile(atPath: cached) {
            return cached
        }
        let existing = await Task.detached(priority: .userInitiated) {
            LocalRuntimePaths.findReadyBridgePython()
        }.value
        if let existing {
            cachedBridgePythonBin = existing
            return existing
        }
        guard installIfMissing else { return nil }

        guard let sysPy = LocalRuntimePaths.findSystemPython3() else {
            statusMessage = L(
                "未检测到 macOS Python 3 环境，请先安装 Xcode Command Line Tools (xcode-select --install)。",
                "macOS Python 3 not found. Please install Xcode Command Line Tools (xcode-select --install)."
            )
            return nil
        }

        let venvDir = LocalRuntimePaths.managedVenvDir
        let venvPy = venvDir.appendingPathComponent("bin/python").path
        let reqFile = LocalRuntimePaths.resolveBundledOrRepoFile("requirements.txt")
        let hasReqFile = FileManager.default.fileExists(atPath: reqFile)

        statusMessage = L(
            "首次使用正在自动初始化本地 Colab 连接依赖环境 (约 15~30 秒)...",
            "Initializing local Colab bridge Python dependencies for first-time setup (~15–30s)..."
        )
        liveConsoleLines.append(L(
            "[本地初始化] 正在于 ~/Library/Application Support/EpochDesk/venv 安装 google-colab-cli 依赖...",
            "[Local Init] Installing google-colab-cli dependencies in ~/Library/Application Support/EpochDesk/venv..."
        ))

        let ok = await Task.detached(priority: .userInitiated) { () -> Bool in
            let mkProc = Process()
            mkProc.executableURL = URL(fileURLWithPath: sysPy)
            mkProc.arguments = ["-m", "venv", venvDir.path]
            mkProc.standardOutput = Pipe()
            mkProc.standardError = Pipe()
            do {
                try mkProc.run()
                mkProc.waitUntilExit()
                guard mkProc.terminationStatus == 0 else { return false }
            } catch {
                return false
            }

            let pipProc = Process()
            pipProc.executableURL = URL(fileURLWithPath: venvPy)
            if hasReqFile {
                pipProc.arguments = ["-m", "pip", "install", "-q", "--upgrade", "pip", "-r", reqFile]
            } else {
                pipProc.arguments = [
                    "-m", "pip", "install", "-q", "--upgrade", "pip",
                    "google-colab-cli>=0.7.5",
                    "google-auth>=2.28.0",
                    "google-auth-oauthlib>=1.2.0",
                    "requests>=2.31.0",
                    "websocket-client>=1.7.0"
                ]
            }
            pipProc.standardOutput = Pipe()
            pipProc.standardError = Pipe()
            do {
                try pipProc.run()
                pipProc.waitUntilExit()
                return pipProc.terminationStatus == 0
            } catch {
                return false
            }
        }.value

        if ok, FileManager.default.isExecutableFile(atPath: venvPy) {
            cachedBridgePythonBin = venvPy
            liveConsoleLines.append(L(
                "[本地初始化] Colab 本地连接组件已就绪。",
                "[Local Init] Local Colab bridge environment is ready."
            ))
            return venvPy
        } else {
            statusMessage = L(
                "自动安装本地连接依赖失败，请检查网络或执行 pip install -r requirements.txt。",
                "Failed to install local bridge dependencies. Check your network or run pip install -r requirements.txt."
            )
            return nil
        }
    }

    nonisolated static func extractJSONPayload(from rawOutput: String) -> String {
        let trimmed = rawOutput.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return "" }
        let lines = trimmed.components(separatedBy: .newlines)
        for line in lines.reversed() {
            let candidate = line.trimmingCharacters(in: .whitespacesAndNewlines)
            if candidate.hasPrefix("{") && candidate.hasSuffix("}") {
                return candidate
            }
        }
        return trimmed
    }

    func runBridgeCommand(_ args: [String], installIfMissing: Bool = false) async -> String {
        guard let pyBin = await ensureBridgePythonBin(installIfMissing: installIfMissing) else {
            return ""
        }
        let script = self.bridgeScript
        return await withCheckedContinuation { continuation in
            DispatchQueue.global(qos: .userInitiated).async {
                let proc = Process()
                proc.executableURL = URL(fileURLWithPath: pyBin)
                proc.arguments = [script] + args
                let outPipe = Pipe()
                proc.standardOutput = outPipe
                proc.standardError = FileHandle.nullDevice
                do {
                    try proc.run()
                    let data = outPipe.fileHandleForReading.readDataToEndOfFile()
                    proc.waitUntilExit()
                    let out = String(data: data, encoding: .utf8) ?? ""
                    continuation.resume(returning: Self.extractJSONPayload(from: out))
                } catch {
                    continuation.resume(returning: "")
                }
            }
        }
    }

    func refreshOfficialColabAccountUsage() async {
        let out = await runBridgeCommand(["auth_status"], installIfMissing: false)
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(BridgeAuthStatusResponse.self, from: data) else {
            return
        }
        cliLoggedIn = decoded.logged_in ?? false
        if let em = decoded.email, !em.isEmpty {
            accountEmail = em
        } else if !cliLoggedIn {
            accountEmail = ""
        }
        if let bal = decoded.paid_balance {
            officialCUBalance = bal
            totalBudgetCU = bal
        }
        if let rate = decoded.burn_rate_hourly { officialBurnRate = rate }
        if let count = decoded.active_assignments {
            activeVMCount = count
            if count > 0, !isWakingColab, !isConnected, !didSyncInitialSessionGPU,
               let activeAccel = decoded.sessions?.first?.accelerator,
               let canonical = Self.canonicalWakeGPUChoice(from: activeAccel) {
                didSyncInitialSessionGPU = true
                setIfChanged(&wakeGPUChoice, canonical)
            }
            if count == 0 && !isConnected {
                didSyncInitialSessionGPU = false
                colabEnvSeq += 1
                isProbingColabEnv = false
                colabEnvInfo = nil
                didAttemptColabEnvProbe = false
                if !loadedModelsDetail.isEmpty || vramTotalGB > 0 {
                    resetStaleRemoteRuntimeState(reason: L(
                        "云端 Colab 实例当前未运行，已自动清理历史显存状态；点击左侧「唤醒实例并部署」即可启动。",
                        "No active cloud Colab runtime detected; cleared stale VRAM state. Click 'Wake & Deploy' on the left to launch."
                    ))
                }
            } else if count > 0 && cliLoggedIn && !isConnected && !didAttemptColabEnvProbe && colabEnvInfo == nil && shouldAutoProbeEnv {
                Task { await probeColabEnvironment(force: false) }
            }
        }
        if cliLoggedIn {
            await syncCurrentAccountToKeychain()
            await refreshMultiAccountDashboard(queryLiveBalances: false)
        }
    }

    func startGoogleOAuthLogin(switchingAccount: Bool = false) async {
        guard !isStartingOAuth else { return }
        isStartingOAuth = true
        oauthErrorMessage = ""
        defer { isStartingOAuth = false }
        let out = await runBridgeCommand(["auth_url"], installIfMissing: true)
        guard let data = out.data(using: .utf8),
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let authURLStr = json["auth_url"] as? String,
              let url = URL(string: authURLStr) else {
            if !statusMessage.contains("初始化") && !statusMessage.contains("Initializ") && !statusMessage.contains("Python") {
                let err = L("获取 Google 授权链接失败", "Failed to obtain Google OAuth authorization URL")
                statusMessage = err
                oauthErrorMessage = err
            }
            return
        }
        oauthCodeText = ""
        showOAuthCodeInput = true
        NSWorkspace.shared.open(url)
        statusMessage = switchingAccount
            ? L("已在浏览器打开 Google 账号选择页，请选择新账号授权并粘贴授权码（点取消可保留原账号）。", "Opened Google account chooser in browser. Authorize a new account and paste the code (Cancel keeps current account).")
            : L("已在浏览器打开 Google 授权页，请允许访问后粘贴授权码。", "Opened Google authorization page in browser. Grant access and paste the auth code.")
    }

    func logoutGoogleAccount() async {
        cancelColabWake(silent: true)
        cancelColabGPUQueue(silent: true)
        stopKeepaliveDaemon()
        _ = await runBridgeCommand(["auth_logout"], installIfMissing: false)
        cliLoggedIn = false
        accountEmail = ""
        showOAuthCodeInput = false
        oauthCodeText = ""
        oauthErrorMessage = ""
        officialCUBalance = nil
        officialBurnRate = nil
        activeVMCount = 0
        didSyncInitialSessionGPU = false
        colabServerURL = ""
        monitorActionSeq += 1
        monitorColabSnapshot = nil
        resetStaleRemoteRuntimeState(reason: L(
            "已退出当前 Google 账号绑定；可点击左侧「绑定」登录其他账号。",
            "Signed out of Google account. Click 'Bind' on the left to sign in with another account."
        ))
    }

    func submitGoogleOAuthCode() async {
        guard !isSubmittingOAuthCode else { return }
        let code = oauthCodeText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !code.isEmpty else { return }
        isSubmittingOAuthCode = true
        oauthErrorMessage = ""
        defer { isSubmittingOAuthCode = false }
        let prevEmail = accountEmail
        let wasLoggedIn = cliLoggedIn
        statusMessage = L("正在验证授权码并同步账户余额...", "Verifying authorization code & syncing CU balance...")
        let out = await runBridgeCommand(["auth_code", "--", code], installIfMissing: true)
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(BridgeAuthStatusResponse.self, from: data) else {
            let err = L("授权验证失败，请重试。", "Authorization verification failed. Please try again.")
            statusMessage = err
            oauthErrorMessage = err
            return
        }
        if decoded.logged_in == true {
            let newEmail = decoded.email ?? ""
            if wasLoggedIn && (prevEmail != newEmail || !colabServerURL.isEmpty) {
                colabServerURL = ""
                resetStaleRemoteRuntimeState(reason: "")
            }
            cliLoggedIn = true
            accountEmail = newEmail
            showOAuthCodeInput = false
            oauthCodeText = ""
            oauthErrorMessage = ""
            officialCUBalance = decoded.paid_balance
            officialBurnRate = decoded.burn_rate_hourly
            activeVMCount = decoded.active_assignments ?? 0
            if let activeAccel = decoded.sessions?.first?.accelerator,
               let canonical = Self.canonicalWakeGPUChoice(from: activeAccel) {
                didSyncInitialSessionGPU = true
                setIfChanged(&wakeGPUChoice, canonical)
            }
            if let bal = decoded.paid_balance {
                totalBudgetCU = bal
            }
            let emailTag = newEmail.isEmpty ? "" : " (\(displayAccountLabel))"
            statusMessage = L(
                "Google 账号绑定成功\(emailTag)！可用额度: \(String(format: "%.2f", decoded.paid_balance ?? 0)) CU",
                "Google account bound\(emailTag)! Available balance: \(String(format: "%.2f", decoded.paid_balance ?? 0)) CU"
            )
            await syncCurrentAccountToKeychain()
            await refreshMultiAccountDashboard(queryLiveBalances: false)
        } else {
            let err = L(
                "授权失败: \(decoded.error ?? "请重新点击「绑定」获取新的授权码")",
                "Authorization failed: \(decoded.error ?? "please click Bind again to get a new code")"
            )
            statusMessage = err
            oauthErrorMessage = err
        }
    }

    func stopActiveWakeProcess() {
        activeWakeAbortFlag?.markAborted()
        guard let proc = activeWakeProcess else { return }
        activeWakeProcess = nil
        if proc.isRunning {
            let pid = proc.processIdentifier
            proc.terminate()
            DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + 1.5) {
                if proc.isRunning && pid > 0 {
                    kill(pid, SIGKILL)
                }
            }
        }
    }

    func cancelColabWake(silent: Bool = false) {
        let wasActive = isWakingColab || activeWakeProcess != nil || activeWakeRunID != nil
        wakeCancelledByUser = true
        wakeCancelWasSilent = silent
        activeWakeRunID = nil
        activeWakeAbortFlag?.markAborted()
        activeWakeAbortFlag = nil
        stopActiveWakeProcess()
        isWakingColab = false
        if !silent && wasActive {
            let msg = L("已取消 Colab 唤醒部署。", "Cancelled Colab wake & deployment.")
            statusMessage = msg
            appendLocalLog(source: .colab, level: .warning, message: msg)
        }
    }

    func handleWakeOutputLine(_ line: String, gpu: String, password: String) {
        if line.hasPrefix("WAKE_GPU:") {
            let actualGpu = String(line.dropFirst("WAKE_GPU:".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            if !actualGpu.isEmpty {
                self.activeWakeActualGPU = actualGpu
                if let canonical = Self.canonicalWakeGPUChoice(from: actualGpu) {
                    self.setIfChanged(&self.wakeGPUChoice, canonical)
                }
                let requestedCanonical = Self.canonicalWakeGPUChoice(from: gpu) ?? gpu.uppercased()
                let actualCanonical = Self.canonicalWakeGPUChoice(from: actualGpu) ?? actualGpu.uppercased()
                if actualCanonical != requestedCanonical {
                    let msg = L(
                        "已回退并分配云端机型: \(actualGpu)（原请求 \(gpu)）",
                        "Fell back and provisioned cloud GPU: \(actualGpu) (requested \(gpu))"
                    )
                    self.liveConsoleLines.append(msg)
                    self.statusMessage = msg
                } else {
                    self.liveConsoleLines.append(L(
                        "已分配云端机型: \(actualGpu)",
                        "Provisioned cloud GPU: \(actualGpu)"
                    ))
                }
            }
        } else if line.hasPrefix("WAKE_URL:") {
            let url = String(line.dropFirst("WAKE_URL:".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            self.colabServerURL = url
            self.adminPassword = password
            self.wakeObtainedURLThisRun = true
            self.lastRecordedSessionCU = 0.0
            self.sessionCapTriggered = false
            self.balanceFloorTriggered = false
            self.remoteCostGuardSynced = false
            self.syncActiveBackendToLocalGateway()
            self.liveConsoleLines.append(L(
                "成功获取云端隧道地址: \(self.maskedURLDisplay(url))",
                "Obtained public tunnel URL: \(self.maskedURLDisplay(url))"
            ))
            let readyGpu = self.activeWakeActualGPU.isEmpty ? gpu : self.activeWakeActualGPU
            self.statusMessage = L(
                "云端 \(readyGpu) 实例已唤醒就绪，正在同步模型状态...",
                "Cloud \(readyGpu) instance is ready. Syncing model status..."
            )
        } else if line.hasPrefix("WAKE_ERROR:") {
            let errBody = String(line.dropFirst("WAKE_ERROR:".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            let displayErr = errBody.isEmpty ? line : errBody
            self.liveConsoleLines.append(displayErr)
            self.statusMessage = L("唤醒失败: \(displayErr)", "Wake failed: \(displayErr)")
        } else if line.hasPrefix("WAKE_LOG:") {
            let clean = String(line.dropFirst("WAKE_LOG:".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            if !clean.isEmpty {
                self.liveConsoleLines.append(clean)
                self.statusMessage = clean
            }
        } else if !line.hasPrefix("[colab]") && !line.contains("Assignment request failed") && !line.contains("urllib3") {
            self.liveConsoleLines.append(line)
        }
    }

    func wakeColabHeadless(allowFallback: Bool = true) async {
        guard cliLoggedIn else {
            statusMessage = L("请先绑定 Google 账号后再使用免网页一键唤醒。", "Please bind your Google account before using headless 1-click wake.")
            return
        }
        if isQueuingColab || activeQueueProcess != nil || activeQueueRunID != nil {
            cancelColabGPUQueue(silent: true)
        }
        stopActiveWakeProcess()
        stopKeepaliveDaemon()
        let runID = UUID()
        let abortFlag = ProcessAbortFlag()
        activeWakeRunID = runID
        activeWakeAbortFlag = abortFlag
        wakeCancelledByUser = false
        wakeCancelWasSilent = false
        wakeTimedOutThisRun = false
        wakeObtainedURLThisRun = false
        activeWakeActualGPU = ""
        isWakingColab = true
        statusMessage = L(
            "正在通过 Google Colab API 后台分配 \(wakeGPUChoice) 实例并部署多模型引擎...",
            "Provisioning \(wakeGPUChoice) runtime via Google Colab API & deploying multi-model engine..."
        )
        appendLocalLog(
            source: .colab,
            level: .info,
            message: L(
                "正在启动 Colab 免网页一键唤醒流程 (\(wakeGPUChoice) GPU)...",
                "Starting Colab headless 1-click wake (\(wakeGPUChoice) GPU)..."
            )
        )

        let cleanupWakeRun: () -> Void = {
            if self.activeWakeRunID == runID {
                self.activeWakeRunID = nil
                if self.activeWakeAbortFlag === abortFlag {
                    self.activeWakeAbortFlag = nil
                }
                self.isWakingColab = false
            }
        }

        guard let pyBin = await ensureBridgePythonBin(installIfMissing: true) else {
            cleanupWakeRun()
            return
        }
        guard activeWakeRunID == runID, !wakeCancelledByUser, !wakeTimedOutThisRun, cliLoggedIn else {
            cleanupWakeRun()
            return
        }

        let script = self.bridgeScript
        let gpu = self.wakeGPUChoice
        let fallbackList = (allowFallback && self.gpuFallbackEnabled) ? self.gpuFallbackChain : ""
        let retryRounds = 1
        let password = UUID().uuidString + UUID().uuidString
        let idleMin = self.idleTimeoutMinutes
        let appPy = self.appPyPath
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pyBin)
        let effectiveCap = self.costGuardEnabled ? self.sessionCULimit : 0.0
        let effectiveFloor = self.costGuardEnabled ? self.balanceFloorCU : 0.0
        proc.environment = ProcessInfo.processInfo.environment.merging([
            "EPOCHDESK_ADMIN_PASSWORD": password,
            "EPOCHDESK_IDLE_TIMEOUT_MINUTES": "\(idleMin)",
            "EPOCHDESK_COST_GUARD_ENABLED": self.costGuardEnabled ? "1" : "0",
            "EPOCHDESK_SESSION_CU_CAP": "\(effectiveCap)",
            "EPOCHDESK_BALANCE_FLOOR_CU": "\(effectiveFloor)",
            "EPOCHDESK_FALLBACK_GPUS": fallbackList,
            "EPOCHDESK_RETRY_ROUNDS": "1"
        ]) { _, new in new }
        proc.arguments = [
            script, "wake",
            "--gpu", gpu,
            "--fallback-gpus", fallbackList,
            "--retry-rounds", "\(retryRounds)",
            "--session-cu-cap", "\(effectiveCap)",
            "--balance-floor-cu", "\(effectiveFloor)",
            "--app-py", appPy
        ]
        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe
        let lineBuffer = KeepalivePipeLineBuffer()

        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            if abortFlag.isAborted {
                handle.readabilityHandler = nil
                return
            }
            let lines = lineBuffer.appendAndExtractLines(data)
            guard !lines.isEmpty else { return }
            Task { @MainActor [weak self] in
                guard let self,
                      self.activeWakeRunID == runID,
                      !self.wakeTimedOutThisRun,
                      !self.wakeCancelledByUser else { return }
                for line in lines {
                    self.handleWakeOutputLine(line, gpu: gpu, password: password)
                }
            }
        }

        guard activeWakeRunID == runID, !wakeCancelledByUser, !wakeTimedOutThisRun, cliLoggedIn else {
            pipe.fileHandleForReading.readabilityHandler = nil
            try? pipe.fileHandleForWriting.close()
            try? pipe.fileHandleForReading.close()
            cleanupWakeRun()
            return
        }

        do {
            try proc.run()
        } catch {
            pipe.fileHandleForReading.readabilityHandler = nil
            try? pipe.fileHandleForWriting.close()
            try? pipe.fileHandleForReading.close()
            if activeWakeRunID == runID {
                let errMsg = L(
                    "启动唤醒进程失败: \(error.localizedDescription)",
                    "Failed to launch wake process: \(error.localizedDescription)"
                )
                self.statusMessage = errMsg
                self.appendLocalLog(source: .colab, level: .error, message: errMsg)
                cleanupWakeRun()
            }
            return
        }
        try? pipe.fileHandleForWriting.close()
        self.activeWakeProcess = proc

        let watchdogTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 360_000_000_000)
            guard !Task.isCancelled, let self, self.activeWakeRunID == runID else { return }
            abortFlag.markAborted()
            self.wakeTimedOutThisRun = true
            self.activeWakeRunID = nil
            self.isWakingColab = false
            self.stopActiveWakeProcess()
            if self.activeWakeAbortFlag === abortFlag {
                self.activeWakeAbortFlag = nil
            }
            let timeoutMsg = L(
                "唤醒部署超时（超过 6 分钟未就绪），已自动终止唤醒进程并解除锁定；可重试或使用单机型持续排队。",
                "Wake & deploy timed out after 6 minutes. Terminated process and unlocked controls; retry or use Single-GPU Queue."
            )
            self.appendLocalLog(source: .colab, level: .error, message: timeoutMsg)
            self.statusMessage = timeoutMsg
            Task { @MainActor [weak self] in
                await self?.refreshOfficialColabAccountUsage()
            }
        }

        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            DispatchQueue.global(qos: .userInitiated).async { [weak self] in
                proc.waitUntilExit()
                pipe.fileHandleForReading.readabilityHandler = nil
                var finalLines: [String] = []
                if proc.terminationReason == .exit && !abortFlag.isAborted {
                    let tailData = pipe.fileHandleForReading.readDataToEndOfFile()
                    finalLines = lineBuffer.appendAndExtractLines(tailData)
                    if let rem = lineBuffer.flushRemainingLine() {
                        finalLines.append(rem)
                    }
                }
                try? pipe.fileHandleForReading.close()
                let capturedFinal = finalLines
                Task { @MainActor [weak self] in
                    if let self,
                       self.activeWakeRunID == runID,
                       !self.wakeCancelledByUser,
                       !self.wakeTimedOutThisRun {
                        for line in capturedFinal {
                            self.handleWakeOutputLine(line, gpu: gpu, password: password)
                        }
                    }
                    continuation.resume()
                }
            }
        }

        watchdogTask.cancel()
        if activeWakeRunID != runID {
            if self.activeWakeProcess === proc {
                self.activeWakeProcess = nil
            }
            if self.activeWakeAbortFlag === abortFlag {
                self.activeWakeAbortFlag = nil
            }
            if wakeCancelledByUser && !wakeCancelWasSilent && !wakeTimedOutThisRun && activeWakeRunID == nil && cliLoggedIn {
                await refreshOfficialColabAccountUsage()
            }
            return
        }
        if self.activeWakeProcess === proc {
            self.activeWakeProcess = nil
        }
        cleanupWakeRun()
        if wakeCancelledByUser || wakeTimedOutThisRun {
            if !wakeCancelWasSilent && !wakeTimedOutThisRun && cliLoggedIn {
                await refreshOfficialColabAccountUsage()
            }
            return
        }
        await refreshOfficialColabAccountUsage()
        if wakeObtainedURLThisRun && !colabServerURL.isEmpty {
            await checkColabStatus()
            await ensureKeepaliveDaemonRunning()
            if preferLocalSSHForward {
                await startPortForwarding(switchServerURLToLocal: true)
            }
        }
    }

    // MARK: - 单机型持续监控排队（不降级，与即时唤醒缺货回退完全解耦）

    func stopActiveQueueProcess() {
        activeQueueAbortFlag?.markAborted()
        colabQueueElapsedTimer?.invalidate()
        colabQueueElapsedTimer = nil
        guard let proc = activeQueueProcess else { return }
        activeQueueProcess = nil
        if proc.isRunning {
            let pid = proc.processIdentifier
            proc.terminate()
            DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + 1.5) {
                if proc.isRunning && pid > 0 {
                    kill(pid, SIGKILL)
                }
            }
        }
    }

    func requestStartColabQueue(gpu: String? = nil) {
        guard cliLoggedIn else {
            statusMessage = L(
                "请先绑定 Google 账号后再使用单机型持续排队。",
                "Please bind your Google account before starting Single-GPU Queue."
            )
            return
        }
        if !isQueuingColab {
            colabQueueExistingSessions = []
            colabQueueBlockedBy412 = false
        }
        let clean = (gpu ?? wakeGPUChoice).trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        pendingQueueTargetGPU = clean.isEmpty ? wakeGPUChoice.uppercased() : clean
        pendingQueueReleaseExisting = colabQueueReleaseExistingDefault
        showColabQueueConfirm = true
        if !isConnected {
            Task { await refreshOfficialColabAccountUsage() }
        }
    }

    func cancelColabGPUQueue(silent: Bool = false) {
        let wasActive = isQueuingColab || activeQueueProcess != nil || activeQueueRunID != nil
        let target = colabQueueTargetGPU
        queueCancelledByUser = true
        queueCancelWasSilent = silent
        activeQueueRunID = nil
        activeQueueAbortFlag?.markAborted()
        activeQueueAbortFlag = nil
        stopActiveQueueProcess()
        isQueuingColab = false
        colabQueueState = wasActive ? "cancelled" : ""
        colabQueueBlockedBy412 = false
        colabQueueExistingSessions = []
        colabQueueReleaseExistingActive = false
        colabQueueStartedAt = nil
        if !silent && wasActive {
            let gpuTag = target.isEmpty ? wakeGPUChoice : target
            let msg = L("已取消单机型排队（\(gpuTag)）。", "Cancelled Single-GPU Queue (\(gpuTag)).")
            statusMessage = msg
            appendLocalLog(source: .colab, level: .warning, message: msg)
        }
    }

    func releaseExistingAndContinueQueue() async {
        let target = colabQueueTargetGPU.isEmpty ? wakeGPUChoice.uppercased() : colabQueueTargetGPU.uppercased()
        appendLocalLog(
            source: .colab,
            level: .warning,
            message: L(
                "用户确认释放其他旧实例，正在重启单机型排队（\(target)）...",
                "User confirmed releasing existing runtime(s); restarting Single-GPU Queue for \(target)..."
            )
        )
        await startColabGPUQueue(gpu: target, releaseExisting: true)
    }

    private func dispatchQueueNotification(
        kind: String,
        level: String,
        gpu: String,
        title: String,
        body: String
    ) {
        if monitorConfig.notifications.macos_enabled {
            ResearchWebViewController.postMacOSNotification(title: title, body: body)
        }
        if monitorConfig.notifications.in_app_toast_enabled {
            showResearchToast("\(title) — \(body)")
        }
        let logLevel: LogLevel = {
            switch level.lowercased() {
            case "error", "critical": return .error
            case "warning", "warn": return .warning
            case "success", "ok": return .success
            default: return .info
            }
        }()
        appendLocalLog(source: .colab, level: logLevel, message: "[Queue · \(gpu)] \(title) — \(body)")
        Task {
            await self.emitMonitorEventAlert(
                kind: kind,
                level: level,
                backend: "colab",
                target: gpu,
                title: title,
                body: body
            )
        }
    }

    func handleQueueOutputLine(_ line: String, gpu: String, password: String, deployMode: String) {
        if line.hasPrefix("QUEUE_STATUS:") {
            let jsonStr = String(line.dropFirst("QUEUE_STATUS:".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            guard let data = jsonStr.data(using: .utf8),
                  let payload = try? JSONDecoder().decode(ColabQueueStatusPayload.self, from: data) else {
                return
            }
            let effectiveGPU = payload.gpu.isEmpty ? gpu : payload.gpu.uppercased()
            setIfChanged(&colabQueueTargetGPU, effectiveGPU)
            if !payload.deploy_mode.isEmpty {
                setIfChanged(&colabQueueActiveDeployMode, payload.deploy_mode)
            }
            setIfChanged(&colabQueueState, payload.state)
            setIfChanged(&colabQueueAttempt, payload.attempt)
            if payload.elapsed_sec > colabQueueElapsedSec {
                colabQueueElapsedSec = payload.elapsed_sec
            }
            setIfChanged(&colabQueueMaxWaitSec, payload.max_wait_sec)
            let is412 = payload.blocked_by_412
                || payload.state == "blocked_412"
                || (payload.state == "queuing" && payload.last_http_status == 412)
            setIfChanged(&colabQueueBlockedBy412, is412)
            if !payload.existing_sessions.isEmpty || !is412 {
                setIfChanged(&colabQueueExistingSessions, payload.existing_sessions)
            }
            setIfChanged(&colabQueueReleaseExistingActive, payload.release_existing)
            if let lastErr = payload.last_error {
                setIfChanged(&colabQueueLastError, stripEmoji(lastErr))
            } else if !is412 && (payload.state == "acquired" || payload.state == "deploying" || payload.state == "ready") {
                setIfChanged(&colabQueueLastError, "")
            }

            if is412 && !didNotifyQueue412ThisRun {
                didNotifyQueue412ThisRun = true
                let accNames = payload.existing_sessions
                    .compactMap { $0.accelerator?.isEmpty == false ? $0.accelerator : $0.variant }
                    .joined(separator: ", ")
                let existingHint = accNames.isEmpty ? "" : L("（当前实例：\(accNames)）", " (active: \(accNames))")
                let title = L(
                    "排队 \(effectiveGPU) 受限于并发配额 (HTTP 412)",
                    "Queue \(effectiveGPU) Blocked by Concurrency Limit (HTTP 412)"
                )
                let body = L(
                    "账号下已有运行中实例\(existingHint)，未自动强杀。请在排队面板一键释放旧实例并继续排队。",
                    "Existing runtime active\(existingHint) and not auto-killed. Use 1-click release in the queue card to continue."
                )
                statusMessage = title
                dispatchQueueNotification(kind: "colab_queue_blocked_412", level: "warning", gpu: effectiveGPU, title: title, body: body)
            } else if payload.state == "acquired" && !didNotifyQueueAcquiredThisRun {
                didNotifyQueueAcquiredThisRun = true
                let effectiveMode = payload.deploy_mode.isEmpty ? deployMode : payload.deploy_mode
                let title = L("已抢到 Colab \(effectiveGPU) 算力卡！", "Acquired Colab \(effectiveGPU) GPU!")
                let body = effectiveMode == "bare"
                    ? L("第 \(payload.attempt) 次尝试成功，正在准备纯算力裸机...", "Succeeded on attempt #\(payload.attempt); preparing bare runtime...")
                    : L("第 \(payload.attempt) 次尝试成功，正在部署云端推理服务...", "Succeeded on attempt #\(payload.attempt); deploying cloud inference server...")
                statusMessage = body
                dispatchQueueNotification(kind: "colab_queue_acquired", level: "success", gpu: effectiveGPU, title: title, body: body)
            } else if payload.state == "ready" && !didNotifyQueueReadyThisRun {
                didNotifyQueueReadyThisRun = true
                let effectiveMode = payload.deploy_mode.isEmpty ? deployMode : payload.deploy_mode
                let title = L("Colab \(effectiveGPU) 单机型排队就绪！", "Colab \(effectiveGPU) Queue Ready!")
                let body = effectiveMode == "bare"
                    ? L("\(effectiveGPU) 纯算力裸机已就绪（耗时 \(colabQueueElapsedText)）。", "\(effectiveGPU) bare compute runtime is ready (\(colabQueueElapsedText)).")
                    : L("\(effectiveGPU) 推理服务与隧道已部署就绪（耗时 \(colabQueueElapsedText)）。", "\(effectiveGPU) inference server & tunnel are ready (\(colabQueueElapsedText)).")
                statusMessage = body
                dispatchQueueNotification(kind: "colab_queue_ready", level: "success", gpu: effectiveGPU, title: title, body: body)
            } else if payload.state == "timeout" && !didNotifyQueueTimeoutThisRun {
                didNotifyQueueTimeoutThisRun = true
                let title = L("Colab \(effectiveGPU) 单机型排队已超时", "Colab \(effectiveGPU) Queue Timed Out")
                let body = L(
                    "共尝试 \(payload.attempt) 次（耗时 \(colabQueueElapsedText)），暂未等到 \(effectiveGPU) 可用配额。",
                    "Tried \(payload.attempt) times (\(colabQueueElapsedText)) without acquiring \(effectiveGPU)."
                )
                statusMessage = body
                dispatchQueueNotification(kind: "colab_queue_timeout", level: "warning", gpu: effectiveGPU, title: title, body: body)
            } else if payload.state == "error", let lastErr = payload.last_error, !lastErr.isEmpty {
                statusMessage = L("排队出错: \(stripEmoji(lastErr))", "Queue error: \(stripEmoji(lastErr))")
            }
        } else if line.hasPrefix("WAKE_GPU:") {
            let actualGpu = String(line.dropFirst("WAKE_GPU:".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            if !actualGpu.isEmpty {
                appendLocalLog(
                    source: .colab,
                    level: .success,
                    message: L("单机型排队已分配云端机型: \(actualGpu)", "Queue provisioned cloud GPU: \(actualGpu)")
                )
            }
        } else if line.hasPrefix("WAKE_URL:") {
            let url = String(line.dropFirst("WAKE_URL:".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            self.colabServerURL = url
            self.adminPassword = password
            self.queueObtainedURLThisRun = true
            self.lastRecordedSessionCU = 0.0
            self.sessionCapTriggered = false
            self.balanceFloorTriggered = false
            self.remoteCostGuardSynced = false
            self.syncActiveBackendToLocalGateway()
            appendLocalLog(
                source: .colab,
                level: .success,
                message: L(
                    "排队成功获取云端隧道地址: \(self.maskedURLDisplay(url))",
                    "Queue obtained cloud tunnel URL: \(self.maskedURLDisplay(url))"
                )
            )
            statusMessage = L(
                "云端 \(gpu) 排队实例已就绪，正在同步模型状态...",
                "Queued cloud \(gpu) instance is ready. Syncing model status..."
            )
        } else if line.hasPrefix("WAKE_BARE_READY:") {
            let jsonStr = String(line.dropFirst("WAKE_BARE_READY:".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            self.queueBareReadyThisRun = true
            self.stopKeepaliveDaemon()
            self.colabServerURL = ""
            self.resetStaleRemoteRuntimeState(reason: "")
            var bareGPU = gpu
            if let data = jsonStr.data(using: .utf8),
               let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let g = obj["gpu"] as? String, !g.isEmpty {
                bareGPU = g.uppercased()
            }
            let title = L("Colab \(bareGPU) 纯算力裸机已就绪！", "Colab \(bareGPU) Bare Runtime Ready!")
            let body = L(
                "已成功抢占 \(bareGPU) 裸机实例（未启动 app.py），可直接通过终端或 SSH 转发使用。",
                "Acquired \(bareGPU) bare runtime (without app.py). Ready for Terminal or SSH port forwarding."
            )
            statusMessage = body
            if !didNotifyQueueReadyThisRun {
                didNotifyQueueReadyThisRun = true
                dispatchQueueNotification(kind: "colab_queue_ready", level: "success", gpu: bareGPU, title: title, body: body)
            } else {
                appendLocalLog(source: .colab, level: .success, message: "[Queue · \(bareGPU)] \(body)")
            }
        } else if line.hasPrefix("WAKE_ERROR:") {
            let errBody = String(line.dropFirst("WAKE_ERROR:".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            let displayErr = stripEmoji(errBody.isEmpty ? line : errBody)
            setIfChanged(&colabQueueLastError, displayErr)
            if !didNotifyQueueTimeoutThisRun {
                statusMessage = L("排队失败: \(displayErr)", "Queue failed: \(displayErr)")
                if !didNotifyQueueErrorThisRun {
                    didNotifyQueueErrorThisRun = true
                    let title = L("Colab \(gpu) 单机型排队失败", "Colab \(gpu) Queue Failed")
                    dispatchQueueNotification(
                        kind: "colab_queue_error",
                        level: "warning",
                        gpu: gpu,
                        title: title,
                        body: displayErr
                    )
                }
            }
        } else if line.hasPrefix("WAKE_LOG:") {
            let clean = String(line.dropFirst("WAKE_LOG:".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            if !clean.isEmpty {
                appendLocalLog(source: .colab, level: .info, message: "[Queue] \(clean)")
                statusMessage = clean
            }
        } else if !line.hasPrefix("[colab]") && !line.contains("Assignment request failed") && !line.contains("urllib3") {
            appendLocalLog(source: .colab, level: nil, message: "[Queue] \(line)")
        }
    }

    func startColabGPUQueue(gpu: String, releaseExisting: Bool) async {
        guard cliLoggedIn else {
            statusMessage = L(
                "请先绑定 Google 账号后再使用单机型持续排队。",
                "Please bind your Google account before starting Single-GPU Queue."
            )
            return
        }
        if isWakingColab || activeWakeProcess != nil || activeWakeRunID != nil {
            cancelColabWake(silent: true)
        }

        let cleanGPU = gpu.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        let effectiveGPU = cleanGPU.isEmpty ? wakeGPUChoice.uppercased() : cleanGPU
        let interval = [15, 30, 60, 120].contains(colabQueueIntervalSec) ? colabQueueIntervalSec : 30
        let maxWaitMin = [0, 15, 30, 60, 120].contains(colabQueueMaxWaitMinutes) ? colabQueueMaxWaitMinutes : 60
        let deployMode = ["app", "bare"].contains(colabQueueDeployMode) ? colabQueueDeployMode : "app"
        let runID = UUID()
        let abortFlag = ProcessAbortFlag()

        let prevProc = activeQueueProcess
        stopActiveQueueProcess()

        activeQueueRunID = runID
        activeQueueAbortFlag = abortFlag
        queueCancelledByUser = false
        queueCancelWasSilent = false
        didNotifyQueue412ThisRun = false
        didNotifyQueueAcquiredThisRun = false
        didNotifyQueueReadyThisRun = false
        didNotifyQueueTimeoutThisRun = false
        didNotifyQueueErrorThisRun = false
        queueObtainedURLThisRun = false
        queueBareReadyThisRun = false

        isQueuingColab = true
        colabQueueTargetGPU = effectiveGPU
        colabQueueActiveDeployMode = deployMode
        colabQueueState = "queuing"
        colabQueueAttempt = 0
        colabQueueElapsedSec = 0
        colabQueueMaxWaitSec = maxWaitMin * 60
        colabQueueBlockedBy412 = false
        colabQueueExistingSessions = []
        colabQueueLastError = ""
        colabQueueReleaseExistingActive = releaseExisting
        colabQueueStartedAt = Date()

        if releaseExisting {
            stopKeepaliveDaemon()
            colabServerURL = ""
            resetStaleRemoteRuntimeState(reason: "")
        }

        let startMsg = L(
            "启动单机型持续排队：\(effectiveGPU)（不降级 · 每 \(interval)s · 最长 \(colabQueueMaxWaitLabel(minutes: maxWaitMin)) · \(deployMode == "bare" ? "纯算力裸机" : "完整服务")）",
            "Started Single-GPU Queue: \(effectiveGPU) (no fallback · every \(interval)s · max \(colabQueueMaxWaitLabel(minutes: maxWaitMin)) · \(deployMode == "bare" ? "Bare" : "Full Server"))"
        )
        statusMessage = startMsg
        appendLocalLog(source: .colab, level: .info, message: startMsg)

        colabQueueElapsedTimer?.invalidate()
        colabQueueElapsedTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self, self.activeQueueRunID == runID, self.isQueuingColab,
                      let started = self.colabQueueStartedAt else { return }
                let elapsed = max(0, Int(Date().timeIntervalSince(started)))
                if elapsed > self.colabQueueElapsedSec {
                    self.colabQueueElapsedSec = elapsed
                }
            }
        }

        let cleanupQueueRun: () -> Void = {
            if self.activeQueueRunID == runID {
                self.colabQueueElapsedTimer?.invalidate()
                self.colabQueueElapsedTimer = nil
                self.activeQueueRunID = nil
                if self.activeQueueAbortFlag === abortFlag {
                    self.activeQueueAbortFlag = nil
                }
                self.isQueuingColab = false
                self.colabQueueReleaseExistingActive = false
                self.colabQueueBlockedBy412 = false
                self.colabQueueExistingSessions = []
                self.colabQueueStartedAt = nil
            }
        }

        if let prevProc, prevProc.isRunning {
            await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
                DispatchQueue.global(qos: .userInitiated).async {
                    let softDeadline = Date().addingTimeInterval(1.55)
                    while prevProc.isRunning && Date() < softDeadline {
                        Thread.sleep(forTimeInterval: 0.05)
                    }
                    if prevProc.isRunning {
                        let pid = prevProc.processIdentifier
                        if pid > 0 { kill(pid, SIGKILL) }
                        let hardDeadline = Date().addingTimeInterval(0.25)
                        while prevProc.isRunning && Date() < hardDeadline {
                            Thread.sleep(forTimeInterval: 0.05)
                        }
                    }
                    continuation.resume()
                }
            }
            guard activeQueueRunID == runID, !queueCancelledByUser, cliLoggedIn else {
                cleanupQueueRun()
                return
            }
        }

        if releaseExisting {
            await markExpectedColabRelease()
            guard activeQueueRunID == runID, !queueCancelledByUser, cliLoggedIn else {
                cleanupQueueRun()
                return
            }
        }

        guard let pyBin = await ensureBridgePythonBin(installIfMissing: true) else {
            cleanupQueueRun()
            return
        }
        guard activeQueueRunID == runID, !queueCancelledByUser, cliLoggedIn else {
            cleanupQueueRun()
            return
        }

        let script = self.bridgeScript
        let password = UUID().uuidString + UUID().uuidString
        let idleMin = self.idleTimeoutMinutes
        let appPy = self.appPyPath
        let effectiveCap = self.costGuardEnabled ? self.sessionCULimit : 0.0
        let effectiveFloor = self.costGuardEnabled ? self.balanceFloorCU : 0.0

        var args = [
            script, "queue",
            "--gpu", effectiveGPU,
            "--interval", "\(interval)",
            "--max-wait", "\(maxWaitMin)",
            "--deploy-mode", deployMode,
            "--session-cu-cap", "\(effectiveCap)",
            "--balance-floor-cu", "\(effectiveFloor)",
            "--app-py", appPy
        ]
        if releaseExisting {
            args.append("--release-existing")
        }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pyBin)
        proc.environment = ProcessInfo.processInfo.environment.merging([
            "EPOCHDESK_ADMIN_PASSWORD": password,
            "EPOCHDESK_IDLE_TIMEOUT_MINUTES": "\(idleMin)",
            "EPOCHDESK_COST_GUARD_ENABLED": self.costGuardEnabled ? "1" : "0",
            "EPOCHDESK_SESSION_CU_CAP": "\(effectiveCap)",
            "EPOCHDESK_BALANCE_FLOOR_CU": "\(effectiveFloor)"
        ]) { _, new in new }
        proc.arguments = args
        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe
        let lineBuffer = KeepalivePipeLineBuffer()

        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            if abortFlag.isAborted {
                handle.readabilityHandler = nil
                return
            }
            let lines = lineBuffer.appendAndExtractLines(data)
            guard !lines.isEmpty else { return }
            Task { @MainActor [weak self] in
                guard let self,
                      self.activeQueueRunID == runID,
                      !self.queueCancelledByUser else { return }
                for line in lines {
                    self.handleQueueOutputLine(line, gpu: effectiveGPU, password: password, deployMode: deployMode)
                }
            }
        }

        guard activeQueueRunID == runID, !queueCancelledByUser, cliLoggedIn else {
            pipe.fileHandleForReading.readabilityHandler = nil
            try? pipe.fileHandleForWriting.close()
            try? pipe.fileHandleForReading.close()
            cleanupQueueRun()
            return
        }

        do {
            try proc.run()
        } catch {
            pipe.fileHandleForReading.readabilityHandler = nil
            try? pipe.fileHandleForWriting.close()
            try? pipe.fileHandleForReading.close()
            if activeQueueRunID == runID {
                let errMsg = L(
                    "启动排队进程失败: \(error.localizedDescription)",
                    "Failed to launch queue process: \(error.localizedDescription)"
                )
                self.colabQueueLastError = errMsg
                self.colabQueueState = "error"
                self.statusMessage = errMsg
                self.appendLocalLog(source: .colab, level: .error, message: errMsg)
                cleanupQueueRun()
            }
            return
        }
        try? pipe.fileHandleForWriting.close()
        self.activeQueueProcess = proc

        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            DispatchQueue.global(qos: .userInitiated).async { [weak self] in
                proc.waitUntilExit()
                pipe.fileHandleForReading.readabilityHandler = nil
                var finalLines: [String] = []
                if proc.terminationReason == .exit && !abortFlag.isAborted {
                    let tailData = pipe.fileHandleForReading.readDataToEndOfFile()
                    finalLines = lineBuffer.appendAndExtractLines(tailData)
                    if let rem = lineBuffer.flushRemainingLine() {
                        finalLines.append(rem)
                    }
                }
                try? pipe.fileHandleForReading.close()
                let capturedFinal = finalLines
                Task { @MainActor [weak self] in
                    if let self, self.activeQueueRunID == runID, !self.queueCancelledByUser {
                        for line in capturedFinal {
                            self.handleQueueOutputLine(line, gpu: effectiveGPU, password: password, deployMode: deployMode)
                        }
                    }
                    continuation.resume()
                }
            }
        }

        if activeQueueRunID != runID {
            if self.activeQueueProcess === proc {
                self.activeQueueProcess = nil
            }
            if self.activeQueueAbortFlag === abortFlag {
                self.activeQueueAbortFlag = nil
            }
            if queueCancelledByUser && !queueCancelWasSilent && activeQueueRunID == nil && cliLoggedIn {
                await refreshOfficialColabAccountUsage()
            }
            return
        }
        if self.activeQueueProcess === proc {
            self.activeQueueProcess = nil
        }
        cleanupQueueRun()

        if queueCancelledByUser {
            if !queueCancelWasSilent && cliLoggedIn {
                await refreshOfficialColabAccountUsage()
            }
            return
        }

        await refreshOfficialColabAccountUsage()
        if queueObtainedURLThisRun && !colabServerURL.isEmpty {
            await checkColabStatus()
            await ensureKeepaliveDaemonRunning()
            if preferLocalSSHForward {
                await startPortForwarding(switchServerURLToLocal: true)
            }
        } else if queueBareReadyThisRun {
            // Bare runtime is already provisioned and account usage refreshed above.
            if shouldAutoProbeEnv {
                Task { await probeColabEnvironment(force: false) }
            }
        }
    }

    func stopKeepaliveDaemon() {
        keepaliveDaemonStdoutPipe?.fileHandleForReading.readabilityHandler = nil
        try? keepaliveDaemonStdinPipe?.fileHandleForWriting.close()
        if let proc = keepaliveDaemonProcess, proc.isRunning {
            proc.terminate()
        }
        keepaliveDaemonProcess = nil
        keepaliveDaemonStdinPipe = nil
        keepaliveDaemonStdoutPipe = nil
        keepaliveProxyWSConnected = false
    }

    func handleKeepaliveDaemonPayloadLine(_ jsonLine: String) {
        guard let data = jsonLine.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(BridgeAuthStatusResponse.self, from: data) else {
            return
        }
        if let logged = decoded.logged_in {
            cliLoggedIn = logged
        }
        if let wsConn = decoded.ws_connected {
            keepaliveProxyWSConnected = wsConn
        }
        if let bal = decoded.paid_balance {
            officialCUBalance = bal
            totalBudgetCU = bal
        }
        if let rate = decoded.burn_rate_hourly {
            officialBurnRate = rate
        }
        if let count = decoded.active_assignments {
            activeVMCount = count
        }
    }

    func ensureKeepaliveDaemonRunning() async {
        guard cliLoggedIn, isConnected, !isWakingColab, !shouldSuppressColabKeepaliveDuringQueue else { return }
        if let existing = keepaliveDaemonProcess, existing.isRunning {
            return
        }
        guard !isStartingKeepaliveDaemon else { return }
        isStartingKeepaliveDaemon = true
        defer { isStartingKeepaliveDaemon = false }

        guard let pyBin = await ensureBridgePythonBin(installIfMissing: false) else { return }
        guard cliLoggedIn, isConnected, !isWakingColab, !shouldSuppressColabKeepaliveDuringQueue else { return }
        if let existing = keepaliveDaemonProcess, existing.isRunning {
            return
        }

        stopKeepaliveDaemon()

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pyBin)
        proc.arguments = [self.bridgeScript, "keepalive_daemon"]
        let stdinPipe = Pipe()
        let stdoutPipe = Pipe()
        proc.standardInput = stdinPipe
        proc.standardOutput = stdoutPipe
        proc.standardError = FileHandle.nullDevice

        let lineBuffer = KeepalivePipeLineBuffer()

        stdoutPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            guard !chunk.isEmpty else { return }
            let completeLines = lineBuffer.appendAndExtractPayloads(chunk)

            if !completeLines.isEmpty {
                Task { @MainActor [weak self] in
                    guard let self else { return }
                    for payload in completeLines {
                        self.handleKeepaliveDaemonPayloadLine(payload)
                    }
                }
            }
        }

        proc.terminationHandler = { [weak self] exitedProc in
            Task { @MainActor [weak self] in
                guard let self else { return }
                if self.keepaliveDaemonProcess === exitedProc {
                    self.keepaliveDaemonStdoutPipe?.fileHandleForReading.readabilityHandler = nil
                    try? self.keepaliveDaemonStdinPipe?.fileHandleForWriting.close()
                    self.keepaliveDaemonProcess = nil
                    self.keepaliveDaemonStdinPipe = nil
                    self.keepaliveDaemonStdoutPipe = nil
                    self.keepaliveProxyWSConnected = false
                }
            }
        }

        do {
            try proc.run()
            self.keepaliveDaemonProcess = proc
            self.keepaliveDaemonStdinPipe = stdinPipe
            self.keepaliveDaemonStdoutPipe = stdoutPipe
        } catch {
            stdoutPipe.fileHandleForReading.readabilityHandler = nil
            try? stdinPipe.fileHandleForWriting.close()
        }
    }

    func keepaliveColabRuntime() async {
        guard cliLoggedIn, !isWakingColab, !shouldSuppressColabKeepaliveDuringQueue else { return }
        if isConnected {
            await ensureKeepaliveDaemonRunning()
            if keepaliveDaemonProcess?.isRunning == true {
                return
            }
        }
        let out = await runBridgeCommand(["keepalive"])
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(BridgeAuthStatusResponse.self, from: data) else {
            return
        }
        if let bal = decoded.paid_balance {
            officialCUBalance = bal
            totalBudgetCU = bal
        }
        if let rate = decoded.burn_rate_hourly { officialBurnRate = rate }
        if let count = decoded.active_assignments { activeVMCount = count }
    }

    func startBackgroundTelemetryLoop() {
        heartbeatTask?.cancel()
        heartbeatTask = Task {
            if !normalizedBaseURL.isEmpty && !shouldSuppressSilentColabStatusProbe {
                await checkColabStatus(silent: true)
            }
            var tick = 0
            var elapsedSec: Double = 0
            var offlineProbeMod = 4
            var lastProbedBaseURL = normalizedBaseURL
            while !Task.isCancelled {
                let isOfflineIdle = !isConnected && normalizedBaseURL.isEmpty
                let isForeground = NSApp.isActive
                let sleepSec: Double
                if isOfflineIdle {
                    sleepSec = 10.0
                } else if isConnected {
                    sleepSec = isForeground ? 2.5 : 8.0
                } else {
                    sleepSec = isForeground ? 4.0 : 12.0
                }
                try? await Task.sleep(nanoseconds: UInt64(sleepSec * 1_000_000_000))
                elapsedSec += sleepSec
                tick += 1
                let currentBaseURL = normalizedBaseURL
                let baseURLChanged = currentBaseURL != lastProbedBaseURL
                if baseURLChanged {
                    lastProbedBaseURL = currentBaseURL
                    offlineProbeMod = 4
                }
                if isConnected {
                    offlineProbeMod = 4
                    // 生成任务进行中由 pollColabJob 附带 telemetry 实时更新图表，仅每 15s 低频同步一次全局状态，避免争抢 Gradio 隧道
                    if (!isGenerating || tick % 6 == 0) && !shouldSuppressSilentColabStatusProbe {
                        await checkColabStatus(silent: true)
                    }
                    if cliLoggedIn && !isWakingColab && !shouldSuppressColabKeepaliveDuringQueue {
                        await ensureKeepaliveDaemonRunning()
                    }
                } else {
                    if keepaliveDaemonProcess != nil {
                        stopKeepaliveDaemon()
                    }
                    if !currentBaseURL.isEmpty && !shouldSuppressSilentColabStatusProbe && (baseURLChanged || tick % offlineProbeMod == 0) {
                        await checkColabStatus(silent: true)
                        if !isConnected {
                            offlineProbeMod = min(30, offlineProbeMod * 2)
                        }
                    }
                }

                // 未连接云端实例时每 ~40s 低频刷新一次官方 CU 余额与活跃分配数；已连接时由常驻 keepalive_daemon 实时回传
                let usageInterval: Double = isForeground ? 40.0 : 120.0
                if elapsedSec >= usageInterval && cliLoggedIn && !isWakingColab && !isConnected {
                    elapsedSec = 0
                    await refreshOfficialColabAccountUsage()
                } else if tick % 24 == 0 && cliLoggedIn && !isWakingColab && !shouldSuppressColabKeepaliveDuringQueue && isConnected && keepaliveDaemonProcess?.isRunning != true {
                    await keepaliveColabRuntime()
                }
            }
        }
    }

    // MARK: - 本地历史媒体库（支持 MP4 视频与 PNG/JPG 图片）
    func refreshLocalMedia() {
        localMediaRefreshSeq += 1
        let seq = localMediaRefreshSeq
        let dir = localSaveDir
        let elapsedSnapshot = mediaElapsedMap
        Task.detached(priority: .utility) {
            let allURLs = (try? FileManager.default.contentsOfDirectory(
                at: dir,
                includingPropertiesForKeys: [.creationDateKey],
                options: [.skipsHiddenFiles]
            )) ?? []

            let validExts: Set<String> = ["mp4", "png", "jpg", "jpeg", "webp"]
            let items: [LocalMediaItem] = allURLs.compactMap { url in
                let ext = url.pathExtension.lowercased()
                guard validExts.contains(ext) else { return nil }
                let vals = try? url.resourceValues(forKeys: [.creationDateKey])
                let date = vals?.creationDate ?? Date.distantPast
                let fname = url.lastPathComponent
                return LocalMediaItem(
                    url: url,
                    filename: fname,
                    isImage: ext != "mp4",
                    createdAt: date,
                    elapsedSeconds: elapsedSnapshot[fname]
                )
            }.sorted(by: { $0.createdAt > $1.createdAt })

            await MainActor.run { [weak self] in
                guard let self, self.localMediaRefreshSeq == seq else { return }
                self.setIfChanged(&self.localMediaItems, items)
                if self.currentMediaURL == nil, let first = items.first {
                    self.selectMedia(first.url)
                }
            }
        }
    }

    func selectMedia(_ url: URL) {
        currentMediaURL = url
        let ext = url.pathExtension.lowercased()
        if ext == "mp4" {
            currentPreviewImage = nil
            player = AVPlayer(url: url)
            player?.play()
        } else {
            player?.pause()
            player = nil
            currentPreviewImage = NSImage(contentsOf: url)
        }
    }

    func applyStatusResponse(_ decoded: ColabStatusResponse) {
        let wasConnected = isConnected
        setIfChanged(&isConnected, true)
        if !wasConnected {
            didAttemptColabEnvProbe = false
        }
        if !didAttemptColabEnvProbe && colabEnvInfo == nil && shouldAutoProbeEnv {
            Task { await probeColabEnvironment(force: false) }
        }
        let nextGpuName = stripEmoji(decoded.gpu_name ?? "Colab GPU")
        setIfChanged(&gpuName, nextGpuName)
        if !wasConnected, let canonical = Self.canonicalWakeGPUChoice(from: nextGpuName) {
            didSyncInitialSessionGPU = true
            setIfChanged(&wakeGPUChoice, canonical)
        }
        setIfChanged(&vramFreeGB, decoded.vram_free_gb ?? 0.0)
        setIfChanged(&vramTotalGB, decoded.vram_total_gb ?? 0.0)
        setIfChanged(&vramUsedGB, decoded.vram_used_gb ?? 0.0)
        setIfChanged(&ramTotalGB, decoded.ram_total_gb ?? ramTotalGB)
        setIfChanged(&ramUsedGB, decoded.ram_used_gb ?? ramUsedGB)
        setIfChanged(&ramFreeGB, decoded.ram_free_gb ?? ramFreeGB)
        setIfChanged(&diskTotalGB, decoded.disk_total_gb ?? diskTotalGB)
        setIfChanged(&diskUsedGB, decoded.disk_used_gb ?? diskUsedGB)
        setIfChanged(&diskFreeGB, decoded.disk_free_gb ?? diskFreeGB)
        setIfChanged(&shmTotalGB, decoded.shm_total_gb ?? shmTotalGB)
        setIfChanged(&shmUsedGB, decoded.shm_used_gb ?? shmUsedGB)
        setIfChanged(&shmFreeGB, decoded.shm_free_gb ?? shmFreeGB)
        setIfChanged(&driveTotalGB, decoded.drive_total_gb ?? driveTotalGB)
        setIfChanged(&driveUsedGB, decoded.drive_used_gb ?? driveUsedGB)
        setIfChanged(&driveFreeGB, decoded.drive_free_gb ?? driveFreeGB)
        recordTelemetrySample()
        if let remoteCustom = decoded.custom_models {
            mergeRemoteCustomModels(remoteCustom)
        }
        setIfChanged(&loadedModelId, decoded.loaded_model_id)
        let nextLoadedIds: [String]
        if let ids = decoded.loaded_model_ids {
            nextLoadedIds = ids
        } else if let single = decoded.loaded_model_id, decoded.model_loaded == true {
            nextLoadedIds = [single]
        } else if decoded.any_model_loaded == false {
            nextLoadedIds = []
        } else {
            nextLoadedIds = loadedModelIds
        }
        setIfChanged(&loadedModelIds, nextLoadedIds)
        if let details = decoded.loaded_models_detail {
            let cleanedDetails = details.map { item in
                var clean = item
                clean.name = stripEmoji(item.name)
                if let m = item.mode { clean.mode = stripEmoji(m) }
                return clean
            }
            setIfChanged(&loadedModelsDetail, cleanedDetails)
        } else if decoded.any_model_loaded == false {
            setIfChanged(&loadedModelsDetail, [])
        }
        setIfChanged(&modelLoaded, loadedModelIds.contains(selectedModelId) || (decoded.model_loaded ?? false))
        setIfChanged(&currentModelName, stripEmoji(decoded.current_model ?? L(Self.defaultModelNameZh, Self.defaultModelNameEn)))
        setIfChanged(&loadedContextLengthTokens, decoded.loaded_context_length ?? 0)

        if let remoteCtx = decoded.context_length {
            if remoteCtx == contextLengthTokens {
                setIfChanged(&remoteContextSynced, true)
            } else if !remoteContextSynced && Date().timeIntervalSince(lastContextSyncAttemptAt) >= 8.0 {
                lastContextSyncAttemptAt = Date()
                Task { await syncContextLengthToColab() }
            }
        }

        if let files = decoded.files, !files.isEmpty {
            setIfChanged(&modelFiles, files)
        }
        setIfChanged(&downloadedCount, decoded.downloaded_count ?? downloadedCount)
        setIfChanged(&totalFileCount, decoded.total_count ?? activeModelSpec.defaultFiles.count)
        setIfChanged(&allDownloaded, decoded.all_downloaded ?? (downloadedCount == totalFileCount && totalFileCount > 0))
        setIfChanged(&totalDiskSizeGB, decoded.total_size_gb ?? totalDiskSizeGB)
        setIfChanged(&drivePersisted, decoded.drive_persisted ?? false)
        setIfChanged(&bf16ShardsCount, decoded.bf16_shards_count ?? 0)
        setIfChanged(&isDownloadingWeights, decoded.is_downloading ?? false)
        setIfChanged(&isLoadingModel, decoded.is_loading_vram ?? false)
        syncMacOSRuntimeActivityAssertion()
        if cliLoggedIn && !isWakingColab && !shouldSuppressColabKeepaliveDuringQueue && keepaliveDaemonProcess?.isRunning != true {
            Task { await ensureKeepaliveDaemonRunning() }
        }
        if let p = decoded.task_progress { setIfChanged(&modelTaskProgress, p) }

        setIfChanged(&uptimeSeconds, decoded.uptime_seconds ?? uptimeSeconds)
        setIfChanged(&cuBurnRatePerHour, decoded.cu_burn_rate_per_hour ?? cuBurnRatePerHour)
        setIfChanged(&sessionCUUsed, decoded.session_cu_used ?? sessionCUUsed)
        if let rGuardEnabled = decoded.remote_cost_guard_enabled {
            let rCap = decoded.remote_session_cu_cap ?? 0.0
            let rFloor = decoded.remote_balance_floor_cu ?? 0.0
            setIfChanged(&remoteCostGuardActive, rGuardEnabled && (rCap > 0 || rFloor > 0))
            let expectedCap = costGuardEnabled ? sessionCULimit : 0.0
            let expectedFloor = costGuardEnabled ? balanceFloorCU : 0.0
            if rGuardEnabled == costGuardEnabled && abs(rCap - expectedCap) < 0.05 && abs(rFloor - expectedFloor) < 0.05 {
                setIfChanged(&remoteCostGuardSynced, true)
            } else if !remoteCostGuardSynced && Date().timeIntervalSince(lastCostGuardSyncAttemptAt) >= 8.0 {
                Task { await syncCostGuardToColab() }
            }
        }
        evaluateCostGuard(newSessionCU: sessionCUUsed)
        pushTelemetryToResearchServer(
            source: "colab",
            host: "colab",
            gpuName: gpuName,
            gpuUtil: nil,
            vramUsedGB: vramUsedGB,
            vramTotalGB: vramTotalGB,
            ramUsedGB: ramUsedGB,
            diskFreeGB: diskFreeGB,
            cuRate: displayBurnRate,
            sessionCU: sessionCUUsed,
            hourlyCost: displayBurnRate,
            currency: "CU"
        )
        setIfChanged(&idleRemainingSeconds, decoded.idle_remaining_seconds ?? idleRemainingSeconds)
        if let remoteIdle = decoded.idle_timeout_minutes {
            if remoteIdle == idleTimeoutMinutes {
                setIfChanged(&remoteIdleSynced, true)
            } else if Date().timeIntervalSince(lastIdleSyncAttemptAt) >= 8.0 {
                setIfChanged(&remoteIdleSynced, false)
                lastIdleSyncAttemptAt = Date()
                let targetIdle = idleTimeoutMinutes
                Task { await updateIdleTimeoutConfig(targetIdle) }
            }
        }
        setIfChanged(&apiRequestCount, decoded.api_request_count ?? apiRequestCount)
        if decoded.api_key_configured == false && !remoteApiKeySynced {
            remoteApiKeySynced = true
            Task { await syncApiKeyToColab(initializeOnly: true) }
        }
        if let lines = decoded.console_lines, !lines.isEmpty {
            syncRemoteColabConsoleLines(lines)
        }
        if let cf = decoded.comfyui {
            setIfChanged(&comfyRunning, cf.is_running ?? false)
            setIfChanged(&comfyStarting, cf.is_starting ?? false)
            setIfChanged(&comfySyncingDrive, cf.is_syncing_drive ?? false)
            setIfChanged(&comfyDownloadingWeight, cf.is_downloading_weight ?? false)
            setIfChanged(&comfyInstallingPackId, cf.installing_pack_id ?? "")
            setIfChanged(&comfyProgress, cf.progress ?? 0.0)
            if let sm = cf.status_message, !sm.isEmpty {
                setIfChanged(&comfyStatusMessage, stripEmoji(sm))
            }
            let prevComfyURL = comfyPublicURL
            let nextComfyURL = cf.public_url ?? ""
            setIfChanged(&comfyPublicURL, nextComfyURL)
            if nextComfyURL != prevComfyURL && !nextComfyURL.isEmpty {
                syncActiveBackendToLocalGateway()
            }
            setIfChanged(&comfyQueueRunning, cf.queue_running ?? 0)
            setIfChanged(&comfyQueuePending, cf.queue_pending ?? 0)
            if let pl = cf.persistence_label, !pl.isEmpty {
                setIfChanged(&comfyPersistenceLabel, pl)
            }
            setIfChanged(&comfyDrivePersisted, cf.drive_persisted ?? drivePersisted)
            if let pr = cf.persist_root, !pr.isEmpty {
                setIfChanged(&comfyPersistRoot, pr)
            }
            setIfChanged(&comfyCustomNodesCount, cf.custom_nodes_count ?? 0)
            setIfChanged(&comfyModelsCount, cf.models_count ?? 0)
            setIfChanged(&comfyWorkflowsCount, cf.workflows_count ?? 0)
            if let outs = cf.recent_outputs {
                setIfChanged(&comfyRecentOutputs, outs)
            }
            if let packs = cf.preset_packs, !packs.isEmpty {
                setIfChanged(&comfyPresetPacks, packs)
            }
        }
    }

    func openComfyUIInBrowser() {
        guard let url = URL(string: comfyPublicURL), !comfyPublicURL.isEmpty else { return }
        NSWorkspace.shared.open(url)
    }

    // MARK: - 自定义 HuggingFace 模型仓库注册与管理

    func loadPersistedCustomModels() {
        guard let data = UserDefaults.standard.data(forKey: customModelsDefaultsKey),
              let dtos = try? JSONDecoder().decode([CustomHFModelDTO].self, from: data) else { return }
        let filtered = dtos.filter { $0.repo_id.lowercased() != "minimaxai/minimax-h3-image" }
        customModels = filtered.map { OpenModelSpec.fromCustomDTO($0) }
        if filtered.count != dtos.count {
            savePersistedCustomModels()
        }
    }

    func savePersistedCustomModels() {
        let dtos: [CustomHFModelDTO] = customModels.map { spec in
            let modStr: String
            switch spec.modality {
            case .videoAudio, .video: modStr = "video_audio"
            case .image: modStr = "image"
            case .llmVLM, .comfyUI: modStr = "llm_vlm"
            }
            return CustomHFModelDTO(
                id: spec.id,
                name: spec.nameZh,
                repo_id: spec.repoId,
                include_pattern: spec.includePattern,
                modality: modStr,
                pipeline_arch: nil,
                category: spec.summaryZh,
                approx_size_gb: spec.approxSizeGB,
                is_custom: true,
                source: spec.resolvedSource.rawValue
            )
        }
        if let data = try? JSONEncoder().encode(dtos) {
            UserDefaults.standard.set(data, forKey: customModelsDefaultsKey)
        }
    }

    func mergeRemoteCustomModels(_ remoteDTOs: [CustomHFModelDTO]) {
        let catalogIds = Set(externalModelsCatalog.map(\.id))
        let validRemote = remoteDTOs.filter {
            $0.repo_id.lowercased() != "minimaxai/minimax-h3-image" && !catalogIds.contains($0.id)
        }
        var existingById: [String: OpenModelSpec] = [:]
        for item in customModels where item.repoId.lowercased() != "minimaxai/minimax-h3-image" && !catalogIds.contains(item.id) {
            existingById[item.id] = item
        }
        for dto in validRemote {
            existingById[dto.id] = OpenModelSpec.fromCustomDTO(dto)
        }
        let orderedIds = validRemote.map { $0.id } + customModels.map { $0.id }.filter { id in
            !catalogIds.contains(id) && !validRemote.contains(where: { $0.id == id })
        }
        let nextCustom = orderedIds.compactMap { existingById[$0] }
        let changed = nextCustom.count != customModels.count
            || zip(nextCustom, customModels).contains { lhs, rhs in
                lhs.id != rhs.id
                    || lhs.repoId != rhs.repoId
                    || lhs.nameZh != rhs.nameZh
                    || lhs.includePattern != rhs.includePattern
                    || lhs.approxSizeGB != rhs.approxSizeGB
                    || lhs.modality != rhs.modality
            }
        guard changed else { return }
        customModels = nextCustom
        savePersistedCustomModels()
    }

    func normalizeHFRepoId(_ raw: String) -> String {
        var s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if let qIdx = s.firstIndex(where: { $0 == "?" || $0 == "#" }) {
            s = String(s[..<qIdx])
        }
        for prefix in [
            "https://huggingface.co/",
            "http://huggingface.co/",
            "https://hf.co/",
            "http://hf.co/",
            "https://hf-mirror.com/",
            "http://hf-mirror.com/",
            "huggingface.co/",
            "hf.co/",
            "hf-mirror.com/"
        ] {
            if s.lowercased().hasPrefix(prefix) {
                s = String(s.dropFirst(prefix.count))
                break
            }
        }
        s = s.trimmingCharacters(in: CharacterSet(charactersIn: "/ "))
        let parts = s.split(separator: "/").map(String.init)
        if parts.count >= 2 {
            return "\(parts[0])/\(parts[1])"
        }
        return s
    }

    func fetchTrendingHFModels(
        category: String? = nil,
        searchQuery: String = "",
        forceRefresh: Bool = false,
        requestSeq: Int? = nil
    ) async {
        let seq: Int
        if let passed = requestSeq {
            seq = passed
        } else {
            hubSearchSeq += 1
            seq = hubSearchSeq
        }

        let cat = (category ?? trendingHFCategory).trimmingCharacters(in: .whitespacesAndNewlines)
        let sq = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        if trendingHFCategory != cat {
            trendingHFCategory = cat
        }
        isLoadingTrendingHF = true
        defer {
            if hubSearchSeq == seq {
                isLoadingTrendingHF = false
            }
        }

        let targetVram = activeTargetVRAMGB
        let tok = hfToken.trimmingCharacters(in: .whitespacesAndNewlines)
        let ep = hfMirrorURL.trimmingCharacters(in: .whitespacesAndNewlines)
        let base = normalizedBaseURL
        if isConnected, !base.isEmpty {
            var comps = URLComponents(string: "\(base)/minimax_api/model_hub/search")
            var qItems = [
                URLQueryItem(name: "source", value: "huggingface"),
                URLQueryItem(name: "category", value: cat),
                URLQueryItem(name: "limit", value: "12"),
                URLQueryItem(name: "force_refresh", value: forceRefresh ? "true" : "false"),
                URLQueryItem(name: "search_query", value: sq),
                URLQueryItem(name: "target_vram_gb", value: String(format: "%.1f", targetVram))
            ]
            if !ep.isEmpty {
                qItems.append(URLQueryItem(name: "hf_endpoint", value: ep))
            }
            comps?.queryItems = qItems
            if let url = comps?.url, var req = try? adminRequest(url) {
                req.timeoutInterval = 14
                if !tok.isEmpty {
                    req.setValue(tok, forHTTPHeaderField: "X-Hub-Token")
                }
                if let (data, resp) = try? await adminSession.data(for: req),
                   (resp as? HTTPURLResponse)?.statusCode == 200,
                   let dec = try? JSONDecoder().decode(HFTrendingAPIResponse.self, from: data),
                   let models = dec.models, !models.isEmpty {
                    guard hubSearchSeq == seq else { return }
                    trendingHFModels = models
                    return
                }
            }
        }

        let expandQS = "&expand[]=safetensors&expand[]=gguf&expand[]=likes&expand[]=downloads&expand[]=pipeline_tag&expand[]=tags&expand[]=gated"
        let encodedSQ = sq.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? ""
        let searchQS = encodedSQ.isEmpty ? "" : "&search=\(encodedSQ)"

        let queryPaths: [String]
        switch cat {
        case "gguf":
            queryPaths = ["/api/models?sort=trendingScore&direction=-1&filter=gguf&limit=20\(searchQS)\(expandQS)"]
        case "llm":
            if sq.isEmpty {
                queryPaths = [
                    "/api/models?sort=trendingScore&direction=-1&pipeline_tag=text-generation&limit=18\(expandQS)",
                    "/api/models?sort=trendingScore&direction=-1&pipeline_tag=image-text-to-text&limit=10\(expandQS)"
                ]
            } else {
                queryPaths = ["/api/models?sort=trendingScore&direction=-1&pipeline_tag=text-generation&limit=20\(searchQS)\(expandQS)"]
            }
        case "image_video":
            queryPaths = [
                "/api/models?sort=trendingScore&direction=-1&pipeline_tag=text-to-image&limit=12\(searchQS)\(expandQS)",
                "/api/models?sort=trendingScore&direction=-1&pipeline_tag=image-to-video&limit=10\(searchQS)\(expandQS)"
            ]
        default:
            queryPaths = ["/api/models?sort=trendingScore&direction=-1&limit=22\(searchQS)\(expandQS)"]
        }

        var parsed: [HFTrendingModelItem] = []
        var seen = Set<String>()

        let customHost = ep.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        var hfHostEntries: [(host: String, allowAuth: Bool)] = []
        if customHost.hasPrefix("https://"),
           let parsedCustom = URL(string: customHost),
           let h = parsedCustom.host?.lowercased(),
           !h.isEmpty, h != "localhost", !h.hasPrefix("127."), !h.hasPrefix("169.254."), h != "::1" {
            hfHostEntries.append((customHost, true))
        }
        if !hfHostEntries.contains(where: { $0.host == "https://huggingface.co" }) {
            hfHostEntries.append(("https://huggingface.co", true))
        }
        if !hfHostEntries.contains(where: { $0.host == "https://hf-mirror.com" }) {
            hfHostEntries.append(("https://hf-mirror.com", false))
        }

        for qpath in queryPaths {
            var rawArr: [[String: Any]]? = nil
            for entry in hfHostEntries {
                guard let url = URL(string: "\(entry.host)\(qpath)") else { continue }
                var req = URLRequest(url: url)
                req.timeoutInterval = 10
                req.setValue("EpochDesk-macOS/0.1.0", forHTTPHeaderField: "User-Agent")
                if !tok.isEmpty && entry.allowAuth {
                    req.setValue("Bearer \(tok)", forHTTPHeaderField: "Authorization")
                }
                if let (data, resp) = try? await URLSession.shared.data(for: req),
                   let http = resp as? HTTPURLResponse {
                    if http.statusCode == 200,
                       let arr = (try? JSONSerialization.jsonObject(with: data)) as? [[String: Any]] {
                        rawArr = arr
                        break
                    }
                    if [401, 403, 404].contains(http.statusCode) {
                        break
                    }
                }
            }
            guard hubSearchSeq == seq else { return }
            guard let arr = rawArr else { continue }
            for obj in arr {
                let rid = ((obj["id"] as? String) ?? (obj["modelId"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                guard rid.contains("/"), !seen.contains(rid) else { continue }
                seen.insert(rid)
                let ridLow = rid.lowercased()
                let ptag = ((obj["pipeline_tag"] as? String) ?? "").lowercased()
                let tags = ((obj["tags"] as? [String]) ?? []).map { $0.lowercased() }
                let isGGUF = ridLow.contains("gguf") || tags.contains("gguf")
                let gatedVal = obj["gated"]
                let isGated: Bool = {
                    if let b = gatedVal as? Bool { return b }
                    if let s = gatedVal as? String {
                        let sl = s.lowercased()
                        return !sl.isEmpty && sl != "false" && sl != "0" && sl != "none"
                    }
                    return false
                }()
                if sq.isEmpty && cat == "all" && !isGGUF {
                    if UNSUPPORTED_HF_PIPELINE_TAGS.contains(ptag) { continue }
                    if !ptag.isEmpty && !SUPPORTED_TRENDING_PIPELINE_TAGS.contains(ptag) { continue }
                    if ptag.isEmpty && !tags.contains("transformers") && !tags.contains("diffusers") && !tags.contains("text-generation") {
                        continue
                    }
                }
                let modality: String
                if ptag.contains("video") || tags.contains("text-to-video") || tags.contains("image-to-video") {
                    modality = "video_audio"
                } else if ptag.contains("text-to-image") || ptag.contains("image-to-image") || (tags.contains("diffusers") && !isGGUF) {
                    modality = "image"
                } else {
                    modality = "llm_vlm"
                }
                let shortName = rid.split(separator: "/").last.map(String.init) ?? rid
                let sizing = analyzeHFModelSizing(obj, repoId: rid, isGGUF: isGGUF)
                let fit = classifyVramFit(estVramGB: sizing.estVramGb, targetVramGB: targetVram)
                parsed.append(HFTrendingModelItem(
                    repo_id: rid,
                    name: shortName,
                    pipeline_tag: ptag.isEmpty ? (isGGUF ? "gguf" : "text-generation") : ptag,
                    modality: modality,
                    is_gguf: isGGUF,
                    is_gated: isGated,
                    suggested_pattern: isGGUF ? "*Q4_K_M*.gguf" : "",
                    likes: (obj["likes"] as? Int) ?? 0,
                    downloads: (obj["downloads"] as? Int) ?? 0,
                    param_count: sizing.paramCount,
                    param_label: sizing.paramLabel,
                    est_vram_gb: sizing.estVramGb,
                    deploy_status: fit.status,
                    deploy_label_zh: fit.zh,
                    deploy_label_en: fit.en,
                    source: "huggingface"
                ))
                if parsed.count >= 12 { break }
            }
            if parsed.count >= 12 { break }
        }
        guard hubSearchSeq == seq else { return }
        if !parsed.isEmpty || !sq.isEmpty {
            trendingHFModels = parsed
        }
    }

    func fetchHFModelDetail(repoId: String, requestSeq: Int? = nil) async {
        let seq: Int
        if let passed = requestSeq {
            seq = passed
        } else {
            hubDetailSeq += 1
            seq = hubDetailSeq
        }
        let cleanId = normalizeHFRepoId(repoId)
        guard cleanId.contains("/") else { return }
        activeHubDetailSource = .huggingface
        activeHubDetailRepoId = cleanId
        activeHFModelDetail = nil
        showHFModelDetailOverlay = true
        isLoadingHFModelDetail = true
        defer {
            if hubDetailSeq == seq {
                isLoadingHFModelDetail = false
            }
        }

        let targetVram = activeTargetVRAMGB
        let ep = hfMirrorURL.trimmingCharacters(in: .whitespacesAndNewlines)
        let base = normalizedBaseURL
        let tok = hfToken.trimmingCharacters(in: .whitespacesAndNewlines)
        if isConnected, !base.isEmpty {
            var comps = URLComponents(string: "\(base)/minimax_api/model_hub/detail")
            var qItems = [
                URLQueryItem(name: "source", value: "huggingface"),
                URLQueryItem(name: "repo_id", value: cleanId),
                URLQueryItem(name: "target_vram_gb", value: String(format: "%.1f", targetVram))
            ]
            if !ep.isEmpty {
                qItems.append(URLQueryItem(name: "hf_endpoint", value: ep))
            }
            comps?.queryItems = qItems
            if let url = comps?.url, var req = try? adminRequest(url) {
                req.timeoutInterval = 14
                if !tok.isEmpty {
                    req.setValue(tok, forHTTPHeaderField: "X-Hub-Token")
                }
                if let (data, resp) = try? await adminSession.data(for: req),
                   (resp as? HTTPURLResponse)?.statusCode == 200,
                   var dec = try? JSONDecoder().decode(HFModelDetailInfo.self, from: data),
                   dec.ok == true {
                    dec.readme_excerpt = cleanHFReadmeExcerpt(dec.readme_excerpt)
                    guard hubDetailSeq == seq else { return }
                    activeHFModelDetail = dec
                    return
                }
            }
        }

        // Offline / direct HuggingFace API fallback
        let customDetailHost = ep.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        var detailHostEntries: [(host: String, allowAuth: Bool)] = []
        if customDetailHost.hasPrefix("https://"),
           let parsedCustom = URL(string: customDetailHost),
           let h = parsedCustom.host?.lowercased(),
           !h.isEmpty, h != "localhost", !h.hasPrefix("127."), !h.hasPrefix("169.254."), h != "::1" {
            detailHostEntries.append((customDetailHost, true))
        }
        if !detailHostEntries.contains(where: { $0.host == "https://huggingface.co" }) {
            detailHostEntries.append(("https://huggingface.co", true))
        }
        if !detailHostEntries.contains(where: { $0.host == "https://hf-mirror.com" }) {
            detailHostEntries.append(("https://hf-mirror.com", false))
        }
        var metaObj: [String: Any]? = nil
        for entry in detailHostEntries {
            guard let url = URL(string: "\(entry.host)/api/models/\(cleanId)?blobs=true") else { continue }
            var req = URLRequest(url: url)
            req.timeoutInterval = 12
            req.setValue("EpochDesk-macOS/0.1.0", forHTTPHeaderField: "User-Agent")
            if !tok.isEmpty && entry.allowAuth {
                req.setValue("Bearer \(tok)", forHTTPHeaderField: "Authorization")
            }
            if let (data, resp) = try? await URLSession.shared.data(for: req),
               let http = resp as? HTTPURLResponse {
                if http.statusCode == 200,
                   let dict = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] {
                    metaObj = dict
                    break
                }
                if [401, 403, 404].contains(http.statusCode) {
                    break
                }
            }
        }
        guard hubDetailSeq == seq else { return }
        guard let meta = metaObj else { return }

        let rid = ((meta["id"] as? String) ?? (meta["modelId"] as? String) ?? cleanId).trimmingCharacters(in: .whitespacesAndNewlines)
        let ridLow = rid.lowercased()
        let ptag = ((meta["pipeline_tag"] as? String) ?? "").lowercased()
        let tags = ((meta["tags"] as? [String]) ?? []).map { $0.lowercased() }
        let ggufDict = meta["gguf"] as? [String: Any]
        let isGGUF = ridLow.contains("gguf") || tags.contains("gguf") || (ggufDict != nil && !(ggufDict?.isEmpty ?? true))
        let gatedVal = meta["gated"]
        let isGated: Bool = {
            if let b = gatedVal as? Bool { return b }
            if let s = gatedVal as? String {
                let sl = s.lowercased()
                return !sl.isEmpty && sl != "false" && sl != "0" && sl != "none"
            }
            return false
        }()
        let modality: String
        if ptag.contains("video") || tags.contains("text-to-video") || tags.contains("image-to-video") {
            modality = "video_audio"
        } else if ptag.contains("text-to-image") || ptag.contains("image-to-image") || (tags.contains("diffusers") && !isGGUF) {
            modality = "image"
        } else {
            modality = "llm_vlm"
        }
        let cardData = meta["cardData"] as? [String: Any]
        let configData = meta["config"] as? [String: Any]

        var lic = (cardData?["license"] as? String) ?? ""
        if lic.isEmpty, let licArr = cardData?["license"] as? [String] {
            lic = licArr.joined(separator: ", ")
        }
        if lic.isEmpty { lic = L("未标注 (见模型页)", "Unspecified") }

        var baseModel = (cardData?["base_model"] as? String) ?? ""
        if baseModel.isEmpty, let bmArr = cardData?["base_model"] as? [String] {
            baseModel = bmArr.prefix(2).joined(separator: ", ")
        }

        var archStr = ""
        if let archs = configData?["architectures"] as? [String], let first = archs.first {
            archStr = first
        } else if let gArch = ggufDict?["architecture"] as? String {
            archStr = gArch
        } else if let mType = configData?["model_type"] as? String {
            archStr = mType
        }
        let ctxLen = (ggufDict?["context_length"] as? NSNumber)?.intValue ?? 0
        let langs: [String] = {
            if let arr = cardData?["language"] as? [String] { return Array(arr.prefix(8)) }
            if let s = cardData?["language"] as? String { return [s] }
            return []
        }()
        let usedStorageBytes = (meta["usedStorage"] as? NSNumber)?.doubleValue ?? 0.0
        let usedStorageGb = usedStorageBytes > 0 ? ((usedStorageBytes / 1_073_741_824.0) * 100).rounded() / 100 : 0.0

        var weightFiles: [HFModelWeightFileItem] = []
        var totalWeightFilesGb: Double = 0.0
        if let sibs = meta["siblings"] as? [[String: Any]] {
            for sib in sibs {
                let fname = ((sib["rfilename"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let fl = fname.lowercased()
                guard fl.hasSuffix(".gguf") || fl.hasSuffix(".safetensors") || fl.hasSuffix(".bin") || fl.hasSuffix(".pth") else { continue }
                let lfs = sib["lfs"] as? [String: Any]
                let fBytes = (sib["size"] as? NSNumber)?.doubleValue ?? (lfs?["size"] as? NSNumber)?.doubleValue ?? 0.0
                let sizeGb = fBytes > 0 ? ((fBytes / 1_073_741_824.0) * 100).rounded() / 100 : 0.0
                totalWeightFilesGb += sizeGb
                let vramNeed = sizeGb > 0 ? ((sizeGb * 1.12 + 1.0) * 10).rounded() / 10 : 0.0
                let fit = classifyVramFit(estVramGB: vramNeed, targetVramGB: targetVram)
                weightFiles.append(HFModelWeightFileItem(
                    filename: fname,
                    size_gb: sizeGb,
                    fit_status: fit.status,
                    fit_zh: fit.zh,
                    fit_en: fit.en
                ))
                if weightFiles.count >= 36 { break }
            }
        }

        let fallbackGb = (!isGGUF && totalWeightFilesGb > 0) ? totalWeightFilesGb : usedStorageGb
        let sizing = analyzeHFModelSizing(meta, repoId: rid, isGGUF: isGGUF, fallbackStorageGb: fallbackGb)
        let detailFit = classifyVramFit(estVramGB: sizing.estVramGb, targetVramGB: targetVram)

        var readmeExcerpt = ""
        for entry in detailHostEntries {
            guard let rURL = URL(string: "\(entry.host)/\(rid)/raw/main/README.md") else { continue }
            var rReq = URLRequest(url: rURL)
            rReq.timeoutInterval = 6
            rReq.setValue("EpochDesk-macOS/0.1.0", forHTTPHeaderField: "User-Agent")
            if !tok.isEmpty && entry.allowAuth {
                rReq.setValue("Bearer \(tok)", forHTTPHeaderField: "Authorization")
            }
            if let (rData, rResp) = try? await URLSession.shared.data(for: rReq),
               let http = rResp as? HTTPURLResponse {
                if http.statusCode == 200,
                   let rawMd = String(data: rData.prefix(32768), encoding: .utf8) {
                    readmeExcerpt = cleanHFReadmeExcerpt(rawMd)
                    if !readmeExcerpt.isEmpty { break }
                }
                if [401, 403, 404].contains(http.statusCode) {
                    break
                }
            }
        }

        guard hubDetailSeq == seq else { return }
        let shortName = rid.split(separator: "/").last.map(String.init) ?? rid
        let ownerName = (meta["author"] as? String) ?? (rid.split(separator: "/").first.map(String.init) ?? "")
        let lastMod = String(((meta["lastModified"] as? String) ?? "").prefix(10))

        activeHFModelDetail = HFModelDetailInfo(
            ok: true,
            source: "huggingface",
            repo_id: rid,
            name: shortName,
            author: ownerName,
            pipeline_tag: ptag.isEmpty ? (isGGUF ? "gguf" : "text-generation") : ptag,
            modality: modality,
            is_gguf: isGGUF,
            is_gated: isGated,
            license: lic,
            base_model: baseModel,
            architecture: archStr,
            context_length: ctxLen,
            languages: langs,
            likes: (meta["likes"] as? Int) ?? 0,
            downloads: (meta["downloads"] as? Int) ?? 0,
            last_modified: lastMod,
            used_storage_gb: usedStorageGb,
            param_count: sizing.paramCount,
            param_label: sizing.paramLabel,
            est_vram_gb: sizing.estVramGb,
            deploy_status: detailFit.status,
            deploy_label_zh: detailFit.zh,
            deploy_label_en: detailFit.en,
            weight_files: weightFiles,
            readme_excerpt: readmeExcerpt
        )
    }

    func registerCustomHFModel(autoDownload: Bool = false, source: ModelHubSource? = nil) async {
        let rawInput = customRepoInput.trimmingCharacters(in: .whitespacesAndNewlines)
        let effSource = detectEffectiveHubSource(for: rawInput, fallback: source ?? activeHubBrowseSource)
        let repo = effSource == .modelscope ? normalizeModelScopeRepoId(rawInput) : normalizeHFRepoId(rawInput)
        guard repo.contains("/"), repo.split(separator: "/").count == 2 else {
            customModelErrorMessage = L(
                "请输入合法的 \(effSource.displayName) 仓库地址（格式：作者/仓库名，如 Qwen/Qwen3-8B）",
                "Please enter a valid \(effSource.displayName) Repo ID (format: owner/repo)"
            )
            return
        }
        customModelErrorMessage = ""
        isRegisteringCustomModel = true
        defer { isRegisteringCustomModel = false }

        let inc = customIncludePatternInput.trimmingCharacters(in: .whitespacesAndNewlines)
        let customName = customDisplayNameInput.trimmingCharacters(in: .whitespacesAndNewlines)
        let modPref = customModalityInput

        if repo.lowercased() == "minimaxai/minimax-h3-image" && inc.isEmpty,
           let builtinSpec = OPEN_MODEL_CATALOG.first(where: { $0.id == "minimax_h3_image" }) {
            customModels.removeAll { $0.repoId.lowercased() == "minimaxai/minimax-h3-image" }
            savePersistedCustomModels()
            switchSelectedModel(builtinSpec)
            showAddCustomModelSheet = false
            customRepoInput = ""
            customIncludePatternInput = ""
            customDisplayNameInput = ""
            statusMessage = L(
                "已切换至内置专属引擎「MiniMax-H3-Image (33B · 4K)」（支持 6 步原生 4K ModularPipeline 与编码器零拷贝共享）！",
                "Switched to built-in dedicated engine 'MiniMax-H3-Image (33B · 4K)' (6-step native 4K ModularPipeline + shared encoder)!"
            )
            if autoDownload && isConnected {
                await startRemoteDownloadWeights()
            }
            return
        }

        let base = normalizedBaseURL
        if isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/custom_model/register") {
            do {
                var req = try adminRequest(url)
                req.httpMethod = "POST"
                req.timeoutInterval = 35
                req.setValue("application/json", forHTTPHeaderField: "Content-Type")
                req.httpBody = try JSONSerialization.data(withJSONObject: [
                    "repo_id": repo,
                    "include_pattern": inc,
                    "custom_name": customName,
                    "display_name": customName,
                    "modality": modPref,
                    "modality_hint": modPref,
                    "source": effSource.rawValue,
                    "hf_token": hfToken.trimmingCharacters(in: .whitespacesAndNewlines),
                    "ms_token": modelScopeToken.trimmingCharacters(in: .whitespacesAndNewlines),
                    "hf_endpoint": hfMirrorURL.trimmingCharacters(in: .whitespacesAndNewlines)
                ])
                let (data, _) = try await adminSession.data(for: req)
                let decoded = try JSONDecoder().decode(ColabStatusResponse.self, from: data)
                if decoded.action_ok == false {
                    let srvMsg = decoded.action_message ?? ""
                    if !srvMsg.contains("all_rfilenames") {
                        customModelErrorMessage = srvMsg.isEmpty ? L("无法解析该 HuggingFace 仓库", "Failed to resolve HuggingFace repository") : srvMsg
                        return
                    }
                } else {
                    applyStatusResponse(decoded)
                    if let reg = decoded.registered_model {
                        let spec = OpenModelSpec.fromCustomDTO(reg)
                        if let idx = customModels.firstIndex(where: { $0.id == spec.id }) {
                            customModels[idx] = spec
                        } else {
                            customModels.append(spec)
                        }
                        savePersistedCustomModels()
                        switchSelectedModel(spec)
                    }
                    if let am = decoded.action_message, !am.isEmpty {
                        statusMessage = am
                    }
                    showAddCustomModelSheet = false
                    customRepoInput = ""
                    customIncludePatternInput = ""
                    customDisplayNameInput = ""
                    if autoDownload {
                        await startRemoteDownloadWeights()
                    }
                    return
                }
            } catch {
                // 若远端旧版或网络波动，回退为本地先注册
            }
        }

        let slugBase = (repo + (inc.isEmpty ? "" : "_\(inc)"))
            .lowercased()
            .replacingOccurrences(of: "[^a-z0-9]+", with: "_", options: .regularExpression)
            .trimmingCharacters(in: CharacterSet(charactersIn: "_"))
        let modelId = "custom_" + String(slugBase.prefix(40))
        let resolvedMod: String
        if modPref == "auto" {
            let lower = (repo + " " + inc).lowercased()
            if lower.contains("flux") || lower.contains("image") || lower.contains("sdxl") || lower.contains("z-image") {
                resolvedMod = "image"
            } else if lower.contains("video") || lower.contains("wan") || lower.contains("ltx") || lower.contains("minimax") || lower.contains("hunyuan") {
                resolvedMod = "video_audio"
            } else {
                resolvedMod = "llm_vlm"
            }
        } else {
            resolvedMod = modPref
        }
        let repoShort = String(repo.split(separator: "/").last ?? Substring(repo))
        let finalName = customName.isEmpty ? (inc.isEmpty ? repoShort : "\(repoShort) (\(inc))") : customName
        let archGuess = (repo.lowercased().contains("gguf") || inc.lowercased().contains(".gguf")) ? "gguf" : (resolvedMod == "image" ? "diffusers_image" : "transformers")
        let dto = CustomHFModelDTO(
            id: modelId,
            name: finalName,
            repo_id: repo,
            include_pattern: inc,
            modality: resolvedMod,
            pipeline_arch: archGuess,
            category: "自定义 \(effSource.displayName) 仓库 (\(repo))",
            approx_size_gb: 0.0,
            is_custom: true,
            source: effSource.rawValue
        )
        let spec = OpenModelSpec.fromCustomDTO(dto)
        if let idx = customModels.firstIndex(where: { $0.id == spec.id }) {
            customModels[idx] = spec
        } else {
            customModels.append(spec)
        }
        savePersistedCustomModels()
        switchSelectedModel(spec)
        showAddCustomModelSheet = false
        customRepoInput = ""
        customIncludePatternInput = ""
        customDisplayNameInput = ""
        statusMessage = L(
            "已添加自定义模型「\(finalName)」(\(effSource.shortTag): \(repo))，可在模型中心一键拉取至 Colab/云盘或 SSH。",
            "Added custom model '\(finalName)' (\(effSource.shortTag): \(repo)). Pull to Colab/Drive or SSH from Model Hub."
        )
        appendLocalLog(
            source: .modelHub,
            level: .success,
            message: L("新增模型 [\(effSource.shortTag)] \(finalName) (\(repo))", "Added [\(effSource.shortTag)] \(finalName) (\(repo))")
        )
    }

    func removeCustomHFModel(_ spec: OpenModelSpec) async {
        guard spec.isCustom else { return }
        customModels.removeAll { $0.id == spec.id }
        savePersistedCustomModels()
        if selectedModelId == spec.id {
            switchSelectedModel(OPEN_MODEL_CATALOG[0])
        }
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/custom_model/remove") else { return }
        do {
            var req = try adminRequest(url)
            req.httpMethod = "POST"
            req.timeoutInterval = 20
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: [
                "model_id": spec.id,
                "delete_weights": false
            ])
            let (data, _) = try await adminSession.data(for: req)
            let decoded = try JSONDecoder().decode(ColabStatusResponse.self, from: data)
            applyStatusResponse(decoded)
        } catch {}
    }

    func startRemoteComfyUI(forceRestart: Bool = false, autoOpenBrowser: Bool = true) async {
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/comfyui/start") else {
            statusMessage = L(
                "请先唤醒或连接云端 G4 实例后再启动 ComfyUI。",
                "Please wake or connect to a cloud G4 instance before starting ComfyUI."
            )
            return
        }
        comfyStarting = true
        comfyProgress = 0.04
        let tip = forceRestart
            ? L("正在重启云端 ComfyUI 并重新加载自定义节点...", "Restarting cloud ComfyUI & reloading custom nodes...")
            : L("正在部署云端 ComfyUI 并挂载 Google Drive 持久化软链...", "Deploying cloud ComfyUI & mounting Google Drive persistence symlinks...")
        comfyStatusMessage = tip
        statusMessage = tip

        do {
            var req = try adminRequest(url)
            req.httpMethod = "POST"
            req.timeoutInterval = 30
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: [
                "unload_existing": comfyUnloadOthersOnStart,
                "force_restart": forceRestart
            ])
            let (data, _) = try await adminSession.data(for: req)
            let decoded = try JSONDecoder().decode(ColabStatusResponse.self, from: data)
            applyStatusResponse(decoded)

            // 持续轮询直到启动完成并拿到 trycloudflare 公网画布地址
            for _ in 0..<180 {
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                await checkColabStatus(silent: true)
                statusMessage = comfyStatusMessage
                if comfyRunning && !comfyPublicURL.isEmpty && !comfyStarting {
                    statusMessage = L(
                        "ComfyUI 全屏节点工作台已就绪！正在为您在浏览器中打开画布...",
                        "ComfyUI fullscreen node canvas is ready! Opening in your browser..."
                    )
                    if autoOpenBrowser {
                        openComfyUIInBrowser()
                    }
                    return
                }
                if !comfyStarting && !comfyRunning {
                    break
                }
            }
        } catch {
            comfyStarting = false
            statusMessage = L(
                "启动 ComfyUI 请求失败: \(error.localizedDescription)",
                "Failed to start ComfyUI: \(error.localizedDescription)"
            )
        }
    }

    func stopRemoteComfyUI() async {
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/comfyui/stop") else { return }
        statusMessage = L(
            "正在同步自定义节点与工作流到 Google Drive 并停止 ComfyUI...",
            "Syncing custom nodes & workflows to Google Drive and stopping ComfyUI..."
        )
        do {
            var req = try adminRequest(url)
            req.httpMethod = "POST"
            req.timeoutInterval = 35
            let (data, _) = try await adminSession.data(for: req)
            let decoded = try JSONDecoder().decode(ColabStatusResponse.self, from: data)
            applyStatusResponse(decoded)
            statusMessage = comfyStatusMessage
        } catch {
            statusMessage = L(
                "停止 ComfyUI 失败: \(error.localizedDescription)",
                "Failed to stop ComfyUI: \(error.localizedDescription)"
            )
        }
    }

    func freeRemoteComfyUIVRAM() async {
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/comfyui/free_vram") else { return }
        do {
            var req = try adminRequest(url)
            req.httpMethod = "POST"
            req.timeoutInterval = 20
            let (data, _) = try await adminSession.data(for: req)
            let decoded = try JSONDecoder().decode(ColabStatusResponse.self, from: data)
            applyStatusResponse(decoded)
            if let am = decoded.action_message, !am.isEmpty {
                statusMessage = am
            }
        } catch {}
    }

    func syncRemoteComfyUIToDrive() async {
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/comfyui/sync_drive") else { return }
        comfySyncingDrive = true
        statusMessage = L(
            "正在将 ComfyUI 自定义节点、模型与工作流同步至 Google Drive...",
            "Syncing ComfyUI custom nodes, models & workflows to Google Drive..."
        )
        do {
            var req = try adminRequest(url)
            req.httpMethod = "POST"
            req.timeoutInterval = 90
            let (data, _) = try await adminSession.data(for: req)
            let decoded = try JSONDecoder().decode(ColabStatusResponse.self, from: data)
            applyStatusResponse(decoded)
            if let am = decoded.action_message, !am.isEmpty {
                statusMessage = am
            }
        } catch {
            comfySyncingDrive = false
            statusMessage = L(
                "同步至 Google Drive 失败: \(error.localizedDescription)",
                "Failed to sync to Google Drive: \(error.localizedDescription)"
            )
        }
    }

    func startComfyWeightDownload() async {
        let src = comfyWeightSourceInput.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !src.isEmpty else {
            statusMessage = L(
                "请先粘贴 HuggingFace 模型直链、下载 URL 或 仓库 ID",
                "Please paste a Hugging Face direct link, download URL, or repo ID first"
            )
            return
        }
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/comfyui/download_weight") else {
            statusMessage = L("请先连接 Colab 实例后再下载权重", "Please connect to a Colab instance before downloading weights")
            return
        }
        comfyDownloadingWeight = true
        comfyProgress = 0.05
        statusMessage = L(
            "正在通过云端 8 线程通道下载权重至 ComfyUI/models/\(comfyWeightSubfolder)...",
            "Downloading weights via 8-thread cloud channel to ComfyUI/models/\(comfyWeightSubfolder)..."
        )
        do {
            var req = try adminRequest(url)
            req.httpMethod = "POST"
            req.timeoutInterval = 25
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: [
                "url_or_repo": src,
                "filename": comfyWeightFilenameInput.trimmingCharacters(in: .whitespacesAndNewlines),
                "subfolder": comfyWeightSubfolder,
                "hf_token": hfToken.trimmingCharacters(in: .whitespacesAndNewlines)
            ])
            let (data, _) = try await adminSession.data(for: req)
            let decoded = try JSONDecoder().decode(ColabStatusResponse.self, from: data)
            applyStatusResponse(decoded)

            while comfyDownloadingWeight {
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                await checkColabStatus(silent: true)
                statusMessage = comfyStatusMessage
            }
        } catch {
            comfyDownloadingWeight = false
            statusMessage = L(
                "提交权重下载失败: \(error.localizedDescription)",
                "Failed to start weight download: \(error.localizedDescription)"
            )
        }
    }

    func installComfyPresetPack(_ pack: ComfyPresetPackItem, openWhenReady: Bool = true) async {
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/comfyui/install_pack") else {
            statusMessage = L(
                "请先在左侧唤醒或连接云端 G4 实例后再一键配齐工作流包。",
                "Please wake or connect to a cloud G4 instance on the left before installing a workflow pack."
            )
            return
        }
        comfyDownloadingWeight = true
        comfyInstallingPackId = pack.id
        comfyProgress = 0.04
        let tip = L(
            "正在为您一键配齐「\(pack.localizedTitle)」模型权重与全中文工作流...",
            "Installing models & workflow templates for \"\(pack.localizedTitle)\"..."
        )
        comfyStatusMessage = tip
        statusMessage = tip

        do {
            var req = try adminRequest(url)
            req.httpMethod = "POST"
            req.timeoutInterval = 30
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: [
                "pack_id": pack.id,
                "auto_start": true,
                "hf_token": hfToken.trimmingCharacters(in: .whitespacesAndNewlines)
            ])
            let (data, resp) = try await adminSession.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if code == 404 {
                comfyDownloadingWeight = false
                comfyInstallingPackId = ""
                let upgradeTip = L(
                    "当前云端实例仍在运行旧版服务，请点左侧「唤醒实例并部署」热更新服务端（不会释放现有 G4 实例与画布），随后即可一键配齐工作流！",
                    "The cloud instance is running an older server version. Click 'Wake & Deploy' on the left to hot-update app.py without releasing your G4 VM, then install the pack!"
                )
                comfyStatusMessage = upgradeTip
                statusMessage = upgradeTip
                return
            }
            let decoded = try JSONDecoder().decode(ColabStatusResponse.self, from: data)
            applyStatusResponse(decoded)

            for _ in 0..<600 {
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                await checkColabStatus(silent: true)
                statusMessage = comfyStatusMessage
                if !comfyDownloadingWeight && comfyInstallingPackId.isEmpty && !comfyStarting {
                    break
                }
            }
            if openWhenReady && comfyRunning && !comfyPublicURL.isEmpty {
                openComfyUIInBrowser()
            }
        } catch {
            comfyDownloadingWeight = false
            comfyInstallingPackId = ""
            statusMessage = L(
                "一键配齐预置工作流包失败: \(error.localizedDescription)",
                "Failed to install preset workflow pack: \(error.localizedDescription)"
            )
        }
    }

    func downloadComfyOutputToMac(_ item: ComfyOutputMediaItem) async {
        let base = normalizedBaseURL
        let encodedRel = item.rel_path
            .split(separator: "/")
            .map { $0.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? String($0) }
            .joined(separator: "/")
        guard !base.isEmpty, let url = URL(string: "\(base)/minimax_api/comfyui/output_media/\(encodedRel)") else { return }
        comfyPullingOutputRelPath = item.rel_path
        statusMessage = L(
            "正在从 ComfyUI 云端输出目录拉取 \(item.filename) 到本地 Mac...",
            "Pulling \(item.filename) from ComfyUI cloud output folder to Mac..."
        )
        defer { comfyPullingOutputRelPath = nil }
        do {
            let (tmpURL, resp) = try await adminSession.download(for: adminRequest(url))
            guard (resp as? HTTPURLResponse)?.statusCode == 200 else {
                statusMessage = L(
                    "拉取成片失败: 云端文件不存在或尚未写入完成",
                    "Failed to pull output: remote file does not exist or is still being written"
                )
                return
            }
            let safeName = "comfy_" + (item.filename as NSString).lastPathComponent
            let dstURL = localSaveDir.appendingPathComponent(safeName)
            if FileManager.default.fileExists(atPath: dstURL.path) {
                try? FileManager.default.removeItem(at: dstURL)
            }
            try FileManager.default.moveItem(at: tmpURL, to: dstURL)
            refreshLocalMedia()
            let ext = dstURL.pathExtension.lowercased()
            currentMediaURL = dstURL
            if ["png", "jpg", "jpeg", "webp", "gif"].contains(ext), let img = NSImage(contentsOf: dstURL) {
                player?.pause()
                player = nil
                currentPreviewImage = img
            } else {
                currentPreviewImage = nil
                player = AVPlayer(url: dstURL)
                player?.play()
            }
            statusMessage = L(
                "已将 ComfyUI 成片保存至本地目录: \(dstURL.lastPathComponent)",
                "Saved ComfyUI output to local folder: \(dstURL.lastPathComponent)"
            )
        } catch {
            statusMessage = L(
                "下载 ComfyUI 成片失败: \(error.localizedDescription)",
                "Failed to download ComfyUI output: \(error.localizedDescription)"
            )
        }
    }

    func regenerateApiKey() {
        apiAccessKey = "sk-colab-" + UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(20).lowercased()
        Task { await syncApiKeyToColab() }
    }

    func syncApiKeyToColab(initializeOnly: Bool = false) async {
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/config_api_key") else { return }
        let payloadKey = apiAccessKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !payloadKey.isEmpty else { return }
        do {
            var req = try adminRequest(url)
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: ["api_key": payloadKey, "initialize_only": initializeOnly])
            let (data, _) = try await adminSession.data(for: req)
            let decoded = try JSONDecoder().decode(ColabStatusResponse.self, from: data)
            remoteApiKeySynced = true
            applyStatusResponse(decoded)
        } catch {}
    }

    func syncContextLengthToColab(announce: Bool = false) async {
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty, let url = URL(string: "\(base)/minimax_api/config_context") else { return }
        let targetTokens = contextLengthTokens
        do {
            var req = try adminRequest(url)
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: ["context_length": targetTokens])
            let (data, _) = try await adminSession.data(for: req)
            let decoded = try JSONDecoder().decode(ColabStatusResponse.self, from: data)
            remoteContextSynced = true
            applyStatusResponse(decoded)
            if announce, let msg = decoded.task_message, !msg.isEmpty {
                statusMessage = msg
            }
        } catch {}
    }

}
