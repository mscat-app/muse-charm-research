# Muse Charm Research — living an AI character on a budget smartwatch

[日本語](README.md) | **English**

Notes and tools from making a "Muse charm": my own AI character (Muse) that lives inside a budget smartwatch
and answers when called. The research device is the DT NO.1 "DT Ultra 4 Pro"
(Actions ATS3085S / Zephyr + Glyphix).

**This is research, not a finished product.** Use what was learned here as a base for building the program you want.

> ⚠️ Use at your own risk. Some procedures write to hidden areas of the watch. Only try them on a watch you can afford to break.
> No vendor firmware, vendor apps, API keys, Apple voices or character photos are included.

Most documents are in Japanese. The recovery work, which is likely to be the most useful to others working on
ATS3085S watches, is also available in English: **[docs/en/13_recovery.md](docs/en/13_recovery.md)**.
Documents 14-17 (route A, voice streaming, Muse's sleeping VM, watch findings) are in both languages.

## Where it stands (2026-12-17)
- Watch -> iPhone (a script inside WearPro) -> Muse works with no Mac. Text and voice start about 20 s after you stop speaking.
- Two big problems remain: a sleeping Muse VM cannot be woken from the gadget side ([16](docs/en/16_muse_sleep.md)),
  and the app crashes on the 2nd or 3rd recording ([17](docs/en/17_watch_findings.md)).
- The 9.1.24-9.1.25 changes (cutting in pauses, keepalive, /vm/wake, held questions) pass the Mac tests; checking them on the watch is next.

## Status
| | What | Doc |
|---|---|---|
| ✅ | **Read and write the eMMC from ADFU (recovery mode) and take a verified full backup** (a safety net before any OS change; found and fixed why the public loader cannot reach this watch's eMMC) | **[13_recovery (English)](docs/en/13_recovery.md)** |
| ✅ | Install your own app over USB (by replacing an existing app) | [02_install](docs/02_install.md) (ja) |
| ✅ | Build character parts from photos and have the character live on the watch (walking with perspective, napping, working…) | [04_character_and_aod](docs/04_character_and_aod.md) (ja) |
| ✅ | Play the character's voice (fixed lines) | [03_glyphix_notes](docs/03_glyphix_notes.md) (ja) |
| 🔬 | Talk to it: the Mac transcribes, writes a reply and answers in the character's voice (end to end in the emulator) | [06_voice_pipeline](docs/06_voice_pipeline.md) (ja) |
| 🔬 | Connect to the real Muse (Meta) as a "Muse gadget" | [09_muse_gadget](docs/09_muse_gadget.md) (ja) |
| 🔬 | Stay resident (comes back every minute after being closed; confirmed in the emulator) | [10_resident](docs/10_resident.md) (ja) |
| 🔬 | Watch-face format decoded (all 28 built-in faces fully reproduced; generates an animated Muse face and an always-on version) | [08_watchface_format](docs/08_watchface_format.md) (ja) |
| ❌ | Call Muse from the watch's AI (Siri) button | [07_siri_ai_button](docs/07_siri_ai_button.md) (ja) |
| 🔬 | Routes to make only the "brain" the real Muse (no Mac, cloud relay…) and earlier attempts by others | [11_brain_routes](docs/11_brain_routes.md) (ja) |
| 🧪 | Move the relay into the watch (a small OS addition; verified on a PC and in the emulator, not yet written to a watch) | [12_inwatch_relay](docs/12_inwatch_relay.md) (ja) |
| ✅ | **Talk to the real Muse with no Mac (route A)**: a small script bundled with the watch app runs inside WearPro on the iPhone and connects to Muse directly (first conversation on the real watch on 2026-12-15) | [14_phone_route](docs/en/14_phone_route.md) |
| 🔬 | Shorter voice waits: send while recording (handover 1.7 s after recording stops), play the reply in pieces, cut in pauses | [15_voice_streaming](docs/en/15_voice_streaming.md) |
| 🔬 | When Muse's VM falls asleep: the official keepalive, /vm/wake (not yet accepted by the server), holding the question while it sleeps | [16_muse_sleep](docs/en/16_muse_sleep.md) |
| 🔬 | Findings on the watch: the volume API, why "Always" turns into 15 s while charging, the 768 KB JS heap, the crash on the 2nd/3rd recording (under investigation), an auto-test bench | [17_watch_findings](docs/en/17_watch_findings.md) |

✅ confirmed on the real watch / 🔬 in progress / ❌ investigated, not possible / 🧪 verified off-device only

## Layout
```
docs/          findings (device and OS, installing, pitfalls, voice, watch faces…)
docs/en/       English translations
app/           the watch app (Glyphix). logic/life.js is the character's daily life, tools/gen_ux.py builds the screens
app/watchface/ watch-face reader/writer (dtres.py), Muse face builder (make_muse_face.py), installer (install_face.py)
app/gadget/    bridge to the real Muse (uses the Muse Gadgets SDK)
app/phone/     route A's iPhone-side script (muse_phone_tail.js) and probes of what the iPhone side offers
app/inwatch/   the Muse SDK protocol ported to QuickJS (js/), a small OS addition (native/, fwpatch/), recovery tools (recovery/)
app/tools/     photo → parts (make_muse.py), voice (make_voice.py / voicekit.py),
               writing to the watch (watch_at.py / install_watch.sh), Mac relay (relay_server.py / brain.py)
app/inwatch/recovery/  ADFU tools: read-only dumper with a strict command allow-list, single-block write check,
               verifier, restore planner (display only), ROM-only fallback reader
```

## The device and OS (FAQ)
This watch does not run Linux. It runs **Glyphix** (a JavaScript app runtime) on **Zephyr RTOS**.
Details in [01_device](docs/01_device.md) (ja).

## Acknowledgements
This work was only possible because people who took on watches with the same chip before me published
their notes and tools. Thank you.

- **purrrock**: firmware unpack/repack `purrrock/ATS3085S_firmware_packer`, app installer `purrrock/PurrLaunch`,
  hands-on research on a watch with the same chip (DT G1) `purrrock/dtg1-glyphix-docs`
- **sonigeez/actions-adfu**: the Actions ADFU (recovery mode) protocol
- **Actions Technology public SDK** (`lvgl/lv_port_actions_technology`): board configuration, bootloader, ADFU loader
- **Glyphix official documentation** (`glyphix-os/web-docs`)
- Earlier watch-face work: XDA "[TOOLS] ATS3085S Watchface Editor & Utilities", GitHub `dipcore/unpack_clock_res`
- Muse Gadgets SDK (Meta): `facebookincubator/muse-gadget-sdk`
- whisper.cpp (speech recognition)

## License
- Code (under `app/`): MIT License ([LICENSE](LICENSE)), with two exceptions:
  - files ported from, or partly based on, the Muse Gadgets SDK (Meta): Apache License 2.0 ([LICENSE-APACHE-2.0](LICENSE-APACHE-2.0));
    the list is in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
  - `app/inwatch/native/`: CC0-1.0 (as its README says)
- Documents (`docs/`, READMEs): CC BY 4.0 ([LICENSE-docs.md](LICENSE-docs.md))
- No vendor firmware, SDK loader or other third-party files are included, except one unmodified SDK test-vector file and short
  verification fingerprints of the firmware (8-byte function prefixes and the like, about 350 bytes in all). Details:
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Follow each rights holder's terms for those.
- This is unofficial research, not affiliated with DT NO.1, Actions Technology, Glyphix or Meta (Muse).
