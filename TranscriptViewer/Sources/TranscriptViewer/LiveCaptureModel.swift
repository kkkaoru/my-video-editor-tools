import AppKit
import Foundation
import Observation

/// One registered live stream: its capture's state file and the chunks cut so far.
struct LiveCapture: Identifiable, Equatable {
    struct Chunk: Identifiable, Equatable {
        let index: Int
        let start: Double
        let end: Double
        let state: String
        var id: Int { index }
        var span: String {
            let from = LiveCapture.clock(start), to = LiveCapture.clock(end)
            return "\(from)–\(to) \(state == "pending" ? "取得待ち" : state)"
        }
    }

    let id: String
    let job: URL
    let status: String
    let chunkSeconds: Double
    let backSeconds: Double?
    let root: String?
    let queue: String?
    let chunks: [Chunk]

    static func clock(_ seconds: Double) -> String {
        let total = max(0, Int(seconds))
        return String(format: "%d:%02d:%02d", total / 3600, (total % 3600) / 60, total % 60)
    }

    /// The minutes of the stream that have been acquired, so a clip can be chosen inside them.
    var acquiredSeconds: Double { chunks.last?.end ?? 0 }
}

/// The checkout's live captures: reading their state, driving capture and processing, and cutting
/// a clip from the acquired and processed ranges of one stream.
@MainActor @Observable
final class LiveCaptureModel {
    private(set) var captures: [LiveCapture] = []
    private(set) var status = ""
    private(set) var busy = false
    /// Processing runs as the queue's own loop beside the capture, so neither waits on the other
    /// (user, 2026-12-05).
    private(set) var processing = false
    /// Keeps both alive while the sheet is open: a capture whose run died is relaunched from its
    /// last chunk, and processing is restarted beside it (user, 2026-12-05).
    var supervising = true
    var root = "/Volumes/m.2-ssd/movie/youtube"
    let checkout: URL?

    /// Every capture's commands run in the checkout, which owns `.venv` and the ffmpeg paths.
    init(checkout: URL? = VideoIntakeModel.checkoutOfApp()) {
        self.checkout = checkout
        if checkout == nil { status = "TranscriptViewer のチェックアウトが見つかりません。" }
    }

    var work: URL? { checkout?.appendingPathComponent("edits/work/youtube-live") }
    var queue: URL? { work?.appendingPathComponent("queue.json") }

    /// The processing runner's command: the queue loop that takes each published chunk, so the
    /// capture never waits for processing and processing never waits for the capture.
    nonisolated static func processingCommand(checkout: URL, queue: URL, log: URL) -> String {
        let defaults = checkout.appendingPathComponent(
            "edits/work/recording-pipeline/DEFAULTS-v1.json")
        return "cd \(quoted(checkout.path)) && PYTHONPATH=src"
            + " nohup .venv/bin/python -m replay.recording_queue run"
            + " --queue \(quoted(queue.path)) --defaults \(quoted(defaults.path))"
            + " >> \(quoted(log.path)) 2>&1 &"
    }

    /// How a running process of a job is recognised, for keeping it alive.
    nonisolated static func capturePattern(job: URL) -> String {
        "youtube_live capture \(job.path)"
    }

    nonisolated static func processingPattern(queue: URL) -> String {
        "recording_queue run --queue \(queue.path)"
    }

    nonisolated static func quoted(_ text: String) -> String {
        "'" + text.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }

    /// The capture's state files, newest first: a job directory holds one `live.json`.
    nonisolated static func parsed(directory: URL) -> [LiveCapture] {
        let files =
            (try? FileManager.default.contentsOfDirectory(
                at: directory, includingPropertiesForKeys: nil)) ?? []
        return files.compactMap { folder -> LiveCapture? in
            let job = folder.appendingPathComponent("live.json")
            guard let data = try? Data(contentsOf: job),
                let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                let id = object["videoId"] as? String
            else { return nil }
            let chunks = (object["chunks"] as? [[String: Any]] ?? []).compactMap {
                item -> LiveCapture.Chunk? in
                guard let index = item["index"] as? Int,
                    let start = item["start"] as? Double,
                    let end = item["end"] as? Double
                else { return nil }
                return LiveCapture.Chunk(
                    index: index, start: start, end: end,
                    state: item["state"] as? String ?? "pending")
            }
            return LiveCapture(
                id: id, job: job,
                status: object["status"] as? String ?? "unknown",
                chunkSeconds: object["chunkSeconds"] as? Double ?? 600,
                backSeconds: object["backSeconds"] as? Double,
                root: object["root"] as? String,
                queue: object["queue"] as? String,
                chunks: chunks.sorted { $0.index < $1.index })
        }.sorted { $0.id < $1.id }
    }

    func refresh() async {
        guard let work else { return }
        captures = Self.parsed(directory: work)
    }

