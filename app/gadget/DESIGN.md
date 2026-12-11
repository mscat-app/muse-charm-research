# Mac Muse Gadget relay for the watch (design, prototype only)

## Key finding
The SDK has two kinds of gadget:

1. **Internet gadget** (sdk/linux, ESP32 Wi-Fi builds). BLE carries only the
   one-time Link setup (service 7fdd3d1c-...). After that the device talks to
   the owner's Muse VM directly over `wss://<noise_host>/v1/noise` (Noise XX),
   and the iPhone is not involved (linux/docs/raspberry-pi-2-headless.md).
   It can `send_chat` (text), `send_voice` (WAV up to 2 MiB),
   `subscribe_chat` (reply text as it streams), `stream_tts(message_id)` (MP3)
   and `voice-call` (24 kHz PCM realtime).
2. **BLE gadget** (service 65E6635D-..., mgcommands.h). The iPhone Muse app is
   the gateway: push-to-talk audio (SBC/LC3/Opus) goes up, reply audio comes
   back as `stream_audio`, `assistant_state` reports listening/thinking/
   responding. Reply text reaches the gadget only as Live-call subtitles, or
   through its own sealed device session (Noise inside BLE, /chat and /voice).

A Mac has internet, so use kind 1. It is far simpler, and it doesn't depend on
the iPhone app running in the background.

## Pipeline
```
watch --HTTP POST mp3 (via phone Wi-Fi/LAN)--> muse_watch_bridge.py (Mac :8766)
   lame --decode -> WAV 16 kHz -> LinkSession.send_voice(output_modality="voice",
   device="mcu-wearable") -> Muse VM -> chat events -> MuseTurn -> text
   -> stream_tts(message_id) -> MP3 -> lame re-encode 16 kHz mono -> watch
```
Same JSON as tools/relay_server.py `/ask` ({ok, heard, text, audio, ms}), so
the watch app needs only a port change. `/ask_text` takes typed text.

## Steps
1. Get an SDK token (gadgets.muse.ai). Put it in `MUSEGADGET_SDK_TOKEN` or the
   state dir. Never put it in code or on argv.
2. Pair once. Either:
   a. `mac_setup/MuseSetupPeripheral.swift` + `mac_setup/mac_pair.py`
      (CoreBluetooth stand-in for BlueZ; untested; see the macOS limits in
      the Swift header), or
   b. a Raspberry Pi or other Linux box with BlueZ, then copy
      identity.json + pairing.json (the documented path, lower risk).
3. Run `muse_watch_bridge.py`. It registers **no commands**, unlike the stock
   service, which gives Muse `system.run` on the account.
4. Python on macOS: point `SSL_CERT_FILE` at a CA bundle if OpenSSL's default
   paths are empty (tls.py uses `ssl.get_default_verify_paths()`).

## Later: ESP32 in a pocket
With no Wi-Fi, the ESP32 has to be a BLE gadget and use the iPhone as its
network. The watch connects as a GATT client to a second service on the ESP32,
which then needs two concurrent links. That path inherits iOS background
suspension (the app is suspended about 30 s after the last traffic and woken by
BLE events), and it needs the token proof, the sealed session and Noise.
Alternatively, put the ESP32 on the iPhone hotspot as a Wi-Fi gadget (kind 1).
