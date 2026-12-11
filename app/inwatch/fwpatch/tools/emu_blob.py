#!/usr/bin/env python3
"""Run the FINAL appended code of a patched app.bin (the bytes inside the patched OTA, as dumped by
validate_ota.py --dump-app) on unicorn's Cortex-M33 model, with every firmware function it may call
emulated in Python at its absolute address. Nothing here touches a device.

Checks, on the real Thumb-2 machine code linked at 0x102dee80:
  * system.test.require (read from the patched JsModule record) builds an object with the 12
    expected members (gxws: open/send/close/poll/pending/free/version, crypto: x25519/aesgcmSeal/
    aesgcmOpen/random/cryptoVersion);
  * gxws: open() constructs a MasWebsocketClient, connects the Signal, sets the max message size and
    calls vtable connect(url, header) with the exact strings; send() passes the exact bytes with
    opcode 2 (ArrayBuffer) / 1 (string); events pushed by the "MAS thread" through the Signal
    executor are queued and come back from poll() as {event, code, opcode, dropped, data}; an empty
    non-text event has data undefined (no zero-length ArrayBuffer); the queue caps at 64 events and
    counts drops; close() and free() call the right vtable slots, disconnect the Signal and release
    every allocation; an executor call after free() is dropped and its node released;
  * handles: integers outside the heap's 16 MiB window (e.g. 0x40000000) and fake heap pointers are
    rejected without touching their memory (an unmapped read would stop the emulator);
  * crypto: RFC 7748 X25519, GCM AES-256 test cases 13/14/16, tamper -> null, empty plaintext -> 0,
    random(n) == TRNG samples taken with the HAL's register sequence on an emulated TRNG block under
    BASEPRI 0x20; a TRNG that never becomes ready gives null after a bounded wait;
  * no call ever leaves the blob except to the 24 allow-listed firmware entry points or to the
    emulated MasWebsocketClient vtable.

usage: emu_blob.py patched_app.bin      (needs unicorn >= 2.1)
"""
import collections
import os
import struct
import sys

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
from unicorn.arm_const import *  # noqa: F401,F403

VA = 0x10000000
SYSTEST_REC = 0x26e1a4
HEAP, STACK, RET, VM, FAKE = 0x20200000, 0x20100000, 0x0f000000, 0x20500000, 0x0e000000

app = open(sys.argv[1], 'rb').read()
entry = struct.unpack_from('<I', app, SYSTEST_REC + 4)[0]
img_end = 0x200 + struct.unpack_from('<I', app, 0x18)[0]
LO, HI = 0x102dee80, VA + img_end

uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M33)
uc.mem_map(VA, (len(app) + 0xfff) & ~0xfff)
uc.mem_write(VA, app)
uc.mem_map(STACK - 0x10000, 0x10000)
uc.mem_map(HEAP, 0x200000)
uc.mem_map(RET, 0x1000)
uc.mem_map(VM, 0x1000)
uc.mem_map(FAKE, 0x1000)                      # fake MasWebsocketClient vtable + its functions
uc.mem_write(FAKE, b'\x70\x47' * 0x800)        # bx lr everywhere
VT = FAKE + 0x800
VT_FNS = [FAKE + 0x10 * k for k in range(6)]
uc.mem_write(VT, struct.pack('<6I', *[f | 1 for f in VT_FNS]))

r32 = lambda a: struct.unpack('<I', uc.mem_read(a, 4))[0]
R = uc.reg_read


def w(a, b):
    uc.mem_write(a, b)


def ret(v):
    uc.reg_write(UC_ARM_REG_R0, v & 0xffffffff)


def cstr(a):
    out = b''
    while True:
        c = bytes(uc.mem_read(a, 1))
        if c == b'\0':
            return out
        out += c
        a += 1


heap = dict(top=HEAP, live={}, news=0, deletes=0)


def alloc(n):
    a = heap['top']
    heap['top'] = (a + max(n, 1) + 7) & ~7
    return a


objs, nid = {}, [1]
st = collections.defaultdict(int)
log = collections.defaultdict(list)


def new_obj(kind, **kw):
    i = nid[0]
    nid[0] += 1
    objs[i] = dict(kind=kind, refs=1, **kw)
    return i


def rd_val(a):
    return struct.unpack('<Ii', uc.mem_read(a, 8))


