// Muse: the life engine for the main page.
//
// Muse lives on its own: it breathes, blinks, looks around, yawns, strolls
// about the screen (small when far away, big when near), comes right up to
// the glass, works at its laptop, and dozes off sitting down - or, at night,
// lies down and sleeps.
// Pressing the function button or turning the crown calls it: it waves,
// comes close, listens, thinks and answers in a speech bubble.
//
// All movement uses the framework's native transitions: the script only sets
// end states on a few timers, so the CPU sleeps between steps (battery).
//
// Poses (pictures made from the owner's photos, see tools/make_muse.py):
//   idle  standing, with a live face (eyes / mouth change)
//   wave  waving        happy  waving and laughing
//   sit   dozing, sitting      sleep  lying down asleep
//   work  at the laptop, with a live face and a typing paw
//   close close-up (belly to head), with a live face; fills the screen

import brightness from '@system.brightness'
import media from '@system.media'
import app from '@system.app'
import fetch from '@system.fetch'
import file from '@system.file'
import storage from '@system.storage'

const S = {
  vm: null,
  mode: 'idle',        // idle | look | yawn | busy | roll | walk | approach | doze | called | listen | think | talk
  base: [],            // timers that live as long as the page is shown
  act: [],             // timers of the current activity (cleared on change)
  head: { dx: 0, dy: 0 },
  pos: { x: 0, d: 1 }, // where Muse stands: x offset, depth (0 far ... 1 near)
  lastCall: 0,
  zLoop: false,
  brain: null,         // async (mp3 bytes) => answer; museBrain when unset
  stopRec: null,       // ends the recording early (a tap while listening)
}

// set to an activity name ('wander', 'approach', 'busy', 'doze', 'call', ...)
// to start with it when testing
const DEBUG_START = ''

// the Mac running tools/relay_server.py. The watch's requests go out through
// the iPhone, so the Mac is reached at its home Wi-Fi address, or from
// anywhere at its Tailscale address when Tailscale is on in the iPhone.
const RELAYS = ['http://YOUR-MAC-LAN-IP:8765', 'http://YOUR-MAC-TAILSCALE-IP:8765']

// the cloud relay (cloud/, a free Cloudflare Worker) that passes the question
// to the real Muse and brings back Muse's own voice: works anywhere the iPhone
// has internet, with no Mac. Its secret address ("https://…/k/<key>") comes
// from logic/cloud.local.json; when it is empty, only the Mac is used.
const CLOUD = '' // filled by gen_ux
// In-watch Muse (inwatch/): the watch talks to Muse by itself, no Mac, no cloud.
// Only in builds for the patched firmware (gen_ux, logic/inwatch.local.json);
// on stock firmware this stays false and nothing below is used.
const INWATCH = false // filled by gen_ux
// the Mac's tools/noise_relay.py ("ws://<Mac>:8771/<secret>", from logic/inwatch.local.json "noiseRelay"):
// through WearPro only plain ws:// messages arrive whole, so the Noise WebSocket goes via the Mac
const NOISE_RELAY = '' // filled by gen_ux
// Muse on the phone (route A, 2026-12-15): assets/server.jsc (phone/muse_phone_tail.js on top of museDirect)
// runs inside WearPro and talks to Muse; the watch only records, shows and plays. museDirect is then not
// bundled into the watch app at all (its 230 KB stay off the watch's 768 KB JS heap).
const PHONE = false // filled by gen_ux
/* MUSEDIRECT BUNDLE */

// ---------------------------------------------------------------- log over Wi-Fi
// The app's console.log lines also go to the Mac (tools/watch_log_server.py on port 8770), so the
// logs can be read without switching the watch to USB-disk mode (2026-12-13). Best effort: lines
// are dropped when the Mac is not there. Only in in-watch builds.
const LOGSHIP = INWATCH ? 'http://YOUR-MAC-LAN-IP:8770/log' : ''
const LS = { q: [], busy: false, offUntil: 0, n: 0, soon: null, okOnce: false }
// ---- on-screen diagnostics (2026-12-17): when nothing reaches the Mac, the camera reads the screen.
// For 90 s after the app is shown, the bubble shows the last few results of the net and phone steps.
const DIAG = []
function diag(s) {
  DIAG.push(String(s).slice(0, 40)); if (DIAG.length > 5) DIAG.shift()
  applyDiag()
}
function applyDiag() {
  if (!S.vm || !(S.diagUntil > Date.now()) || !DIAG.length) return
  S.vm.bubble = true; S.vm.say = DIAG.join(' / ')
}
const errText = (x) => String((x && (x.code != null ? 'code ' + x.code : (x.message || x.data))) || x).slice(0, 24)
function shipLogs() {
  // 9.1.29: a POST that never answers (WearPro frozen by iOS, 2026-12-18) must not hold the log forever
  if (LS.busy && Date.now() - (LS.busyAt || 0) > 20000) { LS.busy = false; if (LS.batch) LS.q = LS.batch.concat(LS.q).slice(-300); LS.batch = null }
  if (!LS.q.length || LS.busy || Date.now() < LS.offUntil) return
  const batch = LS.q.splice(0, 60)
  LS.busy = true; LS.busyAt = Date.now(); LS.batch = batch
  // a batch the Mac did not take goes back to the front of the queue (still capped at 300 lines)
  const back = (x) => { if (LS.batch !== batch) return; LS.batch = null; LS.busy = false; LS.offUntil = Date.now() + 30000; LS.q = batch.concat(LS.q).slice(-300); diag('mac NG ' + errText(x)) }
  fetch.fetch({ url: LOGSHIP, method: 'POST', header: { 'Content-Type': 'text/plain; charset=utf-8' }, data: batch.join('\n'), timeout: 5000 })
    .then((r) => { if (LS.batch !== batch) return; if (!r || r.code !== 200) back(r); else { LS.batch = null; LS.busy = false; if (!LS.okOnce) { LS.okOnce = true; diag('mac OK') } } }, back)
}
function shipNow() { try { if (LS.soon) { clearTimeout(LS.soon); LS.soon = null } ; shipLogs() } catch (e) {} }
function memNow(tag) {
  try {
    let d = require('@system.device'); if (d && d.default && !d.memoryProfile) d = d.default
    if (!d || typeof d.memoryProfile !== 'function') {
      if (!S.memSaid) { S.memSaid = true; let t = typeof (d && d.memoryProfile); try { t += ' ' + JSON.stringify(d.memoryProfile).slice(0, 200) } catch (e) {} ; console.log('memory: memoryProfile is ' + t) }
      try { if (d && d.memoryProfile && typeof d.memoryProfile === 'object') console.log('memory ' + tag + ': ' + JSON.stringify(d.memoryProfile).slice(0, 300)) } catch (e) {}
      return
    }
    const show = (x) => console.log('memory ' + tag + ': ' + JSON.stringify(x).slice(0, 300))
    const r = d.memoryProfile({ success: show, fail: (e, c) => console.log('memory ' + tag + ': failed ' + JSON.stringify(e) + ' ' + c) })
    if (r !== undefined) { if (r && typeof r.then === 'function') r.then(show, (e) => console.log('memory ' + tag + ': ' + e)); else show(r) }
  } catch (e) { console.log('memory ' + tag + ': threw ' + e) }
}
function memProbe() {
  if (S.memProbed) return
  S.memProbed = true
  const found = []
  for (const n of ['@system.device', '@system.app', '@system.test']) {
    try {
      let m = require(n); if (m && m.default) m = m.default
      const ks = Object.keys(m || {}).filter((k) => /mem|heap|gc|free|ram/i.test(k))
      found.push(n + ': ' + (ks.join(',') || '-'))
    } catch (e) { found.push(n + ': ' + errText(e)) }
  }
  found.push('gc ' + typeof globalThis.gc)
  console.log('step: memory functions ' + found.join(' | '))
}
function netProbe() {
  fetch.fetch({ url: 'https://www.apple.com/library/test/success.html', timeout: 8000 })
    .then((r) => diag('net ' + (r && r.code)), (e) => diag('net NG ' + errText(e)))
}
if (LOGSHIP) {
  try {
    const orig = console.log
    // the watch's console.log is native and has no .apply (emulator: "not a function"), so it gets one string
    console.log = function () {
      let line = ''
      for (let i = 0; i < arguments.length; i++) line += (i ? ' ' : '') + (typeof arguments[i] === 'string' ? arguments[i] : String(arguments[i]))
      orig(line)
      try {
        if (LS.q.length >= 300) LS.q.shift()
        LS.q.push(new Date().toTimeString().slice(0, 8) + ' #' + (++LS.n) + ' ' + line.slice(0, 600))
        // ship soon (0.3 s), not only every 3 s: lines written just before the app stops still get out
        if (!LS.soon) LS.soon = setTimeout(() => { LS.soon = null; shipLogs() }, 300)
      } catch (e) { /* never break the app for a log line */ }
    }
    setInterval(shipLogs, 3000)
    console.log('logship: on (9.1.46)')
  } catch (e) { /* console not writable: logs stay on the watch only */ }
}

