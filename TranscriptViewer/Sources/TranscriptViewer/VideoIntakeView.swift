import SwiftUI

/// 動画: the two retrieval types, and every queued recording with its four controls.
struct VideoIntakeView: View {
    static let windowID = "video-intake"
    @Bindable var model: VideoIntakeModel

    /// The intake's choices, each mandatory: the remaining edit starts on no assumption.
    private var intakeOptions: some View {
        VStack(alignment: .leading, spacing: 8) {
            Stepper("発話者: \(model.speakers)人", value: $model.speakers, in: 1...8)
                .accessibilityIdentifier("intake-speakers")
            Picker("元動画の画角", selection: $model.aspect) {
                ForEach(VideoIntakeModel.Aspect.allCases) { aspect in
                    Text(aspect.label).tag(aspect)
                }
            }
            .pickerStyle(.segmented)
            .accessibilityIdentifier("intake-aspect")
            Picker("画面の表示", selection: $model.display) {
                ForEach(VideoIntakeModel.Display.allCases) { display in
                    Text(display.label).tag(display)
                }
            }
            .pickerStyle(.segmented)
            .disabled(!model.displayApplies || (model.layoutApplies && model.layout != .none))
            .accessibilityIdentifier("intake-display")
            Text(
                model.displayApplies
                    ? model.display.note
                    : "縦動画は元の画角のまま使うため、表示の選択はありません。"
            )
            .font(.caption)
            .foregroundStyle(.secondary)
            if model.layoutApplies {
                Picker("縦型の型", selection: $model.layout) {
                    ForEach(VideoIntakeModel.Layout.allCases) { layout in
                        Text(layout.label).tag(layout)
                    }
                }
                .pickerStyle(.segmented)
                .accessibilityIdentifier("intake-layout")
                .help(
                    "横画面のどこを縦動画に残すかと、キャラクターの置き方をまとめて選びます。"
                        + "ゲーム画面＋上下バーは、ゲームの矩形だけを切り出して上下をバーで埋めます。"
                )
                Text(model.layout.note)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            if model.source == .youtube {
                Picker("字幕の組み合わせ", selection: $model.captionPreset) {
                    Text("既定（スタイル20）").tag(String?.none)
                    ForEach(model.combinations) { preset in
                        Text(preset.name).tag(String?.some(preset.id))
                    }
                }
                .accessibilityIdentifier("intake-caption-preset")
                .help("選んだ組み合わせを、この動画の字幕プランにも使います。次回も同じ選択で開きます。")
            }
            requiredChoice(
                "発話音声補正", selection: $model.speechCorrection, identifier: "intake-speech-correction"
            )
            Text("文字起こしは常に行います。出力は縦動画です。")
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }

    /// The three choices every session start takes, both retrievals alike: whether the output
    /// strips the source's own subtitles, its music, and its quiet stretches. On is what the
    /// pipeline already did; each persists, so the window opens on the last choice.
    private var sessionChoices: some View {
        VStack(alignment: .leading, spacing: 6) {
            Toggle("字幕を除去", isOn: $model.removeSubtitles)
                .accessibilityIdentifier("intake-include-subtitles")
                .help("元動画の字幕を消してから納品します。切ると字幕を残します。")
            Toggle("BGMを除去", isOn: $model.removeBGM)
                .accessibilityIdentifier("intake-include-bgm")
                .help("音楽を分離して声だけにします。切ると元の音声（BGM入り）のまま納品します。")
            Toggle("無音カットを入れる", isOn: $model.silenceCut)
                .accessibilityIdentifier("intake-silence-cut")
                .help("無音の区間を切り詰めてテンポを上げます。切ると無音もそのまま残します。")
        }
    }

    private func requiredChoice(
        _ title: String, selection: Binding<Bool?>, identifier: String
    ) -> some View {
        HStack {
            Text(title)
            Picker(title, selection: selection) {
                Text("未選択").tag(Bool?.none)
                Text("有").tag(Bool?.some(true))
                Text("無").tag(Bool?.some(false))
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .accessibilityIdentifier(identifier)
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Picker("取得元", selection: $model.source) {
                ForEach(VideoIntakeModel.Source.allCases) { source in
                    Text(source.label).tag(source)
                }
            }
            .pickerStyle(.segmented)
            .accessibilityLabel("取得元")
            switch model.source {
            case .tiktok:
                // No input: an unauthorized user cannot retrieve the archive either way.
                Text(model.source.note)
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .accessibilityIdentifier("intake-tiktok-note")
            case .youtube:
                TextEditor(text: $model.urls)
                    .font(.body.monospaced())
                    .frame(minHeight: 72)
                    .border(.quaternary)
                    .accessibilityLabel("YouTubeのURL")
                intakeOptions
            }
            sessionChoices
            HStack {
                Button("取得") { Task { await model.start() } }
                    .disabled(!model.canStart)
                    .accessibilityLabel("動画を取り込む")
                    .help("バックグラウンドで取り込み、以降の工程はキューが順に実行します。")
                Button("更新") { Task { await model.refresh() } }
                    .accessibilityLabel("取り込み状況を更新")
                Button("デバッグ") { Task { await model.runDebug() } }
                    .accessibilityLabel("動作確認")
                    .help("取り込みに使う設定と、動いている処理を表示します（認証情報は出ません）。")
                if model.busy { ProgressView().controlSize(.small) }
                Spacer()
            }
            // A disabled 取得 says what it is waiting for.
            if let blocked = model.blockedReason {
                Text(blocked)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .accessibilityIdentifier("intake-blocked")
            }
            Text(model.status)
                .font(.callout)
                .foregroundStyle(.secondary)
                .accessibilityIdentifier("intake-status")
            if !model.debugText.isEmpty {
                ScrollView {
                    Text(model.debugText)
                        .font(.caption.monospaced())
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(maxHeight: 160)
                .border(.quaternary)
                .accessibilityIdentifier("intake-debug")
            }
            Divider()
            Text("バックグラウンドの処理").font(.headline)
            if model.jobs.isEmpty {
                Text("キューにある動画はありません。")
                    .foregroundStyle(.secondary)
                    .accessibilityIdentifier("intake-empty")
            } else {
                List(model.jobs) { job in
                    row(job)
                }
                .accessibilityLabel("取り込み中の動画")
            }
            Spacer(minLength: 0)
        }
        .padding(16)
        .frame(minWidth: 520, minHeight: 420)
        .task {
            while !Task.isCancelled {
                if !model.busy { await model.refresh() }
                try? await Task.sleep(for: .seconds(5))
            }
        }
    }

    private func row(_ job: VideoIntakeModel.Job) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(job.id).font(.callout.monospacedDigit())
                Text(job.state).font(.caption).foregroundStyle(.secondary)
                Spacer()
            }
            Text(job.detail)
                .font(.caption)
                .foregroundStyle(.secondary)
                .lineLimit(2)
            if let stamp = job.finishStamp {
                Text("推定終了 \(stamp)")
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(.secondary)
                    .accessibilityLabel("\(job.id) の推定終了 \(stamp)")
            }
            if !job.stages.isEmpty {
                // The runner's per-stage percentages, which the status line alone does not carry.
                Text(job.stages.joined(separator: "  ・  "))
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
                    .accessibilityLabel("\(job.id) の工程 \(job.stages.joined(separator: "、"))")
            }
            if job.remainingSeconds != nil || job.elapsedSeconds != nil {
                // Ticks once a second from the runner's numbers, so the countdown is live.
                TimelineView(.periodic(from: .now, by: 1)) { context in
                    Text(
                        VideoIntakeModel.timing(
                            remaining: job.remainingSeconds, elapsed: job.elapsedSeconds,
                            drift: Int(context.date.timeIntervalSince(model.statusFetchedAt)))
                            ?? ""
                    )
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(.secondary)
                    .accessibilityIdentifier("intake-timing-\(job.id)")
                }
            }
            HStack(spacing: 8) {
                Button("一時停止") { Task { await model.pause(job) } }
                    .disabled(model.busy || !job.isRunning)
                    .accessibilityLabel("\(job.id) を一時停止")
                Button("再開") { Task { await model.resume(job) } }
                    .disabled(model.busy)
                    .accessibilityLabel("\(job.id) を再開")
                Button("取り消し") { Task { await model.cancel(job) } }
                    .disabled(model.busy)
                    .accessibilityLabel("\(job.id) を取り消す")
                Button("再試行") { Task { await model.retry(job) } }
                    .disabled(model.busy || job.nextStep == nil)
                    .accessibilityLabel("\(job.id) を再試行")
                Spacer()
            }
            .controlSize(.small)
        }
        .padding(.vertical, 4)
    }
}
