import Foundation
import SwiftUI
import AppKit
import CoreImage
import CoreImage.CIFilterBuiltins

// MARK: - 分布式联邦监控与 EasyTier 自组网 Swift 模型 (RFC-001)

struct MeshPublicRelayConsent: Codable, Equatable, Hashable {
    var accepted: Bool = false
    var accepted_at: String? = nil
    var consent_version: Int = 1
    var acknowledged_peers: [String] = []
}

struct MeshEasyTierConfig: Codable, Equatable, Hashable {
    var network_name: String = ""
    var virtual_ip_mode: String = "dhcp"
    var static_virtual_ip: String = ""
    var no_tun: Bool = true
    var socks5_port: Int = 0
    var rpc_portal_port: Int = 0
    var relay_mode: String = "lan_only" // lan_only | community_public | custom_self_hosted
    var public_relay_consent: MeshPublicRelayConsent = MeshPublicRelayConsent()
    var community_peers: [String] = ["tcp://public.easytier.top:11010"]
    var custom_peers: [String] = []
    var binary_source: String = "auto"
    var custom_binary_dir: String = ""
    var download_mirror_base: String = ""
}

struct MeshTransportConfig: Codable, Equatable, Hashable {
    var mode: String = "lan_direct" // lan_direct | external_vpn | easytier
    var lan_mdns_enabled: Bool = true
    var external_vpn_interface: String = "auto"
    var easytier: MeshEasyTierConfig = MeshEasyTierConfig()
}

struct MeshPrivacyConfig: Codable, Equatable, Hashable {
    var mask_colab_email: Bool = true
    var mask_ssh_hostname_ip: Bool = false
    var share_colab: Bool = true
    var share_ssh: Bool = true
    var share_live_probe: Bool = true
    var share_alerts: Bool = true
    var share_research_overview: Bool = true
}

struct MeshGatewayConfig: Codable, Equatable, Hashable {
    var port: Int = 8792
    var lan_expose: Bool = false
    var tls_enabled: Bool = true
    var tls_cert_sha256: String = ""
}

struct MeshConfig: Codable, Equatable, Hashable {
    var version: Int = 1
    var enabled: Bool = false
    var node_id: String = ""
    var display_name: String = ""
    var role_default_for_invites: String = "viewer"
    var gateway: MeshGatewayConfig = MeshGatewayConfig()
    var privacy: MeshPrivacyConfig = MeshPrivacyConfig()
    var transport: MeshTransportConfig = MeshTransportConfig()

    static let `default` = MeshConfig()
}

struct MeshEndpointItem: Codable, Equatable, Hashable, Identifiable {
    var id: String { "\(kind):\(host):\(port)" }
    var kind: String
    var host: String
    var port: Int
}

struct MeshNodeMeta: Codable, Equatable, Hashable {
    var node_id: String = ""
    var display_name: String = ""
    var is_local: Bool = false
    var role: String = "viewer"
    var status: String = "offline" // online | degraded | stale | offline | revoked | connecting
    var transport: String = "local" // local | lan | external_vpn | easytier_p2p | easytier_relay
    var rtt_ms: Double? = nil
    var loss_rate: Double? = nil
    var virtual_ip: String? = nil
    var last_heartbeat_at: String? = nil
    var last_error: String? = nil
    var epochdesk_version: String? = nil

    var isOnline: Bool { status == "online" }
    var isStaleOrDegraded: Bool { status == "stale" || status == "degraded" }

    var statusColor: Color {
        switch status {
        case "online": return .green
        case "degraded", "stale", "connecting": return .orange
        case "revoked": return .red
        default: return .secondary
        }
    }

    var transportBadgeText: String {
        let lat = rtt_ms.map { " \(Int($0.rounded()))ms" } ?? ""
        switch transport {
        case "local": return L("本机", "Local")
        case "lan": return "LAN\(lat)"
        case "external_vpn": return "VPN\(lat)"
        case "easytier_p2p": return "P2P\(lat)"
        case "easytier_relay": return L("中继", "Relay") + lat
        case "easytier": return "Mesh\(lat)"
        default: return transport.uppercased() + lat
        }
    }
}

struct MeshColabQueueSnapshot: Codable, Equatable, Hashable {
    var active: Bool = false
    var gpu: String = ""
    var status: String = ""
    var attempt: Int? = nil
    var max_attempts: Int? = nil
    var elapsed_seconds: Int? = nil
    var next_retry_seconds: Int? = nil
    var message: String? = nil
    var updated_at: String? = nil
}

struct MeshLiveProbeTarget: Codable, Equatable, Hashable, Identifiable {
    var id: String { "\(host):\(pid ?? 0):\(run_id)" }
    var watcher_id: String = ""
    var host: String = ""
    var pid: Int? = nil
    var run_id: String = ""
    var run_name: String = ""
    var source_type: String = ""
    var status: String = "active"
    var latest_step: Int? = nil
    var latest_metrics: [String: Double]? = nil
    var updated_at: String? = nil

