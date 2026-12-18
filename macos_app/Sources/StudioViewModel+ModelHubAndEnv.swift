import SwiftUI
import AppKit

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
        if localLogEntries.count > 600 {
            localLogEntries.removeFirst(localLogEntries.count - 600)
        }
    }

    func syncRemoteColabConsoleLines(_ lines: [String]) {
        let cleaned = lines.map { stripEmoji($0) }.filter { !$0.trimmingCharacters(in: .whitespaces).isEmpty }
        guard cleaned != lastSyncedRemoteColabLines else { return }
        lastSyncedRemoteColabLines = cleaned
        remoteColabLogEntries = cleaned.map { line in
            ConsoleLogEntry(timestamp: "", source: .colab, level: LogLevel.infer(from: line), message: line, isRemoteStream: true)
        }
    }

    func clearAllConsoleLogs() {
        localLogEntries.removeAll()
        remoteColabLogEntries.removeAll()
        lastSyncedRemoteColabLines.removeAll()
        isSynchronizingLegacyConsole = true
        liveConsoleLines.removeAll()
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

    var activeBackendEnvInfo: RemoteEnvironmentInfo? {
        computeBackend == .ssh ? sshEnvInfo : colabEnvInfo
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
        if !force && colabEnvInfo != nil { return }
        guard !isProbingColabEnv else { return }
        isProbingColabEnv = true
        defer { isProbingColabEnv = false }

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
                colabEnvInfo = decoded
                maybeLogEnvSummary(decoded)
            }
        }
    }

    func probeSSHEnvironment(force: Bool = false) async {
        let host = selectedSSHHostAlias.trimmingCharacters(in: .whitespacesAndNewlines)
        guard sshConnected, !host.isEmpty else { return }
        if !force && sshEnvInfo?.host == host && (sshEnvInfo?.conda_env ?? "") == sshSelectedCondaEnv {
            return
        }
        guard !isProbingSSHEnv else { return }
        isProbingSSHEnv = true
        defer { isProbingSSHEnv = false }

        var args = ["env", "--host", host]
        if !sshSelectedCondaEnv.isEmpty {
            args += ["--conda-env", sshSelectedCondaEnv]
        }
        let extras = parsedCustomEnvPackages.joined(separator: ",")
        if !extras.isEmpty {
            args += ["--extra-packages", extras]
        }
        let out = await runSSHBridgeCommand(args, timeoutSec: 25)
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(RemoteEnvironmentInfo.self, from: data),
              decoded.ok == true else {
            return
        }
        sshEnvInfo = decoded
        if let sdir = decoded.suggested_model_dir, !sdir.isEmpty,
           (sshModelDestDir.isEmpty || sshModelDestDir == "~/EpochDesk_Models") {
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
        if modelDeployTarget == .ssh, sshConnected, !sshGPUs.isEmpty {
            let selected = sshSelectedGPUIndices.isEmpty
                ? sshGPUs
                : sshGPUs.filter { sshSelectedGPUIndices.contains($0.index) }
            let totalMB = selected.reduce(0.0) { $0 + ($1.vram_total_mb ?? 0.0) }
            if totalMB > 0 { return totalMB / 1024.0 }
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

    func expectedColabModelPath(for spec: OpenModelSpec) -> String {
        let slug = spec.repoId
            .trimmingCharacters(in: CharacterSet(charactersIn: "/ "))
            .replacingOccurrences(of: "[^A-Za-z0-9._-]+", with: "__", options: .regularExpression)
        let root = drivePersisted ? "/content/drive/MyDrive/EpochDesk_Models" : "/content/EpochDesk_Models"
        return "\(root)/\(slug.isEmpty ? spec.id : slug)"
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
        if effSource == .huggingface {
            await fetchTrendingHFModels(category: category, searchQuery: searchQuery, forceRefresh: forceRefresh)
            return
        }

        // ModelScope 魔搭社区直连检索
        let cat = (category ?? trendingHFCategory).trimmingCharacters(in: .whitespacesAndNewlines)
        let sq = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        if trendingHFCategory != cat { trendingHFCategory = cat }
        isLoadingTrendingHF = true
        defer { isLoadingTrendingHF = false }

        let targetVram = activeTargetVRAMGB
        let base = normalizedBaseURL
        if isConnected, !base.isEmpty {
            var comps = URLComponents(string: "\(base)/minimax_api/model_hub/search")
            comps?.queryItems = [
                URLQueryItem(name: "source", value: "modelscope"),
                URLQueryItem(name: "category", value: cat),
                URLQueryItem(name: "limit", value: "12"),
                URLQueryItem(name: "token", value: modelScopeToken),
                URLQueryItem(name: "search_query", value: sq),
                URLQueryItem(name: "target_vram_gb", value: String(format: "%.1f", targetVram))
            ]
            if let url = comps?.url, var req = try? adminRequest(url) {
                req.timeoutInterval = 14
                if let (data, resp) = try? await adminSession.data(for: req),
                   (resp as? HTTPURLResponse)?.statusCode == 200,
                   let dec = try? JSONDecoder().decode(HFTrendingAPIResponse.self, from: data),
                   let models = dec.models, !models.isEmpty {
                    trendingHFModels = models
                    return
                }
            }
        }

        // 离线 / 直连魔搭公开 OpenAPI
        let direct = await searchModelScopeDirectly(category: cat, searchQuery: sq, targetVramGB: targetVram)
        trendingHFModels = direct
    }

    func fetchHubModelDetail(source: ModelHubSource? = nil, repoId: String) async {
        let trimmed = repoId.trimmingCharacters(in: .whitespacesAndNewlines)
        let detected: ModelHubSource = {
            if trimmed.lowercased().contains("modelscope.cn/") { return .modelscope }
            if trimmed.lowercased().contains("huggingface.co/") || trimmed.lowercased().contains("hf.co/") { return .huggingface }
            return source ?? activeHubBrowseSource
        }()
        if detected == .huggingface {
            await fetchHFModelDetail(repoId: trimmed)
            return
        }

        let cleanId = normalizeModelScopeRepoId(trimmed)
        guard cleanId.contains("/") else { return }
        showHFModelDetailOverlay = true
        isLoadingHFModelDetail = true
        defer { isLoadingHFModelDetail = false }

        let targetVram = activeTargetVRAMGB
        let base = normalizedBaseURL
        if isConnected, !base.isEmpty {
            var comps = URLComponents(string: "\(base)/minimax_api/model_hub/detail")
            comps?.queryItems = [
                URLQueryItem(name: "source", value: "modelscope"),
                URLQueryItem(name: "repo_id", value: cleanId),
                URLQueryItem(name: "token", value: modelScopeToken),
                URLQueryItem(name: "target_vram_gb", value: String(format: "%.1f", targetVram))
            ]
            if let url = comps?.url, var req = try? adminRequest(url) {
                req.timeoutInterval = 14
                if let (data, resp) = try? await adminSession.data(for: req),
                   (resp as? HTTPURLResponse)?.statusCode == 200,
                   let dec = try? JSONDecoder().decode(HFModelDetailInfo.self, from: data),
                   dec.ok == true {
                    activeHFModelDetail = dec
                    return
                }
            }
        }

        if let detail = await fetchModelScopeDetailDirectly(repoId: cleanId, targetVramGB: targetVram) {
            activeHFModelDetail = detail
        }
    }

    func normalizeModelScopeRepoId(_ raw: String) -> String {
        var s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        for prefix in ["https://www.modelscope.cn/models/", "https://modelscope.cn/models/", "http://www.modelscope.cn/models/", "http://modelscope.cn/models/", "modelscope.cn/models/"] {
            if s.lowercased().hasPrefix(prefix) {
                s = String(s.dropFirst(prefix.count))
                break
            }
        }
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

    func runColabBridgeCapture(_ bridgeArgs: [String], timeoutSec: Int = 60) async -> String? {
        guard let py = await ensureBridgePythonBin(installIfMissing: false) else { return nil }
        let script = bridgeScript
        return await withCheckedContinuation { continuation in
            DispatchQueue.global(qos: .userInitiated).async {
                let proc = Process()
                proc.executableURL = URL(fileURLWithPath: py)
                proc.arguments = [script] + bridgeArgs
                let outPipe = Pipe()
                proc.standardOutput = outPipe
                proc.standardError = Pipe()
                do {
                    try proc.run()
                    let deadline = Date().addingTimeInterval(TimeInterval(timeoutSec))
                    while proc.isRunning && Date() < deadline {
                        Thread.sleep(forTimeInterval: 0.1)
                    }
                    if proc.isRunning { proc.terminate() }
                    let data = outPipe.fileHandleForReading.readDataToEndOfFile()
                    continuation.resume(returning: String(data: data, encoding: .utf8))
                } catch {
                    continuation.resume(returning: nil)
                }
            }
        }
    }

    func downloadModelToColabBare(source: ModelHubSource, repoId: String, includePattern: String = "") async {
        guard !colabBareDownloading else { return }
        colabBareDownloading = true
        defer { colabBareDownloading = false }

        appendLocalLog(
            source: .modelHub,
            level: .info,
            message: L("正在通过 Colab 运行时拉取 [\(source.shortTag)] \(repoId) 至 Google Drive...", "Pulling [\(source.shortTag)] \(repoId) to Colab / Google Drive...")
        )
        var args = ["model_download", "--source", source.rawValue, "--repo-id", repoId]
        let pat = includePattern.trimmingCharacters(in: .whitespacesAndNewlines)
        if !pat.isEmpty { args += ["--include-pattern", pat] }
        let tok = (source == .modelscope ? modelScopeToken : hfToken).trimmingCharacters(in: .whitespacesAndNewlines)
        if !tok.isEmpty { args += ["--token", tok] }
        let ep = hfMirrorURL.trimmingCharacters(in: .whitespacesAndNewlines)
        if source == .huggingface && !ep.isEmpty { args += ["--hf-endpoint", ep] }

        guard let out = await runColabBridgeCapture(args, timeoutSec: 1800),
              let data = out.data(using: .utf8),
              let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            appendLocalLog(source: .modelHub, level: .error, message: L("Colab 直拉模型失败：未检测到活跃 Colab 实例或超时", "Colab direct model pull failed: no active runtime or timeout"))
            return
        }
        if (obj["ok"] as? Bool) == true {
            let dest = (obj["dest_path"] as? String) ?? ""
            let msg = L("模型 \(repoId) 已拉取完成 → \(dest)", "Downloaded \(repoId) -> \(dest)")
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
        let host = selectedSSHHostAlias.trimmingCharacters(in: .whitespacesAndNewlines)
        guard sshConnected, !host.isEmpty else {
            appendLocalLog(source: .modelHub, level: .warning, message: L("请先连接 SSH 主机后再拉取模型", "Connect an SSH host before pulling models"))
            return
        }
        sshModelDownloading = true
        defer { sshModelDownloading = false }

        var args = [
            "model_download",
            "--host", host,
            "--source", source.rawValue,
            "--repo-id", repoId.trimmingCharacters(in: .whitespacesAndNewlines)
        ]
        let dest = sshModelDestDir.trimmingCharacters(in: .whitespacesAndNewlines)
        if !dest.isEmpty { args += ["--dest-dir", dest] }
        let pat = includePattern.trimmingCharacters(in: .whitespacesAndNewlines)
        if !pat.isEmpty { args += ["--include-pattern", pat] }
        if !sshSelectedCondaEnv.isEmpty { args += ["--conda-env", sshSelectedCondaEnv] }
        let tok = (source == .modelscope ? modelScopeToken : hfToken).trimmingCharacters(in: .whitespacesAndNewlines)
        if !tok.isEmpty { args += ["--token", tok] }
        let ep = hfMirrorURL.trimmingCharacters(in: .whitespacesAndNewlines)
        if source == .huggingface && !ep.isEmpty { args += ["--hf-endpoint", ep] }

        appendLocalLog(
            source: .modelHub,
            level: .info,
            message: L("向 SSH (\(host)) 发起 [\(source.shortTag)] 断点拉取: \(repoId)", "Starting [\(source.shortTag)] pull on SSH (\(host)): \(repoId)")
        )
        let out = await runSSHBridgeCommand(args, timeoutSec: 45)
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
        isLoadingSSHModels = true
        defer { isLoadingSSHModels = false }

        var args = ["model_list_local", "--host", host]
        let dest = sshModelDestDir.trimmingCharacters(in: .whitespacesAndNewlines)
        if !dest.isEmpty { args += ["--dest-dir", dest] }

        let out = await runSSHBridgeCommand(args, timeoutSec: 25)
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(SSHLocalModelsResponse.self, from: data),
              decoded.ok == true else {
            return
        }
        sshLocalModels = decoded.models ?? []
    }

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
    ) async {
        let host = selectedSSHHostAlias.trimmingCharacters(in: .whitespacesAndNewlines)
        guard sshConnected, !host.isEmpty else { return }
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
        if !extraArgs.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            args += ["--extra-args", extraArgs.trimmingCharacters(in: .whitespacesAndNewlines)]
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
            return
        }

        let item = SSHServeSessionItem(
            host: host,
            engine: engine.rawValue,
            model_name: modelName,
            model_path: modelPath,
            tmux_session: decoded.tmux_session ?? "ed_srv_\(engine.rawValue)_\(remotePort)",
            remote_port: decoded.remote_port ?? remotePort,
            local_port: decoded.local_port ?? localPort,
            forward_id: decoded.forward_id,
            local_url: decoded.local_url ?? "http://127.0.0.1:\(localPort)"
        )
        sshServeSessions.removeAll { $0.id == item.id }
        sshServeSessions.append(item)

        let apiHint = engine.isWebUI ? item.local_url : "\(item.local_url)/v1"
        let msg = L(
            "\(engine.title) 已在 SSH (\(host)) 启动 (tmux: \(item.tmux_session)) → \(apiHint)",
            "\(engine.title) live on SSH (\(host)) (tmux: \(item.tmux_session)) -> \(apiHint)"
        )
        statusMessage = msg
        appendLocalLog(source: .modelHub, level: .success, message: msg)
        await refreshSSHForwards()
        await pollSSHHostStatus()
    }

    func stopSSHServeSession(_ session: SSHServeSessionItem) async {
        var args = ["model_stop_serve", "--host", session.host, "--session", session.tmux_session]
        if let fid = session.forward_id, !fid.isEmpty {
            args += ["--forward-id", fid]
        }
        _ = await runSSHBridgeCommand(args, timeoutSec: 15)
        sshServeSessions.removeAll { $0.id == session.id }
        appendLocalLog(
            source: .modelHub,
            level: .info,
            message: L("已停止 SSH 推理会话 \(session.engine.uppercased()) (\(session.tmux_session))", "Stopped SSH serve session \(session.engine.uppercased()) (\(session.tmux_session))")
        )
        await refreshSSHForwards()
        await pollSSHHostStatus()
    }
}
