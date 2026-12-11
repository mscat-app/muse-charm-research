# romstub: read the boot eMMC with the boot ROM alone (no vendor loader)

Fallback for PLAN_en.md 1.4b. If the leopard loader `adfus_u.bin` misbehaves, the boot ROM's own
ADFU commands are enough to read the eMMC: upload this ~0.6 KB stub to SRAM, start it with the
ROM's run command, read the result back with the ROM's RAM-read command. The stub only calls the
ROM API `p_brom_card_read` (slot `[0x188+0xc]`, the same slot DT's mbrec uses), so it cannot write
storage.

**Status: offline only.** Built and emulated against the public leopard `brom.hex`; never run on
the watch. There is deliberately no real-USB backend in this folder. The real-USB path is
`python -m adfu_ro romread` (step G4R, `../adfu_ro/romread.py`): it reuses `host_session.RomStubReader`
over adfu_ro's guarded transport, pins this build's sha256 and needs `--real` plus
`--i-have-user-approval-for-G4R`. Running it is a PLAN section 2 step that needs the user's go-ahead.

## Files

| file | what |
|---|---|
| `romstub.h` | layout, parameter block, op/status codes (single source of truth) |
| `romstub.c` | the stub (C, freestanding Thumb-2, no libc, no bss) |
| `build.sh` | clang thumbv8m build, same flags as `fwpatch/build.sh`, links with `fwpatch/tools/minilink.py`; output in `build/` (own code only) |
| `layout.py` | Python mirror of `romstub.h` (checked against it by the tests) |
| `emu_romstub.py` | unicorn Cortex-M33: runs the ROM's real run-command parser and ADFU loop plus the stub, with a fake `card_read` |
| `host_session.py` | host protocol (upload, ping, read twice + CRC, leave) over an abstract link; `plan` prints a dry-run transfer list |
| `tests/test_romstub.py` | unit tests (layout, build, emulation, host end to end against the emulated ROM, guards, static safety) |

## Memory use (SRAM)

| range | use |
|---|---|
| `0x2ff72000..0x2ff72800` | stub code (entry `0x2ff72001`; 636 bytes, sha256 `7bda19a8...`) |
| `0x2ff72800..0x2ff72848` | parameter/result block |
| `0x2ff73000..0x2ff7d000` | sector buffer, 80 sectors (40 KiB) |

All of it is inside the area the vendor loader occupies when it is uploaded the normal way
(`0x2ff70000..0x2ff7df64`) and above DT's mbrec image (`0x2ff70000..0x2ff71600`), so a ROM
timeout return into mbrec never runs our bytes. ROM data (`0x2ff60000..~0x2ff64b10`, highest RAM
constant in the ROM is `0x2ff64b00`), the BROM stack (top `0x2ff6fff0`) and mbrec's stack/bss (`0x2ff67ff0` / `0x2ff68000..0x2ff6855c`) are not
touched.

## Protocol (ROM commands only)

1. `0xCD/0x13` write the stub to `0x2ff72000`, `0xCD/0x93` read it back and compare.
2. PING: write the parameter block (`op=3`), `0xCD/0x20` run `0x2ff72001`, read the block. The
   host requires `entry_lr == 0x19f3`, `api_ptr == 0x1a91`, run flag seen `0xff` and cleared; that
   is the public-ROM signature. READ is refused otherwise.
3. READ (`op=1`, `lba`, `count <= 80`, `chunk` sectors per `card_read`, default 16): run, read
   the block (`status`, `done_seq`, `crc32`, ...), read `count*512` bytes from the buffer, check
   zlib CRC-32. Every block is read twice in separate runs and compared. Before each READ the stub fills
   the part of the buffer it uses with `0x5afe0000 ^ seq` (stub 1.1); a sector still holding that pattern
   was not written by `card_read` and is rejected, and the two reads cannot agree on stale bytes.
   If the first result read was served before the stub ran (done_seq still 0), the host reads again.
4. Leave: `op=2` makes the stub write `WD_CTL = 0x5f` (the value the ROM and the app's
   `sys_pm_reboot` use): watchdog reset, then a normal boot.

The stub masks interrupts while it works (the ROM's RAM-read handler and `card_read` use the same
DMA channel), so the host's next RAM read is answered only when the stub has finished.

## Run the tests

```
cd inwatch/recovery/romstub
./build.sh
../../.venv/bin/python -I emu_romstub.py          # 31 PASS lines expected
../../.venv/bin/python -I tests/test_romstub.py -v  # 16 tests
python3 -I host_session.py plan --lba 0x80 --count 0x60
```

`emu_romstub.py --brom PATH` takes the converted public `brom.hex`; by default it looks in
`research_private/recovery_2026-12-11/adfu/brom.bin` relative to the project root. Nothing is copied
into this folder.

## Open points (see static2/rom_stub.md)

* Mask ROM identity with the public `brom.hex` is INFERRED; PING checks it on the device first.
* Card state: the stub assumes the card was initialised by the ROM's card boot and is still in
  transfer state (true when ADFU is entered through mbrec, INFERRED). If ADFU was entered from the
  ROM itself after a failed card boot, `card_read` is expected to fail cleanly (status 3).
* `[0x2ff60aa8]` is written (0x40) by the ROM SET_CONFIGURATION handler at 0x5a90; while it is non-zero the ROM 11 s timeout (0x1814) is off. A host that has configured the device keeps the ROM in ADFU.
* Watchdog period for `WD_CTL = 0x1d` is unknown; the stub feeds it before every `card_read` call
  and every 8 KiB of CRC.

---

## 日本語

### これは何か
ベンダーのローダー `adfus_u.bin` を使わずに、ブート ROM の ADFU 機能だけで eMMC を読み出すための小さなスタブ（約 0.6 KB）です。PLAN_en.md 1.4b の予備手段です。
スタブが呼ぶのは ROM の `p_brom_card_read`（`[0x188+0xc]`。DT の mbrec と同じ API）だけなので、ストレージへの書き込みはできません。

### 状態
**オフラインのみ。** 公開されている leopard の `brom.hex` を unicorn で動かして検証しただけで、実機では一度も動かしていません。
このフォルダには実機用の USB 接続コードを入れていません。実機用の経路は `python -m adfu_ro romread`（手順 G4R）で、
`--real` と `--i-have-user-approval-for-G4R` が必要です。実機で使うのは PLAN 2 章の手順で、ユーザーの明示的な許可が必要です。

### 手順（ROM のコマンドだけを使う）
1. `0xCD/0x13` でスタブを `0x2ff72000` に書き込み、`0xCD/0x93` で読み戻して照合する。
2. PING（op=3）を実行し、戻り先 LR が `0x19f3`、API ポインタが `0x1a91` であることを確かめる。これで公開 ROM と同じ ROM だと判断する。一致しなければ READ は拒否する。
3. READ（op=1、1 回 80 セクタまで）を実行し、結果ブロックとバッファを読み出して CRC-32 を照合する。各ブロックは別々の実行で 2 回読み、両者を比較する。
4. 終了時は op=2 を実行する。スタブが `WD_CTL = 0x5f` を書き込み、ウォッチドッグリセットで通常起動に戻る。

### テストの実行
```
cd inwatch/recovery/romstub
./build.sh
../../.venv/bin/python -I emu_romstub.py
../../.venv/bin/python -I tests/test_romstub.py -v
```

### 未確定の点
* 実機のマスク ROM が公開 `brom.hex` と同一であることは推定です（PING で最初に確認します）。
* mbrec 経由で ADFU に入った場合は、カードが初期化済みのままであるという前提に立っています（推定）。
* `[0x2ff60aa8]` は ROM の SET_CONFIGURATION 処理（0x5a90）で 0x40 が書き込まれ、0 でない間は 11 秒タイムアウトが働きません（確認済み）。
* `WD_CTL = 0x1d` のときのウォッチドッグ周期は分かっていません。
