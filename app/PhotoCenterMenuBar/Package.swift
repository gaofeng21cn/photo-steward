// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "PhotoCenterMenuBar",
    platforms: [.macOS(.v13)],
    products: [
        .executable(name: "PhotoCenterMenuBar", targets: ["PhotoCenterMenuBar"]),
        .executable(name: "photo-steward-photokit", targets: ["PhotoStewardPhotoKit"])
    ],
    dependencies: [
        .package(url: "https://github.com/sparkle-project/Sparkle", from: "2.10.1"),
        .package(url: "https://github.com/gaofeng21cn/opl-menubar-kit", from: "0.10.1")
    ],
    targets: [
        .executableTarget(
            name: "PhotoCenterMenuBar",
            dependencies: [
                .product(name: "Sparkle", package: "Sparkle"),
                .product(name: "OPLMacMenuBarKit", package: "opl-menubar-kit")
            ],
            linkerSettings: [
                .unsafeFlags([
                    "-Xlinker", "-rpath", "-Xlinker", "@executable_path/../Frameworks",
                ])
            ]
        ),
        .executableTarget(
            name: "PhotoStewardPhotoKit",
            dependencies: [],
            exclude: ["Info.plist"],
            linkerSettings: [
                .unsafeFlags([
                    "-Xlinker", "-sectcreate",
                    "-Xlinker", "__TEXT",
                    "-Xlinker", "__info_plist",
                    "-Xlinker", "Sources/PhotoStewardPhotoKit/Info.plist",
                ])
            ]
        )
    ]
)
