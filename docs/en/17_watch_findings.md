# 17. Findings on the watch (volume, the "always" screen setting, memory, crashes, auto-test bench)

[日本語](../17_watch_findings.md) | **English**

What we learned on the DT Ultra 4 Pro (firmware 1.77.1) while building the Muse app.
"Real watch" means checked on the watch; "analysis" means checked by disassembling the firmware or in the emulator.

## 1. Volume (real watch)
- `@system.media` `getVolume()` returns **0..1** (step 14 of 15 reads 0.933).
- `setVolume()` works when given **a plain number 0..1** (e.g. `setVolume(0.333)` for 5/15). Forms like `{value: n}` set it
  to 0 (silent). The form might differ between watches, so the app tries the forms once and remembers the one that works.
- The volume in Settings controls another sound (ringtone and similar), not the media volume.
- A player's `volume` reads 0 at first. Players follow the system step, so the step itself has to be changed.
- The Muse app sets the media volume to its own step (5/15 by default) only while it is shown, and puts the owner's step
  back when hidden. A small in-app panel changes the step (long press; while Muse talks, the crown gives +-1).
  Whether the panel gestures reach the app on the real watch is not checked yet (they work in the emulator).

## 2. Why "Always" cannot be chosen for the screen timeout (analysis; to be checked on the watch)
- Symptom: choosing "Always" (Timeout off) under the screen timeout setting gives 15 s. **It is not broken: the firmware
  replaces "Always" with 15 s while charging.**
- It does so in 5 places (tapping "Always", a setting change from the phone, plugging the cable in, a battery event, boot).
- The replacement is remembered in RAM; **unplugging the cable brings "Always" back by itself**. 10, 15 and 20 s stay as chosen while charging.
- In this project the watch is often left on USB to the Mac, which explains why we kept hitting this.
- How to check: unplug the cable -> Settings -> screen timeout -> Always -> reopen and see which one is marked.
- In-app alternative: `@system.brightness` `setKeepScreenOn(true)` does not look at charging (analysis). The Muse app's
  "screen always on" option uses it and switches to a line-art standby picture after 3 minutes without use (for burn-in and battery).
- A firmware fix candidate exists but has not been written to the watch. Where and what it changes is the opt-in
  `--feature alwayson` of `app/inwatch/fwpatch`; no changed firmware image is published (it is the vendor's firmware).

## 3. JS memory is 768 KB (watch logs + analysis)
- The watch's JS heap limit is **768,000 bytes** (`sizeLimit: 768000`). The build that ran the Muse SDK inside the watch
  reached up to 687,908 bytes.
- At the same time the picture memory ran short too (`alloc_texture fail`): Glyphix shares its memory pools with screen graphics.
- Keeping the whole reply MP3 in JS needs about 1.7-2.8 times the MP3's size in heap (measured with QuickJS 2021 on a Mac):

| MP3 size | Heap growth (max) |
|---|---|
| 112,896 B | 313,328 B |
| 300,000 B | 532,496 B |
| 490,368 B | 833,936 B |

- On the sending side, building the request body bit by bit keeps the growth at 35-47 KB.
- The watch cannot reach the internet by itself: the firmware has no TLS or TCP/IP stack (0 matching strings). Its only
  way out is RPC to WearPro on the iPhone (MAS, at most 12,000 bytes per packet). So the SDK inside the watch still
  needs WearPro, and the heavy work moved to the iPhone ([14_phone_route](14_phone_route.md)).

## 4. Crash on the 2nd or 3rd recording (not seen since 9.1.41)
- **Update (2026-12-18)**: since 9.1.41, 4-5 recordings in a row in one launch no longer crash the app (real watch). Which of
  the measures below did it has not been isolated. More in [20](20_speed_and_stability.md).
- The app crashes around stopping the 2nd or 3rd recording after the app is opened; never on the first.
- It does not depend on how the reply voice is played, nor on sending while recording (both were switched to check).
  A question asked by hand also crashed right after the 3rd recording stopped.
- Holding the player and the recorder at once has also crashed it.
- Suspect (a guess): after recording, the whole recording is read and a WAV copy is made, which overflows the 768 KB heap.
- Since 9.1.23: on the iPhone route the whole recording is no longer read (only if sending failed); the player is freed
  before recording; log lines around the stop are sent at once. Test settings can reuse the recorder (`keepRec`) or turn
  off sending while recording (`stream: false`). Not yet confirmed on the watch.

## 5. Other findings
- Every change of motion produced 17-32 "cleared an invalid timer" warnings (measured in the emulator), each with a stack
  trace, wasting CPU. Fixed to 0.
- Walking speed is now even; small idle motions (glancing, shifting weight, turning) and ease-in-out were added.
- Murmurs (yawn, hello, work, done, wake: 5 kinds) can be turned off in the panel; replies and tap reactions still speak.
- `@system.schedule` jobs run at most once a minute ([10_resident](10_resident.md)).

## 6. Auto-test bench (Mac)
So the same test can be repeated with nobody at the watch: `app/tools/watch_log_server.py`.
- `POST /log`: the watch app's log lines, via the iPhone, appended to a file on the Mac (no need to switch the watch to USB disk mode).
- `GET /autotest`: returns `autotest.json` next to the log file, e.g. `{"on": true, "every": 150, "count": 3}` (3 times, every 150 s).
- `GET /cue`: the Mac speaks the next test question with its text-to-speech, listens with the Mac's microphone for 100 s
  and logs the loudness of each second (so the log shows whether the watch spoke its answer).
- While shown, the watch checks `/autotest` every 20 s and starts a call by itself when it is on; the screen stays on during a test.
- Only for a Mac and watch (iPhone) on the same Wi-Fi. The log itself can contain device details, so it is never published.
