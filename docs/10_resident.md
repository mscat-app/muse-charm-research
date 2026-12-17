# 10. Muse を常駐させる（画面から消えても戻ってくる）

**日本語** | [English](en/10_resident.md)

## わかったこと
- `app.keepForeground` は、**ファームウェア 1.77.1 には存在しない**（文字列も権限名も無い）。エミュレーターにはあるが、実機では効かない。これが「常駐しなかった」原因。
- **`@system.schedule`（予約実行）は使える**：
  - `scheduleJob({type: 2, timeout, interval, triggerMethod})`。間隔は最短 60 秒。1 アプリ最大 5 個。
  - 時間が来ると、**アプリが閉じられていても起動し直して**（`onCreate` → 指定したメソッド）呼んでくれる（エミュレーターで確認）。
  - そこで `@system.launch` の `launch(自分のパッケージ名)` を呼ぶと、**アプリが前面に戻る**（エミュレーターで確認）。
  - エミュレーターでは権限 `watch.permission.SCHEDULE` が必要（無いと "schedule task permission denied"）。
- 予約を起動のたびに作ると増えて上限に当たるので、番号を `@system.storage` に保存し、古い予約を消してから作り直す。

## Muse での使い方（app/src/app.js）
- 1 分ごとに起きて、**ほかのアプリが開いていなければ** Muse を前面に戻す。
- `storage` の `muse_resident_off` を true にすると止まる。

## ドキュメントに無い機能（調べた結果）
| 機能 | わかったこと |
|---|---|
| `@system.server` | `start()`, `create()`, `exec(route, args)`, `execByName(pkg, route, args)`, `stop()`。アプリの `assets/server.jsc` を別の作業役として動かす。ビルドツールは `server.jsc` を入れてくれないので後から足す必要あり。エミュレーターでは読み込み権限エラー。スマホ連携用と思われ、常駐には使えない |
| `@system.messageChannel` | `send({receiver, topic, message})`（スマホ連携 MAS 経由）、`sendOnlyTest`（自分の中だけ）、`on/off/subscribe/unsubscribe` |
| `@system.launch` | `launch`, `inactive`, `exit`, `getRunning` |
| `.pkg` の形式 | 先頭 `CR\0\0`、項目数、16 バイトの目録（名前の FNV-1a、位置、大きさ、名前の長さ）、名前、32 バイト境界のデータ |

## 実機での注意（未確認）
- 画面が消えているときに `launch()` が画面を点けるか、システムが頻繁な起動を抑えるか（ファームに "frequent background tasks" の文字列あり）は、実機で確かめる必要がある。
- 1 分ごとの起動は電池を少し使う。