def wr_val(a, lo, tag):
    w(a, struct.pack('<Ii', lo & 0xffffffff, tag))


def obj(v):
    lo, tag = v
    return objs.get(lo) if tag == -1 else None


def gxstr_new(b):
    d = alloc(12 + len(b) + 1)
    w(d, struct.pack('<III', 1, len(b), len(b)) + b + b'\0')
    return d


# ---- emulated firmware API (signatures from src/gxws.c and native/crypto_bind.c)
def h_newObject():
    a = R(UC_ARM_REG_R0)
    wr_val(a, new_obj('obj', props={}), -1)
    ret(a)


def h_setProperty():
    o = obj(rd_val(R(UC_ARM_REG_R0)))
    name = cstr(R(UC_ARM_REG_R1)).decode()
    v = rd_val(R(UC_ARM_REG_R2))
    o['props'][name] = v
    if v[1] == -1:
        objs[v[0]]['refs'] += 1
    ret(1)


def h_fromFn():
    a = R(UC_ARM_REG_R0)
    wr_val(a, new_obj('fn', addr=R(UC_ARM_REG_R1)), -1)
    ret(a)


def h_fromStr():
    a = R(UC_ARM_REG_R0)
    d = r32(R(UC_ARM_REG_R1))
    n = r32(d + 4)
    wr_val(a, new_obj('str', s=bytes(uc.mem_read(d + 12, n))), -1)
    ret(a)


def h_dtor():
    lo, tag = rd_val(R(UC_ARM_REG_R0))
    if tag == -1 and lo in objs:
        objs[lo]['refs'] -= 1


def h_toString():
    o = obj(rd_val(R(UC_ARM_REG_R1)))
    s = o['s'] if o and o['kind'] == 'str' else b''
    w(R(UC_ARM_REG_R0), struct.pack('<I', gxstr_new(s)))
    ret(R(UC_ARM_REG_R0))


def h_toInt():
    lo, tag = rd_val(R(UC_ARM_REG_R0))
    ret(lo if tag == 0 else 0)


def h_isString():
    o = obj(rd_val(R(UC_ARM_REG_R0)))
    ret(1 if o and o['kind'] == 'str' else 0)


def h_isObject():
    ret(1 if rd_val(R(UC_ARM_REG_R0))[1] == -1 else 0)


def h_arrayBuffer():
    o = obj(rd_val(R(UC_ARM_REG_R0)))
    ret(o['data'] if o and o['kind'] == 'ab' else 0)


def h_arrayBufferLen():
    o = obj(rd_val(R(UC_ARM_REG_R0)))
    ret(o['len'] if o and o['kind'] == 'ab' else 0)


def h_newArrayBuffer():
    a, n = R(UC_ARM_REG_R0), R(UC_ARM_REG_R2)
    if n == 0:
        st['zero_alloc'] += 1
    wr_val(a, new_obj('ab', data=alloc(n), len=n), -1)
    ret(a)


def h_StringCstr():
    a = R(UC_ARM_REG_R0)
    w(a, struct.pack('<I', gxstr_new(cstr(R(UC_ARM_REG_R1)))))
    ret(a)


def h_StringInit():
    a, p, n = R(UC_ARM_REG_R0), R(UC_ARM_REG_R1), R(UC_ARM_REG_R2)
    w(a, struct.pack('<I', gxstr_new(bytes(uc.mem_read(p, n)))))


def h_StringDtor():
    pass


def h_new():
    a = alloc(R(UC_ARM_REG_R0))
    heap['live'][a] = R(UC_ARM_REG_R0)
    heap['news'] += 1
    ret(a)


def h_delete():
    p = R(UC_ARM_REG_R0)
    if p:
        if p not in heap['live']:
            st['bad_free'] += 1
        heap['live'].pop(p, None)
        heap['deletes'] += 1


def h_memcpy():
    d, s, n = R(UC_ARM_REG_R0), R(UC_ARM_REG_R1), R(UC_ARM_REG_R2)
    w(d, bytes(uc.mem_read(s, n)))
    ret(d)


def h_SignalConnect():
    log['connect'].append((R(UC_ARM_REG_R0), R(UC_ARM_REG_R1), R(UC_ARM_REG_R2), R(UC_ARM_REG_R3),
                           r32(R(UC_ARM_REG_SP))))


