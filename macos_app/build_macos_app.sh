#!/bin/bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

DEV_MODE=0
RELEASE_MODE=0
INSTALL_APP=0
RUN_APP=0
for arg in "$@"; do
    case "$arg" in
        --dev) DEV_MODE=1 ;;
        --release) RELEASE_MODE=1 ;;
        --install) INSTALL_APP=1 ;;
        --run) RUN_APP=1 ;;
        --help|-h)
            echo "Usage: bash macos_app/build_macos_app.sh [--dev | --release] [--install] [--run]"
            echo "  --dev      Fast native arm64-only debug build (skips x86_64, existing icon regen, and zip)"
            echo "  --release  Clean distributable Universal release build with ad-hoc signing, versioned zip, SHA256, and signature check"
            echo "  --install  Install built EpochDesk.app into /Applications/EpochDesk.app"
            echo "  --run      Launch EpochDesk.app after building"
            exit 0
            ;;
    esac
done
if [ "${RELEASE_MODE}" -eq 1 ]; then
    DEV_MODE=0
fi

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
for res_file in "VERSION" "app.py" "runtime_auth.py" "model_hub.py" "colab_bridge.py" "local_gateway.py" "epochdesk_mcp.py" "research_server.py" "research_sync.py" "live_probe.py" "research_sdk.py" "ssh_bridge.py" "machine_monitor.py" "mesh_transport.py" "mesh_federation.py" "mesh_gateway.py" "requirements.txt" "GETTING_STARTED.md" "GETTING_STARTED_CN.md"; do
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

func rgba(_ r: CGFloat, _ g: CGFloat, _ b: CGFloat, _ a: CGFloat = 1.0) -> CGColor {
    CGColor(colorSpace: CGColorSpaceCreateDeviceRGB(), components: [r / 255.0, g / 255.0, b / 255.0, a])!
}

func drawIcon(_ size: Int, _ path: String) {
    let s = CGFloat(size)
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: size, pixelsHigh: size,
        bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
        colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)!
    let c = NSGraphicsContext.current!.cgContext
    let scale = s / 1024.0
    c.scaleBy(x: scale, y: scale)
    c.translateBy(x: 0, y: 1024)
    c.scaleBy(x: 1, y: -1)
    c.setAllowsAntialiasing(true)
    c.setShouldAntialias(true)

    let tile = CGRect(x: 92, y: 92, width: 840, height: 840)
    let outerPath = CGPath(roundedRect: tile, cornerWidth: 194, cornerHeight: 194, transform: nil)

    // Matte obsidian squircle with subtle macOS HIG elevation shadow
    c.saveGState()
    c.setShadow(offset: CGSize(width: 0, height: -14 * scale), blur: 28 * scale, color: rgba(0, 0, 0, 0.32))
    c.addPath(outerPath)
    c.setFillColor(rgba(15, 18, 22))
    c.fillPath()
    c.restoreGState()

    // Crisp hairline edge for clean dark-mode dock separation
    c.addPath(CGPath(roundedRect: tile.insetBy(dx: 1, dy: 1), cornerWidth: 193, cornerHeight: 193, transform: nil))
    c.setStrokeColor(rgba(255, 255, 255, 0.11))
    c.setLineWidth(2)
    c.strokePath()

    // Smooth exponential convergence trajectory connecting diagonal Epoch nodes
    let emerald = rgba(16, 185, 129)
    let ivory = rgba(244, 244, 241)
    let curve = CGMutablePath()
    curve.move(to: CGPoint(x: 308, y: 308))
    curve.addQuadCurve(to: CGPoint(x: 716, y: 716), control: CGPoint(x: 470, y: 546))
    c.addPath(curve)
    c.setStrokeColor(emerald)
    c.setLineWidth(28)
    c.setLineCap(.round)
    c.strokePath()

    // 3x3 Dot-Matrix E (8 precision nodes: 5 off-white + 3 emerald trajectory nodes)
    let coords: [CGFloat] = [308, 512, 716]
    let dots: [(Int, Int, Bool)] = [
        (0, 0, true),  (1, 0, false), (2, 0, false),
        (0, 1, false), (1, 1, true),
        (0, 2, false), (1, 2, false), (2, 2, true)
    ]
    for (col, row, isActive) in dots {
        let r: CGFloat = isActive ? 64 : 58
        let cx = coords[col]
        let cy = coords[row]
        c.setFillColor(isActive ? emerald : ivory)
        c.fillEllipse(in: CGRect(x: cx - r, y: cy - r, width: r * 2, height: r * 2))
    }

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

