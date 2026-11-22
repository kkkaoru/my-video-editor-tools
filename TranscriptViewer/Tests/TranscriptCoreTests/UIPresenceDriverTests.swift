import Foundation
import SwiftUI
import Testing
import TranscriptCore
import ViewInspector

@testable import TranscriptViewer

/// Debug driver, not a suite member: with `TV_UI_PROBE` set to a delivery, it renders the app's
/// 切り抜き and 書き出し panels for that movie and prints the text each one shows, so a report
/// that the UI is nowhere to be seen can be measured instead of guessed. Unset it is skipped.
@MainActor
struct UIPresenceDriverTests {
    @Test(.enabled(if: ProcessInfo.processInfo.environment["TV_UI_PROBE"] != nil))
    func printsTheTextEachPanelShows() async throws {
        let movie = URL(
            fileURLWithPath: try #require(ProcessInfo.processInfo.environment["TV_UI_PROBE"]))
        let srt = movie.deletingPathExtension().appendingPathExtension("srt")
        let cues = (try? TranscriptSRT.cues(contentsOf: srt)) ?? []
        let session = PlaybackSession()
        defer {
            session.player.pause()
            session.stopObserving()
        }
        session.videos = [
            VideoTranscript(
                title: movie.lastPathComponent, movieURL: movie, transcriptURL: srt, cues: cues)
        ]
        session.selectedVideoID = movie
        session.openSelection()
        print(
            "movie \(movie.lastPathComponent) cues \(cues.count)"
                + " groups \(LoopClipFiles.savedGroups(of: movie).count)"
                + " clips \(session.clips.clips.count)")
        // The crop switch appears once the movie's frame size is known: it is read off the movie
        // after it opens (user, 2026-11-21).
        for _ in 0..<100 where session.export.frameSize == nil {
            try await Task.sleep(for: .milliseconds(50))
        }
        print(
            "  crop available: \(session.export.cropAvailable)"
                + " frame \(session.export.frameSize.map { "\($0.width)x\($0.height)" } ?? "nil")")
        for tab in [DetailTab.clips, DetailTab.export] {
            session.detailTab = tab
            let view = try TranscriptRootView(session: session).inspect()
            let texts = view.findAll(ViewType.Text.self).compactMap { try? $0.string() }
            print("tab \(tab): \(texts.joined(separator: " | "))")
            for label in [
                "この区間をループ", "次の区間へ", "この区間で停止", "グループを選ぶ",
                "他の動画のグループをリンク…", "切り抜きを再計算",
                // The crop of a landscape movie, adjusted on the player (user, 2026-11-21).
                "クロップ", "クロップ範囲…",
            ] {
                let found =
                    (try? view.find(text: label)) != nil || (try? view.find(button: label)) != nil
                print("  \(label): \(found)")
            }
        }
        // The editor bar opens over the player and keeps the movie playing: its own controls.
        // The window is set in memory, not through setCrop, so the probe writes no sidecar beside
        // the movie; the width slider only exists once a window does (user, 2026-11-21).
        session.detailTab = .export
        if let frame = session.export.frameSize {
            session.export.crop = CropWindow.centered(width: frame.width, height: frame.height)
        }
        session.export.showsCropEditor = true
        let editing = try TranscriptRootView(session: session).inspect()
        for label in ["クロップ幅", "中央に戻す", "完了"] {
            let found =
                (try? editing.find(text: label)) != nil
                || (try? editing.find(button: label)) != nil
            print("  editor \(label): \(found)")
        }
    }
}
