import calendar
#!/usr/bin/env python3
"""rsum.py - tables for the DRAFT R replays from results/*.json (whatever is finished).  Writes results_summary.txt and
results_summary.json in this folder.      nice -n 19 python3 rsum.py
Everything is "variant against the live rules replayed on the same recording".  Scoring = the audit's own
nat_score.score_place as called in the replay: strict card ("false") and two-tier card ("t2_false")."""
import sys, os, json, time, collections
os.environ['TZ'] = 'SAST-2'; time.tzset(); sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__)); RES = os.path.join(HERE, 'results')
hm = lambda t: time.strftime('%H:%M', time.localtime(t))
dhm = lambda t: time.strftime('%d %b %H:%M', time.localtime(t))
ORDER = ['base', 'R1', 'R2', 'R13', 'R123', 'R123k10', 'R123k20', 'R123m20', 'R123m45', 'R123x', 'R123s', 'R123g', 'P', 'R123P']
NAMES = {'base': 'live rules', 'R1': 'R1 no satellite-only Overhead', 'R2': 'R2 backup only', 'R13': 'R1+R3 level rule complete',
         'R123': 'R1+R2+R3 MAIN (15 km, 30 min)', 'R123k10': 'main at 10 km', 'R123k20': 'main at 20 km', 'R123m20': 'main at 20 min',
         'R123m45': 'main at 45 min', 'R123x': 'sens: main, radar cell does not hold', 'R123s': 'main, satellite lightning never holds', 'R123g': 'sens: GROUND STRIKES ALONE, no veto',
         'P': 'P parked second-storm rule (eta<=32)', 'R123P': 'main + P'}
