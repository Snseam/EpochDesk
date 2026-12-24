import SwiftUI
import AppKit
import AVKit
import UniformTypeIdentifiers
import ObjectiveC.runtime

// MARK: - 实时硬件资源折线图表组件 (VRAM / RAM / Disk)

private func buildSmoothTelemetryPaths(
    samples: [Double],
    size: CGSize,
    topInset: CGFloat = 5,
    bottomInset: CGFloat = 4
) -> (line: Path, area: Path, points: [CGPoint]) {
    var linePath = Path()
    var areaPath = Path()
    guard !samples.isEmpty, size.width > 2, size.height > (topInset + bottomInset + 2) else {
        return (linePath, areaPath, [])
    }

    let usableH = size.height - topInset - bottomInset
    let pts: [CGPoint]
    if samples.count == 1 {
        let y = topInset + usableH * CGFloat(1.0 - min(1.0, max(0.0, samples[0])))
        pts = [CGPoint(x: 0, y: y), CGPoint(x: size.width, y: y)]
    } else {
        let stepX = size.width / CGFloat(samples.count - 1)
        pts = samples.enumerated().map { idx, val in
            let clamped = min(1.0, max(0.0, val))
            let x = CGFloat(idx) * stepX
            let y = topInset + usableH * CGFloat(1.0 - clamped)
            return CGPoint(x: x, y: y)
        }
    }

    let minY = topInset
    let maxY = size.height - bottomInset

    linePath.move(to: pts[0])
    for i in 0..<(pts.count - 1) {
        let p0 = i > 0 ? pts[i - 1] : pts[i]
        let p1 = pts[i]
        let p2 = pts[i + 1]
        let p3 = (i + 2 < pts.count) ? pts[i + 2] : p2

        let dx = p2.x - p1.x
        // 若相邻区间完全平坦，直接使用直线段防止任何贝塞尔过冲
        if abs(p2.y - p1.y) < 0.25 {
            linePath.addLine(to: p2)
        } else {
            let cp1 = CGPoint(
                x: p1.x + dx / 3.0,
                y: min(maxY, max(minY, p1.y + (p2.y - p0.y) / 6.0))
            )
            let cp2 = CGPoint(
                x: p2.x - dx / 3.0,
                y: min(maxY, max(minY, p2.y - (p3.y - p1.y) / 6.0))
            )
            linePath.addCurve(to: p2, control1: cp1, control2: cp2)
        }
    }

    areaPath.addPath(linePath)
    if let last = pts.last, let first = pts.first {
        areaPath.addLine(to: CGPoint(x: last.x, y: size.height))
        areaPath.addLine(to: CGPoint(x: first.x, y: size.height))
        areaPath.closeSubpath()
    }

    return (linePath, areaPath, pts)
}

private func drawTelemetryGrid(in context: inout GraphicsContext, size: CGSize, isDark: Bool) {
    let w = size.width
    let h = size.height
    let gridColor = isDark ? Color.white.opacity(0.075) : Color.black.opacity(0.065)
    var grid = Path()
    for frac in [0.25, 0.50, 0.75] {
        let y = h * CGFloat(frac)
        grid.move(to: CGPoint(x: 0, y: y))
        grid.addLine(to: CGPoint(x: w, y: y))
        let x = w * CGFloat(frac)
        grid.move(to: CGPoint(x: x, y: 0))
        grid.addLine(to: CGPoint(x: x, y: h))
    }
    context.stroke(grid, with: .color(gridColor), style: StrokeStyle(lineWidth: 0.65, dash: [2.5, 2.5]))
}

private struct SingleMetricPlotCanvas: View, Equatable {
    let samples: [Double]
    let effectiveColor: Color
    let isDark: Bool

    static func == (lhs: Self, rhs: Self) -> Bool {
        lhs.samples == rhs.samples && lhs.effectiveColor == rhs.effectiveColor && lhs.isDark == rhs.isDark
    }

    var body: some View {
        Canvas { context, size in
            drawTelemetryGrid(in: &context, size: size, isDark: isDark)
            let built = buildSmoothTelemetryPaths(samples: samples, size: size)
            context.fill(
                built.area,
                with: .linearGradient(
                    Gradient(colors: [
                        effectiveColor.opacity(isDark ? 0.34 : 0.24),
                        effectiveColor.opacity(0.02)
                    ]),
                    startPoint: CGPoint(x: 0, y: 0),
                    endPoint: CGPoint(x: 0, y: size.height)
                )
            )
            context.stroke(
                built.line,
                with: .color(effectiveColor),
                style: StrokeStyle(lineWidth: 1.75, lineCap: .round, lineJoin: .round)
            )
        }
    }
}

