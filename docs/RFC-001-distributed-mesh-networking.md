# RFC-001：EpochDesk 分布式多设备联邦监控与类 EasyTier 自组网设计（Phase 1 + Phase 2）

- **状态**：Proposed（已立项，待评审后按 PR 里程碑实施）
- **版本目标**：v0.2.x（Phase 1 + Phase 2 联合立项）
- **作者**：EpochDesk Architecture
- **创建日期**：2026-12-27
- **关联模块**：`research_server.py`、`machine_monitor.py`、`colab_bridge.py`、`ssh_bridge.py`、`live_probe.py`、`epochdesk_mcp.py`、`research_ui/`、`macos_app/Sources/`

---

## 1. 背景、目标与设计原则

### 1.1 问题陈述

当前 EpochDesk 采用**单机控制面（Single-Host Control Plane）**设计：

- `research_server.py` 仅监听 `127.0.0.1:8790`，且 `/api/bootstrap`、`/api/monitor/*`、`/api/probe/*`、`/api/sync/*` 严格限制 loopback 访问。
- `colab_bridge.py` 在本机维护 Google OAuth 凭据（`~/.config/colab-cli/`）、CU 费用保护熔断器、空闲休眠计时器及单 GPU 排队引擎。
- `ssh_bridge.py` 与 `live_probe.py` 依赖本机 `~/.ssh/config`、SSH MFA 会话和 OpenSSH `ControlMaster` 复用连接。
- `machine_monitor.py` 仅轮询并呈现本机能直达的 Colab 与 SSH 算力状态。

这导致研究者在多设备场景下面临两大痛点：

1. **无法跨设备查看同一套 Colab / SSH 状态**：在办公室 Mac Studio 启动的 Colab 排队/训练或校园网内网 SSH 多卡集群，回到家后在 MacBook、iPad 或手机上无法查看实时 GPU 利用率、显存、CU 余额、排队进度、训练曲线与告警；若每台设备重复登录 Colab 或建立 SSH，既会触发排队/费用保护冲突，也会因内网隔离与 MFA 无法直连。
2. **跨 NAT 互联门槛高**：实验室机器、家用主力机、移动设备分散在不同 NAT 后方，传统方案需要维护公网 VPS、frp 或校园网 VPN，配置繁琐且易断连。

### 1.2 项目目标（Phase 1 + Phase 2 联合范围）

| 阶段 | 核心交付物 | 覆盖终端 |
| :--- | :--- | :--- |
| **Phase 1：联邦控制面与原生多节点抽屉** | 宿主权威（Owner-Authoritative）只读状态共享协议、一次性配对码/二维码、局域网 mDNS 发现与已有 VPN（Tailscale/ZeroTier/EasyTier）自动适配、**重做原生 macOS 多节点监控抽屉与新增节点组网抽屉**、同步支持 Web/移动端响应式只读视图与 MCP 跨节点只读查询。 | Mac ↔ Mac（优先体验）<br/>Mac → 手机/iPad/Win/Linux 浏览器 |
| **Phase 2：内嵌/按需下载 EasyTier `--no-tun` 自组网** | 零 root、无需 Apple Network Extension 签名的用户态 EasyTier Sidecar 托管引擎；首次启用按需下载并校验 SHA-256；**带显式知情同意确认的默认社区公共信令/中继节点** + 自定义自建中继/纯局域网模式；全链路端到端加密 P2P 直连（打不通自动密文中继）、拓扑与 RTT 延迟监控。 | 跨 NAT 任意公网/内网多台 Mac 及跨平台节点 |

### 1.3 非目标（明确划清边界，留待 Phase 3）

- **不在 Phase 1–2 实现跨设备同步 Google OAuth Token 或 SSH 私钥**（凭证永远不离开宿主设备）。
- **不在 Phase 1–2 开放未审计的跨节点远程终端/任意命令执行（`exec`）**（本期默认以 `viewer` 只读共享为主，数据结构与鉴权框架预留 `operator`/`admin` 扩展位）。
- **不在 Phase 1–2 实现多节点双向写入 `lab.sqlite`**（避免 SQLite 分布式写冲突，Phase 1–2 仅支持远端只读查看监控、Live Probe 曲线与只读工作区概览）。
- **不在 Phase 1–2 强制要求 root/sudo 或 Full-TUN 系统虚拟网卡**（默认全程用户态 `--no-tun` 运行）。
- **不在 Phase 1–2 破坏 SSH 默认「远端零守护进程」原则**（远端 SSH 主机依然零安装，由宿主 Mac 代理聚合）。

### 1.4 五项核心设计原则

1. **本地优先、零 SaaS 绑定**：无中心化账号体系，无厂商云端数据库；配置与缓存全部明文/受控留在本地，密钥存 macOS Keychain。
2. **宿主权威（Owner-Authoritative）与多宿主联邦（Multi-Owner Federation）**：每份 Colab/SSH 资源有唯一宿主节点负责轮询、排队与费用保护；任意节点可同时作为某些算力的 Owner 和其他节点算力的 Observer，全网聚合呈现。
3. **传输层与控制面完全解耦**：上层联邦状态协议完全不知道底层走的是局域网直连、已有 VPN 还是 EasyTier `--no-tun` 隧道。
4. **最小权限与纵深防御**：不破坏现有 `:8790` loopback 边界；独立 Mesh Gateway 监听；传输层加密 + 应用层 Per-Peer 令牌鉴权 + 自动隐私脱敏；公共中继必须经用户显式知情同意。
5. **零新增重型 Python 依赖**：遵守 `pyproject.toml` 轻量化原则，Python 端仅依赖标准库与既有 `requests`，不引入 `cryptography`、`pynacl` 或 `PySocks` 等 C 扩展编译依赖。

---

## 2. 总体分层架构与数据流

### 2.1 三层解耦架构

```mermaid
flowchart TB
  subgraph L3["Layer 3 · 交互与消费层 (macOS 原生优先 + Web/Mobile + MCP)"]
    NativeMesh["macOS 节点组网抽屉 (⌘6)<br/>MeshDrawerView · 拓扑/配对/权限"]
    NativeMon["macOS 多节点监控抽屉 (⌘5 重做)<br/>MonitorDrawerView · Node Scope Bar"]
    NativeTabs["Colab (⌘1) / SSH (⌘2) 节点上下文切换"]
    WebRO["Web / 移动端只读驾驶舱<br/>research_ui/mesh.html (响应式)"]
    MCP["epochdesk_mcp.py<br/>mesh_peers + 跨节点只读查询"]
  end

  subgraph L2["Layer 2 · 联邦控制面与状态总线 (mesh_federation.py + mesh_gateway.py)"]
    ID["节点身份与配对中心<br/>node_id · PairCode · Per-Peer Token · Cookie"]
    Pub["本地状态发布器 (Provider)<br/>脱敏 MonitorPayload + Queue + LiveProbe SSE"]
    Sub["远端节点订阅器 (Subscriber)<br/>多路 SSE 消费 · Stale 状态机 · 告警合并"]
    GW["独立 Mesh HTTP/TLS Gateway (:8792)<br/>与 :8790 隔离 · 角色中间件"]
  end

  subgraph L1["Layer 1 · 可插拔传输与自组网层 (mesh_transport.py)"]
    LAN["Mode A · 局域网直连<br/>macOS dns-sd/mDNS + 自签名 TLS 指纹钉扎"]
    VPN["Mode B · 已有虚拟网适配<br/>自动检测 Tailscale / ZeroTier / 外部 EasyTier"]
    ET["Mode C · 托管 EasyTier Sidecar (Phase 2)<br/>easytier-core --no-tun · 按需下载 + SHA256<br/>入站 smoltcp + 出站 127.0.0.1 SOCKS5"]
  end

  L3 <--> L2
  L2 <--> L1
```