// ---------------------------------------------------------------- Muse on the phone (route A)
// 2026-12-15. Like the store's translate app: @system.server start() makes WearPro run our
// assets/server.jsc on the iPhone; the watch talks to it with server.exec('server-msg', json) and hears
// back on messageChannel topic 'server-worker'. The phone script owns the Muse pairing: the watch hands
// its copy over once, keeps the latest copy as a backup (the phone sends it after every token rotation)
// and never uses it itself. Messages: see phone/muse_phone_tail.js.
const PH = { started: false, startAt: 0, ready: false, paired: false, inbox: [], waiters: [], fails: 0, pushOk: null, handing: false }
const PHONE_MS = 10000                       // longest question on the phone route (8 kHz PCM: 160 KB)
const PHONE_REPLY = 'internal://files/muse_reply.mp3'
const IDENT_KEY = 'museDirect.identity'      // museDirect's own key (in-watch builds): the pairing the watch owned
const BACKUP_KEY = 'musePhone.identityBackup' // the copy kept for the phone script; the watch never uses it
const PART_BYTES = 3000
let SERVER = null, MC = null, FT = null
function pmod(n) {
  const m = require(n)
  return m && typeof m.start !== 'function' && typeof m.on !== 'function' && typeof m.push !== 'function' && m.default ? m.default : m
}
const B64C = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'
function b64(u8) {
  let s = ''
  for (let i = 0; i < u8.length; i += 3) {
    const n = (u8[i] << 16) | ((i + 1 < u8.length ? u8[i + 1] : 0) << 8) | (i + 2 < u8.length ? u8[i + 2] : 0)
    s += B64C[(n >> 18) & 63] + B64C[(n >> 12) & 63] + (i + 1 < u8.length ? B64C[(n >> 6) & 63] : '=') + (i + 2 < u8.length ? B64C[n & 63] : '=')
  }
  return s
}
// 32 bytes from the patched firmware's hardware TRNG (system.test), for the phone's Noise keys; '' if none
function watchRand() {
  try {
    let t = require('@system.test')
    if (t && t.default && !t.trng && !t.random) t = t.default
    const fn = t && ['trng', 'random', 'randomBytes', 'getRandom'].find((k) => typeof t[k] === 'function')
    const f = fn ? t[fn] : null
    if (!PH.randLogged) { PH.randLogged = true; console.log('phone: watch TRNG ' + (typeof f === 'function' ? 'found' : 'not found; system.test has ' + Object.keys(t || {}).slice(0, 20).join(','))) }
    if (typeof f !== 'function') return ''
    const r = t[fn](32)          // as a method: native functions have no .call / .apply
    const u = r instanceof ArrayBuffer ? new Uint8Array(r) : (r && r.buffer ? new Uint8Array(r.buffer) : null)
    return u && u.length === 32 ? b64(u) : ''
  } catch (e) { return '' }
}
function sget(k) { try { const v = storage.get(k); return v && typeof v === 'object' ? v : null } catch (e) { return null } }
// one message to the phone script; always resolves ({ok, ms, code}) within capMs
function phoneSend(o, capMs = 2500) {
  const t0 = Date.now()
  return new Promise((done) => {
    let fin = false
    const end = (ok, code) => { if (!fin) { fin = true; done({ ok, ms: Date.now() - t0, code }) } }
    setTimeout(() => end(false, 'cap'), capMs)
    try {
      const r = SERVER.exec('server-msg', JSON.stringify(o))
      if (r && r.then) r.then(() => end(true, 200), (e) => end(e && e.code === 9004, e && e.code))   // 9004: delivered, no reply
      else end(true, 'sync')
    } catch (e) { end(false, 'threw') }
  })
}
function phoneWait(pred, ms) {
  const i = PH.inbox.findIndex(pred)
  if (i >= 0) return Promise.resolve(PH.inbox.splice(i, 1)[0])
  return new Promise((ok) => {
    const w = { pred, ok, timer: setTimeout(() => { PH.waiters = PH.waiters.filter((x) => x !== w); ok(null) }, ms) }
    PH.waiters.push(w)
  })
}
function onPhone(raw) {
  if (!PH.diagHeard) { PH.diagHeard = true; diag('phone heard') }
  let o
  try { o = typeof raw === 'string' ? JSON.parse(raw) : (raw && raw.message ? JSON.parse(raw.message) : raw) } catch (e) { console.log('phone: not JSON ' + String(raw).slice(0, 80)); return }
  if (!o || !o.t) return
  PH.heardAt = Date.now()
  if (o.t !== 'ident_backup') console.log('phone: ' + o.t + (o.id && typeof o.id === 'string' ? ' ' + o.id : '') + (o.why ? ' (' + String(o.why).slice(0, 100) + ')' : ''))
  switch (o.t) {
    case 'status': case 'pong':
      // a phone script from an older build (it keeps running across watch installs) is restarted once
      if (o.v && o.v !== PHONE_VER && !PH.verRestarted) { PH.verRestarted = true; console.log('phone: script is ' + o.v + ', want ' + PHONE_VER + ': restarting it'); phoneRestart() }
      // messages can arrive out of order: keep only the newest status of this phone run
      if (o.boot && o.boot === PH.boot && o.seq <= PH.seq) { console.log('phone: older status ignored'); break }
      if (o.boot) { PH.boot = o.boot; PH.seq = o.seq || 0 }
      PH.ready = !!o.ready; PH.paired = !!o.paired
      console.log('phone: status v ' + o.v + ', ready ' + o.ready + ', paired ' + o.paired + ', rng ' + o.rng + ', turns ' + o.turns)
      if (!o.paired && o.ready) handOver()
      if (o.vm) PH.vm = o.vm
      if (o.frozen) console.log('phone: the script was frozen ' + o.frozen + ' times, longest ' + o.frozenMaxS + ' s')
      if (o.vm === 'asleep' && !PH.sleepHinted && S.mode === 'idle') { PH.sleepHinted = true; sleepHint() }
      break
    case 'awake':
      PH.vm = 'awake'; console.log('phone: Muse woke up' + (o.id ? ', asking ' + o.id + ' again' : ''))
      if (!o.id && S.mode === 'idle' && S.vm) { S.vm.bubble = true; S.vm.say = 'Muse がおきたよ'; later(3000, () => { if (S.mode === 'idle') { S.vm.bubble = false; S.vm.say = '' } }, S.base) }
      break
    case 'ident_ok':
      PH.paired = true; PH.handing = false
      // the phone has it now: the watch keeps a copy only as the phone's backup, and its own key goes
      // (an older in-watch build installed later must not use the same tokens)
      try {
        const own = sget(IDENT_KEY)
        if (own && own.refresh_token) {
          storage.set(BACKUP_KEY, own)
          try { storage.delete(IDENT_KEY) } catch (e) {}
          const left = sget(IDENT_KEY)
          if (left && left.refresh_token) storage.set(IDENT_KEY, { node_id: own.node_id, handed_to_phone: true })
        }
        console.log('phone: pairing handed over to the phone (' + o.node + ', phone file ' + o.file + ')')
      } catch (e) { console.log('phone: could not retire the watch copy ' + e) }
      break
    case 'ident_bad': PH.handing = false; break
    case 'stress':
      // 9.1.46 (case B, the app vanished while a reply played): the phone's stress run sends a quiet test
      // reply through the same pieces as Muse's; the watch waits for it as for an answer and plays it
      if (!S.shown || !(S.mode === 'idle' || S.mode === 'doze')) { console.log('stress: round ' + o.k + ' skipped (mode ' + S.mode + ')'); return }
      console.log('stress: round ' + o.k + ' of ' + o.n + ' (' + o.id + ')')
      think(null, () => phoneAnswer(o.id, Date.now()), true)
      return
    case 'audio_part':
      vqAdd(o)
      // 2026-12-17 lab: a reply to a vend with call:true (a live voice call on the phone) may send its voice
      // before any text; phoneAnswer waits for the text, so the first piece stands in for it once
      if (S.vq && S.vq.id === o.id && S.vq.call && !S.vq.texted) {
        S.vq.texted = true
        console.log('phone: call reply: the voice came before the text; playing it now')
        o = { t: 'answer_text', id: o.id, text: '…', fromVoice: true }
        break
      }
      return
    case 'answer_text':
      if (S.vq && S.vq.id === o.id) {
        if (S.vq.texted && S.vq.call) {
          console.log('phone: call reply text after its voice (' + String(o.text || '').length + ' chars)')
          if (S.mode === 'talk' && S.talkSet && o.text) S.talkSet(String(o.text))      // the bubble gets the words now
          return
        }
        S.vq.texted = true
      }
      break
    case 'audio_fail': if (S.vq && S.vq.id === o.id) { S.vq.failed = true; vqPump() } return
    case 'error':
      if (S.vq && S.vq.id === o.id && S.vq.go) vqStop('error ' + (o.why || ''))
      // the phone script lost its network ("websocket error 13: Permission denied" for every
      // try in a script that had run 16 min): a fresh start of the script is the cure to try
      if (!o.asleep && /Permission denied|error 13/.test(String(o.why || '')) && (!PH.netRestartAt || Date.now() - PH.netRestartAt > 60000)) { PH.netRestartAt = Date.now(); console.log('phone: the script has no network: restarting it'); setTimeout(phoneRestart, 500) }
      break
    case 'answer': if (S.vq && S.vq.id === o.id && !o.audio) vqStop('none'); break
    case 'ident_backup':
      try { if (o.id && o.id.refresh_token) { storage.set(BACKUP_KEY, o.id); console.log('phone: backup of the rotated pairing kept') } } catch (e) { console.log('phone: backup not kept ' + e) }
      return
  }
  const w = PH.waiters.find((x) => x.pred(o))
  if (w) { PH.waiters = PH.waiters.filter((x) => x !== w); clearTimeout(w.timer); w.ok(o) } else { PH.inbox.push(o); if (PH.inbox.length > 20) PH.inbox.shift() }
}
function handOver() {
  if (PH.handing) return
  const id = sget(IDENT_KEY) || sget(BACKUP_KEY)
  if (!id || !id.refresh_token) { console.log('phone: no pairing on the watch to hand over'); return }
  PH.handing = true
  console.log('phone: handing the pairing over (' + (sget(IDENT_KEY) ? 'own copy' : 'backup') + ')')
  phoneSend({ t: 'ident', id, rand: watchRand() }).then((r) => { if (!r.ok) { PH.handing = false; console.log('phone: handover not delivered ' + r.code) } })
}
const PHONE_VER = 'phone-9.1.46'
function phoneRestart() {
  PH.ready = false; PH.paired = false; PH.boot = null; PH.seq = 0
  PH.started = false; PH.asked = true; PH.askUntil = 0; PH.startAt = 0; PH.heardAt = 0
  phoneInit()
}
function phoneInit() {
  if (!PHONE) return
  if (PH.started && Date.now() - PH.startAt < 15000) return
  // the phone script is alive: starting it again would restart it (and drop its Muse session)
  if (PH.started && PH.heardAt && Date.now() - PH.heardAt < 60000) return
  PH.startAt = Date.now()
  // the app was reopened but the phone script may still be running: ask first, start only if it is silent
  // (2026-12-15: a start restarted it, and the question came before it was ready)
  if (PH.askUntil && Date.now() < PH.askUntil) return
  if (!PH.asked) {
    PH.asked = true
    PH.askUntil = Date.now() + 3200
    try { FT = FT || pmod('@system.filetrans') } catch (e) { FT = null }
    try { SERVER = SERVER || pmod('@system.server'); MC = MC || pmod('@system.messageChannel') } catch (e) { console.log('phone: no modules ' + e); return }
    try { MC.on('server-worker', onPhone) } catch (e) { console.log('phone: mc.on threw ' + e) }
    PH.listening = true
    const t = Date.now()
    phoneSend({ t: 'ping', rand: watchRand() })
    setTimeout(() => {
      if (PH.heardAt && PH.heardAt >= t) { PH.started = true; console.log('phone: script already running'); phoneSend({ t: 'hello', v: '9.1.46', rand: watchRand(), holdS: shownHoldS() }); return }
      diag('ping: no answer'); PH.startAt = 0; phoneInit()
    }, 3000)
    return
  }
  try { SERVER = SERVER || pmod('@system.server'); MC = MC || pmod('@system.messageChannel') } catch (e) { console.log('phone: no modules ' + e); return }
  try { FT = FT || pmod('@system.filetrans') } catch (e) { FT = null }
  if (!PH.listening) { PH.listening = true; try { MC.on('server-worker', onPhone) } catch (e) { console.log('phone: mc.on threw ' + e) } }
  PH.started = true
  const hello = () => phoneSend({ t: 'hello', v: '9.1.46', rand: watchRand(), holdS: shownHoldS() }).then((r) => { console.log('phone: hello ' + (r.ok ? 'sent' : 'not sent ' + r.code) + ' in ' + r.ms + ' ms'); diag('hello ' + (r.ok ? 'OK' : 'NG ' + r.code)) })
  try {
    SERVER.start({
      success: (d) => { console.log('phone: script started ' + JSON.stringify(d)); diag('start ' + JSON.stringify(d).slice(0, 24)); setTimeout(hello, 1500) },
      fail: (d, c) => { console.log('phone: script start failed ' + JSON.stringify(d) + ' ' + c); diag('start NG ' + JSON.stringify(d).slice(0, 20) + ' ' + c); setTimeout(hello, 1500) },
    })
  } catch (e) { console.log('phone: start threw ' + e) }
}
// iOS freezes a background app ~30 s after the last Bluetooth traffic (SDK private notes, "the
// keepalive"); a message from the watch wakes it. While a conversation is going (a question in the
// last 2 min, Muse thinking or talking, a held question) the watch sends one every NUDGE_MS.
// 9.1.25 (keep Muse awake only around app use): while the app is shown and
// was used in the last KEEPMUSE.min() minutes (not in the in-app standby drawing), the nudge goes every
// NUDGE_MS with shown:1 and holdS (what is left of those minutes); the phone holds the Muse session that
// long. A screen that is only on does not count (a private note 1-1, 5-1; 9.1.25 review: before, every
// shown nudge held 10 min, so "がめん ずっと" or charging kept Muse up for hours). onHide sends
// {t:'hidden', holdS}; after that the dim loop nudges once a minute for that long (best effort: the system
// may stop the app's JS, and iOS freezes WearPro after ~30 s).
// 9.1.25 review 2: the hold after hide is at most the chosen minutes (KEEPMUSE.hideS: "Muse おきる 2 ふん"
// holds 2 min after hide, not 10; a private note 5-1 holdAfterHideMin). 10 min (KEEP_AFTER_HIDE_S) stays
// the most, also for "ずっと". The minutes are chosen in the app.
const NUDGE_MS = 10000
const KEEP_AFTER_HIDE_S = 600
// S.shownAt counts as a use (the app coming to the screen). 9.1.25 review 2 (postponed): if
// onShow comes at every wrist raise this wakes Muse at every look (a private note 1-1: a screen that is only on does not
// count). The 2026-12-17 log has 11 'page: shown' and 0 'page: hidden' lines, so it is likely only when the
// app opens; to be checked in a real-watch log.
function lastUseAt() { return Math.max(S.touchAt || 0, PH.lastUse || 0, S.shownAt || 0) }
// seconds the phone should still hold Muse for the shown app (0: none)
function shownHoldS() { return S.shown ? KEEPMUSE.holdS(Date.now() - lastUseAt(), S.standby, KEEP_AFTER_HIDE_S) : 0 }
function phoneNudge() {
  if (!PHONE || !PH.started || S.stream) return             // a streamed recording is traffic already
  const holdS = shownHoldS()
  if (holdS > 0) { phoneSend({ t: 'nudge', shown: 1, holdS }, 1500); return }
  const active = ['called', 'listen', 'think', 'talk'].includes(S.mode) || vqBusy() || PH.held || (PH.lastUse && Date.now() - PH.lastUse < 120000)
  if (active) phoneSend({ t: 'nudge' }, 1500)
}
// the app came to the screen: tell a running phone script (it holds and warms the Muse session), or
// start the phone link (ping first; a running script answers and gets hello)
function phoneShown() {
  if (!PHONE) return
  PH.hiddenAt = 0
  if (PH.started) { phoneSend({ t: 'shown', holdS: shownHoldS() }); return }
  phoneInit()
  // phoneInit's own retry after a silent ping lands inside its 3.2 s ask window and returns: try once more
  later(3600, () => { if (!PH.started && S.shown) phoneInit() }, S.base)
}
function phoneHidden() {
  if (!PHONE || !PH.started) return
  PH.hiddenAt = Date.now()
  PH.hideHoldS = KEEPMUSE.hideS(KEEP_AFTER_HIDE_S)
  phoneSend({ t: 'hidden', holdS: PH.hideHoldS })
  console.log('keepawake: app hidden; asking the phone to hold Muse ' + PH.hideHoldS + ' s (best effort)')
}
// from the dim loop (once a minute while hidden, if the app's JS still runs)
function hiddenNudge() {
  if (!PHONE || !PH.started || !PH.hiddenAt || S.shown) return
  if (Date.now() - PH.hiddenAt > (PH.hideHoldS || KEEP_AFTER_HIDE_S) * 1000) return
  phoneSend({ t: 'nudge', hidden: 1 }, 1500)
}
function sleepHint() {
  talk({ text: 'Muse はいま ねているみたい。iPhone の Muse アプリで ひとこと話しかけると おきるよ。おきたら しらせるね', voice: 'sorry' })
}
// with the phone route built in, every question goes to the phone (2026-12-15: a question asked just
// after opening the app went to the Mac stand-in, which only says it heard you)
function wantPhone() {
  if (!PHONE) return false
  PH.lastUse = Date.now()
  if (PH.fails >= 3 && PH.failAt && Date.now() - PH.failAt > 60000) PH.fails = 0
  if (!(PH.ready && PH.paired)) { phoneInit(); if (PH.started) phoneSend({ t: 'ping', rand: watchRand() }) }
  else phoneSend({ t: 'warm' })        // the phone opens the Muse session while we record
  return true
}
// waits up to `ms` for the phone to say it is ready and paired
async function phoneReady(ms) {
  const t = Date.now()
  while (!(PH.ready && PH.paired) && Date.now() - t < ms) {
    phoneInit()
    if (PH.started) phoneSend({ t: 'ping', rand: watchRand() })
    await wait(1500)
  }
  return PH.ready && PH.paired
}
// ---- sending the voice while it is being recorded (9.1.7)
// The recorder writes the .pcm file as it goes; every STREAM_MS the new bytes are read, turned into
// 8-bit mu-law (half the size: 8 KB/s, below the ~10 KB/s the link carries) and sent as parts at once.
// When the recording stops only the last second is left to send. Anything that does not work (the file
// cannot be read while recording, the phone is not ready) leaves the old way: the whole WAV after it.
const STREAM_MS = 700
function ulawByte(s) {
  let sign = 0
  if (s < 0) { sign = 0x80; s = -s }
  if (s > 32635) s = 32635
  s += 0x84
  let exp = 7
  for (let m = 0x4000; (s & m) === 0 && exp > 0; exp--, m >>= 1) {}
  return ~(sign | (exp << 4) | ((s >> (exp + 3)) & 0x0f)) & 0xff
}
function toUlaw(pcm) {     // Uint8Array of 16-bit little-endian samples -> Uint8Array of mu-law bytes
  const n = pcm.length >> 1, out = new Uint8Array(n)
  for (let i = 0; i < n; i++) { let v = pcm[2 * i] | (pcm[2 * i + 1] << 8); if (v & 0x8000) v -= 0x10000; out[i] = ulawByte(v) }
  return out
}
// 9.1.28: where the talk ends. Every streamed read
// is cut into 20 ms blocks; a block is speech when its mean level is VAD_OVER_DB over the quietest blocks so far
// (the floor starts at -54 dBFS, as the talk may begin at once, and creeps up 2.5 dB/s to follow a louder room)
// and above VAD_MIN_DB. After speech (3 blocks in a row,
// past the first 200 ms), VAD_END_MS without speech ends the question. Reads come every 0.7 s, so it ends
// 1.2-1.9 s after the last word; before 9.1.28 every question took the full 10 s (2026-12-18: 1 s of words).
// Levels from one phone log: room about -45 dBFS, speech -27 dBFS.
// 9.1.46: in a quiet room spoken words reach only -37..-47 dBFS (loudest block per 0.5 s), so
// the floor of the bar is -50 now (was -45: the first question then ran the full 10 s, "none heard"); the room
// was -64..-69, its bumps up to -49 (single blocks).
const VAD_BLOCK = 160, VAD_END_MS = 1200, VAD_MIN_DB = -50, VAD_OVER_DB = 9, VAD_KEEP_MS = 400
// 9.1.30: once words are heard, the file is read every STREAM_FAST_MS (not 700), so the end is seen sooner
const STREAM_FAST_MS = 300
// 9.1.46: no words at all in the first VAD_NONE_MS: the question ends there and is not sent (2026-12-18: 15 of
// 31 recordings ran the full 10 s with words 2-4% of the time, e.g. the crown turned and nobody spoke, and that
// quiet went to Muse). `none` is false while the function button is held down (then the let-go ends it).
// 9.1.46: three spoken questions were ended as "no words" after 3 s. Now it waits 4 s of
// sound, and only ends when hardly anything was loud (VAD_NONE_LOUD blocks over the bar, even apart): words
// that never made 3 blocks in a row still count. v.line keeps the loudest block of each 500 ms for the log.
const VAD_NONE_MS = 4000, VAD_NONE_LOUD = 3
function vadNew() { return { noise: VAD_MIN_DB - VAD_OVER_DB, run: 0, heard: false, quiet: 0, ms: 0, speechMs: 0, done: false, peak: -99, none: false, loud: 0, line: [] } }
function vadFeed(v, pcm, noneOk) {   // pcm: 16-bit little-endian bytes; true once the question has ended
  const n = pcm.length >> 1
  for (let b = 0; b + VAD_BLOCK <= n; b += VAD_BLOCK) {
    let sum = 0
    for (let i = b; i < b + VAD_BLOCK; i++) { let s = pcm[2 * i] | (pcm[2 * i + 1] << 8); if (s & 0x8000) s = 0x10000 - s; sum += s }
    const db = sum > 0 ? 20 * Math.log(sum / VAD_BLOCK / 32768) / Math.LN10 : -99
    v.ms += 20
    if (db > v.peak) v.peak = db
    const li = Math.floor((v.ms - 20) / 500)
    if (li < 24) v.line[li] = Math.max(v.line[li] == null ? -99 : v.line[li], Math.round(db))
    if (db < v.noise) v.noise = db; else v.noise += 0.05
    if (v.ms > 200 && db > Math.max(VAD_MIN_DB, v.noise + VAD_OVER_DB)) {
      v.run++; v.quiet = 0; v.loud++
      if (v.run >= 3) { v.heard = true }
      if (v.heard) v.speechMs += 20
    } else {
      v.run = 0
      if (v.heard) { v.quiet += 20; if (v.quiet >= VAD_END_MS) { v.done = true; return true } }
    }
    if (!v.heard && v.run === 0 && noneOk !== false && v.ms >= VAD_NONE_MS && v.loud < VAD_NONE_LOUD) { v.none = true; v.done = true; return true }
  }
  return false
}
// the bytes that may go now: all of them, except quiet past VAD_KEEP_MS after the words (it may be the end)
function holdSafe(st) {
  const v = st.vad
  if (v && v.heard && v.quiet > VAD_KEEP_MS) return Math.min(st.pos, Math.round((v.ms - v.quiet + VAD_KEEP_MS) * 16))
  return st.pos
}
function startStream(uri) {
  const st = { id: 'q' + Date.now().toString(36), uri, pos: 0, parts: [], buf: null, sent: 0, slow: 0, reads: 0, empty: 0,
    flying: [], ok: true, ignoresPos: null, head: null, t0: Date.now(), timer: null, busy: false, why: '',
    waiting: [], maxFly: 0, maxRead: 0, vad: vadNew(), sizes: [], during: 0, cutAt: null, kept: 0, fast: false }
  phoneSend({ t: 'vstart', id: st.id, rate: PCM_RATE, enc: 'ulaw', stream: true, rand: watchRand() })
  const queue = (u8, last) => {
    // collect mu-law bytes; send a part when PART_BYTES are ready (or all of it at the end)
    st.buf = st.buf ? concat2(st.buf, u8) : u8
    while (st.buf && (st.buf.length >= PART_BYTES || (last && st.buf.length))) {
      const piece = st.buf.subarray(0, PART_BYTES)
      st.buf = st.buf.length > PART_BYTES ? st.buf.slice(PART_BYTES) : null
      const i = st.parts.length
      st.parts.push(piece.slice())
      send(i)
    }
  }
  // 9.1.30: send the held PCM up to byte `upTo` (st.kept = bytes sent so far)
  const release = (upTo) => {
    const n = Math.min(st.hold ? st.hold.length : 0, (upTo - st.kept) & ~1)
    if (n <= 0) return
    queue(toUlaw(st.hold.subarray(0, n)), false)
    st.hold = st.hold.slice(n)
    st.kept += n
  }
  st.release = release
  // 2026-12-17: the app died while streaming the second question with 5 parts in flight and
  // reads taking 0.5 s (the JS fell behind: its own clock ran 7 s late). Like sendParts, at most
  // STREAM_FLY parts are in flight now; the rest wait their turn.
  const STREAM_FLY = 3
  const send = (i) => {
    if (st.flying.length >= STREAM_FLY) { st.waiting.push(i); return }
    const p = phoneSend({ t: 'vpart', id: st.id, i, b64: b64(st.parts[i]) })
    p.then((r) => {
      if (!r.ok) st.slow++; st.sent++; st.flying.splice(st.flying.indexOf(p), 1)
      if (st.waiting.length) send(st.waiting.shift())
    })
    st.flying.push(p)
    if (st.flying.length > st.maxFly) st.maxFly = st.flying.length
  }
  const pull = async (last) => {
    if (st.busy || !st.ok) return
    st.busy = true
    try {
      // ask only for about what can be new: 16 bytes/ms since the start, plus a margin (2026-12-15
      // the app froze on the second question; a 400 KB length on every read is the suspect)
      // at most 16 KB a read (1 s of voice, 0.7 s apart): small steps keep the watch's JS responsive
      const want = Math.max(4096, Math.min(16000, (Date.now() - st.t0) * 16 - st.pos + 8192))
      const tr = Date.now()
      const d = await file.read({ uri: st.uri, position: st.pos, length: last ? 16000 : want })
      let u = d ? new Uint8Array(d) : new Uint8Array(0)
      st.reads++
      if (Date.now() - tr > st.maxRead) st.maxRead = Date.now() - tr
      st.lastGot = u.length
      // a reader that ignores `position` gives the whole file again: then take what is past st.pos
      if (st.pos > 0 && u.length >= st.pos && st.head && st.ignoresPos !== false) {
        let same = true
        for (let k = 0; k < st.head.length; k++) if (u[k] !== st.head[k]) { same = false; break }
        if (same) { if (st.ignoresPos === null) console.log('phone: the reader ignores position; slicing'); st.ignoresPos = true; u = u.subarray(st.pos) }
        else if (st.ignoresPos === null) st.ignoresPos = false
      }
      if (!st.head && u.length >= 16) st.head = u.slice(0, 16)
      const even = last ? u.length - (u.length & 1) : u.length - (u.length & 1)
      if (even > 0) {
        st.pos += even
        const chunk = u.subarray(0, even)
        // 9.1.28: the end of speech ends the question (not while the function button is held down).
        // 9.1.29: the reads after the stop are measured too (for the log), they only cannot end it
        if (st.reads <= 24) st.sizes.push(Math.round((Date.now() - st.t0) / 100) / 10 + 's:' + even + (last ? 'L' : ''))
        if (!last) st.during += even
        // 9.1.30: the quiet after the words is held back, not sent at once: the link carries ~10 KB/s, so
        // 1-2 s of quiet cost 1-2 s before the phone has the question. Past VAD_KEEP_MS of quiet the bytes
        // wait in st.hold; words again send them after all; the end of speech drops them.
        st.hold = st.hold && st.hold.length ? concat2(st.hold, chunk) : chunk.slice()
        if (st.vad && !st.vad.done && vadFeed(st.vad, chunk, !(S.fnHeld && S.keyUpSeen)) && !last) {
          const v = st.vad
          st.cutAt = holdSafe(st)
          if (v.none) console.log('listen: no words in the first ' + VAD_NONE_MS + ' ms (room ' + Math.round(v.noise) + ' dBFS, loudest ' + Math.round(v.peak) + ', ' + v.loud + ' loud blocks, loudest per 0.5 s ' + v.line.join(' ') + '): the question ends and is not sent')
          else console.log('listen: the end of speech: ' + VAD_END_MS + ' ms quiet after ' + v.speechMs + ' ms of speech, at ' + v.ms + ' ms (room ' + Math.round(v.noise) + ' dBFS, loudest ' + Math.round(v.peak) + ')')
          // held down: the let-go ends it (only once a keyup has ever come; a watch without keyups never holds it)
          if (!(S.fnHeld && S.keyUpSeen)) setTimeout(() => stopListening(), 0)
        }
        if (st.vad.heard && !st.fast && !last && st.timer && !st.finishing) { st.fast = true; clearInterval(st.timer); st.timer = setInterval(() => { pull(false) }, STREAM_FAST_MS) }
        release(st.cutAt != null ? Math.min(st.cutAt, holdSafe(st)) : holdSafe(st))
      }
      else st.empty++
      if (!last && st.empty >= 5 && st.pos === 0) { st.ok = false; st.why = 'the file stays empty while recording' }
    } catch (e) { st.ok = false; st.why = 'read ' + why(e) }
    st.busy = false
  }
  st.timer = setInterval(() => { pull(false) }, STREAM_MS)
  st.finish = async () => {
    st.finishing = true
    clearInterval(st.timer)
    while (st.busy) await wait(50)
    // the rest of the file in 16 KB reads, until a read comes back short
    // 9.1.30: ended by the end of speech, the rest of the file is the quiet that is cut anyway;
    // otherwise (a tap, the 10 s cap) everything is read and sent, the held quiet too
    if (st.cutAt == null) { for (let k = 0; st.ok && k < 30; k++) { st.lastGot = 0; await pull(true); if (st.lastGot < 16000) break } ; release(st.pos) }
    else release(st.cutAt)
    queue(new Uint8Array(0), true)
    while (st.flying.length || st.waiting.length) await (st.flying.length ? Promise.race(st.flying) : wait(50))
    console.log('phone: streamed ' + st.parts.length + ' parts (' + st.pos + ' pcm bytes, ' + st.reads + ' reads, slowest ' + st.maxRead + ' ms, at most ' + st.maxFly + ' in flight, ' + st.slow + ' not confirmed), ' +
      (st.ok ? 'ok' : 'stopped: ' + st.why) + ', ' + (Date.now() - st.t0) + ' ms after the start, speech ' + (st.vad.heard ? st.vad.speechMs + ' ms' : 'none heard') + ', loudest per 0.5 s ' + st.vad.line.join(' '))
    // 9.1.29: how much of the recording could be read while it was still recording (the end of speech needs it)
    console.log('listen: ' + st.during + ' of ' + st.pos + ' bytes read while recording; room ' + Math.round(st.vad.noise) + ' dBFS, loudest ' + Math.round(st.vad.peak) + ', reads ' + st.sizes.join(' '))
    if (st.cutAt != null) console.log('listen: ' + Math.max(0, st.pos - st.kept) + ' bytes of quiet after the words not sent')
    if (st.ok && st.parts.length) await phoneSend(withQuiet({ t: 'vend', id: st.id, parts: st.parts.length, bytes: st.kept }))
    return st.ok && st.parts.length > 0
  }
  // 9.1.46: nothing heard: stop reading, send nothing more, and tell the phone to forget the parts
  st.drop = () => {
    st.finishing = true
    clearInterval(st.timer)
    st.waiting.length = 0
    phoneSend(withQuiet({ t: 'vend', id: st.id, none: true }))
  }
  st.resend = async (list) => {
    for (const i of list) if (st.parts[i]) send(i)
    while (st.flying.length || st.waiting.length) await (st.flying.length ? Promise.race(st.flying) : wait(50))
    await phoneSend(withQuiet({ t: 'vend', id: st.id, parts: st.parts.length, bytes: st.kept }))
  }
  return st
}
function concat2(a, b) { const o = new Uint8Array(a.length + b.length); o.set(a, 0); o.set(b, a.length); return o }