def h_SignalDisconnect():
    log['disconnect'].append((R(UC_ARM_REG_R0), R(UC_ARM_REG_R1)))


def h_MasWsCtor():
    m = R(UC_ARM_REG_R0)
    w(m, struct.pack('<IIIIII', VT, 0, 0x6400, 0, 0, 0))
    log['ctor'].append(m)
    ret(m)


def h_PrimObjDtor():
    a = R(UC_ARM_REG_R0)
    w(a + 4, b'\0\0\0\0')
    log['primdtor'].append(a)


def trng_lock_ok():
    if R(UC_ARM_REG_BASEPRI) != 0x20:
        st['trng_bad_lock'] += 1


def h_trng_init():
    trng_lock_ok()
    log['trng'].append('i')
    ret(0)


# emulated TRNG register block driven by crypto_bind.c's ncfw_trng_sample (0x1009bff4's sequence)
TRNG = dict(ctrl=0, ready=False, countdown=0, lo=0, hi=0, polls=0, bad_cfg=0, bad_reg=0, never=False)


def trng_write(u, access, addr, size, value, _):
    trng_lock_ok()
    if addr != 0x40020400:
        TRNG['bad_reg'] += 1
        return
    start = value & 1 and not TRNG['ctrl'] & 1
    if value & 1 and (value & 0x7c6) != 0x780:
        TRNG['bad_cfg'] += 1
    TRNG['ctrl'] = value & 0x7fffffff
    if start:
        log['trng'].append('g')
        lo, hi = struct.unpack('<II', os.urandom(8))
        log['samples'].append((lo, hi))
        TRNG.update(lo=lo, hi=hi, ready=False, countdown=3)
    if not value & 1:
        TRNG['ready'] = False


def trng_read(u, access, addr, size, value, _):
    trng_lock_ok()
    if addr == 0x40020400:
        TRNG['polls'] += 1
        if TRNG['ctrl'] & 1 and not TRNG['ready'] and not TRNG['never']:
            TRNG['countdown'] -= 1
            TRNG['ready'] = TRNG['countdown'] <= 0
        v = TRNG['ctrl'] | (0x80000000 if TRNG['ready'] else 0)
    elif addr in (0x40020404, 0x40020408):
        v = (TRNG['lo'] if addr == 0x40020404 else TRNG['hi']) if TRNG['ready'] else 0xdeadbeef
    else:
        TRNG['bad_reg'] += 1
        v = 0
    u.mem_write(addr, struct.pack('<I', v))


uc.mem_map(0x40020000, 0x1000)
uc.hook_add(UC_HOOK_MEM_WRITE, trng_write, begin=0x40020000, end=0x40020fff)
uc.hook_add(UC_HOOK_MEM_READ, trng_read, begin=0x40020000, end=0x40020fff)


def h_trng_deinit():
    trng_lock_ok()
    log['trng'].append('d')
    ret(0)


# fake MasWebsocketClient vtable slots
def v_dtor():
    log['vt_dtor'].append(R(UC_ARM_REG_R0))


def v_deleting_dtor():
    log['vt_deldtor'].append(R(UC_ARM_REG_R0))
    heap['live'].pop(R(UC_ARM_REG_R0), None)
    heap['deletes'] += 1


def v_connect():
    log['vt_connect'].append((R(UC_ARM_REG_R0), cstr(R(UC_ARM_REG_R1)), cstr(R(UC_ARM_REG_R2))))


def v_send():
    log['vt_send'].append((R(UC_ARM_REG_R0), bytes(uc.mem_read(R(UC_ARM_REG_R1), R(UC_ARM_REG_R2))), R(UC_ARM_REG_R3)))
    ret(0)


def v_close():
    view = R(UC_ARM_REG_R2)
    p, n = struct.unpack('<II', uc.mem_read(view, 8))
    log['vt_close'].append((R(UC_ARM_REG_R0), R(UC_ARM_REG_R1), bytes(uc.mem_read(p, n))))
    ret(0)


def v_setmax():
    log['vt_setmax'].append((R(UC_ARM_REG_R0), R(UC_ARM_REG_R1)))


