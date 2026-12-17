// mac_snap: take one picture with the Mac's camera and save it as JPEG (to see the watch screen).
// usage: mac_snap OUT.jpg   (run it from Terminal.app: macOS asks Terminal for the camera once)
import AVFoundation
import CoreImage
import AppKit

let out = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "snap.jpg"
final class Grab: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
  let done = DispatchSemaphore(value: 0)
  var frames = 0, saved = false
  func captureOutput(_ o: AVCaptureOutput, didOutput sb: CMSampleBuffer, from c: AVCaptureConnection) {
    frames += 1
    if saved || frames < 30 { return }          // ~1 s for the exposure to settle
    guard let px = CMSampleBufferGetImageBuffer(sb) else { return }
    let ci = CIImage(cvPixelBuffer: px)
    let ctx = CIContext()
    if let cs = CGColorSpace(name: CGColorSpace.sRGB),
       let data = ctx.jpegRepresentation(of: ci, colorSpace: cs, options: [:]) {
      try? data.write(to: URL(fileURLWithPath: out)); print("mac_snap: saved \(out)")
    } else { print("mac_snap: could not make the JPEG") }
    saved = true; done.signal()
  }
}
func run() {
  guard let cam = AVCaptureDevice.default(for: .video), let input = try? AVCaptureDeviceInput(device: cam) else { print("mac_snap: no camera"); exit(3) }
  let s = AVCaptureSession(); s.sessionPreset = .high
  let vo = AVCaptureVideoDataOutput()
  let g = Grab()
  vo.setSampleBufferDelegate(g, queue: DispatchQueue(label: "snap"))
  s.addInput(input); s.addOutput(vo); s.startRunning()
  if g.done.wait(timeout: .now() + 15) == .timedOut { print("mac_snap: no frame in 15 s") }
  s.stopRunning()
}
switch AVCaptureDevice.authorizationStatus(for: .video) {
case .authorized: run()
case .notDetermined:
  let sem = DispatchSemaphore(value: 0); var ok = false
  AVCaptureDevice.requestAccess(for: .video) { g in ok = g; sem.signal() }
  _ = sem.wait(timeout: .now() + 60)
  if ok { run() } else { print("mac_snap: camera permission not given"); exit(7) }
default: print("mac_snap: camera permission denied"); exit(7)
}
