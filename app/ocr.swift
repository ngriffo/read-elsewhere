import Foundation
import Vision
import AppKit

// One image in, JSON out. Vision runs on this Mac; no document leaves the device.
if CommandLine.arguments.count < 2 {
    fputs("Usage: readelsewhere-ocr image.png [recognition-language]\n", stderr)
    exit(2)
}
let url = URL(fileURLWithPath: CommandLine.arguments[1])
let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.usesLanguageCorrection = true
request.usesCPUOnly = true
if CommandLine.arguments.count > 2 && CommandLine.arguments[2] != "auto" {
    request.recognitionLanguages = [CommandLine.arguments[2]]
}
let handler = VNImageRequestHandler(url: url, options: [:])
do {
    try handler.perform([request])
    let rows: [[String: Any]] = (request.results ?? []).compactMap { observation in
        guard let candidate = observation.topCandidates(1).first else { return nil }
        let box = observation.boundingBox
        return ["text": candidate.string,
                "confidence": candidate.confidence,
                "box": [box.minX, 1.0 - box.maxY, box.maxX, 1.0 - box.minY]]
    }
    let data = try JSONSerialization.data(withJSONObject: rows, options: [.sortedKeys])
    FileHandle.standardOutput.write(data)
} catch {
    fputs("\(error.localizedDescription)\n", stderr)
    exit(1)
}