    enum CodingKeys: String, CodingKey {
        case watcher_id, host, pid, run_id, run_name, source_type, status, latest_step, latest_metrics, updated_at
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.watcher_id = (try? c.decodeIfPresent(String.self, forKey: .watcher_id)) ?? ""
        self.host = (try? c.decodeIfPresent(String.self, forKey: .host)) ?? ""
        self.pid = try? c.decodeIfPresent(Int.self, forKey: .pid)
        self.run_id = (try? c.decodeIfPresent(String.self, forKey: .run_id)) ?? ""
        self.run_name = (try? c.decodeIfPresent(String.self, forKey: .run_name)) ?? ""
        self.source_type = (try? c.decodeIfPresent(String.self, forKey: .source_type)) ?? ""
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "active"
        self.latest_step = try? c.decodeIfPresent(Int.self, forKey: .latest_step)
        self.latest_metrics = try? c.decodeIfPresent([String: Double].self, forKey: .latest_metrics)
        self.updated_at = try? c.decodeIfPresent(String.self, forKey: .updated_at)
    }
}

struct MeshLiveProbeSummary: Codable, Equatable, Hashable {
    var active_targets: [MeshLiveProbeTarget] = []
}

struct FederatedNodeEnvelope: Codable, Equatable, Identifiable {
    var id: String { node.node_id }
    var schema_version: Int = 1
    var node: MeshNodeMeta
    var seq: Int = 0
    var generated_at: String? = nil
    var last_poll_at: String? = nil
    var colab_snapshot: ColabMonitorSnapshot? = nil
    var colab_queue: MeshColabQueueSnapshot? = nil
    var ssh_snapshots: [SSHHostLiveSnapshot] = []
    var watched_processes: [WatchedProcessItem] = []
    var alerts: [MonitorAlertItem] = []
    var live_probe_summary: MeshLiveProbeSummary? = nil
}

struct FederatedAlertItem: Codable, Equatable, Identifiable {
    var id: String { composite_id.isEmpty ? "\(source_node_id)::\(alert_id)" : composite_id }
    var alert_id: String = ""
    var composite_id: String = ""
    var rule: String = ""
    var level: String = "info"
    var backend: String = ""
    var target: String = ""
    var title: String = ""
    var message: String = ""
    var created_at: String = ""
    var acknowledged: Bool = false
    var source_node_id: String = ""
    var source_node_name: String = ""
    var is_local_node: Bool = true

    enum CodingKeys: String, CodingKey {
        case alert_id = "id"
        case composite_id, rule, level, backend, target, title, message, created_at, acknowledged
        case source_node_id, source_node_name, is_local_node
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.alert_id = (try? c.decodeIfPresent(String.self, forKey: .alert_id)) ?? ""
        self.composite_id = (try? c.decodeIfPresent(String.self, forKey: .composite_id)) ?? ""
        self.rule = (try? c.decodeIfPresent(String.self, forKey: .rule)) ?? ""
        self.level = (try? c.decodeIfPresent(String.self, forKey: .level)) ?? "info"
        self.backend = (try? c.decodeIfPresent(String.self, forKey: .backend)) ?? ""
        self.target = (try? c.decodeIfPresent(String.self, forKey: .target)) ?? ""
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.message = (try? c.decodeIfPresent(String.self, forKey: .message)) ?? ""
        self.created_at = (try? c.decodeIfPresent(String.self, forKey: .created_at)) ?? ""
        self.acknowledged = (try? c.decodeIfPresent(Bool.self, forKey: .acknowledged)) ?? false
        self.source_node_id = (try? c.decodeIfPresent(String.self, forKey: .source_node_id)) ?? ""
        self.source_node_name = (try? c.decodeIfPresent(String.self, forKey: .source_node_name)) ?? ""
        self.is_local_node = (try? c.decodeIfPresent(Bool.self, forKey: .is_local_node)) ?? true
    }
}

struct FederatedSummary: Codable, Equatable {
    var total_nodes: Int = 1
    var online_nodes: Int = 1
    var remote_nodes: Int = 0
    var active_colab_nodes: Int = 0
    var total_ssh_hosts: Int = 0
    var online_ssh_hosts: Int = 0
    var unread_alerts: Int = 0
}

struct FederatedMonitorPayload: Codable, Equatable {
    var ok: Bool = true
    var generated_at: String? = nil
    var summary: FederatedSummary = FederatedSummary()
    var nodes: [FederatedNodeEnvelope] = []
    var alerts: [FederatedAlertItem] = []
}

struct MeshInboundClientItem: Codable, Equatable, Identifiable {
    var id: String { peer_id }
    var peer_id: String
    var client_node_id: String? = nil
    var label: String = ""
    var device_kind: String = "macos_app"
    var role: String = "viewer"
    var created_at: String? = nil
    var last_seen_at: String? = nil
    var revoked: Bool = false

    var deviceIcon: String {
        switch device_kind {
        case "web_browser": return "safari"
        case "cli": return "terminal"
        default: return "laptopcomputer"
        }
    }
}

struct MeshOutboundHostItem: Codable, Equatable, Identifiable {
    var id: String { node_id }
    var node_id: String
    var peer_id: String = ""
    var display_name: String = ""
    var role: String = "viewer"
    var transport_hint: String = "lan"
    var endpoints: [MeshEndpointItem] = []
    var enabled: Bool = true
    var added_at: String? = nil
    var live: MeshNodeMeta? = nil
}

