#!/usr/bin/env python3
"""edrv.py - replay the DRAFT E engine copy (engine_E/storm_tracker.py) at single places, AS CODED, for the variants
   base, E1, E2 (15 deg), E12 (= E1+E2), E3, E3s, E2k10, E2k20   and score each with the audit's own scorer.
Adapted from ../drafts/drv.py (same loop, window, scoring call = nightly/nightly.py do_place; step 180 s).

   nice -n 19 python3 edrv.py test <night> <name> <lat> <lon> <from HH:MM> <to HH:MM> [variants]     the self-checks
   (jobs are run by equeue.py, one process, one after the other)

SHORT CUT (as in drv.py): the night is replayed once in shadow mode "SE" (= the live engine; the engine only NOTES on
which runs a switch would have refused a take-up).  A variant is replayed from a copy of the sandbox taken before the
first run on which one of its switches bit.  The E switches keep no memory of their own, so up to that run the variant
and the live engine are the same thing.  A switch that never bit = the live engine there (same=True).
E12: when E2 never bites anywhere along E1's own replay, E1+E2 is E1 run for run (and the other way round), so the
E12 replay is skipped and marked alias.  (`test` checks short cut and alias against full replays.)
Writes only under this folder.  No network."""
import sys, os, json, gzip, time, math, bisect, collections, calendar
os.environ['TZ'] = 'SAST-2'; time.tzset(); sys.dont_write_bytecode = True
os.environ.pop('STORM_DRAFT', None); os.environ.pop('STORM_E2_DEG', None)
HERE = os.path.dirname(os.path.abspath(__file__))
REP = '/share/storm_audit/national/replay'
sys.path.insert(0, REP); sys.path.insert(0, os.path.join(REP, 'engine')); sys.path.insert(0, '/share/storm_audit/national/regions')
import natlib as N
import nat_score as S
N.CACHE = os.path.join(HERE, 'cache'); N.no_network()
ENG = os.path.join(HERE, 'engine_E', 'storm_tracker.py')
FROZEN = os.path.join(HERE, '..', 'engine', 'storm_tracker.py')
#            name      switches        E2 deg  bite keys that mark its first difference
VARIANTS = collections.OrderedDict([
    ('E1',    (('E1',),        15.0, ('E1',))),
    ('E2',    (('E2',),        15.0, ('E2@15',))),
    ('E12',   (('E1', 'E2'),   15.0, ('E1', 'E2@15'))),
    ('E3',    (('E3',),        15.0, ('E3',))),
    ('E3s',   (('E3s',),       15.0, ('E3s',))),
    ('E2k10', (('E2',),        10.0, ('E2@10',))),
    ('E2k20', (('E2',),        20.0, ('E2@20',)))])
KEYS = ('E1', 'E2@10', 'E2@15', 'E2@20', 'E3', 'E3s')
hm = lambda t: time.strftime('%H:%M', time.localtime(t))
BEAT = [None]


def window(night):
    p = '/share/storm_audit/national/nightly/%s/state.json' % night
    if os.path.exists(p): return json.load(open(p))
    y, m, d = map(int, night.split('-')); W1 = calendar.timegm((y, m, d, 19, 0, 0))      # a night the audit has not done yet (today): its formula
    prev = time.strftime('%Y-%m-%d', time.gmtime(W1 - 86400))
    return dict(night=night, W1=W1, W0=W1 - 86400, A0=W1 - 93600, A1=W1 - 7200, RS=W1 - 102600,
                folders=['/share/storm_national/days/%s' % prev, '/share/storm_national/days/%s' % night], made_here=True)


class Near:      # nightly.Near
    def __init__(self, strikes, a, b):
        self.c = collections.defaultdict(list)
        for ts, la, lo in strikes:
            if a <= ts <= b: self.c[(int(math.floor(la * 2)), int(math.floor(lo * 2)))].append((ts, la, lo))
    def times(self, la, lo, r=150.0):
        kx = 111.32 * math.cos(math.radians(la)); out = []
        for i in range(int(math.floor((la - r / 110.57) * 2)), int(math.floor((la + r / 110.57) * 2)) + 1):
            for j in range(int(math.floor((lo - r / kx) * 2)), int(math.floor((lo + r / kx) * 2)) + 1):
                for ts, a, o in self.c.get((i, j), ()):
                    if math.hypot((a - la) * 110.57, (o - lo) * kx) <= r: out.append(ts)
        out.sort(); return out


