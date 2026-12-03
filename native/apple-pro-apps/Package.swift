// swift-tools-version: 6.2
import PackageDescription

let package = Package(
  name: "AppleProApps",
  platforms: [.macOS(.v15)],
  products: [.executable(name: "apple-pro-apps", targets: ["AppleProApps"])],
  dependencies: [
    .package(url: "https://github.com/modelcontextprotocol/swift-sdk.git", exact: "0.12.1"),
    .package(url: "https://github.com/argmaxinc/argmax-oss-swift.git", exact: "1.1.0"),
    .package(path: "../caption-render"),
  ],
  targets: [
    .target(
      name: "ProAppsCore",
      dependencies: [
        .product(name: "WhisperKit", package: "argmax-oss-swift"),
        .product(name: "CaptionRender", package: "caption-render"),
      ]),
    .executableTarget(
      name: "AppleProApps",
      dependencies: ["ProAppsCore", .product(name: "MCP", package: "swift-sdk")]
    ),
    .executableTarget(name: "font-identity-probe", path: "Sources/FontIdentityProbe"),
    .testTarget(name: "FontIdentityProbeTests", dependencies: ["font-identity-probe"]),
    .executableTarget(
      name: "caption-alpha-render", dependencies: ["ProAppsCore"],
      path: "Sources/CaptionAlphaRender"),
    .executableTarget(name: "audio-clock-probe", path: "Sources/AudioClockProbe"),
    .testTarget(name: "AudioClockProbeTests", dependencies: ["audio-clock-probe"]),
    .executableTarget(name: "foreground-matte", path: "Sources/ForegroundMatte"),
    .testTarget(name: "ForegroundMatteTests", dependencies: ["foreground-matte"]),
    .executableTarget(name: "source-picture", path: "Sources/PictureArea"),
    .testTarget(name: "PictureAreaTests", dependencies: ["source-picture"]),
    .executableTarget(
      name: "audio-encoding-capabilities", path: "Sources/AudioEncodingCapabilities"),
    .testTarget(
      name: "AudioEncodingCapabilitiesTests", dependencies: ["audio-encoding-capabilities"]),
    // Synthetic accessibility fixture used only by native UI backend tests.
    .executableTarget(name: "apple-pro-apps-ui-fixture", path: "Tests/UIFixture"),
    .testTarget(
      name: "ProAppsCoreTests",
      dependencies: ["ProAppsCore", .product(name: "CaptionRender", package: "caption-render")]),
    .testTarget(
      name: "ProAppsNativeTests",
      dependencies: ["ProAppsCore", .product(name: "CaptionRender", package: "caption-render")],
      resources: [.copy("Fixtures")]),
    .testTarget(
      name: "AppleProAppsTests",
      dependencies: ["AppleProApps", "ProAppsCore", .product(name: "MCP", package: "swift-sdk")]
    ),
  ],
  swiftLanguageModes: [.v6]
)
