# 20. Reply speed, and the crashes that stopped (measured on the real watch)

[日本語](../20_speed_and_stability.md) | **English**

In 9.1.25-9.1.46 the route watch -> iPhone (a script inside WearPro) -> Muse ([14](14_phone_route.md)) was made solid enough for daily use.
This document sums up what the real watch's logs show. The logs come from the watch app through the iPhone to a Mac. They hold only levels, times and counts, no words.

## 1. Reply speed
Measured on 9 questions on the evening of 2026-12-18, from the moment the recording stopped until the voice started on the watch.

| | Result |
|---|---|
| Recording stopped -> voice starts | 10-19 s (about 14 s on average) |
| of which, until the text answer is in | 7-15 s |
| The first question while the iPhone script was still starting (from making the connection) | about 42 s |

- Most of the time is Muse thinking and making its answer. About 1 s more could be saved on the watch and iPhone side.
- The first piece of the reply voice is smaller now (16 KB, 9.1.45), so the voice starts a little sooner.
- **With the sound set to 0**, Muse is asked for the text only (9.1.26). No reply voice is made, so the answer comes sooner: on the real watch the text was there after 7.1 s.
  No voice pieces go over the link, and none take the watch's memory. A sound level never chosen does not count as 0.

## 2. The crash on the 2nd or 3rd recording: gone
The app used to crash on the 2nd or 3rd recording after it was opened ([17](17_watch_findings.md)).

- Since 9.1.41 it has not crashed with 4-5 recordings in a row in one launch.
  For example, in 9.1.42 there were 5 recordings in a row: 4 replies played, the 5th had no words and was not sent, and the app then went to rest as usual.
- The measures taken are below. Which one did it has not been isolated.
  - The player is released before recording starts, so the player and the recorder never hold the audio at the same time.
  - Through the iPhone, the recording is never read back whole.
  - At most 3 parts are in flight.

## 3. The reply voice in pieces: 20 of 20 played
- Once the app vanished while a reply voice was playing in 4-5 pieces.
- So a stress run was built (9.1.44): the iPhone script takes a quiet test MP3 from the Mac and sends it to the watch in pieces through the same path as a real reply.
- In 20 rounds in a row, all 20 played to the end, and the app never restarted. The vanishing has not happened since.

## 4. Keeping Muse awake, and questions while it sleeps
- Since 9.1.25, Muse is kept awake only around the use of the watch's Muse app. Opening the app starts the keepalive (every 15 s); after the app is hidden, it stops when the chosen time is up. The watch logs show both the start and the end.
- While Muse sleeps, the question is held ([16](16_muse_sleep.md)). On the real watch Muse woke after 13-59 s, and the held question was asked again and answered.
- `/vm/wake` was refused with 401 on the real watch too: the server does not take a gadget's token for waking yet.
- While a question is held, the character on the watch dozes.

## 5. Small fixes (9.1.46)
- A test message from the Mac to Muse is not sent if it is more than 3 minutes old (so a late, old order does not run).
- A question sent while recording that arrives late is now handled. This has not happened on the real watch yet, so it is not confirmed.
