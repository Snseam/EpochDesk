import SwiftUI
import AppKit
import AVKit
import UniformTypeIdentifiers
import ObjectiveC.runtime

// MARK: - 自定义 HuggingFace 模型仓库添加弹窗

struct AddCustomHFModelMacSheet: View {
    @ObservedObject var vm: StudioViewModel
    @ObservedObject private var i18n = LanguageManager.shared
    @Environment(\.dismiss) private var dismiss
    @Environment(\.colorScheme) private var colorScheme
    @State private var trendingFilterText: String = ""

    private let trendingTabs: [(id: String, zh: String, en: String)] = [
        ("all", "综合热榜", "Trending"),
        ("gguf", "GGUF 量化", "GGUF"),
        ("llm", "对话 / 视觉", "LLM / VLM"),
        ("image_video", "生图 / 视频", "Image / Video"),
    ]

    var body: some View {
        let palette = StudioPalette(colorScheme: colorScheme)
        Group {
            if vm.showHFModelDetailOverlay {
                HFModelDetailMacOverlayView(vm: vm) { query in
                    trendingFilterText = query
                    vm.trendingHFCategory = "all"
                    vm.showHFModelDetailOverlay = false
                    if vm.activeHubBrowseSource != .modelscope {
                        vm.activeHubBrowseSource = .modelscope
                    } else {
                        Task {
                            await vm.fetchHubTrendingModels(
                                source: .modelscope,
                                category: "all",
                                searchQuery: query,
                                forceRefresh: true
                            )
                        }
                    }
                }
            } else {
                mainFormView
            }
        }
        .padding(18)
        .frame(width: 680)
        .background(palette.workspaceCardFill)
        .task(id: vm.activeHubBrowseSource) {
            await vm.fetchHubTrendingModels(
                source: vm.activeHubBrowseSource,
                category: vm.trendingHFCategory,
                searchQuery: trendingFilterText,
                forceRefresh: true
            )
        }
    }

    private var isModelScope: Bool {
        vm.activeHubBrowseSource == .modelscope
    }

