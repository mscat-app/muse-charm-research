# 10. Keeping Muse resident (it comes back after leaving the screen)

[日本語](../10_resident.md) | **English**

## What we found
- `app.keepForeground` **does not exist in firmware 1.77.1** (no matching string, no permission name). The emulator has it,
  but it does not work on the real watch. This is why the app "did not stay resident".
- **`@system.schedule` (scheduled jobs) works**:
  - `scheduleJob({type: 2, timeout, interval, triggerMethod})`. The shortest interval is 60 s. At most 5 jobs per app.
  - When the time comes, it **starts the app again even if the app was closed** (`onCreate` -> the given method) and calls
    it (confirmed in the emulator).
  - Calling `launch(<own package name>)` of `@system.launch` there **brings the app back to the front** (confirmed in the emulator).
  - The emulator needs the permission `watch.permission.SCHEDULE` (without it: "schedule task permission denied").
- Creating a job at every start makes them pile up until the limit is hit. So the job number is saved in `@system.storage`,
  and the old job is deleted before a new one is made.

## How Muse uses it (app/src/app.js)
- It wakes up once a minute and brings Muse back to the front **if no other app is open**.
- Setting `muse_resident_off` in `storage` to true stops it.

## Undocumented features (what we found)
| Feature | What we found |
|---|---|
| `@system.server` | `start()`, `create()`, `exec(route, args)`, `execByName(pkg, route, args)`, `stop()`. Runs the app's `assets/server.jsc` as a separate worker. The build tool does not include `server.jsc`, so it must be added afterwards. In the emulator it gives a read-permission error. It seems to be meant for working with the phone; it cannot be used to stay resident |
| `@system.messageChannel` | `send({receiver, topic, message})` (via MAS, the phone link), `sendOnlyTest` (inside the app only), `on/off/subscribe/unsubscribe` |
| `@system.launch` | `launch`, `inactive`, `exit`, `getRunning` |
| `.pkg` format | starts with `CR\0\0`, then the item count, a 16-byte index entry per item (FNV-1a of the name, offset, size, name length), the names, and the data aligned to 32 bytes |

## Notes for the real watch (not yet checked)
- Whether `launch()` turns the screen on when it is off, and whether the system holds back frequent starts (the firmware
  has the string "frequent background tasks"), must be checked on the real watch.
- Starting once a minute uses a little battery.
