import AppKit
import SwiftUI
import Testing
import TranscriptCore
import ViewInspector

@testable import TranscriptSummaries
@testable import TranscriptViewer

/// The summary opens in a window of its own like the transcript (user, 2026-11-09); it shows in
/// one place at a time, since showing it starts its model.
@MainActor
struct SummaryWindowTests {
    @Test(.timeLimit(.minutes(1))) func theSummaryWindowStaysOneWindowUntilItCloses() async throws {
        let application = NSApplication.shared
        let previousKey = application.keyWindow
        var presented: [NSWindow] = []
        let session = PlaybackSession(presentWindow: { window in
            presented.append(window)
            window.alphaValue = 0
            window.orderBack(nil)
        })
        defer {
            for window in presented {
                window.orderOut(nil)
                window.close()
            }
        }
        session.showSummaryWindow()
        let first = try #require(presented.first)
        #expect(first.title == "Summary")
        #expect(first.minSize == NSSize(width: 420, height: 320))
        #expect(first.contentView?.frame.size == NSSize(width: 640, height: 760))
        #expect(first.styleMask.contains(.resizable))
        #expect(!first.isReleasedWhenClosed)
        #expect(session.summaryWindowIsOpen)
        session.showSummaryWindow()
        #expect(presented.count == 2)
        #expect(presented.last === first)
        first.close()
        while session.summaryWindowIsOpen {
            await Task.yield()
        }
        session.showSummaryWindow()
        #expect(presented.count == 3)
        #expect(presented.last !== first)
        #expect(session.summaryWindowIsOpen)
        #expect(application.keyWindow === previousKey)
    }

    @Test(.timeLimit(.minutes(1))) func whileTheSummaryWindowIsOpenTheTabPointsToIt() async throws {
        let fixture = try SummaryFixture()
        defer { #expect(throws: Never.self) { try fixture.remove() } }
        var presented: [NSWindow] = []
        let session = PlaybackSession(presentWindow: { presented.append($0) })
        defer {
            for window in presented {
                window.close()
            }
            session.player.pause()
            session.stopObserving()
        }
        session.videos = [fixture.video]
        session.selectedVideoID = fixture.video.id
        // The window opens on 切り抜き (user, 2026-12-02); this check is about the 要約 tab.
        session.detailTab = .summary
        let view = TranscriptRootView(session: session)
        #expect(try view.inspect().findAll(NarrativeSummaryView.self).count == 1)
        try view.inspect().find(ViewType.Button.self) {
            try $0.accessibilityLabel().string() == "要約を別ウィンドウで開く"
        }.tap()
        #expect(presented.count == 1)
        #expect(try view.inspect().findAll(NarrativeSummaryView.self).isEmpty)
        let note = try view.inspect().find(ViewType.ContentUnavailableView.self)
        #expect(
            try note.labelView().find(text: "要約は別ウィンドウで表示しています").string()
                == "要約は別ウィンドウで表示しています")
        try view.inspect().find(button: "要約のウィンドウを前面に表示").tap()
        #expect(presented.count == 2)
        presented.last?.close()
        while session.summaryWindowIsOpen {
            await Task.yield()
        }
        #expect(try view.inspect().findAll(NarrativeSummaryView.self).count == 1)
    }

    @Test func theSummaryWindowFollowsTheSelectedVideoAndSeeksThePlayer() async throws {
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
        let window = SummaryWindow(session: session)
        let section = try window.inspect().find(NarrativeSummaryView.self).find(
            ViewType.Button.self
        ) {
            try $0.labelView().find(ViewType.Label.self).title().text().string().contains("00:00")
        }
        try section.tap()
        #expect(session.currentSeconds == 0)
        session.selectedVideoID = nil
        #expect(
            try window.inspect().find(ViewType.ContentUnavailableView.self).labelView().find(
                text: "動画が選ばれていません"
            ).string() == "動画が選ばれていません")
        let original = VideoTranscript(
            title: "original", movieURL: fixture.root.appending(path: "original.mp4"),
            transcriptURL: fixture.root.appending(path: "original.srt"), cues: [],
            isOriginalOnly: true)
        session.videos = [original]
        session.selectedVideoID = original.id
        #expect(
            try window.inspect().find(ViewType.ContentUnavailableView.self).labelView().find(
                text: "要約はありません"
            ).string() == "要約はありません")
    }
}

/// No blank space opens between the timeline and what follows it (2026-11-09: on the summary and
/// transcript tabs a bare scroll view took every spare point).
@MainActor
struct TimelineAreaTests {
    @MainActor final class Edges {
        var top: CGFloat = -1
        var below: CGFloat = -1
    }

    /// How far below the timeline area's top the view after it starts, laid out in a tall window.
    private static func offset(clipsOpen: Bool, content: CGFloat) -> CGFloat {
        let edges = Edges()
        let view = VStack(spacing: 0) {
            Color.clear.frame(height: 1)
                .onGeometryChange(for: CGFloat.self) {
                    $0.frame(in: .global).maxY
                } action: {
                    edges.top = $0
                }
            TimelineArea(clipsOpen: clipsOpen) { Color.red.frame(height: content) }
            Color.blue
                .onGeometryChange(for: CGFloat.self) {
                    $0.frame(in: .global).minY
                } action: {
                    edges.below = $0
                }
        }
        .frame(width: 300, height: 600)
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 300, height: 600), styleMask: [.titled],
            backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        let host = NSHostingView(rootView: view)
        window.contentView = host
        // The measured height lands in a later update than the layout that measured it.
        for _ in 0..<5 {
            host.layoutSubtreeIfNeeded()
            RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.02))
        }
        window.close()
        return edges.below - edges.top
    }

    @Test func theViewBelowStartsWhereTheTimelineEnds() {
        #expect(Self.offset(clipsOpen: false, content: 50) == 50)
    }

    @Test func withAListOpenTheTimelineStopsAtItsCap() {
        #expect(Self.offset(clipsOpen: true, content: 300) == 123)
    }
}
