import AVFoundation
import AppKit
import CaptionRender
import Foundation
import TranscriptCore

/// Where the pinned export bar was last laid out, in screen coordinates: the app's own
/// `--self-check-layout` reads it to prove the bar stays inside the window at every height. Nil
/// in normal use, so nothing is recorded unless a check asks.
@MainActor
enum LayoutProbe {
    /// The detail column's frame, in the same SwiftUI global space as the bar's.
    static var detail: CGRect?
    static var footer: CGRect?
}

/// Checks this bundle by playing through its own `PlaybackSession`: `--self-check-join MOVIE`
/// plays the delivery's saved groups in the export panel's 順に再生 order and reports every piece
/// and every range as the real time observer sees them, so a join that stops at the first movie,
/// a range that never advances and a bundle built from older sources are measured rather than
/// guessed. The exit status is 0 only when the whole order played.
@MainActor
enum SelfCheck {
    /// The movie `arguments` ask to check, if they ask for the join check at all.
    static func joinMovie(_ arguments: [String]) -> URL? {
        guard let flag = arguments.firstIndex(of: "--self-check-join") else { return nil }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        return path.isEmpty ? nil : URL(fileURLWithPath: path)
    }

    /// The movie, folder and optional group `arguments` ask to export-check, if they ask for it
    /// at all. Naming a group exports that group alone, which is how a delivery made from one
    /// group is written again without the other groups' ranges (user, 2026-11-21).
    static func exportMovie(_ arguments: [String]) -> (movie: URL, folder: URL, group: String?)? {
        guard let flag = arguments.firstIndex(of: "--self-check-export") else { return nil }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        let folder = arguments.indices.contains(flag + 2) ? arguments[flag + 2] : ""
        let group = arguments.indices.contains(flag + 3) ? arguments[flag + 3] : ""
        guard !path.isEmpty, !folder.isEmpty else { return nil }
        return (
            URL(fileURLWithPath: path), URL(fileURLWithPath: folder, isDirectory: true),
            group.isEmpty ? nil : group
        )
    }

