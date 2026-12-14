#!/usr/bin/env python3
"""nsum.py - tables for the DRAFT N replays (fewer sirens: the first siren of a storm stays, repeats only when imminent / overhead / hail)
from results/*.json.  Writes results_summary.txt.  Every figure = the draft engine replayed as coded (3-minute steps) against the live
rules replayed the same way.  NOT LIVE."""
import os, json, time, statistics as S
os.environ['TZ'] = 'SAST-2'; time.tzset()
HERE = os.path.dirname(os.path.abspath(__file__)); RES = os.path.join(HERE, 'results')
ORDER = ['base', 'G1', 'G2', 'G3', 'G4']
NAMES = {'base': 'live rules (N1)', 'G1': 'G1 radar 25 km/60 min or strike 25 km; imminent strike 15 km', 'G2': 'G2 only: imminent needs strike within 15 km',
         'G3': 'G3 only: ordinary siren needs radar or strike 25 km', 'G4': 'G4 as G1 with 20 km'}
med = lambda v, f='%4.0f': f % S.median(v) if v else '   -'


def main():
    R = []
    for f in sorted(os.listdir(RES)) if os.path.isdir(RES) else []:
        if f.endswith('.json'):
            try: R.append(json.load(open(os.path.join(RES, f))))
            except Exception: pass
    njobs = len(json.load(open(os.path.join(HERE, 'jobs.json'))))
    out = []; P = out.append
    P('DRAFT G (siren needs radar or ground-strike evidence) - REPLAY RESULTS      written %s      %d of %d place-days finished' % (time.strftime('%a %d %b %Y %H:%M'), len(R), njobs))
    P('=' * 165)
    P('NOT LIVE.  The alerts themselves are unchanged; only which of them sound the siren.  IMMINENT / overhead / hail sirens always sound.')
    P('storms = first ground strike within 8 km.  siren lead = minutes from the first siren to that strike.  later = first siren more than 3 min later than under the live rules.')
    P('lost = storms that had a siren before the strike under the live rules and have none now.  worst day = most sirens at one place on one day.')
    P('')
    notes = []
    def table(title, rs, keep=False):
        P(title + '   (%d place-days)' % len(rs))
        P('%-62s| alerts false | sirens f.sir  places with f.sir  worst day | storms  no siren  lost  med lead  >=10 >=30  later | alerts same as live' % 'variant')
        P('-' * 177)
        for vn in ORDER:
            a = dict(alerts=0, false=0, sirens=0, fs=0, pf=0, worst=0, arr=0, none=0, lost=0, later=0, same=0); leads = []; have = 0
            for r in rs:
                b = r['v']['base']; x = r['v'].get(vn)
                if x is None: continue
                have += 1
                if x.get('same'): x = b
                c = x['counts']; a['alerts'] += c.get('alerts', 0) - c.get('passed', 0); a['false'] += c.get('false', 0); a['sirens'] += c.get('sirens', 0); a['fs'] += c.get('false_sirens', 0)
                a['pf'] += c.get('false_sirens', 0) > 0; a['worst'] = max(a['worst'], c.get('sirens', 0)); a['arr'] += len(x['arrivals'])
                a['same'] += [q[:2] for q in x['ea']] == [q[:2] for q in b['ea']]
                for e, e0 in zip(x['arrivals'], b['arrivals']):
                    l, l0 = e.get('first_siren_lead'), e0.get('first_siren_lead')
                    ok, ok0 = l is not None and l >= 0, l0 is not None and l0 >= 0
                    if not ok:
                        a['none'] += 1
                        if ok0:
                            a['lost'] += 1
                            if keep: notes.append('   %-4s %-26s storm %s: first siren %s min before -> none before the strike' % (vn, r['id'], e['arrive'], l0))
                    else:
                        leads.append(l)
                        if ok0 and l < l0 - 3:
                            a['later'] += 1
                            if keep: notes.append('   %-4s %-26s storm %s: first siren %s -> %s min before' % (vn, r['id'], e['arrive'], l0, l))
            if not have: continue
            P('%-62s| %6d %5d | %6d %5d %18d %10d | %6d %9d %5d %9s %5d %4d %6d | %8d of %d' % (
                NAMES[vn] + ('' if have == len(rs) else ' [%d]' % have), a['alerts'], a['false'], a['sirens'], a['fs'], a['pf'], a['worst'], a['arr'], a['none'], a['lost'],
                med(leads), sum(v >= 10 for v in leads), sum(v >= 30 for v in leads), a['later'], a['same'], have))
        P('')
    table('1. EVERY PLACE-DAY FINISHED', R, keep=True)
    for night in sorted(set(r['night'] for r in R)): table('2. %s' % night, [r for r in R if r['night'] == night])
    P('3. EVERY STORM WHOSE FIRST SIREN CAME LATER OR WAS LOST')
    out.extend(sorted(notes) or ['   none'])
    txt = '\n'.join(out) + '\n'
    open(os.path.join(HERE, 'results_summary.txt'), 'w').write(txt)
    return txt


if __name__ == '__main__':
    print(main())
