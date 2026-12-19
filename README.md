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
| ⏸ | 話しかけると、Mac が聞き取って返事を作り、キャラクターの声で答える（エミュレーターで通し確認済み。実機では通していない。道 A に置き換えた） | [06_voice_pipeline](docs/06_voice_pipeline.md) |
| ✅ | 本物の Muse（Meta）に「Muse ガジェット」としてつなぐ（iPhone の道 [14](docs/14_phone_route.md) で、実機の時計から会話できた。文書にある Mac の道は研究中止） | [09_muse_gadget](docs/09_muse_gadget.md) |
| ⏸ | 常駐させる（閉じられても 1 分ごとに戻ってくる。エミュレーターだけで確認。前面に固定する機能は実機のファームに無い） | [10_resident](docs/10_resident.md) |
| ⏸ | 文字盤形式の解読と自作（28 個の内蔵文字盤を完全に再現。動く Muse の文字盤と常時表示版を生成。時計での表示は未確認） | [08_watchface_format](docs/08_watchface_format.md) |
| ❌ | 時計の AI ボタン（Siri）から Muse を呼ぶ | [07_siri_ai_button](docs/07_siri_ai_button.md) |
| ⏸ | 頭だけ本物の Muse にする道（Mac なし・クラウド中継など）と先人の挑戦（Mac なしの道は道 A で実現。時計そのものを Bluetooth ガジェットにする道は、純正 OS ではできない） | [11_brain_routes](docs/11_brain_routes.md) |
| ⏸ | 中継を時計の中に入れる（OS に小さな追加、パソコン上とエミュレーターで検証済み・実機未書き込み。道 A に置き換えた） | [12_inwatch_relay](docs/12_inwatch_relay.md) |
| ✅ | 修理モードから記憶装置（eMMC）を読み書きし、全体バックアップを取る（壊れても戻せる安全網。公開ローダーが読めない原因を特定して直した） | [13_recovery](docs/13_recovery.md) |
| ✅ | **Mac なしで本物の Muse と会話する（道 A）**：時計のアプリに同梱した小さなスクリプトを iPhone の WearPro の中で動かし、Muse と直接つなぐ（2026-12-15 に実機で会話できた） | [14_phone_route](docs/14_phone_route.md) |
| ✅ | 声の待ち時間を短くする：録りながら送る（録音停止から 1.7 秒で受け渡し）、返事の声をかけらで鳴らす、息つぎの所で切る（122 か所で確認） | [15_voice_streaming](docs/15_voice_streaming.md) |
| ⏸ | Muse 本体（VM）が眠る問題：公式と同じ合図（keepalive）と、眠っている間の質問の預かりは実機で動いた。/vm/wake はまだサーバーが受け付けない（401） | [16_muse_sleep](docs/16_muse_sleep.md) |
| ⏸ | 時計で分かったこと：音量の API、充電中は画面の「常に」が 15 秒になる理由（解析だけ）、JS のメモリ 768 KB、自動試験の台 | [17_watch_findings](docs/17_watch_findings.md) |
| ✅ | 話し終わりを時計が自分で見分ける（最後の言葉から 1.2〜1.9 秒で録音が止まる）。声が入らなかった質問は Muse に送らない | [18_end_of_speech](docs/18_end_of_speech.md) |
| ✅ | 声を 1 つにそろえる：決まった言葉も返事も、Muse が自分で作った「時計のロボ声」で話す（Muse のボイスメッセージを使う） | [19_one_voice](docs/19_one_voice.md) |
| ✅ | 毎日使える所まで固めた：2〜3 回目の録音で落ちる問題が起きなくなった、返事の声をかけらで送る方式は 20 回中 20 回成功、音量 0 なら文字だけで早く答える、返事の速さの内訳 | [20_speed_and_stability](docs/20_speed_and_stability.md) |
| ❌ | 通話の形（ライブ音声通話）で Muse と話す：手順は作ったが、サーバーが 404 で断った | [21_realtime_call](docs/21_realtime_call.md) |

✅ 実機で確認済み／❌ 調べた結果できなかった／⏸ 研究中止（実機で確かめ終わる前に止めた。どこまで確かめたかは各行に）

この研究（純正 OS に小さな変更を足す道）は 2026-12-19 で止めました。

