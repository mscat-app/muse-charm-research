# 14. Route A: talking to Muse from a script on the iPhone (no Mac)

[日本語](../14_phone_route.md) | **English**

The watch app carries a small script that WearPro runs on the iPhone. The heavy work (Noise encryption, the WebSocket to
Muse, putting the voice together) happens on the iPhone; the watch only records, shows and plays.
**On 2026-12-15 the watch talked to the real Muse this way, with no Mac** (confirmed on the real watch).
Code: `app/phone/muse_phone_tail.js` and `app/logic/life.js`.

## Why
- Running the Muse SDK inside the watch ([12_inwatch_relay](../12_inwatch_relay.md), ja) worked for short questions.
- Longer questions (close to 5 s, 70-80 KB) crashed the app every time sending started. The likely cause is the watch's
  768 KB JS heap holding the voice and the request body at once ([17_watch_findings](17_watch_findings.md)).
- The watch store's translate app is built the same way: watch-side JS plus an `assets/server.jsc` that runs on the
  iPhone and does the heavy work.

## How it works
```
[watch] record (8 kHz) -> mu-law, sent in parts ──server.exec──▶ [inside WearPro on the iPhone] muse_phone_tail.js
                                                                   │ Noise (pure JS) + wss
                                                                   ▼
                                                              [Muse (cloud)]
                                                                   │ reply text + voice MP3
[watch] speech bubble ◀──messageChannel── text                   ◀┘
[watch] plays the voice piece by piece ◀──filetrans.push── MP3 pieces
```
- Watch -> iPhone: `@system.server` `start()` launches the iPhone side; `exec("server-msg", string)` sends. If the iPhone
  route does not answer, the watch's promise ends with 9004 "exec server route timeout" (the message did arrive).
- iPhone -> watch: `@system.messageChannel` `send({receiver: <own package name>, topic: "server-worker", message})` -> 200.
- Files (the reply voice): `@system.filetrans` `push` on the iPhone side.
- Packaging: the build tool does not include `assets/server.jsc`; `app/tools/pkg_add.py` adds it afterwards (byte-for-byte
  reproducible). Steps: `app/tools/build_phone_route.sh`.
- WearPro accepted and ran `server.jsc` even for our app installed from the USB disk (`server.start()` -> `{"code":200}`).

## What the iPhone-side JS offers (tested on the real devices)
| Item | Result |
|---|---|
| Language | Glyphix's QuickJS family, no BigInt |
| Globals | `require`, `console`, `setTimeout`… **no `WebSocket`, `fetch`, `crypto`, `TextEncoder`, `atob`** |
| Available via `require` | `@system.server`, `messageChannel`, `fetch`, `file`, `cipher`, `filetrans`, **`websocketfactory`**, `request`, `network`, `storage` |
| Not available | `@system.websocket`, `@system.crypto` |
| `cipher` | base64, aes, hash, hmac, rsa, sign, hkdf, pbkdf2, generatePairKey (and Sync versions) |
| Speed | 2 million loop steps in 93 ms (much faster than the watch) |
| Pure-JS crypto | 2 x X25519 59 ms, AES-GCM 80 KB 30 ms, SHA-256 80 KB 13 ms |
| `packageName` | missing; write your own package name in the script |

`websocketfactory`: `create({url, header})`, `ws.send({data})`, `onmessage({data, isBinary})`.
- Both ws and wss work. Binary data arrives intact; fragmented server frames arrive as one message.
- Without credentials, Muse's chat server gives error 13 "Permission denied" (the code for an upgrade that did not return 101).
- There is no way to send a WebSocket ping from JS (this matters for keepalive, see [16_muse_sleep](16_muse_sleep.md)).

## Pitfalls
- **A pairing has exactly one owner.** The pairing that was handed to the watch is passed once to the iPhone script; the
  watch keeps only a backup copy. Each time the token is refreshed, the iPhone side sends the new copy back to the watch.
- Randomness: there is no `crypto.getRandomValues` on the iPhone side. We take randomness from `cipher`'s RSA encryption
  (the random bytes OAEP uses) and mix it with the watch's hardware RNG.
- Native functions cannot be used with `.call` / `.apply`; call them as methods.
- Sending 16 KB at a time got cut by Muse; we stay at 11,000 bytes.
- The iPhone script keeps running when the watch app is reopened. An old version kept running once, so the script carries
  a version string and the watch restarts it once if it differs.

## Measured times (real devices)
| Build | End of speech -> text | Voice | Notes |
|---|---|---|---|
| First conversation (2026-12-15) | — | 46 s | voice handover 7.7 s, connect 6.1 s, Muse reply 9 s, TTS 11 s, 396 KB MP3 transfer 14 s |
| Text first | 18 s | 38 s | the connection is opened when the script starts (0 s at question time) |
| Send while recording | 14.5 s | 42 s | the voice was handed over 1.7 s after recording stopped ([15_voice_streaming](15_voice_streaming.md)) |
| At most 3 parts in flight (2026-12-17) | about 20 s | — | until text and voice start; one earlier run had taken 89 s |

- Pushing the reply MP3 from the iPhone to the watch runs at about 26 KB/s. The Bluetooth link (MAS) between watch and
  iPhone is the limit; running the SDK inside the watch would not make it faster.
- Muse's own speed varies a lot from day to day (6 s on one day, 40 s on another, for a voice of the same length).

## Limits found
- **WearPro does not need to be on screen.** With the iPhone locked overnight, the iPhone script was still there.
- But iOS stops (freezes) an idle WearPro in the background about 30 s after the last Bluetooth activity (strongly
  inferred from the Muse SDK documentation and our logs). If that happens while waiting for Muse (5-60 s), the reply is
  late or lost. During a conversation the watch therefore sends a small "nudge" message every 10 s.
- After the app is hidden there is no reliable way to keep WearPro awake (`@system.schedule` runs at most once a minute,
  which is longer than 30 s).
- What happens when WearPro is swiped away has not been tested yet.
- If Muse itself (its VM) is asleep, no route connects -> [16_muse_sleep](16_muse_sleep.md).
- No Mac is needed for the conversation. A Mac tool that collects the app's log (`app/tools/watch_log_server.py`, same
  Wi-Fi only) is optional.

## Notes
- Never publish the SDK token (`mgst_…`) or the pairing files, and never put them in code.
- No code or keys from the vendor's apps (translate app, WearPro) are included. We only tried the same APIs ourselves.