def slim(full, st, t, nl, bite, elog):
    L = full.get('lightning') or {}; sw = full.get('saws') or None
    kt = ('id', 'km', 'compass', 'kind', 'eta_min', 'cpa_km', 'max', 'strength', 'area_km2', 'fromEdge', 'fromCore', 'stalled', 'eta_held', 'eta_how',
          'edge_rate_kmh', 'edge_now_km', 'edge_was_km', 'why', 'verdict')
    return dict(ts=int(t), hm=hm(t), level=full.get('level'), nk=L.get('nearest_km'), eta_now=L.get('eta_now_min'), overhead=bool(L.get('overhead_now')),
                tracked=[{k: c[k] for k in kt if c.get(k) is not None} for c in L.get('tracked') or []],
                passing=[{k: c[k] for k in ('km', 'compass', 'why', 'edge_rate_kmh', 'max') if c.get(k) is not None} for c in (L.get('passing') or [])[:4]],
                mv=[L.get('speed_kmh'), L.get('heading'), L.get('motion_src')],
                saws={k: sw.get(k) for k in ('age_min', 'stale', 'n', 'nearest_km', 'nearest_dir', 'over_now', 'hit30', 'hit60')} if sw else None,
                severe=int(bool((full.get('backup') or {}).get('storm_severe'))), rec=int(bool((full.get('backup') or {}).get('recommended'))),
                ann=st.get('ann_level'), cd_fired=st.get('cd_fired'), log=nl, bite=sorted(bite), elog=elog)


class Stop(BaseException): pass


class Run:
    """one place: the nightly loop, able to stop/copy/continue"""
    def __init__(self, sb, name, la, lo, near, w, t_from=None, t_to=None):
        self.sb, self.name, self.la, self.lo, self.near, self.w = sb, name, la, lo, near, w
        self.t_to = min(t_to or w['W1'], w['W1']); self.t_from = t_from

    def start(self):
        sb = self.sb; step = 180
        sb.reset(''.join(ch for ch in self.name if ch.isalnum()), self.la, self.lo)
        t = self.w['RS'] // step * step + 16
        while self.t_from and t < self.t_from: t += step
        self.v = dict(t=t, hold=0, rows=[], nrun=0, errs={})

    def snap(self):
        sb = self.sb; v = self.v
        return dict(t=v['t'], hold=v['hold'], n=len(v['rows']), nrun=v['nrun'], errs=dict(v['errs']), vfs={k: list(x) for k, x in sb.vfs.items()},
                    seen=set(sb._seen), seq=list(sb._seq), crash=sb.crash)

    def restore(self, s, rows_prefix):
        sb = self.sb
        sb.vfs.clear(); sb.vfs.update({k: list(x) for k, x in s['vfs'].items()})
        sb._seen = set(s['seen']); sb._seq = list(s['seq']); sb.crash = s['crash']
        self.v = dict(t=s['t'], hold=s['hold'], rows=list(rows_prefix[:s['n']]), nrun=s['nrun'], errs=dict(s['errs']))

    def go(self, switches, deg, on_pre=None):
        """run to the end.  on_pre: called with the copy taken before a run and the bites of that run (shadow pass only)."""
        sb = self.sb; T = sb.T; v = self.v; step = 180; near = self.near
        T.DRAFT = set(switches) | {'SE'}; T.E2_DEG = float(deg)
        while v['t'] <= self.t_to:
            t = v['t']
            a = bisect.bisect_right(near, t - 6000); b = bisect.bisect_right(near, t + 900)
            if b <= a and t > v['hold']:
                v['rows'].append(dict(ts=int(t), skip=1)); v['t'] = t + step; continue
            pre = self.snap() if on_pre and on_pre(None, None) else None
            T.DRAFT_BITE.clear(); del T.E_LOG[:]
            if BEAT[0]: BEAT[0]()
            full, st = sb.run(t); v['nrun'] += 1
            if full is None:
                v['errs'][sb.last_error[:80]] = v['errs'].get(sb.last_error[:80], 0) + 1
                if sb.crash > 20: break
                v['t'] = t + step; continue
            nl = sb.new_log(st, t)
            r = slim(full, st, t, nl, T.DRAFT_BITE, [dict(e) for e in T.E_LOG])
            v['rows'].append(r)
            if on_pre and pre is not None and T.DRAFT_BITE: on_pre(pre, set(T.DRAFT_BITE))
            l = r['level'] or 0
            if l >= 2 or (st.get('ann_level') or 0) >= 2 or (st.get('peak') or 0) >= 2: v['hold'] = t + 3600
            v['t'] = t + step
        return v


