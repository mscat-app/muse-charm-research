# Muse クラウド中継（Muse cloud relay）

腕時計（DT Ultra 4 Pro）から、Mac を使わずに自分の Muse と話すための小さな中継サーバーです。
Cloudflare Workers（無料プラン）の上で動きます。

## これは何？

- 時計は「短い録音を送る → しばらく待って結果をたずねる → 返事の MP3 を URL で再生する」ことしかできません
  （HTTPS だけ、1回 6 秒ほどで時間切れ、WebSocket なし）。
- この中継が時計の代わりに Muse とつながります。中身は Meta の **Muse Gadgets SDK**（Apache-2.0）の
  「インターネット・ガジェット」の仕組みを JavaScript で作り直したものです
  （Noise 暗号化接続、`link.register`、チャット送信、返事の追跡、読み上げ音声の取得）。
- 流れ：

```
時計 ──録音(MP3)──▶ 中継(Worker) ──文字起こし──▶ Muse に送信
時計 ◀─「できた」──  中継          ◀──返事＋読み上げMP3── Muse
時計 ──MP3のURLを再生──▶ 中継
```

- Muse から時計や中継を**操作することはできません**。中継はコマンドを1つも登録せず、
  Muse からの命令（`link.invoke`）はすべて「できません」と断ります。

## 用意するもの

- 自分の Cloudflare アカウント（無料プランで OK）
- この `cloud/` フォルダーと Node.js（`npm install` で wrangler がこのフォルダーに入ります）
- Mac で一度 Muse とペアリング済みであること（`muse-app/gadget/mac_setup/mac_pair.py`）

## デプロイ（自分のアカウントに置く）

```sh
cd muse-app/cloud
npm install                      # wrangler をこのフォルダーにだけ入れる
npx wrangler login               # ブラウザで自分の Cloudflare にログイン

# 鍵を2つ作って登録する（どちらも16文字以上、別々の値。人に見せない）
python3 -c "import secrets; print(secrets.token_urlsafe(24))"   # 1つ目 → 時計用
python3 -c "import secrets; print(secrets.token_urlsafe(24))"   # 2つ目 → 管理用
npx wrangler secret put WATCH_KEY      # 時計用の鍵を貼り付け
npx wrangler secret put ADMIN_KEY      # 管理用の鍵を貼り付け
# （任意）gadgets.muse.ai の SDK トークン。push_identity.py でも送れます
# npx wrangler secret put SDK_TOKEN

npx wrangler deploy
```

表示された `https://muse-cloud-relay.<あなたの名前>.workers.dev` が中継の住所です。

### 文字起こし（STT）の選び方

`wrangler.toml` の `[vars]` の `STT` で選びます。

| STT | 中身 | 備考 |
|---|---|---|
| `workers-ai`（標準） | Cloudflare の Workers AI（Whisper）で文字起こし | `wrangler.toml` の `[ai] binding = "AI"` がそのための設定。無料枠（1日あたりの上限あり）で動きます |
| `http` | 自分の whisper.cpp `whisper-server` の `/inference` に MP3 を送る | `STT_URL` に URL を書く。インターネットから届く場所に置く必要があります |
| `voice` | 文字起こしせず、音声をそのまま Muse に送る（`send_voice`） | 時計が WAV か `audio/L16`（16bit PCM）を送る場合だけ。MP3 は不可 |

※ WAV や `audio/L16` が届いたときは、どの設定でも音声のまま Muse に送ります。

## ペアリング情報を中継に送る

Muse とのペアリング（端末の鍵）は Mac に保存されています。それを中継に一度だけ送ります。

```sh
export MUSEGADGET_STATE_DIR=~/.musegadget          # mac_pair.py と同じ場所
MUSE_RELAY_ADMIN_KEY='管理用の鍵' \
  python3 muse-app/cloud/tools/push_identity.py --url https://muse-cloud-relay.<あなたの名前>.workers.dev
```

- 鍵やトークンの中身は画面に出しません。`paired` と出れば成功です。
- **大事：** 端末の鍵は使うたびに入れ替わる仕組みです。送ったあとは、同じペアリングを Mac 側
  （`muse_watch_bridge.py` や `musegadget run`）で**使わないでください**。両方で使うとお互いの鍵を
  無効にしてしまい、ペアリングのやり直しが必要になります。
- 送れる項目（SDK が `pairing.json` に保存するもの）：`access_token`、`refresh_token`、`node_id`、
  `api_url_v2`、`noise_host`、`preferred_vm_id`、`access_token_saved_at`、それと任意で `sdk_token`。

## 時計から使う API

`<鍵>` は WATCH_KEY です。鍵が違う・知らない道は、すべて 404 になります。

