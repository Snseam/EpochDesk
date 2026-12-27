import Foundation
import Security
import AppKit

// MARK: - macOS Keychain 安全存储管理密码（替代明文 UserDefaults，自动无损迁移旧数据）

enum EpochDeskKeychain {
    private static let service = "dev.snseam.epochdesk.admin"
    private static let oauthService = "dev.snseam.epochdesk.google_oauth"
    private static let hubTokenService = "dev.snseam.epochdesk.hub_tokens"
    private static let meshService = "dev.snseam.epochdesk.mesh"
    private static let legacyDefaultsKey = "adminPasswordsByURL"
    private static let migratedFlagKey = "migratedAdminPasswordsToKeychain_v1"

    /// Opt-in flag for isolated demo/CI runs so no real Keychain credentials are read or modified.
    private static var isDisabledForSession: Bool {
        ProcessInfo.processInfo.environment["EPOCHDESK_NO_KEYCHAIN"] == "1"
    }

    private static func normalizeKey(_ rawURL: String) -> String {
        var raw = rawURL.trimmingCharacters(in: .whitespacesAndNewlines)
        while raw.hasSuffix("/") { raw.removeLast() }
        return raw
    }

    static func migrateLegacyPlaintextIfNeeded() {
        guard !isDisabledForSession else { return }
        let std = UserDefaults.standard
        guard !std.bool(forKey: migratedFlagKey) else { return }
        std.set(true, forKey: migratedFlagKey)
        if let legacy = std.dictionary(forKey: legacyDefaultsKey) as? [String: String] {
            for (rawKey, pw) in legacy where !pw.isEmpty {
                let norm = normalizeKey(rawKey)
                guard !norm.isEmpty else { continue }
                if readRawPassword(for: norm).isEmpty {
                    savePassword(pw, for: norm)
                }
            }
            std.removeObject(forKey: legacyDefaultsKey)
        }
    }

    static func loadPassword(for normalizedURL: String) -> String {
        migrateLegacyPlaintextIfNeeded()
        return readRawPassword(for: normalizedURL)
    }

