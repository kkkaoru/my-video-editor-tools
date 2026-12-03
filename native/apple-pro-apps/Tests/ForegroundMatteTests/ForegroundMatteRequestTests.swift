import Foundation
import Testing

@testable import foreground_matte

private func makeRequest(
  path: String = "/abs/video.mp4",
  crop: MatteCrop = MatteCrop(x: 1400, y: 540, width: 520, height: 520),
  rate: Int = 15,
  directory: String = "/abs/out",
  prefix: String = "mask",
  seconds: Double? = nil,
  start: Int? = nil,
  count: Int? = nil,
  bounds: String? = nil
) -> ForegroundMatteRequest {
  ForegroundMatteRequest(
    path: path, crop: crop, rate: rate, directory: directory, prefix: prefix, seconds: seconds,
    start: start, count: count, bounds: bounds)
}

private func makeInvocation(
  start: Int? = nil, count: Int? = nil, bounds: String? = nil
) throws -> MatteInvocation {
  try MatteInvocation(request: makeRequest(start: start, count: count, bounds: bounds))
}

@Test func decodesTheDocumentedRequest() throws {
  let json = """
    {"path": "/abs/video.mp4",
     "crop": {"x": 1400, "y": 540, "width": 520, "height": 520},
     "rate": 15,
     "directory": "/abs/out",
     "prefix": "mask"}
    """
  let request = try JSONDecoder().decode(ForegroundMatteRequest.self, from: Data(json.utf8))
  #expect(request.path == "/abs/video.mp4")
  #expect(request.crop == MatteCrop(x: 1400, y: 540, width: 520, height: 520))
  #expect(request.rate == 15)
  #expect(request.directory == "/abs/out")
  #expect(request.prefix == "mask")
  #expect(request.seconds == nil)
  let invocation = try MatteInvocation(request: request)
  #expect(invocation.source.path == "/abs/video.mp4")
  #expect(invocation.directory.path == "/abs/out")
  #expect(invocation.crop == request.crop)
  #expect(invocation.rate == 15)
  #expect(invocation.prefix == "mask")
  #expect(invocation.seconds == nil)
  #expect(invocation.start == 0)
}

@Test func aResumedRunSaysWhereToStart() throws {
  // The masks before `start` are already in the directory: an interrupted run resumes there.
  let request = makeRequest(start: 4_200)
  let invocation = try MatteInvocation(request: request)
  #expect(invocation.start == 4_200)
}

@Test func aNegativeStartIsRefused() throws {
  #expect(throws: ForegroundMatteError.self) {
    _ = try MatteInvocation(request: makeRequest(start: -1))
  }
}

@Test func decodesTheOptionalSourceWindowLimit() throws {
  let json = """
    {"path": "/abs/video.mp4",
     "crop": {"x": 0, "y": 0, "width": 2, "height": 2},
     "rate": 2,
     "directory": "/abs/out",
     "prefix": "m",
     "seconds": 3.0}
    """
  let request = try JSONDecoder().decode(ForegroundMatteRequest.self, from: Data(json.utf8))
  #expect(request.seconds == 3)
  let invocation = try MatteInvocation(request: request)
  #expect(invocation.seconds == 3)
}

@Test func rejectsDocumentsMissingRequiredFields() {
  let json = #"{"path": "/abs/video.mp4", "rate": 15, "directory": "/abs/out", "prefix": "mask"}"#
  #expect(throws: DecodingError.self) {
    try JSONDecoder().decode(ForegroundMatteRequest.self, from: Data(json.utf8))
  }
}

@Test func rejectsAFractionalRateInsteadOfRoundingIt() {
  let json = """
    {"path": "/abs/video.mp4",
     "crop": {"x": 0, "y": 0, "width": 2, "height": 2},
     "rate": 15.5,
     "directory": "/abs/out",
     "prefix": "mask"}
    """
  #expect(throws: DecodingError.self) {
    try JSONDecoder().decode(ForegroundMatteRequest.self, from: Data(json.utf8))
  }
}

