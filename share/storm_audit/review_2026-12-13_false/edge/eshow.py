#!/usr/bin/env python3
"""eshow.py <result id> <from HH:MM> <to HH:MM> [variants...] - the engine runs of each variant side by side.
   e.g.  python3 eshow.py 2026-12-13__home_today 16:30 17:30 base E1 E2 E12"""
import sys, os, json, time
os.environ['TZ'] = 'SAST-2'; time.tzset(); sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import esum
r = json.load(open(os.path.join(HERE, 'results', sys.argv[1] + '.json')))
a, b = sys.argv[2], sys.argv[3]; vs = sys.argv[4:] or ['base', 'E1', 'E2', 'E12', 'E3']
R = {}
for v in vs:
    if v != 'base' and v not in r['v']: continue
    bb, x = esum.rows(r, v) if v != 'base' else (None, esum.rows(r, 'E1' if 'E1' in r['v'] else list(r['v'])[1])[0])
    R[v] = {q['hm']: q for q in x}
def cell(q):
    if q is None: return 'no run'
    t = (q.get('tracked') or [None])[0]
    s = 'L%s ' % q.get('level')
    if t:
        s += '%s %s km %s %s' % (t.get('id', '?'), t.get('km'), t.get('compass'), 'HIT' if t.get('kind') == 'hit' else t.get('kind'))
        if t.get('eta_min') is not None: s += ' %d min' % t['eta_min']
        s += ' [take-up]' if t.get('fromEdge') else ' [held]' if t.get('eta_held') else ''
        if t.get('stalled'): s += ' stalled'
    else:
        p = (q.get('passing') or [None])[0]
        s += ('nothing tracked; nearest patch %s km %s: %s' % (p.get('km'), p.get('compass'), p.get('why'))) if p else 'nothing tracked'
    return s
hms = sorted(set(h for v in R for h in R[v] if a <= h <= b))
print('%s  %s   (* = siren; "refused" = the switch stopped a take-up on that run)' % (sys.argv[1], ', '.join('%s = %s' % (v, esum.NAMES.get(v, v)) for v in R)))
for h in hms:
    q0 = R[vs[0]].get(h)
    sw = (q0 or {}).get('saws') or {}
    print('%s  radar: %s' % (h, 'none' if not sw else 'nearest cell %s km %s, over now %s, within 30 min %s, within 60 min %s%s' % (sw.get('nearest_km'), sw.get('nearest_dir'), sw.get('over_now'), sw.get('hit30'), sw.get('hit60'), ' (STALE)' if sw.get('stale') else '')))
    for e in (q0 or {}).get('elog') or []:
        print('         take-up: patch %s km, bearing %s, edge %s -> %s km (%s km/h), movement test: %s | bearing swing own %s / sector %s deg | own closing %s (now %s) km/h | would refuse: %s' % (
            e.get('km'), e.get('brg'), e.get('was'), e.get('cur'), e.get('rate'), e.get('why'), e.get('sw_own'), e.get('sw_sec'), e.get('r3'), e.get('n3'), [x for x in e.get('ref') if x != 'E2']))
    for v in R:
        q = R[v].get(h)
        al = ['%s%s: %s' % (e['title'], '*' if e['siren'] else '', e['msg'][:110]) for e in (q or {}).get('log') or [] if e['sent'] and not e['rain']]
        ref = ['refused(%s)' % '+'.join(e['refused']) for e in (q or {}).get('elog') or [] if e.get('refused')]
        print('   %-6s %s %s%s' % (v, cell(q), ' '.join(ref), ''.join('\n            ALERT ' + x for x in al)))
