"""natlib.py - shared code of the national replay-and-score tool (2026-12-10).

Three things live here:
  Day      reader of one recorded day in the national layout (../CONTRACT.md)
  Sandbox  the frozen copy of the live storm engine (./engine/storm_tracker.py) run OFFLINE at any place: its main() is
           executed unchanged, but inside this process every door to the outside is replaced -
             files    -> a dictionary in memory (nothing the engine "writes" reaches a disk, whatever the path)
             clock    -> the replay time (time.time, datetime.now, sleep)
             network  -> answered from the recorded day (lightning pictures, cloud tiles, wind) or refused
             strikes  -> the recorded ground strikes (windy_strikes is replaced)
           so the virtual place gets the engine's own tracking, levels and alerts, as coded.
  helpers  geometry, time stamps, wind interpolation.
stdlib only.  Nothing here touches /homeassistant or /share/storm_national except for reading the day folder given."""
import sys, os, io, json, gzip, glob, math, time as _time, types, bisect, pickle, zlib, struct, collections, urllib.request, urllib.parse, urllib.error
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ENG_DIR = os.path.join(HERE, 'engine')
ENG_FILE = os.path.join(ENG_DIR, 'storm_tracker.py')
CACHE = os.path.join(HERE, 'cache')
# national lightning picture (contract): EPSG:4326, lat -35.5..-21.5, lon 16.0..33.5, 0.02 deg/px, 875 x 700
LI_LAT0, LI_LON0, LI_RES, LI_W, LI_H = -21.5, 16.0, 0.02, 875, 700
TZ = 7200
hm = lambda t: _time.strftime('%H:%M', _time.gmtime(t + TZ))
dhm = lambda t: _time.strftime('%d %H:%M', _time.gmtime(t + TZ))
COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]


def stamp_li(name):      # li_2026-12-10T101500Z.png -> epoch
    return datetime.strptime(os.path.basename(name)[3:21], "%Y-%m-%dT%H%M%SZ").replace(tzinfo=timezone.utc).timestamp()


def stamp_ir(name):      # ir_2026-12-10-085000.png -> epoch
    return datetime.strptime(os.path.basename(name)[3:20], "%Y-%m-%d-%H%M%S").replace(tzinfo=timezone.utc).timestamp()


def li_origin(lat_top, lon_left):
    """National-picture pixel (X, Y) of the top-left corner of a picture whose top-left corner is lat_top / lon_left.
    Whole pixels: a place's own picture is cut out up to 0.01 deg (1.1 km) off its true position."""
    return int(round((lon_left - LI_LON0) / LI_RES)), int(round((LI_LAT0 - lat_top) / LI_RES))


def ir_tile(lat, lon):
    """The zoom-5 cloud tile the engine itself picks for a place (same formula as storm_tracker.cloud_tops) and the
    distance in km from the place to the nearest edge of that tile (the engine reads ONE tile, so cloud tops beyond that
    edge are invisible to it - a blind side for places near a tile border)."""
    n = 32
    xf = (lon + 180) / 360.0 * n
    yf = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    tx, ty = int(xf), int(yf)
    kmpx = 40075.0 * math.cos(math.radians(lat)) / (256 * n)
    edge = min(xf - tx, tx + 1 - xf, yf - ty, ty + 1 - yf) * 256 * kmpx
    return tx, ty, round(edge)


def km_between(la1, lo1, la2, lo2):
    return math.hypot((la1 - la2) * 110.57, (lo1 - lo2) * 111.32 * math.cos(math.radians((la1 + la2) / 2)))


def engine_md5():
    import hashlib
    return hashlib.md5(open(ENG_FILE, 'rb').read()).hexdigest()


def _exec_engine(vfile, eng_file=None):
    eng_file = eng_file or ENG_FILE
    src = open(eng_file).read()
    mod = types.ModuleType('nat_engine')
    mod.__file__ = vfile
    argv = sys.argv
    sys.argv = ['x']                       # the engine parses argv; never let it see ours
    try:
        exec(compile(src, eng_file, 'exec'), mod.__dict__)
    finally:
        sys.argv = argv
    return mod