private struct SingleMetricHoverOverlay: View {
    let samples: [Double]
    let totalGB: Double
    let effectiveColor: Color
    let cardFill: Color
    @State private var hoverLocationX: CGFloat? = nil

    var body: some View {
        GeometryReader { geo in
            let usableH = max(1, geo.size.height - 9)
            let count = samples.count
            let lastPt: CGPoint? = count > 0 ? {
                let y = 5 + usableH * CGFloat(1.0 - min(1.0, max(0.0, samples[count - 1])))
                return CGPoint(x: geo.size.width, y: y)
            }() : nil

            let hoverIdx: Int? = {
                guard let hx = hoverLocationX, geo.size.width > 1, count > 0 else { return nil }
                let ratio = min(1.0, max(0.0, hx / geo.size.width))
                return min(count - 1, max(0, Int(round(ratio * CGFloat(max(1, count - 1))))))
            }()

            ZStack(alignment: .topLeading) {
                Color.clear
                if let hi = hoverIdx {
                    let hPct = samples[hi]
                    let px = count > 1 ? (geo.size.width * CGFloat(hi) / CGFloat(count - 1)) : geo.size.width
                    let py = 5 + usableH * CGFloat(1.0 - min(1.0, max(0.0, hPct)))
                    let hp = CGPoint(x: px, y: py)
                    let hGB = hPct * totalGB

                    Path { p in
                        p.move(to: CGPoint(x: hp.x, y: 0))
                        p.addLine(to: CGPoint(x: hp.x, y: geo.size.height))
                    }
                    .stroke(effectiveColor.opacity(0.55), style: StrokeStyle(lineWidth: 1.0, dash: [2, 2]))

                    Circle()
                        .fill(effectiveColor)
                        .frame(width: 6, height: 6)
                        .overlay(Circle().stroke(Color.white, lineWidth: 1.2))
                        .position(hp)

                    Text("\(String(format: "%.1f", hGB)) GB (\(String(format: "%.0f%%", hPct * 100)))")
                        .font(.system(size: 9.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(.primary)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1.5)
                        .background(
                            RoundedRectangle(cornerRadius: 4)
                                .fill(cardFill.opacity(0.94))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 4)
                                        .strokeBorder(effectiveColor.opacity(0.45), lineWidth: 0.7)
                                )
                        )
                        .position(
                            x: min(max(46, hp.x), max(46, geo.size.width - 46)),
                            y: 11
                        )
                } else if let lp = lastPt {
                    Circle()
                        .fill(effectiveColor.opacity(0.28))
                        .frame(width: 10, height: 10)
                        .position(lp)
                    Circle()
                        .fill(effectiveColor)
                        .frame(width: 4.8, height: 4.8)
                        .position(lp)
                }
            }
            .contentShape(Rectangle())
            .onContinuousHover { phase in
                switch phase {
                case .active(let loc):
                    hoverLocationX = loc.x
                case .ended:
                    hoverLocationX = nil
                }
            }
        }
    }
}

struct SingleMetricLineChartCard: View {
    let title: String
    let usedGB: Double
    let freeGB: Double
    let totalGB: Double
    let samples: [Double]
    let accentColor: Color
    let isWarning: Bool
    let isCritical: Bool
    @Environment(\.colorScheme) private var colorScheme

    private var effectiveColor: Color {
        if isCritical { return .red }
        if isWarning { return .orange }
        return accentColor
    }

    private func fmt1(_ val: Double) -> String {
        String(format: "%.1f", val)
    }

