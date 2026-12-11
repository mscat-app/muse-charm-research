# Recovery host scripts (PLAN section 1 item 6)

Host-side helpers for the ADFU recovery work on the DT Ultra 4 Pro (ATS3085S "leopard").
**None of them has been run against the watch.** They were written and tested offline with
fakes only. The plan is `research_private/recovery_2026-12-11/PLAN_en.md`: read it before
using anything here. Running anything with `--real` is step G3 or later and needs the user's
explicit go-ahead.

| file | what it does | touches the watch? |
|---|---|---|
| `adfu_wait.py` | Passive waiter. Polls `ioreg -p IOUSB -l -w0` about every 50 ms for ROM ADFU `10d6:10d6`, the app CDC device `10d6:b00a` and MSC `10d6:b00b`. Writes a JSON log with timestamps and a lock + heartbeat file while it runs. | No. It only reads the I/O Registry, so it is safe to run at any time. |
| `at_safe.py` | The **only** AT sender. It has a frozen allow-list of 5 exact strings. Dry run by default. | Only with `--real`. |
| `adfu_on_cdc.py` | For crash loops. It waits for `10d6:b00a` to appear, then sends `AT+WRX=adfu` at once, using the frame from `at_safe.py`. Dry run by default. | Only with `--real` and the G3 gates. |
| `g3_roundtrip.sh` | G3 runbook: waiter, then the adfu send, then wait, then a summary. Dry run by default. | Only with `--real --i-have-user-approval-for-G3` and typing `G3` at the prompt. |
| `usb_ioreg.py` | ioreg parser, the real source and a fake sequence source. | No. |
| `serial_io.py` | Serial backends for the real path: pyserial if installed, otherwise stdlib termios. | Only when the real path opens a port. |

Requirements: macOS, system `python3` (3.9+), standard library only. pyserial is optional. If it
is not installed (it is not, today), the stdlib termios backend is used.

## The allow-list and why exact matching matters

`at_safe.py` will only ever emit these frames. The wire format is the same as
`tools/watch_at.py`: the ASCII string followed by bytes `00 64 00 61`.

```
AT+WRX=always     41 54 2b 57 52 58 3d 61 6c 77 61 79 73 00 64 00 61
AT+WRX=mass       ...
AT+WRX=realUpan   ...
AT+WRX=saveMenu   ...
AT+WRX=adfu       41 54 2b 57 52 58 3d 61 64 66 75 00 64 00 61   (G3 gated)
```

(`python3 at_safe.py --list` prints all of them.)

The firmware AT dispatcher (`handle_command` at 0x100acef8) matches by **prefix**. For each
of the 34 table entries in order it does `strncmp(input, entry, strlen(entry))` and takes the
first hit. It never checks that the input *ends* where the entry ends. So:

* `AT+WRX=massX`, `AT+WRX=mass,anything` and `AT+WRX=mass ` all select `mass`. In general,
  trailing bytes are handed to the handler as arguments.
* For `nvram` this is dangerous. `AT+WRX=nvram` and `AT+WRX=nvram,` (empty name) are prefixes
  of `BT_MAC`. They enter the factory-write branch and can delete or overwrite BT_MAC, and the
  watch then invents a new random MAC (PLAN 0.7). Any `nvram` prefix variant is therefore a
  destructive command, not a typo.
* `partUpan` / `mergeUpan` reformat the FAT partitions. `dump` crashes the watch on purpose.
  `jtag` takes over pins at runtime.

Because of this, `at_safe.py` accepts only the exact full strings. A command is refused if it
has extra characters, whitespace, a different case, a `,`, control characters, or Unicode
lookalikes. It also rejects non-`str` types and `str` subclasses. Only `guarded_write()`
writes to a port, and it writes only one of the 5 pre-computed frames. A test also confirms
that each allowed name, matched against the 34-entry firmware table in table order, lands on
its own entry (no earlier entry is a prefix of it).

