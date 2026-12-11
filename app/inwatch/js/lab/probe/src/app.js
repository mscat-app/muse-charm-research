import wsf from '@system.websocketfactory'
import fetch from '@system.fetch'
import file from '@system.file'
import media from '@system.media'
import storage from '@system.storage'
const CFG = { host: "127.0.0.1", http: 18431, ws: 18432 }
function keys(o) { var r = []; try { for (var k in o) r.push(k + ':' + typeof o[k]) } catch (e) { r.push('ERR ' + e) } try { Object.getOwnPropertyNames(o).forEach(function (k) { if (r.indexOf(k) < 0) r.push('own ' + k) }) } catch (e) {} try { var p = Object.getPrototypeOf(o); if (p) Object.getOwnPropertyNames(p).forEach(function (k) { r.push('proto ' + k) }) } catch (e) {} return r.join(',') }
function L(s) { console.log('PROBE ' + s) }
export default {
  onCreate() {
    L('onCreate globals TextEncoder=' + typeof TextEncoder + ' atob=' + typeof atob + ' crypto=' + typeof crypto + ' BigInt=' + typeof BigInt + ' performance=' + typeof performance + ' setInterval=' + typeof setInterval + ' Promise=' + typeof Promise + ' Symbol.asyncIterator=' + typeof Symbol.asyncIterator)
    var gl = Object.getOwnPropertyNames(globalThis); for (var gi = 40; gi < gl.length; gi += 25) L('globals ' + gi + ': ' + gl.slice(gi, gi + 25).join(',')); L('wsf=' + keys(wsf)); L('fetch=' + keys(fetch)); L('file=' + keys(file)); L('media=' + keys(media)); L('storage=' + keys(storage))
    var t0 = Date.now()
    fetch.fetch({ url: 'http://' + CFG.host + ':' + CFG.http + '/hello', method: 'GET', responseType: 'text', header: { 'X-Test': 'a' } }).then(function (r) { L('fetch ok code=' + r.code + ' data=' + String(r.data).slice(0, 80) + ' ms=' + (Date.now() - t0) + ' hdrs=' + JSON.stringify(r.headers).slice(0, 200)) }, function (e) { L('fetch err ' + JSON.stringify(e)) })
    var ws
    try {
      ws = wsf.create({ url: 'ws://' + CFG.host + ':' + CFG.ws + '/v1/noise?vm_id=x', header: { Authorization: 'Bearer probe-token' } })
      L('ws created type=' + typeof ws + ' keys=' + keys(ws))
    } catch (e) { L('create threw ' + e) }
    if (ws) {
      ws.onopen = function (a) { L('onopen ' + JSON.stringify(a)); try { var b = new Uint8Array([1, 2, 3, 250]); var r = ws.send({ data: b.buffer }); L('send ab ret=' + r); var big = new Uint8Array(20000); big[0] = 7; big[19999] = 9; ws.send({ data: big.subarray(0, 20000).buffer }); try { ws.send({ data: new Uint8Array([5,6,7]) }); L('send u8 ok') } catch (e) { L('send u8 threw ' + e) }; setTimeout(function () { try { L('close ret=' + ws.close({ code: 1000, reason: 'bye' })) } catch (e) { L('close threw ' + e) } }, 1500) } catch (e) { L('send ab threw ' + e) } try { L('send str ret=' + ws.send({ data: 'hello' })) } catch (e) { L('send str threw ' + e) } }
      ws.onmessage = function (m) { L('onmessage ' + keys(m) + ' type=' + typeof (m && m.data) + ' isAB=' + (m && m.data instanceof ArrayBuffer) + ' len=' + (m && m.data && (m.data.byteLength || m.data.length)) + ' isBinary=' + (m && m.isBinary)); try { L('dtype=' + Object.prototype.toString.call(m.data) + ' ctor=' + (m.data && m.data.constructor && m.data.constructor.name) + ' byteLength=' + m.data.byteLength + ' u8=' + (typeof m.data !== 'string' ? Array.prototype.slice.call(new Uint8Array(m.data), 0, 6).join(',') : '')) } catch (e) { L('dtype err ' + e) }
      try { if (m.data instanceof ArrayBuffer) L('bytes=' + Array.prototype.join.call(new Uint8Array(m.data), ',')) } catch (e) {} }
      ws.onclose = function (c) { L('onclose ' + JSON.stringify(c)) }
      ws.onerror = function (e) { L('onerror ' + JSON.stringify(e)) }
    }
    // file + media
    var mp3 = new Uint8Array(0)
    fetch.fetch({ url: 'http://' + CFG.host + ':' + CFG.http + '/tone.mp3', responseType: 'arraybuffer' }).then(function (r) {
      L('mp3 fetched code=' + r.code + ' len=' + (r.data && r.data.byteLength))
      return file.write({ uri: 'internal://files/probe_tts.mp3', data: r.data }).then(function () {
        return file.access({ uri: 'internal://files/probe_tts.mp3' })
      }).then(function (ok) {
        L('file write ok access=' + ok)
        return file.read({ uri: 'internal://files/probe_tts.mp3' })
      }).then(function (ab) {
        L('file read back len=' + ab.byteLength)
        var p = media.createAudioPlayer()
        L('player keys=' + keys(p))
        p.onplay = function () { L('player onplay duration=' + p.duration) }
        p.onerror = function (e) { L('player onerror ' + JSON.stringify(e)) }
        p.onended = function () { L('player onended pos=' + p.position + ' status=' + p.status) }
        p.onstop = function () { L('player onstop') }
        p.ontimeupdate = function () { L('player timeupdate ' + p.position) }
        p.src = 'internal://files/probe_tts.mp3'
        p.play()
        setTimeout(function () { L('player after 1s status=' + p.status + ' pos=' + p.position + ' dur=' + p.duration) }, 1000)
      })
    }).catch(function (e) { L('file/media err ' + e + ' ' + JSON.stringify(e)) })
    try { storage.set('probe', { a: 1 }); L('storage get=' + JSON.stringify(storage.get('probe'))) } catch (e) { L('storage threw ' + e) }
    var w2 = wsf.create({ url: 'ws://127.0.0.1:1/x', header: {} }); w2.onerror = function (e) { L('w2 onerror ' + JSON.stringify(e)) }; w2.onclose = function (e) { L('w2 onclose ' + JSON.stringify(e)) }; w2.onopen = function () { L('w2 open?!') }
    fetch.fetch({ url: 'http://' + CFG.host + ':' + CFG.http + '/missing401', method: 'POST', header: { 'Content-Type': 'application/json' }, data: JSON.stringify({ a: 'あ' }), responseType: 'json' }).then(function (r) { L('post code=' + r.code + ' data=' + JSON.stringify(r.data)) }, function (e) { L('post err ' + JSON.stringify(e) + ' ' + e) })
    fetch.fetch({ url: 'http://127.0.0.1:1/x', responseType: 'text', timeout: 2000 }).then(function (r) { L('refused code=' + r.code) }, function (e) { L('refused err ' + JSON.stringify(e) + ' ' + e) })
    var tt = Date.now(), cnt = 0; (function tick() { cnt++; if (cnt < 200) setTimeout(tick, 0); else L('200 setTimeout(0) ticks in ' + (Date.now() - tt) + ' ms') })()
    setTimeout(function () { L('DONE') }, 9000)
  }
}
