#!/usr/bin/env python3
"""faith.py - faithfulness check on the converted 10 Dec day: the virtual places Home, Midrand and Westonaria against
  (a) the alerts actually SENT live           review_2026-12-10/replay/sent_1210_<site>.txt
  (b) replay10 `std` (storms re-derived)      review_2026-12-10/replay/std_1210_<site>.txt     (and `rec` for reference)
  (c) the level the live engine recorded on each 5-min snapshot (snap.jsonl)
Matching as cmp_live.py of that audit: same title, nearest in time, within 5 / 7 min.  Window 12:40-17:01 as there.
Needs: out/faith_home (step 120), out/faith_sites (step 180), out/faith_s5 (step 300) made by nat_replay.py - see README."""
import sys, os, json, gzip, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import natlib as N
A = '/share/storm_audit/review_2026-12-10/replay'
TB = time.mktime((2026, 12, 10, 17, 1, 0, 0, 0, -1)); TA = time.mktime((2026, 12, 10, 12, 40, 0, 0, 0, -1))
def ref(mode, site):
    j = json.loads(open('%s/%s_1210_%s.txt' % (A, mode, site)).read().strip().splitlines()[-1])
    return [(time.mktime(time.strptime('2026 12 ' + a[0], '%Y %m %d %H:%M')), N.norm_title(a[1]), bool(a[2])) for a in j['alist']]
def mine(folder, site):
    for ln in open(os.path.join(HERE, 'out', folder, 'places.jsonl')):
        p = json.loads(ln)
        if p['name'] == site:
            rows = [json.loads(x) for x in gzip.open(os.path.join(HERE, 'out', folder, 'rows', site + '.jsonl.gz'), 'rt')]
            return [(e['t'], e['title'], e['siren']) for e in p['engine_log'] if e['sent'] and not e['rain'] and e['t'] <= TB], rows, p
    return None, None, None
def match(a, b, tol):
    used = set(); res = []
    for t, ti, s in a:
        c = sorted((abs(t2 - t), k) for k, (t2, ti2, s2) in enumerate(b) if k not in used and ti2 == ti)
        if c and c[0][0] <= tol * 60 + 59:
            used.add(c[0][1]); res.append((t, ti, s, b[c[0][1]]))
        else: res.append((t, ti, s, None))
    return res, [x for k, x in enumerate(b) if k not in used]
snap = {}
for x in open('/share/storm_cases/2026-12-10_1245/snap.jsonl'):
    try: r = json.loads(x)
    except Exception: continue
    if TA <= r['rec'] <= TB: snap.setdefault(r['site'], []).append((r.get('ts') or r['rec'], r['level']))
tot = {}
for site, folder in (('home', 'faith_home'), ('midrand', 'faith_sites'), ('westonaria', 'faith_sites')):
    sent = ref('sent', site); std = ref('std', site); rec = ref('rec', site)
    print('\n' + '=' * 110)
    print('%s   live sent %d (sirens %d) | replay10 std %d (%d) | replay10 rec %d (%d)' % (site.upper(), len(sent), sum(x[2] for x in sent), len(std), sum(x[2] for x in std), len(rec), sum(x[2] for x in rec)))
    for label, fold in (('national replay, live step', folder), ('national replay, 5-min step', 'faith_s5')):
        m, rows, p = mine(fold, site)
        if m is None: print('   (no result in out/%s)' % fold); continue
        lv = [(t, l) for t, l in snap.get(site, [])]; ag = n = 0
        for t, l in lv:
            r = min(rows, key=lambda r: abs(r['ts'] - t)) if rows else None
            if r and abs(r['ts'] - t) <= 200: n += 1; ag += r['level'] == l
        print('\n   %s (out/%s): %d alerts, %d sirens; engine runs %d; level equal to the live recording on %d of %d snapshots (%.0f %%); rule copy = engine alerts: %s' % (
            label, fold, len(m), sum(x[2] for x in m), p['runs'], ag, n, 100.0 * ag / max(1, n), p['copy_same_alerts']))
        for name, other in (('SENT live', sent), ('replay10 std', std)):
            for tol in (5, 7):
                res, extra = match(other, m, tol)
                k = sum(1 for r in res if r[3]); ks = sum(1 for r in res if r[3] and r[3][2] == r[2])
                e = tot.setdefault((label, name, tol), [0, 0, 0, 0]); e[0] += k; e[1] += len(other); e[2] += ks; e[3] += len(m)
                if tol == 7:
                    print('      against %s: %d of %d matched within 7 min (%d with the same siren flag)' % (name, k, len(other), ks))
                    for t, ti, s, b in res:
                        print('         %s %s  %-28s %-5s -> %s' % (name[:4], N.hm(t), ti, 'SIREN' if s else '', ('%s (%+d min)%s' % (N.hm(b[0]), round((b[0] - t) / 60), '' if b[2] == s else '  siren flag differs')) if b else 'NOT in the national replay'))
                    for t, ti, s in extra: print('         only in the national replay: %s  %-28s %s' % (N.hm(t), ti, 'SIREN' if s else ''))
    for tol in (5, 7):
        res, extra = match(sent, std, tol); e = tot.setdefault(('replay10 std', 'SENT live', tol), [0, 0, 0, 0]); e[0] += sum(1 for r in res if r[3]); e[1] += len(sent); e[2] += sum(1 for r in res if r[3] and r[3][2] == r[2]); e[3] += len(std)
        res, extra = match(sent, rec, tol); e = tot.setdefault(('replay10 rec', 'SENT live', tol), [0, 0, 0, 0]); e[0] += sum(1 for r in res if r[3]); e[1] += len(sent); e[2] += sum(1 for r in res if r[3] and r[3][2] == r[2]); e[3] += len(rec)
print('\n' + '=' * 110 + '\nTOTALS, three places')
for (label, name, tol), e in sorted(tot.items()):
    print('  %-28s against %-12s within %d min: %2d of %2d matched (%2d incl. siren flag); produced %d alerts' % (label, name, tol, e[0], e[1], e[2], e[3]))