// the recording as base64 parts, 4 messages in flight; `only`: the part numbers the phone asked for again
async function sendParts(id, b, only) {
  const parts = Math.ceil(b.length / PART_BYTES)
  const list = only || Array.from({ length: parts }, (_, i) => i)
  if (!only) await phoneSend({ t: 'vstart', id, rate: PCM_RATE, bytes: b.length, parts, rand: watchRand() })
  const t0 = Date.now()
  let k = 0, slow = 0
  const flying = []
  while (k < list.length || flying.length) {
    while (flying.length < 4 && k < list.length) {
      const i = list[k++]
      const p = phoneSend({ t: 'vpart', id, i, b64: b64(b.subarray(i * PART_BYTES, (i + 1) * PART_BYTES)) })
      p.then((r) => { if (!r.ok) slow++; flying.splice(flying.indexOf(p), 1) })
      flying.push(p)
    }
    await Promise.race(flying)
  }
  console.log('phone: sent ' + list.length + ' parts in ' + (Date.now() - t0) + ' ms (' + slow + ' not confirmed)')
  await phoneSend(withQuiet({ t: 'vend', id }))
}
async function phoneBrain(clip) {
  const id = 'q' + Date.now().toString(36)
  if (quietNow()) console.log('phone: sound chosen as 0 (おと なし): asking for the text only, no reply voice')
  // hear() hands over only where the recording is (9.1.23); the WAV is made only if it has to be sent whole
  let b = clip && clip.lazyPcm ? null : new Uint8Array(clip)
  const wavNow = async () => {
    if (b) return b
    const d = await file.read({ uri: clip.lazyPcm })
    S.recBytes = d ? d.byteLength : 0
    console.log('step: read whole recording ' + S.recBytes + ' bytes (not streamed)')
    b = wavOf(d)
    return b
  }
  const t0 = Date.now()
  const st = S.stream; S.stream = null
  if (st) {
    // the voice went (mostly) while recording: finish it, then fill any gaps the phone names
    const isT = (x) => x.id === st.id && ['thinking', 'vmissing', 'error'].includes(x.t)
    let m1 = null
    if (await st.finish()) {
      for (let round = 0; round < 4; round++) {
        m1 = await phoneWait(isT, 10000)
        if (m1 && m1.t === 'vmissing' && !m1.all && m1.list) { console.log('phone: ' + m1.list.length + ' streamed parts missing, round ' + (round + 1)); await st.resend(m1.list); m1 = null; continue }
        break
      }
    }
    if (m1 && m1.t === 'thinking') {
      console.log('phone: voice handed over ' + (Date.now() - t0) + ' ms after recording')
      return phoneAnswer(st.id, t0)
    }
    console.log('phone: streaming did not work (' + (m1 ? m1.t + ' ' + (m1.why || '') : 'no answer') + '); sending the whole recording')
  }
  if (!(await phoneReady(15000))) { PH.fails++; PH.failAt = Date.now(); throw new Error('phone not ready') }
  // 9.1.46: the phone script was restarting (a new version); the streamed question reached it late and
  // was taken ("thinking" for the stream's id), while the whole recording, sent again under a new id, got
  // "busy": the watch said sorry and the answer to the first came to nobody. A late "thinking" for the
  // stream's id now counts: that question goes on, and nothing is sent again.
  const late = st && st.id
  const lateTaken = (x) => !!late && x.id === late && x.t === 'thinking'
  const lateGo = (why) => { console.log('phone: the streamed question was taken after all (' + why + ', ' + (Date.now() - t0) + ' ms); its answer is used'); return phoneAnswer(late, t0) }
  if (late && await phoneWait(lateTaken, 0)) return lateGo('before sending again')
  await wavNow()
  const isTurn = (x) => (x.id === id && ['thinking', 'vmissing', 'error'].includes(x.t)) || lateTaken(x)
  let m = null
  // first try once per run: hand the .pcm file over whole (filetrans), as the translate app does
  if (PH.pushOk !== false && FT && typeof FT.push === 'function') {
    try {
      const r = await Promise.race([Promise.resolve(FT.push({ local: REC_PCM, remote: REC_PCM })).then(() => 'ok', (e) => 'fail ' + JSON.stringify(e)), wait(15000).then(() => 'timeout')])
      console.log('phone: file push ' + r + ' in ' + (Date.now() - t0) + ' ms')
      if (r === 'ok') {
        await phoneSend(withQuiet({ t: 'vend', id, file: REC_PCM, bytes: S.recBytes || 0, rate: PCM_RATE, rand: watchRand() }))
        m = await phoneWait(isTurn, 8000)
      }
    } catch (e) { console.log('phone: file push threw ' + e) }
    if (m && lateTaken(m)) { /* the streamed one was taken: the push itself is not judged */ }
    else { PH.pushOk = !!(m && m.t === 'thinking'); if (!PH.pushOk) m = null }
  }
  // otherwise base64 parts; the phone names what is missing, up to three more rounds
  for (let round = 0; !m && round < 4; round++) {
    await sendParts(id, b, round ? (m0 && m0.list) : null)
    var m0 = await phoneWait(isTurn, 10000)
    if (m0 && m0.t === 'vmissing' && !m0.all) { console.log('phone: ' + m0.list.length + ' parts missing, round ' + (round + 1)); continue }
    m = m0
    if (m && m.t === 'vmissing') { m = null; continue }
    break
  }
  if (m && m.t === 'thinking' && m.id === late) return lateGo('while sending again')
  // "busy" for the new id: the phone is on the streamed one; its "thinking" may come a moment later
  if (late && m && m.t === 'error' && /busy/.test(String(m.why || ''))) { const lt = await phoneWait(lateTaken, 5000); if (lt) return lateGo('the new id was busy') }
  if (!m || m.t !== 'thinking') { PH.fails++; throw new Error(m ? m.why || m.t : 'phone silent') }
  console.log('phone: voice handed over in ' + (Date.now() - t0) + ' ms')
  return phoneAnswer(id, t0)
}
// ---- the reply voice in pieces (9.1.9): the phone pushes muse_reply_pK.mp3 files while Muse is still
// making the voice; they play one after another (onended, or their length if that never fires)
function vqNew(id) { S.vq = { id, parts: {}, next: 0, playing: false, go: false, finished: false, failed: false, tok: 0, t0: Date.now(), first: 0, call: CALLF.on }; return S.vq }
// a piece's length in ms: audio_part.ms, else for a WAV piece (2026-12-17: the live-call reply sends 8 kHz 16-bit
// WAV) its bytes after the 44-byte header, else 3 s; only for the timer that stands in for a missing onended
function pieceMs(p) {
  if (p.ms > 0) return p.ms
  if (/\.wav$/i.test(String(p.uri || '')) && p.bytes > 44) return Math.round((p.bytes - 44) * 1000 / (2 * (p.rate || PCM_RATE)))
  return 3000
}
function vqAdd(o) {
  const q = S.vq
  if (!q || q.id !== o.id || q.finished) return
  q.parts[o.k] = o
  if (!q.first) { q.first = Date.now(); console.log('phone: first voice piece ' + (q.first - q.t0) + ' ms after the text wait began') }
  vqPump()
}
function vqStop(why) {
  const q = S.vq
  if (!q || q.finished) return
  q.finished = true; q.playing = false; q.tok++
  console.log('phone: voice ' + why + ' (' + q.next + ' pieces played)')
  try { if (S.player) { S.player.onended = null; S.player.onplay = null; S.player.onerror = null } } catch (e) {}
  memNow('after the answer')
}
function vqPump() {
  const q = S.vq
  if (!q || !q.go || q.playing || q.finished) return
  const p = q.parts[q.next]
  if (!p) { if (q.failed) vqStop('stopped: a piece did not arrive'); else if (q.endAt && !q.dryAt) q.dryAt = Date.now(); return }
  if (!p.uri) { vqStop('done'); return }
  const tok = ++q.tok
  q.playing = true
  // 9.1.24 (a private note): the gap between pieces in ms (the log's clock has only seconds), whether
  // it waited for the piece, and whether the phone cut it in a pause (audio_part.pause of the last piece)
  const t0 = Date.now()
  if (q.endAt) {
    const prev = q.parts[q.next - 1]
    console.log('phone: piece ' + q.next + ' play() ' + (t0 - q.endAt) + ' ms after the last ended by ' + q.endBy +
      (q.dryAt ? ', ' + (t0 - q.dryAt) + ' ms of it waiting for the piece' : '') +
      (prev && prev.pause ? ', cut in a ' + prev.pause + ' ms pause (' + (prev.drop || 0) + ' ms left out)' : ', cut inside a word'))
  }
  q.dryAt = 0
  let timer = 0
  const end = (by) => {
    if (q.tok !== tok || q.finished) return
    clearTimeout(timer)
    q.tok++; q.playing = false; q.endAt = Date.now(); q.endBy = by
    if (q.lab) q.lab('end', q.next, by)
    const was = q.parts[q.next]
    q.next++
    if (was && was.last) { vqStop('done'); return }
    vqPump()
  }
  voice('', p.uri)
  const pms = pieceMs(p)
  timer = setTimeout(() => end('timer'), pms + 600)       // in case onended does not come
  try {
    S.player.onended = () => end('onended')
    // the length counts from the real start, so a slow start does not cut the piece short
    S.player.onplay = () => {
      if (q.tok !== tok) return
      if (q.lab) q.lab('play', q.next)
      if (!q.startLogged) { q.startLogged = true; console.log('phone: the player started ' + (Date.now() - t0) + ' ms after play()') }
      clearTimeout(timer); timer = setTimeout(() => end('timer'), pms + 300)
    }
    // logged only (2026-12-17 lab): a format the player does not take shows here; the timer still moves on
    S.player.onerror = function (e, c) { if (q.tok === tok) console.log('phone: piece ' + q.next + ' player error ' + labErr(e, c)) }
  } catch (e) {}
}
const vqBusy = () => !!(S.vq && S.vq.go && !S.vq.finished)

async function phoneAnswer(id, t0) {
  vqNew(id)
  // the text comes first (answer_text), the voice follows in pieces (audio_part)
  const a = await phoneWait((x) => x.id === id && (x.t === 'answer_text' || x.t === 'answer' || x.t === 'error'), 120000)
  if (!a) { PH.fails++; PH.failAt = Date.now(); vqStop('no text'); throw new Error('phone slow') }
  if (a.t === 'error' && a.held) {
    PH.held = id
    console.log('phone: Muse asleep, question ' + id + ' held for ' + a.holdS + ' s')
    S.wakeText = 'Muse がねてるの。iPhone の Muse アプリで ひとこと話しかけて おこしてね'
    const b = await phoneWait((x) => x.id === id && (x.t === 'answer_text' || x.t === 'answer' || x.t === 'held_drop' || (x.t === 'error' && !x.held)), ((a.holdS || 180) + 30) * 1000)
    PH.held = null; S.wakeText = ''
    if (!b || b.t === 'held_drop') { phoneSend({ t: 'drop_held' }); vqStop('asleep'); const er = new Error('Muse asleep'); er.asleep = true; throw er }
    return phoneAnswerFrom(b, id, t0)
  }
  return phoneAnswerFrom(a, id, t0)
}
function phoneAnswerFrom(a, id, t0) {
  if (a.t === 'error') { PH.fails++; PH.failAt = Date.now(); vqStop('error'); const er = new Error(a.why || 'muse'); er.asleep = !!a.asleep; throw er }
  PH.fails = 0
  S.heard = a.heard || ''
  console.log('phone: text here, turn ' + (Date.now() - t0) + ' ms')
  return { text: a.text || '…', vq: S.vq }
}
if (PHONE) setTimeout(phoneInit, 1500)

// ---------------------------------------------------------------- voice
//
// The watch has no speech synthesis, so every line is a recorded clip in
// /assets/voice/<id>.mp3 (made by tools/make_voice.py). Clip lengths in ms
// are filled in by tools/gen_ux.py from src/assets/voice.json.
const VOICE_MS = {} // filled by gen_ux

// ---- pure: begin. Plain functions with no watch modules: inwatch/js/test/unit/life_pure.test.mjs runs this
// block in Node. 9.1.24 (private_notes, a private note).
//
// Muse's own volume, set in the app (long press or a tap on the clock opens the panel; the crown while the
// panel is open or while Muse talks). storage 'muse.appStep' 0..15. Until it is set there, Muse follows the
// owner's step but never above 5 (the 9.1.23 rule); after that it uses the chosen step exactly.
const APPSTEP_KEY = 'muse.appStep'
function createVolume(env) {
  const N = 15
  let step = null, timer = null
  try { const v = env.storage.get(APPSTEP_KEY); if (typeof v === 'number' && v >= 0 && v <= N) step = Math.round(v) } catch (e) {}
  function set(n) {
    const v = Math.max(0, Math.min(N, Math.round(n)))
    if (v === step) return step
    step = v
    try { env.storage.set(APPSTEP_KEY, step) } catch (e) {}
    // crown turns come fast: apply once they pause (250 ms)
    if (timer) env.clearTimeout(timer)
    timer = env.setTimeout(() => { timer = null; env.apply(step) }, 250)
    return step
  }
  return {
    chosen: () => step != null,
    // the step Muse should speak at, given the owner's step (null: not known)
    want: (owner) => (step != null ? step : Math.min(owner == null ? 5 : owner, 5)),
    get: () => step,
    set,
    by: (k, cur) => set((step != null ? step : Math.min(cur == null ? 5 : cur, 5)) + k),
    // 15 cells as one text line: no new images, one binding
    bar: (n) => '●'.repeat(n) + '○'.repeat(N - n),
    label: (n) => (n === 0 ? 'おと なし' : 'おと ' + n + ' / ' + N),
  }
}
// 9.1.26 (idea from a review of the official Muse Charm): with the sound
// chosen as 0 in the app (おと なし), the phone asks Muse for the text only, no reply voice: the answer
// comes sooner and no MP3 pieces come over the link or into the watch's memory. Not chosen = not quiet.
function quietNow() { return VOLC.chosen() && VOLC.get() === 0 }
// 2026-12-17 lab: withCall (the test switch {"call": true}, see the lab section) adds call:true to the same vends
function withQuiet(o) { if (quietNow()) o.quiet = true; return withCall(o) }
// an ON/OFF switch kept in storage
function createSwitch(env, key, def, name) {
  let on = def
  try { const v = env.storage.get(key); if (v === true || v === false) on = v } catch (e) {}
  return {
    on: () => on,
    set(v) { on = !!v; try { env.storage.set(key, on) } catch (e) {} ; return on },
    toggle() { return this.set(!on) },
    label: () => name + (on ? ' ON' : ' OFF'),
  }
}
// murmurs (独り言): the lines Muse says by itself. OFF keeps them silent; answers and replies to a tap stay.
const MURMUR_KEY = 'muse.murmur'
const MURMUR_IDS = ['yawn', 'hello', 'work', 'done', 'wake']
function createMurmur(env) {
  const sw = createSwitch(env, MURMUR_KEY, true, 'ひとりごと')
  sw.allow = (id) => sw.on() || MURMUR_IDS.indexOf(id) < 0
  return sw
}
// the in-app "screen stays on" switch (a private note plan 1): no firmware change
const KEEPON_KEY = 'muse.keepOn'
// 9.1.25 review (private_notes 5-1): how long the shown app keeps
// Muse awake after the last use (a touch, the crown, a question, the app coming to the screen). Storage
// 'muse.keepMuseMin': 2 or 10 minutes, or 0 = all the while the app is shown (also in the in-app standby
// drawing: hours of a VM kept up, which the SDK does not do, private notes 1003-1005). It is set in the
// app; until it is set it is 10. No panel row for it yet; 9.1.25 review 2: set() and
// next() are there for that row (like createSwitch), so a change works at once, not only at the next start.
const KEEP_MUSE_KEY = 'muse.keepMuseMin'
const KEEP_MUSE_CHOICES = [2, 10, 0]
function createKeepMuse(env) {
  let min = 10
  try { const v = env.storage.get(KEEP_MUSE_KEY); if (KEEP_MUSE_CHOICES.indexOf(v) >= 0) min = v } catch (e) {}
  return {
    min: () => min,
    always: () => min === 0,
    // a stored or chosen value that is not one of the choices is ignored
    set(v) { if (KEEP_MUSE_CHOICES.indexOf(v) >= 0) { min = v; try { env.storage.set(KEEP_MUSE_KEY, min) } catch (e) {} } return min },
    next() { return this.set(KEEP_MUSE_CHOICES[(KEEP_MUSE_CHOICES.indexOf(min) + 1) % KEEP_MUSE_CHOICES.length]) },
    // seconds to hold after the app is hidden: the chosen minutes, at most maxS ("ずっと": maxS)
    hideS(maxS) { return min === 0 ? maxS : Math.min(maxS, min * 60) },
    // seconds the phone should still hold Muse, `since` ms after the last use; 0: no hold from "shown"
    holdS(since, standby, maxS) {
      if (min === 0) return maxS
      if (standby) return 0
      return Math.max(0, Math.round((min * 60000 - Math.max(0, since)) / 1000))
    },
    label: () => 'Muse おきる ' + (min === 0 ? 'ずっと' : min + ' ふん'),
  }
}