### 2.2 端到端数据流（以「家里 Mac B 与手机查看办公室 Mac A 的 Colab + 实验室 SSH」为例）

```mermaid
sequenceDiagram
  autonumber
  participant ColabSSH as 办公室可连的 Colab / SSH 集群
  participant MonA as Mac A: machine_monitor & live_probe
  participant GWA as Mac A: mesh_gateway (127.0.0.1:8792)
  participant ETA as Mac A: easytier-core (--no-tun, 10.144.x.1)
  participant Relay as 信令/中继 (用户显式同意的公共节点或自建节点)
  participant ETB as Mac B: easytier-core (--no-tun, socks5 127.0.0.1:19870)
  participant SubB as Mac B: mesh_federation Subscriber
  participant UIB as Mac B: MonitorDrawerView (⌘5)

  ColabSSH ->> MonA: 宿主唯一轮询 GPU/CU/排队/训练日志 (凭证不出 Mac A)
  MonA ->> GWA: 推送脱敏后 NodeSnapshot + SSE Delta
  ETA ->> Relay: 首次信令打洞注册 (后续优先 P2P 直连; 打不通走端到端密文中继)
  ETB ->> Relay: 首次信令打洞注册与对端地址交换
  ETB ->> ETA: 端到端加密 P2P 隧道握手 (network_secret)
  ETA -->> ETB: 加密 P2P 隧道就绪
  SubB ->> ETB: 通过纯 Python SOCKS5 连接 10.144.x.1:8792
  ETB ->> ETA: 加密隧道转发至 Mac A 虚拟 IP:8792
  ETA ->> GWA: smoltcp 用户态转发至 127.0.0.1:8792 (Authorization: Bearer <peer_token>)
  GWA -->> SubB: 返回 /mesh/v1/snapshot 并维持 /mesh/v1/stream SSE 长连接
  SubB ->> UIB: 合并本地 + Mac A 快照, 带 [Office-Mac · P2P 16ms] 来源徽章渲染
```

---

## 3. 核心数据模型与协议规范

### 3.1 配置文件与密钥存储位置

所有配置文件原子写入（tmp + `fsync` + `os.replace`）并设置 `0600` 权限，敏感凭证全部存 macOS Keychain（无 Keychain 环境如 Linux CLI 退回 `0600` 专用凭据文件）：

| 文件 / 存储项 | 路径 / Service | 内容说明 |
| :--- | :--- | :--- |
| 节点身份与配置 | `~/Library/Application Support/EpochDesk/config/mesh_config.json` | 节点名、`node_id`、传输模式、中继知情同意记录、脱敏策略、监听端口（**不含明文密钥**） |
| Peer 注册表 | `~/Library/Application Support/EpochDesk/config/mesh_peers.json` | 已配对的入站客户端（只存 `token_sha256`）与出站订阅宿主（元信息 + 端点 + 角色） |
| 联邦缓存快照 | `~/Library/Application Support/EpochDesk/config/mesh_state.json` | 各远端节点最近快照、在线状态、RTT、缓存告警（重启后立即可视并标注 `stale`） |
| LAN 自签名证书 | `~/Library/Application Support/EpochDesk/config/mesh_tls/` | `node.crt`、`node.key`（`0600`）、SPKI SHA-256 指纹 |
| EasyTier 动态配置 | `~/Library/Application Support/EpochDesk/runtime/easytier.toml` | 运行时临时生成（`0600`），含 `network_secret`，进程退出即清理，**严禁经 CLI argv 传入密钥** |
| 按需下载二进制 | `~/Library/Application Support/EpochDesk/bin/easytier/<version>/` | `easytier-core`、`easytier-cli` 与 `manifest.json`（含 SHA-256 校验记录） |
| Keychain 服务 | `dev.snseam.epochdesk.mesh`（在 `KeychainAndConfig.swift` 新增） | 存储本机 `easytier_network_secret`、出站订阅各宿主的 `peer_token` |

### 3.2 `mesh_config.json` Schema

```json
{
  "version": 1,
  "enabled": false,
  "node_id": "ednode_9f3c2a7b81d04e5a",
  "display_name": "Office Mac Studio",
  "role_default_for_invites": "viewer",
  "gateway": {
    "port": 8792,
    "lan_expose": false,
    "tls_enabled": true,
    "tls_spki_sha256": "sha256:4a91...e82c"
  },
  "privacy": {
    "mask_colab_email": true,
    "mask_ssh_hostname_ip": false,
    "share_colab": true,
    "share_ssh": true,
    "share_live_probe": true,
    "share_alerts": true,
    "share_research_overview": true
  },
  "transport": {
    "mode": "lan_direct",
    "lan_mdns_enabled": true,
    "external_vpn_interface": "auto",
    "easytier": {
      "network_name": "",
      "virtual_ip_mode": "dhcp",
      "static_virtual_ip": "",
      "no_tun": true,
      "socks5_port": 0,
      "rpc_portal_port": 0,
      "relay_mode": "lan_only",
      "public_relay_consent": {
        "accepted": false,
        "accepted_at": null,
        "consent_version": 1,
        "acknowledged_peers": []
      },
      "community_peers": [
        "tcp://public.easytier.top:11010"
      ],
      "custom_peers": [],
      "binary_source": "auto",
      "custom_binary_dir": "",
      "download_mirror_base": ""
    }
  }
}
```

字段约束说明：
- `transport.mode` 枚举：`"lan_direct" | "external_vpn" | "easytier"`。
- `transport.easytier.relay_mode` 枚举：`"lan_only" | "community_public" | "custom_self_hosted"`。
- **硬性约束**：当 `relay_mode == "community_public"` 时，若 `public_relay_consent.accepted != true` 或 `consent_version < CURRENT_CONSENT_VERSION`，后端**拒绝拉起**社区中继连接并返回错误码 `CONSENT_REQUIRED`，强制前端弹出知情同意对话框。
- `socks5_port: 0` 与 `rpc_portal_port: 0` 表示启动时自动分配空闲回环端口（范围 `19800–19999`），避免与其他工具端口冲突。

### 3.3 Peer 注册表与权限矩阵（`mesh_peers.json`）

