import SwiftUI
import AppKit

// MARK: - 公共信令/中继节点显式知情同意弹窗 (Phase 2 Consent Gate)

struct MeshRelayConsentSheet: View {
    @ObservedObject var vm: StudioViewModel
    let openSettings: (SettingsTab) -> Void

    @State private var consentChecked: Bool = false

    private var peers: [String] {
        let list = vm.pendingMeshConsent?.peers ?? vm.meshStatus.default_community_peers
        return list.isEmpty ? ["tcp://public.easytier.top:11010"] : list
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 10) {
                Image(systemName: "shield.lefthalf.filled.badge.checkmark")
                    .font(.system(size: 26))
                    .foregroundStyle(Color.accentColor)
                VStack(alignment: .leading, spacing: 2) {
                    Text(L("启用跨公网自组网：社区公共信令 / 中继说明", "Enable Cross-NAT Mesh: Community Public Relay Notice"))
                        .font(.system(size: 15, weight: .bold))
                    Text(L("全程端到端加密 · 凭证永不离开宿主 · 需显式确认后启用", "End-to-end encrypted · Credentials stay on host · Explicit consent required"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            Divider()

            VStack(alignment: .leading, spacing: 10) {
                consentPoint(
                    icon: "network",
                    title: L("默认填入的社区公共节点", "Default Community Public Signaling/Relay Peers"),
                    detail: peers.joined(separator: ", ")
                )
                consentPoint(
                    icon: "arrow.triangle.branch",
                    title: L("流量如何流转", "How Traffic Flows"),
                    detail: L(
                        "优先仅用于 NAT 打洞建立设备间 P2P 直连；当双方均处于严格对称 NAT 导致打洞失败时，密文流量会经由该公共节点中继转发。",
                        "Used first for NAT hole-punching to establish direct P2P links. When strict symmetric NAT blocks P2P, encrypted traffic falls back through this relay."
                    )
                )
                consentPoint(
                    icon: "lock.shield",
                    title: L("端到端加密与凭证边界", "End-to-End Encryption & Credential Isolation"),
                    detail: L(
                        "网格使用本机随机生成的 256-bit 密钥全程加密（EasyTier --no-tun 用户态运行，免 sudo）。公共中继无法解密任何 Colab/SSH 监控、日志或曲线；你的 Google OAuth Token 和 SSH 私钥永不离开宿主设备。",
                        "Traffic is end-to-end encrypted with a random 256-bit secret (user-space EasyTier --no-tun, no sudo). Relays cannot decrypt telemetry or logs; Google OAuth tokens and SSH keys never leave the host."
                    )
                )
                consentPoint(
                    icon: "eye.trianglebadge.exclamationmark",
                    title: L("元数据透明告知", "Metadata Visibility Disclosure"),
                    detail: L(
                        "公共节点可见你的公网出口 IP、连接时间与加密数据包大小。如所在高校/机构有合规限制，请改用「自建中继服务器」或「仅局域网模式」。",
                        "Public relays can observe your public egress IP, connection time, and encrypted packet volume. If institutional policy restricts external relays, switch to a self-hosted relay or LAN-only mode."
                    )
                )
            }
            .padding(12)
            .background(RoundedRectangle(cornerRadius: 10).fill(Color.primary.opacity(0.04)))

            Toggle(isOn: $consentChecked) {
                Text(L(
                    "我已阅读并理解上述说明，同意默认填入并使用社区公共信令/中继节点",
                    "I have read and understood the above, and consent to using the default community public signaling/relay nodes"
                ))
                .font(.system(size: 12, weight: .semibold))
                .fixedSize(horizontal: false, vertical: true)
            }
            .toggleStyle(.checkbox)
            .accessibilityIdentifier("mesh.consentCheckbox")

            HStack(spacing: 8) {
                Button(L("改用自建服务器", "Use Self-Hosted Relay")) {
                    vm.showMeshConsentSheet = false
                    vm.pendingMeshConsent = nil
                    openSettings(.mesh)
                }
                .buttonStyle(.bordered)

                Button(L("仅用局域网", "LAN Only")) {
                    vm.showMeshConsentSheet = false
                    if var cfg = vm.pendingMeshConsent?.pendingConfig {
                        cfg.transport.mode = "lan_direct"
                        cfg.transport.easytier.relay_mode = "lan_only"
                        vm.pendingMeshConsent = nil
                        Task { await vm.saveMeshConfig(cfg) }
                    } else {
                        vm.pendingMeshConsent = nil
                    }
                }
                .buttonStyle(.bordered)

                Spacer()

                Button(L("取消", "Cancel")) {
                    vm.showMeshConsentSheet = false
                    vm.pendingMeshConsent = nil
                }
                .keyboardShortcut(.cancelAction)

                Button(L("确认并启用", "Confirm & Enable")) {
                    Task { await vm.confirmPendingMeshConsent() }
                }
                .buttonStyle(.borderedProminent)
                .disabled(!consentChecked)
                .accessibilityIdentifier("mesh.consentConfirmButton")
            }
        }
        .padding(20)
        .frame(width: 540)
    }

    private func consentPoint(icon: String, title: String, detail: String) -> some View {
        HStack(alignment: .top, spacing: 9) {
            Image(systemName: icon)
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(Color.accentColor)
                .frame(width: 18)
                .padding(.top, 1)
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.system(size: 12, weight: .semibold))
                Text(detail)
                    .font(.system(size: 11.5))
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}

// MARK: - 邀请设备配对码 & 二维码弹窗（同时支持原生 Mac 与手机/iPad 浏览器）

struct MeshInviteQRModal: View {
    @ObservedObject var vm: StudioViewModel
    @State private var inviteTab: Int = 0 // 0 = Native Mac, 1 = Mobile/Web Browser
    @State private var copiedTag: String = ""

    private var invite: MeshInviteResult? { vm.activeMeshInvite }

    private var activeQRText: String {
        guard let invite else { return "" }
        if inviteTab == 0 {
            return invite.pair_uri
        }
        return invite.web_urls.first?.url ?? invite.pair_uri
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Label(L("邀请设备查看当前节点（只读）", "Invite Device (Read-Only)"), systemImage: "qrcode")
                    .font(.system(size: 15, weight: .bold))
                Spacer()
                if let invite, !invite.expires_at.isEmpty {
                    Text(L("5 分钟一次性有效", "Single-use · 5m TTL"))
                        .font(.system(size: 11, weight: .medium, design: .monospaced))
                        .foregroundStyle(.orange)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2)
                        .background(Capsule().fill(Color.orange.opacity(0.14)))
                }
            }

            Picker("", selection: $inviteTab) {
                Text(L("另一台 Mac (EpochDesk)", "Another Mac (EpochDesk)")).tag(0)
                Text(L("手机 / iPad / 浏览器", "Mobile / iPad / Browser")).tag(1)
            }
            .pickerStyle(.segmented)

            if let invite {
                HStack(alignment: .top, spacing: 16) {
                    Group {
                        if let qrImg = MeshQRCodeGenerator.nsImage(from: activeQRText, dimension: 176) {
                            Image(nsImage: qrImg)
                                .interpolation(.none)
                                .resizable()
                                .frame(width: 176, height: 176)
                                .padding(8)
                                .background(RoundedRectangle(cornerRadius: 10).fill(Color.white))
                        } else {
                            RoundedRectangle(cornerRadius: 10)
                                .fill(Color.primary.opacity(0.06))
                                .frame(width: 192, height: 192)
                        }
                    }

                    VStack(alignment: .leading, spacing: 8) {
                        if inviteTab == 0 {
                            Text(L("在另一台 Mac 打开「节点组网 (⌘6) → 加入节点」，粘贴下方配对码：", "On another Mac, open Mesh (⌘6) → Join Node and paste:"))
                                .font(.system(size: 12))
                                .foregroundStyle(.secondary)
                            Text(invite.pair_uri)
                                .font(.system(size: 10.5, design: .monospaced))
                                .lineLimit(5)
                                .textSelection(.enabled)
                                .padding(8)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .background(RoundedRectangle(cornerRadius: 7).fill(Color.primary.opacity(0.05)))
                            Button {
                                NSPasteboard.general.clearContents()
                                NSPasteboard.general.setString(invite.pair_uri, forType: .string)
                                copiedTag = "uri"
                            } label: {
                                Label(
                                    copiedTag == "uri" ? L("已复制配对码", "Copied Pair URI") : L("复制 Mac 配对码", "Copy Mac Pair URI"),
                                    systemImage: copiedTag == "uri" ? "checkmark" : "doc.on.doc"
                                )
                            }
                            .buttonStyle(.borderedProminent)
                        } else {
                            Text(L("手机/iPad 扫码或打开下方链接即可直接查看实时 Colab 与 SSH 状态（免装 App）：", "Scan with iPhone/iPad or open the link below in any browser (no app required):"))
                                .font(.system(size: 12))
                                .foregroundStyle(.secondary)
                            ForEach(invite.web_urls) { item in
                                HStack(spacing: 6) {
                                    Text(item.kind.uppercased())
                                        .font(.system(size: 9.5, weight: .bold, design: .monospaced))
                                        .padding(.horizontal, 5)
                                        .padding(.vertical, 2)
                                        .background(Capsule().fill(Color.accentColor.opacity(0.15)))
                                    Text(item.url)
                                        .font(.system(size: 10.5, design: .monospaced))
                                        .lineLimit(1)
                                        .truncationMode(.middle)
                                        .textSelection(.enabled)
                                    Spacer()
                                    Button {
                                        NSPasteboard.general.clearContents()
                                        NSPasteboard.general.setString(item.url, forType: .string)
                                        copiedTag = item.id
                                    } label: {
                                        Image(systemName: copiedTag == item.id ? "checkmark" : "doc.on.doc")
                                    }
                                    .buttonStyle(.borderless)
                                }
                            }
                            Text(L("一次性短码（手动输入备用）：\(invite.pair_code)", "One-time code (manual fallback): \(invite.pair_code)"))
                                .font(.system(size: 10.5, design: .monospaced))
                                .foregroundStyle(.secondary)
                                .textSelection(.enabled)
                        }
                    }
                }
            }

            HStack {
                Text(L("凭证永不离开本机，随时可在「已授权设备」中一键吊销。", "Credentials stay on this Mac. Revoke anytime in Authorized Devices."))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Spacer()
                Button(L("完成", "Done")) {
                    vm.showMeshInviteSheet = false
                }
                .keyboardShortcut(.defaultAction)
            }
        }
        .padding(20)
        .frame(width: 560)
    }
}

