# 03. Glyphix アプリを作るときの落とし穴（実機で確認）

**日本語** | [English](en/03_glyphix_notes.md)

開発ツール：glyphix-cli（`gx build -d generic-watch-368x448 -f`）。エミュレーターあり。

## 表示
- **`:transform` を付けた `<div>` は、実機では黒い不透明な四角になる**（エミュレーターでは透明）。動かしたいものは `<image>` 自体に transform を付ける。これで「顔が黒い帯になる」問題が直った。
- CSS のクラス名に **数字を入れない**（効かなくなる）。
- `:show` は使えるが、`:opacity` を動かすアニメーションは期待通りに動かない。
- 表示できない文字（例「・」）は豆腐（□）になる。フォントに無い記号は避ける。

## 画面とアプリの寿命
- 画面が消える → ページの `onHide`、点く → `onShow`。
- 裏に回ったアプリは約 30 秒で終了させられる。
- `app.keepForeground` は**ファームウェア 1.77.1 には存在しない**（エミュレーターにだけある）。画面が暗くなるとシステムの文字盤に切り替わる（実機で確認）。代わりの方法は [10_resident](10_resident.md)。
- 別の人が DT G1（同じチップ）で調べた結果では、画面が消えて約 1 秒で JS は止められ、生き返らせられるのは `@system.schedule` だけ（https://github.com/purrrock/dtg1-glyphix-docs ）。
- リューズ（回せるボタン）を押すと、直前のアプリ（Muse）に戻れる。

## 音
- `@system.media` の `createAudioPlayer()`。`src` に `/assets/...mp3` か **http の URL** を入れて `play()`。MP3 で動作確認済み。
- 文字を読み上げる機能（TTS）は無い → 声はあらかじめ MP3 にしておくか、外（Mac）で作って URL で流す。
- 録音は `createAudioRecord()`（権限 `watch.permission.RECORD`）。`internal://tmp/x.mp3` に 16 kHz で保存できる。

## 通信
- `@system.fetch` で http/https。時計はスマホ（WearPro）経由でネットにつながる。
- 同じ Wi-Fi にある Mac へ、LAN の IP アドレスで直接つなげる（エミュレーターで確認、実機は確認中）。

## ファイル
- `@system.file` はすべて非同期。実機では `await` を忘れると失敗する（エミュレーターでは動いてしまう）。
