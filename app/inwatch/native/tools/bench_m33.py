"""Run the Cortex-M33 build of the crypto core under unicorn, check its outputs against the host
build (ctypes) and count executed instructions, with a Cortex-M33 cycle estimate.

usage: python bench_m33.py <bench.bin> <bench.map.json> <host libnc.dylib>
needs: unicorn >= 2.1 (Cortex-M33 CPU model, M-profile), capstone (pip).
"""
import sys, json, ctypes, os, collections
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
import hashlib
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_CPU_ARM_CORTEX_M33
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS, CS_MODE_V8

blob = open(sys.argv[1], 'rb').read()
m = json.load(open(sys.argv[2]))
host = ctypes.CDLL(sys.argv[3])
BASE = int(m['_base'], 16)
ENTRY = int(m['bench_entry'], 16)
IO, STACK, RET = 0x20000000, 0x20100000, 0x0f000000

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS | CS_MODE_V8)
dec = {}
def insn(a):
    if a not in dec:
        i = next(md.disasm(blob[a - BASE:a - BASE + 4], a, 1))
        dec[a] = (i.mnemonic, i.op_str, i.size)
    return dec[a]

IT_COVERED = set()
def run(which, io_init, n, out_len, trace=False):
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M33)
    uc.mem_map(BASE & ~0xfff, (len(blob) + 0x1fff) & ~0xfff)
    uc.mem_write(BASE, blob)
    uc.mem_map(IO, 0x20000)
    uc.mem_write(IO, io_init)
    uc.mem_map(STACK - 0x10000, 0x10000)
    uc.mem_map(RET, 0x1000)
    uc.reg_write(UC_ARM_REG_SP, STACK - 16)
    uc.reg_write(UC_ARM_REG_LR, RET | 1)
    uc.reg_write(UC_ARM_REG_R0, which); uc.reg_write(UC_ARM_REG_R1, IO); uc.reg_write(UC_ARM_REG_R2, n)
    counts = collections.Counter(); taken = collections.Counter(); st = {'prev': None, 'sp_min': STACK}
    def hook(uc_, addr, size, _):
        p = st['prev']
        if p is not None and addr != p[0] + p[1]:
            taken[p[0]] += 1
        counts[addr] += 1
        st['prev'] = (addr, size)
        sp = uc_.reg_read(UC_ARM_REG_SP)
        if sp < st['sp_min']: st['sp_min'] = sp
    uc.hook_add(UC_HOOK_CODE, hook, begin=BASE, end=BASE + len(blob))
    hp, hm = hashlib.sha256(), hashlib.sha256()
    if trace:
        # Unicorn does not report IT-block instructions whose condition fails, while the Cortex-M33
        # still spends their issue slot (they execute as NOPs), so an IT-predicated select is not a
        # timing branch. Instructions covered by an IT block are therefore left out of the PC trace;
        # a real conditional branch still changes every following PC and is caught.
        def ph(u, a, s_, d):
            mn, ops, sz = insn(a)
            if mn.startswith('it'):
                q = a + sz
                for _ in range(len(mn) - 1):
                    IT_COVERED.add(q); q += insn(q)[2]
            if a not in IT_COVERED:
                hp.update(a.to_bytes(4, 'little'))
        uc.hook_add(UC_HOOK_CODE, ph, begin=BASE, end=BASE + len(blob))
        def mh(u, acc, a, size, val, d):
            if not (STACK - 0x10000 <= a < STACK):  # stack addresses are fixed per frame anyway
                pass
            hm.update(a.to_bytes(4, 'little') + bytes([size]))
        uc.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, mh)
    uc.emu_start(ENTRY | 1, RET)
    r = uc.reg_read(UC_ARM_REG_R0)
    out = bytes(uc.mem_read(IO + 4096, out_len))
    if trace:
        return r, out, hp.hexdigest()[:16], hm.hexdigest()[:16]
    return r, out, counts, taken, STACK - 16 - st['sp_min']

def cycles(counts, taken):
    lo = hi = 0; mix = collections.Counter()
    for a, c in counts.items():
        mn, ops, sz = insn(a)
        b = mn.split('.')[0]
        t = taken.get(a, 0)
        if b in ('ldr', 'ldrb', 'ldrh', 'ldrsb', 'ldrsh'): k = 'load'; l, h = 1, 2          # pipelined back-to-back loads: 1
        elif b in ('str', 'strb', 'strh'): k = 'store'; l, h = 1, 1
        elif b in ('ldrd', 'strd'): k = 'ldrd/strd'; l, h = 2, 3
        elif b in ('push', 'pop', 'ldm', 'stm', 'ldmia', 'stmia', 'stmdb', 'ldmdb'):
            nreg = ops.count(',') + 1 if '{' in ops else 1
            k = 'ldm/stm'; l, h = 1 + nreg, 1 + nreg
        elif b in ('umull', 'smull', 'umlal', 'smlal', 'umaal'): k = 'mul64'; l, h = 1, 2
        elif b in ('mul', 'mla', 'mls'): k = 'mul32'; l, h = 1, 1
        elif b in ('udiv', 'sdiv'): k = 'div'; l, h = 2, 12
        else: k = 'alu/branch'; l, h = 1, 1
        mix[k] += c
        lo += c * l; hi += c * h
        if t:  # taken branch / pc write: pipeline refill (M33: 1-2 extra cycles)
            lo += t * 1; hi += t * 2; mix['taken-branch'] += t
    return lo, hi, mix