```json
{
  "version": 1,
  "inbound_clients": [
    {
      "peer_id": "edpeer_a1b2c3d4",
      "label": "Home MacBook Pro",
      "device_kind": "macos_app",
      "role": "viewer",
      "token_sha256": "e3b0c442...",
      "scopes": ["colab:read", "ssh:read", "probe:read", "alerts:read", "research:read"],
      "created_at": "2026-12-27T14:30:00Z",
      "last_seen_at": "2026-12-27T15:02:11Z",
      "revoked": false
    }
  ],
  "outbound_hosts": [
    {
      "node_id": "ednode_9f3c2a7b81d04e5a",
      "peer_id": "edpeer_a1b2c3d4",
      "display_name": "Office Mac Studio",
      "role": "viewer",
      "transport_hint": "easytier",
      "endpoints": [
        { "kind": "easytier", "host": "10.144.144.1", "port": 8792 },
        { "kind": "lan", "host": "192.168.1.42", "port": 8792 }
      ],
      "tls_spki_sha256": "sha256:4a91...e82c",
      "enabled": true,
      "added_at": "2026-12-27T14:30:05Z"
    }
  ]
}
```

#### 三级权限矩阵（Phase 1–2 启用 `viewer`，预留 `operator` / `admin`）

| 能力域 | `viewer`（Phase 1–2 默认） | `operator`（Phase 3 启用） | `admin`（Phase 3 启用） |
| :--- | :---: | :---: | :---: |
| 查看 Colab 账号状态、CU 余额、烧耗速率、活跃会话、单 GPU 排队状态 | ✅（按脱敏策略） | ✅ | ✅ |
| 查看 SSH 主机列表、多卡显存/利用率/温度/功耗/进程/磁盘 | ✅ | ✅ | ✅ |
| 查看 `live_probe` 实时训练曲线与硬件实况曲线 | ✅ | ✅ | ✅ |
| 查看告警流 & 只读科研工作区概览/Runs/曲线 | ✅ | ✅ | ✅ |
| 触发宿主手动刷新、修改监控订阅、确认告警 | ❌ | ✅ | ✅ |
| 触发宿主 Colab 唤醒/排队/急停止损（受宿主费用保护约束） | ❌ | ✅ | ✅ |
| 经宿主创建按需端口转发（TensorBoard/ComfyUI） | ❌ | ✅ | ✅ |
| 经宿主执行 `ssh_exec` / `colab_exec` / 写入工作区 | ❌ | ❌ | ✅ |
| 导出宿主 Google OAuth Token / SSH 私钥 / Keychain 密码 | **永不允许** | **永不允许** | **永不允许** |

### 3.4 联邦快照模型（零破坏扩展现有 `MonitorPayload`）

为保证与现有 `machine_monitor.py` 和 `macos_app/Sources/MachineMonitorModels.swift` **100% 向下兼容**，单机 `MonitorPayload` 结构保持不变；新增外层包装结构 `NodeSnapshotEnvelope` 与聚合结构 `FederatedMonitorPayload`：

```json
{
  "schema_version": 1,
  "node": {
    "node_id": "ednode_9f3c2a7b81d04e5a",
    "display_name": "Office Mac Studio",
    "is_local": false,
    "role": "viewer",
    "status": "online",
    "transport": "easytier_p2p",
    "rtt_ms": 16.4,
    "loss_rate": 0.0,
    "virtual_ip": "10.144.144.1",
    "last_heartbeat_at": "2026-12-27T15:02:11Z",
    "epochdesk_version": "0.2.0"
  },
  "seq": 1042,
  "generated_at": "2026-12-27T15:02:11Z",
  "colab_snapshot": { "...同现有 ColabMonitorSnapshot (已脱敏)..." },
  "colab_queue": { "...同现有 ColabQueueStatusPayload..." },
  "ssh_snapshots": [ "...同现有 SSHHostLiveSnapshot[] (已脱敏)..." ],
  "watched_processes": [ "...同现有 WatchedProcessItem[]..." ],
  "alerts": [ "...同现有 MonitorAlertItem[]..." ],
  "live_probe_summary": {
    "active_targets": [
      {
        "host": "lab-a100",
        "pid": 41208,
        "run_id": "run_20261227_a1",
        "source_type": "tfevents",
        "latest_step": 18400,
        "latest_metrics": { "train/loss": 0.312, "eval/acc": 0.894 },
        "updated_at": "2026-12-27T15:02:09Z"
      }
    ]
  },
  "privacy_applied": {
    "email_masked": true,
    "hostname_masked": false
  }
}
```

对现有 Swift 模型的增量扩展（均采用 `decodeIfPresent` 可选字段，不破坏已有解码逻辑）：
- `ColabMonitorSnapshot`、`SSHHostLiveSnapshot`、`MonitorAlertItem` 新增可选只读元信息 `source_node: MeshSourceNodeMeta?`（或由外层 `FederatedNodeSnapshot` 持有，并在合并视图中注入 `source_node`），同时在 `SSHHostLiveSnapshot` 与 `MonitorAlertItem` 的 Swift `Identifiable.id` 在多节点聚合场景下使用复合键 `"\(sourceNodeId)::\(alias)"`，彻底防止两个节点都有名为 `gpu1` 的 SSH 主机导致 SwiftUI `ForEach` ID 冲突。

### 3.5 严格隐私脱敏管道（`redact_snapshot_for_peer()`）

所有出站快照与 SSE 事件在离开宿主前必须经过确定性白名单过滤（Allowlist Serialization，而非黑名单删字段）：

1. **永不序列化字段**：`webhook_url`、OAuth tokens、`admin_password`、SSH `IdentityFile` 路径、SSH 命令行原始 `command` 参数（沿用 `research_server.py` 的 `_public_run_config()` 原则）、本地绝对路径中的用户名（替换为 `~`）。
2. **可配置脱敏字段**：
   - `privacy.mask_colab_email == true`（默认开启）：`alice.zhang@gmail.com` → `al***@g***.com`（与现有录屏打码规则对齐）。
   - `privacy.mask_ssh_hostname_ip == true`（可选）：将真实 IP/FQDN 脱敏为 `ssh-host#4a2f`，仅保留用户自定义 `alias`。
3. **模块级开关**：若用户关闭 `share_colab` 或 `share_ssh`，对应字段固定返回 `null` / `[]` 且标记 `shared: false`。

---

## 4. 安全与认证架构（双层纵深防御）

### 4.1 端口与边界隔离

- **既有本地服务（`127.0.0.1:8790`）**：**保持 100% 不变**，继续作为仅本机可访问的完整控制面（含写入、Sync、本地文件读写）。
- **新增独立 Mesh Gateway（默认 `:8792`）**：
  - `transport.mode == "easytier"` 且 `lan_expose == false` 时：**严格只绑定 `127.0.0.1:8792`**（绝不绑定 `0.0.0.0`！），仅通过本机 `easytier-core --no-tun` 虚拟 IP 转发接入。
  - `transport.mode == "lan_direct"` 或 `lan_expose == true` 时：绑定用户选定局域网网卡 IP（或 `0.0.0.0:8792`），**强制启用自签名 TLS（HTTPS）** 并要求鉴权。
  - `transport.mode == "external_vpn"` 时：优先仅绑定检测到的 VPN 网卡 IP（如 Tailscale `100.x.y.z` / EasyTier `10.144.x.y`）。

### 4.2 零依赖 TLS 与指纹钉扎（LAN 模式）

