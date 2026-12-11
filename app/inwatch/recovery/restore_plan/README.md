# restore_plan: dry-run restore planner (write side)

This is item 5 of section 1 in the recovery plan. The tool builds the list of eMMC ranges that a future write tool, approved separately, may restore. It is **dry-run only**:

* It has no USB, serial, socket or subprocess code. It cannot open a device or send anything.
  It refuses input paths under `/dev/` and `/Volumes/`, and refuses to write output there.
* Its only outputs are a text table on stdout and, if you ask for one, a JSON plan file.
* Every address comes from **DT's own ACPT partition table**. The tool parses that table from **our own dump**
  at eMMC `0x10000`. It never takes addresses from an SDK template `firmware.xml`. It recognises those
  templates and refuses them.
* Every byte comes from **our own dump file**, after the dump is checked against its manifest
  (sha256 of the whole file plus a crc32 for each block).
* A plan contains exactly one kind of action, `restore_range_from_dump`. There is no erase-all step and no
  history-clear step, and the plan has no field that could carry one.

Standard library only (Python 3.9+). It does not need pyusb or pyserial.

## Files

| file | purpose |
|---|---|
| `restore_plan.py` | CLI with three subcommands: `plan`, `verify` and `list`. Also holds the planning logic. |
| `acpt.py` | ACPT parser and validator, DT's reference layout for fw 1.77.1, and fingerprints of the SDK templates |
| `manifest.py` | Dump manifest: format definition, writer and validator |
| `test_restore_plan.py` | stdlib `unittest` tests. Every dump is synthesised when the tests run. |

## Usage

```sh
PY=python3   # or ../../.venv/bin/python

# list partitions, gaps, dump coverage and scope class
$PY restore_plan.py list --manifest DUMP.manifest.json

# default plan (fw0_sys only), with optional cross-checks, writing JSON
$PY restore_plan.py plan --manifest DUMP.manifest.json [--dump DUMP.bin] \
    [--param param_raw.bin] [--expect-app app.bin] [--with-sdfs [--expect-sdfs sdfs.bin]] \
    [--json plan.json]

# irreplaceable regions need both flags
$PY restore_plan.py plan --manifest M.json --allow-partition=fw0_rec --i-know-this-is-irreplaceable

# a future write tool must re-derive the plan and compare it before using it
$PY restore_plan.py verify --manifest DUMP.manifest.json --plan plan.json
# a plan that contains irreplaceable regions only verifies with the same flags given again
$PY restore_plan.py verify --manifest M.json --plan plan.json --allow-partition=fw0_rec --i-know-this-is-irreplaceable
```

The plan file's own `scope` never authorises an irreplaceable region: `verify` refuses
(`REFUSED_PARTITION`) unless every such partition is named again with `--allow-partition` together with
`--i-know-this-is-irreplaceable`. Option abbreviations are rejected (`--i` is not the acknowledgement).

Exit codes: `0` means OK. `2` means refused, with `REFUSED <CODE>: <reason>` on stderr. `1` means a usage error.

### Scope

| class | partitions | how to include |
|---|---|---|
| default | `fw0_sys` (0xd2000+0x2ee000) | always included |
| sdfs | `fw0_sdfs` (file_id 5, 0x3c0000+0x10000) | `--with-sdfs` |
| opt-in | `logbuf`, `evtbuf`, `coredump`, `sdfs_a`, `font`, `other_res`, `clock_res`, `power_vi`, `ring`, `sdfs_k`, `fw0_temp`, `runtimelog` | `--allow-partition=NAME` |
| irreplaceable | `nvram_factory`, `nvram_factory_rw`, `nvram_user`, `fw0_boot`, `fw1_boot`, `fw0_para`, `fw1_para`, `fw0_rec`, unlisted gaps `gap_0x00000000_0x00008000` and `gap_0x003f0000_0x00400000` | `--allow-partition=NAME` **and** `--i-know-this-is-irreplaceable` |

The opt-in class is an allow-list (`OPT_IN` in `restore_plan.py`): any name that is not default, sdfs or
opt-in is treated as irreplaceable. Input and output paths that are, or resolve through a symlink to,
something under `/dev` or `/Volumes` are refused, compared case-insensitively.

DT's ACPT stores names in 8 bytes, so they are truncated and not unique (three entries are named `fw0_sdfs` and two are named `nvram_fa`). The tool therefore gives each entry a canonical name based on `(file_id, mirror_id)`, and all scope decisions use that name.

