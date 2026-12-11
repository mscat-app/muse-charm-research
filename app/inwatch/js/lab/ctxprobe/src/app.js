import storage from '@system.storage'
import fetch from '@system.fetch'
// Which JS contexts may call @system modules / console.log? (microtasks vs timers)
function T(tag) {
  var s = 'ok'
  try { storage.set('k', { v: tag }); s = JSON.stringify(storage.get('k')) } catch (e) { s = 'storage threw ' + e }
  try { console.log('CTX ' + tag + ' ' + s) } catch (e) { try { storage.set('err_' + tag, String(e)) } catch (e2) {} }
}
function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms) }) }
export default {
  onCreate() {
    T('A-sync-onCreate')
    Promise.resolve().then(function () { T('B-microtask-from-onCreate') })
    setTimeout(function () {
      T('C-timer')
      Promise.resolve().then(function () { T('D-microtask-from-timer') })
      ;(async function () { await sleep(10); T('E-after-await-sleep') ; await null; T('F-after-await-null') })()
    }, 100)
    setTimeout(function () {
      fetch.fetch({ url: 'http://127.0.0.1:9/x' }).then(function () {}, function () { T('G-fetch-reject-cb'); Promise.resolve().then(function () { T('H-microtask-from-fetch-cb') }) })
    }, 300)
    setTimeout(function () {
      var errs = []; ['B-microtask-from-onCreate','D-microtask-from-timer','E-after-await-sleep','F-after-await-null','H-microtask-from-fetch-cb'].forEach(function (k) { try { var v = storage.get('err_' + k); if (v) errs.push(k + ': ' + v) } catch (e) {} })
      console.log('CTX errors ' + JSON.stringify(errs)); console.log('CTX END')
    }, 1500)
  },
}