    func start(url: String, backMinutes: Int?, chunkMinutes: Int) async {
        guard let checkout, let work, let queue else { return }
        busy = true
        defer { busy = false }
        var command =
            "cd \(Self.quoted(checkout.path)) && PYTHONPATH=src .venv/bin/python -m replay.youtube_live"
        command += " --work \(Self.quoted(work.path)) --root \(Self.quoted(root))"
        command += " --queue \(Self.quoted(queue.path)) --ytdlp .venv/bin/yt-dlp"
        command += " --ffmpeg ffmpeg --ffprobe ffprobe"
        command += " register \(Self.quoted(url)) --chunk-minutes \(chunkMinutes)"
        if let backMinutes { command += " --back-minutes \(backMinutes)" }
        let (code, output) = await VideoIntakeModel.shell(command)
        guard code == 0 else {
            status = "登録できませんでした: \(Self.lastLine(output))"
            return
        }
        let job = String(output.split(whereSeparator: \.isNewline).last ?? "")
            .trimmingCharacters(in: .whitespaces)
        status = "登録しました。取得を開始します。"
        await launch(job: job)
    }

    /// The capture itself: detached, so its long run holds no sheet open and no button down.
    private func launch(job: String) async {
        guard let checkout, let work, let queue, !job.isEmpty else { return }
        let directory = URL(fileURLWithPath: job).deletingLastPathComponent()
        var command =
            "cd \(Self.quoted(checkout.path)) && PYTHONPATH=src nohup .venv/bin/python -m replay.youtube_live"
        command += " --work \(Self.quoted(work.path)) --root \(Self.quoted(root))"
        command += " --queue \(Self.quoted(queue.path)) --ytdlp .venv/bin/yt-dlp"
        command += " --ffmpeg ffmpeg --ffprobe ffprobe"
        command += " capture \(Self.quoted(job)) >> \(Self.quoted(directory.appendingPathComponent("capture.log").path)) 2>&1 &"
        _ = await VideoIntakeModel.shell(command)
        await refresh()
    }

    /// Whether the queue loop is running now, so the sheet shows the truth rather than a flag.
    func refreshProcessing() async {
        guard let queue else { return }
        let (code, _) = await VideoIntakeModel.shell(
            "pgrep -f \(Self.quoted(Self.processingPattern(queue: queue))) > /dev/null 2>&1")
        processing = code == 0
    }

    /// Starts or stops the background processing beside the capture (user, 2026-12-05).
    func setProcessing(_ wanted: Bool) async {
        guard let checkout, let work, let queue else { return }
        if wanted {
            let log = work.appendingPathComponent("processing.log")
            _ = await VideoIntakeModel.shell(
                Self.processingCommand(checkout: checkout, queue: queue, log: log))
            status = "バックグラウンド処理を開始しました。"
        } else {
            _ = await VideoIntakeModel.shell(
                "pkill -f \(Self.quoted(Self.processingPattern(queue: queue)))")
            status = "バックグラウンド処理を停止しました。"
        }
        await refreshProcessing()
    }

    /// One supervision pass: a capture whose run died is relaunched from its last chunk, and
    /// processing is kept running beside it (user, 2026-12-05).
    func supervise() async {
        await refresh()
        await refreshProcessing()
        guard supervising, queue != nil else { return }
        for capture in captures where capture.status == "running" {
            let (code, _) = await VideoIntakeModel.shell(
                "pgrep -f \(Self.quoted(Self.capturePattern(job: capture.job))) > /dev/null 2>&1")
            if code != 0 {
                status = "取得が止まっていたので再開します: \(capture.id)"
                await launch(job: capture.job.path)
            }
        }
        if !captures.isEmpty, !processing { await setProcessing(true) }
        await refresh()
    }

    func control(_ action: String, capture: LiveCapture) async {
        guard let checkout, !busy else { return }
        busy = true
        defer { busy = false }
        let command =
            "cd \(Self.quoted(checkout.path)) && PYTHONPATH=src .venv/bin/python -m replay.youtube_live"
            + " \(action) \(Self.quoted(capture.job.path))"
        let (code, output) = await VideoIntakeModel.shell(command)
        if code != 0 {
            status = "\(action) できませんでした: \(Self.lastLine(output))"
        } else if action == "resume" || action == "restart" {
            // A resumed capture is a new run; restart continues from the last acquired chunk.
            await launch(job: capture.job.path)
        }
        await refresh()
    }

    /// A clip group over the stream's minutes, cut from each chunk's own original and joined.
    func makeClip(capture: LiveCapture, from: Int, to: Int, name: String) async {
        guard let checkout, !busy else { return }
        busy = true
        defer { busy = false }
        var command =
            "cd \(Self.quoted(checkout.path)) && PYTHONPATH=src .venv/bin/python -m replay.youtube_live"
        command += " --root \(Self.quoted(capture.root ?? root)) --ffmpeg ffmpeg"
        command += " clips \(Self.quoted(capture.job.path)) --from \(from) --to \(to)"
        command += " --name \(Self.quoted(name.isEmpty ? "clip" : name)) --render"
        let (code, output) = await VideoIntakeModel.shell(command)
        let clip = output.split(whereSeparator: \.isNewline)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .last { $0.hasSuffix(".mp4") }
        if code != 0 || clip == nil {
            status = "切り抜きを作れませんでした: \(Self.lastLine(output))"
            return
        }
        status = "切り抜きを作りました。再生します。"
        NSWorkspace.shared.open(URL(fileURLWithPath: clip!))
    }

    nonisolated static func lastLine(_ output: String) -> String {        output.split(whereSeparator: \.isNewline)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .last { !$0.isEmpty } ?? "出力なし"
    }
}
