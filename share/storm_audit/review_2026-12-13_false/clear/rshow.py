#!/usr/bin/env python3
"""rshow.py <result id> <from HH:MM> <to HH:MM> [variants...] - the engine runs of a finished job, live rules and variants
side by side.     e.g.  python3 rshow.py 2026-12-13__home_eve 19:00 21:30 base R123 R123g
Columns: live level + backup | what holds (8-km lightning hold, satellite "over", cloud-top C, satellite lightning within
10 km picture/imager, ground strikes within 20 km in 15 min, radar cell now/30 min) | minutes since the last ground strike
within 8/15/20 km | vetoes of the MAIN setting | settings for which "ground-quiet" is true | each variant's level + backup."""
import sys, os, json, gzip, time
os.environ['TZ'] = 'SAST-2'; time.tzset(); sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
r = json.load(open(os.path.join(HERE, 'results', sys.argv[1] + '.json')))
a, b = sys.argv[2], sys.argv[3]; vs = [v for v in (sys.argv[4:] or ['base', 'R123']) if v != 'base']
tag = r['id'].split('__', 1)[1]
def rd(v):
    with gzip.open(os.path.join(HERE, 'rows', r['night'], '%s_%s.jsonl.gz' % (tag, v)), 'rt') as g: return [json.loads(l) for l in g]
B = rd('base'); R = {}
for v in vs:
    x = r['v'].get(v)
    if x is None: print('%s was not replayed for this job' % v); continue
    if x.get('same'): R[v] = {q['ts']: q for q in B}; print('%s: never acted here = the live rules' % v); continue
    y = rd(v); R[v] = {q['ts']: q for q in [q for q in B if q['ts'] < y[0]['ts']] + y}
print('%s   strikes within 8 km: %s' % (r['id'], ' '.join(time.strftime('%H:%M', time.localtime(t)) for t, d in r['gs'] if d <= 8) or 'none'))
print('time   LIVE        | hold: lit8 over top  li10      n20 radar | last strike 8/15/20 km | vetoes (main)        | quiet for          | ' + ' | '.join('%-8s' % v for v in R))
for q in B:
    if not (a <= q['hm'] <= b): continue
    x = q.get('r') or {}; s = q.get('sat') or {}; sw = q.get('saws') or {}; g = x.get('gs') or {}
    vt = [n for n, k in (('heading-in', 'inb'), ('radar', 'rad'), ('station', 'stn')) if x.get(k)] + (['sat %.2f' % x['li8']] if x.get('li8', 0) >= 0.7 else [])
    cells = []
    for v in R:
        z = R[v].get(q['ts'])
        cells.append('%-8s' % ('-' if z is None else 'L%s %s%s' % (z['level'], 'ON' if z['rec'] else 'off', '<' if (z['level'], z['rec']) != (q['level'], q['rec']) else '')))
    print('%s  L%s %-3s %-4s | %d    %d    %-4s %-4s/%-4s %-3s %d/%d   | %4s/%4s/%4s         | %-20s | %-18s | %s   %s' % (
        q['hm'], q['level'], 'ON' if q['rec'] else 'off', 'over' if q.get('overhead') else '', q['lit8'], int(bool(s.get('over'))), s.get('t15'), q.get('max10'), q.get('li10'), s.get('n20'),
        int(bool(sw.get('over_now'))), int(bool(sw.get('hit30'))), (g.get('8') or ['-'])[0], (g.get('15') or ['-'])[0], (g.get('20') or ['-'])[0],
        ','.join(vt) or '-', ','.join(x.get('q') or []) or '-', ' | '.join(cells), (q.get('track') or '')[:70]))
    for v in ['base'] + list(R):
        z = q if v == 'base' else R[v].get(q['ts'])
        for e in (z or {}).get('log') or []:
            if e['sent'] and not e['rain'] and (v == 'base' or e not in (q.get('log') or [])): print('        ALERT (%s) %s%s: %s' % ('live' if v == 'base' else v, e['title'], '*' if e['siren'] else '', e['msg'][:110]))
