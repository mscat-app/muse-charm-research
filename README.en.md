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

✅ confirmed on the real watch / 🔬 in progress / ❌ investigated, not possible / 🧪 verified off-device only

## Layout
```
docs/          findings (device and OS, installing, pitfalls, voice, watch faces…)
docs/en/       English translations
app/           the watch app (Glyphix). logic/life.js is the character's daily life, tools/gen_ux.py builds the screens
app/watchface/ watch-face reader/writer (dtres.py), Muse face builder (make_muse_face.py), installer (install_face.py)
app/gadget/    bridge to the real Muse (uses the Muse Gadgets SDK)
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
- Code (under `app/`): MIT License ([LICENSE](LICENSE))
- Documents (`docs/`, READMEs): CC BY 4.0 ([LICENSE-docs.md](LICENSE-docs.md))
- No vendor firmware, SDK loader or other third-party files are included. Follow each rights holder's terms for those.
- This is unofficial research, not affiliated with DT NO.1, Actions Technology, Glyphix or Meta (Muse).