    private var mainFormView: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                HStack(spacing: 8) {
                    Image(systemName: isModelScope ? "sparkle.magnifyingglass" : "plus.square.on.square")
                        .font(.system(size: 16, weight: .bold))
                        .foregroundStyle(isModelScope ? Color.purple : Color.accentColor)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(L("模型中心浏览器 · HuggingFace & 魔搭社区", "Model Hub Browser · HuggingFace & ModelScope"))
                            .font(.system(size: 15, weight: .bold))
                        Text(L("支持双源热榜检索、量化分片预览与显存评估，一键拉取至 Colab / Google Drive 或 SSH 主机", "Browse HF & ModelScope trending repos, inspect shards & VRAM fit, and pull to Colab/Drive or SSH"))
                            .font(.system(size: 11))
                            .foregroundStyle(.secondary)
                    }
                }
                Spacer()
                Picker("", selection: $vm.activeHubBrowseSource) {
                    Text("HuggingFace").tag(ModelHubSource.huggingface)
                    Text(L("魔搭 ModelScope", "ModelScope")).tag(ModelHubSource.modelscope)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .controlSize(.small)
                .frame(width: 210)

                Button {
                    dismiss()
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .font(.system(size: 16))
                        .foregroundStyle(.secondary)
                }
                .buttonStyle(.plain)
            }

            Divider()

            VStack(alignment: .leading, spacing: 7) {
                HStack(spacing: 6) {
                    Image(systemName: "chart.line.uptrend.xyaxis")
                        .foregroundStyle(isModelScope ? Color.purple : Color.accentColor)
                        .font(.system(size: 12, weight: .bold))
                    Text(isModelScope
                         ? L("魔搭社区热门与搜索（国内直连高速）", "ModelScope Popular & Search")
                         : L("HuggingFace 实时热榜与搜索（含参数量与当前显存评估）", "Live HuggingFace Trending & Search (with VRAM Fit)"))
                        .font(.system(size: 12, weight: .bold))
                    Spacer()
                    ForEach(trendingTabs, id: \.id) { tab in
                        let isSel = vm.trendingHFCategory == tab.id
                        Button {
                            Task {
                                await vm.fetchHubTrendingModels(
                                    source: vm.activeHubBrowseSource,
                                    category: tab.id,
                                    searchQuery: trendingFilterText,
                                    forceRefresh: true
                                )
                            }
                        } label: {
                            Text(L(tab.zh, tab.en))
                                .font(.system(size: 10.5, weight: isSel ? .bold : .medium))
                                .padding(.horizontal, 8)
                                .padding(.vertical, 3)
                                .background(
                                    Capsule().fill(isSel ? (isModelScope ? Color.purple : Color.accentColor) : Color.primary.opacity(0.07))
                                )
                                .foregroundStyle(isSel ? Color.white : Color.primary)
                        }
                        .buttonStyle(.plain)
                    }
                    Button {
                        Task {
                            await vm.fetchHubTrendingModels(
                                source: vm.activeHubBrowseSource,
                                category: vm.trendingHFCategory,
                                searchQuery: trendingFilterText,
                                forceRefresh: true
                            )
                        }
                    } label: {
                        HStack(spacing: 3) {
                            if vm.isLoadingTrendingHF {
                                ProgressView().controlSize(.mini)
                            } else {
                                Image(systemName: "arrow.clockwise")
                                    .font(.system(size: 10, weight: .bold))
                            }
                            Text(L("刷新", "Refresh"))
                                .font(.system(size: 10.5, weight: .semibold))
                        }
                        .foregroundStyle(isModelScope ? Color.purple : Color.accentColor)
                    }
                    .buttonStyle(.plain)
                }

                HStack(spacing: 6) {
                    Image(systemName: "magnifyingglass")
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                    TextField(
                        isModelScope
                            ? L("搜索魔搭社区模型 (如 Qwen3 / DeepSeek / Wan2.1 / FLUX)，回车在线检索...", "Search ModelScope (e.g. Qwen3 / DeepSeek / Wan2.1), press Return...")
                            : L("搜索 HuggingFace 模型 (如 Qwen3 GGUF / DeepSeek / Flux)，回车在线检索...", "Search HuggingFace (e.g. Qwen3 GGUF / DeepSeek / Flux), press Return..."),
                        text: $trendingFilterText
                    )
                    .textFieldStyle(.roundedBorder)
                    .font(.system(size: 11.5))
                    .onSubmit {
                        Task {
                            await vm.fetchHubTrendingModels(
                                source: vm.activeHubBrowseSource,
                                category: vm.trendingHFCategory,
                                searchQuery: trendingFilterText,
                                forceRefresh: true
                            )
                        }
                    }
                    if !trendingFilterText.isEmpty {
                        Button {
                            trendingFilterText = ""
                            Task {
                                await vm.fetchHubTrendingModels(
                                    source: vm.activeHubBrowseSource,
                                    category: vm.trendingHFCategory,
                                    searchQuery: "",
                                    forceRefresh: true
                                )
                            }
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .font(.system(size: 12))
                                .foregroundStyle(.secondary)
                        }
                        .buttonStyle(.plain)
                    }
                    Button {
                        Task {
                            await vm.fetchHubTrendingModels(
                                source: vm.activeHubBrowseSource,
                                category: vm.trendingHFCategory,
                                searchQuery: trendingFilterText,
                                forceRefresh: true
                            )
                        }
                    } label: {
                        Text(isModelScope ? L("搜魔搭", "Search MS") : L("搜 HF", "Search HF"))
                            .font(.system(size: 11, weight: .semibold))
                    }
                    .controlSize(.small)
                }

                if vm.trendingHFModels.isEmpty {
                    HStack(spacing: 6) {
                        if vm.isLoadingTrendingHF {
                            ProgressView().controlSize(.small)
                            Text(L("正在从 \(vm.activeHubBrowseSource.displayName) 实时拉取模型及显存评估...", "Fetching models & VRAM fit from \(vm.activeHubBrowseSource.displayName)..."))
                                .font(.system(size: 11))
                                .foregroundStyle(.secondary)
                        } else {
                            Text(L("未找到匹配模型，可切换社区源、更换关键词，或直接在下方输入 Repo ID。", "No matching models found. Try switching hub source or enter Repo ID below."))
                                .font(.system(size: 11))
                                .foregroundStyle(.secondary)
                        }
                    }
                    .frame(maxWidth: .infinity, minHeight: 80)
                    .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.03)))
                } else {
                    ScrollView(.vertical, showsIndicators: true) {
                        LazyVGrid(
                            columns: [
                                GridItem(.flexible(minimum: 250), spacing: 8),
                                GridItem(.flexible(minimum: 250), spacing: 8),
                            ],
                            spacing: 7
                        ) {
                            ForEach(vm.trendingHFModels) { item in
                                let isSel = vm.customRepoInput == item.repo_id
                                Button {
                                    vm.customRepoInput = item.repo_id
                                    vm.customIncludePatternInput = item.suggested_pattern
                                    vm.customDisplayNameInput = item.name
                                    vm.customModalityInput = item.modality
                                } label: {
                                    VStack(alignment: .leading, spacing: 4) {
                                        HStack(spacing: 4) {
                                            if item.is_gated {
                                                Image(systemName: "lock.fill")
                                                    .font(.system(size: 9.5))
                                                    .foregroundStyle(.orange)
                                                    .help(item.resolvedSource == .modelscope
                                                          ? L("受限模型 (Gated Repo)：需填写 ModelScope Token 并同意协议", "Gated repo: requires ModelScope Token & license agreement")
                                                          : L("受限模型 (Gated Repo)：需填写 HF Token 并同意协议", "Gated repo: requires HF Token & license agreement"))
                                            }
                                            Text(item.name)
                                                .font(.system(size: 11.5, weight: .bold))
                                                .foregroundStyle(.primary)
                                                .lineLimit(1)
                                            Spacer(minLength: 4)
                                            if let pLabel = item.param_label, !pLabel.isEmpty {
                                                Text(pLabel)
                                                    .font(.system(size: 9.5, weight: .heavy, design: .rounded))
                                                    .padding(.horizontal, 5.5)
                                                    .padding(.vertical, 1.5)
                                                    .background(Capsule().fill(Color.purple.opacity(0.16)))
                                                    .foregroundStyle(Color.purple)
                                            }
                                            Text(item.is_gguf ? "GGUF" : item.pipeline_tag)
                                                .font(.system(size: 9, weight: .semibold))
                                                .padding(.horizontal, 5)
                                                .padding(.vertical, 1.5)
                                                .background(Capsule().fill(Color.accentColor.opacity(0.14)))
                                                .foregroundStyle(Color.accentColor)
                                            if item.likes > 0 {
                                                HStack(spacing: 2) {
                                                    Image(systemName: "heart.fill")
                                                        .font(.system(size: 8))
                                                    Text("\(item.likes)")
                                                        .font(.system(size: 9.5, weight: .medium))
                                                }
                                                .foregroundStyle(.secondary)
                                            }
                                        }
                                        Text(item.repo_id)
                                            .font(.system(size: 9.5, design: .monospaced))
                                            .foregroundStyle(.secondary)
                                            .lineLimit(1)
                                            .truncationMode(.middle)
                                        HStack(spacing: 5) {
                                            Circle()
                                                .fill(item.deployBadgeColor)
                                                .frame(width: 6, height: 6)
                                            Text(item.localizedDeployLabel)
                                                .font(.system(size: 9.5, weight: .semibold))
                                                .foregroundStyle(item.deployBadgeColor)
                                                .lineLimit(1)
                                            Spacer(minLength: 2)
                                            Button {
                                                vm.customRepoInput = item.repo_id
                                                vm.customIncludePatternInput = item.suggested_pattern
                                                vm.customDisplayNameInput = item.name
                                                vm.customModalityInput = item.modality
                                                Task { await vm.fetchHubModelDetail(source: item.resolvedSource, repoId: item.repo_id) }
                                            } label: {
                                                HStack(spacing: 2.5) {
                                                    Image(systemName: "info.circle")
                                                        .font(.system(size: 9.5, weight: .semibold))
                                                    Text(L("详情", "Details"))
                                                        .font(.system(size: 9.5, weight: .semibold))
                                                }
                                                .padding(.horizontal, 6)
                                                .padding(.vertical, 2)
                                                .background(Capsule().fill(Color.accentColor.opacity(0.14)))
                                                .foregroundStyle(Color.accentColor)
                                            }
                                            .buttonStyle(.plain)
                                            if isSel {
                                                Image(systemName: "checkmark.circle.fill")
                                                    .font(.system(size: 11))
                                                    .foregroundStyle(Color.accentColor)
                                            }
                                        }
                                    }
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 7)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .background(
                                        RoundedRectangle(cornerRadius: 8)
                                            .fill(isSel ? Color.accentColor.opacity(0.14) : Color.primary.opacity(0.045))
                                    )
                                    .overlay(
                                        RoundedRectangle(cornerRadius: 8)
                                            .stroke(isSel ? Color.accentColor : Color.primary.opacity(0.08), lineWidth: isSel ? 1.2 : 1)
                                    )
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(6)
                    }
                    .frame(height: 185)
                    .background(
                        RoundedRectangle(cornerRadius: 9)
                            .fill(Color.primary.opacity(0.025))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 9)
                            .stroke(Color.primary.opacity(0.07), lineWidth: 1)
                    )
                }
            }

            VStack(alignment: .leading, spacing: 5) {
                HStack {
                    Text(L("1. \(vm.activeHubBrowseSource.displayName) 仓库地址 (Repo ID 或 URL)", "1. \(vm.activeHubBrowseSource.displayName) Repo ID or URL"))
                        .font(.system(size: 12, weight: .bold))
                    Spacer()
                    Button {
                        let clean = vm.customRepoInput.trimmingCharacters(in: .whitespacesAndNewlines)
                        guard !clean.isEmpty else { return }
                        Task { await vm.fetchHubModelDetail(source: vm.activeHubBrowseSource, repoId: clean) }
                    } label: {
                        HStack(spacing: 3) {
                            Image(systemName: "doc.text.magnifyingglass")
                            Text(L("查看模型详情与分片体积", "Inspect Model Details & Shards"))
                        }
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(isModelScope ? Color.purple : Color.accentColor)
                    }
                    .buttonStyle(.plain)
                    .disabled(vm.customRepoInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
                TextField(
                    L("从上方实时热榜点选，或输入任意 Owner/Repo", "Pick from live trending above or enter any Owner/Repo"),
                    text: $vm.customRepoInput
                )
                .textFieldStyle(.roundedBorder)
                .font(.system(size: 12.5, design: .monospaced))
            }

            VStack(alignment: .leading, spacing: 5) {
                Text(L("2. 文件名 / 通配符过滤 (Include Pattern，可选)", "2. Filename / Wildcard Filter (Include Pattern, Optional)"))
                    .font(.system(size: 12, weight: .bold))
                TextField(
                    L("留空默认智能选择；或填 *Q4_K_M*.gguf, *IQ2_XS*.gguf, *.safetensors", "Blank = auto-select; or *Q4_K_M*.gguf, *IQ2_XS*.gguf, *.safetensors"),
                    text: $vm.customIncludePatternInput
                )
                .textFieldStyle(.roundedBorder)
                .font(.system(size: 12, design: .monospaced))

                HStack(spacing: 6) {
                    ForEach(["*Q4_K_M*.gguf", "*Q8_0*.gguf", "*IQ2_XS*.gguf", "*.safetensors"], id: \.self) { pat in
                        Button {
                            vm.customIncludePatternInput = pat
                        } label: {
                            Text(pat)
                                .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                                .padding(.horizontal, 7)
                                .padding(.vertical, 3)
                                .background(Capsule().fill(Color.primary.opacity(0.06)))
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            HStack(spacing: 12) {
                VStack(alignment: .leading, spacing: 5) {
                    Text(L("3. 自定义显示名称 (可选)", "3. Display Name (Optional)"))
                        .font(.system(size: 12, weight: .bold))
                    TextField(
                        L("留空自动使用仓库名", "Leave blank to use repo name"),
                        text: $vm.customDisplayNameInput
                    )
                    .textFieldStyle(.roundedBorder)
                    .font(.system(size: 12))
                }
                VStack(alignment: .leading, spacing: 5) {
                    Text(L("4. 模型任务模态", "4. Task Modality"))
                        .font(.system(size: 12, weight: .bold))
                    Picker("", selection: $vm.customModalityInput) {
                        Text(L("自动识别 (推荐)", "Auto-detect")).tag("auto")
                        Text(L("对话 / 视觉 / API (LLM/VLM)", "Chat / Vision / API")).tag("llm_vlm")
                        Text(L("文生图 / 图像编辑 (Image)", "Image Generation")).tag("image")
                        Text(L("音视频生成 (Video+Audio)", "Video + Audio")).tag("video_audio")
                    }
                    .labelsHidden()
                    .frame(width: 210)
                }
            }

            VStack(alignment: .leading, spacing: 5) {
                HStack {
                    Image(systemName: "key.fill")
                        .foregroundStyle(.orange)
                        .font(.system(size: 11))
                    Text(isModelScope
                         ? L("5. ModelScope Token（私有/受限魔搭模型可选，钥匙串加密保存）", "5. ModelScope Token (Optional for Gated/Private Repos, Keychain)")
                         : L("5. HuggingFace Token（受限/需登录模型必填，钥匙串加密保存）", "5. HuggingFace Token (Required for Gated/Private Repos, Keychain)"))
                        .font(.system(size: 12, weight: .bold))
                    Spacer()
                    Button {
                        let tokURL = isModelScope ? "https://modelscope.cn/my/myaccesstoken" : "https://huggingface.co/settings/tokens"
                        if let u = URL(string: tokURL) {
                            NSWorkspace.shared.open(u)
                        }
                    } label: {
                        HStack(spacing: 3) {
                            Image(systemName: "key.horizontal")
                            Text(isModelScope ? L("获取魔搭 Token", "Get MS Token") : L("获取 HF Token", "Get HF Token"))
                        }
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(isModelScope ? Color.purple : Color.accentColor)
                    }
                    .buttonStyle(.plain)

                    Button {
                        let clean = vm.customRepoInput.trimmingCharacters(in: .whitespacesAndNewlines)
                        let urlStr: String
                        if isModelScope {
                            urlStr = clean.contains("/") ? "https://modelscope.cn/models/\(clean)" : "https://modelscope.cn/models"
                        } else {
                            urlStr = clean.contains("/") ? "https://huggingface.co/\(clean)" : "https://huggingface.co/models?sort=trending"
                        }
                        if let u = URL(string: urlStr) {
                            NSWorkspace.shared.open(u)
                        }
                    } label: {
                        HStack(spacing: 3) {
                            Image(systemName: "safari")
                            Text(L("打开模型主页", "Open Model Page"))
                        }
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(isModelScope ? Color.purple : Color.accentColor)
                    }
                    .buttonStyle(.plain)
                }
                if isModelScope {
                    SecureField(L("可选 ModelScope Access Token", "Optional ModelScope Access Token"), text: $vm.modelScopeToken)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 12, design: .monospaced))
                } else {
                    SecureField("hf_xxxxxxxxxxxxxxxxxxxxxxxx", text: $vm.hfToken)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 12, design: .monospaced))
                }
            }

            if !vm.customModelErrorMessage.isEmpty {
                HStack(spacing: 6) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .foregroundStyle(.red)
                    Text(vm.customModelErrorMessage)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(.red)
                }
                .padding(8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 7).fill(Color.red.opacity(0.1)))
            }

            Divider()

            HStack(spacing: 8) {
                Button(L("取消", "Cancel")) {
                    dismiss()
                }
                .controlSize(.large)

                Spacer()

                Button {
                    Task { await vm.registerCustomHFModel(autoDownload: false, source: vm.activeHubBrowseSource) }
                } label: {
                    HStack(spacing: 5) {
                        if vm.isRegisteringCustomModel {
                            ProgressView().controlSize(.small)
                        } else {
                            Image(systemName: "plus.circle.fill")
                        }
                        Text(L("加入模型中心", "Add to Hub"))
                    }
                }
                .controlSize(.large)
                .disabled(vm.isRegisteringCustomModel || vm.customRepoInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)

                if vm.sshConnected {
                    Button {
                        let repo = vm.customRepoInput.trimmingCharacters(in: .whitespacesAndNewlines)
                        let pat = vm.customIncludePatternInput.trimmingCharacters(in: .whitespacesAndNewlines)
                        let src = vm.activeHubBrowseSource
                        dismiss()
                        Task {
                            await vm.downloadModelToSSH(source: src, repoId: repo, includePattern: pat)
                        }
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "server.rack")
                            Text(L("直拉至 SSH", "Pull to SSH"))
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(.purple)
                    .controlSize(.large)
                    .disabled(vm.sshModelDownloading || vm.customRepoInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }

                if vm.isConnected {
                    Button {
                        Task { await vm.registerCustomHFModel(autoDownload: true, source: vm.activeHubBrowseSource) }
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "icloud.and.arrow.down.fill")
                            Text(L("拉取至 Colab/云盘", "Pull to Colab/Drive"))
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.large)
                    .disabled(vm.isRegisteringCustomModel || vm.customRepoInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
        }
    }
}

