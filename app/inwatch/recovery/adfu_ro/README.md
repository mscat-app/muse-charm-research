# adfu_ro: read-only ADFU eMMC dump tool (DT Ultra 4 Pro, ATS3085S "leopard")

Status: **offline only. Tested against the in-process mock, never against the watch.**
Implements recovery PLAN section 1 item 3. Static background: `research_private/recovery_2026-12-11/static2/loader_af.md`.

## What it does

1. Boot ROM stage (device `10d6:10d6` only): inquiry, writes the leopard loader `adfus_u.bin` into RAM at
   0x2ff70000 (4 KiB chunks), reads it back and compares, then runs it at 0x2ff70001.
2. Loader stage: USB handshake (16 x `c`, `r` info, open channel 8), `is` with **sub=1** (card/eMMC),
   `rs` storage reads in 0x4000-byte blocks, and finally **`af` sub=1** (the loader replies `AA 00 00 00`, waits
   230 ms and resets the chip through the watchdog). `af` sub=1 is always attempted, also after errors.
3. Every block is read at least twice. Because `rs` ignores card read errors and resends its previous buffer,
   a plain double read is not enough; the tool tracks the loader buffer and only accepts a block when two reads
   are identical **and** every 512-byte sector differed from the buffer content before at least one of those
   reads ("witnessed"). Neighbouring blocks act as decoys; for identical neighbours (erased areas) extra decoy
   reads are made at fixed read-only addresses (`constants.DEFAULT_DECOY_SEEDS`, inside fw0_boot/fw0_sys).
   Mismatches are re-read up to `--max-retries` times, then the dump aborts.
   **Read scope:** every `rs` (targets, decoys, re-sync probes) stays inside the approved step's window
   (G4 0x10000..0x18000, G5 0x0..0xd500000; a mock run uses the narrowest step window containing its range).
   Where no in-scope address can make a sector differ (for example uniform filler in the G4 window), the
   block is accepted only if two reads agree **and** at least one of its sectors was witnessed; the remaining
   sectors are listed as `unwitnessed_sectors` in the manifest (`fully_witnessed: false`) and reported by the
   verifier (WARN for uniform 0x00/0xFF filler, FAIL otherwise). Such sectors are never a restore source.
   **Re-sync:** after any interrupted USB transfer the tool drains and then proves the byte stream is aligned
   (two known sectors read back exactly) before trusting data again; without this, a late remainder of the
   interrupted reply could shift later reads into agreeing wrong data (reproduced in the mock).
