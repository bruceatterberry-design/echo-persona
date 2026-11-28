// pdftext: print the text of a PDF using macOS's own PDF reader (PDFKit), which reads fonts a plain parser cannot.
// Usage: pdftext <file.pdf>      (on this Mac only; used by scripts/church_sync.py for the church's Sunday bulletin)
import Foundation
import PDFKit
guard CommandLine.arguments.count > 1, let doc = PDFDocument(url: URL(fileURLWithPath: CommandLine.arguments[1])) else { exit(1) }
print(doc.string ?? "")