// walking: a path is cut into legs that each fit one 2.6 s transition at about the same speed, so a short
// move is not slow motion and a long one not a dash (9.1.23: every walk took 2.6 s)
const WALK = { MS: 2600, SPEED: 34 /* screen px per s at full size */, MIN: 18 }
function scaleAt(d) { return 0.45 + 0.55 * d }
function walkLegs(from, to) {
  const dx = to.x - from.x
  const dist = legDist(from, to)             // the feet move 144 px between far and near (placeT)
  if (dist < WALK.MIN) return [{ x: to.x, d: to.d }]
  const n = Math.max(1, Math.round(dist / (WALK.SPEED * WALK.MS / 1000)))
  const legs = []
  for (let i = 1; i <= n; i++) legs.push({ x: from.x + dx * i / n, d: from.d + (to.d - from.d) * i / n })
  return legs
}
// step cadence follows the size: a small (far) Muse takes quicker steps (175 ms far, 220 ms near)
function stepMs(d) { return Math.round(130 + 90 * scaleAt(d)) }
// where to stroll next: mostly a short way from where Muse stands, sometimes far, now and then home
function legDist(from, to) {
  return Math.sqrt((to.x - from.x) * (to.x - from.x) + ((to.d - from.d) * 144) * ((to.d - from.d) * 144)) / ((scaleAt(from.d) + scaleAt(to.d)) / 2)
}
// a spot too close for one walk (it would be slow motion) is picked again, up to 6 times
function pickSpot(pos, rnd, maxX) {
  let to = null
  for (let i = 0; i < 6; i++) { to = pickSpot1(pos, rnd, maxX); if (legDist(pos, to) >= 0.6 * WALK.SPEED * WALK.MS / 1000) break }
  return to
}
function pickSpot1(pos, rnd, maxX) {
  const r = rnd()
  let d
  if (r < 0.15) d = 1
  else if (r < 0.4) d = 0.05 + 0.25 * rnd()
  else d = Math.max(0, Math.min(1, pos.d + (rnd() - 0.5) * 0.6))
  const m = maxX(d)
  let x = r < 0.15 ? 0 : pos.x + (rnd() - 0.5) * m * 1.4
  x = Math.max(-m, Math.min(m, x))
  return { x, d }
}
// small things a standing creature does between activities
function idleFidget(rnd) {
  const r = rnd()
  if (r < 0.35) { const side = rnd() < 0.5 ? -1 : 1; return { kind: 'glance', eyes: side < 0 ? 'left' : 'right', head: [3 * side, 0], hold: Math.round(700 + 900 * rnd()), blinkAfter: rnd() < 0.6 } }
  if (r < 0.6) { const side = rnd() < 0.5 ? -1 : 1; return { kind: 'sway', roll: 2.5 * side, hold: 2200 } }
  if (r < 0.75) return { kind: 'up', eyes: 'up', head: [0, -2], hold: Math.round(900 + 600 * rnd()), blinkAfter: true }
  if (r < 0.85) return { kind: 'turn', frame: rnd() < 0.5 ? 'tp30' : 'tm30', hold: Math.round(900 + 800 * rnd()) }
  return { kind: 'still', hold: 0 }
}
// the next activity: the one just done counts a quarter, coming close counts double for a minute after a touch
function pickActivity(table, last, rnd, sinceTouchMs) {
  const t = table.map(([n, w]) => [n, n === last ? w * 0.25 : (n === 'approach' && sinceTouchMs < 60000 ? w * 2 : w)])
  let r = rnd() * t.reduce((a, x) => a + x[1], 0)
  for (const [n, w] of t) if ((r -= w) <= 0) return n
  return t[t.length - 1][0]
}
// ---- pure: end

// 2026-12-15: with the watch volume set low, Muse still spoke loudly: the player does not follow the
// system setting. The app's own level (VOL, 0..1) is set on the player before every clip, and the
// system's media volume is logged once so a later build can follow it.
const VOL_KEY = 'muse.volume'
let VOL = 0.35
try { const v = storage.get(VOL_KEY); if (typeof v === 'number' && v > 0 && v <= 1) VOL = v } catch (e) {}
function volumeProbe() {
  if (S.volLogged) return
  S.volLogged = true
  try {
    const show = (x) => console.log('volume: system media ' + JSON.stringify(x) + ', app level ' + VOL)
    const r = media.getVolume({ success: show, fail: (d, c) => console.log('volume: getVolume failed ' + JSON.stringify(d) + ' ' + c) })
    if (r !== undefined) { if (r && typeof r.then === 'function') r.then(show, (e) => console.log('volume: getVolume ' + e)); else show(r) }
  } catch (e) { console.log('volume: getVolume threw ' + e) }
}
function mediaVolume(v) {
  try { const r = media.setVolume({ value: v, volume: v, success: () => {}, fail: (d, c) => console.log('volume: setVolume failed ' + JSON.stringify(d) + ' ' + c) }); if (r && typeof r.then === 'function') r.then(null, (e) => console.log('volume: setVolume ' + e)) } catch (e) { console.log('volume: setVolume threw ' + e) }
}
function readMedia() {
  return new Promise((ok) => {
    try {
      const r = media.getVolume({ success: (x) => ok(x), fail: () => ok(null) })
      if (r !== undefined) { if (r && typeof r.then === 'function') r.then(ok, () => ok(null)); else ok(r) }
    } catch (e) { ok(null) }
  })
}
const volNum = (x) => typeof x === 'number' ? x : (x && typeof x === 'object' ? (typeof x.value === 'number' ? x.value : typeof x.volume === 'number' ? x.volume : null) : null)
// Media volume (2026-12-16). getVolume reads 0..1, but the reading was 0.9333 = 14/15, and
// setVolume({value: 0.35}) gave 0: setVolume takes a step of 0..15. So the app works in steps:
// while it is open the media volume is APP_STEP (5 of 15, a third), and the owner's step comes back
// when it is hidden. The first time, it sets the step it just read and reads back, to check the scale;
// if that does not read back the same, it leaves the volume alone. A volume found at 0 is set to 9.
const STEPS = 15, APP_STEP = 5, RESCUE_STEP = 9
const toStep = (v) => Math.max(0, Math.min(STEPS, Math.round(v * STEPS)))
// 2026-12-16: setVolume({value: 9}) left it at 0, so the form that works is still unknown. Each
// form below is tried with "about 60%" in its own units, reading back after each; the first one that
// moves the reading is kept (storage VOLFORM_KEY) and used from then on.
const VOLFORM_KEY = 'muse.volumeForm'
const VOL_FORMS = [
  { name: '{value: step}', set: (st) => media.setVolume({ value: st }) },
  { name: '(step)', set: (st) => media.setVolume(st) },
  { name: '{volume: step}', set: (st) => media.setVolume({ volume: st }) },
  { name: '{value: 0..1}', set: (st) => media.setVolume({ value: st / STEPS }) },
  { name: '(0..1)', set: (st) => media.setVolume(st / STEPS) },
  { name: '{volume: 0..1}', set: (st) => media.setVolume({ volume: st / STEPS }) },
  { name: '{value: 0..100}', set: (st) => media.setVolume({ value: Math.round(100 * st / STEPS) }) },
  { name: '(0..100)', set: (st) => media.setVolume(Math.round(100 * st / STEPS)) },
  { name: '{value: 0..1, volume: 0..1}', set: (st) => media.setVolume({ value: st / STEPS, volume: st / STEPS }) },
]
let VOLFORM = -1
try { const f = storage.get(VOLFORM_KEY); if (typeof f === 'number' && VOL_FORMS[f]) VOLFORM = f } catch (e) {}
async function setStep(n, form) {
  const f = VOL_FORMS[form == null ? VOLFORM : form]
  if (!f) return null
  try { const r = f.set(n); if (r && typeof r.then === 'function') await Promise.race([r, wait(1500)]) } catch (e) { console.log('volume: ' + f.name + ' threw ' + e); return null }
  await wait(300)
  return volNum(await readMedia())
}
async function findForm(target, cur) {
  for (let i = 0; i < VOL_FORMS.length; i++) {
    const now = await setStep(target, i)
    console.log('volume: tried ' + VOL_FORMS[i].name + ' with step ' + target + ' -> reads ' + now)
    if (now != null && Math.abs(now - cur) > 0.03 && toStep(now) === target) {
      VOLFORM = i
      try { storage.set(VOLFORM_KEY, i) } catch (e) {}
      console.log('volume: the form that works is ' + VOL_FORMS[i].name)
      return true
    }
  }
  console.log('volume: no form moved the media volume')
  return false
}
// 9.1.24: Muse's step is VOLC.want(owner's step): the one chosen in the app (storage 'muse.appStep'),
// raising too, or at most APP_STEP until one is chosen. Every change goes through the S.volBusy lock
// (emulator: a change made while findForm ran read back null, a private log).
const VOLC = createVolume({ storage, setTimeout: (f, ms) => setTimeout(f, ms), clearTimeout: (t) => clearTimeout(t), apply: () => appStepApply() })
const MUR = createMurmur({ storage })
const KEEP = createSwitch({ storage }, KEEPON_KEY, false, 'がめん ずっと')
const KEEPMUSE = createKeepMuse({ storage })
async function talkVolume(on) {
  if (S.volBusy) { if (!on) S.volOffLater = true; return }
  S.volBusy = true
  try {
    if (on) {
      const cur = volNum(await readMedia())
      if (cur == null) { console.log('volume: cannot read the media volume'); return }
      const step = toStep(cur)
      const owner = step === 0 ? RESCUE_STEP : step          // a volume found at 0 comes back as RESCUE_STEP
      const want = VOLC.want(owner)
      S.volNow = step
      console.log('volume: media volume reads ' + cur + ' (step ' + step + ' of ' + STEPS + '), Muse wants ' + want + (VOLC.chosen() ? ' (chosen in the app)' : '') + (VOLFORM >= 0 ? ', form ' + VOL_FORMS[VOLFORM].name : ', form not known yet'))
      let at = step
      if (VOLFORM < 0) {
        // learn the form with a step that differs from the reading: Muse's own if it can
        const target = want !== step ? want : (step < STEPS ? step + 1 : step - 1)
        if (!(await findForm(target, cur))) return
        at = target
      }
      if (at !== want) {
        const now = await setStep(want)
        console.log('volume: Muse speaks at step ' + want + ' (reads ' + now + '); the owner\'s step ' + owner + ' comes back on hide')
      }
      if (at !== want || at !== step) { if (S.volBack == null) S.volBack = owner }
      S.volNow = want
    } else if (S.volBack != null) {
      const back = S.volBack; S.volBack = null
      const now = await setStep(back)
      console.log('volume: owner\'s step ' + back + ' put back (reads ' + now + ')')
    }
  } finally {
    S.volBusy = false
    if (S.volOffLater) { S.volOffLater = false; S.volPend = false; talkVolume(false) }    // hidden while it was busy
    else if (S.volPend) { S.volPend = false; appStepApply() }                             // changed in the app meanwhile
  }
}
// the step chosen in the app, applied now (once the crown pauses); then a short clip to hear it
async function appStepApply() {
  if (!S.shown) return
  if (S.volBusy) { S.volPend = true; return }
  const n = VOLC.get()
  if (n == null) return
  if (VOLFORM < 0) { console.log('volume: step ' + n + ' kept; the form is not known yet (it is learned when the app opens)'); return }
  S.volBusy = true
  let now = null
  try {
    if (S.volBack == null) { const cur = volNum(await readMedia()); if (cur != null) { const st = toStep(cur); S.volBack = st === 0 ? RESCUE_STEP : st } }
    now = await setStep(n)
    S.volNow = n
    console.log('volume: step ' + n + ' chosen in the app (reads ' + now + '); the owner\'s step ' + S.volBack + ' comes back on hide')
  } finally {
    S.volBusy = false
    if (S.volOffLater) { S.volOffLater = false; S.volPend = false; talkVolume(false); return }
    if (S.volPend) { S.volPend = false; appStepApply(); return }
  }
  // a sample, but never over an answer, a recording or a call
  if (S.shown && n > 0 && !vqBusy() && !['called', 'listen', 'think', 'talk'].includes(S.mode)) voice('tap1')
}
function setLevel(p) {
  try { if (!S.volSeen) { S.volSeen = true; console.log('volume: player volume was ' + p.volume) } } catch (e) {}
  // no p.volume any more: it had no effect, and the two freezes came after clips played with it set
}
function voice(id, src) {
  if (!id && !src) return 0   // 9.1.46: words only
  // 2026-12-17 lab: while the playback lab runs, Muse's own clips stay silent (the lab owns the sound)
  if (id && LAB.running) return VOICE_MS[id] || 1500
  // 9.1.24: murmurs off -> the lines Muse says by itself stay silent (the mouth still moves as long)
  if (id && !src && !MUR.allow(id)) { console.log('murmur off: ' + id + ' not said'); return VOICE_MS[id] || 1500 }
  try {
    if (!S.player) S.player = media.createAudioPlayer()
    const p = S.player
    volumeProbe()
    try { p.stop() } catch (e) {}
    setLevel(p)
    p.src = src || '/assets/voice/' + id + '.mp3'
    p.play()
  } catch (e) {}
  return VOICE_MS[id] || 1500
}
function quiet() {
  vqStop('quiet')
  try { if (S.player) S.player.stop() } catch (e) {}
}

const rand = (a, b) => a + Math.random() * (b - a)
const pick = (list) => list[Math.floor(Math.random() * list.length)]

function later(ms, fn, bucket) {
  // a fired timeout leaves its bucket, so enter() never clears dead ids (each one printed a
  // "clear invalid timer ID" warning with a stack backtrace: 17-32 per activity change in the emulator)
  const list = bucket || S.act
  const h = { id: 0, t: 'timeout' }
  h.id = setTimeout(() => { const i = list.indexOf(h); if (i >= 0) list.splice(i, 1); fn() }, ms)
  list.push(h)
  return h.id
}
function every(ms, fn, bucket) {
  const id = setInterval(fn, ms)
  ;(bucket || S.act).push({ id, t: 'interval' })
  return id
}
// stops one every() / later() timer and takes it out of its bucket (no second clear later)
function stopTimer(id) {
  // not in a bucket: it fired already or was cleared with its bucket, so there is nothing to clear
  for (const b of [S.act, S.base]) { const i = b.findIndex((h) => h.id === id); if (i >= 0) { const h = b.splice(i, 1)[0]; (h.t === 'timeout' ? clearTimeout : clearInterval)(id); return } }
}
function clearBucket(bucket) {
  for (const h of bucket) (h.t === 'timeout' ? clearTimeout : clearInterval)(h.id)
  bucket.length = 0
}

function setHead(dx, dy) {
  // the eyes and mouth sit on a photo of the face, so they only shift a hair
  S.head.dx = dx; S.head.dy = dy
  S.vm.headT = `translate(${Math.round(dx * 0.25)}px, ${Math.round(dy * 0.25)}px)`
}

function hour() { return new Date().getHours() }
function isNight() { const h = hour(); return h >= 23 || h < 6 }

// ---------------------------------------------------------------- moving about
//
// The stage (300x320, centred low on the 368x448 screen) is scaled about its
// centre. Depth d runs from 0 (far: small, feet higher up the screen) to
// 1 (near: full size, feet at the bottom edge).

const WALK_MS = 2600          // must match transform.transition on .walk
const STAGE_CY = 288          // stage centre on screen
const FEET = 156              // feet below the stage centre at full size

function placeT(x, d) {
  const s = scaleAt(d)
  const feet = 300 + 144 * d
  const ty = Math.round(feet - STAGE_CY - FEET * s)
  return `translate(${Math.round(x)}px, ${ty}px) scale(${s.toFixed(3)}, ${s.toFixed(3)})`
}
function maxX(d) { return Math.max(0, 184 - 125 * scaleAt(d) - 6) }
function atHome() { return Math.abs(S.pos.x) < 2 && S.pos.d > 0.98 }

// walk to (x, d) with a little waddle, then call done
// Walking (frames from the owner's turnaround sheet, tools/make_muse_v2.py): Muse turns towards where it
// goes, steps (feet apart / together) with a small bob, and turns back to the front when it gets there.
// Sideways it is seen at 60 degrees, going deeper into the screen from behind, coming closer from the front.
const TURN_MS = 90
// turn frames from the front: right (+) or left (-) up to `deg`, then the back view
function turnFrames(side, deg) {
  const p = side > 0 ? 'tp' : 'tm'
  const out = []
  for (const a of [30, 60, 90, 120]) if (a <= deg) out.push(p + a)
  if (deg >= 180) out.push('back')
  return out
}
// shows the frames one after another, then calls done
function playFrames(frames, ms, done) {
  const vm = S.vm
  let i = 0
  if (!frames.length) return done && done()
  vm.pose = frames[0]
  const id = every(ms, () => {
    i++
    if (i >= frames.length) { stopTimer(id); if (done) done(); return }
    vm.pose = frames[i]
  })
}
function walkTo(x, d, done, fast) {
  const vm = S.vm
  // 9.1.24: only a real step into the screen turns Muse right round (9.1.23: 0.04 of depth did)
  const away = d < S.pos.d - 0.1
  const dx = x - S.pos.x
  const side = !away && Math.abs(dx) > 36 ? (dx > 0 ? 1 : -1) : 0
  const frames = away ? ['backa', 'back', 'backb', 'back']
    : side > 0 ? ['wr1', 'wr2'] : side < 0 ? ['wl1', 'wl2'] : ['walka', 'fa', 'walkb', 'fb']
  // turn first: to the side (60 deg) or right round (to the back)
  const into = away ? turnFrames(dx >= 0 ? 1 : -1, 180) : side ? turnFrames(side, 30) : []
  const outOf = away ? turnFrames(dx >= 0 ? -1 : 1, 180).reverse() : side ? turnFrames(side, 30).reverse() : []
  playFrames(into, TURN_MS, () => {
    // legs of about the same speed, one transition (WALK_MS) each
    const legs = fast ? [{ x, d }] : walkLegs(S.pos, { x, d })
    let li = 0
    const nextLeg = () => { const l = legs[li++]; S.pos = { x: l.x, d: l.d }; vm.walkT = placeT(l.x, l.d) }
    nextLeg()
    for (let q = 1; q < legs.length; q++) later(WALK_MS * q, nextLeg)
    const walkMs = WALK_MS * legs.length
    let k = 0
    const step = every(stepMs((S.pos.d + d) / 2), () => {
      k = (k + 1) % frames.length
      vm.pose = frames[k]
      vm.hopT = k % 2 ? 'translate(0px, 0px)' : 'translate(0px, -4px)'
    })
    vm.pose = frames[0]
    later(walkMs, () => {
      stopTimer(step)
      vm.hopT = 'translate(0px, 0px)'
      if (away) vm.pose = 'back'
      later(away ? 350 : 0, () => playFrames(outOf, TURN_MS, () => { vm.pose = 'idle'; if (done) done() }))
    })
  })
}
// fast: one leg (a call should not wait for a long walk home)
function goHome(done, fast) {
  if (atHome()) return done()
  walkTo(0, 1, done, fast)
}

