import Foundation

// MARK: - 机器自动监控与订阅数据模型 (machine_monitor.py JSON 协议)

typealias SSHGPUInfo = SSHGPUItem
typealias SSHGPUProcessInfo = SSHGPUProcessItem

private func decodeFlexibleInt<K: CodingKey>(
    from container: KeyedDecodingContainer<K>,
    forKey key: K,
    default defaultValue: Int
) -> Int {
    if let intVal = try? container.decodeIfPresent(Int.self, forKey: key) {
        return intVal
    }
    if let dblVal = try? container.decodeIfPresent(Double.self, forKey: key) {
        return Int(dblVal.rounded())
    }
    if let strVal = try? container.decodeIfPresent(String.self, forKey: key),
       let parsed = Int(strVal.trimmingCharacters(in: .whitespacesAndNewlines)) {
        return parsed
    }
    return defaultValue
}

private func decodeFlexibleDouble<K: CodingKey>(
    from container: KeyedDecodingContainer<K>,
    forKey key: K,
    default defaultValue: Double
) -> Double {
    if let dblVal = try? container.decodeIfPresent(Double.self, forKey: key) {
        return dblVal
    }
    if let intVal = try? container.decodeIfPresent(Int.self, forKey: key) {
        return Double(intVal)
    }
    if let strVal = try? container.decodeIfPresent(String.self, forKey: key),
       let parsed = Double(strVal.trimmingCharacters(in: .whitespacesAndNewlines)) {
        return parsed
    }
    return defaultValue
}

private func decodeFlexibleOptionalDouble<K: CodingKey>(
    from container: KeyedDecodingContainer<K>,
    forKey key: K
) -> Double? {
    if let dblVal = try? container.decodeIfPresent(Double.self, forKey: key) {
        return dblVal
    }
    if let intVal = try? container.decodeIfPresent(Int.self, forKey: key) {
        return Double(intVal)
    }
    if let strVal = try? container.decodeIfPresent(String.self, forKey: key),
       let parsed = Double(strVal.trimmingCharacters(in: .whitespacesAndNewlines)) {
        return parsed
    }
    return nil
}

private func decodeFlexibleTimestampString<K: CodingKey>(
    from container: KeyedDecodingContainer<K>,
    forKey key: K
) -> String {
    if let strVal = try? container.decodeIfPresent(String.self, forKey: key) {
        return strVal.trimmingCharacters(in: .whitespacesAndNewlines)
    }
    if let dblVal = try? container.decodeIfPresent(Double.self, forKey: key), dblVal > 0 {
        return MonitorFormatting.formatISO8601(Date(timeIntervalSince1970: dblVal))
    }
    if let intVal = try? container.decodeIfPresent(Int.self, forKey: key), intVal > 0 {
        return MonitorFormatting.formatISO8601(Date(timeIntervalSince1970: TimeInterval(intVal)))
    }
    return ""
}

struct ColabBridgeSessionItem: Identifiable, Codable, Equatable, Hashable {
    var name: String?
    var endpoint: String?
    var accelerator: String?
    var variant: String?
    var shape: String?

    var id: String {
        if let ep = endpoint, !ep.isEmpty { return ep }
        return "\(name ?? "colab")_\(accelerator ?? "")_\(variant ?? "")_\(shape ?? "")"
    }

    init(
        name: String? = nil,
        endpoint: String? = nil,
        accelerator: String? = nil,
        variant: String? = nil,
        shape: String? = nil
    ) {
        self.name = name
        self.endpoint = endpoint
        self.accelerator = accelerator
        self.variant = variant
        self.shape = shape
    }
}

private func decodeFlexibleOptionalInt<K: CodingKey>(
    from container: KeyedDecodingContainer<K>,
    forKey key: K
) -> Int? {
    if let intVal = try? container.decodeIfPresent(Int.self, forKey: key) {
        return intVal
    }
    if let dblVal = try? container.decodeIfPresent(Double.self, forKey: key) {
        return Int(dblVal.rounded())
    }
    if let strVal = try? container.decodeIfPresent(String.self, forKey: key),
       let parsed = Int(strVal.trimmingCharacters(in: .whitespacesAndNewlines)) {
        return parsed
    }
    return nil
}

struct ColabQueueStatusPayload: Codable, Equatable {
    var gpu: String
    var state: String
    var attempt: Int
    var elapsed_sec: Int
    var max_wait_sec: Int
    var interval_sec: Int
    var next_retry_in_sec: Int
    var blocked_by_412: Bool
    var existing_sessions: [ColabBridgeSessionItem]
    var last_http_status: Int?
    var last_error: String?
    var release_existing: Bool
    var deploy_mode: String

