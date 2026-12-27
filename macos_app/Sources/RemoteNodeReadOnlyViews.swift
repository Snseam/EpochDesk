import SwiftUI
import AppKit

// MARK: - 多节点原生只读组件（用于重做 ⌘5 监控抽屉 & ⌘1 Colab / ⌘2 SSH 节点上下文切换）

struct MultiNodeScopeBar: View {
    @ObservedObject var vm: StudioViewModel
    let palette: StudioPalette

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                scopePill(
                    id: "all",
                    title: L("全部 (\(vm.meshFederated.nodes.count))", "All (\(vm.meshFederated.nodes.count))"),
                    dotColor: vm.onlineRemoteMeshNodeCount > 0 ? .green : palette.brandAccent,
                    subtitle: nil
                )
                scopePill(
                    id: "local",
                    title: L("本机", "Local"),
                    dotColor: .green,
                    subtitle: nil
                )
                ForEach(vm.remoteMeshNodes) { env in
                    let rttText = env.node.rtt_ms.map { "\(Int($0.rounded()))ms" }
                    scopePill(
                        id: env.node.node_id,
                        title: env.node.display_name,
                        dotColor: env.node.statusColor,
                        subtitle: env.node.isOnline ? rttText : L("离线", "Off")
                    )
                }
            }
            .padding(.horizontal, 1)
        }
        .accessibilityIdentifier("monitor.nodeScopeBar")
    }

    private func scopePill(id: String, title: String, dotColor: Color, subtitle: String?) -> some View {
        let selected = vm.selectedMonitorNodeId == id
        return Button {
            withAnimation(.easeInOut(duration: 0.14)) {
                vm.selectedMonitorNodeId = id
            }
        } label: {
            HStack(spacing: 5) {
                Circle()
                    .fill(dotColor)
                    .frame(width: 6, height: 6)
                Text(title)
                    .font(.system(size: 10.5, weight: selected ? .bold : .medium))
                    .lineLimit(1)
                if let subtitle, !subtitle.isEmpty {
                    Text(subtitle)
                        .font(.system(size: 9.5, design: .monospaced))
                        .foregroundStyle(.secondary)
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(
                Capsule().fill(selected ? Color.accentColor.opacity(0.18) : Color.primary.opacity(0.05))
            )
            .overlay(
                Capsule().strokeBorder(selected ? Color.accentColor.opacity(0.65) : Color.clear, lineWidth: 1)
            )
        }
        .buttonStyle(.plain)
    }
}

struct NodeReadOnlyHeaderBadge: View {
    let node: MeshNodeMeta

    var body: some View {
        HStack(spacing: 5) {
            StatusDot(color: node.statusColor)
            Text(node.display_name)
                .font(.system(size: 11, weight: .bold))
                .lineLimit(1)
            Text(node.transportBadgeText)
                .font(.system(size: 9.5, weight: .semibold, design: .monospaced))
                .padding(.horizontal, 5)
                .padding(.vertical, 1)
                .background(Capsule().fill(Color.accentColor.opacity(0.14)))
            Spacer(minLength: 4)
            Label(L("只读", "Read-Only"), systemImage: "lock.fill")
                .font(.system(size: 9.5, weight: .semibold))
                .foregroundStyle(.secondary)
                .padding(.horizontal, 5.5)
                .padding(.vertical, 1.5)
                .background(Capsule().fill(Color.primary.opacity(0.06)))
        }
    }
}

struct RemoteNodeStaleBanner: View {
    let node: MeshNodeMeta

    var body: some View {
        if !node.isOnline {
            HStack(spacing: 6) {
                Image(systemName: node.status == "revoked" ? "hand.raised.fill" : "exclamationmark.triangle.fill")
                    .font(.system(size: 10.5))
                    .foregroundStyle(node.status == "revoked" ? .red : .orange)
                Text(bannerText)
                    .font(.system(size: 10.5))
                    .foregroundStyle(node.status == "revoked" ? .red : .orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(7)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 7)
                    .fill((node.status == "revoked" ? Color.red : Color.orange).opacity(0.12))
            )
        }
    }

    private var bannerText: String {
        switch node.status {
        case "revoked":
            return L("访问授权已被宿主吊销，请重新配对", "Access revoked by host; please pair again")
        case "stale", "degraded":
            let ts = MonitorFormatting.shortTimestamp(node.last_heartbeat_at ?? "")
            return L("节点暂时失联，正在显示 \(ts.isEmpty ? "上次" : ts) 缓存快照", "Node unreachable; showing cached snapshot (\(ts))")
        default:
            return L("节点离线（\(node.last_error ?? "等待重连")）", "Node offline (\(node.last_error ?? "reconnecting"))")
        }
    }
}

// MARK: - 远端节点 Colab 只读卡片

struct RemoteColabMonitorCard: View {
    let envelope: FederatedNodeEnvelope
    let palette: StudioPalette

    var body: some View {
        let snap = envelope.colab_snapshot
        let queue = envelope.colab_queue
        let activeVMs = snap?.active_assignments ?? 0
        let badge: String? = (queue?.active == true)
            ? L("排队中", "Queuing")
            : (activeVMs > 0 ? L("运行中", "Running") : L("只读", "RO"))

        return SidebarCard(
            title: L("Colab · \(envelope.node.display_name)", "Colab · \(envelope.node.display_name)"),
            icon: "cloud",
            badge: badge
        ) {
            VStack(alignment: .leading, spacing: 8) {
                NodeReadOnlyHeaderBadge(node: envelope.node)
                RemoteNodeStaleBanner(node: envelope.node)

                if let queue, queue.active {
                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 5) {
                            Image(systemName: "hourglass")
                                .font(.system(size: 10.5, weight: .semibold))
                                .foregroundStyle(.orange)
                            Text(L("单机型排队中：\(queue.gpu)（第 \(queue.attempt ?? 1) 次）", "Single-GPU Queuing: \(queue.gpu) (attempt #\(queue.attempt ?? 1))"))
                                .font(.system(size: 11, weight: .semibold))
                                .foregroundStyle(.orange)
                        }
                        if let msg = queue.message, !msg.isEmpty {
                            Text(msg)
                                .font(.system(size: 10))
                                .foregroundStyle(.secondary)
                                .lineLimit(2)
                        }
                    }
                    .padding(7)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(RoundedRectangle(cornerRadius: 7).fill(Color.orange.opacity(0.11)))
                }

                if let snap, snap.logged_in {
                    HStack(spacing: 8) {
                        if let email = snap.email, !email.isEmpty {
                            Text(email)
                                .font(.system(size: 11, design: .monospaced))
                                .lineLimit(1)
                                .truncationMode(.middle)
                        }
                        Spacer()
                        if let bal = snap.paid_balance {
                            Text("\(fmt(bal, 1)) CU")
                                .font(.system(size: 11, weight: .bold, design: .monospaced))
                                .foregroundStyle(palette.brandAccent)
                        }
                        if let burn = snap.burn_rate_hourly, burn > 0 {
                            Text("\(fmt(burn, 2))/h")
                                .font(.system(size: 10, design: .monospaced))
                                .foregroundStyle(.orange)
                        }
                    }

                    if !snap.eligible_gpus.isEmpty {
                        Text(L("可用机型：\(snap.eligible_gpus.joined(separator: " · "))", "Eligible: \(snap.eligible_gpus.joined(separator: " · "))"))
                            .font(.system(size: 10, design: .monospaced))
                            .foregroundStyle(.secondary)
                    }

                    if let gpus = snap.gpus, !gpus.isEmpty {
                        ForEach(gpus, id: \.index) { gpu in
                            RemoteGPUCompactRow(gpu: gpu, palette: palette)
                        }
                    }
                } else {
                    Text(L("该节点未共享或未登录 Colab 账号", "Colab not shared or signed out on this node"))
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                }

                Text(L("仅观察模式 · 唤醒/停机等扣费操作需在宿主设备进行", "Read-only observer · Wake/stop actions remain on host"))
                    .font(.system(size: 9.5))
                    .foregroundStyle(.secondary)
            }
        }
    }
}

