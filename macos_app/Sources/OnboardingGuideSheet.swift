import SwiftUI
import AppKit

// MARK: - 新手引导：接入算力 → 跑第一个实验 → 在驾驶舱看结果 → 交给 Agent

extension Notification.Name {
    static let openEpochDeskGuide = Notification.Name("EpochDesk.OpenOnboardingGuide")
}

private struct GuideStep: Identifiable {
    let id: Int
    let titleZh: String
    let titleEn: String
    let subtitleZh: String
    let subtitleEn: String
    let icon: String

    var title: String { L(titleZh, titleEn) }
    var subtitle: String { L(subtitleZh, subtitleEn) }
}

private let GUIDE_STEPS: [GuideStep] = [
    GuideStep(
        id: 0,
        titleZh: "接入算力", titleEn: "Connect Compute",
        subtitleZh: "Google Colab 或自己的 SSH 机器", subtitleEn: "Google Colab or your own SSH host",
        icon: "bolt.horizontal.circle.fill"
    ),
    GuideStep(
        id: 1,
        titleZh: "跑第一个实验", titleEn: "Run a First Experiment",
        subtitleZh: "论文复现示例 · 接入自己的脚本", subtitleEn: "Paper examples · your own scripts",
        icon: "play.rectangle.on.rectangle.fill"
    ),
    GuideStep(
        id: 2,
        titleZh: "在驾驶舱看结果", titleEn: "Review in the Cockpit",
        subtitleZh: "实况 · 实验 · 假设 · 文献", subtitleEn: "Live · Runs · Ideas · Papers",
        icon: "chart.xyaxis.line"
    ),
    GuideStep(
        id: 3,
        titleZh: "交给 Agent", titleEn: "Hand Off to Agents",
        subtitleZh: "内嵌终端 · MCP · 模型中心", subtitleEn: "Terminal · MCP · Model Hub",
        icon: "terminal.fill"
    )
]

private let COLAB_TUNNEL_COMMAND = "bash examples/colab.sh tunnel"

private let COLAB_RUN_COMMANDS = """
bash examples/colab.sh push
bash examples/colab.sh run ppo
bash examples/colab.sh logs ppo
"""

private let SDK_SNIPPET = """
import research_sdk as rs

run = rs.init(project="my-project", name="baseline", domain="cv", config={"lr": 0.1})
run.log({"train/loss": loss}, step=step)
run.finish(summary="top1 err 0.12")
"""

struct OnboardingGuideSheet: View {
    @ObservedObject var vm: StudioViewModel
    let openSettings: (SettingsTab) -> Void
    let onSelectAction: (@escaping () -> Void) -> Void
    @ObservedObject private var i18n = LanguageManager.shared
    @Environment(\.dismiss) private var dismiss
    @Environment(\.colorScheme) private var colorScheme
    @State private var currentStep: Int = 0

    var body: some View {
        let palette = StudioPalette(colorScheme: colorScheme)
        HStack(spacing: 0) {
            sidebar(palette: palette)

            Rectangle()
                .fill(palette.splitDivider)
                .frame(width: 1)

            VStack(alignment: .leading, spacing: 0) {
                header
                Divider()
                ScrollView {
                    VStack(alignment: .leading, spacing: 12) {
                        stepContent(palette: palette)
                    }
                    .padding(22)
                }
                .id(currentStep)
                Divider()
                footer(palette: palette)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(palette.workspaceCanvas)
        }
        .id(i18n.lang)
        .frame(width: 840, height: 560)
        .onAppear {
            currentStep = max(0, min(GUIDE_STEPS.count - 1, vm.guideInitialStep))
            UserDefaults.standard.set(true, forKey: "hasSeenOnboardingGuide_v1")
        }
    }

    // MARK: - 动作

    private func closeGuide() {
        UserDefaults.standard.set(true, forKey: "hasSeenOnboardingGuide_v1")
        dismiss()
    }

    private func closeAndRun(_ action: @escaping () -> Void) {
        onSelectAction(action)
        closeGuide()
    }

    private func openSettingsTab(_ tab: SettingsTab) {
        closeAndRun {
            openSettings(tab)
        }
    }

    private func showCockpit() {
        closeAndRun {
            vm.centerWorkspaceMode = .research
            vm.activeResearchTabId = ResearchBrowserTab.cockpitTabId
        }
    }

    private func goToStep(_ step: Int) {
        withAnimation(.easeInOut(duration: 0.16)) {
            currentStep = step
        }
    }

    // MARK: - 左侧步骤栏

    private func sidebar(palette: StudioPalette) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 9) {
                ZStack {
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(
                            LinearGradient(
                                colors: [
                                    Color(red: 0.10, green: 0.28, blue: 0.68),
                                    Color(red: 0.16, green: 0.48, blue: 0.92)
                                ],
                                startPoint: .topLeading,
                                endPoint: .bottomTrailing
                            )
                        )
                    Image(systemName: "sparkles")
                        .font(.system(size: 14, weight: .bold))
                        .foregroundStyle(.white)
                }
                .frame(width: 30, height: 30)

                VStack(alignment: .leading, spacing: 1.5) {
                    Text(L("EpochDesk 指南", "EpochDesk Guide"))
                        .font(.system(size: 14, weight: .bold, design: .rounded))
                    Text(L("约 30 分钟跑通第一个实验", "First experiment in about 30 min"))
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                }
            }
            .padding(.bottom, 4)

