import Foundation
import Observation
import TranscriptCore

/// The 動画 window: two ways to bring videos in, and the background jobs they start.
///
/// Every action is one of the checkout's own commands, run in the background: the TikTok and
/// YouTube intake scripts, and `replay.recording_queue` for pause, resume, cancel and retry. The
/// queue and its pipeline keep the state (receipts, locks, launch status), so this model reads
/// the runner's status rather than owning a second job system.
@MainActor @Observable
final class VideoIntakeModel {
    /// The two retrieval types: the creator's newest TikTok videos, or one or more pasted URLs.
    ///
    /// The TikTok side takes no input: it is the checkout's own authorized acquisition
    /// (`scripts/replay-authorized.sh`), whose session and creator live in the private files.
    enum Source: String, CaseIterable, Identifiable {
        case tiktok
        case youtube

        var id: String { rawValue }
        var label: String { self == .tiktok ? "TikTok 動画" : "YouTube" }
        var note: String {
            self == .tiktok
                ? "最新の動画を、認証済みセッションで取り込みます（入力は不要）。"
                : "URLを1行に1本ずつ貼り付けます。"
        }
    }

    /// One queued recording, as the runner's status line describes it.
    struct Job: Identifiable, Equatable {
        let id: String
        let state: String
        let detail: String
        /// The runner's estimated finish (`finish: 11-19 03:32 (left 3h55m, elapsed 2h43m)`).
        let finish: String?
        /// Clock time the estimate names (`11-19 03:32`), when it names one.
        let finishStamp: String?
        /// Seconds the runner said were left, and that had been spent, at the last refresh.
        let remainingSeconds: Int?
        let elapsedSeconds: Int?
        /// The runner's per-stage progress (`cleanup: 0% (chunks 0/179)`), one entry per stage.
        var stages: [String] = []
        /// The first step the runner would run next; nil when nothing is left.
        var nextStep: String? {
            guard let range = detail.range(of: "next ") else { return nil }
            let steps = detail[range.upperBound...].split(separator: ",").first.map(String.init)
            let name = steps?.trimmingCharacters(in: .whitespaces) ?? "-"
            return name == "-" ? nil : name
        }
        var isRunning: Bool { state == "running" }

        /// `3/26` from the same status line: the steps the runner finished and the ones it counts.
        var stepCounts: (done: Int, total: Int)? {
            let parts = detail.components(separatedBy: ", ")
            guard let part = parts.first(where: { $0.hasSuffix(" steps") }) else { return nil }
            let counts = part.dropLast(" steps".count).split(separator: "/")
            guard counts.count == 2, let done = Int(counts[0]), let total = Int(counts[1]),
                total > 0
            else { return nil }
            return (done, total)
        }

        /// The step the runner names as last finished (`last asr`).
        var lastStep: String? {
            detail.components(separatedBy: ", ")
                .first { $0.hasPrefix("last ") }
                .map { String($0.dropFirst("last ".count)) }
        }
    }

    /// The source's own frame, or the aspect the user says it has; the output is always portrait.
    enum Aspect: String, CaseIterable, Identifiable {
        case auto
        case landscape
        case portrait

        var id: String { rawValue }
        var label: String {
            switch self {
            case .auto: "自動"
            case .landscape: "横"
            case .portrait: "縦"
            }
        }
    }

    /// How a wide source fills the portrait canvas: one fixed crop, or a crop that follows the face.
    enum Display: String, CaseIterable, Identifiable {
        case fixed
        case character

        var id: String { rawValue }
        var label: String {
            switch self {
            case .fixed: "1. 固定画像"
            case .character: "2. 顔トラッキング"
            }
        }
        var note: String {
            switch self {
            case .fixed: "9:16の固定した範囲を切り出します。"
            case .character: "顔を追う9:16のクロップを切り出し、縦動画に合わせて拡大します。"
            }
        }
    }

