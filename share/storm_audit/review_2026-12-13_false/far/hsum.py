#!/usr/bin/env python3
"""hsum.py - tables for the DRAFT H replays (far-off storms: heads-up first, firm warning when close) from results/*.json.
Writes results_summary.txt.  Every figure = the draft engine replayed as coded (3-minute steps) against the live rules
(all-clear wait 20 min) replayed the same way.  NOT LIVE."""
import os, json, time, calendar, statistics as S
os.environ['TZ'] = 'SAST-2'; time.tzset()
HERE = os.path.dirname(os.path.abspath(__file__)); RES = os.path.join(HERE, 'results')
ORDER = ['base', 'H1', 'H2', 'H3', 'H4']
NAMES = {'base': 'live rules', 'H1': 'H1 firm within 30 km OR 60 min (MAIN)', 'H2': 'H2 firm within 30 km', 'H3': 'H3 firm within 60 min', 'H4': 'H4 firm within 30 km AND 60 min'}
hm = lambda t: time.strftime('%H:%M', time.localtime(t))
med = lambda v, f='%4.0f': f % S.median(v) if v else '   -'


def main():
    R = []
    for f in sorted(os.listdir(RES)) if os.path.isdir(RES) else []:
        if f.endswith('.json'):
            try: R.append(json.load(open(os.path.join(RES, f))))
            except Exception: pass
    njobs = len(json.load(open(os.path.join(HERE, 'jobs.json'))))
    out = []; P = out.append
    P('DRAFT H (far-off storms: heads-up first, firm warning when close) - REPLAY RESULTS      written %s      %d of %d place-days finished' % (time.strftime('%a %d %b %Y %H:%M'), len(R), njobs))
    P('=' * 170)
    P('NOT LIVE.  "firm" = the alerts as today (Storm approaching, countdown, sirens).  "heads-up" = the new quiet notice for a storm still far off (no level, no siren, no backup).')
    P('lead = minutes from the first firm alert to the first ground strike within 8 km.  "any notice" = from the first heads-up OR firm alert in the 150 min before the storm.')
    P('heads-up came true: a ground strike within 8 km (15 km) in the 120 min after it.  backup h = hours the backup recommendation was on.')
    P('')
    notes = []
    def table(title, rs, keep=False):
        P(title + '   (%d place-days)' % len(rs))
        P('%-38s| alerts false sirens f.sir | storms  firm: none  med  >=30 >=60  later sooner | any notice: none  med  >=60 | heads-ups  true8  true15 | passed med8 | lvl2+ h  backup h' % 'variant')
        P('-' * 170)
        for vn in ORDER:
            a = dict(alerts=0, false=0, sirens=0, fs=0, arr=0, none=0, later=0, sooner=0, anone=0, hu=0, h8=0, h15=0, l2=0, rec=0); leads = []; aleads = []; m8 = []; have = 0
            for r in rs:
                b = r['v']['base']; x = r['v'].get(vn)
                if x is None: continue
                have += 1
                if x.get('same'): x = b
                y, m, d = map(int, r['night'].split('-')); W0 = 0 if r.get('late') else calendar.timegm((y, m, d, 19, 0, 0)) - 86400
                gs = [g for g in r['gs'] if g[0] >= W0]
                c = x['counts']; a['alerts'] += c.get('alerts', 0) - c.get('passed', 0); a['false'] += c.get('false', 0); a['sirens'] += c.get('sirens', 0); a['fs'] += c.get('false_sirens', 0)
                a['arr'] += len(x['arrivals']); hu = x.get('hu') or []
                for e, e0 in zip(x['arrivals'], b['arrivals']):
                    l, l0 = e.get('first_alert_lead'), e0.get('first_alert_lead')
                    if l is None: a['none'] += 1
                    else: leads.append(l)
                    if l0 is not None and (l is None or l < l0 - 3):
                        a['later'] += 1
                        if keep and vn == 'H1': notes.append('   %-26s storm %s: firm warning %s -> %s min; heads-up %s' % (r['id'], e['arrive'], l0, l, ', '.join('%s (%s km, %s min)' % (hm(h[0]), h[1], h[2]) for h in hu if e['t0'] - 9000 <= h[0] <= e['t0']) or 'none'))
                    if l is not None and (l0 is None or l > l0 + 3): a['sooner'] += 1
                    hl = [(e['t0'] - h[0]) / 60 for h in hu if e['t0'] - 9000 <= h[0] <= e['t0']]
                    cand = ([l] if l is not None else []) + hl; al = max(cand) if cand else None
                    if al is None: a['anone'] += 1
                    else: aleads.append(al)
                for h in hu:
                    if h[0] < W0: continue
                    a['hu'] += 1; nx = [q[1] for q in gs if h[0] < q[0] <= h[0] + 7200]
                    a['h8'] += any(q <= 8 for q in nx); a['h15'] += any(q <= 15 for q in nx)
                for t, ti, _ in x['ea']:
                    if ti != 'Storm has passed' or t < W0: continue
                    g8 = [q[0] for q in gs if q[1] <= 8 and q[0] <= t]
                    if g8: m8.append((t - max(g8)) / 60)
                a['l2'] += sum(1 for q in x['ser'] if q[0] >= W0 and q[1] >= 2) * 3; a['rec'] += sum(1 for q in x['ser'] if q[0] >= W0 and q[2]) * 3
            if not have: continue
            P('%-38s| %6d %5d %6d %5d | %6d %10d %s %5d %4d %6d %6d | %16d %s %5d | %9d %6d %7d | %6d %s | %7.1f %9.1f' % (
                NAMES[vn] + ('' if have == len(rs) else ' [%d]' % have), a['alerts'], a['false'], a['sirens'], a['fs'], a['arr'], a['none'], med(leads), sum(v >= 30 for v in leads), sum(v >= 60 for v in leads),
                a['later'], a['sooner'], a['anone'], med(aleads), sum(v >= 60 for v in aleads), a['hu'], a['h8'], a['h15'], len(m8), med(m8), a['l2'] / 60, a['rec'] / 60))
        P('')
    table('1. EVERY PLACE-DAY FINISHED', R, keep=True)
    for night in sorted(set(r['night'] for r in R)): table('2. %s' % night, [r for r in R if r['night'] == night])
    P('3. MAIN VARIANT H1: EVERY STORM WHOSE FIRM WARNING CAME LATER THAN UNDER THE LIVE RULES')
    out.extend(notes or ['   none'])
    txt = '\n'.join(out) + '\n'
    open(os.path.join(HERE, 'results_summary.txt'), 'w').write(txt)
    return txt


if __name__ == '__main__':
    print(main())