4. Output: `<out>.partial` (exclusive create) is linked to `<out>` only after success; `<out>.manifest.json`
   holds per-block CRC32, whole-file sha256, statistics, decoy addresses, read scope, unwitnessed sectors and
   the verification result. Output paths under `/dev`, `/Volumes` or inside the source trees (`muse-app`,
   `muse-charm-research`, and this package's own tree) are refused.
5. Verification (also standalone, `verify`): ACPT at 0x10000 (CRC = zlib.crc32(tbl[0:0x2E4]), expected
   0x6250FCAA, configurable) and the table; ACTH header/data sums for fw0_boot 0x8000, fw1_boot 0x20000,
   fw0_rec 0x28000, fw0_sys 0xd2000; NVRS CRC-8 for the three nvram regions (key names on a fixed list are
   reported as present/absent, **values are never printed**); optional byte comparisons with `param_raw.bin`,
   a stock mbrec and the stock `app.bin`.

## What it can never do

* Build any storage write or erase packet, with ONE exception: step G6 (`canary.py`, see below) can write the
  bytes it has just read from the single allow-listed block 0xd480000+0x4000 back to that block. Erase stays
  impossible everywhere. The encoder (`wire.py`) accepts only `is` (sub=1), `rs`, `af`
  (sub=1) for the loader and inquiry / RAM write+read inside the loader RAM window / run at 0x2ff70001 for
  the ROM. Everything else raises `ForbiddenOpcode` before bytes exist. A unit test scans the package source
  for other loader opcode literals, their numeric forms and write/erase helper names.
  Independently, **every** byte string handed to a transport (real or mock) passes `wire.OutboundGuard`: in the
  ROM stage only CBWs that re-encode byte-for-byte with the whitelisted encoder (plus the exact data phase of
  an accepted RAM write), in the loader stage only 16 x `c`, `ack(0)` and `is`/`rs`/`af` packets that re-encode
  byte-for-byte. So even raw `transport.write()` calls cannot send `ws`/`es`/`R`/`d` or any other byte string.
* Send AT commands, open serial ports, write under `/dev` or `/Volumes`, overwrite an existing file, run
  diskutil/dd, install anything.
* Touch real USB unless `--real` **and** exactly one approval flag are given and the range is inside that
  step's scope (G4: 0x10000..0x18000; G5: 0x0..0xd500000). pyusb is imported lazily inside `UsbTransport`
  only; tests block the import entirely. Only VID:PID 10d6:10d6 is accepted, and only if exactly one is
  attached.
* Use any loader but the leopard `adfus_u.bin` (sha256
  `c17c6f67cd5b6a86ed2e5e96dbebe60384d185aa77e6447ddc47339a467580c5`, SP 0x2ff6fff0, VTOR 0x2ff70100).
  Lark loaders are refused by hash and by their SP literal.

## Known limits

* Corruption that is identical on two reads (for example a stuck bit in the device's buffer RAM) cannot be
  detected by re-reading; the ACPT/ACTH/NVRS checks and the stock comparisons cover part of it.
* Real-hardware behaviour is UNPROVEN: whether DT's mask ROM accepts the public loader, the IN packet size the
  host sees (64-byte short packets are handled), the endpoint numbers after the loader starts (0x02/0x81 as in
  actions-adfu), card init on DT's pins, and whether reopening the device from a new process works.
* After the loader starts, the watchdog is **disabled** (loader 0x2ff7244e) and there is no idle timeout.
  Unplugging USB or a host crash before `af` sub=1 leaves the watch hung until a PMU long press or battery drain.
* Partial-range dumps: verification skips checks for regions not in the file.
* The card read (0x2ff72d30) is a CMD18 multi-block read with DMA straight into the `rs` buffer. A failed read
  can therefore leave partly new or corrupted data, not only the previous buffer. Random corruption is caught by
  the identical-read rule; a deterministic partial failure (same cut point twice, with identical stale tails)
  or deterministic corruption is not.
* A G4 run (window 0x10000..0x18000) normally reports the filler sectors after the ACPT table as unwitnessed
  (WARN). The G4 criterion (the first 0x400 bytes equal `param_raw.bin`) is still meaningful because those
  sectors are witnessed against the filler.
* If the run CSW is lost or the loader handshake fails, the tool still tries the handshake again and then
  `af` sub=1. Whether a loader that never answers the handshake can be reached at all is UNPROVEN.

## Usage

All commands are run from `muse-app/inwatch/recovery`. Paths below are relative to that folder
(`../../..` is the project root).

```bash
# tests (stdlib only, mock only)
python3 -m unittest discover -s adfu_ro/tests -t .

# offline rehearsal against the mock (synthetic eMMC with DT layout)
python3 -m adfu_ro plan
python3 -m adfu_ro dump --loader ../../../research_private/recovery_2026-12-11/adfu/dl/leo_prebuilt/adfus_u.bin \
    --out /tmp/mock_dump.bin --mock-stale 0xd4000:2 --mock-packet-limit 64

# verify any dump file offline
python3 -m adfu_ro verify DUMP.bin --manifest DUMP.bin.manifest.json \
    --param-raw ../../../firmware/patched/work/stock/param_raw.bin \
    --stock-app ../../../firmware/patched/work/stock/app.bin
```

Exit codes: 0 ok, 2 refused (nothing sent), 3 dump failed (session ended with `af`), 4 **session not ended**
(read the printed instructions; do not unplug), 5 verification failed.

### G4 / G5 command lines: requires explicit user approval, NOT RUN YET

Preconditions (PLAN section 2): G3 done and understood; battery > 60 %, charger connected; 1.4a answered
(`static2/loader_af.md`). The tool polls for 10d6:10d6 (`--wait`); the ADFU entry itself (for example the
separate `host/` tooling sending `AT+WRX=adfu` on the CDC port) is a separate, separately approved step and is
not done by this tool. Start the tool first, then trigger ADFU, so the ROM sees a host within its ~8-11 s.

```bash
mkdir -p ../../../research_private/recovery_2026-12-11/dumps

# G4 - requires explicit user approval, not run yet
python3 -m adfu_ro dump --real --i-have-user-approval-for-G4 --wait 30 \
    --loader ../../../research_private/recovery_2026-12-11/adfu/dl/leo_prebuilt/adfus_u.bin \
    --start 0x10000 --length 0x8000 \
    --param-raw ../../../firmware/patched/work/stock/param_raw.bin \
    --out ../../../research_private/recovery_2026-12-11/dumps/g4_0x10000_0x8000.bin

# G5 - requires explicit user approval, not run yet
python3 -m adfu_ro dump --real --i-have-user-approval-for-G5 --wait 30 \
    --loader ../../../research_private/recovery_2026-12-11/adfu/dl/leo_prebuilt/adfus_u.bin \
    --start 0x0 --length 0x480000 \
    --param-raw ../../../firmware/patched/work/stock/param_raw.bin \
    --stock-app ../../../firmware/patched/work/stock/app.bin \
    --stock-mbrec ../../../research_private/recovery_2026-12-11/review-adfu/mbrec.dec \
    --out ../../../research_private/recovery_2026-12-11/dumps/g5_0x0_0x480000.bin

# Only if a run exits with code 4 (loader left running) - requires explicit user approval, not run yet
python3 -m adfu_ro end-session --real --i-have-user-approval-for-G5 --wait 5
```

Notes: G4 reads only inside 0x10000..0x18000 (decoys and probes included). The G4 `param_raw.bin` comparison covers the first 0x400 bytes (the file length). Whether fw0_boot on eMMC
equals the decompressed `mbrec.dec` is UNPROVEN, so that comparison is informational. The G5 dump contains
secrets (yzl_auth, link keys): keep it in `research_private`, make two offline copies, never publish.
Optional further G5 ranges (sdfs_k 0xcf00000+0x300000, fw0_temp 0xd200000+0x200000) are separate runs
with their own output files.

### G4R: fw0_para through the boot ROM's own card read (romstub): requires explicit user approval, NOT RUN YET

G4 showed that the public loader's `is` sub=1 cannot bring up this unit's eMMC (status AA 00 00 01). `romread`
reads the same range with the ROM's `p_brom_card_read`, through the 636-byte stub in `../romstub` (no loader is
uploaded in this session). Sequence: ROM inquiry (must be `00 'CADFUD(QA' 00`, else nothing is written) -> stub
to 0x2ff72000 + read-back -> PING (public-ROM signature, else no READ) -> READ sectors 0x80..0xc0 twice in two
stub runs (buffer poisoned per run) -> byte compare -> stub RESET (WD_CTL = 0x5f, watchdog reset), sent from a
finally block. Guard profile `romstub`: ROM CBWs only; RAM write only 0x2ff72000..0x2ff72848 and only the pinned
stub image (`constants.ROMSTUB_SHA256`) or a valid parameter block; RAM read also 0x2ff73000..0x2ff7d000; run
only 0x2ff72001; READ only inside the requested sectors. Range hard limit 0x10000..0x18000 (= fw0_para only;
fw1_para is 0x18000..0x20000 and not in this step).

```bash
# ADFU entry as in G3/G4 (host/: armed adfu_wait.py, then at_safe.py sends the ADFU command), then:
../.venv/bin/python -E -s -m adfu_ro romread --real --i-have-user-approval-for-G4R --wait 30 \
    --param-raw ../../../firmware/patched/work/stock/param_raw.bin \
    --out ../../../research_private/recovery_2026-12-11/g4/g4r_para_0x10000.bin
```

Exit codes as above; 4 means the RESET was not sent or 10d6:10d6 stayed listed: follow the printed text (do not
unplug; if the ROM still answers, `roundtrip` (G3) is the proven exit; else power-key long press or battery
drain). Offline rehearsal: `tests/test_romread.py` runs the whole command against the emulated ROM.

### G6: write-path canary (`canary`): requires explicit user approval, NOT RUN YET

Static basis: `research_private/recovery_2026-12-11/static3/g6_write_path.md`. One fixed block, **0xd480000+0x4000**
(middle of runtimelog, a log area); there is no option to choose another address. Sequence: loader (dt-emmc patch
required) -> `is` sub=1 -> witnessed read of the block (no unwitnessed sector allowed, decoys only in 0x0..0xd500000)
-> original saved to `<out>` (mode 600, exclusive) + `<out>.manifest.json` BEFORE any write -> the SAME bytes written
back (`ws`, data in 64-byte transfers) -> 1 s settle -> **witnessed** read-back (after `ws` the loader buffer already
holds the written bytes, so a failed read would look like success) -> on a verified mismatch at most 2 rewrites of the
original -> `af` sub=1 from a finally path -> `<out>.result.json`. Guard profile `g6`: the write command only for the
allow-listed address/length, only after `is` and two identical reads of the block, only with a data phase
byte-identical to those bytes (checked whole before sending and per transfer), at most 3 writes; payloads with a
loader command code at a 16-aligned offset are refused (a cut-short data phase would be parsed as commands); `rs`
only inside 0x0..0xd500000; `es` always refused. G3/G4/G5 sessions keep refusing every write.
Exit codes: 0 verified, 2 refused, 3 not written, 4 session not ended, 6 a write was sent and the block is not
verified equal (restore source: `<out>`; follow the printed text, do not unplug).
Limit: writing identical bytes proves the protocol and that the block is undamaged, not that the card stored them.

```bash
# offline rehearsal (mock): python3 -m adfu_ro canary --loader <adfus_u.bin> --loader-patch dt-emmc --out /tmp/c.bin
# ADFU entry as in G4/G5 (host/ tooling), then - requires explicit user approval, not run yet:
../.venv/bin/python -E -s -m adfu_ro canary --real --i-have-user-approval-for-G6 --wait 30 \
    --loader ../../../research_private/recovery_2026-12-11/adfu/dl/leo_prebuilt/adfus_u.bin --loader-patch dt-emmc \
    --out ../../../research_private/recovery_2026-12-11/g6/g6_runtimelog_0xd480000.bin
```

## Files

`wire.py` encoders (whitelist) · `transport.py` Transport, read_exact, UsbTransport (lazy pyusb) ·
`mock.py` simulated ROM + loader + fake eMMC with fault injection and command log · `session.py` ROM and loader
clients, safe end · `dumper.py` witnessed double read, output files · `verify.py` checks · `formats.py`
ACPT/ACTH/NVRS · `fakeimage.py` synthetic fixtures · `safety.py` refusals · `romread.py` G4R session over ../romstub · `canary.py` G6 write-path canary (the only write-capable module) · `cli.py`.

---

## 日本語

**状態: オフライン専用。モックでのみテスト済み。実機では一度も動かしていない。**

### 何をするか
* ROM の ADFU (10d6:10d6 のみ) にリーダー (leopard 用 `adfus_u.bin`、sha256 固定) を RAM 0x2ff70000 に書き、
  読み戻して一致を確認してから 0x2ff70001 で起動する。
* リーダーに `is` sub=1 (eMMC) → `rs` (読み出しのみ) → 最後に必ず `af` sub=1 (ウォッチドッグでリセット) を送る。
  エラーで止まった場合も `af` sub=1 を試みる。
* `rs` はカードの読み出しエラーを無視して前回のバッファをそのまま返すため、各ブロックを 2 回以上読み、
  「2 回同じ内容」かつ「全セクタが直前のバッファ内容と違っていた読み出しで確認された」場合だけ採用する。
  不一致は `--max-retries` 回まで読み直し、それでも駄目なら中止する。
* 出力は新規ファイルのみ (既存ファイル、/dev、/Volumes は拒否)。マニフェスト JSON にブロックごとの CRC32 と
  全体の sha256 を記録する。
* 検証: ACPT (0x10000、CRC 0x6250FCAA)、fw0_boot / fw1_boot / fw0_rec / fw0_sys の ACTH チェックサム、
  nvram 3 領域の NVRS CRC-8 (秘密情報は「有/無」だけ表示し、値は表示しない)、param_raw.bin・stock mbrec・
  stock app.bin との比較。

### 絶対にしないこと
* 書き込み・消去のパケットを作ること (エンコーダは is/rs/af と ROM の 4 操作しか受け付けない。テストで
  ソースを走査して確認している)。
* AT コマンド送信、シリアルポート、/dev や /Volumes への書き込み、既存ファイルの上書き、diskutil/dd、
  パッケージのインストール。
* `--real` と承認フラグ (`--i-have-user-approval-for-G4` または `-G5`) の両方がない限り USB に触れること。
  範囲も各ステップの範囲内に制限される。ダミー読み出し (デコイ) や再同期の確認読み出しも含め、すべての `rs` は
  承認されたステップの範囲 (G4: 0x10000..0x18000、G5: 0x0..0xd500000) の外に出ない。
* ホワイトリスト外のバイト列を送ること。エンコーダとは別に、送信直前の全データを `OutboundGuard` が検査し、
  ROM 段階では許可された CBW (と直前の RAM 書き込みの正確な長さのデータ)、リーダー段階では 16 x `c`、ack(0)、
  is/rs/af だけを通す。
* ダンプを `muse-app` / `muse-charm-research` などソースツリーの中に書くこと (拒否される)。

### 注意
* リーダー起動後はウォッチドッグが無効でアイドルタイムアウトもない。`af` sub=1 の前に USB を抜くと、
  時計は PMU 長押しかバッテリー切れまで止まったままになる (推定)。終了コード 4 が出たら抜かずに
  `end-session` を (承認を得てから) 実行する。
* 実機での挙動 (ROM がこのリーダーを受け付けるか、USB パケットサイズ、エンドポイント番号、eMMC 初期化)
  は未証明。
* 範囲内のどのアドレスを読んでも違う内容にできないセクタ (G4 範囲の後半の埋め草など) は「未確認
  (unwitnessed)」としてマニフェストに記録され、検証で WARN (0x00/0xFF の一様な内容) か FAIL になる。
  未確認セクタは復元元に使わないこと。G4 の判定 (先頭 0x400 バイトが param_raw.bin と一致) は有効。
* USB 転送が途中で切れたあとは、読み戻し内容が既知の 2 セクタで「ずれていない」ことを確認してから再開する。
* カード読み出しは DMA で直接バッファに入るため、失敗時に「古い内容」ではなく「一部だけ新しい/壊れた内容」が
  残ることがある。ランダムな破損は 2 回一致の条件で検出できるが、毎回同じ壊れ方をする場合は検出できない。

### G4 / G5 のコマンド
上の英語セクションのコマンドをそのまま使う。**どちらもユーザーの明示的な承認が必要で、まだ実行していない。**
G5 のダンプには秘密情報が含まれるので `research_private` 以外に置かず、公開しないこと。

### G6（書き込み経路のカナリア）
固定の 1 ブロック 0xd480000+0x4000（runtimelog の中央、ログ領域）だけを対象にする。読み出し（確認付き）→
元のバイト列を書き込み前に保存 → **同じバイト列を同じ場所に**書き戻す → 1 秒待つ → 確認付きで読み戻して比較 →
不一致なら元のバイト列を最大 2 回書き直す → 必ず `af` sub=1。消去 (`es`) は常に拒否。G3/G4/G5 では書き込みは
今まで通り一切送れない。同じ内容を書くので「カードに本当に書けたか」までは証明できない（プロトコルと
ブロックが壊れていないことの確認）。コマンドは上の英語セクションのとおり。**ユーザーの明示的な承認が必要で、
まだ実行していない。**

### G4R（ROM 自身のカード読み出しで fw0_para を読む）
G4 では公開ローダーの `is` sub=1 がこの個体の eMMC を初期化できなかった。`romread` はローダーを使わず、
`../romstub` の小さなスタブ経由で ROM の `p_brom_card_read` を呼び、0x10000..0x18000 を 2 回読んで比較し、
最後にスタブの RESET（WD_CTL = 0x5f）で通常起動に戻す。RESET は finally から必ず送る。
読み出し範囲は 0x10000..0x18000 に固定（fw0_para のみ。fw1_para は 0x18000..0x20000 で対象外）。
コマンドは上の英語セクションのとおり。**ユーザーの明示的な承認が必要で、まだ実行していない。**
