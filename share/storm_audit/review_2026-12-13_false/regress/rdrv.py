#!/usr/bin/env python3
"""rdrv.py - replay the DRAFT R engine copy (engine_R/storm_tracker.py) at single places, AS CODED, for the variants in
VARIANTS below, and score each with the audit's own scorer (nat_score.score_place: strict card and two-tier card).
Adapted from ../edge/edrv.py (same loop, same scoring call, step 180 s, no weather station in the replay).

   nice -n 19 python3 rdrv.py test <night> <name> <lat> <lon> <from HH:MM> <to HH:MM> [late] [variants]    the self-checks
   (jobs are run by rqueue.py, one process, one after the other)

SHORT CUT (as in edrv.py): the stretch is replayed once in shadow mode "SR" (= the live engine; the engine only NOTES on
which runs "ground-quiet" is true for each setting and has something to act on, and where the parked rule P would refuse
a release).  A variant is replayed from a copy of the sandbox taken before the first such run.  The switches act only on
those runs, so up to there the variant and the live engine are the same thing.  Never such a run = the live engine
(same=True).  (`test` checks the short cut against full replays.)
"late" windows (13 Dec, which the nightly audit cuts at 21:00): the window runs to 24:00 SA time of that date, from that
date's own recording folder.
Writes only under this folder.  No network."""
import sys, os, json, gzip, time, math, bisect, collections, calendar
os.environ['TZ'] = 'SAST-2'; time.tzset(); sys.dont_write_bytecode = True
for k_ in ('STORM_DRAFT', 'STORM_H_KM', 'STORM_H_MIN', 'STORM_E2_DEG', 'STORM_R_KM', 'STORM_R_MIN', 'STORM_R_LI', 'STORM_R_RADAR', 'STORM_R_INB'): os.environ.pop(k_, None)
HERE = os.path.dirname(os.path.abspath(__file__))
REP = '/share/storm_audit/national/replay'
sys.path.insert(0, REP); sys.path.insert(0, os.path.join(REP, 'engine')); sys.path.insert(0, '/share/storm_audit/national/regions')
import natlib as N
import nat_score as S
N.CACHE = os.path.join(HERE, 'cache'); N.no_network()
ENG = os.path.join(HERE, 'engine', 'storm_tracker.py')
FROZEN = os.path.join(REP, 'engine', 'storm_tracker.py')          # the live engine (synced copy)
CFG = {"main": (15, 30, 0.70, 1, 1), "k10": (10, 30, 0.70, 1, 1), "k20": (20, 30, 0.70, 1, 1), "m20": (15, 20, 0.70, 1, 1), "m45": (15, 45, 0.70, 1, 1),
       "x": (15, 30, 0.70, 0, 1), "s": (15, 30, 9.9, 1, 1), "g": (15, 30, 9.9, 0, 0)}          # must equal R_CFGS in the engine (checked at load)
#            name        switches               setting  bite keys that mark its first possible difference
VARIANTS = collections.OrderedDict()
KEYS = ()
ALLV = list(VARIANTS)
CORE = ['R1', 'R2', 'R13', 'R123', 'R123x', 'R123g', 'P', 'R123P']
LEAN = ['R2', 'R123', 'R123x']
hm = lambda t: time.strftime('%H:%M', time.localtime(t))
BEAT = [None]


def window(night, late=False):
    y, m, d = map(int, night.split('-'))
    if late:                                             # to 24:00 SA time of that date (22:00 UTC), that date's folder only
        W1 = calendar.timegm((y, m, d, 22, 0, 0))
        return dict(night=night, W1=W1, W0=W1 - 86400, A0=W1 - 93600, A1=W1 - 7200, RS=W1 - 102600,
                    folders=['/share/storm_national/days/%s' % night], late=True)
    p = '/share/storm_audit/national/nightly/%s/state.json' % night
    if os.path.exists(p): return json.load(open(p))
    W1 = calendar.timegm((y, m, d, 19, 0, 0))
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


