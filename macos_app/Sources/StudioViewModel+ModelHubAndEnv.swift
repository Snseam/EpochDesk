import SwiftUI
import AppKit
import Darwin

// MARK: - StudioViewModel 扩展：Activity Rail、结构化运行日志、可配置环境探测、HF+魔搭双源模型中心与 SSH 多引擎部署

extension StudioViewModel {
    // MARK: - 左侧 Rail & Drawer & 工作区模式

    func selectRailTab(_ tab: LeftRailTab, allowCollapse: Bool = false) {
        if allowCollapse && isLeftDrawerVisible && activeRailTab == tab {
            isLeftDrawerVisible = false
            return
        }
        activeRailTab = tab
        isLeftDrawerVisible = true
        if tab == .colab {
            computeBackend = .colab
            modelDeployTarget = .colab
        } else if tab == .ssh {
            computeBackend = .ssh
            modelDeployTarget = .ssh
            if sshHosts.isEmpty {
                Task { await refreshSSHHosts() }
            }
        } else if tab == .modelHub {
            modelDeployTarget = (computeBackend == .ssh) ? .ssh : .colab
            if modelDeployTarget == .ssh && sshConnected && sshLocalModels.isEmpty {
                Task { await refreshSSHLocalModels() }
            }
        } else if tab == .monitor {
            if sshHosts.isEmpty {
                Task { await refreshSSHHosts() }
            }
        }
    }

    func toggleLeftDrawer() {
        withAnimation(.easeInOut(duration: 0.16)) {
            isLeftDrawerVisible.toggle()
        }
    }

    func toggleWorkspaceMode() {
        centerWorkspaceMode = (centerWorkspaceMode == .research) ? .creative : .research
        appendLocalLog(
            source: .system,
            level: .info,
            message: centerWorkspaceMode == .research
                ? L("工作区已切换至：科研驾驶舱", "Workspace switched to: Research Cockpit")
                : L("工作区已切换至：创作模式", "Workspace switched to: Creative Studio")
        )
    }

    // MARK: - 结构化运行日志（本地事件流与 Colab 远端流严格分离，绝不覆盖）

    func appendLocalLog(source: LogSource, level: LogLevel? = nil, message: String) {
        let cleaned = stripEmoji(message).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty else { return }
        localLogEntries.append(ConsoleLogEntry(source: source, level: level, message: cleaned, isRemoteStream: false))
        if localLogEntries.count > 750 {
            localLogEntries = Array(localLogEntries.suffix(600))
        }
    }

    func syncRemoteColabConsoleLines(_ lines: [String]) {
        let cleaned = lines.map { stripEmoji($0) }.filter { !$0.trimmingCharacters(in: .whitespaces).isEmpty }
        lastRawRemoteColabLines = cleaned

        let visible: [String]
        if !clearedRemoteColabLines.isEmpty {
            if cleaned.count >= clearedRemoteColabLines.count
                && cleaned.prefix(clearedRemoteColabLines.count).elementsEqual(clearedRemoteColabLines) {
                visible = Array(cleaned.dropFirst(clearedRemoteColabLines.count))
            } else {
                clearedRemoteColabLines.removeAll()
                visible = cleaned
            }
        } else {
            visible = cleaned
        }

        guard visible != lastSyncedRemoteColabLines else { return }
        lastSyncedRemoteColabLines = visible

        var updated: [ConsoleLogEntry] = []
        updated.reserveCapacity(visible.count)
        let existing = remoteColabLogEntries
        // Detect ring-buffer shift (suffix of `existing` matches prefix of `visible`) to preserve SwiftUI row UUIDs.
        var shiftOffset = 0
        if !existing.isEmpty && !visible.isEmpty && existing[0].message != visible[0] {
            let maxShift = min(existing.count, 32)
            for s in 1..<maxShift {
                let overlap = min(existing.count - s, visible.count)
                if overlap >= 2 && existing[s].message == visible[0] {
                    var matched = true
                    let checkLen = min(overlap, 6)
                    for k in 1..<checkLen {
                        if existing[s + k].message != visible[k] {
                            matched = false
                            break
                        }
                    }
                    if matched {
                        shiftOffset = s
                        break
                    }
                }
            }
        }
        var prefixMatches = true
        for (idx, line) in visible.enumerated() {
            let srcIdx = idx + shiftOffset
            if prefixMatches && srcIdx < existing.count && existing[srcIdx].message == line {
                updated.append(existing[srcIdx])
            } else {
                prefixMatches = false
                updated.append(
                    ConsoleLogEntry(
                        timestamp: "",
                        source: .colab,
                        level: LogLevel.infer(from: line),
                        message: line,
                        isRemoteStream: true
                    )
                )
            }
        }
        remoteColabLogEntries = updated
    }

    func clearAllConsoleLogs() {
        clearedRemoteColabLines = lastRawRemoteColabLines
        localLogEntries.removeAll()
        remoteColabLogEntries.removeAll()
        lastSyncedRemoteColabLines.removeAll()
        isSynchronizingLegacyConsole = true
        liveConsoleLines.removeAll()
        syncedLegacyConsoleCount = 0
        isSynchronizingLegacyConsole = false
    }

    var combinedConsoleEntries: [ConsoleLogEntry] {
        localLogEntries + remoteColabLogEntries
    }

    var exportAllLogsPlainText: String {
        combinedConsoleEntries.map { $0.plainExportLine }.joined(separator: "\n")
    }

    func recordBootChecklistLogs() {
        guard !didRecordInitialBootLogs else { return }
        didRecordInitialBootLogs = true
        let modeText = centerWorkspaceMode == .research
            ? L("科研驾驶舱", "Research Cockpit")
            : L("创作模式", "Creative Studio")
        appendLocalLog(
            source: .system,
            level: .info,
            message: L(
                "EpochDesk 启动 · 工作区: \(modeText) · 默认机型: \(wakeGPUChoice)",
                "EpochDesk started · Mode: \(modeText) · Default GPU: \(wakeGPUChoice)"
            )
        )
    }

