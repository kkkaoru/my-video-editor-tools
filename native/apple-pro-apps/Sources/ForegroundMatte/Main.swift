import Foundation

/// `foreground-matte REQUEST.json` writes sampled foreground masks and prints one
/// JSON report. Any failure exits non-zero with a message on stderr and no report.
@main
struct ForegroundMatteCommand {
  static func main() async {
    do {
      let report = try await execute(arguments: CommandLine.arguments)
      let encoder = JSONEncoder()
      encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
      let data = try encoder.encode(report)
      FileHandle.standardOutput.write(data)
      FileHandle.standardOutput.write(Data("\n".utf8))
    } catch {
      FileHandle.standardError.write(Data("foreground-matte failed: \(error)\n".utf8))
      exit(1)
    }
  }

  static func execute(arguments: [String]) async throws -> ForegroundMatteReport {
    guard arguments.count == 2 else {
      throw ForegroundMatteError.invalid("usage: foreground-matte REQUEST.json")
    }
    let requestURL = URL(
      fileURLWithPath: arguments[1],
      relativeTo: URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
    ).standardizedFileURL
    let data = try readRequest(requestURL)
    let request: ForegroundMatteRequest
    do {
      request = try JSONDecoder().decode(ForegroundMatteRequest.self, from: data)
    } catch {
      throw ForegroundMatteError.invalid("the request JSON is invalid: \(error)")
    }
    return try await ForegroundMatteRunner.run(MatteInvocation(request: request))
  }

  /// The request is a small local document; never read an unbounded stream.
  private static func readRequest(_ url: URL) throws -> Data {
    let handle: FileHandle
    do {
      handle = try FileHandle(forReadingFrom: url)
    } catch {
      throw ForegroundMatteError.invalid(
        "cannot open the request file: \(error.localizedDescription)")
    }
    defer { handle.closeFile() }
    guard let data = try handle.read(upToCount: 65_537), data.count <= 65_536 else {
      throw ForegroundMatteError.invalid("the request must be at most 64 KiB")
    }
    return data
  }
}
