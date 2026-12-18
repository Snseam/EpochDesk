#!/bin/bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

DEV_MODE=0
INSTALL_APP=0
RUN_APP=0
for arg in "$@"; do
    case "$arg" in
        --dev) DEV_MODE=1 ;;
        --install) INSTALL_APP=1 ;;
        --run) RUN_APP=1 ;;
        --help|-h)
            echo "Usage: bash macos_app/build_macos_app.sh [--dev] [--install] [--run]"
            echo "  --dev      Fast native arm64-only build (skips x86_64, existing icon regen, and zip)"
            echo "  --install  Install built EpochDesk.app into /Applications/EpochDesk.app"
            echo "  --run      Launch EpochDesk.app after building"
            exit 0
            ;;
    esac
done

APP_NAME="EpochDesk"
EXEC_NAME="EpochDesk"
VERSION_FILE="${PROJECT_ROOT}/VERSION"
if [ -f "${VERSION_FILE}" ]; then
    APP_VERSION="$(tr -d '[:space:]' < "${VERSION_FILE}")"
fi
APP_VERSION="${APP_VERSION:-0.1.0}"
BUNDLE_DIR="${PROJECT_ROOT}/${APP_NAME}.app"
CONTENTS_DIR="${BUNDLE_DIR}/Contents"
MACOS_DIR="${CONTENTS_DIR}/MacOS"
RESOURCES_DIR="${CONTENTS_DIR}/Resources"

mkdir -p "${MACOS_DIR}" "${RESOURCES_DIR}"

# Bundle backend services, bridges, local gateway, MCP, Research Cockpit UI, and configs
for res_file in "VERSION" "app.py" "runtime_auth.py" "colab_bridge.py" "local_gateway.py" "epochdesk_mcp.py" "easycolab_mcp.py" "research_server.py" "research_sdk.py" "ssh_bridge.py" "requirements.txt" "GETTING_STARTED.md"; do
    if [ -f "${PROJECT_ROOT}/${res_file}" ]; then
        cp -f "${PROJECT_ROOT}/${res_file}" "${RESOURCES_DIR}/${res_file}"
    fi
done
if [ -d "${PROJECT_ROOT}/research_ui" ]; then
    rm -rf "${RESOURCES_DIR}/research_ui"
    cp -R "${PROJECT_ROOT}/research_ui" "${RESOURCES_DIR}/research_ui"
