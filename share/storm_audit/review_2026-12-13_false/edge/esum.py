#!/usr/bin/env python3
"""esum.py - tables for the DRAFT E replays from results/*.json and rows/ (whatever is finished).  Writes results_summary.txt
and results_summary.json in this folder.   nice -n 19 python3 esum.py [--no-score2]
strict = the audit's scorer as called in the replay (nat_score.score_place); two-tier = ../scoring/score2.py (imported, its
caches kept in ./score2_cache)."""
import sys, os, json, gzip, time, collections, traceback
os.environ['TZ'] = 'SAST-2'; time.tzset(); sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__)); RES = os.path.join(HERE, 'results')
hm = lambda t: time.strftime('%H:%M', time.localtime(t))
VS = ('E1', 'E2', 'E12')          # replayed at every place done
VX = ('E3',)                      # replayed at some places only: own block, own base row
NAMES = {'base': 'live rules', 'E1': 'radar must agree', 'E2': 'bearing must hold (15 deg)', 'E12': 'E1 + E2', 'E3': "storm's own lightning must close",
         'E3s': 'E3, strict', 'E2k10': 'E2 at 10 deg', 'E2k20': 'E2 at 20 deg'}


def vres(r, vn):
    x = r['v'].get(vn)
    if x is None: return None
    if x.get('alias'): return vres(r, x['alias'])
    return r['v']['base'] if x.get('same') else x


def vfile(r, vn):
    x = r['v'].get(vn)
    if x is None: return None
    if x.get('alias'): return vfile(r, x['alias'])
    return 'base' if x.get('same') else vn


def rows(r, vn):
    tag = r['id'].split('__', 1)[1]
    def rd(v):
        with gzip.open(os.path.join(HERE, 'rows', r['night'], '%s_%s.jsonl.gz' % ((r.get('rowtag') or {}).get(v, tag), v)), 'rt') as g: return [json.loads(l) for l in g]
    b = rd('base'); f = vfile(r, vn)
    if f == 'base': return b, b
    x = rd(f)
    return b, ([q for q in b if q['ts'] < x[0]['ts']] + x) if x else b


def path_of(q):
    if q.get('overhead'): return 'lightning overhead'
    t = (q.get('tracked') or [None])[0]
    if t:
        if t.get('fromCore'): return 'cloud-top storm'
        if t.get('fromEdge'): return 'edge take-up'
        if t.get('eta_held'): return 'held arrival time (%s)' % t.get('kind')
        return {'hit': 'movement test HIT', 'near': 'movement test NEAR MISS', 'now': 'storm over the place'}.get(t.get('kind'), str(t.get('kind')))
    s = q.get('saws') or {}
    if s.get('over_now') or s.get('hit30'): return 'radar-cell rule'
    return 'other'


