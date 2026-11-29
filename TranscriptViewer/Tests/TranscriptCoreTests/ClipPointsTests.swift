import Foundation
import SwiftUI
import Testing
import TranscriptCore
import ViewInspector

@testable import TranscriptViewer

let twoRangeClip = ClipPoint(
    id: "c1", kind: "long", duration: 40,
    ranges: [ClipRange(start: 100, end: 120), ClipRange(start: 300, end: 320)],
    title: "山場", summary: "要約")

struct ClipPointsTests {
    @Test func decodesEveryStatus() throws {
        let ready = Data(
            #"{"status":"ready","record":{"clips":[{"id":"c1","kind":"short","duration":12,"score":1,"ranges":[{"start":1,"end":13}],"title":"t","summary":"s"}]}}"#
                .utf8)
        #expect(
            try ClipStatus.decode(ready)
                == .ready([
                    ClipPoint(
                        id: "c1", kind: "short", duration: 12,
                        ranges: [ClipRange(start: 1, end: 13)], title: "t", summary: "s")
                ]))
        #expect(try ClipStatus.decode(Data(#"{"status":"pending","force":true}"#.utf8)) == .pending)
        #expect(try ClipStatus.decode(Data(#"{"status":"mismatch"}"#.utf8)) == .mismatch)
        #expect(try ClipStatus.decode(Data(#"{"status":"missing"}"#.utf8)) == .missing)
        #expect(try ClipStatus.decode(Data(#"{"status":"ready"}"#.utf8)) == .missing)
        #expect(
            try ClipStatus.decode(
                Data(#"{"status":"ready","record":{"clips":[],"excitement":false}}"#.utf8))
                == .noExcitement)
        #expect(throws: DecodingError.self) { try ClipStatus.decode(Data("{}".utf8)) }
    }

