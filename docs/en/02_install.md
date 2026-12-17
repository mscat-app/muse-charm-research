# 02. How to put your own app on the watch (USB)

[日本語](../02_install.md) | **English**

> **At your own risk.** These steps overwrite an app in the watch's hidden area. Try them on a watch kept for research.
> What is written here was checked on firmware 1.77.1.

## How it works
1. On the watch, choose "Settings -> USB mode -> Charging mode", then **unplug the USB cable once and plug it back in**.
2. The watch shows up as a USB serial device (VID `0x10D6` / PID `0xB00A`). Speed 2,000,000 bps, DTR/RTS on. Add the
   4 bytes `00 64 00 61` after each command.
3. Send `AT+WRX=realUpan` -> `AT+WRX=mass`. The serial link drops (this is normal) and two USB disks appear.
   - "NO NAME" = the hidden system area (gui, data, res, ring, logs and others)
   - "NO NAME 1" = the normal user area
4. Overwrite an existing app's `.pkg` in `gui/pkgs/` with **your own app built with the same package name**. No changes to
   the menu or `pkgs.db` are needed.
   - We replaced "Wooden fish" (`com.xfaith.woodenfish`). The menu still shows the name "Wooden fish".
5. Eject the disks and unplug the cable.

`tools/watch_at.py` and `tools/install_watch.sh` do this automatically (always make a backup first).

## Commands that are safe / must not be sent
| Safe (ones we used) | **Must not be sent** |
|---|---|
| `always` (response check) | `partUpan`, `mergeUpan` (change the partitions) |
| `realUpan`, `mass` (expose the hidden area as a disk) | `testWrite`, `testReplaceData` (direct writes) |
| `saveMenu` (save the menu) | `delClock`, `clearInfo`, `ota`, `ramdump` |
|  | Writes with erase in ADFU mode |

`watch_at.py` is built to allow only the safe ones.

## Cautions
- **Back up first**: copy the whole hidden area (about 72 MB) and the user area.
- Under `/1:/data/mass/` there are settings and credentials for that watch and for the vendor's services. **Do not
  publish** copies of them. Also, **do not delete** `APIConfig.json`: if it is deleted, the watch wipes its storage by
  itself (partUpan).
- macOS Spotlight sometimes gets in the way of ejecting (retrying a few times works).
- While in USB disk mode, switching to charging mode does not take effect until the cable is unplugged and plugged back in.