def med(v):
    v = sorted(v); return None if not v else v[len(v) // 2] if len(v) % 2 else int(round((v[len(v) // 2 - 1] + v[len(v) // 2]) / 2.0))


def followup(r, vn):
    """what happened after the switch refused a take-up at this place: (episodes, removed alerts, new alerts)"""
    b, x = rows(r, vn)
    bl = {q['ts']: q for q in b}
    eps = []; cur = None
    for i, q in enumerate(x):
        ref = [e for e in (q.get('elog') or []) if e.get('refused')]
        if not ref: continue
        if cur and q['ts'] - cur['last'] <= 400:
            cur['last'] = q['ts']; cur['n'] += 1; cur['base2'] = cur['base2'] or ((bl.get(q['ts']) or {}).get('level') or 0) >= 2; continue
        cur = dict(t=q['ts'], last=q['ts'], n=1, i=i, km=ref[0].get('km'), base2=((bl.get(q['ts']) or {}).get('level') or 0) >= 2, lv0=q.get('level') or 0)
        eps.append(cur)
    for e in eps:
        q0 = x[e['i']]
        if e['lv0'] >= 2: e['next'] = 0; e['path'] = path_of(q0); continue
        e['next'] = None; e['path'] = None
        for q in x[e['i'] + 1:]:
            if q['ts'] - e['t'] > 5400: break
            if (q.get('level') or 0) >= 2: e['next'] = int(round((q['ts'] - e['t']) / 60.0)); e['path'] = path_of(q); break
    # alerts
    def al(rr): return [(e['t'], e['title'], int(bool(e['siren'])), q) for q in rr for e in (q.get('log') or []) if e['sent'] and not e['rain'] and e['title'] != 'Storm has passed']
    B, X = al(b), al(x)
    verdict = {}
    for a in r['v']['base']['alerts']: verdict[(a[0], a[1])] = a[3]
    usedx = set(); removed = []
    for tb, ti, si, qb in B:
        k = next((j for j, (tx, tj, sj, qx) in enumerate(X) if j not in usedx and tj == ti and sj == si and abs(tx - tb) <= 360), None)
        if k is None: removed.append([tb, ti, si, verdict.get((hm(tb), ti), 'not counted'), path_of(qb), (qb.get('tracked') or [{}])[0].get('km')])
        else: usedx.add(k)
    new = [[tx, tj, sj, path_of(qx)] for j, (tx, tj, sj, qx) in enumerate(X) if j not in usedx]
    for a in removed:
        nx = [n for n in new if -60 <= n[0] - a[0] <= 3600]
        a.append(None if not nx else [int(round((nx[0][0] - a[0]) / 60.0)), nx[0][1], nx[0][2], nx[0][3]])
    return eps, removed, new


def main():
    jobs = json.load(open(os.path.join(HERE, 'jobs.json')))
    R = collections.OrderedDict()
    for j in jobs:
        p = os.path.join(RES, j['id'] + '.json')
        if os.path.exists(p): R[j['id']] = json.load(open(p))
    for k in [k for k in R if k.count('__') == 2]:          # a later job that adds variants to a place already done (id <night>__<place>__<variant>)
        x = R.pop(k); m = R.get(k.rsplit('__', 1)[0])
        if m and m['v']['base']['ea'] == x['v']['base']['ea']:
            for vn, xx in x['v'].items():
                if vn != 'base' and vn not in m['v']:
                    m['v'][vn] = xx; m.setdefault('rowtag', {})[vn] = k.split('__', 1)[1]
    std = [r for r in R.values() if not (r.get('sample') or {}).get('special') and all(v in r['v'] for v in VS)]
    nights = sorted(set(r['night'] for r in std))
    scopes = collections.OrderedDict()
    scopes['sub'] = [r for r in std if (r.get('sample') or {}).get('sub')]
    if any(not (r.get('sample') or {}).get('sub') for r in std): scopes['all'] = std
    scopes['e3'] = [r for r in std if all(v in r['v'] for v in VX)]
    VOF = lambda sc: (('base',) + VX) if sc == 'e3' else (('base',) + VS)
    T = []; out = dict(written=time.strftime('%Y-%m-%d %H:%M:%S'), results=len(R), jobs=len(jobs))
    T.append('DRAFT E REPLAYS - RESULTS          written %s by esum.py' % out['written'])
    T.append('=' * 150)
    T.append('Nothing here is live.  Engine copy engine_E/storm_tracker.py; switches: ' + ' | '.join('%s = %s' % (k, NAMES[k]) for k in ('base',) + VS + VX))
    T.append('%d of %d place-nights of the job list have a result.  Replay step 180 s (as the nightly audit).' % (len(R), len(jobs)))
    # --- base equals the morning's base?
    same = diff = 0; dl = []
    for r in std:
        p = os.path.join(HERE, '..', 'drafts', 'results', r['id'] + '.json')
        if os.path.exists(p):
            if json.load(open(p))['v']['base']['ea'] == r['v']['base']['ea']: same += 1
            else: diff += 1; dl.append(r['id'])
    T.append('Check: the live-rules replay made here gives the same alerts as this morning\'s (drafts/results) at %d of %d place-nights%s.' % (same, same + diff, (' DIFFERENT: %s' % dl) if dl else ''))
    out['base_equals_morning'] = dict(same=same, different=dl)
    # --- alerts files + strict
    S2 = {}
    files = {}
    for sc, mem in scopes.items():
        for n in nights:
            for vn in VOF(sc):
                fn = os.path.join(HERE, 'alerts_%s_%s_%s.jsonl' % (vn, sc, n))
                with open(fn, 'w') as f:
                    for r in mem:
                        if r['night'] != n: continue
                        x = vres(r, vn); f.write(json.dumps(dict(name=r['name'], lat=r['lat'], lon=r['lon'], alerts=x['ea'], lv=x['lv']), separators=(',', ':')) + '\n')
                files[(sc, n, vn)] = fn
    s2_err = None
    if '--no-score2' not in sys.argv:
        try:
            sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'scoring'))
            import score2
            cdir = os.path.join(HERE, 'score2_cache'); os.makedirs(cdir, exist_ok=True)
            for f in os.listdir(os.path.join(HERE, 'cache')):
                if f.startswith('li2_') and not os.path.exists(os.path.join(cdir, f)):
                    try: os.symlink(os.path.realpath(os.path.join(HERE, 'cache', f)), os.path.join(cdir, f))
                    except OSError: pass
            score2.CACHE = cdir; score2.N.CACHE = cdir
            for k, fn in files.items():
                o = score2.run_alerts(fn, k[1], False, False, False, False)
                S2[k] = {kk: o[kk] for kk in ('strict', 'two_tier', 'places', 'lead_level_source')}
        except Exception as e:
            s2_err = '%r | %s' % (e, traceback.format_exc()[-600:])
    out['score2_error'] = s2_err
    def strict(mem, n, vn):
        c = collections.Counter(); leads = []
        for r in mem:
            if r['night'] != n: continue
            x = vres(r, vn); k = x['counts']
            for key in ('alerts', 'sirens', 'false', 'false_sirens', 'duplicate', 'passed', 'arrivals', 'arr_full', 'early60', 'conf30', 'sirened'): c[key] += k.get(key, 0)
            c['places'] += 1
            for e in x['arrivals']:
                l = e['first_alert_lead']
                c['ge60' if (l is not None and l >= 60) else 'ge30' if (l is not None and l >= 30) else 'lt30' if (l is not None and l >= 0) else 'unwarned'] += 1
                if l is not None and l >= 0: leads.append(l)
        return c, leads
    table = []
    for sc, mem in scopes.items():
        for ns in [(n,) for n in nights] + ([tuple(nights)] if len(nights) > 1 else []):
            T.append('')
            T.append('%s - NIGHT%s %s   (%d place-nights)' % ({'sub': '15-PLACE SUBSET (places done)', 'all': 'ALL PLACES DONE SO FAR', 'e3': 'PLACES WHERE E3 WAS REPLAYED (compare E3 only with this base row)'}[sc], 'S' if len(ns) > 1 else '', ' + '.join(ns), sum(1 for r in mem if r['night'] in ns)))
            T.append('variant  what                               | alerts  false  false | f.siren f.siren |  dup | arriv  >=60  >=30   <30 unwarned med lead | conf30 sirened')
            T.append('                                            |        strict 2-tier |  strict  2-tier |      |                                      min |')
            T.append('-' * 140)
            for vn in VOF(sc):
                c = collections.Counter(); leads = []
                for n in ns:
                    cc, ll = strict(mem, n, vn); c.update(cc); leads += ll
                t2 = None
                if all((sc, n, vn) in S2 for n in ns):
                    t2 = dict(false=sum(S2[(sc, n, vn)]['two_tier']['false'] for n in ns), fs=sum(S2[(sc, n, vn)]['two_tier']['false_sirens'] for n in ns), chk=sum(S2[(sc, n, vn)]['strict']['false'] for n in ns))
                row = dict(scope=sc, nights=list(ns), variant=vn, places=c['places'], alerts=c['alerts'] - c['passed'], false_strict=c['false'], false_two_tier=t2 and t2['false'], false_sirens_strict=c['false_sirens'],
                           false_sirens_two_tier=t2 and t2['fs'], score2_strict_check=t2 and t2['chk'], dup=c['duplicate'], arrivals=c['arrivals'], ge60=c['ge60'], ge30=c['ge60'] + c['ge30'], lt30=c['lt30'], unwarned=c['unwarned'],
                           median_lead=med(leads), conf30=c['conf30'], sirened=c['sirened'])
                table.append(row)
                f = lambda v: '-' if v is None else str(v)
                T.append('%-8s %-34s | %6d %6d %6s | %7d %7s | %4d | %5d %5d %5d %5d %8d %8s | %6d %6d' % (vn, NAMES[vn], row['alerts'], row['false_strict'], f(row['false_two_tier']), row['false_sirens_strict'], f(row['false_sirens_two_tier']),
                         row['dup'], row['arrivals'], row['ge60'], row['ge30'], row['lt30'], row['unwarned'], f(row['median_lead']), row['conf30'], row['sirened']))
    out['table'] = table
    if s2_err: T.append('second scorecard FAILED: %s' % s2_err)
    # --- arrivals
    T.append(''); T.append('REAL ARRIVALS WHOSE WARNING CHANGED  (first warning / first siren, minutes before the strike; conf30 = confirmed 30-min warning)')
    ch = []
    for r in std:
        for vn in VS + VX:
            if vn not in r['v']: continue
            for eb, ex in zip(r['v']['base']['arrivals'], vres(r, vn)['arrivals']):
                if (eb['first_alert_lead'], eb.get('first_siren_lead'), eb['confirmed30'], eb['early60']) != (ex['first_alert_lead'], ex.get('first_siren_lead'), ex['confirmed30'], ex['early60']):
                    ch.append(dict(variant=vn, night=r['night'], place=r['name'], sub=(r.get('sample') or {}).get('sub'), arrive=eb['arrive'], lead=[eb['first_alert_lead'], ex['first_alert_lead']], siren=[eb.get('first_siren_lead'), ex.get('first_siren_lead')],
                                   conf30=[eb['confirmed30'], ex['confirmed30']], pre_before=eb.get('pre'), pre_after=ex.get('pre')))
    out['arrivals_changed'] = ch
    na = sum(len(r['v']['base']['arrivals']) for r in std)
    if not ch: T.append('  none: all %d arrivals keep their first warning, first siren and confirmed warning under every switch.' % na)
    for c in ch:
        T.append('  %-4s %s %-12s strike %s: first warning %s -> %s min, first siren %s -> %s min, confirmed-30 %s -> %s' % (c['variant'], c['night'], c['place'], c['arrive'], c['lead'][0], c['lead'][1], c['siren'][0], c['siren'][1], c['conf30'][0], c['conf30'][1]))
        T.append('         before: ' + ' | '.join('%s %s%s' % (a[0], a[1], '*' if a[2] else '') for a in c['pre_before'] or []))
        T.append('         after : ' + ' | '.join('%s %s%s' % (a[0], a[1], '*' if a[2] else '') for a in c['pre_after'] or []))
    T.append('  (%d arrivals in the place-nights done; * = siren)' % na)
    # --- bites and what follows
    T.append(''); T.append('HOW OFTEN EACH SWITCH BITES, AND WHAT HAPPENS NEXT   (all place-nights done, incl. Home today)')
    tk = sum(r.get('n_takeup', 0) for r in R.values())
    nb = collections.Counter()
    for r in R.values():
        for k, v in (r.get('n_bite') or {}).items(): nb[k] += v
    T.append('  Live rules: the take-up made a forecast miss a HIT on %d engine runs (%d place-nights).  Runs on which a switch would have refused it:' % (tk, len(R)))
    T.append('     ' + '   '.join('%s %d' % (k, nb[k]) for k in ('E1', 'E2@10', 'E2@15', 'E2@20', 'E3', 'E3s')) + '      (E2@n = bearing swung more than n degrees)')
    fu = {}
    for vn in VS + VX + ('E3s', 'E2k10', 'E2k20'):
        E = []; RM = []; NW = []
        for r in R.values():
            if vn not in r['v']: continue
            try: eps, rem, new = followup(r, vn)
            except Exception as e:
                T.append('  (follow-up failed for %s %s: %r)' % (r['id'], vn, e)); continue
            for e in eps: e['id'] = r['id']
            for a in rem: a.append(r['id'])
            for a in new: a.append(r['id'])
            E += eps; RM += rem; NW += new
        fu[vn] = dict(episodes=E, removed=RM, new=NW)
        if not E and not RM and not NW: continue
        npl = sum(1 for r in R.values() if vn in r['v'])
        T.append('  %s (%s; replayed at %d place-nights)' % (vn, NAMES[vn], npl))
        held = [e for e in E if e['lv0'] < 2]
        T.append('    refused take-ups: %d runs in %d stretches.  In %d stretches the level was 2+ anyway on that run (another path already had the storm): %s' % (
            sum(e['n'] for e in E), len(E), len(E) - len(held), dict(collections.Counter(e['path'] for e in E if e['lv0'] >= 2))))
        back = [e for e in held if e['next'] is not None]
        T.append('    in %d stretches the level stayed below 2 at the refusal: in %d of them level 2+ came back within 90 min (after %s min; middle %s min) via %s; in %d it never came.' % (
            len(held), len(back), sorted(e['next'] for e in back), med([e['next'] for e in back]), dict(collections.Counter(e['path'] for e in back)), len(held) - len(back)))
        vc = collections.Counter(a[3].split('/')[0] for a in RM)
        rr = [a for a in RM if a[6]]
        T.append('    alerts of the live rules that are NOT sent: %d (audit verdicts: %s); %d of them are followed within 60 min by a NEW alert (after %s min).  New alerts in all: %d.' % (
            len(RM), dict(vc), len(rr), sorted(a[6][0] for a in rr), len(NW)))
        for a in RM:
            T.append('      - %-22s %s %s%s [%s; rested on: %s%s]%s' % (a[7].replace('2026-12-', ''), hm(a[0]), a[1], '*' if a[2] else '', a[3], a[4], (', %s km' % a[5]) if a[5] is not None else '',
                     '' if not a[6] else '  -> %+d min: %s%s (%s)' % (a[6][0], a[6][1], '*' if a[6][2] else '', a[6][3])))
        for a in NW:
            T.append('      + %-22s %s %s%s (%s)' % (a[4].replace('2026-12-', ''), hm(a[0]), a[1], '*' if a[2] else '', a[3]))
    out['followup'] = fu
    # --- take-up log: bearing swing and radar at every take-up of the live rules
    T.append(''); T.append('EVERY TAKE-UP OF THE LIVE RULES (shadow log): radar and bearing at that moment')
    el = []
    for r in R.values():
        try: b, _ = rows(r, 'base')
        except Exception: continue
        for q in b:
            for e in q.get('elog') or []: el.append(dict(e, id=r['id'], ts=q['ts'], level=q.get('level')))
    out['takeups'] = el
    if el:
        rad = collections.Counter('no radar data' if not e['saws'] else 'radar stale' if e['saws'].get('stale') else 'radar: a cell over/heading here' if (e['saws'].get('over_now') or e['saws'].get('hit30') or e['saws'].get('hit60')) else 'radar fresh, NO cell heading here' for e in el)
        T.append('  %d take-up runs.  Radar: %s' % (len(el), dict(rad)))
        nocell = sum(1 for e in el if e['saws'] and not e['saws'].get('stale') and not (e['saws'].get('over_now') or e['saws'].get('hit30') or e['saws'].get('hit60')) and (e['saws'].get('nearest_km') is None or e['saws']['nearest_km'] > (e.get('km') or 0) + 30))
        T.append('  of the "fresh, no cell heading here" runs, %d had NO radar cell at all within 30 km of the lightning patch\'s distance (radar may simply not see that storm).' % nocell)
        sw = [e['sw_own'] if e['sw_own'] is not None else e['sw_sec'] for e in el]
        T.append('  Bearing swing (deg) used by E2: from the patch\'s own history %d, from the compass sectors %d, none %d.  Spread: <=5: %d | 5-10: %d | 10-15: %d | 15-20: %d | 20-30: %d | >30: %d' % (
            sum(1 for e in el if e['sw_own'] is not None), sum(1 for e in el if e['sw_own'] is None and e['sw_sec'] is not None), sum(1 for s in sw if s is None),
            sum(1 for s in sw if s is not None and s <= 5), sum(1 for s in sw if s is not None and 5 < s <= 10), sum(1 for s in sw if s is not None and 10 < s <= 15),
            sum(1 for s in sw if s is not None and 15 < s <= 20), sum(1 for s in sw if s is not None and 20 < s <= 30), sum(1 for s in sw if s is not None and s > 30)))
    open(os.path.join(HERE, 'results_summary.txt'), 'w').write('\n'.join(T) + '\n')
    json.dump(out, open(os.path.join(HERE, 'results_summary.json'), 'w'), indent=1, default=str)
    return out


if __name__ == '__main__':
    try: os.nice(19)
    except Exception: pass
    main(); print(open(os.path.join(HERE, 'results_summary.txt')).read())
