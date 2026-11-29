import Foundation
import Testing

@testable import TranscriptViewer

/// The build ID must come from the running binary itself, so a rebuild reads differently and a
/// stale binary cannot claim to be the new build (user, 2026-11-30).
struct BuildInfoTests {
    @Test func theRunningBinarysLinkerUUIDIsReadAndWellFormed() throws {
        let binary = URL(fileURLWithPath: ProcessInfo.processInfo.arguments[0])
        let uuid = try #require(BuildInfo.uuid(ofMachO: binary))
        #expect(uuid.count == 36)
        #expect(uuid.split(separator: "-").map(\.count) == [8, 4, 4, 4, 12])
        #expect(uuid.allSatisfy { $0.isHexDigit || $0 == "-" })
        // The same binary always reports the same UUID; it is the link, not the moment.
        #expect(BuildInfo.uuid(ofMachO: binary) == uuid)
    }

    @Test func theIDCarriesTheUUIDTheWriteTimeAndTheCommit() throws {
        let binary = URL(fileURLWithPath: ProcessInfo.processInfo.arguments[0])
        let build = BuildInfo.current(executable: binary)
        #expect(build.uuid == (try #require(BuildInfo.uuid(ofMachO: binary))))
        #expect(!build.built.isEmpty)
        #expect(build.built == "unknown" || build.built.count == 19)
        #expect(!build.commit.isEmpty)
        #expect(build.id.contains(build.uuid))
        #expect(build.id.contains(build.built))
        #expect(build.id.contains(build.commit))
    }

    @Test func aFileThatIsNotMachOReportsNoUUID() throws {
        let folder = FileManager.default.temporaryDirectory
            .appending(path: "build-info-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let text = folder.appending(path: "note.txt")
        try "not a binary".write(to: text, atomically: true, encoding: .utf8)
        #expect(BuildInfo.uuid(ofMachO: text) == nil)
        #expect(BuildInfo.uuid(ofMachO: folder.appending(path: "missing")) == nil)
    }
}
