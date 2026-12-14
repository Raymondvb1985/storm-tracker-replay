#!/usr/bin/env python3
"""csum.py - tables for the DRAFT C replays ("Storm has passed" sooner) from results/*.json.  Writes results_summary.txt.
Every figure = the draft engine replayed as coded (3-minute steps) against the live rules replayed the same way.  NOT LIVE."""
import os, json, time, calendar, statistics as S
os.environ['TZ'] = 'SAST-2'; time.tzset()
HERE = os.path.dirname(os.path.abspath(__file__)); RES = os.path.join(HERE, 'results')
ORDER = ['base', 'C1', 'C2', 'C12', 'C1b2']
NAMES = {'base': 'live rules (30 min, any real level 2 restarts)', 'C1': 'C1  wait 20 min', 'C2': 'C2  level 2 without strike in 25 km / radar cell: no restart',
         'C12': 'C1+C2  MAIN', 'C1b2': 'wait 15 min + C2'}
hm = lambda t: time.strftime('%H:%M', time.localtime(t))


def main():
    R = []
    for f in sorted(os.listdir(RES)) if os.path.isdir(RES) else []:
        if f.endswith('.json'):
            try: R.append(json.load(open(os.path.join(RES, f))))
            except Exception: pass
    njobs = len(json.load(open(os.path.join(HERE, 'jobs.json'))))
    out = []; P = out.append
    P('DRAFT C ("Storm has passed" sooner) - REPLAY RESULTS      written %s      %d of %d place-days finished' % (time.strftime('%a %d %b %Y %H:%M'), len(R), njobs))
    P('=' * 150)
    P('NOT LIVE.  All-clear = the alert "Storm has passed".  Minutes are counted from the last ground strike within 8 km (and within 25 km) before it.')
    P('"followed" = a ground strike within 8 km after the all-clear (the storm was not over).  "re-alert" = a new storm alert after the all-clear.')
    P('')
    def table(title, rs):
        P(title + '   (%d place-days)' % len(rs))
        P('%-62s| alrt false siren f.sir | storms warn- siren- | passed  n  med8 >60 >90  med25 >45 | followed 30/60 min | re-alert 30/60 (sirens) | extra lost' % 'variant')
        P('-' * 190)
        prem = []
        for vn in ORDER:
            a = dict(alerts=0, false=0, sirens=0, fs=0, arr=0, ww=0, sw=0, np=0, f30=0, f60=0, r30=0, r60=0, rs30=0, rs60=0, extra=0, lost=0); m8 = []; m25 = []; have = 0
            for r in rs:
                b = r['v']['base']; x = r['v'].get(vn)
                if x is None: continue
                have += 1
                if x.get('same'): x = b
                y, m, d = map(int, r['night'].split('-')); W0 = 0 if r.get('late') else calendar.timegm((y, m, d, 19, 0, 0)) - 86400
                gs = [g for g in r['gs'] if g[0] >= W0]
                c = x['counts']; a['alerts'] += c.get('alerts', 0) - c.get('passed', 0); a['false'] += c.get('false', 0); a['sirens'] += c.get('sirens', 0); a['fs'] += c.get('false_sirens', 0)
                a['arr'] += len(x['arrivals'])
                for e, e0 in zip(x['arrivals'], b['arrivals']):
                    l, l0 = e.get('first_alert_lead'), e0.get('first_alert_lead'); s, s0 = e.get('first_siren_lead'), e0.get('first_siren_lead')
                    if l0 is not None and (l is None or l < l0): a['ww'] += 1
                    if s0 is not None and (s is None or s < s0): a['sw'] += 1
                eb = set((t, ti) for t, ti, _ in b['ea'] if ti != 'Storm has passed'); ex = set((t, ti) for t, ti, _ in x['ea'] if ti != 'Storm has passed')
                a['extra'] += len(ex - eb); a['lost'] += len(eb - ex)
                for t, ti, _ in x['ea']:
                    if ti != 'Storm has passed' or t < W0: continue
                    g8 = [q[0] for q in gs if q[1] <= 8 and q[0] <= t]
                    if not g8: continue
                    a['np'] += 1; m8.append((t - max(g8)) / 60); m25.append((t - max(q[0] for q in gs if q[0] <= t)) / 60)
                    nx = [q[0] for q in gs if q[1] <= 8 and t < q[0] <= t + 3600]
                    ra = [(tt, ti2, si) for tt, ti2, si in x['ea'] if t < tt <= t + 3600 and ti2 != 'Storm has passed']
                    a['f30'] += bool(nx and min(nx) <= t + 1800); a['f60'] += bool(nx)
                    a['r30'] += any(tt <= t + 1800 for tt, _, _ in ra); a['r60'] += bool(ra); a['rs30'] += any(tt <= t + 1800 and si for tt, _, si in ra); a['rs60'] += any(si for _, _, si in ra)
                    if nx and vn != 'base': prem.append('   %-26s %-5s all-clear %s: strike within 8 km %d min later; alerts after it: %s' % (r['id'], vn, hm(t), (min(nx) - t) / 60, ', '.join('%s %s%s' % (hm(tt), ti2, '*' if si else '') for tt, ti2, si in ra) or 'none'))
            if not have: continue
            med = lambda v: '%4.0f' % S.median(v) if v else '   -'
            P('%-62s| %4d %5d %5d %5d | %6d %5d %6d | %9d  %s %3d %3d   %s %3d | %8d / %-7d | %6d / %-3d (%d / %d)    | %5d %4d' % (
                NAMES[vn] + ('' if have == len(rs) else ' [%d]' % have), a['alerts'], a['false'], a['sirens'], a['fs'], a['arr'], a['ww'], a['sw'], a['np'], med(m8), sum(v > 60 for v in m8), sum(v > 90 for v in m8),
                med(m25), sum(v > 45 for v in m25), a['f30'], a['f60'], a['r30'], a['r60'], a['rs30'], a['rs60'], a['extra'], a['lost']))
        P('')
        return prem
    sub = [r for r in R if (r.get('sample') or {}).get('sub') or r.get('grp') in ('sub', 'home13eve', 'hm')]
    prem = table('1. EVERY PLACE-DAY FINISHED', R)
    for night in sorted(set(r['night'] for r in R)): table('2. %s' % night, [r for r in R if r['night'] == night])
    P('3. EVERY ALL-CLEAR OF A DRAFT VARIANT THAT WAS FOLLOWED BY A GROUND STRIKE WITHIN 8 km INSIDE 60 MIN   (* = siren)')
    out.extend(prem or ['   none'])
    txt = '\n'.join(out) + '\n'
    open(os.path.join(HERE, 'results_summary.txt'), 'w').write(txt)
    return txt


if __name__ == '__main__':
    print(main())
