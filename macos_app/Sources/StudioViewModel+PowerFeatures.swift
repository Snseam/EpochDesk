import Foundation
import AppKit
import SwiftUI

// MARK: - 增强能力扩展：外部可配置目录、CU 预算保护（Cost Guard）、本地按需冷启动网关与 MCP 联动

extension StudioViewModel {
    static func currentMonthKey() -> String {
        let comps = Calendar.current.dateComponents([.year, .month], from: Date())
        return String(format: "%04d-%02d", comps.year ?? 2026, comps.month ?? 1)
    }

    static func monthlySpendDefaultsKey() -> String {
        "epochdesk_monthly_cu_\(currentMonthKey())"
    }

    static func loadCurrentMonthCUSpend() -> Double {
        UserDefaults.standard.double(forKey: monthlySpendDefaultsKey())
    }

    func saveCurrentMonthCUSpend(_ value: Double) {
        UserDefaults.standard.set(max(0.0, value), forKey: Self.monthlySpendDefaultsKey())
    }

    // MARK: - 1. 外部可配置模型目录 & ComfyUI 工作流热重载

    func reloadExternalCatalogs() {
        let loadedModels = CatalogConfigStore.loadModelsCatalog()
        let loadedPacks = CatalogConfigStore.loadComfyWorkflowPacks()
        externalModelsCatalog = loadedModels
        if !comfyRunning {
            comfyPresetPacks = loadedPacks
        }
        if !allAvailableModels.contains(where: { $0.id == selectedModelId }),
           let first = allAvailableModels.first {
            switchSelectedModel(first)
        }
        statusMessage = L(
            "已从外部配置文件热重载 \(loadedModels.count) 个模型与 \(loadedPacks.count) 套 ComfyUI 工作流（免重新编译）。",
            "Hot-reloaded \(loadedModels.count) models & \(loadedPacks.count) ComfyUI packs from external JSON configs."
        )
        liveConsoleLines.append(L(
            "[配置热重载] 已加载 \(CatalogConfigStore.userConfigDir.path)（\(loadedModels.count) 模型 / \(loadedPacks.count) 工作流包）",
            "[Config Reload] Loaded \(CatalogConfigStore.userConfigDir.path) (\(loadedModels.count) models / \(loadedPacks.count) packs)"
        ))
    }

    func openExternalCatalogFolder() {
        CatalogConfigStore.openConfigFolderInFinder()
        statusMessage = L(
            "已打开外部配置目录（可编辑 models.json / comfyui_workflows.json 后点击热重载）。",
            "Opened external config folder (edit models.json or comfyui_workflows.json, then click Reload)."
        )
    }

    @discardableResult
    func addCatalogModelDirectly(
        name: String,
        repoId: String,
        modality: ModelModality,
        badge: String = "",
        approxSizeGB: Double = 0.0,
        source: ModelHubSource = .huggingface,
        includePattern: String = ""
    ) -> Bool {
        let cleanRepo = repoId.trimmingCharacters(in: .whitespacesAndNewlines)
        let rawName = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanRepo.isEmpty || !rawName.isEmpty else { return false }

        let effSource = detectEffectiveHubSource(for: cleanRepo, fallback: source)
        let normalizedRepo = cleanRepo.isEmpty
            ? rawName
            : (effSource == .modelscope ? normalizeModelScopeRepoId(cleanRepo) : normalizeHFRepoId(cleanRepo))
        let finalRepo = normalizedRepo.isEmpty ? rawName : normalizedRepo
        let finalName = rawName.isEmpty
            ? String(finalRepo.split(separator: "/").last ?? Substring(finalRepo))
            : rawName

        let slugBase = finalName.lowercased()
            .replacingOccurrences(of: "[^a-z0-9]+", with: "_", options: .regularExpression)
            .trimmingCharacters(in: CharacterSet(charactersIn: "_"))
        var candidateId = slugBase.isEmpty ? "model_\(Int(Date().timeIntervalSince1970))" : slugBase
        if allAvailableModels.contains(where: { $0.id == candidateId }) {
            candidateId = "\(candidateId)_\(Int(Date().timeIntervalSince1970) % 10000)"
        }

        let iconName: String
        let defaultSteps: Double
        let modes: [TaskModeItem]
        let defaultBadgeZh: String
        let defaultBadgeEn: String

        switch modality {
        case .videoAudio, .video:
            iconName = "film.stack"
            defaultSteps = 35
            defaultBadgeZh = approxSizeGB > 0 ? String(format: "音视频 · %.1f GB", approxSizeGB) : "视频生成模型"
            defaultBadgeEn = approxSizeGB > 0 ? String(format: "Video · %.1f GB", approxSizeGB) : "Video Model"
            modes = [
                TaskModeItem(id: "t2va", titleZh: "文生音视频", titleEn: "Text to Video+Audio", subtitleZh: "输入镜头与声音描述，同步生成视频与立体声音轨", subtitleEn: "Generate HD video and synchronized stereo audio from prompts", icon: "film"),
                TaskModeItem(id: "fl2va", titleZh: "首尾帧生视频", titleEn: "First/Last Frame to Video", subtitleZh: "上传首帧或尾帧参考图，精准控制起止画面与运镜过渡", subtitleEn: "Upload start or end keyframes to lock composition and camera transitions", icon: "photo.on.rectangle.angled")
            ]
        case .image:
            iconName = "paintbrush.pointed"
            defaultSteps = 20
            defaultBadgeZh = approxSizeGB > 0 ? String(format: "文生图 · %.1f GB", approxSizeGB) : "图像生成模型"
            defaultBadgeEn = approxSizeGB > 0 ? String(format: "Image · %.1f GB", approxSizeGB) : "Image Model"
            modes = [
                TaskModeItem(id: "t2i", titleZh: "高清文生图", titleEn: "HD Text-to-Image", subtitleZh: "根据提示词生成高清图像", subtitleEn: "Generate high-resolution images from prompts", icon: "photo.artframe"),
                TaskModeItem(id: "i2i_edit", titleZh: "图生图指令修图", titleEn: "Image-to-Image Edit", subtitleZh: "上传参考图并进行自然语言指令修图或重绘", subtitleEn: "Upload reference images for instruction editing or restyling", icon: "wand.and.rays")
            ]
        case .comfyUI:
            iconName = "point.3.connected.trianglepath.dotted"
            defaultSteps = 25
            defaultBadgeZh = "节点工作台 · 云盘持久化"
            defaultBadgeEn = "Node Studio · Drive Persist"
            modes = [
                TaskModeItem(id: "comfy_canvas", titleZh: "全屏节点画布", titleEn: "Fullscreen Node Canvas", subtitleZh: "部署并打开云端节点画布", subtitleEn: "Deploy and open cloud node canvas", icon: "macwindow.badge.plus"),
                TaskModeItem(id: "comfy_assets", titleZh: "极速下权重与回传成片", titleEn: "Fast Weights & Pull Outputs", subtitleZh: "管理云端权重与本地输出", subtitleEn: "Manage cloud weights & pull outputs", icon: "externaldrive.badge.icloud")
            ]
        case .llmVLM:
            iconName = "cpu"
            defaultSteps = 20
            defaultBadgeZh = approxSizeGB > 0 ? String(format: "LLM/VLM · %.1f GB", approxSizeGB) : "大语言/视觉模型"
            defaultBadgeEn = approxSizeGB > 0 ? String(format: "LLM/VLM · %.1f GB", approxSizeGB) : "LLM / VLM Model"
            modes = [
                TaskModeItem(id: "chat", titleZh: "深度推理对话", titleEn: "Deep Reasoning Chat", subtitleZh: "长思维链推理、代码架构与通用对话", subtitleEn: "Chain-of-thought reasoning, coding & general chat", icon: "bubble.left.and.bubble.right"),
                TaskModeItem(id: "vlm", titleZh: "图像视觉理解", titleEn: "Vision Understanding", subtitleZh: "拖入图片进行画面解析、OCR 或反推提示词", subtitleEn: "Drop images for scene analysis, OCR, or prompt reverse-engineering", icon: "eye"),
                TaskModeItem(id: "api", titleZh: "API 协议网关", titleEn: "API Protocol Gateway", subtitleZh: "提供 OpenAI (/v1) 与 Anthropic (/v1/messages) 双协议接口", subtitleEn: "Dual-protocol gateway compatible with OpenAI (/v1) & Anthropic (/v1/messages)", icon: "network")
            ]
        }

        let cleanBadge = badge.trimmingCharacters(in: .whitespacesAndNewlines)
        let newSpec = OpenModelSpec(
            id: candidateId,
            nameZh: finalName,
            nameEn: finalName,
            repoId: finalRepo,
            badgeZh: cleanBadge.isEmpty ? defaultBadgeZh : cleanBadge,
            badgeEn: cleanBadge.isEmpty ? defaultBadgeEn : cleanBadge,
            summaryZh: "外部目录模型 [\(effSource.shortTag)] \(finalRepo)",
            summaryEn: "Catalog model [\(effSource.shortTag)] \(finalRepo)",
            approxSizeGB: max(0.0, approxSizeGB),
            icon: iconName,
            modality: modality,
            defaultSteps: defaultSteps,
            modes: modes,
            defaultFiles: [],
            includePattern: includePattern.trimmingCharacters(in: .whitespacesAndNewlines),
            isCustom: false,
            hubSource: effSource.rawValue
        )

        externalModelsCatalog.append(newSpec)
        CatalogConfigStore.saveModelsCatalog(externalModelsCatalog)
        switchSelectedModel(newSpec)
        statusMessage = L(
            "已添加模型「\(finalName)」并写入 models.json。",
            "Added model '\(finalName)' and saved to models.json."
        )
        appendLocalLog(
            source: .modelHub,
            level: .success,
            message: L(
                "[模型目录] 新增模型: \(finalName) (\(finalRepo))",
                "[Model Catalog] Added model: \(finalName) (\(finalRepo))"
            )
        )
        return true
    }