FW = {
    0x102414ab: ('JsVM::newObject', h_newObject), 0x101c379d: ('JsValue::setProperty', h_setProperty),
    0x101c31e9: ('JsValue(JsFunction)', h_fromFn), 0x101c3181: ('JsValue(String&)', h_fromStr),
    0x101c3285: ('~JsValue', h_dtor), 0x101c355d: ('JsValue::toString', h_toString),
    0x101c3501: ('JsValue::toInt', h_toInt), 0x10241401: ('JsValue::isString', h_isString),
    0x1024140d: ('JsValue::isObject', h_isObject), 0x101c396d: ('JsValue::arrayBuffer', h_arrayBuffer),
    0x101c3989: ('JsValue::arrayBufferLength', h_arrayBufferLen), 0x101c3c89: ('JsVM::newArrayBuffer', h_newArrayBuffer),
    0x101e2ffd: ('String(const char*)', h_StringCstr), 0x1021eda7: ('String::initialization', h_StringInit),
    0x101e301d: ('~String', h_StringDtor), 0x1024a87f: ('operator new', h_new), 0x1024a851: ('operator delete', h_delete),
    0x101ede9d: ('memcpy', h_memcpy), 0x10165091: ('SignalBase::connect', h_SignalConnect),
    0x102141c9: ('SignalBase::disconnect', h_SignalDisconnect), 0x101a7731: ('MasWebsocketClient::ctor', h_MasWsCtor),
    0x10213a93: ('~PrimitiveObject', h_PrimObjDtor),
    0x1009bf81: ('se_trng_init', h_trng_init), 0x1009bfa9: ('se_trng_deinit', h_trng_deinit),
}
for k, f in zip(VT_FNS, (v_dtor, v_deleting_dtor, v_connect, v_send, v_close, v_setmax)):
    FW[k | 1] = ('vtable.' + f.__name__[2:], f)
for a in FW:
    if VA <= a < VA + len(app):
        uc.mem_write(a & ~1, b'\x70\x47')     # bx lr, in the emulator's copy only
unexpected = []
calls = collections.Counter()
run = dict(n=0, spmin=STACK)


def code_hook(u, addr, size, _):
    if LO <= addr < HI:
        run['n'] += 1
        sp = u.reg_read(UC_ARM_REG_SP)
        run['spmin'] = min(run['spmin'], sp)
        return
    if addr == RET:
        return
    e = FW.get(addr | 1)
    if e is None:
        unexpected.append(hex(addr))
        u.emu_stop()
        return
    calls[e[0]] += 1
    e[1]()


uc.hook_add(UC_HOOK_CODE, code_hook)


def run_at(addr, r0, r1, r2=0):
    run['n'] = 0
    run['spmin'] = STACK
    uc.reg_write(UC_ARM_REG_SP, STACK - 64)
    uc.reg_write(UC_ARM_REG_LR, RET | 1)
    uc.reg_write(UC_ARM_REG_BASEPRI, 0)
    uc.reg_write(UC_ARM_REG_R0, r0)
    uc.reg_write(UC_ARM_REG_R1, r1)
    uc.reg_write(UC_ARM_REG_R2, r2)
    uc.emu_start(addr | 1, RET)
    if R(UC_ARM_REG_BASEPRI) != 0:
        st['basepri_leak'] += 1


def call(fn, args):
    ctx, argv, retp = alloc(0x18), alloc(8 * max(len(args), 1)), alloc(8)
    for i, (lo, tag) in enumerate(args):
        wr_val(argv + 8 * i, lo, tag)
    w(ctx, struct.pack('<II', VM, 0))
    wr_val(ctx + 8, 0, 3)
    w(ctx + 0x10, struct.pack('<Ii', argv, len(args)))
    wr_val(retp, 0xdead, 99)
    run_at(fn, retp, ctx)
    return rd_val(retp)


fails = 0


def ok(name, c, info=''):
    global fails
    print(('PASS ' if c else 'FAIL ') + name + (f'  [{info}]' if info else ''))
    if not c:
        fails += 1


def ab(b):
    d = alloc(len(b))
    w(d, b)
    return (new_obj('ab', data=d, len=len(b)), -1)


def js_str(s):
    return (new_obj('str', s=s), -1)


def ab_bytes(v):
    o = obj(v)
    return bytes(uc.mem_read(o['data'], o['len'])) if o and o['kind'] == 'ab' else None


