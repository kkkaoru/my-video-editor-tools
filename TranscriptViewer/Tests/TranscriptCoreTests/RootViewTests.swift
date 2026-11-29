import AppKit
import SwiftUI
import Testing
import TranscriptCore
import ViewInspector

@testable import TranscriptSummaries
@testable import TranscriptViewer

@MainActor
struct RootViewTests {
    @Test func fileMenuRevealsAndCopiesTheExactMovie() throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        var revealed: URL?
        var copied: String?
        let session = PlaybackSession()
        let view = TranscriptRootView(
            session: session, revealInFinder: { revealed = $0 }, copyPath: { copied = $0 })
        try view.fileMenu(for: fixture.video).inspect().find(button: "Reveal Finder").tap()
        #expect(revealed == fixture.video.movieURL)
        try view.fileMenu(for: fixture.video).inspect().find(button: "Copy Path").tap()
        #expect(copied == fixture.video.movieURL.path)
    }

    @Test func commandCCopiesTheSelectedVideosPath() async throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let session = PlaybackSession()
        let view = TranscriptRootView(session: session)
        #expect(view.copiedSelection().isEmpty)
        session.videos = [fixture.video]
        session.selectedVideoID = fixture.video.id
        let providers = view.copiedSelection()
        #expect(providers.count == 1)
        let copied = try await providers[0].loadItem(forTypeIdentifier: "public.utf8-plain-text")
        let text = (copied as? Data).flatMap { String(data: $0, encoding: .utf8) }
        #expect(text == fixture.video.movieURL.path)
    }

    @Test func videoListFollowsTheOrderSegmentsAndKeepsTheChoice() throws {
        let root = try transcriptTestWorkRoot().appending(path: "video-list-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let defaults = UserDefaults.standard
        defaults.removeObject(forKey: "TranscriptViewer.videoOrder")
        defaults.removeObject(forKey: "TranscriptViewer.videoNewestFirst")
        defer {
            defaults.removeObject(forKey: "TranscriptViewer.videoOrder")
            defaults.removeObject(forKey: "TranscriptViewer.videoNewestFirst")
            #expect(throws: Never.self) { try FileManager.default.removeItem(at: root) }
        }
        let older = root.appending(path: "older.mp4")
        let newer = root.appending(path: "newer.mp4")
        try Data().write(to: older)
        try Data().write(to: newer)
        try FileManager.default.setAttributes(
            [.creationDate: Date(timeIntervalSince1970: 1_791_000_000)], ofItemAtPath: older.path)
        try FileManager.default.setAttributes(
            [.creationDate: Date(timeIntervalSince1970: 1_793_000_000)], ofItemAtPath: newer.path)
        let session = PlaybackSession()
        session.videos = [
            VideoTranscript(
                title: "latest broadcast", movieURL: older,
                transcriptURL: root.appending(path: "older.srt"), cues: [],
                broadcastStartJST: "2026-11-08_21-59-42"),
            VideoTranscript(
                title: "offloaded", movieURL: root.appending(path: "offloaded.mp4"),
                transcriptURL: root.appending(path: "offloaded.srt"), cues: [],
                broadcastStartJST: "2026-11-01_18-30-00"),
            VideoTranscript(
                title: "first broadcast", movieURL: newer,
                transcriptURL: root.appending(path: "newer.srt"), cues: [],
                broadcastStartJST: "2026-10-01_18-30-00"),
        ]
        let view = TranscriptRootView(session: session)
        #expect(
            view.listedVideos.map(\.title) == ["latest broadcast", "offloaded", "first broadcast"])
        let direction = try view.inspect().find(ViewType.Picker.self) {
            try $0.labelView().text().string() == "並びの向き"
        }
        try direction.select(value: false)
        #expect(
            view.listedVideos.map(\.title) == ["first broadcast", "offloaded", "latest broadcast"])
        let key = try view.inspect().find(ViewType.Picker.self) {
            try $0.labelView().text().string() == "動画の並び順"
        }
        try key.select(value: VideoOrder.Key.fileCreation)
        #expect(
            view.listedVideos.map(\.title) == ["latest broadcast", "first broadcast", "offloaded"])
        try direction.select(value: true)
        #expect(
            view.listedVideos.map(\.title) == ["first broadcast", "latest broadcast", "offloaded"])
        #expect(defaults.string(forKey: "TranscriptViewer.videoOrder") == "fileCreation")
        #expect(defaults.bool(forKey: "TranscriptViewer.videoNewestFirst"))
        // The summary batch still reads the catalog's newest-first order.
        #expect(
            session.videos.map(\.title) == ["latest broadcast", "offloaded", "first broadcast"])
    }

    @Test func activationRefreshesTheSelectedLibraryWithoutSelectingAnotherFolder() {
        var scanned: URL?
        let root = URL(fileURLWithPath: "/synthetic-library")
        let session = PlaybackSession(scanCatalog: { directory, completion in
            scanned = directory
            completion(.failure(TranscriptError.unreadableDirectory("synthetic")))
        })
        session.load(root: root)
        scanned = nil
        TranscriptRootView(session: session).refreshOnActivation(
            Notification(name: NSApplication.didBecomeActiveNotification))
        #expect(scanned == root)
        #expect(session.libraryName == root.lastPathComponent)
        #expect(session.showsError)
    }

    @Test func summaryTimestampButtonUsesTheRootPlaybackSession() async throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = NarrativeSummaryModel(service: AppleSummaryService { _ in "旅行の準備を説明している。" })
        let session = PlaybackSession(narrativeSummary: model)
        defer {
            session.player.pause()
            session.stopObserving()
        }
        session.videos = [fixture.video]
        session.selectedVideoID = fixture.video.id
        await model.load(video: fixture.video)
        session.currentSeconds = 5
        // The window opens on 切り抜き (user, 2026-12-02); this check is about the 要約 tab.
        session.detailTab = .summary
        let summary = try TranscriptRootView(session: session).inspect().find(
            NarrativeSummaryView.self)
        let section = try summary.find(ViewType.Button.self) {
            try $0.labelView().find(ViewType.Label.self).title().text().string().contains("00:00")
        }
        try section.tap()
        #expect(session.currentSeconds == 0)
    }

    @Test(.timeLimit(.minutes(1))) func stopBatchClearsItsTaskIdentityAndDisplaysCancellation()
        async throws
    {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let gate = ViewResponseGate()
        let model = NarrativeSummaryModel(
            service: AppleSummaryService { _ in await gate.respond() })
        let session = PlaybackSession(narrativeSummary: model)
        session.videos = [fixture.video]
        let view = TranscriptRootView(session: session)
        try view.inspect().find(button: "新しい順にすべて要約").tap()
        let operation = Task {
            try await view.inspect().navigationSplitView().callTask(id: session.summaryBatchRun)
        }
        await gate.wait()
        let result = Result {
            let stop = try view.inspect().find(button: "一括生成を停止")
            #expect(stop.isDisabled() == false)
            #expect(model.libraryProgress?.isRunning == true)
            #expect(try view.inspect().find(text: "生成中：配信日時不明").string() == "生成中：配信日時不明")
            try stop.tap()
            #expect(session.summaryBatchRun == nil)
            #expect(try view.inspect().find(button: "一括生成を停止").isDisabled())
        }
        operation.cancel()
        await gate.release()
        try await operation.value
        try result.get()
        #expect(model.libraryProgress?.wasCancelled == true)
        #expect(
            try view.inspect().find(text: "一括生成を停止しました。完了した要約は再利用できます。").string()
                == "一括生成を停止しました。完了した要約は再利用できます。")
        #expect(!FileManager.default.fileExists(atPath: fixture.current.path))
    }

    /// 2026-11-12: one row of playback controls (about 930 pt) beside a 580 pt list overflowed a
    /// 1200 pt window and pushed the list and the caption buttons off screen.
    @Test func thePlaybackControlsFitBesideTheWidestListInTheSmallestWindow() throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let session = PlaybackSession()
        defer { session.stopObserving() }
        let view = TranscriptRootView(session: session)
        let wrapped = NSHostingView(
            rootView: VStack(alignment: .leading) {
                HStack { view.playbackSpeed(fixture.video) }
                HStack { view.playbackButtons(fixture.video) }
            })
        let room = Chrome.windowMinWidth - Chrome.sidebarWidths.max
        #expect(wrapped.fittingSize.width <= room - 32)
        #expect(Chrome.sidebarWidths.min < Chrome.sidebarWidths.ideal)
        #expect(Chrome.sidebarWidths.ideal < Chrome.sidebarWidths.max)
    }

    @Test func theTranscriptButtonSeeksAndTheTimelineHasNoSeekBar() async throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        var presented = 0
        let session = PlaybackSession(presentWindow: { window in
            presented += 1
            window.close()
        })
        defer {
            session.player.pause()
            session.stopObserving()
        }
        var video = fixture.video
        video.broadcastStartJST = "2026-01-02_03-04-05"
        session.videos = [video]
        session.selectedVideoID = video.id
        session.openSelection()
        await session.legibleSelection?.value
        session.stopObserving()
        session.detailTab = .utterances
        let view = TranscriptRootView(session: session)
        // The cue under the playhead is only in the transcript list: the timeline's current line
        // and nearby strip were removed (user, 2026-11-08).
        #expect(session.selectedUtteranceID != nil)
        #expect(
            try view.inspect().findAll(ViewType.Text.self) {
                try $0.string() == "旅行の準備を説明する。"
            }.count == 1)
        #expect(throws: (any Error).self) {
            try view.inspect().find(ViewType.ScrollView.self) {
                try $0.accessibilityLabel().string() == "付近の発話"
            }
        }
        // The player seeks: the timeline's own seek bar was removed (user, 2026-11-09).
        #expect(throws: (any Error).self) {
            try view.inspect().find(ViewType.Slider.self) {
                try $0.accessibilityLabel().string() == "再生位置"
            }
        }
        session.seek(to: 0.5)
        let list = try view.inspect().find(UtteranceListView.self).find(ViewType.List.self)
        try list.find(ViewType.Button.self).tap()
        #expect(session.currentSeconds == 0)
        let detached = try view.inspect().find(ViewType.Button.self) {
            try $0.accessibilityLabel().string() == "認識結果を別ウィンドウで開く"
        }
        try detached.tap()
        #expect(presented == 1)
        let separate = UtteranceWindow(session: session)
        #expect(try separate.inspect().findAll(UtteranceListView.self).count == 1)
        session.selectedVideoID = nil
        #expect(
            try separate.inspect().find(ViewType.ContentUnavailableView.self).labelView().find(
                text: "動画が選ばれていません"
            ).string() == "動画が選ばれていません")
    }

    @Test(arguments: [false, true])
    func completedBatchCountsSuccessAndFailureInsteadOfHidingErrors(_ failure: Bool) async throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let model = NarrativeSummaryModel(
            service: AppleSummaryService { _ in
                if failure { throw SummaryGenerationError.emptyResponse }
                return "旅行の準備を説明している。"
            })
        let session = PlaybackSession(narrativeSummary: model)
        session.videos = [fixture.video]
        let view = TranscriptRootView(session: session)
        let request: UUID? = nil
        try await view.inspect().navigationSplitView().callTask(id: request)
        #expect(model.libraryProgress == nil)
        try view.inspect().find(button: "新しい順にすべて要約").tap()
        try await view.inspect().navigationSplitView().callTask(id: session.summaryBatchRun)
        #expect(model.libraryProgress?.completed == 1)
        #expect(model.libraryProgress?.succeeded == (failure ? 0 : 1))
        let message = failure ? "失敗した動画があります。再実行で未完了分を試します。" : "読み込み済み動画の要約が完了しました。"
        #expect(try view.inspect().find(text: message).string() == message)
        #expect(try view.inspect().find(button: "新しい順にすべて要約").isDisabled() == false)
    }

    @Test func rootLifecycleLoadsOnlyTheInjectedLibraryAndPresentsErrorsAndSearch() async throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        var scanned: URL?
        let session = PlaybackSession(
            readLibraryRoot: { nil }, defaultLibrary: fixture.root,
            readManifest: { _, completion in completion(.success([])) },
            scanCatalog: { root, completion in
                scanned = root
                completion(.failure(TranscriptError.unreadableDirectory("synthetic")))
            })
        let view = TranscriptRootView(session: session)
        try await view.inspect().navigationSplitView().callTask()
        #expect(scanned == fixture.root)
        let alert = try view.inspect().navigationSplitView().alert()
        #expect(try alert.title().string() == "読み込みエラー")
        #expect(try alert.message().text().string() == "フォルダを読めません: synthetic")
        try alert.find(button: "OK").tap()
        session.showsSearch = true
        #expect(
            try view.inspect().navigationSplitView().sheet().findAll(SearchScreen.self).count == 1)
        session.currentSeconds = 12
        try view.inspect().navigationSplitView().callOnChange(
            oldValue: URL?.none, newValue: URL?.none)
        // Another window reporting the same selection must not reset playback.
        #expect(session.currentSeconds == 12)
        session.scanIssues = ["合成テストの未読込"]
        #expect(try view.inspect().find(text: "未読込 1 件").string() == "未読込 1 件")
    }

    @Test func emptyLibraryShowsSelectionInstructionsAndDisablesBatchGeneration() throws {
        let session = PlaybackSession()
        let inspected = try TranscriptRootView(session: session).inspect()
        #expect(
            try inspected.find(ViewType.ContentUnavailableView.self).labelView().find(text: "動画を選択")
                .string() == "動画を選択")
        #expect(try inspected.find(button: "新しい順にすべて要約").isDisabled())
        #expect(try inspected.find(text: "ライブラリ: 未選択").string() == "ライブラリ: 未選択")
    }

    @Test func ordinaryRootRefreshTaskIsCancelledWithItsView() async throws {
        let root = URL(fileURLWithPath: "/synthetic-default-library")
        let session = PlaybackSession(
            readLibraryRoot: { nil }, defaultLibrary: root,
            readManifest: { _, completion in completion(.success([])) },
            scanCatalog: { _, completion in completion(.success(CatalogScan())) })
        session.loadDefaultLibrary()
        let view = TranscriptRootView(session: session)
        let task = Task {
            try await view.inspect().navigationSplitView().callTask(id: true)
        }
        await Task.yield()
        task.cancel()
        try await task.value
        #expect(session.catalogRevision == 1)
        #expect(!session.showsError)
    }

    @Test func skipButtonsMoveTenSecondsTheSpeedPickerRemainsAndTheIconCycleIsGone() throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let session = PlaybackSession()
        session.videos = [fixture.video]
        session.selectedVideoID = fixture.video.id
        let view = TranscriptRootView(session: session)
        let back = try view.inspect().find(button: "10秒戻す")
        let forward = try view.inspect().find(button: "10秒送る")

        try forward.tap()
        #expect(session.currentSeconds == session.sliderUpperBound)
        #expect(session.player.rate == 0)
        try back.tap()
        #expect(session.currentSeconds == 0)
        // The speedometer-only cycle button was removed; the segmented picker still switches.
        #expect(throws: (any Error).self) {
            try view.inspect().find(button: "速度を切り替え")
        }
        let speed = try view.inspect().find(ViewType.Picker.self) {
            try $0.labelView().text().string() == "再生速度"
        }
        try speed.select(value: PlaybackSpeed.oneAndHalf)
        #expect(session.playbackSpeed == .oneAndHalf)
        let position = try view.inspect()
            .find(viewWithAccessibilityIdentifier: "playback-time").button()
        let disabled = position.isDisabled()
        #expect(!disabled)
    }

    @Test func oneSecondButtonsStepOneSecondEachWay() async throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        try await writeCaptionMovie(fixture.video.movieURL, seconds: 4)
        let session = PlaybackSession()
        defer { session.stopObserving() }
        session.videos = [fixture.video]
        session.selectedVideoID = fixture.video.id
        session.openSelection()
        // The movie's own length replaces the transcript's once the item reports it.
        for _ in 0..<500 where session.sliderUpperBound < 4 {
            try await Task.sleep(for: .milliseconds(10))
        }
        try #require(session.sliderUpperBound == 4)
        let view = TranscriptRootView(session: session)
        let back = try view.inspect().find(button: "1秒戻す")
        let forward = try view.inspect().find(button: "1秒送る")

        try forward.tap()
        #expect(session.currentSeconds == 1)
        try forward.tap()
        #expect(session.currentSeconds == 2)
        try back.tap()
        #expect(session.currentSeconds == 1)
        try back.tap()
        try back.tap()
        #expect(session.currentSeconds == 0)
        session.player.pause()
    }

    @Test func selectedVideoExposesPlaybackSpeedAndSwitchesBetweenSummaryAndTranscript() throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        let session = PlaybackSession()
        session.videos = [fixture.video]
        session.selectedVideoID = fixture.video.id
        let view = TranscriptRootView(session: session)
        let speed = try view.inspect().find(ViewType.Picker.self) {
            try $0.labelView().text().string() == "再生速度"
        }
        #expect(try speed.selectedValue(PlaybackSpeed.self) == .normal)
        try speed.select(value: PlaybackSpeed.double)
        #expect(session.playbackSpeed == .double)
        #expect(session.player.defaultRate == 2)
        let content = try view.inspect().find(ViewType.Picker.self) {
            try $0.labelView().text().string() == "表示内容"
        }
        // A video opens on 切り抜き (user, 2026-12-02).
        #expect(try content.selectedValue(DetailTab.self) == .export)
        try content.select(value: DetailTab.summary)
        #expect(try view.inspect().findAll(NarrativeSummaryView.self).count == 1)
        try content.select(value: DetailTab.clips)
        #expect(try view.inspect().findAll(ClipsPanel.self).count == 1)
        try content.select(value: DetailTab.utterances)
        #expect(session.detailTab == .utterances)
        #expect(try view.inspect().findAll(UtteranceListView.self).count == 1)
        // No cue is under the playhead, and the removed current line no longer says so.
        #expect(throws: (any Error).self) { try view.inspect().find(text: "発話なし") }
        try view.inspect().find(button: "新しい順にすべて要約").tap()
        #expect(session.summaryBatchRun != nil)
    }

    @Test func toolbarRoutesSearchAndCancelledFolderChoiceWithoutShowingADialog() throws {
        let session = PlaybackSession(
            readLibraryRoot: { nil },
            saveLibraryRoot: { _ in
                Issue.record("Cancelled folder selection must not persist")
            })
        let panel = TestDirectoryPanel()
        let view = TranscriptRootView(session: session, directoryPanel: { panel })
        let toolbar = try view.inspect().navigationSplitView().sidebarView().vStack().toolbar()
        try toolbar.find(button: "検索").tap()
        #expect(session.showsSearch)
        try toolbar.find(button: "フォルダを開く").tap()
        #expect(session.catalogRevision == 0)
        #expect(!session.isScanning)
        try toolbar.find(button: "再読み込み").tap()
        #expect(session.catalogRevision == 0)
    }
}
