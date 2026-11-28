// ocr: read the text in a picture with macOS's own on-device text recognition (Vision). Nothing leaves this Mac.
// Usage: ocr <image file>     prints one recognised line per row, top to bottom
import Foundation
import Vision
import ImageIO
guard CommandLine.arguments.count > 1,
      let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: CommandLine.arguments[1]) as CFURL, nil),
      let img = CGImageSourceCreateImageAtIndex(src, 0, nil) else { exit(1) }
let req = VNRecognizeTextRequest()
req.recognitionLevel = .accurate
req.usesLanguageCorrection = true
try? VNImageRequestHandler(cgImage: img).perform([req])
let lines = (req.results ?? []).compactMap { o -> (CGFloat, CGFloat, String)? in
    guard let t = o.topCandidates(1).first, t.confidence > 0.3 else { return nil }
    return (o.boundingBox.maxY, o.boundingBox.minX, t.string)
}
// top to bottom (Vision's y runs upward), then left to right
for l in lines.sorted(by: { abs($0.0 - $1.0) > 0.02 ? $0.0 > $1.0 : $0.1 < $1.1 }) { print(l.2) }
