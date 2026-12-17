# 08. The watch face file format (decoding it and making our own)

[日本語](../08_watchface_format.md) | **English**

We analyzed all 28 files: the built-in watch faces (`c####_res` in the firmware) and the always-on ones (`ic####_res`).
We built on earlier work, `dipcore/unpack_clock_res` (the ATS3085S Watchface Editor on XDA). **Our own read/write tool
`app/watchface/dtres.py` reproduces all 28 files exactly, byte for byte (read -> write gives the same file).**

## File layout
```
0x00  "Sb@*O2GG"                  magic
0x08  clock_id (BE)               bit31=built-in, bit16-23=resolution (0x09 for 368x448), low 16 bits=number
0x0C  thumbnail offset/length, image area offset/length, layer table offset (all BE u32)
[thumbnail][image area][z image area][layer table]
```
- One image = a 16-byte header + the data. Most are type 75 (256-color palette + 8 bits per pixel, LZ4-compressed).
  Type 9 = JPEG (animation frames), 72 = RGB565 + alpha.
- Header bytes 8-11 are **the length after LZ4 compression** (earlier documents called them "unused").
- References into the z image area are offsets from the start of the file (absolute offsets).
- The thumbnail is 210x253.

## Layers (display parts)
Each layer: `drawType, dataType, [interval], alignType, x, y, num, image references…`

| drawType | Meaning (some guessed) |
|---|---|
| 0 | Still image |
| 1 | Digits (10 images, 0-9) |
| 3 | String with separator (11 images, 0-9 and `:`) -> time HH:MM |
| 15 | Rotating hand (with center coordinates) |
| 20 | Pick an image by value / frame by frame |
| 55 | Button (with a screen name string; checked against strings in the firmware) |

| dataType | Meaning (some guessed) |
|---|---|
| 11 / 12 / 13 | Hour / minute / second |
| 14 | HH:MM |
| 20-25 | Year, month, day, weekday, etc. |
| 44 / 45 / 50 / 102 | Steps / heart rate / battery / calories |
| **52** | **Frame-by-frame animation (every interval ms)** |
| 112 | A group of color-variant styles |

## Animation (confirmed)
- Built-in 4652: full-screen 368x448 JPEG, **100 frames, every 150 ms**.
- Built-in 4657: 111 frames, every 50 ms.
- -> **A moving Muse watch face is possible.**

## Always-on display (AOD)
- `ic####_res` is for the always-on display (the firmware has `IdleClockScreen`, `userSetIdleClockId`). It is chosen
  separately from the normal watch face.
- Very restrained: black background, dark gray (brightness at most about 100/255), 4-14% of pixels lit. No animation.

## Our own Muse watch face (`app/watchface/make_muse_face.py`)
- Normal: 24 frames (150 ms) of Muse breathing and blinking, with the time on top.
- Always-on: Muse line art + the time in gray.
- Our own numbers are **50000-65534** (from the firmware's check routine), and bit31 of clock_id is 0.
- The tool reads the files it made back in to check them. **Not yet checked on the watch.**

## Putting it on the watch (under investigation)
- Watch faces downloaded from WearPro are stored on the watch at `/1:/res/Clock<number>_res` (from firmware strings).
  The transfer is over Bluetooth (with CRC16).
- The display order list is `data/g_clock_ids` in the hidden area (a list of LE u32).
- Planned test: open the hidden area over USB, put `res/Clock50000_res` there and add the number to `g_clock_ids`
  (**always make a backup first**).
- The firmware also has what looks like a test entry over USB, `AT+WRX=clockTest` (`/0:/test/test_res`) (not used, not verified).