    init(
        gpu: String = "",
        state: String = "queuing",
        attempt: Int = 0,
        elapsed_sec: Int = 0,
        max_wait_sec: Int = 0,
        interval_sec: Int = 30,
        next_retry_in_sec: Int = 0,
        blocked_by_412: Bool = false,
        existing_sessions: [ColabBridgeSessionItem] = [],
        last_http_status: Int? = nil,
        last_error: String? = nil,
        release_existing: Bool = false,
        deploy_mode: String = "app"
    ) {
        self.gpu = gpu
        self.state = state
        self.attempt = attempt
        self.elapsed_sec = elapsed_sec
        self.max_wait_sec = max_wait_sec
        self.interval_sec = interval_sec
        self.next_retry_in_sec = next_retry_in_sec
        self.blocked_by_412 = blocked_by_412
        self.existing_sessions = existing_sessions
        self.last_http_status = last_http_status
        self.last_error = last_error
        self.release_existing = release_existing
        self.deploy_mode = deploy_mode
    }

    enum CodingKeys: String, CodingKey {
        case gpu
        case state
        case attempt
        case elapsed_sec
        case max_wait_sec
        case interval_sec
        case next_retry_in_sec
        case blocked_by_412
        case existing_sessions
        case last_http_status
        case last_error
        case release_existing
        case deploy_mode
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.gpu = (try? c.decodeIfPresent(String.self, forKey: .gpu)) ?? ""
        self.state = (try? c.decodeIfPresent(String.self, forKey: .state)) ?? "queuing"
        self.attempt = decodeFlexibleInt(from: c, forKey: .attempt, default: 0)
        self.elapsed_sec = decodeFlexibleInt(from: c, forKey: .elapsed_sec, default: 0)
        self.max_wait_sec = decodeFlexibleInt(from: c, forKey: .max_wait_sec, default: 0)
        self.interval_sec = decodeFlexibleInt(from: c, forKey: .interval_sec, default: 30)
        self.next_retry_in_sec = decodeFlexibleInt(from: c, forKey: .next_retry_in_sec, default: 0)
        self.blocked_by_412 = (try? c.decodeIfPresent(Bool.self, forKey: .blocked_by_412)) ?? false
        self.existing_sessions = (try? c.decodeIfPresent([ColabBridgeSessionItem].self, forKey: .existing_sessions)) ?? []
        self.last_http_status = decodeFlexibleOptionalInt(from: c, forKey: .last_http_status)
        self.last_error = try? c.decodeIfPresent(String.self, forKey: .last_error)
        self.release_existing = (try? c.decodeIfPresent(Bool.self, forKey: .release_existing)) ?? false
        self.deploy_mode = (try? c.decodeIfPresent(String.self, forKey: .deploy_mode)) ?? "app"
    }
}

struct MonitorRules: Codable, Equatable, Hashable {
    var idle_enabled: Bool
    var idle_util_pct: Double
    var idle_vram_pct: Double
    var idle_minutes: Int
    var process_exit_enabled: Bool
    var offline_enabled: Bool
    var offline_consecutive_fails: Int
    var temp_enabled: Bool
    var temp_threshold_c: Double
    var disk_enabled: Bool
    var disk_min_free_gb: Double
    var cost_enabled: Bool
    var ssh_session_cost_limit: Double
    var colab_balance_floor_cu: Double

    static let `default` = MonitorRules()

    init(
        idle_enabled: Bool = true,
        idle_util_pct: Double = 15.0,
        idle_vram_pct: Double = 12.0,
        idle_minutes: Int = 10,
        process_exit_enabled: Bool = true,
        offline_enabled: Bool = true,
        offline_consecutive_fails: Int = 2,
        temp_enabled: Bool = true,
        temp_threshold_c: Double = 85.0,
        disk_enabled: Bool = true,
        disk_min_free_gb: Double = 10.0,
        cost_enabled: Bool = true,
        ssh_session_cost_limit: Double = 50.0,
        colab_balance_floor_cu: Double = 20.0
    ) {
        self.idle_enabled = idle_enabled
        self.idle_util_pct = idle_util_pct
        self.idle_vram_pct = idle_vram_pct
        self.idle_minutes = idle_minutes
        self.process_exit_enabled = process_exit_enabled
        self.offline_enabled = offline_enabled
        self.offline_consecutive_fails = offline_consecutive_fails
        self.temp_enabled = temp_enabled
        self.temp_threshold_c = temp_threshold_c
        self.disk_enabled = disk_enabled
        self.disk_min_free_gb = disk_min_free_gb
        self.cost_enabled = cost_enabled
        self.ssh_session_cost_limit = ssh_session_cost_limit
        self.colab_balance_floor_cu = colab_balance_floor_cu
    }

