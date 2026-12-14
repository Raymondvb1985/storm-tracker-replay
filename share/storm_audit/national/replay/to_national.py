#!/usr/bin/env python3
"""to_national.py - build a NATIONAL-FORMAT day (see ../CONTRACT.md) from recordings that already exist, so that the
replay / score tools can be developed and tested before the national recorder has produced anything.

  python3 to_national.py [case-folder] [out-root]
  defaults: /share/storm_cases/2026-12-10_1245   ->   ./testdata/days/<UTC date>/

Reads only.  Writes only under out-root.  stdlib only.  See findings.txt / CONVERTED.txt (written beside the day) for the
list of contract items that are approximated or missing in a converted day."""
import sys, os, json, gzip, glob, time, zlib, struct, math, collections, shutil
from datetime import datetime, timezone
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import natlib as N

CASE = sys.argv[1] if len(sys.argv) > 1 else '/share/storm_cases/2026-12-10_1245'
ROOT = sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, 'testdata')
HOME = (-25.866, 28.155)
SHADOW = '/share/storm_shadow'
WXSRC = os.path.join(HERE, 'testdata', 'src_wx')          # copies of shell/storm_wx*.json taken 2026-12-10 17:48 (read-only source)

snaps = []
for x in open(CASE + '/snap.jsonl'):
    try: snaps.append(json.loads(x))
    except Exception: pass
fulls = []
for f in sorted(glob.glob(CASE + '/full_*.json.gz')):
    try: fulls.append(json.load(gzip.open(f)))
    except Exception as e: print('bad', f, e)
t0, t1 = min(s['rec'] for s in snaps), max(s['rec'] for s in snaps)
DATE = time.strftime('%Y-%m-%d', time.gmtime(t0))
OUT = os.path.join(ROOT, 'days', DATE)
for sub in ('li', 'ir/18_18', 'saws', 'wind'):
    os.makedirs(os.path.join(OUT, sub), exist_ok=True)
notes = []

# ---------------- strikes: merged from the 10-min full files (each carries the last 90 min within 6 x 6.5 deg of Home) ----------------
S = {}
for d in fulls:
    now = d['ts']
    for a, la, lo in (d.get('lightning') or {}).get('strikes') or []:
        S[(round((now - a) / 3) * 3, la, lo)] = (now - a, la, lo)
for s in snaps:
    if s['site'] != 'home': continue
    for a, la, lo in s.get('strikes_10min') or []:
        t = s['ts'] - a; k = round(t / 3) * 3
        if not any((k + o, la, lo) in S for o in (-3, 0, 3)): S[(k, la, lo)] = (t, la, lo)
ded = []; last = {}
for t, la, lo in sorted(S.values()):
    if (la, lo) in last and t - last[(la, lo)] <= 4: continue
    last[(la, lo)] = t; ded.append((t, la, lo))
with gzip.open(os.path.join(OUT, 'strikes.csv.gz'), 'wt') as g:
    for t, la, lo in ded: g.write('%.1f,%.3f,%.3f\n' % (t, la, lo))
notes.append('strikes.csv.gz: %d ground strikes %s-%s SAST, merged from %d ten-minute full files + the 5-min Home snapshots.  ONLY the box '
             'lat %.1f..%.1f, lon %.1f..%.1f (6 x 6.5 deg round Home), not all southern Africa.  Times are whole seconds minus the run '
             'offset (the files give an age in s): +-5 s, not 0.1 s.  Positions 3 decimals.' % (
                 len(ded), N.hm(ded[0][0]), N.hm(ded[-1][0]), len(fulls), HOME[0] - 6, HOME[0] + 6, HOME[1] - 6.5, HOME[1] + 6.5))

# ---------------- lightning pictures: 300 x 300 px (Home +-3 deg) pasted into the national 875 x 700 canvas ----------------
T = N.engine_helpers()                                   # png_rgba / lit_pixels of the frozen engine copy (no main(), no network)
X0, Y0 = N.li_origin(HOME[0] + T.SPAN, HOME[1] - T.SPAN)   # national pixel of the top-left corner of Home's picture
def png_write(path, w, h, rows):
    raw = b''.join(b'\x00' + bytes(r) for r in rows)
    def ch(tag, data): return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
    open(path, 'wb').write(b'\x89PNG\r\n\x1a\n' + ch(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0)) + ch(b'IDAT', zlib.compress(raw, 6)) + ch(b'IEND', b''))
lis = {}
for f in glob.glob(SHADOW + '/li/li_%s*.png' % DATE) + glob.glob(CASE + '/li/li_%s*.png' % DATE):
    lis.setdefault(os.path.basename(f), f)
