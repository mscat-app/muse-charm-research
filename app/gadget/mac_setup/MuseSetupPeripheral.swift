// MuseSetupPeripheral.swift - prototype, NOT tested against the Muse app.
//
// macOS stand-in for linux/src/musegadget/ble_server.py (BlueZ): advertises the
// Muse Link *setup* service and pipes the two characteristics to a parent
// process over stdin/stdout, so the SDK's own Python pairing logic
// (ble_setup.SetupController + pairing.PairingSession) runs unchanged.
// A Mac gadget, like the Linux one, needs Bluetooth only for this one-time
// setup; afterwards it talks to the Muse VM over the internet (Noise/WSS).
//
// Protocol on stdout (one line each):  STATE <n> | ADV ok | ADV err <msg>
//   SUB <mtu> | UNSUB | W <hex>   (a reassembly chunk the phone wrote to RX)
// Protocol on stdin:                   N <hex>  (notify on TX) | Q (quit)
//
// Build:  swiftc -O MuseSetupPeripheral.swift -o muse-setup-peripheral -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker Info.plist
//         (the embedded Info.plist carries NSBluetoothAlwaysUsageDescription; without it macOS kills the helper, exit 134)
// Run:    ./muse-setup-peripheral MuseGadgetA1B2C3   (from Terminal, which needs
//         the Bluetooth permission in System Settings > Privacy & Security)
//
// Known macOS limits (CBPeripheralManager):
//  * Only LocalName and ServiceUUIDs are honoured in advertising data: no
//    manufacturer data, so the Linux client's FF FF 00 "paired flag" can't be
//    sent. If the Muse app filters on it, this helper is not enough.
//  * The GAP Device Name (0x2A00) the phone reads after connecting is the
//    Mac's Bluetooth/computer name, not LocalName. BlueZ code sets the adapter
//    Alias for this reason (ble_server.py:246). Temporarily rename the Mac
//    (System Settings > General > Sharing > Local hostname / Name) to the
//    same MuseGadgetXXXXXX while pairing.
//  * No API to drop a central or to observe its disconnection; UNSUB is the
//    closest signal. SetupController's disconnect(delay) becomes a no-op.

import CoreBluetooth
import Foundation

let setupService = CBUUID(string: "7FDD3D1C-38EA-46CF-8B46-314ECF5F240C")
let rxUUID = CBUUID(string: "4D593029-28A2-4A6E-A1F0-3C2D5E8F9B01")
let txUUID = CBUUID(string: "D75DC4CA-7B2B-4E9C-8F0A-1D2E3F4A5B6C")

func hex(_ d: Data) -> String { d.map { String(format: "%02x", $0) }.joined() }

func unhex(_ s: Substring) -> Data? {
    guard s.count % 2 == 0 else { return nil }
    var out = Data(capacity: s.count / 2)
    var i = s.startIndex
    while i < s.endIndex {
        let j = s.index(i, offsetBy: 2)
        guard let b = UInt8(s[i..<j], radix: 16) else { return nil }
        out.append(b)
        i = j
    }
    return out
}

final class SetupPeripheral: NSObject, CBPeripheralManagerDelegate {
    private let name: String
    private let queue = DispatchQueue(label: "muse.setup.ble")
    private var manager: CBPeripheralManager!
    private var tx: CBMutableCharacteristic?
    private var lastValue = Data()
    private var pending: [Data] = []
    private let outLock = NSLock()

    init(name: String) {
        self.name = name
        super.init()
        manager = CBPeripheralManager(delegate: self, queue: queue)
    }

    func emit(_ line: String) {
        outLock.lock(); defer { outLock.unlock() }
        FileHandle.standardOutput.write((line + "\n").data(using: .utf8)!)
    }

    // Called from the stdin thread.
    func notify(_ value: Data) {
        queue.async { self.pending.append(value); self.flush() }
    }

    func stop() {
        queue.sync { self.manager.stopAdvertising(); self.manager.removeAllServices() }
    }