@Test(arguments: [
  MatteCrop(x: 1, y: 0, width: 520, height: 520),
  MatteCrop(x: 0, y: 1, width: 520, height: 520),
  MatteCrop(x: 0, y: 0, width: 521, height: 520),
  MatteCrop(x: 0, y: 0, width: 520, height: 521),
  MatteCrop(x: 0, y: 0, width: 0, height: 520),
  MatteCrop(x: 0, y: 0, width: 520, height: 0),
  MatteCrop(x: -2, y: 0, width: 520, height: 520),
  MatteCrop(x: 0, y: -2, width: 520, height: 520),
  MatteCrop(x: 0, y: 0, width: 16_386, height: 2),
  MatteCrop(x: 0, y: 0, width: 8192, height: 8192),
])
func rejectsCropsThatAreNotEvenPositiveAndBounded(_ crop: MatteCrop) {
  #expect(throws: ForegroundMatteError.self) {
    try MatteInvocation(request: makeRequest(crop: crop))
  }
}

@Test func acceptsTheLargestSupportedCropAndRate() throws {
  let crop = MatteCrop(x: 0, y: 0, width: 4096, height: 4096)
  let invocation = try MatteInvocation(
    request: makeRequest(crop: crop, rate: 1000, prefix: "a.b-c_9", seconds: 86_400))
  #expect(invocation.crop == crop)
  #expect(invocation.rate == 1000)
  #expect(invocation.prefix == "a.b-c_9")
  #expect(invocation.seconds == 86_400)
}

@Test(arguments: [0, -1, 1001])
func rejectsUnsupportedRates(_ rate: Int) {
  #expect(throws: ForegroundMatteError.self) {
    try MatteInvocation(request: makeRequest(rate: rate))
  }
}

@Test(arguments: ["", ".hidden", "a/b", "mask v1", "マスク", String(repeating: "a", count: 81)])
func rejectsUnsafePrefixes(_ prefix: String) {
  #expect(throws: ForegroundMatteError.self) {
    try MatteInvocation(request: makeRequest(prefix: prefix))
  }
}

@Test(arguments: [0.0, -1.0, 86_401.0, Double.nan, Double.infinity])
func rejectsInvalidSourceWindowLimits(_ seconds: Double) {
  #expect(throws: ForegroundMatteError.self) {
    try MatteInvocation(request: makeRequest(seconds: seconds))
  }
}

@Test func rejectsRelativeOrOversizedPaths() {
  #expect(throws: ForegroundMatteError.self) {
    try MatteInvocation(request: makeRequest(path: "video.mp4"))
  }
  #expect(throws: ForegroundMatteError.self) {
    try MatteInvocation(request: makeRequest(directory: "out"))
  }
  #expect(throws: ForegroundMatteError.self) {
    try MatteInvocation(
      request: makeRequest(path: "/abs/" + String(repeating: "a", count: 4096) + ".mp4"))
  }
  #expect(throws: ForegroundMatteError.self) {
    try MatteInvocation(request: makeRequest(path: "/abs/vi\0deo.mp4"))
  }
}

@Test func aRunCanBeAskedForOneStretchOfTheSequence() throws {
  // Several runs of one recording share its directory: each is told which stretch it writes and
  // which file keeps its union, so neither overwrites the other.
  let invocation = try makeInvocation(start: 40, count: 25, bounds: "masks-bounds-2.json")
  #expect(invocation.count == 25)
  #expect(invocation.bounds == "masks-bounds-2.json")
  let plain = try makeInvocation()
  #expect(plain.count == nil)
  #expect(plain.bounds == "masks-bounds.json")
}

@Test func aCountThatIsNotAMaskCountIsRefused() throws {
  #expect(throws: ForegroundMatteError.self) { try makeInvocation(count: 0) }
  #expect(throws: ForegroundMatteError.self) { try makeInvocation(count: -3) }
}

@Test func aBoundsRecordIsAPlainFileName() throws {
  #expect(throws: ForegroundMatteError.self) { try makeInvocation(bounds: "../escape.json") }
  #expect(throws: ForegroundMatteError.self) { try makeInvocation(bounds: ".hidden.json") }
}