    func removeModelFromList(_ spec: OpenModelSpec) async {
        guard allAvailableModels.count > 1 else {
            statusMessage = L("列表中至少保留 1 个模型。", "Keep at least 1 model in the list.")
            return
        }
        if spec.isCustom {
            await removeCustomHFModel(spec)
            return
        }
        externalModelsCatalog.removeAll { $0.id == spec.id }
        CatalogConfigStore.saveModelsCatalog(externalModelsCatalog)
        if selectedModelId == spec.id, let fallback = allAvailableModels.first {
            switchSelectedModel(fallback)
        }
        statusMessage = L(
            "已从列表移除「\(spec.name)」并同步更新 models.json（可在「设置 → 模型目录」恢复默认）。",
            "Removed '\(spec.name)' and saved to models.json (restore defaults in Settings → Model Catalog)."
        )
        appendLocalLog(
            source: .modelHub,
            level: .info,
            message: L(
                "[模型目录] 已移除模型: \(spec.name) (\(spec.repoId))",
                "[Model Catalog] Removed model: \(spec.name) (\(spec.repoId))"
            )
        )
    }

    func moveCatalogModel(_ spec: OpenModelSpec, offset: Int) {
        guard !spec.isCustom,
              let idx = externalModelsCatalog.firstIndex(where: { $0.id == spec.id }) else { return }
        let target = idx + offset
        guard externalModelsCatalog.indices.contains(target) else { return }
        let item = externalModelsCatalog.remove(at: idx)
        externalModelsCatalog.insert(item, at: target)
        CatalogConfigStore.saveModelsCatalog(externalModelsCatalog)
    }

    func restoreDefaultCatalogModels() {
        externalModelsCatalog = CatalogConfigStore.restoreDefaultModelsCatalog()
        if !allAvailableModels.contains(where: { $0.id == selectedModelId }),
           let first = allAvailableModels.first {
            switchSelectedModel(first)
        }
        statusMessage = L(
            "已恢复默认模型目录（共 \(externalModelsCatalog.count) 个内置模型）。",
            "Restored default model catalog (\(externalModelsCatalog.count) built-in models)."
        )
    }

    // MARK: - 2. CU 预算保护（Cost Guard：本地+云端双保险、单次会话上限、余额底线与本月消费预警）

    func evaluateCostGuard(newSessionCU: Double) {
        let clamped = max(0.0, newSessionCU)
        if clamped > lastRecordedSessionCU {
            let delta = clamped - lastRecordedSessionCU
            // 防止异常跳变（如服务端重启时间戳抖动），单次轮询增量上限 5 CU
            if delta > 0 && delta < 5.0 {
                monthlyCUUsed += delta
                saveCurrentMonthCUSpend(monthlyCUUsed)
            }
        }
        lastRecordedSessionCU = clamped

        var warnings: [String] = []
        if monthlyCUWarnThreshold > 0 && monthlyCUUsed >= monthlyCUWarnThreshold {
            warnings.append(String(
                format: L("本月已消耗 %.1f CU（已达 %.0f CU 预警线）", "Monthly CU %.1f reached %.0f CU warning"),
                monthlyCUUsed,
                monthlyCUWarnThreshold
            ))
        }

        // 余额底线保护 (Balance Floor)
        if costGuardEnabled && balanceFloorCU > 0, let bal = officialCUBalance, bal <= balanceFloorCU {
            let floorMsg = String(
                format: L("账户剩余 %.1f CU 已触及余额底线 %.0f CU，正在自动释放实例！", "Balance %.1f CU hit %.0f CU floor — auto-releasing VM!"),
                bal,
                balanceFloorCU
            )
            warnings.insert(floorMsg, at: 0)
            setIfChanged(&costGuardWarningMessage, warnings.joined(separator: " · "))

            if !balanceFloorTriggered && (isConnected || activeVMCount > 0) {
                balanceFloorTriggered = true
                liveConsoleLines.append("[Cost Guard] " + floorMsg)
                statusMessage = floorMsg
                Task { @MainActor in
                    await self.disconnectRemoteColab()
                }
            }
            return
        }

        if costGuardEnabled && sessionCULimit > 0 && clamped >= sessionCULimit {
            let capMsg = String(
                format: L("单次会话已达 %.1f CU 上限，正在自动释放实例止损！", "Session reached %.1f CU cap — auto-releasing VM!"),
                sessionCULimit
            )
            warnings.insert(capMsg, at: 0)
            setIfChanged(&costGuardWarningMessage, warnings.joined(separator: " · "))

            if !sessionCapTriggered && (isConnected || activeVMCount > 0) {
                sessionCapTriggered = true
                liveConsoleLines.append("[Cost Guard] " + capMsg)
                statusMessage = capMsg
                Task { @MainActor in
                    await self.disconnectRemoteColab()
                }
            }
            return
        }

        setIfChanged(&costGuardWarningMessage, warnings.joined(separator: " · "))
    }

