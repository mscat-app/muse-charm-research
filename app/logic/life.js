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
/* MUSEDIRECT BUNDLE */

// ---------------------------------------------------------------- voice
//
// The watch has no speech synthesis, so every line is a recorded clip in
// /assets/voice/<id>.mp3 (made by tools/make_voice.py). Clip lengths in ms
// are filled in by tools/gen_ux.py from src/assets/voice.json.
const VOICE_MS = {} // filled by gen_ux

function voice(id, src) {
  try {
    if (!S.player) S.player = media.createAudioPlayer()
    const p = S.player
    try { p.stop() } catch (e) {}
    p.src = src || '/assets/voice/' + id + '.mp3'
    p.play()
  } catch (e) {}
  return VOICE_MS[id] || 1500
}
function quiet() {
  try { if (S.player) S.player.stop() } catch (e) {}
}

const rand = (a, b) => a + Math.random() * (b - a)
const pick = (list) => list[Math.floor(Math.random() * list.length)]

function later(ms, fn, bucket) {
  const id = setTimeout(fn, ms)
  ;(bucket || S.act).push({ id, t: 'timeout' })
  return id
}
function every(ms, fn, bucket) {
  const id = setInterval(fn, ms)
  ;(bucket || S.act).push({ id, t: 'interval' })
  return id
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

function scaleAt(d) { return 0.45 + 0.55 * d }
function placeT(x, d) {
  const s = scaleAt(d)
  const feet = 300 + 144 * d
  const ty = Math.round(feet - STAGE_CY - FEET * s)
  return `translate(${Math.round(x)}px, ${ty}px) scale(${s.toFixed(3)}, ${s.toFixed(3)})`
}
function maxX(d) { return Math.max(0, 184 - 125 * scaleAt(d) - 6) }
function atHome() { return Math.abs(S.pos.x) < 2 && S.pos.d > 0.98 }

// walk to (x, d) with a little waddle, then call done
// Walking: the legs step and the arms swing (frames made by tools/make_walk.py),
// with a small bob. Going deeper into the screen, Muse is seen from behind.
const STEP_MS = 200
function walkTo(x, d, done) {
  const vm = S.vm
  const away = d < S.pos.d - 0.04
  const frames = away ? ['backa', 'back', 'backb', 'back'] : ['walka', 'idle', 'walkb', 'idle']
  S.pos = { x, d }
  vm.walkT = placeT(x, d)
  let k = 0
  const step = every(STEP_MS, () => {
    k = (k + 1) % 4
    vm.pose = frames[k]
    vm.hopT = k % 2 ? 'translate(0px, 0px)' : 'translate(0px, -4px)'
  })
  vm.pose = frames[0]
  later(WALK_MS, () => {
    clearInterval(step)
    vm.hopT = 'translate(0px, 0px)'
    if (away) {
      // stop, then turn round to face the front again
      vm.pose = 'back'
      later(450, () => { vm.pose = 'idle'; if (done) done() })
    } else {
      vm.pose = 'idle'
      if (done) done()
    }
  })
}
function goHome(done) {
  if (atHome()) return done()
  walkTo(0, 1, done)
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
  later(delay != null ? delay : rand(6000, 14000), nextActivity)
}

function nextActivity() {
  const table = isNight()
    ? [['doze', 55], ['yawn', 14], ['look', 12], ['wander', 10], ['roll', 4], ['approach', 5]]
    : [['wander', 24], ['look', 18], ['busy', 18], ['approach', 10], ['yawn', 9], ['roll', 8], ['doze', 5], ['idle', 8]]
  let r = Math.random() * table.reduce((s, x) => s + x[1], 0)
  for (const [name, w] of table) {
    if ((r -= w) <= 0) return ACT[name]()
  }
  return goIdle()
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
      const d = Math.random() < 0.35 ? rand(0, 0.25) : rand(0.2, 1)
      const m = maxX(d)
      const x = rand(-m, m)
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

// ---------------------------------------------------------------- talking

function call() {
  const now = Date.now()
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
  goHome(() => later(away ? 200 : 900, listen))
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
    vm.say = 'きいてるよ…（タップでおわり）'
    vm.eyes = 'open'; vm.mouth = 'smile'
    hear(REC_MS).then(
      (clip) => { if (S.mode === 'listen') think(clip) },
      (e) => { if (S.mode === 'listen') talk({ text: 'マイクがつかえないみたい… ' + why(e), voice: 'sorry' }) }
    )
  })
}

const REC_MS = 6000            // longest question; a tap ends it sooner
const REC_URI = 'internal://tmp/question.mp3'
const REC_PCM = 'internal://tmp/question.pcm'   // in-watch Muse wants WAV: raw PCM + a header
const wait = (ms) => new Promise((ok) => setTimeout(ok, ms))
const why = (e) => String((e && (e.code || e.message)) || e).slice(0, 16)

// records until `ms` pass or stopListening() is called; resolves to the mp3 bytes
function hear(ms) {
  const pcm = wantDirect()
  const uri = pcm ? REC_PCM : REC_URI
  return new Promise((ok, fail) => {
    let rec
    let done = false
    const finish = async () => {
      if (done) return
      done = true
      S.stopRec = null
      try { rec.stop() } catch (e) {}
      await wait(400)
      try { rec.release() } catch (e) {}
      try { ok(await file.read({ uri })) } catch (e) { fail(e) }
    }
    try {
      rec = media.createAudioRecord()
      rec.onerror = (e) => { if (!done) { done = true; fail(e) } }
      Promise.resolve(rec.start(pcm ? { uri, format: 'pcm', sample: 16000, channel: 1, bitrate: 16 } : { uri, sample: 16000, channel: 1, bitrate: 16 }))
        .then(() => {
          S.stopRec = finish
          later(ms, finish)
          // a slow "listening" wiggle so it is clear Muse is all ears
          let k = 0
          every(500, () => { k++; setHead(k % 2 ? 2 : -2, 0) })
        }, fail)
    } catch (e) { fail(e) }
  })
}

