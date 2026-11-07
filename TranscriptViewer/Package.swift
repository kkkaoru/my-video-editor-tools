// swift-tools-version: 6.2

import PackageDescription

let package = Package(
    name: "TranscriptViewer",
    platforms: [.macOS(.v15)],
    products: [
        .library(name: "TranscriptCore", targets: ["TranscriptCore"]),
        .executable(name: "TranscriptViewer", targets: ["TranscriptViewer"]),
        .executable(name: "transcript-check", targets: ["TranscriptCheck"]),
        .executable(name: "transcript-summary", targets: ["TranscriptSummaryCLI"]),
    ],
    dependencies: [
        .package(url: "https://github.com/nalexn/ViewInspector", exact: "0.10.5"),
        // The style-20 caption renderer the pipeline burns with, drawn live over deliveries.
        .package(path: "../native/caption-render"),
    ],
    targets: [
        .target(
            name: "TranscriptCore",
            dependencies: [.product(name: "CaptionRender", package: "caption-render")]),
        .target(name: "TranscriptSummaries", dependencies: ["TranscriptCore"]),
        .executableTarget(
            name: "TranscriptViewer",
            dependencies: [
                "TranscriptCore", "TranscriptSummaries",
                .product(name: "CaptionRender", package: "caption-render"),
            ]),
        .executableTarget(name: "TranscriptSummaryCLI", dependencies: ["TranscriptSummaries"]),
        .executableTarget(
            name: "TranscriptCheck", dependencies: ["TranscriptCore", "TranscriptSummaries"]),
        .testTarget(
            name: "TranscriptCoreTests",
            dependencies: [
                "TranscriptCore", "TranscriptViewer", "TranscriptSummaries",
                .product(name: "CaptionRender", package: "caption-render"),
                .product(name: "ViewInspector", package: "ViewInspector"),
            ]),
    ]
)
