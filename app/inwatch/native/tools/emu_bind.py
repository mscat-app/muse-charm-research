"""Execute the LINKED crypto blob (build/m33/crypto_bind.bin, the bytes the fw-tool would append) on
unicorn's Cortex-M33 model, with the firmware's Glyphix JsValue API and TRNG HAL emulated in Python
at their absolute addresses. Verifies, on the real Thumb-2 machine code:
  * every call out of the blob lands on one of the 14 expected firmware entry points (anything
    else stops the run), with the documented argument registers;
  * x25519 / aesgcmSeal / aesgcmOpen / random return the right JsValues and bytes, null on bad
    input, number 0 for an empty plaintext, and release every ArrayBuffer they do not return;
  * the TRNG is only used as HAL init -> register sample -> HAL deinit with BASEPRI = 0x20 (Zephyr
    irq_lock) and BASEPRI is restored afterwards; the sample follows 0x1009bff4's register sequence on
    an emulated TRNG block (ctrl 0x40020400, data 0x404/0x408) with a BOUNDED ready wait: a TRNG that
    never becomes ready gives null; random() bytes are exactly the emulated 64-bit samples;
  * stack depth and instruction count of each call.

usage: python emu_bind.py crypto_bind.bin crypto_bind.map.json     (needs unicorn >= 2.1)
"""
import sys, json, struct, os, collections
from unicorn import Uc, UcError, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
from unicorn.arm_const import *

blob = open(sys.argv[1], 'rb').read()
m = json.load(open(sys.argv[2]))
BASE = int(m['_base'], 16)
fn = lambda k: int(m[k], 16)
HEAP, STACK, RET, VM = 0x20200000, 0x20100000, 0x0f000000, 0x20300000

uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M33)
uc.mem_map(BASE & ~0xfff, ((BASE & 0xfff) + len(blob) + 0xfff) & ~0xfff)
uc.mem_write(BASE, blob)
uc.mem_map(STACK - 0x10000, 0x10000)
uc.mem_map(HEAP, 0x100000)
uc.mem_map(RET, 0x1000)
uc.mem_map(VM, 0x1000)

r32 = lambda a: struct.unpack('<I', uc.mem_read(a, 4))[0]
def w(a, b): uc.mem_write(a, b)
def cstr(a):
    out = b''
    while True:
        c = bytes(uc.mem_read(a, 1))
        if c == b'\0': return out.decode()
        out += c; a += 1
heap_top = [HEAP]
def alloc(n):
    a = heap_top[0]; heap_top[0] = (a + max(n, 1) + 7) & ~7; return a

# ---- emulated JS heap ----
objs = {}  # id -> dict(kind, refs, ...)
next_id = [1]
state = dict(pending_exc=0, zero_alloc=0, trng_seq=[], trng_bad_lock=0, trng_samples=[], calls=collections.Counter())
def new_obj(kind, **kw):
    i = next_id[0]; next_id[0] += 1; objs[i] = dict(kind=kind, refs=1, **kw); return i
def rd_val(a):
    lo, tag = struct.unpack('<Ii', uc.mem_read(a, 8)); return lo, tag
def wr_val(a, lo, tag): w(a, struct.pack('<Ii', lo & 0xffffffff, tag))
def obj_at(a):
    lo, tag = rd_val(a)
    o = objs.get(lo) if tag == -1 else None
    return o if o and o['kind'] != 'free' else None
def live_abs(): return sum(1 for o in objs.values() if o['kind'] == 'ab')

R = lambda r: uc.reg_read(r)
def ret(v): uc.reg_write(UC_ARM_REG_R0, v & 0xffffffff)

def h_newObject():
    a = R(UC_ARM_REG_R0); assert R(UC_ARM_REG_R1) == VM
    wr_val(a, new_obj('obj', props={}), -1); ret(a)
def h_setProperty():
    o = obj_at(R(UC_ARM_REG_R0)); name = cstr(R(UC_ARM_REG_R1)); va = R(UC_ARM_REG_R2)
    lo, tag = rd_val(va)
    o['props'][name] = (lo, tag)
    if tag == -1: objs[lo]['refs'] += 1
    ret(1)
