#!/usr/bin/env python3
"""make_jobs.py - writes jobs.json (the order of work) from ../drafts/sample.json (40 Highveld places, 15 of them the subset)."""
import json, os, sys, collections
sys.dont_write_bytecode = True
H = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, H)
import rdrv
S = json.load(open(os.path.join(H, '..', 'drafts', 'sample.json')))
J = []
def add(step, grp, night, p, variants, **k):
    tag = p['name'] + k.pop('suffix', '')
    j = dict(id='%s__%s' % (night, tag), step=step, grp=grp, night=night, name=p['name'], lat=p['lat'], lon=p['lon'], variants=variants, sample={x: p.get(x) for x in ('sub', 'region', 'km_home')})
    j.update(k); J.append(j)
home = [p for p in S if p['name'] == 'home'][0]; mid = [p for p in S if p['name'] == 'midrand'][0]
sub = [p for p in S if p.get('sub')]; rest = [p for p in S if not p.get('sub')]
assert len(sub) == 15 and len(rest) == 25
DAY13 = {'late': True, 'from': '09:00', 'to': '23:59'}
# step 1: the key case - Home, 13 Dec 16:30-23:59, every variant
add(1, 'home13eve', '2026-12-13', home, rdrv.ALLV, suffix='_eve', **{'late': True, 'from': '16:30', 'to': '23:59'})
# step 2: Home 12 and 11 Dec, Midrand 12, 11 and 13 Dec - every variant
add(2, 'sub', '2026-12-12', home, rdrv.ALLV); add(2, 'sub', '2026-12-11', home, rdrv.ALLV)
add(2, 'sub', '2026-12-12', mid, rdrv.ALLV); add(2, 'sub', '2026-12-11', mid, rdrv.ALLV)
add(2, 'sub', '2026-12-13', mid, rdrv.ALLV, **DAY13)
# step 3: the 15-place subset x 13, 12, 11 Dec (core variants); Home 13 Dec from 09:00 is the subset's copy of that day
add(3, 'sub', '2026-12-13', home, rdrv.CORE, **DAY13)
for night in ('2026-12-13', '2026-12-12', '2026-12-11'):
    for p in sub:
        if p['name'] in ('home', 'midrand'): continue
        add(3, 'sub', night, p, rdrv.CORE, **(DAY13 if night == '2026-12-13' else {}))
# step 4: the other 25 places of the 40-place sample (lean)
for night in ('2026-12-13', '2026-12-12', '2026-12-11'):
    for p in rest: add(4, 'rest', night, p, rdrv.LEAN, **(DAY13 if night == '2026-12-13' else {}))
assert len(set(j['id'] for j in J)) == len(J)
json.dump(J, open(os.path.join(H, 'jobs.json'), 'w'), indent=0)
print(len(J), 'jobs', dict(collections.Counter(j['step'] for j in J)))
