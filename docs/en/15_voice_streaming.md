# 15. Streaming the voice: send while recording, play the reply in pieces

[日本語](../15_voice_streaming.md) | **English**

How route A ([14_phone_route](14_phone_route.md)) shortens the waiting, with measurements.
Code: `app/logic/life.js` (watch) and `app/phone/muse_phone_tail.js` (iPhone).

## 1. Send while recording (the question)
- The watch records 8 kHz 16-bit PCM. While recording it reads the new part, turns it into **8-bit mu-law (G.711)**
  (half the size, 8 KB per second) and sends it to the iPhone in parts. The link between the watch and the iPhone carries only about
  10 KB/s, so halving the size lets it keep up with speech.
- The iPhone side turns mu-law back into 16-bit PCM, joins the parts and sends a WAV to Muse (Muse transcribes it itself).
- At most 3 parts in flight, at most 16 KB (about 1 s) per read. Larger reads freeze the watch's JS or run out of memory.
- Result (real watch): **the voice was handed over 1.7 s after recording stopped** (127 KB PCM -> 63 KB, 22 parts).
  Before, the whole recording was sent after it ended, and the handover alone took 8-15 s.
- The recording format follows the file extension (`.mp3` / `.opus` / `.pcm` / `.silk`). Only PCM can be read while it grows.

## 2. Playing the reply voice in pieces
- Muse's reply voice is MP3: measured as **MPEG-2 Layer III, 24 kHz, 128 kbps CBR, mono** (384-byte frames, 24 ms each).
- The iPhone side cuts the incoming MP3 at frame boundaries and pushes the pieces with `filetrans.push`. The watch starts
  playing as soon as the first piece arrives, then plays the rest in order.
- Piece sizes: 36,000 bytes first (about 2.3 s), then 1.4x each time, at most 200,000 bytes.
- Muse makes the voice at different speeds on different days, so **two speeds decide**:
  - a = how fast Muse makes the voice (times real time), l = how fast it can be sent to the watch (measured). e = min(a, l).
  - e >= 1: grow pieces by max(1, min(1.4, 0.85e)) and send at once.
  - e < 1: estimate the voice length D as characters x 170 ms, and start once D(1 - e) + 4 s are buffered (so it does not stall).
  - e < 0.3, or the text length is unknown: collect it all first.

## 3. Why the voice stops briefly (measured)
| Cause | Size | Evidence |
|---|---|---|
| The watch player switching files | **about 0.31 s per switch** (median of 673; 10% 0.09 s, 90% 0.33 s) | the watch's native log (ms): stop -> teardown -> next Start |
| Cuts inside words | 3 of 4 cuts in a simulation | cuts were made by byte count only |
| The next piece arriving late | sometimes about 0.4 s | logs collected over Wi-Fi |
| The MP3 cut itself | 25-45 ms per cut | measured on a Mac with MP3s in the same format (bit reservoir, decoder warm-up) |

- Switch breakdown (median): Stop -> destroy 0.06 s, destroy -> stream end 0.17 s, opening a local file -> Start 0.06 s.
- `onended` is accurate (a 4.15 s MP3 ran exactly 4.15 s from Start to OnEnded).

## 4. Fix: cut in a pause (confirmed on the real watch)
- Read `global_gain` (a loudness hint) from each MP3 frame's side information. No decoding is needed, only bit reads.
- Four or more quiet frames in a row (96 ms) count as a pause. Pick the best pause between 0.55x and 1.25x of the wanted
  piece size and cut there.
- If the pause is long, leave out up to 300 ms of its silence. The player's 0.31 s switch then replaces silence that was
  already there.
- If the first piece starts with a Xing / Info / VBRI frame that states the length of the whole voice, remove it (it holds
  no sound; the player should not misread the length).
- Mac prototype on a synthetic voice with 7 pauses:

| Cut | Loudness 60 ms before/after each of 4 cuts |
|---|---|
| Before (by byte count) | 3586/3496, 4379/2392, 13/14, 3381/3700 (3 inside words) |
| In a pause | 15/13, 14/17, 1586/13, 13/12 (silence or the quiet end of a word) |

- Whether the threshold (the 75th-percentile loudness minus 14) suits Muse's real voice will be checked in the watch logs.
  The watch logs how many ms after the previous piece ended it started the next.
- Result on the real watch (2026-12-18, Muse's real replies): 122 cuts, each in a pause of 96-480 ms; 120 ms and 144 ms
  were the most common. More in [20](20_speed_and_stability.md).

## 5. Not used
- **Playing one file while it grows**: the watch player reads the file size when it opens it, so data added later is
  probably never played.
- **Streaming over http**: the watch player can play http URLs, but no HTTP server can run inside WearPro. Not usable on route A.
- **Two players in turn**: about 12 ms per switch in the emulator. Whether the watch can hold two players is unknown, and
  holding a player and the recorder at once has crashed it. It stays an off-by-default test option.
- **Switching a little before the end**: with one player, stopping cuts the current sound; it would only clip the end.
- For reference: the official SDK's ESP32 build decodes the MP3 stream continuously with one decoder, so it has no cuts.
  The watch's JS has no API to stream PCM, so that cannot be copied directly.