### Checks performed (in order)

1. Input paths: each input must be a regular file and must not be under `/dev/` or `/Volumes/`. XML inputs (dump, manifest, param) are refused with `TEMPLATE_TABLE`.
2. The manifest must use format `muse-emmc-dump-manifest` v1. The image size and sha256 must match. Each block crc32 must match. Each range needs `read_passes >= 2` with `passes_identical: true`, because the loader's `rs` ignores read errors. Ranges must be 512-byte aligned, must lie inside the file, and must not overlap in file space or in eMMC space.
3. ACPT at eMMC `0x10000`: magic, entry size 24, count 1..30, plausible table size, CRC = `zlib.crc32(table[0:size-4])`, and empty unused slots.
4. SDK template fingerprint. Any entry placed where the bootemmc or ext_nor template puts it, and not where DT puts it, is refused (`TEMPLATE_TABLE`). Add more templates with `--template-xml`. Those files are parsed by regex and used for fingerprinting only.
5. Geometry: storage_id = 1 (SD/eMMC), 512-byte alignment, no 32-bit wrap, an optional `--emmc-size` limit, no overlaps, unique names, and raw names consistent with file_id.
6. The table must equal DT's recorded fw 1.77.1 layout exactly (22 entries, CRC 0x6250FCAA). Otherwise the tool refuses with `LAYOUT_MISMATCH`. Change `DT_REFERENCE_LAYOUT` only after a review.
7. If `fw1_para` (0x18000) holds a valid ACPT, its entries must be identical. If `--param` is given, its ACPT bytes must be identical to the dump's.
8. Scope resolution and refusals (see the scope table above).
9. Each planned span must lie inside a single dump range. The tool computes sha256 and crc32 of those dump bytes and records the source file and offset.
10. `fw0_sys` must be a valid ACTH image: header sum, data sum, and data_size != 0.
11. Optional inverse checks: `--expect-app` and `--expect-sdfs`. The partition region must start with exactly the given file. The tool also reports the state of the rest of the partition.
12. An independent re-check makes sure each entry matches its ACPT entry or gap, its source bytes and the allowed action. Then the plan's `plan_sha256` is computed.

## Dump manifest format (v1)

The read-only dumper should write this format. `recovery/adfu_ro` did not exist when this tool was written, so the format is defined here (see `manifest.py`, `make_manifest()`).

```json
{
  "format": "muse-emmc-dump-manifest",
  "format_version": 1,
  "image_file": "emmc_0x0_0x480000.bin",
  "image_size": 4718592,
  "image_sha256": "<64 hex>",
  "block_size": 16384,
  "ranges": [
    {"emmc_address": 0, "length": 4718592, "file_offset": 0,
     "read_passes": 2, "passes_identical": true,
     "block_crc32": ["1a2b3c4d", "..."]}
  ],
  "source": {"tool": "...", "storage": "emmc", "is_sub": 1, "board": "A5S27GLY", "fw_version": "1.77.1",
             "created_utc": "..."}
}
```

* Addresses are eMMC user-area **byte** addresses, as the leopard loader's `rs` reads them.
* `block_crc32` holds the zlib crc32 of each `block_size` chunk of the range, as 8 lowercase hex digits. The last chunk may be short.
* `image_file` is resolved next to the manifest unless `--dump` is given. Extra keys are ignored.
* `source` is informational only. Addresses are never taken from it.

## Plan JSON

The top-level keys are `plan_format` (`muse-restore-plan`), `plan_format_version` (1), `dry_run` (true), `dump`, `acpt`, `scope`, `entries`, `checks` and `plan_sha256`. Each entry has these fields: `action`, `partition`, `acpt_index`, `acpt_name`, `file_id`, `type`, `emmc_address`, `length`, `end`, `lba`, `sectors`, `sha256`, `crc32`, `source_file`, `source_offset` and `irreplaceable`.

## Tests

```sh
cd muse-app/inwatch/recovery/restore_plan
python3 -B -m unittest -v test_restore_plan
# optional cross-checks against real local files:
RESTORE_PLAN_PARAM_RAW=/path/to/param_raw.bin \
RESTORE_PLAN_SDK_XML_DIR=/path/to/dir/with/sdk/firmware.xml \
python3 -B -m unittest -v test_restore_plan
```

The tests cover:

