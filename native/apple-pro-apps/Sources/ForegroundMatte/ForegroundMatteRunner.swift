import AVFoundation
import CoreGraphics
import CoreImage
import CoreMedia
import CoreVideo
import Foundation
import Vision

/// Sequential single-pass decode plus a local Vision foreground-instance union.
/// The source is only read; nothing is uploaded and no other network client is
/// used. `VNGenerateForegroundInstanceMaskRequest` runs entirely on this Mac.
enum ForegroundMatteRunner {
  /// Inferences per second one run may ask the shared model service for: two runs at full speed
  /// stop it answering every request, and only a restart of the service recovers it.
  static let inferencesPerSecond = 6
  /// Masks between writes of the union: a run that stops loses at most this many.
  static let boundsEvery = 16
  /// Above this share of the window a reading is the model failing rather than a silhouette.
  static let saturatedShare = 0.97

  static func run(_ invocation: MatteInvocation) async throws -> ForegroundMatteReport {
    try Task.checkCancellation()
    let source = try existingSource(invocation.source)
    let asset = AVURLAsset(url: source)
    let duration = try await asset.load(.duration)
    guard duration.isNumeric, duration.epoch == 0, duration > .zero else {
      throw ForegroundMatteError.invalid("the source duration is invalid")
    }
    let durationSeconds = duration.seconds
    guard durationSeconds.isFinite, durationSeconds > 0,
      durationSeconds <= ForegroundMatteRequest.maximumSeconds
    else {
      throw ForegroundMatteError.invalid("the source duration is outside the supported range")
    }
    let tracks = try await asset.loadTracks(withMediaType: .video)
    guard tracks.count == 1, let track = tracks.first else {
      throw ForegroundMatteError.invalid("the source must have exactly one video track")
    }
    let naturalSize = try await track.load(.naturalSize)
    let transform = try await track.load(.preferredTransform)
    let nominalFrameRate = Double(try await track.load(.nominalFrameRate))
    let geometry = try MatteFrameGeometry(naturalSize: naturalSize, transform: transform)
    try geometry.validate(invocation.crop)
    let limitSeconds = min(invocation.seconds ?? durationSeconds, durationSeconds)
    let schedule = try MatteSchedule(
      rate: invocation.rate, limitSeconds: limitSeconds, nominalFrameRate: nominalFrameRate)
    try MatteOutput.prepare(invocation.directory)
    try Task.checkCancellation()

    let reader = try AVAssetReader(asset: asset)
    let output = AVAssetReaderTrackOutput(
      track: track,
      outputSettings: [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA])
    guard reader.canAdd(output) else {
      throw ForegroundMatteError.unavailable("cannot attach the video decoder")
    }
    reader.add(output)
    // A resumed run reads from just before the first mask it must write: decoding the recording
    // from its start to reach that point would cost minutes on every restart.
    let resumed = min(invocation.start, schedule.count)
    // A run asked for a part of the sequence stops at its end: several runs of one recording are
    // asked for at once, each over its own stretch of it.
    let stop = min(schedule.count, resumed + (invocation.count ?? schedule.count))
    let first = max(0, resumed - MatteCleanup.neighbours)
    if first > 0 {
      let seconds = max(0, schedule.seconds(at: first) - 1)
      let start = CMTime(seconds: seconds, preferredTimescale: 600)
      let end = CMTime(seconds: limitSeconds, preferredTimescale: 600)
      reader.timeRange = CMTimeRange(start: start, end: max(start, end))
    }
    guard reader.startReading() else {
      throw ForegroundMatteError.unavailable("cannot start the video decoder")
    }
    defer {
      if reader.status == .reading { reader.cancelReading() }
    }
    let context = CIContext()
    defer { context.clearCaches() }

    var recentAreas: [Int] = []
    var masks: [MatteMask] = []
    var bounds = MatteBounds(width: invocation.crop.width, height: invocation.crop.height)
    // A run the model service interrupted leaves its masks in the directory; the next run starts
    // from there, and the union it reports covers the masks it did not read again.
    if let earlier = MatteOutput.bounds(directory: invocation.directory) {
      bounds = earlier
    }
    var cleaner = MatteCleaner()
    var selector = MatteFrameSelector(schedule: schedule, start: first)
    // The foreground model runs in a shared inference service: two copies of this tool at full
    // speed stop it answering every request, and only a restart of the service recovers it.
    let pause = 1000 / ForegroundMatteRunner.inferencesPerSecond
    var previousTime: CMTime?
    var decodedFrames = 0
    var stoppedAtLimit = false
    while let sample = output.copyNextSampleBuffer() {
      try Task.checkCancellation()
      decodedFrames += 1
      guard decodedFrames <= schedule.maximumDecodedFrames else {
        throw ForegroundMatteError.unavailable("the decoder exceeded its frame budget")
      }
      guard CMSampleBufferIsValid(sample), CMSampleBufferDataIsReady(sample),
        let pixels = CMSampleBufferGetImageBuffer(sample)
      else {
        throw ForegroundMatteError.invalid("the decoder returned an unusable frame")
      }
      let time = CMSampleBufferGetPresentationTimeStamp(sample)
      guard time.isNumeric, time.timescale > 0, time.epoch == 0, time >= .zero,
        previousTime.map({ time > $0 }) ?? true
      else {
        throw ForegroundMatteError.invalid(
          "the decoder returned an invalid or unordered presentation time")
      }
      previousTime = time
      if time >= schedule.limitTime {
        stoppedAtLimit = true
        break
      }
      if selector.nextIndex >= stop {
        stoppedAtLimit = true
        break
      }
      guard let index = selector.select(frameTime: time), index >= first else { continue }
      let image = try autoreleasepool {
        try croppedImage(
          pixels: pixels, transform: transform, crop: invocation.crop, geometry: geometry,
          context: context)
      }
      let plane = try await maskPlane(
        image: image, width: invocation.crop.width, height: invocation.crop.height, context: context)
      try await Task.sleep(for: .milliseconds(pause))
      let seconds = schedule.seconds(at: index)
      // A mask's cleanup reads the masks either side of it, so it is written once they exist.
      if let ready = try cleaner.push(index: index, seconds: seconds, plane: plane) {
        // One reading that calls a large part of the window her would frame the panel by the
        // window and shrink her on the canvas for the whole recording: the union takes only
        // silhouettes the size hers usually is.
        let area = litCount(ready.plane)
        if !outlier(area, recent: recentAreas) {
          bounds.add(ready.plane)
        }
        recentAreas.append(area)
        if recentAreas.count > areaWindow {
          recentAreas.removeFirst()
        }
        // The masks before `resumed` are already published: they were read again only to give the
        // cleaner the neighbours its first masks need.
        guard ready.index >= resumed else { continue }
        masks.append(
          try publish(ready, directory: invocation.directory, prefix: invocation.prefix))
        // The model service can stop answering at any point; the union is kept beside the masks
        // as they are written so the next run resumes without losing the box it had reached.
        if masks.count % Self.boundsEvery == 0 {
          try MatteOutput.write(
            bounds: bounds, directory: invocation.directory, width: invocation.crop.width,
            height: invocation.crop.height, count: resumed + masks.count,
            record: invocation.bounds)
        }
      }
    }
    for ready in try cleaner.flush() {
      bounds.add(ready.plane)
      guard ready.index >= resumed else { continue }
      masks.append(try publish(ready, directory: invocation.directory, prefix: invocation.prefix))
    }
    try Task.checkCancellation()
    try validate(reader: reader, stoppedAtLimit: stoppedAtLimit)
    try MatteOutput.write(
      bounds: bounds, directory: invocation.directory, width: invocation.crop.width,
      height: invocation.crop.height, count: resumed + masks.count, record: invocation.bounds)

    return ForegroundMatteReport(
      masks: masks, width: invocation.crop.width, height: invocation.crop.height,
      frames: masks.count, duration: durationSeconds, bounds: bounds.values)
  }

