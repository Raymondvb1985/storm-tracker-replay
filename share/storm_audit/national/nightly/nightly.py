#!/usr/bin/env python3
"""nightly.py - the NIGHTLY UNATTENDED NATIONAL AUDIT of the storm tracker (2026-12-10).

Started by Home Assistant (packages/storm_national_audit.yaml) at 21:00, every 10 minutes all day and at every
Home Assistant start.  Each start is harmless: the runner takes a lock, leaves at once when another runner is alive
or when tonight's job is finished, and otherwise CONTINUES tonight's job where the per-place result lines end.

WHAT IT DOES   It replays the last 24 hours of the national recording (/share/storm_national/days/, read only) through
a copy of the engine as it is live tonight, at "virtual homes" all over the country, and scores the alerts the engine
would have given there against the lightning that really arrived (definitions: head of ../replay/nat_score.py).
  order of work  (a) the named towns of ../replay/places_towns.txt (incl. Home, Midrand, Westonaria, Durban)
                 (b) every 0.25-degree point within 300 km of Home (413 points, nearest first) - the Highveld training set
                 (c) the rest of South Africa on a 0.5-degree grid (398 points, in a mixed order so that a night that is
                     cut short still covers the whole country thinly)
                 A place with no ground strike within 150 km in the whole stretch is not replayed (nothing to score).
  stations       (added 2026-12-10) the engine is also replayed AT the Weather Service stations and airports that had
                 something to say in the window (../replay/stations.py decodes the recorded SYNOP + METAR reports):
                 (s) stations that reported thunder or hail - after the towns when there are at most 60 of them
                     (about 15 % of the night), otherwise after the Highveld grid;
                 (r) stations with only a gust of 40 km/h or more (GUST_MIN, an audit setting) or rain - after the
                     Highveld grid, before the rest of the country.
                 Their reports are scored in a section of their own (thunder, engine-high-but-station-quiet, hail,
                 forecast gust against measured gust, rain totals as a list) and in the st_* columns of history.csv;
                 they never change the lightning-based verdicts.

THE WINDOW (night "D" = the night that starts at 21:00 SA time on date D; W1 = 21:00 SAST on D = 19:00 UTC)
  storm arrivals scored   W1-24 h .. W1         (21:00 yesterday .. 21:00 today)
  alerts counted          W1-26 h .. W1-2 h     (19:00 .. 19:00) - two hours earlier, so that every counted alert has
                                                  its full two hours of "did a storm follow?" inside the recording
  engine replayed         W1-28.5 h .. W1       (150 min of lead-in before the first counted alert, so the engine's
                                                  memory is warm and every arrival has its 150 min of look-back; alerts
                                                  of the first 30 min of a replay - a cold start - are never counted)
  Every arrival and every alert belongs to exactly one night; an arrival just after 21:00 is scored the next night with
  the alerts that were given before 21:00 (they are replayed again in that night's lead-in).  The stretch is read from
  two or three UTC day folders as one.  The runner waits until 21:12 so the recorder's 21:00-21:10 files are in.

TIME   No stop time since 2026-12-11 (user: "let each nightly audit run until it is finished"): a night runs on into
the day until every place is done.  One process, lowest priority.  A night that is still unfinished is continued
before a newer one is started; when a night takes so long that a later night's 24 hours have passed before it could
start, that later night is skipped (its recording stays; run it by hand with --night).
Since 2026-12-11 two replay processes work side by side (each with its own engine sandbox); the runner itself keeps
the lock, writes every result line and the reports.  The places therefore finish in a slightly mixed order.

FILES  (all under this folder; nothing under /share/storm_national is ever written or deleted)
  <night>/report.txt, report.json, run.log      the result (kept for good)
  <night>/places.jsonl, plan.json, state.json   one result line per audited place = what a resume needs (places.jsonl
                                                 and plan.json are deleted after 14 days)
  <night>/engine/                                the engine copy of that night (deleted when the night is finished)
  history.csv                                    one line per night (scope ALL) and per night + region / place set
  lock.json, heartbeat                           who is running; a lock whose heartbeat is older than 150 s is stale
  <config>/www/storm/national_audit.txt          copy of the newest report (browser: /local/storm/national_audit.txt)

ENGINE COPY  At the first start of a night the live shell/storm_tracker.py is compared with ../replay/engine/.  If it
changed, the new file is first tried in the sandbox (must compile and complete three runs); if that works it replaces
the frozen copy (old one kept as *.prev, noted in engine/SYNC.txt), otherwise the old copy is used and the report says
so at the top.  The rule copy ../replay/engine/rules.py (rows "copy" and "copy +Xeta32") cannot follow by itself: when
its ENGINE_MD5 is not tonight's engine, the report carries a warning.

OPTIONS (for tests and hand runs)
  --night YYYY-MM-DD   audit this night instead of the current one       --force     run outside 21:00-05:30
  --root DIR           write here instead of this folder (no www copy unless --www FILE)
  --days DIR           recording to read (default /share/storm_national/days)
  --stop-at +SEC|HH:MM stop the replay then (default: never)           --no-wait   do not wait for 21:12
  --max-places N       replay at most N places in this start            --sets ab   only these place sets
  --workers N          replay processes side by side, 1 to 3 (default 2; 1 = the single loop of 2026-12-10)
  --no-sync            do not touch ../replay/engine (use it as it is)  --stale S   heartbeat age that makes a lock stale
  --live DIR           folder holding the live storm_tracker.py (test)  --verbose   also print the log lines
stdlib only.  No network (sockets are switched off).  No Home Assistant calls, no notifications."""
import subprocess
import sys, os, json, gzip, time, math, bisect, hashlib, shutil, collections, traceback, calendar, random, re

os.environ['TZ'] = 'SAST-2'; time.tzset()                      # SA time without needing a time-zone database
sys.dont_write_bytecode = True                                 # two containers with different Pythons share these folders
HERE = os.path.dirname(os.path.abspath(__file__)); NAT = os.path.dirname(HERE)
if not os.path.isdir(os.path.join(NAT, 'replay')): NAT = os.path.dirname(NAT)          # a development copy one folder down
REP = os.path.join(NAT, 'replay'); LIVE_COPY = os.path.basename(HERE) == 'nightly'
CFG = '/config' if os.path.isdir('/config/shell') else '/homeassistant'
WHERE = 'core' if CFG == '/config' else 'addon'
HOME = (-25.866, 28.155)
VARIANT = '+Xeta32'
GUST_MIN = 40.0          # AUDIT setting (not an engine rule): a station gust from here on (km/h) makes the station worth a replay
RAIN_MIN = 1.0           # AUDIT setting: a rain total from here on (mm) does too
ST_FIRST_MAX = 60        # thunder/hail stations go before the Highveld grid when there are at most this many (~15 % of the night)
ORDER = 'asbrc'
SETS = 'asb'                                                    # user 2026-12-13: Highveld first - towns, thunder stations, Highveld grid; put ORDER here (or --sets asbrc) for the whole country again
SETNAME = {'a': 'named towns', 's': 'stations that reported thunder or hail', 'b': 'Highveld 0.25 deg, within 300 km of Home', 'r': 'stations with gust >= %d km/h or rain only' % GUST_MIN, 'c': 'rest of South Africa, 0.5 deg'}
SCOPE = {'a': 'set:towns', 's': 'set:stations-thunder', 'b': 'set:highveld300', 'r': 'set:stations-other', 'c': 'set:rest-SA'}
RULESETS = [('engine', None), ('copy', ''), ('copy ' + VARIANT, VARIANT)]


def opt(name, default=None, cast=str):
    if '--' + name in sys.argv: return cast(sys.argv[sys.argv.index('--' + name) + 1])
    return default


REC_LIVE = calendar.timegm((2026, 12, 10, 15, 30, 0))           # the national recorder has pictures from here on (first night only)
if opt('rec-live'): REC_LIVE = int(opt('rec-live'))             # test only
ROOT = opt('root', HERE)
DAYS = opt('days', '/share/storm_national/days')
STALE = opt('stale', 150, int)
LOCK = os.path.join(ROOT, 'lock.json'); HB = os.path.join(ROOT, 'heartbeat')
md5 = lambda p: hashlib.md5(open(p, 'rb').read()).hexdigest() if os.path.exists(p) else None
hm = lambda t: time.strftime('%H:%M', time.localtime(t))
dhm = lambda t: time.strftime('%a %d %b %H:%M', time.localtime(t))
km = lambda a, o, b, p: math.hypot((a - b) * 110.57, (o - p) * 111.32 * math.cos(math.radians((a + b) / 2)))
_log = [None]
try: TTY = sys.stdout.isatty() or '--verbose' in sys.argv
except Exception: TTY = False


def log(*a):
    s = time.strftime('%Y-%m-%d %H:%M:%S ') + ' '.join(str(x) for x in a)
    if TTY: print(s, flush=True)                                # started by Home Assistant: only run.log, launch.log stays for crashes
    if _log[0]:
        try:
            with open(_log[0], 'a') as f: f.write(s + '\n')
        except Exception: pass


def put(path, obj):                                             # whole file or nothing
    with open(path + '.tmp', 'w') as f:
        if isinstance(obj, str): f.write(obj)
        else: json.dump(obj, f)
    os.replace(path + '.tmp', path)


# ------------------------------------------------------------------ lock + heartbeat
ME = {}
_hb = [0.0, 0.0]
_wk = [0]                                                        # in a replay process: the pid of its runner
WORKERS = 2                                                     # replay processes side by side (user 2026-12-11); --workers 1 = the old single loop


