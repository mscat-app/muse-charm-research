// ---- lab logic (appended after the musedirect bundle by test/e2e/run_e2e.mjs) ----
// Runs museDirect.ask({ text: 'こんにちは' }) over @system.websocketfactory against
// the local fake Muse, checks the MP3 bytes, saves and plays them, and logs
// "LAB DONE {json}" or "LAB FAIL ...". CFG is injected by the driver
// (synthetic tokens + loopback test endpoints only).
function L(s) { console.log('LAB ' + s) }
function sha256Hex(ab) { return MuseDirectLib.bytes.toHex(MuseDirectLib.NoiseCrypto.sha256(new Uint8Array(ab))) }
async function labRun() {
  const t0 = Date.now()
  const md = MuseDirectLib.createMuseDirect({
    platform: { fetch: fetch, storage: storage, file: file, media: media, websocketfactory: wsf, log: function (l) { L(l) } },
    config: { transport: 'websocketfactory', test: { apiBase: CFG.apiBase, noiseBase: CFG.noiseBase }, turnTimeoutMs: CFG.turnTimeoutMs || 90000, x25519Slice: CFG.x25519Slice || 16 },
  })
  try { storage.delete('museDirect.identity') } catch (e) {}
  const su = md.setup(CFG.identity)
  L('setup ' + JSON.stringify(su))
  const st0 = md.status()
  L('status ' + JSON.stringify({ paired: st0.paired, crypto: st0.crypto, rng: st0.rng, version: st0.version }))
  const r = await md.ask({ text: 'こんにちは' })
  const sha = r.mp3 ? sha256Hex(r.mp3) : null
  L('ask ok heard=' + r.heard + ' text=' + r.text + ' mp3=' + (r.mp3 ? r.mp3.byteLength : 0) + ' sha=' + sha + ' ms=' + r.ms)
  L('timing ' + JSON.stringify(r.timing))
  let second = null
  if (CFG.secondTurn) {
    const r2 = await md.ask({ text: 'もう一度' })
    second = { text: r2.text, mp3: r2.mp3 ? r2.mp3.byteLength : 0, timing: r2.timing }
    L('second ' + JSON.stringify(second))
  }
  const saved = storage.get('museDirect.identity') || {}
  const play = { started: false }
  try {
    const h = await md.play(r.mp3, { uri: 'internal://files/muse_reply.mp3' })
    play.started = true; play.duration = h.duration
    L('play onplay duration=' + h.duration)
    const ended = await Promise.race([h.ended.then(function () { return 'ended' }), new Promise(function (res) { setTimeout(function () { res('timeout') }, 15000) })])
    play.ended = ended
    L('play ' + ended)
  } catch (e) { play.error = String(e && e.message || e); L('play error ' + play.error) }
  let fileBack = null
  try { const back = await file.read({ uri: 'internal://files/muse_reply.mp3' }); fileBack = sha256Hex(back) } catch (e) { fileBack = 'read error ' + e }
  const st = md.status()
  md.close()
  const out = {
    heard: r.heard, text: r.text, mp3_len: r.mp3 ? r.mp3.byteLength : 0, mp3_sha256: sha, file_sha256: fileBack, ms: r.ms,
    timing: r.timing, second: second, play: play,
    // never the tokens themselves: a hash of the saved refresh token (the driver compares hashes) and a flag
    saved_refresh_sha256: saved.refresh_token ? sha256Hex(MuseDirectLib.bytes.utf8Encode(saved.refresh_token).buffer) : null, saved_access_present: !!saved.access_token,
    status: { transport: st.transport, crypto: st.crypto, rng: st.rng, connects: st.connects, turns: st.turns, revoked: st.revoked },
    wall_ms: Date.now() - t0,
  }
  L('DONE ' + JSON.stringify(out))
}
export default {
  onCreate() {
    L('onCreate')
    setTimeout(function () { labRun().catch(function (e) { L('FAIL ' + (e && e.stack || e)) }) }, 200)
  },
}