- 首次启用 Mesh 时，调用 macOS 系统内置 `openssl` 生成 ECDSA P-256 自签名证书（有效期 3 年，SAN 覆盖本机局域网 IP、`.local` 及 `10.144.0.0/16`），计算证书公钥 SPKI 的 `SHA-256` 指纹。
- 配对码内嵌 `tls_spki_sha256`；Native Peer 建立 HTTPS 连接时执行 **SPKI 指纹精确校验（Pinning）**，杜绝局域网 MITM 攻击，且无需配置 CA 或安装系统根证书。
- 在 EasyTier 模式下，底层本身已提供端到端加密，上层默认仍可叠加 TLS（或经 EasyTier 隧道直连 HTTP + Bearer Token，减少移动端浏览器自签证书弹窗摩擦）。

### 4.3 双形态应用层鉴权（兼容原生 App 与浏览器）

1. **原生客户端（Mac ↔ Mac / CLI）**：
   - 每个被邀请设备生成独立 256-bit 随机令牌 `edtok_<43-char-urlsafe>`。
   - 宿主仅存 `sha256(token)`（常量时间比对 `hmac.compare_digest`）。
   - 请求头携带 `Authorization: Bearer <token>` + `X-EpochDesk-Peer-Id: <peer_id>`。
   - 吊销某台设备只需将 `mesh_peers.json` 中对应条目置 `revoked = true`，毫秒级切断其正在进行的 SSE 长连接。
2. **手机 / iPad / 桌面浏览器（Mac → Web/Mobile）**：
   - 浏览器扫描二维码后打开登录页 `/mesh/login?code=<one_time_code>`（一次性短码，5 分钟过期，最多兑换 1 次）。
   - 前端 JS 立即向 `POST /mesh/v1/session/exchange` 提交 `code` 换取 `HttpOnly; SameSite=Strict; Path=/mesh` 会话 Cookie（默认有效 7 天，可在宿主设备列表随时踢下线），并用 `history.replaceState` 清除地址栏参数，避免令牌泄露到历史记录或 SSE Query String。

### 4.4 一次性配对码与二维码格式

配对码使用紧凑 JSON + Base64URL 编码的 URI：

```text
epochdesk-pair://v1/<base64url(payload)>
```

`payload` 结构：

```json
{
  "v": 1,
  "node_id": "ednode_9f3c2a7b81d04e5a",
  "name": "Office Mac Studio",
  "role": "viewer",
  "pair_code": "pt_8xK2...9mQ",
  "expires_at": 1798384200,
  "spki": "4a91...e82c",
  "endpoints": [
    { "kind": "lan", "host": "192.168.1.42", "port": 8792 },
    { "kind": "easytier", "host": "10.144.144.1", "port": 8792 }
  ],
  "easytier": {
    "net": "ed_7a91c0f2",
    "sec": "<256-bit-network-secret>",
    "relay_mode": "community_public",
    "peers": ["tcp://public.easytier.top:11010"]
  }
}
```

安全细节：
- `pair_code` 仅存在于宿主内存（不落盘），**5 分钟 TTL + 单次兑换即销毁**；兑换成功时通过 `POST /mesh/v1/pair/claim` 为客户端签发长期 `peer_id` + `peer_token`。
- 手机浏览器扫码时，宿主 UI 同时提供「原生 Mac 配对二维码（`epochdesk-pair://`）」与「手机浏览器查看二维码（`https://<ip>:8792/mesh/login?code=...`）」两个标签页，互不混淆。
- 配对码中携带 `easytier.relay_mode == "community_public"` 时，加入方 Mac **同样会先触发知情同意弹窗**，用户明确确认后才启动公共中继连接。

---

## 5. Phase 1 详细设计：联邦控制面、多节点抽屉重做与 Web 只读视图

### 5.1 新增与改造的 Python 后端模块

#### 1) `mesh_federation.py`（核心逻辑，纯标准库，约 700–900 行）
- `MeshConfigStore`：读写 `mesh_config.json` 与 `mesh_peers.json`（文件锁 + 原子替换 + 0600 权限）。
- `PairingManager`：内存中管理带 TTL 的一次性 `pair_code`，实现 `create_invite()`、`claim_pair_code()`、`revoke_peer()`。
- `SnapshotPublisher`：
  - 监听本地 `machine_monitor.py` 轮询结果、Colab 队列状态文件、以及 `live_probe.py` 活跃目标摘要；
  - 组装脱敏后的 `NodeSnapshotEnvelope`，维护单调递增 `seq`，通过专用 `MeshSSEHub` 向所有已鉴权的远端客户端推送事件（`snapshot`、`delta`、`alert`、`heartbeat`）。
- `RemoteNodeSubscriber`：
  - 为每个已启用的 `outbound_hosts` 维护一个后台守护线程，按优先级尝试端点（`lan` → `external_vpn` → `easytier`）；
  - 维持 `/mesh/v1/stream` SSE 长连接，指数退避重连（`1s → 2s → 5s → 15s → 30s`）；
  - **节点健康状态机**：
    - `online`：最近心跳 `< 20s`；
    - `degraded`：连续 1 次连接错误或心跳 `20s–60s`；
    - `stale`：断连重连中（`> 60s`），保留上次快照供查阅但 UI 灰显并标注“数据已滞后 X 分钟”；
    - `offline`：连续失败超过阈值或被宿主吊销（`401/403` 时停止自动重试并提示「授权已被宿主撤销」）。
- `FederatedAggregator`：
  - 将本机快照 + 所有 `RemoteNodeSubscriber` 缓存合并为 `FederatedMonitorPayload`，提供按 `node_id` 筛选、统一未读告警计数与去重告警流。

#### 2) `mesh_gateway.py`（独立 HTTP/TLS 服务，约 450 行）
挂载于 `research_server.py` 同进程内的独立线程（随 `MeshConfig.enabled` 动态启停，避免多开 Python 进程浪费内存），对外暴露 `/mesh/v1/*`：

| 方法与路径 | 鉴权要求 | 说明 |
| :--- | :--- | :--- |
| `GET /mesh/v1/ping` | 无（仅返回 `node_id`、名称、版本，不泄露任何算力数据） | 连通性探测与 RTT 测量 |
| `POST /mesh/v1/pair/claim` | 一次性 `pair_code` | 原生客户端兑换长期 `peer_id` + `peer_token` |
| `POST /mesh/v1/session/exchange` | 一次性 `pair_code` 或 `peer_token` | 浏览器换取 `HttpOnly` 会话 Cookie |
| `GET /mesh/v1/snapshot` | `viewer+` | 拉取当前宿主完整脱敏 `NodeSnapshotEnvelope` |
| `GET /mesh/v1/stream` | `viewer+` | SSE 实时事件流（支持 `Last-Event-ID` 断线续传；每 15s 发送 `heartbeat`） |
| `GET /mesh/v1/probe/metrics` | `viewer+` | 按 `host` / `run_id` 读取 `live_probe` 近期采样点（复用 `research_server.py` LTTB 降采样） |
| `GET /mesh/v1/research/overview` | `viewer+` | 若宿主开启 `share_research_overview`，返回只读实验概览与最近 Runs |
| `GET /mesh/login`, `GET /mesh/` | Cookie 或登录页 | 返回响应式只读 Web 监控页面（`research_ui/mesh.html`） |

#### 3) 本地控制面 API（挂载在现有 `127.0.0.1:8790`，仅 loopback 可访问）

在 `research_server.py` 的 `_is_local_only_path()` 中增加 `/api/mesh` 与 `/api/mesh/*`：