// MARK: - 远端节点 SSH 只读卡片组

struct RemoteSSHMonitorCard: View {
    let envelope: FederatedNodeEnvelope
    let palette: StudioPalette

    private var onlineCount: Int {
        envelope.ssh_snapshots.filter { $0.ok && $0.connected }.count
    }

    var body: some View {
        SidebarCard(
            title: L("SSH · \(envelope.node.display_name)", "SSH · \(envelope.node.display_name)"),
            icon: "server.rack",
            badge: "\(onlineCount)/\(envelope.ssh_snapshots.count)"
        ) {
            VStack(alignment: .leading, spacing: 8) {
                NodeReadOnlyHeaderBadge(node: envelope.node)
                RemoteNodeStaleBanner(node: envelope.node)

                if envelope.ssh_snapshots.isEmpty {
                    Text(L("该节点暂无共享的 SSH 主机监控", "No shared SSH hosts on this node"))
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                } else {
                    ForEach(envelope.ssh_snapshots, id: \.alias) { host in
                        VStack(alignment: .leading, spacing: 5) {
                            HStack(spacing: 6) {
                                StatusDot(color: (host.ok && host.connected) ? .green : .red)
                                Text(host.alias)
                                    .font(.system(size: 11.5, weight: .bold))
                                if let hn = host.hostname, !hn.isEmpty, hn != host.alias {
                                    Text(hn)
                                        .font(.system(size: 10, design: .monospaced))
                                        .foregroundStyle(.secondary)
                                        .lineLimit(1)
                                }
                                Spacer()
                                if let cost = host.hourly_cost, cost > 0 {
                                    Text("\(host.currency ?? "$")\(fmt(cost, 2))/h")
                                        .font(.system(size: 9.5, design: .monospaced))
                                        .foregroundStyle(.orange)
                                }
                            }

                            if let gpus = host.gpus, !gpus.isEmpty {
                                ForEach(gpus, id: \.index) { gpu in
                                    RemoteGPUCompactRow(gpu: gpu, palette: palette)
                                }
                            } else if let err = host.error, !err.isEmpty {
                                Text(err)
                                    .font(.system(size: 10))
                                    .foregroundStyle(.red)
                                    .lineLimit(2)
                            }

                            // 关联该主机的 Live Probe 活跃训练摘要
                            let targets = (envelope.live_probe_summary?.active_targets ?? []).filter { $0.host == host.alias }
                            ForEach(targets) { tg in
                                HStack(spacing: 5) {
                                    Image(systemName: "waveform.path.ecg")
                                        .font(.system(size: 9.5))
                                        .foregroundStyle(palette.brandAccent)
                                    Text("\(tg.run_name.isEmpty ? tg.run_id : tg.run_name) · step \(tg.latest_step ?? 0)")
                                        .font(.system(size: 10, design: .monospaced))
                                        .lineLimit(1)
                                    Spacer()
                                }
                                .padding(.horizontal, 6)
                                .padding(.vertical, 3)
                                .background(RoundedRectangle(cornerRadius: 5).fill(palette.brandAccent.opacity(0.10)))
                            }
                        }
                        .padding(8)
                        .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.035)))
                    }
                }
            }
        }
    }
}