## Gates for `AT+WRX=adfu`

`at_safe.py` and `adfu_on_cdc.py` refuse `AT+WRX=adfu`, in dry run as well, unless all of
these hold:

1. `--i-have-user-approval-for-G3` is given. Abbreviated options are rejected.
2. An `adfu_wait.py` is running and **armed**:
   * it holds the lock `run/adfu_wait.lock`;
   * its heartbeat `run/adfu_wait.heartbeat.json` is less than 2 s old;
   * its pid is alive and is the pid written in the lock file by the lock holder;
   * the heartbeat and deadline times are finite JSON numbers (NaN, infinity, strings are refused);
   * its state is `armed`: ioreg polling works and ADFU has not been seen yet;
   * at least 20 s remain before its timeout.

   With `--real`, the waiter must also watch the real `ioreg` source and not a fake one or a
   virtual clock.
3. With `--real`: ioreg shows exactly one `10d6:b00a`, no ADFU and no MSC device, and there is
   exactly one `/dev/cu.usbmodem*` port (or an explicit `--port` matching that pattern). The
   waiter check runs again just before the port is opened.

Once the waiter has seen ADFU it is no longer armed, so a second adfu send is refused.
`adfu_on_cdc.py` sends at most `--max-attempts` (1..10, default 3) frames in total, successful ones
included, and never sends again after a write that failed midway (a retry could put two frames back to
back on the wire). Serial `flush()` polls the kernel output queue (TIOCOUTQ) with a 2 s bound instead
of calling `tcdrain()`, which blocks while holding the Python 3.9 GIL.

## Usage

```sh
cd inwatch/recovery/host
python3 adfu_wait.py --status                 # read-only snapshot of Actions devices
python3 adfu_wait.py --timeout 90             # passive watch, log in logs/
python3 adfu_wait.py --summarize logs/<file>.json
python3 at_safe.py --list
python3 at_safe.py AT+WRX=always              # dry run: prints the frame only
python3 at_safe.py --check-waiter --real
./g3_roundtrip.sh                             # dry run: prints the G3 steps
python3 adfu_on_cdc.py --i-have-user-approval-for-G3 --fake-ioreg tests/fixtures/crashloop.ioreg
```

Waiter exit codes:

| code | meaning |
|---|---|
| 0 | round trip seen: ADFU appeared, then disappeared, then the app device came back |
| 2 | ADFU never seen |
| 3 | ADFU still present at the timeout |
| 4 | ADFU appeared and disappeared, but the app device did not come back |
| 5 | setup problem, e.g. another waiter is already running |
| 130 | interrupted |

The waiter is passive. It never opens the ADFU device. A disappearance while nothing talks to
the ROM is *consistent with* the ROM's no-host timeout exit (~8.25-11 s, INFERRED), but the
waiter cannot observe the mechanism.

`--fake-ioreg FILE` (repeatable) replays snapshots instead of running ioreg, on a virtual clock
unless `--fake-realtime` is given. File format: snapshots are separated by `#--- xN` (repeat N
polls) or `#--- fail xN` (N failed polls). `tests/ioreg_synth.py` regenerates the synthesised
fixtures.

## Tests

```sh
cd inwatch/recovery/host
python3 -m unittest discover -s tests -t tests -v
```

The tests use stdlib unittest only and never touch hardware:

* fake ports and fake ioreg sources;
* a lock + heartbeat fake waiter;
* an `os.openpty()` pair, used by file descriptor, for the termios backend;
* a recorder script in place of python for `g3_roundtrip.sh`;
* static checks over the sources: no forbidden AT names in any literal or comment, every
  `WRX=` mention is on the allow-list, no USB library imports, no disk tools, no personal
  paths, and only `guarded_write` writes to a port.

## Open points / UNPROVEN

* No script has been run with real hardware. The real serial path (termios backend: raw mode,
  DTR/RTS via `TIOCMBIS`) has only been checked on a pty.
