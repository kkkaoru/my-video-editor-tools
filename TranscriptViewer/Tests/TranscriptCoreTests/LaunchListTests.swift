import Foundation
import Testing

@testable import TranscriptCore
@testable import TranscriptViewer

/// `--self-check-launch` judges a real launch: the app must list the library's movies by itself,
/// and a launch that ends with nothing listed or an error must fail the check and name the folder
/// it scanned (user, 2026-11-23).
@MainActor
struct LaunchListTests {
    @Test(.timeLimit(.minutes(1)))
    func aLaunchThatListsTheLibraryPasses() async throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let session = PlaybackSession(
            readLibraryRoot: { nil }, defaultLibrary: fixture.root,
            readManifest: { _, completion in completion(.success([])) })
        defer { session.stopObserving() }
        #expect(await SelfCheck.launchCheck(session: session) == 0)
        #expect(session.videos.map(\.id) == [fixture.video.id])
        #expect(session.libraryPath == fixture.root.path)
    }

    @Test(.timeLimit(.minutes(1)))
    func aLibraryWithNoMovieFailsTheCheckAndNamesIt() async throws {
        let root = try transcriptTestWorkRoot().appendingPathComponent("empty-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: root) } }
        let session = PlaybackSession(
            readLibraryRoot: { nil }, defaultLibrary: root,
            readManifest: { _, completion in completion(.success([])) })
        defer { session.stopObserving() }
        #expect(await SelfCheck.launchCheck(session: session) == 1)
        #expect(session.videos.isEmpty)
        #expect(!session.isScanning)
    }

    @Test(.timeLimit(.minutes(1)))
    func aLaunchWhoseScanFailsReportsTheErrorInsteadOfAnEmptyList() async throws {
        let missing = URL(fileURLWithPath: "/synthetic-absent-library")
        let session = PlaybackSession(
            readLibraryRoot: { missing }, defaultLibrary: missing,
            readManifest: { _, completion in completion(.success([])) })
        defer { session.stopObserving() }
        #expect(await SelfCheck.launchCheck(session: session) == 1)
        #expect(session.showsError)
        #expect(!session.errorText.isEmpty)
    }

    @Test(.timeLimit(.minutes(1)))
    func aLaunchCheckLoadsTheListEvenThoughOtherChecksSkipTheLibrary() async throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let launching = PlaybackSession(
            readLibraryRoot: { nil }, defaultLibrary: fixture.root,
            readManifest: { _, completion in completion(.success([])) },
            launchArguments: ["--self-check-launch"])
        defer { launching.stopObserving() }
        launching.loadDefaultLibrary()
        try await finishScan(launching)
        #expect(launching.videos.map(\.id) == [fixture.video.id])
        let exporting = PlaybackSession(
            readLibraryRoot: { nil }, defaultLibrary: fixture.root,
            readManifest: { _, completion in completion(.success([])) },
            launchArguments: [
                "--self-check-export", fixture.video.movieURL.path, fixture.root.path,
            ])
        defer { exporting.stopObserving() }
        exporting.loadDefaultLibrary()
        #expect(exporting.videos.isEmpty)
    }

    private func finishScan(_ session: PlaybackSession) async throws {
        while session.isScanning {
            try Task.checkCancellation()
            await Task.yield()
        }
    }
}