// MARK: - 加入远端节点弹窗

struct MeshJoinNodeSheet: View {
    @ObservedObject var vm: StudioViewModel
    @State private var pairURI: String = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Label(L("加入远端 EpochDesk 节点", "Join Remote EpochDesk Node"), systemImage: "link.badge.plus")
                .font(.system(size: 15, weight: .bold))

            Text(L("粘贴宿主 Mac 生成的 `epochdesk-pair://v1/...` 一次性配对码：", "Paste the one-time `epochdesk-pair://v1/...` URI from the host Mac:"))
                .font(.system(size: 12))
                .foregroundStyle(.secondary)

            TextEditor(text: $pairURI)
                .font(.system(size: 11.5, design: .monospaced))
                .frame(height: 88)
                .padding(6)
                .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.primary.opacity(0.14), lineWidth: 1))
                .accessibilityIdentifier("mesh.joinURIEditor")

            if !vm.meshLastError.isEmpty {
                Text(vm.meshLastError)
                    .font(.caption)
                    .foregroundStyle(.red)
            }

            HStack {
                Button(L("从剪贴板粘贴", "Paste from Clipboard")) {
                    if let str = NSPasteboard.general.string(forType: .string) {
                        pairURI = str.trimmingCharacters(in: .whitespacesAndNewlines)
                    }
                }
                .buttonStyle(.bordered)

                Spacer()

                Button(L("取消", "Cancel")) {
                    vm.showMeshJoinSheet = false
                }
                .keyboardShortcut(.cancelAction)

                Button(L("配对并订阅", "Pair & Subscribe")) {
                    Task { await vm.joinMeshNode(pairURI: pairURI) }
                }
                .buttonStyle(.borderedProminent)
                .disabled(pairURI.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || vm.isMeshBusy)
                .accessibilityIdentifier("mesh.joinConfirmButton")
            }
        }
        .padding(20)
        .frame(width: 480)
    }
}
