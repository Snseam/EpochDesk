import SwiftUI
import AppKit

// MARK: - 跨模式、跨后端统一模型中心（HuggingFace + 魔搭社区 → Colab/Drive & SSH 一键拉取与部署）

struct ModelHubDrawerView: View {
    @ObservedObject var vm: StudioViewModel
    let palette: StudioPalette
    let openSettings: (SettingsTab) -> Void

    @State private var showInlineAdd: Bool = false
    @State private var inlineName: String = ""
    @State private var inlineRepo: String = ""
    @State private var inlineSource: ModelHubSource = .huggingface
    @State private var inlineModality: ModelModality = .llmVLM
    @State private var inlinePattern: String = ""
    @State private var showFileList: Bool = false
    @State private var copiedHint: String = ""

    // SSH 快速拉取 & 部署展开状态
    @State private var sshPullSource: ModelHubSource = .modelscope
    @State private var sshPullRepo: String = ""
    @State private var sshPullPattern: String = ""
    @State private var expandedServeModelPath: String? = nil
    @State private var selectedServeEngine: SSHServeEngine = .vllm
    @State private var servePortInput: String = "8000"
    @State private var serveLocalPortInput: String = "18000"
    @State private var serveGGUFChoice: String = ""
    @State private var serveComfyDirInput: String = "~/ComfyUI"
    @State private var serveExtraArgsInput: String = ""
    @State private var serveAutoForward: Bool = true

    var body: some View {
        VStack(spacing: 10) {
            // 1. 顶部目标后端切换 + 双源发现弹窗入口
            Picker("", selection: $vm.modelDeployTarget) {
                ForEach(ModelDeployTarget.allCases) { target in
                    Text(target.label).tag(target)
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .controlSize(.small)
            .accessibilityIdentifier("modelHub.targetPicker")

            HStack(spacing: 6) {
                Button {
                    vm.customModelErrorMessage = ""
                    vm.activeHubBrowseSource = .huggingface
                    vm.showAddCustomModelSheet = true
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "magnifyingglass")
                            .font(.system(size: 10.5, weight: .semibold))
                        Text("HuggingFace")
                            .font(.system(size: 11, weight: .semibold))
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 5)
                    .background(RoundedRectangle(cornerRadius: 7).fill(Color.accentColor.opacity(0.12)))
                    .overlay(RoundedRectangle(cornerRadius: 7).strokeBorder(Color.accentColor.opacity(0.32), lineWidth: 0.8))
                    .foregroundStyle(Color.accentColor)
                }
                .buttonStyle(.plain)
                .help(L("浏览 HuggingFace 热榜、搜索模型、查看量化分片与显存适配", "Browse HuggingFace trending, search repos, inspect shards & VRAM fit"))

                Button {
                    vm.customModelErrorMessage = ""
                    vm.activeHubBrowseSource = .modelscope
                    vm.showAddCustomModelSheet = true
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "sparkle.magnifyingglass")
                            .font(.system(size: 10.5, weight: .semibold))
                        Text(L("魔搭社区", "ModelScope"))
                            .font(.system(size: 11, weight: .semibold))
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 5)
                    .background(RoundedRectangle(cornerRadius: 7).fill(Color.purple.opacity(0.12)))
                    .overlay(RoundedRectangle(cornerRadius: 7).strokeBorder(Color.purple.opacity(0.32), lineWidth: 0.8))
                    .foregroundStyle(Color.purple)
                }
                .buttonStyle(.plain)
                .help(L("直连魔搭社区 (ModelScope) 搜索并高速拉取国内镜像模型", "Search ModelScope directly for fast downloads"))
            }