## いまの状態（2026-12-19）
- 時計 → iPhone（WearPro の中のスクリプト）→ Muse の道で、Mac なしで毎日話しかけて使える状態になりました（時計の Muse アプリ 9.1.46）。
- 録音が止まってから声が鳴り始めるまで 10〜19 秒（平均 約 14 秒）です。その多くは、Muse が考えて返事を作る時間です（[20](docs/20_speed_and_stability.md)）。
- 前に残っていた「2〜3 回目の録音でアプリが落ちる」問題は、9.1.41 以降起きていません（[20](docs/20_speed_and_stability.md)）。
- 残っている大きな問題は、Muse 本体が眠ることです（[16](docs/16_muse_sleep.md)）。眠っている間の質問は預かり、起きたら答えます。こちらから起こす方法（/vm/wake）は、まだサーバーが受け付けません。
- この道（元の OS に小さな改造を入れ、iPhone の WearPro の中でつなぐ道）の研究は、ここで一区切りにしました。

## この時計を持っていなくても使えるもの
| こんな人に | 使えるもの |
|---|---|
| Muse（Meta）につなぐ機器を作る人 | Muse 本体（VM）が眠る問題のまとめと、公式 SDK の合図（keepalive）の仕組み（[16](docs/16_muse_sleep.md)）<br>Muse のボイスメッセージで、返事の声を Muse 自身の 1 つの声にそろえる方法（[19](docs/19_one_voice.md)）。ライブ音声通話の手順と、404 で断られた結果（[21](docs/21_realtime_call.md)）<br>SDK の手順を素の JavaScript に移したもの（`app/inwatch/js`）。Noise の暗号も JS だけで書き、BigInt のない古い QuickJS でも動きます。Node の上で、偽の Muse を相手に試験できます<br>Mac でつなぐブリッジ（`app/gadget`、[09](docs/09_muse_gadget.md)）と、クラウド中継（`app/cloud`、Cloudflare Workers） |
| 同じチップ（Actions ATS3085S）の別の時計をいじる人 | 修理モードからの全体バックアップと戻し方（[13](docs/13_recovery.md)）<br>文字盤の形式の読み書き（[08](docs/08_watchface_format.md)、`app/watchface`）<br>Glyphix の落とし穴（[03](docs/03_glyphix_notes.md)）、メモリ・音量・画面の常時表示（[17](docs/17_watch_findings.md)） |
| WearPro でつなぐ Glyphix の時計を使う人 | 時計のアプリに入れたスクリプトを、iPhone の WearPro の中で動かす方法（[14](docs/14_phone_route.md)） |

## 中身
```
docs/        調べてわかったこと（機体・OS、入れ方、落とし穴、声、文字盤…）
app/         時計アプリ（Glyphix）。logic/life.js が暮らしの動き、tools/gen_ux.py が画面を生成
app/watchface/ 文字盤の読み書き（dtres.py）、Muse の文字盤作り（make_muse_face.py）、入れる道具（install_face.py）
app/gadget/  本物の Muse につなぐブリッジ（Muse Gadgets SDK を利用）
app/phone/   道 A の iPhone 側スクリプト（muse_phone_tail.js）と、iPhone 側でできることを調べた試験用スクリプト
app/inwatch/ Muse SDK の手順を QuickJS 向けに移植したもの（js/）、OS への小さな追加（native/・fwpatch/）、修理モードの道具（recovery/）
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
- プログラム（`app/` 以下のコード）：MIT License（[LICENSE](LICENSE)）。例外は次の 2 つです。
  - Muse Gadgets SDK（Meta）から移植した、または一部をもとにしたファイル：Apache License 2.0（[LICENSE-APACHE-2.0](LICENSE-APACHE-2.0)）。
    どのファイルかは [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) に書きました。
  - `app/inwatch/native/`：CC0-1.0（そのフォルダの README のとおり）。
- 文書（`docs/`、README）：CC BY 4.0（[LICENSE-docs.md](LICENSE-docs.md)）
- メーカーのファームウェア、公開 SDK のローダー、その他の第三者のファイルは含みません。例外は、SDK の試験用データ 1 件（無変更のコピー）と、
  ファームウェアの版を確かめるための短い照合用のバイト（関数の先頭 8 バイトなど、合わせて約 350 バイト）だけです。
  詳しくは [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。それぞれの権利者の条件に従ってください。
- これは非公式の研究です。DT NO.1、Actions Technology、Glyphix、Meta（Muse）とは関係ありません。