_HELP = None


def engine_helpers():
    """The frozen engine as a plain module, for its pure helpers only (png_rgba, lit_pixels ...).  main() is not run."""
    global _HELP
    if _HELP is None:
        _HELP = _exec_engine('/natsbx/shell/storm_tracker.py')
    return _HELP


# ------------------------------------------------------------------------------------------------------------------
class Day:
    def __init__(self, folder, verbose=True, t_from=None, t_to=None, tick=None):
        """folder: one day folder, or a list of day folders read as one stretch (a window across UTC midnight).
        t_from / t_to (epoch): keep only strikes and pictures inside; tick(): called now and then during slow reading."""
        folders = [f.rstrip('/') for f in ([folder] if isinstance(folder, str) else folder)]
        self.folders = folders
        self.folder = folders[-1]
        self.date = os.path.basename(folders[0]) + ('_' + os.path.basename(folders[-1]) if len(folders) > 1 else '')
        if t_from or t_to: self.date += '_%d_%d' % (t_from or 0, t_to or 0)
        self.v = verbose; self.tick = tick; self.cache = True      # cache False: the decoded lightning pictures are not kept on disk
        lo_, hi_ = (t_from or 0), (t_to or 9e12)
        G = lambda *pat: [f for d in folders for f in glob.glob(os.path.join(d, *pat))]
        try: self.info = json.load(open(os.path.join(self.folder, 'day.json'))) if len(folders) == 1 else {}
        except Exception: self.info = {}
        # ---- strikes (gzip members appended by the recorder: gzip.open reads them all) ----
        st = []
        for d in folders:
            try:
                with gzip.open(os.path.join(d, 'strikes.csv.gz'), 'rt') as g:
                    for ln in g:
                        try:
                            a, b, c = ln.split(',')[:3]; st.append((float(a), float(b), float(c)))
                        except Exception: pass
            except Exception as e:
                if verbose: print('strikes:', e)
        st = sorted(s for s in set(st) if lo_ <= s[0] <= hi_)
        self.strikes = st
        self.s_ts = [s[0] for s in st]
        # ---- pictures ----
        self.li = {int(stamp_li(f)): f for f in G('li', 'li_*.png') if lo_ <= stamp_li(f) <= hi_}
        self.li_ts = sorted(self.li)
        self.ir = {}
        irm = {}
        for d in G('ir', '*_*'):
            try: tx, ty = map(int, os.path.basename(d).split('_'))
            except Exception: continue
            irm.setdefault((tx, ty), {}).update({int(stamp_ir(f)): f for f in glob.glob(os.path.join(d, 'ir_*.png')) if lo_ - 7200 <= stamp_ir(f) <= hi_})
        for k, m in irm.items(): self.ir[k] = (sorted(m), m)
        # ---- radar-cell sets: (time the set was first held, text of the cells) ----
        self.saws = []
        for f in sorted(G('saws', 'saws_*.json.gz')):
            try:
                d = json.load(gzip.open(f))
                if not d.get('t'): continue
                tset = _time.mktime(_time.strptime(d['t'][:19], '%Y-%m-%dT%H:%M:%S'))
                ok = d.get('ok') or tset + 360
                self.saws.append((ok, json.dumps(d['t']), json.dumps(d.get('cells') or {})))
            except Exception as e:
                if verbose: print('saws', f, e)
        self.saws.sort()
        self.saws_ok = [s[0] for s in self.saws]
        # ---- wind ----
        self.wind = []
        for f in sorted(G('wind', 'wind_*.json.gz'), key=os.path.basename):
            try:
                H = datetime.strptime(os.path.basename(f)[5:18], '%Y-%m-%dT%H').replace(tzinfo=timezone.utc).timestamp()
                d = json.load(gzip.open(f))
                pts = [tuple(p) for p in d['points']]; data = d['data']
                if isinstance(data, dict): data = [data]
                ser = []
                for o in data:
                    hr = o.get('hourly') or {}; off = o.get('utc_offset_seconds') or 0; m = {}
                    for i, tt in enumerate(hr.get('time') or []):
                        ts = datetime.strptime(tt[:16], '%Y-%m-%dT%H:%M').replace(tzinfo=timezone.utc).timestamp() - off
                        m[int(ts)] = {k: v[i] for k, v in hr.items() if k != 'time' and i < len(v)}
                    ser.append(m)
                self.wind.append((H, pts, ser))
            except Exception as e:
                if verbose: print('wind', f, e)
        self.wind.sort(key=lambda w: w[0])
        self.wind_h = [w[0] for w in self.wind]
        self._li = None
        self._wcache = {}
        self._wgrid = {}

    def span(self):
        ts = [self.s_ts[0], self.s_ts[-1]] if self.s_ts else []
        ts += self.li_ts[:1] + self.li_ts[-1:]
        return (min(ts), max(ts)) if ts else (0, 0)

    # ---- lightning pictures: decoded once with the engine's own lit_pixels, kept as 64-px buckets ----
    def li_all(self):
        if self._li is not None: return self._li
        os.makedirs(CACHE, exist_ok=True)
        key = zlib.crc32(repr(sorted((t, os.path.getsize(f)) for t, f in self.li.items())).encode())
        cf = os.path.join(CACHE, 'li2_%s_%08x.pkl' % (self.date, key))
        if self.cache and os.path.exists(cf):
            self._li = pickle.load(open(cf, 'rb')); return self._li
        T = engine_helpers(); out = {}; t0 = _time.time()
        for k, ts in enumerate(self.li_ts):
            try: px = T.lit_pixels(open(self.li[ts], 'rb').read())
            except Exception as e:
                if self.v: print('bad picture', self.li[ts], e)
                continue
            b = {}
            for (x, y), v in px.items(): b.setdefault((x >> 6, y >> 6), []).append((x, y, v))
            out[ts] = {k: struct.pack('<' + 'HHd' * len(v), *[q for p in v for q in p]) for k, v in b.items()}     # packed: 12 bytes a pixel (a day is ~300 pictures)
            if self.tick: self.tick()
            if self.v and k % 25 == 0: print('  reading lightning pictures %d/%d (%.0f s)' % (k, len(self.li_ts), _time.time() - t0), flush=True)
        if self.cache:
            pickle.dump(out, open(cf + '.tmp', 'wb'), 4); os.replace(cf + '.tmp', cf)
        self._li = out; return out

    def li_crop(self, ts, X0, Y0, w, h):
        """{(x, y): v} of the w x h window whose top-left national pixel is X0, Y0 - what the WMS would have drawn."""
        b = self.li_all().get(ts)
        out = {}
        if not b: return out
        for bx in range(X0 >> 6, ((X0 + w - 1) >> 6) + 1):
            for by in range(Y0 >> 6, ((Y0 + h - 1) >> 6) + 1):
                for x, y, v in struct.iter_unpack('<HHd', b.get((bx, by), b'')):
                    if X0 <= x < X0 + w and Y0 <= y < Y0 + h: out[(x - X0, y - Y0)] = v
        return out

    def li_frame_for(self, t_req, avail):
        """Newest recorded picture stamped <= t_req that was already published at `avail` (stamp + latency <= now)."""
        i = bisect.bisect_right(self.li_ts, min(t_req, avail)) - 1
        return self.li_ts[i] if i >= 0 else None

    def box_strikes(self, lat, lon, dlat=6.0, dlon=6.5):
        return [s for s in self.strikes if abs(s[1] - lat) <= dlat and abs(s[2] - lon) <= dlon]

    def saws_text(self, now):
        i = bisect.bisect_right(self.saws_ok, now) - 1
        if i < 0: return '{"try": %.1f}' % now
        return '{"try": %.1f, "ok": %.1f, "t": %s, "cells": %s}' % (now, now, self.saws[i][1], self.saws[i][2])

    # ---- wind aloft and the few forecast items the recording holds, at any point ----
    def _weights(self, pts, lat, lon):
        key = (tuple(pts), lat, lon)
        if key in self._wgrid: return self._wgrid[key]
        las = sorted(set(p[0] for p in pts)); los = sorted(set(p[1] for p in pts))
        if len(las) >= 2 and len(los) >= 2 and len(las) * len(los) == len(pts):          # the contract grid: bilinear, clamped at the rim
            ix = {p: i for i, p in enumerate(pts)}
            def br(v, a):
                v = min(max(v, a[0]), a[-1]); j = min(max(bisect.bisect_right(a, v) - 1, 0), len(a) - 2)
                f = (v - a[j]) / (a[j + 1] - a[j]); return j, f
            j, fy = br(lat, las); k, fx = br(lon, los)
            w = [(ix[(las[j], los[k])], (1 - fy) * (1 - fx)), (ix[(las[j], los[k + 1])], (1 - fy) * fx),
                 (ix[(las[j + 1], los[k])], fy * (1 - fx)), (ix[(las[j + 1], los[k + 1])], fy * fx)]
            how = 'grid'
        else:                                                                            # loose points (converted days): inverse distance squared
            d = [km_between(lat, lon, p[0], p[1]) for p in pts]
            if min(d) < 0.5: w = [(d.index(min(d)), 1.0)]
            else:
                s = sum(1 / x ** 2 for x in d); w = [(i, (1 / x ** 2) / s) for i, x in enumerate(d)]
            how = 'points'
        w = [(i, f) for i, f in w if f > 1e-6]
        self._wgrid[key] = (w, how); return w, how

    def wx_json(self, lat, lon, now):
        """An Open-Meteo-shaped answer for the engine, built from the recorded wind file that was current at `now`.
        Only wind aloft, cape, gusts, weather code and precipitation exist; everything else is null."""
        if not self.wind: return None
        i = max(bisect.bisect_right(self.wind_h, now) - 1, 0)
        hnow = int(now // 3600 * 3600)
        key = (i, lat, lon, hnow)
        if key in self._wcache: return self._wcache[key]
        H, pts, ser = self.wind[i]
        w, how = self._weights(pts, lat, lon)
        def at(ts, strict=False):
            rows = [(ser[j].get(ts), f) for j, f in w if ser[j].get(ts)]
            if not rows and not strict:                      # hour not in the file: nearest hour that is
                alt = sorted(set(k for j, f in w for k in ser[j]), key=lambda k: abs(k - ts))
                if alt and abs(alt[0] - ts) <= 3 * 3600: rows = [(ser[j].get(alt[0]), f) for j, f in w if ser[j].get(alt[0])]
            if not rows: return None
            o = {}
            for lv in ('700', '600', '500'):
                u = v = s = 0.0
                for r, f in rows:
                    sp, dr = r.get('wind_speed_%shPa' % lv), r.get('wind_direction_%shPa' % lv)
                    if sp is None or dr is None: continue
                    u += -sp * math.sin(math.radians(dr)) * f; v += -sp * math.cos(math.radians(dr)) * f; s += f
                if s:
                    u /= s; v /= s
                    o['wind_speed_%shPa' % lv] = round(math.hypot(u, v), 2); o['wind_direction_%shPa' % lv] = round((math.degrees(math.atan2(-u, -v)) + 360) % 360, 1)
                else: o['wind_speed_%shPa' % lv] = o['wind_direction_%shPa' % lv] = None
            for k in ('cape', 'wind_gusts_10m', 'precipitation'):
                vv = [(r.get(k), f) for r, f in rows if r.get(k) is not None]
                o[k] = round(sum(a * f for a, f in vv) / sum(f for a, f in vv), 1) if vv else None
            best = max(rows, key=lambda x: x[1])[0]
            o['weather_code'] = best.get('weather_code')
            return o
        hrs = [hnow + 3600 * k for k in range(-6, 4)]
        vals = [at(t, strict=(t != hnow)) or {} for t in hrs]
        hourly = {'time': [_time.strftime('%Y-%m-%dT%H:00', _time.gmtime(t + TZ)) for t in hrs]}
        for k in ('wind_speed_700hPa', 'wind_direction_700hPa', 'wind_speed_600hPa', 'wind_direction_600hPa', 'wind_speed_500hPa', 'wind_direction_500hPa',
                  'cape', 'wind_gusts_10m', 'precipitation', 'weather_code'):
            hourly[k] = [v.get(k) for v in vals]
        for k in ('pressure_msl', 'precipitation_probability', 'wind_speed_10m', 'lifted_index', 'freezing_level_height', 'cloud_cover', 'temperature_2m'):
            hourly[k] = [None] * len(hrs)
        c = vals[6]
        cur = {'time': hourly['time'][6], 'synthetic': how, 'wind_gusts_10m': c.get('wind_gusts_10m'), 'cape': c.get('cape'),
               'weather_code': c.get('weather_code'), 'precipitation': c.get('precipitation')}
        s = json.dumps({'current': cur, 'hourly': hourly}).encode()
        if len(self._wcache) > 4000: self._wcache.clear()
        self._wcache[key] = s
        return s


# ------------------------------------------------------------------------------------------------------------------
class _Resp:
    status = 200
    def __init__(self, b): self.b = b
    def read(self): return self.b
    def __enter__(self): return self
    def __exit__(self, *a): return False


class _W:
    def __init__(self, buf): self.buf = buf
    def write(self, s): self.buf.append(s); return len(s)
    def flush(self): pass
    def close(self): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False


class Sandbox:
    """The frozen engine, offline.  One instance can be reused for many places (reset() between them)."""
    ROOT = '/natsbx'                           # a path that exists nowhere: BASE = /natsbx/shell, all of it in memory

    def __init__(self, day, li_lat=315, ir_lat=300, strike_lat=30, strike_km=None, eng_file=None):
        self.day = day; self.li_lat = li_lat; self.ir_lat = ir_lat; self.strike_lat = strike_lat
        self.clock = 0.0; self.vfs = {}; self.blocked = collections.Counter(); self._png = collections.OrderedDict()
        T = self.T = _exec_engine(self.ROOT + '/shell/storm_tracker.py', eng_file)
        sb = self
        assert T.BASE == self.ROOT + '/shell', T.BASE

        class FakeDT(datetime):
            @classmethod
            def now(cls, tz=None): return cls.fromtimestamp(sb.clock, tz)

        class TimeP:
            time = staticmethod(lambda: sb.clock)
            sleep = staticmethod(lambda s: None)
            strftime = staticmethod(lambda fmt, t=None: _time.strftime(fmt, _time.localtime(sb.clock) if t is None else t))
            localtime = staticmethod(lambda s=None: _time.localtime(sb.clock if s is None else s))
            gmtime = staticmethod(lambda s=None: _time.gmtime(sb.clock if s is None else s))
            mktime = staticmethod(_time.mktime)
            strptime = staticmethod(_time.strptime)

        class PathP:
            join = staticmethod(os.path.join); dirname = staticmethod(os.path.dirname); basename = staticmethod(os.path.basename)
            abspath = staticmethod(os.path.abspath)
            exists = staticmethod(lambda p: p in sb.vfs)
            @staticmethod
            def getmtime(p):
                if p not in sb.vfs: raise FileNotFoundError(p)
                return sb.clock

        class OsP:
            path = PathP
            getpid = staticmethod(lambda: 1)
            makedirs = staticmethod(lambda *a, **k: None)
            @staticmethod
            def replace(a, b): sb.vfs[b] = sb.vfs.pop(a)
            @staticmethod
            def remove(p):
                if p not in sb.vfs: raise FileNotFoundError(p)
                del sb.vfs[p]
            @staticmethod
            def listdir(d): return [os.path.basename(p) for p in sb.vfs if os.path.dirname(p) == d.rstrip('/')]

        def vopen(path, mode='r', *a, **k):
            if 'w' in mode:
                buf = []; sb.vfs[path] = buf; return _W(buf)
            if 'a' in mode: return _W(sb.vfs.setdefault(path, []))
            if path not in sb.vfs: raise FileNotFoundError(path)
            data = sb.vfs[path]
            if 'b' in mode: return io.BytesIO(b''.join(x if isinstance(x, bytes) else x.encode() for x in data))
            return io.StringIO(''.join(x if isinstance(x, str) else x.decode() for x in data))

        class ReqP:
            Request = urllib.request.Request
            urlopen = staticmethod(lambda req, timeout=None: sb._urlopen(req))

        class UrlP:
            parse = urllib.parse; request = ReqP; error = urllib.error

        real_lit, real_png = T.lit_pixels, T.png_rgba

        def lit_pixels(b):
            if b[4:8] == b'NAT:':
                ts, X0, Y0, w, h = map(int, b[8:].split(b','))
                return sb.day.li_crop(ts, X0, Y0, w, h)
            return real_lit(b)

        def png_rgba(b):
            key = (len(b), zlib.crc32(b))
            if key in sb._png:
                sb._png.move_to_end(key); return sb._png[key]
            r = real_png(b); sb._png[key] = r
            if len(sb._png) > 12: sb._png.popitem(last=False)
            return r

        def windy_strikes(errs):
            now = sb.clock; ts = sb._pts
            a = bisect.bisect_left(ts, now - 100 * 60); b = bisect.bisect_right(ts, now - sb.strike_lat)
            return sb._pstr[a:b], now - sb.strike_lat, max(now - 100 * 60, sb.day.s_ts[0] if sb.day.s_ts else now)

        def refuse(*a, **k): raise RuntimeError('not in the replay')

        class JsonP:                                    # json.dump(obj, file) walks the object in Python; dumps() is the C encoder - same text, ~10x faster
            dumps = staticmethod(json.dumps); loads = staticmethod(json.loads); load = staticmethod(json.load)
            JSONDecodeError = json.JSONDecodeError
            @staticmethod
            def dump(obj, fp, **k): fp.write(json.dumps(obj, **k))

        T.datetime = FakeDT; T.time = TimeP; T.os = OsP; T.open = vopen; T.urllib = UrlP; T.json = JsonP
        T.lit_pixels = lit_pixels; T.png_rgba = png_rgba; T.windy_strikes = windy_strikes
        T.saws_warnings = lambda *a, **k: None          # Weather Service warnings: not recorded nationally
        T.nearby_stations = lambda *a, **k: None        # weather stations near the place: not recorded
        T.ecmwf_outlook = lambda *a, **k: None          # 3-day thunder outlook: not recorded
        T.shared_ids = refuse                           # storm numbers shared between live places (needs a lock file) -> engine falls back to keep_ids
        T.print = lambda *a, **k: None
        tf = os.path.join(os.path.dirname(eng_file) if eng_file else ENG_DIR, 'storm_tuning.json')
        self.tuning = open(tf).read() if os.path.exists(tf) else None

    # ---- the only way "out": answered from the recording or refused ----
    def _urlopen(self, req):
        url = req.full_url if hasattr(req, 'full_url') else str(req)
        now = self.clock; T = self.T
        if url.startswith(T.WMS):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            if q.get('layers', [''])[0] == 'mtg_fd:li_afa' and q.get('request', [''])[0] == 'GetMap':
                la0, lo0, la1, lo1 = map(float, q['bbox'][0].split(','))
                w, h = int(q['width'][0]), int(q['height'][0])
                t_req = datetime.strptime(q['time'][0], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc).timestamp()
                ts = self.day.li_frame_for(t_req, now - self.li_lat)
                if ts is None: raise urllib.error.URLError('no lightning picture recorded')
                X0, Y0 = li_origin(la1, lo0)
                return _Resp(b'\x89PNG' + b'NAT:' + b'%d,%d,%d,%d,%d' % (ts, X0, Y0, w, h))
        elif url.startswith('https://api.open-meteo.com/v1/forecast'):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            b = self.day.wx_json(float(q['latitude'][0]), float(q['longitude'][0]), now)
            if b: return _Resp(b)
        elif url.startswith(T.SAT_INFO):
            tl = self.day.ir.get(self.tile)
            if tl:
                i = bisect.bisect_right(tl[0], now - self.ir_lat) - 1
                if i >= 0:
                    return _Resp(json.dumps({'images': [{'frame_time': _time.strftime('%Y-%m-%dT%H:%M:%SZ', _time.gmtime(tl[0][i])), 'sources': []}]}).encode())
            return _Resp(b'{"images": []}')
        elif url.startswith('https://sat.windy.com/satellite/composite/'):
            p = url.split('/composite/')[1].split('/')
            tl = self.day.ir.get((int(p[2]), int(p[3])))
            ts = int(stamp_ir('ir_' + p[0]))
            if tl and ts in tl[1] and ts <= now - self.ir_lat + 1: return _Resp(open(tl[1][ts], 'rb').read())
        self.blocked[url.split('?')[0][:70]] += 1
        raise urllib.error.URLError('offline replay: not recorded')

    def reset(self, name, lat, lon):
        self.vfs.clear()
        self.name = name; self.lat = round(lat, 3); self.lon = round(lon, 3)
        tx, ty, self.edge_km = ir_tile(self.lat, self.lon); self.tile = (tx, ty)
        self._pstr = self.day.box_strikes(self.lat, self.lon); self._pts = [s[0] for s in self._pstr]
        if self.tuning: self.vfs[self.ROOT + '/shell/storm_tuning.json'] = [self.tuning]
        self.T.STATE_F = self.ROOT + '/shell/storm_state.json'
        self._seen = set(); self.crash = 0; self._seq = [0, 0]

    def run(self, now):
        """One engine run at replay time `now`.  -> (full output of the engine, its state) or (None, None) if it crashed."""
        T = self.T; self.clock = float(now)
        self.vfs[self.ROOT + '/shell/storm_saws.json'] = [self.day.saws_text(now)]
        argv = sys.argv
        sys.argv = ['storm_tracker.py', '--site', self.name, '--lat', '%.3f' % self.lat, '--lon', '%.3f' % self.lon, '--label', 'the place']
        try:
            T.main()
        except Exception as e:
            self.crash += 1; self.last_error = '%s: %s' % (type(e).__name__, e)
            return None, None
        finally:
            sys.argv = argv
        try:
            full = json.loads(''.join(self.vfs[self.ROOT + '/www/storm/storm_%s.json' % self.name]))
            st = json.loads(''.join(self.vfs[self.ROOT + '/shell/storm_state_%s.json' % self.name]))
        except Exception as e:
            self.crash += 1; self.last_error = 'no output: %s' % e
            return None, None
        return full, st

    def new_log(self, st, now):
        """Alert-log entries the engine added on this run: [(ts, title, siren, announced, level, msg)]"""
        out = []
        a_new = st.get('alert_seq', 0) != self._seq[0]; c_new = st.get('cd_seq', 0) != self._seq[1]
        self._seq = [st.get('alert_seq', 0), st.get('cd_seq', 0)]
        for e in st.get('log') or []:
            k = (e.get('t'), e.get('title'), (e.get('msg') or '')[:60])
            if k in self._seen: continue
            self._seen.add(k)
            ti = e.get('title') or ''
            # the log text marks the siren only on countdown / intensify entries: for the others the flag comes from the state
            sir = '(siren)' in ti or bool(a_new and st.get('alert_siren') and norm_title(st.get('alert_title') or '') == norm_title(ti)) \
                or bool(c_new and st.get('cd_siren') and norm_title(st.get('cd_title') or '') == norm_title(ti))
            out.append({'t': int(now), 'title': norm_title(ti), 'siren': sir,
                        'sent': 'not announced' not in ti, 'rain': 'rain notice' in ti.lower() or ti.lower().startswith('rain'), 'level': e.get('level'), 'raw': ti, 'msg': (e.get('msg') or '')[:160]})
        return out


def norm_title(ti):
    return ti.split(' [')[0].split(' (')[0].split(':')[0].replace('minutes', 'min').replace('about 1 hour', 'about 60 min').strip()


KEEP_T = ('km', 'compass', 'strength', 'max', 'area_km2', 'kind', 'eta_min', 'cpa_km', 'hail', 'pos', 'near_pos', 'id', 'top_c', 'fromEdge', 'fromCore',
          'stalled', 'eta_held', 'eta_how', 'why', 'edge_now_km', 'edge_rate_kmh', 'core_km', 'core_eta_min', 'core_cpa_km')
KEEP_C = ('km', 'compass', 'edge_km', 'area_km2', 'max', 'pos', 'id', 'top_c', 'over', 'edge_hit', 'edge_eta_min', 'edge_cpa_km')


def compact(full, st, now):
    """One engine run -> one small row (same field names as the case recorder's snap.jsonl where they exist)."""
    L = full.get('lightning') or {}; W = full.get('weather') or {}; S = full.get('saws') or {}
    keep = lambda o, ks: {k: o[k] for k in ks if k in o and o[k] is not None}
    return {'ts': int(now), 'level': full.get('level'), 'intensity': full.get('intensity'), 'hail': W.get('hail'), 'gust': W.get('gust_max_3h'),
            'thunder': bool(W.get('thunder_forecast')), 'nearest_km': L.get('nearest_km'), 'compass': L.get('compass'),
            'motion': keep(L, ('speed_kmh', 'heading', 'steer_kmh', 'steer_heading', 'closing_kmh', 'motion_src', 'vel_kmh', 'bearing')),
            'rro': bool(L.get('radar_rain_only')),
            'track': L.get('track'), 'sat': L.get('sat'), 'li': L.get('li'), 'li_age': (L.get('li_fuse') or {}).get('age_min'),
            'tracked': [keep(c, KEEP_T) for c in L.get('tracked') or []], 'cores': [keep(c, KEEP_C) for c in L.get('cores') or []],
            'dev_toward': any(d.get('toward') for d in L.get('dev') or []),
            'saws': keep(S, ('t', 'age_min', 'stale', 'n', 'nearest_km', 'over_now', 'hit30', 'hit60')) if S else None,
            'a5': L.get('active_5') or 0, 'a5u': L.get('active_5_unbacked') or 0, 'max10': L.get('max_int_10'), 'px8': bool(L.get('px8')),
            'lit8': bool(L.get('lit8')), 'lit8_ts': st.get('lit8_ts') or 0, 'over_home': bool(L.get('over_home')), 'overhead': bool(L.get('overhead_now')),
            'eta_now': L.get('eta_now_min'), 'stale': bool(L.get('stale')), 'ann': st.get('ann_level'), 'err': '; '.join(full.get('errors') or [])[:120]}


def no_network():
    """Belt and braces for the whole process: any real socket is refused."""
    import socket
    def _no(*a, **k): raise OSError('network is switched off in the national replay')
    socket.socket = _no; socket.create_connection = _no; socket.getaddrinfo = _no