            if vm.modelDeployTarget == .colab {
                colabModelHubCards
            } else {
                sshModelHubCards
            }
        }
    }

    // MARK: - Colab / Google Drive 目标端

    @ViewBuilder
    private var colabModelHubCards: some View {
        SidebarCard(
            title: L("模型清单与云盘部署", "Models & Colab / Drive"),
            icon: "square.stack.3d.up",
            badge: vm.loadedModelIds.isEmpty
                ? "\(vm.allAvailableModels.count)"
                : L("常驻 \(vm.loadedModelIds.count)", "\(vm.loadedModelIds.count) live")
        ) {
            VStack(alignment: .leading, spacing: 7) {
                HStack(spacing: 5) {
                    Image(systemName: vm.drivePersisted ? "externaldrive.badge.icloud" : "internaldrive")
                        .font(.system(size: 10.5))
                        .foregroundStyle(vm.drivePersisted ? .green : .secondary)
                    Text(vm.drivePersisted
                         ? L("Google Drive 持久化就绪", "Google Drive Persistence Active")
                         : L("实例本地高速盘（连接挂载云盘后自动持久化）", "Instance Disk (persists when Drive mounted)"))
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                    Spacer()
                    Button {
                        withAnimation(.easeInOut(duration: 0.15)) {
                            showInlineAdd.toggle()
                        }
                    } label: {
                        Image(systemName: showInlineAdd ? "minus.circle" : "plus.circle")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(Color.accentColor)
                    }
                    .buttonStyle(.plain)
                    .help(L("快速手动添加 HF / 魔搭模型到目录", "Quickly add HF / ModelScope repo"))
                }

                if showInlineAdd {
                    inlineAddModelForm
                }

                // 模型清单
                VStack(spacing: 4.5) {
                    ForEach(vm.allAvailableModels) { spec in
                        modelCatalogRow(spec)
                    }
                }

                if !vm.loadedModelsDetail.isEmpty {
                    coResidentVRAMSection
                }

                Divider().padding(.vertical, 2)

                // 当前选中模型的 Colab / Drive 操作区
                activeColabModelActions
            }
        }
    }

    private var inlineAddModelForm: some View {
        VStack(alignment: .leading, spacing: 6) {
            Picker("", selection: $inlineSource) {
                Text("HuggingFace").tag(ModelHubSource.huggingface)
                Text(L("魔搭 ModelScope", "ModelScope")).tag(ModelHubSource.modelscope)
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .controlSize(.mini)

            TextField(L("模型名称（如 Qwen3-8B）", "Display Name (e.g. Qwen3-8B)"), text: $inlineName)
                .textFieldStyle(.roundedBorder)
                .font(.system(size: 11))

            TextField(
                inlineSource == .modelscope
                    ? L("魔搭 Repo ID（如 Qwen/Qwen3-8B）", "ModelScope Repo (e.g. Qwen/Qwen3-8B)")
                    : L("HF Repo ID（如 unsloth/Qwen3-8B-GGUF）", "HF Repo (e.g. unsloth/Qwen3-8B-GGUF)"),
                text: $inlineRepo
            )
            .textFieldStyle(.roundedBorder)
            .font(.system(size: 11, design: .monospaced))

            HStack(spacing: 6) {
                Picker("", selection: $inlineModality) {
                    Text("LLM / VLM").tag(ModelModality.llmVLM)
                    Text(L("图像", "Image")).tag(ModelModality.image)
                    Text(L("音视频", "Video")).tag(ModelModality.videoAudio)
                    Text("ComfyUI").tag(ModelModality.comfyUI)
                }
                .labelsHidden()
                .controlSize(.small)
                TextField(L("通配符(可选)", "Pattern"), text: $inlinePattern)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(size: 10.5, design: .monospaced))
            }

            HStack {
                Button(L("取消", "Cancel")) {
                    withAnimation(.easeInOut(duration: 0.14)) { showInlineAdd = false }
                }
                .controlSize(.mini)
                Spacer()
                Button(L("添加", "Add")) {
                    if vm.addCatalogModelDirectly(
                        name: inlineName,
                        repoId: inlineRepo,
                        modality: inlineModality,
                        badge: inlinePattern,
                        approxSizeGB: 0.0,
                        source: inlineSource,
                        includePattern: inlinePattern
                    ) {
                        inlineName = ""
                        inlineRepo = ""
                        inlinePattern = ""
                        withAnimation(.easeInOut(duration: 0.14)) { showInlineAdd = false }
                    }
                }
                .controlSize(.mini)
                .buttonStyle(.borderedProminent)
                .disabled(inlineRepo.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && inlineName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(8)
        .background(RoundedRectangle(cornerRadius: 8).fill(Color.accentColor.opacity(0.06)))
        .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Color.accentColor.opacity(0.25), lineWidth: 0.9))
    }

    private func modelCatalogRow(_ spec: OpenModelSpec) -> some View {
        let isSelected = vm.selectedModelId == spec.id
        let isLoaded = vm.loadedModelIds.contains(spec.id) || (vm.loadedModelId == spec.id && vm.modelLoaded)
        let isMS = spec.resolvedSource == .modelscope

        return HStack(spacing: 6) {
            Button {
                withAnimation(.easeInOut(duration: 0.14)) {
                    vm.switchSelectedModel(spec)
                }
            } label: {
                HStack(spacing: 8) {
                    Image(systemName: spec.icon)
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(isSelected ? .white : (isMS ? Color.purple : Color.accentColor))
                        .frame(width: 24, height: 24)
                        .background(
                            RoundedRectangle(cornerRadius: 6)
                                .fill(isSelected ? (isMS ? Color.purple : Color.accentColor) : (isMS ? Color.purple : Color.accentColor).opacity(0.12))
                        )

                    VStack(alignment: .leading, spacing: 1.5) {
                        HStack(spacing: 4) {
                            Text(spec.name)
                                .font(.system(size: 11.5, weight: .semibold))
                                .foregroundStyle(.primary)
                                .lineLimit(1)
                            Text(spec.resolvedSource.shortTag)
                                .font(.system(size: 8.5, weight: .bold, design: .monospaced))
                                .foregroundStyle(isMS ? Color.purple : Color.accentColor)
                                .padding(.horizontal, 4)
                                .padding(.vertical, 0.5)
                                .background(Capsule().fill((isMS ? Color.purple : Color.accentColor).opacity(0.14)))
                            if spec.modality == .comfyUI && vm.comfyRunning {
                                Text(L("在线", "Live"))
                                    .font(.system(size: 8.5, weight: .bold))
                                    .foregroundStyle(.green)
                                    .padding(.horizontal, 4)
                                    .padding(.vertical, 0.5)
                                    .background(Capsule().fill(Color.green.opacity(0.15)))
                            } else if isLoaded {
                                Text(L("显存", "VRAM"))
                                    .font(.system(size: 8.5, weight: .bold))
                                    .foregroundStyle(.green)
                                    .padding(.horizontal, 4)
                                    .padding(.vertical, 0.5)
                                    .background(Capsule().fill(Color.green.opacity(0.15)))
                            }
                        }
                        Text(spec.repoId)
                            .font(.system(size: 9.5, design: .monospaced))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                            .truncationMode(.middle)
                    }

                    Spacer(minLength: 2)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if vm.allAvailableModels.count > 1 {
                Button {
                    Task { await vm.removeModelFromList(spec) }
                } label: {
                    Image(systemName: "trash")
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary.opacity(0.7))
                        .frame(width: 20, height: 24)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help(L("从列表移除", "Remove from list"))
            }
        }
        .padding(.horizontal, 7)
        .padding(.vertical, 5)
        .background(
            RoundedRectangle(cornerRadius: 7.5)
                .fill(isSelected ? Color.accentColor.opacity(0.10) : palette.inputFill.opacity(0.65))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 7.5)
                .strokeBorder(isSelected ? Color.accentColor.opacity(0.5) : Color.clear, lineWidth: 1)
        )
    }

    private var coResidentVRAMSection: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(L("显存共驻 (\(vm.loadedModelsDetail.count))", "In VRAM (\(vm.loadedModelsDetail.count))"))
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(.secondary)
                Spacer()
                if vm.loadedModelsDetail.count > 1 {
                    Button(L("全部卸载", "Unload All")) {
                        Task { await vm.unloadRemoteModelFromVRAM(modelId: "all") }
                    }
                    .buttonStyle(.borderless)
                    .font(.system(size: 9.5, weight: .medium))
                    .foregroundStyle(.red)
                    .disabled(vm.isUnloadingModel)
                }
            }
            ForEach(vm.loadedModelsDetail) { item in
                HStack(spacing: 5) {
                    StatusDot(color: .green)
                    Text(item.localizedName)
                        .font(.system(size: 10.5, weight: .medium))
                        .lineLimit(1)
                    Spacer()
                    if let gb = item.vram_gb, gb > 0 {
                        Text("~\(fmt(gb, 1))G")
                            .font(.system(size: 9.5, design: .monospaced))
                            .foregroundStyle(.secondary)
                    }
                    Button {
                        Task { await vm.unloadRemoteModelFromVRAM(modelId: item.id) }
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .font(.system(size: 11))
                            .foregroundStyle(.secondary)
                    }
                    .buttonStyle(.plain)
                    .disabled(vm.isUnloadingModel)
                }
                .padding(.horizontal, 6)
                .padding(.vertical, 3.5)
                .background(RoundedRectangle(cornerRadius: 6).fill(palette.inputFill))
            }
        }
    }

    @ViewBuilder
    private var activeColabModelActions: some View {
        let spec = vm.activeModelSpec
        if spec.modality == .comfyUI {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text(L("ComfyUI 状态", "ComfyUI Status"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(vm.comfyRunning ? L("在线 (:8188)", "Online (:8188)") : (vm.comfyStarting ? L("部署中...", "Starting...") : L("未启动", "Stopped")))
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(vm.comfyRunning ? .green : (vm.comfyStarting ? .orange : .secondary))
                }
                if vm.comfyStarting || vm.comfyDownloadingWeight {
                    ProgressView(value: vm.comfyProgress, total: 1.0)
                }
                HStack(spacing: 6) {
                    if vm.comfyRunning && !vm.comfyPublicURL.isEmpty {
                        Button(L("打开画布", "Open Canvas")) { vm.openComfyUIInBrowser() }
                            .buttonStyle(.borderedProminent)
                            .controlSize(.small)
                            .frame(maxWidth: .infinity)
                        Button(L("停止", "Stop")) { Task { await vm.stopRemoteComfyUI() } }
                            .controlSize(.small)
                    } else {
                        Button(vm.comfyStarting ? L("部署中...", "Deploying...") : L("启动云端 ComfyUI", "Start Cloud ComfyUI")) {
                            Task { await vm.startRemoteComfyUI(forceRestart: false, autoOpenBrowser: true) }
                        }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.small)
                        .frame(maxWidth: .infinity)
                        .disabled(!vm.isConnected || vm.comfyStarting)
                    }
                }
            }
        } else {
            let colabDrivePath = vm.expectedColabModelPath(for: spec)
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text(spec.resolvedSource.displayName)
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(spec.resolvedSource == .modelscope ? Color.purple : Color.accentColor)
                    Spacer()
                    Button {
                        if let u = spec.resolvedSource.repoWebURL(repoId: spec.repoId) {
                            NSWorkspace.shared.open(u)
                        }
                    } label: {
                        HStack(spacing: 3) {
                            Text(spec.repoId)
                                .font(.system(size: 10, design: .monospaced))
                                .lineLimit(1)
                                .truncationMode(.middle)
                            Image(systemName: "arrow.up.right.square")
                                .font(.system(size: 9))
                        }
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(.secondary)
                }

                // 科研快捷复制远端路径 / from_pretrained 代码
                HStack(spacing: 5) {
                    copyChip(L("复制云盘路径", "Copy Path"), text: colabDrivePath, id: "colab_path")
                    copyChip(L("复制 Python 加载代码", "Copy Py Snippet"), text: "from transformers import AutoModelForCausalLM, AutoTokenizer\nmodel_path = \"\(colabDrivePath)\"\ntokenizer = AutoTokenizer.from_pretrained(model_path)", id: "colab_py")
                }

                if vm.isConnected {
                    HStack {
                        Text(L("磁盘权重", "Disk Weights"))
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                        Spacer()
                        Text(vm.allDownloaded
                             ? L("已就绪 \(vm.downloadedCount)/\(vm.totalFileCount) (\(fmt(vm.totalDiskSizeGB, 1)) GB)",
                                 "Ready \(vm.downloadedCount)/\(vm.totalFileCount) (\(fmt(vm.totalDiskSizeGB, 1)) GB)")
                             : L("\(vm.downloadedCount)/\(vm.totalFileCount) 文件", "\(vm.downloadedCount)/\(vm.totalFileCount) files"))
                            .font(.caption2.weight(.medium))
                            .foregroundStyle(vm.allDownloaded ? .green : .secondary)
                            .monospacedDigit()
                    }

                    if !vm.modelFiles.isEmpty {
                        DisclosureGroup(L("查看分片 (\(vm.modelFiles.count))", "Shards (\(vm.modelFiles.count))"), isExpanded: $showFileList) {
                            ScrollView {
                                VStack(spacing: 3) {
                                    ForEach(vm.modelFiles) { f in
                                        HStack(spacing: 4) {
                                            Image(systemName: f.exists ? "checkmark.circle.fill" : "circle.dashed")
                                                .foregroundStyle(f.exists ? .green : .secondary)
                                                .font(.system(size: 9))
                                            Text(f.name)
                                                .font(.system(size: 9.5, design: .monospaced))
                                                .lineLimit(1)
                                                .truncationMode(.middle)
                                            Spacer()
                                            Text(f.exists ? "\(fmt(f.size_gb, 1))G" : L("未下", "TBD"))
                                                .font(.system(size: 9.5, design: .monospaced))
                                                .foregroundStyle(.secondary)
                                        }
                                    }
                                }
                            }
                            .frame(maxHeight: 96)
                        }
                        .font(.caption2)
                    }

                    if vm.isDownloadingWeights || vm.isLoadingModel {
                        ProgressView(value: vm.modelTaskProgress, total: 1.0)
                    }

                    HStack(spacing: 6) {
                        Button {
                            Task { await vm.startRemoteDownloadWeights() }
                        } label: {
                            HStack(spacing: 4) {
                                if vm.isDownloadingWeights { ProgressView().controlSize(.mini) }
                                else { Image(systemName: "arrow.down.circle") }
                                Text(vm.isDownloadingWeights ? L("下载中", "Pulling") : (vm.allDownloaded ? L("校验", "Verify") : L("拉取到云盘", "Download")))
                            }
                            .frame(maxWidth: .infinity)
                        }
                        .controlSize(.small)
                        .disabled(vm.isDownloadingWeights || vm.isLoadingModel || vm.isUnloadingModel)

                        Button {
                            Task { await vm.loadRemoteModelToVRAM() }
                        } label: {
                            HStack(spacing: 4) {
                                if vm.isLoadingModel { ProgressView().controlSize(.mini) }
                                else { Image(systemName: "memorychip") }
                                Text(vm.isLoadingModel ? L("装载中", "Loading") : (vm.isSelectedModelLoadedInVRAM ? L("重载", "Reload") : L("加载显存", "Load VRAM")))
                            }
                            .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.small)
                        .disabled(vm.isDownloadingWeights || vm.isLoadingModel || vm.isUnloadingModel)

                        if vm.isSelectedModelLoadedInVRAM {
                            Button {
                                Task { await vm.unloadRemoteModelFromVRAM(modelId: vm.selectedModelId) }
                            } label: {
                                Image(systemName: "eject.fill")
                            }
                            .controlSize(.small)
                            .disabled(vm.isUnloadingModel)
                            .help(L("从显存卸载", "Unload from VRAM"))
                        }
                    }
                } else {
                    // 轻量模式 / 未连 app.py：仍可通过 colab_bridge 直接拉取模型到 Colab / Drive！
                    VStack(alignment: .leading, spacing: 5) {
                        Text(L(
                            "未连接完整推理服务；可唤醒完整实例，或在已有 Colab 轻量实例上直接将权重拉取至 Google Drive：",
                            "Full server offline; wake an instance, or pull weights directly to Google Drive on an active bare Colab runtime:"
                        ))
                            .font(.system(size: 10))
                            .foregroundStyle(.secondary)
                        HStack(spacing: 6) {
                            if vm.cliLoggedIn {
                                Button(vm.isWakingColab ? L("唤醒中...", "Waking...") : L("唤醒 Colab", "Wake Colab")) {
                                    Task { await vm.wakeColabHeadless() }
                                }
                                .controlSize(.small)
                                .disabled(vm.isWakingColab)

                                Button {
                                    Task {
                                        await vm.downloadModelToColabBare(
                                            source: spec.resolvedSource,
                                            repoId: spec.repoId,
                                            includePattern: spec.includePattern
                                        )
                                    }
                                } label: {
                                    HStack(spacing: 4) {
                                        if vm.colabBareDownloading { ProgressView().controlSize(.mini) }
                                        else { Image(systemName: "icloud.and.arrow.down") }
                                        Text(vm.colabBareDownloading ? L("拉取中...", "Pulling...") : L("轻量直拉至云盘", "Direct Pull to Drive"))
                                    }
                                    .frame(maxWidth: .infinity)
                                }
                                .buttonStyle(.borderedProminent)
                                .controlSize(.small)
                                .disabled(vm.colabBareDownloading)
                            } else {
                                Button(L("先绑定 Google 账号", "Bind Google Account")) {
                                    openSettings(.account)
                                }
                                .controlSize(.small)
                            }
                        }
                    }
                }
            }
        }
    }

    // MARK: - SSH 机器目标端（一键拉取 + 多引擎部署）

    @ViewBuilder
    private var sshModelHubCards: some View {
        // 1. 快速拉取到 SSH 机器
        SidebarCard(
            title: L("拉取模型到 SSH 机器", "Pull Model to SSH Host"),
            icon: "icloud.and.arrow.down",
            badge: vm.sshConnected ? vm.selectedSSHHostAlias : L("未连接", "Offline")
        ) {
            VStack(alignment: .leading, spacing: 7) {
                if !vm.sshConnected {
                    HStack(spacing: 6) {
                        Text(vm.selectedSSHHostAlias.isEmpty
                             ? L("请先在「SSH 机器」选择并连接主机", "Select & connect an SSH host first")
                             : L("主机 \(vm.selectedSSHHostAlias) 未连接", "Host \(vm.selectedSSHHostAlias) disconnected"))
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                        Spacer()
                        if !vm.selectedSSHHostAlias.isEmpty {
                            Button(L("立即连接", "Connect")) {
                                Task { await vm.connectSSHHost() }
                            }
                            .controlSize(.mini)
                            .buttonStyle(.borderedProminent)
                        }
                    }
                }

                // 远端模型目录
                HStack(spacing: 6) {
                    Text(L("目录", "Dir"))
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .frame(width: 28, alignment: .leading)
                    TextField("~/EpochDesk_Models", text: $vm.sshModelDestDir)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 10.5, design: .monospaced))
                    Button {
                        Task { await vm.refreshSSHLocalModels() }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                            .font(.caption2)
                    }
                    .controlSize(.small)
                    .disabled(!vm.sshConnected || vm.isLoadingSSHModels)
                    .help(L("扫描远端已下载模型目录", "Scan cached models in remote directory"))
                }

                // 数据源 + 仓库输入
                Picker("", selection: $sshPullSource) {
                    Text(L("魔搭社区 (国内高速)", "ModelScope")).tag(ModelHubSource.modelscope)
                    Text("HuggingFace").tag(ModelHubSource.huggingface)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .controlSize(.mini)

                TextField(
                    sshPullSource == .modelscope
                        ? L("魔搭 Repo（如 Qwen/Qwen2.5-7B-Instruct）", "ModelScope Repo (e.g. Qwen/Qwen2.5-7B-Instruct)")
                        : L("HF Repo（如 unsloth/Qwen3-8B-GGUF）", "HF Repo (e.g. unsloth/Qwen3-8B-GGUF)"),
                    text: $sshPullRepo
                )
                .textFieldStyle(.roundedBorder)
                .font(.system(size: 10.5, design: .monospaced))

                HStack(spacing: 6) {
                    TextField(L("文件通配符（可选，如 *Q4_K_M*.gguf）", "Filter pattern (optional)"), text: $sshPullPattern)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 10, design: .monospaced))
                    Button {
                        let targetRepo = sshPullRepo.trimmingCharacters(in: .whitespacesAndNewlines)
                        guard !targetRepo.isEmpty else { return }
                        Task {
                            await vm.downloadModelToSSH(
                                source: sshPullSource,
                                repoId: targetRepo,
                                includePattern: sshPullPattern
                            )
                        }
                    } label: {
                        HStack(spacing: 4) {
                            if vm.sshModelDownloading {
                                ProgressView().controlSize(.mini)
                            } else {
                                Image(systemName: "arrow.down.circle.fill")
                            }
                            Text(L("拉取", "Pull"))
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.small)
                    .disabled(!vm.sshConnected || vm.sshModelDownloading || sshPullRepo.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }

                // 快捷填入当前选中目录模型
                HStack(spacing: 4) {
                    Button(L("填入当前模型: \(vm.activeModelSpec.name)", "Use: \(vm.activeModelSpec.name)")) {
                        sshPullRepo = vm.activeModelSpec.repoId
                        sshPullSource = vm.activeModelSpec.resolvedSource
                        sshPullPattern = vm.activeModelSpec.includePattern
                    }
                    .buttonStyle(.link)
                    .font(.caption2)
                    .lineLimit(1)
                    Spacer()
                    if !vm.lastSSHDownloadTmux.isEmpty {
                        Button(L("看下载日志", "Tail DL")) {
                            Task { await vm.tailSSHTmuxSession(name: vm.lastSSHDownloadTmux) }
                        }
                        .controlSize(.mini)
                    }
                }
            }
        }

        // 2. 远端已缓存模型 + 一键多引擎部署 (vLLM / llama.cpp / SGLang / Ollama / ComfyUI)
        SidebarCard(
            title: L("SSH 已缓存模型与一键部署", "SSH Cached Models & 1-Click Serve"),
            icon: "bolt.horizontal.circle",
            badge: vm.sshLocalModels.isEmpty ? nil : "\(vm.sshLocalModels.count)"
        ) {
            VStack(alignment: .leading, spacing: 7) {
                if vm.isLoadingSSHModels {
                    HStack(spacing: 6) {
                        ProgressView().controlSize(.small)
                        Text(L("正在扫描远端模型目录...", "Scanning remote model directory..."))
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                } else if vm.sshLocalModels.isEmpty {
                    Text(vm.sshConnected
                         ? L("该目录下暂未发现已缓存模型，可在上方输入 HF / 魔搭仓库拉取，或切换目录后点刷新。",
                             "No cached models found in this folder. Pull a repo above or refresh another folder.")
                         : L("连接 SSH 主机后自动扫描已缓存模型，支持一键部署 vLLM / llama.cpp / SGLang / Ollama / ComfyUI。",
                             "Connect an SSH host to scan cached models and deploy with vLLM, llama.cpp, SGLang, Ollama, or ComfyUI."))
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                } else {
                    ForEach(vm.sshLocalModels) { item in
                        sshCachedModelCard(item)
                    }
                }

                // 无权重目录也可直接启动 ComfyUI / Ollama
                if vm.sshConnected {
                    Divider()
                    HStack(spacing: 6) {
                        Button {
                            Task {
                                await vm.serveModelOnSSH(
                                    engine: .comfyui,
                                    modelName: "ComfyUI",
                                    modelPath: vm.sshModelDestDir,
                                    remotePort: 8188,
                                    localPort: 18188,
                                    comfyDir: serveComfyDirInput,
                                    autoForward: true
                                )
                            }
                        } label: {
                            Label(L("启动 SSH ComfyUI", "Launch SSH ComfyUI"), systemImage: "point.3.connected.trianglepath.dotted")
                                .font(.system(size: 10, weight: .semibold))
                                .frame(maxWidth: .infinity)
                        }
                        .controlSize(.small)
                        .disabled(vm.sshServeLaunching)

                        Button {
                            Task {
                                await vm.serveModelOnSSH(
                                    engine: .ollama,
                                    modelName: "Ollama",
                                    modelPath: "",
                                    remotePort: 11434,
                                    localPort: 11434,
                                    autoForward: true
                                )
                            }
                        } label: {
                            Label("Ollama", systemImage: "flame")
                                .font(.system(size: 10, weight: .semibold))
                        }
                        .controlSize(.small)
                        .disabled(vm.sshServeLaunching)
                    }
                }
            }
        }

        // 3. 运行中的 SSH 推理服务列表
        if !vm.sshServeSessions.isEmpty {
            SidebarCard(
                title: L("运行中的 SSH 推理服务", "Running SSH Serving Sessions"),
                icon: "network",
                badge: "\(vm.sshServeSessions.count)"
            ) {
                VStack(spacing: 6) {
                    ForEach(vm.sshServeSessions) { sess in
                        let hasLocalURL = !sess.local_url.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                        VStack(alignment: .leading, spacing: 4) {
                            HStack(spacing: 5) {
                                StatusDot(color: .green)
                                Text("\(sess.engine.uppercased()) · \(sess.model_name)")
                                    .font(.system(size: 11, weight: .semibold))
                                    .lineLimit(1)
                                Spacer()
                                Button(L("日志", "Logs")) {
                                    Task { await vm.tailSSHTmuxSession(name: sess.tmux_session) }
                                }
                                .controlSize(.mini)
                                Button {
                                    Task { await vm.stopSSHServeSession(sess) }
                                } label: {
                                    Image(systemName: "stop.circle.fill")
                                        .foregroundStyle(.red)
                                }
                                .buttonStyle(.plain)
                            }
                            HStack(spacing: 5) {
                                Text(hasLocalURL
                                     ? sess.local_url
                                     : L("远端 :\(sess.remote_port)（未建立本地转发）", "Remote :\(sess.remote_port) (unforwarded)"))
                                    .font(.system(size: 10, design: .monospaced))
                                    .foregroundStyle(.secondary)
                                    .lineLimit(1)
                                Spacer()
                                if hasLocalURL {
                                    copyChip(L("复制 URL", "Copy URL"), text: sess.local_url, id: "srv_\(sess.id)")
                                    if sess.engine == SSHServeEngine.comfyui.rawValue {
                                        Button(L("打开画布", "Open")) {
                                            vm.openResearchTab(title: "ComfyUI (\(sess.host))", url: sess.local_url)
                                        }
                                        .controlSize(.mini)
                                    }
                                }
                            }
                        }
                        .padding(7)
                        .background(RoundedRectangle(cornerRadius: 7).fill(Color.primary.opacity(0.04)))
                    }
                }
            }
        }
    }

    private func sshCachedModelCard(_ item: SSHLocalModelItem) -> some View {
        let isExpanded = expandedServeModelPath == item.path
        let hasGGUF = !(item.gguf_files ?? []).isEmpty

        return VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 6) {
                VStack(alignment: .leading, spacing: 1.5) {
                    HStack(spacing: 4) {
                        Text(item.name)
                            .font(.system(size: 11, weight: .semibold))
                            .lineLimit(1)
                        if hasGGUF {
                            Text("GGUF")
                                .font(.system(size: 8.5, weight: .bold))
                                .padding(.horizontal, 4)
                                .padding(.vertical, 0.5)
                                .background(Capsule().fill(Color.orange.opacity(0.16)))
                                .foregroundStyle(.orange)
                        }
                        if item.has_safetensors == true {
                            Text("Safetensors")
                                .font(.system(size: 8.5, weight: .bold))
                                .padding(.horizontal, 4)
                                .padding(.vertical, 0.5)
                                .background(Capsule().fill(Color.blue.opacity(0.14)))
                                .foregroundStyle(.blue)
                        }
                    }
                    Text("\(fmt(item.size_gb, 1)) GB · \(item.file_count) files · \(item.path)")
                        .font(.system(size: 9.5, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                Spacer(minLength: 2)
            }

            HStack(spacing: 5) {
                copyChip(L("路径", "Path"), text: item.path, id: "path_\(item.path)")
                copyChip("Python", text: "model_path = \"\(item.path)\"", id: "py_\(item.path)")
                Spacer()
                Button {
                    withAnimation(.easeInOut(duration: 0.15)) {
                        if isExpanded {
                            expandedServeModelPath = nil
                        } else {
                            expandedServeModelPath = item.path
                            selectedServeEngine = hasGGUF ? .llamacpp : .vllm
                            servePortInput = "\(selectedServeEngine.defaultPort)"
                            serveLocalPortInput = "\(selectedServeEngine.defaultPort + 10000)"
                            serveGGUFChoice = item.gguf_files?.first ?? ""
                        }
                    }
                } label: {
                    HStack(spacing: 3) {
                        Image(systemName: isExpanded ? "chevron.up" : "play.fill")
                            .font(.system(size: 8.5))
                        Text(isExpanded ? L("收起", "Close") : L("部署", "Serve"))
                            .font(.system(size: 10, weight: .semibold))
                    }
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.mini)
            }

            if isExpanded {
                VStack(alignment: .leading, spacing: 6) {
                    Picker(L("引擎", "Engine"), selection: $selectedServeEngine) {
                        ForEach(SSHServeEngine.allCases) { eng in
                            Text(eng.title).tag(eng)
                        }
                    }
                    .controlSize(.small)
                    .compatOnChange(of: selectedServeEngine) { eng in
                        servePortInput = "\(eng.defaultPort)"
                        serveLocalPortInput = "\(eng.defaultPort >= 10000 ? eng.defaultPort : eng.defaultPort + 10000)"
                    }

                    Text(selectedServeEngine.subtitle)
                        .font(.system(size: 9.5))
                        .foregroundStyle(.secondary)

                    if (selectedServeEngine == .llamacpp || selectedServeEngine == .ollama), let ggufs = item.gguf_files, !ggufs.isEmpty {
                        Picker("GGUF", selection: $serveGGUFChoice) {
                            ForEach(ggufs, id: \.self) { g in
                                Text(g).tag(g)
                            }
                        }
                        .controlSize(.small)
                    }

                    if selectedServeEngine == .comfyui {
                        TextField(L("ComfyUI 远端目录 (如 ~/ComfyUI)", "Remote ComfyUI Dir"), text: $serveComfyDirInput)
                            .textFieldStyle(.roundedBorder)
                            .font(.system(size: 10, design: .monospaced))
                    }

                    HStack(spacing: 5) {
                        Text(L("远端端口", "Remote"))
                            .font(.system(size: 9.5))
                            .foregroundStyle(.secondary)
                        TextField("8000", text: $servePortInput)
                            .textFieldStyle(.roundedBorder)
                            .font(.system(size: 10, design: .monospaced))
                            .frame(width: 58)
                        Text(L("本地映射", "Local"))
                            .font(.system(size: 9.5))
                            .foregroundStyle(.secondary)
                        TextField("18000", text: $serveLocalPortInput)
                            .textFieldStyle(.roundedBorder)
                            .font(.system(size: 10, design: .monospaced))
                            .frame(width: 58)
                    }

                    TextField(L("附加启动参数（可选，如 --max-model-len 32768）", "Extra args (optional)"), text: $serveExtraArgsInput)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 10, design: .monospaced))

                    HStack {
                        Toggle(L("自动 -L 转发", "Auto -L Forward"), isOn: $serveAutoForward)
                            .toggleStyle(.checkbox)
                            .font(.system(size: 10))
                        Spacer()
                        Button {
                            let parsedRemote = Int(servePortInput.trimmingCharacters(in: .whitespacesAndNewlines))
                            let parsedLocal = Int(serveLocalPortInput.trimmingCharacters(in: .whitespacesAndNewlines))
                            guard let rPort = parsedRemote, (1...65535).contains(rPort) else {
                                let msg = L("远端端口无效，请输入 1–65535 之间的整数", "Invalid remote port: enter an integer between 1 and 65535")
                                vm.statusMessage = msg
                                vm.appendLocalLog(source: .modelHub, level: .error, message: msg)
                                return
                            }
                            let lPort: Int
                            if serveAutoForward {
                                guard let validLocal = parsedLocal, (1...65535).contains(validLocal) else {
                                    let msg = L("本地映射端口无效，请输入 1–65535 之间的整数", "Invalid local port: enter an integer between 1 and 65535")
                                    vm.statusMessage = msg
                                    vm.appendLocalLog(source: .modelHub, level: .error, message: msg)
                                    return
                                }
                                lPort = validLocal
                            } else {
                                lPort = parsedLocal.flatMap { (1...65535).contains($0) ? $0 : nil } ?? rPort
                            }
                            Task {
                                let ok = await vm.serveModelOnSSH(
                                    engine: selectedServeEngine,
                                    modelName: item.name,
                                    modelPath: item.path,
                                    remotePort: rPort,
                                    localPort: lPort,
                                    ggufFile: serveGGUFChoice,
                                    comfyDir: serveComfyDirInput,
                                    extraArgs: serveExtraArgsInput,
                                    autoForward: serveAutoForward
                                )
                                if ok {
                                    expandedServeModelPath = nil
                                }
                            }
                        } label: {
                            HStack(spacing: 4) {
                                if vm.sshServeLaunching { ProgressView().controlSize(.mini) }
                                Text(L("启动 \(selectedServeEngine.title)", "Start \(selectedServeEngine.title)"))
                            }
                        }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.small)
                        .disabled(vm.sshServeLaunching)
                    }
                }
                .padding(7)
                .background(RoundedRectangle(cornerRadius: 7).fill(Color.accentColor.opacity(0.06)))
                .overlay(RoundedRectangle(cornerRadius: 7).strokeBorder(Color.accentColor.opacity(0.25), lineWidth: 0.8))
            }
        }
        .padding(7)
        .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.035)))
        .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(palette.cardBorder, lineWidth: 0.8))
    }

    private func copyChip(_ label: String, text: String, id: String) -> some View {
        let isCopied = copiedHint == id
        return Button {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
            copiedHint = id
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.3) {
                if copiedHint == id { copiedHint = "" }
            }
        } label: {
            Text(isCopied ? L("已复制", "Copied") : label)
                .font(.system(size: 9.5, weight: .semibold))
                .foregroundStyle(isCopied ? .green : Color.accentColor)
                .padding(.horizontal, 6)
                .padding(.vertical, 2.5)
                .background(Capsule().fill((isCopied ? Color.green : Color.accentColor).opacity(0.12)))
        }
        .buttonStyle(.plain)
    }
}
