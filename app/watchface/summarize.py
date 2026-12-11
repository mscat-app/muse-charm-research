import json, sys, os
from pathlib import Path
root = Path(sys.argv[1])
for d in sorted(root.iterdir()):
    m = json.load(open(d/'manifest.json')); L = json.load(open(d/'layers.json'))
    h = m['header']; t = m['thumbnail']
    print(f"== {d.name} id=0x{h['raw_clock_id']:08x} base={h['clock_id']} res={h['resolution']} thumb={t['img_type']} {t['width']}x{t['height']} c={t['compressed']} img_len={h['img_len']} z_len={h['z_len']} layer_len={h['layer_len']} layers={m['layer_count']} refs={m['ref_count']}")
    # coverage
    refs = L['refs']
    cov = {'img':0,'z_img':0}
    for r in refs: cov[r['kind']] += r['length']
    types = {}
    for r in refs: types[(r['img_type'], r['width'], r['height'])] = types.get((r['img_type'], r['width'], r['height']),0)+1
    print(f"   coverage img {cov['img']}/{h['img_len']} z {cov['z_img']}/{h['z_len']}; bad_hdr={sum(1 for r in refs if not r['header_ok'])}")
    for i,l in enumerate(L['layers']):
        nref = sum(1 for e in l['imgArr'] if isinstance(e, dict))
        ints = [e for e in l['imgArr'] if not isinstance(e, dict)]
        sizes = sorted({(refs[e['ref']]['img_type'],refs[e['ref']]['width'],refs[e['ref']]['height']) for e in l['imgArr'] if isinstance(e,dict) and e.get('ref') is not None})
        print(f"   L{i:02d} draw={l['drawType']:3d} data={l['dataType']:3d} iv={l['interval']} al={l['alignType']} xy=({l['x']},{l['y']}) num={l['num']} refs={nref} ints={ints[:8]} sz={sizes[:4]}{'...' if len(sizes)>4 else ''}")