| 方法与路径 | 说明 |
| :--- | :--- |
| `GET /api/mesh/status` | 返回本机节点信息、传输层状态（LAN / VPN / EasyTier 拓扑与 RTT）、所有入站/出站 Peer 状态 |
| `POST /api/mesh/config` | 更新组网开关、节点名、脱敏策略、传输模式与中继设置（含知情同意字段校验） |
| `POST /api/mesh/invite` | 创建一次性配对码与二维码数据（指定 `role`、有效期、`target_kind`） |
| `POST /api/mesh/join` | 粘贴 `epochdesk-pair://...` 配对码，校验指纹并自动兑换凭证加入 |
| `POST /api/mesh/peers/revoke` | 吊销入站设备授权并立即断开其 SSE 连接 |
| `DELETE /api/mesh/hosts/<node_id>` | 移除已订阅的远端宿主节点 |
| `GET /api/mesh/federated` | 获取聚合后的 `FederatedMonitorPayload`（供 macOS 多节点抽屉与 MCP 消费） |
| `GET /api/mesh/events` | 本地 SSE 流，将多节点状态变更、新告警与拓扑变化实时推送给 macOS App |
| `GET /api/mesh/lan/discover` | 触发一次局域网 mDNS 发现（macOS 调用内置 `dns-sd -B _epochdesk._tcp local.`，零第三方库），返回同网段可配对 EpochDesk 节点 |

### 5.2 原生 macOS 多节点抽屉重做（Phase 1 UI 核心）

#### 1) 左侧 Activity Rail 扩展（`ModelsAndCatalogs.swift` + `ActivityRailView.swift`）
- `LeftRailTab` 新增第 6 项：`.mesh`（快捷键 `⌘6`，图标 `point.3.connected.trianglepath.dotted`，标题 `节点组网` / `Mesh`）。
- Rail 状态角标：
  - 在线远端节点数 `> 0` 时显示绿色数量胶囊（如 `2`）；
  - 存在断连/降级节点时显示橙色圆点；
  - EasyTier 正在下载或连接中显示青色圆点。

#### 2) 重做 `MonitorDrawerView.swift`（`⌘5`）为多节点感知抽屉

```text
┌────────────────────────────────────────────────────────┐
│ [自动监控 ●]                      [↻ 刷新] [⚙ 设置]     │
│ ● 上次轮询 22:14 · 全网 3 节点在线 (2 Colab · 5 SSH)     │
├────────────────────────────────────────────────────────┤
│ 节点筛选胶囊 (水平滚动 Node Scope Bar):                  │
│ [● 全部 (3)]  [本机]  [Office-Mac · 16ms]  [Lab-Box]    │
├────────────────────────────────────────────────────────┤
│ ▸ Colab 算力监控 (跨节点聚合)                           │
│   ┌──────────────────────────────────────────────────┐ │
│   │ [本机]  al***@g***.com · 84.2 CU · 运行中 A100    │ │
│   │ 显存 32.1/40 GB · 利用率 94% · [停止] [终端]      │ │
│   └──────────────────────────────────────────────────┘ │
│   ┌──────────────────────────────────────────────────┐ │
│   │ [Office-Mac · P2P 16ms · 🔒只读]                  │ │
│   │ bo***@g***.com · 41.0 CU · 排队中 H100 (第 12 次) │ │
│   │ 预计剩余 / 最近尝试 22:13 · 仅观察（无扣费权限）   │ │
│   └──────────────────────────────────────────────────┘ │
├────────────────────────────────────────────────────────┤
│ ▸ SSH 机器监控 (按宿主节点分组)                          │
│   ▼ 本机 (1/1 在线)                                    │
│     • home-4090  [GPU0 82% · 19.4/24G · 71°C]          │
│   ▼ Office-Mac · P2P 16ms (2/2 在线 · 🔒只读)           │
│     • lab-a100   [4卡 · 2空闲 · GPU0 98% · 74°C]       │
│                  └ 活跃训练: train_grpo.py (step 18.4k) │
│     • lab-h800   [8卡 · 全部空闲 · $0.0/h]              │
├────────────────────────────────────────────────────────┤
│ ▸ 跨节点告警时间线 (未读 2)                 [全部已读]   │
│   🔴 [Office-Mac / lab-a100] GPU0 温度 87°C · 2m 前     │
│   🟢 [Office-Mac / Colab] H100 已有库存 · 5m 前         │
└────────────────────────────────────────────────────────┘
```

核心交互设计要点：
- **单机零打扰**：未开启 Mesh 或没有远端节点时，隐藏 Node Scope Bar 和冗余节点标签，界面与当前版本保持一致清爽。
- **清晰的操作边界**：远端 `viewer` 资源卡片统一带 `🔒 只读` 胶囊，隐藏/禁用破坏性按钮（如停止 VM、修改宿主订阅、删除主机），hover 提示「当前为只读观察权限，操作需在宿主设备进行」。
- **跨节点 Live Probe 联动**：点击远端节点下正在运行的训练进程条目，可在中间驾驶舱打开对应的只读实时曲线标签页（经本地 `/api/mesh/probe/metrics?node=<id>&...` 代理拉取，支持中英双语）。
- **单节点失联优雅降级**：若 `Office-Mac` 断连超过 60 秒，其卡片不突然消失，而是顶部显示橙色条 `Office-Mac 已离线 · 显示 4 分钟前缓存`，避免用户误以为集群没事。

#### 3) 新增 `MeshDrawerView.swift`（`⌘6` 节点与组网抽屉）
分区结构（适配 316pt 左抽屉宽度）：
1. **顶部组网主控卡**：
   - 总开关（启用共享 / 组网）、当前模式徽章（`局域网` / `EasyTier P2P` / `已有 VPN`）、本机节点名与虚拟 IP。
   - 快捷操作按钮：`邀请设备（生成二维码）`、`加入节点（粘贴配对码）`。
2. **局域网发现条**（局域网模式下自动扫描）：显示同 Wi-Fi 下发现的其他 EpochDesk Mac，点击即可填写配对码加入。
3. **我订阅的宿主节点列表（Outbound）**：每个节点显示名称、在线状态圆点、连接类型徽章（`LAN 2ms` / `P2P 16ms` / `中继 68ms`）、共享资源摘要（`Colab + 2 SSH`）、启用开关与移除按钮。
4. **已授权访问本机的设备列表（Inbound）**：显示设备名、形态图标（Mac / iPhone / 浏览器）、角色（`只读`）、最近活跃时间、一键「吊销」按钮。
5. **手机/浏览器快速查看入口**：一键弹出只读网页二维码，支持局域网与私网地址切换。

#### 4) `Colab (⌘1)` 与 `SSH (⌘2)` 抽屉的轻量节点上下文联动
- 当存在在线远端节点时，在 `Colab` 和 `SSH` 抽屉顶部显示轻量分段器：`本机（可控制）` | `远端节点（只读）`。切到远端节点时复用同一套卡片视觉呈现其 Colab 队列/CU 详情或 SSH 多卡拓扑，顶部加显著只读横幅防止误操作。

