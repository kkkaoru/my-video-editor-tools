import CaptionRender
import Foundation

/// Burns a delivery's caption plan into (ranges of) its movie and prints the JSON report.
@main
struct CaptionBurnMain {
  static func main() async {
    do {
      let arguments = Array(CommandLine.arguments.dropFirst())
      if arguments.first == "check-loop", arguments.count == 2 {
        let report = try await LoopAudioCheck.measure(URL(fileURLWithPath: arguments[1]))
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        try FileHandle.standardOutput.write(contentsOf: encoder.encode(report) + Data("\n".utf8))
        exit(report.isClean ? 0 : 1)
      }
      let command = try CaptionBurnCommand(
        arguments: arguments,
        directory: URL(fileURLWithPath: FileManager.default.currentDirectoryPath))
      let report = try await command.run()
      let encoder = JSONEncoder()
      encoder.outputFormatting = [.sortedKeys]
      try FileHandle.standardOutput.write(contentsOf: encoder.encode(report) + Data("\n".utf8))
    } catch {
      FileHandle.standardError.write(Data("\(error)\n".utf8))
      exit(1)
    }
  }
}
