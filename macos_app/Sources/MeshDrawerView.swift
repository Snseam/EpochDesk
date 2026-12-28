import SwiftUI
import AppKit

// MARK: - Rail 第 6 项：分布式节点与自组网抽屉 (⌘6)

struct MeshDrawerView: View {
    @ObservedObject var vm: StudioViewModel
    let palette: StudioPalette
    let openSettings: (SettingsTab) -> Void

    private var cfg: MeshConfig { vm.meshStatus.config }

    private var transportModeLabel: String {
        switch cfg.transport.mode {
        case "easytier": return "EasyTier --no-tun"
        case "external_vpn": return L("已有虚拟网", "Existing VPN")
        default: return L("局域网直连", "LAN Direct")
        }
    }

    var body: some View {
        VStack(spacing: 12) {
            masterStatusCard
            if cfg.transport.mode == "easytier" {
                easytierStatusCard
            }
            outboundHostsCard
            inboundClientsCard
            lanDiscoveryCard
        }
        .onAppear {
            Task {
                await vm.refreshMeshStatus()
                await vm.refreshMeshFederated()
            }
        }
    }

    // MARK: - 1. 本机节点与组网主控卡

    private var masterStatusCard: some View {
        SidebarCard(
            title: L("分布式共享与自组网", "Mesh & Multi-Device"),
            icon: "point.3.connected.trianglepath.dotted",
            badge: cfg.enabled ? transportModeLabel : L("未启用", "Off")
        ) {
            VStack(alignment: .leading, spacing: 9) {
                HStack {
                    Toggle(isOn: Binding(
                        get: { cfg.enabled },
                        set: { newVal in
                            var next = cfg
                            next.enabled = newVal
                            Task { await vm.saveMeshConfig(next) }
                        }
                    )) {
                        Text(L("启用本机共享 / 组网", "Enable Node Sharing / Mesh"))
                            .font(.system(size: 12, weight: .semibold))
                    }
                    .toggleStyle(.switch)
                    .controlSize(.mini)
                    .accessibilityIdentifier("mesh.masterToggle")

                    Spacer()

                    Button {
                        Task {
                            await vm.refreshMeshStatus()
                            await vm.refreshMeshFederated()
                        }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                            .font(.system(size: 11, weight: .semibold))
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.mini)

                    Button {
                        openSettings(.mesh)
                    } label: {
                        Image(systemName: "gearshape")
                            .font(.system(size: 11, weight: .semibold))
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.mini)
                    .help(L("组网模式、公共中继知情同意、自建服务器与隐私脱敏设置", "Mesh mode, relay consent, self-hosted relay & privacy settings"))
                }

                // 传输模式快速切换
                Picker(L("组网模式", "Transport"), selection: Binding(
                    get: { cfg.transport.mode },
                    set: { newMode in
                        var next = cfg
                        next.transport.mode = newMode
                        if newMode == "easytier" && next.transport.easytier.relay_mode == "lan_only" && !next.transport.easytier.public_relay_consent.accepted {
                            // Offer community public relay with explicit consent gate by default when switching to EasyTier
                            next.transport.easytier.relay_mode = "community_public"
                        }
                        Task { await vm.saveMeshConfig(next) }
                    }
                )) {
                    Text(L("局域网", "LAN")).tag("lan_direct")
                    Text(L("已有VPN", "VPN")).tag("external_vpn")
                    Text("EasyTier").tag("easytier")
                }
                .pickerStyle(.segmented)
                .controlSize(.small)

                // 本机节点摘要
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 5) {
                        StatusDot(color: vm.meshStatus.gateway.running ? .green : .secondary.opacity(0.45))
                        Text(cfg.display_name.isEmpty ? L("本机节点", "Local Node") : cfg.display_name)
                            .font(.system(size: 11.5, weight: .semibold))
                        Spacer()
                        if vm.meshStatus.gateway.running {
                            Text(":\(vm.meshStatus.gateway.port)")
                                .font(.system(size: 10, design: .monospaced))
                                .foregroundStyle(.secondary)
                        }
                    }
                    if !vm.meshStatus.network.primary_lan_ip.isEmpty {
                        Text("LAN: \(vm.meshStatus.network.primary_lan_ip)  ·  \(vm.meshStatus.easytier.topology.virtual_ip.isEmpty ? "ID: \(cfg.node_id.prefix(12))" : "VIP: \(vm.meshStatus.easytier.topology.virtual_ip)")")
                            .font(.system(size: 10, design: .monospaced))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                    }
                }

                if !vm.meshLastError.isEmpty {
                    Text(vm.meshLastError)
                        .font(.system(size: 10.5))
                        .foregroundStyle(.red)
                        .fixedSize(horizontal: false, vertical: true)
                }

                HStack(spacing: 6) {
                    Button {
                        Task { await vm.createMeshInvite() }
                    } label: {
                        Label(L("邀请 / 二维码", "Invite / QR"), systemImage: "qrcode")
                            .font(.system(size: 11, weight: .semibold))
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.small)
                    .disabled(vm.isMeshBusy)
                    .accessibilityIdentifier("mesh.inviteButton")

                    Button {
                        vm.meshLastError = ""
                        vm.showMeshJoinSheet = true
                    } label: {
                        Label(L("加入节点", "Join Node"), systemImage: "link.badge.plus")
                            .font(.system(size: 11, weight: .semibold))
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(vm.isMeshBusy)
                    .accessibilityIdentifier("mesh.joinButton")
                }
            }
        }
    }

    // MARK: - 2. EasyTier --no-tun 运行态与按需下载卡

    private var easytierStatusCard: some View {
        let et = vm.meshStatus.easytier
        let relayText: String = {
            switch cfg.transport.easytier.relay_mode {
            case "community_public":
                return cfg.transport.easytier.public_relay_consent.accepted
                    ? L("社区公共中继（已确认）", "Public Relay (Consented)")
                    : L("社区公共中继（待确认）", "Public Relay (Pending)")
            case "custom_self_hosted":
                return L("自建中继 (\(cfg.transport.easytier.custom_peers.count))", "Self-Hosted (\(cfg.transport.easytier.custom_peers.count))")
            default:
                return L("仅局域网（无外部中继）", "LAN Only (No Relay)")
            }
        }()

        return SidebarCard(
            title: L("EasyTier 用户态自组网", "EasyTier User-Space Mesh"),
            icon: "bolt.shield",
            badge: et.running ? L("运行中", "Running") : L("待机", "Idle")
        ) {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 6) {
                    Text(relayText)
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text("--no-tun")
                        .font(.system(size: 9.5, weight: .bold, design: .monospaced))
                        .foregroundStyle(Color.accentColor)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1.5)
                        .background(Capsule().fill(Color.accentColor.opacity(0.14)))
                }

                if vm.isEasyTierDownloading {
                    VStack(alignment: .leading, spacing: 4) {
                        ProgressView(value: et.download.progress)
                        Text(L("正在按需下载并校验 SHA-256 (\(Int(et.download.progress * 100))%)…", "Downloading & verifying SHA-256 (\(Int(et.download.progress * 100))%)…"))
                            .font(.system(size: 10.5))
                            .foregroundStyle(.secondary)
                    }
                } else if !et.binary.installed {
                    HStack(spacing: 8) {
                        Text(L("首次使用需按需下载 easytier-core（SHA-256 强校验）", "First-time use downloads easytier-core with SHA-256 verification"))
                            .font(.system(size: 10.5))
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                        Button(L("立即下载", "Download")) {
                            Task {
                                _ = await vm.downloadEasyTierBinary(
                                    mirrorBase: cfg.transport.easytier.download_mirror_base,
                                    force: false
                                )
                            }
                        }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.mini)
                    }
                } else {
                    HStack(spacing: 8) {
                        Text(L("虚拟 IP: \(et.topology.virtual_ip.isEmpty ? "分配中…" : et.topology.virtual_ip)", "VIP: \(et.topology.virtual_ip.isEmpty ? "Assigning…" : et.topology.virtual_ip)"))
                            .font(.system(size: 10.5, design: .monospaced))
                        Spacer()
                        let p2pCount = et.topology.peers.filter { $0.connection_type == "p2p" }.count
                        Text(L("对端 \(et.topology.peers.count) (P2P \(p2pCount))", "Peers \(et.topology.peers.count) (P2P \(p2pCount))"))
                            .font(.system(size: 10.5, design: .monospaced))
                            .foregroundStyle(.secondary)
                    }
                }

                if cfg.transport.easytier.relay_mode == "community_public" && !cfg.transport.easytier.public_relay_consent.accepted {
                    Button(L("查看说明并确认启用公共中继", "Review & Confirm Public Relay")) {
                        vm.pendingMeshConsent = MeshPendingConsentContext(
                            peers: cfg.transport.easytier.community_peers,
                            isJoinFlow: false,
                            pendingConfig: cfg
                        )
                        vm.showMeshConsentSheet = true
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.small)
                }
            }
        }
    }

    // MARK: - 3. 已订阅的远端宿主节点 (Outbound)

    private var outboundHostsCard: some View {
        SidebarCard(
            title: L("已订阅的远端节点", "Subscribed Remote Nodes"),
            icon: "display.2",
            badge: vm.meshStatus.outbound_hosts.isEmpty ? nil : "\(vm.onlineRemoteMeshNodeCount)/\(vm.meshStatus.outbound_hosts.count)"
        ) {
            if vm.meshStatus.outbound_hosts.isEmpty {
                Text(L("尚未订阅其他设备。在另一台 Mac 上生成配对码，点「加入节点」即可同步查看它的 Colab 与 SSH 算力。", "No remote nodes subscribed yet. Generate a pair code on another Mac and click Join Node."))
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                VStack(spacing: 8) {
                    ForEach(vm.meshStatus.outbound_hosts) { host in
                        let env = vm.meshFederated.nodes.first(where: { $0.node.node_id == host.node_id })
                        let meta = env?.node ?? host.live
                        HStack(alignment: .top, spacing: 8) {
                            StatusDot(color: meta?.statusColor ?? .secondary)
                                .padding(.top, 4)
                            VStack(alignment: .leading, spacing: 3) {
                                HStack(spacing: 5) {
                                    Text(meta?.display_name ?? host.display_name)
                                        .font(.system(size: 12, weight: .semibold))
                                        .lineLimit(1)
                                    Text(meta?.transportBadgeText ?? host.transport_hint.uppercased())
                                        .font(.system(size: 9.5, weight: .bold, design: .monospaced))
                                        .padding(.horizontal, 5)
                                        .padding(.vertical, 1)
                                        .background(Capsule().fill(Color.accentColor.opacity(0.14)))
                                }
                                let sshCount = env?.ssh_snapshots.count ?? 0
                                let hasColab = env?.colab_snapshot?.logged_in == true
                                Text(L(
                                    "\(hasColab ? "Colab · " : "")\(sshCount) 台 SSH · 🔒 只读",
                                    "\(hasColab ? "Colab · " : "")\(sshCount) SSH · 🔒 Read-Only"
                                ))
                                .font(.system(size: 10.5))
                                .foregroundStyle(.secondary)
                            }
                            Spacer()
                            Button {
                                vm.selectedMonitorNodeId = host.node_id
                                vm.selectRailTab(.monitor)
                            } label: {
                                Image(systemName: "eye")
                                    .font(.system(size: 11))
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.mini)
                            .help(L("在监控抽屉中查看该节点", "View this node in Monitor drawer"))

                            Button {
                                Task { await vm.removeMeshHost(nodeId: host.node_id) }
                            } label: {
                                Image(systemName: "trash")
                                    .font(.system(size: 10.5))
                                    .foregroundStyle(.red)
                            }
                            .buttonStyle(.borderless)
                            .help(L("移除节点订阅", "Remove node"))
                        }
                        .padding(8)
                        .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.035)))
                    }
                }
            }
        }
    }

    // MARK: - 4. 已授权查看本机的设备 (Inbound)

    private var inboundClientsCard: some View {
        SidebarCard(
            title: L("已授权访问本机的设备", "Authorized Viewer Devices"),
            icon: "person.badge.shield.checkmark",
            badge: vm.meshStatus.inbound_clients.isEmpty ? nil : "\(vm.meshStatus.inbound_clients.count)"
        ) {
            if vm.meshStatus.inbound_clients.isEmpty {
                Text(L("暂无其他设备连接本机。点击上方「邀请 / 二维码」即可让另一台 Mac 或手机浏览器只读查看本机算力。", "No external devices paired yet. Click Invite / QR to share read-only view with another Mac or mobile browser."))
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                VStack(spacing: 6) {
                    ForEach(vm.meshStatus.inbound_clients) { client in
                        HStack(spacing: 8) {
                            Image(systemName: client.deviceIcon)
                                .font(.system(size: 12))
                                .foregroundStyle(Color.accentColor)
                            VStack(alignment: .leading, spacing: 1) {
                                Text(client.label)
                                    .font(.system(size: 11.5, weight: .semibold))
                                    .lineLimit(1)
                                Text(L("只读 · 最近活跃 \(MonitorFormatting.shortTimestamp(client.last_seen_at ?? ""))", "Read-only · seen \(MonitorFormatting.shortTimestamp(client.last_seen_at ?? ""))"))
                                    .font(.system(size: 9.5, design: .monospaced))
                                    .foregroundStyle(.secondary)
                            }
                            Spacer()
                            Button(L("吊销", "Revoke")) {
                                Task { await vm.revokeMeshPeer(peerId: client.peer_id) }
                            }
                            .buttonStyle(.bordered)
                            .tint(.red)
                            .controlSize(.mini)
                        }
                        .padding(7)
                        .background(RoundedRectangle(cornerRadius: 7).fill(Color.primary.opacity(0.035)))
                    }
                }
            }
        }
    }

    // MARK: - 5. 局域网 mDNS 发现

    private var lanDiscoveryCard: some View {
        SidebarCard(
            title: L("局域网设备发现 (Bonjour)", "LAN Discovery (Bonjour)"),
            icon: "wifi"
        ) {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text(L("扫描同一 Wi-Fi 下开启共享的 EpochDesk", "Scan EpochDesk nodes on the same Wi-Fi"))
                        .font(.system(size: 10.5))
                        .foregroundStyle(.secondary)
                    Spacer()
                    Button {
                        Task { await vm.discoverLanMeshNodes() }
                    } label: {
                        if vm.isDiscoveringLanNodes {
                            ProgressView().controlSize(.mini)
                        } else {
                            Text(L("扫描", "Scan"))
                                .font(.system(size: 10.5, weight: .semibold))
                        }
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.mini)
                    .disabled(vm.isDiscoveringLanNodes)
                }

                if !vm.lanDiscoveredNodes.isEmpty {
                    ForEach(vm.lanDiscoveredNodes) { node in
                        HStack {
                            VStack(alignment: .leading, spacing: 1) {
                                Text(node.display_name)
                                    .font(.system(size: 11.5, weight: .semibold))
                                Text("\(node.ip):\(node.port)")
                                    .font(.system(size: 10, design: .monospaced))
                                    .foregroundStyle(.secondary)
                            }
                            Spacer()
                            Button(L("输入配对码", "Pair")) {
                                vm.showMeshJoinSheet = true
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.mini)
                        }
                        .padding(6)
                        .background(RoundedRectangle(cornerRadius: 7).fill(Color.primary.opacity(0.035)))
                    }
                }
            }
        }
    }
}