def lock_take():
    me = dict(pid=os.getpid(), where=WHERE, token='%d-%d' % (os.getpid(), time.time_ns()), t=time.time())
    for _ in range(3):
        try:
            fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, json.dumps(me).encode()); os.close(fd)
            open(HB, 'w').close(); ME.update(me); return True, ''
        except FileExistsError: pass
        try: old = json.load(open(LOCK))
        except Exception: old = {}
        try: age = time.time() - os.path.getmtime(HB if os.path.exists(HB) else LOCK)
        except Exception: continue                              # lock went away this instant: try again
        alive = None                                            # pids only mean something inside the same container
        if old.get('where') == WHERE and old.get('pid'):
            try: os.kill(int(old['pid']), 0); alive = True
            except ProcessLookupError: alive = False
            except Exception: alive = None
        if age < STALE and alive is not False:
            return False, 'another runner is alive (pid %s in %s, heartbeat %d s ago)' % (old.get('pid'), old.get('where'), age)
        why = 'stale lock taken over (pid %s in %s, heartbeat %d s ago, process %s)' % (
            old.get('pid'), old.get('where'), age, {True: 'exists', False: 'gone', None: 'unknown'}[alive])
        try:
            os.rename(LOCK, LOCK + '.stale.%d' % os.getpid()); os.remove(LOCK + '.stale.%d' % os.getpid())
        except FileNotFoundError: continue                      # somebody else was quicker
        try:
            fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, json.dumps(me).encode()); os.close(fd)
            open(HB, 'w').close(); ME.update(me); return True, why
        except FileExistsError: continue
    return False, 'could not take the lock'


def mine():
    try: return json.load(open(LOCK)).get('token') == ME.get('token')
    except Exception: return False


def beat(force=False):
    """touch the heartbeat every 10 s; every 60 s make sure the lock is still ours (else leave quietly)"""
    if _wk[0] and os.getppid() != _wk[0]: os._exit(0)           # a replay process whose runner is gone leaves at once
    now = time.time()
    if force or now - _hb[0] >= 10:
        _hb[0] = now
        try: os.utime(HB, None)
        except Exception:
            try: open(HB, 'w').close()
            except Exception: pass
    if now - _hb[1] >= 60:
        _hb[1] = now
        if not mine():
            log('the lock is no longer mine - another runner took over; leaving'); os._exit(0)


def lock_drop():
    if mine():
        try: os.remove(LOCK)
        except Exception: pass


# ------------------------------------------------------------------ night, window, plan
def night_of(now):
    lt = time.localtime(now)
    d0 = calendar.timegm((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0))
    if lt.tm_hour < 21: d0 -= 86400
    return time.strftime('%Y-%m-%d', time.gmtime(d0))


def window(night):
    y, m, d = map(int, night.split('-'))
    W1 = calendar.timegm((y, m, d, 19, 0, 0))                    # 21:00 SAST
    return dict(W1=W1, W0=W1 - 86400, A0=W1 - 93600, A1=W1 - 7200, RS=max(W1 - 102600, REC_LIVE), STOP=W1 + 8.5 * 3600 - 240)


def folders(w):
    out = []; t = w['RS'] - 7200
    while t <= w['W1'] + 86399:
        f = os.path.join(DAYS, time.strftime('%Y-%m-%d', time.gmtime(t)))
        if os.path.isdir(f) and f not in out and calendar.timegm(time.strptime(os.path.basename(f), '%Y-%m-%d')) <= w['W1']: out.append(f)
        t += 86400
    return out


def station_places(obs, t0, t1):
    """stations with a meaningful observation in the window -> ([name, 's'|'r', lat, lon, label], ...); one place per spot (3 km)"""
    S = {}
    for o in obs:
        if not (t0 <= o['t'] <= t1): continue
        th = o['thunder'] or o['hail'] or o['hail_maybe']
        other = o['thunder_vc'] or o['thunder_past'] or (o['gust_kmh'] or 0) >= GUST_MIN or o['rain'] or o['shower'] or ((o['rain_mm'] or 0) >= RAIN_MIN and o['rain_h'])
        if not (th or other): continue
        x = S.setdefault(o['id'], [o['lat'], o['lon'], o['name'], False]); x[3] = x[3] or bool(th)
    out = []
    for sid, (la, lo, nm, th) in sorted(S.items(), key=lambda kv: (not kv[1][3], kv[0])):
        if any(km(la, lo, p[2], p[3]) <= 3 for p in out): continue
        out.append(['st' + ''.join(ch for ch in sid if ch.isalnum()), 's' if th else 'r', la, lo, nm])
    return out


def make_plan(night, region, stn=()):
    P = []; seen = set()
    for ln in open(os.path.join(REP, 'places_towns.txt')):
        p = ln.split('#')[0].replace(',', ' ').split()
        if len(p) >= 3: P.append([p[0], 'a', float(p[1]), float(p[2])]); seen.add((round(float(p[1]), 3), round(float(p[2]), 3)))
    b = []; c = []
    for i in range(-142, -85):
        for j in range(64, 135):
            la, lo = i * 0.25, j * 0.25
            if not (-35.5 <= la <= -21.5 and 16 <= lo <= 33.5) or (la, lo) in seen: continue
            nm = 'gS%04dE%04d' % (round(-la * 100), round(lo * 100)); d = km(la, lo, *HOME)
            if d <= 300: b.append((d, [nm, 'b', la, lo]))
            elif i % 2 == 0 and j % 2 == 0 and region(la, lo) != 'outside': c.append([nm, 'c', la, lo])
    random.Random(night).shuffle(c)
    b = [x[1] for x in sorted(b)]; st = [p for p in stn if p[1] == 's']; ro = [p for p in stn if p[1] == 'r']
    if len(st) > ST_FIRST_MAX: return P + b + st + ro + c
    return P + st + b + ro + c


class Near:
    """ground strikes by 0.5-degree cell -> times of the strikes within 150 km of a place"""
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


def read_lines(ND, rewrite=False):
    pf = os.path.join(ND, 'places.jsonl'); L = []; bad = 0
    if os.path.exists(pf):
        for ln in open(pf):
            try: L.append(json.loads(ln))
            except Exception: bad += 1
    if rewrite and bad:                                          # a line cut off by a kill: drop it, that place is redone
        put(pf, ''.join(json.dumps(x, separators=(',', ':')) + '\n' for x in L))
    return L


# ------------------------------------------------------------------ engine copy of the night
def engine_step(ND, state, day, N):
    E = os.path.join(REP, 'engine'); live = opt('live', os.path.join(CFG, 'shell')); snap = os.path.join(ND, 'engine'); W = state['warnings']
    lm, cm = md5(os.path.join(live, 'storm_tracker.py')), md5(os.path.join(E, 'storm_tracker.py'))
    state['live_md5'] = lm; note = 'live engine unchanged since the last sync'
    if '--no-sync' in sys.argv: note = 'engine copy used as it is (--no-sync)'
    elif lm is None:
        W.append('THE LIVE ENGINE FILE %s/storm_tracker.py COULD NOT BE READ - audited with the older copy (md5 %s).' % (live, (cm or '?')[:8]))
        note = 'live engine not readable'
    else:
        new = os.path.join(ND, 'engine.new'); os.makedirs(new, exist_ok=True)
        for f in ('storm_tracker.py', 'storm_tuning.json'):
            if os.path.exists(os.path.join(live, f)): shutil.copyfile(os.path.join(live, f), os.path.join(new, f))
        try: json.load(open(os.path.join(new, 'storm_tuning.json'))); tun_ok = True
        except Exception: tun_ok = False
        if not tun_ok and os.path.exists(os.path.join(E, 'storm_tuning.json')): shutil.copyfile(os.path.join(E, 'storm_tuning.json'), os.path.join(new, 'storm_tuning.json'))
        if lm != cm:
            ok, why = True, ''
            try:
                compile(open(os.path.join(new, 'storm_tracker.py')).read(), 'storm_tracker.py', 'exec')
                sb = N.Sandbox(day, eng_file=os.path.join(new, 'storm_tracker.py')); sb.reset('home', *HOME)
                t0 = state['RS'] // 180 * 180 + 16; good = 0
                for k in range(3):
                    beat(); full, st = sb.run(t0 + k * 180)
                    if full is not None and 'level' in N.compact(full, st, t0 + k * 180): good += 1
                    else: why = sb.last_error
                ok = good == 3
            except Exception as e: ok, why = False, repr(e)
            if ok:
                for f in ('storm_tracker.py', 'storm_tuning.json'):
                    if md5(os.path.join(new, f)) != md5(os.path.join(E, f)):
                        if os.path.exists(os.path.join(E, f)): shutil.copyfile(os.path.join(E, f), os.path.join(E, f + '.prev'))
                        shutil.copyfile(os.path.join(new, f), os.path.join(E, f))
                with open(os.path.join(E, 'SYNC.txt'), 'a') as f:
                    f.write('\n%s  nightly.py: live engine changed %s -> %s, passed the sandbox check, copied\n' % (time.strftime('%Y-%m-%d %H:%M'), (cm or '?')[:8], lm[:8]))
                note = 'live engine CHANGED since the last sync (%s -> %s): new file passed the sandbox check and is the copy now' % ((cm or '?')[:8], lm[:8])
            else:
                W.append('THE LIVE ENGINE CHANGED (md5 %s) BUT THE NEW FILE FAILED THE SANDBOX CHECK (%s) - THIS NIGHT WAS AUDITED WITH THE OLDER COPY (md5 %s), NOT WITH THE ENGINE AS IT IS LIVE.' % (lm[:8], str(why)[:160], (cm or '?')[:8]))
                note = 'live engine changed, re-sync FAILED, older copy used'
        elif tun_ok and md5(os.path.join(new, 'storm_tuning.json')) != md5(os.path.join(E, 'storm_tuning.json')):
            shutil.copyfile(os.path.join(new, 'storm_tuning.json'), os.path.join(E, 'storm_tuning.json'))      # the trainer rewrites it often
        shutil.rmtree(new, ignore_errors=True)
    os.makedirs(snap, exist_ok=True)
    for f in ('storm_tracker.py', 'storm_tuning.json'):
        if os.path.exists(os.path.join(E, f)): shutil.copyfile(os.path.join(E, f), os.path.join(snap, f))
    state['engine_md5'] = md5(os.path.join(snap, 'storm_tracker.py')); state['engine_note'] = note
    import rules as R
    state['rules_md5'] = R.ENGINE_MD5
    if R.ENGINE_MD5 != state['engine_md5']:
        W.append('The rule copy (replay/engine/rules.py) mirrors engine %s, tonight\'s engine is %s: the rows "copy" and "copy %s" use an OLDER RULE COPY until it is brought in line by hand (the row "engine" is right).' % (R.ENGINE_MD5[:8], state['engine_md5'][:8], VARIANT))
    log('engine:', note, '| md5', state['engine_md5'])