def trk_of(L):
    """tracking database (2026-12-14): every storm the engine placed on this run - the ones it follows AND the ones it dismissed as
    passing - with its position, verdict and the movement used, so the claims can be scored against where the storms really went"""
    kc = ('id', 'pos', 'near_pos', 'kind', 'eta_min', 'cpa_km', 'km', 'area_km2', 'max', 'why', 'fromEdge', 'fromCore', 'stalled', 'eta_how',
          'line_how', 'edge_rate_kmh', 'core_km', 'core_eta_min', 'core_cpa_km', 'vel', 'vsrc', 'held')
    try:
        cs = [{k: c[k] for k in kc if c.get(k) is not None} for c in (L.get('tracked') or []) + (L.get('passing') or []) if isinstance(c, dict)]
        return dict(vel=L.get('vel_kmh'), src=L.get('motion_src'), conf=L.get('motion_conf'), steer=[L.get('steer_kmh'), L.get('steer_heading')],
                    age=L.get('age_min'), c=cs)
    except Exception as e:
        return dict(err=str(e)[:80])


def slim(full, st, t, nl, bite, rlog):
    L = full.get('lightning') or {}; sw = full.get('saws') or None; B = full.get('backup') or {}; sat = L.get('sat') or {}
    kt = ('id', 'km', 'compass', 'kind', 'eta_min', 'cpa_km', 'max', 'strength', 'fromEdge', 'fromCore', 'stalled', 'eta_held', 'verdict')
    return dict(ts=int(t), hm=hm(t), level=full.get('level'), nk=L.get('nearest_km'), overhead=int(bool(L.get('overhead_now'))),
                over_home=int(bool(L.get('over_home'))), lit8=int(bool(L.get('lit8'))), px8=int(bool(L.get('px8'))), a5=L.get('active_5'),
                max10=L.get('max_int_10'), li10=(L.get('li') or {}).get('max10'), cloud=int(bool(L.get('sat_cloud_only'))),
                sat={k: sat.get(k) for k in ('t15', 'drop', 'n20', 'n8', 'over', 'hail')} if sat else None, track=(L.get('track') or '')[:90],
                tracked=[{k: c[k] for k in kt if c.get(k) is not None} for c in L.get('tracked') or []],
                saws={k: sw.get(k) for k in ('age_min', 'stale', 'nearest_km', 'over_now', 'hit30', 'hit60')} if sw else None,
                severe=int(bool(B.get('storm_severe'))), rec=int(bool(B.get('recommended'))), why=(B.get('reason') or '')[:70],
                rq=L.get('r_quiet'), r2=int(bool(B.get('r_released'))),
                ann=st.get('ann_level'), cd_fired=st.get('cd_fired'), log=nl, bite=sorted(bite), r=(rlog[-1] if rlog else None),
                hu=st.get('hu_seq') or 0, hud=st.get('hu'), trk=trk_of(L))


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

    def go(self, switches, cfg, on_pre=None):
        """run to the end.  on_pre: called with the copy taken before a run and the bites of that run (shadow pass only)."""
        sb = self.sb; T = sb.T; v = self.v; step = 180; near = self.near
        assert getattr(T, 'R_CFGS', CFG) == CFG, 'settings table differs from the engine'
        if hasattr(T, 'DRAFT'): T.DRAFT = set(switches)          # regression test: the engine file as it is, no shadow mode
        T.R_KM, T.R_MIN, T.R_LI, T.R_RADAR, T.R_INB = [float(x) for x in CFG[cfg][:3]] + [int(CFG[cfg][3]), int(CFG[cfg][4])]
        while v['t'] <= self.t_to:
            t = v['t']
            a = bisect.bisect_right(near, t - 6000); b = bisect.bisect_right(near, t + 900)
            if b <= a and t > v['hold']:
                v['rows'].append(dict(ts=int(t), skip=1)); v['t'] = t + step; continue
            pre = self.snap() if on_pre and on_pre(None, None) else None
            T.DRAFT_BITE.clear(); del T.R_LOG[:]; del T.E_LOG[:]
            if BEAT[0]: BEAT[0]()
            full, st = sb.run(t); v['nrun'] += 1
            if full is None:
                v['errs'][sb.last_error[:80]] = v['errs'].get(sb.last_error[:80], 0) + 1
                if sb.crash > 20: break
                v['t'] = t + step; continue
            nl = sb.new_log(st, t)
            r = slim(full, st, t, nl, T.DRAFT_BITE, [dict(e) for e in T.R_LOG])
            v['rows'].append(r)
            if on_pre and pre is not None and T.DRAFT_BITE: on_pre(pre, set(T.DRAFT_BITE))
            l = r['level'] or 0
            if l >= 2 or (st.get('ann_level') or 0) >= 2 or (st.get('peak') or 0) >= 2 or r['rec']: v['hold'] = t + 3600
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
        e['t0'] = int(a0); e['t1'] = int(a1)
        e['pre'] = [[hm(a['t']), a['title'], int(bool(a['siren']))] for a in e_all if a0 - 9000 <= a['t'] <= a0 + 1200 and a['title'] != 'Storm has passed']
    # ser: every run [ts, level, backup recommended, overhead_now, ground-quiet switch acted]; a skipped run = nothing near = [ts,0,0,0,0]
    ser = [[int(r['ts']), 0, 0, 0, 0] if 'skip' in r else [int(r['ts']), r['level'] or 0, r['rec'], r['overhead'], int(bool(r.get('rq') or r.get('r2')))] for r in rows]
    hu = []; last = 0
    for r in rows:                                                   # the heads-ups (not alerts): [ts, km, eta_min, kind]
        if 'skip' not in r and (r.get('hu') or 0) > last:
            last = r['hu']; d = r.get('hud') or {}; hu.append([int(r['ts']), d.get('km'), d.get('eta_min'), d.get('kind')])
    return dict(counts=dict(c), arrivals=ev, alerts=al, lv=lv_changes(rows), ser=ser, ea=[[int(a['t']), a['title'], int(bool(a['siren']))] for a in e_all], hu=hu)