#### 5) Web / 移动端只读视图（`research_ui/mesh.html` + `mesh.js`）
- 复刻 EpochDesk 点阵收敛 E 暗/亮双色主题与中英双语（`i18n.js`），纯原生 HTML/CSS/JS（零构建工具依赖，符合现有 `research_ui/` 规范）。
- 手机竖屏自适应单列卡片布局：顶部节点汇总 → Colab 卡片（含排队进度与 CU 余额）→ SSH 多卡显存/温度条 → 实时训练曲线（复用 `charts.js`）→ 告警流。
- 通过 `EventSource('/mesh/v1/stream')` 自动实时更新，切后台恢复时自动重拉 `/mesh/v1/snapshot`（规避移动端 Safari 挂起 SSE 断流问题）。

#### 6) MCP 联邦扩展（`epochdesk_mcp.py`）
- 新增第 25 个 MCP 工具：`mesh_peers` — 列出当前所有联邦节点、连接方式（LAN/P2P/Relay）、延迟、角色及共享能力。
- 扩展现有只读工具（保持原有参数 100% 兼容）：
  - `monitor_status(node?: string)`：不传 `node` 返回本机，传 `node="all"` 返回全网聚合，传具体 `node_id`/名称返回指定节点。
  - `colab_status(node?: string)`、`ssh_hosts(node?: string)`：支持按节点只读查询，返回对象携带 `source_node` 标识。

---

## 6. Phase 2 详细设计：内嵌/按需下载 EasyTier `--no-tun` 自组网

### 6.1 二进制分发与按需下载器（`MeshBinaryManager`）

为兼顾「安装包轻量化（默认不把 ~40MB EasyTier 塞进通用包）」与「首次使用零门槛一键启用」，采用 **内置优先 + 首次按需下载 + 严格供应链校验** 策略：

1. **二进制查找顺序**：
   - ① App 包内置：`EpochDesk.app/Contents/Resources/bin/easytier/`（支持未来构建 `--with-easytier` 离线版）
   - ② 受管按需缓存：`~/Library/Application Support/EpochDesk/bin/easytier/<pinned_version>/`
   - ③ 用户自定义路径（Settings 中配置，支持 Homebrew / 离线内网拷贝）
2. **版本钉死与 SHA-256 校验清单（内置于 `mesh_transport.py`）**：
   - 钉死经过实测的 EasyTier v2.x 稳定版本（例如 `v2.7.2`，后续随 EpochDesk 版本升级更新清单），硬编码两个架构的官方 release 文件名与完整 SHA-256：
     - Apple Silicon (`arm64`): `easytier-macos-aarch64-v<ver>.zip`
     - Intel (`x86_64`): `easytier-macos-x86_64-v<ver>.zip`
   - 支持在「设置 → 节点与组网」配置下载镜像前缀（适配国内网络环境），但无论走 GitHub 还是镜像源，**最终必须通过内置硬编码的 SHA-256 哈希强校验**，不通过立即删除临时文件并中止。
3. **安全解压与启动自检**：
   - 解压时校验每个 zip entry 路径（防 Zip-Slip），仅提取 `easytier-core` 与 `easytier-cli` 两个白名单文件；
   - 设权限 `0755`，清除可能存在的 `com.apple.quarantine` 扩展属性；
   - 执行 `easytier-core --version` 校验二进制与当前 CPU 架构匹配且可运行；
   - 在仓库 `NOTICE` 中按 Apache-2.0 要求声明 EasyTier 项目版权与许可证。

### 6.2 公共信令/中继节点显式知情同意机制（Consent Gate）

这是 Phase 2 的**强制合规与信任设计**，前后端双重兜底：

#### 1) 三种中继策略清晰可选
- **`lan_only`（纯局域网，不连任何外部服务器）**：`easytier-core` 不配置任何公网 `-p` / `[[peer]]`，仅依赖本地组播/局域网发现或手工指定局域网 Peer。
- **`community_public`（默认社区公共信令/中继节点，需用户显式确认）**：默认预填社区公共节点（如 `tcp://public.easytier.top:11010`），**首次启用前必须经过弹窗阅读并勾选确认**。
- **`custom_self_hosted`（自建中继服务器）**：用户填入自己的 VPS EasyTier 地址（支持 `tcp://`、`udp://`、`wss://`、`wg://` 多条），UI 同时内置一键复制的 Docker / systemd 自建中继命令。

#### 2) 知情同意弹窗设计（`MeshRelayConsentSheet.swift`）
当用户点击启用「跨公网 EasyTier 自组网（使用默认社区公共节点）」或扫描包含公共中继的配对码时，必须展示明确说明（双语）：

> **启用跨公网自组网：社区公共信令 / 中继节点说明**
>
> - **默认填入节点**：`tcp://public.easytier.top:11010`（由 EasyTier 社区维护的公共引导与兜底中继节点）
> - **数据如何流转**：优先仅用于 NAT 打洞建立设备间 P2P 直连；当双方均处于严格对称 NAT 导致打洞失败时，流量会经由该公共节点中继转发。
> - **加密与凭证安全**：你的网格使用本机生成的 256-bit 随机密钥进行**全程端到端加密**，公共节点无法解密任何监控数据、日志或曲线；你的 Google OAuth Token 与 SSH 私钥**永不离开宿主设备**。
> - **元数据告知**：公共中继节点可见你的公网出口 IP、在线时间与加密数据包大小。如所在实验室/公司有内网合规要求，请改用「自建中继服务器」或「仅局域网模式」。
>
> `[ ] 我已阅读并理解上述说明，同意默认使用社区公共信令/中继节点`
>
> `[ 改用自建服务器 ]`   `[ 仅使用局域网 ]`   `[ 确认并启用 ]`（未勾选时禁用）

后端强校验：`/api/mesh/config` 收到 `relay_mode == "community_public"` 时，必须同时收到 `consent_confirmed == true` 且携带已确认的 `acknowledged_peers` 列表，才写入 `public_relay_consent.accepted = true` 与时间戳。

### 6.3 `--no-tun` 用户态双通架构（免 sudo / 免 Apple 签名）

#### 核心挑战与解法
在 macOS 上创建 `utun` 网卡需要 root 或 Apple Network Extension 签名。EasyTier 的 `--no-tun` 模式完全规避此限制：

- **动态生成 `easytier.toml`（权限 `0600`，退出即删）**：

```toml
instance_name = "epochdesk-mesh"
hostname = "office-mac-studio"
dhcp = true
listeners = [
  "tcp://0.0.0.0:11010",
  "udp://0.0.0.0:11010",
]
rpc_portal = "127.0.0.1:19850"
socks5_proxy = "socks5://127.0.0.1:19870"

[network_identity]
network_name = "ed_7a91c0f2"
network_secret = "<loaded-from-keychain>"

[[peer]]
uri = "tcp://public.easytier.top:11010"

[flags]
no_tun = true
enable_encryption = true
enable_ipv6 = true
latency_first = true
enable_exit_node = false
no_relay_kcp = false
```

- **入站流量路径（远端 Peer → 本机 Mesh Gateway）**：
  - 本机 `mesh_gateway.py` 仅监听 `127.0.0.1:8792`。
  - 远端 Peer 通过 EasyTier 隧道发往本机虚拟 IP `10.144.x.a:8792` 的 TCP 流量，由 `easytier-core --no-tun` 内置用户态协议栈（`smoltcp`）接收并转发至本机 `127.0.0.1:8792`。
