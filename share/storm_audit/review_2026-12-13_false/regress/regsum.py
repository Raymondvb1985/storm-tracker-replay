#!/usr/bin/env python3
"""regsum.py - the REGRESSION TEST table: one engine file replayed as coded (3-minute steps) on every recorded storm day at the
sample places, compared with a reference run.  Reads results/*.json + run.json; writes results_summary.txt and runs/<tag>.json
(the compact figures of this run, kept for later comparisons).  Nothing live is touched."""
import os, sys, json, time, statistics as S
os.environ['TZ'] = 'SAST-2'; time.tzset()
HERE = os.path.dirname(os.path.abspath(__file__)); RES = os.path.join(HERE, 'results'); RUNS = os.path.join(HERE, 'runs')
med = lambda v: '%4.0f' % S.median(v) if v else '   -'
COLS = 'alerts false | sirens f.sir | storms no-alert med-lead >=30 | no-siren siren-lead | all-clear med >60 | lvl2+ h backup h'


def compact(r):
    x = r['v']['base']; c = x['counts']
    return dict(night=r['night'], alerts=c.get('alerts', 0) - c.get('passed', 0), false=c.get('false', 0), sirens=c.get('sirens', 0), fs=c.get('false_sirens', 0),
                arr=[[e['arrive'], e.get('first_alert_lead'), e.get('first_siren_lead'), sum(1 for t_, k_ in (r.get('gs') or []) if e['t0'] <= t_ <= e['t0'] + 1800 and k_ <= 8)] for e in x['arrivals'] if not e.get('cont')], cont=sum(1 for e in x['arrivals'] if e.get('cont')), clear=c.get('clear_min', []),
                l2=sum(1 for q in x['ser'] if q[1] >= 2) * 3, rec=sum(1 for q in x['ser'] if q[2]) * 3, ea=[[q[0], q[1], q[2]] for q in x['ea']], crashes=r.get('crashes', 0))


def tot(P):
    a = dict(alerts=0, false=0, sirens=0, fs=0, arr=0, none=0, nosir=0, l2=0, rec=0); leads = []; sl = []; cl = []
    for p in P:
        for k in ('alerts', 'false', 'sirens', 'fs', 'l2', 'rec'): a[k] += p[k]
        cl += p['clear']
        for _, l, s in [q[:3] for q in p['arr']]:
            a['arr'] += 1
            if l is None or l < 0: a['none'] += 1
            else: leads.append(l)
            if s is None or s < 0: a['nosir'] += 1
            else: sl.append(s)
    return '%6d %5d | %6d %5d | %6d %8d %8s %4d | %8d %10s | %13s %3d | %7.1f %8.1f' % (a['alerts'], a['false'], a['sirens'], a['fs'], a['arr'], a['none'], med(leads),
            sum(v >= 30 for v in leads), a['nosir'], med(sl), med(cl), sum(v > 60 for v in cl), a['l2'] / 60, a['rec'] / 60)


def tot2(P):
    """2026-12-15 (user): storms of 2 or more ground strikes within 8 km in the half hour from the arrival, apart from single stray strikes"""
    A = [q for p in P for q in p['arr']]
    if not A or any(len(q) < 4 for q in A): return 'not kept for this run'
    big = [q for q in A if q[3] >= 2]; one = [q for q in A if q[3] < 2]; un = lambda Q: sum(1 for q in Q if q[1] is None or q[1] < 0); ld = [q[1] for q in big if q[1] is not None and q[1] >= 0]
    return '%d storms, %d with no alert, median lead %s min, %d warned 30+ min ahead   |   single strike: %d arrivals, %d with no alert' % (len(big), un(big), med(ld), sum(v >= 30 for v in ld), len(one), un(one))