def do_place(day, sb, nr, w, night, name, la, lo, variants, t_from=None, t_to=None, tag=None):
    tp = time.time()
    run = Run(sb, name, la, lo, nr.times(la, lo), w, t_from, t_to)
    run.start()
    first = {}
    def on_pre(pre, bites):
        if pre is None: return len(first) < len(KEYS)
        for b in bites:
            if b in KEYS and b not in first: first[b] = pre
    v = run.go((), 'main', on_pre)
    base_rows = v['rows']
    tr = S.Truth(day, la, lo, w['RS'], w['W1'])
    tr.arr = [a for a in tr.arr if a[0] >= max(w['W0'], t_from or 0)]
    res = dict(night=night, name=name, lat=la, lon=lo, runs=v['nrun'], crashes=sb.crash, errors=v['errs'], secs_base=round(time.time() - tp, 1),
               t_from=t_from, t_to=t_to, late=bool(w.get('late')), data_end=int(day.s_ts[-1]) if day.s_ts else None,
               first_bite={k: s['t'] for k, s in first.items()},
               n_bite={k: sum(1 for r in base_rows if k in (r.get('bite') or ())) for k in KEYS},
               gs=[[int(ts), round(d, 1)] for ts, d in tr.gs if d <= 25 and ts >= (t_from or w['RS']) - 7200],
               v={'base': score(tr, base_rows, w)})
    fn = (tag or name)
    save_rows(night, fn, 'base', base_rows, 0)
    for vn in variants:
        sw, cfg, keys = VARIANTS[vn]
        cand = [first[k] for k in keys if k in first]
        if not cand:
            res['v'][vn] = dict(same=True); continue
        t1 = time.time(); s0 = min(cand, key=lambda s: s['t'])
        run.restore(s0, base_rows); c0 = sb.crash
        v2 = run.go(sw, cfg)
        x = score(tr, v2['rows'], w); x.update(same=False, from_t=s0['t'], runs=v2['nrun'] - s0['nrun'], crashes=sb.crash - c0, errors=v2['errs'], secs=round(time.time() - t1, 1))
        x['n_acted'] = sum(1 for r in v2['rows'][s0['n']:] if r.get('rq') or r.get('r2'))
        x['differs'] = [q[:4] for q in x['ser']] != [q[:4] for q in res['v']['base']['ser']] or x['ea'] != res['v']['base']['ea'] or bool(x['hu'])
        res['v'][vn] = x
        save_rows(night, fn, vn, v2['rows'], s0['n'])
    res['secs'] = round(time.time() - tp, 1)
    return res