def h_fromFn():
    a = R(UC_ARM_REG_R0); wr_val(a, new_obj('fn', addr=R(UC_ARM_REG_R1)), -1); ret(a)
def h_fromStr():
    a = R(UC_ARM_REG_R0); d = r32(R(UC_ARM_REG_R1)); n = r32(d + 4)
    wr_val(a, new_obj('str', s=bytes(uc.mem_read(d + 12, n)).decode()), -1); ret(a)
def h_dtor():
    a = R(UC_ARM_REG_R0); lo, tag = rd_val(a)
    if tag == -1 and lo in objs and objs[lo]['kind'] != 'free':
        objs[lo]['refs'] -= 1
        if objs[lo]['refs'] == 0: objs[lo]['kind'] = 'free'
def h_toInt():
    lo, tag = rd_val(R(UC_ARM_REG_R0)); ret(lo if tag == 0 else 0)
def h_isObject():
    lo, tag = rd_val(R(UC_ARM_REG_R0)); ret(1 if tag == -1 else 0)
def h_arrayBuffer():
    o = obj_at(R(UC_ARM_REG_R0))
    if not o or o['kind'] != 'ab': state['pending_exc'] += 1; ret(0)
    else: ret(o['data'])
def h_arrayBufferLen():
    o = obj_at(R(UC_ARM_REG_R0))
    if not o or o['kind'] != 'ab': state['pending_exc'] += 1; ret(0)
    else: ret(o['len'])
def h_newArrayBuffer():
    a, vm, n = R(UC_ARM_REG_R0), R(UC_ARM_REG_R1), R(UC_ARM_REG_R2)
    assert vm == VM
    if n == 0: state['zero_alloc'] += 1
    d = alloc(n); w(d, b'\xcc' * max(n, 1))
    wr_val(a, new_obj('ab', data=d, len=n), -1); ret(a)
def h_StringCstr():
    a = R(UC_ARM_REG_R0); s = cstr(R(UC_ARM_REG_R1)).encode()
    d = alloc(12 + len(s) + 1); w(d, struct.pack('<III', 1, len(s), len(s)) + s + b'\0'); w(a, struct.pack('<I', d)); ret(a)
def h_StringDtor(): pass
def trng_lock_ok():
    if uc.reg_read(UC_ARM_REG_BASEPRI) != 0x20: state['trng_bad_lock'] += 1
def h_trng_init():
    trng_lock_ok(); state['trng_seq'].append('i'); ret(0)
# ---- emulated TRNG register block (what 0x1009bff4 drives): ctrl 0x40020400, lo 0x404, hi 0x408 ----
TRNG = dict(ctrl=0, ready=False, countdown=0, lo=0, hi=0, polls=0, bad_cfg=0)
def trng_write(u, access, addr, size, value, _):
    trng_lock_ok()
    if addr != 0x40020400: state['trng_bad_reg'] = state.get('trng_bad_reg', 0) + 1; return
    start = value & 1 and not TRNG['ctrl'] & 1
    if value & 1 and (value & 0x7c6) != 0x780: TRNG['bad_cfg'] += 1   # HAL: (ctrl & ~0xc6) | 0x780
    TRNG['ctrl'] = value & 0x7fffffff
    if start:
        state['trng_seq'].append('g')
        lo, hi = struct.unpack('<II', os.urandom(8))
        if state.get('stuck') and state['trng_samples']: lo, hi = state['trng_samples'][-1]
        state['trng_samples'].append((lo, hi))
        TRNG.update(lo=lo, hi=hi, ready=False, countdown=3)
    if not value & 1: TRNG['ready'] = False