    /// The portrait pattern a wide YouTube source is composed with: what fills the canvas behind
    /// the character, and where she sits. ``bust`` is the older centre crop; ``screen`` keeps the
    /// measured game screen whole, between bars, with her cut-out over the bottom (user,
    /// 2026-12-05). The choice persists, so the next stream of the same kind opens on it.
    enum Layout: String, CaseIterable, Identifiable {
        case none
        case bust
        case screen

        var id: String { rawValue }
        var label: String {
            switch self {
            case .none: "切り出しのみ"
            case .bust: "中央＋立ち絵"
            case .screen: "ゲーム画面＋上下バー"
            }
        }
        /// The intake's ``--display`` value, nil for the crop the display menu already chose.
        var display: String? {
            switch self {
            case .none: nil
            case .bust: "bust"
            case .screen: "screen"
            }
        }
        var note: String {
            switch self {
            case .none: "9:16の切り出しだけを縦動画にします。"
            case .bust: "中央の9:16を残し、背景を消したキャラクターを下に重ねます。"
            case .screen:
                "ゲーム画面の矩形だけを切り出して横幅いっぱいに置き、上下をバーで埋めます。"
                    + "背景を消したキャラクターは最前面の下に重ねます。"
            }
        }
    }

    var source: Source = .tiktok
    /// YouTube URLs, one per line; the only retrieval that takes typed input.
    var urls = ""
    /// The intake's choices: who speaks, the source's frame, and the three edits every video decides.
    var speakers = 1
    var aspect: Aspect = .auto
    var display: Display = .fixed
    /// Whether the session's output strips the source's own subtitles, its music, and its quiet
    /// stretches. All three take both retrievals, and all three default on, which is what the
    /// pipeline already did (source captions removed, voice only, silence cut). They persist so the
    /// window opens on the last choice.
    var removeSubtitles: Bool {
        didSet { defaults?.set(removeSubtitles, forKey: Self.subtitlesKey) }
    }
    var removeBGM: Bool {
        didSet { defaults?.set(removeBGM, forKey: Self.bgmKey) }
    }
    /// The silent cut is the one edit that changes the timeline, so it is a choice, not a default
    /// nobody sees: off keeps every source frame (``cut.nonSpeech`` in the recording's settings).
    var silenceCut: Bool {
        didSet { defaults?.set(silenceCut, forKey: Self.silenceCutKey) }
    }
    /// Nil until the user picks: the remaining edit is mandatory, never silently defaulted.
    var speechCorrection: Bool?

    /// A portrait source keeps its frame, so the display menu does not apply to it.
    var displayApplies: Bool { aspect != .portrait }
    /// The pattern menu beside the display: a wide YouTube source keeps its centre, or the whole
    /// measured screen between bars, and the character is cut out of her own corner and placed
    /// over the bottom (``--display bust`` / ``screen``, ``replay.source_bust``). Only the YouTube
    /// intake measures the character's window, so the TikTok retrieval does not offer it.
    var layout: Layout {
        didSet { defaults?.set(layout.rawValue, forKey: Self.layoutKey) }
    }
    /// The subtitle combination the Viewer draws, carried into the recording so the delivery's
    /// caption plan uses it too (``--caption-preset``). Nil keeps the plan's own style 20.
    var captionPreset: String? {
        didSet { defaults?.set(captionPreset, forKey: Self.captionPresetKey) }
    }
    /// Whether the pattern menu is offered at all: a wide source the YouTube intake takes.
    var layoutApplies: Bool { source == .youtube && displayApplies }
    /// The combinations a recording can be started with: the registered presets of that kind.
    var combinations: [SubtitlePreset] { SubtitlePresets.entries(of: .combination) }
    /// The stored selection for ``captionPreset``, as the intake's ``--caption-preset`` argument.
    var captionPresetJSON: String? {
        guard let captionPreset, let preset = SubtitlePresets.preset(captionPreset) else {
            return nil
        }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        guard let data = try? encoder.encode(SubtitlePresetSelection(preset)),
            let text = String(data: data, encoding: .utf8)
        else { return nil }
        return text
    }
    private(set) var jobs: [Job] = []
    private(set) var status = "まだ取り込んでいません。"
    private(set) var debugText = ""
    /// When the status behind ``jobs`` was read, so a countdown starts from the runner's number.
    private(set) var statusFetchedAt = Date()
    private(set) var busy = false

