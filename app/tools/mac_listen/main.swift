// mac_listen: record the Mac's microphone for N seconds to a WAV file, then print the loudness of
// each second (dBFS). Used by the watch test bench to hear whether the watch spoke.
// usage: mac_listen SECONDS OUT.wav
import AVFoundation
import Foundation

let args = CommandLine.arguments
guard args.count >= 3, let secs = Double(args[1]) else { print("usage: mac_listen SECONDS OUT.wav"); exit(2) }
let url = URL(fileURLWithPath: args[2])

func run() {
  let settings: [String: Any] = [AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: 16000, AVNumberOfChannelsKey: 1,
                                 AVLinearPCMBitDepthKey: 16, AVLinearPCMIsFloatKey: false, AVLinearPCMIsBigEndianKey: false]
  guard let rec = try? AVAudioRecorder(url: url, settings: settings) else { print("mac_listen: cannot open the recorder"); exit(3) }
  guard rec.record(forDuration: secs) else { print("mac_listen: recording did not start (microphone permission?)"); exit(4) }
  Thread.sleep(forTimeInterval: secs + 0.5)
  rec.stop()
  guard let f = try? AVAudioFile(forReading: url),
        let buf = AVAudioPCMBuffer(pcmFormat: f.processingFormat, frameCapacity: AVAudioFrameCount(f.length)) else { print("mac_listen: cannot read back"); exit(5) }
  try? f.read(into: buf)
  let rate = Int(f.processingFormat.sampleRate)
  guard let ch = buf.floatChannelData?[0] else { exit(6) }
  var out: [String] = []
  var i = 0
  while i < Int(buf.frameLength) {
    let n = min(rate, Int(buf.frameLength) - i)
    var s: Float = 0
    for k in 0..<n { s += ch[i + k] * ch[i + k] }
    let r = sqrt(s / Float(max(1, n)))
    out.append(r > 0 ? String(format: "%.0f", 20 * log10(r)) : "-inf")
    i += rate
  }
  print("mac_listen: dBFS per second: " + out.joined(separator: " "))
}

switch AVCaptureDevice.authorizationStatus(for: .audio) {
case .authorized: run()
case .notDetermined:
  let sem = DispatchSemaphore(value: 0)
  var ok = false
  AVCaptureDevice.requestAccess(for: .audio) { g in ok = g; sem.signal() }
  sem.wait()
  if ok { run() } else { print("mac_listen: microphone permission denied"); exit(7) }
default: print("mac_listen: microphone permission denied (System Settings > Privacy > Microphone)"); exit(7)
}
