import SwiftUI

@main
struct TranscriptViewerApp: App {
    @State private var session: PlaybackSession
    @State private var bgm: BGMLibraryModel
    @State private var jingles = JingleLibraryModel()
    @State private var intake = VideoIntakeModel()

    init() {
        self.init(arguments: Array(CommandLine.arguments.dropFirst()))
    }

    init(arguments: [String]) {
        let bgm = BGMLibraryModel()
        _bgm = State(initialValue: bgm)
        DebugCapture.listen()
        let session = PlaybackSession(
            videoBGM: VideoBGMModel(library: bgm),
            clips: ClipsModel(api: ClipsModel.configured),
            channels: ChannelsModel(
                api: ClipsModel.configured, originals: ChannelsModel.configuredOriginals),
            captions: CaptionsModel(defaults: .standard),
            export: ExportModel(),
            launchArguments: arguments, positionDefaults: .standard)
        _session = State(initialValue: session)
        // `--self-check-join MOVIE`: this bundle plays the join order itself and exits.
        if let movie = SelfCheck.joinMovie(arguments) {
            Task { @MainActor in
                let status = await SelfCheck.join(movie: movie, session: session)
                exit(status)
            }
        }
        // `--self-check-layout MOVIE`: this bundle's own window is laid out at shrinking heights
        // and the pinned export bar must stay inside it.
        if let movie = SelfCheck.layoutMovie(arguments) {
            Task { @MainActor in
                let status = await SelfCheck.layout(movie: movie, session: session)
                exit(status)
            }
        }
        // `--self-check-export MOVIE FOLDER`: this bundle writes the join order itself and exits.
        if let check = SelfCheck.exportMovie(arguments) {
            Task { @MainActor in
                let status = await SelfCheck.exportCheck(
                    movie: check.movie, folder: check.folder, group: check.group)
                exit(status)
            }
        }
        // `--self-check-crop MOVIE FOLDER`: this bundle writes a 9:16 window of a landscape movie,
        // measures the written picture and joins it with another movie's group.
        if let check = CropCheck.request(arguments) {
            Task { @MainActor in
                let status = await CropCheck.run(movie: check.movie, folder: check.folder)
                exit(status)
            }
        }
        // `--self-check-crop-playback`: the player's views show the window alone, and the overlay
        // takes the mouse inside it only, so the range is adjusted while the movie plays.
        if CropCheck.playbackRequested(arguments) {
            Task { @MainActor in
                exit(CropCheck.runPlayback())
            }
        }
        // `--self-check-crop-live MOVIE`: the window the app really shows puts the player where the
        // crop window needs it, with the editor bar closed and open (user, 2026-11-21).
        if let movie = CropCheck.liveMovie(arguments) {
            Task { @MainActor in
                exit(await CropCheck.runLive(movie: movie, session: session))
            }
        }
    }

    var body: some Scene {
        WindowGroup(makeContent: makeWindowContent)
            .windowResizability(.contentMinSize)
            .defaultSize(width: 1200, height: 800)
        // BGM is a separate library and window, not part of the replay catalog.
        Window("BGM", id: BGMLibraryView.windowID, content: makeBGMView)
            .defaultSize(width: 1000, height: 700)
        // ASCII scene title: it becomes a Window menu item (Japanese titles crash on highlight).
        Window("Jingle", id: JingleLibraryView.windowID, content: makeJingleView)
            .defaultSize(width: 900, height: 700)
        // Retrieval is its own window: two ways in, and the queue's controls (2026-11-18).
        Window("Video", id: VideoIntakeView.windowID, content: makeIntakeView)
            .defaultSize(width: 620, height: 560)
    }

    func makeIntakeView() -> VideoIntakeView {
        VideoIntakeView(model: intake)
    }

    func makeJingleView() -> JingleLibraryView {
        JingleLibraryView(model: jingles)
    }

    func makeBGMView() -> BGMLibraryView {
        BGMLibraryView(model: bgm)
    }

    func makeRootView() -> TranscriptRootView {
        TranscriptRootView(session: session, intake: intake)
    }

    func makeWindowContent() -> some View {
        makeRootView().onOpenURL(perform: session.openLibrary)
    }
}
