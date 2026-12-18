// Text on pictures, with macOS's own text recognition (Vision): no package to install, nothing leaves the Mac.
// Used by eval/external_pairs.py on screenshots of posts: "Nadjen je…", "dva psa". Prints one JSON line per image:
// {"path": "...", "text": "..."}. With --langs: the languages this Mac can read, and nothing else.
//     swiftc -O eval/ocr.swift -o local/extdb/ocr && local/extdb/ocr photo1.jpg photo2.jpg
import Foundation
import Vision

let args = Array(CommandLine.arguments.dropFirst())
let wanted = ["sr-Latn", "hr-HR", "bs-Latn", "cs-CZ", "pl-PL", "en-US", "ru-RU", "uk-UA"]  // no Serbian yet: Czech reads č š ž

func request() -> VNRecognizeTextRequest {
    let r = VNRecognizeTextRequest()
    r.recognitionLevel = .accurate
    r.usesLanguageCorrection = false  // Serbian slang and names: correction would "fix" them into English
    let have = (try? r.supportedRecognitionLanguages()) ?? []
    r.recognitionLanguages = wanted.filter { have.contains($0) }
    return r
}

if args.first == "--langs" {
    print((try? request().supportedRecognitionLanguages())?.joined(separator: " ") ?? "")
    exit(0)
}
for path in args {
    let r = request()
    var text = ""
    if let handler = Optional(VNImageRequestHandler(url: URL(fileURLWithPath: path))) {
        try? handler.perform([r])
        text = (r.results ?? []).compactMap { $0.topCandidates(1).first?.string }.joined(separator: "\n")
    }
    let line = ["path": path, "text": text]
    if let data = try? JSONSerialization.data(withJSONObject: line), let s = String(data: data, encoding: .utf8) {
        print(s)
    }
}