- **出站流量路径（本机 Subscriber → 远端 Peer）**：
  - `mesh_federation.py` 通过纯 Python 标准库编写的 ~40 行 **RFC 1928 SOCKS5 连接器**（`Socks5HTTPConnection` / `Socks5HTTPSConnection`）经 `127.0.0.1:<socks5_port>` 连接目标虚拟 IP `10.144.x.b:8792`。
  - **动态性优势**：相比静态 `[[port_forward]]`，出站统一走本地 SOCKS5 意味着**新增/离线 Peer 完全无需重启 `easytier-core`**！
- **本地 SOCKS5 安全加固**：
  - 启动 `easytier-core` 后立即自检监听套接字确保 `socks5_proxy` 与 `rpc_portal` 仅绑定在 `127.0.0.1`；
  - `enable_exit_node = false` 且 `proxy_networks = []`，确保本地 SOCKS5 只能访问网格内虚拟 IP，无法被用作公网代理或访问宿主机局域网其他设备。

> [!IMPORTANT]
> **Phase 2 Day-0 实测验证项（实施前必须先在 macOS arm64/x86_64 实机验证）**
> 1. 验证目标版本 `easytier-core` 在 macOS `--no-tun` 模式下，`socks5_proxy = "socks5://127.0.0.1:<port>"` 是否严格只监听 loopback（若某版本强制 `0.0.0.0`，则需在验证阶段确认版本或通过 `--port-forward tcp://127.0.0.1:<local>/<peer_vip>:8792` 替代出站通道）。
> 2. 验证两个均运行 `--no-tun` 的 macOS 节点之间，Node B 经 SOCKS5 访问 Node A 的 `<virtual_ip>:8792` 时，Node A 的 `smoltcp` 是否稳定转发至 Node A 的 `127.0.0.1:8792` 并支持长连接 SSE（无 60s 空闲断连）。
> 3. 验证 DHCP 虚拟 IP 在节点重启/重连后的漂移处理：Subscriber 通过 `easytier-cli -p 127.0.0.1:<rpc_port> -o json peer` 按 `hostname`（编码为 `ed-<node_id_short>`）动态解析最新虚拟 IP，**不写死静态 IP**。

### 6.4 进程托管、拓扑监控与睡眠唤醒恢复

1. **生命周期托管（`EasyTierDriver` in `mesh_transport.py`）**：
   - 由 `research_server.py` 托管子进程（并注册 `atexit`、`SIGTERM`、父进程退出检测），确保 App 退出时绝不残留孤儿 `easytier-core` 进程；
   - 异常崩溃时自动指数退避重启（上限 5 次/10 分钟），同时通过 `/api/mesh/events` 通知 UI。
2. **拓扑与延迟采集**：
   - 每 10 秒异步执行 `easytier-cli -p 127.0.0.1:<rpc_port> -o json peer` 与 `node`；
   - 解析每个对等节点的 `ipv4`、`hostname`、`cost`（区分 `p2p` 直连 vs `relay` 中继）、`lat_ms`、`loss_rate`、`tunnel_proto`（`udp`/`tcp`/`wg`/`quic`）、`nat_type`，实时映射到 macOS 抽屉的绿色 `P2P 16ms` / 黄色 `中继 68ms` 徽章。
3. **macOS 睡眠唤醒恢复（吸收 `a0f4de5` 教训）**：
   - 在 `StudioViewModel` 监听 `NSWorkspace.didWakeNotification` 与网络切换（`NWPathMonitor`），延迟防抖 `2s` 后向 `/api/mesh/reconnect` 发送重连信号；
   - 后端触发一次主动探活与 SSE 重建，避免唤醒后出现“假在线”僵死长连接。

---

## 7. Phase 3 前向兼容预留（接口设计一次到位）

虽然 Phase 3 不在本期开发，但我们在 Phase 1–2 的数据结构中已做好预留，避免未来返工：

1. **受控远程代理（`operator` 角色）**：预留 `POST /mesh/v1/rpc` 接口（请求体 `{ "action": "colab.stop_all" | "monitor.poll" | "forward.open", "params": {...} }`），Phase 1–2 固定返回 `403 Forbidden (role_not_enabled)`，Phase 3 按需开放并强绑定宿主费用保护策略。
2. **跨设备工作区增量同步**：`NodeSnapshotEnvelope` 已预留 `workspaces_summary` 字段，未来可扩展只读 SQLite 快照或增量事件流，不破坏单写者安全。
3. **Opt-in Colab VM / Linux GPU 节点接入私网**：`MeshTransport` 接口与 EasyTier `network_name/secret` 天然兼容 Linux `easytier-core --no-tun`，未来只需在 `runtime_auth.py` / `app.py` 增加可选启动开关即可把 Colab VM 拉入同一个私网。

---

## 8. 代码变更清单与模块结构

### 8.1 新增文件

| 文件路径 | 阶段 | 职责 |
| :--- | :---: | :--- |
| `mesh_federation.py` | Phase 1 | 节点配置与 Peer 存储、一次性配对码、脱敏发布器、远端 SSE 订阅器、状态机与聚合器 |
| `mesh_gateway.py` | Phase 1 | 独立 HTTPS/HTTP Mesh 网关（`/mesh/v1/*`）、TLS 自签生成与 SPKI 校验、Cookie 会话管理 |
| `mesh_transport.py` | Phase 1+2 | 传输层抽象（`LanMdnsDriver`、`ExternalVpnDriver`、Phase 2 `EasyTierDriver` + `MeshBinaryManager` + 纯 Python SOCKS5 连接器） |
| `research_ui/mesh.html`、`research_ui/mesh.js`、`research_ui/mesh.css` | Phase 1 | 移动端/桌面端响应式只读监控页面（Colab + SSH + Live Probe + 告警） |
| `macos_app/Sources/MeshModels.swift` | Phase 1+2 | Swift Codable 数据模型（`MeshStatusPayload`、`FederatedMonitorPayload`、`MeshPeerItem`、`MeshRelayConsent`） |
| `macos_app/Sources/StudioViewModel+Mesh.swift` | Phase 1+2 | Mesh API 交互、本地 SSE 订阅、配对/吊销逻辑、唤醒重连、EasyTier 下载进度与知情同意流 |
| `macos_app/Sources/MeshDrawerView.swift` | Phase 1+2 | 左侧 Rail `⌘6` 节点组网抽屉、二维码生成（CoreImage `CIQRCodeGenerator`，零第三方库）与加入弹窗 |
| `macos_app/Sources/MeshRelayConsentSheet.swift` | Phase 2 | 公共信令/中继知情同意弹窗 + 自建中继配置与一键部署命令 |
| `tests/test_mesh_federation.py` | Phase 1 | 配对、鉴权、吊销、隐私脱敏、Stale 状态机、多节点合并与 SSE 断线重连单测 |
| `tests/test_mesh_transport.py` | Phase 2 | EasyTier TOML 生成（0600 权限）、Consent Gate 强拦截、SHA-256 校验、Zip-Slip 防护、SOCKS5 客户端与 Fake EasyTier 进程单测 |

### 8.2 改造既有文件

