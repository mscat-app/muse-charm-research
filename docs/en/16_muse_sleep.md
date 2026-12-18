# 16. When Muse itself (its VM) falls asleep

[日本語](../16_muse_sleep.md) | **English**

Each user's Muse runs in a "VM" in the cloud. When it is not used for a while, the VM sleeps.
While it sleeps, nothing a gadget (this watch) does reaches the chat server.
Code: `app/inwatch/js/src/muse_direct.js` and `muse_api.js` (keepalive and /vm/wake), `app/phone/muse_phone_tail.js` (held questions).

## Symptoms
| What you see | Meaning |
|---|---|
| WebSocket `error 13: Permission denied` | the WebSocket upgrade did not return 101; not a permission problem |
| The same address over HTTPS returns **502** | the official SDK also says "502 is a sleeping VM" |
| `fetch_vms` returns 200 | the login (device token) is fine |

- Reconnecting does not wake it (18 tries in a row got 502; on another day it stayed 502 for 44 minutes).
- Saying one thing to Muse in the iPhone Muse app made it work right away (the same every time).
- How long until it sleeps varies: once it was asleep 6 minutes after the session closed, another time still awake after
  14 minutes. It does not look like a simple timer.
- The official ESP32 build also just shows "Can't reach Muse" and waits on a sleeping VM's 502.

## What the official SDK does (from its public source)
Official devices send a keepalive only while they are in use, and close the session themselves when there is nothing left to do.

| Kind | Keepalive | Closes |
|---|---|---|
| Bluetooth-only devices (ESP32 BLE, Zephyr) | an empty BodyChunk on the open control stream every 15 s | 20 s after the last task |
| Wi-Fi ESP32 | a WebSocket ping (6 bytes) after 60 s without sending or receiving | drops and reconnects after 150 s without receiving |
| Linux | a WebSocket ping every 20 s | drops if no pong within 20 s |

- A task is: 2 minutes after a user action, something left to send, or something being waited for (at most 15 minutes).
- The official notes say that a quietly open session keeps the Muse app's VM socket and its pings alive, which keeps the
  VM awake; the older "always connected" design reconnected 136 times in 8 hours and was dropped.

## /vm/wake
- Added to the official SDK on 2026-12-16 ([commit 7817857](https://github.com/facebookincubator/muse-gadget-sdk/commit/781785734a5991f3ce74875c4de51aef50c6d888)).
- `POST <api_root>/vm/wake`, `Authorization: Bearer <device access token>`, `X-API-Version: 1.0.0`, body `{"vm_id": "…"}`, 10 s timeout.
- Sent only when connecting to the chat server fails with 502, 503 or 504.
- **For now the server does not accept device tokens** (401/403); the commit message says so.
  - [issue #701](https://github.com/facebookincubator/muse-gadget-sdk/issues/701): copying the web app's wake request also got 403.
  - [issue #529](https://github.com/facebookincubator/muse-gadget-sdk/issues/529): the same 502 on Linux.
- Waiting rules (following the official Linux build):

| Answer | What to do |
|---|---|
| 2xx | reset the wait |
| 401, 403, 404 | wait 600 s for that VM |
| 429 | 60 s, doubling up to 3600 s (`@system.fetch` cannot read Retry-After) |
| anything else | no extra wait (only the global floor) |
| network failure | clear that VM's wait |

- At least 30 s between any two requests; every wait is made 0-25% longer at random. The waits are kept in storage, so a
  restarted script still honours them.
- **No answer is taken to mean the token is bad.** The token is not refreshed and the pairing is not removed (each refresh
  invalidates the old refresh token; losing it loses the pairing).
- It will work from the day Meta starts accepting it. Today it only leaves one 403 in the log every 10 minutes.

## What this project does (9.1.24-9.1.25; items 1, 2, 4 and 6 confirmed on the real watch, results in [20](20_speed_and_stability.md))
1. **Keepalive**: `websocketfactory` on the iPhone cannot send WebSocket pings, so we send what the official Bluetooth
   build sends: an empty BodyChunk every 15 s (38 bytes per message including encryption). After 60 s with nothing
   received, check with `GET /api/gadget/me`; after 150 s, close. Close 20 s after the last task.
2. **The user chooses how long to keep Muse awake**: while the watch's Muse app is open, and 2 or 10 minutes after the last
   use (or all the while it is shown). After the app is hidden it keeps going for the chosen time where it can.
3. **Keep WearPro from freezing**: iOS stops an idle background WearPro after about 30 s, so while the app is shown the
   watch sends a small nudge every 10 s. The iPhone side logs how long it was frozen, from how late its 5 s timer fires.
4. **Hold the question**: if Muse is asleep, the iPhone side keeps the voice and looks again after 4, 8, 15, 20 s…, for at
   most 180 s. When Muse wakes it answers the same question (no need to ask again). A newer question replaces an older one.
   The watch says: talk to Muse once in the iPhone Muse app.
5. **Do not restart the iPhone script when Muse is asleep** (the logs showed it does not help and wastes about 10 s).
   When WearPro does not answer, a different hint is shown: open WearPro once.
6. **Try /vm/wake** with the waiting rules above. On the real watch it was refused with 401 too (the server does not take
   a gadget's token for waking yet).

## Not done
- Keeping the VM awake around the clock (for example a Mac or cloud service that never disconnects): battery and server
  load, it goes against the official design, and it may conflict with the terms' "do not circumvent usage limits".
- Copying how the Muse app wakes the VM (it very likely uses the account's own credentials, which a gadget should not use).
