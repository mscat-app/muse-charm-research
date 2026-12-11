#!/usr/bin/env python3
"""Strict re-check of every firmware address the blob (src/gxws.c + native/crypto_bind.c) calls or
reads, against the app.bin about to be patched. Exits 1 on any mismatch, so a different firmware build
is caught before anything is linked against it.

The 8-byte prefixes were recorded from the stock 1.77.1 app.bin (sha1 fe1582d3...). What each
function IS was established by the earlier bindings/native work (sigmatch vs Glyphix SDK 0.3.0
objects, call-site analysis, vendor log strings); see ../README.md. This script only proves that the
image being patched is the same build those findings were made on.

usage: verify_addrs.py app.bin      (needs capstone)
"""
import hashlib
import struct
import sys
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS, CS_MODE_V8

BASE = 0x10000000
FUNCS = {  # name: (thumb address, first 8 bytes in stock app.bin, evidence)
 'JsVM::newObject': (0x102414ab, '10b504460868e5f7', 'called by every module init (fetch 0x1019b5d8, vibrate 0x101a2c0c) with (sret, vm)'),
 'JsValue::setProperty(cstr,&&)': (0x101c379d, 'f0b5134f87b03b68', 'module init: (obj,"fetch",&fn) 0x1019b5ea; stores undefined into arg after use (move)'),
 'JsValue::JsValue(JsFunction)': (0x101c31e9, 'd3b50a4b01911968', 'sigmatch unique vs SDK gx_jsvm.cpp.obj + used in module inits'),
 'JsValue::JsValue(String&)': (0x101c3181, '37b5044608460d46', 'sigmatch unique'),
 'JsValue::~JsValue': (0x101c3285, 'd0e9002313f10c0f', 'sigmatch unique + module inits'),
 'JsValue::toString': (0x101c355d, '002330b50c4d87b0', 'sigmatch unique; call site 0x10195faa (sret, args+8)'),
 'JsValue::toInt': (0x101c3501, '07b5d0e90023072b', 'sigmatch unique; tag 0 int / tag 7 double'),
 'JsValue::isString': (0x10241401, '4068c31d14bf0020', 'sigmatch unique'),
 'JsValue::arrayBuffer': (0x101c396d, '13b5054b01a91c68', 'sigmatch unique; cipher 0x10198f82'),
 'JsValue::arrayBufferLength': (0x101c3989, '13b5054b01a91c68', 'sigmatch unique; cipher 0x101986e0'),
 'JsVM::newArrayBuffer': (0x101c3c89, '30b50d6885b00446', 'sigmatch unique; cipher 0x10198f7c (sret, vm, n)'),
 'String::String(const char*)': (0x101e2ffd, '38b505460c4649b1', 'sigmatch unique; used by MasWebsocketClient error paths'),
 'String::initialization(p,n)': (0x1021eda7, 'f8b506460f461446', 'sigmatch unique; used in ws receive handler 0x101a76de'),
 'String::~String': (0x101e301d, '036810b504465bb1', 'paired with String ctor in ws code'),
 'operator new': (0x1024a87f, '012838bf012010b5', 'new(0x18)+MasWebsocketClient ctor at 0x10237d52'),
 'operator delete': (0x1024a851, '95f76cb8fff7fcbf', 'b.w free; sized deletes 0x1024a854 tail-call it'),
 'memcpy (ROM tbl 0x7030+0x40)': (0x101ede9d, '47f230031b6c1847', 'String::initialization uses it'),
 'SignalBase::connect': (0x10165091, '2de9f04f89b00e46', '"number of slots connected to signal is limited to" 0x102bcf59'),
 'SignalBase::disconnect': (0x102141c9, 'f7b504680e4602a9', 'compares slot obj/mptr/madj, then erase'),
 'SignalBase::emit': (0x10214149, '2de9f84305680746', 'called by ws connect/send/close/receive with (sig, &notify, &result)'),
 'MasWebsocketClient::ctor': (0x101a7731, '70b504468cb005f0', 'sets vtable 0x1026d288, socket_id="service_websocket%ld"'),
 'MasWebsocketClient::connect': (0x101a6fe1, '2de9f04700249eb0', 'vtable[2]; rpc "mas_websocket_connect" {url,header,max_message_size,socket_id}'),
 'MasWebsocketClient::send': (0x101a7255, '2de9f04f00249fb0', 'vtable[3]; rpc "mas_websocket_send" {buf,len,opcode,socket_id}'),
 'MasWebsocketClient::close': (0x101a7449, '2de9f04700249eb0', 'vtable[4]; rpc "mas_websocket_close" {buf,code,socket_id}'),
 'PrimitiveObject::~PrimitiveObject': (0x10213a93, '436833f001031cbf', 'vtable 0x102688c8[0]'),
 'JsValue::isObject': (0x1024140d, '4068431c58425841', 'crypto_bind.c (sigmatched, same table as gxws)'),
 'se_trng_init': (0x1009bf81, '10b50024064b1020', 'native/README.md TRNG section; trng_evidence.py'),
 'hal_trng_get_generated_random_number': (0x1009bff5, '0c4b10b51a6822f0', 'native/README.md TRNG section; trng_evidence.py'),
 'se_trng_deinit (name inferred)': (0x1009bfa9, '0e4b10b51a6822f0', 'native/README.md TRNG section; trng_evidence.py'),
}
DATA = {  # name: (address, expected little-endian words)
 'MasWebsocketClient vtable': (0x1026d288, (0x101a6fa9, 0x1023513f, 0x101a6fe1, 0x101a7255, 0x101a7449, 0x10235123)),
 'PrimitiveObject vtable[0]': (0x102688c8, (0x10213a93,)),
 'system.test JsModule::Data {name, require}': (0x1026e1a4, (0x102ccc68, 0x1023ee2d)),
 'sdfs probe literal pool {XIP base, ksdfs offset}': (0x100a19fc, (0x10000000, 0x2ded44)),
 # crypto_bind.c ncfw_trng_sample re-implements this function with a bounded ready wait: its whole body
 # (start bit, poll bit 31, read 0x404/0x408, clear start) and its register literals must be unchanged.
 'hal_trng_get body 0x1009bff4..0x1009c028': (0x1009bff4, (0xb5104b0c, 0xf022681a, 0xf44202c6, 0xf04464f0, 0x601c0201, 0x681a601a, 0xdafc2a00, 0x68124a06, 0x4a066002, 0x68122000, 0x681a600a, 0x201f022, 0xbd10601a)),
 'hal_trng_get literal pool {ctrl, lo, hi}': (0x1009c028, (0x40020400, 0x40020404, 0x40020408)),
}
STRINGS = {0x102ccc68: b'system.test\0'}