| 呼び方 | 中身 |
|---|---|
| `GET  /k/<鍵>/ping` | `{"ok":true,"paired":true}` すぐ返ります |
| `POST /k/<鍵>/turn` | 本体は録音（`audio/mpeg`、16kHz モノラル 16kbps 程度、256KB まで）か、`{"text":"..."}`（JSON）。1〜2 秒以内に `{"id":"..."}` を返し、続きは中継の中で進みます |
| `GET  /k/<鍵>/turn/<id>` | `{"state":"working"｜"done"｜"error", "heard":"聞き取った文", "text":"Muse の返事", "audio":"/k/<鍵>/audio/<id>.mp3", "audio_url":"https://…", "ms":返事の長さ(ミリ秒), "error":…}`。`audio` は読み上げ音声があるときだけ |
| `GET  /k/<鍵>/audio/<id>.mp3` | 返事の MP3（`audio/mpeg`）。最新の数件だけ保存（`KEEP_TURNS`） |

時計の手順の例：`POST /turn` → 1秒ごとに `GET /turn/<id>` → `done` になったら `audio_url` を再生。
`audio/L16` で送るときは `audio/L16;rate=16000;channels=1` と書きます（標準はビッグエンディアン。
リトルエンディアンなら `;endian=little` を付ける）。

管理用（ADMIN_KEY）：`POST /k/<管理鍵>/setup`（push_identity.py が使う）、`GET /k/<管理鍵>/status`
（ペアリング状態。トークンは出ません）、`POST /k/<管理鍵>/unpair`（中継から鍵を消す）。

## 設定（`wrangler.toml` の `[vars]`）

| 名前 | 標準 | 意味 |
|---|---|---|
| `STT` | `workers-ai` | 上の表を参照 |
| `STT_LANG` | `ja` | 文字起こしの言語 |
| `STT_URL` | なし | `STT = "http"` のときの whisper-server の URL |
| `TURN_TIMEOUT_S` | `60` | これ以上返事がなければ `error` にする秒数 |
| `LINK_IDLE_S` | `120` | 使わない Muse 接続を閉じるまでの秒数（無料枠の節約） |
| `KEEP_TURNS` | `5` | 保存しておく返事の数 |
| `SIDE_CHAT_ID` | なし | 書くとメインのチャットではなく、その名前のサイドチャットで話す |
| `MODEL_ID` / `MODEL_NAME` | `dtno1-watch-relay` / `DT Ultra 4 Pro watch relay` | Muse に名乗る機種名（`muse-` で始まる名前は SDK の決まりで使えません） |

## テスト（自分の Mac だけで完結）

Cloudflare アカウントも本物の Muse も使いません。

```sh
npm test            # 暗号・通信の形を SDK のテストベクターとバイト単位で照合、返事の判定ロジックなど
npm run test:e2e    # SDK の Python コードで作った「にせ Muse」と wrangler dev --local で通しテスト
npm run bench       # 1回のやりとりの CPU 時間の目安
```

## 安全のために

- **個人で、営利目的ではなく**使うためのものです。Muse Gadgets SDK は Apache-2.0 ですが、
  SDK トークンや Muse のサービスの利用には [Gadget SDK Terms](https://gadgets.muse.ai/sdk-terms) が
  かかります。**クラウドに置いて動かしてよいか、デプロイの前に必ず規約を確認してください。**
- 端末の鍵（access / refresh トークン）と SDK トークン（`mgst_…`）は、Cloudflare の中
  （Worker の secret と Durable Object の保存領域）にだけ置かれます。コードやログには書きません。
  人に渡したり、画面に貼ったりしないでください。
- WATCH_KEY は URL の一部です（時計のプレーヤーは追加のヘッダーを送れないため）。Cloudflare の
  アクセス記録には URL が残ることがあります（見えるのはアカウントの持ち主だけ）。
  `wrangler.toml` ではログ機能（observability）を切ってあります。鍵が漏れたかもと思ったら
  `npx wrangler secret put WATCH_KEY` で新しい鍵にしてください。
- 中継から Muse の接続先は、SDK と同じく Muse の正式なサーバー（`api.muse.ai`、
  `hatch.metaaivm.com` など）だけに限っています。テスト用の差し替え（`MUSE_API_BASE`、
  `MUSE_NOISE_BASE`）は `127.0.0.1` のときしか効きません。
- やめたいとき：Muse アプリでこのガジェットを外すか、`POST /k/<管理鍵>/unpair`、
  または `npx wrangler delete`。

## わかっていないこと（本物の Muse では未確認）

テストはすべて「にせ Muse」相手です。本物の Muse で次の点はまだ確かめていません：

- コマンドを1つも持たない（`commands_v2: {}`）登録を Muse が受け付けるか。
- `platform` は SDK の Linux 版と同じ `"linux"` を名乗っています。
- Cloudflare の中から長時間つないだときの接続維持（SDK の Linux 版は 20 秒ごとに ping を送りますが、
  Workers からは送れません。切れても次の会話で自動的につなぎ直します）。
- 無料プランでの Durable Object の CPU 時間・利用時間の上限との関係（目安は `npm run bench` の数値）。
