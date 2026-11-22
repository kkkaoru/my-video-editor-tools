import AVKit
import SwiftUI

struct SeamlessLoopMovie: Identifiable {
    let url: URL
    var id: URL { url }
}

/// Plays a movie over and over with no gap, as a looping clip plays elsewhere: the session's
/// player seeks at the end and is heard to stop (its comment says why it cannot do this).
@MainActor
final class SeamlessLoop {
    let player = AVQueuePlayer()
    let looper: AVPlayerLooper

    init(movie: URL) {
        looper = AVPlayerLooper(player: player, templateItem: AVPlayerItem(url: movie))
    }
}

struct SeamlessLoopSheet: View {
    let movie: URL
    /// Makes the looping player when the sheet appears; tests observe the one it made.
    var makeLoop: @MainActor (URL) -> SeamlessLoop = { SeamlessLoop(movie: $0) }
    @State private var loop: SeamlessLoop?
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack {
            if let loop {
                VideoPlayer(player: loop.player).frame(minWidth: 360, minHeight: 640)
                Text("繰り返し \(movie.deletingPathExtension().lastPathComponent)")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
            Button("閉じる") { dismiss() }
                .keyboardShortcut(.cancelAction)
        }
        .padding()
        .onAppear {
            let made = makeLoop(movie)
            made.player.play()
            loop = made
        }
        .onDisappear { loop?.player.pause() }
    }
}
