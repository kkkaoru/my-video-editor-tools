import AppKit
import Foundation
import Testing

@testable import TranscriptViewer

/// Space plays and pauses the movie, and a text field that has the keyboard keeps its space
/// (user, 2026-12-02).
@MainActor
struct TransportSpaceTests {
    static func space(_ window: NSWindow?, flags: NSEvent.ModifierFlags = []) -> NSEvent {
        NSEvent.keyEvent(
            with: .keyDown, location: .zero, modifierFlags: flags, timestamp: 0,
            windowNumber: window?.windowNumber ?? 0, context: nil, characters: " ",
            charactersIgnoringModifiers: " ", isARepeat: false, keyCode: 49)!
    }

    static func window() -> NSWindow {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 400, height: 300),
            styleMask: [.titled], backing: .buffered, defer: true)
        window.contentView = NSView(frame: NSRect(x: 0, y: 0, width: 400, height: 300))
        // The event finds its window by number, so the window has to be on screen for the
        // first responder to be readable from it.
        window.makeKeyAndOrderFront(nil)
        return window
    }

    @Test func aBareSpaceInTheWindowPlaysOrPauses() {
        #expect(PlaybackSession.spacePlaysOrPauses(Self.space(Self.window())))
    }

    @Test func aModifiedSpaceIsLeftToTheApp() {
        let window = Self.window()
        #expect(!PlaybackSession.spacePlaysOrPauses(Self.space(window, flags: .shift)))
        #expect(!PlaybackSession.spacePlaysOrPauses(Self.space(window, flags: .command)))
    }

    @Test func anotherKeyIsLeftAlone() {
        let window = Self.window()
        let key = NSEvent.keyEvent(
            with: .keyDown, location: .zero, modifierFlags: [], timestamp: 0,
            windowNumber: window.windowNumber, context: nil, characters: "i",
            charactersIgnoringModifiers: "i", isARepeat: false, keyCode: 34)!
        #expect(!PlaybackSession.spacePlaysOrPauses(key))
    }

    @Test func aSpaceTypedIntoATextFieldStaysASpace() throws {
        let window = Self.window()
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 200, height: 24))
        window.contentView?.addSubview(field)
        try #require(window.makeFirstResponder(field))
        let event = try #require(Self.space(window))
        try #require(event.window === window)
        #expect(!PlaybackSession.spacePlaysOrPauses(event))
        // While it is typing, the field's editor is the first responder.
        if let editor = field.currentEditor() {
            window.makeFirstResponder(editor)
            #expect(!PlaybackSession.spacePlaysOrPauses(event))
        }
    }

    @Test func aSessionStartsPaused() {
        let session = PlaybackSession()
        #expect(!session.isPlaying)
        #expect(session.transportTitle == "再生")
    }
}
