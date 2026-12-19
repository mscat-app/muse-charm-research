# 09. 本物の Muse につなぐ（Muse Gadgets SDK）

**日本語** | [English](en/09_muse_gadget.md)

> 2026-12-19 追記：本物の Muse には、iPhone の道（[14_phone_route](14_phone_route.md)）で、インターネット型ガジェットと同じ手順（Noise の暗号＋WebSocket）でつながり、実機の時計から会話できた（2026-12-15）。
> この文書の Mac の道は、そこで研究を止めた。

Meta の Muse には、外部の機器を「ガジェット」としてつなぐ公式 SDK がある（`facebookincubator/muse-gadget-sdk`、Apache-2.0）。

## ガジェットは 2 種類
| 種類 | つながり方 | できること |
|---|---|---|
| **インターネット型**（SDK の `linux/`） | 最初の 1 回だけ Bluetooth で iPhone の Muse アプリとペアリング。その後は **インターネットで Muse に直接** つながる（iPhone 不要） | 文字で質問（`send_chat`）、**声で質問（WAV、最大 2 MiB、`send_voice`）**、返事の文字（`subscribe_chat`）、**返事を Muse 自身の声の MP3 で受け取る（`stream_tts`）**、リアルタイム通話（`voice-call`） |
| Bluetooth 型（`mgcommands.h`） | 毎回 iPhone の Muse アプリが中継 | 押して話す音声、返事の音声、状態（考え中・話し中）、画面・振動など。iOS の裏側停止の影響を受ける |

→ Mac（ネットにつながっている）は **インターネット型** を使うのが簡単で確実。

## この研究での形
```
[時計] 録音 mp3 ──http──▶ [Mac] relay_server.py (:8765)
                                │ MUSE_BRAIN=gadget のとき
                                ▼
                         gadget/muse_watch_bridge.py (:8766)
                                │ send_voice（Muse が自分で聞き取る）
                                ▼
                            [Muse（クラウド）]
                                │ 返事の文字 ＋ stream_tts（Muse 本人の声 MP3）
                                ▼
[時計] 吹き出し＋Muse の声で話す ◀── relay_server.py
```
- Muse につながらないときは、Mac の中の仮の頭脳（whisper＋brain.py＋Mac の声）が答える。
- ブリッジは Muse に **コマンドを一切渡さない**（SDK 標準のサービスは Muse に `system.run`＝Mac のシェルを渡すが、それを外している）。

## ペアリング（最初の 1 回、本人がその場で行う）
1. gadgets.muse.ai で SDK トークン（`mgst_...`）を作る。**トークンは公開しない・コードに書かない**（環境変数か状態フォルダに置く）。
2. iPhone の Muse アプリ：設定 → デバイス → 開発者モード →「コミュニティデバイスを許可」をオン。
3. Mac で `gadget/mac_setup/mac_pair.py`（CoreBluetooth で SDK のセットアップ用サービスを出す。未検証）を動かし、Muse アプリから追加する。
   - macOS の制限：広告にメーカーデータを載せられない、接続後に見える名前が Mac のコンピューター名になる、など。うまくいかない場合は、Raspberry Pi など Linux で SDK 標準の手順でペアリングし、`identity.json` と `pairing.json` を Mac にコピーする（SDK のドキュメントにある方法）。
4. `MUSEGADGET_STATE_DIR` を同じにして `muse_watch_bridge.py` を起動 → `relay_server.py` を `MUSE_BRAIN=gadget` で起動。

## 外出先で使うには
- **Tailscale**：iPhone で Tailscale をオンにすると、時計の通信（iPhone 経由）が自宅の Mac に届く見込み。時計アプリは「自宅 Wi-Fi のアドレス → Tailscale のアドレス」の順に試す（実機で確認予定）。
- **ESP32 をポケットに**：ESP32 を iPhone のテザリングにつないで「インターネット型ガジェット＋時計用の中継」にすれば、Mac なしで持ち歩ける（今後の研究）。

## 規約（gadgets.muse.ai/sdk-terms の要点）
- 自分のアカウントで、個人的・非営利に使う。
- トークンは本人専用。公開・販売機器への埋め込みは不可。
- 安全機能や利用制限を回避しない。
- SDK のコード自体は Apache-2.0。トークンを含まない研究ツールの公開は、ライセンス上は問題なさそう（規約に直接の記載は無い）。