# ------------------------------------------------------------------ one place
def spells(ser, test, end):
    """run-length series [[t, value], ...] -> [[from, to], ...] of the stretches where test(value) holds"""
    out = []
    for i, (t, v) in enumerate(ser):
        if v is not None and v != '' and v is not False and test(v):
            b = ser[i + 1][0] if i + 1 < len(ser) else end
            if out and out[-1][1] == t: out[-1][1] = b
            else: out.append([t, b])
    return out


def at(ser, t):
    v = None
    for a, x in ser:
        if a > t: break
        v = x
    return v


def trk_row(full, t, level):
    """tracking database (2026-12-14): every storm the engine placed on this run - followed or dismissed - with the movement it used.
    Scored later against where the storms really went (tracking/tscore.py).  Never allowed to disturb the audit itself."""
    try:
        L = full.get('lightning') or {}; cs = []
        for c in (L.get('tracked') or []) + (L.get('passing') or []):
            if not isinstance(c, dict) or not c.get('pos'): continue
            # 2026-12-23: vel / vsrc = each storm's own movement, so the scorecard sees the radar-forecast movement
            cs.append({k: c[k] for k in ('id', 'pos', 'kind', 'eta_min', 'cpa_km', 'km', 'area_km2', 'max', 'fromEdge', 'stalled', 'vel', 'vsrc', 'fromCore', 'held') if c.get(k) is not None})
        if not cs: return None
        return [int(t), level or 0, L.get('vel_kmh'), L.get('motion_src'), cs, L.get('age_min')]
    except Exception:
        return None


def do_place(p, day, sb, near, w, N, R, S, region, stop):
    name, pset, la, lo = p; tp = time.time(); step = 180
    sb.reset(''.join(ch for ch in name if ch.isalnum()), la, lo)
    rows = []; elog = []; nrun = 0; hold = 0; errs = {}; lv = []; hl = []; gs = []; trk = []
    t = w['RS'] // step * step + 16
    while t <= w['W1']:
        a = bisect.bisect_right(near, t - 6000); b = bisect.bisect_right(near, t + 900)
        if b <= a and t > hold:
            if lv and lv[-1][1]: lv.append([int(t), 0])
            if gs and gs[-1][1] is not None: gs.append([int(t), None])
            t += step; continue
        if time.time() >= stop: return None
        beat()
        full, st = sb.run(t); nrun += 1
        if full is None:
            errs[sb.last_error[:80]] = errs.get(sb.last_error[:80], 0) + 1
            if sb.crash > 20: break
            t += step; continue
        r = N.compact(full, st, t); rows.append(r); elog += sb.new_log(st, t)
        l = r['level'] or 0
        if not lv or lv[-1][1] != l: lv.append([int(t), l])
        tk = trk_row(full, t, l)
        if tk: trk.append(tk)
        h = r.get('hail') or ''
        if (hl[-1][1] if hl else '') != h: hl.append([int(t), h])
        gv = round(r['gust']) if isinstance(r.get('gust'), (int, float)) else None
        if (gs[-1][1] if gs else None) != gv: gs.append([int(t), gv])
        if l >= 2 or (st.get('ann_level') or 0) >= 2 or (st.get('peak') or 0) >= 2: hold = t + 3600
        t += step
    beat()
    tr = S.Truth(day, la, lo, w['RS'], w['W1'])
    tr.arr = [a for a in tr.arr if a[0] >= w['W0']]             # arrivals of this night only
    kx = 111.32 * math.cos(math.radians(la))
    box = [s for s in day.strikes if abs(s[1] - la) < 1.5 and abs(s[2] - lo) < 1.5]
    rules = {}; agree = [0, 0]; same = None
    e_all = [dict(t=e['t'], title=e['title'], siren=e['siren']) for e in elog if e['sent'] and not e['rain']]
    for label, var in RULESETS:
        beat()
        if var is None: alerts = e_all; lvs = [(r['ts'], r['level']) for r in rows]
        else:
            try: cp = R.replay(rows, R.flagset(var), la, lo, box)
            except Exception as e:
                rules[label] = dict(error=repr(e)[:200]); continue
            alerts = cp['alerts']; lvs = [(x['t'], x['level']) for x in cp['runs']]
            if var == '':
                agree = [sum(1 for x in cp['runs'] if x['level'] == x['eng']), len(cp['runs'])]
                c0 = w['RS'] + 7200                              # the first hour of a replay is a cold start: not compared (alerts are only COUNTED from A0, 2.5 h in).
                # 2026-12-15 (later): 2 h, because the 60-minute siren re-arm carries a cold-start difference past the first hour (gS2850E3000 14 Dec).
                # 2026-12-15: was 30 min; at 3 of 832 places the copy and the engine came out of the cold start on different feet (an alert at 30.3 min)
                same = [(a['t'], a['title'], a['siren']) for a in e_all if a['t'] >= c0] == [(a['t'], a['title'], a['siren']) for a in alerts if a['t'] >= c0]
        c, ev, al = S.score_place(tr, alerts, lvs, count=(max(w['A0'], w['RS'] + 1800), w['A1']))
        rules[label] = dict(counts=dict(c), arrivals=ev, alerts=al)
    ea = []
    for e in elog:
        if not e['sent'] or e['rain']: continue
        m = e.get('msg') or ''; g = re.search(r'gusts (now )?up to (\d+)', m)
        ea.append([int(e['t']), e['title'], int(bool(e['siren'])), int(g.group(2)) if g else None, int(bool(g and g.group(1))), int('heavy rain' in m)])
    hi = [[a, b, tr.gs_n(a - 900, b + 3600, 10), int(any(x[2] and a <= x[0] <= b for x in ea))] for a, b in spells(lv, lambda l: l >= 3, w['W1'])]
    return dict(trk=trk, gs=gs, ea=ea, hi=hi, name=name, set=pset, lat=la, lon=lo, region=region(la, lo), runs=nrun, rows=len(rows), secs=round(time.time() - tp, 1),
                crashes=sb.crash, errors=errs, peak=max([x[1] for x in lv] or [0]), agree=agree, same_alerts=same, rules=rules, lv=lv, hail=hl)


# ------------------------------------------------------------------ several places at the same time (2026-12-11)
def _worker(rfd, wfd, day, ef, nr, w, N, R, S, region, stop):
    """one replay process (a fork of the runner, so it shares the recording already read): own engine sandbox; reads one
    place per line from the runner, answers with one result line; leaves when the runner closes the pipe or is gone"""
    _wk[0] = os.getppid()
    fi = os.fdopen(rfd, 'r'); fo = os.fdopen(wfd, 'w')
    sb = None
    for ln in fi:
        p = json.loads(ln)
        try:
            if sb is None: sb = N.Sandbox(day, eng_file=ef)
            res = do_place(p[:4], day, sb, nr.times(p[2], p[3]), w, N, R, S, region, stop)
        except Exception as e:
            res = dict(name=p[0], set=p[1], lat=p[2], lon=p[3], crash=repr(e)[:200] + ' | ' + traceback.format_exc()[-300:]); sb = None
        fo.write(json.dumps(res, separators=(',', ':')) + '\n'); fo.flush()
    os._exit(0)