INT = lambda i: (i & 0xffffffff, 0)
NULL, UNDEF = (0, 2), (0, 3)
H = bytes.fromhex

# ---------------------------------------------------------------- module init
print(f'blob {LO:#x}..{HI:#x} ({HI - LO} B), system.test.require = {entry:#x}')
retp = alloc(8)
run_at(entry, retp, VM)
mod = obj(rd_val(retp))
props = mod['props'] if mod else {}
meth = {k: objs[v[0]]['addr'] for k, v in props.items() if v[1] == -1 and objs[v[0]]['kind'] == 'fn'}
ok('module init: object with exactly the 12 expected members', sorted(props) == sorted(
    ['open', 'send', 'close', 'poll', 'pending', 'free', 'version', 'x25519', 'aesgcmSeal', 'aesgcmOpen', 'random',
     'cryptoVersion']), ','.join(sorted(props)))
ok('module init: 10 methods are Thumb functions inside the blob', len(meth) == 10 and all(LO <= (a & ~1) < HI and a & 1 for a in meth.values()))
ok('module init: version "gxws-0.1", cryptoVersion "gxcrypto-0.1"',
   obj(props.get('version', NULL)) and obj(props['version'])['s'] == b'gxws-0.1' and obj(props['cryptoVersion'])['s'] == b'gxcrypto-0.1')

# ---------------------------------------------------------------- gxws
url, hdr = b'wss://noise.example/v1/noise?vm_id=vm-1', b'Authorization:Bearer test-token\r\n'
news0, del0 = heap['news'], heap['deletes']
h = call(meth['open'], [js_str(url), js_str(hdr), INT(131072)])
hp = h[0]
ok('open(): returns an int handle (heap pointer), MasWebsocketClient constructed', h[1] == 0 and hp and len(log['ctor']) == 1)
wsobj = log['ctor'][0] if log['ctor'] else 0
ok('open(): vtable setMaxMessageSize(131072) then connect(url, header) with the exact strings',
   log['vt_setmax'] == [(wsobj, 131072)] and log['vt_connect'] == [(wsobj, url, hdr)], str(log['vt_connect']))
sig = log['connect'][0] if log['connect'] else None
ok('open(): Signal connected on ws+4 with the handle as slot object and an executor inside the blob',
   sig and sig[0] == wsobj + 4 and sig[1] == hp and LO <= (sig[4] & ~1) < HI, str(sig and [hex(x) for x in sig]))
payload = bytes(range(256)) * 4
r = call(meth['send'], [h, ab(payload)])
ok('send(h, ArrayBuffer): vtable send with the exact bytes, opcode 2, result passed through',
   r == (0, 0) and log['vt_send'][-1] == (wsobj, payload, 2))
r = call(meth['send'], [h, js_str(b'{"hello":1}')])
ok('send(h, string): opcode 1', r == (0, 0) and log['vt_send'][-1] == (wsobj, b'{"hello":1}', 1))
r = call(meth['send'], [h, ab(b'xy'), INT(1)])
ok('send(h, ArrayBuffer, 1): explicit opcode kept', log['vt_send'][-1] == (wsobj, b'xy', 1))
fake_handle = alloc(64)
r = call(meth['send'], [INT(fake_handle), ab(b'z')])
ok('send() with a heap pointer that is not a gxws handle -> -1, nothing sent', r == INT(-1) and len(log['vt_send']) == 3)
bad_ok = True
for bogus in (0x40000000, 0x00000004, 0x1fff0000, 0x7ffffffc, -4):
    try:
        bad_ok &= call(meth['poll'], [INT(bogus)]) == UNDEF and call(meth['pending'], [INT(bogus)]) == INT(-1) \
            and call(meth['send'], [INT(bogus), ab(b'z')]) == INT(-1) and call(meth['free'], [INT(bogus)]) == INT(-1)
    except Exception as e:  # an unmapped read raises here
        bad_ok = False
        print('   ', hex(bogus & 0xffffffff), e)
ok('poll/pending/send/free with integers outside the heap window (0x40000000, 4, ...) -> rejected without a memory access',
   bad_ok and len(log['vt_send']) == 3)

guard = alloc(8)
w(guard, struct.pack('<II', 0, hp))
slot = alloc(16)
w(slot, struct.pack('<I', guard))