    enum CodingKeys: String, CodingKey {
        case idle_enabled
        case idle_util_pct
        case idle_vram_pct
        case idle_minutes
        case process_exit_enabled
        case offline_enabled
        case offline_consecutive_fails
        case temp_enabled
        case temp_threshold_c
        case disk_enabled
        case disk_min_free_gb
        case cost_enabled
        case ssh_session_cost_limit
        case colab_balance_floor_cu
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let d = MonitorRules.default
        self.idle_enabled = (try? c.decodeIfPresent(Bool.self, forKey: .idle_enabled)) ?? d.idle_enabled
        self.idle_util_pct = decodeFlexibleDouble(from: c, forKey: .idle_util_pct, default: d.idle_util_pct)
        self.idle_vram_pct = decodeFlexibleDouble(from: c, forKey: .idle_vram_pct, default: d.idle_vram_pct)
        self.idle_minutes = decodeFlexibleInt(from: c, forKey: .idle_minutes, default: d.idle_minutes)
        self.process_exit_enabled = (try? c.decodeIfPresent(Bool.self, forKey: .process_exit_enabled)) ?? d.process_exit_enabled
        self.offline_enabled = (try? c.decodeIfPresent(Bool.self, forKey: .offline_enabled)) ?? d.offline_enabled
        self.offline_consecutive_fails = decodeFlexibleInt(from: c, forKey: .offline_consecutive_fails, default: d.offline_consecutive_fails)
        self.temp_enabled = (try? c.decodeIfPresent(Bool.self, forKey: .temp_enabled)) ?? d.temp_enabled
        self.temp_threshold_c = decodeFlexibleDouble(from: c, forKey: .temp_threshold_c, default: d.temp_threshold_c)
        self.disk_enabled = (try? c.decodeIfPresent(Bool.self, forKey: .disk_enabled)) ?? d.disk_enabled
        self.disk_min_free_gb = decodeFlexibleDouble(from: c, forKey: .disk_min_free_gb, default: d.disk_min_free_gb)
        self.cost_enabled = (try? c.decodeIfPresent(Bool.self, forKey: .cost_enabled)) ?? d.cost_enabled
        self.ssh_session_cost_limit = decodeFlexibleDouble(from: c, forKey: .ssh_session_cost_limit, default: d.ssh_session_cost_limit)
        self.colab_balance_floor_cu = decodeFlexibleDouble(from: c, forKey: .colab_balance_floor_cu, default: d.colab_balance_floor_cu)
    }
}

struct MonitorNotificationConfig: Codable, Equatable, Hashable {
    var macos_enabled: Bool
    var in_app_toast_enabled: Bool
    var webhook_enabled: Bool
    var webhook_channel: String
    var webhook_url: String

    static let `default` = MonitorNotificationConfig()

    init(
        macos_enabled: Bool = true,
        in_app_toast_enabled: Bool = true,
        webhook_enabled: Bool = false,
        webhook_channel: String = "feishu",
        webhook_url: String = ""
    ) {
        self.macos_enabled = macos_enabled
        self.in_app_toast_enabled = in_app_toast_enabled
        self.webhook_enabled = webhook_enabled
        self.webhook_channel = webhook_channel
        self.webhook_url = webhook_url
    }

    enum CodingKeys: String, CodingKey {
        case macos_enabled
        case in_app_toast_enabled
        case webhook_enabled
        case webhook_channel
        case webhook_url
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let d = MonitorNotificationConfig.default
        self.macos_enabled = (try? c.decodeIfPresent(Bool.self, forKey: .macos_enabled)) ?? d.macos_enabled
        self.in_app_toast_enabled = (try? c.decodeIfPresent(Bool.self, forKey: .in_app_toast_enabled)) ?? d.in_app_toast_enabled
        self.webhook_enabled = (try? c.decodeIfPresent(Bool.self, forKey: .webhook_enabled)) ?? d.webhook_enabled
        self.webhook_channel = (try? c.decodeIfPresent(String.self, forKey: .webhook_channel)) ?? d.webhook_channel
        self.webhook_url = (try? c.decodeIfPresent(String.self, forKey: .webhook_url)) ?? d.webhook_url
    }
}

struct ColabMonitorConfig: Codable, Equatable, Hashable {
    var monitor_active_runtime: Bool
    var subscribed_gpus: [String]
    var auto_wake_on_available: Bool

    static let `default` = ColabMonitorConfig()

    init(
        monitor_active_runtime: Bool = true,
        subscribed_gpus: [String] = [],
        auto_wake_on_available: Bool = false
    ) {
        self.monitor_active_runtime = monitor_active_runtime
        self.subscribed_gpus = subscribed_gpus
        self.auto_wake_on_available = auto_wake_on_available
    }

    enum CodingKeys: String, CodingKey {
        case monitor_active_runtime
        case subscribed_gpus
        case auto_wake_on_available
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let d = ColabMonitorConfig.default
        self.monitor_active_runtime = (try? c.decodeIfPresent(Bool.self, forKey: .monitor_active_runtime)) ?? d.monitor_active_runtime
        self.subscribed_gpus = (try? c.decodeIfPresent([String].self, forKey: .subscribed_gpus)) ?? d.subscribed_gpus
        self.auto_wake_on_available = (try? c.decodeIfPresent(Bool.self, forKey: .auto_wake_on_available)) ?? d.auto_wake_on_available
    }
}

struct SSHHostSubscription: Identifiable, Codable, Equatable, Hashable {
    var id: String { alias }
    var alias: String
    var enabled: Bool
    var auto_connect: Bool

    init(alias: String, enabled: Bool = true, auto_connect: Bool = false) {
        self.alias = alias
        self.enabled = enabled
        self.auto_connect = auto_connect
    }

    enum CodingKeys: String, CodingKey {
        case alias
        case enabled
        case auto_connect
    }