    var body: some View {
        let palette = StudioPalette(colorScheme: colorScheme)
        let currentPct = totalGB > 0 ? min(1.0, max(0.0, usedGB / totalGB)) : 0.0
        let plotSamples = samples.isEmpty ? Array(repeating: currentPct, count: 14) : samples
        let isDark = colorScheme == .dark

        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 5) {
                Circle()
                    .fill(effectiveColor)
                    .frame(width: 6.5, height: 6.5)
                    .shadow(color: effectiveColor.opacity(0.55), radius: 2.5)

                Text(title)
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(.primary)

                Text(String(format: "%.0f%%", currentPct * 100.0))
                    .font(.system(size: 10, weight: .bold, design: .monospaced))
                    .foregroundStyle(effectiveColor)
                    .padding(.horizontal, 5)
                    .padding(.vertical, 1)
                    .background(
                        Capsule()
                            .fill(effectiveColor.opacity(isDark ? 0.18 : 0.12))
                    )

                Spacer(minLength: 4)

                Text(L(
                    "\(fmt1(usedGB))/\(fmt1(totalGB))G · 余\(fmt1(freeGB))G",
                    "\(fmt1(usedGB))/\(fmt1(totalGB))G · \(fmt1(freeGB))G free"
                ))
                    .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(isCritical ? Color.red : (isWarning ? Color.orange : Color.secondary))
                    .lineLimit(1)
            }

            ZStack(alignment: .topLeading) {
                RoundedRectangle(cornerRadius: 6.5)
                    .fill(
                        isDark
                            ? Color.black.opacity(0.26)
                            : Color(red: 0.961, green: 0.961, blue: 0.945)
                    )

                SingleMetricPlotCanvas(samples: plotSamples, effectiveColor: effectiveColor, isDark: isDark)
                    .equatable()
                    .clipShape(RoundedRectangle(cornerRadius: 6.5))

                SingleMetricHoverOverlay(
                    samples: plotSamples,
                    totalGB: totalGB,
                    effectiveColor: effectiveColor,
                    cardFill: palette.workspaceCardFill
                )
            }
            .overlay(
                RoundedRectangle(cornerRadius: 6.5)
                    .strokeBorder(palette.cardBorder, lineWidth: 0.8)
            )
            .frame(height: 38)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 6.5)
        .background(
            RoundedRectangle(cornerRadius: 9)
                .fill(palette.inputFill)
                .overlay(
                    RoundedRectangle(cornerRadius: 9)
                        .strokeBorder(palette.cardBorder, lineWidth: 0.85)
                )
        )
    }
}

private struct CombinedPlotCanvas: View, Equatable {
    let vSeries: [Double]
    let rSeries: [Double]
    let dSeries: [Double]
    let showVram: Bool
    let showRam: Bool
    let showDisk: Bool
    let vramColor: Color
    let ramColor: Color
    let diskColor: Color
    let isDark: Bool

    static func == (lhs: Self, rhs: Self) -> Bool {
        lhs.vSeries == rhs.vSeries
            && lhs.rSeries == rhs.rSeries
            && lhs.dSeries == rhs.dSeries
            && lhs.showVram == rhs.showVram
            && lhs.showRam == rhs.showRam
            && lhs.showDisk == rhs.showDisk
            && lhs.isDark == rhs.isDark
    }

    var body: some View {
        Canvas { context, size in
            drawTelemetryGrid(in: &context, size: size, isDark: isDark)
            let vBuilt = buildSmoothTelemetryPaths(samples: vSeries, size: size, topInset: 6, bottomInset: 5)
            context.fill(
                vBuilt.area,
                with: .linearGradient(
                    Gradient(colors: [vramColor.opacity(0.18), vramColor.opacity(0.01)]),
                    startPoint: CGPoint(x: 0, y: 0),
                    endPoint: CGPoint(x: 0, y: size.height)
                )
            )
            if showDisk {
                let dBuilt = buildSmoothTelemetryPaths(samples: dSeries, size: size, topInset: 6, bottomInset: 5)
                context.stroke(dBuilt.line, with: .color(diskColor), style: StrokeStyle(lineWidth: 1.55, lineCap: .round, lineJoin: .round))
            }
            if showRam {
                let rBuilt = buildSmoothTelemetryPaths(samples: rSeries, size: size, topInset: 6, bottomInset: 5)
                context.stroke(rBuilt.line, with: .color(ramColor), style: StrokeStyle(lineWidth: 1.65, lineCap: .round, lineJoin: .round))
            }
            if showVram {
                context.stroke(vBuilt.line, with: .color(vramColor), style: StrokeStyle(lineWidth: 1.85, lineCap: .round, lineJoin: .round))
            }
        }
    }
}

