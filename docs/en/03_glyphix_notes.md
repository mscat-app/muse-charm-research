# 03. Pitfalls when building Glyphix apps (checked on the real watch)

[日本語](../03_glyphix_notes.md) | **English**

Dev tool: glyphix-cli (`gx build -d generic-watch-368x448 -f`). There is an emulator.

## Display
- **A `<div>` with `:transform` becomes an opaque black box on the real watch** (it is transparent in the emulator). Put
  the transform on the `<image>` itself for anything you want to move. This fixed the "face turns into a black band" problem.
- **Do not put digits** in CSS class names (the class stops working).
- `:show` can be used, but animations that change `:opacity` do not work as expected.
- Characters that cannot be shown (for example "・") become tofu (□). Avoid symbols that are not in the font.

## Screen and app lifetime
- Screen turns off -> the page's `onHide`; screen turns on -> `onShow`.
- An app sent to the background is closed after about 30 seconds.
- `app.keepForeground` **does not exist in firmware 1.77.1** (it exists only in the emulator). When the screen dims, the
  watch switches to the system watch face (checked on the real watch). For other ways, see [10_resident](10_resident.md).
- Someone else's findings on the DT G1 (same chip): about 1 second after the screen turns off, JS is stopped, and only
  `@system.schedule` can bring it back (https://github.com/purrrock/dtg1-glyphix-docs ).
- Pressing the crown (the button you can turn) takes you back to the previous app (Muse).

## Sound
- `createAudioPlayer()` in `@system.media`. Put `/assets/...mp3` or **an http URL** in `src` and call `play()`. Checked
  with MP3.
- There is no text-to-speech (TTS) -> prepare the voice as MP3 in advance, or make it outside (on the Mac) and stream it
  by URL.
- Recording is `createAudioRecord()` (permission `watch.permission.RECORD`). It can save to `internal://tmp/x.mp3` at 16 kHz.

## Networking
- `@system.fetch` for http/https. The watch reaches the internet through the phone (WearPro).
- It can connect directly to a Mac on the same Wi-Fi by its LAN IP address (checked in the emulator; the real watch is
  still being checked).

## Files
- `@system.file` is all async. On the real watch, forgetting `await` makes it fail (in the emulator it still works).