def main():
    d = open(sys.argv[1], 'rb').read()
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS | CS_MODE_V8)
    bad = 0
    print('app.bin sha1', hashlib.sha1(d).hexdigest())
    for n, (a, exp, ev) in FUNCS.items():
        o = (a & ~1) - BASE
        b = d[o:o + 8].hex()
        ok = b == exp and a & 1
        bad += not ok
        ins = '; '.join(f'{i.mnemonic} {i.op_str}' for i in md.disasm(d[o:o + 12], a & ~1, 2))
        print(f'{"OK  " if ok else "FAIL"} {a:#010x} {n:38s} {b} | {ins}')
    for n, (a, words) in DATA.items():
        got = struct.unpack_from('<%dI' % len(words), d, a - BASE)
        ok = got == words
        bad += not ok
        print(f'{"OK  " if ok else "FAIL"} {a:#010x} {n:38s} {" ".join(hex(x) for x in got)}')
    for a, s in STRINGS.items():
        ok = d[a - BASE:a - BASE + len(s)] == s
        bad += not ok
        print(f'{"OK  " if ok else "FAIL"} {a:#010x} string {s!r}')
    print('verify_addrs:', 'ALL OK (%d functions, %d data, %d strings)' % (len(FUNCS), len(DATA), len(STRINGS)) if not bad else f'{bad} FAILED')
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
