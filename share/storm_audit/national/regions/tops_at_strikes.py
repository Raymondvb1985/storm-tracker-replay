#!/usr/bin/env python3
"""Coldest satellite cloud top within 15 km of every ground strike, per region (first look, 2026-12-10).  stdlib only.
Usage: tops_at_strikes.py IR_DIR STRIKES...   (IR_DIR = folder of ir_<YYYY-MM-DD-HHMM00>.png tiles of ONE tile; the tile
numbers are taken from the folder name "<tx>_<ty>" when it has that form, else 18_18.  STRIKES as for behaviour.py.)
The engine calls a storm "over" a place from the satellite only when the top within 15 km is at or below its "over" value
(factory -50 C, storm_tracker.py:2500) - this shows how often real strikes sit under cloud that cold, per region.
Read-only: imports the engine's PNG decoder without running it and without writing byte-code."""
import sys, os, math, glob
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, "/homeassistant/shell")
_argv = sys.argv; sys.argv = [_argv[0]]
import storm_tracker as T
sys.argv = _argv
import behaviour as B
from regions import region, REGIONS
from datetime import datetime, timezone

def main():
    ird, paths = sys.argv[1], sys.argv[2:]
    nm = os.path.basename(os.path.normpath(ird)).split("_")
    tx, ty = (int(nm[0]), int(nm[1])) if len(nm) == 2 and all(p.isdigit() for p in nm) else (18, 18)
    N = 32
    rows, _ = B.load(paths, [])
    frames = {}
    for f in glob.glob(os.path.join(ird, "ir_*.png")):
        try:
            frames[datetime.strptime(os.path.basename(f)[3:20], "%Y-%m-%d-%H%M%S").replace(tzinfo=timezone.utc).timestamp()] = f
        except ValueError:
            pass
    ft = sorted(frames)
    cache, res, skipped = {}, {}, 0
    for t, la, lo in rows:
        px = ((lo + 180) / 360.0 * N - tx) * 256
        py = ((1 - math.asinh(math.tan(math.radians(la))) / math.pi) / 2 * N - ty) * 256
        if not (4 <= px < 252 and 4 <= py < 252):
            continue
        near = min(ft, key=lambda x: abs(x + 300 - t)) if ft else None      # stamp = start of the 10-min picture
        if near is None or abs(near + 300 - t) > 900:
            skipped += 1; continue
        if near not in cache:
            w, h, ch, rr, _, _ = T.png_rgba(open(frames[near], "rb").read())
            cache[near] = rr[256:512] if (w == 256 and h >= 512 and ch == 1) else None
        ir = cache[near]
        if ir is None:
            skipped += 1; continue
        r = max(1, int(round(15.0 / (40075.0 * math.cos(math.radians(la)) / (256 * N)))))
        best = None
        for y in range(int(py) - r, int(py) + r + 1):
            for x in range(int(px) - r, int(px) + r + 1):
                if 0 <= x < 256 and 0 <= y < 256 and (x - px) ** 2 + (y - py) ** 2 <= r * r + 1:
                    v = ir[y][x]
                    if v == 0: continue
                    if ((x >> 4) + (y >> 4)) & 1: v = 255 - v
                    if best is None or v > best: best = v
        if best is not None:
            res.setdefault(region(la, lo), []).append(321.25 - 0.5431 * best - 273.15)
    print("tile %d_%d, %d pictures, %d strikes without a picture within 15 min" % (tx, ty, len(ft), skipped))
    print("%-13s %7s %8s %8s | share of strikes with the coldest top within 15 km at or below" % ("region", "strikes", "median", "warmest"))
    print("%-13s %7s %8s %8s | %6s %6s %6s %6s" % ("", "", "", "", "-38 C", "-45 C", "-50 C", "-58 C"))
    for rg in list(REGIONS):
        v = sorted(res.get(rg, []))
        if not v: continue
        sh = lambda lim: 100.0 * sum(1 for x in v if x <= lim) / len(v)
        print("%-13s %7d %7.0fC %7.0fC | %5.0f%% %5.0f%% %5.0f%% %5.0f%%" % (rg, len(v), v[len(v) // 2], v[-1], sh(-38), sh(-45), sh(-50), sh(-58)))

if __name__ == "__main__":
    main()