def parallel(nw, todo, mx, ndone, ND, state, day, ef, nr, w, N, R, S, region, stop):
    """replay the places with nw processes side by side; this (the runner) keeps the lock, hands out the places, writes
    every result line and the half-hourly report.  Returns the reason the night was cut, or None when all are done.
    Plain fork + pipes only (no shared-memory locks: they are not available in every container)."""
    import select
    work = list(todo if mx is None else todo[:mx]); nxt = 0
    cut = 'CUT SHORT (--max-places %d)' % mx if (mx is not None and mx < len(todo)) else None
    W = {}                                                       # pid -> dict(to=file, fd=result fd, buf=bytes, p=place in work or None)
    def start():
        r1, w1 = os.pipe(); r2, w2 = os.pipe()                   # runner -> process, process -> runner
        sys.stdout.flush(); sys.stderr.flush()
        pid = os.fork()
        if pid == 0:
            try:
                os.close(w1); os.close(r2)
                for x in W.values():
                    try: x['to'].close(); os.close(x['fd'])
                    except Exception: pass
                _worker(r1, w2, day, ef, nr, w, N, R, S, region, stop)
            finally: os._exit(1)
        os.close(r1); os.close(w2)
        W[pid] = dict(to=os.fdopen(w1, 'w'), fd=r2, buf=b'', p=None)
    def give(pid):
        nonlocal nxt
        x = W[pid]
        if nxt < len(work) and not stopping[0]:
            x['p'] = work[nxt]; nxt += 1
            try: x['to'].write(json.dumps(x['p']) + '\n'); x['to'].flush()
            except Exception: pass                               # a dead process shows as end-of-file below
    def drop(pid):
        x = W.pop(pid)
        try: x['to'].close()
        except Exception: pass
        try: os.close(x['fd'])
        except Exception: pass
        try: _, st = os.waitpid(pid, 0)
        except Exception: st = None
        return st
    got = 0; fails = 0; last_rep = time.time(); respawn = 0; stopping = [False]
    def take(p, res):
        nonlocal got, fails, last_rep, cut
        got += 1
        if not mine(): log('the lock is no longer mine; leaving without writing'); os._exit(0)
        with open(os.path.join(ND, 'places.jsonl'), 'a') as f: f.write(json.dumps(res, separators=(',', ':')) + '\n')
        fails = fails + 1 if 'crash' in res else 0
        c = ((res.get('rules') or {}).get('engine') or {}).get('counts') or {}
        log('%3d/%d (%s) %-14s runs %3d %5.1f s  peak L%s  arrivals %d  alerts %d  %s' % (got, len(todo), p[1], p[0], res.get('runs') or 0, res.get('secs') or 0,
            res.get('peak'), c.get('arrivals', 0), c.get('alerts', 0), 'CRASHED ' + res['crash'][:80] if 'crash' in res else ''))
        if fails >= 10:
            state['problems'].append('ten places in a row crashed: the audit was stopped'); cut = 'STOPPED (ten places in a row crashed)'; stopping[0] = True
        if time.time() - last_rep > 1800:
            last_rep = time.time(); finish(ND, state, 'STILL RUNNING (%d of %d places done)' % (got + ndone, ndone + len(todo)), S)
    for _ in range(min(nw, len(work))): start()
    log('%d replay processes side by side' % len(W))
    for pid in list(W): give(pid)
    while W and any(x['p'] is not None for x in W.values()):
        beat()
        if time.time() >= stop and not stopping[0]:
            cut = 'CUT SHORT at %s (stop time)' % hm(time.time()); stopping[0] = True
        rd, _, _ = select.select([x['fd'] for x in W.values()], [], [], 5)
        for pid in [k for k, x in W.items() if x['fd'] in rd]:
            x = W[pid]
            try: d = os.read(x['fd'], 1 << 20)
            except OSError: d = b''
            if not d:                                            # the process is gone (killed, out of memory)
                p = x['p']; st = drop(pid)
                if p is not None: take(p, dict(name=p[0], set=p[1], lat=p[2], lon=p[3], crash='the replay process died at this place (wait status %s)' % st))
                if respawn < 10 and not stopping[0] and nxt < len(work):
                    respawn += 1; start(); log('a replay process died; a new one was started')
                    give([k for k in W if W[k]['p'] is None][-1])
                continue
            x['buf'] += d
            while b'\n' in x['buf']:
                ln, x['buf'] = x['buf'].split(b'\n', 1)
                res = json.loads(ln); p = x['p']; x['p'] = None
                if res is None:
                    if not stopping[0]: cut = 'CUT SHORT at %s (stop time)' % hm(time.time()); stopping[0] = True
                else: take(p, res)
                give(pid)
    if not W and nxt < len(work) and not stopping[0]:
        state['problems'].append('all replay processes died: the audit was stopped'); cut = 'STOPPED (all replay processes died)'
    for pid in list(W): drop(pid)
    return cut


