import Foundation
import Testing

/// SwiftPM recompiles a target only when a direct dependency's module file changes, and a module
/// whose interface is unchanged is not rewritten. A package module used through another target
/// can therefore change a struct's size without recompiling its users, which links two layouts
/// into one app (`CaptionPlan`'s `safeLeft` crashed the Viewer at launch that way).
struct PackageManifestTests {
    private static let root = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()

    /// Each target's dependencies as written in the manifest, product names included.
    private static func declaredDependencies(_ manifest: String) throws -> [String: Set<String>] {
        let target = try Regex(#"name: "(\w+)",\s*dependencies: \[(.*?)\]\s*\)"#)
            .dotMatchesNewlines()
        let name = try Regex(#""([\w-]+)""#)
        var declared: [String: Set<String>] = [:]
        for match in manifest.matches(of: target) {
            let target = try #require(match[1].substring)
            let list = try #require(match[2].substring)
            declared[String(target)] = Set(
                try list.matches(of: name).map { String(try #require($0[1].substring)) })
        }
        return declared
    }

    /// Every module the target's Swift files import.
    private static func imports(in directory: URL) throws -> Set<String> {
        let statement = try Regex(#"(?m)^(?:@\w+ )*import\s+(\w+)"#)
        let files = try #require(
            FileManager.default.enumerator(at: directory, includingPropertiesForKeys: nil))
        var modules = Set<String>()
        for case let file as URL in files where file.pathExtension == "swift" {
            let source = try String(contentsOf: file, encoding: .utf8)
            for match in source.matches(of: statement) {
                modules.insert(String(try #require(match[1].substring)))
            }
        }
        return modules
    }

    @Test func everyImportedPackageModuleIsADirectDependency() throws {
        let manifest = try String(
            contentsOf: Self.root.appending(path: "Package.swift"), encoding: .utf8)
        let declared = try Self.declaredDependencies(manifest)
        #expect(declared["TranscriptViewer"]?.contains("TranscriptCore") == true)
        let products = try Regex(#"\.product\(name: "(\w+)""#)
        let packageModules = Set(declared.keys).union(
            try manifest.matches(of: products).map { String(try #require($0[1].substring)) })
        for (target, dependencies) in declared {
            let parent = target.hasSuffix("Tests") ? "Tests" : "Sources"
            let directory = Self.root.appending(path: "\(parent)/\(target)")
            let missing = try Self.imports(in: directory)
                .intersection(packageModules).subtracting(dependencies).subtracting([target])
            #expect(missing.isEmpty, "\(target) imports \(missing.sorted()) without declaring them")
        }
    }
}