MAIN = ('R1', 'R2', 'R13', 'R123'); SENS = ('R123k10', 'R123k20', 'R123m20', 'R123m45', 'R123x', 'R123s', 'R123g'); PARK = ('P', 'R123P')
med = lambda v: (sorted(v)[len(v) // 2] if v else None)


def vres(r, vn):
    if vn == 'base': return r['v']['base']
    x = r['v'].get(vn)
    if x is None: return None
    return r['v']['base'] if x.get('same') else x


def episodes(r):
    """real storms at the place: [first, last] ground strike within 8 km (40-min gaps, the audit's arrivals), with the last
    strike within 15 km of the same storm (chained on with gaps under 40 min) and the end of its tail (next storm / +4 h)."""
    gs = r['gs']; g8 = [t for t, d in gs if d <= 8]; ep = []
    lo = r.get('t_from') or 0
    for t in g8:
        if not ep or t - ep[-1][1] >= 2400: ep.append([t, t])
        ep[-1][1] = t
    out = []
    for k, (a0, a1) in enumerate(ep):
        if a1 < lo: continue
        l15 = a1
        for t, d in gs:
            if d <= 15 and t > l15 and t - l15 < 2400 and (k + 1 >= len(ep) or t < ep[k + 1][0]): l15 = t
        end = min(ep[k + 1][0] if k + 1 < len(ep) else 9e12, a1 + 4 * 3600)
        out.append(dict(a0=a0, l8=a1, l15=l15, end=end))
    return out


def drop_times(ser, ep, col, thr):
    """(first, final): minutes from the last strike within 8 km to the first run below thr / to the run after the last run
    at thr or more inside the storm's tail.  None = never at thr during this storm; ('>', m) = still at thr at the end."""
    was = [q for q in ser if ep['a0'] - 1800 <= q[0] <= ep['end'] and q[col] >= thr]
    if not was: return None, None
    tail = [q for q in ser if ep['l8'] <= q[0] <= ep['end']]
    if not tail: return None, None
    first = next((q[0] for q in tail if q[col] < thr and q[0] >= min(w[0] for w in was)), None)
    hi = [k for k, q in enumerate(tail) if q[col] >= thr]
    if not hi: final = tail[0][0]
    elif hi[-1] + 1 < len(tail): final = tail[hi[-1] + 1][0]
    else: final = ('>', tail[-1][0])
    return first, final


def per_job(r, vn):
    x = vres(r, vn); b = r['v']['base']
    if x is None: return None
    ser = x['ser']; bser = {q[0]: q for q in b['ser']}; gs = r['gs']; dend = r.get('look_ahead_to') or 9e12
    o = dict(counts=x['counts'], same=x is b)
    n_in = lambda t, sec, km: sum(1 for ts, d in gs if t < ts <= t + sec and d <= km)
    # ---- how long after the last ground strike ----
    o['eps'] = []
    for ep in episodes(r):
        e = dict(a0=ep['a0'], l8=ep['l8'], l15=ep['l15'])
        for nm, col, thr in (('lt4', 1, 4), ('lt3', 1, 3), ('lt2', 1, 2), ('rec', 2, 1)):
            f, fin = drop_times(ser, ep, col, thr)
            e[nm + '_first'] = None if f is None else round((f - ep['l8']) / 60)
            e[nm] = None if fin is None else ['>', round((fin[1] - ep['l8']) / 60)] if isinstance(fin, tuple) else round((fin - ep['l8']) / 60)
        ps = [a[0] for a in x['ea'] if a[1] == 'Storm has passed' and ep['l8'] < a[0] <= ep['end'] + 5400]
        e['passed'] = round((ps[0] - ep['l8']) / 60) if ps else None
        # protection while the storm was there: runs between the first and last strike within 8 km with level < 2 / backup off
        on = [q for q in ser if ep['a0'] <= q[0] <= ep['l8']]
        e['runs_in'] = len(on); e['lv_lt2_in'] = sum(1 for q in on if q[1] < 2); e['lv_lt4_in'] = sum(1 for q in on if q[1] < 4); e['rec0_in'] = sum(1 for q in on if not q[2])
        o['eps'].append(e)
    # ---- releases: runs where the variant lets go while the live rules still hold ----
    o['rel'] = []
    for nm, col, thr in (('level<2', 1, 2), ('left Overhead', 1, 4), ('backup off', 2, 1)):
        prev = False
        for k, q in enumerate(ser):
            bq = bser.get(q[0])
            cur = bool(bq and bq[col] >= thr and q[col] < thr)
            if cur and not prev:
                t = q[0]
                back = next((z[0] for z in ser[k + 1:] if z[0] <= t + 3600 and z[col] >= thr), None)
                new = [a for a in x['ea'] if t < a[0] <= t + 3600 and a[1] != 'Storm has passed' and a not in b['ea']]
                o['rel'].append(dict(kind=nm, t=t, g8_30=n_in(t, 1800, 8), g8_60=n_in(t, 3600, 8), g15_30=n_in(t, 1800, 15), g15_60=n_in(t, 3600, 15),
                                     cut=bool(t + 3600 > dend), back_min=None if back is None else round((back - t) / 60),
                                     new30=[a for a in new if a[0] <= t + 1800], new60=new,
                                     first8=next((round((ts - t) / 60) for ts, d in gs if ts > t and d <= 8 and ts <= t + 3600), None)))
            prev = cur
    # ---- alerts ----
    ea, ba = [tuple(a) for a in x['ea']], [tuple(a) for a in b['ea']]
    o['extra'] = [a for a in ea if a not in ba]; o['lost'] = [a for a in ba if a not in ea]
    o['leads'] = []
    for e1, e0 in zip(x['arrivals'], b['arrivals']):
        o['leads'].append(dict(arrive=e1['arrive'], a=[e0.get('first_alert_lead'), e1.get('first_alert_lead')], s=[e0.get('first_siren_lead'), e1.get('first_siren_lead')]))
    # backup switched on again within 60 min of going off (variant's own series)
    o['rec_flaps'] = sum(1 for k, q in enumerate(ser) if k and not ser[k - 1][2] and q[2] and any(z[2] for z in ser[max(0, k - 21):k - 1]))
    o['lv_flaps'] = sum(1 for k, q in enumerate(ser) if k and ser[k - 1][1] < 2 and q[1] >= 2 and any(z[1] >= 2 for z in ser[max(0, k - 21):k - 1]))
    return o


def worse(pair):
    a, b = pair
    return a is not None and (b is None or b < a)


def fmt_m(v):
    if v is None: return '   -'
    if isinstance(v, list): return '>%3d' % v[1]
    return '%4d' % v


def main():
    R = []
    for f in sorted(os.listdir(RES)) if os.path.isdir(RES) else []:
        if f.endswith('.json'):
            try:
                r_ = json.load(open(os.path.join(RES, f)))
                # 14 Dec fix: a night's replay starts 4.5 h before its window (warm-up) and the evening-before folder also holds that
                # afternoon's storm, so the storms of the day before were counted a second time: keep only the window itself
                if not r_.get('late'):
                    y_, m_, d_ = map(int, r_['night'].split('-')); t0_ = calendar.timegm((y_, m_, d_, 19, 0, 0)) - 86400
                    r_['gs'] = [g for g in r_['gs'] if g[0] >= t0_]
                    for x_ in r_['v'].values():
                        if x_.get('ser'): x_['ser'] = [q for q in x_['ser'] if q[0] >= t0_]
                R.append(r_)
            except Exception: pass
    jobs = json.load(open(os.path.join(HERE, 'jobs.json')))
    out = []; P = out.append; J = {}
    P('DRAFT R (ground-strike release) - REPLAY RESULTS      written %s      %d of %d jobs finished' % (time.strftime('%a %d %b %Y %H:%M'), len(R), len(jobs)))
    P('=' * 118)
    P('NOT LIVE.  Every figure = the draft engine replayed as coded on the recordings (3-minute steps, no weather station),')
    P('against the live rules replayed the same way.  MAIN settings (fixed on 13 Dec before any replay): R1+R2+R3, 15 km, 30 min,')
    P('satellite lightning 0.70 holds, radar cell holds.  The other rows are sensitivity and are NOT a menu to pick the best from.')
    P('Minutes are counted from the LAST GROUND STRIKE WITHIN 8 km of that storm.  ">" = still held when the recording stretch ended.')
    P('')
    M = {}
    for r in R:
        for vn in ORDER:
            o = per_job(r, vn)
            if o is not None: M[(r['id'], vn)] = o
    # ------------------------------------------------------------ key case
    for r in R:
        if r.get('grp') != 'home13eve': continue
        P('1. THE KEY CASE: HOME, SUN 13 DEC, 16:30-24:00   (%s)' % r['id'])
        g = r['gs']
        for km in (8, 15, 25):
            ts = [t for t, d in g if d <= km]
            P('   ground strikes within %2d km: %3d, first %s, last %s' % (km, len(ts), hm(ts[0]) if ts else '-', hm(ts[-1]) if ts else '-'))
        P('   %-40s %s' % ('', 'per storm: [last strike 8 km] below Overhead / below Severe / below Approaching / backup off / "passed"  (min after)'))
        for vn in ORDER:
            o = M.get((r['id'], vn))
            if o is None: continue
            s = '; '.join('[%s] %s /%s /%s /%s /%s' % (hm(e['l8']), fmt_m(e['lt4']), fmt_m(e['lt3']), fmt_m(e['lt2']), fmt_m(e['rec']), fmt_m(e['passed'])) for e in o['eps'])
            P('   %-40s %s%s' % (NAMES[vn][:40], s or 'no storm within 8 km', '   (= live rules, never acted)' if o['same'] and vn != 'base' else ''))
        P('   level changes (time level):')
        for vn in ORDER:
            x = vres(r, vn)
            if x is None or (vn != 'base' and x is r['v']['base']): continue
            P('     %-9s %s' % (vn, ' '.join('%s L%d' % (hm(t), l) for t, l in x['lv'] if t >= (r.get('t_from') or 0))))
            P('     %-9s alerts: %s' % ('', ' | '.join('%s %s%s' % (hm(a[0]), a[1], '*' if a[2] else '') for a in x['ea']) or 'none'))
        P('   (* = siren.)  Run by run:  python3 rshow.py %s 19:00 21:30 base R123' % r['id'])
        P('')
    # ------------------------------------------------------------ groups
    def table(title, rs, vns):
        P(title)
        if not rs: P('   nothing finished yet'); P(''); return
        P('   %d place-days.  Columns: alerts sent (without "passed") | false strict | false two-tier | sirens | false sirens | storms (arrivals) |' % len(rs))
        P('   first warning worse / first siren worse (storms) | alerts extra / lost against the live rules | "Storm has passed" sent')
        P('   %-38s %5s %5s %5s %5s %5s %5s  %7s %7s  %6s %5s  %6s' % ('', 'alrt', 'false', 'f-2t', 'siren', 'f-sir', 'storm', 'warn-', 'siren-', 'extra', 'lost', 'passed'))
        for vn in vns:
            rr = [r for r in rs if (r['id'], vn) in M]
            if not rr: continue
            c = collections.Counter(); wa = ws = ex = lo = 0
            for r in rr:
                o = M[(r['id'], vn)]
                for k in ('alerts', 'passed', 'false', 't2_false', 'sirens', 'false_sirens', 'arrivals'): c[k] += o['counts'].get(k, 0)
                wa += sum(worse(l['a']) for l in o['leads']); ws += sum(worse(l['s']) for l in o['leads']); ex += len(o['extra']); lo += len(o['lost'])
            P('   %-38s %5d %5d %5d %5d %5d %5d  %7d %7d  %6d %5d  %6d%s' % (NAMES[vn][:38], c['alerts'] - c['passed'], c['false'], c['t2_false'], c['sirens'], c['false_sirens'], c['arrivals'],
                                                                             wa, ws, ex, lo, c['passed'], '' if len(rr) == len(rs) else '   (%d place-days only)' % len(rr)))
        P('   Release timing, storms with a ground strike within 8 km (n = storms that reached that level; median minutes after the last')
        P('   strike within 8 km, in brackets after the last within 15 km; "held" = still on when the stretch ended)')
        P('   %-38s %-22s %-22s %-22s %-22s %-14s' % ('', 'below Overhead (4)', 'below Severe (3)', 'below Approaching (2)', 'backup off', '"passed" sent'))
        for vn in vns:
            rr = [r for r in rs if (r['id'], vn) in M]
            if not rr: continue
            cells = []
            for nm in ('lt4', 'lt3', 'lt2', 'rec', 'passed'):
                v8, v15, held = [], [], 0
                for r in rr:
                    for e in M[(r['id'], vn)]['eps']:
                        v = e[nm]
                        if v is None: continue
                        if isinstance(v, list): held += 1; v = v[1]
                        v8.append(v); v15.append(v - round((e['l15'] - e['l8']) / 60))
                cells.append('n%d med %s (%s)%s' % (len(v8), med(v8), med(v15), ' held %d' % held if held else '') if v8 else 'n0')
            P('   %-38s %-22s %-22s %-22s %-22s %-14s' % (NAMES[vn][:38], *cells))
        P('   Releases the live rules did not make (a "release" = a run where the variant lets go while the live rules still hold):')
        P('   n | PREMATURE = ground strike within 8 km in the next 30 / 60 min | within 15 km 30 / 60 | came back within 60 min |')
        P('   new alerts (sirens) in the next 30 / 60 min that the live rules did not send')
        for vn in vns:
            if vn == 'base': continue
            rr = [r for r in rs if (r['id'], vn) in M]
            if not rr: continue
            for kind in ('level<2', 'left Overhead', 'backup off'):
                rel = [q for r in rr for q in M[(r['id'], vn)]['rel'] if q['kind'] == kind]
                if not rel:
                    P('   %-38s %-14s none' % (NAMES[vn][:38], kind)); continue
                P('   %-38s %-14s n %3d | 8 km: %d / %d | 15 km: %d / %d | back: %d | new alerts %d (%d) / %d (%d)%s' % (
                    NAMES[vn][:38], kind, len(rel), sum(q['g8_30'] > 0 for q in rel), sum(q['g8_60'] > 0 for q in rel), sum(q['g15_30'] > 0 for q in rel), sum(q['g15_60'] > 0 for q in rel),
                    sum(q['back_min'] is not None for q in rel), sum(len(q['new30']) for q in rel), sum(a[2] for q in rel for a in q['new30']),
                    sum(len(q['new60']) for q in rel), sum(a[2] for q in rel for a in q['new60']), '  (%d too near the end of the recording to look 60 min ahead)' % sum(q['cut'] for q in rel) if any(q['cut'] for q in rel) else ''))
        P('   Protection lost DURING a storm (runs between its first and last strike within 8 km): level under 2 / not Overhead / backup off, of all such runs;')
        P('   and backup switched back on within an hour of going off (times)')
        for vn in vns:
            rr = [r for r in rs if (r['id'], vn) in M]
            if not rr: continue
            E = [e for r in rr for e in M[(r['id'], vn)]['eps']]
            P('   %-38s %d / %d / %d of %d runs in %d storms | backup on-off-on %d | level 2+ off-on %d' % (NAMES[vn][:38], sum(e['lv_lt2_in'] for e in E), sum(e['lv_lt4_in'] for e in E), sum(e['rec0_in'] for e in E),
                  sum(e['runs_in'] for e in E), len(E), sum(M[(r['id'], vn)]['rec_flaps'] for r in rr), sum(M[(r['id'], vn)]['lv_flaps'] for r in rr)))
        P('')
    sub = [r for r in R if r.get('grp') == 'sub']; rest = [r for r in R if r.get('grp') == 'rest']
    P('2. THE DECIDED SWITCHES   (compare each row with "live rules")')
    for night in ('2026-12-13', '2026-12-12', '2026-12-11'):
        table('2.%s  15-place subset, %s%s' % (night[-2:], night, ' (09:00-24:00)' if night.endswith('13') else ' (audit night: 21:00 the evening before to 21:00)'), [r for r in sub if r['night'] == night], ('base',) + MAIN + ('R123x', 'R123g'))
    table('2.all  15-place subset, the three days together', sub, ('base',) + MAIN + ('R123x', 'R123g'))
    table('2.rest  the other 25 places of the 40-place sample, three days (R2, MAIN and "radar does not hold" only)', rest, ('base', 'R2', 'R123', 'R123x'))
    table('2.every  all finished place-days', sub + rest, ('base', 'R2', 'R123', 'R123x'))
    P('3. SENSITIVITY (reported apart; replayed at Home and Midrand only)')
    hmj = [r for r in sub if r['name'] in ('home', 'midrand') and any(v in r['v'] for v in SENS)]
    table('3.  Home + Midrand, 11-13 Dec', hmj, ('base', 'R123') + SENS)
    P('4. THE PARKED SECOND-STORM RULE (10 Dec draft, "release needs eta <= 32 min"), alone and with MAIN')
    table('4.  15-place subset, three days', sub, ('base', 'R123') + PARK)
    # ------------------------------------------------------------ every premature case
    P('5. EVERY PREMATURE RELEASE (a ground strike within 8 km in the 60 min after a release the live rules did not make)')
    n = 0
    for r in R:
        for vn in ORDER[1:]:
            o = M.get((r['id'], vn))
            if not o or o['same']: continue
            for q in o['rel']:
                if q['g8_60'] > 0:
                    n += 1
                    P('   %-26s %-8s %-14s at %s: first strike within 8 km %s min later (%d in 30 min, %d in 60 min); %s; new alerts: %s' % (
                        r['id'], vn, q['kind'], hm(q['t']), q['first8'], q['g8_30'], q['g8_60'], 'held again after %d min' % q['back_min'] if q['back_min'] is not None else 'not held again within 60 min',
                        ', '.join('%s %s%s' % (hm(a[0]), a[1], '*' if a[2] else '') for a in q['new60']) or 'none'))
    if not n: P('   none in the finished jobs')
    P('')
    P('6. EVERY STORM, MAIN against the live rules  (minutes after its last strike within 8 km: below Overhead / below Approaching / backup off / "passed")')
    for r in R:
        o0, o1 = M.get((r['id'], 'base')), M.get((r['id'], 'R123'))
        if not o0 or not o1: continue
        for e0, e1 in zip(o0['eps'], o1['eps']):
            P('   %-26s storm %s-%s (last 15 km %s)  live %s /%s /%s /%s   MAIN %s /%s /%s /%s%s' % (r['id'], hm(e0['a0']), hm(e0['l8']), hm(e0['l15']),
              fmt_m(e0['lt4']), fmt_m(e0['lt2']), fmt_m(e0['rec']), fmt_m(e0['passed']), fmt_m(e1['lt4']), fmt_m(e1['lt2']), fmt_m(e1['rec']), fmt_m(e1['passed']), '   (same)' if o1['same'] else ''))
    P('')
    P('7. WHAT IS FINISHED')
    done = set(r['id'] for r in R)
    for st in sorted(set(j.get('step') for j in jobs)):
        js = [j for j in jobs if j.get('step') == st]
        P('   step %s: %d of %d jobs' % (st, sum(j['id'] in done for j in js), len(js)))
    P('   replay time so far: %.0f min of one process' % (sum(r.get('secs', 0) for r in R) / 60))
    txt = '\n'.join(out) + '\n'
    open(os.path.join(HERE, 'results_summary.txt'), 'w').write(txt)
    json.dump({'%s|%s' % k: v for k, v in M.items()}, open(os.path.join(HERE, 'results_summary.json'), 'w'), separators=(',', ':'))
    return txt


if __name__ == '__main__':
    try: os.nice(19)
    except Exception: pass
    print(main())
