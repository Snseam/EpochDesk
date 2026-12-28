import SwiftUI
import AppKit

// MARK: - StudioViewModel 扩展：分布式多设备联邦监控与 EasyTier `--no-tun` 自组网

extension StudioViewModel {

    var onlineRemoteMeshNodeCount: Int {
        meshFederated.nodes.filter { !$0.node.is_local && $0.node.isOnline }.count
    }

    var remoteMeshNodes: [FederatedNodeEnvelope] {
        meshFederated.nodes.filter { !$0.node.is_local }
    }

    var hasRemoteMeshNodes: Bool {
        !remoteMeshNodes.isEmpty
    }

    var hasDegradedMeshNode: Bool {
        remoteMeshNodes.contains { !$0.node.isOnline }
    }

    var isEasyTierDownloading: Bool {
        let s = meshStatus.easytier.download.status
        return s == "downloading" || s == "verifying" || s == "extracting"
    }

    // MARK: - HTTP Client (Loopback :8790 /api/mesh/*)

    private func meshRequestRaw(
        path: String,
        method: String = "GET",
        bodyObj: Any? = nil,
        timeoutSec: TimeInterval = 20
    ) async -> (Data, Int)? {
        guard researchServerRunning,
              let url = URL(string: "\(researchServerBaseURL)\(path)") else { return nil }
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.timeoutInterval = timeoutSec
        if let bodyObj, let bodyData = try? JSONSerialization.data(withJSONObject: bodyObj) {
            req.httpBody = bodyData
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse else {
            return nil
        }
        return (data, http.statusCode)
    }

    // MARK: - Lifecycle & Polling

    func loadMeshState() async {
        await refreshMeshStatus()
        await refreshMeshFederated()
        rescheduleMeshPolling()
    }

    func rescheduleMeshPolling() {
        stopMeshPolling()
        guard meshStatus.config.enabled || hasRemoteMeshNodes else { return }
        meshPollTimer = Timer.scheduledTimer(withTimeInterval: 8.0, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self, self.researchServerRunning else { return }
                await self.refreshMeshFederated()
                if self.activeRailTab == .mesh || self.isEasyTierDownloading {
                    await self.refreshMeshStatus()
                }
            }
        }
        meshPollTimer?.tolerance = 1.5
    }

    func stopMeshPolling() {
        meshPollTimer?.invalidate()
        meshPollTimer = nil
    }

    func refreshMeshStatus() async {
        guard let (data, code) = await meshRequestRaw(path: "/api/mesh/status"),
              (200...299).contains(code),
              let decoded = try? JSONDecoder().decode(MeshStatusPayload.self, from: data) else {
            return
        }
        setIfChanged(&meshStatus, decoded)
    }

    func refreshMeshFederated() async {
        guard let (data, code) = await meshRequestRaw(path: "/api/mesh/federated"),
              (200...299).contains(code),
              let decoded = try? JSONDecoder().decode(FederatedMonitorPayload.self, from: data) else {
            return
        }
        setIfChanged(&meshFederated, decoded)
        // Reset selected node scope if removed
        if selectedMonitorNodeId != "all" && selectedMonitorNodeId != "local" {
            let exists = decoded.nodes.contains { $0.node.node_id == selectedMonitorNodeId }
            if !exists {
                selectedMonitorNodeId = "all"
            }
        }
    }

    func syncLocalColabQueueToMesh() {
        guard researchServerRunning, meshStatus.config.enabled else { return }
        let payload: [String: Any] = [
            "colab_queue": [
                "active": isQueuingColab,
                "gpu": colabQueueTargetGPU,
                "status": colabQueueState,
                "attempt": colabQueueAttempt,
                "elapsed_seconds": colabQueueElapsedSec,
                "message": colabQueueLastError,
            ]
        ]
        Task {
            _ = await meshRequestRaw(path: "/api/mesh/local_colab_queue", method: "POST", bodyObj: payload, timeoutSec: 5)
        }
    }

    // MARK: - Config Update & Explicit Consent Gate