def lv_series(rows): return [(r['ts'], r['level']) for r in rows if 'skip' not in r]


def lv_changes(rows):
    lv = []
    for r in rows:
        if 'skip' in r:
            if lv and lv[-1][1]: lv.append([int(r['ts']), 0])
        else:
            l = r['level'] or 0
            if not lv or lv[-1][1] != l: lv.append([int(r['ts']), l])
    return lv


def alerts_of(rows):
    return [dict(t=e['t'], title=e['title'], siren=e['siren']) for r in rows for e in (r.get('log') or []) if e['sent'] and not e['rain']]


def score(tr, rows, w):
    e_all = alerts_of(rows)
    c, ev, al = S.score_place(tr, e_all, lv_series(rows), count=(max(w['A0'], w['RS'] + 1800), w['A1']))
    for e, (a0, a1) in zip(ev, tr.arr):
        e['t0'] = int(a0)
        e['pre'] = [[hm(a['t']), a['title'], int(bool(a['siren']))] for a in e_all if a0 - 9000 <= a['t'] <= a0 + 1200 and a['title'] != 'Storm has passed']
    return dict(counts=dict(c), arrivals=ev, alerts=al, lv=lv_changes(rows), ea=[[int(a['t']), a['title'], int(bool(a['siren']))] for a in e_all])


def bites_along(rows, n0=0):
    s = set()
    for r in rows[n0:]: s.update(r.get('bite') or ())
    return s


def do_place(day, sb, nr, w, night, name, la, lo, variants, t_from=None, t_to=None, tag=None):
    tp = time.time()
    run = Run(sb, name, la, lo, nr.times(la, lo), w, t_from, t_to)
    run.start()
    first = {}
    def on_pre(pre, bites):
        if pre is None: return len(first) < len(KEYS)
        for b in bites:
            if b in KEYS and b not in first: first[b] = pre
    v = run.go((), 15.0, on_pre)
    base_rows = v['rows']
    tr = S.Truth(day, la, lo, w['RS'], w['W1'])
    tr.arr = [a for a in tr.arr if a[0] >= w['W0']]
    res = dict(night=night, name=name, lat=la, lon=lo, runs=v['nrun'], crashes=sb.crash, errors=v['errs'], secs_base=round(time.time() - tp, 1),
               t_from=t_from, t_to=t_to, first_bite={k: s['t'] for k, s in first.items()},
               n_bite={k: sum(1 for r in base_rows if k in (r.get('bite') or ())) for k in KEYS},
               n_takeup=sum(len(r.get('elog') or ()) for r in base_rows), v={'base': score(tr, base_rows, w)})
    fn = (tag or name)
    save_rows(night, fn, 'base', base_rows, 0)
    traj = {'base': bites_along(base_rows)}; rows_of = {'base': (base_rows, 0)}
    for vn in variants:
        sw, deg, keys = VARIANTS[vn]
        if vn == 'E12' and 'E1' in traj and 'E2@15' not in traj['E1']:
            res['v'][vn] = dict(alias='E1', same=bool(res['v']['E1'].get('same'))); continue
        if vn == 'E12' and 'E2' in traj and 'E1' not in traj['E2']:
            res['v'][vn] = dict(alias='E2', same=bool(res['v']['E2'].get('same'))); continue
        cand = [first[k] for k in keys if k in first]
        if not cand:
            res['v'][vn] = dict(same=True); traj[vn] = traj['base']; continue
        t1 = time.time(); s0 = min(cand, key=lambda s: s['t'])
        run.restore(s0, base_rows); c0 = sb.crash
        v2 = run.go(sw, deg)
        x = score(tr, v2['rows'], w); x.update(same=False, from_t=s0['t'], runs=v2['nrun'] - s0['nrun'], crashes=sb.crash - c0, errors=v2['errs'], secs=round(time.time() - t1, 1))
        x['n_refused'] = sum(1 for r in v2['rows'][s0['n']:] for e in (r.get('elog') or ()) if e.get('refused'))
        res['v'][vn] = x; traj[vn] = bites_along(v2['rows'])
        save_rows(night, fn, vn, v2['rows'], s0['n'])
    res['secs'] = round(time.time() - tp, 1)
    return res