function stopListening() {
  if (S.mode === 'listen' && S.stopRec) { S.stopRec(); return true }
  return false
}

function think(clip) {
  enter('think')
  const vm = S.vm
  vm.pose = 'close'
  vm.eyes = 'up'; vm.mouth = 'smile'; setHead(0, 0)
  let k = 0
  vm.say = 'うーん'
  voice('think')
  every(380, () => { k = (k + 1) % 4; vm.say = 'うーん' + '.'.repeat(k) })
  const ask = S.brain || museBrain
  Promise.resolve(ask(clip)).then(
    (answer) => talk(answer),
    (e) => talk({ text: 'ごめんね、うまくつながらないみたい… ' + why(e), voice: 'sorry' })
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
  return { text: r.data.text, src: RELAY + r.data.audio, ms: r.data.ms }
}

// the real Muse: inside the watch first (patched firmware), then the cloud relay, then the Mac
async function museBrain(clip) {
  if (wantDirect()) return directBrain(clip)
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
      loadNative: () => require('@system.test'),
      log: (l) => console.log('muse direct: ' + l) },
    config: { transport: 'gxws' } })
  return MD
}
function wantDirect() {
  if (!INWATCH || S.directFails >= 2) return false
  try {
    if (md().status().paired) return true
    claimIdentity()
  } catch (e) { console.log('muse direct: ' + why(e)); S.directFails = 2 }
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
  d.setUint32(24, 16000, true); d.setUint32(28, 32000, true); d.setUint16(32, 2, true); d.setUint16(34, 16, true)
  tag(36, 'data'); d.setUint32(40, n, true); out.set(new Uint8Array(pcm), 44)
  return out
}
const REPLY_URI = 'internal://files/muse_reply.mp3'
async function directBrain(clip) {
  const b = new Uint8Array(clip)
  // the recorder ignored 'pcm' and made an mp3: the in-watch route cannot use it
  if ((b[0] === 0x49 && b[1] === 0x44 && b[2] === 0x33) || (b[0] === 0xff && (b[1] & 0xe0) === 0xe0)) {
    S.directFails = 2; throw new Error('no pcm')
  }
  let r
  try { r = await md().ask({ wav: wavOf(clip) }) } catch (e) { S.directFails = (S.directFails || 0) + 1; throw e }
  S.directFails = 0
  S.heard = r.heard || ''
  let src = ''
  if (r.mp3) { try { await file.write({ uri: REPLY_URI, data: r.mp3 }); src = REPLY_URI } catch (e) {} }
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
  later(ms, () => { clearInterval(id); vm.mouth = 'smile' })
}

// shows the answer a page at a time while the mouth moves; an answer is a
// string, or { text, voice } when a recorded clip goes with it
function talk(answer) {
  enter('talk')
  const vm = S.vm
  vm.pose = 'close'
  vm.eyes = 'open'
  let spoken = 0
  if (typeof answer === 'object') {
    if (answer.src) { voice('', answer.src); spoken = answer.ms || 0 } else spoken = voice(answer.voice)
    answer = answer.text
  }
  const pages = []
  const PAGE = 44
  for (let i = 0; i < answer.length; i += PAGE) pages.push(answer.slice(i, i + PAGE))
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
    finishTalk()
  })
}

function finishTalk() {
  const vm = S.vm
  enter('idle')
  vm.mouth = 'smile'; vm.eyes = 'happy'
  vm.pose = 'happy'
  later(1400, () => { vm.pose = 'idle'; vm.eyes = 'open' })
  popHeart()
  later(1800, () => {
    vm.bubble = false
    try { brightness.setKeepScreenOn(false) } catch (e) {}
    goIdle()
  })
}

// the screen went dark (or the app was left): show the dim line drawing of
// Muse dozing, and wake only once a minute for the clock; the drawing moves
// a few pixels each time so the OLED does not burn in
function dimScreen(vm) {
  quiet()
  if (S.stopRec) S.stopRec()
  clearBucket(S.act)
  clearBucket(S.base)
  stopZ()
  try { brightness.setKeepScreenOn(false) } catch (e) {}
  S.mode = 'doze'
  vm.bubble = false
  vm.aod = true
  updateClock()
  let k = 0
  const drift = [[0, 0], [6, -4], [-5, -8], [4, 3], [-6, 2], [2, -10]]
  every(60000, () => {
    updateClock()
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
    startBaseLoops()
    if (DEBUG_START === 'aod') later(1500, () => dimScreen(this), S.base)
    else if (DEBUG_START) later(800, () => (DEBUG_START === 'call' ? call() : ACT[DEBUG_START]()))
    else goIdle(2500)
  },

  onHide() {
    dimScreen(this)
  },

  onDestroy() {
    clearBucket(S.act)
    clearBucket(S.base)
  },

  // tap: a happy reaction; wakes it if asleep; skips ahead while talking
  onTap() {
    const vm = S.vm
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

  onKey(e) {
    if (e.type !== 'keydown') return
    if (e.key === 'Fn') {
      e.stopPropagation()
      call()
    }
  },

  onWheel(e) {
    if (Math.abs(e.deltaY) > 0) call()
  },
}