            VStack(spacing: 7) {
                ForEach(GUIDE_STEPS) { step in
                    stepButton(step)
                }
            }

            Spacer()

            statusCard(palette: palette)
        }
        .padding(18)
        .frame(width: 232)
        .frame(maxHeight: .infinity)
        .background(palette.sidebarBackground)
    }

    private func stepButton(_ step: GuideStep) -> some View {
        let selected = currentStep == step.id
        return Button {
            goToStep(step.id)
        } label: {
            HStack(alignment: .center, spacing: 10) {
                Image(systemName: step.icon)
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundStyle(selected ? Color.accentColor : Color.secondary)
                    .frame(width: 22)

                VStack(alignment: .leading, spacing: 2) {
                    Text("\(step.id + 1) · \(step.title)")
                        .font(.system(size: 12.5, weight: selected ? .bold : .semibold))
                        .foregroundStyle(selected ? Color.primary : Color.primary.opacity(0.82))
                    Text(step.subtitle)
                        .font(.system(size: 10.5))
                        .foregroundStyle(.secondary)
                        .lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 9)
            .background(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(selected ? Color.accentColor.opacity(colorScheme == .dark ? 0.20 : 0.12) : Color.clear)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .strokeBorder(selected ? Color.accentColor.opacity(0.45) : Color.clear, lineWidth: 1)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier("guide.step.\(step.id)")
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    private func statusCard(palette: StudioPalette) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(L("当前状态", "Current Status"))
                .font(.system(size: 10.5, weight: .semibold))
                .foregroundStyle(.secondary)

            statusRow(
                color: vm.researchServerRunning ? .green : .secondary.opacity(0.5),
                text: vm.researchServerRunning
                    ? L("科研驾驶舱：运行中 :\(vm.researchServerPort)", "Cockpit: running on :\(vm.researchServerPort)")
                    : L("科研驾驶舱：未启动", "Cockpit: not running")
            )
            statusRow(color: colabStatusColor, text: colabStatusText)
            statusRow(color: sshStatusColor, text: sshStatusText)
        }
        .padding(11)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .fill(palette.sidebarCardFill)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .strokeBorder(palette.cardBorder, lineWidth: 0.8)
        )
    }

    private var colabStatusColor: Color {
        guard vm.cliLoggedIn else { return .secondary.opacity(0.5) }
        if vm.isConnected { return .green }
        if vm.isWakingColab { return .orange }
        if vm.activeVMCount > 0 { return .green }
        return .secondary.opacity(0.5)
    }

    private var colabStatusText: String {
        if !vm.cliLoggedIn {
            return L("Colab：未绑定账号", "Colab: account not bound")
        }
        if vm.isConnected {
            return L("Colab：\(vm.displayGpuName)", "Colab: \(vm.displayGpuName)")
        }
        if vm.isWakingColab {
            return L("Colab：正在唤醒 \(vm.wakeGPUChoice)…", "Colab: waking \(vm.wakeGPUChoice)…")
        }
        if vm.activeVMCount > 0 {
            let enLabel = vm.activeVMCount == 1 ? "1 active VM" : "\(vm.activeVMCount) active VMs"
            return L("Colab：\(vm.activeVMCount) 台实例运行中", "Colab: \(enLabel)")
        }
        return L("Colab：已绑定，未唤醒", "Colab: bound, no GPU yet")
    }

    private var sshStatusColor: Color {
        (vm.sshConnected && !vm.selectedSSHHostAlias.isEmpty) ? .green : .secondary.opacity(0.5)
    }

    private var sshStatusText: String {
        let alias = vm.selectedSSHHostAlias
        if alias.isEmpty {
            return L("SSH：未选择主机", "SSH: no host selected")
        }
        if !vm.sshConnected {
            return L("SSH：\(alias)（未连接）", "SSH: \(alias) (disconnected)")
        }
        if vm.sshGPUs.count > 0 {
            let gpuLabel = vm.sshGPUs.count == 1 ? "1 GPU" : "\(vm.sshGPUs.count) GPUs"
            return L("SSH：\(alias)（\(vm.sshGPUs.count) 卡）", "SSH: \(alias) (\(gpuLabel))")
        }
        return L("SSH：\(alias)（已连接）", "SSH: \(alias) (connected)")
    }

    private func statusRow(color: Color, text: String) -> some View {
        HStack(spacing: 6) {
            StatusDot(color: color)
            Text(text)
                .font(.system(size: 11, weight: .medium))
                .lineLimit(1)
        }
        .help(text)
    }

    // MARK: - 顶部标题与底部操作栏

    private var header: some View {
        let meta = GUIDE_STEPS[currentStep]
        return HStack(alignment: .top) {
            VStack(alignment: .leading, spacing: 5) {
                Text("STEP 0\(currentStep + 1) / 0\(GUIDE_STEPS.count)")
                    .font(.system(size: 10.5, weight: .bold, design: .monospaced))
                    .foregroundStyle(Color.accentColor)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 2.5)
                    .background(Capsule().fill(Color.accentColor.opacity(0.12)))
                Text(meta.title)
                    .font(.system(size: 20, weight: .bold))
                Text(meta.subtitle)
                    .font(.system(size: 12.5))
                    .foregroundStyle(.secondary)
            }
            Spacer()
            HStack(spacing: 10) {
                Button {
                    vm.toggleLanguage()
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "globe")
                            .font(.system(size: 11, weight: .semibold))
                        Text(i18n.isEN ? "中文" : "EN")
                            .font(.system(size: 11.5, weight: .semibold))
                    }
                    .foregroundStyle(Color.accentColor)
                    .padding(.horizontal, 9)
                    .padding(.vertical, 4)
                    .background(Capsule().fill(Color.accentColor.opacity(0.12)))
                    .overlay(Capsule().strokeBorder(Color.accentColor.opacity(0.32), lineWidth: 0.8))
                }
                .buttonStyle(.plain)
                .fixedSize()
                .help(i18n.isEN ? "切换界面为简体中文" : "Switch UI to English")
                .accessibilityIdentifier("guide.languageToggle")

                Button {
                    closeGuide()
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .font(.system(size: 18))
                        .foregroundStyle(.secondary.opacity(0.75))
                }
                .buttonStyle(.plain)
                .keyboardShortcut(.cancelAction)
                .help(L("关闭引导页", "Close Guide"))
                .accessibilityLabel(L("关闭引导页", "Close Guide"))
                .accessibilityIdentifier("guide.closeButton")
            }
        }
        .padding(.horizontal, 24)
        .padding(.top, 20)
        .padding(.bottom, 14)
    }

    private func footer(palette: StudioPalette) -> some View {
        HStack(spacing: 10) {
            Image(systemName: "info.circle")
                .font(.system(size: 11.5))
                .foregroundStyle(.secondary)
            Text(L(
                "随时按 ⌘⇧/ 或点左侧竖栏的「使用指南」再次打开",
                "Reopen with ⌘⇧/ or the left-rail Guide icon"
            ))
                .font(.system(size: 11.5))
                .foregroundStyle(.secondary)
                .lineLimit(1)

            Spacer()

            if currentStep > 0 {
                Button(L("上一步", "Previous")) {
                    goToStep(currentStep - 1)
                }
                .accessibilityIdentifier("guide.previousButton")
            }

            if currentStep < GUIDE_STEPS.count - 1 {
                Button(L("下一步", "Next")) {
                    goToStep(currentStep + 1)
                }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.defaultAction)
                .accessibilityIdentifier("guide.nextButton")
            } else {
                Button(L("开始使用", "Get Started")) {
                    closeGuide()
                }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.defaultAction)
                .accessibilityIdentifier("guide.getStartedButton")
            }
        }
        .controlSize(.regular)
        .padding(.horizontal, 22)
        .padding(.vertical, 13)
        .background(palette.workspaceCardFill)
    }

    // MARK: - 四个步骤的内容

    @ViewBuilder
    private func stepContent(palette: StudioPalette) -> some View {
        switch currentStep {
        case 0:
            connectStep(palette: palette)
        case 1:
            firstRunStep(palette: palette)
        case 2:
            cockpitStep(palette: palette)
        default:
            agentStep(palette: palette)
        }
    }

    @ViewBuilder
    private func connectStep(palette: StudioPalette) -> some View {
        GuideCard(
            number: "1",
            title: L("Colab：绑定 Google 账号，再唤醒一台 GPU", "Colab: Bind Google, Then Wake a GPU"),
            detail: L(
                "点左侧竖栏的「Colab」，再点「绑定」，在浏览器里授权后把授权码贴回 App。第一次绑定会在 ~/Library/Application Support/EpochDesk/venv 安装连接组件，需要一两分钟。然后选好 GPU 型号，点「唤醒实例并部署」。第一次建议选 T4，每小时约 2.2 CU。",
                "Click Colab on the left rail, then Bind. Authorize in the browser and paste the code back into the app. The first bind installs the connector into ~/Library/Application Support/EpochDesk/venv, which takes a minute or two. Then pick a GPU and click Wake & Deploy. T4, at about 2.2 CU per hour, is a good first choice."
            ),
            palette: palette
        ) {
            colabActions
        }

        GuideCard(
            number: "2",
            title: L("SSH 机器：直接读取 ~/.ssh/config", "SSH Host: Reads Your ~/.ssh/config"),
            detail: L(
                "点左侧竖栏的「SSH 机器」，选一台主机后点「连接主机」，就能看到每张 GPU 的显存、利用率和占用者，点空闲的卡会自动设置 CUDA_VISIBLE_DEVICES。打开「自动开启科研回传隧道 (-R :8790)」后，服务器上的训练脚本就能把指标发回本机驾驶舱。远端不用安装任何东西。",
                "Click SSH Host on the left rail, pick a host and click Connect Host to see each GPU's memory, utilization and owner; clicking an idle GPU sets CUDA_VISIBLE_DEVICES for you. Turn on Research Telemetry Reverse Tunnel (-R :8790) so training scripts on the server can report back to the local cockpit. Nothing needs to be installed on the server."
            ),
            palette: palette
        ) {
            Button {
                closeAndRun { vm.selectRailTab(.ssh) }
            } label: {
                Label(L("打开 SSH 机器", "Open SSH Host"), systemImage: "server.rack")
            }
            .accessibilityIdentifier("guide.action.openSSHButton")
        }

        GuideCard(
            number: "3",
            title: L("费用保护：用完就释放", "Cost Guard: Release When Done"),
            detail: L(
                "Colab 按 GPU 在线时长扣 CU。用 App 唤醒的机器默认闲置 30 分钟自动释放；在「设置 → Colab」里还能设单次 CU 上限和余额底线，超出就自动释放。实验跑完，记得点「释放全部实例」。",
                "Colab charges CU for as long as a GPU is online. Machines woken from the app are released after 30 idle minutes by default, and Settings → Colab adds a per-session CU cap and a balance floor. When your runs finish, click Release All Instances."
            ),
            palette: palette
        ) {
            Button {
                openSettingsTab(.colab)
            } label: {
                Label(L("打开费用保护设置", "Open Cost Guard Settings"), systemImage: "shield.lefthalf.filled")
            }
            .accessibilityIdentifier("guide.action.costGuardSettingsButton")
        }
    }

    @ViewBuilder
    private var colabActions: some View {
        if !vm.cliLoggedIn {
            Button {
                closeAndRun {
                    vm.selectRailTab(.colab)
                    Task { await vm.startGoogleOAuthLogin() }
                }
            } label: {
                Label(L("绑定 Google 账号", "Bind Google Account"), systemImage: "person.crop.circle.badge.checkmark")
            }
            .buttonStyle(.borderedProminent)
            .accessibilityIdentifier("guide.action.bindGoogleButton")
        } else if vm.isConnected {
            Label(L("已连接 \(vm.displayGpuName)", "Connected to \(vm.displayGpuName)"), systemImage: "checkmark.circle.fill")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.green)
        } else {
            Button {
                closeAndRun { vm.selectRailTab(.colab) }
            } label: {
                Label(L("打开 Colab 面板选 GPU", "Open the Colab Panel"), systemImage: "cloud")
            }
            .buttonStyle(.borderedProminent)
            .accessibilityIdentifier("guide.action.openColabButton")
        }
    }

    @ViewBuilder
    private func firstRunStep(palette: StudioPalette) -> some View {
        GuideCard(
            number: "1",
            title: L("先跑一个论文复现示例", "Start With a Paper Reproduction Example"),
            detail: L(
                "App 自带四个在 Colab T4 上实测跑通的案例：PPO、FlashAttention、ResNet 和 LoRA。第一次建议跑 ppo 或 attention，几分钟就能走完整个流程。点下面的按钮，App 会把 examples/、research_sdk.py 和上手指南复制到 ~/Library/Application Support/EpochDesk/quickstart/ 并在访达里选中它们；从源码运行时会定位到仓库根目录。接下来的命令都在这个包含 examples/ 的上级目录里执行。",
                "The app ships four cases verified on a Colab T4: PPO, FlashAttention, ResNet and LoRA. Start with ppo or attention, which finish in a few minutes. The button below copies examples/, research_sdk.py and the getting-started guide to ~/Library/Application Support/EpochDesk/quickstart/ and reveals them in Finder (or in the repo root from a source checkout). Run the next commands from that parent folder of examples/."
            ),
            palette: palette
        ) {
            Button {
                QuickstartExamples.reveal()
            } label: {
                Label(L("打开科研示例", "Open Research Examples"), systemImage: "folder")
            }
            .accessibilityIdentifier("guide.action.openExamplesButton")
        }

        GuideCard(
            number: "2",
            title: L("在 Colab 上开跑", "Run It on Colab"),
            detail: L(
                "在包含 examples/ 的目录（quickstart/ 或仓库根目录，不要进入 examples/ 子目录）打开终端。先在窗口 1 启动回传隧道并保持运行，看到 FORWARD_READY 后，再在窗口 2 上传并启动实验；实验在 Colab 后台运行，关掉窗口 2 也不会中断。用 SSH 机器的话，把 examples/ 和 research_sdk.py 拷到服务器上，执行 bash examples/run_case.sh ppo。",
                "Open a terminal in the parent directory of examples/ (quickstart/ or the repo root, not inside examples/). Start the reverse tunnel in Window 1 and keep it running; once FORWARD_READY appears, push and start the run in Window 2; the run continues on Colab even if you close Window 2. On an SSH host, copy examples/ and research_sdk.py to the server and run bash examples/run_case.sh ppo."
            ),
            palette: palette
        ) {
            VStack(alignment: .leading, spacing: 10) {
                GuideCodeBlock(
                    label: L("窗口 1 · 保持运行（看到 FORWARD_READY 后继续）", "Window 1 · Keep running (wait for FORWARD_READY)"),
                    code: COLAB_TUNNEL_COMMAND
                )
                GuideCodeBlock(
                    label: L("窗口 2 · 推送并运行", "Window 2 · Push & run"),
                    code: COLAB_RUN_COMMANDS
                )
            }
        }

        GuideCard(
            number: "3",
            title: L("接入你自己的训练脚本", "Hook Up Your Own Training Script"),
            detail: L(
                "在脚本里加几行，指标就会发到驾驶舱。project 是驾驶舱里的工作区名，domain 可选 general、llm、cv、rl、sys。不想改代码的话，用 python research_sdk.py wrap --project my-project -- python train.py 包一层。",
                "Add a few lines and metrics flow into the cockpit. project is the cockpit workspace name; domain is one of general, llm, cv, rl or sys. To leave your code untouched, wrap it: python research_sdk.py wrap --project my-project -- python train.py."
            ),
            palette: palette
        ) {
            GuideCodeBlock(code: SDK_SNIPPET)
        }
    }

    @ViewBuilder
    private func cockpitStep(palette: StudioPalette) -> some View {
        GuideCard(
            number: "1",
            title: L("实况与实验", "Live and Runs"),
            detail: L(
                "每个案例写进对应的工作区（例如 ppo 对应 ppo-clip、attention 对应 attention-io），在驾驶舱左上角切换。顶部的「实况」里训练曲线实时刷新，OOM 等崩溃会标成 crash 并告警；「实验」列出每个 run 的配置、指标、耗时和花费，勾选两个以上可以对比配置与代码。",
                "Each case writes to its own workspace (for example ppo → ppo-clip, attention → attention-io); switch workspaces at the cockpit's top left. The Live tab refreshes curves in real time and flags crashes such as OOM; the Runs tab lists every run's config, metrics, duration and cost, and comparing two or more runs shows their config and code differences."
            ),
            palette: palette
        ) {
            Button {
                showCockpit()
            } label: {
                Label(L("打开科研驾驶舱", "Open Research Cockpit"), systemImage: "chart.xyaxis.line")
            }
            .buttonStyle(.borderedProminent)
            .accessibilityIdentifier("guide.action.openCockpitButton")
        }

        GuideCard(
            number: "2",
            title: L("假设：先写下要验证什么", "Ideas: Write Down What You Are Testing"),
            detail: L(
                "在顶部的「假设」里建一条（例如 IDEA-001），写清楚什么结果算推翻。用 IDEA=IDEA-001 bash examples/colab.sh run resnet 启动的 run 会自动关联到这条假设。工作区里有某个领域的 run 后，顶部会多出对应的 LLM、CV、RL 或系统视图，按领域整理结果，例如 LoRA 案例可以在 LLM 视图里逐题对比输出。",
                "Create an entry under Ideas (for example IDEA-001) and state what result would refute it. Runs started with IDEA=IDEA-001 bash examples/colab.sh run resnet are linked to it. Once a workspace has runs from a field, the matching LLM, CV, RL or Sys view appears in the top bar and organizes results by field; the LoRA case, for example, compares answers question by question in the LLM view."
            ),
            palette: palette
        )

        GuideCard(
            number: "3",
            title: L("文献：论文和笔记并排", "Papers: PDF Beside Your Notes"),
            detail: L(
                "顶部的「文献」里，PDF 和同名 Markdown 笔记并排打开，可以划词高亮，引用自动带页码；输入 arXiv 编号能一键下载论文和笔记骨架。实验、假设和笔记都以普通文件存在本机，你和 Agent 都能直接读写。",
                "Under Papers, a PDF opens beside its same-name Markdown note, with highlights and page-linked quotes; enter an arXiv ID to download the paper with a note skeleton. Runs, ideas and notes are plain local files that both you and your agents can read and write."
            ),
            palette: palette
        )
    }

    @ViewBuilder
    private func agentStep(palette: StudioPalette) -> some View {
        GuideCard(
            number: "1",
            title: L("内嵌终端", "Built-in Terminal"),
            detail: L(
                "右侧面板可以切到内嵌的 Ghostty 终端，一键打开 Claude Code、Codex、本机 Shell 或当前 SSH 主机，也能把终端弹到中栏大屏。",
                "The right panel switches to a built-in Ghostty terminal that opens Claude Code, Codex, a local shell or the current SSH host in one click, and can pop out into the center workspace."
            ),
            palette: palette
        ) {
            HStack(spacing: 10) {
                Button {
                    closeAndRun { Task { await vm.openTerminal(.claude) } }
                } label: {
                    Label(L("打开 Claude Code", "Open Claude Code"), systemImage: "terminal")
                }
                .accessibilityIdentifier("guide.action.openClaudeButton")
                Button {
                    closeAndRun { Task { await vm.openTerminal(.codex) } }
                } label: {
                    Label(L("打开 Codex", "Open Codex"), systemImage: "terminal")
                }
                .accessibilityIdentifier("guide.action.openCodexButton")
            }
        }

        GuideCard(
            number: "2",
            title: L("MCP 与 Agent Skill", "MCP and Agent Skill"),
            detail: L(
                "在「设置 → Agent 与 API」里点「复制 MCP JSON 配置」，粘进 Claude Code、Codex 或 Cursor 的 MCP 配置；也可以点「安装 Agent Skill (~/.claude)」。之后 Agent 就能唤醒和释放 GPU、在 Colab 上执行命令、收发文件，用 research_query_runs、research_overview 读取实验结果，用 research_idea 记录假设和结论。",
                "In Settings → Agent & API, click Copy MCP JSON and paste it into the MCP config of Claude Code, Codex or Cursor, or install the Agent Skill into ~/.claude. Agents can then wake and release GPUs, run commands on Colab, move files, read results with research_query_runs and research_overview, and record hypotheses and conclusions with research_idea."
            ),
            palette: palette
        ) {
            Button {
                openSettingsTab(.agent)
            } label: {
                Label(L("打开 Agent 设置", "Open Agent Settings"), systemImage: "gearshape")
            }
            .accessibilityIdentifier("guide.action.openAgentSettingsButton")
        }

        GuideCard(
            number: "3",
            title: L("模型中心与创作模式（可选）", "Model Hub and Creative Studio (Optional)"),
            detail: L(
                "左侧竖栏的「模型中心」支持在 HuggingFace 和魔搭社区之间切换搜索，把权重拉到 Google Drive 或 SSH 主机，再在 SSH 主机上用 vLLM、llama.cpp、SGLang、Ollama 或 ComfyUI 一键部署。视频、生图、ComfyUI 和对话等创作功能在「创作模式（多模态画布）」里，在「设置 → 通用 → 工作区模式」切换。",
                "Model Hub on the left rail lets you switch between HuggingFace and ModelScope to search models, pull weights to Google Drive or an SSH host, and serve them on the SSH host with vLLM, llama.cpp, SGLang, Ollama or ComfyUI. Video, image, ComfyUI and chat tools live in Creative Studio (Multimodal); switch under Settings → General → Workspace mode."
            ),
            palette: palette
        ) {
            Button {
                closeAndRun { vm.selectRailTab(.modelHub) }
            } label: {
                Label(L("打开模型中心", "Open Model Hub"), systemImage: "shippingbox")
            }
            .accessibilityIdentifier("guide.action.openModelHubButton")
        }
    }
}