    private static func readRawPassword(for normalizedURL: String) -> String {
        guard !isDisabledForSession, !normalizedURL.isEmpty else { return "" }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: normalizedURL,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne
        ]
        var result: AnyObject?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        guard status == errSecSuccess,
              let data = result as? Data,
              let password = String(data: data, encoding: .utf8) else {
            return ""
        }
        return password
    }

    @discardableResult
    static func savePassword(_ password: String, for normalizedURL: String) -> Bool {
        guard !isDisabledForSession, !normalizedURL.isEmpty else { return false }
        if password.isEmpty {
            deletePassword(for: normalizedURL)
            return true
        }
        let data = Data(password.utf8)
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: normalizedURL
        ]
        let attributes: [String: Any] = [
            kSecValueData as String: data
        ]
        let updateStatus = SecItemUpdate(query as CFDictionary, attributes as CFDictionary)
        if updateStatus == errSecSuccess {
            return true
        }
        var addQuery = query
        addQuery[kSecValueData as String] = data
        addQuery[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlock
        return SecItemAdd(addQuery as CFDictionary, nil) == errSecSuccess
    }

    static func deletePassword(for normalizedURL: String) {
        guard !isDisabledForSession, !normalizedURL.isEmpty else { return }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: normalizedURL
        ]
        SecItemDelete(query as CFDictionary)
    }

    // MARK: - 多 Google 账号 OAuth 凭证 Keychain 安全存储

    @discardableResult
    static func saveGoogleOAuthToken(_ tokenJSON: String, forEmail email: String) -> Bool {
        guard !isDisabledForSession else { return false }
        let key = email.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !key.isEmpty, !tokenJSON.isEmpty else { return false }
        let data = Data(tokenJSON.utf8)
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: oauthService,
            kSecAttrAccount as String: key
        ]
        let attrs: [String: Any] = [kSecValueData as String: data]
        let updateStatus = SecItemUpdate(query as CFDictionary, attrs as CFDictionary)
        if updateStatus == errSecSuccess {
            return true
        }
        guard updateStatus == errSecItemNotFound else {
            return false
        }
        var addQuery = query
        addQuery[kSecValueData as String] = data
        addQuery[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlock
        return SecItemAdd(addQuery as CFDictionary, nil) == errSecSuccess
    }

    static func loadGoogleOAuthToken(forEmail email: String) -> String {
        guard !isDisabledForSession else { return "" }
        let key = email.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !key.isEmpty else { return "" }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: oauthService,
            kSecAttrAccount as String: key,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne
        ]
        var result: AnyObject?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        guard status == errSecSuccess,
              let data = result as? Data,
              let json = String(data: data, encoding: .utf8) else {
            return ""
        }
        return json
    }

    static func deleteGoogleOAuthToken(forEmail email: String) {
        guard !isDisabledForSession else { return }
        let key = email.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !key.isEmpty else { return }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: oauthService,
            kSecAttrAccount as String: key
        ]
        SecItemDelete(query as CFDictionary)
    }

    // MARK: - 分布式 Mesh 密钥 Keychain 安全存储 (dev.snseam.epochdesk.mesh)

    @discardableResult
    static func saveMeshSecret(_ secret: String, forKey key: String) -> Bool {
        guard !isDisabledForSession else { return false }
        let account = key.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !account.isEmpty, !secret.isEmpty else { return false }
        let data = Data(secret.utf8)
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: meshService,
            kSecAttrAccount as String: account
        ]
        let updateStatus = SecItemUpdate(query as CFDictionary, [kSecValueData as String: data] as CFDictionary)
        if updateStatus == errSecSuccess { return true }
        var addQuery = query
        addQuery[kSecValueData as String] = data
        addQuery[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlock
        return SecItemAdd(addQuery as CFDictionary, nil) == errSecSuccess
    }

    static func loadMeshSecret(forKey key: String) -> String {
        guard !isDisabledForSession else { return "" }
        let account = key.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !account.isEmpty else { return "" }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: meshService,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne
        ]
        var result: AnyObject?
        guard SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data,
              let str = String(data: data, encoding: .utf8) else { return "" }
        return str
    }

    static func deleteMeshSecret(forKey key: String) {
        guard !isDisabledForSession else { return }
        let account = key.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !account.isEmpty else { return }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: meshService,
            kSecAttrAccount as String: account
        ]
        SecItemDelete(query as CFDictionary)
    }

    // MARK: - 模型社区 Token (HuggingFace / ModelScope) Keychain 安全存储

    @discardableResult
    static func saveHubToken(_ token: String, provider: String) -> Bool {
        guard !isDisabledForSession else { return false }
        let account = provider.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !account.isEmpty else { return false }
        let clean = token.trimmingCharacters(in: .whitespacesAndNewlines)
        if clean.isEmpty {
            deleteHubToken(provider: account)
            return true
        }
        let data = Data(clean.utf8)
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: hubTokenService,
            kSecAttrAccount as String: account
        ]
        let attrs: [String: Any] = [kSecValueData as String: data]
        let updateStatus = SecItemUpdate(query as CFDictionary, attrs as CFDictionary)
        if updateStatus == errSecSuccess {
            return true
        }
        guard updateStatus == errSecItemNotFound else {
            return false
        }
        var addQuery = query
        addQuery[kSecValueData as String] = data
        addQuery[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlock
        return SecItemAdd(addQuery as CFDictionary, nil) == errSecSuccess
    }

    static func loadHubToken(provider: String, legacyDefaultsKey: String? = nil) -> String {
        guard !isDisabledForSession else { return "" }
        let account = provider.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !account.isEmpty else { return "" }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: hubTokenService,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne
        ]
        var result: AnyObject?
        if SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess,
           let data = result as? Data,
           let token = String(data: data, encoding: .utf8),
           !token.isEmpty {
            return token
        }
        if let legacyKey = legacyDefaultsKey,
           let legacy = UserDefaults.standard.string(forKey: legacyKey),
           !legacy.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            let trimmed = legacy.trimmingCharacters(in: .whitespacesAndNewlines)
            if saveHubToken(trimmed, provider: account) {
                UserDefaults.standard.removeObject(forKey: legacyKey)
            }
            return trimmed
        }
        return ""
    }

    static func deleteHubToken(provider: String) {
        guard !isDisabledForSession else { return }
        let account = provider.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !account.isEmpty else { return }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: hubTokenService,
            kSecAttrAccount as String: account
        ]
        SecItemDelete(query as CFDictionary)
    }
}

// MARK: - AI Agent Skill 模板加载与一键安装 (~/.claude/skills/epochdesk-gpu/SKILL.md)