    init(from decoder: Decoder) throws {
        if let single = try? decoder.singleValueContainer(),
           let aliasStr = try? single.decode(String.self) {
            self.alias = aliasStr.trimmingCharacters(in: .whitespacesAndNewlines)
            self.enabled = true
            self.auto_connect = false
            return
        }
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.alias = (try? c.decodeIfPresent(String.self, forKey: .alias)) ?? ""
        self.enabled = (try? c.decodeIfPresent(Bool.self, forKey: .enabled)) ?? true
        self.auto_connect = (try? c.decodeIfPresent(Bool.self, forKey: .auto_connect)) ?? false
    }
}

struct WatchedProcessItem: Identifiable, Codable, Equatable, Hashable {
    var id: String
    var backend: String
    var target: String
    var pid: Int
    var gpu_index: Int
    var user: String
    var cmd: String
    var added_at: String
    var last_seen_at: String
    var alive: Bool

    init(
        id: String,
        backend: String,
        target: String,
        pid: Int,
        gpu_index: Int = 0,
        user: String = "",
        cmd: String = "",
        added_at: String = "",
        last_seen_at: String = "",
        alive: Bool = true
    ) {
        self.id = id
        self.backend = backend
        self.target = target
        self.pid = pid
        self.gpu_index = gpu_index
        self.user = user
        self.cmd = cmd
        self.added_at = added_at
        self.last_seen_at = last_seen_at
        self.alive = alive
    }

    enum CodingKeys: String, CodingKey {
        case id
        case backend
        case target
        case pid
        case gpu_index
        case user
        case cmd
        case added_at
        case last_seen_at
        case alive
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let backendVal = (try? c.decodeIfPresent(String.self, forKey: .backend)) ?? "ssh"
        let targetVal = (try? c.decodeIfPresent(String.self, forKey: .target)) ?? ""
        let pidVal = decodeFlexibleInt(from: c, forKey: .pid, default: 0)
        self.backend = backendVal
        self.target = targetVal
        self.pid = pidVal
        self.id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? "\(backendVal):\(targetVal):\(pidVal)"
        self.gpu_index = decodeFlexibleInt(from: c, forKey: .gpu_index, default: 0)
        self.user = (try? c.decodeIfPresent(String.self, forKey: .user)) ?? ""
        self.cmd = (try? c.decodeIfPresent(String.self, forKey: .cmd)) ?? ""
        self.added_at = decodeFlexibleTimestampString(from: c, forKey: .added_at)
        self.last_seen_at = decodeFlexibleTimestampString(from: c, forKey: .last_seen_at)
        self.alive = (try? c.decodeIfPresent(Bool.self, forKey: .alive)) ?? true
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(id, forKey: .id)
        try c.encode(backend, forKey: .backend)
        try c.encode(target, forKey: .target)
        try c.encode(pid, forKey: .pid)
        try c.encode(gpu_index, forKey: .gpu_index)
        try c.encode(user, forKey: .user)
        try c.encode(cmd, forKey: .cmd)
        if let d = MonitorFormatting.parseISO8601(added_at) {
            try c.encode(d.timeIntervalSince1970, forKey: .added_at)
        } else {
            try c.encode(added_at, forKey: .added_at)
        }
        if let d = MonitorFormatting.parseISO8601(last_seen_at) {
            try c.encode(d.timeIntervalSince1970, forKey: .last_seen_at)
        } else {
            try c.encode(last_seen_at, forKey: .last_seen_at)
        }
        try c.encode(alive, forKey: .alive)
    }
}

struct MonitorConfig: Codable, Equatable, Hashable {
    var version: Int
    var enabled: Bool
    var poll_interval_sec: Int
    var cooldown_minutes: Int
    var rules: MonitorRules
    var notifications: MonitorNotificationConfig
    var colab: ColabMonitorConfig
    var ssh_hosts: [SSHHostSubscription]
    var watched_processes: [WatchedProcessItem]

    static let `default` = MonitorConfig()

    init(
        version: Int = 1,
        enabled: Bool = true,
        poll_interval_sec: Int = 30,
        cooldown_minutes: Int = 15,
        rules: MonitorRules = .default,
        notifications: MonitorNotificationConfig = .default,
        colab: ColabMonitorConfig = .default,
        ssh_hosts: [SSHHostSubscription] = [],
        watched_processes: [WatchedProcessItem] = []
    ) {
        self.version = version
        self.enabled = enabled
        self.poll_interval_sec = poll_interval_sec
        self.cooldown_minutes = cooldown_minutes
        self.rules = rules
        self.notifications = notifications
        self.colab = colab
        self.ssh_hosts = ssh_hosts
        self.watched_processes = watched_processes
    }

