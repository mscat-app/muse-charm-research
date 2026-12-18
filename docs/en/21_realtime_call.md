# 21. Trying to talk with Muse as a call (the server answered 404)

[日本語](../21_realtime_call.md) | **English**

The Muse Gadgets SDK also has a "live voice call" (realtime voice call): you talk and the answer comes back as voice.
The route used now is "send a voice note -> the answer comes back as text and voice". A call might answer sooner, so it was tried.
Code: `app/inwatch/js/src/voice_call.js` (ported from the SDK's `linux/src/musegadget/voice_call.py` and the call parts of its esp32 client). The iPhone script `app/phone/muse_phone_tail.js` has a test switch (`call: true`).

## 1. The protocol (from reading the SDK)
- A call uses a second Noise connection, apart from the usual Link one. Its URL carries `app_id=hatch-web`, and it sends no `link.register`.
- The body of `POST /voice/realtime?call_id=<UUID>` is kept open. Both ways are one JSON object per line (NDJSON).
  - Up: first an admission record and a capability offer, then `input_audio_buffer.append` every 40 ms with 24 kHz mono 16-bit speech in base64, never more than 1 s ahead of real time.
  - Down: server events, one per line.
- To end, `POST /voice/end-call` is always sent on another stream.
- The watch's voice is 8 kHz, so it is stretched to 24 kHz (linear interpolation), then 1 s of silence tells the end of the turn.

## 2. Result against the real Muse (2026-12-18, 9.1.27)
| | Result |
|---|---|
| The second Noise connection for the call | opened in 3.7 s |
| `POST /voice/realtime` | **HTTP 404** after 0.49 s; no audio sent, no events |
| `POST /voice/end-call` | HTTP 200 |
| After that | as planned, the question went as a voice note and was answered |

- Reading of it: our Muse has no entry for calls from gadgets, or it is not open yet.
- While Muse slept, the call connection did not open either (error 13). A call would not solve the sleeping problem.

## 3. Even if calls work one day
- A real call, where you can cut in while Muse talks, looks hard on this route: the watch <-> iPhone link is thin (watch -> iPhone about 10 KB/s, iPhone -> watch about 23 KB/s).
- A "hold to talk" call might bring the voice 5-9 s after you stop speaking. That is a calculation, not a measurement.
- There is also a record of a crash when the microphone and the player were used at the same time.