private struct CombinedHoverOverlay: View {
    let vLast: Double?
    let rLast: Double?
    let dLast: Double?
    let vramColor: Color
    let ramColor: Color
    let diskColor: Color
    @State private var hoverX: CGFloat? = nil

    var body: some View {
        GeometryReader { geo in
            let usableH = max(1, geo.size.height - 11)
            ZStack(alignment: .topLeading) {
                Color.clear
                if let hx = hoverX, geo.size.width > 1 {
                    let clampedX = min(geo.size.width, max(0, hx))
                    Path { p in
                        p.move(to: CGPoint(x: clampedX, y: 0))
                        p.addLine(to: CGPoint(x: clampedX, y: geo.size.height))
                    }
                    .stroke(Color.primary.opacity(0.32), style: StrokeStyle(lineWidth: 1.0, dash: [2.5, 2.5]))
                } else {
                    if let v = vLast {
                        let y = 6 + usableH * CGFloat(1.0 - min(1.0, max(0.0, v)))
                        Circle().fill(vramColor).frame(width: 5, height: 5).position(x: geo.size.width, y: y)
                    }
                    if let r = rLast {
                        let y = 6 + usableH * CGFloat(1.0 - min(1.0, max(0.0, r)))
                        Circle().fill(ramColor).frame(width: 5, height: 5).position(x: geo.size.width, y: y)
                    }
                    if let d = dLast {
                        let y = 6 + usableH * CGFloat(1.0 - min(1.0, max(0.0, d)))
                        Circle().fill(diskColor).frame(width: 5, height: 5).position(x: geo.size.width, y: y)
                    }
                }
            }
            .contentShape(Rectangle())
            .onContinuousHover { phase in
                switch phase {
                case .active(let loc):
                    hoverX = loc.x
                case .ended:
                    hoverX = nil
                }
            }
        }
    }
}

struct CombinedMultiMetricChartCard: View {
    let vramUsed: Double
    let vramTotal: Double
    let vramSamples: [Double]
    let ramUsed: Double
    let ramTotal: Double
    let ramSamples: [Double]
    let diskUsed: Double
    let diskTotal: Double
    let diskSamples: [Double]

    @Environment(\.colorScheme) private var colorScheme

    private let vramColor = Color(red: 0.33, green: 0.53, blue: 0.98)
    private let ramColor = Color(red: 0.10, green: 0.76, blue: 0.53)
    private let diskColor = Color(red: 0.05, green: 0.73, blue: 0.88)

    private func fmt1(_ val: Double) -> String {
        String(format: "%.1f", val)
    }

    var body: some View {
        let palette = StudioPalette(colorScheme: colorScheme)
        let vPct = vramTotal > 0 ? min(1.0, max(0.0, vramUsed / vramTotal)) : 0.0
        let rPct = ramTotal > 0 ? min(1.0, max(0.0, ramUsed / ramTotal)) : 0.0
        let dPct = diskTotal > 0 ? min(1.0, max(0.0, diskUsed / diskTotal)) : 0.0

        let vSeries = vramSamples.isEmpty ? Array(repeating: vPct, count: 14) : vramSamples
        let rSeries = ramSamples.isEmpty ? Array(repeating: rPct, count: 14) : ramSamples
        let dSeries = diskSamples.isEmpty ? Array(repeating: dPct, count: 14) : diskSamples
        let isDark = colorScheme == .dark

        VStack(alignment: .leading, spacing: 6) {
            ZStack(alignment: .topLeading) {
                RoundedRectangle(cornerRadius: 7)
                    .fill(
                        isDark
                            ? Color.black.opacity(0.28)
                            : Color(red: 0.961, green: 0.961, blue: 0.945)
                    )

                CombinedPlotCanvas(
                    vSeries: vSeries,
                    rSeries: rSeries,
                    dSeries: dSeries,
                    showVram: vramTotal > 0,
                    showRam: ramTotal > 0,
                    showDisk: diskTotal > 0,
                    vramColor: vramColor,
                    ramColor: ramColor,
                    diskColor: diskColor,
                    isDark: isDark
                )
                .equatable()
                .clipShape(RoundedRectangle(cornerRadius: 7))

                VStack {
                    Text("100%")
                    Spacer()
                    Text("50%")
                    Spacer()
                    Text("0%")
                }
                .font(.system(size: 8.5, weight: .medium, design: .monospaced))
                .foregroundStyle(.secondary.opacity(0.65))
                .padding(.leading, 4)
                .padding(.vertical, 3)

                CombinedHoverOverlay(
                    vLast: vramTotal > 0 ? vSeries.last : nil,
                    rLast: ramTotal > 0 ? rSeries.last : nil,
                    dLast: diskTotal > 0 ? dSeries.last : nil,
                    vramColor: vramColor,
                    ramColor: ramColor,
                    diskColor: diskColor
                )
            }
            .overlay(
                RoundedRectangle(cornerRadius: 7)
                    .strokeBorder(palette.cardBorder, lineWidth: 0.8)
            )
            .frame(height: 88)

            VStack(spacing: 3.5) {
                if vramTotal > 0 {
                    legendRow(color: vramColor, label: L("显存 VRAM", "VRAM"), pct: vPct, used: vramUsed, total: vramTotal)
                }
                if ramTotal > 0 {
                    legendRow(color: ramColor, label: L("内存 RAM", "System RAM"), pct: rPct, used: ramUsed, total: ramTotal)
                }
                if diskTotal > 0 {
                    legendRow(color: diskColor, label: L("硬盘 Disk", "Disk"), pct: dPct, used: diskUsed, total: diskTotal)
                }
            }
        }
        .padding(8)
        .background(
            RoundedRectangle(cornerRadius: 9)
                .fill(palette.inputFill)
                .overlay(
                    RoundedRectangle(cornerRadius: 9)
                        .strokeBorder(palette.cardBorder, lineWidth: 0.85)
                )
        )
    }