    func syncCostGuardToColab() async {
        let base = normalizedBaseURL
        guard isConnected, !base.isEmpty,
              let url = URL(string: "\(base)/minimax_api/config_cost_guard") else { return }
        lastCostGuardSyncAttemptAt = Date()
        var payload: [String: Any] = [
            "enabled": costGuardEnabled,
            "session_cu_cap": costGuardEnabled ? sessionCULimit : 0.0,
            "balance_floor_cu": costGuardEnabled ? balanceFloorCU : 0.0,
            "max_uptime_minutes": 0
        ]
        if let bal = officialCUBalance {
            payload["initial_balance_cu"] = bal
        }
        do {
            var req = try adminRequest(url)
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: payload)
            let (data, resp) = try await adminSession.data(for: req)
            if (resp as? HTTPURLResponse)?.statusCode == 200 {
                remoteCostGuardSynced = true
                remoteCostGuardActive = costGuardEnabled && (sessionCULimit > 0 || balanceFloorCU > 0)
                if let decoded = try? JSONDecoder().decode(ColabStatusResponse.self, from: data) {
                    applyStatusResponse(decoded)
                }
            }
        } catch {}
    }

    func resetMonthlyCUSpendCounter() {
        monthlyCUUsed = 0.0
        saveCurrentMonthCUSpend(0.0)
        if costGuardWarningMessage.contains("本月") || costGuardWarningMessage.contains("Monthly") {
            costGuardWarningMessage = ""
        }
    }

    // MARK: - 3. 本地按需冷启动 API + ComfyUI Zero-GPU-Idle 代理网关 & MCP Server

    var localGatewayScriptPath: String {
        LocalRuntimePaths.resolveBundledOrRepoFile("local_gateway.py")
    }

    var mcpServerScriptPath: String {
        LocalRuntimePaths.resolveBundledOrRepoFile("epochdesk_mcp.py")
    }

    var localGatewayBaseURL: String {
        "http://127.0.0.1:\(localGatewayPort)"
    }

    var comfyGatewayBaseURL: String {
        "http://127.0.0.1:\(comfyGatewayPort)"
    }

    var agentSkillMarkdown: String {
        AgentSkillStore.loadSkillMarkdown()
    }

    func installAgentSkillToClaude() {
        do {
            let dest = try AgentSkillStore.installToClaudeSkills()
            statusMessage = L(
                "已安装 EpochDesk GPU Agent Skill 到 \(dest)",
                "Installed EpochDesk GPU Agent Skill to \(dest)"
            )
            liveConsoleLines.append("[Agent Skill] Installed: \(dest)")
        } catch {
            statusMessage = L(
                "安装 Agent Skill 失败: \(error.localizedDescription)",
                "Failed to install Agent Skill: \(error.localizedDescription)"
            )
        }
    }

    func openComfyOnDemandGatewayInBrowser() async {
        if !localGatewayRunning {
            await startLocalGateway()
            try? await Task.sleep(nanoseconds: 500_000_000)
        }
        if let url = URL(string: comfyGatewayBaseURL) {
            NSWorkspace.shared.open(url)
        }
    }

    var mcpClientConfigJSON: String {
        let py = cachedBridgePythonBin
            ?? LocalRuntimePaths.managedVenvDir.appendingPathComponent("bin/python").path
        let mcpScript = mcpServerScriptPath
        let bridge = bridgeScript
        let sshBridge = sshBridgeScriptPath
        let appPy = appPyPath
        return """
        {
          "mcpServers": {
            "epochdesk": {
              "command": "\(py)",
              "args": ["\(mcpScript)"],
              "env": {
                "EPOCHDESK_BRIDGE_SCRIPT": "\(bridge)",
                "EPOCHDESK_SSH_BRIDGE_SCRIPT": "\(sshBridge)",
                "EPOCHDESK_APP_PY": "\(appPy)",
                "EPOCHDESK_GATEWAY_URL": "\(localGatewayBaseURL)",
                "EPOCHDESK_RESEARCH_URL": "\(researchServerBaseURL)"
              }
            }
          }
        }
        """
    }

    func startLocalGateway() async {
        if localGatewayRunning, let proc = localGatewayProcess, proc.isRunning {
            syncActiveBackendToLocalGateway()
            return
        }
        guard let pyBin = await ensureBridgePythonBin(installIfMissing: true) else {
            localGatewayStatusText = L("缺少 Python 桥接环境，无法启动本地网关。", "Missing Python bridge environment.")
            return
        }
        let script = localGatewayScriptPath
        guard FileManager.default.fileExists(atPath: script) else {
            localGatewayStatusText = L("未找到 local_gateway.py。", "local_gateway.py not found.")
            return
        }

        stopLocalGateway()

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pyBin)
        var args = [
            script,
            "--host", "127.0.0.1",
            "--port", "\(localGatewayPort)",
            "--comfy-port", "\(comfyGatewayPort)",
            "--gpu", wakeGPUChoice,
            "--fallback-gpus", gpuFallbackEnabled ? gpuFallbackChain : "",
            "--retry-rounds", "1",
            "--idle-minutes", "\(localGatewayIdleMinutes)",
            "--session-cu-cap", "\(costGuardEnabled ? sessionCULimit : 0.0)",
            "--balance-floor-cu", "\(costGuardEnabled ? balanceFloorCU : 0.0)",
            "--bridge-script", bridgeScript,
            "--app-py", appPyPath
        ]
        if !normalizedBaseURL.isEmpty {
            args += ["--upstream-url", normalizedBaseURL]
        }
        if !comfyPublicURL.isEmpty {
            args += ["--comfy-url", comfyPublicURL]
        }
        if !localGatewayAutoLoadModel.isEmpty {
            args += ["--auto-load-model", localGatewayAutoLoadModel]
        }
        proc.arguments = args
        proc.environment = ProcessInfo.processInfo.environment.merging([
            "EPOCHDESK_ADMIN_PASSWORD": adminPassword,
            "EPOCHDESK_API_KEY": apiKeyEnabled ? apiAccessKey : ""
        ]) { _, new in new }

        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe

        let lineBuffer = KeepalivePipeLineBuffer()
        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty else { return }
            let lines = lineBuffer.appendAndExtractLines(data)
            guard !lines.isEmpty else { return }
            Task { @MainActor [weak self] in
                guard let self else { return }
                for line in lines {
                    if line.hasPrefix("GATEWAY_READY:") {
                        self.localGatewayRunning = true
                        self.localGatewayStatusText = L(
                            "运行中 · LLM :\(self.localGatewayPort) / ComfyUI :\(self.comfyGatewayPort)",
                            "Running · LLM :\(self.localGatewayPort) / ComfyUI :\(self.comfyGatewayPort)"
                        )
                    } else if line.hasPrefix("GATEWAY_LOG:") {
                        let msg = String(line.dropFirst("GATEWAY_LOG:".count)).trimmingCharacters(in: .whitespaces)
                        self.liveConsoleLines.append("[LocalGW] \(msg)")
                    }
                }
            }
        }

        proc.terminationHandler = { [weak self] _ in
            pipe.fileHandleForReading.readabilityHandler = nil
            Task { @MainActor [weak self] in
                guard let self else { return }
                if self.localGatewayProcess === proc {
                    self.localGatewayProcess = nil
                    self.localGatewayRunning = false
                    self.localGatewayStatusText = L("已停止", "Stopped")
                }
            }
        }

        do {
            try proc.run()
            localGatewayProcess = proc
            localGatewayRunning = true
            localGatewayStatusText = L(
                "运行中 · LLM :\(localGatewayPort) / ComfyUI :\(comfyGatewayPort)",
                "Running · LLM :\(localGatewayPort) / ComfyUI :\(comfyGatewayPort)"
            )
            liveConsoleLines.append(L(
                "[LocalGW] 本地按需代理已监听 LLM \(localGatewayBaseURL) & ComfyUI \(comfyGatewayBaseURL)（空闲 \(localGatewayIdleMinutes) 分钟自动释放）",
                "[LocalGW] On-demand proxy live at LLM \(localGatewayBaseURL) & ComfyUI \(comfyGatewayBaseURL) (auto-release after \(localGatewayIdleMinutes)m idle)"
            ))
        } catch {
            localGatewayRunning = false
            localGatewayStatusText = L("启动失败: \(error.localizedDescription)", "Start failed: \(error.localizedDescription)")
        }
    }

    func stopLocalGateway() {
        if let proc = localGatewayProcess, proc.isRunning {
            proc.terminate()
        }
        localGatewayProcess = nil
        localGatewayRunning = false
        localGatewayStatusText = L("已停止", "Stopped")
    }

    func syncActiveBackendToLocalGateway() {
        guard localGatewayRunning, let url = URL(string: "\(localGatewayBaseURL)/gateway/config") else { return }
        let effectiveComfyURL: String = {
            if portForwardRunning,
               let rule = portForwardRules.first(where: { $0.enabled && $0.remotePort == 28188 }) {
                return rule.localURLString
            }
            return comfyPublicURL
        }()
        let payload: [String: Any] = [
            "upstream_url": normalizedBaseURL,
            "comfy_url": effectiveComfyURL,
            "admin_password": adminPassword,
            "api_key": apiKeyEnabled ? apiAccessKey : "",
            "gpu": wakeGPUChoice,
            "fallback_gpus": gpuFallbackEnabled ? gpuFallbackChain : "",
            "retry_rounds": 1,
            "idle_minutes": localGatewayIdleMinutes,
            "session_cu_cap": costGuardEnabled ? sessionCULimit : 0.0,
            "balance_floor_cu": costGuardEnabled ? balanceFloorCU : 0.0,
            "auto_load_model": localGatewayAutoLoadModel
        ]
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        req.timeoutInterval = 3
        Task.detached {
            _ = try? await URLSession.shared.data(for: req)
        }
    }

    // MARK: - 4. 本地 SSH 端口转发（免公网 Tunnel）

    func savePortForwardRules() {
        if let data = try? JSONEncoder().encode(portForwardRules) {
            UserDefaults.standard.set(data, forKey: "epochdeskPortForwardRules_v1")
        }
    }

    func addPortForwardRule(label: String, localPort: Int, remotePort: Int) {
        guard (1024...65535).contains(localPort), (1...65535).contains(remotePort) else { return }
        let cleanLabel = label.trimmingCharacters(in: .whitespacesAndNewlines)
        let rule = PortForwardRule(
            id: "pf_\(localPort)_\(remotePort)_\(Int(Date().timeIntervalSince1970) % 10000)",
            label: cleanLabel.isEmpty ? "Port \(localPort)→\(remotePort)" : cleanLabel,
            localPort: localPort,
            remotePort: remotePort,
            enabled: true
        )
        portForwardRules.removeAll { $0.localPort == localPort }
        portForwardRules.append(rule)
        savePortForwardRules()
    }

    func removePortForwardRule(_ rule: PortForwardRule) {
        portForwardRules.removeAll { $0.id == rule.id }
        savePortForwardRules()
    }

    func togglePortForwardRule(_ rule: PortForwardRule) {
        guard let idx = portForwardRules.firstIndex(where: { $0.id == rule.id }) else { return }
        portForwardRules[idx].enabled.toggle()
        savePortForwardRules()
    }

    func startPortForwarding(switchServerURLToLocal: Bool = false) async {
        guard cliLoggedIn else {
            portForwardStatusText = L("请先绑定 Google 账号", "Bind Google account first")
            return
        }
        let activeRules = portForwardRules.filter(\.enabled)
        guard !activeRules.isEmpty else {
            portForwardStatusText = L("请至少启用一条端口映射规则", "Enable at least one port rule")
            return
        }
        guard let pyBin = await ensureBridgePythonBin(installIfMissing: true) else {
            portForwardStatusText = L("缺少 Python 桥接环境", "Missing Python bridge environment")
            return
        }

        stopPortForwarding()
        portForwardStatusText = L("正在通过 Colab SSH 建立本地端口转发...", "Opening local SSH port forwarding...")

        var args = [bridgeScript, "forward"]
        for r in activeRules {
            args += ["--spec", r.specString]
        }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pyBin)
        proc.arguments = args
        let stdinPipe = Pipe()
        let outPipe = Pipe()
        proc.standardInput = stdinPipe
        proc.standardOutput = outPipe
        proc.standardError = outPipe

        let lineBuffer = KeepalivePipeLineBuffer()
        outPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty else { return }
            let lines = lineBuffer.appendAndExtractLines(data)
            guard !lines.isEmpty else { return }
            Task { @MainActor [weak self] in
                guard let self else { return }
                for line in lines {
                    if line.hasPrefix("FORWARD_READY:") {
                        self.portForwardRunning = true
                        let summary = activeRules.map { ":\($0.localPort)→\($0.remotePort)" }.joined(separator: " ")
                        self.portForwardStatusText = L("已转发 \(summary)", "Forwarding \(summary)")
                        self.liveConsoleLines.append("[SSH Forward] " + self.portForwardStatusText)
                        if switchServerURLToLocal,
                           let apiRule = activeRules.first(where: { $0.remotePort == 7860 || $0.remotePort == 27860 }) {
                            let curPw = self.adminPassword
                            self.colabServerURL = apiRule.localURLString
                            if !curPw.isEmpty {
                                self.adminPassword = curPw
                            }
                            Task { await self.checkColabStatus() }
                        }
                        self.syncActiveBackendToLocalGateway()
                    } else if line.hasPrefix("FORWARD_ERROR:") {
                        let msg = String(line.dropFirst("FORWARD_ERROR:".count)).trimmingCharacters(in: .whitespaces)
                        self.portForwardRunning = false
                        self.portForwardStatusText = L("转发失败: \(msg)", "Forward failed: \(msg)")
                        self.liveConsoleLines.append("[SSH Forward] Error: \(msg)")
                    } else if line.hasPrefix("FORWARD_LOG:") {
                        let msg = String(line.dropFirst("FORWARD_LOG:".count)).trimmingCharacters(in: .whitespaces)
                        self.liveConsoleLines.append("[SSH Forward] \(msg)")
                    }
                }
            }
        }

        proc.terminationHandler = { [weak self] _ in
            outPipe.fileHandleForReading.readabilityHandler = nil
            Task { @MainActor [weak self] in
                guard let self else { return }
                if self.portForwardProcess === proc {
                    self.portForwardProcess = nil
                    self.portForwardStdinPipe = nil
                    self.portForwardRunning = false
                    if !self.portForwardStatusText.contains("失败") && !self.portForwardStatusText.contains("failed") {
                        self.portForwardStatusText = L("已停止", "Stopped")
                    }
                }
            }
        }

        do {
            try proc.run()
            portForwardProcess = proc
            portForwardStdinPipe = stdinPipe
        } catch {
            portForwardRunning = false
            portForwardStatusText = L("启动失败: \(error.localizedDescription)", "Start failed: \(error.localizedDescription)")
        }
    }

    func stopPortForwarding() {
        try? portForwardStdinPipe?.fileHandleForWriting.close()
        if let proc = portForwardProcess, proc.isRunning {
            proc.terminate()
        }
        portForwardProcess = nil
        portForwardStdinPipe = nil
        portForwardRunning = false
        portForwardStatusText = L("已停止", "Stopped")
    }

    // MARK: - 5. 多 Google 账号 Keychain 管理 & 统一 CU 余额看板

    func syncCurrentAccountToKeychain() async {
        let out = await runBridgeCommand(["account_export"], installIfMissing: false)
        guard let data = out.data(using: .utf8),
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              (json["ok"] as? Bool) == true,
              let email = json["email"] as? String, !email.isEmpty,
              let tokJSON = json["token_json"] as? String, !tokJSON.isEmpty else {
            return
        }
        EpochDeskKeychain.saveGoogleOAuthToken(tokJSON, forEmail: email)
    }

    func refreshMultiAccountDashboard(queryLiveBalances: Bool = true) async {
        isRefreshingMultiAccounts = true
        defer { isRefreshingMultiAccounts = false }

        let cmd = queryLiveBalances ? ["accounts_status"] : ["accounts_list"]
        let out = await runBridgeCommand(cmd, installIfMissing: false)
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(MultiAccountStatusResponse.self, from: data),
              decoded.ok == true else {
            return
        }
        savedGoogleAccounts = decoded.accounts ?? []
        if queryLiveBalances {
            totalMultiAccountCU = decoded.total_balance ?? savedGoogleAccounts.reduce(0.0) { $0 + ($1.paid_balance ?? 0.0) }
            totalMultiAccountBurnRate = decoded.total_burn_rate ?? savedGoogleAccounts.reduce(0.0) { $0 + ($1.burn_rate_hourly ?? 0.0) }
            totalMultiAccountActiveVMs = decoded.total_active_vms ?? savedGoogleAccounts.reduce(0) { $0 + ($1.active_assignments ?? 0) }
        }
    }

    func switchToSavedGoogleAccount(_ email: String) async {
        let clean = email.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return }
        cancelColabWake(silent: true)
        cancelColabGPUQueue(silent: true)
        stopKeepaliveDaemon()
        stopPortForwarding()
        statusMessage = L("正在切换至账号 \(clean)...", "Switching to Google account \(clean)...")

        // 若 Keychain 中存有该账号凭证备份且本地桥接缺失时，自动先从 Keychain 恢复
        var out = await runBridgeCommand(["account_switch", clean], installIfMissing: false)
        if let data = out.data(using: .utf8),
           let decoded = try? JSONDecoder().decode(BridgeAuthStatusResponse.self, from: data),
           decoded.ok == false {
            let kcTok = EpochDeskKeychain.loadGoogleOAuthToken(forEmail: clean)
            if !kcTok.isEmpty, let pyBin = await ensureBridgePythonBin(installIfMissing: false) {
                let script = self.bridgeScript
                out = await withCheckedContinuation { continuation in
                    DispatchQueue.global(qos: .userInitiated).async {
                        let proc = Process()
                        proc.executableURL = URL(fileURLWithPath: pyBin)
                        proc.arguments = [script, "account_import", clean, "--activate"]
                        proc.environment = ProcessInfo.processInfo.environment.merging(
                            ["EPOCHDESK_IMPORT_TOKEN_JSON": kcTok]
                        ) { _, new in new }
                        let outPipe = Pipe()
                        proc.standardOutput = outPipe
                        proc.standardError = FileHandle.nullDevice
                        do {
                            try proc.run()
                            let d = outPipe.fileHandleForReading.readDataToEndOfFile()
                            proc.waitUntilExit()
                            let s = String(data: d, encoding: .utf8) ?? ""
                            continuation.resume(returning: Self.extractJSONPayload(from: s))
                        } catch {
                            continuation.resume(returning: "")
                        }
                    }
                }
            }
        }

        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(BridgeAuthStatusResponse.self, from: data),
              decoded.logged_in == true else {
            statusMessage = L("切换账号失败，请重新授权登录。", "Account switch failed. Please re-authorize.")
            return
        }

        colabServerURL = ""
        resetStaleRemoteRuntimeState(reason: "")
        cliLoggedIn = true
        accountEmail = decoded.email ?? clean
        officialCUBalance = decoded.paid_balance
        officialBurnRate = decoded.burn_rate_hourly
        activeVMCount = decoded.active_assignments ?? 0
        if let activeAccel = decoded.sessions?.first?.accelerator,
           let canonical = Self.canonicalWakeGPUChoice(from: activeAccel) {
            didSyncInitialSessionGPU = true
            setIfChanged(&wakeGPUChoice, canonical)
        } else {
            didSyncInitialSessionGPU = false
        }
        if let bal = decoded.paid_balance {
            totalBudgetCU = bal
        }
        statusMessage = L(
            "已切换账号 \(displayAccountLabel) · 可用余额 \(String(format: "%.2f", decoded.paid_balance ?? 0)) CU",
            "Switched to \(displayAccountLabel) · Balance \(String(format: "%.2f", decoded.paid_balance ?? 0)) CU"
        )
        await refreshMultiAccountDashboard(queryLiveBalances: true)
    }

    func removeSavedGoogleAccount(_ email: String) async {
        let clean = email.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return }
        _ = await runBridgeCommand(["account_remove", clean], installIfMissing: false)
        EpochDeskKeychain.deleteGoogleOAuthToken(forEmail: clean)
        savedGoogleAccounts.removeAll { $0.email.lowercased() == clean.lowercased() }
        statusMessage = L("已从多账号列表移除 \(clean)", "Removed \(clean) from saved accounts")
        await refreshMultiAccountDashboard(queryLiveBalances: false)
    }

    // MARK: - 6. 本地科研驾驶舱守护 (research_server.py :8790) & 多标签管理 & 遥测上报

    var researchServerScriptPath: String {
        LocalRuntimePaths.resolveBundledOrRepoFile("research_server.py")
    }

    var sshBridgeScriptPath: String {
        LocalRuntimePaths.resolveBundledOrRepoFile("ssh_bridge.py")
    }

    var researchServerBaseURL: String {
        "http://127.0.0.1:\(researchServerPort)"
    }

    func showResearchToast(_ message: String) {
        researchToastMessage = message
        statusMessage = message
        let captured = message
        Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 2_600_000_000)
            if self?.researchToastMessage == captured {
                self?.researchToastMessage = ""
            }
        }
    }

    func openResearchTab(title: String, url: String) {
        let trimmed = url.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        centerWorkspaceMode = .research
        if let existing = researchTabs.first(where: { $0.urlString == trimmed }) {
            activeResearchTabId = existing.id
            return
        }
        let tab = ResearchBrowserTab(
            id: UUID(),
            title: title.isEmpty ? trimmed : title,
            urlString: trimmed,
            isPinned: false,
            reloadNonce: 0
        )
        researchTabs.append(tab)
        activeResearchTabId = tab.id
    }

    func closeResearchTab(_ id: UUID) {
        guard let idx = researchTabs.firstIndex(where: { $0.id == id }), !researchTabs[idx].isPinned else { return }
        // A terminal tab closes with its session; TerminalCenter drops the tab.
        if let sessionID = researchTabs[idx].terminalSessionID, TerminalCenter.shared.session(id: sessionID) != nil {
            TerminalCenter.shared.terminate(sessionID)
            return
        }
        researchTabs.remove(at: idx)
        if activeResearchTabId == id {
            activeResearchTabId = researchTabs.last?.id ?? ResearchBrowserTab.cockpitTabId
        }
    }

    func reloadActiveResearchTab() {
        guard let idx = researchTabs.firstIndex(where: { $0.id == activeResearchTabId }) else { return }
        researchTabs[idx].reloadNonce += 1
    }

    private func isResearchServerHealthy() async -> Bool {
        guard let url = URL(string: "\(researchServerBaseURL)/health") else { return false }
        var req = URLRequest(url: url)
        req.timeoutInterval = 1.8
        if let (_, resp) = try? await URLSession.shared.data(for: req),
           (resp as? HTTPURLResponse)?.statusCode == 200 {
            return true
        }
        return false
    }

    func ensureResearchServerRunning(forceRestart: Bool = false) async {
        if !forceRestart {
            if await isResearchServerHealthy() {
                let wasRunning = researchServerRunning
                researchServerRunning = true
                researchServerStatusText = L("科研驾驶舱服务运行中 (:\(researchServerPort))", "Research Server live (:\(researchServerPort))")
                if !wasRunning {
                    if ResearchWebViewController.shared.needsRecovery(for: ResearchBrowserTab.cockpitTabId),
                       let idx = researchTabs.firstIndex(where: { $0.id == ResearchBrowserTab.cockpitTabId }) {
                        researchTabs[idx].reloadNonce += 1
                    }
                    appendLocalLog(
                        source: .research,
                        level: .success,
                        message: L("本地科研驾驶舱已就绪 → http://127.0.0.1:\(researchServerPort)", "Local Research Server ready -> http://127.0.0.1:\(researchServerPort)")
                    )
                }
                return
            }
            if let proc = researchServerProcess, proc.isRunning {
                return
            }
        } else {
            stopResearchServer()
        }

        let script = researchServerScriptPath
        guard FileManager.default.fileExists(atPath: script) else {
            researchServerRunning = false
            researchServerStatusText = L("未找到 research_server.py（等待后端模块就绪）", "research_server.py not found yet")
            return
        }

        let pyBin = await ensureBridgePythonBin(installIfMissing: false)
            ?? LocalRuntimePaths.findSystemPython3()
            ?? "/usr/bin/python3"

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pyBin)
        proc.arguments = [script, "--host", "127.0.0.1", "--port", "\(researchServerPort)"]
        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe

        let lineBuffer = KeepalivePipeLineBuffer()
        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty else { return }
            let lines = lineBuffer.appendAndExtractLines(data)
            guard !lines.isEmpty else { return }
            Task { @MainActor [weak self] in
                guard let self else { return }
                for line in lines {
                    if line.contains("RESEARCH_READY") || line.contains("127.0.0.1:\(self.researchServerPort)") {
                        self.researchServerRunning = true
                        self.researchServerStatusText = L("科研驾驶舱运行中 (:\(self.researchServerPort))", "Research Cockpit live (:\(self.researchServerPort))")
                    }
                    self.liveConsoleLines.append("[Research] \(line)")
                }
            }
        }

        proc.terminationHandler = { [weak self] _ in
            pipe.fileHandleForReading.readabilityHandler = nil
            Task { @MainActor [weak self] in
                guard let self else { return }
                if self.researchServerProcess === proc {
                    self.researchServerProcess = nil
                    self.researchServerRunning = false
                    self.researchServerStatusText = L("已停止", "Stopped")
                }
            }
        }

        do {
            try proc.run()
            researchServerProcess = proc
            researchServerStatusText = L("正在启动科研驾驶舱服务 (:\(researchServerPort))...", "Starting Research Server (:\(researchServerPort))...")
            // 轮询健康检查，就绪后自动刷新驾驶舱 Tab 0
            for _ in 0..<15 {
                try? await Task.sleep(nanoseconds: 400_000_000)
                if await isResearchServerHealthy() {
                    researchServerRunning = true
                    researchServerStatusText = L("科研驾驶舱运行中 (:\(researchServerPort))", "Research Cockpit live (:\(researchServerPort))")
                    if let idx = researchTabs.firstIndex(where: { $0.id == ResearchBrowserTab.cockpitTabId }) {
                        researchTabs[idx].reloadNonce += 1
                    }
                    return
                }
            }
        } catch {
            researchServerRunning = false
            researchServerStatusText = L("启动失败: \(error.localizedDescription)", "Start failed: \(error.localizedDescription)")
        }
    }

    func stopResearchServer() {
        if let proc = researchServerProcess, proc.isRunning {
            proc.terminate()
        }
        researchServerProcess = nil
        researchServerRunning = false
        researchServerStatusText = L("已停止", "Stopped")
    }

    func pushTelemetryToResearchServer(
        source: String,
        host: String,
        gpuName: String,
        gpuUtil: Double?,
        vramUsedGB: Double,
        vramTotalGB: Double,
        ramUsedGB: Double,
        diskFreeGB: Double,
        cuRate: Double = 0.0,
        sessionCU: Double = 0.0,
        hourlyCost: Double = 0.0,
        currency: String = "CU",
        tempC: Double = 0.0,
        powerW: Double = 0.0,
        runId: String = ""
    ) {
        guard researchServerRunning else { return }
        let now = Date()
        if source == "colab" {
            guard now.timeIntervalSince(lastColabTelemetryPushAt) >= 3.0 else { return }
            lastColabTelemetryPushAt = now
        } else {
            guard now.timeIntervalSince(lastSSHTelemetryPushAt) >= 3.0 else { return }
            lastSSHTelemetryPushAt = now
        }
        guard let url = URL(string: "\(researchServerBaseURL)/api/telemetry") else { return }
        var payload: [String: Any] = [
            "source": source,
            "host": host,
            "gpu_name": gpuName,
            "vram_used_gb": vramUsedGB,
            "vram_total_gb": vramTotalGB,
            "ram_used_gb": ramUsedGB,
            "disk_free_gb": diskFreeGB,
            "cu_rate": cuRate,
            "session_cu": sessionCU,
            "hourly_cost": hourlyCost,
            "currency": currency,
            "temp_c": tempC,
            "power_w": powerW,
            "run_id": runId
        ]
        if let gpuUtil { payload["gpu_util"] = gpuUtil }
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        req.timeoutInterval = 2.0
        Task.detached {
            _ = try? await URLSession.shared.data(for: req)
        }
    }

    // MARK: - 7. SSH 远程算力后端集成 (ssh_bridge.py)

    var sshCudaVisibleDevices: String {
        sshSelectedGPUIndices.sorted().map(String.init).joined(separator: ",")
    }

    func toggleSSHGPUSelection(_ index: Int) {
        if sshSelectedGPUIndices.contains(index) {
            sshSelectedGPUIndices.remove(index)
        } else {
            sshSelectedGPUIndices.insert(index)
        }
    }

    func selectIdleSSHGPUs() {
        let idle = sshGPUs.filter { gpu in
            let used = gpu.vram_used_mb ?? 0
            let total = max(1, gpu.vram_total_mb ?? 1)
            let util = gpu.util_pct ?? 0
            return (used / total) < 0.15 && util < 15
        }.map(\.index)
        if !idle.isEmpty {
            sshSelectedGPUIndices = Set(idle)
            showResearchToast("CUDA_VISIBLE_DEVICES=\(sshCudaVisibleDevices)")
        } else if let best = sshGPUs.min(by: { ($0.vram_used_mb ?? 0) < ($1.vram_used_mb ?? 0) }) {
            sshSelectedGPUIndices = [best.index]
            showResearchToast(L("无完全空闲卡，已选显存最空卡 GPU \(best.index)", "Picked least-used GPU \(best.index)"))
        }
    }

    func runSSHBridgeCommand(
        _ args: [String],
        timeoutSec: TimeInterval = 45,
        extraEnv: [String: String] = [:]
    ) async -> String {
        let script = sshBridgeScriptPath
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
                    extraEnv: extraEnv
                ) else {
                    continuation.resume(returning: "")
                    return
                }
                continuation.resume(returning: Self.extractJSONPayload(from: raw))
            }
        }
    }

    func refreshSSHHosts() async {
        let out = await runSSHBridgeCommand(["hosts"])
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(SSHHostsResponse.self, from: data),
              decoded.ok == true else {
            return
        }
        sshHosts = decoded.hosts ?? []
        if selectedSSHHostAlias.isEmpty || !sshHosts.contains(where: { $0.alias == selectedSSHHostAlias }),
           let first = sshHosts.first {
            selectedSSHHostAlias = first.alias
        } else {
            loadSSHModelDestDirForCurrentHost()
        }
        await refreshSSHForwards()
    }

    func saveSSHHost(_ host: SSHHostConfig) async {
        guard let jsonData = try? JSONEncoder().encode(host),
              let jsonStr = String(data: jsonData, encoding: .utf8) else { return }
        let out = await runSSHBridgeCommand(["save_host", "--json", jsonStr])
        if out.contains("\"ok\": true") || out.contains("\"ok\":true") {
            await refreshSSHHosts()
            selectedSSHHostAlias = host.alias
            sshStatusMessage = L("已保存 SSH 主机 \(host.alias)", "Saved SSH host \(host.alias)")
        } else {
            sshStatusMessage = L("保存 SSH 主机失败", "Failed to save SSH host")
        }
    }

    func deleteSSHHost(alias: String) async {
        let out = await runSSHBridgeCommand(["delete_host", "--alias", alias])
        if out.contains("\"ok\": true") || out.contains("\"ok\":true") {
            if selectedSSHHostAlias == alias { selectedSSHHostAlias = "" }
            await refreshSSHHosts()
            sshStatusMessage = L("已删除 SSH 主机 \(alias)", "Deleted SSH host \(alias)")
        }
    }

    func connectSSHHost() async {
        let host = selectedSSHHostAlias.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !host.isEmpty else { return }
        sshConnecting = true
        sshStatusMessage = L("正在建立 ControlMaster 连接至 \(host)...", "Connecting ControlMaster to \(host)...")
        defer { sshConnecting = false }

        let out = await runSSHBridgeCommand(["connect", "--host", host])
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(SSHConnectResponse.self, from: data),
              decoded.ok == true else {
            let errMsg = (try? JSONDecoder().decode(SSHConnectResponse.self, from: out.data(using: .utf8) ?? Data()))?.error ?? L("连接失败，请检查 SSH 配置或密钥", "Connection failed")
            sshConnected = false
            sshStatusMessage = errMsg
            liveConsoleLines.append("[SSH \(host)] \(errMsg)")
            return
        }
        sshConnected = true
        sshConnectedAt = Date()
        sshUptimeSeconds = 0
        sshStatusMessage = L("已连接 \(host)（ControlMaster 复用中）", "Connected to \(host) (ControlMaster active)")
        appendLocalLog(source: .ssh, level: .success, message: L("已连接 \(host)（ControlMaster 复用）", "Connected to \(host) via ControlMaster"))
        await pollSSHHostStatus()
        await refreshSSHForwards()
        startSSHStatusPolling()
        Task {
            await probeSSHEnvironment(force: true)
            await refreshSSHLocalModels()
        }
    }

    func disconnectSSHHost() async {
        let host = selectedSSHHostAlias.trimmingCharacters(in: .whitespacesAndNewlines)
        stopSSHStatusPolling()
        if !host.isEmpty {
            _ = await runSSHBridgeCommand(["disconnect", "--host", host])
            sshServeSessions.removeAll { $0.host == host }
        } else {
            sshServeSessions.removeAll()
        }
        sshConnected = false
        sshEnvSeq += 1
        sshLocalModelsSeq += 1
        isProbingSSHEnv = false
        isLoadingSSHModels = false
        sshEnvInfo = nil
        sshLocalModels = []
        lastSSHDownloadTmux = ""
        sshConnectedAt = nil
        sshUptimeSeconds = 0
        sshGPUs = []
        sshTmuxSessions = []
        sshSlurmJobs = []
        sshStatusMessage = L("已断开 SSH 连接", "SSH disconnected")
    }

    func startSSHStatusPolling() {
        stopSSHStatusPolling()
        sshBackgroundTickCount = 0
        sshPollTimer = Timer.scheduledTimer(withTimeInterval: 10.0, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self, self.sshConnected else { return }
                // Adaptive polling: 10s while active in foreground, 30s while backgrounded.
                if !NSApp.isActive {
                    self.sshBackgroundTickCount += 1
                    if self.sshBackgroundTickCount % 3 != 0 {
                        return
                    }
                } else {
                    self.sshBackgroundTickCount = 0
                }
                if let connectedAt = self.sshConnectedAt {
                    self.setIfChanged(&self.sshUptimeSeconds, Int(Date().timeIntervalSince(connectedAt)))
                }
                await self.pollSSHHostStatus()
            }
        }
        sshPollTimer?.tolerance = 1.5
    }

    func stopSSHStatusPolling() {
        sshPollTimer?.invalidate()
        sshPollTimer = nil
    }

    func pollSSHHostStatus() async {
        guard !isPollingSSHStatus else { return }
        isPollingSSHStatus = true
        defer { isPollingSSHStatus = false }

        let host = selectedSSHHostAlias.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !host.isEmpty else { return }
        let out = await runSSHBridgeCommand(["status", "--host", host])
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(SSHHostStatusResponse.self, from: data) else {
            return
        }
        if decoded.ok != true {
            if let err = decoded.error, !err.isEmpty {
                sshStatusMessage = err
            }
            return
        }
        setIfChanged(&sshConnected, decoded.connected ?? true)
        if let connectedAt = sshConnectedAt {
            setIfChanged(&sshUptimeSeconds, Int(Date().timeIntervalSince(connectedAt)))
        }
        setIfChanged(&sshGPUs, decoded.gpus ?? [])
        setIfChanged(&sshRamUsedGB, decoded.ram_used_gb ?? 0.0)
        setIfChanged(&sshRamTotalGB, decoded.ram_total_gb ?? 0.0)
        setIfChanged(&sshDiskFreeGB, decoded.disk_free_gb ?? 0.0)
        setIfChanged(&sshDiskTotalGB, decoded.disk_total_gb ?? 0.0)
        setIfChanged(&sshTmuxSessions, decoded.tmux_sessions ?? [])
        if let activeTmux = decoded.tmux_sessions {
            let activeNames = Set(activeTmux.map(\.name))
            let filteredSessions = sshServeSessions.filter { sess in
                !(sess.host == host && !activeNames.contains(sess.tmux_session))
            }
            if filteredSessions.count != sshServeSessions.count {
                sshServeSessions = filteredSessions
            }
        }
        setIfChanged(&sshSlurmJobs, decoded.slurm_jobs ?? [])
        if let envs = decoded.conda_envs {
            setIfChanged(&sshCondaEnvs, envs)
        }
        if sshWorkingDir.isEmpty, let cwd = decoded.cwd, !cwd.isEmpty {
            sshWorkingDir = cwd
        }

        // 上报 SSH 实时硬件遥测到本地科研驾驶舱
        let primaryGPU = sshGPUs.first
        let vramUsedGB = sshGPUs.reduce(0.0) { $0 + (($1.vram_used_mb ?? 0.0) / 1024.0) }
        let vramTotalGB = sshGPUs.reduce(0.0) { $0 + (($1.vram_total_mb ?? 0.0) / 1024.0) }
        let samples = sshGPUs.compactMap(\.util_pct)
        let avgUtil = samples.isEmpty ? nil : samples.reduce(0.0, +) / Double(samples.count)
        let maxTempC = sshGPUs.compactMap(\.temp_c).max() ?? 0.0
        let totalPowerW = sshGPUs.reduce(0.0) { $0 + ($1.power_w ?? 0.0) }
        let hostCfg = sshHosts.first(where: { $0.alias == host })
        pushTelemetryToResearchServer(
            source: "ssh",
            host: host,
            gpuName: primaryGPU?.name ?? decoded.hostname ?? host,
            gpuUtil: avgUtil,
            vramUsedGB: vramUsedGB,
            vramTotalGB: vramTotalGB,
            ramUsedGB: sshRamUsedGB,
            diskFreeGB: sshDiskFreeGB,
            cuRate: 0.0,
            sessionCU: 0.0,
            hourlyCost: hostCfg?.hourly_cost ?? 0.0,
            currency: hostCfg?.currency ?? "CNY",
            tempC: maxTempC,
            powerW: totalPowerW
        )
    }

    func runSSHExec(command: String, tmuxSession: String = "") async {
        let host = selectedSSHHostAlias.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !host.isEmpty else { return }
        sshExecRunning = true
        defer { sshExecRunning = false }

        var args = ["exec", "--host", host, "--cmd", command]
        if !sshWorkingDir.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            args += ["--cwd", sshWorkingDir.trimmingCharacters(in: .whitespacesAndNewlines)]
        }
        if !sshSelectedCondaEnv.isEmpty {
            args += ["--conda-env", sshSelectedCondaEnv]
        }
        if !sshCudaVisibleDevices.isEmpty {
            args += ["--cuda-devices", sshCudaVisibleDevices]
        }
        if !tmuxSession.isEmpty {
            args += ["--tmux", tmuxSession]
        }
        liveConsoleLines.append("[SSH \(host)]$ \(command)")
        let out = await runSSHBridgeCommand(args, timeoutSec: 180)
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(SSHExecResponse.self, from: data) else {
            liveConsoleLines.append("[SSH \(host)] 执行无返回或解析失败")
            return
        }
        if let stdout = decoded.stdout, !stdout.isEmpty {
            for line in stdout.components(separatedBy: .newlines) where !line.isEmpty {
                liveConsoleLines.append("[SSH] \(line)")
            }
        }
        if let stderr = decoded.stderr, !stderr.isEmpty {
            for line in stderr.components(separatedBy: .newlines) where !line.isEmpty {
                liveConsoleLines.append("[SSH stderr] \(line)")
            }
        }
        if let err = decoded.error, !err.isEmpty {
            liveConsoleLines.append("[SSH error] \(err)")
        }
        if !tmuxSession.isEmpty {
            await pollSSHHostStatus()
        }
    }

    func tailSSHTmuxSession(name: String) async {
        let host = selectedSSHHostAlias.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !host.isEmpty else { return }
        let out = await runSSHBridgeCommand(["tmux_tail", "--host", host, "--session", name, "--lines", "120"])
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(SSHTmuxTailResponse.self, from: data),
              decoded.ok == true else {
            appendLocalLog(
                source: .ssh,
                level: .error,
                message: "[tmux:\(name)] " + L("无法拉取日志", "Failed to fetch logs")
            )
            return
        }
        appendLocalLog(
            source: .ssh,
            level: .info,
            message: "──── [SSH \(host) · tmux:\(name)] ────"
        )
        for line in (decoded.output ?? "").components(separatedBy: .newlines) {
            let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else { continue }
            appendLocalLog(source: .ssh, level: LogLevel.infer(from: trimmed), message: trimmed)
        }
    }

    func refreshSSHForwards() async {
        let out = await runSSHBridgeCommand(["forward_list"])
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(SSHForwardListResponse.self, from: data),
              decoded.ok == true else {
            return
        }
        sshForwards = decoded.forwards ?? []
    }

    @discardableResult
    func startSSHForward(mode: String, localPort: Int, remotePort: Int) async -> SSHForwardItem? {
        let host = selectedSSHHostAlias.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !host.isEmpty else { return nil }
        let out = await runSSHBridgeCommand([
            "forward_start",
            "--host", host,
            "--mode", mode,
            "--local-port", "\(localPort)",
            "--remote-port", "\(remotePort)"
        ])
        guard let data = out.data(using: .utf8),
              let decoded = try? JSONDecoder().decode(SSHForwardStartResponse.self, from: data),
              decoded.ok == true,
              let fwd = decoded.forward else {
            let errMsg = (try? JSONDecoder().decode(SSHForwardStartResponse.self, from: out.data(using: .utf8) ?? Data()))?.error ?? "Forward failed"
            sshStatusMessage = errMsg
            liveConsoleLines.append("[SSH Forward] \(errMsg)")
            return nil
        }
        await refreshSSHForwards()
        let dirTag = mode == "remote" ? "-R" : "-L"
        liveConsoleLines.append("[SSH Forward] \(dirTag) \(host) :\(localPort) ↔ :\(remotePort)")
        return fwd
    }

    func stopSSHForward(id: String) async {
        _ = await runSSHBridgeCommand(["forward_stop", "--id", id])
        for idx in sshServeSessions.indices where sshServeSessions[idx].forward_id == id {
            sshServeSessions[idx].forward_id = nil
            sshServeSessions[idx].local_url = ""
        }
        await refreshSSHForwards()
    }
}
