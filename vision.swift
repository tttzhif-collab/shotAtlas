// Reads a JSON list of local frame filenames and returns one result per frame.
// Coordinates are normalized x, y, width, height with origin at the upper-left.
import Foundation
import Vision
import ImageIO

struct Region: Encodable {
    let text: String
    let confidence: Float
    let box: [Double]
    let tilt: Double
}

struct Page: Encodable {
    var words: [Region] = []
    var error: String?
}

func inspect(_ name: String) -> Page {
    let url = URL(fileURLWithPath: name)
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
        return Page(error: "无法读取图片")
    }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false
    request.recognitionLanguages = ["zh-Hans", "zh-Hant", "en-US"]
    request.minimumTextHeight = 0.009
    // Support headless processes on machines without access to Metal.
    if ProcessInfo.processInfo.environment["ATLAS_VISION_CPU"] == "1" {
        if #available(macOS 14.0, *) {
            if let devices = try? request.supportedComputeStageDevices {
                for (stage, choices) in devices {
                    let cpu = choices.first { if case .cpu = $0 { return true }; return false }
                    if let cpu = cpu { request.setComputeDevice(cpu, for: stage) }
                }
            }
        } else {
            request.usesCPUOnly = true
        }
    }
    do {
        try VNImageRequestHandler(cgImage: image).perform([request])
        let regions = (request.results ?? []).prefix(100).compactMap { item -> Region? in
            guard let top = item.topCandidates(1).first, top.confidence >= 0.2 else { return nil }
            let text = top.string.trimmingCharacters(in: .whitespacesAndNewlines)
            if text.isEmpty { return nil }
            let r = item.boundingBox
            let tilt = (item.topRight.y - item.topLeft.y) / max(0.001, r.height)
            return Region(text: String(text.prefix(160)), confidence: top.confidence,
                          box: [r.minX, 1-r.maxY, r.width, r.height], tilt: tilt)
        }
        return Page(words: regions)
    } catch {
        return Page(error: error.localizedDescription)
    }
}

do {
    let names = try JSONDecoder().decode([String].self, from: FileHandle.standardInput.readDataToEndOfFile())
    let pages = names.map { name in autoreleasepool { inspect(name) } }
    FileHandle.standardOutput.write(try JSONEncoder().encode(pages))
} catch {
    FileHandle.standardError.write(Data(error.localizedDescription.utf8))
    exit(1)
}