    /// Writes `movie`'s saved groups in the export panel's 順に再生 order, with the BGM the app
    /// mixes, so the written audio is measured instead of guessed: `--self-check-export MOVIE
    /// FOLDER` exits 0 only when the whole join was written.
    static func exportCheck(movie: URL, folder: URL, group: String? = nil) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        let saved = LoopClipFiles.savedGroups(of: movie)
        let groups = group.map { name in saved.filter { $0.name == name } } ?? saved
        let pieces = ExportJoin.pieces(groups: groups, movie: movie)
        print(
            "self-check-export movie=\(movie.lastPathComponent) groups=\(groups.count) pieces=\(pieces.count)"
        )
        guard !pieces.isEmpty else {
            print("self-check-export FAIL no saved groups with ranges")
            return 2
        }
        guard let captions = (try? DeliveryCaptions.load(movie: movie)) ?? nil else {
            print("self-check-export FAIL the delivery's caption plan is unreadable")
            return 3
        }
        let own = pieces.filter { $0.movie == movie }.flatMap(\.ranges)
        let look = SavedCaptionLook.saved(for: movie)
        // The join's loop is fixed before it runs, so the written export records the loop its bed
        // wraps in: the export check reads it and holds the bed to it (user, 2026-11-21).
        let music = try? await VideoBGMModel.music(for: movie, ranges: own)?
            .fitted(seconds: ExportModel.joinSeconds(pieces))
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let output = folder.appending(
            path: movie.deletingPathExtension().lastPathComponent + "-join.mp4")
        try? FileManager.default.removeItem(at: output)
        let job = ExportJob(
            movie: movie, plan: captions.plan,
            ranges: own.map { CaptionExportRange(start: $0.start, end: $0.end) },
            fill: look?.fill(plan: captions.plan), shadow: look?.shadow,
            speakerFills: look?.speakerFills(plan: captions.plan) ?? [:], nameplate: nil,
            allowBurned: false, output: output, music: music)
        do {
            try await ExportModel.join(
                pieces, job: job, output: output, jingle: nil,
                progress: { _, _ in }, finish: {})
        } catch {
            print("self-check-export FAIL \(error)")
            return 4
        }
        print(
            "self-check-export wrote \(output.path) music=\(music?.file.lastPathComponent ?? "none") ranges=\(own.map { "\($0.start)-\($0.end)" }.joined(separator: ","))"
        )
        if let music {
            let mark = BGMMark(file: music.file.path(percentEncoded: false), loop: music.fit)
            try? JSONEncoder().encode(mark).write(to: LoopClipFiles.bgmMark(of: output))
        }
        print("self-check-export PASS")
        return 0
    }

    /// The `.bgm.json` the export check reads: the track mixed in and the loop its bed wraps in.
    private struct BGMMark: Codable {
        let file: String
        let loop: CaptionExportMusicFit?
    }

    /// Plays `movie`'s saved groups in the export panel's order and returns the exit status.
    static func join(movie: URL, session: PlaybackSession) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        let groups = LoopClipFiles.savedGroups(of: movie)
        let pieces = ExportJoin.pieces(groups: groups, movie: movie)
        print(
            "self-check-join movie=\(movie.lastPathComponent) groups=\(groups.count) pieces=\(pieces.count)"
        )
        guard !pieces.isEmpty else {
            print("self-check-join FAIL no saved groups with ranges")
            return 2
        }
        // The listed movies the order opens: a piece whose movie is not listed is skipped, which
        // is one of the ways 順に再生 stops early.
        var movies = [movie]
        for piece in pieces where !movies.contains(piece.movie) { movies.append(piece.movie) }
        session.videos = movies.map { url in
            VideoTranscript(
                title: url.deletingPathExtension().lastPathComponent, movieURL: url,
                transcriptURL: url, cues: [])
        }
        session.selectedVideoID = movie
        session.openSelection()
        guard await wait(30, { session.player.currentItem != nil }) else {
            print("self-check-join FAIL the first movie never opened")
            return 3
        }
        // The panel's 順に再生 plays from a player the user has already started.
        session.player.play()
        // The delivery's BGM must stay for the whole order, other movies' pieces included
        // (user, 2026-11-21).
        let bgm = session.videoBGM.key
        session.playJoin(pieces, restartBGM: true)

        // Every piece and range the order enters, in the order the observer advances them. A
        // blocking wait per piece cannot see this: a 7 s piece starts and ends inside the
        // previous piece's wait, which reads as "the order stopped at piece 0".
        var seen: [(piece: Int, range: Int, movie: Bool)] = []
        // The sidebar selection and the clip group panel belong to the delivery for the whole
        // order: only the player shows another movie's footage (user, 2026-11-21).
        var selectionMoved: URL?
        var groupLeft: URL?
        var bgmChanged: String?
        // The BGM's own position through the order: one track carried on, never moved back.
        var bgmFirst: Double?
        var bgmLast: Double?
        var bgmFirstAt: Date?
        var bgmBackTo: (from: Double, to: Double, piece: Int)?
        let deadline = Date().addingTimeInterval(300)
        var idle = 0.0
        while Date() < deadline, idle < 30 {
            if session.selectedVideoID != movie, selectionMoved == nil {
                selectionMoved = session.selectedVideoID
            }
            if session.export.movie != movie, groupLeft == nil { groupLeft = session.export.movie }
            if session.videoBGM.key != bgm, bgmChanged == nil {
                bgmChanged = session.videoBGM.key ?? "nil"
            }
            if let at = session.videoBGM.playingSeconds {
                if let before = bgmLast, at < before - 0.25, bgmBackTo == nil {
                    bgmBackTo = (before, at, session.joinPlaying?.piece ?? -1)
                }
                if bgmFirst == nil {
                    bgmFirst = at
                    bgmFirstAt = Date()
                }
                bgmLast = at
            }
            if let playing = session.joinPlaying, let range = session.joinRangeIndex {
                let now = (
                    piece: playing.piece, range: range,
                    movie: session.playingVideoID == pieces[playing.piece].movie
                )
                if seen.last.map({ $0 != now }) ?? true { seen.append(now) }
                idle = 0
            } else if session.joinPlaying == nil, !seen.isEmpty {
                break
            }
            guard (try? await Task.sleep(for: .milliseconds(50))) != nil else { break }
            idle += 0.05
        }

        var failures = 0
        var expected: [(piece: Int, range: Int)] = []
        for (index, piece) in pieces.enumerated() {
            for range in piece.ranges.indices { expected.append((index, range)) }
        }
        for (index, piece) in pieces.enumerated() {
            let played = seen.filter { $0.piece == index }
            let wanted = piece.ranges.count
            let ok = played.count == wanted && played.allSatisfy(\.movie)
            if !ok { failures += 1 }
            print(
                "piece \(index) movie=\(piece.movie.lastPathComponent) ranges=\(wanted)"
                    + " played=\(played.count) playerShows=\(played.allSatisfy(\.movie))"
                    + " verdict=\(ok ? "PASS" : "FAIL")")
        }
        if let moved = selectionMoved {
            failures += 1
            print(
                "self-check-join FAIL the sidebar selection moved to"
                    + " \(moved.lastPathComponent) during the order")
        }
        if let changed = bgmChanged {
            failures += 1
            print("self-check-join FAIL the BGM changed to \(changed) during the order")
        }
        if let back = bgmBackTo {
            failures += 1
            print(
                "self-check-join FAIL the BGM jumped back from \(back.from) s to \(back.to) s"
                    + " at piece \(back.piece)")
        }
        if let first = bgmFirst, let last = bgmLast, let started = bgmFirstAt {
            let progress = last - first
            let bgmElapsed = Date().timeIntervalSince(started)
            if abs(progress - bgmElapsed) > 1.5 {
                failures += 1
                print(
                    "self-check-join FAIL the BGM moved \(progress) s over \(bgmElapsed) s of"
                        + " the order")
            } else {
                print("bgm start=\(first) end=\(last) order=\(bgmElapsed) verdict=PASS")
            }
        }
        if let left = groupLeft {
            failures += 1
            print(
                "self-check-join FAIL the clip group panel left the delivery for"
                    + " \(left.lastPathComponent)")
        }
        let ran =
            seen.map { "\($0.piece)-\($0.range)" } == expected.map { "\($0.piece)-\($0.range)" }
        if !ran {
            failures += 1
            print(
                "self-check-join FAIL the order ran \(seen.map { "\($0.piece)-\($0.range)" })"
                    + " not \(expected.map { "\($0.piece)-\($0.range)" })"
                    + " \(Self.snapshot(session))")
        }
        if session.joinPlaying != nil {
            failures += 1
            print("self-check-join FAIL the order never finished \(Self.snapshot(session))")
        }
        print("self-check-join \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    /// Where the player and the order actually are, printed when a wait times out.
    private static func snapshot(_ session: PlaybackSession) -> String {
        let time = session.player.currentTime().seconds
        let status = session.player.currentItem.map { "\($0.status.rawValue)" } ?? "none"
        return "at=\(time) rate=\(session.player.rate) item=\(status)"
            + " piece=\(session.joinPlaying.map { "\($0.piece)" } ?? "nil")"
            + " range=\(session.joinRangeIndex.map { "\($0)" } ?? "nil")"
            + " playing=\(session.playingVideoID?.lastPathComponent ?? "nil")"
            + " selected=\(session.selectedVideo?.movieURL.lastPathComponent ?? "nil")"
            + " bgm=\(session.videoBGM.playingSeconds.map { "\($0)" } ?? "silent")"
    }

    /// The movie `arguments` ask to lay out, if they ask for the layout check at all.
    static func layoutMovie(_ arguments: [String]) -> URL? {
        guard let flag = arguments.firstIndex(of: "--self-check-layout") else { return nil }
        let path = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        return path.isEmpty ? nil : URL(fileURLWithPath: path)
    }

    /// Lays the real window out at shrinking heights and reports whether the pinned export bar
    /// stayed inside it: the 書き出し button vanished from short windows before (user, 2026-11-21).
    static func layout(movie: URL, session: PlaybackSession) async -> Int32 {
        setvbuf(stdout, nil, _IOLBF, 0)
        session.videos = [
            VideoTranscript(
                title: movie.deletingPathExtension().lastPathComponent, movieURL: movie,
                transcriptURL: movie, cues: [])
        ]
        session.selectedVideoID = movie
        session.openSelection()
        session.detailTab = .export
        let window = await wait(30) {
            NSApp.windows.first { $0.isVisible && $0.contentView != nil }
        }
        guard let window else {
            print("self-check-layout FAIL no window appeared")
            return 2
        }
        var failures = 0
        for asked in [900.0, 760.0, 640.0, 560.0, 520.0, 440.0] {
            LayoutProbe.footer = nil
            window.setContentSize(NSSize(width: 1100, height: asked))
            _ = await wait(3) {
                window.layoutIfNeeded()
                window.contentView?.layoutSubtreeIfNeeded()
                return LayoutProbe.footer != nil
            }
            guard let footer = LayoutProbe.footer, let detail = LayoutProbe.detail else {
                print("self-check-layout FAIL the export bar was never laid out at \(Int(asked))")
                failures += 1
                continue
            }
            // Both rects come from the same SwiftUI space, so they compare directly: the bar is
            // shown only when it lies inside the detail column the window draws.
            let inside =
                footer.height > 0 && footer.width > 0
                && footer.minY >= detail.minY - 1 && footer.maxY <= detail.maxY + 1
                && footer.minX >= detail.minX - 1 && footer.maxX <= detail.maxX + 1
            print(
                "self-check-layout asked=\(Int(asked)) window=\(Int(window.frame.height))"
                    + " bar=\(Self.describe(footer)) detail=\(Self.describe(detail))"
                    + (inside ? " inside" : " OUTSIDE"))
            if !inside { failures += 1 }
        }
        print("self-check-layout \(failures == 0 ? "PASS" : "FAIL") failures=\(failures)")
        return failures == 0 ? 0 : 1
    }

    private static func describe(_ rect: CGRect) -> String {
        "x=\(Int(rect.minX.rounded())) y=\(Int(rect.minY.rounded()))"
            + " w=\(Int(rect.width.rounded())) h=\(Int(rect.height.rounded()))"
    }

    /// Waits up to `seconds` for the first value `done` produces, letting the main actor run.
    private static func wait<T>(_ seconds: Double, _ done: () -> T?) async -> T? {
        for _ in 0..<Int(seconds * 20) {
            if let value = done() { return value }
            guard (try? await Task.sleep(for: .milliseconds(50))) != nil else { return nil }
        }
        return done()
    }

    /// Waits up to `seconds` for `done`, letting the main actor run the player's callbacks.
    private static func wait(_ seconds: Double, _ done: () -> Bool) async -> Bool {
        for _ in 0..<Int(seconds * 20) {
            if done() { return true }
            guard (try? await Task.sleep(for: .milliseconds(50))) != nil else { return false }
        }
        return done()
    }
}
