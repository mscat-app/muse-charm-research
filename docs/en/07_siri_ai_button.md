# 07. The watch's "AI button", Siri and Shortcuts (what we found)

[日本語](../07_siri_ai_button.md) | **English**

## What the AI button really is
- The watch's AI button only acts as a Bluetooth headset and tells the iPhone "start the voice assistant" (the same
  way you long-press an earphone to call Siri).
- What starts is **Siri**, chosen by iOS. The watch cannot replace it with something else.
- At that moment the watch is used as a headset with a microphone and a speaker.

## We tried Siri -> Shortcuts -> Muse
The Muse app (iPhone) offers 7 actions to Shortcuts:
`Open Muse` / `Camera` / `Create new chat` / `Dictate and send` / `Start a call` / `End call` / `Mute or unmute microphone`

| What we tried | Result |
|---|---|
| `Start a call` | "Calls are not available yet" (not offered for the account) |
| `Dictate and send` from Siri (iPhone locked) | "You need to unlock your device first" |
| Same (iPhone unlocked) | The Muse app only opens in front; no spoken reply comes back |

**Conclusion**: every Muse action "opens the app on screen", so none of them work while locked or hands-free. Talking
to Muse from the watch through Siri does not work for now.
-> The main way to reach Muse is the "Muse gadget" ([09_muse_gadget.md](09_muse_gadget.md)).

## Notes
- iPhone Mirroring (controlling the iPhone from the Mac) connects only while the iPhone is locked. During mirroring the
  iPhone's microphone cannot be used.