def save_rows(night, name, vn, rows, n0):
    d = os.path.join(HERE, 'rows', night); os.makedirs(d, exist_ok=True)
    with gzip.open(os.path.join(d, '%s_%s.jsonl.gz' % (name, vn)), 'wt') as g:
        for r in rows[n0:]:
            if 'skip' not in r: g.write(json.dumps(r, separators=(',', ':')) + '\n')


_day = {}
def load(night, t_lo=None, t_hi=None):
    k = (night, t_lo, t_hi)
    if k not in _day:
        _day.clear()
        w = window(night)
        lo = (t_lo or w['RS']) - 7200; hi = min(t_hi or w['W1'], w['W1']) + 900
        day = N.Day(w['folders'], verbose=False, t_from=lo, t_to=hi, tick=BEAT[0]); day.li_all()
        _day[k] = (w, day, Near(day.strikes, lo + 1200, hi), N.Sandbox(day, eng_file=ENG))
    return _day[k]


def clock(night, s):
    """'HH:MM' of the night's own date, or 'p HH:MM' = the day before -> epoch"""
    y, m, d = map(int, night.split('-')); back = 0
    if s.startswith('p'): back = 86400; s = s[1:].strip()
    return time.mktime((y, m, d, int(s[:2]), int(s[3:]), 0, 0, 0, -1)) - back


def job(j):
    """one job {"id","night","name","lat","lon","variants"[, "from","to": "HH:MM" of that date - then only that stretch]} -> results/<id>.json"""
    rd = os.path.join(HERE, 'results'); os.makedirs(rd, exist_ok=True)
    out = os.path.join(rd, j['id'] + '.json')
    if os.path.exists(out): return None
    a = clock(j['night'], j['from']) if j.get('from') else None
    b = (time.time() - 600 if j['to'] == 'now' else clock(j['night'], j['to'])) if j.get('to') else None
    w, day, nr, sb = load(j['night'], a, b) if (a or b) else load(j['night'])
    res = do_place(day, sb, nr, w, j['night'], j['name'], j['lat'], j['lon'], j['variants'], a, b, tag=j['id'].split('__', 1)[1])
    res['id'] = j['id']; res['variants'] = j['variants']; res['sample'] = j.get('sample')
    tmp = out + '.tmp%d' % os.getpid()
    open(tmp, 'w').write(json.dumps(res, separators=(',', ':')) + '\n'); os.replace(tmp, out)
    return res