ARCH_LABEL="${HOST_ARCH}"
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
        ARCH_LABEL="universal"
        echo "✅ Built Universal Binary (arm64 + x86_64, minos 13.0)"
    else
        echo "⚠️  x86_64 build failed; packaging arm64 only."
        build_arch arm64 release
        mv -f "${MACOS_DIR}/${EXEC_NAME}_arm64" "${MACOS_DIR}/${EXEC_NAME}"
        ARCH_LABEL="arm64"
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
if [ "${RELEASE_MODE}" -eq 1 ]; then
    # Distributable release builds default to ad-hoc signing so personal dev cert names
    # do not leak into public archives; set EPOCHDESK_CODESIGN_IDENTITY for Developer ID.
    SIGN_IDENTITY="${EPOCHDESK_CODESIGN_IDENTITY:--}"
    if [ "${SIGN_IDENTITY}" = "-" ]; then
        echo "🔐 [--release] Signing with ad-hoc identity (-)"
        codesign --force --deep --sign - "${BUNDLE_DIR}"
    else
        echo "🔐 [--release] Signing with certificate: ${SIGN_IDENTITY}"
        codesign --force --deep --options runtime --sign "${SIGN_IDENTITY}" "${BUNDLE_DIR}"
    fi
else
    SIGN_IDENTITY="${EPOCHDESK_CODESIGN_IDENTITY:-EpochDesk Dev}"
    if security find-identity -p codesigning 2>/dev/null | grep -Fq "\"${SIGN_IDENTITY}\""; then
        echo "🔐 Signing with certificate: ${SIGN_IDENTITY}"
        codesign --force --deep --sign "${SIGN_IDENTITY}" "${BUNDLE_DIR}"
    else
        echo "ℹ️  Code signing certificate '${SIGN_IDENTITY}' not found; using ad-hoc signing."
        echo "   Each rebuild will ask for keychain access again. Create a 'Code Signing' certificate named"
        echo "   'EpochDesk Dev' in Keychain Access, or set EPOCHDESK_CODESIGN_IDENTITY to an existing one."
        codesign --force --deep --sign - "${BUNDLE_DIR}"
    fi
fi
touch "${BUNDLE_DIR}"

echo "✅ Successfully built: ${BUNDLE_DIR}"

if [ "${DEV_MODE}" -eq 0 ]; then
    if [ "${RELEASE_MODE}" -eq 1 ]; then
        ZIP_NAME="${APP_NAME}-v${APP_VERSION}-macOS-${ARCH_LABEL}.zip"
    else
        ZIP_NAME="${APP_NAME}-macOS.zip"
    fi
    ZIP_PATH="${PROJECT_ROOT}/${ZIP_NAME}"
    rm -f "${ZIP_PATH}" "${ZIP_PATH}.sha256"
    # Leave out xattrs: --sequesterRsrc adds a __MACOSX folder, and inline ._ files
    # break the code signature when the zip is extracted with unzip.
    ditto -c -k --norsrc --noextattr --keepParent "${BUNDLE_DIR}" "${ZIP_PATH}"
    echo "✅ Successfully packaged: ${ZIP_PATH}"

    if [ "${RELEASE_MODE}" -eq 1 ]; then
        (cd "${PROJECT_ROOT}" && shasum -a 256 "${ZIP_NAME}" > "${ZIP_NAME}.sha256")
        echo "✅ Generated checksum: ${ZIP_PATH}.sha256"
        cat "${ZIP_PATH}.sha256"

        VERIFY_TMP="$(mktemp -d)"
        trap 'rm -rf "${VERIFY_TMP}"' EXIT
        unzip -q "${ZIP_PATH}" -d "${VERIFY_TMP}"
        codesign --verify --deep --strict "${VERIFY_TMP}/${APP_NAME}.app"
        echo "✅ Verified extracted release zip signature (codesign --verify --deep --strict)"
        rm -rf "${VERIFY_TMP}"
        trap - EXIT
    fi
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