    @ViewBuilder
    private func legendRow(color: Color, label: String, pct: Double, used: Double, total: Double) -> some View {
        HStack(spacing: 5) {
            RoundedRectangle(cornerRadius: 2)
                .fill(color)
                .frame(width: 8, height: 3.5)
            Text(label)
                .font(.system(size: 10.5, weight: .medium))
                .foregroundStyle(.secondary)
            Spacer()
            Text("\(fmt1(used)) / \(fmt1(total)) GB")
                .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                .foregroundStyle(.primary)
            Text(String(format: "%3.0f%%", pct * 100))
                .font(.system(size: 10.5, weight: .bold, design: .monospaced))
                .foregroundStyle(color)
                .frame(width: 34, alignment: .trailing)
        }
    }
}

// MARK: - 图片拖拽与选择组件

struct FrameDropWell: View {
    let title: String
    let subtitle: String
    @Binding var image: NSImage?
    @Environment(\.colorScheme) private var colorScheme
    @State private var isTargeted: Bool = false

    var body: some View {
        let palette = StudioPalette(colorScheme: colorScheme)
        ZStack {
            RoundedRectangle(cornerRadius: 10)
                .fill(palette.inputFill)
                .overlay(
                    RoundedRectangle(cornerRadius: 10)
                        .strokeBorder(
                            isTargeted ? Color.accentColor : palette.cardBorder,
                            style: StrokeStyle(lineWidth: isTargeted ? 2.0 : 1.2, dash: [6])
                        )
                )

            if let img = image {
                Image(nsImage: img)
                    .resizable()
                    .scaledToFit()
                    .cornerRadius(8)
                    .padding(6)
                    .overlay(alignment: .topTrailing) {
                        Button {
                            image = nil
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .font(.title3)
                                .foregroundStyle(.white, .black.opacity(0.65))
                        }
                        .buttonStyle(.plain)
                        .padding(10)
                    }
            } else {
                VStack(spacing: 6) {
                    Image(systemName: "photo.badge.plus")
                        .font(.system(size: 24, weight: .medium))
                        .foregroundStyle(Color.accentColor)
                    Text(title)
                        .font(.subheadline.weight(.semibold))
                    Text(subtitle)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Button(L("选择本地图片", "Choose Image")) {
                        pickImage()
                    }
                    .controlSize(.small)
                    .padding(.top, 2)
                }
                .padding(12)
            }
        }
        .frame(height: 155)
        .onDrop(of: [.fileURL, .image], isTargeted: $isTargeted) { providers in
            handleDrop(providers: providers)
        }
    }

