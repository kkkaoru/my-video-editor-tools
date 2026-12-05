import Foundation
import SwiftUI
import Testing
import ViewInspector

@testable import TranscriptViewer

/// The 動画 window: two retrieval types, and every queue command behind the four controls.
@MainActor
struct VideoIntakeTests {
    static let status = """
        7000000000000000002: running, 3/26 steps, last asr, next analysis, upload-original, voice-repair
          finish: 11-19 03:32 (left 3h55m, elapsed 2h43m)
          analysis: 40% (estimate: 4 min of a typical 11 min)
        7000000000000000001: done, 26/26 steps, last retire-renders, next -
        """

    static func model(_ answer: @escaping (String) async -> (Int32, String)) -> VideoIntakeModel {
        // No defaults: a test neither reads nor writes the operator's saved session choices.
        let model = VideoIntakeModel(checkout: URL(fileURLWithPath: "/checkout"), defaults: nil)
        model.run = { command in await answer(command) }
        return model
    }

    /// A model whose session choices live in ``defaults``, for the ones that persist.
    static func model(
        defaults: UserDefaults, _ answer: @escaping (String) async -> (Int32, String)
    ) -> VideoIntakeModel {
        let model = VideoIntakeModel(checkout: URL(fileURLWithPath: "/checkout"), defaults: defaults)
        model.run = { command in await answer(command) }
        return model
    }

    /// The remaining mandatory edit answered, so a test can reach the button.
    static func choose(_ model: VideoIntakeModel) {
        model.speechCorrection = true
    }

    @Test func theRunnerStatusBecomesJobsWithTheirNextStep() {
        let jobs = VideoIntakeModel.parsed(Self.status)
        #expect(jobs.map(\.id) == ["7000000000000000002", "7000000000000000001"])
        #expect(jobs[0].state == "running")
        #expect(jobs[0].nextStep == "analysis")
        // The estimate belongs to the job above it; a step line is not a job.
        #expect(jobs[0].finish == "11-19 03:32 (left 3h55m, elapsed 2h43m)")
        #expect(jobs[0].finishStamp == "11-19 03:32")
        #expect(jobs[0].remainingSeconds == 3 * 3600 + 55 * 60)
        #expect(jobs[0].elapsedSeconds == 2 * 3600 + 43 * 60)
        #expect(jobs[1].finish == nil)
        #expect(jobs[1].nextStep == nil)
        #expect(VideoIntakeModel.parsed("runner started\nnonsense\n").isEmpty)
    }

    @Test func aStageLinePrintedBeforeTheEstimateSurvivesIt() {
        // The status prints a paused queue's own line above its estimate, and the estimate line
        // rebuilds the job: dropping its stages there would hide the only progress the row has.
        let output = """
            7000000000000000003: ready, 0/33 steps, last -, next audio-clock, clocks, yolo-track
              queue: paused (no step is launched until resume)
              finish: 12-02 07:19 (left 5h23m, elapsed 0h00m)
            """
        let jobs = VideoIntakeModel.parsed(output)
        #expect(jobs.count == 1)
        #expect(jobs[0].stages == ["queue: paused (no step is launched until resume)"])
        #expect(jobs[0].finishStamp == "12-02 07:19")
    }

    @Test func theMeasuredPercentagesAreVisibleInTheRow() async throws {
        // The window shows the runner's per-step lines, not just the step counts: this is the
        // surface the user reads while a recording processes.
        let status = """
            7000000000000000005: running, 1/33 steps, last audio-clock, next clocks, yolo-track
              finish: 12-02 07:45 (left 5h23m, elapsed 0h00m)
              clocks: 57% (read of 2026-12-01_18-30-49_JST_replay-7714265619289443124.mp4)
            """
        let model = Self.model { _ in (0, status) }
        await model.refresh()
        #expect(model.jobs.first?.stages == ["clocks: 57% (read of 2026-12-01_18-30-49_JST_replay-7714265619289443124.mp4)"])
        let view = VideoIntakeView(model: model)
        let shown = try view.inspect().find(
            text: "clocks: 57% (read of 2026-12-01_18-30-49_JST_replay-7714265619289443124.mp4)"
        )
        #expect(try shown.string().contains("clocks: 57%"))
    }

