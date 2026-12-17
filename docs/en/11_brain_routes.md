# 11. Routes to "only the brain is the real Muse", and what others have tried

[日本語](../11_brain_routes.md) | **English**

## What others have tried (research as of December 2026)
**As far as is public, nobody has rebuilt the whole OS and run it.** But on watches with the same chip (ATS3085S), such as
the DT NO.1 G1, there are attempts like these.

| What | Details | Where |
|---|---|---|
| Actions' official Zephyr watch SDK | Board settings, bootloader and OTA build tools for the ATS3085S. Bluetooth, screen, sound and others are closed parts (.a). Glyphix is 0.3.0 (this watch has 0.4.x) | https://github.com/lvgl/lv_port_actions_technology |
| Unpacking and repacking the firmware | Says there is no encryption, only CRC32. Includes a binary fix for GPS. Writing over Bluetooth "does not work yet". No report of a modified build booting | https://github.com/purrrock/ATS3085S_firmware_packer |
| PurrLaunch | Installs your own app by posing as the wooden fish app (the same method as this project) | https://github.com/purrrock/PurrLaunch |
| Notes on the real watch's limits | When the screen goes off, JS stops in about 1 s. Only a scheduled start can bring it back | https://github.com/purrrock/dtg1-glyphix-docs |
| Watch face tools | Unpacking `_res`, an editor | https://github.com/dipcore/unpack_clock_res |
| Glyphix official docs | Descriptions of `@system.*` | https://github.com/glyphix-os/web-docs |

This watch's OTA file (ota_C191_D2_V1_77_1.bin) matched, as is, the format (AOTA) made by the official SDK's tools. The
build folder name contains `ats3089-glyphix-dtno`; the vendor's version of the source is not public.
-> Rebuilding from the official SDK means: no part data for the screen, touch and power; Bluetooth is a closed part; and
there is no way to recover if it breaks. So it is **a job of several months, with a high risk of bricking**.

## What watch apps can do (1.77.1, checked against strings in the firmware)
- 32 modules are available (app, audiokit, battery, brightness, calendar, cipher, compass, device, exchange, fetch, file,
  geolocation, i18n, internal, invoke, launch, media, messageChannel, network, notification, package, path, prompt,
  request, router, rpc, schedule, server, storage, test, vibrate, vibrator).
- **There is no way to use Bluetooth from JS** (the emulator has it, the real watch does not). -> The watch itself cannot
  become "a Muse Bluetooth gadget".
- **There is no WebSocket, TCP or TLS either.** The only ways to the internet are `@system.fetch` (WearPro on the phone
  does the network work for it; 1-4 s, cut off at about 6 s) and playing audio from a URL (via WearPro, about 19 KB/s).
- Crypto goes only as far as AES (no GCM), SHA and HMAC.

## Routes to "only the brain is the real Muse" (ranked)
1. **A free cloud relay (e.g. Cloudflare Workers)**: watch -> fetch -> relay -> Muse's cloud (the "internet gadget" way of
   the Muse gadget SDK) -> MP3 in Muse's own voice -> played on the watch. No Mac needed, and it should work outdoors too.
   - Confirmed: using only the crypto available on the relay (WebCrypto), Muse's crypto handshake
     (Noise_XX_25519_AESGCM_SHA256) matched the SDK's test data.
   - Not confirmed: talking to the real server; a workaround for the watch's 6 s cut-off (split "send" and "receive");
     whether WearPro keeps relaying traffic while the iPhone is locked.
2. **A small always-on PC at home** (uses the SDK's official Linux version as is).
3. **A Mac relay** (the current way; needs a Mac).
4. **Use the watch as an iPhone headset**: the watch supports Bluetooth for calls (HFP). Whether voice chat in the iPhone's
   Muse app can be heard on the watch is not checked. It cannot be started while the iPhone is locked.
5. **Use a small program that runs inside WearPro (`server.jsc`)**: still a guess.

Not possible: making the watch a Muse Bluetooth gadget (needs firmware changes); relaying from a script on the iPhone while
it is locked (iOS stops it).

## Notes
- Muse's SDK token (`mgst_…`) is personal. Do not write it in code or the repository; the owner puts it in the relay
  service's "secret settings" themselves.
- Before using it, re-read whether the SDK's terms of use allow putting it in the cloud.
- Do not register any commands on the relay that Muse can run.
