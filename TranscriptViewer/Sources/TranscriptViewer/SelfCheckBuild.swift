import AppKit
import SwiftUI

/// `--self-check-build`: the build a person reads in the app's own ビルド window is the same one
/// line `--build-id` prints for an agent, and it names this binary rather than `unknown`
/// (user, 2026-11-30).
extension SelfCheck {
    @MainActor
    static func buildCheck() -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        var failures = 0
        func report(_ name: String, _ ok: Bool, _ detail: String) {
            if !ok { failures += 1 }
            print("self-check-build \(ok ? "PASS" : "FAIL") \(name) \(detail)")
        }
        let build = BuildInfo.current()
        report("uuid", build.uuid != "unknown", "uuid=\(build.uuid)")
        report("built", build.built != "unknown", "built=\(build.built)")
        report(
            "commit", build.commit != "no-git" && build.commit != "no-commit",
            "commit=\(build.commit)")
        // The window the ビルド button opens, laid out off screen: its text is the same values.
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 520, height: 240),
            styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = NSHostingView(rootView: BuildInfoView())
        window.layoutIfNeeded()
        window.contentView?.layoutSubtreeIfNeeded()
        let shown = DebugCapture.report(window).elements.map { "\($0.label)|\($0.value)" }
        report(
            "window-uuid", shown.contains { $0.contains(build.uuid) }, "elements=\(shown.count)")
        report("window-built", shown.contains { $0.contains(build.built) }, "")
        report("window-commit", shown.contains { $0.contains(build.commit) }, "")
        report("window-cli", shown.contains { $0.contains("--build-id") }, "")
        report(
            "update-closes-build",
            BuildWindowUpdate.isBuildWindow("Build")
                && BuildWindowUpdate.isBuildWindow("ビルド")
                && !BuildWindowUpdate.isBuildWindow("BGM")
                && BuildWindowUpdate.stillOpen(["Build"])
                && !BuildWindowUpdate.stillOpen(["BGM", "Video"]),
            "")
        print("self-check-build \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }
}