struct HFModelDetailMacOverlayView: View {
    @ObservedObject var vm: StudioViewModel
    let onFindOnModelScope: (String) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if vm.isLoadingHFModelDetail {
                let hubName = vm.activeHubDetailSource.displayName
                VStack(spacing: 12) {
                    ProgressView()
                    Text(L("正在从 \(hubName) 解析模型详情、张量参数与分片体积...", "Inspecting \(hubName) model metadata, tensor parameters & weight shards..."))
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)
                    Button(L("返回模型列表", "Back to List")) {
                        vm.showHFModelDetailOverlay = false
                    }
                    .controlSize(.small)
                }
                .frame(maxWidth: .infinity, minHeight: 360)
            } else if let d = vm.activeHFModelDetail {
                HStack(alignment: .top) {
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 6) {
                            Button {
                                vm.showHFModelDetailOverlay = false
                            } label: {
                                HStack(spacing: 3) {
                                    Image(systemName: "chevron.left")
                                        .font(.system(size: 11, weight: .bold))
                                    Text(L("返回", "Back"))
                                        .font(.system(size: 11.5, weight: .semibold))
                                }
                                .padding(.horizontal, 8)
                                .padding(.vertical, 3)
                                .background(Capsule().fill(Color.primary.opacity(0.08)))
                            }
                            .buttonStyle(.plain)

                            if d.is_gated {
                                Image(systemName: "lock.fill")
                                    .foregroundStyle(.orange)
                                    .font(.system(size: 12))
                            }
                            Text(d.name)
                                .font(.system(size: 15, weight: .bold))
                                .lineLimit(1)
                            if !d.param_label.isEmpty {
                                Text(d.param_label)
                                    .font(.system(size: 11, weight: .heavy, design: .rounded))
                                    .padding(.horizontal, 7)
                                    .padding(.vertical, 2)
                                    .background(Capsule().fill(Color.purple.opacity(0.16)))
                                    .foregroundStyle(Color.purple)
                            }
                            HStack(spacing: 4) {
                                Circle()
                                    .fill(d.deployBadgeColor)
                                    .frame(width: 6, height: 6)
                                Text(d.localizedDeployLabel)
                                    .font(.system(size: 10.5, weight: .bold))
                            }
                            .padding(.horizontal, 8)
                            .padding(.vertical, 2.5)
                            .background(Capsule().fill(d.deployBadgeColor.opacity(0.14)))
                            .foregroundStyle(d.deployBadgeColor)
                        }

                        HStack(spacing: 10) {
                            Text(d.repo_id)
                            HStack(spacing: 3) {
                                Image(systemName: "heart.fill")
                                    .font(.system(size: 9))
                                Text("\(d.likes)")
                            }
                            HStack(spacing: 3) {
                                Image(systemName: "arrow.down.to.line")
                                    .font(.system(size: 9, weight: .bold))
                                Text("\(d.downloads)")
                            }
                            Text("\(L("更新于", "Updated")) \(d.last_modified.isEmpty ? "-" : d.last_modified)")
                        }
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(.secondary)
                    }
                    Spacer()
                    let isMSDetail = (d.source?.lowercased() == "modelscope")
                    if !isMSDetail {
                        Button {
                            onFindOnModelScope(d.name)
                        } label: {
                            HStack(spacing: 4) {
                                Image(systemName: "sparkle.magnifyingglass")
                                Text(L("去魔搭搜同名源", "Find on ModelScope"))
                            }
                            .font(.system(size: 11, weight: .semibold))
                        }
                        .controlSize(.small)
                        .tint(.purple)
                    }

                    Button {
                        let baseHost = isMSDetail ? "https://modelscope.cn/models" : "https://huggingface.co"
                        if let u = URL(string: "\(baseHost)/\(d.repo_id)") {
                            NSWorkspace.shared.open(u)
                        }
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "safari")
                            Text(isMSDetail ? L("打开魔搭主页", "Open on MS") : L("打开 HF 主页", "Open on HF"))
                        }
                        .font(.system(size: 11, weight: .semibold))
                    }
                    .controlSize(.small)

                    Button {
                        vm.showHFModelDetailOverlay = false
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .font(.system(size: 17))
                            .foregroundStyle(.secondary)
                    }
                    .buttonStyle(.plain)
                }

                Divider()

                HStack(spacing: 8) {
                    detailStatBox(
                        title: L("参数量 / 总存储", "Params / Repo Size"),
                        value: "\(d.param_label.isEmpty ? L("未标注", "N/A") : d.param_label) (\(d.used_storage_gb > 0 ? String(format: "%.1f GB", d.used_storage_gb) : "-"))"
                    )
                    detailStatBox(
                        title: L("模型架构 / 上下文", "Arch / Context"),
                        value: "\(d.architecture.isEmpty ? d.pipeline_tag : d.architecture)\(d.context_length > 0 ? " · \(d.context_length / 1024)K" : "")"
                    )
                    detailStatBox(
                        title: L("开源协议 (License)", "License"),
                        value: stripEmojiCharacters(d.license),
                        leadingIcon: d.is_gated ? "lock.fill" : nil
                    )
                    detailStatBox(
                        title: L("基座模型 (Base)", "Base Model"),
                        value: d.base_model.isEmpty ? L("原生基座", "Base") : (d.base_model.split(separator: "/").last.map(String.init) ?? d.base_model)
                    )
                }

                VStack(alignment: .leading, spacing: 6) {
                    HStack(spacing: 5) {
                        Image(systemName: "shippingbox.fill")
                            .font(.system(size: 11))
                            .foregroundStyle(Color.accentColor)
                        Text(L("权重与量化分片清单 (点击「选用此文件」自动填入过滤规则 · 共 \(d.weight_files.count) 个文件)", "Weight & Quant Shards (Click 'Select' to auto-fill Include Pattern · \(d.weight_files.count) files)"))
                            .font(.system(size: 11.5, weight: .bold))
                    }
                    if d.weight_files.isEmpty {
                        Text(L("该仓库未列出直接的 .gguf / .safetensors 顶层权重文件，添加后将按完整仓库拉取。", "No top-level .gguf / .safetensors files listed; full snapshot will be downloaded."))
                            .font(.system(size: 11))
                            .foregroundStyle(.secondary)
                            .padding(.vertical, 6)
                    } else {
                        ScrollView(.vertical, showsIndicators: true) {
                            LazyVStack(spacing: 4) {
                                ForEach(d.weight_files) { wf in
                                    let isCurPat = vm.customIncludePatternInput == wf.filename
                                    HStack(spacing: 8) {
                                        Text(wf.filename)
                                            .font(.system(size: 10.5, design: .monospaced))
                                            .lineLimit(1)
                                            .truncationMode(.middle)
                                        Spacer()
                                        if wf.size_gb > 0 {
                                            Text(String(format: "%.2f GB", wf.size_gb))
                                                .font(.system(size: 10, weight: .semibold, design: .monospaced))
                                                .foregroundStyle(.secondary)
                                        }
                                        HStack(spacing: 4) {
                                            Circle()
                                                .fill(wf.fitColor)
                                                .frame(width: 6, height: 6)
                                            Text(wf.localizedFit)
                                                .font(.system(size: 9.5, weight: .semibold))
                                                .foregroundStyle(wf.fitColor)
                                        }
                                        Button {
                                            vm.customRepoInput = d.repo_id
                                            vm.customIncludePatternInput = wf.filename
                                            vm.customDisplayNameInput = d.name
                                            vm.customModalityInput = d.modality
                                            vm.showHFModelDetailOverlay = false
                                        } label: {
                                            Text(isCurPat ? L("已选用", "Selected") : L("选用此文件", "Select File"))
                                                .font(.system(size: 10, weight: .bold))
                                                .padding(.horizontal, 8)
                                                .padding(.vertical, 3)
                                                .background(Capsule().fill(Color.accentColor))
                                                .foregroundStyle(.white)
                                        }
                                        .buttonStyle(.plain)
                                    }
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 5)
                                    .background(RoundedRectangle(cornerRadius: 6).fill(Color.primary.opacity(0.04)))
                                }
                            }
                            .padding(4)
                        }
                        .frame(height: 175)
                        .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.025)))
                        .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.primary.opacity(0.07), lineWidth: 1))
                    }
                }

                if !d.readme_excerpt.isEmpty {
                    VStack(alignment: .leading, spacing: 5) {
                        HStack(spacing: 5) {
                            Image(systemName: "doc.text.fill")
                                .font(.system(size: 11))
                                .foregroundStyle(Color.accentColor)
                            Text(L("模型卡说明摘要 (Model Card Excerpt)", "Model Card Excerpt"))
                                .font(.system(size: 11.5, weight: .bold))
                        }
                        ScrollView(.vertical, showsIndicators: true) {
                            HFMarkdownExcerptView(markdown: d.readme_excerpt)
                                .padding(8)
                        }
                        .frame(height: 115)
                        .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.025)))
                        .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.primary.opacity(0.07), lineWidth: 1))
                    }
                }

                Divider()

                HStack {
                    Button {
                        vm.showHFModelDetailOverlay = false
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "chevron.left")
                            Text(L("返回配置表单", "Back to Form"))
                        }
                    }
                    .controlSize(.large)

                    Spacer()

                    Button {
                        vm.customRepoInput = d.repo_id
                        if vm.customDisplayNameInput.isEmpty {
                            vm.customDisplayNameInput = d.name
                        }
                        vm.customModalityInput = d.modality
                        vm.showHFModelDetailOverlay = false
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "checkmark.circle.fill")
                            Text(L("选用此模型并返回", "Use This Model"))
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.large)
                }
            } else {
                VStack(spacing: 12) {
                    HStack {
                        Spacer()
                        Button {
                            vm.showHFModelDetailOverlay = false
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .font(.system(size: 17))
                                .foregroundStyle(.secondary)
                        }
                        .buttonStyle(.plain)
                    }
                    Spacer()
                    Image(systemName: "exclamationmark.triangle")
                        .font(.system(size: 26))
                        .foregroundStyle(.orange)
                    Text(L("未能加载模型详情", "Failed to Load Model Details"))
                        .font(.system(size: 14, weight: .bold))
                    Text(L(
                        "请检查网络连接、确认仓库 ID (\(vm.activeHubDetailRepoId.isEmpty ? "-" : vm.activeHubDetailRepoId)) 是否正确，或在表单中填写对应的 \(vm.activeHubDetailSource.displayName) Token 后重试。",
                        "Check your network, verify Repo ID (\(vm.activeHubDetailRepoId.isEmpty ? "-" : vm.activeHubDetailRepoId)), or add a \(vm.activeHubDetailSource.displayName) Token for gated/private repos and retry."
                    ))
                    .font(.system(size: 11.5))
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 28)

                    HStack(spacing: 10) {
                        Button {
                            vm.showHFModelDetailOverlay = false
                        } label: {
                            HStack(spacing: 4) {
                                Image(systemName: "chevron.left")
                                Text(L("返回模型列表", "Back to List"))
                            }
                        }
                        .controlSize(.regular)

                        if !vm.activeHubDetailRepoId.isEmpty {
                            Button {
                                Task {
                                    await vm.fetchHubModelDetail(
                                        source: vm.activeHubDetailSource,
                                        repoId: vm.activeHubDetailRepoId
                                    )
                                }
                            } label: {
                                HStack(spacing: 4) {
                                    Image(systemName: "arrow.clockwise")
                                    Text(L("重试", "Retry"))
                                }
                            }
                            .buttonStyle(.borderedProminent)
                            .controlSize(.regular)
                        }
                    }
                    Spacer()
                }
                .frame(maxWidth: .infinity, minHeight: 360)
            }
        }
    }

    private func detailStatBox(title: String, value: String, leadingIcon: String? = nil) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title)
                .font(.system(size: 9.5))
                .foregroundStyle(.secondary)
                .lineLimit(1)
            HStack(spacing: 3) {
                if let icon = leadingIcon {
                    Image(systemName: icon)
                        .font(.system(size: 9.5))
                        .foregroundStyle(.orange)
                }
                Text(value)
                    .font(.system(size: 11, weight: .bold))
                    .lineLimit(1)
            }
        }
        .padding(.horizontal, 9)
        .padding(.vertical, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 7).fill(Color.primary.opacity(0.045)))
    }
}
