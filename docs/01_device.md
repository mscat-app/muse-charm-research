# 01. 機体と OS（調べてわかったこと）

**日本語** | [English](en/01_device.md)

対象：DT NO.1「DT Ultra 4 Pro」、ファームウェア 1.77.1（OTA ファイル名 `ota_C191_D2_V1_77_1.bin`）。

| 項目 | 内容 |
|---|---|
| チップ | Actions ATS3085S（ボード名 `A5S27GLY`、SoC 系列名 "leopard"） |
| 画面 | 368×448 の有機EL（常時表示 AOD あり） |
| OS | **Zephyr RTOS**（Linux ではない） |
| アプリ環境 | **Glyphix**（QuickJS で動く JavaScript アプリ。`.ux` 1ファイル＋`manifest.json`） |
| スマホ連携 | WearPro アプリ（iPhone） |

## Linux ではなく Zephyr
- ファームウェアの中に `Zephyr version %d.%d.%d` や `WEST_TOPDIR/zephyr/...` の文字列があり、Zephyr（組み込み向けの小さな OS、Apache 2.0 ライセンス）で動いている。
- その上に、メーカー（Actions）の SDK と Glyphix（JavaScript アプリの実行環境）が載っている。
- そのため「OS 全体がオープンソース」ではない。**メーカーのファームウェアやアプリそのものは再配布できない**。一方で、調べてわかった仕組み・形式・手順の説明や、自分で書いたプログラムは公開できる。

## OTA ファイルの中身（概要）
`ota.xml` に分割の一覧がある。主なもの：

| パーティション | ファイル | 中身 |
|---|---|---|
| fw0_temp | TEMP.bin | Zephyr＋アプリ実行環境の本体（機械語） |
| fw0_sdfs_a | sdfs_a.bin | 内蔵の文字盤（`c####_res`、`ic####_res`）、着信音など |
| other_res | sdfs_c.bin | フォント、内蔵アプリ（ストア、木魚など）、各種画像 |

SDFS 形式：先頭 `sdfs.bin`＋個数、32 バイト単位の目録（名前12バイト、位置 u32 LE、大きさ u32 LE）。

## Glyphix が持つシステム機能（ファームウェア内の名前から）
公開ドキュメントにあるもの：app, battery, brightness, calendar, cipher, compass, device, exchange, fetch, file, geolocation, i18n, launch, media, network, notification, package, path, prompt, request, router, schedule, storage, vibrator など。

ドキュメントに無い（または少ない）もの：**server**（裏で動く作業役）, **messageChannel**（作業役と画面の間の連絡）, rpc, invoke, internal, test, filetrans, audiokit。
→ 詳しくは `10_resident.md`。

## Bluetooth
- アプリから使える `@system.ble` は **受け手（GATT サーバー）になれない**（クライアントのみ）。
- 本体の機械語の中には広告（advertising）機能があるが、WearPro との接続用で、アプリからは使えない。
