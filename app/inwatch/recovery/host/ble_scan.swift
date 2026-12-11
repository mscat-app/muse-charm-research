// ble_scan.swift: plan step G1. Listen to nearby BLE advertisements and record them as JSON.
// It never connects to any device and never writes anything to one. It only reads advertisements.
// (CoreBluetooth on macOS scans actively: the Bluetooth controller may send standard scan requests, as every
// phone does. Those are answered by the radio controller itself.)
//
//   swiftc -O ble_scan.swift -o /tmp/ble_scan && /tmp/ble_scan SECONDS OUT.json
//
// Why: the watch's firmware copies its 6-byte BT_MAC into the Manufacturer Specific Data (13 bytes, AD type 0xFF)
// of its advertisement (ble_advertise 0x1010d30a, branch 0x1010d40c; see recovery plan 0.7). macOS hides the
// real address of BLE devices, so the advertisement content is the only way to see it from a Mac.
// The output contains device identifiers: keep it out of the publishable folder.
import CoreBluetooth
import Foundation

final class Scanner: NSObject, CBCentralManagerDelegate {
    var central: CBCentralManager!
    var seen: [String: [String: Any]] = [:]
    let seconds: Double
    let out: String

    init(seconds: Double, out: String) {
        self.seconds = seconds
        self.out = out
        super.init()
        central = CBCentralManager(delegate: self, queue: nil)
    }

    func centralManagerDidUpdateState(_ c: CBCentralManager) {
        switch c.state {
        case .poweredOn:
            FileHandle.standardError.write("scanning for \(Int(seconds)) s (no connections are made)\n".data(using: .utf8)!)
            c.scanForPeripherals(withServices: nil, options: [CBCentralManagerScanOptionAllowDuplicatesKey: true])
            DispatchQueue.main.asyncAfter(deadline: .now() + seconds) { self.finish() }
        case .unauthorized:
            fail("Bluetooth permission denied for this process (System Settings > Privacy & Security > Bluetooth)")
        case .poweredOff:
            fail("Bluetooth is off")
        case .unsupported:
            fail("Bluetooth LE unsupported")
        default:
            break
        }
    }

    func centralManager(_ c: CBCentralManager, didDiscover p: CBPeripheral, advertisementData ad: [String: Any],
                        rssi: NSNumber) {
        let id = p.identifier.uuidString
        var e = seen[id] ?? ["id": id, "count": 0, "rssi_max": -999, "manufacturer_data": [String]()]
        e["count"] = (e["count"] as! Int) + 1
        if rssi.intValue != 127 { e["rssi_max"] = max(e["rssi_max"] as! Int, rssi.intValue) }
        if let n = p.name { e["name"] = n }
        if let n = ad[CBAdvertisementDataLocalNameKey] as? String { e["local_name"] = n }
        if let m = ad[CBAdvertisementDataManufacturerDataKey] as? Data {
            let hex = m.map { String(format: "%02x", $0) }.joined()
            var list = e["manufacturer_data"] as! [String]
            if !list.contains(hex) { list.append(hex) }
            e["manufacturer_data"] = list
        }
        if let s = ad[CBAdvertisementDataServiceUUIDsKey] as? [CBUUID] { e["services"] = s.map { $0.uuidString } }
        if let c = ad[CBAdvertisementDataIsConnectable] as? NSNumber { e["connectable"] = c.boolValue }
        seen[id] = e
    }

    func finish() {
        central.stopScan()
        let list = Array(seen.values).sorted { ($0["rssi_max"] as! Int) > ($1["rssi_max"] as! Int) }
        let data = try! JSONSerialization.data(withJSONObject: ["devices": list], options: [.prettyPrinted, .sortedKeys])
        FileManager.default.createFile(atPath: out, contents: data, attributes: [.posixPermissions: 0o600])
        FileHandle.standardError.write("\(list.count) devices written to \(out)\n".data(using: .utf8)!)
        exit(0)
    }

    func fail(_ msg: String) {
        FileHandle.standardError.write("ERROR: \(msg)\n".data(using: .utf8)!)
        exit(2)
    }
}

let args = CommandLine.arguments
guard args.count == 3, let secs = Double(args[1]), secs > 0, secs <= 600 else {
    FileHandle.standardError.write("usage: ble_scan SECONDS(1-600) OUT.json\n".data(using: .utf8)!)
    exit(1)
}
guard !FileManager.default.fileExists(atPath: args[2]) else {
    FileHandle.standardError.write("refusing to overwrite \(args[2])\n".data(using: .utf8)!)
    exit(1)
}
let scanner = Scanner(seconds: secs, out: args[2])
RunLoop.main.run()