| 既有文件 | 改动范围 |
| :--- | :--- |
| [`research_server.py`](../research_server.py) | 注册 `/api/mesh/*`（受 `_is_local_only_path()` 保护），托管 `mesh_gateway` 与 `mesh_transport` 生命周期 |
| [`machine_monitor.py`](../machine_monitor.py) | 轮询完成后回调通知 `SnapshotPublisher` 推送增量快照；保持单机 JSON Schema 100% 不变 |
| [`epochdesk_mcp.py`](../epochdesk_mcp.py) | 新增 `mesh_peers` 工具；`monitor_status`、`colab_status`、`ssh_hosts` 增加可选 `node` 参数 |
| [`pyproject.toml`](../pyproject.toml) | `py-modules` 增加 `mesh_federation`、`mesh_gateway`、`mesh_transport`；可选增加 CLI 入口 `epochdesk-mesh`（供 Linux/Win 节点运行） |
| [`macos_app/build_macos_app.sh`](../macos_app/build_macos_app.sh) | 将新增 3 个 Python 模块同步打包进 `Contents/Resources/` |
| [`macos_app/Sources/KeychainAndConfig.swift`](../macos_app/Sources/KeychainAndConfig.swift) | 新增 `dev.snseam.epochdesk.mesh` Keychain 分区读写封装 |
| [`macos_app/Sources/ModelsAndCatalogs.swift`](../macos_app/Sources/ModelsAndCatalogs.swift) | `LeftRailTab` 新增 `.mesh`（`⌘6`） |
| [`macos_app/Sources/ActivityRailView.swift`](../macos_app/Sources/ActivityRailView.swift) | 渲染 `⌘6` 入口与在线节点状态徽章 |
| [`macos_app/Sources/MonitorDrawerView.swift`](../macos_app/Sources/MonitorDrawerView.swift) | 重做为多节点感知抽屉（Node Scope Bar、跨节点 Colab/SSH 分组卡片、只读保护态、跨节点告警流） |
| [`macos_app/Sources/MainStudioView.swift`](../macos_app/Sources/MainStudioView.swift) / [`SSHComputePanel.swift`](../macos_app/Sources/SSHComputePanel.swift) | 顶部轻量节点上下文切换条（`本机 / 远端只读`） |
| [`macos_app/Sources/SettingsView.swift`](../macos_app/Sources/SettingsView.swift) | `SettingsTab` 新增 `.mesh`（脱敏策略、中继模式、自建服务器、镜像源与二进制管理） |
| [`macos_app/Sources/LocalizationAndText.swift`](../macos_app/Sources/LocalizationAndText.swift) | 补全全部中英双语词条 |
| [`NOTICE`](../NOTICE) | Phase 2 合并时增加 EasyTier（Apache-2.0）第三方组件声明 |

---

## 9. 测试矩阵与验收标准

### 9.1 自动化测试（离线可全跑，接入现有 CI）

1. **安全与鉴权测试**：
   - 未认证请求访问 `/mesh/v1/snapshot`、`/mesh/v1/stream` 一律返回 `401`；
   - 一次性 `pair_code` 过期后或第二次兑换必须返回 `403`；
   - 吊销某 Peer 后其令牌立即失效且活跃 SSE 连接在 1s 内断开；
   - 浏览器 Cookie 具备 `HttpOnly` 与 `SameSite=Strict`；
   - 脱敏快照中断言绝不含 `webhook_url`、OAuth token、SSH key 路径、`admin_password` 及原始邮箱（开启打码时）；
   - `relay_mode == "community_public"` 但未勾选 Consent 时，后端硬拒绝启动 EasyTier（返回 `CONSENT_REQUIRED`）。
2. **供应链与进程安全测试**：
   - 下载器面对篡改的 SHA-256 或含 `../` 的恶意 zip 包必须拒绝并清理临时文件；
   - 生成的 `easytier.toml` 文件权限必须为 `0600`，且启动参数 `argv` 中不得出现 `network_secret`。
3. **协议与状态机测试**：
   - 模拟宿主断线 → 验证 `online → degraded → stale → offline` 状态转换与恢复后 `seq` 同步；
   - 两个节点均存在名为 `gpu1` 的 SSH 主机时，聚合后条目不覆盖、不丢数据、告警归属正确；
   - `epochdesk_mcp.py` 跨节点只读工具单测 + `node --check research_ui/mesh.js` + `swift build --package-path macos_app`。

### 9.2 实机验收 Checklist

- [ ] **Phase 1 局域网 Mac ↔ Mac**：Mac A 连着 Colab + SSH，Mac B 粘贴配对码后 3 秒内出现在 `⌘5` 多节点抽屉，实时看到 Mac A 的 Colab CU/排队进度与 SSH GPU 利用率/温度；断开 Mac A 后 Mac B 显示“滞后缓存”，恢复后自动重连。
- [ ] **Phase 1 手机/iPad 浏览器**：扫码进入响应式只读页面，实时接收 SSE 更新，宿主点击「吊销」后手机立即失权。
- [ ] **Phase 2 跨公网 EasyTier `--no-tun`**：Mac A（公司/校园网）与 Mac B（手机热点不同 NAT）首次启用触发二进制下载与 SHA-256 校验 → 弹出社区公共中继知情同意框 → 勾选确认后自动建网并显示 `P2P <X>ms`（或 `中继 <X>ms`），全程零 `sudo` 弹窗。
- [ ] **Phase 2 自建中继与纯局域网切换**：在设置中改填自建中继地址或切回纯局域网，验证 `easytier.toml` 立即切换且不再连接公共节点。
- [ ] **睡眠唤醒**：Mac B 合盖休眠 5 分钟再唤醒，5 秒内自动恢复远端节点在线状态与实时流。

---

## 10. 实施里程碑（按 PR 粒度拆分）

| 里程碑 | 分支建议 | 核心范围 | 预计工作量 |
| :--- | :--- | :--- | :---: |
| **M1：联邦后端核心与安全网关** | `feat/mesh-phase1-backend` | `mesh_federation.py`、`mesh_gateway.py`、`/api/mesh/*`、LAN mDNS 发现、已有 VPN 探测、`test_mesh_federation.py` | 3–4 天 |
| **M2：原生多节点抽屉重做与 Web 只读页** | `feat/mesh-phase1-ui` | 重做 `MonitorDrawerView.swift`、新增 `MeshDrawerView.swift`（`⌘6`）、`Colab`/`SSH` 节点上下文、`SettingsTab.mesh`、`research_ui/mesh.*`、`epochdesk_mcp.py` 扩展 | 4–5 天 |
| **M3：EasyTier Day-0 验证与 Transport 引擎** | `feat/mesh-phase2-easytier` | 实机验证 `--no-tun` 双通、`mesh_transport.py`（`EasyTierDriver` + `MeshBinaryManager` + SOCKS5 + Consent Gate）、`test_mesh_transport.py` | 3–4 天 |
| **M4：EasyTier UI、知情同意弹窗与端到端联调** | `feat/mesh-phase2-ui` | `MeshRelayConsentSheet.swift`、下载进度条、P2P/Relay 拓扑徽章、自建中继指引、唤醒重连、跨 NAT 实机压测与文档更新 | 2–3 天 |
