# 07. 時計の「AIボタン」と Siri・ショートカット（調べた結果）

**日本語** | [English](en/07_siri_ai_button.md)

## AIボタンの正体
- 時計の AI ボタンは、Bluetooth ヘッドセットとして iPhone に「音声アシスタントを起動して」と合図を送るだけ（イヤホンを長押しして Siri を呼ぶのと同じ仕組み）。
- 起動されるのは iOS が決める **Siri** で、時計側から差し替えることはできない。
- このとき時計は、マイクとスピーカー付きのヘッドセットとして使われる。

## Siri → ショートカット → Muse を試した
Muse アプリ（iPhone）がショートカットに出しているアクションは 7 つ：
`Open Muse` / `Camera` / `Create new chat` / `Dictate and send` / `Start a call` / `End call` / `Mute or unmute microphone`

| 試したこと | 結果 |
|---|---|
| `Start a call` | 「通話はまだ利用できません」（アカウントで未提供） |
| `Dictate and send` を Siri から（iPhone ロック中） | 「まずデバイスのロックを解除する必要があります」 |
| 同上（ロック解除中） | Muse アプリが前面に開くだけで、声の返事は返らない |

**結論**：Muse のアクションはどれも「アプリを画面に開く」もので、ロック中や手ぶらでは使えない。時計から Siri 経由で Muse と話す方法は、現時点では成り立たない。
→ Muse につなぐ本命は「Muse ガジェット」（`09_muse_gadget.md`）。

## メモ
- iPhoneミラーリング（Mac から iPhone を操作）は、iPhone がロックされているときだけつながる。ミラーリング中は iPhone のマイクを使えない。
