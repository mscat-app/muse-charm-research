# Third-party notices / 第三者のファイルについて

Most of this repository is our own work (code: MIT, see [LICENSE](LICENSE); documents: CC BY 4.0,
see [LICENSE-docs.md](LICENSE-docs.md)). The exceptions are listed here.

このリポジトリのほとんどは自作です。例外をここにまとめます。

## Muse Gadgets SDK (Meta), Apache License 2.0

- Source: https://github.com/facebookincubator/muse-gadget-sdk
- Copyright (c) Meta Platforms, Inc. and affiliates.
- License: Apache License, Version 2.0. Full text: [LICENSE-APACHE-2.0](LICENSE-APACHE-2.0).
  The SDK ships no NOTICE file.

### Modified files (ported to JavaScript, adapted, or partly followed, for this project)

Each of these files starts with the SDK's copyright line and a note that it was modified
(after the `#!` line where there is one).
They are under the Apache License 2.0, not MIT.

| file | ported from (SDK) |
|---|---|
| `app/cloud/src/noise.js` | `linux/src/musegadget/noise/` (`_proto.py`, `noise_xx.py`, `framing.py`, `envelope.py`, `transport.py`) |
| `app/cloud/src/link.js` | `linux/src/musegadget/link_client.py` |
| `app/cloud/src/muse_turn.js` | `linux/src/musegadget/muse_turn.py`, `service.py` |
| `app/cloud/src/converse.js` | `linux/src/musegadget/service.py` (`send_and_wait`) |
| `app/cloud/src/muse_api.js` | `linux/src/musegadget/muse_api.py`, `service.py` (`fetch_vms_with_status`, `select_vm`, `refresh_device_token`) |
| `app/cloud/src/net.js` | the rules for token-carrying requests in `linux/src/musegadget/muse_api.py`, `server_hosts.py`, `link_client.py` |
| `app/inwatch/js/src/noise.js` | `linux/src/musegadget/noise/noise_xx.py` |
| `app/inwatch/js/src/transport.js` | `linux/src/musegadget/noise/transport.py` |
| `app/inwatch/js/src/envelope.js` | `linux/src/musegadget/noise/envelope.py` |
| `app/inwatch/js/src/framing.js` | `linux/src/musegadget/noise/framing.py` |
| `app/inwatch/js/src/proto.js` | `linux/src/musegadget/noise/_proto.py` |
| `app/inwatch/js/src/link.js` | `linux/src/musegadget/link_client.py` |
| `app/inwatch/js/src/muse_turn.js` | `linux/src/musegadget/muse_turn.py`, `service.py` |
| `app/inwatch/js/src/converse.js` | the same as `app/cloud/src/converse.js` (a copy with one change) |
| `app/inwatch/js/src/muse_api.js` | `linux/src/musegadget/muse_api.py`, `service.py` (`_jittered`, `wake_vm`) |
| `app/inwatch/js/src/muse_direct.js` | parts only: `linux/src/musegadget/service.py` (`_maybe_refresh` and the token refresh around it) |
| `app/inwatch/js/src/voice_call.js` | the parts of `linux/src/musegadget/voice_call.py` and `esp32/components/muse/muse_voice_call_core.c`, `muse_voice_call.cpp` that one spoken question needs |
| `app/cloud/test/unit/muse_turn.test.mjs` | `linux/tests/test_muse_turn.py`, `test_send_and_wait.py` |
| `app/inwatch/js/test/unit/muse_turn.test.mjs` | the same tests (a copy of the file above) |
| `app/gadget/mac_setup/mac_pair.py` | `main()` is adapted from `pair()` in `linux/src/musegadget/pair.py` (Python, the BlueZ part replaced) |
| `app/gadget/mac_setup/relay_pair.py` | `main()` is adapted from `pair()` in `linux/src/musegadget/pair.py` (Python) |
| `app/cloud/test/fake_muse.py` | parts only (Python, not ported): `handshake()`, `send_frame()` and the receive loop of the fake server follow the fake server in `linux/tests/test_link_client.py` |
| `app/inwatch/js/test/e2e/fake_muse.py` | the same parts (a copy of the file above, with a `--host` option and a timing log) |

The bundle built from these files (`inwatch/js/dist/`, not in this repository) carries the same notice.

### Unmodified copy

- `app/inwatch/js/test/vectors/device_handshake_transcript_v1.json`: a byte-for-byte copy of the SDK's
  `esp32/tests/vectors/device_handshake_transcript_v1.json` (test vectors; the keys in it are the SDK's
  fixed public test keys, not real ones).

### Generated with the SDK

- `app/cloud/test/vectors/sdk_wire_vectors.json` and `app/inwatch/js/test/vectors/sdk_wire_vectors.json`:
  made by `app/cloud/test/gen_sdk_vectors.py`, which runs the SDK's Python reference on synthetic data.

Using the SDK token and the Muse service is governed by Meta's
[Gadget SDK Terms](https://gadgets.muse.ai/sdk-terms), not by these licenses.

## Vendor firmware (DT NO.1 / Actions Technology)

No firmware image, firmware dump or vendor app is included. The only vendor bytes in this repository are
short fingerprints that check a firmware image is the exact build the tools were written for:

- `app/inwatch/fwpatch/tools/verify_addrs.py`: the first 8 bytes of 29 functions (232 bytes), 27 words
  (108 bytes: two small tables and one 52-byte function body) and one 12-byte string.
- `app/inwatch/fwpatch/tools/fwpatch.py` and `validate_ota.py`: the 2-byte stock instructions (and one
  4-byte literal) that the optional `--feature` patches check before they change them.

The OTA container format follows Actions' public `build_ota_image.py` (Apache-2.0, in
`lvgl/lv_port_actions_technology`); it was read, not copied.

## Others

- X25519 in `app/inwatch/native/` follows SUPERCOP ref10 and TweetNaCl (both public domain); no source was
  copied. That folder is CC0-1.0 (see its README).
- All trademarks belong to their owners. This is unofficial research, not affiliated with DT NO.1,
  Actions Technology, Glyphix or Meta.
