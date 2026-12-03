import Foundation

/// `source-picture REQUEST.json` measures where a wide recording's picture is and prints one
/// JSON report. Any failure exits non-zero with a message on stderr and no report.
@main
struct SourcePictureCommand {
  static func main() async {
    do {
      let report = try await execute(arguments: CommandLine.arguments)
      FileHandle.standardOutput.write(try report.data())
      FileHandle.standardOutput.write(Data("\n".utf8))
    } catch {
      FileHandle.standardError.write(Data("source-picture failed: \(error)\n".utf8))
      exit(1)
    }
  }

  static func execute(arguments: [String]) async throws -> PictureAreaReport {
    guard arguments.count == 2 else {
      throw PictureAreaError.invalid("usage: source-picture REQUEST.json")
    }
    return try await PictureAreaRunner.run(PictureInvocation.read(arguments[1]))
  }
}
