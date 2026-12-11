#!/usr/bin/env python3
"""Who imports `@system.test`? The patch replaces that module's (empty) object with gxws + crypto, so
any vendor code that already uses it could change behaviour. Read-only scan of:
  * the firmware layers of the stock OTA (app.bin, inner sdfs.bin, decompressed sdfs_a/c/k)
  * optional extra files/folders (e.g. a backup of the watch's /gui/apps and /gui/pkgs)
For every hit it prints the QuickJS atom names that follow the import in the same module, and flags
any that collide with the names the patch adds.

usage: scan_system_test.py --work WORK_DIR(from fwpatch.py extract) [--extra DIR_OR_FILE ...]
"""
import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import otalib as L  # noqa: E402

ADDED = {'open', 'send', 'close', 'poll', 'pending', 'free', 'version', 'x25519', 'aesgcmSeal', 'aesgcmOpen',
         'random', 'cryptoVersion'}
PAT = re.compile(rb'system\.test')


def atoms_after(d, o):
    seg = d[o:o + 700]
    words = [w.decode() for w in re.findall(rb'[A-Za-z_$][\w$-]{1,40}', seg)]
    # stop at the next module boundary (bytecode of the next file starts with its pkg:// path)
    out = []
    for w in words[1:]:
        if w.startswith('pkg') and out:
            break
        out.append(w)
    return out[:60]


def scan(name, d, report):
    for m in PAT.finditer(d):
        o = m.start()
        ctx = d[max(0, o - 120):o]
        mod = re.findall(rb'pkg://[\w./-]+', ctx)
        atoms = atoms_after(d, m.end())
        report.append(dict(where=name, offset=o, module=mod[-1].decode() if mod else '?', atoms=atoms,
                           collisions=sorted(ADDED & set(atoms))))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--work', required=True)
    ap.add_argument('--extra', nargs='*', default=[])
    a = ap.parse_args()
    st = os.path.join(a.work, 'stock')
    rep = []
    app = open(os.path.join(st, 'app.bin'), 'rb').read()
    hits = [m.start() for m in PAT.finditer(app)]
    print('app.bin: %d occurrence(s) of "system.test": %s' % (len(hits), ', '.join(hex(0x10000000 + h) for h in hits)))
    print('         (0x102ccc68 is the JsModule name string itself; no JS source/bytecode in app.bin imports it)'
          if [0x10000000 + h for h in hits] == [0x102ccc68] else '         CHECK: unexpected extra references')
    n_layers = 0
    for fn in ('sdfs.bin',):
        scan('inner ' + fn, open(os.path.join(st, fn), 'rb').read(), rep)
        n_layers += 1
    for fn in ('outer_sdfs_a.bin', 'outer_sdfs_c.bin', 'outer_sdfs_k.bin'):
        raw, _ = L.lzma_decode(open(os.path.join(st, fn), 'rb').read())
        scan(fn[6:] + ' (decompressed)', raw, rep)
        n_layers += 1
    fw_hits = len(rep)
    print('firmware resource layers scanned: %d, references found: %d' % (n_layers, fw_hits))
    files = []
    for e in a.extra:
        if os.path.isdir(e):
            for root, _, fs in os.walk(e):
                files += [os.path.join(root, f) for f in fs if f.endswith(('.pkg', '.js', '.jsc', '.bin'))]
        else:
            files.append(e)
    for f in sorted(files):
        scan(os.path.relpath(f, os.path.dirname(a.extra[0].rstrip('/'))) if a.extra else f, open(f, 'rb').read(), rep)
    print('extra files scanned: %d, references found: %d' % (len(files), len(rep) - fw_hits))
    for r in rep:
        print('- %s @%#x module %s\n    names used next to the import: %s\n    collisions with names the patch adds: %s'
              % (r['where'], r['offset'], r['module'], ' '.join(r['atoms'][:24]), r['collisions'] or 'none'))
    coll = [r for r in rep if r['collisions']]
    print('scan_system_test: %d reference(s), %d with a name collision' % (len(rep), len(coll)))


if __name__ == '__main__':
    main()
