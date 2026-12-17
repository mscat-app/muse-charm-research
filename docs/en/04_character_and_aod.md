# 04. How the character inside the watch (Muse) is made, and the always-on display

[日本語](../04_character_and_aod.md) | **English**

## Making the character from photos (tools/make_muse.py)
From photos of your own character (full body, waving, happy, working on a laptop, face close-up), it makes the part
images for the watch automatically.
- It finds the eye positions by itself and overlays blinks, eye direction and mouth shapes (closed / smiling / 2 kinds of
  talking).
- Poses: standing, waving, happy, dozing while sitting, sleeping lying down, typing on a laptop, face close-up.
- Small items: heart, Zzz, sweat, tears and others.
- For the always-on display, it also makes outline-only line art (dark gray).

> Photos are not included. Each person puts photos of their own character in `tools/photos/` and builds from them. Each
> person must check the rights to their character.

## Movement (logic/life.js)
- Walking with depth (smaller when going to the back, bigger when coming to the front)
- Coming closer (face close-up), working on a laptop, rolling, yawning
- Dozing (sitting) -> at night, sleeping lying down (Zzz)
- Happy when tapped; call it with the crown -> it listens and answers

## Always-on display (AOD)
- When the app screen dims, the watch switches to the system watch face (AOD version). We could not stop this from the
  app side (`03_glyphix_notes.md`).
- The app has code that, when the screen dims, shows "line-art Muse plus the time" and moves it a few pixels every minute
  (to prevent burn-in). This helps when the system does not switch.
- For a true always-on display, one way is to make **a Muse watch face** (`08_watchface_format.md`).
