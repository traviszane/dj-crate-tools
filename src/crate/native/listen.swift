// Listens to songs on this Mac with what macOS already has: is anyone singing, and are the words English?
// Reads one file path per line, writes one JSON line per song. Nothing is sent anywhere or saved.
import AVFoundation
import Foundation
import SoundAnalysis
import Speech

final class Voice: NSObject, SNResultsObserving {
    var rows: [[Double]] = []  // start second, singing or rapping, speech
    func request(_ request: SNRequest, didProduce result: SNResult) {
        guard let c = result as? SNClassificationResult else { return }
        func sure(_ id: String) -> Double { Double(c.classification(forIdentifier: id)?.confidence ?? 0) }
        rows.append([c.timeRange.start.seconds, max(sure("singing"), sure("choir_singing"), sure("rapping")), sure("speech")])
    }
}

func voice(_ url: URL) throws -> [[Double]] {
    let seen = Voice()
    let analyzer = try SNAudioFileAnalyzer(url: url)
    let request = try SNClassifySoundRequest(classifierIdentifier: .version1)
    request.overlapFactor = 0
    request.windowDuration = CMTime(seconds: 3, preferredTimescale: 1000)
    try analyzer.add(request, withObserver: seen)
    analyzer.analyze()
    return seen.rows
}

/// Where the part with the most voice starts.
func loudest(_ rows: [[Double]], _ seconds: Double) -> Double {
    let n = Int(seconds / 3)
    guard rows.count > n else { return 0 }
    let v = rows.map { max($0[1], 0.8 * $0[2]) }
    var sum = v[0..<n].reduce(0, +), best = sum, at = 0
    for i in 1...(v.count - n) {
        sum += v[i + n - 1] - v[i - 1]
        if sum > best { best = sum; at = i }
    }
    return rows[at][0]
}

func clip(_ url: URL, from start: Double, seconds: Double, to out: URL) throws {
    let file = try AVAudioFile(forReading: url)
    let rate = file.processingFormat.sampleRate
    file.framePosition = min(AVAudioFramePosition(start * rate), max(0, file.length - 1))
    let count = AVAudioFrameCount(min(seconds * rate, Double(file.length - file.framePosition)))
    guard let buffer = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: count) else { return }
    try file.read(into: buffer, frameCount: count)
    var settings = file.processingFormat.settings
    settings.removeValue(forKey: AVLinearPCMIsNonInterleaved)
    try AVAudioFile(forWriting: out, settings: settings).write(from: buffer)
}

func words(_ url: URL, _ locale: Locale) async throws -> [[Any]] {
    let transcriber = SpeechTranscriber(locale: locale, transcriptionOptions: [], reportingOptions: [], attributeOptions: [.transcriptionConfidence])
    let analyzer = SpeechAnalyzer(modules: [transcriber], options: .init(priority: .utility, modelRetention: .processLifetime))
    let heard = Task { () -> [[Any]] in
        var out: [[Any]] = []
        for try await r in transcriber.results {
            for run in r.text.runs { out.append([String(r.text[run.range].characters), run.transcriptionConfidence ?? 0]) }
        }
        return out
    }
    if let last = try await analyzer.analyzeSequence(from: AVAudioFile(forReading: url)) {
        try await analyzer.finalizeAndFinish(through: last)
    } else {
        await analyzer.cancelAndFinishNow()
    }
    return try await heard.value
}

@main struct Listen {
    static func main() async {
        let locale = Locale(identifier: "en_US")
        let temp = FileManager.default.temporaryDirectory.appendingPathComponent("ocdj-\(getpid()).caf")
        let english = await SpeechTranscriber.installedLocales.contains { $0.identifier.hasPrefix("en") }
        while let path = readLine() {
            var out: [String: Any] = ["path": path]
            do {
                let url = URL(fileURLWithPath: path)
                let rows = try voice(url)
                out["voice"] = rows.map { $0.map { ($0 * 1000).rounded() / 1000 } }
                if english, rows.contains(where: { $0[1] > 0.3 || $0[2] > 0.4 }) {
                    let start = loudest(rows, 45)
                    out["at"] = start
                    try clip(url, from: start, seconds: 45, to: temp)
                    out["words"] = try await words(temp, locale)
                }
            } catch { out["error"] = "\(error)" }
            try? FileManager.default.removeItem(at: temp)
            if let line = try? JSONSerialization.data(withJSONObject: out) { print(String(data: line, encoding: .utf8)!) }
            fflush(stdout)
        }
    }
}