    @Test func labelsLengthsAndElapsedTime() {
        #expect(twoRangeClip.kindLabel == "長尺 30〜90秒")
        #expect(
            ClipPoint(id: "s", kind: "short", duration: 1, ranges: [], title: "", summary: "")
                .kindLabel == "短尺 10〜30秒")
        #expect(
            ClipPoint(id: "n", kind: "90-120", duration: 1, ranges: [], title: "", summary: "")
                .kindLabel == "90〜120秒")
        #expect(
            ClipPoint(id: "u", kind: "odd", duration: 1, ranges: [], title: "", summary: "")
                .kindLabel == "odd")
        #expect(ClipPoint.seconds(27.64) == "27.6秒")
        #expect(twoRangeClip.elapsed(range: 1, at: 305) == 25)
        #expect(twoRangeClip.elapsed(range: 0, at: 90) == 0)
        #expect(twoRangeClip.elapsed(range: 2, at: 0) == 40)
    }

    @Test func playsRangesInOrderAndStopsWhenPlaybackLeaves() {
        var cursor = ClipCursor(clip: twoRangeClip)
        #expect(cursor.step(at: 40) == .keep)  // the player still reports the time before the seek
        #expect(cursor.settled == false)
        #expect(cursor.step(at: 100.1) == .keep)
        #expect(cursor.step(at: 120.05) == .jump(to: 300))
        #expect(cursor.index == 1)
        // A stale report in the space asks for the seek again.
        #expect(cursor.step(at: 120.1) == .jump(to: 300))
        #expect(cursor.settled == false)
        #expect(cursor.step(at: 300) == .keep)
        #expect(cursor.step(at: 320) == .finish)

        var away = ClipCursor(clip: twoRangeClip, index: 1)
        #expect(away.step(at: 301) == .keep)
        #expect(away.step(at: 500) == .leave)
        var empty = ClipCursor(
            clip: ClipPoint(id: "e", kind: "short", duration: 0, ranges: [], title: "", summary: "")
        )
        #expect(empty.range == nil)
        #expect(empty.step(at: 0) == .finish)

        var loop = ClipCursor(clip: twoRangeClip, index: 1, repeatMode: .group)
        #expect(loop.step(at: 310) == .keep)
        #expect(loop.step(at: 320) == .jump(to: 100))
        #expect(loop.index == 0)
        #expect(loop.step(at: 100.2) == .keep)
        #expect(loop.step(at: 120) == .jump(to: 300))
        #expect(
            ClipPoint(
                id: "h", kind: "long", pattern: "hook-to-climax", duration: 0, ranges: [],
                title: "",
                summary: ""
            ).patternLabel == "引き→山場")
        #expect(twoRangeClip.patternLabel == nil)
    }

    /// Playback stops at the space between ranges: a time observation that lands past the end
    /// is the range ending, not a seek away, and a stale report from inside the space asks for
    /// the seek again instead of playing through it (user, 2026-12-02).
    @Test func aTimePastTheEndStopsAtTheSpaceInsteadOfPlayingThroughIt() {
        var late = ClipCursor(clip: twoRangeClip, index: 0, repeatMode: .stop)
        #expect(late.step(at: 100.5) == .keep)
        #expect(late.step(at: 121.6) == .finish)
        var next = ClipCursor(clip: twoRangeClip, index: 0, repeatMode: .next)
        #expect(next.step(at: 100.5) == .keep)
        #expect(next.step(at: 120) == .jump(to: 300))
        #expect(next.step(at: 240) == .jump(to: 300))
        #expect(next.step(at: 300.2) == .keep)
        #expect(next.settled)
    }

    /// A range button in a clip group: loop that range, carry on with the next one, or stop
    /// after it (user, 2026-11-20).
    @Test func aRangeLoopsCarriesOnOrStopsAsThePanelAsks() {
        var looping = ClipCursor(clip: twoRangeClip, index: 0, repeatMode: .range)
        #expect(looping.step(at: 100.5) == .keep)
        #expect(looping.step(at: 120) == .jump(to: 100))
        #expect(looping.index == 0)
        var next = ClipCursor(clip: twoRangeClip, index: 0, repeatMode: .next)
        #expect(next.step(at: 100.5) == .keep)
        #expect(next.step(at: 120) == .jump(to: 300))
        #expect(next.index == 1)
        #expect(next.step(at: 320) == .finish)
        var stop = ClipCursor(clip: twoRangeClip, index: 0, repeatMode: .stop)
        #expect(stop.step(at: 120) == .finish)
        #expect(stop.index == 0)
    }

    @Test func readsTheApiFromTheCheckoutAndSendsTheBearer() throws {
        let root = try transcriptTestWorkRoot().appending(
            path: "clips-api-\(UUID().uuidString)", directoryHint: .isDirectory)
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: root) } }
        let folder = root.appending(path: "web-viewer", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        #expect(ClipsAPI.load(checkout: root) == nil)
        try Data("# c\nVIEWER_DOMAIN=\"v.example.test, w.example.test\"\n".utf8).write(
            to: folder.appending(path: "deploy.env"))
        try Data(#"{"CLIPS_API_TOKEN":"short"}"#.utf8).write(
            to: folder.appending(path: "secrets.json"))
        #expect(ClipsAPI.load(checkout: root) == nil)
        let token = String(repeating: "t", count: 40)
        try Data(#"{"CLIPS_API_TOKEN":"\#(token)"}"#.utf8).write(
            to: folder.appending(path: "secrets.json"))
        let api = try #require(ClipsAPI.load(checkout: root))
        #expect(api.base.absoluteString == "https://v.example.test")
        let lookup = api.lookup(videoID: "v 1", movieKey: "abc")
        #expect(lookup.url?.absoluteString == "https://v.example.test/api/clips/v%201.json?key=abc")
        #expect(lookup.value(forHTTPHeaderField: "Authorization") == "Bearer \(token)")
        #expect(ClipsAPI.domain(in: "VIEWER_DOMAIN=") == nil)
        #expect(ClipsAPI.videoID(URL(fileURLWithPath: "/m/2026_a-review.mp4")) == "2026_a-review")
    }
}

@MainActor
struct ClipsModelTests {
    static func waitUntil(_ done: () -> Bool) async throws {
        for _ in 0..<500 where !done() { try await Task.sleep(for: .milliseconds(10)) }
    }

    static let api = ClipsAPI(base: URL(string: "https://v.example.test")!, token: "t")

    /// Answers each request with the next queued reply and records the requests.
    final class Replies: @unchecked Sendable {
        private let lock = NSLock()
        private var replies: [(String, Int)]
        private(set) var requests: [String] = []
        init(_ replies: [(String, Int)]) { self.replies = replies }
        func next(_ request: URLRequest) throws -> (Data, Int) {
            lock.lock()
            defer { lock.unlock() }
            requests.append(
                "\(request.httpMethod ?? "") \(request.url?.path() ?? "")?\(request.url?.query() ?? "")"
            )
            guard !replies.isEmpty else { throw URLError(.notConnectedToInternet) }
            let (body, status) = replies.removeFirst()
            return (Data(body.utf8), status)
        }
    }