nli = 0; blank = bytes(N.LI_W * 4)
for name in sorted(lis):
    dst = os.path.join(OUT, 'li', name)
    if os.path.exists(dst): nli += 1; continue
    try:
        w, h, chn, rows, pal, trns = T.png_rgba(open(lis[name], 'rb').read())
        assert (w, h, chn) == (300, 300, 4)
    except Exception as e:
        print('skip', name, e); continue
    out = []
    for y in range(N.LI_H):
        sy = y - Y0
        if 0 <= sy < h and any(rows[sy][3::4]):
            r = bytearray(blank); r[X0 * 4:(X0 + w) * 4] = bytes(rows[sy]); out.append(r)
        else: out.append(blank)
    png_write(dst, N.LI_W, N.LI_H, out); nli += 1
st = sorted(N.stamp_li(n) for n in lis)
gaps = [(N.hm(a), N.hm(b)) for a, b in zip(st, st[1:]) if b - a > 300]
notes.append('li/: %d pictures %s-%s SAST.  Each is the 300 x 300 px picture of Home +-3 deg (lat %.3f..%.3f, lon %.3f..%.3f) pasted into the '
             'contract canvas (875 x 700, lat -35.5..-21.5, lon 16..33.5) at pixel x %d, y %d; the rest of the canvas is EMPTY (no lightning '
             'data, not "no lightning").  The paste is on whole pixels: the picture sits 0.005 deg (0.5 km) east and 0.006 deg (0.7 km) north '
             'of its true place - at Home itself the replay cuts the same pixels back out, so Home sees its own picture unchanged.  '
             'Slots missing (gaps > 5 min): %s' % (nli, N.hm(st[0]), N.hm(st[-1]), HOME[0] - 3, HOME[0] + 3, HOME[1] - 3, HOME[1] + 3, X0, Y0,
                                                   ', '.join('%s-%s' % g for g in gaps) or 'none'))

# ---------------- cloud pictures: tile 18_18 only ----------------
irs = {}
for f in glob.glob(SHADOW + '/ir/ir_%s*.png' % DATE) + glob.glob(CASE + '/ir/ir_%s*.png' % DATE):
    irs.setdefault(os.path.basename(f), f)
for name, f in irs.items():
    dst = os.path.join(OUT, 'ir', '18_18', name)
    if not os.path.exists(dst): shutil.copyfile(f, dst)
st = sorted(N.stamp_ir(n) for n in irs)
gaps = [(N.hm(a), N.hm(b)) for a, b in zip(st, st[1:]) if b - a > 600]
notes.append('ir/18_18/: %d cloud pictures %s-%s SAST (straight copies).  Tiles 17_18, 17_19, 18_19 are MISSING: places west of 22.5 E or '
             'south of 31.95 S have no cloud-top data in this day.  Gaps > 10 min: %s' % (len(irs), N.hm(st[0]), N.hm(st[-1]), ', '.join('%s-%s' % g for g in gaps) or 'none'))

# ---------------- Weather Service radar cells: rebuilt from the Home full files ----------------
first_seen = {}
for s in sorted(snaps, key=lambda s: s['rec']):
    tt = (s.get('saws') or {}).get('t')
    if tt: first_seen.setdefault(tt, s.get('ts') or s['rec'])
nsaws = 0; seen_t = set()
for d in fulls:
    sw = d.get('saws') or {}
    if not sw.get('t') or sw['t'] in seen_t: continue
    seen_t.add(sw['t'])
    loc = time.localtime(d['ts']); hh, mm = map(int, sw['t'].split(':'))
    tset = time.mktime((loc.tm_year, loc.tm_mon, loc.tm_mday, hh, mm, 0, 0, 0, -1))
    if tset > d['ts'] + 600: tset -= 86400
    ok = min(first_seen.get(sw['t'], d['ts']), d['ts'])
    cells = {}
    for c in sw.get('cells') or []:
        e = {k: c[k] for k in ('cur', 'f30', 'f60') if c.get(k)}
        if e: cells[str(c['id'])] = e
    obj = {'try': ok, 'ok': ok, 't': time.strftime('%Y-%m-%dT%H:%M:00', time.localtime(tset)), 'cells': cells}
    with gzip.open(os.path.join(OUT, 'saws', 'saws_%s.json.gz' % time.strftime('%H%M', time.gmtime(tset))), 'wt') as g: json.dump(obj, g)
    nsaws += 1
notes.append('saws/: %d radar-cell sets rebuilt from the Home full files (one per 10 min; the Weather Service publishes every 6-10 min, so some '
             'sets are missing).  Each holds only the 60 cells nearest to Home (within 450 km), not the national list.  File name = UTC time '
             'of the set; "ok" = when the Home engine first showed it (5-min resolution).' % nsaws)

# ---------------- wind aloft + forecast gusts: THREE points (the live places), not the 2-degree grid ----------------
sites = {}
for s in snaps:
    if s['site'] != 'phone': sites.setdefault(s['site'], tuple(s['home']))
