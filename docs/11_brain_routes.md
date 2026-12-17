# 11. 「頭だけ本物の Muse」にする道と、先人の挑戦

**日本語** | [English](en/11_brain_routes.md)

## 先人の挑戦（2026 年 12 月時点の調査）
**OS を丸ごと作り直して動かした人は、公開されている範囲ではいない。** ただし、同じチップ（ATS3085S）を使う DT NO.1 G1 などで、次のような挑戦はある。

| 何 | 内容 | 場所 |
|---|---|---|
| Actions 公式の Zephyr 時計 SDK | ATS3085S のボード設定・ブートローダー・OTA 作成ツール。Bluetooth・画面・音などは中身の見えない部品（.a）。Glyphix は 0.3.0（この時計は 0.4.x） | https://github.com/lvgl/lv_port_actions_technology |
| ファームウェアの分解・再梱包 | 暗号化なし、CRC32 のみと説明。GPS のバイナリ修正あり。Bluetooth での書き込みは「まだ動かない」。改造版が起動した報告はなし | https://github.com/purrrock/ATS3085S_firmware_packer |
| PurrLaunch | 木魚アプリになりすまして自作アプリを入れる（このプロジェクトと同じ方法） | https://github.com/purrrock/PurrLaunch |
| 実機の制限の記録 | 画面が消えると約 1 秒で JS が止まる。予約起動だけが生き返らせられる | https://github.com/purrrock/dtg1-glyphix-docs |
| 文字盤ツール | `_res` の分解、エディター | https://github.com/dipcore/unpack_clock_res |
| Glyphix 公式ドキュメント | `@system.*` の説明 | https://github.com/glyphix-os/web-docs |

この時計の OTA ファイル（ota_C191_D2_V1_77_1.bin）は、公式 SDK のツールが作る形式（AOTA）とそのまま一致した。ビルド時のフォルダ名に `ats3089-glyphix-dtno` があり、メーカー版の中身は公開されていない。
→ 公式 SDK から作り直すと、画面・タッチ・電源の部品情報が無く、Bluetooth は閉じた部品、壊れたときの復旧手段も無いため、**数か月規模で、文鎮化の危険が高い**。

## 時計のアプリにできること（1.77.1、ファームの文字列で確認）
- 使えるモジュールは 32 個（app, audiokit, battery, brightness, calendar, cipher, compass, device, exchange, fetch, file, geolocation, i18n, internal, invoke, launch, media, messageChannel, network, notification, package, path, prompt, request, router, rpc, schedule, server, storage, test, vibrate, vibrator）。
- **Bluetooth を JS から使う機能は無い**（エミュレーターにはあるが実機には無い）。→ 時計そのものを「Muse の Bluetooth ガジェット」にはできない。
- **WebSocket・TCP・TLS も無い**。インターネットへは `@system.fetch`（スマホの WearPro が代わりに通信、1〜4 秒、約 6 秒で打ち切り）と、音声の URL 再生（WearPro 経由で約 19 KB/秒）だけ。
- 暗号は AES（GCM なし）・SHA・HMAC まで。

## 「頭だけ本物の Muse」にする道（順位）
1. **無料のクラウド中継（例：Cloudflare Workers）**：時計 → fetch → 中継 → Muse のクラウド（Muse ガジェット SDK の「インターネットガジェット」方式）→ Muse 本人の声の MP3 → 時計で再生。Mac が要らず、外でも動く見込み。
   - 確認済み：中継側で使える暗号（WebCrypto）だけで、Muse の暗号手順（Noise_XX_25519_AESGCM_SHA256）が SDK の試験データと一致した。
   - 未確認：本番サーバーとの通信、時計の 6 秒打ち切りへの対策（「送る」と「受け取る」を分ける）、iPhone がロック中に WearPro が通信を中継し続けるか。
2. **家に置く常時稼働の小型 PC**（SDK 公式の Linux 版をそのまま使う）。
3. **Mac 中継**（いまの方式。Mac が必要）。
4. **時計を iPhone のヘッドセットとして使う**：時計は通話用 Bluetooth（HFP）に対応している。iPhone の Muse アプリの音声会話が時計から聞こえるかは未確認。ロック中には始められない。
5. **WearPro の中で動く小さなプログラム（`server.jsc`）を使う**：推測の段階。

できないこと：時計を Muse の Bluetooth ガジェットにする（ファームの改造が必要）、iPhone 上のスクリプトでロック中に中継する（iOS が止める）。

## 注意
- Muse の SDK トークン（`mgst_…`）は個人用。コードやリポジトリに書かず、中継サービスの「秘密の設定」に本人が入れる。
- クラウドに置くことが SDK の利用規約で認められるかは、使う前に読み直す。
- 中継には Muse から操作できるコマンドを登録しない。