    /// The checkout the commands run in; nil when the app is not beside one.
    let checkout: URL?
    /// Runs a command in the checkout and answers its exit status and combined output.
    @ObservationIgnored var run: (String) async -> (Int32, String) = VideoIntakeModel.shell

    /// Both intake scripts print the same `id: state, n/m steps, …` lines.
    nonisolated static let statusScripts = ["tiktok-requests.sh", "youtube-requests.sh"]
    nonisolated static let queue = "edits/work/recording-pipeline/requested-tiktok-queue.json"
    nonisolated static let defaults = "edits/work/recording-pipeline/DEFAULTS-v1.json"
    nonisolated static let jobs = "edits/work/tiktok-intake"

    /// Where the two session choices are kept between launches; nil in tests that do not want them.
    @ObservationIgnored private let defaults: UserDefaults?
    nonisolated static let subtitlesKey = "TranscriptViewer.intakeRemoveSubtitles"
    nonisolated static let bgmKey = "TranscriptViewer.intakeRemoveBGM"
    nonisolated static let silenceCutKey = "TranscriptViewer.intakeSilenceCut"
    nonisolated static let layoutKey = "TranscriptViewer.intakeLayout"
    /// The older checkbox this window had before the pattern menu replaced it.
    nonisolated static let bustLayoutKey = "TranscriptViewer.intakeBustLayout"
    nonisolated static let captionPresetKey = "TranscriptViewer.intakeCaptionPreset"

    init(checkout: URL? = VideoIntakeModel.checkoutOfApp(), defaults: UserDefaults? = .standard) {
        self.checkout = checkout
        self.defaults = defaults
        // Removal is what the pipeline does, so an unseen window opens on it.
        self.removeSubtitles = defaults?.object(forKey: Self.subtitlesKey) as? Bool ?? true
        self.removeBGM = defaults?.object(forKey: Self.bgmKey) as? Bool ?? true
        self.silenceCut = defaults?.object(forKey: Self.silenceCutKey) as? Bool ?? true
        // The cut-out changes the framing, so it is off until someone asks for it; a window that
        // still holds the old checkbox opens on what that checkbox asked for.
        let stored = defaults?.string(forKey: Self.layoutKey)
        let asked = defaults?.object(forKey: Self.bustLayoutKey) as? Bool ?? false
        self.layout = stored.flatMap { Layout(rawValue: $0) } ?? (asked ? .bust : .none)
        self.captionPreset = defaults?.string(forKey: Self.captionPresetKey)
    }

    /// The checkout this app was built from: the bundle sits at `<checkout>/TranscriptViewer/dist`.
    nonisolated static func checkoutOfApp(_ bundle: Bundle = .main) -> URL? {
        var candidate = bundle.bundleURL
        for _ in 0..<4 {
            candidate.deleteLastPathComponent()
            let scripts = candidate.appending(path: "scripts/tiktok-requests.sh")
            if FileManager.default.fileExists(atPath: scripts.path) { return candidate }
        }
        return nil
    }

    /// What the window says it will do: TikTok needs only the private handle, YouTube needs links
    /// and its three edits. Those edits are the YouTube intake's own flags; the TikTok pipeline
    /// takes them from its defaults, so asking for them here would leave 取得 disabled forever.
    var canStart: Bool { blockedReason == nil }

    /// What 取得 is waiting for, so a disabled button says why instead of only looking off.
    var blockedReason: String? {
        if checkout == nil { return "TranscriptViewer のチェックアウトが見つかりません。" }
        if busy { return "実行中です。" }
        guard source == .youtube else { return nil }
        if urls.split(whereSeparator: \.isNewline).isEmpty { return "YouTubeのURLを入力してください。" }
        if speechCorrection == nil {
            return "発話音声補正を選んでください。"
        }
        return nil
    }