    @Test func aFailedIntakeIsNotAJobAndBecomesTheStatusLine() async {
        // The launcher exits zero as soon as the intake starts, so only this line says the click
        // queued nothing.
        let output = """
            intake-failed: intake-20261122200155: tiktok-intake: TikTok listing failed (exit 1): no message
            """
        #expect(VideoIntakeModel.parsed(output).isEmpty)
        #expect(
            VideoIntakeModel.intakeFailure(output)
                == "取り込みを開始できませんでした: intake-20261122200155: tiktok-intake: TikTok listing failed (exit 1): no message"
        )
        #expect(VideoIntakeModel.intakeFailure(Self.status) == nil)
        let model = Self.model { _ in (0, Self.status + "\n" + output) }
        await model.refresh()
        #expect(model.status.hasPrefix("取り込みを開始できませんでした: intake-20261122200155"))
        // Both status scripts answer the same stub, so each job is listed once per script.
        let ids: Set<String> = Set(model.jobs.map(\.id))
        #expect(ids == ["7000000000000000002", "7000000000000000001"])
    }

    @Test func theSameLineCarriesTheStepsItFinishedAndTheLastOne() {
        let jobs = VideoIntakeModel.parsed(Self.status)
        #expect(jobs[0].stepCounts?.done == 3)
        #expect(jobs[0].stepCounts?.total == 26)
        #expect(jobs[0].lastStep == "asr")
        #expect(jobs[1].lastStep == "retire-renders")
        #expect(VideoIntakeModel.parsed("1: running, next asr")[0].stepCounts == nil)
        #expect(VideoIntakeModel.parsed("1: running, 0/0 steps")[0].stepCounts == nil)
    }

    @Test func aListedVideoFindsItsJobByTheRecordingIDItCarries() async {
        let model = Self.model { _ in (0, Self.status) }
        await model.refresh()
        #expect(model.job(for: "replay-7000000000000000002")?.state == "running")
        #expect(model.job(for: "youtube-7000000000000000001")?.state == "done")
        #expect(model.job(for: "replay-7000000000000000009") == nil)
        #expect(model.job(for: nil) == nil)
    }

    @Test func aSourceDownloadFindsItsJobByTheIDInItsFilename() async {
        // The pipeline's source file has no `-review` suffix, so it carries no recording ID; the
        // row still has to find its job or the progress never shows (user, 2026-12-02).
        let model = Self.model { _ in (0, Self.status) }
        await model.refresh()
        let source = URL(
            fileURLWithPath: "/media/2026-12-01_18-30-49_JST_replay-7000000000000000002.mp4")
        #expect(model.job(forMovie: source)?.state == "running")
        #expect(model.job(forMovie: URL(fileURLWithPath: "/media/other.mp4")) == nil)
    }

    @Test func theJobsNoListedRecordingCoversAreThePendingOnes() async {
        let model = Self.model { _ in (0, Self.status) }
        await model.refresh()
        // A listed movie covers the job its recording ID ends with; the rest are still being made.
        let pending = model.pendingJobs(held: ["replay-7000000000000000002"])
        #expect(Set(pending.map(\.id)) == ["7000000000000000001"])
        #expect(
            model.pendingJobs(held: [
                "replay-7000000000000000002", "youtube-7000000000000000001",
            ]).isEmpty)
    }

    @Test func theTimingCountsDownAndUpFromTheRunnersNumbers() {
        #expect(VideoIntakeModel.clock("3h55m"[...]) == 3 * 3600 + 55 * 60)
        #expect(VideoIntakeModel.clock("45s"[...]) == 45)
        #expect(VideoIntakeModel.clock("unknown"[...]) == nil)
        #expect(VideoIntakeModel.clockText(0) == "0:00:00")
        #expect(VideoIntakeModel.clockText(3 * 3600 + 47 * 60 + 12) == "3:47:12")
        #expect(
            VideoIntakeModel.timing(remaining: 600, elapsed: 120, drift: 30)
                == "残り 0:09:30 ・ 経過 0:02:30")
        // Never counts past zero left, nor below zero spent.
        #expect(
            VideoIntakeModel.timing(remaining: 10, elapsed: 0, drift: 60)
                == "残り 0:00:00 ・ 経過 0:01:00")
        #expect(VideoIntakeModel.timing(remaining: nil, elapsed: nil, drift: 0) == nil)
    }

    @Test func tiktokTakesNoInputAndYouTubeNeedsItsLinks() {
        let model = Self.model { _ in (0, "") }
        // The creator is the private handle file; nothing is typed in and nothing is chosen: the
        // three edits belong to the YouTube intake, so TikTok starts on the button alone.
        #expect(model.canStart)
        #expect(model.blockedReason == nil)
        model.source = .youtube
        #expect(!model.canStart)
        #expect(model.blockedReason?.contains("URL") == true)
        model.urls = "https://www.youtube.com/watch?v=abcdefghijk\n"
        // The remaining edit is a mandatory choice, so an unchosen YouTube intake cannot start.
        #expect(!model.canStart)
        #expect(model.blockedReason?.contains("発話音声補正") == true)
        Self.choose(model)
        #expect(model.canStart)
        // Without a checkout there is nothing to run.
        #expect(!VideoIntakeModel(checkout: nil).canStart)
    }

    /// A grayed 取得 with nothing said about why is what hid this: the TikTok side was waiting
    /// for the three choices its own window never offers.
    @Test func theTikTokWindowCanStartWithoutChoosingTheYouTubeEdits() async throws {
        var commands: [String] = []
        let model = Self.model { command in
            commands.append(command)
            return (0, "")
        }
        let view = VideoIntakeView(model: model)
        let button = try view.inspect().find(viewWithAccessibilityLabel: "動画を取り込む").button()
        #expect(!button.isDisabled())
        #expect(throws: (any Error).self) {
            try view.inspect().find(viewWithAccessibilityIdentifier: "intake-blocked")
        }
        await model.start()
        #expect(
            commands.contains { $0.hasPrefix("cd '/checkout' && bash scripts/tiktok-requests.sh") }
        )
    }

    @Test func aDisabledButtonSaysWhatItWaitsFor() async throws {
        let model = Self.model { _ in (0, "") }
        model.source = .youtube
        let view = VideoIntakeView(model: model)
        let button = try view.inspect().find(viewWithAccessibilityLabel: "動画を取り込む").button()
        #expect(button.isDisabled())
        let hint = try view.inspect().find(viewWithAccessibilityIdentifier: "intake-blocked").text()
        #expect(try hint.string().contains("URL"))
    }

    @Test func theChoicesReachTheScriptAndAPortraitSourceSkipsTheDisplayMenu() {
        let model = Self.model { _ in (0, "") }
        model.removeSubtitles = false
        model.removeBGM = true
        model.silenceCut = true
        model.speechCorrection = false
        // A wide source needs the display choice, which the portrait one does not offer.
        model.aspect = .landscape
        model.display = .character
        let flags =
            "--speakers 1 --aspect landscape --display character"
            + " --speech-correction off --subtitles on --bgm off --silence-cut on"
        #expect(model.options == flags)
        model.speakers = 3
        model.aspect = .portrait
        #expect(!model.displayApplies)
        #expect(!model.options.contains("--display"))
        #expect(model.options.contains("--speakers 3"))
    }

    @Test func thePatternMenuReplacesTheDisplayChoiceAndIsYouTubeOnly() {
        let model = Self.model { _ in (0, "") }
        model.aspect = .landscape
        model.display = .character
        // The pattern is off until someone asks for it, so the menu still decides.
        #expect(model.layoutApplies == false)
        model.source = .youtube
        #expect(model.layoutApplies)
        #expect(model.options.contains("--display character"))
        model.layout = .bust
        #expect(model.options.contains("--display bust"))
        #expect(!model.options.contains("--display character"))
        // The new pattern keeps the game screen whole between bars.
        model.layout = .screen
        #expect(model.options.contains("--display screen"))
        #expect(!model.options.contains("--display bust"))
        // The TikTok retrieval does not measure a window, so it keeps the menu.
        model.source = .tiktok
        #expect(!model.layoutApplies)
        #expect(model.options.contains("--display character"))
        // A portrait source keeps its frame: no menu and no pattern.
        model.source = .youtube
        model.aspect = .portrait
        #expect(!model.layoutApplies)
        #expect(!model.options.contains("--display"))
    }

    @Test func theChosenSubtitleCombinationIsCarriedIntoTheRecording() {
        let model = Self.model { _ in (0, "") }
        model.source = .youtube
        model.urls = "https://www.youtube.com/watch?v=EbOJTPjMUsA"
        model.aspect = .landscape
        model.layout = .screen
        // A combination is a preset that pairs a style with colours; it is passed whole, so the
        // pipeline draws it without needing the Viewer's catalog.
        #expect(model.combinations.allSatisfy { $0.kind == .combination })
        #expect(model.captionPresetJSON == nil)
        model.captionPreset = "large-sunset"
        let carried = model.captionPresetJSON
        #expect(carried?.contains("\"preset\":\"large-sunset\"") == true)
        #expect(carried?.contains("\"style\"") == true)
        #expect(model.options.contains("--caption-preset '"))
        #expect(model.options.contains("--display screen"))
        // A preset the catalog no longer has is not passed.
        model.captionPreset = "gone"
        #expect(model.captionPresetJSON == nil)
        #expect(!model.options.contains("--caption-preset"))
    }

    @Test func thePatternAndTheCombinationPersistBetweenWindows() throws {
        let defaults = try #require(UserDefaults(suiteName: "intake-pattern-\(UUID())"))
        let model = Self.model(defaults: defaults) { _ in (0, "") }
        model.layout = .screen
        model.captionPreset = "wide-gold"
        let reopened = Self.model(defaults: defaults) { _ in (0, "") }
        #expect(reopened.layout == .screen)
        #expect(reopened.captionPreset == "wide-gold")
    }

    @Test func theTikTokButtonStartsTheIntakeScriptWithTheSessionChoices() async {
        var commands: [String] = []
        let model = Self.model { command in
            commands.append(command)
            // Both intake scripts print the same lines; only the TikTok one holds these jobs.
            guard command.hasSuffix("status") else { return (0, "started") }
            return command.contains("tiktok-requests.sh") ? (0, Self.status) : (0, "")
        }
        model.removeSubtitles = false
        await model.start()
        // A GUI process starts outside the checkout: the command must change into it first.
        #expect(
            commands.first
                == "cd '/checkout' && bash scripts/tiktok-requests.sh"
                + " --subtitles on --bgm off --silence-cut on")
        #expect(model.jobs.count == 2)
        #expect(model.status.contains("バックグラウンド"))
    }

    @Test func theDebugButtonShowsWhatAnImportWouldUse() async {
        let model = Self.model { command in
            command.hasSuffix("debug")
                ? (0, "checkout: /checkout\nrunner: ticking\n") : (1, "boom")
        }
        await model.runDebug()
        #expect(model.debugText.contains("runner: ticking"))
        let refused = Self.model { _ in (1, "no yt-dlp") }
        await refused.runDebug()
        #expect(refused.debugText.contains("デバッグに失敗"))
        #expect(refused.debugText.contains("no yt-dlp"))
    }

    @Test func theYouTubeButtonPassesEveryPastedLink() async {
        var commands: [String] = []
        let model = Self.model { command in
            commands.append(command)
            return (0, "")
        }
        model.source = .youtube
        Self.choose(model)
        model.removeBGM = false
        model.silenceCut = false
        model.urls = "https://www.youtube.com/watch?v=abcdefghijk\nhttps://youtu.be/zyxwvutsrqp"
        await model.start()
        let flags =
            " --speakers 1 --aspect auto --display fixed"
            + " --speech-correction on --subtitles off --bgm on --silence-cut off"
        let links = " 'https://www.youtube.com/watch?v=abcdefghijk' 'https://youtu.be/zyxwvutsrqp'"
        #expect(
            commands.first == "cd '/checkout' && bash scripts/youtube-requests.sh\(flags)\(links)")
    }

    @Test func theFourControlsDriveTheQueuesOwnCommands() async {
        var commands: [String] = []
        let model = Self.model { command in
            commands.append(command)
            return (0, Self.status)
        }
        let running = VideoIntakeModel.parsed(Self.status)[0]
        // Every action ends by refreshing the status, so only the actions themselves are compared.
        func actions() -> [String] {
            commands.filter { !$0.hasSuffix("status") }
                .map { $0.replacingOccurrences(of: "cd '/checkout' && ", with: "") }
        }
        await model.pause(running)
        #expect(
            actions() == [
                "\(VideoIntakeModel.queueCommand) drain 7000000000000000002 --reason operator"
                    + " && \(VideoIntakeModel.queueCommand) pause 7000000000000000002"
            ])
        let queueCmd = VideoIntakeModel.queueCommand
        await model.resume(running)
        let expectedResume =
            "\(queueCmd) undrain 7000000000000000002"
            + " && \(queueCmd) resume 7000000000000000002"
            + " && bash scripts/tiktok-requests.sh ensure-runner"
        #expect(actions().last == expectedResume)
        await model.cancel(running)
        let expectedCancel =
            "\(queueCmd) drain 7000000000000000002 --reason operator; "
            + "\(queueCmd) remove \(VideoIntakeModel.queue) 7000000000000000002"
        #expect(actions().last == expectedCancel)
        await model.retry(running)
        let expectedRetry =
            "\(queueCmd) unhold 7000000000000000002; "
            + "\(queueCmd) redo \(VideoIntakeModel.queue) 7000000000000000002 --from analysis"
            + " && bash scripts/tiktok-requests.sh ensure-runner"
        #expect(actions().last == expectedRetry)
        // Nothing left to run: the retry says so instead of guessing a step.
        await model.retry(VideoIntakeModel.parsed(Self.status)[1])
        #expect(actions().count == 4)
        #expect(model.status.contains("再試行する工程がありません"))
    }

    @Test func aRefusedCommandIsReportedWithItsLastLine() async {
        let model = Self.model { command in
            command.hasSuffix("status")
                ? (0, Self.status) : (1, "some noise\nqueue is locked")
        }
        Self.choose(model)
        await model.start()
        #expect(model.status.contains("queue is locked"))
    }

    @Test func theWindowOffersBothRetrievalTypesAndTheFourControls() async throws {
        let model = Self.model { _ in (0, Self.status) }
        await model.refresh()
        let view = VideoIntakeView(model: model)
        #expect(throws: Never.self) {
            try view.inspect().find(viewWithAccessibilityLabel: "取得元").picker()
        }
        #expect(throws: Never.self) {
            try view.inspect().find(viewWithAccessibilityLabel: "動画を取り込む").button()
        }
        // The TikTok side asks for nothing but the button.
        #expect(throws: Never.self) {
            try view.inspect().find(text: VideoIntakeModel.Source.tiktok.note)
        }
        #expect(throws: Never.self) {
            try view.inspect().find(viewWithAccessibilityLabel: "動作確認").button()
        }
        // The estimate the runner computes is shown, and the countdown ticks from it.
        #expect(throws: Never.self) {
            try view.inspect().find(text: "推定終了 11-19 03:32")
        }
        for control in ["一時停止", "再開", "取り消す", "再試行"] {
            #expect(throws: Never.self) {
                try view.inspect()
                    .find(viewWithAccessibilityLabel: "7000000000000000002 を\(control)")
                    .button()
            }
        }
    }
}