def save_rows(night, name, vn, rows, n0):
    d = os.path.join(HERE, 'rows', night); os.makedirs(d, exist_ok=True)
    with gzip.open(os.path.join(d, '%s_%s.jsonl.gz' % (name, vn)), 'wt') as g:
        for r in rows[n0:]:
            if 'skip' not in r: g.write(json.dumps(r, separators=(',', ':')) + '\n')


_day = {}
def load(night, t_lo=None, t_hi=None, late=False):
    k = (night, t_lo, t_hi, late)
    if k not in _day:
        _day.clear()
        w = window(night, late)
        lo = (t_lo or w['RS']) - 7200; hi = min(t_hi or w['W1'], w['W1']) + 900
        day = N.Day(w['folders'], verbose=False, t_from=lo, t_to=hi, tick=BEAT[0]); day.li_all()
        # ground strikes of the 65 minutes after the end of the stretch: only for the look-ahead after a late release (never shown to the engine)
        ex = []
        try:
            with gzip.open(os.path.join(w['folders'][-1], 'strikes.csv.gz'), 'rt') as g:
                for ln in g:
                    try:
                        q = ln.split(',')[:3]; ts = float(q[0])
                        if hi < ts <= hi + 3900: ex.append((ts, float(q[1]), float(q[2])))
                    except Exception: pass
        except Exception: pass
        sb_ = N.Sandbox(day, eng_file=ENG)
        for a_, v_ in (('DRAFT_BITE', set()), ('R_LOG', []), ('E_LOG', [])):      # regression test: any engine file, with or without draft switches
            if not hasattr(sb_.T, a_): setattr(sb_.T, a_, v_)
        _day[k] = (w, day, Near(day.strikes, lo + 1200, hi), sb_, sorted(set(ex)))
    return _day[k]


def clock(night, s):
    y, m, d = map(int, night.split('-'))
    return time.mktime((y, m, d, int(s[:2]), int(s[3:]), 0, 0, 0, -1))


def job(j):
    """one job {"id","night","name","lat","lon","variants"[, "from","to": "HH:MM" of that date][, "late": true]} -> results/<id>.json"""
    rd = os.path.join(HERE, 'results'); os.makedirs(rd, exist_ok=True)
    out = os.path.join(rd, j['id'] + '.json')
    if os.path.exists(out): return None
    a = clock(j['night'], j['from']) if j.get('from') else None
    b = clock(j['night'], j['to']) if j.get('to') else None
    w, day, nr, sb, ex = load(j['night'], a, b, bool(j.get('late')))
    res = do_place(day, sb, nr, w, j['night'], j['name'], j['lat'], j['lon'], j['variants'], a, b, tag=j['id'].split('__', 1)[1])
    kx = 111.32 * math.cos(math.radians(j['lat']))
    more = [[int(ts), round(math.hypot((la_ - j['lat']) * 110.57, (lo_ - j['lon']) * kx), 1)] for ts, la_, lo_ in ex]
    res['gs'] += [q for q in more if q[1] <= 25]
    res['data_end'] = int(max([res.get('data_end') or 0] + [ts for ts, _, _ in ex[-1:]]))
    res['look_ahead_to'] = int((min(b or w['W1'], w['W1'])) + 900 + 3900)
    res['id'] = j['id']; res['variants'] = j['variants']; res['grp'] = j.get('grp'); res['sample'] = j.get('sample')
    tmp = out + '.tmp%d' % os.getpid()
    open(tmp, 'w').write(json.dumps(res, separators=(',', ':')) + '\n'); os.replace(tmp, out)
    return res