    var contextAwareBannerText: String {
        if isQueuingColab {
            let target = colabQueueTargetGPU.isEmpty ? wakeGPUChoice : colabQueueTargetGPU
            if colabQueueBlockedBy412 {
                return L(
                    "⚠️ 排队 \(target) 受限于 HTTP 412 并发配额（第 \(colabQueueAttempt) 次 · \(colabQueueElapsedText)）",
                    "⚠️ Queue \(target) blocked by HTTP 412 quota (attempt #\(colabQueueAttempt) · \(colabQueueElapsedText))"
                )
            }
            if colabQueueState == "deploying" || colabQueueState == "acquired" {
                if colabQueueActiveDeployMode == "bare" {
                    return L(
                        "已抢到 \(target)，正在配置纯算力环境（\(colabQueueElapsedText)）...",
                        "Acquired \(target), preparing bare runtime (\(colabQueueElapsedText))..."
                    )
                }
                return L(
                    "已抢到 \(target)，正在部署云端服务（\(colabQueueElapsedText)）...",
                    "Acquired \(target), deploying cloud server (\(colabQueueElapsedText))..."
                )
            }
            return L(
                "单机型排队中：\(target)（第 \(colabQueueAttempt) 次 · \(colabQueueElapsedText)）",
                "Single-GPU Queue: \(target) (attempt #\(colabQueueAttempt) · \(colabQueueElapsedText))"
            )
        }
        if isWakingColab || isDownloadingWeights || isLoadingModel || isGenerating || comfyStarting || sshConnecting || sshModelDownloading || colabBareDownloading || sshServeLaunching {
            if sshModelDownloading {
                return L("正在向 SSH 主机 \(selectedSSHHostAlias) 后台拉取模型权重...", "Pulling model weights to SSH host \(selectedSSHHostAlias)...")
            }
            if colabBareDownloading {
                return L("正在将模型权重拉取至 Colab / Google Drive...", "Pulling model weights to Colab / Google Drive...")
            }
            if sshServeLaunching {
                return L("正在 SSH 主机上启动推理服务并建立端口映射...", "Launching remote model serving & port forward on SSH...")
            }
            return displayStatusMessage
        }

        // 若当前 statusMessage 不是旧版默认占位句且非空，展示最近的操作结果
        if !statusMessage.isEmpty && !Self.isDefaultReadyStatus(statusMessage) {
            return displayStatusMessage
        }

        if computeBackend == .ssh {
            let host = selectedSSHHostAlias.isEmpty ? L("未选择主机", "No host selected") : selectedSSHHostAlias
            if sshConnected {
                let gpuPart = sshGPUs.isEmpty ? L("无 GPU", "CPU") : L("\(sshGPUs.count) 卡在线", "\(sshGPUs.count) GPUs online")
                return L("SSH 在线 · \(host) · \(gpuPart)", "SSH Online · \(host) · \(gpuPart)")
            }
            return L("SSH 未连接 · \(host) · 可在左侧连接或配置主机", "SSH Disconnected · \(host) · Connect from the left drawer")
        } else {
            let spec = Self.wakeGPUSpecs[wakeGPUChoice] ?? wakeGPUChoice
            if isConnected {
                let driveTag = drivePersisted ? L(" · 云盘持久化", " · Drive Mounted") : ""
                return L("Colab 在线 · \(displayGpuName)\(driveTag)", "Colab Online · \(displayGpuName)\(driveTag)")
            }
            if cliLoggedIn {
                return L(
                    "Colab 就绪 · 已选 \(wakeGPUChoice) (\(spec)) · 余额 \(fmt(displayRemainingCU, 1)) CU",
                    "Colab Ready · \(wakeGPUChoice) (\(spec)) · Balance \(fmt(displayRemainingCU, 1)) CU"
                )
            }
            return L(
                "Colab 未绑定账号 · 点击左侧绑定 Google 账号，或切至 SSH 机器",
                "Colab unbound · Bind a Google account on the left or switch to SSH"
            )
        }
    }

    // MARK: - 可配置远端环境与库版本探测（仅按需探测，绝不拖慢轮询）

    var isColabEnvAvailable: Bool {
        isConnected || (cliLoggedIn && activeVMCount > 0)
    }

    var shouldAutoProbeEnv: Bool {
        showTopBarEnvBadges || showSidebarEnvCard || logEnvSummaryOnConnect
    }

    var activeBackendEnvInfo: RemoteEnvironmentInfo? {
        if computeBackend == .ssh {
            guard let env = sshEnvInfo, env.host == selectedSSHHostAlias else { return nil }
            return env
        }
        return colabEnvInfo
    }