  /// Crop in the display-oriented Core Image space and let Core Image convert the
  /// decoded 32BGRA frame to RGBA8; no handwritten channel swizzle or row copy.
  private static func croppedImage(
    pixels: CVPixelBuffer, transform: CGAffineTransform, crop: MatteCrop,
    geometry: MatteFrameGeometry, context: CIContext
  ) throws -> CGImage {
    guard CVPixelBufferGetPixelFormatType(pixels) == kCVPixelFormatType_32BGRA,
      !CVPixelBufferIsPlanar(pixels)
    else {
      throw ForegroundMatteError.invalid("the decoder did not produce packed 32BGRA frames")
    }
    guard let colorSpace = CVImageBufferGetColorSpace(pixels)?.takeUnretainedValue(),
      colorSpace.model == .rgb
    else {
      throw ForegroundMatteError.invalid("the decoded frame has no RGB color space")
    }
    let display = CIImage(cvPixelBuffer: pixels).transformed(by: transform)
    let extent = display.extent
    guard extent.width.rounded() == extent.width, extent.height.rounded() == extent.height,
      Int(extent.width) == geometry.width, Int(extent.height) == geometry.height
    else {
      throw ForegroundMatteError.invalid(
        "the decoded frame differs from the source display geometry")
    }
    // Core Image has a bottom-left origin; crop values are top-left display pixels.
    let normalized = display.transformed(
      by: CGAffineTransform(translationX: -extent.minX, y: -extent.minY))
    let rect = CGRect(
      x: CGFloat(crop.x), y: CGFloat(geometry.height - crop.y - crop.height),
      width: CGFloat(crop.width), height: CGFloat(crop.height))
    guard
      let image = context.createCGImage(
        normalized.cropped(to: rect), from: rect, format: .RGBA8, colorSpace: colorSpace)
    else {
      throw ForegroundMatteError.unavailable("cannot render the cropped frame")
    }
    return image
  }

  /// Write one cleaned mask and describe it in the report.
  private static func publish(
    _ ready: MatteCleaner.Ready, directory: URL, prefix: String
  ) throws -> MatteMask {
    let url = try MatteNaming.maskURL(directory: directory, prefix: prefix, index: ready.index)
    try MatteOutput.publish(try ForegroundMaskImage.pngData(ready.plane), to: url)
    return MatteMask(seconds: ready.seconds, path: url.path)
  }