    private func pickImage() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.image]
        panel.allowsMultipleSelection = false
        if panel.runModal() == .OK, let url = panel.url, let loaded = NSImage(contentsOf: url) {
            image = loaded
        }
    }

    private func handleDrop(providers: [NSItemProvider]) -> Bool {
        guard let provider = providers.first else { return false }
        if provider.canLoadObject(ofClass: URL.self) {
            _ = provider.loadObject(ofClass: URL.self) { url, _ in
                if let url = url, let loaded = NSImage(contentsOf: url) {
                    DispatchQueue.main.async { self.image = loaded }
                }
            }
            return true
        }
        return false
    }
}


// MARK: - 通用 UI 容器组件

struct SidebarCard<Content: View>: View {
    let title: String
    let icon: String
    var badge: String? = nil
    @Environment(\.colorScheme) private var colorScheme
    @ViewBuilder var content: () -> Content

    var body: some View {
        let palette = StudioPalette(colorScheme: colorScheme)
        VStack(alignment: .leading, spacing: 11) {
            HStack(spacing: 6) {
                Image(systemName: icon)
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(Color.accentColor)
                Text(title)
                    .font(.system(size: 12.5, weight: .bold))
                    .foregroundStyle(.primary)
                Spacer()
                if let badge {
                    Text(badge)
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(Capsule().fill(Color.primary.opacity(0.06)))
                }
            }

            content()
        }
        .padding(13)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 10)
                .fill(palette.sidebarCardFill)
                .shadow(color: .black.opacity(colorScheme == .dark ? 0.22 : 0.04), radius: 3, x: 0, y: 1)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10)
                .strokeBorder(palette.cardBorder, lineWidth: 0.8)
        )
    }
}

struct WorkspaceCard<Content: View>: View {
    let title: String
    var subtitle: String? = nil
    var icon: String? = nil
    var trailing: AnyView? = nil
    @Environment(\.colorScheme) private var colorScheme
    @ViewBuilder var content: () -> Content

    var body: some View {
        let palette = StudioPalette(colorScheme: colorScheme)
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .center, spacing: 8) {
                if let icon {
                    Image(systemName: icon)
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(Color.accentColor)
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).font(.headline)
                    if let subtitle {
                        Text(subtitle).font(.caption).foregroundStyle(.secondary)
                    }
                }
                Spacer()
                if let trailing { trailing }
            }
            content()
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 11)
                .fill(palette.workspaceCardFill)
                .shadow(color: .black.opacity(colorScheme == .dark ? 0.25 : 0.035), radius: 4, x: 0, y: 1.5)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 11)
                .strokeBorder(palette.cardBorder, lineWidth: 0.8)
        )
    }
}

struct StatusDot: View {
    let color: Color
    var body: some View {
        Circle().fill(color).frame(width: 8, height: 8)
    }
}

func fmt(_ v: Double, _ digits: Int = 2) -> String {
    String(format: "%.\(digits)f", v)
}


extension View {
    @ViewBuilder
    func compatScrollIndicatorMargins(_ edges: Edge.Set = .all, _ length: CGFloat) -> some View {
        if #available(macOS 14.0, *) {
            self.contentMargins(edges, length, for: .scrollIndicators)
        } else {
            self
        }
    }

    @ViewBuilder
    func compatOnChange<V: Equatable>(of value: V, perform action: @escaping (V) -> Void) -> some View {
        if #available(macOS 14.0, *) {
            self.onChange(of: value) { _, newValue in
                action(newValue)
            }
        } else {
            self.onChange(of: value, perform: action)
        }
    }
}

// MARK: - 极简悬浮滚动条引擎（消除外接鼠标下的传统宽灰槽滚动条）

extension Comparable {
    func clamped(to range: ClosedRange<Self>) -> Self {
        min(max(self, range.lowerBound), range.upperBound)
    }
}

@MainActor
enum SleekScrollBarInstaller {
    private static var installed = false

