#!/usr/bin/env python3
"""How do thunderstorms behave per region?  A small first-look tool (2026-12-10).  stdlib only.

Input (any mix, as many as you like; duplicates are dropped):
    a day folder of the national recording   /share/storm_national/days/2026-12-11/
        (reads strikes.csv.gz  "epoch_s,lat,lon"  and, when present, wind/wind_*.json.gz)
    a strikes.csv.gz file
    a copy of the tracker's strike store     snap_*.json   ("s" = [t in 0.1 s, x, y], 18-bit x/y)
Options:
    --wx FILE     an Open-Meteo answer for ONE place (e.g. a copy of shell/storm_wx.json) as an extra wind source
    --slot MIN    length of a time slot (default 10)
    --tracks N    also list the N longest-lived storms
    --json FILE   write the per-region figures and every track as JSON

Method (deliberately simple - a first look, not a storm tracker):
  1. strikes are put on a 0.1 degree grid (~10 km) per 10-min slot; touching lit squares (8 neighbours) form one
     cluster; a cluster needs at least 3 strikes in the slot;
  2. clusters are linked slot to slot to the nearest centre within 25 km per 10 min (150 km/h), one empty slot allowed;
  3. a "storm" is a chain seen in at least 2 slots.  Its movement is a straight-line fit through its strike-weighted
     centres (only for storms seen in 3+ slots over 20+ min); lifetime = first to last slot; strike rate = strikes
     per minute of lifetime; region = regions.region() of its mean position;
  4. with wind data, the storm movement is compared with the mean 700/600/500 hPa wind at the nearest wind point
     (within 170 km) at the storm's middle hour: speed ratio storm/wind, and the angle between them.

Known weaknesses (say them whenever the numbers are quoted):
  * ground-strike network only: its detection efficiency by area is unknown, and it misses most in-cloud lightning;
  * a line of storms or a big complex is ONE cluster, and its centre shifts when parts grow or die - that reads as
    movement (propagation, not travel); small storms with few strikes give noisy centres;
  * storms cut off by the start or end of the data have a lifetime that is only a lower limit ("cut");
  * a few hours are an anecdote about one evening's weather, not the climate of a region.
"""
import sys, os, gzip, json, math, glob, time
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
try:
    from regions import region, REGIONS
except Exception:                                    # still usable without the table
    REGIONS = {}

    def region(lat, lon):
        return "all"

GRID = 0.1            # degrees
MIN_STRIKES = 3       # per cluster per slot
LINK_KM_10 = 25.0     # furthest a centre may move per 10 min
WIND_MAX_KM = 170.0   # furthest wind point used for a storm
LAT0, LAT1, LON0, LON1 = -36.5, -20.5, 15.0, 34.5     # area looked at (South Africa and a margin)


# ----------------------------------------------------------------------------------------------- reading
def read_store(path):
    d = json.load(open(path))
    return [(t / 10.0, y / 262144.0 * 180 - 90, x / 262144.0 * 360 - 180) for t, x, y in (r[:3] for r in d.get("s") or [])]


def read_csv_gz(path):
    out = []
    with gzip.open(path, "rt", errors="replace") as f:       # appended gzip members read as one stream
        for ln in f:
            p = ln.strip().split(",")
            if len(p) < 3:
                continue
            try:
                out.append((float(p[0]), float(p[1]), float(p[2])))
            except ValueError:
                continue                                      # header or damaged line
    return out