    enum CodingKeys: String, CodingKey {
        case version
        case enabled
        case poll_interval_sec
        case cooldown_minutes
        case rules
        case notifications
        case colab
        case ssh_hosts
        case watched_processes
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let d = MonitorConfig.default
        self.version = decodeFlexibleInt(from: c, forKey: .version, default: d.version)
        self.enabled = (try? c.decodeIfPresent(Bool.self, forKey: .enabled)) ?? d.enabled
        self.poll_interval_sec = decodeFlexibleInt(from: c, forKey: .poll_interval_sec, default: d.poll_interval_sec)
        self.cooldown_minutes = decodeFlexibleInt(from: c, forKey: .cooldown_minutes, default: d.cooldown_minutes)
        self.rules = (try? c.decodeIfPresent(MonitorRules.self, forKey: .rules)) ?? .default
        self.notifications = (try? c.decodeIfPresent(MonitorNotificationConfig.self, forKey: .notifications)) ?? .default
        self.colab = (try? c.decodeIfPresent(ColabMonitorConfig.self, forKey: .colab)) ?? .default
        self.ssh_hosts = (try? c.decodeIfPresent([SSHHostSubscription].self, forKey: .ssh_hosts)) ?? []
        self.watched_processes = (try? c.decodeIfPresent([WatchedProcessItem].self, forKey: .watched_processes)) ?? []
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(version, forKey: .version)
        try c.encode(enabled, forKey: .enabled)
        try c.encode(poll_interval_sec, forKey: .poll_interval_sec)
        try c.encode(cooldown_minutes, forKey: .cooldown_minutes)
        try c.encode(rules, forKey: .rules)
        try c.encode(notifications, forKey: .notifications)
        try c.encode(colab, forKey: .colab)
        try c.encode(ssh_hosts.filter(\.enabled), forKey: .ssh_hosts)
        try c.encode(watched_processes, forKey: .watched_processes)
    }
}

struct MonitorAlertItem: Identifiable, Codable, Equatable, Hashable {
    var id: String
    var level: String
    var kind: String
    var backend: String
    var target: String
    var title: String
    var body: String
    var created_at: String
    var acknowledged: Bool

    init(
        id: String = UUID().uuidString,
        level: String = "info",
        kind: String = "",
        backend: String = "system",
        target: String = "",
        title: String = "",
        body: String = "",
        created_at: String = "",
        acknowledged: Bool = false
    ) {
        self.id = id
        self.level = level
        self.kind = kind
        self.backend = backend
        self.target = target
        self.title = title
        self.body = body
        self.created_at = created_at
        self.acknowledged = acknowledged
    }

    enum CodingKeys: String, CodingKey {
        case id
        case level
        case severity
        case kind
        case backend
        case target
        case title
        case body
        case created_at
        case acknowledged
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? UUID().uuidString
        let rawLevel = (try? c.decodeIfPresent(String.self, forKey: .level))
            ?? (try? c.decodeIfPresent(String.self, forKey: .severity))
            ?? "info"
        self.level = rawLevel
        self.kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? ""
        self.backend = (try? c.decodeIfPresent(String.self, forKey: .backend)) ?? "system"
        self.target = (try? c.decodeIfPresent(String.self, forKey: .target)) ?? ""
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.body = (try? c.decodeIfPresent(String.self, forKey: .body)) ?? ""
        self.created_at = decodeFlexibleTimestampString(from: c, forKey: .created_at)
        self.acknowledged = (try? c.decodeIfPresent(Bool.self, forKey: .acknowledged)) ?? false
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(id, forKey: .id)
        try c.encode(level, forKey: .level)
        try c.encode(kind, forKey: .kind)
        try c.encode(backend, forKey: .backend)
        try c.encode(target, forKey: .target)
        try c.encode(title, forKey: .title)
        try c.encode(body, forKey: .body)
        try c.encode(created_at, forKey: .created_at)
        try c.encode(acknowledged, forKey: .acknowledged)
    }
}

struct MonitorActionItem: Identifiable, Codable, Equatable, Hashable {
    var id: String { "\(action)_\(gpu ?? "")" }
    var action: String
    var gpu: String?

    init(action: String = "", gpu: String? = nil) {
        self.action = action
        self.gpu = gpu
    }

    enum CodingKeys: String, CodingKey {
        case action
        case gpu
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.action = (try? c.decodeIfPresent(String.self, forKey: .action)) ?? ""
        self.gpu = try? c.decodeIfPresent(String.self, forKey: .gpu)
    }
}

struct ColabMonitorSnapshot: Codable, Equatable, Hashable {
    var ok: Bool
    var logged_in: Bool
    var email: String?
    var paid_balance: Double?
    var burn_rate_hourly: Double?
    var active_assignments: Int?
    var eligible_gpus: [String]
    var eligible_tpus: [String]
    var sessions: [ColabBridgeSessionItem]?
    var gpus: [SSHGPUInfo]?
    var disk_free_gb: Double?
    var disk_total_gb: Double?
    var idle_seconds: Double?
    var polled_at: String?
    var error: String?

