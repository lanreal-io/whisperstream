// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "WhisperstreamAsrBridge",
    platforms: [.macOS(.v14)],
    products: [.library(name: "WhisperstreamAsrBridge", type: .static,
                        targets: ["WhisperstreamAsrBridge"])],
    dependencies: [.package(url: "https://github.com/FluidInference/FluidAudio.git",
        revision: "c95fd7a2b744a70d6c58631093d5b6f8eabc81cd", traits: ["Diarizer"])],
    targets: [.target(name: "WhisperstreamAsrBridge",
        dependencies: [.product(name: "FluidAudio", package: "FluidAudio")],
        path: "swift")],
    swiftLanguageModes: [.v5]
)