// ---------------------------------------------------------------- base loops

function updateClock() {
  const d = new Date()
  const hh = ('0' + d.getHours()).slice(-2)
  const mm = ('0' + d.getMinutes()).slice(-2)
  S.vm.clock = `${hh}:${mm}`
}

function startBaseLoops() {
  const vm = S.vm
  updateClock()
  every(15000, updateClock, S.base)

  // breathing: the fleece swells a little (deeper when asleep)
  let inhale = false
  every(1800, () => {
    if (S.standby) return
    inhale = !inhale
    const deep = S.mode === 'doze' ? 2 : 1
    vm.breathT = inhale ? `scale(${1 + 0.01 * deep}, ${1 + 0.02 * deep})` : 'scale(1, 1)'
  }, S.base)

  // blinking, at irregular intervals, sometimes twice
  const blink = () => {
    const awake = !['doze', 'yawn', 'called', 'think'].includes(S.mode)
    if (awake && ['open', 'down', 'up', 'left', 'right'].includes(vm.eyes)) {
      const keep = vm.eyes
      vm.eyes = 'closed'
      later(120, () => {
        if (vm.eyes === 'closed') vm.eyes = keep
        if (Math.random() < 0.18) later(160, () => {
          vm.eyes = 'closed'; later(110, () => { if (vm.eyes === 'closed') vm.eyes = keep }, S.base)
        }, S.base)
      }, S.base)
    }
    later(rand(2200, 6500), blink, S.base)
  }
  later(1500, blink, S.base)
}

// ---------------------------------------------------------------- activities

function enter(mode) {
  clearBucket(S.act)
  stopZ()
  const vm = S.vm
  S.mode = mode
  vm.rollT = 'rotate(0deg)'
  vm.hopT = 'translate(0px, 0px)'
  vm.pawT = 'translate(0px, 0px)'
  vm.dots = 0
  vm.ringO = 0
  vm.tearO = 0
  vm.sweatO = 0
  vm.pose = 'idle'
}

function goIdle(delay) {
  enter('idle')
  const vm = S.vm
  vm.eyes = 'open'; vm.mouth = 'smile'; vm.mood = ''
  setHead(0, 0)
  const idleMs = delay != null ? delay : rand(6000, 14000)
  // 9.1.24: standing is not standing still: a glance, a weight shift, a look up or a quarter turn every
  // 2.5-4.5 s (9.1.23 stood 6-14 s with only breathing and blinking). One timer at a time.
  const t0 = Date.now()
  const fidget = () => {
    if (S.mode !== 'idle' || vm.pose !== 'idle') return
    const f = idleFidget(Math.random)
    if (f.eyes) { vm.eyes = f.eyes; setHead(f.head[0], f.head[1]) }
    if (f.roll) vm.rollT = 'rotate(' + f.roll + 'deg)'
    if (f.frame) vm.pose = f.frame
    later(f.hold, () => {
      if (S.mode !== 'idle') return
      if (f.frame && vm.pose === f.frame) vm.pose = 'idle'
      if (f.roll) vm.rollT = 'rotate(0deg)'
      if (f.eyes) { setHead(0, 0); vm.eyes = f.blinkAfter ? 'closed' : 'open'; if (f.blinkAfter) later(120, () => { if (vm.eyes === 'closed') vm.eyes = 'open' }) }
      const gap = rand(2500, 4500)
      if (Date.now() - t0 + gap + 1700 < idleMs - 1500) later(gap, fidget)
    })
  }
  const first = rand(1500, 3500)
  if (first < idleMs - 1500) later(first, fidget)
  later(idleMs, nextActivity)
}

function nextActivity() {
  const table = isNight()
    ? [['doze', 55], ['yawn', 14], ['look', 12], ['wander', 10], ['roll', 4], ['approach', 5]]
    : [['wander', 24], ['look', 16], ['busy', 16], ['approach', 10], ['spin', 7], ['yawn', 9], ['roll', 7], ['doze', 5], ['idle', 8]]
  // 9.1.24: the same activity twice in a row is less likely; coming close more likely just after a touch
  const name = pickActivity(table, S.lastAct, Math.random, Date.now() - (S.touchAt || 0))
  S.lastAct = name
  return ACT[name] ? ACT[name]() : goIdle()
}

const ACT = {
  idle: () => goIdle(),

  look() {
    enter('look')
    const vm = S.vm
    vm.mood = pick(['きょろきょろ', '', 'ふむふむ'])
    const side = Math.random() < 0.5 ? -1 : 1
    setHead(5 * side, 0)
    vm.eyes = Math.random() < 0.3 ? 'up' : (side < 0 ? 'left' : 'right')
    later(1800, () => { setHead(-6 * side, 0); vm.eyes = side < 0 ? 'right' : 'left' })
    later(3400, () => { vm.eyes = 'open'; setHead(0, 0) })
    later(4400, () => goIdle())
  },

  yawn() {
    enter('yawn')
    const vm = S.vm
    vm.mood = 'ふわぁ…'
    later(250, () => voice('yawn'))
    vm.eyes = 'closed'
    later(250, () => { vm.mouth = 'yawn'; setHead(0, -4); vm.breathT = 'scale(1.03, 1.06)' })
    later(1300, () => { vm.tearO = 1 })
    later(2600, () => { vm.mouth = 'smile'; setHead(0, 0); vm.eyes = 'half' })
    later(3600, () => { vm.tearO = 0; vm.eyes = 'open' })
    later(4200, () => goIdle())
  },

  // strolls to a few spots, near and far, looking about between steps
  wander() {
    enter('walk')
    const vm = S.vm
    vm.mood = pick(['てくてく', 'おさんぽ', ''])
    let n = Math.floor(rand(2, 5))
    const leg = () => {
      if (n-- <= 0) { vm.mood = ''; return later(800, () => goIdle()) }
      const { x, d } = pickSpot(S.pos, Math.random, maxX)
      vm.eyes = x < S.pos.x ? 'left' : 'right'
      walkTo(x, d, () => {
        vm.eyes = 'open'
        const pause = rand(1500, 4500)
        if (Math.random() < 0.5) later(pause * 0.4, () => { vm.eyes = pick(['left', 'right', 'up']) })
        later(pause * 0.8, () => { vm.eyes = 'open' })
        later(pause, leg)
      })
    }
    leg()
  },

  // walks up and comes right to the glass: the close-up, belly to head
  approach() {
    enter('approach')
    const vm = S.vm
    vm.mood = ''
    goHome(() => {
      hop(10)
      later(250, () => {
        vm.pose = 'close'
        voice('hello')
        vm.eyes = 'open'
        const stay = rand(9000, 16000)
        later(stay * 0.25, () => { vm.eyes = 'left' })
        later(stay * 0.4, () => { vm.eyes = 'right' })
        later(stay * 0.55, () => { vm.eyes = 'open' })
        later(stay * 0.7, () => { vm.eyes = 'happy'; vm.mouth = 'laugh' })
        later(stay * 0.8, () => { vm.eyes = 'open'; vm.mouth = 'smile' })
        later(stay, () => goIdle())
      })
    })
  },

  // works at the laptop, typing, now and then stopping to think
  busy() {
    enter('busy')
    const vm = S.vm
    vm.mood = 'おしごと中'
    goHome(() => {
      vm.pose = 'work'
      vm.eyes = 'down'; vm.mouth = 'smile'
      vm.mood = pick(['おしごと中', 'カタカタ…', 'しらべもの中'])
      if (Math.random() < 0.5) voice('work')
      let typing = true
      every(160, () => {
        if (!typing) return
        vm.pawT = Math.random() < 0.55 ? 'translate(0px, -3px)' : 'translate(0px, 0px)'
      })
      every(8000, () => {
        if (Math.random() < 0.6) {
          typing = false
          vm.pawT = 'translate(0px, 0px)'
          vm.eyes = 'up'; vm.mood = 'うーん…'
          later(2200, () => { vm.eyes = 'down'; vm.mood = 'カタカタ…'; typing = true })
        }
      })
      later(rand(22000, 45000), () => {
        typing = false
        vm.pawT = 'translate(0px, 0px)'
        vm.mood = 'できた！'
        voice('done')
        vm.pose = 'happy'
        popHeart()
        later(2200, () => goIdle())
      })
    })
  },

  // turns right round on the spot, with a little hop at the end
  spin() {
    enter('spin')
    const vm = S.vm
    vm.mood = pick(['くるりん', '', 'くるっ'])
    const side = Math.random() < 0.5 ? 1 : -1
    const half = turnFrames(side, 180)
    const back = turnFrames(-side, 180).reverse()
    playFrames(half.concat(back), 110, () => {
      vm.pose = 'idle'; vm.eyes = 'happy'; hop(12)
      later(900, () => { vm.eyes = 'open'; goIdle() })
    })
  },

  roll() {
    enter('roll')
    const vm = S.vm
    vm.eyes = 'happy'; vm.mood = 'ごろごろ'
    let left = true
    const swing = () => {
      vm.rollT = left ? 'rotate(-11deg)' : 'rotate(11deg)'
      left = !left
    }
    swing()
    every(2300, swing)
    later(2300 * 4, () => { vm.rollT = 'rotate(0deg)'; vm.eyes = 'open' })
    later(2300 * 4 + 2300, () => goIdle())
  },

  // nods off sitting down; at night, lies down after a while
  doze() {
    enter('doze')
    const vm = S.vm
    vm.eyes = 'half'; vm.mood = 'うとうと…'
    later(1800, () => { vm.pose = 'sit'; vm.mood = 'すやすや'; startZ() })
    if (isNight()) later(rand(20000, 40000), () => { vm.pose = 'sleep'; vm.mood = 'ぐっすり' })
    const nap = isNight() ? rand(180000, 600000) : rand(40000, 110000)
    later(nap, wakeUp)
  },
}

function wakeUp() {
  stopZ()
  const vm = S.vm
  vm.pose = 'idle'; vm.mood = ''
  vm.eyes = 'half'; setHead(0, 0)
  later(700, () => { vm.mouth = 'yawn'; vm.eyes = 'closed' })
  later(2000, () => { vm.mouth = 'smile'; vm.eyes = 'open'; voice('wake') })
  later(2600, () => goIdle())
}

// floating Z's, appearing one after another
function startZ() {
  const vm = S.vm
  S.zLoop = true
  const cycle = () => {
    if (!S.zLoop) return
    vm.zz = 1
    later(700, () => { if (S.zLoop) vm.zz = 2 })
    later(1400, () => { if (S.zLoop) vm.zz = 3 })
    later(2700, () => { vm.zz = 0 })
    later(3800, cycle)
  }
  cycle()
}
function stopZ() {
  S.zLoop = false
  if (S.vm) S.vm.zz = 0
}

function popHeart() {
  const vm = S.vm
  vm.heartT = 'translate(0px, 0px) scale(0.6, 0.6)'
  vm.heartO = 1
  later(60, () => { vm.heartT = 'translate(8px, -34px) scale(1.1, 1.1)' }, S.base)
  later(1100, () => { vm.heartO = 0 }, S.base)
}

function hop(height) {
  const vm = S.vm
  vm.hopT = `translate(0px, ${-height}px)`
  later(190, () => { vm.hopT = 'translate(0px, 0px)' }, S.base)
}

// ---------------------------------------------------------------- test bench
// 2026-12-16: tests that run unattended. The Mac (tools/watch_log_server.py)
// says whether a test run is on (GET /autotest -> {"on": true, "every": seconds, "count": n}); while it
// is, the app calls Muse by itself every `every` seconds, and as soon as the recording starts it asks
// the Mac to speak the question (GET /cue) and to listen for the answer with its microphone.
const AUTOTEST = LOGSHIP ? LOGSHIP.replace(/\/log$/, '') : ''
const AT = { on: false, every: 180, count: 0, done: 0, last: 0, polling: false, cueId: '' }
// 2026-12-16: the screen went off 30 s after the app opened, before the test run was switched on,
// and a hidden app stops its timers. So the last answer is kept: when it was "on", the next show keeps
// the screen on at once, and the first poll goes out 1.5 s after the show, not after 20 s.
const AT_KEY = 'muse.autotestOn'
try { AT.on = storage.get(AT_KEY) === true } catch (e) {}
function autotestPoll() {
  if (!AUTOTEST || AT.polling) return
  AT.polling = true
  fetch.fetch({ url: AUTOTEST + '/autotest', responseType: 'json', timeout: 4000 }).then((r) => {
    AT.polling = false
    let c = r && r.data
    if (typeof c === 'string') { try { c = JSON.parse(c) } catch (e) { c = null } }
    const on = !!(c && c.on)
    if (on !== AT.on) {
      console.log('autotest: ' + (on ? 'on, every ' + (c.every || 180) + ' s, ' + (c.count || 'no limit') : 'off'))
      AT.done = 0
      screenKeep(on)
      try { storage.set(AT_KEY, on) } catch (e) {}
    }
    AT.on = on
    callSwitch(on && c.call === true)
    if (!on) return
    // 2026-12-17 playback lab: {"lab": "play"} runs it once (again when "labRun" changes); no question runs then
    if (c.lab) { labWant(String(c.lab) + ':' + (c.labRun == null ? '' : c.labRun), String(c.lab), 'autotest'); return }
    if (c.ask === false) return             // switches only, no question runs (e.g. {"on": true, "call": true, "ask": false})
    AT.every = Math.max(60, +c.every || 180); AT.count = +c.count || 0
    // experiment switches from the Mac (2026-12-17): "stream": false sends the recording only after it ends
    if (!!AT.keepRec !== (c.keepRec === true)) { AT.keepRec = c.keepRec === true; console.log('autotest: one recorder for every question ' + (AT.keepRec ? 'on' : 'off')) }
    if (AT.noStream !== (c.stream === false)) { AT.noStream = c.stream === false; console.log('autotest: streaming while recording ' + (AT.noStream ? 'off' : 'on')) }
    if (AT.count && AT.done >= AT.count) return
    if (S.mode !== 'idle' && S.mode !== 'doze') return
    if (Date.now() - AT.last < AT.every * 1000) return
    AT.last = Date.now(); AT.done++
    console.log('autotest: run ' + AT.done + (AT.count ? ' of ' + AT.count : ''))
    if (S.mode === 'doze') enter('idle')
    S.autoRun = true
    call()
  }, () => { AT.polling = false })
}
function autotestCue() {
  if (!S.autoRun || !AUTOTEST) return
  S.autoRun = false
  AT.cueId = 'r' + AT.done + '-' + new Date().toTimeString().slice(0, 8)
  console.log('autotest: recording, asking the Mac to speak (' + AT.cueId + ')')
  fetch.fetch({ url: AUTOTEST + '/cue?id=' + AT.cueId, timeout: 4000 }).then(() => {}, (e) => console.log('autotest: cue failed ' + why(e)))
}