def trng_read(u, access, addr, size, value, _):
    trng_lock_ok()
    if addr == 0x40020400:
        TRNG['polls'] += 1
        if TRNG['ctrl'] & 1 and not TRNG['ready'] and not state.get('never_ready'):
            TRNG['countdown'] -= 1
            TRNG['ready'] = TRNG['countdown'] <= 0
        v = TRNG['ctrl'] | (0x80000000 if TRNG['ready'] else 0)
    elif addr == 0x40020404: v = TRNG['lo'] if TRNG['ready'] else 0xdeadbeef
    elif addr == 0x40020408: v = TRNG['hi'] if TRNG['ready'] else 0xdeadbeef
    else: state['trng_bad_reg'] = state.get('trng_bad_reg', 0) + 1; v = 0
    u.mem_write(addr, struct.pack('<I', v))
uc.mem_map(0x40020000, 0x1000)
uc.hook_add(UC_HOOK_MEM_WRITE, trng_write, begin=0x40020000, end=0x40020fff)
uc.hook_add(UC_HOOK_MEM_READ, trng_read, begin=0x40020000, end=0x40020fff)
def h_trng_deinit():
    trng_lock_ok(); state['trng_seq'].append('d'); ret(0)

FW = {
    0x102414ab: ('JsVM::newObject', h_newObject), 0x101c379d: ('JsValue::setProperty', h_setProperty),
    0x101c31e9: ('JsValue(JsFunction)', h_fromFn), 0x101c3181: ('JsValue(String)', h_fromStr),
    0x101c3285: ('~JsValue', h_dtor), 0x101c3501: ('JsValue::toInt', h_toInt),
    0x1024140d: ('JsValue::isObject', h_isObject), 0x101c396d: ('JsValue::arrayBuffer', h_arrayBuffer),
    0x101c3989: ('JsValue::arrayBufferLength', h_arrayBufferLen), 0x101c3c89: ('JsVM::newArrayBuffer', h_newArrayBuffer),
    0x101e2ffd: ('String(const char*)', h_StringCstr), 0x101e301d: ('~String', h_StringDtor),
    0x1009bf81: ('se_trng_init', h_trng_init), 0x1009bfa9: ('se_trng_deinit', h_trng_deinit),
}
# map the firmware pages that hold the entry points and fill them with "bx lr"
pages = sorted({(a & ~1) & ~0xfff for a in FW})
for p in pages:
    uc.mem_map(p, 0x1000); w(p, b'\x70\x47' * 0x800)
unexpected = []
def code_hook(u, addr, size, _):
    if BASE <= addr < BASE + len(blob):
        st['n'] += 1
        sp = u.reg_read(UC_ARM_REG_SP)
        if sp < st['spmin']: st['spmin'] = sp
        return
    if addr == RET: return
    e = FW.get(addr | 1)
    if e is None:
        unexpected.append(hex(addr)); u.emu_stop(); return
    state['calls'][e[0]] += 1
    e[1]()
st = dict(n=0, spmin=STACK)
uc.hook_add(UC_HOOK_CODE, code_hook)

def call(addr, args=None, argc=None, this=(0, 3)):
    """call a native JS function: void f(JsValue *ret, const JsCallContext *ctx)"""
    args = args or []
    ctx, argv, retp = alloc(0x18), alloc(8 * max(len(args), 1)), alloc(8)
    for i, (lo, tag) in enumerate(args): wr_val(argv + 8 * i, lo, tag)
    w(ctx, struct.pack('<II', VM, 0)); wr_val(ctx + 8, *this); w(ctx + 0x10, struct.pack('<Ii', argv, len(args) if argc is None else argc))
    wr_val(retp, 0xdead, 99)
    st['n'] = 0; st['spmin'] = STACK
    uc.reg_write(UC_ARM_REG_SP, STACK - 64); uc.reg_write(UC_ARM_REG_LR, RET | 1)
    uc.reg_write(UC_ARM_REG_BASEPRI, 0)
    uc.reg_write(UC_ARM_REG_R0, retp); uc.reg_write(UC_ARM_REG_R1, ctx)
    uc.emu_start(addr | 1, RET)
    if uc.reg_read(UC_ARM_REG_BASEPRI) != 0: state['basepri_leak'] = True
    return rd_val(retp), st['n'], STACK - 64 - st['spmin']