    init(
        ok: Bool = false,
        logged_in: Bool = false,
        email: String? = nil,
        paid_balance: Double? = nil,
        burn_rate_hourly: Double? = nil,
        active_assignments: Int? = nil,
        eligible_gpus: [String] = [],
        eligible_tpus: [String] = [],
        sessions: [ColabBridgeSessionItem]? = nil,
        gpus: [SSHGPUInfo]? = nil,
        disk_free_gb: Double? = nil,
        disk_total_gb: Double? = nil,
        idle_seconds: Double? = nil,
        polled_at: String? = nil,
        error: String? = nil
    ) {
        self.ok = ok
        self.logged_in = logged_in
        self.email = email
        self.paid_balance = paid_balance
        self.burn_rate_hourly = burn_rate_hourly
        self.active_assignments = active_assignments
        self.eligible_gpus = eligible_gpus
        self.eligible_tpus = eligible_tpus
        self.sessions = sessions
        self.gpus = gpus
        self.disk_free_gb = disk_free_gb
        self.disk_total_gb = disk_total_gb
        self.idle_seconds = idle_seconds
        self.polled_at = polled_at
        self.error = error
    }

    enum CodingKeys: String, CodingKey {
        case ok
        case logged_in
        case email
        case paid_balance
        case burn_rate_hourly
        case active_assignments
        case eligible_gpus
        case eligible_tpus
        case sessions
        case gpus
        case disk_free_gb
        case disk_total_gb
        case idle_seconds
        case polled_at
        case error
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? false
        self.logged_in = (try? c.decodeIfPresent(Bool.self, forKey: .logged_in)) ?? false
        self.email = try? c.decodeIfPresent(String.self, forKey: .email)
        self.paid_balance = decodeFlexibleOptionalDouble(from: c, forKey: .paid_balance)
        self.burn_rate_hourly = decodeFlexibleOptionalDouble(from: c, forKey: .burn_rate_hourly)
        self.active_assignments = try? c.decodeIfPresent(Int.self, forKey: .active_assignments)
        self.eligible_gpus = (try? c.decodeIfPresent([String].self, forKey: .eligible_gpus)) ?? []
        self.eligible_tpus = (try? c.decodeIfPresent([String].self, forKey: .eligible_tpus)) ?? []
        self.sessions = try? c.decodeIfPresent([ColabBridgeSessionItem].self, forKey: .sessions)
        self.gpus = try? c.decodeIfPresent([SSHGPUInfo].self, forKey: .gpus)
        self.disk_free_gb = decodeFlexibleOptionalDouble(from: c, forKey: .disk_free_gb)
        self.disk_total_gb = decodeFlexibleOptionalDouble(from: c, forKey: .disk_total_gb)
        self.idle_seconds = decodeFlexibleOptionalDouble(from: c, forKey: .idle_seconds)
        let ts = decodeFlexibleTimestampString(from: c, forKey: .polled_at)
        self.polled_at = ts.isEmpty ? nil : ts
        self.error = try? c.decodeIfPresent(String.self, forKey: .error)
    }

    func isGPUAvailable(_ gpu: String) -> Bool {
        let target = gpu.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !target.isEmpty else { return false }
        let normalized = eligible_gpus.map { $0.uppercased() }
        if normalized.contains(target) { return true }
        if target == "G4" {
            return normalized.contains(where: {
                $0.contains("G4") || $0.contains("PRO 6000") || $0.contains("PRO_6000") || $0.contains("BLACKWELL")
            })
        }
        return normalized.contains(where: { $0.contains(target) })
    }
}

struct SSHHostLiveSnapshot: Identifiable, Codable, Equatable, Hashable {
    var id: String { alias }
    var alias: String
    var ok: Bool
    var connected: Bool
    var hostname: String?
    var gpus: [SSHGPUInfo]?
    var ram_used_gb: Double?
    var ram_total_gb: Double?
    var disk_free_gb: Double?
    var disk_total_gb: Double?
    var hourly_cost: Double?
    var currency: String?
    var idle_seconds: Double?
    var idle_gpu_count: Int?
    var consecutive_failures: Int?
    var polled_at: String?
    var error: String?

    init(
        alias: String = "",
        ok: Bool = false,
        connected: Bool = false,
        hostname: String? = nil,
        gpus: [SSHGPUInfo]? = nil,
        ram_used_gb: Double? = nil,
        ram_total_gb: Double? = nil,
        disk_free_gb: Double? = nil,
        disk_total_gb: Double? = nil,
        hourly_cost: Double? = nil,
        currency: String? = nil,
        idle_seconds: Double? = nil,
        idle_gpu_count: Int? = nil,
        consecutive_failures: Int? = nil,
        polled_at: String? = nil,
        error: String? = nil
    ) {
        self.alias = alias
        self.ok = ok
        self.connected = connected
        self.hostname = hostname
        self.gpus = gpus
        self.ram_used_gb = ram_used_gb
        self.ram_total_gb = ram_total_gb
        self.disk_free_gb = disk_free_gb
        self.disk_total_gb = disk_total_gb
        self.hourly_cost = hourly_cost
        self.currency = currency
        self.idle_seconds = idle_seconds
        self.idle_gpu_count = idle_gpu_count
        self.consecutive_failures = consecutive_failures
        self.polled_at = polled_at
        self.error = error
    }

