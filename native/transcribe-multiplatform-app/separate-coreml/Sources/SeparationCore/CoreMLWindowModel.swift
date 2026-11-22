import CoreML
import Foundation

/// The Core ML program on the GPU; `.cpuAndGPU` because the Neural Engine does not compile this graph.
///
/// A package with several functions (one per window length, all sharing one weight file) is loaded
/// function by function, so a short clip runs at a short length instead of being padded to the longest:
/// 0.43x the prediction time on 40 real overlap clips, and closer to the upstream model (2026-11-14).
public final class CoreMLWindowModel: WindowModel {
  private static let inputName = "wave"
  private static let outputName = "tracks"
  private static let trackCount = 2

  public let windowSizes: [Int]
  private let models: [Int: MLModel]
  private let compiled: URL?

  /// Loads `.mlmodelc` as it is. `.mlpackage` is compiled into `folder` and removed by `removeCompiled()`,
  /// in a folder the app clears, because a kill cannot clean up after itself.
  public init(source: URL, compilingIn folder: URL) throws {
    var moved: URL?
    if source.pathExtension != "mlmodelc" {
      let target = folder.appendingPathComponent("separation.mlmodelc")
      let manager = FileManager.default
      if manager.fileExists(atPath: target.path) { try manager.removeItem(at: target) }
      try manager.moveItem(at: MLModel.compileModel(at: source), to: target)
      moved = target
    }
    compiled = moved
    let url = moved ?? source
    var found: [Int: MLModel] = [:]
    for name in try Self.functionNames(at: url) {
      let model = try Self.load(url, function: name)
      guard let size = Self.windowSize(of: model) else {
        throw SeparationError.invalidModel("expected a fixed input `wave` of [1, samples]")
      }
      guard found.updateValue(model, forKey: size) == nil else {
        throw SeparationError.invalidModel("two functions take \(size) samples")
      }
    }
    models = found
    windowSizes = found.keys.sorted()
  }

  public func removeCompiled() throws {
    if let compiled { try FileManager.default.removeItem(at: compiled) }
  }

  public func tracks(of window: [Float]) throws -> [[Float]] {
    guard let model = models[window.count] else {
      throw SeparationError.invalidModel("no function takes \(window.count) samples")
    }
    // A pool per window: Core ML's autoreleased buffers would otherwise pile up over a long request.
    return try autoreleasepool {
      let input = MLMultiArray(MLShapedArray<Float>(scalars: window, shape: [1, window.count]))
      let features = try MLDictionaryFeatureProvider(dictionary: [Self.inputName: input])
      guard let output = try model.prediction(from: features).featureValue(for: Self.outputName)?.multiArrayValue,
        output.shape.map(\.intValue) == [Self.trackCount, 1, window.count]
      else {
        throw SeparationError.invalidModel("expected an output `tracks` of [2, 1, samples]")
      }
      let scalars = MLShapedArray<Float>(converting: output).scalars
      return (0..<Self.trackCount).map { Array(scalars[$0 * window.count..<($0 + 1) * window.count]) }
    }
  }

  /// The package's functions; `[nil]` (its one default) for a model with none.
  private static func functionNames(at url: URL) throws -> [String?] {
    // made inside the task: an MLModelAsset is not Sendable
    let names = try blocking { try await MLModelAsset(url: url).functionNames }
    return names.isEmpty ? [nil] : names
  }

  private static func load(_ url: URL, function: String?) throws -> MLModel {
    let configuration = MLModelConfiguration()
    configuration.computeUnits = .cpuAndGPU
    configuration.functionName = function
    return try MLModel(contentsOf: url, configuration: configuration)
  }

  private static func windowSize(of model: MLModel) -> Int? {
    guard let shape = model.modelDescription.inputDescriptionsByName[inputName]?
      .multiArrayConstraint?.shape.map(\.intValue), shape.count == 2, shape[0] == 1, shape[1] > 0
    else { return nil }
    return shape[1]
  }
}

private final class Outcome<Value>: @unchecked Sendable {
  var result: Result<Value, any Error> = .failure(SeparationError.invalidModel("no answer from Core ML"))
}

/// Waits for an async Core ML call from this synchronous tool; the work runs off the calling thread.
private func blocking<Value>(_ work: @escaping @Sendable () async throws -> Value) throws -> Value {
  let outcome = Outcome<Value>()
  let done = DispatchSemaphore(value: 0)
  Task.detached {
    do { outcome.result = .success(try await work()) } catch { outcome.result = .failure(error) }
    done.signal()
  }
  done.wait()
  return try outcome.result.get()
}