def push(ev, code, opcode, data):
    evp, res = alloc(4), alloc(12)
    w(evp, bytes([ev, 0, 0, 0]))
    d = gxstr_new(data) if data is not None else 0
    w(res, struct.pack('<iiI', code, opcode, d))
    run_at(sig[4], slot, evp, res)   # Slot executor(Slot*, const void *notify, const void *result)


r = call(meth['poll'], [h])
ok('poll() on an empty queue -> undefined', r == UNDEF)
msg = os.urandom(1669)
push(1, 0, 2, msg)
push(1, 0, 1, b'{"t":"text"}')
push(2, 1000, 1, b'')
ok('pending() counts the 3 events pushed by the MAS-thread executor', call(meth['pending'], [h]) == INT(3))


def poll_obj():
    v = call(meth['poll'], [h])
    o = obj(v)
    if not o:
        return None
    p = o['props']
    out = {k: (p[k][0] if p[k][1] == 0 else p[k]) for k in ('event', 'code', 'opcode', 'dropped')}
    dv = p['data']
    od = obj(dv)
    if od is None:
        out['data'], out['data_kind'] = None, 'undefined' if dv == UNDEF else repr(dv)
    else:
        out['data'] = ab_bytes(dv) if od['kind'] == 'ab' else od['s']
        out['data_kind'] = od['kind']
    return out


for _ in range(3):
    poll_obj()
za0 = st['zero_alloc']
push(0, 0, 0, None)
e0 = poll_obj()
ok('poll(): open event without data -> data undefined, no zero-length ArrayBuffer',
   e0 and e0['event'] == 0 and e0['data_kind'] == 'undefined' and st['zero_alloc'] == za0, str(e0))
push(1, 0, 2, msg)
push(1, 0, 1, b'{"t":"text"}')
push(2, 1000, 1, b'')
e1, e2, e3 = poll_obj(), poll_obj(), poll_obj()
ok('poll(): binary message -> {event 1, code 0, opcode 2, data ArrayBuffer (1669 B, exact)}',
   e1 and e1['event'] == 1 and e1['opcode'] == 2 and e1['data_kind'] == 'ab' and e1['data'] == msg and e1['dropped'] == 0)
ok('poll(): text message -> data string', e2 and e2['opcode'] == 1 and e2['data_kind'] == 'str' and e2['data'] == b'{"t":"text"}')
ok('poll(): close event 2 code 1000', e3 and e3['event'] == 2 and e3['code'] == 1000)
for k in range(70):
    push(1, 0, 2, b'x' * 10)
ok('queue caps at 64 events; extra events are counted as dropped',
   call(meth['pending'], [h]) == INT(64) and poll_obj()['dropped'] == 6)
r = call(meth['close'], [h, INT(1000), js_str(b'bye')])
ok('close(h, 1000, "bye"): vtable close(code, {ptr,len})', r == (0, 0) and log['vt_close'] == [(wsobj, 1000, b'bye')])
r = call(meth['free'], [h])
ok('free(h): Signal disconnected, deleting dtor called, PrimitiveObject guard cleared, returns 0',
   r == (0, 0) and log['disconnect'] == [(wsobj + 4, hp)] and log['vt_deldtor'] == [wsobj] and log['primdtor'] == [hp])
ok('free(h): every node, the state object and the client are released (new == delete)',
   heap['news'] - news0 == heap['deletes'] - del0 and not heap['live'] and st['bad_free'] == 0,
   f'{heap["news"] - news0} new, {heap["deletes"] - del0} delete (incl. the client via its deleting dtor)')
ok('after free(): the handle is rejected', call(meth['pending'], [h]) == INT(-1))
news1, del1 = heap['news'], heap['deletes']
w(guard, struct.pack('<II', 0, hp))   # worst case: a stale slot whose guard still points at the freed state
push(1, 0, 2, b'late')
ok('executor after free(): magic is gone, the event is dropped and its node released (new == delete)',
   heap['news'] - news1 == heap['deletes'] - del1 == 1 and not heap['live'] and st['bad_free'] == 0)

