import Foundation

/// The build actually running: the linker's own UUID for this executable, when that file was
/// written, and the checkout's commit. Every build links a new UUID, so the app itself answers
/// "was a build performed?" instead of a file's timestamp being guessed (user, 2026-11-30).
enum BuildInfo {
    /// What the app shows and what an agent quotes.
    struct Value: Equatable {
        let uuid: String
        let built: String
        let commit: String

        /// One line: the UUID, when the binary was written, and the commit it came from.
        var id: String { "\(uuid) · \(built) · \(commit)" }
    }

    static func current(
        executable: URL? = Bundle.main.executableURL, fileManager: FileManager = .default
    ) -> Value {
        let url = executable ?? URL(fileURLWithPath: ProcessInfo.processInfo.arguments[0])
        return Value(
            uuid: uuid(ofMachO: url) ?? "unknown",
            built: built(at: url, fileManager: fileManager),
            commit: commit(near: url))
    }

    /// `date` of the binary's own last write, in local time; `unknown` when it cannot be read.
    static func built(at url: URL, fileManager: FileManager = .default) -> String {
        let attributes = try? fileManager.attributesOfItem(atPath: url.path(percentEncoded: false))
        guard let date = attributes?[.modificationDate] as? Date else { return "unknown" }
        return formatter.string(from: date)
    }

    static let formatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd HH:mm:ss"
        return formatter
    }()

    /// The `LC_UUID` load command's bytes as the 8-4-4-4-12 string `dwarfdump` prints, read from
    /// the Mach-O header itself so no external tool is needed.
    static func uuid(ofMachO url: URL) -> String? {
        guard let handle = try? FileHandle(forReadingFrom: url) else { return nil }
        defer { try? handle.close() }
        guard let head = try? handle.read(upToCount: 4_096), head.count >= 32 else { return nil }
        let magic = head.loadUInt(at: 0, as: UInt32.self)
        // Thin little-endian 64-bit and 32-bit Mach-O, and the universal wrapper that lists slices.
        switch magic {
        case 0xFEED_FACF:
            return uuid(in: head, commandsAt: 32, count: head.loadUInt(at: 16, as: UInt32.self))
        case 0xFEED_FACE:
            return uuid(in: head, commandsAt: 28, count: head.loadUInt(at: 16, as: UInt32.self))
        case 0xCAFE_BABE, 0xBEBA_FECA:
            // Universal: the first slice's own header sits at the offset the fat header names.
            guard head.count >= 20 else { return nil }
            let offset = head.loadUInt(at: 16, as: UInt32.self)
            guard offset > 0, offset < 4_096, head.count >= Int(offset) + 32 else { return nil }
            let slice = head.subdata(in: Int(offset)..<head.count)
            let sliceMagic = slice.loadUInt(at: 0, as: UInt32.self)
            let start = sliceMagic == 0xFEED_FACF ? 32 : (sliceMagic == 0xFEED_FACE ? 28 : 0)
            guard start > 0 else { return nil }
            return uuid(
                in: slice, commandsAt: start, count: slice.loadUInt(at: 16, as: UInt32.self))
        default:
            return nil
        }
    }

    /// Walks the load commands for `LC_UUID` (0x1b) and formats its 16 bytes.
    static func uuid(in data: Data, commandsAt start: Int, count: UInt32) -> String? {
        var offset = start
        for _ in 0..<min(Int(count), 512) {
            guard data.count >= offset + 8 else { return nil }
            let command = data.loadUInt(at: offset, as: UInt32.self)
            let size = data.loadUInt(at: offset + 4, as: UInt32.self)
            if command == 0x1b, data.count >= offset + 24 {
                let bytes = [UInt8](data[(offset + 8)..<(offset + 24)])
                let hex = bytes.map { String(format: "%02X", $0) }.joined()
                return [
                    hex.prefix(8), hex.dropFirst(8).prefix(4), hex.dropFirst(12).prefix(4),
                    hex.dropFirst(16).prefix(4), hex.dropFirst(20),
                ].joined(separator: "-")
            }
            guard size >= 8 else { return nil }
            offset += Int(size)
        }
        return nil
    }

    /// The checkout's short commit, from `.git` found above the binary; `no-git` when absent.
    static func commit(near url: URL, fileManager: FileManager = .default) -> String {
        var folder = url.deletingLastPathComponent()
        for _ in 0..<8 {
            let git = folder.appending(path: ".git")
            if fileManager.fileExists(atPath: git.path(percentEncoded: false)) {
                return read(git, fileManager: fileManager) ?? "no-commit"
            }
            folder = folder.deletingLastPathComponent()
        }
        return "no-git"
    }

    /// `.git/HEAD` names a ref; that ref's file, else `packed-refs`, holds the commit.
    private static func read(_ git: URL, fileManager: FileManager) -> String? {
        guard
            let head = try? String(
                contentsOf: git.appending(path: "HEAD"), encoding: .utf8)
        else { return nil }
        let trimmed = head.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.hasPrefix("ref:") else { return String(trimmed.prefix(7)) }
        let ref = trimmed.dropFirst(4).trimmingCharacters(in: .whitespaces)
        if let value = try? String(
            contentsOf: git.appending(path: ref), encoding: .utf8)
        {
            return String(value.trimmingCharacters(in: .whitespacesAndNewlines).prefix(7))
        }
        guard
            let packed = try? String(
                contentsOf: git.appending(path: "packed-refs"), encoding: .utf8)
        else { return nil }
        for line in packed.split(separator: "\n") where line.hasSuffix(" \(ref)") {
            return String(line.prefix(7))
        }
        return nil
    }
}

extension Data {
    /// A little-endian integer at `offset`, or 0 when the bytes are not there.
    func loadUInt<T: FixedWidthInteger>(at offset: Int, as type: T.Type) -> T {
        guard count >= offset + MemoryLayout<T>.size else { return 0 }
        return withUnsafeBytes { raw in
            raw.loadUnaligned(fromByteOffset: offset, as: T.self)
        }.littleEndian
    }
}
