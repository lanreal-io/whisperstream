// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "WhisperstreamAsrBridge",
    platforms: [.macOS(.v14)],
    products: [.library(name: "WhisperstreamAsrBridge", type: .static,
                        targets: ["WhisperstreamAsrBridge"])],
    dependencies: [.package(url: "https://github.com/FluidInference/FluidAudio.git",
        revision: "c8b41f98eae668794dd0083bbe028fe7e6585051", traits: ["Diarizer"])],
    targets: [.target(name: "WhisperstreamAsrBridge",
        dependencies: [.product(name: "FluidAudio", package: "FluidAudio")],
        path: "swift")],
    swiftLanguageModes: [.v5]
)