    var parsedCustomEnvPackages: [String] {
        customEnvPackages
            .split(whereSeparator: { $0 == "," || $0 == ";" || $0 == " " || $0 == "\n" })
            .map { String($0).trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
    }

    func refreshActiveBackendEnv(force: Bool = true) async {
        if computeBackend == .ssh {
            await probeSSHEnvironment(force: force)
        } else {
            await probeColabEnvironment(force: force)
        }
    }

    func probeColabEnvironment(force: Bool = false) async {
        if !force {
            guard shouldAutoProbeEnv else { return }
            if colabEnvInfo != nil || didAttemptColabEnvProbe { return }
        }
        guard isColabEnvAvailable else { return }
        didAttemptColabEnvProbe = true
        colabEnvSeq += 1
        let seq = colabEnvSeq
        isProbingColabEnv = true
        defer {
            if colabEnvSeq == seq {
                isProbingColabEnv = false
            }
        }

        let extras = parsedCustomEnvPackages.joined(separator: ",")
        let base = normalizedBaseURL
        if isConnected, !base.isEmpty {
            var comps = URLComponents(string: "\(base)/minimax_api/env_info")
            comps?.queryItems = [
                URLQueryItem(name: "refresh", value: force ? "1" : "0"),
                URLQueryItem(name: "extra_packages", value: extras)
            ]
            if let url = comps?.url, var req = try? adminRequest(url) {
                req.timeoutInterval = 15
                if let (data, resp) = try? await adminSession.data(for: req),
                   (resp as? HTTPURLResponse)?.statusCode == 200,
                   let decoded = try? JSONDecoder().decode(RemoteEnvironmentInfo.self, from: data),
                   decoded.ok == true {
                    guard colabEnvSeq == seq, isColabEnvAvailable else { return }
                    colabEnvInfo = decoded
                    maybeLogEnvSummary(decoded)
                    return
                }
            }
        }

        // Bare 模式 / 未跑 app.py 回退：通过 colab_bridge.py env 轻量探测
        if cliLoggedIn {
            var args = ["env"]
            if !extras.isEmpty {
                args += ["--extra-packages", extras]
            }
            if let out = await runColabBridgeCapture(args, timeoutSec: 30),
               let data = out.data(using: .utf8),
               let decoded = try? JSONDecoder().decode(RemoteEnvironmentInfo.self, from: data),
               decoded.ok == true {
                guard colabEnvSeq == seq, isColabEnvAvailable else { return }
                colabEnvInfo = decoded
                maybeLogEnvSummary(decoded)
            }
        }
    }

    func probeSSHEnvironment(force: Bool = false) async {
        let host = selectedSSHHostAlias.trimmingCharacters(in: .whitespacesAndNewlines)
        guard sshConnected, !host.isEmpty else { return }
        let targetConda = sshSelectedCondaEnv
        if !force && sshEnvInfo?.host == host && (sshEnvInfo?.conda_env ?? "") == targetConda {
            return
        }
        sshEnvSeq += 1
        let seq = sshEnvSeq
        isProbingSSHEnv = true
        defer {
            if sshEnvSeq == seq {
                isProbingSSHEnv = false
            }
        }

        var args = ["env", "--host", host]
        if !targetConda.isEmpty {
            args += ["--conda-env", targetConda]
        }
        let extras = parsedCustomEnvPackages.joined(separator: ",")
        if !extras.isEmpty {
            args += ["--extra-packages", extras]
        }
        let out = await runSSHBridgeCommand(args, timeoutSec: 25)
        guard sshEnvSeq == seq,
              sshConnected,
              selectedSSHHostAlias.trimmingCharacters(in: .whitespacesAndNewlines) == host else {
            return
        }
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(RemoteEnvironmentInfo.self, from: data),
              decoded.ok == true else {
            return
        }
        sshEnvInfo = decoded
        if let sdir = decoded.suggested_model_dir, !sdir.isEmpty,
           (sshModelDestDir.isEmpty || sshModelDestDir == Self.defaultSSHModelDestDir) {
            sshModelDestDir = sdir
        }
        maybeLogEnvSummary(decoded)
    }

    private func maybeLogEnvSummary(_ env: RemoteEnvironmentInfo) {
        guard logEnvSummaryOnConnect else { return }
        var parts: [String] = []
        if !env.effectiveCUDA.isEmpty { parts.append("CUDA \(env.effectiveCUDA)") }
        if let drv = env.driver_version, !drv.isEmpty { parts.append("Driver \(drv)") }
        if let py = env.python_version, !py.isEmpty { parts.append("Python \(py)") }
        if !env.torchVersion.isEmpty { parts.append("PyTorch \(env.torchVersion)") }
        if let engines = env.serving_engines, !engines.isEmpty {
            parts.append("Engines: \(engines.joined(separator: ","))")
        }
        guard !parts.isEmpty else { return }
        let src: LogSource = (env.backend == "ssh") ? .ssh : .colab
        appendLocalLog(source: src, level: .info, message: L("环境快照: ", "Env: ") + parts.joined(separator: " · "))
    }

    func formatEnvMarkdownSnapshot(_ env: RemoteEnvironmentInfo) -> String {
        var lines: [String] = []
        let target = env.backend == "ssh" ? "SSH (`\(env.host ?? selectedSSHHostAlias)`)" : "Google Colab (`\(displayGpuName)`)"
        lines.append("### EpochDesk Environment Snapshot — \(target)")
        if let os = env.os_name, !os.isEmpty {
            let cpuStr = (env.cpu_cores ?? 0) > 0 ? " (\(env.cpu_cores!) vCPU)" : ""
            lines.append("- **OS**: \(os)\(cpuStr)")
        }
        if let drv = env.driver_version, !drv.isEmpty {
            lines.append("- **NVIDIA Driver**: \(drv)")
        }
        var cudaParts: [String] = []
        if let v = env.torch_cuda, !v.isEmpty { cudaParts.append("PyTorch CUDA \(v)") }
        if let v = env.cuda_toolkit, !v.isEmpty { cudaParts.append("nvcc \(v)") }
        if let v = env.cuda_driver, !v.isEmpty { cudaParts.append("Driver CUDA \(v)") }
        if !cudaParts.isEmpty {
            lines.append("- **CUDA**: " + cudaParts.joined(separator: " / "))
        }
        if let cc = env.compute_cap, !cc.isEmpty {
            lines.append("- **Compute Capability**: sm_\(cc.replacingOccurrences(of: ".", with: "")) (BF16: \(env.supports_bf16 == true ? "Yes" : "No"), FP8: \(env.supports_fp8 == true ? "Yes" : "No"))")
        }
        if let py = env.python_version, !py.isEmpty {
            let conda = (env.conda_env?.isEmpty == false) ? " · conda: `\(env.conda_env!)`" : ""
            lines.append("- **Python**: \(py)\(conda)")
        }
        let allLibs = (env.core_libs ?? []) + (env.eco_libs ?? []) + (env.custom_libs ?? [])
        if !allLibs.isEmpty {
            lines.append("- **Libraries**: " + allLibs.map { "`\($0.name)==\($0.version)`" }.joined(separator: ", "))
        }
        if let engines = env.serving_engines, !engines.isEmpty {
            lines.append("- **Serving Engines**: " + engines.joined(separator: ", "))
        }
        return lines.joined(separator: "\n")
    }

    // MARK: - 双源模型中心（HuggingFace + 魔搭社区）检索、详情与跨端拉取/部署

    var activeTargetVRAMGB: Double {
        if modelDeployTarget == .ssh {
            guard sshConnected, !sshGPUs.isEmpty else { return 0.0 }
            let selected = sshSelectedGPUIndices.isEmpty
                ? sshGPUs
                : sshGPUs.filter { sshSelectedGPUIndices.contains($0.index) }
            let totalMB = selected.reduce(0.0) { $0 + ($1.vram_total_mb ?? 0.0) }
            return totalMB > 0 ? (totalMB / 1024.0) : 0.0
        }
        if isConnected, vramTotalGB > 0 { return vramTotalGB }
        switch wakeGPUChoice {
        case "G4": return 96.0
        case "H100", "A100": return 80.0
        case "L4": return 24.0
        case "T4": return 16.0
        default: return 0.0
        }
    }

    func detectEffectiveHubSource(for repoId: String, fallback: ModelHubSource) -> ModelHubSource {
        let low = repoId.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if low.contains("modelscope.cn") {
            return .modelscope
        }
        if low.contains("huggingface.co") || low.contains("hf.co/") || low.hasPrefix("hf.co") || low.contains("hf-mirror.com") {
            return .huggingface
        }
        return fallback
    }

    func expectedColabModelPath(for spec: OpenModelSpec) -> String {
        let effSource = detectEffectiveHubSource(for: spec.repoId, fallback: spec.resolvedSource)
        let normalized = effSource == .modelscope
            ? normalizeModelScopeRepoId(spec.repoId)
            : normalizeHFRepoId(spec.repoId)
        let parts = normalized
            .split(separator: "/")
            .map { part in
                String(part).replacingOccurrences(of: "[^A-Za-z0-9._-]+", with: "_", options: .regularExpression)
            }
            .filter { !$0.isEmpty && $0 != "." && $0 != ".." }
        let cleanRepo = parts.count >= 2 ? "\(parts[0])/\(parts[1])" : (parts.first ?? spec.id)
        return "/content/drive/MyDrive/EpochDesk_Models/\(cleanRepo)"
    }

    func fetchHubTrendingModels(
        source: ModelHubSource? = nil,
        category: String? = nil,
        searchQuery: String = "",
        forceRefresh: Bool = false
    ) async {
        let effSource = source ?? activeHubBrowseSource
        if activeHubBrowseSource != effSource {
            activeHubBrowseSource = effSource
        }
        hubSearchSeq += 1
        let seq = hubSearchSeq

        if effSource == .huggingface {
            await fetchTrendingHFModels(
                category: category,
                searchQuery: searchQuery,
                forceRefresh: forceRefresh,
                requestSeq: seq
            )
            return
        }

        // ModelScope 魔搭社区直连检索
        let cat = (category ?? trendingHFCategory).trimmingCharacters(in: .whitespacesAndNewlines)
        let sq = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        if trendingHFCategory != cat { trendingHFCategory = cat }
        isLoadingTrendingHF = true
        defer {
            if hubSearchSeq == seq {
                isLoadingTrendingHF = false
            }
        }

        let targetVram = activeTargetVRAMGB
        let tok = modelScopeToken.trimmingCharacters(in: .whitespacesAndNewlines)
        let base = normalizedBaseURL
        if isConnected, !base.isEmpty {
            var comps = URLComponents(string: "\(base)/minimax_api/model_hub/search")
            comps?.queryItems = [
                URLQueryItem(name: "source", value: "modelscope"),
                URLQueryItem(name: "category", value: cat),
                URLQueryItem(name: "limit", value: "12"),
                URLQueryItem(name: "search_query", value: sq),
                URLQueryItem(name: "target_vram_gb", value: String(format: "%.1f", targetVram))
            ]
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

        // 离线 / 直连魔搭公开 OpenAPI
        let direct = await searchModelScopeDirectly(category: cat, searchQuery: sq, targetVramGB: targetVram)
        guard hubSearchSeq == seq else { return }
        trendingHFModels = direct
    }

    func fetchHubModelDetail(source: ModelHubSource? = nil, repoId: String) async {
        let trimmed = repoId.trimmingCharacters(in: .whitespacesAndNewlines)
        let detected = detectEffectiveHubSource(for: trimmed, fallback: source ?? activeHubBrowseSource)
        hubDetailSeq += 1
        let seq = hubDetailSeq

        if detected == .huggingface {
            await fetchHFModelDetail(repoId: trimmed, requestSeq: seq)
            return
        }

        let cleanId = normalizeModelScopeRepoId(trimmed)
        guard cleanId.contains("/") else { return }
        activeHubDetailSource = .modelscope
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
        let tok = modelScopeToken.trimmingCharacters(in: .whitespacesAndNewlines)
        let base = normalizedBaseURL
        if isConnected, !base.isEmpty {
            var comps = URLComponents(string: "\(base)/minimax_api/model_hub/detail")
            comps?.queryItems = [
                URLQueryItem(name: "source", value: "modelscope"),
                URLQueryItem(name: "repo_id", value: cleanId),
                URLQueryItem(name: "target_vram_gb", value: String(format: "%.1f", targetVram))
            ]
            if let url = comps?.url, var req = try? adminRequest(url) {
                req.timeoutInterval = 14
                if !tok.isEmpty {
                    req.setValue(tok, forHTTPHeaderField: "X-Hub-Token")
                }
                if let (data, resp) = try? await adminSession.data(for: req),
                   (resp as? HTTPURLResponse)?.statusCode == 200,
                   let dec = try? JSONDecoder().decode(HFModelDetailInfo.self, from: data),
                   dec.ok == true {
                    guard hubDetailSeq == seq else { return }
                    activeHFModelDetail = dec
                    return
                }
            }
        }

        if let detail = await fetchModelScopeDetailDirectly(repoId: cleanId, targetVramGB: targetVram) {
            guard hubDetailSeq == seq else { return }
            activeHFModelDetail = detail
        }
    }

    func normalizeModelScopeRepoId(_ raw: String) -> String {
        var s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if let qIdx = s.firstIndex(where: { $0 == "?" || $0 == "#" }) {
            s = String(s[..<qIdx])
        }
        for prefix in [
            "https://www.modelscope.cn/models/",
            "https://modelscope.cn/models/",
            "http://www.modelscope.cn/models/",
            "http://modelscope.cn/models/",
            "www.modelscope.cn/models/",
            "modelscope.cn/models/"
        ] {
            if s.lowercased().hasPrefix(prefix) {
                s = String(s.dropFirst(prefix.count))
                break
            }
        }
        s = s.trimmingCharacters(in: CharacterSet(charactersIn: "/ "))
        let parts = s.split(separator: "/").map(String.init)
        return parts.count >= 2 ? "\(parts[0])/\(parts[1])" : s
    }

    private func searchModelScopeDirectly(category: String, searchQuery: String, targetVramGB: Double) async -> [HFTrendingModelItem] {
        var queryName = searchQuery
        if category == "gguf" && !queryName.lowercased().contains("gguf") {
            queryName = (queryName.isEmpty ? "GGUF" : "\(queryName) GGUF")
        }
        var criterion: [[String: Any]] = []
        if category == "llm" {
            criterion.append(["category": "tasks", "predicate": "contains", "values": ["text-generation"]])
        } else if category == "image_video" {
            criterion.append(["category": "tasks", "predicate": "contains", "values": ["text-to-image-synthesis"]])
        }

        var body: [String: Any] = [
            "PageSize": 24,
            "PageNumber": 1,
            "SortBy": queryName.isEmpty ? "DownloadsCount" : "Default",
            "Target": "",
            "SingleCriterion": [],
            "Criterion": criterion
        ]
        if !queryName.isEmpty { body["Name"] = queryName }

        var rawModels: [[String: Any]] = []
        if let url = URL(string: "https://www.modelscope.cn/api/v1/dolphin/models") {
            var req = URLRequest(url: url)
            req.httpMethod = "PUT"
            req.timeoutInterval = 12
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.setValue("EpochDesk-macOS/0.1.0", forHTTPHeaderField: "User-Agent")
            let tok = modelScopeToken.trimmingCharacters(in: .whitespacesAndNewlines)
            if !tok.isEmpty { req.setValue("Bearer \(tok)", forHTTPHeaderField: "Authorization") }
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
            if let (data, resp) = try? await URLSession.shared.data(for: req),
               (resp as? HTTPURLResponse)?.statusCode == 200,
               let root = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
               let dataNode = root["Data"] as? [String: Any],
               let modelNode = dataNode["Model"] as? [String: Any],
               let list = modelNode["Models"] as? [[String: Any]] {
                rawModels = list
            }
        }

        var parsed: [HFTrendingModelItem] = []
        var seen = Set<String>()
        for obj in rawModels {
            let owner = ((obj["Path"] as? String) ?? (obj["Organization"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let name = ((obj["Name"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let rid = (!owner.isEmpty && !name.isEmpty) ? "\(owner)/\(name)" : ""
            guard rid.contains("/"), !seen.contains(rid) else { continue }
            seen.insert(rid)
            let tags = ((obj["Tags"] as? [String]) ?? []).map { $0.lowercased() }
            let isGGUF = rid.lowercased().contains("gguf") || tags.contains("gguf")
            if category == "gguf" && !isGGUF { continue }
            let low = rid.lowercased()
            let modality: String
            let ptag: String
            if low.contains("video") || low.contains("wan2") || low.contains("hunyuanvideo") {
                modality = "video_audio"; ptag = "text-to-video"
            } else if (low.contains("flux") || low.contains("image") || low.contains("diffusion")) && !isGGUF {
                modality = "image"; ptag = "text-to-image"
            } else {
                modality = "llm_vlm"; ptag = isGGUF ? "gguf" : "text-generation"
            }
            let sizing = analyzeHFModelSizing([:], repoId: rid, isGGUF: isGGUF)
            let fit = classifyVramFit(estVramGB: sizing.estVramGb, targetVramGB: targetVramGB)
            parsed.append(HFTrendingModelItem(
                repo_id: rid,
                name: name,
                pipeline_tag: ptag,
                modality: modality,
                is_gguf: isGGUF,
                is_gated: (obj["IsGated"] as? Bool) ?? false,
                suggested_pattern: isGGUF ? "*Q4_K_M*.gguf" : "",
                likes: (obj["Stars"] as? Int) ?? (obj["Likes"] as? Int) ?? 0,
                downloads: (obj["Downloads"] as? Int) ?? 0,
                param_count: sizing.paramCount,
                param_label: sizing.paramLabel,
                est_vram_gb: sizing.estVramGb,
                deploy_status: fit.status,
                deploy_label_zh: fit.zh,
                deploy_label_en: fit.en,
                source: "modelscope"
            ))
            if parsed.count >= 12 { break }
        }
        return parsed
    }

    private func fetchModelScopeDetailDirectly(repoId: String, targetVramGB: Double) async -> HFModelDetailInfo? {
        let tok = modelScopeToken.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let metaURL = URL(string: "https://www.modelscope.cn/api/v1/models/\(repoId)") else { return nil }
        var metaReq = URLRequest(url: metaURL)
        metaReq.timeoutInterval = 12
        metaReq.setValue("EpochDesk-macOS/0.1.0", forHTTPHeaderField: "User-Agent")
        if !tok.isEmpty { metaReq.setValue("Bearer \(tok)", forHTTPHeaderField: "Authorization") }
        guard let (mData, mResp) = try? await URLSession.shared.data(for: metaReq),
              (mResp as? HTTPURLResponse)?.statusCode == 200,
              let mRoot = (try? JSONSerialization.jsonObject(with: mData)) as? [String: Any],
              let meta = mRoot["Data"] as? [String: Any] else {
            return nil
        }

        var weightFiles: [HFModelWeightFileItem] = []
        var totalRepoGB = 0.0
        var totalWeightGB = 0.0
        if let fURL = URL(string: "https://www.modelscope.cn/api/v1/models/\(repoId)/repo/files?Recursive=True") {
            var fReq = URLRequest(url: fURL)
            fReq.timeoutInterval = 12
            fReq.setValue("EpochDesk-macOS/0.1.0", forHTTPHeaderField: "User-Agent")
            if !tok.isEmpty { fReq.setValue("Bearer \(tok)", forHTTPHeaderField: "Authorization") }
            if let (fData, fResp) = try? await URLSession.shared.data(for: fReq),
               (fResp as? HTTPURLResponse)?.statusCode == 200,
               let fRoot = (try? JSONSerialization.jsonObject(with: fData)) as? [String: Any],
               let fDataNode = fRoot["Data"] as? [String: Any],
               let files = fDataNode["Files"] as? [[String: Any]] {
                for fobj in files {
                    let fname = ((fobj["Path"] as? String) ?? (fobj["Name"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                    let bytes = (fobj["Size"] as? NSNumber)?.doubleValue ?? 0.0
                    let gb = bytes > 0 ? ((bytes / 1_073_741_824.0) * 100).rounded() / 100 : 0.0
                    totalRepoGB += gb
                    let fl = fname.lowercased()
                    guard fl.hasSuffix(".gguf") || fl.hasSuffix(".safetensors") || fl.hasSuffix(".bin") || fl.hasSuffix(".pth") else { continue }
                    totalWeightGB += gb
                    let vneed = gb > 0 ? ((gb * 1.12 + 1.0) * 10).rounded() / 10 : 0.0
                    let fit = classifyVramFit(estVramGB: vneed, targetVramGB: targetVramGB)
                    weightFiles.append(HFModelWeightFileItem(filename: fname, size_gb: gb, fit_status: fit.status, fit_zh: fit.zh, fit_en: fit.en))
                    if weightFiles.count >= 40 { break }
                }
            }
        }

        let isGGUF = repoId.lowercased().contains("gguf") || weightFiles.contains(where: { $0.filename.lowercased().hasSuffix(".gguf") })
        let fallbackGB = (!isGGUF && totalWeightGB > 0) ? totalWeightGB : totalRepoGB
        let sizing = analyzeHFModelSizing([:], repoId: repoId, isGGUF: isGGUF, fallbackStorageGb: fallbackGB)
        let fit = classifyVramFit(estVramGB: sizing.estVramGb, targetVramGB: targetVramGB)
        let shortName = (meta["Name"] as? String) ?? (repoId.split(separator: "/").last.map(String.init) ?? repoId)
        let owner = (meta["Path"] as? String) ?? (repoId.split(separator: "/").first.map(String.init) ?? "")
        let readme = cleanHFReadmeExcerpt((meta["ReadMeContent"] as? String) ?? (meta["Description"] as? String) ?? "")

        return HFModelDetailInfo(
            ok: true,
            source: "modelscope",
            repo_id: repoId,
            name: shortName,
            author: owner,
            pipeline_tag: isGGUF ? "gguf" : "text-generation",
            modality: "llm_vlm",
            is_gguf: isGGUF,
            is_gated: (meta["IsGated"] as? Bool) ?? false,
            license: (meta["License"] as? String) ?? L("未标注", "Unspecified"),
            base_model: "",
            architecture: (meta["Framework"] as? String) ?? "PyTorch",
            context_length: 0,
            languages: [],
            likes: (meta["Stars"] as? Int) ?? (meta["Likes"] as? Int) ?? 0,
            downloads: (meta["Downloads"] as? Int) ?? 0,
            last_modified: "",
            used_storage_gb: (totalRepoGB * 100).rounded() / 100,
            param_count: sizing.paramCount,
            param_label: sizing.paramLabel,
            est_vram_gb: sizing.estVramGb,
            deploy_status: fit.status,
            deploy_label_zh: fit.zh,
            deploy_label_en: fit.en,
            weight_files: weightFiles,
            readme_excerpt: readme
        )
    }

    func classifyVramFit(estVramGB: Double, targetVramGB: Double = 0.0) -> (status: String, zh: String, en: String) {
        if estVramGB <= 0 {
            return ("unknown", "显存待测", "VRAM TBD")
        }
        if targetVramGB > 0 {
            let usable = targetVramGB * 0.90
            if estVramGB <= usable * 0.65 {
                return ("great", String(format: "当前卡稳跑 (~%.0fG)", estVramGB), String(format: "Fits GPU (~%.0fG)", estVramGB))
            }
            if estVramGB <= usable {
                return ("good", String(format: "当前卡可跑 (~%.0fG)", estVramGB), String(format: "Fits Tight (~%.0fG)", estVramGB))
            }
            return ("too_large", String(format: "超当前显存 (~%.0fG/%.0fG)", estVramGB, targetVramGB), String(format: "Exceeds %.0fG", targetVramGB))
        }
        if estVramGB <= 14.5 { return ("great", "T4(16G)可跑", "T4 16G Ready") }
        if estVramGB <= 22.5 { return ("good", "L4(24G)可跑", "L4 24G Ready") }
        if estVramGB <= 39.0 { return ("a100", "需A100(40G)", "A100 40G") }
        if estVramGB <= 78.0 { return ("heavy", "需A100/H100(80G)", "A100/H100 80G") }
        if estVramGB <= 93.0 { return ("heavy", "需G4(96G)", "G4 96G Ready") }
        return ("too_large", "超单卡96G", ">96G VRAM")
    }

    // MARK: - Colab Bare 轻量直拉权重至 Google Drive

    nonisolated static func runProcessCapturingStdout(
        executablePath: String,
        arguments: [String],
        timeoutSec: TimeInterval,
        extraEnv: [String: String] = [:],
        stdinData: Data? = nil
    ) -> String? {
        final class OutputBox: @unchecked Sendable {
            var data = Data()
        }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: executablePath)
        proc.arguments = arguments
        if !extraEnv.isEmpty {
            var env = ProcessInfo.processInfo.environment
            for (k, v) in extraEnv {
                env[k] = v
            }
            proc.environment = env
        }
        let outPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = FileHandle.nullDevice

        var inPipe: Pipe? = nil
        if stdinData != nil {
            let pipe = Pipe()
            _ = Darwin.fcntl(pipe.fileHandleForWriting.fileDescriptor, F_SETNOSIGPIPE, 1)
            proc.standardInput = pipe
            inPipe = pipe
        }

        let exitGroup = DispatchGroup()
        exitGroup.enter()
        proc.terminationHandler = { _ in
            exitGroup.leave()
        }

        do {
            try proc.run()
        } catch {
            proc.terminationHandler = nil
            exitGroup.leave()
            try? inPipe?.fileHandleForReading.close()
            try? inPipe?.fileHandleForWriting.close()
            return nil
        }

        let writeGroup = DispatchGroup()
        if let stdinData, let inPipe {
            try? inPipe.fileHandleForReading.close()
            writeGroup.enter()
            DispatchQueue.global(qos: .userInitiated).async {
                defer {
                    try? inPipe.fileHandleForWriting.close()
                    writeGroup.leave()
                }
                if !stdinData.isEmpty {
                    try? inPipe.fileHandleForWriting.write(contentsOf: stdinData)
                }
            }
        }

        let outputBox = OutputBox()
        let readGroup = DispatchGroup()
        readGroup.enter()
        DispatchQueue.global(qos: .userInitiated).async {
            outputBox.data = (try? outPipe.fileHandleForReading.readToEnd()) ?? Data()
            readGroup.leave()
        }

        let safeTimeout = max(1.0, timeoutSec)
        let waitResult = exitGroup.wait(timeout: .now() + safeTimeout)
        var timedOut = false
        if waitResult == .timedOut && proc.isRunning {
            timedOut = true
            proc.terminate()
            let graceResult = exitGroup.wait(timeout: .now() + 0.5)
            if graceResult == .timedOut && proc.isRunning {
                let pid = proc.processIdentifier
                if pid > 0 {
                    _ = Darwin.kill(pid, SIGKILL)
                }
                _ = exitGroup.wait(timeout: .now() + 2.0)
            }
        }
        proc.waitUntilExit()
        if inPipe != nil, writeGroup.wait(timeout: .now() + 1.0) == .timedOut {
            try? inPipe?.fileHandleForWriting.close()
            _ = writeGroup.wait(timeout: .now() + 0.5)
        }
        var readCompleted = (readGroup.wait(timeout: .now() + 2.0) == .success)
        if !readCompleted {
            try? outPipe.fileHandleForReading.close()
            readCompleted = (readGroup.wait(timeout: .now() + 0.5) == .success)
        }
        if timedOut || !readCompleted {
            return nil
        }
        return String(data: outputBox.data, encoding: .utf8)
    }

    func runColabBridgeCapture(
        _ bridgeArgs: [String],
        timeoutSec: Int = 60,
        extraEnv: [String: String] = [:]
    ) async -> String? {
        guard let py = await ensureBridgePythonBin(installIfMissing: false) else { return nil }
        let script = bridgeScript
        return await withCheckedContinuation { continuation in
            DispatchQueue.global(qos: .userInitiated).async {
                guard let raw = Self.runProcessCapturingStdout(
                    executablePath: py,
                    arguments: [script] + bridgeArgs,
                    timeoutSec: TimeInterval(timeoutSec),
                    extraEnv: extraEnv
                ) else {
                    continuation.resume(returning: nil)
                    return
                }
                let extracted = Self.extractJSONPayload(from: raw)
                continuation.resume(returning: extracted.isEmpty ? nil : extracted)
            }
        }
    }

    func downloadModelToColabBare(source: ModelHubSource, repoId: String, includePattern: String = "") async {
        guard !colabBareDownloading else { return }
        colabBareDownloading = true
        defer { colabBareDownloading = false }

        let effSource = detectEffectiveHubSource(for: repoId, fallback: source)
        let cleanRepo = effSource == .modelscope
            ? normalizeModelScopeRepoId(repoId)
            : normalizeHFRepoId(repoId)

        appendLocalLog(
            source: .modelHub,
            level: .info,
            message: L("正在通过 Colab 运行时拉取 [\(effSource.shortTag)] \(cleanRepo) 至 Google Drive...", "Pulling [\(effSource.shortTag)] \(cleanRepo) to Colab / Google Drive...")
        )
        var args = ["model_download", "--source", effSource.rawValue, "--repo-id", cleanRepo]
        let pat = includePattern.trimmingCharacters(in: .whitespacesAndNewlines)
        if !pat.isEmpty { args += ["--include-pattern", pat] }
        let tok = (effSource == .modelscope ? modelScopeToken : hfToken).trimmingCharacters(in: .whitespacesAndNewlines)
        var extraEnv: [String: String] = [:]
        if !tok.isEmpty { extraEnv["EPOCHDESK_HUB_TOKEN"] = tok }
        let ep = hfMirrorURL.trimmingCharacters(in: .whitespacesAndNewlines)
        if effSource == .huggingface && !ep.isEmpty { args += ["--hf-endpoint", ep] }

        guard let out = await runColabBridgeCapture(args, timeoutSec: 1890, extraEnv: extraEnv),
              let data = out.data(using: .utf8),
              let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            appendLocalLog(source: .modelHub, level: .error, message: L("Colab 直拉模型失败：未检测到活跃 Colab 实例或超时", "Colab direct model pull failed: no active runtime or timeout"))
            return
        }
        if (obj["ok"] as? Bool) == true {
            let dest = (obj["dest_path"] as? String) ?? ""
            let msg = L("模型 \(cleanRepo) 已拉取完成 → \(dest)", "Downloaded \(cleanRepo) -> \(dest)")
            statusMessage = msg
            appendLocalLog(source: .modelHub, level: .success, message: msg)
        } else {
            let err = (obj["error"] as? String) ?? (obj["stderr"] as? String) ?? "Unknown error"
            statusMessage = err
            appendLocalLog(source: .modelHub, level: .error, message: "Colab pull failed: \(err)")
        }
    }

    // MARK: - SSH 模型拉取、扫描与多引擎部署 (vLLM / llama.cpp / SGLang / Ollama / ComfyUI)

    func downloadModelToSSH(source: ModelHubSource, repoId: String, includePattern: String = "") async {
        guard !sshModelDownloading else { return }
        let host = selectedSSHHostAlias.trimmingCharacters(in: .whitespacesAndNewlines)
        guard sshConnected, !host.isEmpty else {
            appendLocalLog(source: .modelHub, level: .warning, message: L("请先连接 SSH 主机后再拉取模型", "Connect an SSH host before pulling models"))
            return
        }
        sshModelDownloading = true
        defer { sshModelDownloading = false }

        let effSource = detectEffectiveHubSource(for: repoId, fallback: source)
        let cleanRepo = effSource == .modelscope
            ? normalizeModelScopeRepoId(repoId)
            : normalizeHFRepoId(repoId)

        var args = [
            "model_download",
            "--host", host,
            "--source", effSource.rawValue,
            "--repo-id", cleanRepo
        ]
        let dest = sshModelDestDir.trimmingCharacters(in: .whitespacesAndNewlines)
        if !dest.isEmpty { args += ["--dest-dir", dest] }
        let pat = includePattern.trimmingCharacters(in: .whitespacesAndNewlines)
        if !pat.isEmpty { args += ["--include-pattern", pat] }
        if !sshSelectedCondaEnv.isEmpty { args += ["--conda-env", sshSelectedCondaEnv] }
        let tok = (effSource == .modelscope ? modelScopeToken : hfToken).trimmingCharacters(in: .whitespacesAndNewlines)
        var extraEnv: [String: String] = [:]
        if !tok.isEmpty { extraEnv["EPOCHDESK_HUB_TOKEN"] = tok }
        let ep = hfMirrorURL.trimmingCharacters(in: .whitespacesAndNewlines)
        if effSource == .huggingface && !ep.isEmpty { args += ["--hf-endpoint", ep] }

        appendLocalLog(
            source: .modelHub,
            level: .info,
            message: L("向 SSH (\(host)) 发起 [\(effSource.shortTag)] 断点拉取: \(cleanRepo)", "Starting [\(effSource.shortTag)] pull on SSH (\(host)): \(cleanRepo)")
        )
        let out = await runSSHBridgeCommand(args, timeoutSec: 45, extraEnv: extraEnv)
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(SSHModelDownloadResponse.self, from: data),
              decoded.ok == true else {
            let err = (try? JSONDecoder().decode(SSHModelDownloadResponse.self, from: out.data(using: .utf8) ?? Data()))?.error ?? L("启动 SSH 下载失败", "Failed to start SSH download")
            appendLocalLog(source: .modelHub, level: .error, message: "[SSH \(host)] \(err)")
            statusMessage = err
            return
        }
        let tmuxName = decoded.tmux_session ?? ""
        lastSSHDownloadTmux = tmuxName
        let msg = L(
            "已在 SSH (\(host)) 后台 tmux「\(tmuxName)」启动拉取 → \(decoded.dest_path ?? dest)",
            "Started SSH (\(host)) download in tmux '\(tmuxName)' -> \(decoded.dest_path ?? dest)"
        )
        statusMessage = msg
        appendLocalLog(source: .modelHub, level: .success, message: msg)
        await pollSSHHostStatus()
    }

    func refreshSSHLocalModels() async {
        let host = selectedSSHHostAlias.trimmingCharacters(in: .whitespacesAndNewlines)
        guard sshConnected, !host.isEmpty else { return }
        sshLocalModelsSeq += 1
        let seq = sshLocalModelsSeq
        isLoadingSSHModels = true
        defer {
            if sshLocalModelsSeq == seq {
                isLoadingSSHModels = false
            }
        }

        var args = ["model_list_local", "--host", host]
        let dest = sshModelDestDir.trimmingCharacters(in: .whitespacesAndNewlines)
        if !dest.isEmpty { args += ["--dest-dir", dest] }

        let out = await runSSHBridgeCommand(args, timeoutSec: 25)
        guard sshLocalModelsSeq == seq,
              sshConnected,
              selectedSSHHostAlias.trimmingCharacters(in: .whitespacesAndNewlines) == host else {
            return
        }
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(SSHLocalModelsResponse.self, from: data),
              decoded.ok == true else {
            return
        }
        sshLocalModels = decoded.models ?? []
    }

    @discardableResult
    func serveModelOnSSH(
        engine: SSHServeEngine,
        modelName: String,
        modelPath: String,
        remotePort: Int,
        localPort: Int,
        ggufFile: String = "",
        comfyDir: String = "~/ComfyUI",
        extraArgs: String = "",
        autoForward: Bool = true
    ) async -> Bool {
        let host = selectedSSHHostAlias.trimmingCharacters(in: .whitespacesAndNewlines)
        guard sshConnected, !host.isEmpty else { return false }
        sshServeLaunching = true
        defer { sshServeLaunching = false }

        let tp = max(1, sshSelectedGPUIndices.isEmpty ? 1 : sshSelectedGPUIndices.count)
        var args = [
            "model_serve",
            "--host", host,
            "--engine", engine.rawValue,
            "--model-path", modelPath,
            "--remote-port", "\(remotePort)",
            "--local-port", "\(localPort)",
            "--tensor-parallel", "\(tp)"
        ]
        if !sshSelectedCondaEnv.isEmpty { args += ["--conda-env", sshSelectedCondaEnv] }
        if !sshCudaVisibleDevices.isEmpty { args += ["--cuda-devices", sshCudaVisibleDevices] }
        if !ggufFile.isEmpty { args += ["--gguf-file", ggufFile] }
        if !comfyDir.isEmpty { args += ["--comfy-dir", comfyDir] }
        let trimmedExtra = extraArgs.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedExtra.isEmpty {
            args.append("--extra-args=\(trimmedExtra)")
        }
        if !autoForward { args.append("--no-forward") }

        appendLocalLog(
            source: .modelHub,
            level: .info,
            message: L("正在 SSH (\(host)) 启动 \(engine.title) 服务 (\(modelName) · TP=\(tp) · :\(remotePort))...", "Launching \(engine.title) on SSH (\(host)) for \(modelName) (TP=\(tp), :\(remotePort))...")
        )
        let out = await runSSHBridgeCommand(args, timeoutSec: 35)
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(SSHModelServeResponse.self, from: data),
              decoded.ok == true else {
            let err = (try? JSONDecoder().decode(SSHModelServeResponse.self, from: out.data(using: .utf8) ?? Data()))?.error ?? L("启动远端推理服务失败", "Failed to launch remote serve")
            appendLocalLog(source: .modelHub, level: .error, message: "[SSH \(host)] \(err)")
            statusMessage = err
            return false
        }

        let rawLocalURL = (decoded.local_url ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedLocalURL = autoForward ? rawLocalURL : ""
        let forwardErr = (decoded.forward_error ?? "").trimmingCharacters(in: .whitespacesAndNewlines)

        let item = SSHServeSessionItem(
            host: host,
            engine: engine.rawValue,
            model_name: modelName,
            model_path: modelPath,
            tmux_session: decoded.tmux_session ?? "ed_srv_\(engine.rawValue)_\(remotePort)",
            remote_port: decoded.remote_port ?? remotePort,
            local_port: decoded.local_port ?? localPort,
            forward_id: decoded.forward_id,
            local_url: resolvedLocalURL
        )
        sshServeSessions.removeAll { $0.id == item.id }
        sshServeSessions.append(item)

        if !forwardErr.isEmpty {
            appendLocalLog(
                source: .tunnel,
                level: .warning,
                message: L(
                    "SSH (\(host)) 端口转发失败（远端服务已在 :\(item.remote_port) 启动）：\(forwardErr)",
                    "SSH (\(host)) port forward failed (remote service live on :\(item.remote_port)): \(forwardErr)"
                )
            )
        } else if autoForward && resolvedLocalURL.isEmpty {
            appendLocalLog(
                source: .tunnel,
                level: .warning,
                message: L(
                    "SSH (\(host)) 推理服务已在远端 :\(item.remote_port) 启动，但未建立本地转发地址",
                    "SSH (\(host)) serving live on remote :\(item.remote_port), but no local forward URL is available"
                )
            )
        }

        let endpointHint: String
        if !resolvedLocalURL.isEmpty {
            endpointHint = engine.isWebUI ? resolvedLocalURL : "\(resolvedLocalURL)/v1"
        } else {
            endpointHint = "remote :\(item.remote_port) (\(L("未转发", "not forwarded")))"
        }
        let msg = L(
            "\(engine.title) 已在 SSH (\(host)) 启动 (tmux: \(item.tmux_session)) → \(endpointHint)",
            "\(engine.title) live on SSH (\(host)) (tmux: \(item.tmux_session)) -> \(endpointHint)"
        )
        statusMessage = msg
        appendLocalLog(source: .modelHub, level: .success, message: msg)
        await refreshSSHForwards()
        await pollSSHHostStatus()
        return true
    }

    func stopSSHServeSession(_ session: SSHServeSessionItem) async {
        var args = ["model_stop_serve", "--host", session.host, "--session", session.tmux_session]
        if let fid = session.forward_id, !fid.isEmpty {
            args += ["--forward-id", fid]
        }
        let out = await runSSHBridgeCommand(args, timeoutSec: 15)
        let parsed = out.data(using: .utf8).flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
        let ok = (parsed?["ok"] as? Bool) == true
        if ok {
            sshServeSessions.removeAll { $0.id == session.id }
            appendLocalLog(
                source: .modelHub,
                level: .info,
                message: L("已停止 SSH 推理会话 \(session.engine.uppercased()) (\(session.tmux_session))", "Stopped SSH serve session \(session.engine.uppercased()) (\(session.tmux_session))")
            )
        } else {
            let err = (parsed?["error"] as? String)
                ?? L("停止 SSH 推理会话失败，会话可能仍在运行", "Failed to stop SSH serve session; it may still be running")
            statusMessage = err
            appendLocalLog(
                source: .modelHub,
                level: .error,
                message: "[SSH \(session.host)] \(err)"
            )
        }
        await refreshSSHForwards()
        await pollSSHHostStatus()
    }
}
