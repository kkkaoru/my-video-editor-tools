import AVFoundation
import AppKit
import Foundation
import Observation
import TranscriptCore

/// The jingle window's state: a library separate from replay videos and BGM, previewed in place.
@MainActor @Observable
final class JingleLibraryModel {
    let root: URL?
    let player = AVPlayer()
    var jingles: [Jingle] = []
    var issues: [String] = []
    /// Choosing a jingle in the list previews it from the beginning.
    var selectedID: Jingle.ID? {
        didSet {
            if selectedID != oldValue, let selected { play(selected) }
        }
    }
    private(set) var playingID: Jingle.ID?
    @ObservationIgnored var reveal: (URL) -> Void = {
        NSWorkspace.shared.activateFileViewerSelecting([$0])
    }
    @ObservationIgnored var copy: (String) -> Void = { text in
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }

    init(root: URL? = JingleLibrary.root(near: Bundle.main.bundleURL)) {
        self.root = root
    }

    var selected: Jingle? { jingles.first { $0.id == selectedID } }

    func reload() {
        guard let root else { return }
        (jingles, issues) = JingleLibrary.load(in: root)
    }

    /// Starts the jingle from the beginning, or pauses it when it is already playing.
    func togglePlayback(_ jingle: Jingle) {
        if playingID == jingle.id {
            player.pause()
            playingID = nil
            return
        }
        play(jingle)
    }

    private func play(_ jingle: Jingle) {
        player.replaceCurrentItem(with: AVPlayerItem(url: jingle.movieURL))
        player.play()
        playingID = jingle.id
    }

    func revealInFinder(_ jingle: Jingle) { reveal(jingle.movieURL) }

    func copyPath(_ jingle: Jingle) { copy(jingle.movieURL.path(percentEncoded: false)) }
}
