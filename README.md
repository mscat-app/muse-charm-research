# Muse Charm Research — 格安スマートウォッチに AI キャラクターを住まわせる研究

**日本語** | [English](README.en.md)

DT NO.1「DT Ultra 4 Pro」（Actions ATS3085S / Zephyr + Glyphix）を研究用の機体として、
自分の AI キャラクター（Muse）を時計の中に住まわせ、呼ぶと答えてくれる「Muse チャーム」を作った記録とツールです。

**これは完成品ではなく研究用です。** ここでわかったことを土台に、それぞれが自分の欲しいプログラムを作ってください。

> ⚠️ 自己責任でお願いします。時計の隠し領域を書き換える手順を含みます。壊れてもよい研究用の機体で試してください。
> メーカーのファームウェア・アプリ・API 鍵、Apple の音声、キャラクターの写真は同梱していません。

## できていること
| | 内容 | 資料 |
|---|---|---|
| ✅ | 自作アプリを USB で時計に入れる（既存アプリの置き換え） | [02_install](docs/02_install.md) |
| ✅ | 写真からキャラクターの部品を作り、遠近感のある散歩・居眠り・作業などで暮らさせる | [04_character_and_aod](docs/04_character_and_aod.md) |
| ✅ | キャラクターの声（固定セリフ）を鳴らす | [03_glyphix_notes](docs/03_glyphix_notes.md) |
| 🔬 | 話しかけると、Mac が聞き取って返事を作り、キャラクターの声で答える（エミュレーターで通し確認済み） | [06_voice_pipeline](docs/06_voice_pipeline.md) |
| 🔬 | 本物の Muse（Meta）に「Muse ガジェット」としてつなぐ | [09_muse_gadget](docs/09_muse_gadget.md) |
| 🔬 | 常駐させる（閉じられても 1 分ごとに戻ってくる。エミュレーターで確認済み） | [10_resident](docs/10_resident.md) |
| 🔬 | 文字盤形式の解読と自作（28 個の内蔵文字盤を完全に再現。動く Muse の文字盤と常時表示版を生成） | [08_watchface_format](docs/08_watchface_format.md) |
| ❌ | 時計の AI ボタン（Siri）から Muse を呼ぶ | [07_siri_ai_button](docs/07_siri_ai_button.md) |
| 🔬 | 頭だけ本物の Muse にする道（Mac なし・クラウド中継など）と先人の挑戦 | [11_brain_routes](docs/11_brain_routes.md) |
| 🧪 | 中継を時計の中に入れる（OS に小さな追加、パソコン上とエミュレーターで検証済み・実機未書き込み） | [12_inwatch_relay](docs/12_inwatch_relay.md) |
| ✅ | 修理モードから記憶装置（eMMC）を読み書きし、全体バックアップを取る（壊れても戻せる安全網。公開ローダーが読めない原因を特定して直した） | [13_recovery](docs/13_recovery.md) |

✅ 実機で確認済み／🔬 研究中／❌ 調べた結果できなかった

## 中身
```
docs/        調べてわかったこと（機体・OS、入れ方、落とし穴、声、文字盤…）
app/         時計アプリ（Glyphix）。logic/life.js が暮らしの動き、tools/gen_ux.py が画面を生成
app/watchface/ 文字盤の読み書き（dtres.py）、Muse の文字盤作り（make_muse_face.py）、入れる道具（install_face.py）
app/gadget/  本物の Muse につなぐブリッジ（Muse Gadgets SDK を利用）
app/tools/   写真→部品（make_muse.py）、声（make_voice.py / voicekit.py）、
             時計への書き込み（watch_at.py / install_watch.sh）、Mac 中継（relay_server.py / brain.py）
```

## 機体と OS について（よくある質問）
この時計は Linux ではなく **Zephyr RTOS** の上で、**Glyphix**（JavaScript アプリ環境）が動いています。詳しくは [01_device](docs/01_device.md)。

## 謝辞・参考
この研究は、先に同じチップの時計に挑んだ方々が公開してくれた資料とツールがあったからこそ進められました。心から感謝します。

- **purrrock**：ファームウェアの分解・再梱包 `purrrock/ATS3085S_firmware_packer`、自作アプリを入れる `purrrock/PurrLaunch`、
  同じチップの時計（DT G1）の実機調査 `purrrock/dtg1-glyphix-docs`
- **sonigeez/actions-adfu**：Actions の修理モード（ADFU）の通信手順
- **Actions Technology の公開 SDK**（`lvgl/lv_port_actions_technology`）：ボード設定、ブートローダー、修理モード用ローダー
- **Glyphix の公式ドキュメント**（`glyphix-os/web-docs`）
- 文字盤形式の先行研究：XDA「[TOOLS] ATS3085S Watchface Editor & Utilities」、GitHub `dipcore/unpack_clock_res`
- Muse Gadgets SDK（Meta）：`facebookincubator/muse-gadget-sdk`
- whisper.cpp（音声認識）

## ライセンス
- プログラム（`app/` 以下のコード）：MIT License（[LICENSE](LICENSE)）
- 文書（`docs/`、README）：CC BY 4.0（[LICENSE-docs.md](LICENSE-docs.md)）
- メーカーのファームウェア、公開 SDK のローダー、その他の第三者のファイルは含みません。それぞれの権利者の条件に従ってください。
- これは非公式の研究です。DT NO.1、Actions Technology、Glyphix、Meta（Muse）とは関係ありません。