  /// Revision 1 of the foreground-instance request, unioned over `allInstances`
  /// and scaled back to the crop. Absent or empty observations stay fully black.
  /// Vision cancels a request when the GPU is busy with another model run; a cancelled pass is
  /// retried a few times before the recording fails, so a second pipeline beside this one cannot
  /// end the sequence early.
  static let maskAttempts = 4
  static let maskRetrySeconds: UInt64 = 1_000_000_000

  private static func maskPlane(
    image: CGImage, width: Int, height: Int, context: CIContext
  ) async throws -> MattePlane {
    var attempt = 1
    while true {
      do {
        let plane = try await once(image: image, width: width, height: height, context: context)
        // A reading that calls the whole window her is the model failing, not a silhouette: it
        // fills the panel with the picture behind her, and the union it would widen frames the
        // panel by the window. The reading is asked for again, and refused when it keeps saying it.
        if litShare(plane) <= saturatedShare {
          return plane
        }
        guard attempt < maskAttempts else {
          throw ForegroundMatteError.unavailable(
            "the model returned a mask covering the whole window")
        }
        attempt += 1
        try await Task.sleep(nanoseconds: maskRetrySeconds * UInt64(attempt))
      } catch let error as ForegroundMatteError where attempt < maskAttempts && error.isBusy {
        attempt += 1
        try await Task.sleep(nanoseconds: maskRetrySeconds * UInt64(attempt))
      }
    }
  }

  /// How many masks the usual silhouette's size is taken over.
  static let areaWindow = 128

  /// Whether a mask is far larger or smaller than the ones around it: a reading of the window's
  /// background, not of her.
  static func outlier(_ area: Int, recent: [Int]) -> Bool {
    guard recent.count >= 32 else { return false }
    let usual = recent.sorted()[recent.count / 2]
    return area > usual * 2 || area * 4 < usual
  }

  /// The share of a mask that is lit: a silhouette covers part of its window, never all of it.
  /// How many pixels of a mask are lit.
  private static func litCount(_ plane: MattePlane) -> Int {
    plane.pixels.reduce(0) { $0 + ($1 > MattePlane.lit ? 1 : 0) }
  }

  private static func litShare(_ plane: MattePlane) -> Double {
    let lit = plane.pixels.reduce(0) { $0 + ($1 > MattePlane.lit ? 1 : 0) }
    return Double(lit) / Double(plane.pixels.count)
  }

  private static func once(
    image: CGImage, width: Int, height: Int, context: CIContext
  ) async throws -> MattePlane {
    let handler = ImageRequestHandler(image, orientation: .up)
    let request = GenerateForegroundInstanceMaskRequest(.revision1)
    let observation: InstanceMaskObservation?
    do {
      observation = try await handler.perform(request)
    } catch {
      throw ForegroundMatteError.busy("\(error)")
    }
    try Task.checkCancellation()
    guard let observation, !observation.allInstances.isEmpty else {
      return try MattePlane(
        width: width, height: height, pixels: [UInt8](repeating: 0, count: width * height))
    }
    let pixels = try observation.generateScaledMask(
      for: observation.allInstances, scaledToImageFrom: handler)
    try Task.checkCancellation()
    return try autoreleasepool {
      let mask = CIImage(cvPixelBuffer: pixels)
      let expected = CGRect(x: 0, y: 0, width: width, height: height)
      guard mask.extent == expected else {
        throw ForegroundMatteError.unavailable("the Vision mask size differs from the crop")
      }
      guard
        let gray = context.createCGImage(
          mask, from: expected, format: .L8, colorSpace: CGColorSpaceCreateDeviceGray())
      else {
        throw ForegroundMatteError.unavailable("cannot render the Vision mask")
      }
      return try ForegroundMaskImage.plane(from: gray, width: width, height: height)
    }
  }

  private static func validate(reader: AVAssetReader, stoppedAtLimit: Bool) throws {
    switch reader.status {
    case .completed:
      return
    case .reading where stoppedAtLimit:
      return
    case .reading:
      throw ForegroundMatteError.unavailable("the video decoder ended before completing")
    case .failed:
      throw ForegroundMatteError.unavailable("the video decoder failed")
    case .cancelled:
      throw ForegroundMatteError.unavailable("the video decoder was cancelled")
    case .unknown:
      throw ForegroundMatteError.unavailable("the video decoder did not start")
    @unknown default:
      throw ForegroundMatteError.unavailable("the video decoder returned an unknown status")
    }
  }

  private static func existingSource(_ url: URL) throws -> URL {
    let resolved = url.resolvingSymlinksInPath()
    let values: URLResourceValues
    do {
      values = try resolved.resourceValues(forKeys: [.isRegularFileKey])
    } catch {
      throw ForegroundMatteError.invalid("the source is unreadable: \(error.localizedDescription)")
    }
    guard values.isRegularFile == true else {
      throw ForegroundMatteError.invalid("the source must be a regular file")
    }
    return resolved
  }
}
