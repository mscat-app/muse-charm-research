# 18. The watch finds the end of speech by itself

[日本語](../18_end_of_speech.md) | **English**

Since 9.1.28 the watch finds the end of speech by itself, and the recording stops there.
Before, every question was recorded for the full 10 s, even a short one (10 s even after 1 s of words).
Code: `vadNew()` and `vadFeed()` in `app/logic/life.js`.

## 1. How it works
To send the question while recording, the watch reads the recording file a little at a time ([15](15_voice_streaming.md)). Each read is checked at once.

- The sound is cut into 20 ms blocks (160 samples at 8 kHz), and the mean level of each block (dBFS) is computed.
- A block counts as speech when both of these hold:
  - it is at least 9 dB over the quietest blocks so far;
  - it is above -50 dBFS.
- The quietest level starts at -54 dBFS, as the talk may begin at once. It creeps up 2.5 dB per second to follow a louder room.
- Three speech blocks in a row (60 ms) mean the talk has begun. The first 200 ms are not counted.
- After that, 1.2 s without speech ends the question.
- The file is read every 0.7 s, and every 0.3 s once words are heard (9.1.30). So the recording stops 1.2-1.9 s after the last word.
- Only 0.4 s of the quiet after the words is sent; the rest is not.

## 2. When no words come in
- If fewer than 3 loud blocks come in the first 4 s, the question is not sent to Muse. The watch shows a short message (in Japanese) that it did not catch the words and asks to be called again.
- Before this, 15 of 31 recordings ran the full 10 s with words only 2-4% of the time. For example the crown was touched and nobody spoke, and that quiet was sent to Muse.
- At first the limit was 3 s. On the real watch, three questions that were spoken were cut as "no words". So it is 4 s now, and loud blocks count even when they are not three in a row.

## 3. Levels in a quiet room (real watch logs)
| | Level |
|---|---|
| The room (quiet) | -64 to -69 dBFS (single blocks up to -49) |
| Spoken words (quiet room) | -37 to -47 dBFS (loudest block per 0.5 s) |
| Spoken words (a usual room) | about -27 dBFS (room about -45 dBFS) |

So the lowest level for speech went from -45 to -50 dBFS. With -45, in a quiet room the first question ran the full 10 s and was taken as "no words".

## 4. Results on the real watch (2026-12-18, 9.1.41-9.1.46)
- The end of speech stopped the recording 13 times, each 0.1-0.8 s after it was found.
- 7 questions were not sent as "no words". Three of them are the spoken questions cut before the limit went to 4 s.
- The logs keep only levels. No sound and no words are kept.

## 5. Not yet confirmed
- The function button as a "hold to talk" button (9.1.28): listening goes on while it is held; letting go after a hold of 0.6 s or more ends the question. It is built, but it has not shown up in the watch logs yet.