struct RemoteGPUCompactRow: View {
    let gpu: SSHGPUInfo
    let palette: StudioPalette

    var body: some View {
        let usedGB = (gpu.vram_used_mb ?? 0) / 1024.0
        let totalGB = max((gpu.vram_total_mb ?? 0) / 1024.0, 0.01)
        let ratio = min(max(usedGB / totalGB, 0), 1)
        let util = Int((gpu.util_pct ?? 0).rounded())
        VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 4) {
                Text("GPU\(gpu.index) \(gpu.name ?? "GPU")")
                    .font(.system(size: 10, weight: .semibold, design: .monospaced))
                    .lineLimit(1)
                Spacer()
                Text("\(util)% · \(fmt(usedGB, 1))/\(fmt(totalGB, 0))G")
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
                if let temp = gpu.temp_c {
                    Text("\(Int(temp.rounded()))°C")
                        .font(.system(size: 9.5, design: .monospaced))
                        .foregroundStyle(temp >= 83 ? .red : .secondary)
                }
            }
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color.primary.opacity(0.08))
                    Capsule()
                        .fill(ratio >= 0.9 ? Color.red : (ratio >= 0.75 ? Color.orange : palette.brandAccent))
                        .frame(width: geo.size.width * ratio)
                }
            }
            .frame(height: 4.5)
        }
    }
}

// MARK: - ⌘1 Colab / ⌘2 SSH 顶部轻量节点切换条

struct DrawerNodeContextPicker: View {
    @ObservedObject var vm: StudioViewModel
    @Binding var selectedNodeId: String

    var body: some View {
        if vm.hasRemoteMeshNodes {
            HStack(spacing: 6) {
                Image(systemName: "point.3.connected.trianglepath.dotted")
                    .font(.system(size: 10.5))
                    .foregroundStyle(Color.accentColor)
                Picker(L("查看节点", "Node"), selection: $selectedNodeId) {
                    Text(L("本机（可控制）", "Local (Controllable)")).tag("local")
                    ForEach(vm.remoteMeshNodes) { env in
                        Text("\(env.node.display_name) (\(L("只读", "RO")))").tag(env.node.node_id)
                    }
                }
                .labelsHidden()
                .controlSize(.small)
                Spacer()
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .background(RoundedRectangle(cornerRadius: 8).fill(Color.accentColor.opacity(0.08)))
        }
    }
}
