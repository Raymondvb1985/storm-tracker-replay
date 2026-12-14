#!/usr/bin/env python3
"""nat_replay.py - replay one recorded day (national layout, ../CONTRACT.md) at many VIRTUAL PLACES.

  nice python3 nat_replay.py <day-folder> [options]

For every place the frozen copy of the live engine (engine/storm_tracker.py) is run offline, run after run, exactly as the
live engine runs at a watched place (natlib.Sandbox: files in memory, replay clock, recorded data instead of the internet).
Per place it stores one small row per engine run (rows/<place>.jsonl.gz) and one summary line (places.jsonl) holding the
alerts the engine itself issued.  nat_score.py turns that into the score table and can re-score the same rows under a
drafted rule change (engine/rules.py) without replaying again.

options
  --out DIR          result folder (default ./out/<day>); a second call with the same options RESUMES (finished places are skipped)
  --grid DEG         grid spacing (default 0.25)       --radius KM   a grid point is used when >= 1 strike fell within KM (default 60)
  --places SPEC      explicit places instead of the grid: "home:-25.866,28.155;durban:-29.86,31.03" or a file with lines "name lat lon"
  --box "lat0,lon0,lat1,lon1"   only grid points inside this box (default: day.json "valid_box" if the day has one - converted days)
  --anywhere         also use grid points that ../regions/regions.py calls "outside"; ignore the day's valid_box and the default limit (grid points only inside the national lightning picture,
                     lat -35.5..-21.5, lon 16..33.5; strikes are recorded far beyond it)
  --from HH:MM --to HH:MM       replay window, SA time, on the day's local date (default: first strike - 30 min .. last data)
  --step S           seconds between engine runs (default 180 = live places other than Home; Home itself runs every 120)
  --max-places N     stop after N new places        --every K      take every K-th grid point (quick look)
  --no-skip          run every step (default: a place is only run while a strike lies within 150 km in the last 100 min, or
                     until 60 min after the engine last had a storm of concern / an announced storm)
  --li-lat S / --ir-lat S       seconds after its stamp at which a lightning / cloud picture is taken as published (315 / 300)
  --fresh            forget earlier results in --out
One process, no threads of its own; run it with `nice`.  No network (sockets are switched off in this process)."""
import sys, os, json, gzip, time, math, bisect, hashlib
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, 'engine'))
import natlib as N
import rules as R


def opt(name, default=None, cast=str):
    if '--' + name in sys.argv:
        i = sys.argv.index('--' + name)
        return cast(sys.argv[i + 1])
    return default


def grid_places(day, step, radius, box, t0, t1):
    cells = {}
    for ts, la, lo in day.strikes:
        if not (t0 - 3600 <= ts <= t1): continue
        kx = 111.32 * math.cos(math.radians(la)); dla = radius / 110.57; dlo = radius / kx
        for i in range(int(math.ceil((la - dla) / step)), int(math.floor((la + dla) / step)) + 1):
            for j in range(int(math.ceil((lo - dlo) / step)), int(math.floor((lo + dlo) / step)) + 1):
                if (i, j) in cells: continue
                if math.hypot((i * step - la) * 110.57, (j * step - lo) * kx) <= radius: cells[(i, j)] = 1
    out = []
    for i, j in sorted(cells):
        la, lo = round(i * step, 3), round(j * step, 3)
        if box and not (box[0] <= la <= box[2] and box[1] <= lo <= box[3]): continue
        out.append(('g%s%04d%s%04d' % ('S' if la < 0 else 'N', round(abs(la) * 100), 'E' if lo >= 0 else 'W', round(abs(lo) * 100)), la, lo))
    return out


