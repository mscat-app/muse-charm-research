// Keeps Muse "resident": one system.schedule job wakes the app every minute
// (even after the system has closed it) and brings Muse back to the front,
// unless another app is open. Found in the emulator (docs/10_resident.md):
// the job cold-starts a closed app (onCreate -> trigger method), and
// launch.launch() brings it to the foreground. The runtime allows at most 5
// jobs per app, so the job id is stored and the old job cancelled first.
import schedule from '@system.schedule'
import launch from '@system.launch'
import storage from '@system.storage'

// installed on the watch in place of the wooden-fish app; its own id in the emulator
const MUSE_PKGS = ['com.xfaith.woodenfish', 'com.museling.sheep']
const JOB_KEY = 'muse_resident_job'
const OFF_KEY = 'muse_resident_off'     // set to true to stop coming back
const EVERY_MS = 60 * 1000              // the runtime's minimum

function running() {
  try { return launch.getRunning() || [] } catch (e) { return [] }
}

function ownPkg(list) {
  return MUSE_PKGS.find((p) => list.indexOf(p) >= 0) || MUSE_PKGS[0]
}

function armJob() {
  try {
    const old = storage.get(JOB_KEY)
    if (old !== undefined && old !== null && old >= 0) { try { schedule.cancel(old) } catch (e) {} }
    if (storage.get(OFF_KEY)) { storage.delete(JOB_KEY); return }
    const id = schedule.scheduleJob({ type: 2, timeout: EVERY_MS, interval: EVERY_MS, triggerMethod: 'museTick' })
    storage.set(JOB_KEY, id)
    console.log('muse resident: job ' + id + ' (old ' + old + ')')
  } catch (e) { console.log('muse resident: no schedule ' + e) }
}

export default {
  onCreate() {
    console.log('muse: created')
    armJob()
  },
  onDestroy() { console.log('muse: destroyed') },

  // every minute: come back to the front, but never over another app
  museTick() {
    try {
      if (storage.get(OFF_KEY)) return
      const list = running()
      const me = ownPkg(list)
      const others = list.filter((p) => p.indexOf(me) !== 0 && !/launcher|dial|clock/i.test(p))
      if (others.length) return
      launch.launch(me)
    } catch (e) { console.log('muse resident: tick failed ' + e) }
  },
}
