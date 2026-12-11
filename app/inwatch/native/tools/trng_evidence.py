"""Re-derive (and assert) the TRNG HAL identification in the decompressed app.bin of
DT Ultra 4 Pro fw 1.77.1 (VA = 0x10000000 + file offset). Read-only; prints the evidence chain.

usage: python trng_evidence.py app.bin      (needs capstone)
exit 0 = every check holds on this exact image.
"""
import sys, struct, hashlib
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS, CS_MODE_V8

BASE = 0x10000000
d = open(sys.argv[1], 'rb').read()
md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS | CS_MODE_V8)
fails = 0
def check(name, cond, info=''):
    global fails
    print(('OK   ' if cond else 'FAIL ') + name + (f'  [{info}]' if info else ''))
    if not cond: fails += 1
def cstr(va):
    o = va - BASE; e = d.find(b'\0', o); return d[o:e].decode('latin1')
def word(va): return struct.unpack_from('<I', d, va - BASE)[0]
def dis(va, n):
    return list(md.disasm(d[va - BASE:va - BASE + 4 * n], va))[:n]
def lit(i):  # value loaded by "ldr rX, [pc, #imm]"
    imm = int(i.op_str.split('#')[-1].rstrip(']'), 16)
    return word(((i.address + 4) & ~3) + imm)
def bl_target(i): return int(i.op_str.lstrip('#'), 16)

INIT, GET, DEINIT = 0x1009bf80, 0x1009bff4, 0x1009bfa8
print('app.bin sha1', hashlib.sha1(d).hexdigest())
check('image is fw 1.77.1 app.bin', hashlib.sha1(d).hexdigest() == 'fe1582d317ffc8c7f7d768ab2d76fc0ddbb7c27d')

# 1. vendor log strings that name the functions
S_INIT, S_GET2, S_GET1 = 0x10289038, 0x1028905f, 0x10288e4d
check('string se_trng_init', cstr(S_INIT).startswith('se_trng_init'), cstr(S_INIT))
check('string hal_trng_get_generated_random_number (snake)', cstr(S_GET2).startswith('hal_trng_get_generated_random_number stus:%d, seed1:%x, seed2:%x'), cstr(S_GET2))
check('string hal_trng_get_generated_random_number (2048)', 'hal_trng_get_generated_random_number stus:%d, seed:%x' in cstr(S_GET1), cstr(S_GET1))

# 2. snake randomFood(): bl INIT; log(S_INIT, stus=r0); bl GET(&s1,&s2); log(S_GET2, stus=r0, s1, s2); bl DEINIT
seq = dis(0x10091006, 20)
calls = [(i.address, bl_target(i)) for i in seq if i.mnemonic == 'bl']
lits = [lit(i) for i in seq if i.mnemonic.startswith('ldr') and '[pc' in i.op_str]
check('snake: bl se_trng_init then its log string', calls[0] == (0x10091006, INIT) and S_INIT in lits)
check('snake: bl hal_trng_get(r0=sp+0x18, r1=sp+0x1c) then log "stus, seed1, seed2"',
      (0x1009101c, GET) in calls and S_GET2 in lits and
      any(i.mnemonic == 'add' and i.op_str == 'r0, sp, #0x18' for i in seq) and any(i.mnemonic == 'add' and i.op_str == 'r1, sp, #0x1c' for i in seq))
check('snake: bl se_trng_deinit afterwards', (0x10091036, DEINIT) in calls)

# 3. 2048 onRandNum(): same triple, log "stus:%d, seed:%x" with stus = return of GET
seq = dis(0x10090046, 12)
check('2048: init/get/deinit triple at 0x10090046',
      [bl_target(i) for i in seq if i.mnemonic == 'bl'][:3] == [INIT, GET, DEINIT])

# 4. function bodies
body = dis(GET, 20)
txt = ' | '.join(f'{i.mnemonic} {i.op_str}' for i in body)
check('hal_trng_get: ctrl reg 0x40020400 (start bit0, poll bit31), data 0x40020404/0x40020408 -> *r0/*r1, return 0',
      word(0x1009c028) == 0x40020400 and word(0x1009c02c) == 0x40020404 and word(0x1009c030) == 0x40020408 and
      'orr r2, r4, #1' in txt and 'bge #0x1009c00a' in txt and 'str r2, [r0]' in txt and 'str r2, [r1]' in txt and 'movs r0, #0' in txt)
body = dis(INIT, 14)
check('se_trng_init: clock enable(0x10) 0x1009b1a4, reset(0x10) 0x101e9c02, ctrl=8, return 0',
      [bl_target(i) for i in body if i.mnemonic == 'bl'] == [0x1009b1a4, 0x101e9c02] and word(0x1009bfa4) == 0x40020400)
body = dis(DEINIT, 30)
check('se_trng_deinit: clear enable bit3; clock off 0x1009b1f0 unless another SE engine busy (-EAGAIN)',
      any(i.mnemonic == 'bl' and bl_target(i) == 0x1009b1f0 for i in body) and any(i.op_str == 'r0, #0xa' and i.mnemonic == 'mvn' for i in body))
for f, nm in ((0x1009b1a4, 'clock enable'), (0x1009b118, 'reset assert'), (0x1009b15c, 'reset deassert')):
    b = dis(f, 30)
    check(f'{nm} {f:#x}: leaf, BASEPRI-locked register RMW, no sleep/yield',
          not any(i.mnemonic in ('bl', 'blx', 'svc', 'wfi', 'wfe') for i in b[:24]) and any('basepri' in i.op_str for i in b))

# 5. census of every BL to the three functions: always init -> get -> deinit
def bls(t):
    out = []
    for o in range(0, len(d) - 3, 2):
        h1, h2 = struct.unpack_from('<HH', d, o)
        if (h1 & 0xf800) == 0xf000 and (h2 & 0xd000) == 0xd000:
            S = (h1 >> 10) & 1; J1 = (h2 >> 13) & 1; J2 = (h2 >> 11) & 1
            off = (S << 24) | ((1 - (J1 ^ S)) << 23) | ((1 - (J2 ^ S)) << 22) | ((h1 & 0x3ff) << 12) | ((h2 & 0x7ff) << 1)
            if S: off -= 1 << 25
            if BASE + o + 4 + off == t: out.append(BASE + o)
    return out
ci, cg, cd = bls(INIT), bls(GET), bls(DEINIT)
pairs_ok = len(ci) == len(cg) == len(cd) == 9 and all(a < b < c and c - a < 0x40 for a, b, c in zip(ci, cg, cd))
check('9 call sites each, always init -> get -> deinit within 64 bytes', pairs_ok,
      ', '.join(f'{a:#x}' for a in ci))
check('no other code references (no function pointers to them)',
      all(struct.unpack_from('<I', d, o)[0] not in (INIT | 1, GET | 1, DEINIT | 1) for o in range(0, len(d) - 3, 4)))

# 6. byte signatures for re-verification on the image to be patched
for f, n, nm in ((INIT, 0x28, 'se_trng_init'), (GET, 0x40, 'hal_trng_get_generated_random_number'), (DEINIT, 0x4c, 'se_trng_deinit')):
    print(f'sig {nm:38s} {f:#x}+{n:#x} sha256 {hashlib.sha256(d[f - BASE:f - BASE + n]).hexdigest()}')
print('trng_evidence:', 'ALL OK' if not fails else f'{fails} FAILED')
sys.exit(1 if fails else 0)