// ---------------------------------------------------------------- playback-format lab (2026-12-17)
// private_notes (a private note sections 2 and 6): which
// formats the watch's player takes, the gap per piece switch with one player (the vqPump way) and with two in
// turn, and what live:// does. OFF unless the Mac's test bench says {"on": true, "lab": "play"} (GET /autotest;
// "lab": "live" runs only the live:// part; a new "labRun" value runs it again) or storage 'muse.lab' is 'play'
// or 'live' (one run, then the key is deleted); never from normal use. While it runs,
// Muse's own clips are silent and no test question is asked. Memory (768 KB JS heap): no clip is read into JS;
// the player gets URIs only, and the copies for internal:// are made by file.copy (they stay in internal://files/lab,
// about 200 KB, overwritten by the next run: the file module has no delete). Emulator 2026-12-17: a live:// open
// removes the files it read and their folder, so live:// is only ever pointed at the lab's own liveN folders.
// The clips: tools/make_lab_audio.py -> src/assets/lab/. One line per test, then 'LAB DONE ...' or 'LAB FAIL <why>'.
const LAB_KEY = 'muse.lab'
const LAB_DIR = '/assets/lab/'
const LAB_CLIPS = [   // name, file, expected ms (afinfo)
  ['pcm16 8k', 'tone_w8k16.wav', 1000], ['pcm8u 8k', 'tone_w8k8.wav', 1000], ['mulaw 8k', 'tone_w8kmu.wav', 1000],
  ['pcm16 16k', 'tone_w16k16.wav', 1000], ['pcm16 24k', 'tone_w24k16.wav', 1000], ['ima-adpcm 8k', 'tone_w8kima.wav', 1010],
  ['aac m4a', 'tone_aac.m4a', 1000], ['aac adts', 'tone_aac.aac', 1067], ['mp3 24k 128k', 'tone_mp3.mp3', 1056],
]
const LAB_SEQ_N = 10
const LAB = { running: false, ran: '', t0: 0, res: [] }
const CALLF = { on: false, said: false }
function labErr(e, c) {
  let t = ''
  try { t = typeof e === 'string' ? e : JSON.stringify(e) } catch (x) { t = String(e) }
  return (String(t).slice(0, 120) + (c != null ? ' code ' + c : '')).trim()
}
// ---- the call switch: {"call": true} in the autotest JSON -> the next recordings' vends carry call:true
function callSwitch(on) {
  if (on === CALLF.on) return
  CALLF.on = on; CALLF.said = false
  console.log('lab: call switch ' + (on ? 'on: the next vends to the phone carry call:true' : 'off'))
}
function withCall(o) {
  if (CALLF.on) {
    o.call = true
    if (!CALLF.said) { CALLF.said = true; console.log('lab: vend ' + (o.id || '') + ' carries call:true (logged once)') }
  }
  return o
}
function labWant(key, kind, from) {
  if (LAB.running || LAB.ran === key) return
  if (kind !== 'play' && kind !== 'live') { if (LAB.ran !== key) { LAB.ran = key; console.log('LAB FAIL unknown lab ' + kind.slice(0, 20)) } return }
  if (!S.shown) return
  LAB.ran = key
  labRun(from, kind)
}
// one URI on a fresh player: {how, playMs (play() -> onplay), lenMs (onplay -> end), err, dur}
// startCap: no onplay by then = no start; after onplay the end is waited for expMs + 3 s
function labPlay(uri, expMs, startCap, onPlay) {
  return new Promise((done) => {
    let p = null, tPlay = 0, fin = false, cap = 0
    const t0 = Date.now()
    const end = (how, err) => {
      if (fin) return
      fin = true; clearTimeout(cap)
      let dur
      try { dur = p && p.duration } catch (x) {}
      try { p.onplay = null; p.onended = null; p.onerror = null } catch (x) {}
      try { p.stop() } catch (x) {}
      try { p.release() } catch (x) {}
      done({ how, err: err || '', playMs: tPlay ? tPlay - t0 : -1, lenMs: tPlay ? Date.now() - tPlay : -1, dur, errMs: Date.now() - t0 })
    }
    cap = setTimeout(() => end('no onplay'), startCap || 5000)
    try {
      p = media.createAudioPlayer()
      p.onplay = () => {
        if (tPlay) return
        tPlay = Date.now(); clearTimeout(cap); cap = setTimeout(() => end('no onended'), expMs + 3000)
        if (onPlay) try { onPlay() } catch (x) {}
      }
      p.onended = () => end('onended')
      p.onerror = function (e, c) { end('onerror', labErr(e, c)) }
      p.src = uri
      p.play()
    } catch (e) { end('threw', String(e).slice(0, 100)) }
  })
}
function labLine(tag, uri, exp, r) {
  const ok = r.how === 'onended'
  console.log('LAB ' + tag + ' ' + uri + ': ' + r.how + (r.err ? ' ' + r.err : '') + ', onplay ' + (r.playMs >= 0 ? r.playMs + ' ms after play()' : 'none') +
    (r.lenMs >= 0 ? ', played ' + r.lenMs + ' ms of ' + exp + ' (' + (r.lenMs - exp >= 0 ? '+' : '') + (r.lenMs - exp) + ')' : '') + (r.dur != null ? ', duration ' + r.dur : ''))
  return ok
}
const labStats = (xs) => {
  if (!xs.length) return 'none'
  const a = xs.slice().sort((x, y) => x - y)
  return 'median ' + a[a.length >> 1] + ', min ' + a[0] + ', max ' + a[a.length - 1] + ' ms (n ' + a.length + ')'
}
// pieces back to back through the real reply path (vqNew / vqAdd / vqPump on S.player), as audio_part would
async function labSeqVq(tag, uriOf, msEach, bytesEach) {
  const q = vqNew('lab-' + tag)
  const plays = {}, ends = {}, gaps = []
  q.lab = (ev, k, by) => {
    if (ev === 'play') { plays[k] = Date.now(); if (ends[k - 1]) { gaps.push(plays[k] - ends[k - 1]); console.log('LAB seq1 ' + tag + ' switch ' + (k - 1) + '->' + k + ': ' + (plays[k] - ends[k - 1]) + ' ms from end to the next onplay') } }
    else { ends[k] = Date.now(); if (!plays[k]) console.log('LAB seq1 ' + tag + ' piece ' + k + ' ended by ' + by + ' with no onplay') }
  }
  q.go = true
  const t0 = Date.now()
  for (let k = 0; k < LAB_SEQ_N; k++) vqAdd({ id: q.id, k, uri: uriOf(k), ms: msEach, bytes: bytesEach, last: k === LAB_SEQ_N - 1 })
  while (!q.finished && S.vq === q && Date.now() - t0 < LAB_SEQ_N * (msEach + 2500)) await wait(100)
  if (!q.finished) vqStop('lab cap')
  try { if (S.player) { S.player.stop(); S.player.release() } } catch (e) {}
  S.player = null
  const total = Date.now() - t0, played = Object.keys(plays).length
  console.log('LAB seq1 ' + tag + ': ' + played + ' of ' + LAB_SEQ_N + ' pieces started, ' + total + ' ms for ' + (LAB_SEQ_N * msEach) + ' ms of sound; gaps ' + labStats(gaps))
  return { played, gaps }
}
// two players in turn: the next one has its src set while the other plays, and play() comes at onended
function labSeqTwo(tag, uriOf, msEach) {
  return new Promise((done) => {
    let a, b
    const gaps = []
    let k = 0, tEnd = 0, played = 0, fin = false, cap = 0
    const t0 = Date.now()
    const finish = (why) => {
      if (fin) return
      fin = true; clearTimeout(cap)
      for (const p of [a, b]) { try { p.onplay = null; p.onended = null; p.onerror = null; p.stop(); p.release() } catch (e) {} }
      console.log('LAB seq2 ' + tag + ': ' + why + ', ' + played + ' of ' + LAB_SEQ_N + ' started, ' + (Date.now() - t0) + ' ms for ' + (LAB_SEQ_N * msEach) + ' ms of sound; gaps ' + labStats(gaps))
      done({ played, gaps })
    }
    const arm = () => { clearTimeout(cap); cap = setTimeout(() => finish('stuck at piece ' + k), msEach + 4000) }
    try { a = media.createAudioPlayer(); b = media.createAudioPlayer() } catch (e) { console.log('LAB seq2 ' + tag + ': second player threw ' + e); return done({ played: 0, gaps }) }
    const P = [a, b]
    P.forEach((p, i) => {
      p.onplay = () => {
        played++
        if (tEnd) { gaps.push(Date.now() - tEnd); console.log('LAB seq2 ' + tag + ' switch ' + (k - 1) + '->' + k + ' (player ' + i + '): ' + (Date.now() - tEnd) + ' ms from end to the next onplay') }
        arm()
      }
      p.onerror = function (e, c) { finish('player ' + i + ' error at piece ' + k + ': ' + labErr(e, c)) }
      p.onended = () => {
        tEnd = Date.now()
        k++
        if (k >= LAB_SEQ_N) return finish('done')
        try { P[k % 2].play() } catch (e) { return finish('play threw ' + e) }
        arm()
        if (k + 1 < LAB_SEQ_N) { try { p.src = uriOf(k + 1) } catch (e) {} }   // this one is free now: the one after next
      }
    })
    try { a.src = uriOf(0); b.src = uriOf(1); a.play() } catch (e) { return finish('threw ' + e) }
    arm()
  })
}
// file.copy / file.mkdir / file.access as promises (emulator 2026-12-17: with success/fail callbacks they threw
// "cannot read property 'then' of undefined"); the callback form is tried only if the call itself throws
function labFile(fn, o, capMs) {
  return new Promise((ok) => {
    let t = 0
    const fin = (x) => { clearTimeout(t); ok(x) }
    t = setTimeout(() => ok('no answer'), capMs || 4000)
    try {
      const r = file[fn](o)
      if (r && typeof r.then === 'function') r.then(() => fin('ok'), (e) => fin('fail ' + labErr(e)))
      else fin('ok (no promise)')
    } catch (e) {
      try { file[fn](Object.assign({ success: () => fin('ok'), fail: (d, c) => fin('fail ' + labErr(d, c)) }, o)) } catch (e2) { fin('threw ' + String(e2).slice(0, 60)) }
    }
  })
}
const labCopy = (src, dst) => labFile('copy', { srcUri: src, dstUri: dst })
const labMkdir = (uri) => labFile('mkdir', { uri, recursive: true }, 3000)
// does the file exist? stat, then access, each only as a promise that resolves (a value that is not a promise
// counts as unknown: emulator 2026-12-17, access gave 'ok' for files that were gone)
function labHas(uri) {
  const p = (fn) => new Promise((ok) => {
    let t = setTimeout(() => ok(null), 2000)
    try { const r = file[fn]({ uri }); if (r && typeof r.then === 'function') r.then((x) => { clearTimeout(t); ok(x === false ? false : true) }, () => { clearTimeout(t); ok(false) }); else { clearTimeout(t); ok(null) } } catch (e) { clearTimeout(t); ok(null) }
  })
  return p('stat').then((a) => (a !== null ? a : p('access')))
}
// this app's package id (the watch build is com.xfaith.woodenfish, the emulator's com.museling.sheep)
function labPkgs() {
  let own = ''
  try { const i = app.getInfo && app.getInfo(); own = (i && (i.packageName || i.package || i.id)) || '' } catch (e) {}
  return (own ? [own] : []).concat(['com.xfaith.woodenfish', 'com.museling.sheep'].filter((p) => p !== own))
}
async function labLive() {
  const res = []
  const dir = 'internal://files/lab'
  const one = async (uri, exp, note, grow) => {
    const r = await labPlay(uri, exp, 5000, grow)
    labLine('live' + (note ? ' (' + note + ')' : ''), uri, exp, r)
    res.push(uri.replace(/^live:\/\//, '') + ' ' + (r.how === 'onended' ? r.lenMs + ' ms' : r.how))
    return r
  }
  const left = async (d, files) => {
    const gone = [], unk = []
    for (const f of files) { const h = await labHas(d + '/' + f); if (h === false) gone.push(f); else if (h === null) unk.push(f) }
    return (gone.length ? 'gone: ' + gone.join(' ') : 'none gone') + (unk.length ? ', unknown: ' + unk.length : '') + ' (of ' + files.length + ')'
  }
  console.log('LAB file check: a missing file reads ' + (await labHas(dir + '/no_such_file.wav')) + ', a lab asset reads ' + (await labHas(LAB_DIR + 'seq_0.wav')))
  for (const u of ['live:///assets/lab/seq_0.wav', 'live://assets/lab/seq_0.wav', 'live:///assets/lab/mseq_0.mp3']) { await one(u, 3000); await wait(400) }
  const mk = await labMkdir(dir)
  let copied = 0
  const bad = []
  for (let k = 0; k < LAB_SEQ_N; k++) for (const f of ['seq_' + k + '.wav', 'mseq_' + k + '.mp3']) {
    const r = await labCopy(LAB_DIR + f, dir + '/' + f)
    if (/^ok/.test(r)) copied++; else bad.push(f + ' ' + r)
  }
  console.log('LAB copies: mkdir ' + mk + ', ' + copied + ' copies to ' + dir + (bad.length ? '; failed: ' + bad.slice(0, 3).join(', ') : ''))
  if (!copied) return res
  // the same files from internal://files (where the phone's audio_part pieces land), on a fresh player each;
  // once at once and once after 3 s (emulator: "dm aio task is pending" while copies are still written)
  for (const pause of [0, 3000]) {
    await wait(pause || 200)
    for (const f of ['seq_0.wav', 'seq_5.wav', 'mseq_0.mp3']) { const ms = /mp3$/.test(f) ? 1056 : 1000; labLine('plain internal' + (pause ? ' after 3 s' : ''), dir + '/' + f, ms, await labPlay(dir + '/' + f, ms, 5000)); await wait(300) }
  }
  // and through the reply path, as WAV audio_part pieces pushed to internal://files would be played
  const wi = await labSeqVq('wav-internal', (k) => dir + '/seq_' + k + '.wav', 1000, 16044)
  res.push('vq from internal WAV: ' + wi.played + ' started, gaps ' + labStats(wi.gaps))
  await wait(500)
  for (const u of ['live://' + dir + '/seq_0.wav', 'live://files/lab/seq_0.wav']) { await one(u, 3000); await wait(400) }
  // live.stream wants a native folder ("path internal://files/lab is not exist"): internal://files is /data/files/<package>
  // in the emulator's image; the firmware's strings have "/1:/data/files/<package>/...". The form it reads (emulator):
  // live://<folder>/<name>_<n>.<ext>, then <name>_<n+1>.<ext> ... until one is missing ("rotate failed ... is not exist").
  // Each try gets its own folder, filled by the system's copy, because a live open was seen to remove its folder.
  let k = 0
  const tryLive = async (root, kind, n, start) => {
    const sub = 'live' + (++k), d = dir.replace(/\/lab$/, '/' + sub)
    const pre = kind === 'wav' ? 'seq_' : 'mseq_', ext = kind === 'wav' ? '.wav' : '.mp3'     // (gx build leaves .pcm files out)
    await labMkdir(d)
    const files = []
    for (let i = 0; i < n; i++) { files.push(pre + i + ext); await labCopy(LAB_DIR + pre + i + ext, d + '/' + pre + i + ext) }
    await wait(300)
    const exp = n * (kind === 'mp3' ? 1056 : 1000)
    const x = await one('live://' + root + '/' + sub + '/' + pre + start + ext, exp)
    console.log('LAB live after ' + root + '/' + sub + ': ' + await left(d, files))
    await wait(400)
    return x
  }
  const roots = []
  for (const pk of labPkgs()) roots.push('/data/files/' + pk, '/1:/data/files/' + pk)
  let root = ''
  for (const r of roots) {
    const x = await tryLive(r, 'mp3', 3, 0)
    if (x.playMs >= 0) { root = r; break }
    await tryLive(r, 'wav', 3, 0)
  }
  if (!root) { console.log('LAB live: no root started (tried ' + roots.join(', ') + ')'); return res }
  console.log('LAB live root ' + root)
  await tryLive(root, 'wav', 3, 0)
  await tryLive(root, 'mp3', LAB_SEQ_N, 0)          // all ten MP3 pieces in a row?
  await tryLive(root, 'mp3', LAB_SEQ_N, 4)          // starting in the middle
  // growing: only pieces 0-2 there at the start, one more copied every 0.7 s while it plays (does it wait?)
  const g = dir.replace(/\/lab$/, '/livegrow')
  await labMkdir(g)
  for (let i = 0; i < 3; i++) await labCopy(LAB_DIR + 'mseq_' + i + '.mp3', g + '/mseq_' + i + '.mp3')
  let next = 3, tick = 0
  await one('live://' + root + '/livegrow/mseq_0.mp3', LAB_SEQ_N * 1056, 'growing: pieces 3-9 copied while it plays', () => {
    tick = setInterval(() => { if (next >= LAB_SEQ_N) { clearInterval(tick); return } labCopy(LAB_DIR + 'mseq_' + next + '.mp3', g + '/mseq_' + next + '.mp3'); next++ }, 700)
  })
  clearInterval(tick)
  await wait(LAB_SEQ_N * 700)
  return res
}
async function labRun(from, kind) {
  if (LAB.running) return
  LAB.running = true; LAB.t0 = Date.now()
  let fin = false
  const cap = setTimeout(() => { if (!fin) { fin = true; LAB.running = false; console.log('LAB FAIL timeout after ' + Math.round((Date.now() - LAB.t0) / 1000) + ' s') } }, 300000)
  console.log('LAB start (' + from + '): ' + LAB_CLIPS.length + ' clips, ' + LAB_SEQ_N + ' pieces x 2 ways x WAV/MP3, live://')
  try { brightness.setKeepScreenOn(true) } catch (e) {}
  try {
    try { if (S.player) { S.player.stop(); S.player.release() } } catch (e) {}
    S.player = null
    if (kind === 'live') {      // {"lab": "live"}: only the live:// part
      const live = await labLive()
      fin = true; clearTimeout(cap)
      console.log('LAB DONE (live only) in ' + Math.round((Date.now() - LAB.t0) / 1000) + ' s. live: ' + live.join(' | '))
      return
    }
    const okList = [], badList = []
    for (const [name, f, ms] of LAB_CLIPS) {
      const r = await labPlay(LAB_DIR + f, ms, 5000)
      ;(labLine('clip ' + name, LAB_DIR + f, ms, r) ? okList : badList).push(name)
      await wait(400)
      if (fin) return
    }
    const w1 = await labSeqVq('wav', (k) => LAB_DIR + 'seq_' + k + '.wav', 1000, 16044)
    await wait(500)
    const w2 = await labSeqTwo('wav', (k) => LAB_DIR + 'seq_' + k + '.wav', 1000)
    await wait(500)
    const m1 = await labSeqVq('mp3', (k) => LAB_DIR + 'mseq_' + k + '.mp3', 1056, 0)
    await wait(500)
    const m2 = await labSeqTwo('mp3', (k) => LAB_DIR + 'mseq_' + k + '.mp3', 1056)
    await wait(500)
    if (fin) return
    const live = await labLive()
    if (fin) return
    fin = true; clearTimeout(cap)
    console.log('LAB DONE in ' + Math.round((Date.now() - LAB.t0) / 1000) + ' s. played: ' + (okList.join(', ') || 'none') + '; not: ' + (badList.join(', ') || 'none') +
      '; one player WAV ' + labStats(w1.gaps) + ', MP3 ' + labStats(m1.gaps) + '; two players WAV ' + labStats(w2.gaps) + ', MP3 ' + labStats(m2.gaps) + '; live: ' + live.join(' | '))
  } catch (e) {
    if (!fin) { fin = true; clearTimeout(cap); console.log('LAB FAIL ' + String((e && e.stack) || e).slice(0, 200)) }
  } finally {
    LAB.running = false
    shipNow()
  }
}

// ---------------------------------------------------------------- talking

function call() {
  const now = Date.now()
  wakeStandby()
  if (now - S.lastCall < 1500) return
  S.lastCall = now
  if (['called', 'listen', 'think', 'talk'].includes(S.mode)) return
  enter('called')
  const vm = S.vm
  try { brightness.setKeepScreenOn(true) } catch (e) {}
  vm.mood = ''
  vm.pose = 'wave'
  voice('call')
  vm.exT = 'scale(0.3, 0.3)'; vm.exO = 1
  later(30, () => { vm.exT = 'scale(1, 1)' })
  hop(18)
  later(800, () => { vm.exO = 0 })
  const away = !atHome()
  goHome(() => later(away ? 200 : 900, listen), true)
}

// ---- 9.1.28: the function button held down to talk (see onKey)
const KEYLOG = { n: 0 }
function keyLog(e) {
  if (KEYLOG.n >= 20) return
  KEYLOG.n++
  let code = ''
  try { code = e.code != null ? ' code ' + e.code : (e.keyCode != null ? ' keyCode ' + e.keyCode : '') } catch (x) {}
  console.log('input: key ' + String(e && e.type).slice(0, 12) + ' ' + String(e && e.key).slice(0, 16) + code + (e && e.repeat ? ' (repeat)' : ''))
}
function fnDown() {
  const now = Date.now()
  if (S.fnHeld && now - (S.fnLast || 0) < 700) { S.fnLast = now; return }     // a repeat while it is held
  S.fnHeld = true; S.fnAt = now; S.fnLast = now
  if (S.mode === 'listen') { console.log('input: Fn pressed while listening: the question ends'); S.fnHeld = false; stopListening(); return }
  listenNow()
}
function fnUp() {
  const held = S.fnAt ? Date.now() - S.fnAt : 0
  const was = S.fnHeld
  S.fnHeld = false
  if (!was) return
  if (held >= 600 && S.mode === 'listen' && S.stopRec) { console.log('input: Fn let go after ' + held + ' ms: the question ends'); stopListening() }
  else console.log('input: Fn let go after ' + held + ' ms' + (S.mode === 'listen' ? ': the end of speech will end the question' : ''))
}
// listening at once, without the wave and the greeting voice (the function button)
function listenNow() {
  const now = Date.now()
  wakeStandby()
  if (now - S.lastCall < 1500) return
  if (['called', 'listen', 'think', 'talk'].includes(S.mode)) return
  S.lastCall = now
  enter('listen')
  const vm = S.vm
  try { brightness.setKeepScreenOn(true) } catch (e) {}
  vm.mood = ''
  vm.pose = 'close'
  vm.eyes = 'open'; vm.mouth = 'smile'; setHead(0, 0)
  vm.bubble = true; vm.say = 'きいてるよ…（はなしおわると おわり）'
  console.log('input: Fn: listening at once')
  hear(REC_MS).then(
    (clip) => { if (S.mode === 'listen') (clip && clip.none ? noWords() : think(clip)) },
    (e) => { if (S.mode === 'listen') talk({ text: 'マイクがつかえないみたい… ' + why(e), voice: 'sorry' }) }
  )
}

function listen() {
  enter('listen')
  const vm = S.vm
  vm.pose = 'close'
  vm.eyes = 'open'; vm.mouth = 'smile'; setHead(0, 0)
  vm.bubble = true; vm.say = 'なあに？ きいてるよ'
  const ms = voice('listen')
  flap(ms)
  // after Muse has spoken: record the question, then ask the Mac
  later(ms + 250, () => {
    vm.say = wantPhone() ? 'きいてるよ…（はなしおわると おわり）' : 'きいてるよ…（タップでおわり）'
    vm.eyes = 'open'; vm.mouth = 'smile'
    hear(REC_MS).then(
      (clip) => { if (S.mode === 'listen') (clip && clip.none ? noWords() : think(clip)) },
      (e) => { if (S.mode === 'listen') talk({ text: 'マイクがつかえないみたい… ' + why(e), voice: 'sorry' }) }
    )
  })
}

const REC_MS = 6000            // longest question; a tap ends it sooner
const REC_URI = 'internal://tmp/question.mp3'
const REC_PCM = 'internal://tmp/question.pcm'   // in-watch Muse wants WAV: raw PCM + a header
// in-watch route: 8 kHz 16-bit mono (16 bytes/ms) and at most 5 s, so the WAV (80 KB) and its base64 body
// (107 KB) fit in the watch's 768 KB JS heap next to Muse itself (about 500 KB in use; G12 2026-12-12)
const PCM_RATE = 8000
const PCM_MS = 5000
const wait = (ms) => new Promise((ok) => setTimeout(ok, ms))
const why = (e) => String((e && (e.code || e.message)) || e).slice(0, 16)

// records until `ms` pass or stopListening() is called; resolves to the mp3 bytes
function hear(ms) {
  // phone route: Muse on the phone takes up to 10 s; in-watch route: 5 s (heap); otherwise an mp3 for the Mac / cloud
  const route = wantPhone() ? 'phone' : (wantDirect() ? 'direct' : '')
  const pcm = !!route
  if (route === 'phone') ms = PHONE_MS
  else if (pcm) ms = Math.min(ms, PCM_MS)
  S.recPcm = pcm   // museBrain goes direct only with a PCM recording (pairing can arrive mid-recording)
  S.recRoute = route
  const uri = pcm ? REC_PCM : REC_URI
  // 2026-12-17: the app died while recording the second question, just after the first answer
  // had played in 5 pieces from files. The player is now released before the recorder starts and made
  // again for the next clip, so the two never hold the audio at the same time.
  try { if (S.player) { try { S.player.stop() } catch (e) {} ; try { S.player.release() } catch (e) {} ; S.player = null; console.log('step: player released before recording') } } catch (e) {}
  S.vq = null
  S.turnNo = (S.turnNo || 0) + 1
  console.log('step: recording ' + S.turnNo + ' starts (' + route + ')')
  memNow('before recording ' + S.turnNo)
  return new Promise((ok, fail) => {
    let rec
    let done = false
    const finish = async () => {
      if (done) return
      done = true
      S.recMs = S.recT0 ? Date.now() - S.recT0 : ms
      S.stopRec = null
      console.log('step: recording ' + S.turnNo + ' stops after ' + S.recMs + ' ms'); shipNow()
      try { rec.stop() } catch (e) { console.log('step: stop threw ' + e) }
      console.log('step: recorder stopped'); shipNow()
      await wait(400)
      if (AT.keepRec) console.log('step: recorder kept (test switch)')
      else { try { rec.release() } catch (e) { console.log('step: release threw ' + e) } ; console.log('step: recorder released') }
      shipNow()
      // 2026-12-17: the app died 0.3-1 s after the second or third recording stopped. The phone route
      // no longer reads the whole recording here (157 KB, then a 157 KB WAV copy); phoneBrain reads it
      // only if the streamed parts did not get through.
      if (route === 'phone') { memNow('after recording ' + S.turnNo); ok({ lazyPcm: uri, none: !!(S.stream && S.stream.vad && S.stream.vad.none) }); return }
      // PCM becomes the WAV here, so the raw copy is garbage before Muse builds the request
      try { const d = await file.read({ uri }); S.recBytes = d ? d.byteLength : 0; console.log('step: read whole recording ' + S.recBytes + ' bytes'); ok(pcm ? wavOf(d) : d) } catch (e) { fail(e) }
    }
    try {
      rec = (AT.keepRec && S.keptRec) || media.createAudioRecord()
      if (AT.keepRec) S.keptRec = rec
      console.log('step: recorder made')
      rec.onerror = (e) => { if (!done) { done = true; fail(e) } }
      Promise.resolve(rec.start(pcm ? { uri, format: 'pcm', sample: PCM_RATE, layout: 16, channel: 1, bitrate: 16 } : { uri, sample: 16000, channel: 1, bitrate: 16 }))
        .then(() => {
          S.stopRec = finish
          S.recT0 = Date.now()
          autotestCue()
          S.stream = null
          if (route === 'phone' && PH.started && !AT.noStream) { try { S.stream = startStream(uri) } catch (e) { console.log('phone: stream not started ' + e) } }
          later(ms, finish)
          // a slow "listening" wiggle so it is clear Muse is all ears
          let k = 0
          every(500, () => { k++; setHead(k % 2 ? 2 : -2, 0) })
        }, fail)
    } catch (e) { fail(e) }
  })
}

// 9.1.46: nothing was said: nothing goes to Muse; the words only (no other voice than Muse's own)
function noWords() {
  const st = S.stream; S.stream = null
  if (st && st.drop) st.drop()
  console.log('listen: nothing said; not asked')
  talk({ text: 'きこえなかったよ。もういちど よんでね', voice: '' })
}

function stopListening() {
  if (S.mode === 'listen' && S.stopRec) { S.stopRec(); return true }
  return false
}

function think(clip, askFn, silent) {
  enter('think')
  const vm = S.vm
  vm.pose = 'close'
  vm.eyes = 'up'; vm.mouth = 'smile'; setHead(0, 0)
  let k = 0
  vm.say = 'うーん'
  // 9.1.46: a stress round has no thinking voice (the test reply is quiet, but the
  // thinking phrase would come at the usual loudness)
  if (!silent) voice('think')
  // 9.1.26: while the phone holds the question because Muse is asleep
  // (S.wakeText), the sheep dozes off sitting (Z's) under the hint; when Muse wakes it is back to thinking
  let dozing = false
  every(380, () => {
    k = (k + 1) % 4
    if (S.wakeText) {
      if (!dozing) { dozing = true; vm.pose = 'sit'; vm.eyes = 'closed'; vm.mouth = 'smile'; vm.mood = 'すやすや'; startZ(); console.log('think: Muse asleep, the question is held: dozing') }
      vm.say = S.wakeText
    } else {
      if (dozing) { dozing = false; stopZ(); vm.pose = 'close'; vm.eyes = 'up'; vm.mood = ''; console.log('think: the held question goes on: thinking again') }
      vm.say = 'うーん' + '.'.repeat(k)
    }
  })
  const ask = askFn || S.brain || museBrain
  const late = () => !S.shown || S.mode !== 'think'
  Promise.resolve(ask(clip)).then(
    (answer) => { if (late()) { console.log('think: answer came after the app was hidden or left; dropped'); return } ; talk(answer) },
    (e) => late() ? console.log('think: error after the app was hidden or left; dropped') : talk(e && e.asleep
      ? { text: 'Muse はいま ねているみたい。iPhone の Muse アプリで ひとこと話しかけて おこしてから、もういちど よんでね', voice: 'sorry' }
      : /phone not ready|phone silent/.test(String(e && e.message))
        ? { text: 'iPhone の WearPro と はなせないみたい。iPhone で WearPro を いちど ひらいてから、もういちど よんでね', voice: 'sorry' }
        : { text: 'ごめんね、うまくつながらないみたい… ' + why(e), voice: 'sorry' })
  )
}

// the Mac (tools/relay_server.py) turns the recording into words, finds an
// answer and speaks it in Muse's voice; we play that straight from the Mac
// the first relay address that answers; remembered until a request fails
async function relay() {
  if (S.relay) return S.relay
  for (const base of RELAYS) {
    try {
      const r = await fetch.fetch({ url: base + '/ping', responseType: 'json', timeout: 3000 })
      if (r.code === 200) { S.relay = base; return base }
    } catch (e) {}
  }
  throw new Error('no Mac')
}

async function relayBrain(clip) {
  const RELAY = await relay()
  let r
  try {
    r = await fetch.fetch({ url: RELAY + '/ask', method: 'POST', header: { 'Content-Type': 'audio/mpeg' },
      data: clip, responseType: 'json', timeout: 40000 })
  } catch (e) { S.relay = null; throw e }
  if (r.code !== 200 || !r.data || !r.data.ok) throw new Error('relay ' + r.code)
  S.heard = r.data.heard || ''
  // the Mac's stand-in, not Muse: say so on screen (2026-12-13 its answers were taken for Muse's)
  console.log('muse brain: Mac stand-in answered')
  return { text: '（Macのかわり）' + r.data.text, src: RELAY + r.data.audio, ms: r.data.ms }
}

// the real Muse: inside the watch first (patched firmware), then the cloud relay, then the Mac
async function museBrain(clip) {
  if (S.recPcm && S.recRoute === 'phone') return phoneBrain(clip)
  if (PHONE) throw new Error('not a phone recording')
  if (S.recPcm && wantDirect()) return directBrain(clip)
  if (CLOUD) {
    try { return await cloudBrain(clip) } catch (e) { console.log('muse cloud: ' + why(e)) }
  }
  return relayBrain(clip)
}

// ---- in-watch Muse ----
// museDirect (inwatch/js) speaks the Muse gadget protocol itself over the
// WebSocket the patched firmware adds to @system.test. Its own kill switch
// skips the native code after two crashes; we also stop trying after two
// failed turns in a row and go back to recording mp3 for the cloud / Mac.
let MD = null
function md() {
  if (MD) return MD
  MD = MuseDirectLib.createMuseDirect({
    platform: { fetch, storage, file, media,
      loadNative: () => wsShapeTap(require('@system.test')),
      log: (l) => console.log('muse direct: ' + l) },
    config: { transport: 'gxws', noiseRelay: NOISE_RELAY || null } })
  return MD
}
// after two failed turns the watch records mp3 for the Mac / cloud; it tries Muse itself again a minute later
const DIRECT_RETRY_MS = 60000
function wantDirect() {
  if (INWATCH && S.directFails >= 2 && S.directFailAt && Date.now() - S.directFailAt > DIRECT_RETRY_MS) S.directFails = 0
  if (!INWATCH || PHONE || S.directFails >= 2) return false
  try {
    if (md().status().paired) return true
    claimIdentity()
  } catch (e) { console.log('muse direct: ' + String((e && e.message) || e).slice(0, 120) + ' @ ' + String((e && e.stack) || '').slice(0, 300)); S.directFails = 2 }
  return false
}
// First use: take over the pairing the Mac made (inwatch/tools/hand_identity_to_watch.py
// serves it once on port 8766 and then retires the Mac's copy, because the tokens rotate
// and only one owner may use them). Tried once per run, in the background.
const CLAIM_PORT = 8766
function claimIdentity() {
  if (S.claimed) return
  S.claimed = true
  ;(async () => {
    for (const base of RELAYS) {
      const url = base.replace(/:\d+$/, ':' + CLAIM_PORT) + '/muse-identity'
      try {
        const r = await fetch.fetch({ url, responseType: 'json', timeout: 3000 })
        if (r.code === 200 && r.data && r.data.refresh_token) {
          const ok = md().setup(r.data)
          console.log('muse direct: paired ' + !!(ok && ok.paired))
          return
        }
      } catch (e) {}
    }
  })()
}
// 16 kHz mono 16-bit PCM -> a WAV file
function wavOf(pcm) {
  const n = pcm.byteLength, out = new Uint8Array(44 + n), d = new DataView(out.buffer)
  const tag = (o, t) => { for (let i = 0; i < 4; i++) out[o + i] = t.charCodeAt(i) }
  tag(0, 'RIFF'); d.setUint32(4, 36 + n, true); tag(8, 'WAVE'); tag(12, 'fmt ')
  d.setUint32(16, 16, true); d.setUint16(20, 1, true); d.setUint16(22, 1, true)
  d.setUint32(24, PCM_RATE, true); d.setUint32(28, PCM_RATE * 2, true); d.setUint16(32, 2, true); d.setUint16(34, 16, true)
  tag(36, 'data'); d.setUint32(40, n, true); out.set(new Uint8Array(pcm), 44)
  return out
}
// One-shot WebSocket self-test after a failed direct turn (G12 2026-12-12: "websocket error 13: Permission
// denied" from the phone). Opens a few sockets with gxws, a dummy Authorization only, and logs what comes back:
// the Mac on the LAN (shows which headers arrive), a public echo server over wss, and the Muse host with no
// token (an HTTP error there shows how the phone reports a refused upgrade). Nothing secret is sent.
// The real upgrade's shape, recorded by wsShapeTap: the URL (vm_id, no secret) and each header's name and
// value LENGTH. The token itself is never kept, logged or sent anywhere else.
function wsShapeTap(m0) {
  const real = m0 && typeof m0.open !== 'function' && m0.default ? m0.default : m0
  if (!real || typeof real.open !== 'function') return m0
  const w = {}
  for (const k of Object.keys(real)) w[k] = typeof real[k] === 'function' ? ((f) => (...a) => real[f](...a))(k) : real[k]
  w.open = (url, hdr, max) => {
    const lens = String(hdr || '').split('\r\n').filter(Boolean).map((l) => { const i = l.indexOf(':'); return [l.slice(0, i), l.length - i - 1] })
    S.wsShape = { url: String(url), lens }
    console.log('muse diag shape: url ' + String(url).length + ' chars, query ' + (String(url).indexOf('?') >= 0) + ', headers ' + JSON.stringify(lens))
    return real.open(url, hdr, max)
  }
  return w
}
function diagTargets() {
  const mac = (RELAYS[0] || 'http://127.0.0.1').replace(/^https?:\/\//, '').replace(/:\d+$/, '')
  const sh = S.wsShape
  if (!sh) return []
  const path = sh.url.replace(/^wss?:\/\/[^/]+/, '')
    // the relay URL starts with its secret path: the Mac's test server gets only /v1/noise?...
    .replace(/^.*?(\/v1\/)/, '$1')
  // same path + query and headers of the same lengths, with dummy values ('x' * n)
  const hdr = sh.lens.map(([k, n]) => k + ':' + (k === 'Authorization' ? 'Bearer ' + 'x'.repeat(Math.max(0, n - 7)) : 'x'.repeat(n)) + '\r\n').join('')
  return [['mac-shape', 'ws://' + mac + ':8767' + path, hdr]]
}
// [label, data, opcode]: first bytes 0xB0.. mark each binary variant (see wsDiag)
function sendVariants() {
  const ab = (first, rest) => { const u = new Uint8Array(1 + rest.length); u[0] = first; u.set(rest, 1); return u.buffer }
  const ascii = (t) => { const u = new Uint8Array(t.length); for (let i = 0; i < t.length; i++) u[i] = t.charCodeAt(i); return u }
  const full = new Uint8Array(256); for (let i = 0; i < 256; i++) full[i] = i
  const mix = new Uint8Array(31); for (let i = 0; i < 31; i++) mix[i] = (i * 37 + 200) & 255
  return [
    // 2026-12-13 (9.0.10): on WearPro the phone's opcode 2 is a PING (the pong echoed our bytes) and a ping
    // over 125 bytes closes the socket, so 9.0.11 sends binary with opcode 1. Checked here: exact bytes?
    ['B6 bin 257 full-range op1', ab(0xb6, full), 1],
    ['B9 bin 32 like msg1 op1', ab(0xb9, mix), 1],
    ['B3 bin 0xB3 op1', ab(0xb3, new Uint8Array([0, 255, 128, 1, 2, 3, 4, 5, 6])), 1],
    ['B1 bin ascii op1', ab(0x61, ascii('1-ascii-x')), 1],
    ['BA text op2', 'BA-text-op2', 2],
    ['B2 bin 0xB2 op2 (ping)', ab(0xb2, new Uint8Array([0, 255, 128, 1, 2, 3, 4, 5, 6])), 2],
    ['BB bin 0xBB op3', ab(0xbb, new Uint8Array([0, 255, 128, 1, 2, 3, 4, 5, 6])), 3],
    ['B5 bin 0xB5 op0', ab(0xb5, new Uint8Array([0, 255, 128, 1, 2, 3, 4, 5, 6])), 0],
  ]
}
async function wsDiag() {
  if (S.diagDone) return
  S.diagDone = true
  let g
  try { const m0 = require('@system.test'); g = m0 && typeof m0.open !== 'function' && m0.default ? m0.default : m0 } catch (e) { return }
  if (!g || typeof g.open !== 'function') return
  for (const [name, url, hdr] of diagTargets()) {
    let h = -1
    try { h = g.open(url, hdr, 4096) } catch (e) { console.log('muse diag ' + name + ' open threw ' + e); continue }
    console.log('muse diag ' + name + ' open -> ' + h)
    if (typeof h !== 'number' || h < 0) continue
    const t0 = Date.now()
    let sent = false, end = false, vi = 0, nextAt = 0
    const variants = sendVariants()
    while (!end && Date.now() - t0 < 12000) {
      await wait(100)
      let ev
      while ((ev = g.poll(h))) {
        const d = typeof ev.data === 'string' ? '"' + ev.data.slice(0, 24) + '" (' + ev.data.length + ' chars)' : (ev.data ? '[' + ev.data.byteLength + ' bytes, first ' + (ev.data.byteLength ? new Uint8Array(ev.data)[0] : -1) + ']' : '')
        console.log('muse diag ' + name + ' +' + (Date.now() - t0) + 'ms event ' + ev.event + ' code ' + ev.code + ' op ' + ev.opcode + ' ' + d)
        if (ev.event === 2 || ev.event === 3) { end = true; break }
        if (!sent) { sent = true; nextAt = Date.now() + 2500; try { console.log('muse diag ' + name + ' send -> ' + g.send(h, 'diag-hello')) } catch (e) {} }
      }
      // send-variant probe (2026-12-13): the Mac relay got NOTHING from a Noise msg1 (ArrayBuffer, opcode 2)
      // while the string 'diag-hello' arrives. Each variant has its own first byte; the Mac (8767) logs what
      // arrives and echoes it, so the watch log and diag_server.log together show which ones get through.
      if (sent && !end && vi < variants.length && Date.now() >= nextAt) {
        const [label, data, op] = variants[vi++]
        nextAt = Date.now() + 400
        let r
        try { r = op === undefined ? g.send(h, data) : g.send(h, data, op) } catch (e) { r = 'threw ' + e }
        console.log('muse diag ' + name + ' variant ' + label + ' send -> ' + r)
      }
    }
    if (!end) console.log('muse diag ' + name + ' no close/error in 12 s')
    try { g.close(h, 1000, 'bye') } catch (e) {}
    await wait(600)
    try { g.free(h) } catch (e) {}
  }
  console.log('muse diag done')
}
const REPLY_URI = 'internal://files/muse_reply.mp3'
async function directBrain(clip) {
  const b = new Uint8Array(clip)
  // clip is the WAV hear() built from the .pcm recording. Safety net: the recorder picks the type from the
  // file name (.pcm -> raw PCM, firmware 0x1015c98c); if it ever wrote an mp3 instead, the "PCM" would be
  // about 2 bytes/ms instead of 16 (8 kHz 16-bit). (G12 2026-12-12: the first turn there was recorded as
  // mp3 before the identity arrived; museBrain now checks S.recPcm.)
  const recMs = Math.max(500, S.recMs || PCM_MS)
  const p = b.length > 44 ? b.subarray(44) : b
  const mp3 = (p[0] === 0x49 && p[1] === 0x44 && p[2] === 0x33) || (p[0] === 0xff && (p[1] & 0xe0) === 0xe0 && p.length < recMs * 6)
  if (b.length <= 44 || mp3) {
    console.log('muse direct: not pcm (' + p.length + ' bytes in ' + recMs + ' ms)')
    S.directFails = 2; throw new Error('no pcm')
  }
  let r
  try { r = await md().ask({ wav: b }) } catch (e) {
    S.directFails = (S.directFails || 0) + 1
    S.directFailAt = Date.now()
    console.log('muse direct: ask failed: ' + String((e && e.message) || e).slice(0, 160) + ' @ ' + String((e && e.stack) || '').slice(0, 300))
    // after any failed turn (once per run): the Mac's size probe shows which message sizes pass the phone
    setTimeout(() => { wsDiag().catch((x) => console.log('muse diag failed ' + x)) }, 1500)
    throw e
  }
  S.directFails = 0
  console.log('muse direct: Muse answered (' + String(r.text || '').length + ' chars, mp3 ' + (r.mp3 ? r.mp3.byteLength : 0) + ' bytes)')
  S.heard = r.heard || ''
  let src = ''
  if (r.mp3) {
    console.log('muse direct: writing the reply mp3')
    try { await file.write({ uri: REPLY_URI, data: r.mp3 }); src = REPLY_URI } catch (e) { console.log('muse direct: mp3 write failed ' + e) }
    console.log('muse direct: mp3 ' + (src ? 'written' : 'not written'))
  }
  return { text: r.text || '…', src, ms: r.ms, voice: src ? undefined : 'ans1' }
}

// The watch's requests time out after about 6 s, but Muse may think for 20 s:
// so the question is handed over at once, and the answer is fetched when ready.
const CLOUD_ORIGIN = CLOUD.replace(/^(https?:\/\/[^/]+).*$/, '$1')
async function cloudBrain(clip) {
  const r = await fetch.fetch({ url: CLOUD + '/turn', method: 'POST', header: { 'Content-Type': 'audio/mpeg' },
    data: clip, responseType: 'json', timeout: 6000 })
  if ((r.code !== 200 && r.code !== 202) || !r.data || !r.data.id) throw new Error('cloud ' + r.code)
  const id = r.data.id
  for (let tries = 0; tries < 30; tries++) {
    await wait(1500)
    let s
    try { s = await fetch.fetch({ url: CLOUD + '/turn/' + id, responseType: 'json', timeout: 5000 }) } catch (e) { continue }
    const d = s && s.code === 200 && s.data
    if (!d || d.state === 'working') continue
    if (d.state === 'error') throw new Error(d.error || 'muse')
    S.heard = d.heard || ''
    return { text: d.text || '…', src: d.audio ? CLOUD_ORIGIN + d.audio : '', ms: d.ms, voice: 'ans1' }
  }
  throw new Error('slow')
}

// moves the mouth for `ms`, as if speaking
function flap(ms) {
  const vm = S.vm
  const id = every(150, () => { vm.mouth = pick(['talk1', 'talk2', 'talk1', 'smile']) })
  later(ms, () => { stopTimer(id); vm.mouth = 'smile' })
}

// shows the answer a page at a time while the mouth moves; an answer is a
// string, or { text, voice } when a recorded clip goes with it
function talk(answer) {
  try { console.log('talk: ' + String((answer && answer.text) || '').length + ' chars, ' + ((answer && answer.src) ? 'own mp3' : 'clip ' + ((answer && answer.voice) || '-'))) } catch (e) {}
  enter('talk')
  S.talkAt = Date.now()
  const vm = S.vm
  vm.pose = 'close'
  vm.eyes = 'open'
  let spoken = 0
  let vq = null
  if (typeof answer === 'object') {
    if (answer.vq) vq = answer.vq
    else if (answer.src) { voice('', answer.src); spoken = answer.ms || 0 } else spoken = voice(answer.voice)
    answer = answer.text
  }
  // the phone route: the words are shown now; the voice plays when it arrives, and the bubble stays
  // until the last piece has been said (vqBusy)
  if (vq && !vq.finished) { vq.go = true; vqPump() }
  const pages = []
  const PAGE = 44
  for (let i = 0; i < answer.length; i += PAGE) pages.push(answer.slice(i, i + PAGE))
  // 2026-12-17 lab: a call reply's words can come after its voice has begun (onPhone 'answer_text')
  S.talkSet = (text) => { pages.length = 0; for (let i = 0; i < text.length; i += PAGE) pages.push(text.slice(i, i + PAGE)); p = 0; showPage() }
  let p = 0, speaking = true
  const showPage = () => {
    vm.say = pages[p]
    speaking = true
    const ms = spoken && pages.length === 1 ? spoken : Math.max(2400, pages[p].length * 190)
    later(ms, () => { speaking = false; vm.mouth = 'smile' })
  }
  showPage()
  every(150, () => {
    if (!speaking) return
    vm.mouth = pick(['talk1', 'talk2', 'talk1', 'smile'])
  })
  every(Math.max(3400, (spoken && pages.length === 1 ? spoken : PAGE * 190) + 1000), () => {
    p++
    if (p < pages.length) return showPage()
    // the voice is still coming or still playing: go back to the first page and keep the bubble up
    if (vqBusy()) {
      if (Date.now() - S.talkAt > 150000) { vqStop('timed out'); return finishTalk() }
      p = 0; return showPage()
    }
    finishTalk()
  })
}

function finishTalk() {
  vqStop('talk ended')
  const vm = S.vm
  enter('idle')
  vm.mouth = 'smile'; vm.eyes = 'happy'
  vm.pose = 'happy'
  later(1400, () => { vm.pose = 'idle'; vm.eyes = 'open' })
  popHeart()
  later(1800, () => {
    vm.bubble = false
    screenKeep(false)
    goIdle()
  })
}

// the screen went dark (or the app was left): show the dim line drawing of
// Muse dozing, and wake only once a minute for the clock; the drawing moves
// a few pixels each time so the OLED does not burn in
// keeps the screen on for `on`, or always while the in-app switch is ON (a private note plan 1:
// setKeepScreenOn holds even while charging, where the system's "always" setting falls back to 15 s)
function screenKeep(on) {
  try { brightness.setKeepScreenOn(!!on || KEEP.on()) } catch (e) {}
}
// with the screen kept on and nobody touching it for STANDBY_MS, Muse goes to the dim line drawing (the
// same as when the screen goes dark, moved a few pixels each minute against burn-in) but the screen stays on
const STANDBY_MS = 180000
function standbyCheck() {
  if (!KEEP.on() || S.standby || !S.vm || AT.on) return
  if (['called', 'listen', 'think', 'talk'].includes(S.mode) || vqBusy() || S.vm.volOn) return
  if (Date.now() - (S.touchAt || S.shownAt || 0) < STANDBY_MS) return
  console.log('screen: standby drawing (kept on, nobody touched it for ' + Math.round(STANDBY_MS / 60000) + ' min)')
  const vm = S.vm
  quiet()
  clearBucket(S.act)
  stopZ()
  S.standby = true
  S.mode = 'doze'
  vm.bubble = false
  vm.aod = true
  updateClock()
  let k = 0
  const drift = [[0, 0], [6, -4], [-5, -8], [4, 3], [-6, 2], [2, -10]]
  S.standbyDrift = every(60000, () => { k = (k + 1) % drift.length; S.vm.aodT = `translate(${drift[k][0]}px, ${drift[k][1]}px)` }, S.base)
}
// any touch, the crown or a call: back from the standby drawing. True when it was in standby.
function wakeStandby() {
  S.touchAt = Date.now()
  if (!S.standby) return false
  S.standby = false
  if (S.standbyDrift) { stopTimer(S.standbyDrift); S.standbyDrift = 0 }
  S.vm.aod = false
  S.vm.aodT = 'translate(0px, 0px)'
  S.mode = 'idle'
  console.log('screen: back from the standby drawing')
  return true
}
function dimScreen(vm) {
  quiet()
  if (S.stopRec) S.stopRec()
  clearBucket(S.act)
  clearBucket(S.base)
  stopZ()
  try { brightness.setKeepScreenOn(false) } catch (e) {}
  S.standby = false; S.standbyDrift = 0; S.standbyTimer = 0; S.panelTimer = 0
  S.shown = false
  if (vm.volOn) vm.volOn = false
  vm.volMini = false
  S.mode = 'doze'
  vm.bubble = false
  vm.aod = true
  updateClock()
  let k = 0
  const drift = [[0, 0], [6, -4], [-5, -8], [4, 3], [-6, 2], [2, -10]]
  every(60000, () => {
    updateClock()
    hiddenNudge()
    k = (k + 1) % drift.length
    S.vm.aodT = `translate(${drift[k][0]}px, ${drift[k][1]}px)`
  }, S.base)
}

// ---------------------------------------------------------------- page object

export default {
  data: {
    clock: '', mood: '',
    pose: 'idle', eyes: 'open', mouth: 'smile',
    walkT: 'translate(0px, 0px) scale(1, 1)',
    rollT: 'rotate(0deg)', hopT: 'translate(0px, 0px)',
    breathT: 'scale(1, 1)', headT: 'translate(0px, 0px)',
    pawT: 'translate(0px, 0px)',
    tearO: 0, sweatO: 0, sweatT: 'translate(0px, 0px)',
    heartO: 0, heartT: 'translate(0px, 0px) scale(0.6, 0.6)',
    zz: 0,
    exO: 0, exT: 'scale(0.3, 0.3)',
    ringO: 0, ringT: 'scale(0.86, 0.86)',
    dots: 0,
    bubble: false, say: '',
    aod: false, aodT: 'translate(0px, 0px)',
    volOn: false, volMini: false, volBar: '', volLabel: '', murLabel: '', keepLabel: '',
  },

  onInit() {
    S.vm = this
  },

  onShow() {
    S.vm = this
    // stay on screen: Muse lives here (a hint to the system, not a guarantee)
    try { app.keepForeground({ enable: true }) } catch (e) {}
    clearBucket(S.base)
    this.aod = false
    S.shown = true; S.shownAt = Date.now(); S.standby = false; S.standbyDrift = 0
    startBaseLoops()
    talkVolume(true)        // Muse's own level while the app is open (the owner's comes back on hide)
    console.log('page: shown (mode ' + S.mode + (AT.on ? ', test run on' : '') + ')')
    S.diagUntil = Date.now() + 90000
    try { brightness.setKeepScreenOn(true) } catch (e) {}
    // after 90 s the system's own timeout applies again, unless the in-app "screen stays on" switch is ON
    later(90000, () => { if (!AT.on && !['called', 'listen', 'think', 'talk'].includes(S.mode)) screenKeep(false) }, S.base)
    S.standbyTimer = 0; S.panelTimer = 0
    if (KEEP.on()) console.log('screen: kept on by the app switch')
    standbyArm()
    console.log('settings: ' + VOLC.label(VOLC.want(S.volNow == null ? 5 : S.volNow)) + (VOLC.chosen() ? ' (chosen)' : '') + ', ' + MUR.label() + ', ' + KEEP.label() + ', ' + KEEPMUSE.label())
    every(2000, applyDiag, S.base)
    every(NUDGE_MS, phoneNudge, S.base)
    if (PHONE) later(4000, phoneShown, S.base)
    later(2000, netProbe, S.base)
    later(3000, memProbe, S.base)
    diag('v9.1.46')
    // 2026-12-17 playback lab by storage (one run): storage 'muse.lab' = 'play'
    try { const lk = storage.get(LAB_KEY); if (lk) { try { storage.delete(LAB_KEY) } catch (e) {} ; later(3000, () => labWant('storage:' + lk + ':' + Date.now(), String(lk), 'storage'), S.base) } } catch (e) {}
    if (AUTOTEST) {
      if (AT.on) { try { brightness.setKeepScreenOn(true) } catch (e) {} }
      later(1500, autotestPoll, S.base)
      every(20000, autotestPoll, S.base)
      every(300000, () => console.log('alive: mode ' + S.mode + (AT.on ? ', test run ' + AT.done + (AT.count ? '/' + AT.count : '') : '')), S.base)
    }
    if (DEBUG_START === 'aod') later(1500, () => dimScreen(this), S.base)
    else if (DEBUG_START) later(800, () => (DEBUG_START === 'call' ? call() : ACT[DEBUG_START]()))
    else goIdle(2500)
  },

  onHide() {
    console.log('page: hidden (mode ' + S.mode + ')')
    if (PH.held) { console.log('phone: held question ' + PH.held + ' dropped (app hidden)'); try { phoneSend({ t: 'drop_held' }) } catch (e) {} ; PH.held = null; S.wakeText = '' }
    talkVolume(false)
    phoneHidden()
    dimScreen(this)
  },

  onDestroy() {
    talkVolume(false)
    clearBucket(S.act)
    clearBucket(S.base)
  },

  // ---- 9.1.24: the settings panel (volume, murmurs, screen stays on). Opened by a long press, a tap on
  // the clock or an up/down swipe; closes after 5 s untouched or with a tap outside it.
  onLong(e) {
    stopEv(e)
    S.longAt = Date.now()
    console.log('input: long press')
    if (wakeStandby()) { goIdle(1500); return }
    panelOpen()
  },
  onClockTap(e) {
    stopEv(e)
    if (afterLong()) return
    if (wakeStandby()) { goIdle(1500); return }
    if (S.vm.volOn) panelClose(); else panelOpen()
  },
  onVolUp(e) { stopEv(e); if (!afterLong()) volBy(1) },
  onVolDown(e) { stopEv(e); if (!afterLong()) volBy(-1) },
  onMur(e) {
    stopEv(e)
    if (afterLong()) return
    const on = MUR.toggle()
    console.log('settings: ' + MUR.label())
    panelOpen()
    if (on && !['called', 'listen', 'think', 'talk'].includes(S.mode)) voice('hello')
  },
  onKeep(e) {
    stopEv(e)
    if (afterLong()) return
    const on = KEEP.toggle()
    console.log('settings: ' + KEEP.label())
    screenKeep(on || AT.on || ['called', 'listen', 'think', 'talk'].includes(S.mode))
    standbyArm()
    panelOpen()
  },
  onPanel(e) { stopEv(e); panelOpen() },
  onSwipe(e) {
    const dir = e && e.direction
    console.log('input: swipe ' + dir)
    if (dir === 'up' || dir === 'down') { stopEv(e); if (wakeStandby()) goIdle(1500); volBy(dir === 'up' ? 1 : -1) }    // left/right: the system's back
  },

  // tap: a happy reaction; wakes it if asleep; skips ahead while talking
  onTap() {
    const vm = S.vm
    if (Date.now() - (S.panelTapAt || 0) < 400) return          // a panel button's tap that bubbled up
    if (afterLong()) return
    if (wakeStandby()) { enter('idle'); vm.eyes = 'wide'; hop(10); later(600, wakeUp); return }
    if (vm.volOn) { panelClose(); return }
    if (S.mode === 'doze') { enter('idle'); vm.eyes = 'wide'; hop(10); later(600, wakeUp); return }
    if (S.mode === 'talk') { quiet(); finishTalk(); return }
    if (stopListening()) return
    if (['called', 'listen', 'think'].includes(S.mode)) return
    if (vm.pose === 'close') {
      vm.eyes = 'happy'; vm.mouth = 'laugh'
      later(1200, () => { vm.eyes = 'open'; vm.mouth = 'smile' }, S.base)
      return
    }
    if (vm.pose === 'work') { popHeart(); return }
    vm.eyes = 'happy'
    vm.pose = 'happy'
    popHeart(); hop(12)
    voice(pick(['tap1', 'tap2', 'tap3']))
    later(1300, () => { vm.pose = 'idle'; if (vm.eyes === 'happy') vm.eyes = 'open' }, S.base)
  },

  // 9.1.28: the function button as a talk button (like the official charm: hold it while
  // talking). Pressed: listening starts at once (no greeting, so no word is lost); let go after a hold of 0.6 s
  // or more: the question ends there; a short press: the end of speech ends it. Pressed while listening: ends it.
  // Which keys and whether keyup comes at all is not known on the watch yet: the first 20 key events are logged.
  onKey(e) {
    keyLog(e)
    if (e.type === 'keyup') { S.keyUpSeen = true; if (e.key === 'Fn') fnUp(); return }
    if (e.type !== 'keydown') return
    if (wakeStandby()) goIdle(1500)
    if (e.key === 'Fn') {
      e.stopPropagation()
      fnDown()
    }
  },

  onWheel(e) {
    if (!e || !e.deltaY) return
    const was = S.standby
    if (wakeStandby()) goIdle(1500)
    // 9.1.24: while the panel is open or Muse talks, the crown is the volume (talking, it did nothing before)
    if (!was && (S.vm.volOn || S.mode === 'talk')) { volBy(e.deltaY < 0 ? 1 : -1); return }
    call()
  },
}

// the tap that may come when a long press is let go is not a tap (once, within 1.5 s)
function afterLong() {
  if (S.longAt && Date.now() - S.longAt < 1500) { S.longAt = 0; return true }
  S.longAt = 0
  return false
}
function standbyArm() {
  if (KEEP.on() && !S.standbyTimer) S.standbyTimer = every(30000, standbyCheck, S.base)
  else if (!KEEP.on() && S.standbyTimer) { stopTimer(S.standbyTimer); S.standbyTimer = 0 }
}
function stopEv(e) {
  S.panelTapAt = Date.now()
  try { if (e && e.stopPropagation) e.stopPropagation() } catch (x) {}
}
function panelShow() {
  const vm = S.vm
  const n = VOLC.want(S.volNow == null ? 5 : S.volNow)
  vm.volBar = VOLC.bar(n); vm.volLabel = VOLC.label(n); vm.murLabel = MUR.label(); vm.keepLabel = KEEP.label()
}
function panelOpen() {
  const vm = S.vm
  if (!vm || vm.aod) return
  if (['called', 'listen', 'think'].includes(S.mode)) return   // a tap must still stop the recording
  S.touchAt = Date.now()
  panelShow()
  if (S.mode === 'talk') { vm.volMini = true; vm.volOn = false } else vm.volOn = true
  if (S.panelTimer) stopTimer(S.panelTimer)
  S.panelTimer = later(5000, panelClose, S.base)
}
function panelClose() {
  const vm = S.vm
  if (S.panelTimer) { stopTimer(S.panelTimer); S.panelTimer = 0 }
  if (vm) { vm.volOn = false; vm.volMini = false }
}
function volBy(k) {
  const n = VOLC.by(k, S.volNow)
  console.log('settings: ' + VOLC.label(n))
  panelOpen()
}