# ---------------------------------------------------------------- crypto
k, u = ab(H('a546e36bf0527c9d3b16154b82465edd62144c0ac1fc5a18506a2244ba449ac4')), ab(H('e6db6867583030db3594c1a424b15f7c726624ec26b3353b10a903a6d0ab1c4c'))
r = call(meth['x25519'], [k, u])
ok('x25519: RFC 7748 5.2 vector', ab_bytes(r) == H('c3da55379de9c6908e94ea4df28d084f32eccf03491c71f754b4075577a28552'),
   f'{run["n"]:,} instructions, stack {STACK - 64 - run["spmin"]} B')
ok('x25519: low-order point -> null', call(meth['x25519'], [k, ab(bytes(32))]) == NULL)
Z32, Z12 = ab(bytes(32)), ab(bytes(12))
ok('aesgcmSeal: GCM AES-256 test case 14', ab_bytes(call(meth['aesgcmSeal'], [Z32, Z12, UNDEF, ab(bytes(16))])) ==
   H('cea7403d4d606b6e074ec5d3baf39d18d0d1c8a799996bf0265b98b5d48ab919'))
t13 = call(meth['aesgcmSeal'], [Z32, Z12, NULL, ab(b'')])
ok('aesgcmSeal: GCM AES-256 test case 13 (empty plaintext -> tag only)', ab_bytes(t13) == H('530f8afbc74536b9a963b4f1c4cb738b'))
za = st['zero_alloc']
ok('aesgcmOpen: empty plaintext -> number 0, no zero-length ArrayBuffer',
   call(meth['aesgcmOpen'], [Z32, Z12, NULL, ab(ab_bytes(t13))]) == (0, 0) and st['zero_alloc'] == za)
K = ab(H('feffe9928665731c6d6a8f9467308308feffe9928665731c6d6a8f9467308308'))
N = ab(H('cafebabefacedbaddecaf888'))
A = ab(H('feedfacedeadbeeffeedfacedeadbeefabaddad2'))
P = H('d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a721c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657ba637b39')
C = H('522dc1f099567d07f47f37a32a84427d643a8cdcbfe5c0c97598a2bd2555d1aa8cb08e48590dbb3da7b08b1056828838c5f61e6393ba7a0abcc9f66276fc6ece0f4e1768cddf8853bb2d551b')
ok('aesgcmSeal: GCM AES-256 test case 16 (with AD)', ab_bytes(call(meth['aesgcmSeal'], [K, N, A, ab(P)])) == C)
ok('aesgcmOpen: test case 16 -> plaintext', ab_bytes(call(meth['aesgcmOpen'], [K, N, A, ab(C)])) == P)
bad = bytearray(C)
bad[-1] ^= 1
ok('aesgcmOpen: tampered tag -> null', call(meth['aesgcmOpen'], [K, N, A, ab(bytes(bad))]) == NULL)
log['trng'].clear()
log['samples'].clear()
r = call(meth['random'], [INT(32)])
raw = b''.join(struct.pack('<II', a, b) for a, b in log['samples'])
ok('random(32): bytes == 4 TRNG samples, init->sample->deinit each, HAL register sequence, under BASEPRI 0x20',
   ab_bytes(r) == raw and ''.join(log['trng']) == 'igd' * 4 and st['trng_bad_lock'] == 0
   and TRNG['bad_cfg'] == 0 and TRNG['bad_reg'] == 0 and not TRNG['ctrl'] & 1)
TRNG['never'] = True
log['trng'].clear()
TRNG['polls'] = 0
r = call(meth['random'], [INT(16)])
ok('random(16) with a TRNG that never becomes ready -> null after a bounded wait, deinit called, BASEPRI restored',
   r == NULL and ''.join(log['trng']) == 'igd' and not TRNG['ctrl'] & 1 and 100000 <= TRNG['polls'] <= 300000
   and st['basepri_leak'] == 0, f"{TRNG['polls']:,} ready polls, {run['n']:,} instructions")
TRNG['never'] = False
ok('random(0) -> null', call(meth['random'], [INT(0)]) == NULL)

ok('BASEPRI restored after every call', st['basepri_leak'] == 0)
ok('no call outside the allow-listed firmware entry points and the emulated vtable', not unexpected, str(unexpected))
print('firmware calls made:', dict(calls))
print('emu_blob:', 'ALL PASS' if not fails else f'{fails} FAILED')
sys.exit(1 if fails else 0)
