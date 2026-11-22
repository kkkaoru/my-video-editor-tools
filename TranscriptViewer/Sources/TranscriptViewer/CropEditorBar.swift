import SwiftUI

/// The crop window adjusted while the movie plays: the player shows the whole frame with the
/// window drawn on it, so the picture is dragged and widened without pausing and without leaving
/// the player (user, 2026-11-21). Closing the bar applies the window to playback.
struct CropEditorBar: View {
    let model: ExportModel

    private var frameSize: (width: Int, height: Int)? { model.frameSize }

    var body: some View {
        HStack(spacing: 10) {
            if let frameSize, let window = model.crop {
                Text("クロップ幅").font(.callout)
                Text("\(window.width)×\(window.height)")
                    .font(.callout.monospacedDigit())
                Slider(
                    value: Binding(
                        get: { Double(window.width) },
                        set: { width in
                            model.setCrop(
                                window.resized(
                                    width: Int(width.rounded()), frameWidth: frameSize.width,
                                    frameHeight: frameSize.height))
                        }),
                    in: 64...Double(max(66, CropEditorBar.widest(frame: frameSize))),
                    step: 2
                )
                .frame(width: 200)
                .accessibilityLabel("クロップ幅")
                Button("中央に戻す") {
                    model.setCrop(
                        CropWindow.centered(width: frameSize.width, height: frameSize.height))
                }
                Button("解除", role: .destructive) {
                    model.setCrop(nil)
                    model.showsCropEditor = false
                }
                Text("再生したまま枠をドラッグで移動、スライダーで幅を変えます")
                    .font(.caption).foregroundStyle(.secondary)
            } else if frameSize == nil {
                ProgressView()
                Text("動画の大きさを読んでいます…").font(.caption).foregroundStyle(.secondary)
            } else {
                Button("クロップを使う") {
                    model.toggleCrop()
                }
                Text("この動画は9:16より縦長か正方形なので、クロップは要りません")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Spacer(minLength: 0)
            Button("完了") { model.showsCropEditor = false }
                .keyboardShortcut(.defaultAction)
                .help("クロップ範囲を確定し、再生にも反映します")
        }
        .accessibilityIdentifier("crop-editor")
    }

    /// The widest 9:16 window this frame allows.
    static func widest(frame: (width: Int, height: Int)) -> Int {
        min(frame.width, Int(Double(frame.height) * CropWindow.aspect))
    }
}