    /// The three choices both retrievals take: the intake's flags say what the output *keeps*, so a
    /// removal is passed as ``off`` (``replay.video_config``: ``cleanup.sourceCaptions``,
    /// ``audio.delivery``, ``cut.nonSpeech``).
    var sessionOptions: String {
        "--subtitles \(removeSubtitles ? "off" : "on") --bgm \(removeBGM ? "off" : "on")"
            + " --silence-cut \(silenceCut ? "on" : "off")"
    }

    /// The flags the YouTube intake reads (``replay.youtube_intake``), the session choices included.
    var options: String {
        var parts = ["--speakers \(speakers)", "--aspect \(aspect.rawValue)"]
        if layoutApplies, let chosen = layout.display {
            parts.append("--display \(chosen)")
        } else if displayApplies {
            parts.append("--display \(display.rawValue)")
        }
        if let preset = captionPresetJSON {
            parts.append("--caption-preset \(Self.quoted(preset))")
        }
        if let speechCorrection {
            parts.append("--speech-correction \(speechCorrection ? "on" : "off")")
        }
        parts.append(sessionOptions)
        return parts.joined(separator: " ")
    }

    /// Starts the chosen retrieval in the background and reads back what it queued.
    func start() async {
        guard canStart, let checkout else { return }
        busy = true
        defer { busy = false }
        let command: String
        switch source {
        case .tiktok:
            command = "bash scripts/tiktok-requests.sh \(sessionOptions)"
        case .youtube:
            let links = urls.split(whereSeparator: \.isNewline)
                .map { Self.quoted($0.trimmingCharacters(in: .whitespaces)) }
            command = "bash scripts/youtube-requests.sh \(options) \(links.joined(separator: " "))"
        }
        let (code, output) = await run(inCheckout(command))
        status =
            code == 0
            ? "取り込みを開始しました（バックグラウンド）。"
            : "取り込みを開始できませんでした: \(Self.lastLine(output))"
        await refresh()
        _ = checkout
    }

    /// What an import would use and what is running, for verifying the wiring by hand.
    func runDebug() async {
        guard checkout != nil else {
            debugText = "TranscriptViewer のチェックアウトが見つかりません。"
            return
        }
        let (code, output) = await run(inCheckout("bash scripts/tiktok-requests.sh debug"))
        debugText = code == 0 ? output : "デバッグに失敗しました:\n\(output)"
    }

    /// The queues' own status, one line per recording, from both intake scripts.
    func refresh() async {
        guard checkout != nil else {
            status = "TranscriptViewer のチェックアウトが見つかりません。"
            return
        }
        var found: [Job] = []
        var failure: String?
        var intakeFailure: String?
        for script in Self.statusScripts {
            let (code, output) = await run(inCheckout("bash scripts/\(script) status"))
            if code == 0 {
                found += Self.parsed(output)
                intakeFailure = intakeFailure ?? Self.intakeFailure(output)
            } else {
                failure = Self.lastLine(output)
            }
        }
        statusFetchedAt = Date()
        jobs = found
        // The launcher exits as soon as it has started the intake, so only this line tells the
        // user that the click queued nothing.
        if let failure {
            status = "状態を読めませんでした: \(failure)"
        } else if let intakeFailure {
            status = intakeFailure
        }
    }

    /// The job the queues have for a listed video: its recording ID carries the job's own ID.
    func job(for recordingID: String?) -> Job? {
        guard let recordingID else { return nil }
        return jobs.first { recordingID.hasSuffix($0.id) }
    }

    /// The job that owns this movie: its filename carries the recording ID whether the file is a
    /// `-review` delivery or the source download still being processed (user, 2026-12-02).
    func job(forMovie url: URL) -> Job? {
        let stem = url.deletingPathExtension().lastPathComponent
        return jobs.first { stem.contains($0.id) }
    }

