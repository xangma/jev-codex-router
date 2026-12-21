// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "ClefShadow",
    platforms: [.macOS(.v15)],
    dependencies: [
        .package(url: "https://github.com/FluidInference/FluidUse.git",
                 revision: "b51f7adfbade197f0a9c802e34ba8a98cd4ecbc9")
    ],
    targets: [
        .executableTarget(name: "ClefShadow", dependencies: [
            .product(name: "FluidUse", package: "FluidUse")
        ])
    ],
    swiftLanguageModes: [.v5]
)