    func saveMeshConfig(
        _ nextConfig: MeshConfig,
        consentConfirmed: Bool = false,
        acknowledgedPeers: [String]? = nil
    ) async {
        meshLastError = ""
        // Proactive client-side consent gate before sending community_public enablement
        if nextConfig.enabled && nextConfig.transport.mode == "easytier" && nextConfig.transport.easytier.relay_mode == "community_public" {
            let consent = nextConfig.transport.easytier.public_relay_consent
            let peers = nextConfig.transport.easytier.community_peers.isEmpty
                ? meshStatus.default_community_peers
                : nextConfig.transport.easytier.community_peers
            let alreadyAccepted = consent.accepted
                && consent.consent_version >= meshStatus.consent_version
                && Set(peers).isSubset(of: Set(consent.acknowledged_peers))
            if !alreadyAccepted && !consentConfirmed {
                pendingMeshConsent = MeshPendingConsentContext(
                    peers: peers,
                    isJoinFlow: false,
                    pendingConfig: nextConfig
                )
                showMeshConsentSheet = true
                return
            }
        }

        // If enabling EasyTier and binary is not installed yet, trigger on-demand download first
        if nextConfig.enabled && nextConfig.transport.mode == "easytier" && !meshStatus.easytier.binary.installed {
            let dlOK = await downloadEasyTierBinary(
                mirrorBase: nextConfig.transport.easytier.download_mirror_base,
                force: false
            )
            if !dlOK {
                return
            }
        }

        guard let encoded = try? JSONEncoder().encode(nextConfig),
              var dict = (try? JSONSerialization.jsonObject(with: encoded)) as? [String: Any] else {
            return
        }
        if consentConfirmed {
            dict["consent_confirmed"] = true
            if let acknowledgedPeers {
                dict["acknowledged_peers"] = acknowledgedPeers
            }
        }

        isMeshBusy = true
        defer { isMeshBusy = false }

        guard let (data, code) = await meshRequestRaw(path: "/api/mesh/config", method: "POST", bodyObj: dict, timeoutSec: 30) else {
            meshLastError = L("科研驾驶舱本地服务未启动，无法保存组网配置", "Local server is not running; cannot save mesh config")
            return
        }

        if code == 409,
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           (obj["code"] as? String) == "CONSENT_REQUIRED" {
            let peers = (obj["peers"] as? [String]) ?? meshStatus.default_community_peers
            pendingMeshConsent = MeshPendingConsentContext(
                peers: peers,
                isJoinFlow: false,
                pendingConfig: nextConfig
            )
            showMeshConsentSheet = true
            return
        }

        if let decoded = try? JSONDecoder().decode(MeshStatusPayload.self, from: data) {
            if decoded.ok && (200...299).contains(code) {
                setIfChanged(&meshStatus, decoded)
                await refreshMeshFederated()
                rescheduleMeshPolling()
                showResearchToast(
                    decoded.config.enabled
                        ? L("分布式节点共享已更新", "Mesh sharing updated")
                        : L("已暂停分布式节点共享", "Mesh sharing paused")
                )
            } else {
                meshLastError = decoded.error ?? L("保存组网配置失败 (HTTP \(code))", "Failed to save mesh config (HTTP \(code))")
                showResearchToast(meshLastError)
            }
        }
    }

    func confirmPendingMeshConsent() async {
        guard let ctx = pendingMeshConsent else { return }
        showMeshConsentSheet = false
        pendingMeshConsent = nil
        if ctx.isJoinFlow {
            await joinMeshNode(pairURI: ctx.pendingPairURI, acceptPublicRelayConsent: true)
        } else if var cfg = ctx.pendingConfig {
            cfg.enabled = true
            cfg.transport.mode = "easytier"
            cfg.transport.easytier.relay_mode = "community_public"
            await saveMeshConfig(cfg, consentConfirmed: true, acknowledgedPeers: ctx.peers)
        }
    }

    func downloadEasyTierBinary(mirrorBase: String = "", force: Bool = false) async -> Bool {
        meshLastError = ""
        isMeshBusy = true
        defer { isMeshBusy = false }

        let body: [String: Any] = [
            "mirror_base": mirrorBase,
            "force": force,
            "async": true,
        ]
        guard let (_, code) = await meshRequestRaw(path: "/api/mesh/easytier/download", method: "POST", bodyObj: body, timeoutSec: 15),
              (200...299).contains(code) else {
            meshLastError = L("启动 EasyTier 按需下载失败", "Failed to start EasyTier binary download")
            return false
        }

        // Poll progress until ready or error (up to 180s)
        for _ in 0..<450 {
            try? await Task.sleep(nanoseconds: 400_000_000)
            await refreshMeshStatus()
            let st = meshStatus.easytier.download.status
            if st == "ready" || meshStatus.easytier.binary.installed {
                showResearchToast(L("EasyTier 二进制下载并校验 SHA-256 完成", "EasyTier binary downloaded & SHA-256 verified"))
                return true
            }
            if st == "error" {
                meshLastError = meshStatus.easytier.download.error.isEmpty
                    ? L("EasyTier 下载或校验失败", "EasyTier download or checksum verification failed")
                    : meshStatus.easytier.download.error
                showResearchToast(meshLastError)
                return false
            }
        }
        meshLastError = L("EasyTier 下载超时，可在设置中配置镜像源重试", "EasyTier download timed out; try setting a mirror in Settings")
        return false
    }