    /// The jobs no listed recording covers: a video still being fetched or processed has no movie
    /// in the list, so its progress would otherwise show only in this window (user, 2026-11-26).
    func pendingJobs(held recordingIDs: [String]) -> [Job] {
        jobs.filter { job in !recordingIDs.contains { $0.hasSuffix(job.id) } }
    }

    /// Stop launching this job's next step; a running step finishes first.
    func pause(_ job: Job) async {
        await act(
            "pause", job,
            "\(Self.queueCommand) drain \(job.id) --reason operator && \(Self.queueCommand) pause \(job.id)",
            done: "\(job.id) を一時停止しました。")
    }

    func resume(_ job: Job) async {
        await act(
            "resume", job,
            "\(Self.queueCommand) undrain \(job.id) && \(Self.queueCommand) resume \(job.id)"
                + " && bash scripts/tiktok-requests.sh ensure-runner",
            done: "\(job.id) を再開しました。")
    }

    /// Take it out of the queue; its files stay, so adding it again resumes from there.
    func cancel(_ job: Job) async {
        await act(
            "cancel", job,
            "\(Self.queueCommand) drain \(job.id) --reason operator; "
                + "\(Self.queueCommand) remove \(Self.queue) \(job.id)",
            done: "\(job.id) をキューから外しました。")
    }

    /// Retry from the step the runner would run next, reusing every finished receipt.
    func retry(_ job: Job) async {
        guard let step = job.nextStep else {
            status = "\(job.id) は再試行する工程がありません。"
            return
        }
        await act(
            "retry", job,
            "\(Self.queueCommand) unhold \(job.id); "
                + "\(Self.queueCommand) redo \(Self.queue) \(job.id) --from \(step)"
                + " && bash scripts/tiktok-requests.sh ensure-runner",
            done: "\(job.id) を \(step) から再試行します。")
    }

    private func act(_ name: String, _ job: Job, _ command: String, done: String) async {
        guard !busy, checkout != nil else { return }
        busy = true
        defer { busy = false }
        let (code, output) = await run(inCheckout(command))
        status =
            code == 0 ? done : "\(job.id) の\(name)に失敗しました: \(Self.lastLine(output))"
        await refresh()
    }

    /// The command as the app runs it: a GUI process starts outside the checkout, so the
    /// scripts' relative paths only resolve after an explicit `cd`.
    func inCheckout(_ command: String) -> String {
        guard let checkout else { return command }
        return "cd \(Self.quoted(checkout.path)) && \(command)"
    }

    nonisolated static var queueCommand: String {
        "PYTHONPATH=src .venv/bin/python -m replay.recording_queue"
    }

    /// `id: state, 3/26 steps, last x, next a, b, c` lines to jobs, and each following
    /// `finish: …` line to the job above it; other lines are ignored.
    nonisolated static func parsed(_ output: String) -> [Job] {
        var jobs: [Job] = []
        for line in output.split(whereSeparator: \.isNewline) {
            let text = String(line)
            let trimmed = text.trimmingCharacters(in: .whitespaces)
            if trimmed.hasPrefix("intake-failed: ") { continue }
            if trimmed.hasPrefix("finish: "), let last = jobs.popLast() {
                let finish = String(trimmed.dropFirst("finish: ".count))
                jobs.append(
                    Job(
                        id: last.id, state: last.state, detail: last.detail, finish: finish,
                        finishStamp: stampOf(finish), remainingSeconds: after("left ", finish),
                        elapsedSeconds: after("elapsed ", finish), stages: last.stages))
                continue
            }
            // An indented `stage: 36% (read of …)` line belongs to the job above it.
            if trimmed != text, trimmed.contains(": "), !jobs.isEmpty {
                jobs[jobs.count - 1].stages.append(trimmed)
                continue
            }
            guard let colon = text.firstIndex(of: ":"), let comma = text.firstIndex(of: ","),
                colon < comma
            else { continue }
            let id = String(text[text.startIndex..<colon]).trimmingCharacters(in: .whitespaces)
            guard !id.isEmpty else { continue }
            let state = String(text[text.index(after: colon)..<comma])
                .trimmingCharacters(in: .whitespaces)
            jobs.append(
                Job(
                    id: id, state: state, detail: text, finish: nil, finishStamp: nil,
                    remainingSeconds: nil, elapsedSeconds: nil))
        }
        return jobs
    }

