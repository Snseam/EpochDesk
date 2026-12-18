// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "EpochDesk",
    platforms: [.macOS(.v13)],
    dependencies: [
        .package(url: "https://github.com/Lakr233/libghostty-spm.git", exact: "2.2.2026121401"),
    ],
    targets: [
        .executableTarget(
            name: "EpochDesk",
            dependencies: [.product(name: "GhosttyTerminal", package: "libghostty-spm")],
            path: ".",
            exclude: ["build_macos_app.sh"],
            sources: ["EpochDeskApp.swift", "Sources"]
        ),
    ],
    swiftLanguageModes: [.v5]
)