fi
# 科研示例（四个论文复现案例 + colab.sh），App 的「帮助 → 打开科研示例」会把它们复制到可编辑目录
rm -rf "${RESOURCES_DIR}/examples"
mkdir -p "${RESOURCES_DIR}/examples"
cp -f "${PROJECT_ROOT}"/examples/*.py "${PROJECT_ROOT}"/examples/*.sh "${PROJECT_ROOT}/examples/requirements.txt" "${RESOURCES_DIR}/examples/"
if [ -d "${PROJECT_ROOT}/config" ]; then
    mkdir -p "${RESOURCES_DIR}/config"
    cp -f "${PROJECT_ROOT}"/config/*.json "${RESOURCES_DIR}/config/" 2>/dev/null || true
    cp -f "${PROJECT_ROOT}"/config/*.md "${RESOURCES_DIR}/config/" 2>/dev/null || true
fi

# 1. 生成 Info.plist
cat > "${CONTENTS_DIR}/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleExecutable</key>
    <string>${EXEC_NAME}</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundleIdentifier</key>
    <string>dev.snseam.epochdesk</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>${APP_NAME}</string>
    <key>CFBundleDisplayName</key>
    <string>${APP_NAME}</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>${APP_VERSION}</string>
    <key>CFBundleVersion</key>
    <string>${APP_VERSION}</string>
    <key>LSMinimumSystemVersion</key>
    <string>13.0</string>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSAppTransportSecurity</key>
    <dict>
        <key>NSAllowsArbitraryLoads</key>
        <true/>
    </dict>
</dict>
</plist>
EOF

# 2. Generate EpochDesk macOS App Icon (AppIcon.icns)
if [ "${DEV_MODE}" -eq 1 ] && [ -f "${RESOURCES_DIR}/AppIcon.icns" ]; then
    echo "⚡ [--dev] Reusing existing AppIcon.icns"
else
ICONSET_DIR="/tmp/EpochDeskIcon.iconset"
rm -rf "${ICONSET_DIR}"
mkdir -p "${ICONSET_DIR}"

swift - << 'SWIFT_ICON'
import AppKit

func drawIcon(_ size: Int, _ path: String) {
    let s = CGFloat(size)
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: size, pixelsHigh: size,
        bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
        colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)!
    let c = NSGraphicsContext.current!.cgContext
    c.scaleBy(x: s / 1024, y: s / 1024)
    c.setAllowsAntialiasing(true)

    let tile = CGRect(x: 92, y: 92, width: 840, height: 840)
    let shape = CGPath(roundedRect: tile, cornerWidth: 205, cornerHeight: 205, transform: nil)
    c.saveGState()
    c.setShadow(offset: CGSize(width: 0, height: -18), blur: 36, color: NSColor.black.withAlphaComponent(0.35).cgColor)
    c.addPath(shape); c.setFillColor(NSColor.black.cgColor); c.fillPath()
    c.restoreGState()

    // Deep indigo-slate glass tile background
    c.saveGState(); c.addPath(shape); c.clip()
    let bgColors = [
        NSColor(calibratedRed: 0.08, green: 0.11, blue: 0.19, alpha: 1).cgColor,
        NSColor(calibratedRed: 0.14, green: 0.20, blue: 0.34, alpha: 1).cgColor
    ] as CFArray
    let gradient = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: bgColors, locations: [0, 1])!
    c.drawLinearGradient(gradient, start: CGPoint(x: 160, y: 920), end: CGPoint(x: 860, y: 100), options: [])

    // Subtle scientific coordinate grid
    c.setStrokeColor(NSColor(calibratedRed: 0.55, green: 0.72, blue: 0.95, alpha: 0.10).cgColor)
    c.setLineWidth(4)
    for step in [260.0, 420.0, 580.0, 740.0] {
        c.move(to: CGPoint(x: step, y: 180)); c.addLine(to: CGPoint(x: step, y: 844)); c.strokePath()
        c.move(to: CGPoint(x: 180, y: step)); c.addLine(to: CGPoint(x: 844, y: step)); c.strokePath()
    }

    // Confidence band under training convergence curve
    let band = CGMutablePath()
    band.move(to: CGPoint(x: 220, y: 740))
    band.addCurve(to: CGPoint(x: 804, y: 340), control1: CGPoint(x: 380, y: 480), control2: CGPoint(x: 560, y: 375))
    band.addLine(to: CGPoint(x: 804, y: 255))
    band.addCurve(to: CGPoint(x: 220, y: 615), control1: CGPoint(x: 560, y: 285), control2: CGPoint(x: 380, y: 365))
    band.closeSubpath()
    c.addPath(band)
    c.setFillColor(NSColor(calibratedRed: 0.16, green: 0.84, blue: 0.65, alpha: 0.22).cgColor)
    c.fillPath()

    // Main glowing convergence curve
    let curve = CGMutablePath()
    curve.move(to: CGPoint(x: 220, y: 685))
    curve.addCurve(to: CGPoint(x: 804, y: 298), control1: CGPoint(x: 380, y: 420), control2: CGPoint(x: 560, y: 330))
    c.saveGState()
    c.setShadow(offset: .zero, blur: 28, color: NSColor(calibratedRed: 0.18, green: 0.88, blue: 0.68, alpha: 0.7).cgColor)
    c.addPath(curve)
    c.setStrokeColor(NSColor(calibratedRed: 0.24, green: 0.91, blue: 0.71, alpha: 1).cgColor)
    c.setLineWidth(38); c.setLineCap(.round)
    c.strokePath()
    c.restoreGState()

    // Epoch checkpoint nodes
    for pt in [CGPoint(x: 220, y: 685), CGPoint(x: 472, y: 425), CGPoint(x: 804, y: 298)] {
        c.setFillColor(NSColor.white.cgColor)
        c.fillEllipse(in: CGRect(x: pt.x - 30, y: pt.y - 30, width: 60, height: 60))
        c.setFillColor(NSColor(calibratedRed: 0.22, green: 0.52, blue: 0.96, alpha: 1).cgColor)
        c.fillEllipse(in: CGRect(x: pt.x - 14, y: pt.y - 14, width: 28, height: 28))
    }

    // Crisp terminal prompt chevron in upper-right corner
    c.setStrokeColor(NSColor(calibratedRed: 0.60, green: 0.78, blue: 1.0, alpha: 0.85).cgColor)
    c.setLineWidth(24); c.setLineCap(.round); c.setLineJoin(.round)
    c.move(to: CGPoint(x: 642, y: 716)); c.addLine(to: CGPoint(x: 696, y: 672)); c.addLine(to: CGPoint(x: 642, y: 628)); c.strokePath()
    c.move(to: CGPoint(x: 724, y: 628)); c.addLine(to: CGPoint(x: 792, y: 628)); c.strokePath()

    c.restoreGState()
    NSGraphicsContext.restoreGraphicsState()
    try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: path))
}
for size in [16, 32, 128, 256, 512] {
    drawIcon(size, "/tmp/EpochDeskIcon.iconset/icon_\(size)x\(size).png")
    drawIcon(size * 2, "/tmp/EpochDeskIcon.iconset/icon_\(size)x\(size)@2x.png")
}
SWIFT_ICON

iconutil -c icns "${ICONSET_DIR}" -o "${RESOURCES_DIR}/AppIcon.icns"
rm -rf "${ICONSET_DIR}"
fi

# 3. 用 Swift 包管理器编译（macOS 13.0+；内嵌终端依赖 libghostty-spm，版本锁定在 Package.resolved）
HOST_ARCH="$(uname -m)"
SDK_VERSION="$(xcrun --sdk macosx --show-sdk-version)"
GHOSTTY_BUNDLE_NAME="GhosttyKit_GhosttyTerminal.bundle"

# 每个架构单独用 --triple 编译：一次传多个 --arch 会触发 x86_64 弃用警告，且两个架构共用同一输出目录。
# swift build 链接时会把 SDK 版本记成部署目标 13.0，AppKit 会因此退回旧 SDK 的兼容行为，所以显式写入真实 SDK 版本。
build_arch() {
    local arch="$1" config="$2"
    local args=(
        --package-path "${SCRIPT_DIR}"
        -c "${config}"
        --triple "${arch}-apple-macosx13.0"
        -Xlinker -platform_version -Xlinker macos -Xlinker 13.0 -Xlinker "${SDK_VERSION}"
    )
    swift build "${args[@]}" || return 1
    BIN_DIR="$(swift build "${args[@]}" --show-bin-path)"
    cp -f "${BIN_DIR}/${EXEC_NAME}" "${MACOS_DIR}/${EXEC_NAME}_${arch}"
}

rm -f "${MACOS_DIR}/${EXEC_NAME}" "${MACOS_DIR}/${EXEC_NAME}_arm64" "${MACOS_DIR}/${EXEC_NAME}_x86_64"
if [ "${DEV_MODE}" -eq 1 ]; then
    echo "⚡ [--dev] Fast compiling native ${HOST_ARCH} SwiftUI app (${APP_NAME} v${APP_VERSION})..."
    build_arch "${HOST_ARCH}" debug
    mv -f "${MACOS_DIR}/${EXEC_NAME}_${HOST_ARCH}" "${MACOS_DIR}/${EXEC_NAME}"
    echo "✅ Built ${HOST_ARCH} Dev Binary (minos 13.0)"
else
    echo "Compiling SwiftUI native macOS Universal app (${APP_NAME} v${APP_VERSION}, target macOS 13.0+)..."
    if build_arch x86_64 release; then
        build_arch arm64 release
        lipo -create -output "${MACOS_DIR}/${EXEC_NAME}" \
            "${MACOS_DIR}/${EXEC_NAME}_arm64" \
            "${MACOS_DIR}/${EXEC_NAME}_x86_64"
        rm -f "${MACOS_DIR}/${EXEC_NAME}_arm64" "${MACOS_DIR}/${EXEC_NAME}_x86_64"
        echo "✅ Built Universal Binary (arm64 + x86_64, minos 13.0)"
    else
        echo "⚠️  x86_64 build failed; packaging arm64 only."
        build_arch arm64 release
        mv -f "${MACOS_DIR}/${EXEC_NAME}_arm64" "${MACOS_DIR}/${EXEC_NAME}"
        echo "✅ Built arm64 Binary (minos 13.0)"
    fi
fi

# Ghostty 的 shell 集成脚本与 terminfo 在资源包里，GhosttyTerminal 会先在 Contents/Resources 下查找它
rm -rf "${RESOURCES_DIR:?}/${GHOSTTY_BUNDLE_NAME}"
cp -R "${BIN_DIR}/${GHOSTTY_BUNDLE_NAME}" "${RESOURCES_DIR}/${GHOSTTY_BUNDLE_NAME}"

# 4. 本地签名并可选打包 / 安装
# 有固定的本机代码签名证书时用它签名：钥匙串按证书而不是每次构建的 CDHash 记住授权，重编后不再弹窗。
# 钥匙串助理建的自签名证书默认不受信任，不会出现在 `find-identity -v` 里，但 codesign 照样能用，所以这里不加 -v。
xattr -cr "${BUNDLE_DIR}" 2>/dev/null || true
SIGN_IDENTITY="${EPOCHDESK_CODESIGN_IDENTITY:-${EASYCOLAB_CODESIGN_IDENTITY:-EpochDesk Dev}}"
if ! security find-identity -p codesigning 2>/dev/null | grep -Fq "\"${SIGN_IDENTITY}\""; then
    if [ -z "${EPOCHDESK_CODESIGN_IDENTITY}" ] && security find-identity -p codesigning 2>/dev/null | grep -Fq "\"EasyColab Dev\""; then
        SIGN_IDENTITY="EasyColab Dev"
    fi
fi
if security find-identity -p codesigning 2>/dev/null | grep -Fq "\"${SIGN_IDENTITY}\""; then
    echo "🔐 Signing with certificate: ${SIGN_IDENTITY}"
    codesign --force --deep --sign "${SIGN_IDENTITY}" "${BUNDLE_DIR}"
else
    echo "ℹ️  Code signing certificate '${SIGN_IDENTITY}' not found; using ad-hoc signing."
    echo "   Each rebuild will ask for keychain access again. Create a 'Code Signing' certificate named"
    echo "   'EpochDesk Dev' in Keychain Access, or set EPOCHDESK_CODESIGN_IDENTITY to an existing one."
    codesign --force --deep --sign - "${BUNDLE_DIR}"
fi
touch "${BUNDLE_DIR}"

echo "✅ Successfully built: ${BUNDLE_DIR}"

if [ "${DEV_MODE}" -eq 0 ]; then
    ZIP_PATH="${PROJECT_ROOT}/EpochDesk-macOS.zip"
    rm -f "${ZIP_PATH}"
    ditto -c -k --sequesterRsrc --keepParent "${BUNDLE_DIR}" "${ZIP_PATH}"
    echo "✅ Successfully packaged: ${ZIP_PATH}"
fi

if [ "${INSTALL_APP}" -eq 1 ]; then
    rm -rf "/Applications/${APP_NAME}.app"
    ditto "${BUNDLE_DIR}" "/Applications/${APP_NAME}.app"
    echo "✅ Installed to: /Applications/${APP_NAME}.app"
fi

if [ "${RUN_APP}" -eq 1 ]; then
    if [ "${INSTALL_APP}" -eq 1 ]; then
        open -a "/Applications/${APP_NAME}.app"
    else
        open "${BUNDLE_DIR}"
    fi
fi
