// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "WhisperstreamAsrBridge",
    platforms: [.macOS(.v14)],
    products: [.library(name: "WhisperstreamAsrBridge", type: .static,
                        targets: ["WhisperstreamAsrBridge"])],
    dependencies: [.package(url: "https://github.com/FluidInference/FluidAudio.git",
        revision: "21da845be254c736aa7f02e68e0b5e129f8deb6f", traits: ["Diarizer"])],
    targets: [.target(name: "WhisperstreamAsrBridge",
        dependencies: [.product(name: "FluidAudio", package: "FluidAudio")],
        path: "swift")],
    swiftLanguageModes: [.v5]
)