* the default plan, `--with-sdfs`, and opt-in partitions;
* refusal of each irreplaceable partition and gap, and acceptance when both flags are given;
* an ACPT with a bad CRC or a missing ACPT;
* manifest failures: sha256 mismatch, block crc, read passes, bad format, out-of-range ranges and overlapping ranges;
* an uncovered span and split ranges;
* ACPT entries that overlap, go out of range, are misaligned or have the wrong storage;
* a layout mismatch and an fw1_para mismatch;
* `--param` cross-checks;
* SDK template tables in the dump, XML fed in as dump, manifest or param, and extra `--template-xml`;
* `--expect-app` and `--expect-sdfs`;
* an invalid ACTH;
* `verify` round trips and tamper detection;
* static checks: an import allowlist, and no command strings in the sources.

## Limitations / unproven

* Whether the eMMC address mapping is right (user area, byte addresses through `is` sub=1) is UNPROVEN until step G4 (PLAN section 2).
* The planner says nothing about how a writer would erase or write, and nothing about whether the write path works (G6).
* nvram is live data. A restore of nvram brings back only the state at dump time (PLAN section 6).
* The manifest format is defined here. The read-only dumper must emit it, or an adapter must convert to it.

---

## 日本語

`restore_plan` は、リカバリ計画（PLAN 1 章 5 項）の「書き戻し計画」を作るツールです。**ドライランだけ**を行います。

* USB、シリアル、ネットワークのコードは含みません。時計やデバイスには一切アクセスしません。
  `/dev/` や `/Volumes/` の下のパスは、入力にも出力にも使えません。
* 出力は 2 つだけです。標準出力に出す表と、指定したときに書き出す JSON の計画ファイルです。実際の書き込みは、別に承認を受けた書き込みツールの役目です。
* アドレスは、**自分で取ったダンプの eMMC 0x10000 にある DT の ACPT 区画表**からだけ取ります。この区画表には条件があります。CRC が合うこと、記録してある fw 1.77.1 の 22 エントリと完全に一致することです。
* SDK のテンプレート `firmware.xml` のアドレスは使いません。そのアドレスを持つ表や、XML ファイルそのものを渡されたときは、拒否します（`TEMPLATE_TABLE`）。
* 書き戻すデータは**自分で取ったダンプのファイル**からだけ取ります。その前に、マニフェストの sha256 とブロックごとの crc32 で検証します。読み出しは 2 回以上行い、結果が一致していることが条件です。
* 計画に入る操作は `restore_range_from_dump` だけです。全消去や履歴消去の手順は入りません。

### 範囲

* 既定では `fw0_sys` だけを対象にします。`--with-sdfs` を付けると `fw0_sdfs`（file_id 5）も加えます。
* `logbuf` などの通常の区画は `--allow-partition=名前` で加えます。
* 次の領域は、`--allow-partition=名前` と `--i-know-this-is-irreplaceable` の**両方**を付けたときだけ計画に入ります。それ以外のときは拒否します。
  * `nvram_factory`、`nvram_factory_rw`、`nvram_user`
  * `fw0_boot`、`fw1_boot`
  * `fw0_para`、`fw1_para`
  * `fw0_rec`
  * 区画表に載っていない隙間（`gap_...`）

### 使い方

```sh
python3 restore_plan.py list --manifest ダンプ.manifest.json
python3 restore_plan.py plan --manifest ダンプ.manifest.json --param param_raw.bin --expect-app app.bin --json plan.json
python3 restore_plan.py verify --manifest ダンプ.manifest.json --plan plan.json
```

取り返しのつかない領域を含む計画は、`verify` でも `--allow-partition=名前` と
`--i-know-this-is-irreplaceable` をもう一度付けないと通りません。計画ファイルに書かれた範囲だけでは許可になりません。
オプションの省略形（`--i` など）は受け付けません。

`--expect-app` を付けると、逆向きの確認をします。ダンプの `fw0_sys` 領域の先頭が、指定した在庫の `app.bin` と完全に一致するかを調べます。

### テスト

```sh
python3 -B -m unittest -v test_restore_plan
```

テストに使うダンプは、テストを実行するときに合成します。実機には触れません。

### 未証明の点

* eMMC のアドレスの対応が正しいかどうか。これは G4 で確かめるまで未証明です。
* 書き込みの経路が動くかどうか。これは G6 で確かめるまで未証明です。
* マニフェストの形式はこのツールで定めました。読み出し専用のダンパーは、この形式で出力する必要があります。