// MARK: - 引导卡片与代码块

private struct GuideCard<Actions: View>: View {
    let number: String
    let title: String
    let detail: String
    let palette: StudioPalette
    let actions: Actions

    init(
        number: String,
        title: String,
        detail: String,
        palette: StudioPalette,
        @ViewBuilder actions: () -> Actions
    ) {
        self.number = number
        self.title = title
        self.detail = detail
        self.palette = palette
        self.actions = actions()
    }

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Text(number)
                .font(.system(size: 12.5, weight: .bold, design: .rounded))
                .frame(width: 24, height: 24)
                .background(Circle().fill(Color.accentColor))
                .foregroundStyle(.white)
                .padding(.top, 1)

            VStack(alignment: .leading, spacing: 7) {
                Text(title)
                    .font(.system(size: 13.5, weight: .bold))
                    .foregroundStyle(.primary)

                Text(detail)
                    .font(.system(size: 12))
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .lineSpacing(2.5)
                    .textSelection(.enabled)

                actions
                    .controlSize(.small)
            }
            Spacer(minLength: 0)
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(palette.workspaceCardFill)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(palette.cardBorder, lineWidth: 0.8)
        )
    }
}

extension GuideCard where Actions == EmptyView {
    init(number: String, title: String, detail: String, palette: StudioPalette) {
        self.init(number: number, title: title, detail: detail, palette: palette) { EmptyView() }
    }
}

private struct GuideCodeBlock: View {
    let label: String?
    let code: String

    init(label: String? = nil, code: String) {
        self.label = label
        self.code = code
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            if let label {
                Text(label)
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(.secondary)
            }
            Text(code)
                .font(.system(size: 11, design: .monospaced))
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
                .padding(10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(
                    RoundedRectangle(cornerRadius: 7, style: .continuous)
                        .fill(Color.primary.opacity(0.06))
                )
            CopyButton(title: L("复制", "Copy"), text: code)
        }
    }
}
