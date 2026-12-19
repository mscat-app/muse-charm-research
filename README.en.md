# Muse Charm Research — living an AI character on a budget smartwatch

[日本語](README.md) | **English**

Notes and tools from making a "Muse charm": my own AI character (Muse) that lives inside a budget smartwatch
and answers when called. The research device is the DT NO.1 "DT Ultra 4 Pro"
(Actions ATS3085S / Zephyr + Glyphix).

**This is research, not a finished product.** Use what was learned here as a base for building the program you want.

> ⚠️ Use at your own risk. Some procedures write to hidden areas of the watch. Only try them on a watch you can afford to break.
> No vendor firmware, vendor apps, API keys, Apple voices or character photos are included.

Every document is in both Japanese and English (English versions are in [docs/en/](docs/en/)).
If you work on another ATS3085S watch, start with the recovery work: **[docs/en/13_recovery.md](docs/en/13_recovery.md)**.

## Where it stands (2026-12-19)
- Watch -> iPhone (a script inside WearPro) -> Muse works with no Mac, well enough to talk to it every day (watch Muse app 9.1.46).
- The voice starts 10-19 s (about 14 s on average) after the recording stops; most of that is Muse thinking and making its answer ([20](docs/en/20_speed_and_stability.md)).
- The crash on the 2nd or 3rd recording has not happened since 9.1.41 ([20](docs/en/20_speed_and_stability.md)).
- The big problem left is that Muse's VM falls asleep ([16](docs/en/16_muse_sleep.md)). A question asked while it sleeps is held and answered when it wakes;
  waking it from the gadget side (/vm/wake) is not yet accepted by the server.
- Work on this route (small changes to the stock OS, connecting inside WearPro on the iPhone) has stopped here.

## Useful even without this watch
| If you are… | What you can use |
|---|---|
| building a gadget for Muse (Meta) | Why Muse's VM falls asleep and how the official SDK's keepalive works ([16](docs/en/16_muse_sleep.md))<br>Using Muse's voice messages to give the replies one voice of Muse's own ([19](docs/en/19_one_voice.md)); the live voice call protocol and the 404 it got ([21](docs/en/21_realtime_call.md))<br>The SDK protocol ported to plain JavaScript (`app/inwatch/js`). Noise crypto is pure JS too and runs on old QuickJS without BigInt. It can be tested on Node against a fake Muse<br>A Mac bridge (`app/gadget`, [09](docs/en/09_muse_gadget.md)) and a cloud relay (`app/cloud`, Cloudflare Workers) |
| working on another watch with the same chip (Actions ATS3085S) | Full backup and restore from recovery mode ([13](docs/en/13_recovery.md))<br>Reading and writing the watch-face format ([08](docs/en/08_watchface_format.md), `app/watchface`)<br>Glyphix pitfalls ([03](docs/en/03_glyphix_notes.md)); memory, volume and always-on display ([17](docs/en/17_watch_findings.md)) |
| using a Glyphix watch that pairs through WearPro | Running a script bundled with the watch app inside WearPro on the iPhone ([14](docs/en/14_phone_route.md)) |

## Status
| | What | Doc |
|---|---|---|
| ✅ | **Read and write the eMMC from ADFU (recovery mode) and take a verified full backup** (a safety net before any OS change; found and fixed why the public loader cannot reach this watch's eMMC) | **[13_recovery (English)](docs/en/13_recovery.md)** |
| ✅ | Install your own app over USB (by replacing an existing app) | [02_install](docs/en/02_install.md) |
| ✅ | Build character parts from photos and have the character live on the watch (walking with perspective, napping, working…) | [04_character_and_aod](docs/en/04_character_and_aod.md) |
| ✅ | Play the character's voice (fixed lines) | [03_glyphix_notes](docs/en/03_glyphix_notes.md) |
| ⏸ | Talk to it: the Mac transcribes, writes a reply and answers in the character's voice (end to end in the emulator; not run on the real watch; replaced by route A) | [06_voice_pipeline](docs/en/06_voice_pipeline.md) |
| ✅ | Connect to the real Muse (Meta) as a "Muse gadget" (the real watch talked to it through the iPhone route in [14](docs/en/14_phone_route.md); the Mac route in this doc was stopped) | [09_muse_gadget](docs/en/09_muse_gadget.md) |
| ⏸ | Stay resident (comes back every minute after being closed; seen in the emulator only; the real watch's firmware has no keep-in-front feature) | [10_resident](docs/en/10_resident.md) |
| ⏸ | Watch-face format decoded (all 28 built-in faces fully reproduced; generates an animated Muse face and an always-on version; not yet shown on the watch) | [08_watchface_format](docs/en/08_watchface_format.md) |
| ❌ | Call Muse from the watch's AI (Siri) button | [07_siri_ai_button](docs/en/07_siri_ai_button.md) |
| ⏸ | Routes to make only the "brain" the real Muse (no Mac, cloud relay…) and earlier attempts by others (the no-Mac route came true as route A; making the watch itself a Bluetooth gadget is not possible on the stock OS) | [11_brain_routes](docs/en/11_brain_routes.md) |
| ⏸ | Move the relay into the watch (a small OS addition; verified on a PC and in the emulator, not written to a watch; replaced by route A) | [12_inwatch_relay](docs/en/12_inwatch_relay.md) |
| ✅ | **Talk to the real Muse with no Mac (route A)**: a small script bundled with the watch app runs inside WearPro on the iPhone and connects to Muse directly (first conversation on the real watch on 2026-12-15) | [14_phone_route](docs/en/14_phone_route.md) |
| ✅ | Shorter voice waits: send while recording (handover 1.7 s after recording stops), play the reply in pieces, cut in pauses (seen at 122 cuts) | [15_voice_streaming](docs/en/15_voice_streaming.md) |
| ⏸ | When Muse's VM falls asleep: the official keepalive and holding the question while it sleeps work on the real watch; /vm/wake is not yet accepted by the server (401) | [16_muse_sleep](docs/en/16_muse_sleep.md) |
| ⏸ | Findings on the watch: the volume API, why "Always" turns into 15 s while charging (analysis only), the 768 KB JS heap, an auto-test bench | [17_watch_findings](docs/en/17_watch_findings.md) |
| ✅ | The watch finds the end of speech by itself (the recording stops 1.2-1.9 s after the last word); a question with no words is not sent to Muse | [18_end_of_speech](docs/en/18_end_of_speech.md) |
| ✅ | One voice: the fixed phrases and the replies both speak in a "watch robot voice" that Muse made itself (with Muse's voice messages) | [19_one_voice](docs/en/19_one_voice.md) |
| ✅ | Solid enough for daily use: the crash on the 2nd/3rd recording is gone, the reply voice in pieces played 20 of 20 times, sound 0 gives a faster text-only answer, where the reply time goes | [20_speed_and_stability](docs/en/20_speed_and_stability.md) |
| ❌ | Talk with Muse as a call (live voice call): built, but the server answered 404 | [21_realtime_call](docs/en/21_realtime_call.md) |

✅ confirmed on the real watch / ❌ investigated, not possible / ⏸ stopped (stopped before it was confirmed on the real watch; each row says how far it got)

This research (small changes to the stock OS) was stopped on 2026-12-19.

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
Details in [01_device](docs/en/01_device.md).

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
