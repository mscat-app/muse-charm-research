# 14. 道 A：iPhone 側スクリプトで Muse とつなぐ（Mac なし）

**日本語** | [English](en/14_phone_route.md)

時計のアプリに小さなスクリプトを同梱し、iPhone の WearPro の中で動かす方式。
重い処理（Noise の暗号、Muse との WebSocket、声のつなぎ合わせ）は iPhone 側でして、時計は「録音・表示・再生」だけをする。
**2026-12-15 に、Mac なしで本物の Muse と会話できた**（実機で確認）。コードは `app/phone/muse_phone_tail.js` と `app/logic/life.js`。

## なぜこの方式にしたか
- 時計の中で Muse の SDK を動かす方式（[12_inwatch_relay](12_inwatch_relay.md)）は、短い声では会話できた。
- しかし長い声（5 秒近く、70〜80 KB）を送り始めると、毎回アプリが落ちた。時計の JS ヒープの上限 768 KB に、声と送る本文が同時に乗るのが原因と見ている（[17_watch_findings](17_watch_findings.md)）。
- 時計のストアの「翻訳」アプリは、時計側の JS と iPhone 側の `assets/server.jsc` の 2 つでできていて、重い処理は iPhone 側でしている。同じ形にした。

## しくみ
```
[時計] 録音（8 kHz）→ μ-law にして少しずつ送る ──server.exec──▶ [iPhone の WearPro の中] muse_phone_tail.js
                                                                    │ Noise（純 JS）＋ wss
                                                                    ▼
                                                               [Muse（クラウド）]
                                                                    │ 返事の文字 ＋ 声の MP3
[時計] 吹き出し ◀──messageChannel── 文字                          ◀┘
[時計] 声をかけらごとに再生 ◀──filetrans.push── MP3 のかけら
```
- 時計 → iPhone：`@system.server` の `start()` で iPhone 側を起動し、`exec("server-msg", 文字列)` で送る。
  iPhone 側の route が答えを返さないと、時計側の Promise は 9004「exec server route timeout」で終わる（中身は届いている）。
- iPhone → 時計：`@system.messageChannel` の `send({receiver: 自分のパッケージ名, topic: "server-worker", message})` → 200。
- ファイル（返事の声）：iPhone 側の `@system.filetrans` の `push`。
- 包みへの同梱：ビルドツールは `assets/server.jsc` を入れないので、`app/tools/pkg_add.py` で後から足す（同じ入力からバイト単位で同じ包みになる）。手順は `app/tools/build_phone_route.sh`。
- U ディスクから入れた自作アプリでも、WearPro は `server.jsc` を受け取って動かした（`server.start()` → `{"code":200}`）。

## iPhone 側の JS でできること（実機で調べた結果）
| 項目 | 結果 |
|---|---|
| 言語 | Glyphix の QuickJS 系。BigInt なし |
| グローバル | `require`、`console`、`setTimeout` など。**`WebSocket`・`fetch`・`crypto`・`TextEncoder`・`atob` は無い** |
| `require` で使えるもの | `@system.server`、`messageChannel`、`fetch`、`file`、`cipher`、`filetrans`、**`websocketfactory`**、`request`、`network`、`storage` |
| 使えないもの | `@system.websocket`、`@system.crypto` |
| `cipher` | base64、aes、hash、hmac、rsa、sign、hkdf、pbkdf2、generatePairKey（と Sync 版） |
| 速さ | 単純なループ 200 万回で 93 ms（時計よりずっと速い） |
| 純 JS の暗号 | X25519 2 回 59 ms、AES-GCM 80 KB 30 ms、SHA-256 80 KB 13 ms |
| `packageName` | 無い。自分のパッケージ名を書いておく |

`websocketfactory` の使い方：`create({url, header})`、`ws.send({data})`、`onmessage({data, isBinary})`。
- ws と wss の両方が使えた。バイナリは長さどおりそのまま届く。サーバーからの分割フレームは 1 つのメッセージにまとまって届く。
- 通行証なしで Muse の会話サーバーにつなぐと error 13「Permission denied」（WebSocket のアップグレードが 101 にならなかったときの番号）。
- WebSocket の ping を JS から送る口は無い（[16_muse_sleep](16_muse_sleep.md) の合図の作り方に関わる）。

## つまずいたところ
- **ペアリングの持ち主は 1 つだけ**。時計に引き渡したペアリングを iPhone 側スクリプトへ 1 回だけ渡し、時計は控えだけを持つ。トークンが更新されるたびに、iPhone 側が控えを時計へ送り返す。
- 乱数：iPhone 側に `crypto.getRandomValues` が無い。`cipher` の RSA 暗号化（OAEP が使う乱数）から取り出し、時計のハードウェア乱数と合わせて使う。
- ネイティブの関数は `.call` / `.apply` が使えない。メソッドとして呼ぶ。
- 1 回の送信を 16 KB にすると Muse に切られた。11000 バイトまでにした。
- iPhone 側スクリプトは、時計のアプリを開き直しても動き続ける。古い版が動き続けて困ったので、スクリプトに版名を持たせ、時計の版と違えば一度だけ再起動する。

## 測った時間（実機）
| 版 | 話し終えてから文字 | 声 | 内訳など |
|---|---|---|---|
| 最初の会話（2026-12-15） | — | 46 秒 | 声の受け渡し 7.7 秒、接続 6.1 秒、Muse の返事 9 秒、TTS 11 秒、MP3 396 KB の転送 14 秒 |
| 文字を先に出す | 18 秒 | 38 秒 | 接続はスクリプト起動時に先に開いておく（質問時は 0 秒） |
| 録りながら送る | 14.5 秒 | 42 秒 | 声は録音後 1.7 秒で渡し終えた（[15_voice_streaming](15_voice_streaming.md)） |
| 送りかけを 3 つまでに抑える（2026-12-17） | 約 20 秒 | — | 文字と声の出始めまで。以前は 89 秒かかった回があった |

- 返事の MP3 を iPhone から時計へ押し出す速さは約 26 KB/秒。時計と iPhone の間の Bluetooth（MAS）が細いのが限界で、時計の中で SDK を動かしても速くはならない。
- Muse の返事の速さは日によって大きく違う（同じ長さの声に 6 秒の日と 40 秒の日があった）。

## わかった限界
- **WearPro を画面に出しておく必要はない。** iPhone をロックしたまま一晩置いても、iPhone 側スクリプトは消えずに残っていた。
- ただし iOS は、裏で何もしていない WearPro を、最後の Bluetooth のやりとりの約 30 秒後に止める（Muse SDK の資料の記述と、こちらの記録からの強い推定）。
  Muse の返事を待つ間（5〜60 秒）に止まると、返事が来ない・遅れる。対策として、会話中は時計から 10 秒ごとに小さな合図（nudge）を送る。
- アプリを隠したあとに WearPro を起こし続ける確かな方法は無い（`@system.schedule` は最短 60 秒で、30 秒より長い）。
- WearPro をスワイプで終了した場合の動きは、まだ試していない。
- Muse 本体（VM）が眠っていると、どの道でもつながらない → [16_muse_sleep](16_muse_sleep.md)。
- Mac は会話には要らない。動きの記録を Mac で受け取る道具（`app/tools/watch_log_server.py`、同じ Wi-Fi の中だけ）は任意。

## 注意
- SDK トークン（`mgst_…`）とペアリングのファイルは公開しない。コードにも書かない。
- メーカーのアプリ（翻訳アプリ・WearPro）のコードや鍵は、ここには入れていない。同じ API の使い方を、自分で試して確かめただけ。
