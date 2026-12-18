# 19. One voice for everything (a "watch robot voice" made by Muse itself)

[日本語](../19_one_voice.md) | **English**

The watch speaks in two ways: fixed phrases (15 of them, like "Hm. What is it?") and Muse's replies.
They used to be two different voices. In 9.1.31-9.1.39 both became **one voice that Muse made itself**.
Code: `museVoiceMsg()`, `newVoiceMsg()` and `stripId3()` in `app/phone/muse_phone_tail.js`.

> The voice files (the fixed phrases as MP3, the voice samples) are not in this repository, as they are Muse's voice.

## 1. What it uses: Muse's voice messages
- Muse can send "voice messages" in the chat. They come as a `delta.presentation` chat event with an MP3 file;
  `payload.data.audio.path` holds its place, in the form `sandbox://workspace/your_files/<name>.mp3`.
- Muse can process a voice, and can save the processing steps under a name.
- So Muse was asked for a few voice samples. One was chosen, and Muse processed it to sound like a robot.
  Muse saved those steps under the name 「時計のロボ声」 ("the watch robot voice").
- The 15 fixed phrases were made by Muse as voice messages in that voice too, and put into the watch app.

## 2. Getting the replies in the same voice (the script on the iPhone)
1. Each question from the watch goes with a one-line request: "besides the text answer, please also send the same as a voice message in 『時計のロボ声』" (in Japanese).
2. When the text answer is in, the script looks at the chat history (`GET /chat/history?limit=8`) every 1.2 s, for a new event with audio after the latest own message.
3. When there is one, the file is fetched in ranges with `GET /fs/raw`.
4. The ID3 tag at the start (about 1 KB) is left out; then the voice is cut in pauses ([15](15_voice_streaming.md)) and pushed to the watch, which plays it.
5. If nothing comes within 45 s, the answer is text only (45 s since 9.1.46, as the processing can take longer).
   **No other voice reads it instead**: there is to be one voice only.

## 3. Results on the real watch (2026-12-18)
| | Result |
|---|---|
| Time until the voice message is there (after the text) | All 19 times it was there at the first look, 0.34-0.83 s after the text |
| Fetching it | 16-193 KB in 0.3-2.6 s |
| Nothing within 45 s | 0 times |
| By ear | The fixed phrases and the replies were checked by ear to sound like the same voice |

## 4. Things to know
- The one-line request stays in Muse's chat history too.
- If Muse changes or forgets the steps, the voice may change. That is why the steps were saved under a name.
- Tried and not used now: having the Mac's text-to-speech read the replies (9.1.31). It works only at home, and it makes two voices again.