    // MARK: - Invite, Join, Revoke, Discover & Wake Reconnect

    func createMeshInvite(label: String = "") async {
        meshLastError = ""
        if !meshStatus.config.enabled {
            var next = meshStatus.config
            next.enabled = true
            await saveMeshConfig(next)
            guard meshStatus.config.enabled else { return }
        }
        isMeshBusy = true
        defer { isMeshBusy = false }

        guard let (data, code) = await meshRequestRaw(
            path: "/api/mesh/invite",
            method: "POST",
            bodyObj: ["role": "viewer", "ttl_sec": 300, "label": label],
            timeoutSec: 15
        ),
              let res = try? JSONDecoder().decode(MeshInviteResult.self, from: data) else {
            meshLastError = L("生成配对码失败", "Failed to generate pairing code")
            return
        }
        if (200...299).contains(code) && res.ok {
            activeMeshInvite = res
            showMeshInviteSheet = true
        } else {
            meshLastError = res.error ?? L("无法生成配对码", "Could not create invite")
            showResearchToast(meshLastError)
        }
    }

    func joinMeshNode(pairURI: String, acceptPublicRelayConsent: Bool = false) async {
        let trimmed = pairURI.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        meshLastError = ""
        isMeshBusy = true
        defer { isMeshBusy = false }

        guard let (data, code) = await meshRequestRaw(
            path: "/api/mesh/join",
            method: "POST",
            bodyObj: [
                "pair_uri": trimmed,
                "accept_public_relay_consent": acceptPublicRelayConsent,
            ],
            timeoutSec: 25
        ) else {
            meshLastError = L("无法连接本地服务执行配对", "Local server unavailable for pairing")
            return
        }

        if code == 409,
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           (obj["code"] as? String) == "CONSENT_REQUIRED" {
            let peers = (obj["peers"] as? [String]) ?? meshStatus.default_community_peers
            showMeshJoinSheet = false
            pendingMeshConsent = MeshPendingConsentContext(
                peers: peers,
                isJoinFlow: true,
                pendingPairURI: trimmed
            )
            showMeshConsentSheet = true
            return
        }

        if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           (obj["ok"] as? Bool) == true {
            showMeshJoinSheet = false
            await refreshMeshStatus()
            await refreshMeshFederated()
            rescheduleMeshPolling()
            showResearchToast(L("已配对并订阅远端节点", "Paired and subscribed to remote node"))
        } else {
            let errMsg = ((try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["error"] as? String)
                ?? L("配对失败 (HTTP \(code))", "Pairing failed (HTTP \(code))")
            meshLastError = errMsg
            showResearchToast(errMsg)
        }
    }

    func revokeMeshPeer(peerId: String) async {
        _ = await meshRequestRaw(path: "/api/mesh/peers/revoke", method: "POST", bodyObj: ["peer_id": peerId], timeoutSec: 10)
        await refreshMeshStatus()
        showResearchToast(L("已吊销该设备的访问权限", "Revoked device access"))
    }

    func removeMeshHost(nodeId: String) async {
        let encoded = nodeId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? nodeId
        _ = await meshRequestRaw(path: "/api/mesh/hosts/\(encoded)", method: "DELETE", timeoutSec: 10)
        await refreshMeshStatus()
        await refreshMeshFederated()
        showResearchToast(L("已移除远端节点订阅", "Removed remote node"))
    }

    func discoverLanMeshNodes() async {
        isDiscoveringLanNodes = true
        defer { isDiscoveringLanNodes = false }
        guard let (data, code) = await meshRequestRaw(path: "/api/mesh/lan/discover", method: "GET", timeoutSec: 10),
              (200...299).contains(code),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let list = obj["discovered"],
              let listData = try? JSONSerialization.data(withJSONObject: list),
              let decoded = try? JSONDecoder().decode([MeshLanDiscoveredNode].self, from: listData) else {
            return
        }
        lanDiscoveredNodes = decoded
    }

    func reconnectMeshAfterWake() {
        guard meshStatus.config.enabled || hasRemoteMeshNodes else { return }
        Task {
            try? await Task.sleep(nanoseconds: 2_000_000_000)
            _ = await meshRequestRaw(path: "/api/mesh/reconnect", method: "POST", bodyObj: [:], timeoutSec: 10)
            await refreshMeshStatus()
            await refreshMeshFederated()
        }
    }
}
