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
        // Space plays and pauses from anywhere in the window, the 切り抜き tab included; a text
        // field that has the keyboard keeps its space (user, 2026-12-02).
        _ = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [session] event in
            let handled = MainActor.assumeIsolated { () -> Bool in
                guard PlaybackSession.spacePlaysOrPauses(event) else { return false }
                session.togglePlayback()
                return true
            }
            return handled ? nil : event
        }
        // The app names its own frozen window: a main queue that stops answering a background ping
        // is printed, and a self-check run fails instead of waiting for a person to notice
        // (user, 2026-11-28).
        let checking = arguments.contains { $0.hasPrefix("--self-check") }
        MainThreadWatchdog.start(limit: SelfCheck.stallLimit) { stall in
            FileHandle.standardError.write(Data("main-thread-stall \(stall)s\n".utf8))
            if checking {
                print("self-check FAIL main-thread-stall \(stall)s")
                exit(1)
            }
        }
        // `--self-check-responsive`: the main queue keeps answering while the app does its own
        // startup work (user, 2026-11-28).
        if arguments.contains("--self-check-responsive") {
            Task { @MainActor in exit(await SelfCheck.responsiveCheck(session: session)) }
        }
        // `--build-id`: the build this bundle is, on one line, for an agent to quote: the
        // linker UUID, the binary's own write time and the checkout's commit (user, 2026-11-30).
        if arguments.contains("--build-id") {
            print("build-id \(BuildInfo.current().id)")
            exit(0)
        }
        // `--self-check-build`: the ビルド window's line is the one `--build-id` prints
        // (user, 2026-11-30).
        if arguments.contains("--self-check-build") {
            Task { @MainActor in exit(SelfCheck.buildCheck()) }
        }
        // `--self-check-playback`: what playback schedules for a section's sounds and the bed
        // each piece plays, including a link and a group that turns its own bed off (user,
        // 2026-11-29).
        if arguments.contains("--self-check-playback") {
            exit(SelfCheck.playbackCheck())
        }
        // `--self-check-cut-handles`: the cut handles' retime, the layer that once took the mouse
        // from them, and the gap stops, with no window and no mouse (user, 2026-12-02).
        if arguments.contains("--self-check-cut-handles") {
            Task { @MainActor in exit(SelfCheck.cutHandleCheck()) }
        }
        // `--self-check-play-stop MOVIE [CYCLES]`: resuming and stopping playback again and again
        // while a clip image is previewed costs no more each cycle (user, 2026-12-02).
        if let request = SelfCheck.playStopRequest(arguments) {
            Task { @MainActor in
                exit(
                    await SelfCheck.playStopCheck(
                        movie: request.movie, cycles: request.cycles, session: session))
            }
        }
        // `--self-check-clip-toolbar MOVIE [WIDTH]`: the 切り抜き tab's controls spend the window's
        // width instead of its height (user, 2026-12-02).
        if let request = SelfCheck.clipToolbarRequest(arguments) {
            Task { @MainActor in
                exit(
                    await SelfCheck.clipToolbarCheck(
                        movie: request.movie, width: request.width, session: session))
            }
        }
        // `--self-check-space MOVIE`: Space plays and pauses from the 切り抜き tab and the
        // transport's button follows the player (user, 2026-12-02).
        if let movie = SelfCheck.spaceRequest(arguments) {
            Task { @MainActor in
                exit(await SelfCheck.spaceCheck(movie: movie, session: session))
            }
        }
        // `--self-check-intake`: the 無音カット choice is offered, persisted, and carried into the
        // TikTok intake command, so skipping the silent cut cannot regress unseen (user,
        // 2026-12-02).
        if arguments.contains("--self-check-intake") {
            Task { @MainActor in exit(SelfCheck.intakeOptionCheck()) }
        }
        // `--self-check-viewer`: the Viewer's own check window runs every item in process and
        // prints them, so the window the user opens is measured too (user, 2026-11-29).
        if arguments.contains("--self-check-viewer") {
            Task { @MainActor in
                let model = ViewerCheckModel()
                await model.run()
                for check in model.checks {
                    print("viewer \(check.ok ? "PASS" : "FAIL") \(check.name) \(check.detail)")
                }
                print("viewer \(model.summary)")
                exit(model.failures == 0 ? 0 : 1)
            }
        }
        // `--self-check-join MOVIE [LIBRARY]`: this bundle plays the join order itself and exits.
        if let movie = SelfCheck.joinMovie(arguments) {
            Task { @MainActor in
                let status = await SelfCheck.join(
                    movie: movie, library: SelfCheck.joinLibrary(arguments), session: session)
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
        // `--self-check-group-export MOVIE GROUP FOLDER`: the 書き出し button's own path writes that
        // group with the high-quality pass on, and the written movie is judged.
        if let check = SelfCheck.groupExportMovie(arguments) {
            Task { @MainActor in
                let status = await SelfCheck.groupExportCheck(
                    movie: check.movie, group: check.group, folder: check.folder,
                    sourceResolution: check.sourceResolution, inLibrary: check.inLibrary,
                    noReplace: check.noReplace, upscale: check.upscale,
                    noHighQuality: check.noHighQuality, skipFaceGate: check.skipFaceGate)
                exit(status)
            }
        }
        // `--self-check-export-srt MOVIE GROUP FOLDER [DELIVERY]`: the 書き出し path writes a group
        // with no transcript cues, and the .srt beside it must be the captions the movie draws,
        // re-timed to its ranges; a delivery gets that same sidecar written beside it
        // (user, 2026-11-24).
        if let check = SelfCheck.srtExportRequest(arguments) {
            Task { @MainActor in
                let status = await SelfCheck.srtExportCheck(
                    movie: check.movie, group: check.group, folder: check.folder,
                    delivery: check.delivery)
                exit(status)
            }
        }
        // `--self-check-group-bgm-audio WORK`: a synthetic movie's group, written through the
        // panel's export, keeps its bed in every segment (user, 2026-12-02).
        if let work = SelfCheck.groupBGMAudioRequest(arguments) {
            Task { @MainActor in
                exit(await SelfCheck.groupBGMAudioCheck(work: work))
            }
        }
        // `--self-check-group-audio MOVIE GROUP WRITTEN`: an already written group clip's bed is
        // judged segment by segment (user, 2026-12-02).
        if let check = SelfCheck.groupAudioRequest(arguments) {
            Task { @MainActor in
                exit(
                    await SelfCheck.groupAudioCheck(
                        movie: check.movie, group: check.group, written: check.written))
            }
        }
        // `--self-check-caption-edit-live MOVIE [SECONDS]`: saving an edit while the movie stays
        // open must change what the player draws (user, 2026-11-24: a cold open drew the edit,
        // but the user's own saved edit was still drawn as the old text).
        if let movie = SelfCheck.captionEditLiveRequest(arguments) {
            let seconds = SelfCheck.captionEditLiveSeconds(arguments)
            Task { @MainActor in
                exit(await SelfCheck.captionEditLiveCheck(movie: movie, seconds: seconds))
            }
        }
        // `--self-check-caption-batch MOVIE`: the 字幕を一括置換 sheet's own path — two
        // replacements in a row, each previewed, written and drawn, then undone one at a time
        // (user, 2026-11-26).
        if let movie = SelfCheck.captionBatchRequest(arguments) {
            Task { @MainActor in
                exit(await SelfCheck.captionBatchCheck(movie: movie))
            }
        }
        // `--self-check-caption-edits MOVIE [SRT]`: every saved caption edit (new text, new
        // speaker, a split, a removal) must be in the captions the Viewer draws and in the SRT
        // given (user, 2026-11-24: Group 2's edits were not reflected in the Viewer).
        if let check = SelfCheck.captionEditsRequest(arguments) {
            Task { @MainActor in
                exit(await SelfCheck.captionEditsCheck(movie: check.movie, srt: check.srt))
            }
        }
        // `--self-check-speakers MOVIE`: the Viewer's own path reads the delivery's speaker table,
        // the labels beside it and puts every caption on one of them (user, 2026-11-29).
        if let movie = SelfCheck.speakersRequest(arguments) {
            Task { @MainActor in
                exit(await SelfCheck.speakersCheck(movie: movie))
            }
        }
        // `--write-caption-srt MOVIE`: the .srt beside the movie is its transcript with only the
        // corrected captions merged in, as an export writes it (user, 2026-11-24).
        if let movie = SelfCheck.writeCaptionSrtRequest(arguments) {
            Task { @MainActor in
                exit(await SelfCheck.writeCaptionSrt(movie: movie))
            }
        }
        // `--self-check-caption-deletions MOVIE [SRT]`: a caption deleted in the 字幕 window must
        // not reach the drawn captions or the SRT beside the export (user, 2026-11-24).
        if let check = SelfCheck.captionDeletionsRequest(arguments) {
            exit(SelfCheck.captionDeletionsCheck(movie: check.movie, srt: check.srt))
        }
        // `--self-check-crop MOVIE FOLDER`: this bundle writes a 9:16 window of a landscape movie,
        // measures the written picture and joins it with another movie's group.
        if let check = CropCheck.request(arguments) {
            Task { @MainActor in
                let status = await CropCheck.run(movie: check.movie, folder: check.folder)
                exit(status)
            }
        }
        // `--self-check-subtitle-preset MOVIE`: the preset stored beside the movie must resolve
        // to a registered one whose stored style is the preset's own (user, 2026-11-23).
        if let check = SelfCheck.subtitlePresetMovie(arguments) {
            exit(SelfCheck.subtitlePresetCheck(movie: check.movie, preset: check.preset))
        }
        // `--self-check-subtitle-delete`: the 字幕 window's menu and left swipe delete an added
        // preset through one call and leave a shipped one alone (user, 2026-11-24).
        if SelfCheck.subtitleDeleteRequested(arguments) {
            exit(SelfCheck.subtitleDeleteCheck())
        }
        // `--self-check-launch`: a launch with no --library must list the default library itself,
        // so a sidebar that never fills is measured instead of guessed (user, 2026-11-23).
        if SelfCheck.launchRequested(arguments) {
            Task { @MainActor in
                exit(await SelfCheck.launchCheck(session: session))
            }
        }
        // `--self-check-search-thumbnails LIBRARY QUERY`: the search window must draw each hit's
        // own frame at its timestamp (user, 2026-11-27).
        if let check = SelfCheck.searchThumbnailsRequest(arguments) {
            Task { @MainActor in
                exit(
                    await SelfCheck.searchThumbnailsCheck(
                        library: check.library, query: check.query, session: session))
            }
        }
        // `--self-check-link-picker MOVIE [LIBRARY]`: the link picker's filter, and the link it
        // adds, are measured against the real library (user, 2026-11-25).
        if let check = SelfCheck.linkPickerRequest(arguments) {
            Task { @MainActor in
                exit(
                    await SelfCheck.linkPickerCheck(
                        movie: check.movie, library: check.library, session: session))
            }
        }
        // `--self-check-se [ROOT]`: the sound-effect library, a section's placed sounds, a group's
        // own BGM, a link taking the linked group's bed, a mixed movie's measured audio and the
        // clipping waveform's default zoom are measured, not remembered (user, 2026-11-29).
        if let root = SelfCheck.seRequest(arguments) {
            Task { @MainActor in
                // The SE check builds an AVFoundation mix and a floating panel; an ordinary exit
                // can wait in their teardown, so flush the report and leave at once.
                let code = await SelfCheck.seCheck(root: root)
                fflush(stdout)
                fflush(stderr)
                _exit(code)
            }
        }
        // `--self-check-se-tab MOVIE`: the group's audio tabs are in the running window, and the
        // SE tab places sounds on the group rather than in a cut-interval picker (user, 2026-11-30).
        if let movie = SelfCheck.seTabRequest(arguments) {
            Task { @MainActor in
                exit(await SelfCheck.seTabCheck(movie: movie, session: session))
            }
        }
        // `--self-check-waveform`: the clipping waveform's 512x default and the mouse scrub's
        // precision at that zoom (user, 2026-11-29).
        if SelfCheck.waveformRequested(arguments) {
            Task { @MainActor in
                exit(SelfCheck.waveformCheck())
            }
        }
        // `--self-check-group-bgm-audio`: the group's own bed measured in the exported movie, and
        // silence when the group turns it off (user, 2026-11-29).
        if SelfCheck.groupBGMAudioRequested(arguments) {
            Task { @MainActor in
                exit(await SelfCheck.groupBGMAudioCheck())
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
        // The registered subtitle presets, applied to the open video (2026-11-23).
        Window("Subtitles", id: SubtitleLibraryView.windowID, content: makeSubtitleView)
            .defaultSize(width: 900, height: 680)
        // Every capability's measured check, run inside the app: the five features are verified
        // where they are used, not from a command's exit status (user, 2026-11-29).
        Window("Checks", id: ViewerCheckView.windowID) { ViewerCheckView() }
            .defaultSize(width: 760, height: 560)
        // The running build's ID, visible in the app and copyable (user, 2026-11-30).
        Window("Build", id: BuildInfoView.windowID) { BuildInfoView() }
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

    func makeSubtitleView() -> SubtitleLibraryView {
        SubtitleLibraryView(captions: session.captions)
    }

    func makeBGMView() -> BGMLibraryView {
        BGMLibraryView(model: bgm)
    }

    func makeRootView() -> TranscriptRootView {
        TranscriptRootView(session: session, intake: intake)
    }

    func makeWindowContent() -> some View {
        makeRootView()
            .onOpenURL(perform: session.openLibrary)
            .background { BuildWindowLaunchCloser() }
    }
}
