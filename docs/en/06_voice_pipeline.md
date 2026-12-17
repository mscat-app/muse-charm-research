# 06. Talking to the watch and getting an answer (Mac relay version)

[日本語](../06_voice_pipeline.md) | **English**

The watch has no text-to-speech and no speech-to-text. So the heavy work is left to the Mac. It costs nothing
(everything runs on the Mac).

```
[watch] record with the microphone (16 kHz mp3)
   │  http POST /ask   (watch -> iPhone (WearPro) link -> Mac on the same Wi-Fi)
   ▼
[Mac] relay_server.py
   1. mp3 -> wav (lame)
   2. voice -> text (whisper.cpp, ggml-small, Japanese)
   3. think of a reply (brain.py: a simple stand-in brain for now -> later the real Muse)
   4. reply -> Muse's voice (macOS say + shifted to a higher voice -> mp3)
   ▼  {"heard", "text", "audio": "/audio/…mp3", "ms"}
[watch] reply text in a speech bubble, audio played straight from the http URL, mouth moves
```

## Watch side (logic/life.js)
- Turn or press the crown -> Muse is called and comes close -> "What is it? I'm listening."
- Records up to 6 s (a tap ends it early) -> sends it to the Mac -> "Hmm..." -> speaks the reply.
- A tap during the reply stops it.
- If the Mac cannot be reached, Muse apologizes: "I can't seem to reach the Mac..."

## Mac side
- `tools/relay_server.py` (port 8765)
- Needs: `brew install lame whisper-cpp`, `models/ggml-small.bin` (the whisper.cpp model from Hugging Face), Python and numpy.
- The voice is made by `tools/voicekit.py` (shared with `make_voice.py`, which makes the fixed lines).

## Limits
- It works only while the Mac is on and on the same Wi-Fi as the iPhone.
- To use it away from home, the relay has to move to "a small board that fits in a pocket (ESP32 or similar)" or to a
  server on the internet.

## About the voice (a note for publishing)
Apple's terms limit the macOS "Kyoko" voice to personal, non-commercial use. When this is shared as a research tool,
no voice files are included; each person makes them on their own Mac.
