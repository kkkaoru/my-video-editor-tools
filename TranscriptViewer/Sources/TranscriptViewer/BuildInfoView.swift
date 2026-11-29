import AppKit
import SwiftUI

/// The running build, shown in its own window and copyable: the linker UUID, when the binary was
/// written and the checkout's commit, so a person and an agent read the same one line
/// (user, 2026-11-30).
/// Closes the ビルド window after an update. The installer writes the marker before relaunch;
/// the new process dismisses that window and reports whether it is gone and which build is
/// running (user, 2026-11-30).
enum BuildWindowUpdate {
    static let titles = ["Build", "ビルド"]
    static let markerName = ".close-build-window"
    static let statusName = ".build-window-status"

    static func isBuildWindow(_ title: String) -> Bool {
        titles.contains(title)
    }

    static func markerURL(beside bundle: URL = Bundle.main.bundleURL) -> URL {
        bundle.deletingLastPathComponent().appending(path: markerName)
    }

    static func statusURL(beside bundle: URL = Bundle.main.bundleURL) -> URL {
        bundle.deletingLastPathComponent().appending(path: statusName)
    }

    static func requested(
        fileManager: FileManager = .default, beside bundle: URL = Bundle.main.bundleURL
    ) -> Bool {
        fileManager.fileExists(atPath: markerURL(beside: bundle).path(percentEncoded: false))
    }

    static func stillOpen(_ titles: [String]) -> Bool {
        titles.contains(where: isBuildWindow)
    }

    /// Dismisses the build window when an update asked for it, then writes `closed` or `open`
    /// plus this process's build id.
    @MainActor
    static func closeIfRequested(dismiss: @escaping (String) -> Void) {
        guard requested() else { return }
        dismiss(BuildInfoView.windowID)
        closeVisible()
        try? FileManager.default.removeItem(at: markerURL())
        let status = statusURL()
        let id = BuildInfo.current().id
        // SwiftUI removes the window on a later turn. Report only a window that is still visible.
        reportWhenSettled(attempts: 12, status: status, id: id, dismiss: dismiss)
    }

    @MainActor
    private static func closeVisible() {
        for window in NSApp.windows where isBuildWindow(window.title) && window.isVisible {
            window.orderOut(nil)
            window.close()
        }
    }

    @MainActor
    private static func reportWhenSettled(
        attempts: Int, status: URL, id: String, dismiss: @escaping (String) -> Void
    ) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
            if visible(), attempts > 0 {
                dismiss(BuildInfoView.windowID)
                closeVisible()
                reportWhenSettled(
                    attempts: attempts - 1, status: status, id: id, dismiss: dismiss)
                return
            }
            let line = "\(visible() ? "open" : "closed") \(id)\n"
            try? Data(line.utf8).write(to: status, options: .atomic)
        }
    }

    @MainActor
    private static func visible() -> Bool {
        NSApp.windows.contains { isBuildWindow($0.title) && $0.isVisible }
    }
}

/// Dismisses the ビルド window once, when the installer left the update marker.
struct BuildWindowLaunchCloser: View {
    @Environment(\.dismissWindow) private var dismissWindow

    var body: some View {
        Color.clear
            .frame(width: 0, height: 0)
            .onAppear {
                BuildWindowUpdate.closeIfRequested { dismissWindow(id: $0) }
            }
    }
}

struct BuildInfoView: View {
    static let windowID = "build-info"

    /// Read once per window: the process cannot be relinked while it runs.
    private let build = BuildInfo.current()
    @State private var copied = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("ビルド").font(.headline)
            Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 6) {
                GridRow {
                    Text("ビルドID").foregroundStyle(.secondary)
                    Text(build.uuid).font(.body.monospaced()).textSelection(.enabled)
                }
                GridRow {
                    Text("ビルド時刻").foregroundStyle(.secondary)
                    Text(build.built).font(.body.monospaced()).textSelection(.enabled)
                }
                GridRow {
                    Text("コミット").foregroundStyle(.secondary)
                    Text(build.commit).font(.body.monospaced()).textSelection(.enabled)
                }
            }
            .font(.callout)
            HStack {
                Button(copied ? "コピーしました" : "IDをコピー") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(build.id, forType: .string)
                    copied = true
                }
                .accessibilityLabel("ビルドIDをコピー")
                Spacer()
                Text("CLI: TranscriptViewer --build-id")
                    .font(.caption.monospaced())
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }
        }
        .padding(16)
        .frame(minWidth: 420, alignment: .leading)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("ビルド情報")
    }
}