enum AgentSkillStore {
    private static let cachedSkillMarkdown: String = {
        if let path = LocalRuntimePaths.resolveBundledOrRepoConfig("epochdesk_agent_skill.md"),
           let txt = try? String(contentsOfFile: path, encoding: .utf8),
           !txt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return txt
        }
        return """
        ---
        name: epochdesk-gpu
        description: Provision and manage Google Colab GPUs via EpochDesk MCP with automatic fallback, remote Cost Guard, colab_exec, file sync, and zero-idle release.
        ---

        # EpochDesk Cloud GPU Workflow
        1. Call `colab_status` (or `colab_accounts`) to check remaining CU balance and active VMs.
        2. Call `colab_wake` with fallback chain and remote Cost Guard (`session_cu_cap`, `balance_floor_cu`).
        3. Use `colab_upload`, `colab_exec`, and `colab_download` to run remote GPU tasks and pull artifacts.
        4. Call `colab_stop_all` when done to stop CU billing.
        """
    }()

    static func loadSkillMarkdown() -> String {
        cachedSkillMarkdown
    }

    static func installToClaudeSkills() throws -> String {
        let home = FileManager.default.homeDirectoryForCurrentUser
        let dir = home.appendingPathComponent(".claude/skills/epochdesk-gpu", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let dest = dir.appendingPathComponent("SKILL.md")
        try loadSkillMarkdown().write(to: dest, atomically: true, encoding: .utf8)
        return dest.path
    }
}

// MARK: - 外部可配置模型目录 & ComfyUI 预设工作流存储（免重新编译热重载）

enum CatalogConfigStore {
    static var userConfigDir: URL {
        let dir = LocalRuntimePaths.appSupportDir.appendingPathComponent("config", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    static var userModelsConfigURL: URL {
        userConfigDir.appendingPathComponent("models.json")
    }

    static var userWorkflowsConfigURL: URL {
        userConfigDir.appendingPathComponent("comfyui_workflows.json")
    }

    static func ensureDefaultConfigsSeeded() {
        seedConfigIfMissing(filename: "models.json", destination: userModelsConfigURL)
        seedConfigIfMissing(filename: "comfyui_workflows.json", destination: userWorkflowsConfigURL)
    }

    private static func seedConfigIfMissing(filename: String, destination: URL) {
        let fm = FileManager.default
        guard !fm.fileExists(atPath: destination.path) else { return }
        if let src = LocalRuntimePaths.resolveBundledOrRepoConfig(filename),
           fm.fileExists(atPath: src) {
            try? fm.copyItem(atPath: src, toPath: destination.path)
            return
        }
        // Fallback: serialize built-in defaults if bundled config wasn't found
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        if filename == "models.json", let data = try? encoder.encode(OPEN_MODEL_CATALOG) {
            try? data.write(to: destination, options: .atomic)
        } else if filename == "comfyui_workflows.json", let data = try? encoder.encode(DEFAULT_COMFY_PRESET_PACKS) {
            try? data.write(to: destination, options: .atomic)
        }
    }

    static func loadModelsCatalog() -> [OpenModelSpec] {
        ensureDefaultConfigsSeeded()
        if let data = try? Data(contentsOf: userModelsConfigURL),
           let decoded = try? JSONDecoder().decode([OpenModelSpec].self, from: data),
           !decoded.isEmpty {
            return decoded
        }
        if let bundled = LocalRuntimePaths.resolveBundledOrRepoConfig("models.json"),
           let data = try? Data(contentsOf: URL(fileURLWithPath: bundled)),
           let decoded = try? JSONDecoder().decode([OpenModelSpec].self, from: data),
           !decoded.isEmpty {
            return decoded
        }
        return OPEN_MODEL_CATALOG
    }

    static func loadComfyWorkflowPacks() -> [ComfyPresetPackItem] {
        ensureDefaultConfigsSeeded()
        if let data = try? Data(contentsOf: userWorkflowsConfigURL),
           let decoded = try? JSONDecoder().decode([ComfyPresetPackItem].self, from: data),
           !decoded.isEmpty {
            return decoded
        }
        if let bundled = LocalRuntimePaths.resolveBundledOrRepoConfig("comfyui_workflows.json"),
           let data = try? Data(contentsOf: URL(fileURLWithPath: bundled)),
           let decoded = try? JSONDecoder().decode([ComfyPresetPackItem].self, from: data),
           !decoded.isEmpty {
            return decoded
        }
        return DEFAULT_COMFY_PRESET_PACKS
    }

    static func saveModelsCatalog(_ models: [OpenModelSpec]) {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        if let data = try? encoder.encode(models) {
            try? data.write(to: userModelsConfigURL, options: .atomic)
        }
    }

    static func restoreDefaultModelsCatalog() -> [OpenModelSpec] {
        let fm = FileManager.default
        if let bundled = LocalRuntimePaths.resolveBundledOrRepoConfig("models.json"),
           fm.fileExists(atPath: bundled) {
            try? fm.removeItem(at: userModelsConfigURL)
            try? fm.copyItem(atPath: bundled, toPath: userModelsConfigURL.path)
            return loadModelsCatalog()
        }
        saveModelsCatalog(OPEN_MODEL_CATALOG)
        return OPEN_MODEL_CATALOG
    }

    static func openConfigFolderInFinder() {
        ensureDefaultConfigsSeeded()
        NSWorkspace.shared.open(userConfigDir)
    }
}