    private func flush() {
        guard let tx = tx else { pending.removeAll(); return }
        while let next = pending.first {
            lastValue = next
            // false = transmit queue full; peripheralManagerIsReady resumes.
            if !manager.updateValue(next, for: tx, onSubscribedCentrals: nil) { return }
            pending.removeFirst()
        }
    }

    // MARK: CBPeripheralManagerDelegate

    func peripheralManagerDidUpdateState(_ p: CBPeripheralManager) {
        emit("STATE \(p.state.rawValue)")
        guard p.state == .poweredOn else { return }
        let rx = CBMutableCharacteristic(type: rxUUID, properties: [.write, .writeWithoutResponse],
                                         value: nil, permissions: [.writeable])
        let txc = CBMutableCharacteristic(type: txUUID, properties: [.read, .notify],
                                          value: nil, permissions: [.readable])
        tx = txc
        let service = CBMutableService(type: setupService, primary: true)
        service.characteristics = [rx, txc]
        p.removeAllServices()
        p.add(service)
    }

    func peripheralManager(_ p: CBPeripheralManager, didAdd service: CBService, error: Error?) {
        if let error = error { emit("ADV err add: \(error.localizedDescription)"); return }
        // The apps read manufacturer data FF FF <flag> (company 0xFFFF, flag 00 = not set up, as
        // linux/ble_server.py sends). iOS drops this key; macOS may pass it on (to be seen on a scanner).
        p.startAdvertising([
            CBAdvertisementDataLocalNameKey: name,
            CBAdvertisementDataServiceUUIDsKey: [setupService],
            CBAdvertisementDataManufacturerDataKey: Data([0xFF, 0xFF, 0x00]),
        ])
    }

    func peripheralManagerDidStartAdvertising(_ p: CBPeripheralManager, error: Error?) {
        emit(error == nil ? "ADV ok" : "ADV err \(error!.localizedDescription)")
    }

    func peripheralManager(_ p: CBPeripheralManager, central: CBCentral,
                           didSubscribeTo characteristic: CBCharacteristic) {
        emit("SUB \(central.maximumUpdateValueLength + 3)")
    }

    func peripheralManager(_ p: CBPeripheralManager, central: CBCentral,
                           didUnsubscribeFrom characteristic: CBCharacteristic) {
        pending.removeAll()
        emit("UNSUB")
    }

    func peripheralManager(_ p: CBPeripheralManager, didReceiveWrite requests: [CBATTRequest]) {
        for r in requests where r.characteristic.uuid == rxUUID {
            if let v = r.value, !v.isEmpty { emit("W \(hex(v))") }
        }
        // One response per callback (ignored for write-without-response).
        if let first = requests.first { p.respond(to: first, withResult: .success) }
    }

    func peripheralManager(_ p: CBPeripheralManager, didReceiveRead request: CBATTRequest) {
        guard request.offset <= lastValue.count else {
            p.respond(to: request, withResult: .invalidOffset); return
        }
        request.value = lastValue.subdata(in: request.offset..<lastValue.count)
        p.respond(to: request, withResult: .success)
    }

    func peripheralManagerIsReady(toUpdateSubscribers p: CBPeripheralManager) { flush() }
}

let args = CommandLine.arguments
guard args.count == 2, args[1].hasPrefix("MuseGadget"), args[1].count <= 26 else {
    FileHandle.standardError.write("usage: muse-setup-peripheral MuseGadgetXXXXXX\n".data(using: .utf8)!)
    exit(64)
}
let peripheral = SetupPeripheral(name: args[1])

Thread.detachNewThread {
    while let line = readLine(strippingNewline: true) {
        if line == "Q" { break }
        if line.hasPrefix("N "), let data = unhex(line.dropFirst(2)) { peripheral.notify(data) }
    }
    peripheral.stop()   // EOF or Q: the parent is done or gone
    exit(0)
}
dispatchMain()