fails = 0
def ok(name, c, info=''):
    global fails
    print(('PASS ' if c else 'FAIL ') + name + (f'  [{info}]' if info else ''))
    if not c: fails += 1
def ab(b):
    d = alloc(len(b)); w(d, b); return (new_obj('ab', data=d, len=len(b)), -1)
def ab_bytes(v):
    o = objs.get(v[0]) if v[1] == -1 else None
    return bytes(uc.mem_read(o['data'], o['len'])) if o and o['kind'] == 'ab' else None
H = bytes.fromhex
NULL, UNDEF = (0, 2), (0, 3)

# module init (JsModule require ABI: r0 = sret, r1 = vm)
retp = alloc(8)
uc.reg_write(UC_ARM_REG_SP, STACK - 64); uc.reg_write(UC_ARM_REG_LR, RET | 1)
uc.reg_write(UC_ARM_REG_R0, retp); uc.reg_write(UC_ARM_REG_R1, VM)
uc.emu_start(fn('gxcrypto_module_init') | 1, RET)
mod = objs[rd_val(retp)[0]]
props = mod['props']
meth = {k: objs[v[0]]['addr'] for k, v in props.items() if v[1] == -1 and objs[v[0]]['kind'] == 'fn'}
ok('module: methods x25519/aesgcmSeal/aesgcmOpen/random point at the blob functions',
   meth == {'x25519': fn('gxws_x25519') | 1, 'aesgcmSeal': fn('gxws_aesgcm_seal') | 1,
            'aesgcmOpen': fn('gxws_aesgcm_open') | 1, 'random': fn('gxws_trng') | 1}, str({k: hex(v) for k, v in meth.items()}))
ok('module: cryptoVersion', objs[props['cryptoVersion'][0]].get('s') == 'gxcrypto-0.1')
base_live = live_abs()

# x25519
k, u = ab(H('77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a')), ab(H('de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f'))
r, n, stk = call(meth['x25519'], [k, u])
ok('x25519 RFC 7748 6.1 through the binding', ab_bytes(r) == H('4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742'), f'{n:,} instructions, stack {stk} B')
h_dtor_val = lambda v: (wr_val(retp, *v), uc.reg_write(UC_ARM_REG_R0, retp), h_dtor())
h_dtor_val(r)
r, _, _ = call(meth['x25519'], [k, ab(bytes(32))]); ok('x25519 low-order point -> null', r == NULL)
r, _, _ = call(meth['x25519'], [k, ab(bytes(31))]); ok('x25519 31-byte point -> null', r == NULL)
r, _, _ = call(meth['x25519'], [k]); ok('x25519 argc 1 -> null', r == NULL)
r, _, _ = call(meth['x25519'], [k, (7, 0)]); ok('x25519 int argument -> null', r == NULL)

