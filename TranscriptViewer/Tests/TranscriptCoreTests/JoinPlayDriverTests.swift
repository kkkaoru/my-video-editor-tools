import AVFoundation
import Foundation
import Testing
import TranscriptCore

@testable import TranscriptViewer

/// Debug driver, not a suite member: with `TV_JOIN_PLAY` set to a delivery, it plays the export
/// panel's 順に再生 order from that delivery's own saved groups — the linked movies' groups
/// included — and prints each movie, its ranges and its BGM as they start, so a report that the
/// join order stops at the first movie can be measured. Unset it is skipped and writes nothing.
@MainActor
struct JoinPlayDriverTests {
    static var checkout: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
    }

    @Test(.enabled(if: ProcessInfo.processInfo.environment["TV_JOIN_PLAY"] != nil))
    func theSavedGroupsJoinOrder() async throws {
        let movie = URL(
            fileURLWithPath: try #require(ProcessInfo.processInfo.environment["TV_JOIN_PLAY"]))
        let groups = LoopClipFiles.savedGroups(of: movie)
        let pieces = ExportJoin.pieces(groups: groups, movie: movie)
        print("saved groups \(groups.count) pieces \(pieces.count)")
        for piece in pieces {
            print(
                "expected movie \(piece.movie.lastPathComponent) ranges "
                    + piece.ranges.map { "\($0.start)-\($0.end)" }.joined(separator: ","))
        }

        let app = Self.checkout.appending(path: "TranscriptViewer/dist/TranscriptViewer.app")
        let prefs = Bundle(url: app)?.bundleIdentifier.flatMap { UserDefaults(suiteName: $0) }
        let library = BGMLibraryModel(
            root: BGMLibrary.root(near: app), volume: 1,
            defaultID: prefs?.string(forKey: BGMLibraryModel.defaultKey))
        library.reload()
        let session = PlaybackSession(
            videoBGM: VideoBGMModel(
                library: library, settings: VideoBGMModel.saved(prefs ?? .standard)))
        let movies = Set(pieces.map(\.movie))
        session.videos = [movie].appending(contentsOf: movies).map { url in
            VideoTranscript(
                title: url.lastPathComponent, movieURL: url, transcriptURL: url, cues: [])
        }
        session.selectedVideoID = movie
        session.openSelection()
        _ = try await Self.waitUntil { session.player.currentItem != nil }

        // 順に再生: each piece's BGM starts from its own beginning.
        session.playJoin(pieces, restartBGM: true)
        let played = try await Self.play(pieces, session: session, label: "join")
        print("played order \(played.joined(separator: " -> "))")
        print(
            "after the last piece: joinPlaying nil \(session.joinPlaying == nil)"
                + " sequence \(session.videoBGM.sequence) rate \(session.player.rate)")

        // The link rows' own play buttons: another movie's group on its own.
        for link in groups.flatMap(\.links) {
            let ranges = try #require(link.ranges)
            session.playJoin([
                ExportJoin.Piece(
                    movie: link.movie, ranges: ranges, transition: nil, fadeSeconds: 0.5)
            ])
            let order = try await Self.play(
                [
                    ExportJoin.Piece(
                        movie: link.movie, ranges: ranges, transition: nil, fadeSeconds: 0.5)
                ], session: session, label: "link \(link.group)")
            print(
                "link \(link.group) order \(order.joined(separator: " -> "))"
                    + " sequence \(session.videoBGM.sequence)")
        }
        session.player.replaceCurrentItem(with: nil)
    }

    /// Plays `pieces` in order and returns what the app played, one entry per piece.
    static func play(
        _ pieces: [ExportJoin.Piece], session: PlaybackSession, label: String
    ) async throws -> [String] {
        var played: [String] = []
        for (index, piece) in pieces.enumerated() {
            let started = try await Self.waitUntil(seconds: 10) {
                session.joinPlaying?.piece == index
                    && session.selectedVideo?.movieURL == piece.movie
                    && session.player.currentItem != nil
            }
            let opened = session.selectedVideo?.movieURL
            let landed = try await Self.waitUntil(seconds: 15) {
                let now = session.player.currentTime().seconds
                return piece.ranges.contains { now >= $0.start - 1 && now <= $0.end }
            }
            print(
                "waiting for \(label) piece \(index): started \(started) landed \(landed)"
                    + " at \(session.player.currentTime().seconds)"
                    + " join \(String(describing: session.joinPlaying?.piece))"
                    + " joinMovie \(session.joinPlaying?.movie.lastPathComponent ?? "nil")"
                    + " opened \(opened?.lastPathComponent ?? "nil")"
                    + " item \(session.player.currentItem != nil)"
                    + " status \(session.player.currentItem?.status.rawValue ?? -1)")
            print(
                "playing \(label) piece \(index) movie \(opened?.lastPathComponent ?? "nil")"
                    + " matches \(opened == piece.movie) started \(started)"
                    + " at \(session.player.currentTime().seconds)"
                    + " error \(session.showsError) \(session.errorText)"
                    + " bgmKey \(session.videoBGM.key ?? "nil")"
                    + " bgmTrack \(session.videoBGM.track?.title ?? "nil")"
                    + " bgmMode \(session.videoBGM.setting.mode.rawValue)"
                    + " bgmVolume \(session.videoBGM.setting.volume)"
                    + " sequence \(session.videoBGM.sequence)")
            played.append("\(index):\(opened?.lastPathComponent ?? "nil")")
            for range in piece.ranges {
                // What the periodic observer reports: inside the range, then at its end.
                session.updateCue(at: range.start + 0.05)
                session.updateCue(at: range.end)
            }
            try await Task.sleep(for: .milliseconds(50))
        }
        _ = try await Self.waitUntil { session.joinPlaying == nil }
        return played
    }

    static func waitUntil(seconds: Double = 20, _ done: () -> Bool) async throws -> Bool {
        for _ in 0..<Int(seconds * 100) {
            if done() { return true }
            try await Task.sleep(for: .milliseconds(10))
        }
        return done()
    }
}

extension Array where Element == URL {
    /// `self` plus `others` without repeats, keeping the order.
    func appending(contentsOf others: some Sequence<URL>) -> [URL] {
        others.reduce(self) { $0.contains($1) ? $0 : $0 + [$1] }
    }
}
