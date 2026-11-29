import SwiftUI
import TranscriptCore

/// One measured check shown in the Viewer's own check window: what was measured, whether it held,
/// and the numbers behind it.
struct ViewerCheck: Identifiable, Equatable {
    let name: String
    let ok: Bool
    let detail: String
    var id: String { "\(name)|\(detail)" }
}

/// Runs every capability check inside the app, so the five features are verified in the Viewer
/// itself and not only by a command's exit status (user, 2026-11-29).
@MainActor
final class ViewerCheckModel: ObservableObject {
    @Published private(set) var checks: [ViewerCheck] = []
    @Published private(set) var isRunning = false

    /// The line under the button: how many items were measured and how many failed.
    static func summary(_ checks: [ViewerCheck]) -> String {
        guard !checks.isEmpty else { return "未実行" }
        let failures = checks.filter { !$0.ok }.count
        return failures == 0
            ? "すべて PASS（\(checks.count) 項目）"
            : "FAIL \(failures) / \(checks.count) 項目"
    }

    var summary: String { Self.summary(checks) }
    var failures: Int { checks.filter { !$0.ok }.count }

    /// Every check in turn: the sound-effect library and placements, the waveform's default zoom
    /// and mouse precision, playback's scheduled sounds and beds, and the group's own bed measured
    /// in an exported movie. Each line appears as it is measured.
    func run() async {
        guard !isRunning else { return }
        isRunning = true
        checks = []
        let collect: (String, Bool, String) -> Void = { [weak self] name, ok, detail in
            self?.checks.append(ViewerCheck(name: name, ok: ok, detail: detail))
        }
        let root =
            SelfCheck.seRoot() ?? URL(fileURLWithPath: "/nonexistent/" + SELibrary.folderName)
        _ = await SelfCheck.seCheck(root: root, report: collect)
        _ = SelfCheck.waveformCheck(report: collect)
        _ = SelfCheck.playbackCheck(report: collect)
        _ = await SelfCheck.groupBGMAudioCheck(report: collect)
        isRunning = false
    }
}

/// The check window: one row per measured item, its PASS/FAIL, and the numbers behind it.
struct ViewerCheckView: View {
    static let windowID = "viewer-checks"
    @StateObject private var model = ViewerCheckModel()

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                Button("検査を実行") { Task { await model.run() } }
                    .disabled(model.isRunning)
                if model.isRunning { ProgressView().controlSize(.small) }
                Spacer()
                Text(model.summary)
                    .font(.system(.body, design: .monospaced))
                    .foregroundStyle(model.failures == 0 ? Color.secondary : Color.red)
            }
            List(model.checks) { check in
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(check.ok ? "PASS" : "FAIL")
                        .font(.system(.body, design: .monospaced))
                        .foregroundStyle(check.ok ? Color.green : Color.red)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(check.name)
                        Text(check.detail)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .textSelection(.enabled)
                    }
                }
            }
            .listStyle(.inset)
            if model.checks.isEmpty && !model.isRunning {
                Text("検査を実行すると、各機能の実測値がここに並びます。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
        .padding(12)
        .frame(minWidth: 680, minHeight: 460)
    }
}