    enum CodingKeys: String, CodingKey {
        case alias
        case host
        case ok
        case connected
        case hostname
        case gpus
        case ram_used_gb
        case ram_total_gb
        case disk_free_gb
        case disk_total_gb
        case hourly_cost
        case currency
        case idle_seconds
        case idle_gpu_count
        case consecutive_failures
        case polled_at
        case error
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let rawAlias = (try? c.decodeIfPresent(String.self, forKey: .alias))
            ?? (try? c.decodeIfPresent(String.self, forKey: .host))
            ?? ""
        self.alias = rawAlias
        self.ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? false
        self.connected = (try? c.decodeIfPresent(Bool.self, forKey: .connected)) ?? self.ok
        self.hostname = try? c.decodeIfPresent(String.self, forKey: .hostname)
        self.gpus = try? c.decodeIfPresent([SSHGPUInfo].self, forKey: .gpus)
        self.ram_used_gb = decodeFlexibleOptionalDouble(from: c, forKey: .ram_used_gb)
        self.ram_total_gb = decodeFlexibleOptionalDouble(from: c, forKey: .ram_total_gb)
        self.disk_free_gb = decodeFlexibleOptionalDouble(from: c, forKey: .disk_free_gb)
        self.disk_total_gb = decodeFlexibleOptionalDouble(from: c, forKey: .disk_total_gb)
        self.hourly_cost = decodeFlexibleOptionalDouble(from: c, forKey: .hourly_cost)
        self.currency = try? c.decodeIfPresent(String.self, forKey: .currency)
        self.idle_seconds = decodeFlexibleOptionalDouble(from: c, forKey: .idle_seconds)
        self.idle_gpu_count = try? c.decodeIfPresent(Int.self, forKey: .idle_gpu_count)
        self.consecutive_failures = try? c.decodeIfPresent(Int.self, forKey: .consecutive_failures)
        let ts = decodeFlexibleTimestampString(from: c, forKey: .polled_at)
        self.polled_at = ts.isEmpty ? nil : ts
        self.error = try? c.decodeIfPresent(String.self, forKey: .error)
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(alias, forKey: .alias)
        try c.encode(ok, forKey: .ok)
        try c.encode(connected, forKey: .connected)
        try c.encodeIfPresent(hostname, forKey: .hostname)
        try c.encodeIfPresent(gpus, forKey: .gpus)
        try c.encodeIfPresent(ram_used_gb, forKey: .ram_used_gb)
        try c.encodeIfPresent(ram_total_gb, forKey: .ram_total_gb)
        try c.encodeIfPresent(disk_free_gb, forKey: .disk_free_gb)
        try c.encodeIfPresent(disk_total_gb, forKey: .disk_total_gb)
        try c.encodeIfPresent(hourly_cost, forKey: .hourly_cost)
        try c.encodeIfPresent(currency, forKey: .currency)
        try c.encodeIfPresent(idle_seconds, forKey: .idle_seconds)
        try c.encodeIfPresent(idle_gpu_count, forKey: .idle_gpu_count)
        try c.encodeIfPresent(consecutive_failures, forKey: .consecutive_failures)
        try c.encodeIfPresent(polled_at, forKey: .polled_at)
        try c.encodeIfPresent(error, forKey: .error)
    }
}

struct MonitorPayload: Codable {
    var ok: Bool
    var error: String?
    var config: MonitorConfig
    var colab_snapshot: ColabMonitorSnapshot?
    var ssh_snapshots: [SSHHostLiveSnapshot]
    var alerts: [MonitorAlertItem]
    var new_alerts: [MonitorAlertItem]
    var actions: [MonitorActionItem]
    var unread_count: Int
    var last_poll_at: String?

    init(
        ok: Bool = true,
        error: String? = nil,
        config: MonitorConfig = .default,
        colab_snapshot: ColabMonitorSnapshot? = nil,
        ssh_snapshots: [SSHHostLiveSnapshot] = [],
        alerts: [MonitorAlertItem] = [],
        new_alerts: [MonitorAlertItem] = [],
        actions: [MonitorActionItem] = [],
        unread_count: Int = 0,
        last_poll_at: String? = nil
    ) {
        self.ok = ok
        self.error = error
        self.config = config
        self.colab_snapshot = colab_snapshot
        self.ssh_snapshots = ssh_snapshots
        self.alerts = alerts
        self.new_alerts = new_alerts
        self.actions = actions
        self.unread_count = unread_count
        self.last_poll_at = last_poll_at
    }