    static func install() {
        guard !installed else { return }
        installed = true

        if let orig = class_getClassMethod(NSScroller.self, #selector(getter: NSScroller.preferredScrollerStyle)),
           let repl = class_getClassMethod(NSScroller.self, #selector(NSScroller.sleek_preferredScrollerStyle)) {
            method_exchangeImplementations(orig, repl)
        }

        if let origSet = class_getInstanceMethod(NSScrollView.self, #selector(setter: NSScrollView.scrollerStyle)),
           let replSet = class_getInstanceMethod(NSScrollView.self, #selector(NSScrollView.sleek_setScrollerStyle(_:))) {
            method_exchangeImplementations(origSet, replSet)
        }

        if let origTile = class_getInstanceMethod(NSScrollView.self, #selector(NSScrollView.tile)),
           let replTile = class_getInstanceMethod(NSScrollView.self, #selector(NSScrollView.sleek_tile)) {
            method_exchangeImplementations(origTile, replTile)
        }
    }
}

extension NSScroller {
    @objc fileprivate static func sleek_preferredScrollerStyle() -> NSScroller.Style {
        return .overlay
    }
}

extension NSScrollView {
    @objc fileprivate func sleek_setScrollerStyle(_ newStyle: NSScroller.Style) {
        self.sleek_setScrollerStyle(.overlay)
    }

    @objc fileprivate func sleek_tile() {
        if scrollerStyle != .overlay {
            self.sleek_setScrollerStyle(.overlay)
        }
        if !autohidesScrollers {
            autohidesScrollers = true
        }
        if let v = verticalScroller, v.controlSize != .small {
            v.controlSize = .small
        }
        if let h = horizontalScroller, h.controlSize != .small {
            h.controlSize = .small
        }

        let isDark = effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        let desiredKnob: NSScroller.KnobStyle = isDark ? .light : .default
        if scrollerKnobStyle != desiredKnob {
            scrollerKnobStyle = desiredKnob
        }

        if let textView = documentView as? NSTextView {
            scrollerInsets = NSEdgeInsets(top: 3, left: 0, bottom: 3, right: 1)
            if textView.textContainerInset.height < 3 {
                textView.textContainerInset = NSSize(width: 2, height: 4)
            }
        }

        self.sleek_tile()
    }
}

// MARK: - 窗口顶栏拖拽与红绿灯对齐组件

struct WindowDragHandle: NSViewRepresentable {
    final class DragView: NSView {
        override var mouseDownCanMoveWindow: Bool { true }
    }

    func makeNSView(context: Context) -> NSView {
        DragView()
    }

    func updateNSView(_ nsView: NSView, context: Context) {}
}

struct TitlebarConfigurator: NSViewRepresentable {
    let headerHeight: CGFloat

    final class ConfigView: NSView {
        var headerHeight: CGFloat = 40
        private var resizeObserver: NSObjectProtocol?

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            configureWindow()
            if let resizeObserver {
                NotificationCenter.default.removeObserver(resizeObserver)
            }
            if let win = window {
                resizeObserver = NotificationCenter.default.addObserver(
                    forName: NSWindow.didResizeNotification,
                    object: win,
                    queue: .main
                ) { [weak self] _ in
                    self?.alignTrafficLights()
                }
            }
        }

        override func layout() {
            super.layout()
            alignTrafficLights()
        }

        private func configureWindow() {
            guard let win = window else { return }
            win.titleVisibility = .hidden
            win.titlebarAppearsTransparent = true
            win.styleMask.insert(.fullSizeContentView)
            win.isMovableByWindowBackground = false
            alignTrafficLights()
            DispatchQueue.main.async { [weak self] in
                self?.alignTrafficLights()
            }
        }

        func alignTrafficLights() {
            guard let win = window else { return }
            let types: [NSWindow.ButtonType] = [.closeButton, .miniaturizeButton, .zoomButton]
            for (idx, bType) in types.enumerated() {
                guard let btn = win.standardWindowButton(bType),
                      let superview = btn.superview else { continue }
                var origin = btn.frame.origin
                origin.x = 15.0 + CGFloat(idx) * 20.0
                if superview.isFlipped {
                    origin.y = (headerHeight - btn.frame.height) * 0.5
                } else {
                    origin.y = superview.bounds.height - (headerHeight + btn.frame.height) * 0.5
                }
                if abs(btn.frame.origin.x - origin.x) > 0.5 || abs(btn.frame.origin.y - origin.y) > 0.5 {
                    btn.setFrameOrigin(origin)
                }
            }
        }

        deinit {
            if let resizeObserver {
                NotificationCenter.default.removeObserver(resizeObserver)
            }
        }
    }

    func makeNSView(context: Context) -> ConfigView {
        let v = ConfigView()
        v.headerHeight = headerHeight
        return v
    }

    func updateNSView(_ nsView: ConfigView, context: Context) {
        nsView.headerHeight = headerHeight
        nsView.alignTrafficLights()
    }
}

