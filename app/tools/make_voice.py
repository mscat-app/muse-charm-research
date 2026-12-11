"""Makes Muse's voice clips (MP3) with the Mac's own speech voices.

The watch has no text-to-speech, but it plays MP3 files, so every line Muse
says is recorded ahead of time. A Mac voice is spoken slowly, then played
back faster, which raises the pitch and gives a small, soft character voice.

Needs: macOS `say`, `lame` (brew install lame), numpy.

Run:  python make_voice.py <muse-app dir>             build src/assets/voice/*.mp3
      python make_voice.py <muse-app dir> --samples   voice candidates only
"""
import json
import os
import sys

from voicekit import RATE, VOICE, cute, mp3, speak

ROOT = sys.argv[1]
OUT = os.path.join(ROOT, "src", "assets", "voice")
# id -> what Muse says. The ids are used by logic/life.js.
LINES = {
    "call": "ん？ なあに？",
    "listen": "なあに？ きいてるよ。",
    "think": "うーーん、えっとね。",
    "ans1": "やあ！ ぼくは時計のなかで、くらしてるよ。よんでくれて、うれしいな。",
    "ans2": "きょうも、いっしょに、がんばろうね。",
    "ans3": "まだ声は聞こえないけど、もうすぐ、聞けるようになるよ。",
    "sorry": "ごめんね、いま、うまく考えられなかった。",
    "tap1": "えへへ。",
    "tap2": "わーい、わーい！",
    "tap3": "くすぐったいよ。",
    "yawn": "ふわあああ、あ。",
    "done": "できたっ！ やったね。",
    "wake": "ん〜、おはよう。",
    "hello": "やっほー！ きたよ。",
    "work": "よし、やるぞ。",
}

SAMPLES = [
    ("A", "Kyoko", 150, 1.22), ("B", "Kyoko", 140, 1.38),
    ("C", "Flo (日本語（日本）)", 150, 1.15), ("D", "Sandy (日本語（日本）)", 150, 1.18),
    ("E", "Shelley (日本語（日本）)", 150, 1.22),
]
SAMPLE_TEXT = "なあに？ きいてるよ。きょうも、いっしょに、がんばろうね。"


def main():
    if "--samples" in sys.argv:
        out = os.path.join(ROOT, "tools", "voice_samples"); os.makedirs(out, exist_ok=True)
        for tag, v, r, up in SAMPLES:
            mp3(cute(speak(SAMPLE_TEXT, v, r), up), os.path.join(out, f"声の候補_{tag}.mp3"))
        print("samples in", out)
        return
    os.makedirs(OUT, exist_ok=True)
    lengths = {}
    for k, text in LINES.items():
        y = cute(speak(text, VOICE["name"], VOICE["rate"]), VOICE["up"])
        mp3(y, os.path.join(OUT, k + ".mp3"))
        lengths[k] = round(len(y) / RATE * 1000)
    with open(os.path.join(ROOT, "src", "assets", "voice.json"), "w") as f:
        json.dump(lengths, f, ensure_ascii=False, indent=1)
    print("wrote", len(LINES), "clips;", sum(os.path.getsize(os.path.join(OUT, k + ".mp3")) for k in LINES) // 1024, "KB")


if __name__ == "__main__":
    main()
