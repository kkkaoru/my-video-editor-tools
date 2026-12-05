import Foundation
import Testing

@testable import TranscriptViewer

/// The viewer keeps a capture and its processing alive in the background, so the commands it
/// runs and the way it recognises a live process have to stay exact (user, 2026-12-05).
struct LiveCaptureCommandTests {
    private let checkout = URL(fileURLWithPath: "/checkout")
    private let queue = URL(fileURLWithPath: "/checkout/edits/work/youtube-live/queue.json")
    private let log = URL(fileURLWithPath: "/checkout/edits/work/youtube-live/processing.log")

    @Test func processingRunsTheQueuesOwnLoopWithItsDefaults() {
        let command = LiveCaptureModel.processingCommand(
            checkout: checkout, queue: queue, log: log)
        #expect(command.contains("replay.recording_queue run"))
        #expect(command.contains("--queue '/checkout/edits/work/youtube-live/queue.json'"))
        #expect(
            command.contains(
                "--defaults '/checkout/edits/work/recording-pipeline/DEFAULTS-v1.json'"))
        // Detached: the sheet closing must not stop processing.
        #expect(command.contains("nohup"))
        #expect(command.hasSuffix("&"))
    }

    @Test func aRunningJobIsRecognisedByItsOwnPaths() {
        let job = URL(fileURLWithPath: "/checkout/edits/work/youtube-live/abc/live.json")
        #expect(
            LiveCaptureModel.capturePattern(job: job)
                == "youtube_live capture /checkout/edits/work/youtube-live/abc/live.json")
        #expect(
            LiveCaptureModel.processingPattern(queue: queue)
                == "recording_queue run --queue /checkout/edits/work/youtube-live/queue.json")
    }
}