    /// The clock time an estimate names (`11-19 03:32`), before its parenthesised basis.
    nonisolated static func stampOf(_ finish: String) -> String? {
        guard let range = finish.range(of: " (") else { return finish.isEmpty ? nil : finish }
        let stamp = String(finish[finish.startIndex..<range.lowerBound])
        return stamp.isEmpty ? nil : stamp
    }

    /// Seconds after ``label`` in a finish line: `3h49m`, `2h43m`, `12m`, `45s`.
    nonisolated static func after(_ label: String, _ finish: String) -> Int? {
        guard let range = finish.range(of: label) else { return nil }
        return clock(finish[range.upperBound...])
    }

    /// A `NhMMm` (or `Nm`, `Ns`) duration in seconds; nil once the text stops being one.
    nonisolated static func clock(_ text: Substring) -> Int? {
        var seconds = 0
        var digits = ""
        var sawUnit = false
        for character in text {
            if character.isNumber {
                digits.append(character)
                continue
            }
            let value = Int(digits) ?? 0
            switch character {
            case "h": seconds += value * 3600
            case "m": seconds += value * 60
            case "s": seconds += value
            default: return sawUnit ? seconds : nil
            }
            digits = ""
            sawUnit = true
        }
        return sawUnit ? seconds : nil
    }

    /// `残り 3:47:12 ・ 経過 2:44:05`, ticking from the runner's numbers.
    nonisolated static func timing(remaining: Int?, elapsed: Int?, drift: Int) -> String? {
        let left = remaining.map { max(0, $0 - drift) }
        let spent = elapsed.map { max(0, $0 + drift) }
        var parts: [String] = []
        if let left { parts.append("残り \(clockText(left))") }
        if let spent { parts.append("経過 \(clockText(spent))") }
        return parts.isEmpty ? nil : parts.joined(separator: " ・ ")
    }

    nonisolated static func clockText(_ seconds: Int) -> String {
        let hours = seconds / 3600
        let minutes = (seconds % 3600) / 60
        return String(format: "%d:%02d:%02d", hours, minutes, seconds % 60)
    }

    nonisolated static func quoted(_ value: String) -> String {
        "'" + value.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }

    nonisolated static func lastLine(_ output: String) -> String {
        output.split(whereSeparator: \.isNewline).last.map(String.init) ?? "出力なし"
    }

    /// The status line that says the newest intake failed, if the queue printed one.
    nonisolated static func intakeFailure(_ output: String) -> String? {
        output.split(whereSeparator: \.isNewline)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .first { $0.hasPrefix("intake-failed: ") }
            .map { "取り込みを開始できませんでした: \($0.dropFirst("intake-failed: ".count))" }
    }

    /// A login shell in the checkout: the scripts need the checkout's own `.venv` and PATH.
    nonisolated static func shell(_ command: String) async -> (Int32, String) {
        await withCheckedContinuation { continuation in
            DispatchQueue.global(qos: .userInitiated).async {
                let process = Process()
                process.executableURL = URL(fileURLWithPath: "/bin/bash")
                process.arguments = ["-lc", command]
                let pipe = Pipe()
                process.standardOutput = pipe
                process.standardError = pipe
                do {
                    try process.run()
                } catch {
                    continuation.resume(returning: (1, error.localizedDescription))
                    return
                }
                let data = pipe.fileHandleForReading.readDataToEndOfFile()
                process.waitUntilExit()
                continuation.resume(
                    returning: (
                        process.terminationStatus,
                        String(decoding: data, as: UTF8.self)
                    ))
            }
        }
    }
}
