import Foundation

/// `--self-check-intake`: the 無音カット choice must be offered by the 動画 window, persisted, and
/// carried into the command the TikTok intake runs. A model flag with no control, or a choice that
/// never reaches the script, is what lets the silent cut silently return to its default
/// (user, 2026-12-02).
extension SelfCheck {
    @MainActor
    static func intakeOptionCheck() -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        var failures = 0
        func report(_ name: String, _ ok: Bool, _ detail: String) {
            if !ok { failures += 1 }
            print("self-check-intake \(ok ? "PASS" : "FAIL") \(name) \(detail)")
        }
        // An unseen window keeps the pipeline's own behaviour: the silent cut is on.
        let suite = "TranscriptViewer.self-check-intake"
        let store = UserDefaults(suiteName: suite)
        store?.removePersistentDomain(forName: suite)
        let model = VideoIntakeModel(checkout: nil, defaults: store)
        report("intake-silence-cut-default", model.silenceCut, "default=\(model.silenceCut)")
        // Choosing off is kept between launches and reaches the command the TikTok intake runs.
        model.silenceCut = false
        let persisted = store?.object(forKey: VideoIntakeModel.silenceCutKey) as? Bool
        let off = model.sessionOptions
        report(
            "intake-silence-cut-off",
            persisted == false && off.contains("--silence-cut off"),
            "persisted=\(String(describing: persisted)) options=\(off)")
        model.silenceCut = true
        let on = model.sessionOptions
        report(
            "intake-silence-cut-on",
            store?.object(forKey: VideoIntakeModel.silenceCutKey) as? Bool == true
                && on.contains("--silence-cut on"),
            "options=\(on)")
        store?.removePersistentDomain(forName: suite)
        // The window must offer the choice: a flag nobody can see is not an option.
        let view = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .appending(path: "VideoIntakeView.swift")
        let viewText = (try? String(contentsOf: view, encoding: .utf8)) ?? ""
        report(
            "intake-silence-cut-visible",
            viewText.contains("Toggle(\"無音カットを入れる\", isOn: $model.silenceCut)"),
            "file=\(view.lastPathComponent) bytes=\(viewText.count)")
        // The script has to accept the flag, or the session choice dies at the boundary.
        let script =
            URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .appending(path: "scripts/tiktok-requests.sh")
        let scriptText = (try? String(contentsOf: script, encoding: .utf8)) ?? ""
        report(
            "intake-silence-cut-passthrough",
            scriptText.contains("--silence-cut"),
            "file=\(script.lastPathComponent) bytes=\(scriptText.count)")
        print("self-check-intake \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }
}