* At 50 ms polling the effective resolution is set by how long `ioreg` takes to run.
  `max_poll_gap_s` in the log records it.
* Whether macOS enumerating `10d6:10d6` counts as a "host session" for the ROM is unknown. The
  plan expects a timeout exit when no tool talks to it.
* Port and device matching assumes a single Actions device and a single `cu.usbmodem*` port.
  Nothing correlates the port name with the ioreg locationID.

---

## 日本語

DT Ultra 4 Pro の ADFU 復旧作業 (PLAN 1 章 6 項) のためのホスト側スクリプトです。**時計に対してはまだ一度も実行していません。** テストはすべてフェイクを使ってオフラインで行いました。`--real` を付けた実行は G3 以降の手順にあたり、ユーザーの明示的な許可が必要です。

* `adfu_wait.py`: 受け身の監視ツールです。`ioreg` を約 50 ms ごとに読み、ADFU `10d6:10d6` の出現と消滅、そのあと `10d6:b00a` / `b00b` が戻るか (通常起動) を時刻付きで JSON に記録します。デバイスは開かず読むだけなので、いつ実行しても安全です。実行中はロックファイルとハートビートファイルを書きます。
* `at_safe.py`: 復旧作業で使う**唯一の** AT 送信ツールです。送れるのは `AT+WRX=always` / `mass` / `realUpan` / `saveMenu` / `adfu` の 5 つの文字列だけで、完全一致しか受け付けません。前方一致、空白、大文字小文字の違い、`,`、Unicode の似た文字はすべて拒否します。既定はドライランで、`--real` を付けたときだけポートを開きます。
* `adfu`: `--i-have-user-approval-for-G3` の指定と、監視ツールが「armed」状態で動いていることの両方が必要です。armed とは、ロックを保持し、ハートビートが新しく、まだ ADFU を見ておらず、残り時間が 20 秒以上ある状態を指します。
* `adfu`: さらに、ハートビートの pid がロックファイルに書かれた保持者の pid と一致すること、時刻の値が有限の数値であること (NaN、無限大、文字列は拒否) も確認します。
* `adfu_on_cdc.py`: クラッシュループ用です。CDC (`10d6:b00a`) が現れた瞬間に `AT+WRX=adfu` を送ります。ゲートは上と同じで、既定はドライランです。送信回数は成功したものも含めて合計 `--max-attempts` 回 (1〜10、既定 3) までです。書き込みが途中で失敗したときは、フレームが続けて並ばないように、それ以降は一切送りません。
* シリアルの `flush()` は `tcdrain()` を使いません。Python 3.9 の `tcdrain()` は GIL を持ったまま止まるためです。代わりに出力キューの残量 (TIOCOUTQ) を最大 2 秒まで調べます。
* `g3_roundtrip.sh`: G3 の手順書スクリプトです。既定ではドライランで手順を表示するだけです。実際に実行するには `--real --i-have-user-approval-for-G3` を付け、プロンプトで `G3` と入力します。

**完全一致にこだわる理由:** ファームウェアは AT コマンドを前方一致で判定します (`strncmp(入力, 表の項目, strlen(項目))`)。そのため `AT+WRX=mass` のうしろに付いた余計な文字は、そのまま引数として渡ります。特に `nvram` は、空の名前 (`AT+WRX=nvram` や `AT+WRX=nvram,`) でも `BT_MAC` の前方一致として扱われます。その結果 BT_MAC の削除や上書きの分岐に入り、時計は新しいランダムな MAC を作ってしまいます。`partUpan` / `mergeUpan` / `dump` / `jtag` なども破壊的です。このためこちら側では、完全一致の 5 つの文字列以外は一切送りません。

テストの実行: `python3 -m unittest discover -s tests -t tests -v` (標準ライブラリのみで動き、実機には触れません)。