def main():
    run = json.load(open(os.path.join(HERE, 'run.json'))); njobs = len(json.load(open(os.path.join(HERE, 'jobs.json'))))
    P = {}
    for f in sorted(os.listdir(RES)):
        if f.endswith('.json'):
            try: P[f[:-5]] = compact(json.load(open(os.path.join(RES, f))))
            except Exception: pass
    os.makedirs(RUNS, exist_ok=True)
    if len(P) == njobs: json.dump(dict(run, places=P, finished=time.strftime('%Y-%m-%d %H:%M:%S')), open(os.path.join(RUNS, run['tag'] + '.json'), 'w'), separators=(',', ':'))
    ref = None; rt = run.get('ref')
    cands = sorted(f for f in os.listdir(RUNS) if f.endswith('.json') and f[:-5] != run['tag'])
    if rt and rt + '.json' in cands: ref = json.load(open(os.path.join(RUNS, rt + '.json')))
    elif cands: ref = json.load(open(os.path.join(RUNS, cands[-1])))
    out = []; W = out.append
    W('REGRESSION TEST      written %s      %d of %d place-days finished' % (time.strftime('%a %d %b %Y %H:%M'), len(P), njobs))
    W('=' * 150)
    W('this run : %s   engine %s   (%s)' % (run['tag'], run['md5'][:8], run.get('note') or run.get('source')))
    W('reference: %s' % ('%s   engine %s   (%s)' % (ref['tag'], ref['md5'][:8], ref.get('note') or ref.get('source')) if ref else 'none yet (this run becomes the first reference)'))
    W('crashes in this run: %d' % sum(p['crashes'] for p in P.values()))
    W('')
    nights = sorted(set(p['night'] for p in P.values()))
    for title, sel in [('ALL DAYS', None)] + [(n, n) for n in nights]:
        ids = [i for i, p in P.items() if sel is None or p['night'] == sel]
        W('%s   (%d place-days)' % (title, len(ids)))
        W('%-12s| %s' % ('', COLS)); W('-' * 150)
        W('%-12s| %s' % ('this run', tot([P[i] for i in ids])))
        if ref:
            common = [i for i in ids if i in ref['places']]
            if len(common) != len(ids): W('%-12s| %s   (the %d place-days both runs have)' % ('this run', tot([P[i] for i in common]), len(common)))
            W('%-12s| %s' % ('reference', tot([ref['places'][i] for i in common])))
        W('   storms of 2+ strikes   this run : %s' % tot2([P[i] for i in ids]))
        if ref: W('   storms of 2+ strikes   reference: %s' % tot2([ref['places'][i] for i in ids if i in ref['places']]))
        W('')
    if ref:
        dif = [i for i in sorted(P) if i in ref['places'] and P[i]['ea'] != ref['places'][i]['ea']]
        W('PLACE-DAYS WHOSE ALERTS OR SIRENS DIFFER FROM THE REFERENCE: %d of %d' % (len(dif), sum(1 for i in P if i in ref['places'])))
        for i in dif[:60]:
            a, b = P[i], ref['places'][i]
            W('   %-28s alerts %d -> %d, false %d -> %d, sirens %d -> %d, false sirens %d -> %d; storms (lead/siren lead): %s -> %s' % (
                i, b['alerts'], a['alerts'], b['false'], a['false'], b['sirens'], a['sirens'], b['fs'], a['fs'],
                ' '.join('%s/%s' % (q[1], q[2]) for q in b['arr']) or '-', ' '.join('%s/%s' % (q[1], q[2]) for q in a['arr']) or '-'))
        worse = []
        for i in sorted(P):
            if i not in ref['places']: continue
            for q, q0 in zip(P[i]['arr'], ref['places'][i]['arr']):
                l, l0 = q[1], q0[1]
                if l0 is not None and l0 >= 0 and (l is None or l < 0): worse.append('   %-28s storm %s: alert %s min before -> NONE' % (i, q[0], l0))
                elif l0 is not None and l is not None and l < l0 - 10: worse.append('   %-28s storm %s: first alert %s -> %s min before' % (i, q[0], l0, l))
        W(''); W('STORMS WARNED LATER (more than 10 min) OR NOT AT ALL, AGAINST THE REFERENCE: %d' % len(worse)); out.extend(worse or ['   none'])
    txt = '\n'.join(out) + '\n'
    open(os.path.join(HERE, 'results_summary.txt'), 'w').write(txt)
    return txt


if __name__ == '__main__':
    print(main())