# AES-GCM (GCM spec test case 16)
K = ab(H('feffe9928665731c6d6a8f9467308308feffe9928665731c6d6a8f9467308308')); N = ab(H('cafebabefacedbaddecaf888'))
A = ab(H('feedfacedeadbeeffeedfacedeadbeefabaddad2'))
P = H('d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a721c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657ba637b39')
C = H('522dc1f099567d07f47f37a32a84427d643a8cdcbfe5c0c97598a2bd2555d1aa8cb08e48590dbb3da7b08b1056828838c5f61e6393ba7a0abcc9f66276fc6ece0f4e1768cddf8853bb2d551b')
r, n, stk = call(meth['aesgcmSeal'], [K, N, A, ab(P)])
ok('aesgcmSeal GCM tc16', ab_bytes(r) == C, f'{n:,} instructions, stack {stk} B'); h_dtor_val(r)
r, n, stk = call(meth['aesgcmOpen'], [K, N, A, ab(C)])
ok('aesgcmOpen GCM tc16', ab_bytes(r) == P, f'{n:,} instructions, stack {stk} B'); h_dtor_val(r)
before = live_abs()
bad = bytearray(C); bad[5] ^= 1
r, _, _ = call(meth['aesgcmOpen'], [K, N, A, ab(bytes(bad))])
ok('aesgcmOpen tampered -> null, output buffer released', r == NULL and live_abs() == before + 1)  # +1 = the input we created
r, _, _ = call(meth['aesgcmOpen'], [K, N, UNDEF, ab(C)]); ok('aesgcmOpen without AD -> null', r == NULL)
r1, _, _ = call(meth['aesgcmSeal'], [K, N, UNDEF, ab(P)]); r2, _, _ = call(meth['aesgcmSeal'], [K, N, NULL, ab(P)]); r3, _, _ = call(meth['aesgcmSeal'], [K, N, ab(b''), ab(P)])
ok('AD undefined == null == empty ArrayBuffer', ab_bytes(r1) == ab_bytes(r2) == ab_bytes(r3) and len(ab_bytes(r1)) == len(P) + 16)
za = state['zero_alloc']
t, _, _ = call(meth['aesgcmSeal'], [K, N, A, ab(b'')])
ok('aesgcmSeal empty plaintext -> 16-byte tag', len(ab_bytes(t) or b'') == 16)
r, _, _ = call(meth['aesgcmOpen'], [K, N, A, ab(ab_bytes(t))])
ok('aesgcmOpen empty plaintext -> number 0 (no zero-length ArrayBuffer)', r == (0, 0) and state['zero_alloc'] == za)
r, _, _ = call(meth['aesgcmSeal'], [N, N, A, ab(P)]); ok('aesgcmSeal 12-byte key -> null', r == NULL)
r, _, _ = call(meth['aesgcmOpen'], [K, N, A, ab(b'\0' * 15)]); ok('aesgcmOpen 15-byte input -> null', r == NULL)

# random()
for nreq in (1, 8, 13, 32, 4096):
    state['trng_seq'].clear(); state['trng_samples'].clear(); state['trng_bad_lock'] = 0
    r, n, stk = call(meth['random'], [(nreq, 0)])
    raw = b''.join(struct.pack('<II', lo, hi) for lo, hi in state['trng_samples'])[:nreq]
    calls = (nreq + 7) // 8
    ok(f'random({nreq}) == TRNG samples, {calls}x init->sample->deinit under BASEPRI 0x20, HAL register sequence',
       ab_bytes(r) == raw and ''.join(state['trng_seq']) == 'igd' * calls and state['trng_bad_lock'] == 0
       and TRNG['bad_cfg'] == 0 and not state.get('trng_bad_reg') and not TRNG['ctrl'] & 1,
       f'{n:,} instructions, stack {stk} B')
for bad_n in (0, -1, 4097):
    r, _, _ = call(meth['random'], [(bad_n & 0xffffffff, 0)]); ok(f'random({bad_n}) -> null', r == NULL)
state['stuck'] = True; before = live_abs()
r, _, _ = call(meth['random'], [(64, 0)]); ok('random() with a stuck TRNG -> null, buffer released', r == NULL and live_abs() == before)
state['stuck'] = False
state['never_ready'] = True; before = live_abs(); state['trng_seq'].clear(); TRNG['polls'] = 0
r, n, _ = call(meth['random'], [(16, 0)])
ok('random() with a TRNG that never becomes ready -> null after a bounded wait, deinit called, buffer released',
   r == NULL and live_abs() == before and ''.join(state['trng_seq']) == 'igd' and not TRNG['ctrl'] & 1
   and 100000 <= TRNG['polls'] <= 300000, f"{TRNG['polls']:,} ready polls, {n:,} instructions")
state['never_ready'] = False

ok('BASEPRI always restored', not state.get('basepri_leak'))
ok('no call outside the 14 expected firmware entry points', not unexpected, str(unexpected))
print('firmware calls made:', dict(state['calls']))
print('emu_bind:', 'ALL PASS' if not fails else f'{fails} FAILED')
sys.exit(1 if fails else 0)
