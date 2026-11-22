import AppKit
import SwiftUI
import TranscriptCore

struct JingleLibraryView: View {
    static let windowID = "jingle"
    @Bindable var model: JingleLibraryModel

    var body: some View {
        NavigationSplitView {
            List(model.jingles, selection: $model.selectedID) { jingle in
                HStack(spacing: 8) {
                    thumbnail(jingle).frame(width: 54, height: 96)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(jingle.title).lineLimit(2)
                        Text(Self.facts(jingle)).font(.caption).foregroundStyle(.secondary)
                    }
                }
                .frame(minHeight: Chrome.hit)
                .tag(jingle.id)
                .contextMenu { fileButtons(jingle) }
                .accessibilityLabel("ジングル \(jingle.title)")
            }
            .accessibilityLabel("ジングル一覧")
            .safeAreaInset(edge: .bottom) {
                if !model.issues.isEmpty {
                    Text("読み込めないジングル \(model.issues.count) 件")
                        .font(.caption)
                        .help(model.issues.joined(separator: "\n"))
                        .padding(12)
                }
            }
            .navigationTitle("ジングル")
            .navigationSplitViewColumnWidth(min: 300, ideal: 380)
        } detail: {
            if let jingle = model.selected {
                detail(jingle)
            } else {
                Text(model.root == nil ? "ジングルライブラリが見つかりません" : "ジングルを選択してください")
                    .foregroundStyle(.secondary)
            }
        }
        .onAppear(perform: model.reload)
    }

    /// Length and frame size, for example "1.9秒 · 1080×1920".
    static func facts(_ jingle: Jingle) -> String {
        "\(String(format: "%.1f", jingle.duration))秒 · \(jingle.width)×\(jingle.height)"
    }

    func detail(_ jingle: Jingle) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            AudioControls(player: model.player, label: "ジングルのプレビュー")
                .aspectRatio(
                    CGFloat(jingle.width) / CGFloat(max(jingle.height, 1)), contentMode: .fit
                )
                .frame(maxWidth: .infinity, maxHeight: Chrome.playerHeight)
            Text(jingle.title).font(.title2).textSelection(.enabled)
            Text(Self.facts(jingle)).foregroundStyle(.secondary)
            HStack {
                Button(model.playingID == jingle.id ? "一時停止" : "再生") {
                    model.togglePlayback(jingle)
                }
                .keyboardShortcut(.space, modifiers: [])
                fileButtons(jingle)
            }
            Label(jingle.movieURL.lastPathComponent, systemImage: "film")
                .font(.caption)
                .onDrag { NSItemProvider(object: jingle.movieURL as NSURL) }
                .help("ドラッグしてFinal Cut Proなどに配置できます")
        }
        .padding(16)
    }

    func fileButtons(_ jingle: Jingle) -> some View {
        Group {
            // ASCII: a highlighted Japanese menu item title crashes the system Swift runtime (2026-11-03).
            Button("Reveal Finder", systemImage: "folder") { model.revealInFinder(jingle) }
                .help("動画ファイルをFinderで表示します")
            Button("Copy Path", systemImage: "doc.on.doc") { model.copyPath(jingle) }
                .help("動画ファイルのパスをコピーします")
        }
    }

    func thumbnail(_ jingle: Jingle) -> some View {
        Group {
            if let image = NSImage(contentsOf: jingle.thumbnailURL) {
                Image(nsImage: image).resizable().aspectRatio(contentMode: .fit)
            } else {
                Image(systemName: "film")
            }
        }
    }
}
