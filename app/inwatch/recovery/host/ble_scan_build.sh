#!/bin/zsh
# Builds ble_scan.swift as a tiny .app (macOS only grants Bluetooth to a bundle with a usage description;
# a bare command-line binary started from another app is killed by TCC).
#   ./ble_scan_build.sh OUTDIR        -> OUTDIR/BleScan.app
#   open -W BleScan.app --args 45 /path/to/new_scan.json      (a Bluetooth permission dialog may appear once)
set -e
H=${0:A:h}; OUT=${1:?usage: ble_scan_build.sh OUTDIR}
A=$OUT/BleScan.app
rm -rf $A; mkdir -p $A/Contents/MacOS
cat > $A/Contents/Info.plist <<'PL'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>local.muse.blescan</string>
<key>CFBundleName</key><string>BleScan</string>
<key>CFBundleExecutable</key><string>ble_scan</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>LSUIElement</key><true/>
<key>NSBluetoothAlwaysUsageDescription</key><string>Reads BLE advertisements of your own watch (receive only, never connects).</string>
</dict></plist>
PL
swiftc -O $H/ble_scan.swift -o $A/Contents/MacOS/ble_scan
codesign -s - -f --deep $A
echo "built $A"