def test(night, name, la, lo, f_, t_, vs):
    """self-checks on a window of one place:
       1 E engine, no switch      == frozen engine: the engine's whole output and whole state, every run
       2 E engine, shadow "SE"    == frozen engine: the same
       3 every variant, short cut (copy before the first bite; E12 alias) == the same variant replayed from the start of the window"""
    w = window(night); a, b = clock(night, f_), clock(night, t_)
    day = N.Day(w['folders'], verbose=False, t_from=a - 3 * 3600, t_to=b + 900); day.li_all()
    nr = Near(day.strikes, a - 7200, b + 900)
    near = nr.times(la, lo)
    def raw(eng, sw):
        sb = N.Sandbox(day, eng_file=eng)
        if hasattr(sb.T, 'DRAFT'): sb.T.DRAFT = set(sw)
        sb.reset(''.join(ch for ch in name if ch.isalnum()), la, lo)
        t = w['RS'] // 180 * 180 + 16; out = []
        while t < a: t += 180
        while t <= b:
            if hasattr(sb.T, 'E_LOG'): del sb.T.E_LOG[:]
            full, st = sb.run(t)
            out.append((json.dumps(full, sort_keys=True) if full else None, json.dumps(st, sort_keys=True) if st else None)); t += 180
        return out, sb.crash
    A, ca = raw(FROZEN, ()); B, cb = raw(ENG, ()); C, cc = raw(ENG, ('SE',))
    print('%s %s %s-%s: %d runs (crashes frozen %d, draft %d, shadow %d)' % (night, name, f_, t_, len(A), ca, cb, cc))
    print('  check 1 E engine without switch == frozen engine (whole output + whole state): %d of %d runs' % (sum(1 for x, y_ in zip(A, B) if x == y_), len(A)))
    print('  check 2 shadow mode SE          == frozen engine (whole output + whole state): %d of %d runs' % (sum(1 for x, y_ in zip(A, C) if x == y_), len(A)), flush=True)
    sb = N.Sandbox(day, eng_file=ENG)
    run = Run(sb, name, la, lo, near, w, a, b); run.start()
    first = {}
    def on_pre(pre, bites):
        if pre is None: return len(first) < len(KEYS)
        for x in bites:
            if x in KEYS and x not in first: first[x] = pre
    base_rows = run.go((), 15.0, on_pre)['rows']
    key = lambda rows: [(r['ts'], r.get('level'), [(e['title'], e['siren'], e['sent'], e['msg']) for e in r.get('log') or []], json.dumps(r.get('tracked'), sort_keys=True), r.get('eta_now'), r.get('cd_fired'), r.get('ann')) for r in rows if 'skip' not in r]
    print('  shadow pass: %d runs, take-ups %d, first bites %s, alerts %d' % (len(base_rows), sum(len(r.get('elog') or ()) for r in base_rows), {k: hm(s['t']) for k, s in first.items()}, len(alerts_of(base_rows))), flush=True)
    shorts = {}; traj = {}
    for vn in vs:
        sw, deg, keys = VARIANTS[vn]
        how = 'short cut'
        if vn == 'E12' and 'E1' in traj and 'E2@15' not in traj['E1']: short = shorts['E1']; how = 'alias E1'
        elif vn == 'E12' and 'E2' in traj and 'E1' not in traj['E2']: short = shorts['E2']; how = 'alias E2'
        else:
            cand = [first[k] for k in keys if k in first]
            if cand:
                s0 = min(cand, key=lambda s: s['t']); run.restore(s0, base_rows); short = run.go(sw, deg)['rows']
            else: short = base_rows; how = 'never bit = base'
        shorts[vn] = short; traj[vn] = bites_along(short)
        run.start(); fullr = run.go(sw, deg)['rows']
        ks, kf = key(short), key(fullr)
        print('  check 3 %-6s %-16s == full replay: %s (%d runs, %d differ; alerts short %d full %d; alerts differing from base: %d; refused %d)' % (
            vn, how, ks == kf, len(kf), sum(1 for x, y_ in zip(ks, kf) if x != y_), len(alerts_of(short)), len(alerts_of(fullr)),
            len(set((a_['t'], a_['title'], a_['siren']) for a_ in alerts_of(base_rows)) ^ set((a_['t'], a_['title'], a_['siren']) for a_ in alerts_of(fullr))),
            sum(1 for r in fullr for e in (r.get('elog') or ()) if e.get('refused'))), flush=True)


if __name__ == '__main__':
    if sys.argv[1] == 'test':
        try: os.nice(19)
        except Exception: pass
        test(sys.argv[2], sys.argv[3], float(sys.argv[4]), float(sys.argv[5]), sys.argv[6], sys.argv[7], sys.argv[8:] or ['E1', 'E2', 'E12', 'E3'])
