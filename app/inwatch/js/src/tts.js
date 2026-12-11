// Reply audio on the watch: write the MP3 with @system.file, play it with an
// @system.media AudioPlayer. Verified in glyphix-emu: a file written to
// internal://files/ with file.write({uri, data: ArrayBuffer}) plays
// (onplay with the right duration, then onended).

import { toArrayBuffer } from "./bytes.js";

export const DEFAULT_TTS_URI = "internal://files/muse_reply.mp3";

/** Write MP3 bytes (ArrayBuffer or Uint8Array) to uri. */
export async function saveMp3(file, mp3, uri = DEFAULT_TTS_URI) {
  await file.write({ uri, data: toArrayBuffer(mp3) });
  return uri;
}

/**
 * Play an audio file. Resolves when playback started:
 *   { player, duration, ended: Promise<{ok, error?}>, stop() }
 * Rejects if the player reports an error before it starts, or after startTimeoutMs.
 */
export function playFile(media, uri, { volume = null, startTimeoutMs = 5000 } = {}) {
  return new Promise((resolve, reject) => {
    const player = media.createAudioPlayer();
    let started = false, endResolve;
    const ended = new Promise((r) => { endResolve = r; });
    const timer = setTimeout(() => { if (!started) { try { player.release(); } catch (e) { /* ignore */ } reject(new Error("audio player did not start")); } }, startTimeoutMs);
    const finish = (res) => { try { player.release(); } catch (e) { /* ignore */ } endResolve(res); };
    player.onplay = () => {
      if (started) return;
      started = true; clearTimeout(timer);
      resolve({ player, duration: player.duration, ended, stop: () => { try { player.stop(); } catch (e) { /* ignore */ } finish({ ok: true, stopped: true }); } });
    };
    player.onended = () => finish({ ok: true });
    player.onerror = (e) => {
      const msg = (e && (e.msg || e.message)) || "playback error";
      if (!started) { clearTimeout(timer); try { player.release(); } catch (x) { /* ignore */ } reject(new Error(msg)); }
      else finish({ ok: false, error: msg });
    };
    if (volume != null) { try { player.volume = volume; } catch (e) { /* not supported */ } }
    player.src = uri;
    player.play();
  });
}

/** saveMp3 + playFile. */
export async function playMp3(platform, mp3, { uri = DEFAULT_TTS_URI, volume = null } = {}) {
  await saveMp3(platform.file, mp3, uri);
  return playFile(platform.media, uri, { volume });
}