    enum CodingKeys: String, CodingKey {
        case ok
        case error
        case config
        case colab_snapshot
        case ssh_snapshots
        case alerts
        case new_alerts
        case actions
        case unread_count
        case last_poll_at
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? false
        self.error = try? c.decodeIfPresent(String.self, forKey: .error)
        self.config = (try? c.decodeIfPresent(MonitorConfig.self, forKey: .config)) ?? .default
        self.colab_snapshot = try? c.decodeIfPresent(ColabMonitorSnapshot.self, forKey: .colab_snapshot)
        if let arr = try? c.decodeIfPresent([SSHHostLiveSnapshot].self, forKey: .ssh_snapshots) {
            self.ssh_snapshots = arr
        } else if let dict = try? c.decodeIfPresent([String: SSHHostLiveSnapshot].self, forKey: .ssh_snapshots) {
            self.ssh_snapshots = dict.keys.sorted().map { key in
                var item = dict[key]!
                if item.alias.isEmpty { item.alias = key }
                return item
            }
        } else {
            self.ssh_snapshots = []
        }
        self.alerts = (try? c.decodeIfPresent([MonitorAlertItem].self, forKey: .alerts)) ?? []
        self.new_alerts = (try? c.decodeIfPresent([MonitorAlertItem].self, forKey: .new_alerts)) ?? []
        self.actions = (try? c.decodeIfPresent([MonitorActionItem].self, forKey: .actions)) ?? []
        let fallbackUnread = self.alerts.filter { !$0.acknowledged }.count
        self.unread_count = decodeFlexibleInt(from: c, forKey: .unread_count, default: fallbackUnread)
        let pollTS = decodeFlexibleTimestampString(from: c, forKey: .last_poll_at)
        self.last_poll_at = pollTS.isEmpty ? nil : pollTS
    }
}

struct MonitorWebhookTestResult: Codable {
    var ok: Bool
    var status_code: Int?
    var message: String?
    var error: String?

    init(ok: Bool = false, status_code: Int? = nil, message: String? = nil, error: String? = nil) {
        self.ok = ok
        self.status_code = status_code
        self.message = message
        self.error = error
    }

    private struct NestedWebhookResult: Codable {
        var ok: Bool?
        var status: Int?
        var status_code: Int?
        var message: String?
        var error: String?
    }

    enum CodingKeys: String, CodingKey {
        case ok
        case status
        case status_code
        case message
        case error
        case webhook_result
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let nested = try? c.decodeIfPresent(NestedWebhookResult.self, forKey: .webhook_result)
        self.ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? nested?.ok ?? false
        self.status_code = (try? c.decodeIfPresent(Int.self, forKey: .status_code))
            ?? (try? c.decodeIfPresent(Int.self, forKey: .status))
            ?? nested?.status_code
            ?? nested?.status
        self.message = (try? c.decodeIfPresent(String.self, forKey: .message)) ?? nested?.message
        let rawError = (try? c.decodeIfPresent(String.self, forKey: .error)) ?? nested?.error
        self.error = (rawError?.isEmpty == false) ? rawError : nil
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encodeIfPresent(status_code, forKey: .status_code)
        try c.encodeIfPresent(message, forKey: .message)
        try c.encodeIfPresent(error, forKey: .error)
    }
}

enum MonitorFormatting {
    static let colabGPUChoices: [String] = ["G4", "H100", "A100", "L4", "T4"]

    private static let formatterLock = NSLock()
    private static let isoFormatter: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()
    private static let isoFracFormatter: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()
    private static let fallbackParser: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd'T'HH:mm:ss"
        return f
    }()
    private static let shortTimeFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "HH:mm:ss"
        return f
    }()
    private static let hourMinuteFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "HH:mm"
        return f
    }()

    static func formatISO8601(_ date: Date) -> String {
        formatterLock.lock()
        defer { formatterLock.unlock() }
        return isoFormatter.string(from: date)
    }

    static func parseISO8601(_ raw: String) -> Date? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        if let epoch = Double(trimmed), epoch > 1_000_000_000 {
            return Date(timeIntervalSince1970: epoch)
        }
        formatterLock.lock()
        defer { formatterLock.unlock() }
        if let d = isoFracFormatter.date(from: trimmed) { return d }
        if let d = isoFormatter.date(from: trimmed) { return d }
        return fallbackParser.date(from: trimmed)
    }

    static func shortTimestamp(_ raw: String) -> String {
        guard let date = parseISO8601(raw) else {
            return raw.isEmpty ? "—" : String(raw.suffix(8))
        }
        formatterLock.lock()
        defer { formatterLock.unlock() }
        return shortTimeFormatter.string(from: date)
    }

    static func relativeOrShortTime(_ raw: String) -> String {
        guard let date = parseISO8601(raw) else {
            return raw.isEmpty ? "" : String(raw.suffix(8))
        }
        let delta = max(0, Int(Date().timeIntervalSince(date)))
        if delta < 60 {
            return L("刚刚", "just now")
        }
        if delta < 3600 {
            let mins = delta / 60
            return L("\(mins)分钟前", "\(mins)m ago")
        }
        formatterLock.lock()
        defer { formatterLock.unlock() }
        return hourMinuteFormatter.string(from: date)
    }

    static func idleDurationText(_ seconds: Double) -> String {
        let s = max(0, Int(seconds))
        if s < 60 { return L("空闲", "Idle") }
        let mins = s / 60
        if mins < 60 { return L("空闲 \(mins)m", "Idle \(mins)m") }
        let hrs = mins / 60
        let rem = mins % 60
        return rem > 0 ? L("空闲 \(hrs)h\(rem)m", "Idle \(hrs)h\(rem)m") : L("空闲 \(hrs)h", "Idle \(hrs)h")
    }

    static func currencySymbol(_ currency: String?) -> String {
        let code = (currency ?? "CNY").trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        switch code {
        case "USD": return "$"
        case "EUR": return "€"
        default: return "¥"
        }
    }
}
