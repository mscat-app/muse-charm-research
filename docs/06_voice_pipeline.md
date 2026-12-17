# 06. 話しかけて答えてもらう仕組み（Mac 中継版）

**日本語** | [English](en/06_voice_pipeline.md)

時計には「文字を読み上げる機能」も「声を文字にする機能」も無い。そこで、重い処理は Mac に任せる。費用はかからない（すべて Mac の中で動く）。

```
[時計] マイクで録音（16 kHz mp3）
   │  http POST /ask   （時計 → iPhone(WearPro) の通信 → 同じ Wi-Fi の Mac）
   ▼
[Mac] relay_server.py
   1. mp3 → wav（lame）
   2. 声 → 文字（whisper.cpp、ggml-small、日本語）
   3. 返事を考える（brain.py：今は簡単な仮の頭脳 → いずれ本物の Muse）
   4. 返事 → Muse の声（macOS の say + 高めの声に加工 → mp3）
   ▼  {"heard", "text", "audio": "/audio/…mp3", "ms"}
[時計] 返事の文字を吹き出しに出し、音声を http の URL のまま再生、口をパクパク
```

## 時計側（logic/life.js）
- リューズを回す／押す → Muse が呼ばれて近くに来る →「なあに？ きいてるよ」
- 最大 6 秒録音（タップで早めに終わる）→ Mac に送る →「うーん…」→ 返事を話す
- 返事中にタップすると止まる。
- Mac につながらないときは「Mac につながらないみたい…」と謝る。

## Mac 側
- `tools/relay_server.py`（ポート 8765）
- 必要なもの：`brew install lame whisper-cpp`、`models/ggml-small.bin`（Hugging Face の whisper.cpp モデル）、Python と numpy
- 声の作り方は `tools/voicekit.py`（固定のセリフ作り `make_voice.py` と共通）

## 制限
- Mac の電源が入っていて、iPhone と同じ Wi-Fi にいるときだけ使える。
- 外出先で使うには、中継役を「ポケットに入る小さな基板（ESP32 など）」に移すか、ネット上のサーバーに置く必要がある。

## 声について（公開するときの注意）
macOS の「Kyoko」の声は、Apple の規約で個人的・非営利の用途に限られる。研究ツールとして配る場合は、声のファイルは同梱せず、各自の Mac で作る形にしている。