# ------------------------------------------------------------------ station reports against the engine (own section, own columns)
def station_score(w, flds, lines):
    """Weather Service stations (SYNOP) + airports (METAR) against the engine replayed at the station's own position
    (the audited place within 5 km).  Separate from the lightning score: nothing here changes a false/ok verdict."""
    sys.path.insert(0, REP)
    import stations as ST
    t0, t1 = max(w['W0'], w['RS']), w['W1']
    obs, st = ST.load(flds, t0, t1)
    places = [x for x in lines if 'lv' in x]
    R = collections.defaultdict(lambda: collections.Counter()); lists = collections.defaultdict(list)
    out = dict(reports=dict(st['reports']), observations=len(obs), stations=len(set(o['id'] for o in obs)), undecoded=dict(st['undecoded']), outliers=st['outliers'][:20], nil=st['nil'],
               gust_min=GUST_MIN, rain_min=RAIN_MIN)
    by = collections.defaultdict(list)
    for o in obs: by[o['id']].append(o)
    pl = {}
    for sid, L in by.items():
        o = L[0]; best = min(places, key=lambda p: km(p['lat'], p['lon'], o['lat'], o['lon']), default=None)
        if best is not None and km(best['lat'], best['lon'], o['lat'], o['lon']) <= 5: pl[sid] = best
    out['stations_with_place'] = len(pl)
    tag = lambda o: '%s %s%s' % (o['id'], o['name'][:20], ' (position uncertain)' if o['pos_doubt'] else '')
    gerr = collections.defaultdict(list); gw = []; aerr = []
    for sid, L in sorted(by.items()):
        p = pl.get(sid); wxs = any(o['wx_reported'] for o in L)
        for o in L:
            if o['thunder'] or o['hail'] or o['hail_maybe']:
                if p is None: R['ALL']['not_audited'] += 1; lists['not_audited'].append('%s %s %s' % (tag(o), dhm(o['t']), ST.wxword(o)))
        if p is None: continue
        rg = p['region']; lv = p.get('lv') or []; hl = p.get('hail') or []; gs = p.get('gs') or []; ea = p.get('ea') or []
        sp2 = spells(lv, lambda l: l >= 2, t1)
        for o in L:
            t = o['t']
            if o['thunder'] and t - (o['th_min'] or 10) * 60 < w['RS'] + 1800: R['ALL']['th_before_replay'] += 1      # the engine was not running yet: not judged
            elif o['thunder']:                                                           # ---- thunder truth
                a = t - (o['th_min'] or 10) * 60; hit = [x for x in sp2 if x[0] <= t + 300 and x[1] >= a]
                for k in (rg, 'ALL'): R[k]['th'] += 1; R[k]['th_hit'] += bool(hit)
                if hit:
                    lead = max(0, round((t - hit[0][0]) / 60))
                    for k in (rg, 'ALL'): R[k].setdefault('th_leads', []); R[k]['th_leads'].append(lead)
                    lists['th_ok'].append('%s %s "%s": engine at "Approaching" or higher since %d min' % (tag(o), dhm(t), o['ww'], lead))
                else: lists['th_miss'].append('%s %s "%s" (%s): engine level %s' % (tag(o), dhm(t), o['ww'], 'at report time' if o['th_min'] == 10 else 'in the past hour', at(lv, t) or 0))
            if o['hail'] or o['hail_maybe']:                                             # ---- hail truth: every case
                words = sorted(set(str(v) for a_, v in hl if t - 3600 <= a_ <= t + 300 and v) | ({str(at(hl, t - 3600))} if at(hl, t - 3600) else set()))
                for k in (rg, 'ALL'): R[k]['hail_reports'] += 1
                lists['hail'].append('%s %s "%s"%s: engine hail word in the hour before: %s; engine level %s' % (tag(o), dhm(t), o['ww'], '' if o['hail'] else ' (code also covers snow pellets / mixed)',
                                     '/'.join(words) or 'none (engine not looking)', max([at(lv, t) or 0] + [l for a_, l in lv if t - 3600 <= a_ <= t])))
            if o['gust_kmh'] is not None:                                                # ---- gust: forecast figure against measured
                f = at(gs, t)
                if f is not None:
                    e = f - o['gust_kmh']; gerr[rg].append(e); gerr['ALL'].append(e)
                    if (at(lv, t) or 0) >= 2: gerr['ALL while warning'].append(e)
                    gw.append((abs(e), '%s %s: engine forecast gust figure %d, measured %d km/h (%s)' % (tag(o), dhm(t), f, o['gust_kmh'], {'10min': 'highest of the 10 min before', 'period': 'highest of the past hours', 'metar': 'airport report'}.get(o['gust_kind']))))
            if o['rain_h'] and (o['rain_mm'] or 0) >= RAIN_MIN:                           # ---- rain: a table, not a score
                a = t - o['rain_h'] * 3600; al = [x for x in ea if a <= x[0] <= t]
                lists['rain'].append('%s %s: %.1f mm in %d h; engine highest level %d, %d alerts, %d of them said "heavy rain"' % (tag(o), dhm(t), o['rain_mm'], o['rain_h'],
                                     max([at(lv, a) or 0] + [l for a_, l in lv if a <= a_ <= t]), len(al), sum(x[5] for x in al)))
        for x in ea:                                                                     # alerts that quote a gust figure
            if x[3] is None: continue
            m = [o['gust_kmh'] for o in L if o['gust_kmh'] is not None and x[0] - 3600 <= o['t'] <= x[0] + 3 * 3600]
            if m: aerr.append((x[3] - max(m), '%s %s "%s"%s: said gusts %sup to %d, highest measured from 1 h before to 3 h after: %d km/h (%d reports)' % (tag(L[0]), dhm(x[0]), x[1], ' SIREN' if x[2] else '', 'NOW ' if x[4] else '', x[3], max(m), len(m))))
        if wxs:                                                                          # ---- engine high with nothing at the station
            for a, b, n10, siren in p.get('hi') or []:
                near = [o for o in L if a - 1800 <= o['t'] <= b + 3600 and o['wx_reported']]
                for k in (rg, 'ALL'): R[k]['hi_spells'] += 1
                if not near:
                    for k in (rg, 'ALL'): R[k]['hi_no_report'] += 1
                elif any(o['thunder'] or o['thunder_vc'] or o['thunder_past'] for o in near) or n10:
                    for k in (rg, 'ALL'): R[k]['hi_supported'] += 1
                else:
                    for k in (rg, 'ALL'): R[k]['unsupported'] += 1
                    lists['unsupported'].append('%s: engine at "Imminent" or higher %s-%s%s; station said no thunder in %d reports, no ground strike within 10 km' % (tag(L[0]), dhm(a), hm(b), ' with SIREN' if siren else '', len(near)))
            for a, b in spells(hl, lambda v: v == 'likely', t1):
                near = [o for o in L if a - 1800 <= o['t'] <= b + 3600 and o['wx_reported']]
                k2 = 'likely_unchecked' if not near else 'likely_with_hail' if any(o['hail'] or o['hail_maybe'] for o in near) else 'likely_no_hail'
                for k in (rg, 'ALL'): R[k][k2] += 1
                if k2 == 'likely_no_hail': lists['likely_no_hail'].append('%s: engine "hail likely" %s-%s, station reported no hail in %d reports' % (tag(L[0]), dhm(a), hm(b), len(near)))
    G = {}
    for k, v in gerr.items():
        G[k] = dict(n=len(v), bias=round(sum(v) / len(v), 1), typical=round(sorted(abs(x) for x in v)[len(v) // 2], 1), over20=sum(1 for x in v if x >= 20), under20=sum(1 for x in v if x <= -20))
    out.update(regions={k: dict(v) for k, v in R.items()}, gust=G, gust_worst=[x[1] for x in sorted(gw, reverse=True)[:8]],
               alert_gust=dict(n=len(aerr), bias=round(sum(x[0] for x in aerr) / len(aerr), 1) if aerr else None, worst=[x[1] for x in sorted(aerr, reverse=True)[:8]]),
               lists={k: v for k, v in lists.items()})
    return out


def station_text(M):
    L = []; A = (M.get('regions') or {}).get('ALL', {}); f = lambda k: A.get(k, 0); ls = M.get('lists') or {}
    L.append('STATION REPORTS AGAINST THE ENGINE   (Weather Service stations + airports; the engine replayed at the station itself; separate from the lightning score above)')
    L.append('  %d observations from %d stations decoded (%s reports read, %d empty); %d stations had the engine replayed at their position.' % (M['observations'], M['stations'], '+'.join('%d %s' % (v, k) for k, v in sorted(M['reports'].items())), M['nil'], M['stations_with_place']))
    if M.get('undecoded') or M.get('outliers'): L.append('  left out, not guessed: undecodable groups %s; values outside the sanity ranges: %s' % (M.get('undecoded') or 'none', '; '.join(M.get('outliers') or []) or 'none'))
    L.append('  A station is replayed when it reported thunder, hail, a gust of %d km/h or more, or rain, and had lightning within 150 km.' % M['gust_min'])
    L.append('  THUNDER  station reported a thunderstorm: %d reports; engine at "Approaching" or higher at that time: %d of %d%s.  Reports at stations not replayed tonight: %d' % (
        f('th'), f('th_hit'), f('th'), (', since %s min (median)' % sorted(A['th_leads'])[len(A['th_leads']) // 2]) if A.get('th_leads') else '', f('not_audited')))
    for x in (ls.get('th_miss') or [])[:12]: L.append('     MISSED   ' + x)
    for x in (ls.get('th_ok') or [])[:12]: L.append('     ok       ' + x)
    for x in (ls.get('not_audited') or [])[:8]: L.append('     not replayed: ' + x)
    L.append('  ENGINE HIGH, STATION QUIET  engine at "Imminent" or higher at a station that reports weather: %d spells; %d supported (thunder reported or a ground strike within 10 km), %d UNSUPPORTED, %d with no report in time' % (f('hi_spells'), f('hi_supported'), f('unsupported'), f('hi_no_report')))
    for x in (ls.get('unsupported') or [])[:12]: L.append('     ' + x)
    L.append('  HAIL  reports of hail: %d (every one listed).  Engine "hail likely" spells at stations that report weather: %d with hail reported, %d with NO hail reported, %d with no report in time' % (f('hail_reports'), f('likely_with_hail'), f('likely_no_hail'), f('likely_unchecked')))
    for x in ls.get('hail') or []: L.append('     ' + x)
    for x in (ls.get('likely_no_hail') or [])[:10]: L.append('     ' + x)
    L.append('  GUSTS  the engine quotes a FORECAST (highest gust of the next 3 hours); stations measure the highest gust of the 10 min before the hour, so peaks between reports are missed.')
    G = M.get('gust') or {}
    if not G: L.append('     no station gust at a time the engine was running')
    for k in ['ALL', 'ALL while warning'] + sorted(x for x in G if not x.startswith('ALL')):
        if k in G: L.append('     %-18s %4d pairs: forecast minus measured on average %+.0f km/h, typical error %.0f km/h, forecast 20+ too high: %d, 20+ too low: %d' % (k, G[k]['n'], G[k]['bias'], G[k]['typical'], G[k]['over20'], G[k]['under20']))
    for x in (M.get('gust_worst') or [])[:5]: L.append('     worst: ' + x)
    ag = M.get('alert_gust') or {}
    L.append('     alerts that quoted a gust figure and can be checked: %d%s' % (ag.get('n', 0), '' if not ag.get('n') else '; quoted minus highest measured on average %+.0f km/h' % ag['bias']))
    for x in (ag.get('worst') or [])[:5]: L.append('     most overstated: ' + x)
    L.append('  RAIN  stations only send 6-, 12- or 24-hour TOTALS: too coarse to judge "heavy rain" wording, so this is a list, not a score (%d totals of %d mm or more)' % (len(ls.get('rain') or []), M['rain_min']))
    for x in (ls.get('rain') or [])[:20]: L.append('     ' + x)
    rg = sorted(k for k in (M.get('regions') or {}) if k != 'ALL')
    if rg:
        L.append('  PER REGION (counts)  thunder reports / engine had it | engine-high spells: supported / unsupported | hail reports | "hail likely" without hail')
        for k in rg:
            c = M['regions'][k]; g = lambda n: c.get(n, 0)
            L.append('     %-14s %d / %d | %d / %d | %d | %d' % (k, g('th'), g('th_hit'), g('hi_supported'), g('unsupported'), g('hail_reports'), g('likely_no_hail')))
    return L


# ------------------------------------------------------------------ report
def pct(a, b): return '%d of %d%s' % (a, b, ' (%d %%)' % round(100.0 * a / b) if b else '')


def build_report(ND, state, status, S):
    w = state; night = state['night']
    plan = json.load(open(os.path.join(ND, 'plan.json'))) if os.path.exists(os.path.join(ND, 'plan.json')) else []
    lines = read_lines(ND); ok = [x for x in lines if 'rules' in x]; failed = [x for x in lines if 'rules' not in x]
    names = SETNAME; scope = SCOPE
    tot = {}; npl = collections.Counter()
    for x in ok:
        for label, r in x['rules'].items():
            if 'counts' not in r: continue
            for sc in (x['region'], scope[x['set']], 'ALL'): S.add(tot.setdefault((sc, label), {}), r['counts'])
        for sc in (x['region'], scope[x['set']], 'ALL'): npl[sc] += 1
    L = []
    L.append('NATIONAL STORM AUDIT - night of %s        %s, written %s' % (night, status, time.strftime('%a %d %b %H:%M')))
    for x in state.get('warnings') or []: L.append('!! ' + x)
    L.append('')
    if not state.get('strikes'):
        L.append('No lightning anywhere in the recording between %s and %s: nothing to audit tonight.' % (dhm(w['RS']), dhm(w['W1'])))
    cov = {}
    L.append('Storm arrivals scored: %s to %s SA time.  Alerts counted: %s to %s (two hours earlier, so each has its two hours of follow-up).' % (dhm(max(w['W0'], w['RS'])), dhm(w['W1']), dhm(max(w['A0'], w['RS'] + 1800)), dhm(w['A1'])))
    L.append('Recording read: %s  (%d ground strikes, %d lightning pictures).' % (', '.join(os.path.basename(f) for f in state.get('folders') or []) or 'no day folder found', state.get('strikes') or 0, state.get('li') or 0))
    if w['RS'] > w['W1'] - 102600: L.append('The national recorder only started %s, so this night is shorter than 24 hours.' % dhm(REC_LIVE))
    L.append('Engine audited: storm_tracker.py md5 %s  (%s).  Rule copy mirrors %s.' % (state.get('engine_md5'), state.get('engine_note'), (state.get('rules_md5') or '?')[:8]))
    L.append('')
    L.append('WHAT WAS COVERED')
    for s in ORDER:
        pl = [p for p in plan if p[1] == s]; act = [p for p in pl if p[4]]; dn = set(x['name'] for x in lines if x['set'] == s)
        cov[s] = dict(planned=len(pl), with_lightning=len(act), audited=len([p for p in act if p[0] in dn]), not_reached=len([p for p in act if p[0] not in dn]))
        L.append('  (%s) %-44s %3d places, %3d with lightning within 150 km, %3d audited, %3d NOT REACHED' % (s, names[s], len(pl), len(act), cov[s]['audited'], cov[s]['not_reached']))
    secs = sum(x.get('secs') or 0 for x in lines); runs = sum(x.get('runs') or 0 for x in lines)
    L.append('  %d engine runs in %.0f min of work (%.1f s per audited place, %.2f s per run); started %s' % (runs, secs / 60, secs / max(1, len(lines)), secs / max(1, runs), ', '.join(hm(t) for t in state.get('launches') or [])))
    if len(state.get('launches') or []) > 1: L.append('  the runner was restarted %d time(s) and continued from its result lines' % (len(state['launches']) - 1))
    if sum(c['not_reached'] for c in cov.values()): L.append('  Places not reached are left out of tonight\'s figures and are not carried into the next night.')
    ag = [sum(x['agree'][0] for x in ok), sum(x['agree'][1] for x in ok)]; same = sum(1 for x in ok if x.get('same_alerts'))
    L.append('')
    L.append('THE TWO-STEP TARGET  (early warning at least 60 min before the first strike within 8 km; confirmed warning at least 30 min before)')
    two = {}
    for label, var in RULESETS:
        if label == 'copy': continue
        c = tot.get(('ALL', label), {}); f = lambda k: c.get(k, 0)
        two[label] = dict(arrivals=f('arrivals'), early60=f('early60'), conf30=f('conf30'), arr_full=f('arr_full'), warned=f('warned'))
        L.append('  %-22s %d storm arrivals; early: %s; confirmed: %s; no announcement at all before the first strike: %d' % (
            'rules as coded:' if var is None else 'parked change %s:' % var, f('arrivals'), pct(f('early60'), f('arr_full')), pct(f('conf30'), f('arr_full')), f('arrivals') - f('warned')))
        L.append('  %-22s %d alerts (%d with siren): false %d (of which nothing within 10 km: %d), duplicates %d, late %d; all-clears %d, later than 60 min: %d%s' % (
            '', f('alerts'), f('sirens'), f('false'), f('false_far'), f('duplicate'), f('late'), f('clear_n'), f('clear_late'),
            (', median %s min after the last lightning' % S.med(c.get('clear_min') or [])) if c.get('clear_min') else ''))
        try:                                                     # 2026-12-15 (user): single stray strikes stay counted above; storms of 2+ strikes get their own line
            ar2 = [e for x in ok for e in ((x.get('rules') or {}).get(label) or {}).get('arrivals') or [] if not e.get('cont') and e.get('n8') is not None]
            if ar2:
                big = [e for e in ar2 if e['n8'] >= 2]; fl2 = [e for e in big if not e.get('limited')]; wn = lambda E: sum(1 for e in E if (e.get('first_alert_lead') or 0) > 0)
                one = [e for e in ar2 if e['n8'] < 2]
                L.append('  %-22s of them with 2 or more strikes within 8 km in the next half hour: %d; early: %s; confirmed: %s; no announcement: %d      (a single strike only: %d arrivals, %d of them unannounced)' % (
                    '', len(big), pct(sum(1 for e in fl2 if e.get('early60')), len(fl2)), pct(sum(1 for e in fl2 if e.get('confirmed30')), len(fl2)), len(big) - wn(big), len(one), len(one) - wn(one)))
                two[label]['arr2'] = len(big); two[label]['arr2_unwarned'] = len(big) - wn(big)
        except Exception as e_: L.append('  (2+ strike line failed: %r)' % e_)
    if ok:
        L.append('  rule copy against the engine: level equal on %d of %d runs, same alerts at %d of %d places%s' % (ag[0], ag[1], same, len(ok),
                 '' if (ag[0] == ag[1] and same == len(ok)) else '   <-- THE RULE COPY DIFFERS FROM THE ENGINE: read the "copy" rows with care'))
        L.append('')
        L.append('PER REGION AND PER PLACE SET   (columns explained at the head of replay/nat_score.py)')
        L.append(S.HEAD); L.append('-' * len(S.HEAD))
        scs = sorted(set(k[0] for k in tot if k[0] != 'ALL' and not k[0].startswith('set:'))) + [scope[s] for s in ORDER if npl[scope[s]]] + ['ALL']
        for sc in scs:
            for label, var in RULESETS:
                if (sc, label) in tot: L.append(S.line(sc.replace('set:', '='), label, npl[sc], tot[(sc, label)]))
            L.append('')
    # two scorecards (2026-12-13): the strict figures above stay; the two-tier ones are shown next to them (definitions: head of replay/nat_score.py)
    cards = {}
    def card(sc, label):
        c = tot.get((sc, label), {}); f = lambda k: c.get(k, 0)
        return dict(places=npl.get(sc, 0), places_with_two_tier=f('t2_places'), alerts=f('alerts'), sirens=f('sirens'), headsup=f('hu'), specific=f('sp'),
                    strict=dict(false=f('false'), false_sirens=f('false_sirens'), false_headsup=f('hu_false'), false_specific=f('sp_false')),
                    two_tier=dict(false=f('t2_false'), false_sirens=f('t2_false_sirens'), false_headsup=f('hu_t2_false'), false_specific=f('sp_t2_false'),
                                  ok_ground=f('t2_ok_ground'), headsup_near_miss=f('t2_near_miss'), false_none_near=f('t2_false_far')))
    L.append('FALSE ALERTS ON BOTH SCORECARDS  (strict = as always; two-tier = a ground strike within 8 km in the next 120 min also makes an alert good,')
    L.append('and a heads-up - "Storm approaching", the 1-hour notice, no siren - is fair when lightning comes within 15 km)')
    for label, var in RULESETS:
        if label == 'copy': continue
        x = card('ALL', label); cards[label] = {'ALL': x}
        nm = 'rules as coded:' if var is None else 'parked change %s:' % var
        if not x['alerts']: L.append('  %-22s no alerts' % nm); continue
        if x['places_with_two_tier'] < x['places']:
            L.append('  %-22s strict: false %d, false sirens %d of %d.  Two-tier: NOT COMPLETE - %d of %d places were scored before the two-tier counters existed' % (
                nm, x['strict']['false'], x['strict']['false_sirens'], x['sirens'], x['places'] - x['places_with_two_tier'], x['places'])); continue
        L.append('  %-22s strict:   false %d of %d alerts, FALSE SIRENS %d of %d   (heads-ups false %d of %d, specific false %d of %d)' % (
            nm, x['strict']['false'], x['alerts'], x['strict']['false_sirens'], x['sirens'], x['strict']['false_headsup'], x['headsup'], x['strict']['false_specific'], x['specific']))
        L.append('  %-22s two-tier: false %d of %d alerts, FALSE SIRENS %d of %d   (heads-ups false %d, specific false %d; made good by a ground strike within 8 km: %d; near-miss heads-ups: %d)' % (
            '', x['two_tier']['false'], x['alerts'], x['two_tier']['false_sirens'], x['sirens'], x['two_tier']['false_headsup'], x['two_tier']['false_specific'], x['two_tier']['ok_ground'], x['two_tier']['headsup_near_miss']))
    if ok and tot.get(('ALL', 'engine'), {}).get('t2_places', 0) >= npl.get('ALL', 0):
        L.append('  %-22s %6s %6s | %-13s %-13s | %-15s %-15s | %9s %9s' % ('rules as coded, by', 'alerts', 'sirens', 'false strict', 'false 2-tier', 'f.sirens strict', 'f.sirens 2-tier', 'ok/ground', 'near-miss'))
        for sc in sorted(set(k[0] for k in tot if k[0] != 'ALL' and not k[0].startswith('set:'))) + [scope[s] for s in ORDER if npl[scope[s]]] + ['ALL']:
            x = card(sc, 'engine'); cards['engine'][sc] = x
            L.append('  %-22s %6d %6d | %-13d %-13d | %-15d %-15d | %9d %9d' % (sc.replace('set:', '='), x['alerts'], x['sirens'], x['strict']['false'], x['two_tier']['false'],
                     x['strict']['false_sirens'], x['two_tier']['false_sirens'], x['two_tier']['ok_ground'], x['two_tier']['headsup_near_miss']))
    L.append('')
    # stations (own section; the old airport check is part of it now)
    try: M = station_score(w, state.get('folders') or [], lines); L += station_text(M)
    except Exception as e:
        M = dict(error=repr(e) + ' | ' + traceback.format_exc()[-400:]); L.append('STATION REPORTS AGAINST THE ENGINE'); L.append('  could not be scored: ' + M['error'])
    # worst ten
    def bad(x):
        c = (x['rules'].get('engine') or {}).get('counts') or {}
        return 3 * (c.get('arrivals', 0) - c.get('warned', 0)) + c.get('false', 0) + 0.5 * c.get('duplicate', 0) + c.get('late', 0) + c.get('clear_late', 0)
    worst = [x for x in sorted(ok, key=bad, reverse=True) if bad(x) > 0][:10]
    L.append('')
    L.append('THE TEN WORST PLACES  (3 points per arrival with no announcement before it, 1 per false or late alert or late all-clear, half per duplicate)')
    if not worst: L.append('  none: no place had a missed arrival, a false, late or duplicate alert')
    for x in worst:
        r = x['rules']['engine']; c = r['counts']
        L.append('  %s  %.3f %.3f  %s  - %.1f points: %d arrivals (%d without warning), %d alerts, %d false, %d duplicate, %d late, %d late all-clear' % (
            x['name'], x['lat'], x['lon'], x['region'], bad(x), c.get('arrivals', 0), c.get('arrivals', 0) - c.get('warned', 0), c.get('alerts', 0), c.get('false', 0), c.get('duplicate', 0), c.get('late', 0), c.get('clear_late', 0)))
        for e in r['arrivals']:
            L.append('       storm arrived %s (%s): first announcement %s min before, first siren %s min before; early %s, confirmed %s' % (
                e['arrive'], e['how'], e['first_alert_lead'], e['first_siren_lead'], 'yes' if e['early60'] else 'NO', 'yes' if e['confirmed30'] else 'NO'))
        for a in r['alerts'][:30]: L.append('       %s  %-30s %-5s %s' % (a[0], a[1], 'SIREN' if a[2] else '', a[3]))
        if len(r['alerts']) > 30: L.append('       ... %d more alerts' % (len(r['alerts']) - 30))
    L.append('')
    L.append('WHAT WENT WRONG IN THE AUDIT ITSELF')
    tr = [x for x in ok if x.get('crashes') or x.get('errors')]
    if not (failed or tr or state.get('problems')): L.append('  nothing: no crash, every engine run completed')
    for x in failed: L.append('  %s: the audit of this place crashed: %s' % (x['name'], x.get('crash')))
    for x in tr[:20]: L.append('  %s: %d of %d engine runs failed: %s' % (x['name'], x.get('crashes') or 0, x['runs'], '; '.join('%s x%d' % kv for kv in (x.get('errors') or {}).items())[:200]))
    for x in state.get('problems') or []: L.append('  ' + x)
    txt = '\n'.join(L) + '\n'
    put(os.path.join(ND, 'report.txt'), txt)
    put(os.path.join(ND, 'report.json'), dict(night=night, status=status, written=time.time(), window={k: w[k] for k in ('W0', 'W1', 'A0', 'A1', 'RS')}, state=state, coverage=cov,
        totals={'%s|%s' % k: v for k, v in tot.items()}, places_per_scope=dict(npl), two_tier=two, scorecards=cards, copy_check=dict(level=ag, same_alerts=[same, len(ok)]), stations=M,
        worst=[dict(name=x['name'], lat=x['lat'], lon=x['lon'], region=x['region'], points=bad(x), engine=x['rules']['engine']) for x in worst],
        failed=failed, runs=runs, secs=secs))
    return txt, tot, npl, cov, M


HCOLS = ['night', 'scope', 'status', 'places', 'arrivals', 'warned', 'arr_full', 'early60', 'conf30', 'lead_med', 'alerts', 'sirens', 'false', 'false_far', 'duplicate',
         'late', 'clear_n', 'clear_late', 'clear_med', 'x32_early60', 'x32_conf30', 'x32_alerts', 'x32_false', 'x32_duplicate',
         'planned', 'with_lightning', 'audited', 'not_reached', 'ts_reports_checked', 'ts_engine_l2', 'engine_md5', 'minutes',
         'st_thunder_reports', 'st_thunder_engine_l2', 'st_engine_high_unsupported', 'st_hail_reports', 'st_hail_likely_no_hail', 'st_gust_pairs', 'st_gust_bias', 'st_gust_typical_err',
         'false_sirens', 't2_false', 't2_false_sirens', 't2_near_miss', 't2_ok_ground', 'x32_t2_false', 'x32_t2_false_sirens', 't2_places']      # two scorecards (2026-12-13): new columns only at the END


def history(night, status, state, tot, npl, cov, M, S):
    hf = os.path.join(ROOT, 'history.csv'); old = []
    if os.path.exists(hf): old = [ln for ln in open(hf).read().splitlines()[1:] if ln and not ln.startswith(night + ',')]
    old = [ln + ',' * (len(HCOLS) - 1 - ln.count(',')) for ln in old]                # lines written before columns were added: pad, the old values stay where they are
    new = []
    for sc in ['ALL'] + sorted(set(k[0] for k in tot if k[0] != 'ALL')):
        c = tot.get((sc, 'engine'), {}); x = tot.get((sc, 'copy ' + VARIANT), {}); f = lambda k: c.get(k, 0)
        row = dict(night=night, scope=sc, status=status.split()[0], places=npl.get(sc, 0), lead_med=S.med(c.get('leads') or []), clear_med=S.med(c.get('clear_min') or []),
                   x32_early60=x.get('early60', 0), x32_conf30=x.get('conf30', 0), x32_alerts=x.get('alerts', 0), x32_false=x.get('false', 0), x32_duplicate=x.get('duplicate', 0))
        for k in ('arrivals', 'warned', 'arr_full', 'early60', 'conf30', 'alerts', 'sirens', 'false', 'false_far', 'duplicate', 'late', 'clear_n', 'clear_late'): row[k] = f(k)
        row['false_sirens'] = f('false_sirens'); row['t2_places'] = f('t2_places')
        if f('t2_places') >= npl.get(sc, 0):                                           # two-tier columns stay EMPTY when part of the night was scored before the counters existed
            for k in ('t2_false', 't2_false_sirens', 't2_near_miss', 't2_ok_ground'): row[k] = f(k)
            if x.get('t2_places', 0) >= npl.get(sc, 0): row.update(x32_t2_false=x.get('t2_false', 0), x32_t2_false_sirens=x.get('t2_false_sirens', 0))
        sr = (M.get('regions') or {}).get(sc); sg = (M.get('gust') or {}).get(sc)
        if sr is not None or sg is not None:
            sr = sr or {}; sg = sg or {}
            row.update(st_thunder_reports=sr.get('th', 0), st_thunder_engine_l2=sr.get('th_hit', 0), st_engine_high_unsupported=sr.get('unsupported', 0), st_hail_reports=sr.get('hail_reports', 0),
                       st_hail_likely_no_hail=sr.get('likely_no_hail', 0), st_gust_pairs=sg.get('n', 0), st_gust_bias=sg.get('bias'), st_gust_typical_err=sg.get('typical'))
        if sc == 'ALL':
            row.update(planned=sum(v['planned'] for v in cov.values()), with_lightning=sum(v['with_lightning'] for v in cov.values()), audited=sum(v['audited'] for v in cov.values()),
                       not_reached=sum(v['not_reached'] for v in cov.values()),
                       engine_md5=(state.get('engine_md5') or '')[:8], minutes=round((time.time() - (state.get('launches') or [time.time()])[0]) / 60))
        new.append(','.join('' if row.get(k) is None else str(row.get(k, '')) for k in HCOLS))
    put(hf, '\n'.join([','.join(HCOLS)] + sorted(old + new)) + '\n')


def finish(ND, state, status, S, www=True):
    txt, tot, npl, cov, M = build_report(ND, state, status, S)
    final = not status.startswith('STILL')
    if final:
        history(state['night'], status, state, tot, npl, cov, M, S)
        put(os.path.join(ND, 'done.json'), dict(t=time.time(), status=status))
        try:                                          # tracking database: truth tracks + this night's claims + scorecard, on its own, after the audit
            tn = os.path.join(os.path.dirname(HERE), 'tracking', 'tnight.py')
            if ROOT == HERE and os.path.exists(tn):
                subprocess.Popen([sys.executable, tn, state['night']], stdout=open(os.path.join(ND, 'tracking.log'), 'a'), stderr=subprocess.STDOUT, start_new_session=True)
        except Exception as e: log('tracking database not started:', e)
        shutil.rmtree(os.path.join(ND, 'engine'), ignore_errors=True); shutil.rmtree(os.path.join(ND, 'engine.new'), ignore_errors=True)
    dst = opt('www', os.path.join(CFG, 'www', 'storm', 'national_audit.txt') if (ROOT == HERE and LIVE_COPY) else None)
    if www and dst and os.path.isdir(os.path.dirname(dst)):
        try: put(dst, txt)
        except Exception as e: log('www copy failed:', e)
    return txt


def housekeeping(night, S):
    """finish older nights that were left unfinished; delete resume files older than 14 days (only inside ROOT)"""
    for d in sorted(os.listdir(ROOT)):
        ND = os.path.join(ROOT, d)
        if not re.match(r'^\d{4}-\d\d-\d\d$', d) or not os.path.isdir(ND) or d >= night: continue
        if os.path.exists(os.path.join(ND, 'state.json')) and not os.path.exists(os.path.join(ND, 'done.json')):
            try:
                st = json.load(open(os.path.join(ND, 'state.json')))
                finish(ND, st, 'CUT SHORT (the runner stopped during that night and was not started again before 05:30)', S, www=False)
                log('older night', d, 'closed with what it had')
            except Exception as e: log('could not close older night', d, repr(e))
        age = (calendar.timegm(time.strptime(night, '%Y-%m-%d')) - calendar.timegm(time.strptime(d, '%Y-%m-%d'))) / 86400
        if age > 14:
            for f in ('places.jsonl', 'plan.json'):
                try: os.remove(os.path.join(ND, f))
                except FileNotFoundError: pass
            shutil.rmtree(os.path.join(ND, 'engine'), ignore_errors=True)


# ------------------------------------------------------------------ main
def main():
    try:                                              # 2026-12-14: keep the GitHub hand-over loop alive across restarts (does nothing until the
        _sa = '/share/gh_replay_pi/start_auto.py'      # GitHub login has been placed in /share/gh_replay_pi/ghcfg - see start_auto.py)
        if ROOT == HERE and os.path.exists(_sa) and os.path.exists('/share/gh_replay_pi/ghcfg/hosts.yml'):
            subprocess.run([sys.executable, _sa], timeout=20)
    except Exception: pass
    if '--help' in sys.argv or '-h' in sys.argv: print(__doc__); return
    now = time.time()
    night = opt('night') or night_of(now)
    if not opt('night'):                                         # 2026-12-11: every night runs until it is finished, so an
        try:                                                     # older night that is still unfinished is continued first
            for d in sorted(os.listdir(ROOT)):
                if (re.match(r'^\d{4}-\d\d-\d\d$', d) and d < night and os.path.exists(os.path.join(ROOT, d, 'state.json'))
                        and not os.path.exists(os.path.join(ROOT, d, 'done.json'))):
                    night = d; break
        except OSError: pass
    w = window(night)
    forced = '--force' in sys.argv or opt('night')
    os.makedirs(ROOT, exist_ok=True)
    ND = os.path.join(ROOT, night)
    if os.path.exists(os.path.join(ND, 'done.json')): return     # tonight's job is finished: nothing to do, say nothing
    okl, why = lock_take()
    if not okl: return                                          # another runner is alive: say nothing
    try:
        try: os.nice(15)
        except Exception: pass
        try: os.setsid()
        except Exception: pass
        sys.path.insert(0, REP); sys.path.insert(0, os.path.join(REP, 'engine')); sys.path.insert(0, os.path.join(NAT, 'regions'))
        import natlib as N
        N.no_network()
        import rules as R
        import nat_score as S
        try: from regions import region
        except Exception: region = lambda la, lo: 'all'
        housekeeping(night, S)
        if os.path.exists(os.path.join(ND, 'done.json')): return
        sa = opt('stop-at')
        if sa: stop = (now + float(sa[1:])) if sa.startswith('+') else time.mktime(time.localtime(now)[:3] + (int(sa[:2]), int(sa[3:5]), 0, 0, 0, -1))
        else: stop = float('inf')                                # no stop time (user 2026-12-11: run until it is finished)
        sf = os.path.join(ND, 'state.json'); have = os.path.exists(sf)
        if not have and not forced and not (w['W1'] <= now < stop): return            # outside 21:00-05:26 and nothing begun: nothing to do
        os.makedirs(ND, exist_ok=True); _log[0] = os.path.join(ND, 'run.log')
        if why: log(why)
        if have: state = json.load(open(sf))
        else: state = dict(night=night, warnings=[], problems=[], launches=[], **{k: w[k] for k in ('W0', 'W1', 'A0', 'A1', 'RS')})
        state['launches'].append(now); put(sf, state)
        log('%s night %s (pid %d in %s, python %s), replay stops %s' % ('RESUME of' if have else 'START of', night, os.getpid(), WHERE, sys.version.split()[0], dhm(stop) if stop < 9e18 else 'when it is finished'))
        if now >= stop:
            log('past the stop time: writing the report from what there is')
            finish(ND, state, 'CUT SHORT (stop time reached)', S); return
        if '--no-wait' not in sys.argv and not forced:
            while time.time() < w['W1'] + 720: beat(); time.sleep(5)                 # let the recorder store 21:00-21:10
        flds = folders(w); state['folders'] = flds
        day = N.Day(flds, verbose=False, t_from=w['RS'] - 7200, t_to=w['W1'] + 900, tick=beat) if flds else None
        if day is not None: day.cache = False
        nstr = len([s for s in day.strikes if s[0] >= w['RS'] - 6000]) if day else 0
        pl = os.path.join(ND, 'plan.json')
        if not os.path.exists(pl):
            state['strikes'] = nstr; state['li'] = len(day.li_ts) if day else 0
            if day is not None and nstr:
                log('reading %d lightning pictures' % len(day.li_ts)); day.li_all()
                engine_step(ND, state, day, N)
            else:
                state['engine_md5'] = md5(os.path.join(REP, 'engine', 'storm_tracker.py')); state['live_md5'] = md5(os.path.join(CFG, 'shell', 'storm_tracker.py'))
                state['engine_note'] = 'not run tonight; live engine %s the copy' % ('is the same as' if state['engine_md5'] == state['live_md5'] else 'DIFFERS from')
                state['rules_md5'] = R.ENGINE_MD5
            nr = Near(day.strikes if day else [], w['RS'] - 6000, w['W1'] + 900)
            stn = []
            try:
                import stations as ST
                sobs, sst = ST.load(flds, max(w['W0'], w['RS']), w['W1']); stn = station_places(sobs, max(w['W0'], w['RS']), w['W1'])
                log('stations: %d observations, %d station places (%d with thunder/hail)' % (len(sobs), len(stn), sum(p[1] == 's' for p in stn)))
            except Exception as e: state['problems'].append('station reports could not be read for the plan: ' + repr(e)[:150])
            plan = [p[:4] + [1 if nr.times(p[2], p[3]) else 0] + p[4:] for p in make_plan(night, region, stn)]
            put(pl, plan); put(sf, state)
        else:
            plan = json.load(open(pl))
            if day is not None and nstr: day.li_all()
            nr = Near(day.strikes if day else [], w['RS'] - 6000, w['W1'] + 900)
        sets = opt('sets', SETS)
        try:                                                     # GitHub route (2026-12-14): the dispatcher writes the sets it sent for this night
            sx = open(os.path.join(ND, 'sets.txt')).read().strip()
            if sx and all(c in ORDER for c in sx) and '--sets' not in sys.argv: sets = sx
        except OSError: pass
        done = set(x['name'] for x in read_lines(ND, rewrite=True))
        todo = [p for p in plan if p[4] and p[0] not in done and p[1] in sets]
        log('plan: %d places, %d with lightning within 150 km, %d already done, %d to do; %d strikes, %d lightning pictures, folders %s' % (
            len(plan), sum(p[4] for p in plan), len(done), len(todo), nstr, state.get('li') or 0, ','.join(os.path.basename(f) for f in flds)))
        # GitHub route (2026-12-14, /share/gh_replay_pi/night_auto.py): while the dispatcher is alive (it touches github_on every
        # minute) and has not handed this night back (github_done), the Pi does not replay: it leaves here, plan and engine copy
        # in place.  Home Assistant starts the runner again every 10 minutes; once the results are merged, or when the
        # dispatcher is not alive, or three hours after the start, the runner carries on as always and writes the report.
        if todo and not forced and '--sets' not in sys.argv and not os.path.exists(os.path.join(ND, 'github_done')):
            try: g_age = time.time() - os.path.getmtime(os.path.join(ROOT, 'github_on'))
            except OSError: g_age = 1e9
            # (2026-12-15: a RERUN of a night by day is past the three hours - the file github_force keeps it on GitHub; the dispatcher still hands the
            #  night back with github_done when no run appears or the run takes too long)
            if g_age < 300 and (time.time() < max(w['W1'], state['launches'][0]) + 3 * 3600 or os.path.exists(os.path.join(ND, 'github_force'))):
                log('GitHub is replaying this night (dispatcher alive %.0f s ago): leaving, %d places open' % (g_age, len(todo))); return
        cut = None
        if todo:
            ef = os.path.join(ND, 'engine', 'storm_tracker.py')
            if not os.path.exists(ef):                           # cannot happen in a normal night; never run without saying what was used
                state['problems'].append('the engine copy of the night was missing at a restart; the frozen copy was used'); ef = None
            mx = opt('max-places', None, int); T0 = time.time(); last_rep = time.time(); fails = 0
            nw = max(1, min(3, opt('workers', WORKERS, int)))
            use_par = nw > 1 and len(todo if mx is None else todo[:mx]) > 1
            if use_par:
                try: cut = parallel(nw, todo, mx, len(done), ND, state, day, ef, nr, w, N, R, S, region, stop)
                except Exception as e:                           # never lose the night to the side-by-side part: go on alone
                    log('SIDE-BY-SIDE REPLAY FAILED, going on with one process\n' + traceback.format_exc())
                    state['problems'].append('the side-by-side replay failed (%s); the night went on with one process' % repr(e)[:120])
                    done = set(x['name'] for x in read_lines(ND, rewrite=True)); todo = [p for p in todo if p[0] not in done]; use_par = False
            if not use_par:
                sb = N.Sandbox(day, eng_file=ef)
                for k, p in enumerate(todo):
                    if mx is not None and k >= mx: cut = 'CUT SHORT (--max-places %d)' % mx; break
                    if time.time() >= stop: cut = 'CUT SHORT at %s (stop time)' % hm(time.time()); break
                    beat()
                    try:
                        res = do_place(p[:4], day, sb, nr.times(p[2], p[3]), w, N, R, S, region, stop); fails = 0
                    except Exception as e:
                        res = dict(name=p[0], set=p[1], lat=p[2], lon=p[3], crash=repr(e)[:200] + ' | ' + traceback.format_exc()[-300:]); fails += 1
                        try: sb = N.Sandbox(day, eng_file=ef)
                        except Exception: pass
                    if res is None: cut = 'CUT SHORT at %s (stop time)' % hm(time.time()); break
                    if not mine(): log('the lock is no longer mine; leaving without writing'); os._exit(0)
                    with open(os.path.join(ND, 'places.jsonl'), 'a') as f: f.write(json.dumps(res, separators=(',', ':')) + '\n')
                    c = ((res.get('rules') or {}).get('engine') or {}).get('counts') or {}
                    log('%3d/%d (%s) %-14s runs %3d %5.1f s  peak L%s  arrivals %d  alerts %d  %s' % (k + 1, len(todo), p[1], p[0], res.get('runs') or 0, res.get('secs') or 0,
                        res.get('peak'), c.get('arrivals', 0), c.get('alerts', 0), 'CRASHED ' + res['crash'][:80] if 'crash' in res else ''))
                    if fails >= 10:
                        state['problems'].append('ten places in a row crashed: the audit was stopped'); cut = 'STOPPED (ten places in a row crashed)'; break
                    if time.time() - last_rep > 1800:
                        last_rep = time.time(); finish(ND, state, 'STILL RUNNING (%d of %d places done)' % (k + 1 + len(done), len(done) + len(todo)), S)
            log('replay part ended: %.0f s' % (time.time() - T0))
        put(sf, state)
        okst = 'COMPLETE' if all(c in sets for c in ORDER) else 'HIGHVELD ONLY (sets %s complete; the other sets were not run on purpose)' % sets
        txt = finish(ND, state, cut or okst, S)
        log('report written:', os.path.join(ND, 'report.txt'), '-', cut or okst)
    except Exception:
        log('RUNNER CRASHED\n' + traceback.format_exc())
    finally:
        lock_drop()


if __name__ == '__main__':
    main()