def prof(counts):
    fns = sorted((int(v, 16) & ~1, k) for k, v in m.items() if not k.startswith(('_', '.')))
    import bisect
    tot = collections.Counter()
    for a, n in counts.items():
        i = bisect.bisect_right([f[0] for f in fns], a) - 1
        tot[fns[i][1] if i >= 0 else '?'] += n
    allc = sum(counts.values())
    print('  profile:', ', '.join(f'{k} {100*v/allc:.0f}%' for k, v in tot.most_common(6)))

L = host
def hexs(b): return b.hex()
res = {}
# X25519: RFC 7748 6.1 (alice priv x bob pub)
k = bytes.fromhex('77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a')
u = bytes.fromhex('de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f')
io = bytearray(0x2000); io[0:32] = k; io[32:64] = u
r, out, c, t, stk = run(0, bytes(io), 0, 32)
want = bytes.fromhex('4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742')
lo, hi, mix = cycles(c, t)
print(f'x25519 (RFC 7748 6.1 on the M33 build): {"OK" if out == want and r == 0 else "MISMATCH " + out.hex()}')
print(f'  instructions {sum(c.values()):,}  est. cycles {lo:,} .. {hi:,}  stack {stk} B')
print('  mix', dict(mix))
prof(c)
res['x25519'] = dict(ok=out == want, insns=sum(c.values()), cyc_lo=lo, cyc_hi=hi, stack=stk)

for n in (64, 1024):
    key = os.urandom(32); nonce = os.urandom(12); ad = os.urandom(32); pt = os.urandom(n)
    io = bytearray(0x2000 + n + 64); io[0:32] = key; io[32:44] = nonce; io[64:96] = ad; io[256:256 + n] = pt
    r, out, c, t, stk = run(1, bytes(io), n, n + 16)
    ref = ctypes.create_string_buffer(n + 16)
    L.nc_aes256gcm_seal(ref, key, nonce, ad, 32, pt, n)
    lo, hi, mix = cycles(c, t)
    print(f'aes-256-gcm seal {n} B (+32 B AD) vs host build: {"OK" if out == ref.raw else "MISMATCH"}')
    print(f'  instructions {sum(c.values()):,}  est. cycles {lo:,} .. {hi:,}  ({lo/n:.0f}..{hi/n:.0f} cyc/B incl. key setup)  stack {stk} B')
    prof(c)
    res[f'seal{n}'] = dict(ok=out == ref.raw, insns=sum(c.values()), cyc_lo=lo, cyc_hi=hi, stack=stk)
    io[256:256 + n + 16] = ref.raw
    r, out, c, t, stk = run(2, bytes(io), n + 16, n)
    print(f'aes-256-gcm open {n} B vs plaintext: {"OK" if out == pt and r == 0 else "MISMATCH"}  instructions {sum(c.values()):,}')
    res[f'open{n}'] = dict(ok=out == pt and r == 0, insns=sum(c.values()))
    io[256] ^= 1
    r, out, c, t, stk = run(2, bytes(io), n + 16, n)
    print(f'aes-256-gcm open tampered {n} B: {"rejected OK" if r == 0xffffffff and out == bytes(n) else "NOT REJECTED"}')
    res[f'open{n}_tamper'] = dict(ok=r == 0xffffffff and out == bytes(n))
# Constant-time evidence: identical instruction-address traces (and, for X25519, identical
# memory-address traces) for different secret inputs of the same length.
pcs, mems = set(), set()
for _ in range(3):
    io = bytearray(0x2000); io[0:32] = os.urandom(32); io[32:64] = os.urandom(32)
    _, _, hp_, hm_ = run(0, bytes(io), 0, 32, trace=True); pcs.add(hp_); mems.add(hm_)
ct_x = len(pcs) == 1 and len(mems) == 1
print(f'x25519 constant-time trace check (3 random scalar/point pairs): PC traces identical={len(pcs)==1}, memory-address traces identical={len(mems)==1}')
res['x25519_ct_trace'] = dict(ok=ct_x)
pcs, mems = set(), set()
for _ in range(3):
    n = 100
    io = bytearray(0x2000 + 256); io[0:96] = os.urandom(96); io[256:256 + n] = os.urandom(n)
    _, _, hp_, hm_ = run(1, bytes(io), n, n + 16, trace=True); pcs.add(hp_); mems.add(hm_)
print(f'aes-256-gcm seal constant-time trace check (3 random key/nonce/ad/pt, 100 B): PC traces identical={len(pcs)==1}, '
      f'memory-address traces identical={len(mems)==1} (expected False: S-box lookups are data-indexed, in SRAM)')
res['gcm_ct_pc_trace'] = dict(ok=len(pcs) == 1)
# and the same for open() with a valid tag (the accept/reject decision itself is public)
pcs = set()
for _ in range(3):
    n = 100
    key, nonce, ad, pt = os.urandom(32), os.urandom(12), os.urandom(32), os.urandom(n)
    ref = ctypes.create_string_buffer(n + 16); L.nc_aes256gcm_seal(ref, key, nonce, ad, 32, pt, n)
    io = bytearray(0x2000 + 256); io[0:32] = key; io[32:44] = nonce; io[64:96] = ad; io[256:256 + n + 16] = ref.raw
    r_, _, hp_, _ = run(2, bytes(io), n + 16, n, trace=True); pcs.add((r_, hp_))
print(f'aes-256-gcm open (valid tag) PC traces identical across 3 random inputs: {len(pcs)==1}')
res['gcm_open_ct_pc_trace'] = dict(ok=len(pcs) == 1)
json.dump(res, open(os.path.splitext(sys.argv[1])[0] + '.bench.json', 'w'), indent=1)
sys.exit(0 if all(v['ok'] for v in res.values()) else 1)