    static func model(_ replies: Replies) -> ClipsModel {
        let model = ClipsModel(api: api)
        model.fetch = { try replies.next($0) }
        model.movieKey = { _ in "k" }
        model.pollInterval = .milliseconds(1)
        return model
    }

    static let readyBody =
        #"{"status":"ready","record":{"clips":[{"id":"c1","kind":"long","duration":40,"ranges":[{"start":100,"end":120},{"start":300,"end":320}],"title":"山場","summary":"要約"}]}}"#

    @Test func pollsWhilePendingThenShowsTheClips() async throws {
        let replies = Replies([
            (#"{"status":"pending","force":false}"#, 200), (Self.readyBody, 200),
        ])
        let model = Self.model(replies)
        model.open(URL(fileURLWithPath: "/m/v1.mp4"))
        #expect(model.state == .loading)
        try await Self.waitUntil { model.clips.count == 1 }
        #expect(model.clips == [twoRangeClip])
        #expect(
            replies.requests == ["GET /api/clips/v1.json?key=k", "GET /api/clips/v1.json?key=k"])
        #expect(model.canReload)
    }

    @Test func aVideoWithoutClipsShowsThemOnceTheMacMadeThem() async throws {
        // Opened before the Mac made its clips (missing), then for a republished movie
        // (mismatch): the open video keeps asking and shows every clip when they exist.
        let replies = Replies([
            (#"{"status":"missing"}"#, 404), (#"{"status":"mismatch"}"#, 200),
            (Self.readyBody, 200),
        ])
        let model = Self.model(replies)
        model.settledInterval = .milliseconds(1)
        model.open(URL(fileURLWithPath: "/m/v1.mp4"))
        try await Self.waitUntil { model.clips.count == 1 }
        #expect(model.clips == [twoRangeClip])
        #expect(replies.requests.count == 3)
    }

    @Test func reportsMissingMismatchAndFailures() async throws {
        let model = Self.model(Replies([(#"{"status":"missing"}"#, 404)]))
        model.open(URL(fileURLWithPath: "/m/a.mp4"))
        try await Self.waitUntil { model.state == .missing }
        #expect(model.state == .missing)

        let mismatch = Self.model(Replies([(#"{"status":"mismatch"}"#, 200)]))
        mismatch.open(URL(fileURLWithPath: "/m/a.mp4"))
        try await Self.waitUntil { mismatch.state == .mismatch }
        #expect(mismatch.state == .mismatch)

        let denied = Self.model(Replies([("", 401)]))
        denied.open(URL(fileURLWithPath: "/m/a.mp4"))
        try await Self.waitUntil { denied.state != .loading }
        #expect(denied.state == .failed("切り抜きを読み込めませんでした（HTTP 401）"))

        let offline = Self.model(Replies([]))
        offline.open(URL(fileURLWithPath: "/m/a.mp4"))
        try await Self.waitUntil { offline.state != .loading }
        #expect(offline.state != .loading)
        #expect(offline.clips.isEmpty)

        let none = ClipsModel(api: nil)
        none.open(URL(fileURLWithPath: "/m/a.mp4"))
        #expect(none.state == .unavailable)
        none.open(nil)
        #expect(none.state == .idle)
        #expect(!none.canReload)
        none.reload()
        #expect(none.state == .idle)

        let early = Self.model(
            Replies([(#"{"status":"ready","record":{"clips":[],"excitement":false}}"#, 200)]))
        early.open(URL(fileURLWithPath: "/m/a.mp4"))
        try await Self.waitUntil { early.state == .noExcitement }
        #expect(early.state == .noExcitement)
    }

    @Test func theDefaultsReadFilesAndTheCheckout() async throws {
        let root = try transcriptTestWorkRoot().appending(
            path: "clips-defaults-\(UUID().uuidString)", directoryHint: .isDirectory)
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: root) } }
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let file = root.appending(path: "abc.mp4")
        try Data("abc".utf8).write(to: file)
        let model = ClipsModel(api: ClipsModel.configured)
        #expect(try model.movieKey(file) == "2e8e504c5e6b886af70f8c03cbfc31ac")
        let (data, status) = try await model.fetch(URLRequest(url: file))
        #expect(String(decoding: data, as: UTF8.self) == "abc")
        #expect(status == 0)
    }

    @Test func reloadRecomputesOnTheMacThenReadsTheNewClips() async throws {
        let replies = Replies([(Self.readyBody, 200), (Self.readyBody, 200)])
        let model = Self.model(replies)
        let asked = Asked()
        model.recompute = { await asked.add($0) }
        model.open(URL(fileURLWithPath: "/m/v1.mp4"))
        try await Self.waitUntil { model.clips.count == 1 }
        model.reload()
        #expect(model.state == .pending)
        try await Self.waitUntil { model.clips.count == 1 }
        #expect(await asked.ids == ["v1"])
        #expect(replies.requests.count == 2)

        let failed = Self.model(Replies([(Self.readyBody, 200)]))
        failed.recompute = { _ in (2, "boom") }
        failed.open(URL(fileURLWithPath: "/m/v1.mp4"))
        try await Self.waitUntil { failed.clips.count == 1 }
        try ClipsPanel(model: failed) { _, _, _ in }.inspect().find(button: "切り抜きを再計算").tap()
        try await Self.waitUntil { failed.state != .pending }
        #expect(failed.state == .failed("Macでの再計算に失敗しました（終了コード 2）"))
    }

    @Test func recomputingOnTheMacRunsTheCheckoutsClipsCommand() async throws {
        #expect(await ClipsModel.recomputeOnMac("v1", checkout: nil).output == "checkout not found")
        let root = try transcriptTestWorkRoot().appending(
            path: "clips-mac-\(UUID().uuidString)", directoryHint: .isDirectory)
        defer { #expect(throws: Never.self) { try FileManager.default.removeItem(at: root) } }
        let missing = await ClipsModel.recomputeOnMac("v1", checkout: root)
        #expect(missing.status == -1)
        try FileManager.default.createDirectory(
            at: root.appending(path: "web-viewer"), withIntermediateDirectories: true)
        // No package.json there, so bun refuses the script instead of computing anything.
        #expect(await ClipsModel.recomputeOnMac("v1", checkout: root).status != 0)
    }

    @Test func theSessionPlaysEveryRangeOfAClipInOrder() throws {
        let model = ClipsModel(api: nil)
        let session = PlaybackSession(clips: model)
        #expect(model.start(twoRangeClip, range: 5) == 300)
        model.stop()
        #expect(model.cursor == nil)
        #expect(model.step(at: 1) == .keep)
        session.play(twoRangeClip, range: 0, repeatMode: .next)
        #expect(model.cursor?.index == 0)
        session.updateCue(at: 110)
        session.updateCue(at: 120)
        #expect(model.cursor?.index == 1)
        session.updateCue(at: 310)
        session.updateCue(at: 320)
        #expect(model.cursor == nil)
        #expect(session.player.rate == 0)
        session.play(twoRangeClip, range: 1, repeatMode: .next)
        session.updateCue(at: 305)
        session.updateCue(at: 10)
        #expect(model.cursor == nil)
        session.play(twoRangeClip, range: 1, repeatMode: .group)
        session.updateCue(at: 310)
        session.updateCue(at: 320)
        #expect(model.cursor?.index == 0)
        #expect(model.cursor?.repeatMode == .group)
    }

    @Test func thePanelListsClipsWithTheirLengthsAndRanges() async throws {
        let model = Self.model(Replies([(Self.readyBody, 200)]))
        model.open(URL(fileURLWithPath: "/m/v1.mp4"))
        try await Self.waitUntil { model.clips.count == 1 }
        var played: [String] = []
        let panel = ClipsPanel(model: model) { _, index, mode in
            played.append("\(index) \(mode)")
        }
        #expect(panel.note == "1件")
        try panel.inspect().find(viewWithAccessibilityLabel: "山場をループ再生（40.0秒）").button().tap()
        try panel.inspect().find(viewWithAccessibilityLabel: "山場を1回だけ再生").button().tap()
        try panel.inspect().find(button: "2. 05:00.000〜（20.0秒）").tap()
        // A range button follows the panel's mode, which starts at looping that range.
        #expect(played == ["0 group", "0 next", "1 range"])
        // The second line: where the clip plays, its length, band and ranges.
        #expect(
            try panel.inspect().find(text: "01:40.000–05:20.000・40.0秒・長尺 30〜90秒・2区間").string()
                == "01:40.000–05:20.000・40.0秒・長尺 30〜90秒・2区間")
        _ = model.start(twoRangeClip, range: 1, repeatMode: .next)
        #expect(panel.note == "再生中: 山場（40.0秒・区間2/2、20.0秒の区間）")
        _ = model.start(twoRangeClip, range: 0, repeatMode: .group)
        #expect(panel.note == "ループ再生中: 山場（40.0秒・区間1/2、20.0秒の区間）")
        _ = model.start(twoRangeClip, range: 0, repeatMode: .range)
        #expect(panel.note == "区間ループ再生中: 山場（40.0秒・区間1/2、20.0秒の区間）")
        model.stop()
        var sought: [Double] = []
        var selected = 0
        let row = ClipRow(
            clip: twoRangeClip, cursor: nil, play: { _, _, _ in }, selected: true,
            select: { selected += 1 })
        try row.inspect().vStack().callOnTapGesture()
        #expect(selected == 1)
        #expect(row.fill == Color.secondary.opacity(0.16))
        let hovered = ClipRow(clip: twoRangeClip, cursor: nil, play: { _, _, _ in }, hovering: true)
        #expect(hovered.fill == Color.secondary.opacity(0.16))
        let resting = ClipRow(clip: twoRangeClip, cursor: nil) { _, _, _ in }
        #expect(resting.fill == Color.secondary.opacity(0.08))
        // A range button follows the row's mode: stopping after the range it plays.
        var stopped: [String] = []
        let stopping = ClipRow(
            clip: twoRangeClip, cursor: nil,
            play: { _, index, mode in stopped.append("\(index) \(mode)") }, rangeMode: .stop)
        try stopping.inspect().find(button: "2. 05:00.000〜（20.0秒）").tap()
        #expect(stopped == ["1 stop"])
        let seeking = ClipsPanel(model: model, play: { _, _, _ in }, seek: { sought.append($0) })
        try seeking.inspect().find(ClipRow.self).vStack().callOnTapGesture()
        #expect(sought == [100])
        let story = ClipPoint(
            id: "s", kind: "short", pattern: "climax-first", duration: 12,
            ranges: [ClipRange(start: 0, end: 12)], title: "t", summary: "s")
        #expect(
            ClipRow(clip: story, cursor: nil) { _, _, _ in }.lengthLabel
                == "12.0秒・短尺 10〜30秒・山場→経緯")
        // A climax-first clip plays its later range first; the span covers both.
        let climax = ClipPoint(
            id: "c", kind: "15-30", pattern: "climax-first", duration: 20,
            ranges: [ClipRange(start: 791, end: 801), ClipRange(start: 776, end: 786)], title: "t",
            summary: "s")
        #expect(
            ClipRow(clip: climax, cursor: nil) { _, _, _ in }.detailLabel
                == "12:56.000–13:21.000・20.0秒・15〜30秒・山場→経緯・2区間")
        #expect(
            ClipRow(
                clip: ClipPoint(
                    id: "e", kind: "short", duration: 0, ranges: [], title: "t", summary: "s"),
                cursor: nil
            ) { _, _, _ in }.detailLabel == "0.0秒・短尺 10〜30秒")
        let notes = [
            ClipsModel.State.idle, .loading, .ready([]), .pending, .mismatch, .missing,
            .noExcitement, .unavailable,
            .failed("x"),
        ].map { state in
            ClipsPanel.note(for: state)
        }
        #expect(
            notes == [
                "", "読み込み中…", "切り抜きに向く区間が見つかりませんでした", "計算中です（Macで1時間ほどかかります）…",
                "Web版の動画と内容が異なるため表示できません", "この動画の切り抜きはまだありません（Macで作成されると表示されます）",
                "盛り上がりデータがまだないため作成できません（計算して同期した後、Macで作成されます）", "Web版の接続設定がありません",
                "読み込めませんでした: x",
            ])
    }
}

@Test func theTimelineIsNeverTallerThanItsContent() {
    // 10-30: the clips list squeezed the timeline to nothing; with a list open it keeps its height.
    let open = Chrome.timelineHeights(content: 300, clipsOpen: true)
    #expect(open.min == 123)
    #expect(open.max == 123)
    let short = Chrome.timelineHeights(content: 60, clipsOpen: true)
    #expect(short.min == 60)
    #expect(short.max == 60)
    // 11-09: on the summary and transcript tabs a blank space opened under the timeline.
    let closed = Chrome.timelineHeights(content: 300, clipsOpen: false)
    #expect(closed.min == nil)
    #expect(closed.max == 300)
}

actor Asked {
    private(set) var ids: [String] = []
    func add(_ id: String) -> (status: Int32, output: String) {
        ids.append(id)
        return (0, "")
    }
}