struct MeshEasyTierPeerInfo: Codable, Equatable, Identifiable {
    var id: String { "\(hostname)_\(ipv4)" }
    var ipv4: String = ""
    var hostname: String = ""
    var cost: String = ""
    var connection_type: String = "relay"
    var lat_ms: Double? = nil
    var loss_rate: Double? = nil
    var tunnel_proto: String? = nil
    var nat_type: String? = nil
}

struct MeshEasyTierTopology: Codable, Equatable {
    var running: Bool = false
    var virtual_ip: String = ""
    var hostname: String = ""
    var nat_type: String = ""
    var peers: [MeshEasyTierPeerInfo] = []
    var updated_at: String = ""
}

struct MeshBinaryInfo: Codable, Equatable {
    var installed: Bool = false
    var source: String = "none"
    var version: String = ""
    var core_path: String = ""
    var cli_path: String = ""
    var expected_size_bytes: Int? = nil
}

struct MeshBinaryDownloadState: Codable, Equatable {
    var status: String = "idle"
    var progress: Double = 0.0
    var bytes_downloaded: Int = 0
    var total_bytes: Int = 0
    var version: String = ""
    var error: String = ""
}

struct MeshEasyTierStatus: Codable, Equatable {
    var running: Bool = false
    var pid: Int? = nil
    var rpc_portal_port: Int = 0
    var socks5_port: Int = 0
    var started_at: String? = nil
    var last_error: String = ""
    var topology: MeshEasyTierTopology = MeshEasyTierTopology()
    var binary: MeshBinaryInfo = MeshBinaryInfo()
    var download: MeshBinaryDownloadState = MeshBinaryDownloadState()
    var recent_logs: [String] = []
}

struct MeshGatewayRuntimeStatus: Codable, Equatable {
    var running: Bool = false
    var bind: String = ""
    var port: Int = 8792
    var tls_enabled: Bool = true
    var tls_cert_sha256: String = ""
    var endpoints: [MeshEndpointItem] = []
}

struct MeshVpnInterface: Codable, Equatable, Identifiable {
    var id: String { "\(kind):\(interface):\(ip)" }
    var kind: String
    var interface: String
    var ip: String
}

struct MeshNetworkInfo: Codable, Equatable {
    var primary_lan_ip: String = ""
    var lan_ips: [String] = []
    var vpn_interfaces: [MeshVpnInterface] = []
    var hostname: String = ""
}

struct MeshStatusPayload: Codable, Equatable {
    var ok: Bool = true
    var code: String? = nil
    var error: String? = nil
    var peers: [String]? = nil
    var config: MeshConfig = .default
    var gateway: MeshGatewayRuntimeStatus = MeshGatewayRuntimeStatus()
    var network: MeshNetworkInfo = MeshNetworkInfo()
    var easytier: MeshEasyTierStatus = MeshEasyTierStatus()
    var inbound_clients: [MeshInboundClientItem] = []
    var outbound_hosts: [MeshOutboundHostItem] = []
    var consent_version: Int = 1
    var default_community_peers: [String] = ["tcp://public.easytier.top:11010"]
    var self_hosted_relay_snippet: String = ""
}

struct MeshWebURLItem: Codable, Equatable, Identifiable {
    var id: String { "\(kind):\(url)" }
    var kind: String
    var url: String
}

struct MeshInviteResult: Codable, Equatable {
    var ok: Bool = false
    var error: String? = nil
    var pair_uri: String = ""
    var pair_code: String = ""
    var role: String = "viewer"
    var expires_at: String = ""
    var ttl_sec: Int = 300
    var endpoints: [MeshEndpointItem] = []
    var web_urls: [MeshWebURLItem] = []
}

struct MeshLanDiscoveredNode: Codable, Equatable, Identifiable {
    var id: String { node_id.isEmpty ? "\(ip):\(port)" : node_id }
    var display_name: String
    var node_id: String
    var version: String
    var hostname: String
    var ip: String
    var port: Int
    var transport: String
}

struct MeshPendingConsentContext: Equatable {
    var peers: [String]
    var isJoinFlow: Bool
    var pendingPairURI: String = ""
    var pendingConfig: MeshConfig? = nil
}

// MARK: - 纯原生 CoreImage 二维码生成器（零第三方库）

enum MeshQRCodeGenerator {
    static func nsImage(from text: String, dimension: CGFloat = 188) -> NSImage? {
        guard !text.isEmpty, let data = text.data(using: .utf8) else { return nil }
        let filter = CIFilter.qrCodeGenerator()
        filter.message = data
        filter.correctionLevel = "M"
        guard let output = filter.outputImage else { return nil }
        let scale = dimension / max(output.extent.width, 1)
        let scaled = output.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
        let ctx = CIContext()
        guard let cgImg = ctx.createCGImage(scaled, from: scaled.extent) else { return nil }
        return NSImage(cgImage: cgImg, size: NSSize(width: dimension, height: dimension))
    }
}
