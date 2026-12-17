# 01. The watch and its OS (what we found)

[日本語](../01_device.md) | **English**

Target: DT NO.1 "DT Ultra 4 Pro", firmware 1.77.1 (OTA file name `ota_C191_D2_V1_77_1.bin`).

| Item | Details |
|---|---|
| Chip | Actions ATS3085S (board name `A5S27GLY`, SoC family name "leopard") |
| Screen | 368×448 OLED (with always-on display, AOD) |
| OS | **Zephyr RTOS** (not Linux) |
| App environment | **Glyphix** (JavaScript apps that run on QuickJS. One `.ux` file plus `manifest.json`) |
| Phone link | WearPro app (iPhone) |

## Zephyr, not Linux
- The firmware contains strings such as `Zephyr version %d.%d.%d` and `WEST_TOPDIR/zephyr/...`. It runs on Zephyr (a small
  OS for embedded devices, Apache 2.0 license).
- On top of it sit the vendor's (Actions) SDK and Glyphix (the runtime for JavaScript apps).
- So the OS as a whole is not open source. **The vendor's firmware and apps themselves cannot be redistributed.** On the
  other hand, descriptions of the mechanisms, formats and steps we found, and programs we wrote ourselves, can be published.

## What is inside the OTA file (overview)
`ota.xml` lists the partitions. The main ones:

| Partition | File | Contents |
|---|---|---|
| fw0_temp | TEMP.bin | The core of Zephyr plus the app runtime (machine code) |
| fw0_sdfs_a | sdfs_a.bin | Built-in watch faces (`c####_res`, `ic####_res`), ringtones and similar |
| other_res | sdfs_c.bin | Fonts, built-in apps (store, wooden fish and others), various images |

SDFS format: starts with `sdfs.bin` plus a count, then a directory of 32-byte entries (name 12 bytes, offset u32 LE,
size u32 LE).

## System features Glyphix has (from names in the firmware)
In the public docs: app, battery, brightness, calendar, cipher, compass, device, exchange, fetch, file, geolocation, i18n,
launch, media, network, notification, package, path, prompt, request, router, schedule, storage, vibrator and others.

Not in the docs (or barely covered): **server** (a worker that runs in the background), **messageChannel** (messages
between the worker and the screen), rpc, invoke, internal, test, filetrans, audiokit.
-> Details in `10_resident.md`.

## Bluetooth
- `@system.ble`, which apps can use, **cannot act as the receiving side (GATT server)** (client only).
- The core machine code has an advertising feature, but it is for the WearPro connection and apps cannot use it.