def test(night, name, la, lo, f_, t_, late, vs):
    """self-checks on a window of one place:
       1 R engine, no switch   == frozen engine: the engine's whole output and whole state, every run
       2 R engine, shadow "SR" == frozen engine: whole output, and whole state apart from the draft's own memory "r_gs"
       3 every variant asked for: short cut (copy before the first bite) == the same variant replayed from the start of the window"""
    w = window(night, late); a, b = clock(night, f_), clock(night, t_)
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
            if hasattr(sb.T, 'R_LOG'): del sb.T.R_LOG[:]
            full, st = sb.run(t)
            rg = None
            if st: st = dict(st); rg = st.pop('r_gs', None); st.pop('n_ts', None)
            out.append((json.dumps(full, sort_keys=True) if full else None, json.dumps(st, sort_keys=True) if st else None, bool(st) and rg is not None)); t += 180
        return out, sb.crash
    A, ca = raw(FROZEN, ()); B, cb = raw(ENG, ()); C, cc = raw(ENG, ('SR',))
    print('%s %s %s-%s%s: %d runs (crashes frozen %d, draft %d, shadow %d)' % (night, name, f_, t_, ' (late window)' if late else '', len(A), ca, cb, cc))
    print('  check 1 R engine without switch == frozen engine (whole output + whole state): %d of %d runs; draft memory written on %d runs (must be 0)' % (
        sum(1 for x, y_ in zip(A, B) if x == y_), len(A), sum(1 for x in B if x[2])))
    print('  check 2 shadow mode SR          == frozen engine (whole output + state apart from r_gs): %d of %d runs; draft memory written on %d runs' % (
        sum(1 for x, y_ in zip(A, C) if x[:2] == y_[:2]), len(A), sum(1 for x in C if x[2])), flush=True)
    if not vs: return
    sb = N.Sandbox(day, eng_file=ENG)
    run = Run(sb, name, la, lo, near, w, a, b); run.start()
    first = {}
    def on_pre(pre, bites):
        if pre is None: return len(first) < len(KEYS)
        for x in bites:
            if x in KEYS and x not in first: first[x] = pre
    base_rows = run.go((), 'main', on_pre)['rows']
    key = lambda rows: [(r['ts'], r.get('level'), r.get('rec'), r.get('overhead'), r.get('over_home'), r.get('why'), [(e['title'], e['siren'], e['sent'], e['msg']) for e in r.get('log') or []],
                         json.dumps(r.get('tracked'), sort_keys=True), r.get('cd_fired'), r.get('ann'), r.get('hu')) for r in rows if 'skip' not in r]
    print('  shadow pass: %d runs, first bites %s, alerts %d' % (len(base_rows), {k: hm(s['t']) for k, s in first.items()}, len(alerts_of(base_rows))), flush=True)
    for vn in vs:
        sw, cfg, keys = VARIANTS[vn]
        cand = [first[k] for k in keys if k in first]
        if cand:
            s0 = min(cand, key=lambda s: s['t']); run.restore(s0, base_rows); short = run.go(sw, cfg)['rows']; how = 'short cut from %s' % hm(s0['t'])
        else: short = base_rows; how = 'never bit = base'
        run.start(); fullr = run.go(sw, cfg)['rows']
        ks, kf, kb = key(short), key(fullr), key(base_rows)
        print('  check 3 %-8s %-22s == full replay: %s (%d runs, %d differ) | runs differing from live rules: %d | acted on %d runs' % (
            vn, how, ks == kf, len(kf), sum(1 for x, y_ in zip(ks, kf) if x != y_), sum(1 for x, y_ in zip(kb, kf) if x != y_),
            sum(1 for r in fullr if r.get('rq') or r.get('r2'))), flush=True)
    return base_rows


if __name__ == '__main__':
    if sys.argv[1] == 'test':
        try: os.nice(19)
        except Exception: pass
        rest = sys.argv[8:]; late = 'late' in rest; rest = [x for x in rest if x != 'late']
        test(sys.argv[2], sys.argv[3], float(sys.argv[4]), float(sys.argv[5]), sys.argv[6], sys.argv[7], late, rest)