names = sorted(sites)
per = collections.defaultdict(list)                          # (site, UTC hour start) -> [(steer_kmh, steer_heading, gust_max_3h)]
for s in snaps:
    m = s.get('motion') or {}
    if s['site'] in sites and m.get('steer_kmh') is not None:
        per[(s['site'], s['rec'] // 3600 * 3600)].append((m['steer_kmh'], m['steer_heading'], s.get('gust') or 0))
mode = {k: collections.Counter(v).most_common(1)[0][0] for k, v in per.items()}
wxsrc = {}
for n in names:
    try:
        w = json.load(open(os.path.join(WXSRC, 'storm_wx%s.json' % ('' if n == 'home' else '_' + n))))['wx']['hourly']
        for i, tt in enumerate(w['time']):
            wxsrc[(n, time.mktime(time.strptime(tt, '%Y-%m-%dT%H:%M')))] = (w['cape'][i], w['weather_code'][i], w['precipitation'][i])
    except Exception as e: print('no wx copy for', n, e)
homehr = {}                                                   # Home: the hourly forecast as it stood during the storm (10-min full files)
for d in fulls:
    base = d['ts'] // 3600 * 3600
    for h in (d.get('weather') or {}).get('hourly') or []:
        homehr.setdefault((base, base + 3600 * h['rel']), (h.get('cape'), h.get('code'), h.get('rain')))
hours = sorted(set(k[1] for k in mode)); nw = 0
for H in range(hours[0] - 2 * 3600, hours[-1] + 3600 + 1, 3600):
    data = []
    for n in names:
        hk = min(hours, key=lambda h: abs(h - H))
        sk, sh, gu = mode.get((n, hk)) or mode[(n, min((h for (nn, h) in mode if nn == n), key=lambda h: abs(h - hk)))]
        sp = round(sk / 0.8, 2); dr = (sh + 180) % 360
        tl = [H + 3600 * k for k in range(-1, 4)]
        def ccp(tt):
            if n == 'home' and (hk, tt) in homehr: return homehr[(hk, tt)]
            return wxsrc.get((n, tt), (None, None, None))
        hr = {'time': [time.strftime('%Y-%m-%dT%H:%M', time.gmtime(tt)) for tt in tl]}
        for lv in ('700', '600', '500'):
            hr['wind_speed_%shPa' % lv] = [sp] * 5; hr['wind_direction_%shPa' % lv] = [dr] * 5
        hr['wind_gusts_10m'] = [gu] * 5
        hr['cape'] = [ccp(tt)[0] for tt in tl]; hr['weather_code'] = [ccp(tt)[1] for tt in tl]; hr['precipitation'] = [ccp(tt)[2] for tt in tl]
        data.append({'latitude': sites[n][0], 'longitude': sites[n][1], 'utc_offset_seconds': 0, 'hourly': hr})
    with gzip.open(os.path.join(OUT, 'wind', 'wind_%s.json.gz' % time.strftime('%Y-%m-%dT%H', time.gmtime(H))), 'wt') as g:
        json.dump({'points': [list(sites[n]) for n in names], 'data': data, 'converted': True}, g)
    nw += 1
notes.append('wind/: %d hourly files with THREE points (%s) instead of the 2-degree grid lat -34..-22, lon 17..33.  Wind aloft is not the '
             'forecast itself but the steering wind each live place recorded (0.8 x mean of 700/600/500 hPa, whole km/h and degrees, most '
             'common value of the hour) written back as the same wind on all three levels; wind_gusts_10m is the recorded "highest gust of '
             'the next 3 hours" on every hour of the file; cape / weather_code / precipitation are Home\'s forecast as it stood during the '
             'storm (full files) and, for the other two places, the forecast answer of 17:47.  Hours before the case opened repeat the first '
             'recorded hour.  The replay blends the three points by distance; outside Gauteng that is an extrapolation.' % (
                 nw, ', '.join('%s %.3f,%.3f' % (n, sites[n][0], sites[n][1]) for n in names)))
notes.append('NOT in a converted day: index.json / state.json of the recorder; strikes outside the Home box; lightning pictures outside Home +-3 deg; '
             'cloud tiles other than 18_18; cape etc. away from the three places.  Usable virtual places: within about 1 degree of Home '
             '(their own +-3 deg picture is then complete to at least 220 km on every side).')
json.dump({'date': DATE, 'converted_from': CASE, 'from': t0, 'to': t1, 'strikes': len(ded), 'li': nli, 'ir': {'18_18': len(irs)}, 'saws': nsaws, 'wind': nw,
           'valid_box': [HOME[0] - 1.0, HOME[1] - 1.0, HOME[0] + 1.0, HOME[1] + 1.0], 'converted': True}, open(os.path.join(OUT, 'day.json'), 'w'), indent=1)
open(os.path.join(OUT, 'CONVERTED.txt'), 'w').write('Converted day %s from %s (%s)\n\n' % (DATE, CASE, time.strftime('%Y-%m-%d %H:%M')) + '\n\n'.join('- ' + n for n in notes) + '\n')
print(OUT); print('\n'.join(notes))
