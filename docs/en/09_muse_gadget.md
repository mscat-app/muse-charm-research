# 09. Connecting to the real Muse (Muse Gadgets SDK)

[日本語](../09_muse_gadget.md) | **English**

> Added 2026-12-19: the real watch talked to the real Muse through the iPhone route ([14_phone_route](14_phone_route.md)), using the same steps as an internet gadget (Noise encryption over a WebSocket), on 2026-12-15.
> Work on the Mac route in this document stopped there.

Meta's Muse has an official SDK for connecting outside devices as "gadgets" (`facebookincubator/muse-gadget-sdk`, Apache-2.0).

## Two kinds of gadget
| Kind | How it connects | What it can do |
|---|---|---|
| **Internet type** (the SDK's `linux/`) | Pairs once over Bluetooth with the Muse app on the iPhone. After that it connects **directly to Muse over the internet** (no iPhone needed) | Text questions (`send_chat`), **voice questions (WAV, up to 2 MiB, `send_voice`)**, reply text (`subscribe_chat`), **the reply as an MP3 in Muse's own voice (`stream_tts`)**, live calls (`voice-call`) |
| Bluetooth type (`mgcommands.h`) | The Muse app on the iPhone relays every time | Push-to-talk voice, reply voice, state (thinking, speaking), screen, vibration, etc. Affected by iOS stopping apps in the background |

-> For the Mac (which is online), the **internet type** is the simple and reliable choice.

## How this project uses it
```
[watch] recorded mp3 ──http──▶ [Mac] relay_server.py (:8765)
                                │ when MUSE_BRAIN=gadget
                                ▼
                         gadget/muse_watch_bridge.py (:8766)
                                │ send_voice (Muse does the listening itself)
                                ▼
                            [Muse (cloud)]
                                │ reply text + stream_tts (MP3 in Muse's own voice)
                                ▼
[watch] speech bubble + speaks in Muse's voice ◀── relay_server.py
```
- If Muse cannot be reached, the stand-in brain on the Mac (whisper + brain.py + the Mac's voice) answers.
- The bridge gives Muse **no commands at all** (the SDK's standard service gives Muse `system.run` = the Mac's shell;
  we removed it).

## Pairing (once, done by the owner in person)
1. Create an SDK token (`mgst_...`) at gadgets.muse.ai. **Never publish the token or write it in code** (keep it in an
   environment variable or the state folder).
2. In the Muse app on the iPhone: Settings -> Devices -> Developer mode -> turn on "Allow community devices".
3. On the Mac, run `gadget/mac_setup/mac_pair.py` (uses CoreBluetooth to offer the SDK's setup service; not verified)
   and add it from the Muse app.
   - macOS limits: the advertisement cannot carry manufacturer data, the name seen after connecting becomes the Mac's
     computer name, and so on. If it does not work, pair on Linux such as a Raspberry Pi with the SDK's standard steps
     and copy `identity.json` and `pairing.json` to the Mac (the method in the SDK's documentation).
4. With the same `MUSEGADGET_STATE_DIR`, start `muse_watch_bridge.py` -> start `relay_server.py` with `MUSE_BRAIN=gadget`.

## Using it away from home
- **Tailscale**: with Tailscale on in the iPhone, the watch's traffic (through the iPhone) should reach the Mac at home.
  The watch app tries "the home Wi-Fi address -> the Tailscale address" in that order (to be checked on the real watch).
- **An ESP32 in the pocket**: connect an ESP32 to the iPhone's tethering and make it "an internet-type gadget + a relay
  for the watch"; then it can be carried around without a Mac (future research).

## Terms (main points of gadgets.muse.ai/sdk-terms)
- Use it with your own account, for personal, non-commercial purposes.
- The token is for you alone. It must not be published or built into devices for sale.
- Do not get around safety features or usage limits.
- The SDK code itself is Apache-2.0. Publishing research tools that contain no token looks fine under the license
  (the terms say nothing about it directly).