def _hourly_winds(obj, lat, lon):
    """One Open-Meteo style answer -> {epoch of the hour (UTC): (east, north) km/h mean of 700/600/500 hPa}."""
    if not isinstance(obj, dict):
        return None
    h = obj.get("hourly") if isinstance(obj.get("hourly"), dict) else obj
    if not isinstance(h, dict) or "time" not in h:
        return None
    off = obj.get("utc_offset_seconds") or 0
    unit = str((obj.get("hourly_units") or {}).get("wind_speed_700hPa") or "km/h").lower()
    f = 3.6 if unit in ("m/s", "ms") else 1.852 if unit in ("kn", "kt", "knots") else 1.609 if unit in ("mph", "mp/h") else 1.0
    out = {}
    for i, ts in enumerate(h["time"]):
        try:
            if isinstance(ts, (int, float)):
                ep = int(ts)
            else:
                ep = int(datetime.strptime(str(ts)[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc).timestamp()) - off
            e = n = 0.0
            for lv in ("700", "600", "500"):
                sp, dr = h["wind_speed_%shPa" % lv][i], h["wind_direction_%shPa" % lv][i]
                e += -sp * f * math.sin(math.radians(dr)); n += -sp * f * math.cos(math.radians(dr))
            out[ep // 3600 * 3600] = (e / 3.0, n / 3.0)
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    return out or None


def read_wind_file(path, winds):
    """Contract format {"points": [[lat, lon], ...], "data": [...]} (data = one answer per point), or one answer."""
    try:
        d = json.load(gzip.open(path, "rt") if path.endswith(".gz") else open(path))
    except Exception as e:
        print("  (wind file %s not read: %s)" % (os.path.basename(path), str(e)[:60])); return
    if isinstance(d, dict) and "wx" in d and isinstance(d["wx"], dict):
        d = d["wx"]                                           # the tracker's own cache: {"ts": .., "wx": answer}
    if isinstance(d, dict) and "points" in d and "data" in d:
        data = d["data"]
        if isinstance(data, dict):
            data = [data]
        for pt, obj in zip(d["points"], data):
            w = _hourly_winds(obj, pt[0], pt[1])
            if w:
                winds.setdefault((round(pt[0], 3), round(pt[1], 3)), {}).update(w)
    elif isinstance(d, dict) and "latitude" in d:
        w = _hourly_winds(d, d["latitude"], d["longitude"])
        if w:
            winds.setdefault((round(d["latitude"], 3), round(d["longitude"], 3)), {}).update(w)
    elif isinstance(d, list):
        for obj in d:
            if isinstance(obj, dict) and "latitude" in obj:
                w = _hourly_winds(obj, obj["latitude"], obj["longitude"])
                if w:
                    winds.setdefault((round(obj["latitude"], 3), round(obj["longitude"], 3)), {}).update(w)


def load(paths, wx_files):
    strikes, winds = set(), {}
    for p in paths:
        if os.path.isdir(p):
            f = os.path.join(p, "strikes.csv.gz")
            if os.path.exists(f):
                strikes.update(read_csv_gz(f))
            for wf in sorted(glob.glob(os.path.join(p, "wind", "wind_*.json*"))):
                read_wind_file(wf, winds)
        elif p.endswith(".json"):
            strikes.update(read_store(p))
        else:
            strikes.update(read_csv_gz(p))
    for wf in wx_files:
        read_wind_file(wf, winds)
    rows = sorted(s for s in strikes if LAT0 <= s[1] <= LAT1 and LON0 <= s[2] <= LON1)
    return rows, winds


# ----------------------------------------------------------------------------------------------- clustering
def km_between(a, b):
    kx = 111.32 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot((a[0] - b[0]) * 110.57, (a[1] - b[1]) * kx)


def clusters_of(slot_rows):
    cells = {}
    for t, la, lo in slot_rows:
        cells.setdefault((int(math.floor(la / GRID)), int(math.floor(lo / GRID))), []).append((la, lo))
    seen, out = set(), []
    for c0 in cells:
        if c0 in seen:
            continue
        seen.add(c0)
        stack, pts = [c0], []
        while stack:
            c = stack.pop()
            pts.extend(cells[c])
            for di in (-1, 0, 1):
                for dj in (-1, 0, 1):
                    q = (c[0] + di, c[1] + dj)
                    if q in cells and q not in seen:
                        seen.add(q); stack.append(q)
        if len(pts) >= MIN_STRIKES:
            out.append({"lat": sum(p[0] for p in pts) / len(pts), "lon": sum(p[1] for p in pts) / len(pts), "n": len(pts)})
    return out


def track(rows, slot_s):
    if not rows:
        return [], 0, 0
    k0, k1 = int(rows[0][0] // slot_s), int(rows[-1][0] // slot_s)
    by = {}
    for r in rows:
        by.setdefault(int(r[0] // slot_s), []).append(r)
    live, done = [], []
    for k in range(k0, k1 + 1):
        cl = clusters_of(by.get(k, []))
        pairs = []
        for ti, tr in enumerate(live):
            last = tr["pts"][-1]
            gap = k - last["k"]
            for ci, c in enumerate(cl):
                d = km_between((last["lat"], last["lon"]), (c["lat"], c["lon"]))
                if d <= LINK_KM_10 * (slot_s / 600.0) * gap:
                    pairs.append((d, ti, ci))
        used_t, used_c = set(), set()
        for d, ti, ci in sorted(pairs):
            if ti in used_t or ci in used_c:
                continue
            used_t.add(ti); used_c.add(ci)
            live[ti]["pts"].append(dict(cl[ci], k=k))
        for ci, c in enumerate(cl):
            if ci not in used_c:
                live.append({"pts": [dict(c, k=k)]})
        keep = []
        for tr in live:
            (keep if k - tr["pts"][-1]["k"] < 2 else done).append(tr)      # one empty slot allowed
        live = keep
    return done + live, k0, k1


def fit(xs, ys, ws):
    sw = sum(ws); mx = sum(w * x for w, x in zip(ws, xs)) / sw; my = sum(w * y for w, y in zip(ws, ys)) / sw
    sxx = sum(w * (x - mx) ** 2 for w, x in zip(ws, xs))
    return 0.0 if sxx <= 0 else sum(w * (x - mx) * (y - my) for w, x, y in zip(ws, xs, ys)) / sxx


def describe(tracks, k0, k1, slot_s, winds):
    out = []
    for tr in tracks:
        p = tr["pts"]
        if len(p) < 2:
            continue
        n = sum(q["n"] for q in p)
        la = sum(q["lat"] * q["n"] for q in p) / n; lo = sum(q["lon"] * q["n"] for q in p) / n
        life = (p[-1]["k"] - p[0]["k"] + 1) * slot_s / 60.0
        s = {"region": region(la, lo), "lat": round(la, 3), "lon": round(lo, 3), "start": p[0]["k"] * slot_s, "life_min": life,
             "slots": len(p), "strikes": n, "rate": n / life, "peak10": max(q["n"] for q in p) * 600.0 / slot_s,
             "cut": p[0]["k"] <= k0 or p[-1]["k"] >= k1 - 1}
        if len(p) >= 3 and p[-1]["k"] - p[0]["k"] >= max(2, int(1200 // slot_s)):
            kx = 111.32 * math.cos(math.radians(la))
            hrs = [(q["k"] - p[0]["k"]) * slot_s / 3600.0 for q in p]
            ve = fit(hrs, [(q["lon"] - lo) * kx for q in p], [q["n"] for q in p])
            vn = fit(hrs, [(q["lat"] - la) * 110.57 for q in p], [q["n"] for q in p])
            sp = math.hypot(ve, vn)
            if sp <= 150:
                s.update(ve=ve, vn=vn, kmh=sp, heading=(math.degrees(math.atan2(ve, vn)) + 360) % 360)
                if winds:
                    best = min(winds, key=lambda w: km_between(w, (la, lo)))
                    hour = int((p[0]["k"] + p[-1]["k"] + 1) * slot_s / 2) // 3600 * 3600
                    w = winds[best].get(hour) or winds[best].get(hour + 3600) or winds[best].get(hour - 3600)
                    if w and km_between(best, (la, lo)) <= WIND_MAX_KM:
                        ws_ = math.hypot(*w)
                        s.update(wind_kmh=ws_, wind_heading=(math.degrees(math.atan2(w[0], w[1])) + 360) % 360, wind_km=km_between(best, (la, lo)))
                        if ws_ >= 5 and sp >= 5:                       # an angle between two near-zero arrows means nothing
                            s["ratio"] = sp / ws_
                            s["angle"] = (s["heading"] - s["wind_heading"] + 180) % 360 - 180     # + = storm goes to the RIGHT of the wind
        out.append(s)
    return out


# ----------------------------------------------------------------------------------------------- report
def med(v):
    v = sorted(v)
    return None if not v else (v[len(v) // 2] if len(v) % 2 else (v[len(v) // 2 - 1] + v[len(v) // 2]) / 2.0)


def mean_heading(storms):
    e = sum(s["ve"] for s in storms); n = sum(s["vn"] for s in storms)
    tot = sum(s["kmh"] for s in storms)
    if not storms or tot <= 0:
        return None, None
    return (math.degrees(math.atan2(e, n)) + 360) % 360, math.hypot(e, n) / tot     # direction, steadiness 0..1


COMP = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
comp = lambda h: "-" if h is None else COMP[int((h + 11.25) // 22.5) % 16]
f0 = lambda v, fmt="%.0f": "-" if v is None else fmt % v


def report(rows, storms, slot_s, winds, ntracks):
    sast = timezone(timedelta(hours=2))
    hm = lambda t: datetime.fromtimestamp(t, sast).strftime("%Y-%m-%d %H:%M")
    print("Strikes: %d in the area, %s to %s SAST (%.1f h).  Wind points: %d." % (
        len(rows), hm(rows[0][0]), hm(rows[-1][0]), (rows[-1][0] - rows[0][0]) / 3600.0, len(winds)))
    nreg = {}
    for t, la, lo in rows:
        r = region(la, lo); nreg[r] = nreg.get(r, 0) + 1
    print("\n%-13s %7s %6s %5s | %9s %9s %5s | %8s %9s %6s | %s" % (
        "region", "strikes", "storms", "cut", "life med", "life max", "rate", "moving n", "km/h med", "going", "storm vs 700-500 hPa wind"))
    summary = {}
    for r in list(REGIONS) + sorted(set(nreg) - set(REGIONS)):
        ss = [s for s in storms if s["region"] == r]
        if not ss and not nreg.get(r):
            continue
        mv = [s for s in ss if "kmh" in s]
        hd, steady = mean_heading(mv)
        wv = [s for s in mv if "ratio" in s]
        wtxt = "-"
        if wv:
            wtxt = "n=%d  speed x%.2f of the wind, %0.f deg off (median), %d of %d within 60 deg, lean %+.0f deg" % (
                len(wv), med([s["ratio"] for s in wv]), med([abs(s["angle"]) for s in wv]),
                sum(1 for s in wv if abs(s["angle"]) <= 60), len(wv), med([s["angle"] for s in wv]))
        print("%-13s %7d %6d %5d | %7s m %7s m %5s | %8d %9s %6s | %s" % (
            r, nreg.get(r, 0), len(ss), sum(1 for s in ss if s["cut"]), f0(med([s["life_min"] for s in ss])),
            f0(max([s["life_min"] for s in ss] or [None]) if ss else None), f0(med([s["rate"] for s in ss]), "%.2f"),
            len(mv), f0(med([s["kmh"] for s in mv])), ("%s %.1f" % (comp(hd), steady)) if hd is not None else "-", wtxt))
        summary[r] = {"strikes": nreg.get(r, 0), "storms": len(ss), "cut": sum(1 for s in ss if s["cut"]),
                      "life_med_min": med([s["life_min"] for s in ss]), "life_max_min": max([s["life_min"] for s in ss] or [0]) if ss else None,
                      "rate_med_per_min": med([s["rate"] for s in ss]), "moving": len(mv), "kmh_med": med([s["kmh"] for s in mv]),
                      "heading_deg": hd, "steadiness": steady, "wind_n": len(wv),
                      "wind_ratio_med": med([s["ratio"] for s in wv]), "wind_absangle_med": med([abs(s["angle"]) for s in wv]),
                      "wind_within60": sum(1 for s in wv if abs(s["angle"]) <= 60), "wind_lean_med": med([s["angle"] for s in wv])}
    print("\nstorms = chains of strike clusters seen in 2+ slots; cut = touching the start/end of the data (lifetime is a lower limit);"
          "\nrate = strikes per minute of lifetime (median); going = direction the storms travel TOWARDS and how alike they are (1.0 = all the"
          "\nsame way, 0 = every which way); lean + = storms travel to the right (clockwise) of the wind, - = to the left.")
    if ntracks:
        print("\nLongest-lived storms:")
        print("  %-16s %-13s %8s %8s %6s %7s %6s %5s %-4s  %s" % ("start SAST", "region", "lat", "lon", "life", "strikes", "peak10", "km/h", "to", "wind (km/h to, angle)"))
        for s in sorted(storms, key=lambda s: -s["life_min"])[:ntracks]:
            wt = ""
            if "wind_kmh" in s:
                wt = "%.0f %s" % (s["wind_kmh"], comp(s["wind_heading"])) + ("  %+.0f deg" % s["angle"] if "angle" in s else "")
            print("  %-16s %-13s %8.2f %8.2f %5.0fm %7d %6.0f %5s %-4s  %s%s" % (
                hm(s["start"]), s["region"], s["lat"], s["lon"], s["life_min"], s["strikes"], s["peak10"], f0(s.get("kmh")),
                comp(s.get("heading")), wt, "  (cut)" if s["cut"] else ""))
    return summary


def main():
    a = sys.argv[1:]
    opt = {"--slot": "10", "--tracks": "0", "--json": "", "--wx": []}
    paths, i = [], 0
    while i < len(a):
        if a[i] == "--wx":
            opt["--wx"].append(a[i + 1]); i += 2
        elif a[i] in opt:
            opt[a[i]] = a[i + 1]; i += 2
        else:
            paths.append(a[i]); i += 1
    if not paths:
        print(__doc__); return 2
    slot_s = int(float(opt["--slot"]) * 60)
    rows, winds = load(paths, opt["--wx"])
    if not rows:
        print("no strikes found in", paths); return 1
    tracks, k0, k1 = track(rows, slot_s)
    storms = describe(tracks, k0, k1, slot_s, winds)
    summary = report(rows, storms, slot_s, winds, int(opt["--tracks"]))
    if opt["--json"]:
        json.dump({"made": time.strftime("%Y-%m-%d %H:%M:%S"), "inputs": paths, "slot_min": slot_s / 60, "strikes": len(rows),
                   "t0": rows[0][0], "t1": rows[-1][0], "regions": summary, "storms": storms}, open(opt["--json"], "w"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