def main():
    if len(sys.argv) < 2 or sys.argv[1].startswith('-'):
        print(__doc__); return
    N.no_network()
    day = N.Day(sys.argv[1])
    out = opt('out', os.path.join(HERE, 'out', day.date))
    step = opt('step', 180, int); gstep = opt('grid', 0.25, float); radius = opt('radius', 60.0, float)
    li_lat = opt('li-lat', 315, int); ir_lat = opt('ir-lat', 300, int)
    d0, d1 = day.span()
    loc = time.localtime(day.s_ts[len(day.s_ts) // 2] if day.s_ts else d0)
    def hhmm(s, dflt):
        if not s: return dflt
        h, m = map(int, s.split(':')); return time.mktime((loc.tm_year, loc.tm_mon, loc.tm_mday, h, m, 0, 0, 0, -1))
    t0 = hhmm(opt('from'), (day.s_ts[0] - 1800) if day.s_ts else d0); t1 = hhmm(opt('to'), d1)
    t0 = t0 // step * step + 16                                        # the live engine starts ~16 s after the minute
    box = opt('box'); box = [float(x) for x in box.split(',')] if box else (None if '--anywhere' in sys.argv else day.info.get('valid_box'))
    if box is None and '--anywhere' not in sys.argv: box = [N.LI_LAT0 - N.LI_H * N.LI_RES, N.LI_LON0, N.LI_LAT0, N.LI_LON0 + N.LI_W * N.LI_RES]      # the national lightning picture
    spec = opt('places')
    if spec:
        places = []
        if os.path.exists(spec):
            for ln in open(spec):
                p = ln.split('#')[0].replace(',', ' ').split()
                if len(p) >= 3: places.append((p[0], float(p[1]), float(p[2])))
        else:
            for p in spec.split(';'):
                if p.strip():
                    n, ll = p.split(':'); la, lo = ll.split(','); places.append((n.strip(), float(la), float(lo)))
    else:
        places = grid_places(day, gstep, radius, box, t0, t1)
        if '--anywhere' not in sys.argv:                 # grid points the region table calls "outside" (sea, neighbouring countries) are left out
            try:
                sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'regions')); from regions import region
                places = [p for p in places if region(p[1], p[2]) != 'outside']
            except Exception: pass
        places = places[::opt('every', 1, int)]
    meta = dict(day=day.date, folder=day.folder, engine_md5=N.engine_md5(), rules_mirror=R.ENGINE_MD5, step=step, li_lat=li_lat, ir_lat=ir_lat,
                t0=t0, t1=t1, skip='--no-skip' not in sys.argv, grid=None if spec else gstep, radius=radius, box=box, converted=bool(day.info.get('converted')))
    key = hashlib.md5(json.dumps({k: meta[k] for k in ('day', 'engine_md5', 'step', 'li_lat', 'ir_lat', 't0', 't1', 'skip')}, sort_keys=True).encode()).hexdigest()[:10]
    os.makedirs(os.path.join(out, 'rows'), exist_ok=True)
    pf = os.path.join(out, 'places.jsonl'); mf = os.path.join(out, 'run.json')
    done = {}
    if os.path.exists(mf) and '--fresh' not in sys.argv:
        old = json.load(open(mf))
        if old.get('key') != key:
            print('This folder holds a run with other settings (%s).  Use --fresh or another --out.' % mf); return
        for ln in open(pf) if os.path.exists(pf) else []:
            try: j = json.loads(ln); done[j['name']] = 1
            except Exception: pass
    elif os.path.exists(pf): os.remove(pf)
    meta['key'] = key
    json.dump(meta, open(mf, 'w'), indent=1)
    todo = [p for p in places if p[0] not in done]
    mx = opt('max-places', None, int)
    if mx is not None: todo = todo[:mx]
    print('%s: %d strikes, %d lightning pictures, tiles %s, %d radar sets, %d wind files' % (day.date, len(day.strikes), len(day.li_ts), sorted('%d_%d' % k for k in day.ir), len(day.saws), len(day.wind)))
    print('window %s - %s SAST, step %d s, %d places (%d already done, %d to do), engine md5 %s' % (N.dhm(t0), N.dhm(t1), step, len(places), len(done), len(todo), meta['engine_md5'][:8]), flush=True)
    if not todo: return
    day.li_all()
    sb = N.Sandbox(day, li_lat=li_lat, ir_lat=ir_lat)
    T0 = time.time(); nrun_all = 0
    for k, (name, la, lo) in enumerate(todo):
        tp = time.time()
        site = ''.join(ch for ch in name if ch.isalnum())
        sb.reset(site, la, lo)
        kx = 111.32 * math.cos(math.radians(la))
        near = [s[0] for s in sb._pstr if math.hypot((s[1] - la) * 110.57, (s[2] - lo) * kx) <= 150]       # time order
        rows = []; elog = []; nrun = 0; hold = 0; errs = {}
        t = t0
        while t <= t1:
            a = bisect.bisect_right(near, t - 6000); b = bisect.bisect_right(near, t + 900)
            if meta['skip'] and b <= a and t > hold:
                t += step; continue
            full, st = sb.run(t); nrun += 1
            if full is None:
                errs[sb.last_error[:80]] = errs.get(sb.last_error[:80], 0) + 1
                if sb.crash > 20: break
                t += step; continue
            r = N.compact(full, st, t); rows.append(r)
            elog += sb.new_log(st, t)
            if (r['level'] or 0) >= 2 or (st.get('ann_level') or 0) >= 2 or (st.get('peak') or 0) >= 2: hold = t + 3600
            t += step
        with gzip.open(os.path.join(out, 'rows', name + '.jsonl.gz'), 'wt') as g:
            for r in rows: g.write(json.dumps(r, separators=(',', ':')) + '\n')
        cp = R.replay(rows, R.flagset(''), la, lo)
        agree = sum(1 for x in cp['runs'] if x['level'] == x['eng'])
        e_sent = [(e['t'], e['title'], e['siren']) for e in elog if e['sent'] and not e['rain']]
        c_sent = [(a['t'], a['title'], a['siren']) for a in cp['alerts']]
        tx, ty, edge = N.ir_tile(la, lo)
        line = dict(name=name, lat=la, lon=lo, runs=nrun, rows=len(rows), secs=round(time.time() - tp, 1), crashes=sb.crash, errors=errs,
                    tile='%d_%d' % (tx, ty), tile_edge_km=edge, has_tile=(tx, ty) in day.ir,
                    peak=max([r['level'] or 0 for r in rows] or [0]), engine_log=elog,
                    copy_level_agree=[agree, len(cp['runs'])], copy_same_alerts=e_sent == c_sent, blocked=dict(sb.blocked))
        with open(pf, 'a') as f: f.write(json.dumps(line, separators=(',', ':')) + '\n')
        nrun_all += nrun; el = time.time() - T0
        print('%3d/%d %-14s %7.3f %7.3f  runs %3d  %5.1f s (%.2f s/run)  peak L%d  alerts %d  copy=engine %s  | elapsed %.0f min, left ~%.0f min' % (
            k + 1, len(todo), name, la, lo, nrun, time.time() - tp, (time.time() - tp) / max(1, nrun), line['peak'], len(e_sent),
            'yes' if line['copy_same_alerts'] else 'NO', el / 60, el / (k + 1) * (len(todo) - k - 1) / 60), flush=True)
        sb.blocked.clear()
    print('done: %d places, %d engine runs, %.0f s (%.1f s/place, %.2f s/run)' % (len(todo), nrun_all, time.time() - T0, (time.time() - T0) / len(todo), (time.time() - T0) / max(1, nrun_all)))


if __name__ == '__main__':
    main()
