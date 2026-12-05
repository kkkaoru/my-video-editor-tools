import SwiftUI

/// Live streams being captured: each one's chunks, its controls, and a clip cut from its minutes.
struct LiveCaptureView: View {
    @State var model = LiveCaptureModel()
    @State private var url = ""
    @State private var backMinutes = 10
    @State private var chunkMinutes = 10
    @State private var clipFrom = 0
    @State private var clipTo = 10
    @State private var clipName = "clip"
    @State private var selected: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Form {
                TextField("配信URL", text: $url)
                    .accessibilityLabel("配信中のYouTubeのURL")
                Stepper("何分前から: \(backMinutes) 分", value: $backMinutes, in: 0...1440)
                Stepper("チャンク: \(chunkMinutes) 分", value: $chunkMinutes, in: 1...60)
                TextField("取得先のフォルダ", text: $model.root)
                    .accessibilityLabel("取得した原本を置くフォルダ")
                Button("登録して取得を開始") {
                    Task {
                        await model.start(
                            url: url, backMinutes: backMinutes, chunkMinutes: chunkMinutes)
                        await model.refresh()
                    }
                }
                .disabled(model.busy || url.isEmpty)
            }
            .frame(height: 150)

            if !model.status.isEmpty {
                Text(model.status)
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .accessibilityLabel(model.status)
            }

            // Capture and processing are two loops beside each other, kept alive while the sheet is
            // open (user, 2026-12-05).
            HStack {
                Text(model.processing ? "バックグラウンド処理: 実行中" : "バックグラウンド処理: 停止")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                Button(model.processing ? "処理を停止" : "処理を開始") {
                    Task { await model.setProcessing(!model.processing) }
                }
                .disabled(model.busy)
                .accessibilityIdentifier("toggle-processing")
                Toggle("止まったら自動で再開", isOn: $model.supervising)
                    .help("取得や処理が止まったら自動で再開します")
            }

            List(model.captures, selection: $selected) { capture in
                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Text(capture.id).font(.headline)
                        Text(capture.status).foregroundStyle(.secondary)
                        Spacer()
                        ForEach(["pause", "resume", "restart", "cancel"], id: \.self) { action in
                            Button(action) {
                                Task { await model.control(action, capture: capture) }
                            }
                            .disabled(model.busy)
                        }
                    }
                    Text(
                        "取得済み \(LiveCapture.clock(capture.acquiredSeconds)) / チャンク \(Int(capture.chunkSeconds / 60)) 分"
                    )
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    ForEach(capture.chunks) { chunk in
                        Text("#\(chunk.index) \(chunk.span)")
                            .font(.caption.monospaced())
                    }
                    HStack {
                        Stepper("開始 \(clipFrom) 分", value: $clipFrom, in: 0...1440)
                        Stepper("終了 \(clipTo) 分", value: $clipTo, in: 1...1440)
                        TextField("名前", text: $clipName).frame(width: 90)
                        Button("切り抜きを作成して再生") {
                            Task {
                                await model.makeClip(
                                    capture: capture, from: clipFrom, to: clipTo, name: clipName)
                            }
                        }
                        .disabled(model.busy || clipTo <= clipFrom)
                    }
                    .font(.caption)
                }
                .tag(capture.id)
            }
        }
        .padding()
        .frame(minWidth: 640, minHeight: 460)
        .task {
            await model.refresh()
            // A capture keeps fetching in the background, so the sheet follows its state file.
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(10))
                await model.supervise()
            }
        }
    }
}
