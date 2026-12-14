#!/usr/bin/env python3
"""Storm & Solar Tracker engine (2026-11-17).  stdlib only.

Run by the command_line sensor "Storm Tracker" every 2 min.  Prints ONE JSON object
on stdout (state + attributes for HA) and writes the full picture to
www/storm/storm.json for the dashboard.

Data (both free, no key):
  * EUMETSAT MTG Lightning Imager "accumulated flash area" (WMS image, 5-min frames,
    ~10-15 min behind real time).  RainViewer/SAWS radar has NO South Africa data and
    Blitzortung has no detectors here - the satellite is the only free live source.
  * Open-Meteo: pressure, wind/gusts, CAPE, hail weather codes, 24 h forecast.

Args: --lat --lon --soc --usable --solar --load --overnight   (from HA templates)
"""
import sys, os, json, math, time, zlib, struct, threading, urllib.request, urllib.parse
from datetime import datetime, timezone, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(os.path.dirname(BASE), "www", "storm")
STATE_F = os.path.join(BASE, "storm_state.json")
IS_HOME = False      # true for the home site only (no --site)
# ===== DRAFT 2026-12-13 (review_2026-12-13_false/drafts) - NOT LIVE.  Four drafted changes, each behind its own switch.
# STORM_DRAFT = comma list of D1,D2,D3,D4 (empty = the live engine, nothing below runs).  "S" = shadow mode for the
# replay tool only: behaviour stays that of the live engine, but the drafts are worked out beside it (their own memory
# is kept in extra state keys) and DRAFT_BITE notes every run on which a draft WOULD have changed something.
import os as _os_draft
DRAFT = set(x for x in _os_draft.environ.get("STORM_DRAFT", "").split(",") if x)
D4_KM = float(_os_draft.environ.get("STORM_D4_KM", "30"))      # D4: a patch beyond this is "far"
DRAFT_BITE = set()
# ===== DRAFT E 2026-12-13 evening (review_2026-12-13_false/edge) - NOT LIVE.  Narrow limits on the "lightning-edge
# take-up" in confirm_eta (a patch the movement test called a miss is made a HIT because the lightning edge on its side
# came nearer).  Switches in STORM_DRAFT:
#   E1  two witnesses against one: no take-up when the Weather Service radar is fresh and puts no cell over the place
#       now or within 60 min (over_now / hit30 / hit60 all false).  Radar stale or absent = as today.
#   E2  the bearing must hold: no take-up when the bearing to the patch's nearest lightning has swung by more than
#       E2_DEG degrees (STORM_E2_DEG, default 15) over the 15-35 min used for the closing speed.
#   E3  the patch's OWN nearest lightning (followed along the movement, own_closing) must be closing too: no take-up
#       when that history exists and shows less than 10 km/h over 15-35 min, or less than 6 km/h over the last 8-16 min.
#       No own history = as today.     E3s = the same, but no own history also refuses (as the unused 4 Dec code did).
#   SE  shadow for the replay tool: nothing changes, E_LOG / DRAFT_BITE note what each switch WOULD have refused.
E2_DEG = float(_os_draft.environ.get("STORM_E2_DEG", "15"))
E_SW = frozenset(("E1", "E2", "E3", "E3s", "SE"))
E_LOG = []
# ===== DRAFT R 2026-12-13 night (review_2026-12-13_false/release) - NOT LIVE.  "Storm has passed" release that leans on
# GROUND STRIKES.  Seen live at Home 13 Dec: level 4 "Overhead" + backup held until 20:19, an hour after the last ground
# strike within 15 km, by satellite lightning within 10 km plus the cold cloud sheet behind the storm.
# GROUND-QUIET ("rq") is true on a run when ALL of these hold:
#   - the strike feed is fresh, its history reaches back R_MIN minutes, and the lightning picture is not stale
#   - the strike network DID see this storm: R_N or more ground strikes within R_KM km (in one 100-minute stretch)
#   - the last ground strike within R_KM km is R_MIN minutes old or more (and under 6 hours)
#   - no veto:  a tracked storm heading in ("hit", or a near miss passing within 8 km, with an arrival time, not stalled;
#               or the satellite "upwind storm" estimate) | a fresh Weather Service radar cell over the place now or within
#               30 min (R_RADAR=0 drops this veto; R_INB=0 drops the heading-in veto) | satellite lightning within 10 km at R_LI or more on this run (0.70 =
#               the engine's own "strong") | Home only: the house's own station measured R_RAIN mm or more in 10 minutes
# Switches in STORM_DRAFT (each does nothing unless rq is true):
#   R1  level: satellite-only evidence no longer makes "Overhead".  The "lightning within 8 km" hold (lit8) counts as
#       off, a storm listed as "over your home now" is dropped from the storms of concern, "over_home" is false.  What is
#       left is today's wording for a deep cloud without lightning ("Storm cloud overhead", level 2) - see R3.
#   R3  level: the deep cloud overhead with any lightning within 20 km ("cloud_near") is no storm of concern either ->
#       level 1, the ordinary 10-min cooldown and the 30-min all-clear wait start.
#   R2  backup only: no backup recommendation while nothing but satellite-over-you evidence is left (no tracked storm
#       other than "over you now", no radar/upwind estimate).  The level is not touched.
#   P   the PARKED draft of 10 Dec (review_2026-12-10/change), unchanged: the release of "heading for your home" + countdown
#       for a second storm also needs that storm inside the 30-minute stage (eta_min <= 32).  Independent of R1-R3.
#   SR  shadow for the replay tool: nothing changes, R_LOG / DRAFT_BITE note on which runs rq is true for each setting.
# With R1-R3 off nothing below runs.  The memory st["r_gs"] is written only when a switch (or SR) is on.
# ===== DRAFT C 2026-12-14 (review_2026-12-13_false/clear) - NOT LIVE.  "Storm has passed" came a median 107 min after the last
# ground strike within 8 km: the level was already low for 69 % of that time, and the 30-min wait kept being restarted by
# short returns to level 2 that had no ground strike within 25 km behind them (far-off "expected to HIT", radar forecast).
#   C1   the wait is C_MIN (20) minutes instead of 30          C1b  the wait is 15 minutes
#   C2   a run at level 2 (not 3+, nothing over the place) restarts the wait only when there is a ground strike within C_KM
#        (25 km) in the last 10 min or a fresh radar cell over the place now
# Shadow (SR): DRAFT_BITE notes "C1" / "C1b" / "C2" on every run where the switch would have acted.
C_MIN = float(_os_draft.environ.get("STORM_C_MIN", "20")); C_KM = float(_os_draft.environ.get("STORM_C_KM", "25"))
# ===== DRAFT H 2026-12-14 afternoon (review_2026-12-13_false/far) - NOT LIVE.  Far-off "expected to HIT" calls: of 110 that began
# beyond 15 km, a ground strike came within 8 km in 40 % (hits/cases/findings.txt); they raise "Storm approaching", start the
# backup and hold the level.  Draft: a tracked storm that is still FAR is a HEADS-UP (level stays Watch, no alert, no siren, no
# backup); it becomes a storm of concern - the firm warning - once it is no longer far.  "Far", per switch:
#   H1   more than H_KM (30) km away AND due in more than H_MIN (60) min      (firm: within 30 km OR within 60 min)   MAIN
#   H2   more than H_KM km away                                               (firm: within 30 km)
#   H3   due in more than H_MIN min                                           (firm: within 60 min)
#   H4   more than H_KM km away OR due in more than H_MIN min                 (firm: within 30 km AND within 60 min)
# Once a storm has been announced (ann_level 2+) the lines are H_KM + 10 km and H_MIN + 15 min, so it is not dropped by a wobble.
# The heads-up is NOT an alert (it does not use the quiet period): st["hu_seq"] counts up, st["hu"] holds its text; at most one
# per H_REPEAT (90) min and none while a storm is announced.  Shadow (SR): DRAFT_BITE notes each switch that would hold a storm.
H_KM = float(_os_draft.environ.get("STORM_H_KM", "30")); H_MIN = float(_os_draft.environ.get("STORM_H_MIN", "60")); H_REPEAT = 90
H_SW = {"H1", "H2", "H3", "H4"}
# ===== DRAFT N (fewer sirens, drafted 2026-12-14, NOT LIVE) =====
# Replays of 11-13 Dec: a storm gets about five sirens (106 of 255 were "Storm intensifying"), and no distance or
# ground-strike test separates the false ones from the real ones.  Draft: the FIRST siren of a storm stays as it is; a
# further siren in the same storm period sounds only for "STORM IMMINENT", "Storm overhead", a hail warning or hail newly
# likely.  The alert itself is still sent, only without the siren.  A storm period ends at "Storm has passed".
#   N1 = one ordinary siren per storm period, another allowed after N_REARM minutes     N2 = strictly one per storm period
#   N3 = N1 and an ordinary siren also needs a ground strike within N_GKM km in the last N_GMIN min (or a hail risk)
#   N4 = only "Storm intensifying" loses its siren after the first siren of the storm period
N_REARM = float(_os_draft.environ.get("STORM_N_REARM", "60")); N_GKM = float(_os_draft.environ.get("STORM_N_GKM", "40")); N_GMIN = float(_os_draft.environ.get("STORM_N_GMIN", "30"))
N_SW = {"N1", "N2", "N3", "N4"}
# ===== DRAFT G (siren needs evidence, drafted 2026-12-14 evening, NOT LIVE).  N1 (one ordinary siren per storm period) is
# live since 2026-12-14 and is built in here without a switch.  Of the 42 false sirens left, most sounded for a storm that
# only the satellite saw.  Draft: an ordinary siren needs the radar to agree (a radar cell within R km, or radar says it
# reaches the place within 60 min) OR a ground strike within G km in the last 30 min; "STORM IMMINENT" needs a ground
# strike within U km in the last 30 min.  Hail sirens and "Storm overhead" are left alone.  A source that is down or stale
# is not counted against the siren.  A siren held back is not used up: the next alert that passes sounds it.
#   mode: (R km, G km, U km)   None = that test is off
G_CFG = {"G1": (25, 25, 15), "G2": (None, None, 15), "G3": (25, 25, None), "G4": (20, 20, 15)}
G_SW = set(G_CFG)
SIREN_REARM_MIN = 60
def _h_far(c_, mode, ann):
    if c_.get("kind") not in ("hit", "near") or c_.get("stalled"): return False
    km_ = c_.get("km") if c_.get("km") is not None else 0
    eta_ = c_.get("eta_min") if c_.get("eta_min") is not None else 0
    fk_ = km_ > H_KM + (10 if ann else 0); fe_ = eta_ > H_MIN + (15 if ann else 0)
    return {"H1": fk_ and fe_, "H2": fk_, "H3": fe_, "H4": fk_ or fe_}[mode]
R_KM = float(_os_draft.environ.get("STORM_R_KM", "15"))        # ground strikes are looked for within this distance
R_MIN = float(_os_draft.environ.get("STORM_R_MIN", "30"))      # and must have been absent for this long
R_LI = float(_os_draft.environ.get("STORM_R_LI", "0.70"))      # satellite lightning within 10 km at this value still holds
R_RADAR = int(_os_draft.environ.get("STORM_R_RADAR", "1"))     # 1 = a radar cell over the place now / within 30 min still holds
R_N = 3                 # the network must have logged this many strikes within R_KM km before "no strikes" means anything
R_RAIN = 1.0            # Home only: mm in 10 min at the house's own station that still holds (NOT exercised in the replay)
R_KMS = (8, 10, 15, 20)
R_SW = frozenset(("R1", "R2", "R3", "SR"))
R_PSW = frozenset(("P", "SR"))
R_INB = int(_os_draft.environ.get("STORM_R_INB", "1"))         # 1 = a tracked storm heading in (or the upwind estimate) still holds
R_CFGS = {"main": (15, 30, 0.70, 1, 1), "k10": (10, 30, 0.70, 1, 1), "k20": (20, 30, 0.70, 1, 1), "m20": (15, 20, 0.70, 1, 1), "m45": (15, 45, 0.70, 1, 1),
          "x": (15, 30, 0.70, 0, 1), "s": (15, 30, 9.9, 1, 1),
          "g": (15, 30, 9.9, 0, 0)}     # the settings the shadow pass notes (name: km, min, satellite value, radar veto, heading-in veto); "g" = ground strikes (+ station) alone
R_LOG = []
OWN = None           # the house's own weather station right now (storm_station.live()), home site only - added 2026-11-27
OWN_ERR = None
WMS = "https://view.eumetsat.int/geoserver/wms"
SPAN = 3.0            # degrees each side of home
PX = 300              # image size (0.02 deg/px ~ 2.2 km)
FRAMES = 5            # 5-min frames -> 20 min of motion
LI_CAP = 0.7          # satellite lightning-imager pixels merged into the live-strike picture never count for more than this
BATT_KWH = 10.2
FLOOR_PCT = 16
RESERVE_KWH = 1.5     # wanted margin at sunrise before backup is "not needed"
LATE_HOUR = 15        # from this hour a severe storm always gets backup (no sun left to recover)
QUIET_MIN = 9         # minimum gap between announcements (asked for 10; 9 so the 15 -> 5 min steps both land)
HOLD_MIN = 10         # keep backup this long after the last severe reading
ALLCLEAR_MIN = 20     # "Storm has passed" only after this long with nothing heading in (was 30; live since 2026-12-14)
COOLDOWN_MIN = 10     # no storm of concern for this long = back to normal operation (backup release, all-clear).
                      # Not zero: cells flicker in and out between 5-min frames, and the Eskom relay / inverter
                      # must not be switched on-off-on (grid relay faults).  Was 30; user found that too long.
SAST = timezone(timedelta(hours=2))
COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
LEVELS = ["Clear", "Watch", "Approaching", "Severe", "Overhead"]


_FULL = {"N": "north", "NNE": "north north east", "NE": "north east", "ENE": "east north east", "E": "east",
         "ESE": "east south east", "SE": "south east", "SSE": "south south east", "S": "south", "SSW": "south south west",
         "SW": "south west", "WSW": "west south west", "W": "west", "WNW": "west north west", "NW": "north west",
         "NNW": "north north west"}


def spoken(txt):
    """Notification text -> text that reads well through Alexa."""
    import re
    s = re.sub(r"\b(NNE|ENE|ESE|SSE|SSW|WSW|WNW|NNW|NE|SE|SW|NW|N|E|S|W)\b", lambda m: _FULL[m.group(1)], txt or "")
    s = s.replace("km/h", "kilometres per hour").replace(" km", " kilometres").replace("ETA ~", "arriving in about ")
    s = s.replace("~", "about ").replace(" min.", " minutes.").replace(" min,", " minutes,").replace(" min ", " minutes ").replace(" min)", " minutes)")
    s = s.replace("hPa", "hectopascals").replace("kWh", "kilowatt hours").replace("HAIL IS LIKELY", "Hail is likely")
    return s


def arg(name, default=None):
    if "--" + name in sys.argv:
        try:
            return float(sys.argv[sys.argv.index("--" + name) + 1])
        except (ValueError, IndexError):
            return default
    return default


def http(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "storm-tracker/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def png_rgba(b):
    """Minimal PNG decoder -> (w, h, rows of RGBA bytes). 8-bit RGBA / RGB / palette."""
    if b[:4] != b"\x89PNG":
        raise ValueError("not png")
    i, idat, pal, trns = 8, b"", None, None
    while i < len(b):
        n, t = struct.unpack(">I4s", b[i:i + 8])
        c = b[i + 8:i + 8 + n]
        i += 12 + n
        if t == b"IHDR":
            w, h, bd, ct, _, _, il = struct.unpack(">IIBBBBB", c)
        elif t == b"PLTE":
            pal = c
        elif t == b"tRNS":
            trns = c
        elif t == b"IDAT":
            idat += c
    if bd != 8 or il:
        raise ValueError("unsupported png")
    ch = {6: 4, 2: 3, 3: 1, 0: 1}[ct]
    raw = zlib.decompress(idat)
    stride = w * ch
    rows, prev = [], bytearray(stride)
    p = 0
    for _ in range(h):
        f = raw[p]
        cur = bytearray(raw[p + 1:p + 1 + stride])
        p += 1 + stride
        if f == 1:
            for x in range(ch, stride):
                cur[x] = (cur[x] + cur[x - ch]) & 255
        elif f == 2:
            for x in range(stride):
                cur[x] = (cur[x] + prev[x]) & 255
        elif f == 3:
            for x in range(stride):
                a = cur[x - ch] if x >= ch else 0
                cur[x] = (cur[x] + ((a + prev[x]) >> 1)) & 255
        elif f == 4:
            for x in range(stride):
                a = cur[x - ch] if x >= ch else 0
                bb = prev[x]
                cc = prev[x - ch] if x >= ch else 0
                pp = a + bb - cc
                pa, pb, pc = abs(pp - a), abs(pp - bb), abs(pp - cc)
                pr = a if (pa <= pb and pa <= pc) else (bb if pb <= pc else cc)
                cur[x] = (cur[x] + pr) & 255
        rows.append(cur)
        prev = cur
    return w, h, ch, rows, pal, trns


def lit_pixels(b):
    """-> {(x, y): intensity 0..1} for every lightning pixel in a LI frame."""
    w, h, ch, rows, pal, trns = png_rgba(b)
    out = {}
    for y, row in enumerate(rows):
        if ch == 4:
            if not any(row[3::4]):
                continue
            for x in range(w):
                o = x * 4
                if row[o + 3] > 40:
                    r, g, bl = row[o], row[o + 1], row[o + 2]
                    if r > 245 and g > 245 and bl > 245:
                        continue
                    out[(x, y)] = max(0.05, min(1.0, 1 - (g + bl) / 510.0))
        elif ch == 3:
            for x in range(w):
                r, g, bl = row[x * 3:x * 3 + 3]
                if not (r > 245 and g > 245 and bl > 245):
                    out[(x, y)] = max(0.05, min(1.0, 1 - (g + bl) / 510.0))
        elif pal:
            for x in range(w):
                ix = row[x]
                if trns and ix < len(trns) and trns[ix] < 40:
                    continue
                r, g, bl = pal[ix * 3:ix * 3 + 3]
                if not (r > 245 and g > 245 and bl > 245):
                    out[(x, y)] = max(0.05, min(1.0, 1 - (g + bl) / 510.0))
    return out


WINDY_URL = "https://node.windy.com/blitz/v3/hot?version=3"
STRIKES_F = os.path.join(BASE, "storm_strikes.json")      # ONE store shared by every watched location
WINDY_N0 = 20.0       # strikes within ~4.5 km in 5 min that count as full-scale lightning (1.0).  Was 150 (a guess).
                      # 2026-11-25 Midrand hail storm: at most 3-8 strikes per 5 min near the damage, and the busiest
                      # spot in all of southern Africa in those two hours had 17.  With 20: 2 strikes = active (0.36),
                      # 5 = a core (0.59), 11 = top-end (0.82).


def windy_strikes(errs):
    """PRIMARY lightning source since 2026-11-24 (user's decision): the ground lightning network shown on
    windy.com (LINET, nowcast.de).  Strikes arrive ~30 s after they happen - the satellite picture was 15-25 min
    old.  The endpoint is the one the map itself polls and it is undocumented, so it is polled gently: at
    most once every 70 s for ALL locations together, and anything going wrong simply falls back to the
    satellite.
    The feed holds the last ~7 min of strikes worldwide; those over southern Africa are kept on disk for 100 min.
    Returns [(epoch_s, lat, lon), ...] when the store is fresh (last good fetch under 5.5 min ago), else None."""
    now = time.time()
    try:
        d = json.load(open(STRIKES_F))
    except Exception:
        d = {}
    rows = d.get("s") or []
    if now - d.get("try", 0) >= 70:
        d["try"] = now
        try:
            req = urllib.request.Request(WINDY_URL, headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=12) as r:
                b = r.read()
            if b[:2] == b"\x1f\x8b":
                import gzip
                b = gzip.decompress(b)
            vals = (json.loads(b).get("hotQueue") or {}).get("values") or []
            # x, y are 18-bit: lon = x/262144*360-180, lat = y/262144*180-90; t is in 0.1 s
            x0, x1 = int((10 + 180) / 360.0 * 262144), int((40 + 180) / 360.0 * 262144)
            y0, y1 = int((-38 + 90) / 180.0 * 262144), int((-12 + 90) / 180.0 * 262144)
            seen = set(map(tuple, rows))
            for v in vals:
                t, x, y = int(v[0]), int(v[1]), int(v[2])
                if x0 <= x <= x1 and y0 <= y <= y1:
                    seen.add((t, x, y))
            cut = (now - 100 * 60) * 10
            rows = sorted(r for r in seen if r[0] >= cut)
            if now - d.get("ok", 0) > 6.5 * 60:
                d["since"] = now - 6 * 60              # a gap longer than the feed's window: history restarts here
            d["ok"] = now
            # ---- back-fill (2026-11-24): after a start or a gap, older strikes are fetched from the same service's
            # history files - 5-min frames for the current hour, one file per earlier hour - a little per run,
            # until the last 100 min are complete.  Binary, big-endian: frame = u8 version(2), u16 count, then per
            # strike u16 xLow, u16 yLow, u8 flags (x += (flags & 0xC0) << 10, y += (flags & 0x30) << 12), u8 dt
            # in 0.1 s since the previous strike (255 = a u16 absolute offset follows).  Hour file = u8 version,
            # u8 frames, u32 length of each frame, then the frames.
            def frame(buf, t0ms):
                out = []
                if len(buf) < 9 or buf[0] != 2:
                    return out
                cnt, p_, t = struct.unpack(">H", buf[1:3])[0], 3, 0
                for _ in range(cnt):
                    if p_ + 6 > len(buf):
                        break
                    xl, yl, fl, dt = struct.unpack(">HHBB", buf[p_:p_ + 6])
                    p_ += 6
                    if dt == 255:
                        t = struct.unpack(">H", buf[p_:p_ + 2])[0]
                        p_ += 2
                    else:
                        t += dt
                    x, y = xl + ((fl & 0xC0) << 10), yl + ((fl & 0x30) << 12)
                    if x0 <= x <= x1 and y0 <= y <= y1:
                        out.append((int(t0ms // 100 + t), x, y))
                return out

            def grab(url):
                rq = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"})
                with urllib.request.urlopen(rq, timeout=12) as r_:
                    if r_.status == 204:
                        return b""
                    bb = r_.read()
                if bb[:2] == b"\x1f\x8b":
                    import gzip
                    bb = gzip.decompress(bb)
                return bb
            for _ in range(3):
                since = d.get("since", now)
                if since <= now - 98 * 60:
                    break
                f0 = (int(since) - 1) // 300 * 300
                h0 = f0 // 3600 * 3600
                try:
                    if h0 < int(now - 600) // 3600 * 3600:                   # an earlier hour: one file with 12 frames
                        bb = grab("https://node.windy.com/blitz/v3/60mins/%d?version=3" % (h0 * 1000))
                        if len(bb) > 2 and bb[0] == 1:
                            nfr = bb[1]
                            lens = struct.unpack(">%dI" % nfr, bb[2:2 + 4 * nfr])
                            q = 2 + 4 * nfr
                            for i_, ln in enumerate(lens):
                                seen.update(frame(bb[q:q + ln], (h0 + i_ * 300) * 1000))
                                q += ln
                        d["since"] = h0
                    else:
                        seen.update(frame(grab("https://node.windy.com/blitz/v3/5mins/%d?version=3" % (f0 * 1000)), f0 * 1000))
                        d["since"] = f0
                except Exception as e:
                    errs.append("windy history %s" % str(e)[:50])
                    break
            rows = sorted(r for r in seen if r[0] >= cut)
            d["s"] = rows
        except Exception as e:
            errs.append("windy %s" % str(e)[:60])
        try:
            json.dump(d, open(STRIKES_F + ".%d.tmp" % os.getpid(), "w"))
            os.replace(STRIKES_F + ".%d.tmp" % os.getpid(), STRIKES_F)
        except Exception as e:
            errs.append("strikes %s" % e)
    if now - d.get("ok", 0) > 5.5 * 60:
        return None
    return [(t / 10.0, y / 262144.0 * 180 - 90, x / 262144.0 * 360 - 180) for t, x, y in rows], d.get("ok", now), d.get("since", now)


def _get(url, timeout=12):
    """GET with a browser user agent, gzip accepted.  Returns bytes (b"" for an empty 204 answer)."""
    rq = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(rq, timeout=timeout) as r:
        if r.status == 204:
            return b""
        b = r.read()
    if b[:2] == b"\x1f\x8b":
        import gzip
        b = gzip.decompress(b)
    return b


def _save(path, obj):
    tmp = path + ".%d.tmp" % os.getpid()
    json.dump(obj, open(tmp, "w"))
    os.replace(tmp, path)


def _inside(lat, lon, poly):
    """poly = [[lat, lon], ...]"""
    ins, j = False, len(poly) - 1
    for i in range(len(poly)):
        (ya, xa), (yb, xb) = poly[i], poly[j]
        if (xa > lon) != (xb > lon) and lat < (yb - ya) * (lon - xa) / ((xb - xa) or 1e-12) + ya:
            ins = not ins
        j = i
    return ins


WARN_F = os.path.join(BASE, "storm_warnings.json")


def saws_warnings(lat, lon, errs):
    """Official SA Weather Service warnings whose area covers the place (added 2026-11-24).  Source: the feed
    behind the warnings map on weathersa.co.za (one record per warned area, with its outline).  It is ~670 kB,
    so it is read at most once every 20 min for all locations; only what is still valid is kept.
    These are issued by forecasters hours ahead - a heads-up for the day, not storm timing."""
    now = time.time()
    try:
        d = json.load(open(WARN_F))
    except Exception:
        d = {}
    if now - d.get("try", 0) >= 20 * 60:
        d["try"] = now
        try:
            keep = []
            nowl = datetime.now(SAST).replace(tzinfo=None)
            for r in json.loads(_get("https://www.weathersa.co.za/api/WarningAlerts", 25)):
                try:
                    exp = datetime.strptime(str(r.get("expires"))[:19], "%Y-%m-%dT%H:%M:%S")
                    if exp < nowl:
                        continue
                    poly = [[float(a), float(b)] for a, b in (pt.split(",") for pt in str(r.get("polygon") or "").split())]
                    if len(poly) < 3:
                        continue
                    lats = [q[0] for q in poly]; lons = [q[1] for q in poly]
                    if max(lats) < -30 or min(lats) > -21 or max(lons) < 24 or min(lons) > 33:
                        continue                                   # nowhere near any of the watched places
                    keep.append({"event": r.get("eevent") or r.get("headline"), "level": str(r.get("value") or "").replace("Warning ", ""),
                                 "severity": r.get("severity"), "start": str(r.get("startTime"))[:16], "expires": str(r.get("expires"))[:16],
                                 "area": r.get("areaDesc"), "what": " ".join(str(r.get("description") or "").split())[:300],
                                 "do": " ".join(str(r.get("instruction") or "").split())[:200], "poly": poly})
                except Exception:
                    continue
            d["ok"] = now
            d["w"] = keep
        except Exception as e:
            errs.append("warnings %s" % str(e)[:50])
        try:
            _save(WARN_F, d)
        except Exception:
            pass
    if now - d.get("ok", 0) > 3 * 3600:
        return None
    nowl = datetime.now(SAST).strftime("%Y-%m-%dT%H:%M")
    out, seen = [], set()
    for w in d.get("w") or []:
        if w["expires"] < nowl or not _inside(lat, lon, w["poly"]):
            continue
        k = (w["event"], w["level"], w["expires"])               # the same warning is re-issued with new start times
        if k in seen:
            continue
        seen.add(k)
        out.append({k_: w[k_] for k_ in ("event", "level", "severity", "start", "expires", "area", "what", "do")} | {"active": w["start"] <= nowl})
    out.sort(key=lambda w: (not w["active"], w["start"]))
    return out


def li_check(st, lat, lon, now, errs):
    """Cross-check of lightning intensity with the satellite lightning imager (added 2026-11-25).
    The live strike network (Windy/LINET) misses most in-cloud lightning here: on 2026-11-25 evening it logged
    2-4 strikes within 10 km of home while the user had "very bad lightning" overhead and the imager showed every
    pixel within 20 km lit at 0.93.  One small picture (about 65 km across) every 5 min per place; the answer is
    kept for 25 min so a failed request does not make the rating jump about.  Used ONLY to raise the intensity
    rating - positions, cells and timing stay with the live strikes (the imager runs 10-20 min behind)."""
    c = st.setdefault("lic", {})
    nowts = time.time()
    if nowts - c.get("try", 0) >= 280:
        c["try"] = nowts
        try:
            sp, n = 0.3, 30
            t = now.replace(second=0, microsecond=0)
            t -= timedelta(minutes=t.minute % 5 + 5)
            q = dict(service="WMS", version="1.3.0", request="GetMap", layers="mtg_fd:li_afa", styles="", crs="EPSG:4326",
                     bbox="%.3f,%.3f,%.3f,%.3f" % (lat - sp, lon - sp, lat + sp, lon + sp), width=n, height=n,
                     format="image/png", transparent="true", time=t.strftime("%Y-%m-%dT%H:%M:%SZ"))
            b = http(WMS + "?" + urllib.parse.urlencode(q), 8)
            if b[:4] == b"\x89PNG":
                px = lit_pixels(b)
                kpp = 2 * sp * 110.57 / n
                dist = lambda p_: math.hypot((p_[0] - n / 2 + 0.5) * kpp * math.cos(math.radians(lat)), (p_[1] - n / 2 + 0.5) * kpp)
                v10 = [v for p_, v in px.items() if dist(p_) <= 10]
                v20 = [v for p_, v in px.items() if dist(p_) <= 20]
                c["ok"] = nowts
                c["r"] = {"px10": len(v10), "max10": round(max(v10), 2) if v10 else 0, "px20": len(v20), "max20": round(max(v20), 2) if v20 else 0,
                          "act20": sum(1 for v in v20 if v >= 0.35)}
        except Exception as e:
            errs.append("li check %s" % str(e)[:40])
    if not c.get("r") or nowts - c.get("ok", 0) > 25 * 60:
        return None
    r = dict(c["r"]); r["age_min"] = int((nowts - c["ok"]) / 60) + 10
    return r


def cloud_tops_prev(lat, lon, t_frame, minutes, errs):
    """The cloud-top reader for the satellite picture `minutes` before t_frame (same tile, kept in one file per
    tile).  Used to see how far a storm's coldest dome has moved.  -> top_c(lat, lon, radius_km) or None."""
    n = 32
    xf = (lon + 180) / 360.0 * n
    yf = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    tx, ty = int(xf), int(yf)
    key = "5_%d_%d" % (tx, ty)
    fn = os.path.join(BASE, "storm_satprev%d_%s.png" % (minutes, key))
    tag = fn + ".stamp"
    stamp = (t_frame - timedelta(minutes=minutes)).strftime("%Y-%m-%d-%H%M00")
    try:
        have = open(tag).read().strip()
    except Exception:
        have = ""
    if have != stamp or not os.path.exists(fn):
        try:
            rq = urllib.request.Request("https://sat.windy.com/satellite/composite/%s/5/%d/%d/visir.png?mosaic=true" % (stamp, tx, ty),
                                        headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(rq, timeout=10) as r:
                b = r.read()
            if b[:2] == b"\x1f\x8b":
                import gzip
                b = gzip.decompress(b)
            if b[:4] != b"\x89PNG":
                raise ValueError("not a picture")
            open(fn + ".%d.tmp" % os.getpid(), "wb").write(b)
            os.replace(fn + ".%d.tmp" % os.getpid(), fn)
            open(tag, "w").write(stamp)
        except Exception as e:
            errs.append("sat prev %s" % str(e)[:40])
            return None
    try:
        w, h, ch, rows, _, _ = png_rgba(open(fn, "rb").read())
    except Exception:
        return None
    if w != 256 or h < 512 or ch != 1:
        return None
    ir = rows[256:512]
    kmpx = 40075.0 * math.cos(math.radians(lat)) / (256 * n)

    def top_c(la, lo, radius_km):
        px = ((lo + 180) / 360.0 * n - tx) * 256
        py = ((1 - math.asinh(math.tan(math.radians(la))) / math.pi) / 2 * n - ty) * 256
        r = max(1, int(round(radius_km / kmpx)))
        best = None
        for y in range(int(py) - r, int(py) + r + 1):
            if not 0 <= y < 256:
                continue
            row = ir[y]
            for x in range(int(px) - r, int(px) + r + 1):
                if 0 <= x < 256 and (x - px) ** 2 + (y - py) ** 2 <= r * r + 1:
                    v = row[x]
                    if v == 0:
                        continue
                    if ((x >> 4) + (y >> 4)) & 1:
                        v = 255 - v
                    if best is None or v > best:
                        best = v
        return None if best is None else round(321.25 - 0.5431 * best - 273.15)
    return top_c


def cold_dome(topfn, la0, lo0, rad_km, lat):
    """Centre of the coldest cloud dome within rad_km of a point: (lat, lon, coldest C) or None."""
    kxl = 111.32 * math.cos(math.radians(lat))
    pts = []
    k = int(rad_km / 3.3) + 1
    for i in range(-k, k + 1):
        for j in range(-k, k + 1):
            la, lo = la0 + i * 0.03, lo0 + j * 0.033
            if math.hypot((la - la0) * 110.57, (lo - lo0) * kxl) > rad_km:
                continue
            v = topfn(la, lo, 3)
            if v is not None:
                pts.append((v, la, lo))
    if len(pts) < 6:
        return None
    mn = min(p[0] for p in pts)
    if mn > -55:
        return None
    sel = [p for p in pts if p[0] <= mn + 5]
    w = [mn + 6 - p[0] for p in sel]
    return sum(p[1] * w_ for p, w_ in zip(sel, w)) / sum(w), sum(p[2] * w_ for p, w_ in zip(sel, w)) / sum(w), mn


def hull_ll(pts):
    """Convex hull of [(lat, lon), ...] as a list of [lat, lon]."""
    pts = sorted(set((round(a, 3), round(b, 3)) for a, b in pts))
    if len(pts) < 3:
        return None
    cross = lambda o, a, b: (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lo_, up_ = [], []
    for p_ in pts:
        while len(lo_) >= 2 and cross(lo_[-2], lo_[-1], p_) <= 0: lo_.pop()
        lo_.append(p_)
    for p_ in reversed(pts):
        while len(up_) >= 2 and cross(up_[-2], up_[-1], p_) <= 0: up_.pop()
        up_.append(p_)
    return [[a, b] for a, b in (lo_[:-1] + up_[:-1])]


def core_sweep(pts, ve, vn, age_h):
    """A storm's border carried along its motion.  pts = [(km east, km north of the place), ...].
    -> (nearest edge km now, any part will pass within 5 km, closest any part comes km, minutes until then)."""
    ed = min(math.hypot(e, n) for e, n in pts)
    if ed <= 5:
        return round(ed), True, 0, 0
    s2 = ve * ve + vn * vn
    if s2 < 4:
        return round(ed), False, round(ed), None
    sp = math.sqrt(s2)
    bc, bt, ht = None, None, None
    for e, n in pts:
        t = -(e * ve + n * vn) / s2
        if t - age_h <= 0:
            continue
        c = math.hypot(e + ve * t, n + vn * t)
        if bc is None or c < bc: bc, bt = c, t
        if c <= 5:
            ta = max(0.0, t - math.sqrt(25 - c * c) / sp)
            ht = ta if ht is None else min(ht, ta)
    if ht is not None and ht <= 5:
        return round(ed), True, 0, max(0, round((ht - age_h) * 60))
    if bc is not None:
        return round(ed), False, round(bc), max(0, round((bt - age_h) * 60))
    return round(ed), False, None, None            # every part of it is already moving away


def cell_outline(comp, lat, lon):
    """Outline of a tracked cell for the map (2026-11-25: "how do I know where cell A's boundaries are?"):
    the convex hull of its pixels as [lat, lon] points."""
    pts = sorted(set(comp))
    if len(pts) < 3:
        return None
    cross = lambda o, a, b: (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lo_, up_ = [], []
    for p_ in pts:
        while len(lo_) >= 2 and cross(lo_[-2], lo_[-1], p_) <= 0: lo_.pop()
        lo_.append(p_)
    for p_ in reversed(pts):
        while len(up_) >= 2 and cross(up_[-2], up_[-1], p_) <= 0: up_.pop()
        up_.append(p_)
    hull = lo_[:-1] + up_[:-1]
    if len(hull) > 40:
        hull = hull[::max(1, len(hull) // 40)]
    return [[round(lat + SPAN - (y_ + 0.5) * 2 * SPAN / PX, 3), round(lon - SPAN + (x_ + 0.5) * 2 * SPAN / PX, 3)] for (x_, y_) in hull]


def own_windy_id():
    """'pws-<id>' of the house's own station on Windy (from secrets.yaml), so its public copy is not read back in."""
    try:
        for ln in open(os.path.join(os.path.dirname(BASE), "secrets.yaml")):
            if ln.startswith("wx_windy_station_id:"):
                return "pws-" + ln.split(":", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return "pws-?"


def own_merge(out):
    """Home only (2026-11-27): the house's own weather station goes ahead of the Windy stations for measured gust,
    rain and the storm-front test.  A front seen at a Windy station is kept and stays named after that station."""
    o = OWN if IS_HOME else None
    if not o or o.get("gust") is None:
        return out
    out = dict(out or {"list": [], "n_fresh": 0})
    if out.get("front") and not out.get("front_name"):
        out["front_name"], out["front_km"] = out.get("near_name"), out.get("near_km")
    out["own"] = o
    out["list"] = [{"id": "own", "name": o["name"], "type": "own", "km": 0, "age": o["age_min"], "wind": o["wind"], "gust": o["gust"],
                    "dir": o["dir"], "temp": o["temp"], "rh": o["rh"], "qnh": o["qnh"], "rain": o["rain_60"], "rain_h": 1}] + list(out.get("list") or [])[:5]
    out["n_fresh"] = (out.get("n_fresh") or 0) + 1
    out.update(gust_kmh=o["gust"], gust_km=0, gust_name=o["name"], gust_age=o["age_min"],
               near_name=o["name"], near_km=0, near_age=o["age_min"], near_temp=o["temp"], near_rain=o["rain_60"], near_qnh=o["qnh"], near_wind=o["wind"],
               rain_mm=o["rain_60"], rain_hours=1, rain_km=0, rain_name=o["name"], rain_age=o["age_min"], rain_rise=o["rain_10"],
               rain_day=o["rain_24"], rain_day_since=o["rain_since"])
    if o.get("front"):
        out.update(front=True, front_why=o["front_why"], front_name=o["name"], front_km=0)
    return out


def own_now(W):
    """Home only (2026-11-27): the "now" figures shown on the storm page and the small display - temperature, feels
    like, humidity, dew point, wind and its direction - come from the house's own station, so they agree with the
    weather dashboard.  The forecast model's values are kept under W["model_now"].  Display only: W["gust"], which
    the alert rules use together with the forecast gusts, is left as it was (the measured gust has its own line)."""
    o = OWN
    if not o or o.get("temp") is None or W.get("now_src"):
        return
    W["model_now"] = {k: W.get(k) for k in ("temp", "feels", "humidity", "dew_point", "wind", "wind_dir", "wind_compass")}
    W["temp"], W["now_src"] = o["temp"], "station"
    if o.get("rh") is not None:
        W["humidity"] = o["rh"]
        try:
            import weather_calc as C_
            W["dew_point"] = round(C_.dew_point(o["temp"], o["rh"]), 1)
            W["feels"] = round(C_.apparent_temp(o["temp"], o["rh"], (o.get("wind") or 0) / 3.6), 1)
        except Exception:
            pass
    if o.get("wind") is not None:
        W["wind"] = o["wind"]
        if o["wind"] >= 2 and o.get("dir") is not None:
            W["wind_dir"] = o["dir"]
            W["wind_compass"] = COMPASS[int((o["dir"] + 11.25) // 22.5) % 16]
        else:
            W["wind_dir"], W["wind_compass"] = None, "calm"


def own_pressure(W, hrs, st):
    """Home only (2026-11-27): the pressure shown is the house's own station, airport-style (QNH), not the forecast
    model's sea-level figure.  At this altitude the two scales differ by several hPa, so the difference is measured on
    every run and (a) added to the model's hourly values, so the pressure chart joins up with the measured figure, and
    (b) remembered, so that while the station is silent the model figure is shown on the station's scale and nothing
    jumps.  The 3-hour change comes from the station once it has 3 hours of readings; until then the model's change
    is kept (a change is the same on either scale)."""
    if not IS_HOME or "pressure_src" in W:
        return
    own_now(W)
    model, q, off = W.get("pressure"), (OWN or {}).get("qnh"), st.get("p_off")
    if q is not None:
        if model is not None:
            d = q - model
            off = d if off is None or abs(d - off) > 3 else off + 0.2 * (d - off)
            st["p_off"] = round(off, 2)
        W["pressure"], W["pressure_src"] = round(q, 1), "station"
        if OWN.get("p") is not None:
            W["surface_pressure"] = OWN["p"]
        if OWN.get("qnh_3h") is not None:
            tr = W["pressure_trend_3h"] = OWN["qnh_3h"]
            W["pressure_tendency"] = ("falling fast" if tr <= -3 else "falling" if tr <= -1 else
                                      "rising fast" if tr >= 3 else "rising" if tr >= 1 else "steady")
    elif off is not None and model is not None:
        W["pressure"], W["pressure_src"] = round(model + off, 1), "model+offset"
    else:
        return
    W["pressure_model"] = model
    if off is not None:
        W["pressure_offset"] = round(off, 1)
        for h in hrs or []:
            if h.get("p") is not None:
                h["p"] = round(h["p"] + off, 1)


def nearby_stations(st, lat, lon, errs):
    """Measured weather from the stations nearest the place (added 2026-11-24): the list Windy shows for a point -
    personal stations (some report every 5 min) and airports.  One small request per location every 5 min.
    Gives real gusts / pressure / rain next to the house, and flags the arrival of a storm's gust front:
    a sudden jump in gusts, or a sharp temperature drop, at a fresh station within 15 km."""
    now = time.time()
    c = st.setdefault("stn", {})
    if now - c.get("try", 0) >= 290:
        c["try"] = now
        try:
            rows = []
            for r in json.loads(_get("https://node.windy.com/pois/v2/stations/%.3f/%.3f" % (lat, lon))):
                if r.get("dist") is None or r["dist"] > 45:
                    continue
                if IS_HOME and str(r.get("id") or "") == own_windy_id():
                    continue                   # the house's own station, now shared on Windy: it is read directly (own_merge)
                kmh = lambda v: None if v is None else round(v * 3.6)
                rows.append({"id": r.get("id"), "name": str(r.get("name") or "")[:28], "type": r.get("type"), "km": round(r["dist"], 1),
                             "age": r.get("diff"), "wind": kmh(r.get("wind")), "gust": kmh(r.get("gust")), "dir": r.get("dir"),
                             "temp": None if r.get("temp") is None else round(r["temp"], 1), "rh": None if r.get("rh") is None else round(r["rh"]),
                             "qnh": None if r.get("qnh") is None or r.get("type") == "madis" else round(r["qnh"], 1),   # MADIS pressure is unreliable
                             "rain": r.get("precip"), "rain_h": r.get("precip_time")})
            c["ok"] = now
            c["rows"] = rows
            # history of the nearest FRESH station (for the gust-front test)
            fresh = [r for r in rows if r["age"] is not None and r["age"] <= 12 and r["km"] <= 15 and r["gust"] is not None]
            if fresh:
                f = fresh[0]
                h = [x for x in c.get("hist", []) if now - x[0] <= 40 * 60 and x[1] == f["id"]]
                h.append([now, f["id"], f["gust"], f["temp"], f["qnh"]])
                c["hist"] = h[-12:]
            # measured rain (2026-11-25): Windy gives a rolling total over rain_h hours; keep its recent values so a
            # jump between two readings shows rain falling right now
            wet = [r for r in rows if r["age"] is not None and r["age"] <= 20 and r["km"] <= 8 and r.get("rain") is not None]
            rh = [x for x in c.get("rhist", []) if now - x[0] <= 30 * 60]
            for r in wet[:4]:
                rh.append([now, r["id"], r["rain"]])
            c["rhist"] = rh[-40:]
            # 24-hour total (user 2026-11-25): Windy only gives the last hour, so one reading per station is kept each
            # hour and the last 24 are added up.  Until a full day has been collected the page says since when.
            # one running record per PLACE (not per station): the station used can change from one reading to the
            # next (2026-11-25: the total "reset" when a second station overtook the first)
            if wet:
                wf = max([r for r in wet if r["km"] <= wet[0]["km"] + 5], key=lambda r: r["rain"])
                rs = [x for x in c.get("rsite", []) if now - x[0] <= 24.2 * 3600]
                if not rs:                                         # carry over what the per-station record already had
                    old = max((c.get("rday") or {}).values(), key=lambda l: sum(x[1] or 0 for x in l), default=[])
                    rs = [x for x in old if now - x[0] <= 24.2 * 3600]
                if not rs or now - rs[-1][0] >= 59.5 * 60:
                    rs.append([now, wf["rain"]])
                c["rsite"] = rs[-26:]
                c.pop("rday", None)
        except Exception as e:
            errs.append("stations %s" % str(e)[:50])
    if now - c.get("ok", 0) > 20 * 60:
        return own_merge(None)
    rows = c.get("rows") or []
    fresh = [r for r in rows if r["age"] is not None and r["age"] <= 20]
    near = [r for r in fresh if r["km"] <= 15 and r["gust"] is not None]
    out = {"list": (fresh or rows)[:6], "n_fresh": len(fresh)}
    if near:
        g = max(near, key=lambda r: r["gust"])
        out.update(gust_kmh=g["gust"], gust_km=g["km"], gust_name=g["name"], gust_age=g["age"])
        n0 = near[0]
        out.update(near_name=n0["name"], near_km=n0["km"], near_age=n0["age"], near_temp=n0["temp"], near_rain=n0["rain"], near_qnh=n0["qnh"], near_wind=n0["wind"])
    wet = [r for r in fresh if r["km"] <= 8 and r.get("rain") is not None]
    if wet:
        # several stations can be equally near and one may have no working rain gauge (reads 0): take the wettest
        # within 5 km of the nearest one
        w0 = max([r for r in wet if r["km"] <= wet[0]["km"] + 5], key=lambda r: r["rain"])
        rh = [x for x in (c.get("rhist") or []) if x[1] == w0["id"] and now - x[0] <= 13 * 60]
        rise = round(max(0.0, w0["rain"] - min(x[2] for x in rh)), 1) if len(rh) >= 2 else None
        out.update(rain_mm=round(w0["rain"], 1), rain_hours=w0.get("rain_h") or 1, rain_km=w0["km"], rain_name=w0["name"],
                   rain_age=w0["age"], rain_rise=rise)
        dd = [x for x in (c.get("rsite") or []) if now - x[0] <= 24 * 3600]
        if dd:
            dt = (now - dd[-1][0]) / 60.0
            # rain since the last hourly reading: the current last-hour figure minus the share of that reading still inside it
            day = sum(x[1] or 0 for x in dd) + max(0.0, (w0["rain"] or 0) - (dd[-1][1] or 0) * max(0.0, 1 - dt / 60.0))
            start = dd[0][0] - 3600
            out.update(rain_day=round(day, 1), rain_day_since=None if now - start >= 23.5 * 3600 else int(start))
    h = c.get("hist") or []
    if len(h) >= 2:
        old = [x for x in h[:-1] if now - x[0] <= 20 * 60]
        if old:
            g0, t0_ = min(x[2] for x in old), max((x[3] for x in old if x[3] is not None), default=None)
            g1, t1_ = h[-1][2], h[-1][3]
            why = []
            if g1 - g0 >= 25 and g1 >= 40: why.append("gusts jumped from %d to %d km/h" % (g0, g1))
            if t0_ is not None and t1_ is not None and t0_ - t1_ >= 4: why.append("temperature fell %.0f degrees" % (t0_ - t1_))
            if g1 >= 60: why.append("gusts of %d km/h" % g1)
            if why:
                out.update(front=True, front_why=" and ".join(why))
    return own_merge(out)


EC_F = os.path.join(BASE, "storm_ecmwf.json")


def ecmwf_outlook(lat, lon, errs):
    """Thunderstorm OUTLOOK for the next ~24 h from the ECMWF weather model (added 2026-11-24): the forecast
    lightning density Windy draws as its "Thunderstorms" layer, read at the place and within ~50 km of it for
    every 3-hour step.  The model runs twice a day, so this is a guide to WHEN storms are likely today - not
    tracking.  Tiles: ims.windy.com .../wm_grid_257/4/x/y/lightdens-surface.png = 257x265 RGBA PNG; rows 0-7 are
    a header carrying 7 float32 (min/max per colour channel), rows 8.. the data; value = min + R*(max-min)/255,
    density = 2**value - 0.001 (flashes per km2).  Index read at most every 30 min; tiles once per model run."""
    now = time.time()
    try:
        d = json.load(open(EC_F))
    except Exception:
        d = {}
    if now - d.get("try", 0) >= 30 * 60:
        d["try"] = now
        try:
            ref = json.loads(_get("https://node.windy.com/metadata/v1.0/forecast/ecmwf-hres/minifest.json")).get("ref")
            if ref and ref != d.get("ref"):
                d["ref"] = ref
                d["vals"] = {}
                for fn_ in os.listdir(BASE):                       # tiles of the previous run
                    if fn_.startswith("storm_ec_") and fn_.endswith(".png"):
                        try: os.remove(os.path.join(BASE, fn_))
                        except Exception: pass
        except Exception as e:
            errs.append("ecmwf index %s" % str(e)[:50])
        try:
            _save(EC_F, d)
        except Exception:
            pass
    ref = d.get("ref")
    if not ref:
        return None
    t_ref = datetime.strptime(ref[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    nowu = datetime.now(timezone.utc)
    n = 16
    xf = (lon + 180) / 360.0 * n
    yf = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    tx, ty = int(xf), int(yf)
    col, row = int(round((xf - tx) * 256)), int(round((yf - ty) * 256))
    skey = "%d_%d_%d_%d" % (tx, ty, col, row)
    vals = d.setdefault("vals", {}).setdefault(skey, {})
    steps, fetched, changed = [], 0, False
    k = 1
    while k <= 48:
        tv = t_ref + timedelta(hours=3 * k)
        k += 1
        if tv < nowu - timedelta(hours=2) or tv > nowu + timedelta(hours=25):
            continue
        vk = tv.strftime("%Y%m%d%H")
        if vk not in vals:
            fn = os.path.join(BASE, "storm_ec_%s_%d_%d.png" % (vk, tx, ty))
            try:
                if not os.path.exists(fn):
                    if fetched >= 3:                               # a few per run; the rest on the next runs
                        continue
                    fetched += 1
                    b = _get("https://ims.windy.com/im/v3.0/forecast/ecmwf-hres/%s/%s/wm_grid_257/4/%d/%d/lightdens-surface.png"
                             % (t_ref.strftime("%Y%m%d%H"), vk, tx, ty))
                    if b[:4] != b"\x89PNG":
                        raise ValueError("not a picture")
                    open(fn + ".%d.tmp" % os.getpid(), "wb").write(b)
                    os.replace(fn + ".%d.tmp" % os.getpid(), fn)
                w, h, ch, rows, _, _ = png_rgba(open(fn, "rb").read())
                if w != 257 or h < 265 or ch != 4:
                    raise ValueError("unexpected tile %dx%d/%d" % (w, h, ch))
                hb = bytearray()
                for a in range(28):
                    x = 2 + 4 * a
                    r_, g_, b_ = rows[4][x * 4:x * 4 + 3]
                    hb.append(((int(round(r_ / 64.0)) & 3) << 6) + ((int(round(g_ / 16.0)) & 15) << 2) + (int(round(b_ / 64.0)) & 3))
                rmin, rmax = struct.unpack("<7f", bytes(hb))[:2]
                dens = lambda cc, rr: max(0.0, 2 ** (rmin + rows[8 + rr][cc * 4] * (rmax - rmin) / 255.0) - 0.001) if rows[8 + rr][cc * 4 + 3] else 0.0
                at = dens(min(256, col), min(256, row))
                mx = max(dens(cc, rr) for rr in range(max(0, row - 6), min(257, row + 7)) for cc in range(max(0, col - 6), min(257, col + 7)))
                vals[vk] = [round(at, 4), round(mx, 4)]
                changed = True
            except Exception as e:
                errs.append("ecmwf tile %s" % str(e)[:50])
                continue
        at, mx = vals[vk]
        lvl = 3 if at >= 0.5 else 2 if at >= 0.1 or mx >= 0.8 else 1 if at >= 0.01 or mx >= 0.1 else 0
        steps.append({"t": tv.astimezone(SAST).strftime("%H:%M"), "day": tv.astimezone(SAST).strftime("%a"), "dens": at, "near": mx, "lvl": lvl,
                      "past": tv < nowu - timedelta(minutes=90)})
    if changed:
        try:
            _save(EC_F, d)
        except Exception:
            pass
    if not steps:
        return None
    fut = [s_ for s_ in steps if not s_["past"]]
    # the FIRST spell of likely storms (consecutive 3-h steps), then any later spell as "again ..."
    runs, cur = [], []
    for s_ in fut:
        if s_["lvl"] >= 2:
            cur.append(s_)
        elif cur:
            runs.append(cur); cur = []
    if cur:
        runs.append(cur)
    today = datetime.now(SAST).strftime("%a")
    when = lambda s_: s_["t"] if s_["day"] == today else "tomorrow " + s_["t"]

    def spell(r):
        pk = max(r, key=lambda s_: (s_["lvl"], s_["dens"], s_["near"]))
        return "%s %s" % ("very likely" if pk["lvl"] == 3 else "likely", when(r[0]) if len(r) == 1 else "%s to %s" % (when(r[0]), r[-1]["t"]))
    if runs:
        txt = "thunderstorms " + spell(runs[0]) + ("" if len(runs) == 1 else ", again " + spell(runs[1]))
    elif any(s_["lvl"] == 1 for s_ in fut):
        pk = max(fut, key=lambda s_: (s_["lvl"], s_["near"]))
        txt = "a slight chance of thunderstorms, mainly near " + when(pk)
    else:
        txt = "no thunderstorms expected in the next 24 h"
    return {"run": t_ref.strftime("%d %b %H:%MZ"), "steps": steps, "text": txt}


SAT_INFO = "https://sat.windy.com/satellite/composite.json"
SAT_F = os.path.join(BASE, "storm_sat.json")              # shared index: newest frame + which tiles are on disk


def cloud_tops(lat, lon, errs):
    """Cloud-top temperatures from the satellite infrared picture Windy serves (added 2026-11-24).  One map tile
    (zoom 5, ~4.4 km per pixel, ~560 km across) per location, fetched once per new 10-min picture; the index is
    read at most once every 150 s for all locations.  Returns (top_c(lat, lon, radius_km) -> coldest cloud top in
    deg C or None, picture time as datetime) or None.  Colder = taller cloud: about -40 C is deep cloud, -55 C and
    colder is a tall thunderstorm top.  Tile = 256x512 grey PNG, top half visible / bottom half infrared, every
    other 16x16 square stored inverted; infrared byte -> kelvin = 321.25 - 0.5431 * byte."""
    now = time.time()
    try:
        d = json.load(open(SAT_F))
    except Exception:
        d = {}
    ua = {"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"}

    def get(url):
        with urllib.request.urlopen(urllib.request.Request(url, headers=ua), timeout=12) as r:
            b = r.read()
        if b[:2] == b"\x1f\x8b":
            import gzip
            b = gzip.decompress(b)
        return b
    if now - d.get("try", 0) >= 150:
        d["try"] = now
        try:
            newest = None
            for im in json.loads(get(SAT_INFO)).get("images") or []:
                src = [q for q in im.get("sources") or [] if str(q.get("sat", "")).startswith("deg0e")]
                if not src or src[0].get("frame_time") == im.get("frame_time"):       # Meteosat scan for this frame is in
                    if newest is None or im["frame_time"] > newest:
                        newest = im["frame_time"]
            if newest:
                d["frame"] = newest
        except Exception as e:
            errs.append("sat index %s" % str(e)[:50])
    frame = d.get("frame")
    if not frame:
        return None
    n = 32
    xf = (lon + 180) / 360.0 * n
    yf = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    tx, ty = int(xf), int(yf)
    key = "5_%d_%d" % (tx, ty)
    fn = os.path.join(BASE, "storm_sat_%s.png" % key)
    tiles = d.setdefault("tiles", {})
    if tiles.get(key) != frame or not os.path.exists(fn):
        try:
            stamp = frame[:10] + "-" + frame[11:13] + frame[14:16] + "00"
            b = get("https://sat.windy.com/satellite/composite/%s/5/%d/%d/visir.png?mosaic=true" % (stamp, tx, ty))
            if b[:4] != b"\x89PNG":
                raise ValueError("not a picture")
            open(fn + ".%d.tmp" % os.getpid(), "wb").write(b)
            os.replace(fn + ".%d.tmp" % os.getpid(), fn)
            tiles[key] = frame
        except Exception as e:
            errs.append("sat tile %s" % str(e)[:50])
    try:
        json.dump(d, open(SAT_F + ".%d.tmp" % os.getpid(), "w"))
        os.replace(SAT_F + ".%d.tmp" % os.getpid(), SAT_F)
    except Exception:
        pass
    if not tiles.get(key) or not os.path.exists(fn):
        return None
    w, h, ch, rows, _, _ = png_rgba(open(fn, "rb").read())
    if w != 256 or h < 512 or ch != 1:
        return None
    ir = rows[256:512]
    kmpx = 40075.0 * math.cos(math.radians(lat)) / (256 * n)

    def top_c(la, lo, radius_km):
        px = ((lo + 180) / 360.0 * n - tx) * 256
        py = ((1 - math.asinh(math.tan(math.radians(la))) / math.pi) / 2 * n - ty) * 256
        r = max(1, int(round(radius_km / kmpx)))
        best = None
        for y in range(int(py) - r, int(py) + r + 1):
            if not 0 <= y < 256:
                continue
            row = ir[y]
            for x in range(int(px) - r, int(px) + r + 1):
                if 0 <= x < 256 and (x - px) ** 2 + (y - py) ** 2 <= r * r + 1:
                    v = row[x]
                    if v == 0:
                        continue                                         # no data
                    if ((x >> 4) + (y >> 4)) & 1:
                        v = 255 - v
                    if best is None or v > best:
                        best = v
        return None if best is None else round(321.25 - 0.5431 * best - 273.15)
    t_frame = datetime.strptime(tiles[key][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    return top_c, t_frame


SAWS_URL = "https://www.weathersa.co.za/api/StormTrack"
SAWS_F = os.path.join(BASE, "storm_saws.json")            # shared by every watched location


def saws_cells(lat, lon, errs):
    """Second, independent storm source (added 2026-11-24): the storm cells the SA Weather Service tracks, from the
    feed behind its own Storm Tracker web page - each cell's outline now and where SAWS expects it in 30 and 60
    minutes.  Free, no login, but undocumented (no terms published): fetched at most once a minute for all
    locations together.  SAWS itself publishes a new set only every 6-10 min, 4-8 min after its time stamp.  INFORMATION ONLY for now: it is shown on the map and in the
    texts but does not change the storm level, alerts or backup - it has not yet been seen through a storm over
    Gauteng, so its coverage here is unproven.
    Returns a dict for this location, or None when there is nothing usable."""
    now = time.time()
    try:
        d = json.load(open(SAWS_F))
    except Exception:
        d = {}
    if now - d.get("try", 0) >= 60:                       # was 150 s; SAWS publishes every 6-10 min (measured 2026-11-24), so this only trims the wait for a new set
        d["try"] = now
        try:
            req = urllib.request.Request(SAWS_URL, headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=12) as r:
                b = r.read()
            if b[:2] == b"\x1f\x8b":
                import gzip
                b = gzip.decompress(b)
            cells = {}
            tcur = None
            for row in json.loads(b):
                pts = [[round(float(a), 3), round(float(o), 3)] for a, o in row.get("points") or []]
                if len(pts) < 3:
                    continue
                inst = row.get("instance")
                key = {"current": "cur", "forecast30": "f30", "forecast60": "f60"}.get(inst)
                if not key:
                    continue
                cells.setdefault(str(row.get("stormID")), {})[key] = pts
                if key == "cur":
                    tcur = row.get("instanceTime") or tcur
            d["ok"] = now
            d["t"] = tcur
            d["cells"] = cells
        except Exception as e:
            errs.append("saws %s" % str(e)[:60])
        try:
            json.dump(d, open(SAWS_F + ".%d.tmp" % os.getpid(), "w"))
            os.replace(SAWS_F + ".%d.tmp" % os.getpid(), SAWS_F)
        except Exception as e:
            errs.append("saws file %s" % e)
    if not d.get("t") or now - d.get("ok", 0) > 20 * 60:
        return None
    try:                                                   # the feed's times carry no zone; they are SA time
        age = (datetime.now(SAST).replace(tzinfo=None) - datetime.strptime(d["t"][:19], "%Y-%m-%dT%H:%M:%S")).total_seconds() / 60.0
    except Exception:
        return None
    kxd = 111.32 * math.cos(math.radians(lat))

    def dist(poly):                                        # km from the place to the outline (0 = inside it), bearing
        inside, j, best, bb = False, len(poly) - 1, 1e9, 0
        for i in range(len(poly)):
            (ya, xa), (yb, xb) = poly[i], poly[j]
            if (xa > lon) != (xb > lon) and lat < (yb - ya) * (lon - xa) / ((xb - xa) or 1e-12) + ya:
                inside = not inside
            j = i
            dx, dy = (xa - lon) * kxd, (ya - lat) * 110.57
            dd = math.hypot(dx, dy)
            if dd < best:
                best, bb = dd, (math.degrees(math.atan2(dx, dy)) + 360) % 360
        return (0.0 if inside else best), bb

    out, near, h30, h60 = [], None, None, None
    for cid, c in (d.get("cells") or {}).items():
        ref = c.get("cur") or c.get("f30") or c.get("f60")
        km, brg = dist(ref)
        if km > 450:
            continue
        e = {"id": cid, "km": round(km), "dir": COMPASS[int((brg + 11.25) // 22.5) % 16]}
        for k in ("cur", "f30", "f60"):
            if c.get(k):
                e[k] = c[k]
        if c.get("cur") and (near is None or km < near["km"]):
            near = e
        for k, tag in (("f30", 30), ("f60", 60)):
            if c.get(k) and dist(c[k])[0] <= 8:            # forecast outline over the place, or within 8 km of it
                e["hit"] = min(e.get("hit", 99), tag)
        if c.get("cur") and km <= 8:
            e["hit"] = 0
        if "hit" in e:
            if e["hit"] <= 30 and (h30 is None or km < h30["km"]): h30 = e
            if h60 is None or km < h60["km"]: h60 = e
        out.append(e)
    out.sort(key=lambda e: e["km"])
    return {"t": d["t"][11:16], "age_min": int(round(age)), "stale": age > 30, "n": len(out), "cells": out[:60],
            "nearest_km": near["km"] if near else None, "nearest_dir": near["dir"] if near else None,
            "over_now": bool(near and near["km"] <= 8), "hit30": bool(h30), "hit60": bool(h60)}


def rdt_frame(st, now, lat, lon, errs):
    """Backup picture from EUMETSAT RDT storm cells.  Returns (time, {(x, y): intensity}) or None.
    Feature fields (checked 2026-11-19 against cell displacement between frames): MvtDirecti = bearing the
    cell moves TOWARDS, MvtSpeed ~ km/h; BTmin = coldest cloud top (deg C), CRainRate = convective rain mm/h."""
    key = "%.2f,%.2f" % (lat, lon)
    c = st.get("rdt") or {}
    feats = t_used = None
    if c.get("key") == key and time.time() - c.get("fetched", 0) < 6 * 60:
        feats, t_used = c["feats"], datetime.strptime(c["t"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    else:
        def gfi(t, w, s_, e, n, count):
            q = dict(service="WMS", version="1.1.1", request="GetFeatureInfo", layers="msg_fes:rdt", query_layers="msg_fes:rdt",
                     styles="", srs="EPSG:4326", bbox="%.3f,%.3f,%.3f,%.3f" % (w, s_, e, n), width=300, height=300, x=150, y=150,
                     buffer=215, feature_count=count, info_format="application/json", time=t.strftime("%Y-%m-%dT%H:%M:%SZ"))
            return json.loads(http(WMS + "?" + urllib.parse.urlencode(q), 7)).get("features") or []
        t0 = now.replace(second=0, microsecond=0)
        t0 -= timedelta(minutes=t0.minute % 15)
        for k in (2, 3, 4):                               # newest slot that is published (35-50 min behind)
            t = t0 - timedelta(minutes=15 * k)
            try:
                # a slot that is not published yet answers empty: the Congo basin always has cells, so ask there first
                if not gfi(t, 12, -10, 32, 5, 1):
                    continue
                raw = gfi(t, lon - SPAN, lat - SPAN, lon + SPAN, lat + SPAN, 200)
            except Exception as e:
                errs.append("rdt %s" % e)
                continue
            feats = []
            for f in raw:
                p_ = f.get("properties") or {}
                g = f.get("geometry") or {}
                polys = g.get("coordinates") or []
                if g.get("type") == "Polygon": polys = [polys]
                feats.append({"bt": p_.get("BTmin"), "rr": p_.get("CRainRate"), "ph": p_.get("PhaseLife"),
                              "dir": p_.get("MvtDirecti"), "spd": p_.get("MvtSpeed"), "rings": [pl[0] for pl in polys if pl]})
            t_used = t
            st["rdt"] = {"key": key, "fetched": time.time(), "t": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "feats": feats}
            break
    if feats is None:
        return None
    frame = {}
    for f in feats:
        bt = f.get("bt") if f.get("bt") is not None else 0
        rr = f.get("rr") or 0
        if bt > -35 and rr <= 0:
            continue                                      # warm, dry tops: cloud growth, not a thunderstorm yet
        v = 0.40
        if bt <= -50: v = 0.50
        if bt <= -58: v = 0.60                            # deep cold top: counts as an intense cell
        if bt <= -65: v = 0.72
        if bt <= -70 and rr >= 30: v = 0.82               # very deep + heavy rain core: hail-capable
        if str(f.get("ph", "")).startswith("Decay"): v -= 0.10
        for ring in f["rings"]:
            pts = [((x - (lon - SPAN)) / (2 * SPAN) * PX, ((lat + SPAN) - y) / (2 * SPAN) * PX) for x, y in ring]
            if len(pts) < 3: continue
            x0, x1 = int(max(0, min(p[0] for p in pts))), int(min(PX - 1, max(p[0] for p in pts)))
            y0, y1 = int(max(0, min(p[1] for p in pts))), int(min(PX - 1, max(p[1] for p in pts)))
            for py in range(y0, y1 + 1):
                for px in range(x0, x1 + 1):
                    cx_, cy_, inside = px + 0.5, py + 0.5, False
                    j = len(pts) - 1
                    for i in range(len(pts)):
                        (xi, yi), (xj, yj) = pts[i], pts[j]
                        if (yi > cy_) != (yj > cy_) and cx_ < (xj - xi) * (cy_ - yi) / ((yj - yi) or 1e-9) + xi:
                            inside = not inside
                        j = i
                    if inside:
                        frame[(px, py)] = max(frame.get((px, py), 0), round(v, 2))
    return t_used, frame



# ---------- review 2026-12-03 (night of 2/3 Dec: storm numbers changed owner every few minutes, arrival times jumped
# 62 / 42 / 111 / 157 / 21 / 12 / 75 / 16 min inside one hour, storms dropped off the map) ----------
def edge_sectors(dbv, thr=0.35, rmax=150, nth=4):
    """Lightning edge (km) in each of 16 compass sectors round the place: the 4th-nearest strong pixel, so a stray
    flash ahead of a storm does not count as its edge.  dbv = (distance, bearing, value)."""
    near = [[] for _ in range(16)]
    for d, b, v in dbv:
        if v < thr or d > rmax: continue
        near[int((b + 11.25) // 22.5) % 16].append(d)
    out = []
    for lst in near:
        lst.sort()
        out.append(round(lst[nth - 1], 1) if len(lst) >= nth else None)
    return out

def sector_edge(sec, brg, half=40):
    best = None
    for k, d in enumerate(sec or []):
        if d is None: continue
        if abs((k * 22.5 - brg + 180) % 360 - 180) <= half + 11.25 and (best is None or d < best): best = d
    return best

def edge_closing(hist, now_ts, brg):
    """How fast the lightning edge in the direction `brg` is closing on the place: (edge now, edge 15-35 min ago,
    minutes between, km/h).  km/h is None when there is no older reading to compare with."""
    if not hist: return None, None, None, None
    cur = sector_edge(hist[-1][1], brg)
    olds = [(now_ts - ts, sector_edge(sc, brg)) for ts, sc in hist[:-1] if 15 * 60 <= now_ts - ts <= 35 * 60]
    olds = [(a, d) for a, d in olds if d is not None]
    if cur is None or len(olds) < 2: return cur, None, None, None
    ds = sorted(d for a, d in olds); was = ds[len(ds) // 2]
    mins = sum(a for a, d in olds) / len(olds) / 60.0
    return cur, was, mins, (was - cur) / (mins / 60.0)

def own_closing(own, now_ts, p, km, vel, kx_, lo_s=15 * 60, hi_s=35 * 60, rad=18.0):
    """Closing speed of THIS storm's own nearest lightning (review 2026-12-04: the compass-sector edge is the nearest
    lightning of ANY storm on that side - a storm 61 km out was timed by the edge of another one at 36 km, and a
    one-off jump in a neighbour's edge read as "closing at 20 km/h").  own = [[ts, lat, lon, km], ...]: where each
    lightning patch's nearest point was on earlier runs.  The patch is looked for where the movement says it was
    (within rad km), 15-35 min ago by default.  Returns (was km, minutes between, km/h) or (None, None, None)."""
    if not own or km is None or not p: return None, None, None
    ve, vn = vel or (0.0, 0.0)
    by = {}
    for r_ in own:
        age = now_ts - r_[0]
        if not (lo_s <= age <= hi_s): continue
        h_ = age / 3600.0
        d_ = math.hypot((r_[2] - p[1]) * kx_ + ve * h_, (r_[1] - p[0]) * 110.57 + vn * h_)
        if d_ <= rad and (r_[0] not in by or d_ < by[r_[0]][0]): by[r_[0]] = (d_, age, r_[3])
    olds = sorted(by.values(), key=lambda x: x[2])
    if len(olds) < 2: return None, None, None
    was = olds[len(olds) // 2][2]
    mins = sum(x[1] for x in olds) / len(olds) / 60.0
    return was, mins, (was - km) / (mins / 60.0)

def shared_ids(kind, cells, pool, lat, now_ts, max_km=45):
    """One name memory for ALL places (review 2026-12-04: the same storm was "A" on the Home view, "B" on the Midrand
    view and something else on the phone view).  Kept in shell/storm_ids.json, guarded by a lock file because the
    places run as separate processes.  Falls back on nothing: an error just leaves the names the caller gave."""
    import fcntl
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "storm_ids.json")
    with open(path + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            with open(path) as f: allm = json.load(f)
        except Exception:
            allm = {}
        allm[kind] = keep_ids(cells, allm.get(kind), now_ts, pool, lat, max_km)
        tmp = path + ".tmp%d" % os.getpid()
        with open(tmp, "w") as f: json.dump(allm, f)
        os.replace(tmp, path)
    return allm[kind]

def keep_ids(cells, mem, now_ts, pool, lat, max_km=35, keep_min=30):
    """Stable storm names: a storm keeps the name it had on the previous runs (nearest remembered position within
    max_km); only a storm with no match gets a new name.  mem = [{"id", "pos", "ts"}], returned updated."""
    kx_ = 111.32 * math.cos(math.radians(lat))
    mem = [m for m in (mem or []) if now_ts - m["ts"] <= keep_min * 60]
    pairs = []
    for i, c in enumerate(cells):
        for j, m in enumerate(mem):
            d = math.hypot((c["pos"][0] - m["pos"][0]) * 110.57, (c["pos"][1] - m["pos"][1]) * kx_)
            # second audit 2026-12-04: a big lightning patch that reshapes moves its CENTRE 30 km in one run (letter A
            # became C at 16:26) while its nearest edge barely moves - the closer of the two decides
            # (replay: the edge match alone handed one name to different storms 36 and 66 km apart -> only within 20 km)
            if c.get("near_pos") and m.get("near"):
                dn_ = math.hypot((c["near_pos"][0] - m["near"][0]) * 110.57, (c["near_pos"][1] - m["near"][1]) * kx_)
                if dn_ <= 20: d = min(d, dn_)
            if d <= max_km: pairs.append((d, i, j))
    pairs.sort()
    ci, mj = {}, set()
    for d, i, j in pairs:
        if i in ci or j in mj: continue
        ci[i] = j; mj.add(j)
    used = set(mem[j]["id"] for j in mj)
    for i, c in enumerate(cells):
        if i in ci:
            m = mem[ci[i]]; c["id"] = m["id"]; m["pos"] = c["pos"]; m["ts"] = now_ts
            if c.get("near_pos"): m["near"] = c["near_pos"]
            else: m.pop("near", None)
    for i, c in enumerate(cells):
        if i in ci: continue
        remembered = set(m["id"] for m in mem)
        free = [x for x in pool if x not in remembered] or [x for x in pool if x not in used]
        if not free:
            c["id"] = pool[-1]; continue
        c["id"] = free[0]; used.add(free[0])
        mem = [m for m in mem if m["id"] != free[0]]
        mem.append({"id": free[0], "pos": c["pos"], "ts": now_ts})
        if c.get("near_pos"): mem[-1]["near"] = c["near_pos"]
    return mem

def e_bearing_swing(hist, own, now_ts, p, brg, vel, lat, lon, kx_):
    """DRAFT E2.  How far the bearing from the place to this patch's nearest lightning has swung over the period used
    for the closing speed (15-35 min ago -> now), in degrees.  Returns (own, sector):
      own    = from the patch's own earlier nearest points (own_hist; found where the movement says they were, within
               18 km - the matching own_closing() uses); middle of the signed differences; None with fewer than 2
      sector = from the 16 compass sectors the closing speed itself is read from: the bearing of the sector that holds
               the nearest edge (within the +-51 deg the edge is looked for), then against now; steps of 22.5 deg"""
    def dd(a, b): return (a - b + 180.0) % 360.0 - 180.0
    sw_own = None
    if own and p:
        ve, vn = vel or (0.0, 0.0); by = {}
        for r_ in own:
            age = now_ts - r_[0]
            if not (15 * 60 <= age <= 35 * 60): continue
            h_ = age / 3600.0
            d_ = math.hypot((r_[2] - p[1]) * kx_ + ve * h_, (r_[1] - p[0]) * 110.57 + vn * h_)
            if d_ <= 18.0 and (r_[0] not in by or d_ < by[r_[0]][0]):
                by[r_[0]] = (d_, (math.degrees(math.atan2((r_[2] - lon) * kx_, (r_[1] - lat) * 110.57)) + 360) % 360)
        if len(by) >= 2:
            ds = sorted(dd(b_, brg) for d_, b_ in by.values())
            sw_own = abs(ds[len(ds) // 2])
    def sec_brg(sec):
        best = None
        for k, d in enumerate(sec or []):
            if d is None: continue
            if abs((k * 22.5 - brg + 180) % 360 - 180) <= 51.25 and (best is None or d < best[0]): best = (d, k * 22.5)
        return None if best is None else best[1]
    sw_sec = None
    if hist:
        b_now = sec_brg(hist[-1][1])
        olds = [sec_brg(sc) for ts, sc in hist[:-1] if 15 * 60 <= now_ts - ts <= 35 * 60]
        olds = [b_ for b_ in olds if b_ is not None]
        if b_now is not None and len(olds) >= 2:
            ds = sorted(dd(b_, b_now) for b_ in olds)
            sw_sec = abs(ds[len(ds) // 2])
    return sw_own, sw_sec

def confirm_eta(tracked, hist, arr, now_ts, lat, lon, age_min, cands=None, own=None, vel=None, e_saws=None, e_own=None, e_vel=None):
    """Which storms are of concern, and when they arrive - checked against the lightning itself (review 2026-12-03).
    For every storm not yet over the place the lightning edge on its side is compared with 15-35 min ago:
      closing 6+ km/h : arrival = edge distance / closing speed (at most 45 km/h), never later than the movement-based
                        time; smoothed over the last five runs.  More than 90 min out = not yet a storm of concern.
      not closing     : the last lightning-confirmed arrival time is held for 20 min; after that the storm is 'stalled'
      no older reading: the movement-based time stands, but only up to 60 min ahead
    cands = lightning patches the movement test did NOT pick; one within 60 km whose edge is closing 10+ km/h and is
    due within 90 min is taken up as a storm of concern too (2/3 Dec: big storms 40-65 km off went untracked for half an hour).
    Arrival memory is kept per compass direction, not per storm name, so it survives storms merging and renaming.
    Returns (storms of concern, the rest).  arr = {sector: [[ts, arrival ts], ...]} is updated in place.
    Review 2026-12-04: when own (each patch's own distance history, see own_closing) is given, the closing speed is
    measured on the storm's OWN nearest lightning, not on the compass-sector edge, and a storm the movement test did
    not pick is taken up only while its own lightning is STILL closing over the last 8-16 min."""
    kx_ = 111.32 * math.cos(math.radians(lat))
    def _brg(c):
        p = c.get("near_pos") or c["pos"]
        return (math.degrees(math.atan2((p[1] - lon) * kx_, (p[0] - lat) * 110.57)) + 360) % 360
    keep, rest = [], []
    pool = [(c, False) for c in tracked]
    for c in (cands or []):
        pp = c.get("near_pos") or c["pos"]
        if any(math.hypot(((t_.get("near_pos") or t_["pos"])[0] - pp[0]) * 110.57, ((t_.get("near_pos") or t_["pos"])[1] - pp[1]) * kx_) <= 15 for t_ in tracked):
            continue
        pool.append((c, True))
    for c, cand in pool:
        if c.get("kind") == "now":
            keep.append(c); continue
        if (cand or c.get("kind") == "hit") and c.get("_new"):
            # tracks audit 2026-12-04 (c): a patch seen only by the satellite lightning sensor, with no ground strikes
            # near it, must have been there ~10 min (3 pictures) before it can be called a hit - the "hit in ~77 min"
            # storm 61 km west on 4 Dec existed in two pictures only
            c["why"] = "seen only by the satellite sensor so far"; c["stalled"] = True; rest.append(c); continue
        brg = _brg(c)
        own_km = c.get("km")
        r_now = None
        if own is not None and own_km is not None:
            cur = own_km
            was, mins, rate = own_closing(own, now_ts, c.get("near_pos") or c["pos"], own_km, vel, kx_)
            r_now = own_closing(own, now_ts, c.get("near_pos") or c["pos"], own_km, vel, kx_, 8 * 60, 16 * 60, 12.0)[2]
        else:
            cur, was, mins, rate = edge_closing(hist, now_ts, brg)
            if cur is not None and own_km is not None and own_km - cur > 10:
                # tracks audit 2026-12-04 (e): the nearest lightning on that side belongs to ANOTHER, nearer storm
                # (a storm 61 km out was timed by an edge at 36 km): no closing speed for this storm from it
                was = mins = rate = None
        if rate is not None and rate > 80:
            rate = None          # the edge "jumped" (a new storm appeared on that side): that is not a closing speed
        k8 = int((brg + 22.5) // 45) % 8
        h = [x for k_ in (k8, (k8 + 1) % 8, (k8 - 1) % 8) for x in arr.get(str(k_), []) if now_ts - x[0] <= 20 * 60]
        h.sort()
        # DRAFT D1: arrival times are remembered PER PATCH (arr["p"] = [[ts, arrival ts, lat, lon of the patch's nearest
        # point], ...]), not per compass sector.  A remembered time belongs to this patch when its position, carried
        # along the movement, lies within 18 km of the patch's nearest point now (the same test own_closing() uses).
        _d1 = "D1" in DRAFT; _d1s = _d1 or "S" in DRAFT
        if _d1s:
            _pp = c.get("near_pos") or c["pos"]; _ve, _vn = vel or (0.0, 0.0)
            _pm = sorted(x[:2] for x in arr.get("p", []) if 0 < now_ts - x[0] <= 20 * 60 and math.hypot(
                (x[3] - _pp[1]) * kx_ + _ve * (now_ts - x[0]) / 3600.0, (x[2] - _pp[0]) * 110.57 + _vn * (now_ts - x[0]) / 3600.0) <= 18.0)
        c["edge_now_km"] = cur; c["edge_was_km"] = was; c["edge_rate_kmh"] = None if rate is None else int(round(rate))
        eta = None if cand else c.get("eta_min")
        closing = rate is not None and cur is not None and rate >= 6
        own_km = c.get("km") if c.get("km") is not None else cur
        if cand:
            # taken up only when it is within 60 km and its edge has been closing 10+ km/h on this run AND ~6 min ago
            older = [h_ for h_ in hist if now_ts - h_[0] >= 330]
            r_prev = edge_closing(older, older[-1][0], brg)[3] if older else None
            # ... and the movement test did not call it a clear miss (passes within 30 km), unless it is already within 15 km
            near_path = (c.get("cpa_km") is not None and c["cpa_km"] <= 30) or own_km <= 15
            # live audit 2026-12-04 (16:21-16:25 "expected to HIT your home in ~18 min" for a storm leaving to the east:
            # the "closing edge" was its trailing end): a patch already past its closest point is never taken up
            if c.get("why") == "moving away":
                near_path = False
            if own is not None:
                r_prev = rate if (r_now is not None and 6 <= r_now <= 80) else None      # still closing right now
            if not (closing and rate >= 10 and own_km <= 60 and near_path and r_prev is not None and 10 <= r_prev <= 80):
                rest.append(c); continue
            if DRAFT & E_SW:
                # DRAFT E: the take-up is about to turn a forecast miss into a hit.  Each switch may refuse it; a refused
                # patch stays what the movement test made it ("passing ~N km away"), exactly as when the gate above fails.
                _pe = c.get("near_pos") or c["pos"]
                _ref = []
                # E1: fresh radar, and no radar cell over the place now or forecast over it within 60 min
                if e_saws and not e_saws.get("stale") and not (e_saws.get("over_now") or e_saws.get("hit30") or e_saws.get("hit60")):
                    _ref.append("E1")
                # E2: the bearing to the nearest lightning swung (own history first, else the sector the edge is read from)
                _swo, _sws = e_bearing_swing(hist, e_own, now_ts, _pe, brg, e_vel, lat, lon, kx_)
                _sw = _swo if _swo is not None else _sws
                if _sw is not None:
                    if _sw > E2_DEG: _ref.append("E2")
                    for _th in (10, 15, 20):
                        if _sw > _th: _ref.append("E2@%d" % _th)
                # E3: this patch's own nearest lightning must be closing as well
                _r3 = own_closing(e_own, now_ts, _pe, own_km, e_vel, kx_)[2] if e_own is not None else None
                _n3 = own_closing(e_own, now_ts, _pe, own_km, e_vel, kx_, 8 * 60, 16 * 60, 12.0)[2] if e_own is not None else None
                if (_r3 is not None and _r3 < 10) or (_n3 is not None and _n3 < 6): _ref += ["E3", "E3s"]
                elif _r3 is None or _n3 is None: _ref.append("E3s")
                E_LOG.append({"km": own_km, "brg": round(brg), "cur": cur, "was": was, "rate": None if rate is None else round(rate, 1),
                              "cpa": c.get("cpa_km"), "why": c.get("why"), "max": c.get("max"), "area": c.get("area_km2"),
                              "sw_own": None if _swo is None else round(_swo, 1), "sw_sec": None if _sws is None else round(_sws, 1),
                              "r3": None if _r3 is None else round(_r3, 1), "n3": None if _n3 is None else round(_n3, 1),
                              "saws": None if not e_saws else {k_: e_saws.get(k_) for k_ in ("age_min", "stale", "n", "nearest_km", "nearest_dir", "over_now", "hit30", "hit60")},
                              "ref": list(_ref)})
                DRAFT_BITE.update(_ref)
                _act = [s_ for s_ in ("E1", "E2", "E3", "E3s") if s_ in DRAFT and s_ in _ref]
                if _act:
                    E_LOG[-1]["refused"] = _act
                    c["e_refused"] = "+".join(_act)
                    rest.append(c); continue
            c["kind"] = "hit"; c["fromEdge"] = True; c["cpa_km"] = 0
        margin = 5 if c["kind"] == "hit" else 15
        state = "ok"
        if closing:
            est = max(0.0, (max(cur, own_km) - margin) / min(rate, 45.0) * 60.0 - (age_min or 0))   # this storm's own nearest edge
            eta = est if eta is None else min(eta, est)
            c["eta_how"] = "lightning edge closing at %d km/h" % round(min(rate, 45))
            if _d1s:                          # DRAFT D1: middle of this patch's OWN last five times
                hh2_ = sorted(x[1] for x in (_pm + [[now_ts, now_ts + eta * 60.0]])[-5:])
                eta2_ = max(0.0, (hh2_[len(hh2_) // 2] - now_ts) / 60.0)
                if eta <= 90:                 # a time more than 90 min out is never put into the memory
                    arr.setdefault("p", []).append([now_ts, now_ts + eta * 60.0, _pp[0], _pp[1]])
            if not _d1:
                ah_ = arr.get(str(k8), [])        # (was called `own`: clashed with the new parameter - code review 2026-12-04)
                ah_ = [x for x in ah_ if now_ts - x[0] <= 20 * 60] + [[now_ts, now_ts + eta * 60.0]]
                arr[str(k8)] = ah_[-5:]
                hh = sorted(x[1] for x in ah_[-5:])
                eta = max(0.0, (hh[len(hh) // 2] - now_ts) / 60.0)
                if _d1s and (int(round(eta2_)) != int(round(eta)) or (eta2_ > 90) != (eta > 90)): DRAFT_BITE.add("D1")
            else:
                eta = eta2_
            if eta > 90: state = "far"
        elif rate is not None and cur is not None:            # there IS an older reading and the edge is not closing
            if _d1s:                          # DRAFT D1: only this patch's own remembered times may be held, and never beyond 90 min
                if _pm and own_km <= 60:
                    hh2_ = sorted(x[1] for x in _pm[-5:])
                    eta2_ = max(0.0, (hh2_[len(hh2_) // 2] - now_ts) / 60.0)
                    st2_ = "far" if eta2_ > 90 else "ok"
                else:
                    eta2_ = None; st2_ = "stalled"
            if not _d1:
                if h and own_km <= 60:
                    hh = sorted(x[1] for x in h[-5:])
                    eta = max(0.0, (hh[len(hh) // 2] - now_ts) / 60.0); c["eta_held"] = True
                else:
                    state = "stalled"
                if _d1s and (st2_ != state or (state == "ok" and int(round(eta2_)) != int(round(eta)))): DRAFT_BITE.add("D1")
            else:
                state = st2_
                if st2_ != "stalled":
                    eta = eta2_
                    if st2_ == "ok": c["eta_held"] = True
        elif eta is None or eta > 60 or own_km > 60:          # nothing to check the movement-based time against
            state = "far"
        if state == "ok":
            e_ = c["eta_min"] = int(round(eta))
            if c["kind"] == "hit":
                c["verdict"] = "expected to HIT your home in ~%d min" % e_
            elif c["kind"] == "near" and c.get("cpa_km") is not None:
                c["verdict"] = "near miss, passing ~%d km away %s" % (c["cpa_km"], "now" if e_ <= 2 else "in ~%d min" % e_)
            keep.append(c)
        elif state == "stalled" and (c.get("km") or 99) <= 20:
            c["stalled"] = True; c["kind"] = "near"; c["cpa_km"] = c.get("km")
            c["verdict"] = "close by, %d km away, not closing on your home at the moment" % c["km"]
            keep.append(c)
        else:
            c["stalled"] = True
            c["why"] = "not closing on you at the moment" if state == "stalled" else "too far away to call yet"
            rest.append(c)
    if "p" in arr:                            # DRAFT D1: the per-patch memory keeps 20 min, like the sector memory
        arr["p"] = [x for x in arr["p"] if now_ts - x[0] <= 20 * 60][-120:]
    for k_ in [k_ for k_ in arr if not [x for x in arr[k_] if now_ts - x[0] <= 20 * 60]]:
        arr.pop(k_, None)
    order = {"now": 0, "hit": 1, "near": 2, "close": 3}
    keep.sort(key=lambda c: (1 if c.get("stalled") else 0, order.get(c["kind"], 9), c["eta_min"] if c.get("eta_min") is not None else 999, c.get("km") or 0))
    return keep[:6], rest

def sarg(name, default=""):
    """string argument"""
    if "--" + name in sys.argv:
        try:
            return sys.argv[sys.argv.index("--" + name) + 1]
        except IndexError:
            return default
    return default


def main():
    # A second location (user 2026-11-17: notifications only, no inverter).  --site keeps its state, frame
    # cache and output separate; --label is how the place is named in the messages.
    global STATE_F, IS_HOME, OWN, OWN_ERR
    site = "".join(ch for ch in sarg("site") if ch.isalnum())
    IS_HOME = not site
    if IS_HOME:
        try:
            import storm_station
            OWN = storm_station.live()
            if OWN and OWN.get("error"):
                OWN_ERR, OWN = OWN["error"], None
        except Exception as e:
            OWN_ERR, OWN = str(e)[:60], None
    label = sarg("label") or "your home"
    if site:
        STATE_F = os.path.join(BASE, "storm_state_%s.json" % site)
    # --until YYYY-MM-DD: temporary watch location - from that date the site goes quiet and fetches nothing
    until = sarg("until")
    if until and datetime.now(SAST).strftime("%Y-%m-%d") >= until:
        print(json.dumps({"level": "Expired", "summary": "Temporary storm watch ended %s" % until})); return
    lat = arg("lat"); lon = arg("lon")
    # --follow KM: the site follows a moving position (a phone).  The centre only moves once the position is
    # more than KM from it (the frame cache and cell tracking are pixel-relative to the centre, so every move
    # throws them away); with no position (tracker unavailable) the last centre is kept.
    follow = arg("follow")
    if follow is not None and site:
        try:
            _st0 = json.load(open(STATE_F))
        except Exception:
            _st0 = {}
        _loc = _st0.get("loc")
        if lat is None or lon is None:
            if _loc:
                lat, lon = _loc
        elif _loc:
            _d = math.hypot((lat - _loc[0]) * 110.57, (lon - _loc[1]) * 111.32 * math.cos(math.radians(lat)))
            if _d <= follow:
                lat, lon = _loc
            else:                                  # moved: new centre, forget the old picture, keep the counters
                _keep = {k: _st0[k] for k in ("alert_seq", "cd_seq", "log", "last_notify_ts") if k in _st0}
                json.dump(_keep, open(STATE_F, "w"))
                try:
                    os.remove(os.path.join(BASE, "storm_frames_%s.json" % site))
                except OSError:
                    pass
    if lat is None or lon is None:
        print(json.dumps({"level": "unknown", "error": "no location"})); return
    lat, lon = round(lat, 3), round(lon, 3)      # ~100 m (was 2 decimals = up to 0.6 km off the real spot; user gave exact site positions 2026-11-25)
    soc = arg("soc"); usable = arg("usable"); solar = arg("solar")
    load = arg("load"); overnight = arg("overnight")
    now = datetime.now(timezone.utc)
    local = now.astimezone(SAST)
    try:
        st = json.load(open(STATE_F))
    except Exception:
        st = {}
    if follow is not None and site:
        st["loc"] = [lat, lon]

    kx = 111.32 * math.cos(math.radians(lat)) * (2 * SPAN / PX)   # km per px east
    ky = 110.57 * (2 * SPAN / PX)                                 # km per px south
    cx = cy = PX / 2.0

    def polar(x, y):
        dx, dy = (x + 0.5 - cx) * kx, (cy - (y + 0.5)) * ky      # east, north km
        return math.hypot(dx, dy), (math.degrees(math.atan2(dx, dy)) + 360) % 360

    # ---------- fetch lightning frames + weather in parallel ----------
    bbox = "%.3f,%.3f,%.3f,%.3f" % (lat - SPAN, lon - SPAN, lat + SPAN, lon + SPAN)
    t_latest = now.replace(second=0, microsecond=0)
    t_latest -= timedelta(minutes=t_latest.minute % 5)
    cands = [t_latest - timedelta(minutes=5 * k) for k in range(1, 5 + FRAMES)]
    res, errs = {}, []

    def get_frame(t):
        q = dict(service="WMS", version="1.3.0", request="GetMap", layers="mtg_fd:li_afa", styles="",
                 crs="EPSG:4326", bbox=bbox, width=PX, height=PX, format="image/png", transparent="true",
                 time=t.strftime("%Y-%m-%dT%H:%M:%SZ"))
        # EUMETSAT's server answers 502/503 at random when busy (2026-11-17: looked like an outage, was
        # per-request failures) - retry each frame a few times before giving up
        last = None
        for attempt in range(4):
            try:
                b = http(WMS + "?" + urllib.parse.urlencode(q), 8)
                if b[:4] == b"\x89PNG":
                    res[t] = lit_pixels(b)
                    return
                last = "not an image"
            except Exception as e:
                last = e
            time.sleep(1.2)
        errs.append("li %s" % last)

    wx = {}

    def get_wx():
        q = dict(latitude=lat, longitude=lon, timezone="Africa/Johannesburg",
                 current="temperature_2m,relative_humidity_2m,dew_point_2m,apparent_temperature,precipitation,"
                         "weather_code,cloud_cover,pressure_msl,surface_pressure,wind_speed_10m,"
                         "wind_direction_10m,wind_gusts_10m,cape,is_day",
                 hourly="pressure_msl,precipitation_probability,precipitation,weather_code,wind_gusts_10m,"
                        "wind_speed_10m,cape,lifted_index,freezing_level_height,cloud_cover,temperature_2m,"
                        "wind_speed_700hPa,wind_direction_700hPa,wind_speed_600hPa,wind_direction_600hPa,"
                        "wind_speed_500hPa,wind_direction_500hPa",
                 minutely_15="precipitation,weather_code,wind_gusts_10m,cape",
                 past_hours=6, forecast_hours=48, forecast_minutely_15=16)
        wxf = os.path.join(BASE, "storm_wx%s.json" % (("_" + site) if site else ""))
        try:
            got = json.loads(http("https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(q), 15))
            if not (got.get("current") and got.get("hourly")):
                raise ValueError("incomplete answer")
            wx.update(got)
            try:
                json.dump({"ts": time.time(), "wx": got}, open(wxf + ".tmp", "w")); os.replace(wxf + ".tmp", wxf)
            except Exception:
                pass
        except Exception as e:
            errs.append("wx %s" % str(e)[:60])
            try:                                   # one failed request must not blank the weather: reuse the last good answer (<= 45 min)
                old = json.load(open(wxf))
                if time.time() - old.get("ts", 0) <= 45 * 60:
                    wx.update(old["wx"])
                    errs.append("wx: using the answer from %d min ago" % int((time.time() - old["ts"]) / 60))
            except Exception:
                pass

    # past frames never change: keep them on disk and fetch only the missing ones (far fewer requests, and a
    # short EUMETSAT outage - 503s seen 2026-11-17 - no longer blanks the picture)
    FC = os.path.join(BASE, "storm_frames%s.json" % (("_" + site) if site else ""))
    iso = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        cache = {k: {(x, y): v for x, y, v in vals} for k, vals in json.load(open(FC)).items()}
    except Exception:
        cache = {}
    need = [t for t in cands if iso(t) not in cache]
    try:
        ws = windy_strikes(errs)
    except Exception as e:
        ws = None; errs.append("windy %s" % e)
    if ws:
        # live strikes available.  The satellite lightning imager is STILL read (newest slots only): the strike
        # network misses most of the lightning in storms here (2026-11-25: 2-4 strikes within 10 km under a storm
        # the imager showed as wall-to-wall lightning), so its picture is merged into the strike picture below.
        need = [t for t in cands[:4] if iso(t) not in cache]
    th = [threading.Thread(target=get_frame, args=(t,)) for t in need] + [threading.Thread(target=get_wx)]
    for t in th: t.start()
    for t in th: t.join(25)

    fetched = dict(res)
    for tt in cands:
        if iso(tt) in cache:
            res[tt] = cache[iso(tt)]
    # a time that is not published yet is answered with the nearest older frame: drop such repeats, do not cache
    for tt in sorted(fetched):
        if fetched[tt] and any(fetched[tt] == res[o] for o in res if o < tt):
            res.pop(tt, None)
    try:
        keep = sorted(res)[-14:]
        json.dump({iso(k): [[x, y, v] for (x, y), v in res[k].items()] for k in keep}, open(FC + ".tmp", "w"))
        os.replace(FC + ".tmp", FC)
    except Exception as e:
        errs.append("cache %s" % e)
    # ---------- satellite feed down: NEVER report "Clear" from missing data.  With no usable frame the run
    # continues "blind": lightning unknown, level from the weather forecast only (stale mode below) ----------
    source = "li"
    wmeta = {}
    if ws:
        # ---- build the same kind of 5-min pictures the satellite gave, from the strikes: every strike lights
        # the pixels within ~4.5 km of it; a pixel's brightness grows with the number of strikes around it ----
        strikes, w_ok, w_since = ws
        nowts = time.time()
        li_res = dict(res)                             # the imager frames (fetched + cached), keyed by frame start
        offs = [(dx, dy) for dx in range(-2, 3) for dy in range(-2, 3) if dx * dx + dy * dy <= 5]
        res = {}
        nmax = 0
        for k in range(FRAMES + 1):
            t1 = nowts - 300 * k
            cnt = {}
            for (ts_, la, lo) in strikes:
                if t1 - 300 < ts_ <= t1:
                    px_ = int((lo - (lon - SPAN)) / (2 * SPAN) * PX)
                    py_ = int(((lat + SPAN) - la) / (2 * SPAN) * PX)
                    if 0 <= px_ < PX and 0 <= py_ < PX:
                        for dx, dy in offs:
                            q = (px_ + dx, py_ + dy)
                            if 0 <= q[0] < PX and 0 <= q[1] < PX:
                                cnt[q] = cnt.get(q, 0) + 1
            if k == 0 and cnt:
                nmax = max(cnt.values())
            res[now - timedelta(seconds=300 * (k + 1))] = {q: round(max(0.05, min(1.0, math.log1p(n) / math.log1p(WINDY_N0))), 2) for q, n in cnt.items()}
        # ---- merge the lightning imager into the strike pictures (2026-11-25, "proper fix") ----
        # The imager runs 10-20 min behind, so each of its frames is moved along the steering wind by its age
        # before it is laid over the strike picture of that moment.  A merged pixel counts for at most LI_CAP:
        # enough to form and track a storm cell and rate it strong, never enough on its own for the hail rules
        # (those stay with strike density and the cloud-top temperatures).
        li_meta = None
        li_raw = {}                    # newest imager picture moved to "now", NOT capped: used to find intense cores
        li_shift = (0, 0)              # how far (px) that newest picture was moved
        try:
            li_times = sorted(li_res, reverse=True)
            if li_times and (now - li_times[0]).total_seconds() <= 35 * 60:
                ve_ = vn_ = 0.0
                try:
                    Hh_ = wx.get("hourly") or {}
                    k0_ = Hh_["time"].index(now.astimezone(SAST).strftime("%Y-%m-%dT%H:00"))
                    for lv_ in ("700", "600", "500"):
                        sp_, dr_ = Hh_["wind_speed_%shPa" % lv_][k0_], Hh_["wind_direction_%shPa" % lv_][k0_]
                        ve_ += -sp_ * math.sin(math.radians(dr_)) * 0.8 / 3.0; vn_ += -sp_ * math.cos(math.radians(dr_)) * 0.8 / 3.0
                except Exception:
                    ve_ = vn_ = 0.0
                newest_w = max(res)
                added = 0
                for tw in list(res):
                    older = [T_ for T_ in li_times if T_ <= tw + timedelta(seconds=150)]
                    if not older:
                        continue
                    T_ = older[0]
                    age_h_ = max(0.0, (tw - T_).total_seconds()) / 3600.0
                    if age_h_ > 0.6:
                        continue
                    sx_, sy_ = int(round(ve_ * age_h_ / kx)), int(round(-vn_ * age_h_ / ky))
                    fr_ = res[tw]
                    for (x_, y_), v_ in li_res[T_].items():
                        if v_ < 0.2:
                            continue
                        q_ = (x_ + sx_, y_ + sy_)
                        if 0 <= q_[0] < PX and 0 <= q_[1] < PX:
                            vv_ = round(min(LI_CAP, v_), 2)
                            if tw == newest_w and v_ > li_raw.get(q_, 0):
                                li_raw[q_] = v_
                                li_shift = (sx_, sy_)
                            if vv_ > fr_.get(q_, 0):
                                fr_[q_] = vv_
                                if tw == newest_w: added += 1
                f_li = li_res[li_times[0]]
                d10 = [v_ for p_, v_ in f_li.items() if polar(*p_)[0] <= 10]
                d20 = [v_ for p_, v_ in f_li.items() if polar(*p_)[0] <= 20]
                li_age = int(round((now - li_times[0]).total_seconds() / 60.0))
                li_meta = {"age_min": li_age, "added_px": added, "shift_kmh": round(math.hypot(ve_, vn_))}
                # the same numbers the intensity cross-check uses (li_check): no second request needed
                st["lic"] = {"try": nowts, "ok": nowts, "r": {"px10": len(d10), "max10": round(max(d10), 2) if d10 else 0, "px20": len(d20),
                                                              "max20": round(max(d20), 2) if d20 else 0, "act20": sum(1 for v_ in d20 if v_ >= 0.35)}}
        except Exception as e:
            errs.append("li merge %s" % str(e)[:50])
        source = "windy"
        st.pop("down_since", None)
        wmeta = {"li": li_meta, "li_raw": li_raw, "li_frames": li_res, "li_shift": li_shift, "age": max(1, int(round((nowts - w_ok) / 60.0 + 0.6))), "hist_min": int((nowts - w_since) / 60), "nmax": nmax,
                 # strikes for the map: last 90 min within 6 deg, as [age in s, lat, lon], newest first, capped
                 "strikes": [[int(nowts - ts_), round(la, 3), round(lo, 3)] for (ts_, la, lo) in reversed(strikes)
                             if abs(la - lat) <= 6 and abs(lo - lon) <= 6.5 and nowts - ts_ <= 5400][:6000]}
    elif not res or (now - max(res)).total_seconds() > 40 * 60:
        st.setdefault("down_since", time.time())
        res = {}
        # ---- BACKUP SOURCE (user 2026-11-19): EUMETSAT "Rapidly Developing Thunderstorms" (msg_fes:rdt) - storm
        # cell outlines from the older MSG satellite, every 15 min, 35-50 min behind.  Coarser and later than the
        # lightning imager, but independent of it: on 2026-11-19 li_afa answered 502 for hours while this worked.
        # Each cell outline is painted into a stand-in "lightning" picture so the normal tracking runs on it.
        try:
            rd = rdt_frame(st, now, lat, lon, errs)
        except Exception as e:
            rd = None; errs.append("rdt %s" % e)
        if rd:
            res = {rd[0]: rd[1]}
            source = "rdt"
    else:
        st.pop("down_since", None)
    times = sorted(res, reverse=True)
    # newest frames can be empty placeholders that are not published yet: the WMS serves the
    # nearest time, so identical-to-older is fine.  Keep the newest FRAMES.
    ded = []
    for t in times:                       # drop repeats (WMS answers a missing time with its nearest frame)
        if source == "windy" or not ded or res[t] != res[ded[-1]]:
            ded.append(t)
    times = ded[:FRAMES]
    L = {}
    if times:
        f0 = res[times[0]]
        L["frame_time"] = times[0].strftime("%Y-%m-%dT%H:%M:%SZ")
        if source == "li":
            st["last_frame"] = L["frame_time"]      # remembered so a long outage can say since when
        L["age_min"] = round((now - times[0]).total_seconds() / 60 + 5)   # frame covers the 5 min after its stamp
        # normal latency is 10-19 min; beyond that the feed is failing and the picture is FROZEN, not live
        L["source"] = source
        if source == "rdt":
            L["age_min"] = round((now - times[0]).total_seconds() / 60 + 7)
        if source == "windy":
            L["age_min"] = wmeta["age"]
            L["frame_time"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
            L["strikes"] = wmeta["strikes"]
            L["windy_nmax"] = wmeta["nmax"]            # busiest pixel right now: for calibrating WINDY_N0 later
            L["windy_hist_min"] = wmeta["hist_min"]
            if wmeta.get("li"):
                L["li_fuse"] = wmeta["li"]
        L["stale"] = L["age_min"] > (75 if source == "rdt" else 8 if source == "windy" else 30)      # 22 was too tight: EUMETSAT often runs 20-25 min behind while still delivering
        pts = [(polar(x, y), v, (x, y)) for (x, y), v in f0.items()]
        for r in (15, 30, 50, 100, 150):
            L["px_%d" % r] = sum(1 for (d, _), _, _ in pts if d <= r)
        L["px_20"] = sum(1 for (d, _), _, _ in pts if d <= 20)
        L["active_5"] = sum(1 for (d, _), v, _ in pts if d <= 5 and v >= 0.35)      # real (not faint) lightning on top of home
        L["max_int_10"] = round(max([v for (d, _), v, _ in pts if d <= 10] or [0]), 2)
        L["max_int_20"] = round(max([v for (d, _), v, _ in pts if d <= 20] or [0]), 2)
        # areas and counts used for "how intense" look only at ACTIVE lightning (>= 0.35): a wide field of
        # faint flashes had been rated "Intense" and "severe" purely on its size
        L["px_20a"] = sum(1 for (d, _), v, _ in pts if d <= 20 and v >= 0.35)
        L["area_50_km2"] = round(sum(1 for (d, _), v, _ in pts if d <= 50 and v >= 0.35) * kx * ky)
        L["max_int_50"] = round(max([v for (d, _), v, _ in pts if d <= 50] or [0]), 2)
        L["max_int_150"] = round(max([v for (d, _), v, _ in pts if d <= 150] or [0]), 2)
        near = min(pts, key=lambda p: p[0][0]) if pts else None
        if near and near[0][0] <= 300:
            L["nearest_km"] = round(near[0][0], 1)
            L["bearing"] = round(near[0][1])
            L["compass"] = COMPASS[int((near[0][1] + 11.25) // 22.5) % 16]
        # nearest per frame (trend)
        hist = []
        for t in times:
            ds = [polar(x, y)[0] for (x, y) in res[t]]
            hist.append({"t": t.strftime("%H:%M"), "km": round(min(ds), 1) if ds else None, "px": len(ds)})
        L["history"] = hist[::-1]
        # ---- motion.  Storm cells are carried by the mid-level (700-500 hPa) "steering" wind; the lightning
        # field as a whole often regenerates in place, so matching the WHOLE field between frames reads ~0 or
        # a random direction (seen 2026-11-17: "W at 4 km/h" while cells ran ENE at ~30).  So: steering wind
        # is the base, and a LOCAL satellite match (cells within 90 km) refines it only when it has a clear
        # peak and agrees roughly with the wind.
        steer = None
        try:
            Hh = wx.get("hourly") or {}
            k0 = Hh["time"].index(local.strftime("%Y-%m-%dT%H:00"))
            se = sn = 0.0
            for lv in ("700", "600", "500"):
                sp, dr = Hh["wind_speed_%shPa" % lv][k0], Hh["wind_direction_%shPa" % lv][k0]
                se += -sp * math.sin(math.radians(dr)); sn += -sp * math.cos(math.radians(dr))
            steer = (0.8 * se / 3.0, 0.8 * sn / 3.0)          # cells run a little slower than the mean wind
            L["steer_kmh"] = round(math.hypot(*steer)); L["steer_heading"] = round((math.degrees(math.atan2(steer[0], steer[1])) + 360) % 360)
        except Exception:
            pass

        def sat_motion():
            allt = sorted(res, reverse=True)
            out = []
            for old_t in allt:
                age = (times[0] - old_t).total_seconds()
                if not (15 * 60 <= age <= 30 * 60) or not res[old_t] or res[old_t] == f0: continue
                dt_h = age / 3600.0
                a = {p: v for p, v in f0.items() if polar(*p)[0] <= 90}
                bl = [(p, v) for p, v in res[old_t].items() if polar(*p)[0] <= 125]
                if len(a) < 8 or len(bl) < 8: continue
                rng = int(min(22, max(4, 90 * dt_h / min(kx, ky))))
                best, bs, zero = 0, (0, 0), 0
                for sx in range(-rng, rng + 1, 2):
                    for sy in range(-rng, rng + 1, 2):
                        sc = sum(v * a.get((x + sx, y + sy), 0) for (x, y), v in bl)
                        if sx == 0 and sy == 0: zero = sc
                        if sc > best: best, bs = sc, (sx, sy)
                if zero > 0 and best / zero >= 1.12 and bs != (0, 0):
                    out.append((bs[0] * kx / dt_h, -bs[1] * ky / dt_h, best / zero))
                if len(out) >= 2: break
            if not out: return None
            return (sum(o[0] for o in out) / len(out), sum(o[1] for o in out) / len(out), max(o[2] for o in out))
        if near:
            sm = sat_motion()
            mv = None
            if steer and sm:
                ss, sp = math.hypot(*steer), math.hypot(sm[0], sm[1])
                cosang = (steer[0] * sm[0] + steer[1] * sm[1]) / ((ss * sp) or 1)
                if cosang >= 0.5 and sp <= max(2.2 * ss, 45):        # within 60 deg of the wind and plausible speed
                    mv = ((steer[0] + sm[0]) / 2, (steer[1] + sm[1]) / 2, "satellite + steering winds", round(sm[2], 2))
                else:
                    mv = (steer[0], steer[1], "steering winds", 0.5)
            elif steer:
                mv = (steer[0], steer[1], "steering winds", 0.5)
            elif sm:
                mv = (sm[0], sm[1], "satellite", round(sm[2], 2))
            if mv:
                frac = 1.0
                if frac >= 0.25:
                    ve, vn = mv[0], mv[1]                                    # km/h east, north
                    spd = math.hypot(ve, vn)
                    L["speed_kmh"] = round(spd)
                    L["heading"] = round((math.degrees(math.atan2(ve, vn)) + 360) % 360)
                    L["heading_compass"] = COMPASS[int((L["heading"] + 11.25) // 22.5) % 16]
                    L["motion_conf"] = mv[3]; L["motion_src"] = mv[2]
                    L["vel_kmh"] = [round(ve, 1), round(vn, 1)]
                    # nearest cell position (km east/north of home) and closest approach
                    d, brg = near[0]
                    pe, pn = d * math.sin(math.radians(brg)), d * math.cos(math.radians(brg))
                    if spd >= 5:
                        tca = -(pe * ve + pn * vn) / (spd * spd)             # hours
                        cpa = math.hypot(pe + ve * max(tca, 0), pn + vn * max(tca, 0))
                        L["closing_kmh"] = round(-(pe * ve + pn * vn) / max(d, 0.1))
                        L["cpa_km"] = round(cpa, 1)
                        if tca > 0 and cpa <= 10:
                            # time until the leading edge is ~8 km away
                            eta = max(0.0, (d - 8) / max(L["closing_kmh"], 1)) * 60
                            L["eta_min"] = round(min(eta, tca * 60 + 1))
                        # ---- will it pass over home (Centurion)?  advect every lightning pixel along the motion ----
                        R = 5.0          # "hits your home" = lightning passing within 5 km of the house (user 2026-11-17:
                                         # Centurion is too big an area).  The satellite pixel is ~10 km, so this is the practical limit.
                        hits = []
                        for (x, y), v in f0.items():
                            dd, bb = polar(x, y)
                            if dd > 220: continue
                            qe, qn = dd * math.sin(math.radians(bb)), dd * math.cos(math.radians(bb))
                            if dd <= R:
                                hits.append((0.0, (R + dd) / spd, v)); continue
                            tc = -(qe * ve + qn * vn) / (spd * spd)
                            if tc <= 0 or tc > 3: continue
                            cp = math.hypot(qe + ve * tc, qn + vn * tc)
                            if cp <= R:
                                half = math.sqrt(R * R - cp * cp) / spd
                                hits.append((max(0.0, tc - half), tc + half, v))
                        side = COMPASS[int(((math.degrees(math.atan2(pe + ve * max(tca, 0), pn + vn * max(tca, 0))) + 360) % 360 + 11.25) // 22.5) % 16]
                        if hits:
                            L["over_home"] = True
                            L["over_eta_min"] = round(min(h[0] for h in hits) * 60)
                            L["over_until_min"] = round(max(h[1] for h in hits) * 60)
                            L["over_intensity"] = round(max(h[2] for h in hits), 2)
                            L["over_px"] = len(hits)
                            core = L["over_intensity"] >= 0.55
                            L["track"] = ("%s on track to pass over your home %s, %s" % (
                                "Storm core" if core else "Lightning", "now" if L["over_eta_min"] <= 2 else "in ~%d min" % L["over_eta_min"],
                                "clearing in about %d min" % L["over_until_min"] if L["over_until_min"] <= 120 else "with more behind it for 2+ hours"))
                        else:
                            L["over_home"] = False
                            if tca > 3:
                                # 2026-11-26: a storm 250 km away with 6 km/h steering winds read "closest pass ~281 km
                                # to the NW in ~1434 min" - a projection a day ahead means nothing
                                L["track"] = "Too far away and too slow to reach your home in the next 3 hours"
                            elif tca > 0:
                                L["track"] = "Track MISSES your home: closest pass ~%d km to the %s in ~%d min" % (round(cpa), side, round(tca * 60))
                            else:
                                L["track"] = "Moving away from your home"
                        L["track_line"] = [[round(lat + (pn + vn * h) / 110.57, 3), round(lon + (pe + ve * h) / (111.32 * math.cos(math.radians(lat))), 3)] for h in (0, 0.5, 1.0, 1.5)]
        # ---- strong storm cores (dense lightning = the part of a storm that produces hail) ----
        cores = [(d, brg, v) for (d, brg), v, _ in pts if v >= 0.55 and d <= 100]
        if cores:
            cd, cb_, cv = min(cores)
            L["core_km"] = round(cd)
            L["core_compass"] = COMPASS[int((cb_ + 11.25) // 22.5) % 16]
            L["core_max"] = round(max(c[2] for c in cores), 2)
            # trend: average of the two newest frames vs the two oldest within 35 min (cores pulse, single frames jump)
            ser = []
            for tt in sorted(res, reverse=True):
                if (times[0] - tt).total_seconds() > 35 * 60: continue
                od = [polar(x, y)[0] for (x, y), v in res[tt].items() if v >= 0.55]
                od = [x for x in od if x <= 130]
                if od: ser.append((tt, min(od)))
            if len(ser) >= 4:
                new_d = (ser[0][1] + ser[1][1]) / 2.0
                old_d = (ser[-1][1] + ser[-2][1]) / 2.0
                dth = ((ser[0][0] - ser[-1][0]).total_seconds() + (ser[1][0] - ser[-2][0]).total_seconds()) / 7200.0
                if dth > 0.2:
                    L["core_closing_kmh"] = round((old_d - new_d) / dth)
                    L["core_trend"] = "closing on you" if L["core_closing_kmh"] >= 15 else "not closing"
        # ---- several storm cells at once (user 2026-11-17).  A cell = a connected patch of active lightning
        # (intensity >= 0.35, >= 4 px).  Only cells "of concern" are kept (user rule 2026-11-17): within 100 km
        # AND tracking towards home - over it now, or still approaching on a track that passes within 15 km.
        # Motion = the steering vector for all of them.
        act = {q: v for q, v in f0.items() if v >= 0.35 and polar(*q)[0] <= 100}
        seen, comps = set(), []
        for q0 in act:
            if q0 in seen: continue
            stack, comp = [q0], []
            seen.add(q0)
            while stack:
                q = stack.pop(); comp.append(q)
                for ddx in (-1, 0, 1):
                    for ddy in (-1, 0, 1):
                        nb = (q[0] + ddx, q[1] + ddy)
                        if nb in act and nb not in seen:
                            seen.add(nb); stack.append(nb)
            if len(comp) >= 4: comps.append(comp)
        cve, cvn = L.get("vel_kmh", [0, 0])
        cs2 = cve * cve + cvn * cvn
        cspd = math.sqrt(cs2)
        age_h = (L.get("age_min") or 0) / 60.0
        tracked = []
        passing = []          # 2026-12-03: storms that are NOT heading for the place are kept for the map as "passing"
        def _pass(why_):
            if len(comp) * kx * ky < 150 or mx < 0.5: return
            passing.append({"km": round(edge), "compass": comp_dir, "strength": strength, "max": round(mx, 2), "area_km2": round(len(comp) * kx * ky),
                            "kind": "pass", "eta_min": None, "cpa_km": None if best_cpa is None else round(best_cpa), "verdict": why_, "hail": False,
                            "core_km": round(cdist), "core_compass": COMPASS[int((cbrg + 11.25) // 22.5) % 16], "core_eta_min": None, "core_cpa_km": None, "line": None,
                            "pos": [round(lat + SPAN - (cyp + 0.5) * 2 * SPAN / PX, 3), round(lon - SPAN + (cxp + 0.5) * 2 * SPAN / PX, 3)],
                            "near_pos": [round(lat + SPAN - (nq[1] + 0.5) * 2 * SPAN / PX, 3), round(lon - SPAN + (nq[0] + 0.5) * 2 * SPAN / PX, 3)],
                            "outline": cell_outline(comp, lat, lon), "why": why_, "_px": comp})
        for comp in comps:
            w = sum(act[q] for q in comp)
            cxp = sum(q[0] * act[q] for q in comp) / w
            cyp = sum(q[1] * act[q] for q in comp) / w
            cdist, cbrg = polar(cxp, cyp)
            nq = min(comp, key=lambda q: polar(*q)[0])       # the part of the cell nearest the place
            edge, nbrg = polar(*nq)
            mx = max(act[q] for q in comp)
            best_cpa, best_t, hit_t = None, None, None
            near_t = None        # when the cell FIRST comes within 15 km (0 = it already is).  2026-11-25: a huge cell 8 km
                                 # away said "passing close in 126 min" because only its far tail's closest pass was timed
            for q in comp:
                dd, bb = polar(*q)
                qe, qn = dd * math.sin(math.radians(bb)), dd * math.cos(math.radians(bb))
                if dd <= 5:
                    hit_t, best_cpa, best_t = 0.0, 0.0, 0.0
                    break
                if dd <= 15:
                    near_t = 0.0
                if cspd >= 2:
                    tc = -(qe * cve + qn * cvn) / cs2
                    if tc > 0:
                        cp = math.hypot(qe + cve * tc, qn + cvn * tc)
                        if best_cpa is None or cp < best_cpa: best_cpa, best_t = cp, tc
                        if cp <= 15 and (near_t is None or tc < near_t): near_t = tc
                        if cp <= 5:
                            ta = max(0.0, tc - math.sqrt(25 - cp * cp) / cspd)
                            hit_t = ta if hit_t is None else min(hit_t, ta)
            strength = "strong" if mx >= 0.7 else "moderate" if mx >= 0.5 else "weak"
            core_eta = core_cpa = None
            if cspd >= 2:
                ce_, cn_ = cdist * math.sin(math.radians(cbrg)), cdist * math.cos(math.radians(cbrg))
                tcc = -(ce_ * cve + cn_ * cvn) / cs2
                if tcc - age_h > 0:
                    core_eta = max(0, round((tcc - age_h) * 60))
                    core_cpa = round(math.hypot(ce_ + cve * tcc, cn_ + cvn * tcc))
            # distance and direction both describe the NEAREST part of the cell (the centre of a big cell can be
            # 20 km from its edge: user 2026-11-25 "says over my home but is plotted further away")
            comp_dir = COMPASS[int(((nbrg if edge > 3 else cbrg) + 11.25) // 22.5) % 16]
            if hit_t is not None and (hit_t - age_h) * 60 <= 2:
                kind, eta_c, verdict = "now", 0, "over your home now"
            elif hit_t is not None and hit_t <= 3:
                eta_c = max(0, round((hit_t - age_h) * 60))
                kind, verdict = "hit", "expected to HIT your home in ~%d min" % eta_c
            elif best_cpa is None or best_t - age_h < 0:
                _pass("moving away")
                continue          # already past its closest point (allowing for the age of the picture): a cell
                                  # that has passed is no longer of concern, however close it still is (user 2026-11-17)
            elif best_cpa <= 15 and (near_t if near_t is not None else best_t) <= 3:
                eta_c = max(0, round(((near_t if near_t is not None else best_t) - age_h) * 60))
                kind, verdict = "near", ("near miss, passing ~%d km away %s" % (round(best_cpa), "now" if eta_c <= 2 else "in ~%d min" % eta_c))
            else:
                _pass("passing ~%d km away" % round(best_cpa) if best_t <= 3 else "not heading for you")
                continue                                   # track misses by more than 15 km: not heading for you
            tracked.append({"km": round(edge), "compass": comp_dir, "strength": strength, "max": round(mx, 2),
                            "area_km2": round(len(comp) * kx * ky), "kind": kind, "eta_min": eta_c,
                            "cpa_km": None if best_cpa is None else round(best_cpa), "verdict": verdict,
                            "hail": bool(mx >= 0.80),
                            "pos": [round(lat + SPAN - (cyp + 0.5) * 2 * SPAN / PX, 3), round(lon - SPAN + (cxp + 0.5) * 2 * SPAN / PX, 3)],
                            # the core (lightning-weighted centre) is where the storm is usually worst: its distance now,
                            # and when and how close it will pass (None = it is already moving away)
                            "core_km": round(cdist), "core_compass": COMPASS[int((cbrg + 11.25) // 22.5) % 16],
                            "core_eta_min": core_eta, "core_cpa_km": core_cpa,
                            "outline": cell_outline(comp, lat, lon),
                            "near_pos": [round(lat + SPAN - (nq[1] + 0.5) * 2 * SPAN / PX, 3), round(lon - SPAN + (nq[0] + 0.5) * 2 * SPAN / PX, 3)],
                            "line": [[round(lat + (cdist * math.cos(math.radians(cbrg)) + cvn * h) / 110.57, 3),
                                      round(lon + (cdist * math.sin(math.radians(cbrg)) + cve * h) / (111.32 * math.cos(math.radians(lat))), 3)]
                                     for h in (0, 0.5, 1.0, 1.5)] if cspd >= 2 else None})
        order = {"now": 0, "hit": 1, "near": 2, "close": 3}
        tracked.sort(key=lambda c: (order[c["kind"]], c["eta_min"] if c["eta_min"] is not None else 999, c["km"]))
        tracked = tracked[:6]
        st["ids_cell"] = keep_ids(tracked, st.get("ids_cell"), time.time(), "ABCDEF", lat)      # a storm keeps its letter
        L["tracked"] = tracked
        # ---- intense cores (2026-11-25 evening: a storm at -75 C with near-maximum satellite lightning sat 40-70 km west
        # of home, lumped into a 6,600 km2 "cell A" whose centre was put somewhere else; user: "a big storm and it is
        # not being seen as such").  A core = a connected patch where the lightning imager is at 0.8 or more.  Each
        # is listed and drawn as its own storm with its own track, whether or not it is heading for the place.
        # Information only: the level, alerts and the cells of concern above are not changed by this.
        try:
            raw_ = (wmeta or {}).get("li_raw") or {}
            hot_ = {q: v for q, v in raw_.items() if v >= 0.8 and polar(*q)[0] <= 130}
            seen_, cores_ = set(), []
            for q0 in hot_:
                if q0 in seen_: continue
                stk_, cp_ = [q0], []
                seen_.add(q0)
                while stk_:
                    q = stk_.pop(); cp_.append(q)
                    for ddx in (-1, 0, 1):
                        for ddy in (-1, 0, 1):
                            nb = (q[0] + ddx, q[1] + ddy)
                            if nb in hot_ and nb not in seen_:
                                seen_.add(nb); stk_.append(nb)
                if len(cp_) >= 10:
                    cores_.append(cp_)
            # ---- how each core is REALLY moving (user 2026-11-25: "they show them moving north east but on the map
            # they are moving south east").  The steering wind is only where the air goes; a storm line also builds
            # new cells on one flank.  So the core's patch in the newest imager picture is slid over the picture from
            # 20-40 min earlier until they match best: that shift is its movement.
            fr_all = (wmeta or {}).get("li_frames") or {}
            shx_, shy_ = (wmeta or {}).get("li_shift") or (0, 0)
            ft_ = sorted(fr_all, reverse=True)
            old_t = None
            if ft_:
                for T_ in ft_[1:]:
                    dtm_ = (ft_[0] - T_).total_seconds() / 60.0
                    if 20 <= dtm_ <= 40 and fr_all[T_]:
                        old_t = T_
                        if dtm_ >= 28: break
            def core_motion(cp_):
                if old_t is None:
                    return None
                m0 = set((q[0] - shx_, q[1] - shy_) for q in cp_)          # the patch where the picture really had it
                x0 = min(q[0] for q in m0) - 16; x1 = max(q[0] for q in m0) + 16
                y0 = min(q[1] for q in m0) - 16; y1 = max(q[1] for q in m0) + 16
                m1 = set(q for q, v in fr_all[old_t].items() if v >= 0.8 and x0 <= q[0] <= x1 and y0 <= q[1] <= y1)
                if len(m1) < 8 or len(m0) < 8:
                    return None
                best, bs = -1, (0, 0)
                for dx in range(-14, 15):
                    for dy in range(-14, 15):
                        ov = sum(1 for q in m1 if (q[0] + dx, q[1] + dy) in m0)
                        sc = ov / float(len(m0) + len(m1) - ov)                # overlap as a share of the union
                        if sc > best: best, bs = sc, (dx, dy)
                if best < 0.25:
                    return None
                dth = (ft_[0] - old_t).total_seconds() / 3600.0
                ve_m, vn_m = bs[0] * kx / dth, -bs[1] * ky / dth
                if math.hypot(ve_m, vn_m) > 90:
                    return None
                return ve_m, vn_m, round(best, 2)
            out_ = []
            for cp_ in sorted(cores_, key=lambda c_: -len(c_))[:5]:
                mm_ = None        # the lightning-patch match was tried and dropped (69 km/h "SW" for a storm seen moving SE:
                                  # the patch grows on its flanks); the movement is measured from the cloud tops instead
                cve_o, cvn_o = (mm_[0], mm_[1]) if mm_ else (cve, cvn)
                cx_ = sum(q[0] for q in cp_) / float(len(cp_)); cy_ = sum(q[1] for q in cp_) / float(len(cp_))
                dk_, br_ = polar(cx_, cy_)
                nq_ = min(cp_, key=lambda q: polar(*q)[0])
                ed_, eb_ = polar(*nq_)
                o_ = {"km": round(dk_), "compass": COMPASS[int((br_ + 11.25) // 22.5) % 16], "edge_km": round(ed_),
                      "area_km2": round(len(cp_) * kx * ky), "max": round(max(hot_[q] for q in cp_), 2),
                      "pos": [round(lat + SPAN - (cy_ + 0.5) * 2 * SPAN / PX, 3), round(lon - SPAN + (cx_ + 0.5) * 2 * SPAN / PX, 3)],
                      "outline": cell_outline(cp_, lat, lon), "cpa_km": None, "eta_min": None, "toward": False, "over": bool(ed_ <= 5)}
                if math.hypot(cve_o, cvn_o) >= 2:
                    # closest pass of the core's nearest part and of its centre
                    best_ = None
                    for (d_, b_) in ((ed_, eb_), (dk_, br_)):
                        e_, n_ = d_ * math.sin(math.radians(b_)), d_ * math.cos(math.radians(b_))
                        t_ = -(e_ * cve_o + n_ * cvn_o) / (cve_o ** 2 + cvn_o ** 2)
                        if t_ - age_h > 0:
                            c_ = math.hypot(e_ + cve_o * t_, n_ + cvn_o * t_)
                            if best_ is None or c_ < best_[0]: best_ = (c_, t_)
                    if best_:
                        o_["cpa_km"] = round(best_[0]); o_["eta_min"] = max(0, round((best_[1] - age_h) * 60))
                        o_["toward"] = bool(best_[0] <= 15 and best_[1] <= 4)
                        o_["line"] = [[round(lat + (dk_ * math.cos(math.radians(br_)) + cvn_o * h_) / 110.57, 3),
                                       round(lon + (dk_ * math.sin(math.radians(br_)) + cve_o * h_) / (111.32 * math.cos(math.radians(lat))), 3)]
                                      for h_ in (0, 0.5, 1.0, 1.5)]
                # the core's BORDER (user 2026-11-25: "the borders of those storms, they could still hit us?"): every pixel of
                # it is carried along the motion - the closest any part of it comes, and when its edge first gets
                # within 5 km (= over the place)
                pe_ = []
                for q in cp_[::max(1, len(cp_) // 400)]:
                    d_, b_ = polar(*q)
                    pe_.append((d_ * math.sin(math.radians(b_)), d_ * math.cos(math.radians(b_))))
                ed2_, eh_, ec_, et_ = core_sweep(pe_, cve_o, cvn_o, age_h)
                o_.update(edge_km=ed2_, edge_hit=eh_, edge_cpa_km=ec_, edge_eta_min=et_)
                o_["_v"] = (cve_o, cvn_o)
                sp_o = math.hypot(cve_o, cvn_o)
                o_["move"] = {"kmh": int(round(sp_o)), "heading": int(round((math.degrees(math.atan2(cve_o, cvn_o)) + 360) % 360)),
                              "compass": COMPASS[int(((math.degrees(math.atan2(cve_o, cvn_o)) + 360) % 360 + 11.25) // 22.5) % 16],
                              "measured": bool(mm_), "match": mm_[2] if mm_ else None}
                o_["_px"] = cp_
                out_.append(o_)
            L["cores"] = out_
        except Exception as e:
            errs.append("cores %s" % str(e)[:50])
        # ---- cloud-top temperature for each cell and over the place (satellite infrared via Windy) ----
        try:
            ct = cloud_tops(lat, lon, errs)
        except Exception as e:
            ct = None; errs.append("sat %s" % str(e)[:50])
        if ct:
            top_c, t_sat = ct
            L["sat_time"] = t_sat.astimezone(SAST).strftime("%H:%M")
            L["sat_age_min"] = int(round((now - t_sat).total_seconds() / 60.0))
            if L["sat_age_min"] <= 45:
                L["top_home_c"] = top_c(lat, lon, 25)
                # The imager is at its maximum across a whole storm band, so it cannot say where the worst part is.
                # The cloud top can: inside each core the COLDEST part is taken as its centre - marker, distance and
                # track all refer to that spot.
                _tg = None
                _claimed = set()
                _sys_v = None            # movement of the coldest storm with a trusted measurement: the system's movement
                try:
                    top_prev = cloud_tops_prev(lat, lon, t_sat, 30, errs)
                    top_prev60 = cloud_tops_prev(lat, lon, t_sat, 60, errs)
                except Exception:
                    top_prev = top_prev60 = None
                for o_ in L.get("cores") or []:
                    o_["_cold"] = top_c(o_["pos"][0], o_["pos"][1], 20) or 0
                # coldest first: a warmer "core" sitting inside a colder one's border is the same storm
                for o_ in sorted(L.get("cores") or [], key=lambda o_: o_.get("_cold", 0)):
                    px_ = o_.get("_px") or []
                    cve_o, cvn_o = o_.get("_v") or (cve, cvn)
                    cs2_o = cve_o ** 2 + cvn_o ** 2
                    smp_ = px_[::max(1, len(px_) // 120)]
                    tt_ = []
                    for (x_, y_) in smp_:
                        la_ = lat + SPAN - (y_ + 0.5) * 2 * SPAN / PX; lo_ = lon - SPAN + (x_ + 0.5) * 2 * SPAN / PX
                        v_ = top_c(la_, lo_, 6)
                        if v_ is not None: tt_.append((v_, x_, y_))
                    if not tt_:
                        continue
                    cold_ = min(t_[0] for t_ in tt_)
                    sel_ = [t_ for t_ in tt_ if t_[0] <= cold_ + 3]
                    cx_ = sum(t_[1] for t_ in sel_) / float(len(sel_)); cy_ = sum(t_[2] for t_ in sel_) / float(len(sel_))
                    dk_, br_ = polar(cx_, cy_)
                    o_.update(top_c=cold_, km=round(dk_), compass=COMPASS[int((br_ + 11.25) // 22.5) % 16],
                              pos=[round(lat + SPAN - (cy_ + 0.5) * 2 * SPAN / PX, 3), round(lon - SPAN + (cx_ + 0.5) * 2 * SPAN / PX, 3)],
                              cpa_km=None, eta_min=None, toward=False)
                    o_.pop("line", None)
                    # how the storm is REALLY moving (user 2026-11-25: "they show them moving north east but on the map they
                    # are moving south east"): its coldest dome now against the picture 30 min earlier
                    try:
                        # two baselines (30 and 60 min back) must agree, or the measurement is not trusted: a decaying
                        # storm's coldest spot jumps about and read "moving north" for one drifting off east (user
                        # 2026-11-25: "core 2, its direction seems wrong").  Not trusted = the steering wind is used and the
                        # page says so.
                        # Review 2026-12-04 (user: "storm 3 shows it going in literally the opposite direction as the
                        # storm front"): a storm that built up on the spot in the last half hour has no earlier cloud of
                        # its own, so the search below found an OLDER storm up to 55 km away and the line from that one to
                        # the new one read as "moving NNW at 59 km/h".  New = half an hour ago there was no storm cloud
                        # (-45 C or colder) where it is now, nor where the wind aloft says it would have come from.
                        new_st = False
                        if top_prev:
                            kxm_ = 111.32 * math.cos(math.radians(lat))
                            th_ = top_prev(o_["pos"][0], o_["pos"][1], 15)
                            tb_ = top_prev(o_["pos"][0] - cvn * 0.5 / 110.57, o_["pos"][1] - cve * 0.5 / kxm_, 20)
                            # movement audit 2026-12-04 (R1): also "new / building" when the cloud where the wind says it was
                            # 30 or 60 min ago was more than 8 C warmer than its top now
                            t30_ = top_prev(o_["pos"][0] - cvn * 0.5 / 110.57, o_["pos"][1] - cve * 0.5 / kxm_, 12)
                            t60_ = top_prev60(o_["pos"][0] - cvn * 1.0 / 110.57, o_["pos"][1] - cve * 1.0 / kxm_, 12) if top_prev60 else None
                            warm_ = any(v_ is not None and v_ > cold_ + 8 for v_ in (t30_, t60_)) if (cve * cve + cvn * cvn) >= 4 else False
                            if warm_ or ((th_ is not None or tb_ is not None) and all(v_ is None or v_ > -45 for v_ in (th_, tb_))):
                                new_st = True
                                o_["new"] = True
                                o_["move"] = dict(o_.get("move") or {}, measured=False, new=True)
                                o_["move"].pop("match", None)
                        if top_prev and top_prev60 and not new_st:
                            kxm_ = 111.32 * math.cos(math.radians(lat))
                            a_ = cold_dome(top_c, o_["pos"][0], o_["pos"][1], 40, lat)
                            b_ = cold_dome(top_prev, a_[0], a_[1], 55, lat) if a_ else None
                            c_ = cold_dome(top_prev60, b_[0], b_[1], 55, lat) if b_ else None
                            if a_ and b_ and c_:
                                v30 = ((a_[1] - b_[1]) * kxm_ / 0.5, (a_[0] - b_[0]) * 110.57 / 0.5)
                                v60 = ((a_[1] - c_[1]) * kxm_ / 1.0, (a_[0] - c_[0]) * 110.57 / 1.0)
                                s30, s60 = math.hypot(*v30), math.hypot(*v60)
                                cosd = (v30[0] * v60[0] + v30[1] * v60[1]) / ((s30 * s60) or 1)
                                vm_ = ((v30[0] + 2 * v60[0]) / 3.0, (v30[1] + 2 * v60[1]) / 3.0)
                                # movement audit 2026-12-04 (R2): 68 % of the "measured" movements were more than 60 degrees
                                # off the true track (median 98), the wind aloft 9-19 degrees.  A measurement is kept only
                                # when it points within 60 degrees of the wind aloft; otherwise the wind stands.
                                cosw_ = ((vm_[0] * cve + vm_[1] * cvn) / ((math.hypot(*vm_) * math.hypot(cve, cvn)) or 1)) if (cve * cve + cvn * cvn) >= 4 else 1.0
                                if 5 <= s60 <= 80 and s30 <= 90 and cosd >= 0.64 and 0.4 <= s30 / max(s60, 1) <= 2.5 and cosw_ >= 0.5:
                                    ve_m, vn_m = (v30[0] + 2 * v60[0]) / 3.0, (v30[1] + 2 * v60[1]) / 3.0
                                    sp_m = math.hypot(ve_m, vn_m)
                                    cve_o, cvn_o = ve_m, vn_m
                                    cs2_o = cve_o ** 2 + cvn_o ** 2
                                    o_["_v"] = (cve_o, cvn_o)
                                    hd_m = (math.degrees(math.atan2(ve_m, vn_m)) + 360) % 360
                                    o_["move"] = {"kmh": int(round(sp_m)), "heading": int(round(hd_m)),
                                                  "compass": COMPASS[int((hd_m + 11.25) // 22.5) % 16], "measured": True,
                                                  "v30": [int(round(s30)), int(round((math.degrees(math.atan2(v30[0], v30[1])) + 360) % 360))],
                                                  "v60": [int(round(s60)), int(round((math.degrees(math.atan2(v60[0], v60[1])) + 360) % 360))]}
                                else:
                                    o_.setdefault("move", {})["rejected"] = [int(round(s30)), int(round((math.degrees(math.atan2(v30[0], v30[1])) + 360) % 360)),
                                                                             int(round(s60)), int(round((math.degrees(math.atan2(v60[0], v60[1])) + 360) % 360))]
                    except Exception as e:
                        errs.append("core motion %s" % str(e)[:40])
                    try:
                        kxh_ = 111.32 * math.cos(math.radians(lat))
                        mem_ = [m_ for m_ in st.get("core_v", []) if time.time() - m_["ts"] <= 30 * 60]
                        if (o_.get("move") or {}).get("measured") and not (o_.get("move") or {}).get("shared"):
                            mem_ = [m_ for m_ in mem_ if math.hypot((m_["pos"][0] - o_["pos"][0]) * 110.57, (m_["pos"][1] - o_["pos"][1]) * kxh_) > 40]
                            mem_.append({"ts": time.time(), "pos": o_["pos"], "v": [cve_o, cvn_o]})
                        else:
                            near_ = [m_ for m_ in mem_ if math.hypot((m_["pos"][0] - o_["pos"][0]) * 110.57, (m_["pos"][1] - o_["pos"][1]) * kxh_) <= 40]
                            if (o_.get("move") or {}).get("rejected") or o_.get("new"):
                                mem_ = [m_ for m_ in mem_ if m_ not in near_]; near_ = []
                            near_ = [m_ for m_ in near_ if (cve * cve + cvn * cvn) < 4 or
                                     (m_["v"][0] * cve + m_["v"][1] * cvn) / ((math.hypot(*m_["v"]) * math.hypot(cve, cvn)) or 1) >= 0.5]
                            if near_:
                                m_ = max(near_, key=lambda m_: m_["ts"])
                                cve_o, cvn_o = m_["v"]
                                cs2_o = cve_o ** 2 + cvn_o ** 2
                                o_["_v"] = (cve_o, cvn_o)
                                hd_h = (math.degrees(math.atan2(cve_o, cvn_o)) + 360) % 360
                                o_["move"] = {"kmh": int(round(math.hypot(cve_o, cvn_o))), "heading": int(round(hd_h)),
                                              "compass": COMPASS[int((hd_h + 11.25) // 22.5) % 16], "measured": True,
                                              "held_min": int((time.time() - m_["ts"]) / 60)}
                        st["core_v"] = mem_[-8:]
                    except Exception as e:
                        errs.append("core motion3 %s" % str(e)[:40])
                    # Storms in one system travel together.  The coldest storm's trusted measurement sets the system's
                    # movement; another storm keeps its own measurement only if it points within 60 degrees of that,
                    # otherwise it is given the system's (user 2026-11-25: a decaying storm measured "NNW" while the
                    # picture loop showed it going the same way as the main storm - its coldest spot was just relocating).
                    try:
                        own_ = bool((o_.get("move") or {}).get("measured"))
                        if _sys_v is None:
                            if own_:
                                _sys_v = (cve_o, cvn_o)
                        else:
                            cosd_ = (cve_o * _sys_v[0] + cvn_o * _sys_v[1]) / ((math.hypot(cve_o, cvn_o) * math.hypot(*_sys_v)) or 1)
                            if False and not own_:   # movement audit 2026-12-04 (R3): sharing one storm's measurement spread its error
                                                # to the others (5 of 8 shared movements > 60 degrees off) - switched off.
                                                # audit 2026-11-25 20:20: the decaying storm really WAS drifting NW at ~25-35 km/h over
                                                # 10 pictures - its own (agreeing) measurement was right, so it is kept
                                was_ = (o_.get("move") or {})
                                cve_o, cvn_o = _sys_v
                                cs2_o = cve_o ** 2 + cvn_o ** 2
                                o_["_v"] = (cve_o, cvn_o)
                                hd_s = (math.degrees(math.atan2(cve_o, cvn_o)) + 360) % 360
                                o_["move"] = {"kmh": int(round(math.hypot(cve_o, cvn_o))), "heading": int(round(hd_s)),
                                              "compass": COMPASS[int((hd_s + 11.25) // 22.5) % 16], "measured": True, "shared": True,
                                              "own": [was_.get("kmh"), was_.get("heading")] if own_ else None}
                    except Exception as e:
                        errs.append("core motion2 %s" % str(e)[:40])
                    if cs2_o >= 4:
                        e_, n_ = dk_ * math.sin(math.radians(br_)), dk_ * math.cos(math.radians(br_))
                        t_ = -(e_ * cve_o + n_ * cvn_o) / cs2_o
                        if t_ - age_h > 0:
                            o_["cpa_km"] = round(math.hypot(e_ + cve_o * t_, n_ + cvn_o * t_)); o_["eta_min"] = max(0, round((t_ - age_h) * 60))
                            o_["toward"] = bool(o_["cpa_km"] <= 15 and t_ <= 4)
                        o_["line"] = [[round(lat + (n_ + cvn_o * h_) / 110.57, 3), round(lon + (e_ + cve_o * h_) / (111.32 * math.cos(math.radians(lat))), 3)]
                                      for h_ in (0, 0.5, 1.0, 1.5)]
                    # ---- the storm's real BORDER = its cold cloud dome, not just the patch of strongest lightning
                    # (user 2026-11-25: "core 2 clearly has a much wider area than the shown border").  From the coldest
                    # spot the area is grown over a 5.5 km cloud-top grid for as long as the top stays within 8 C of the
                    # coldest (and at least -58 C).  The border, its size, and whether any part of it will reach the
                    # place are then taken from that area.
                    try:
                        if _tg is None:
                            _tg = {}
                            for i_ in range(-26, 27):
                                for j_ in range(-26, 27):
                                    _tg[(i_, j_)] = top_c(lat + i_ * 0.05, lon + j_ * 0.055, 4)
                        thr_ = min(-60, cold_ + 8)
                        sd_ = (int(round((o_["pos"][0] - lat) / 0.05)), int(round((o_["pos"][1] - lon) / 0.055)))
                        if sd_ not in _tg or _tg[sd_] is None or _tg[sd_] > thr_:
                            near_ = [k_ for k_, v_ in _tg.items() if v_ is not None and v_ <= thr_ and abs(k_[0] - sd_[0]) <= 2 and abs(k_[1] - sd_[1]) <= 2]
                            sd_ = near_[0] if near_ else None
                        if sd_ is not None and sd_ in _claimed:
                            o_["dup"] = True
                        elif sd_ is not None:
                            reg_, stk_ = {sd_}, [sd_]
                            while stk_:
                                k_ = stk_.pop()
                                for a_ in (-1, 0, 1):
                                    for b_ in (-1, 0, 1):
                                        nb_ = (k_[0] + a_, k_[1] + b_)
                                        if nb_ not in reg_ and _tg.get(nb_) is not None and _tg[nb_] <= thr_:
                                            reg_.add(nb_); stk_.append(nb_)
                            _claimed |= reg_
                            if len(reg_) >= 3:
                                kxl_ = 111.32 * math.cos(math.radians(lat))
                                en_ = lambda ks_: [(k_[1] * 0.055 * kxl_, k_[0] * 0.05 * 110.57) for k_ in ks_]
                                o_["shield"] = hull_ll([(lat + k_[0] * 0.05, lon + k_[1] * 0.055) for k_ in reg_])
                                o_["area_km2"] = int(round(len(reg_) * 0.05 * 110.57 * 0.055 * kxl_))
                                o_["border_c"] = thr_
                                o_["shield_km"] = int(round(min(math.hypot(e_, n_) for e_, n_ in en_(reg_))))
                                # The cold dome is the cloud SHIELD.  Audit 2026-11-25: the shield sat over home all
                                # evening, also after the rain and thunder had stopped, so "over you / reaches you" is
                                # decided by the part of the dome that has lightning on the imager (>= 0.35).
                                rawli_ = (wmeta or {}).get("li_raw") or {}
                                if rawli_:
                                    act_ = set()
                                    for k_ in reg_:
                                        px_ = int((lon + k_[1] * 0.055 - (lon - SPAN)) / (2 * SPAN) * PX)
                                        py_ = int(((lat + SPAN) - (lat + k_[0] * 0.05)) / (2 * SPAN) * PX)
                                        if any(rawli_.get((px_ + a_, py_ + b_), 0) >= 0.35 for a_ in (-1, 0, 1) for b_ in (-1, 0, 1)):
                                            act_.add(k_)
                                else:
                                    act_ = None                          # no imager picture: fall back on the dome itself
                                use_ = reg_ if act_ is None else act_
                                if len(use_) >= 3:
                                    o_["outline"] = hull_ll([(lat + k_[0] * 0.05, lon + k_[1] * 0.055) for k_ in use_])
                                    o_["active_km2"] = int(round(len(use_) * 0.05 * 110.57 * 0.055 * kxl_))
                                    ed2_, eh_, ec_, et_ = core_sweep(en_(use_), cve_o, cvn_o, age_h)
                                    o_.update(edge_km=ed2_, edge_hit=eh_, edge_cpa_km=ec_, edge_eta_min=et_, over=bool(ed2_ <= 5), quiet=False)
                                else:                                    # a cold dome with no lightning in it: cloud only
                                    o_["outline"] = o_["shield"]
                                    o_.update(edge_km=o_["shield_km"], edge_hit=False, edge_cpa_km=None, edge_eta_min=None, over=False, quiet=True)
                    except Exception as e:
                        errs.append("core border %s" % str(e)[:40])
                for c in tracked:
                    c["top_c"] = top_c(c["pos"][0], c["pos"][1], 18)
                    # Hail needs a tall, cold storm top.  The strike-density scale is an uncalibrated guess, so a
                    # cell only counts as hail-capable when its cloud top is also colder than -45 C.
                    if c["top_c"] is not None and c["top_c"] > -45:
                        c["hail"] = False
        if L.get("cores"):
            # a "core" whose coldest top is warmer than -62 C is ordinary storm cloud, not a strong storm (2026-11-25:
            # one at -58 C grew a 16,000 km2 "border" and read "over you now"); coldest first, so number 1 is the worst
            L["cores"] = [o_ for o_ in L["cores"] if not o_.get("dup") and (o_.get("top_c") is None or o_["top_c"] <= -62)]
            for o_ in L["cores"]:
                o_.pop("_px", None); o_.pop("_v", None); o_.pop("_cold", None)
            L["cores"].sort(key=lambda o_: (o_.get("top_c") if o_.get("top_c") is not None else 0, o_["km"]))
            try:                                                                                       # a storm keeps its number
                st["ids_core"] = shared_ids("core", L["cores"], "12345", lat, time.time())
            except Exception as e:
                errs.append("ids %s" % str(e)[:40])
                st["ids_core"] = keep_ids(L["cores"], st.get("ids_core"), time.time(), "12345", lat, 45)
            # Audit 2026-11-25: the lightning-band cells and the steering wind missed where the storms were going by
            # ~20 km in half an hour; the storms measured from the cloud tops by ~8 km.  So when a strong storm's
            # ACTIVE area is over the place, will reach it, or passes within 15 km, the strong storms replace the band
            # cells as the storms of concern: level, countdown, alerts and backup advice all follow them.  Their
            # lightning strength is entered as 0.7 ("strong") - the imager is at maximum over every storm, so it must
            # not trigger the lightning-density hail rules; hail stays with the cloud-top rules.
            thr_ = [o_ for o_ in L["cores"] if not o_.get("quiet") and (o_.get("over") or o_.get("edge_hit") or
                                                                         (o_.get("edge_cpa_km") is not None and o_["edge_cpa_km"] <= 15))]
            if thr_:
                new_ = []
                for o_ in thr_:
                    now_ = bool(o_.get("over") or o_.get("edge_km", 99) <= 5)
                    kind_ = "now" if now_ else "hit" if o_.get("edge_hit") else "near"
                    eta_ = 0 if now_ else (o_.get("edge_eta_min") or 0)
                    cpa_ = 0 if (now_ or o_.get("edge_hit")) else o_.get("edge_cpa_km")
                    new_.append({"id": o_["id"], "fromCore": True, "kind": kind_, "km": o_.get("edge_km"), "compass": o_["compass"], "strength": "strong",
                                 "max": 0.7, "area_km2": o_.get("active_km2") or o_.get("area_km2"), "eta_min": eta_, "cpa_km": cpa_, "hail": False,
                                 "verdict": ("over your home now" if now_ else "expected to HIT your home in ~%d min" % eta_ if kind_ == "hit"
                                             else "near miss, passing ~%d km away %s" % (cpa_, "now" if eta_ <= 2 else "in ~%d min" % eta_)),
                                 "pos": o_["pos"], "outline": o_.get("outline"), "shield": o_.get("shield"), "line": o_.get("line"), "top_c": o_.get("top_c"),
                                 "move": o_.get("move"), "core_km": o_["km"], "core_compass": o_["compass"], "core_eta_min": o_.get("eta_min"),
                                 "core_cpa_km": o_.get("cpa_km")})
                    o_["promoted"] = True
                order_ = {"now": 0, "hit": 1, "near": 2}
                new_.sort(key=lambda c_: (order_[c_["kind"]], c_["eta_min"] if c_["eta_min"] is not None else 999))
                L["tracked_band"] = L.get("tracked")
                tracked = new_
                L["tracked"] = tracked
        # ---- review 2026-12-03: arrival times checked against the lightning edge; storms not heading in = "passing" ----
        try:
            nts_ = time.time()
            eh_ = [r_ for r_ in (st.get("edge_hist") or []) if nts_ - r_[0] <= 45 * 60]
            eh_.append([int(nts_), edge_sectors((polar(x, y) + (v,)) for (x, y), v in f0.items())])
            st["edge_hist"] = eh_[-40:]
            if any(v >= 0.35 and polar(x, y)[0] <= 8 for (x, y), v in f0.items()):
                st["px8_ts"] = nts_                        # lightning picture shows 0.35+ within 8 km (needs backing, see lit8)
            arr_ = st.get("arrive") or {}
            own_ = [r_ for r_ in (st.get("own_hist") or []) if nts_ - r_[0] <= 45 * 60]
            try:
                gs_ = [(q_[1], q_[2]) for q_ in (L.get("strikes") or []) if q_[0] <= 15 * 60]
                for c_ in list(tracked) + list(passing):
                    if c_.get("fromCore") or c_.get("kind") == "now": continue
                    pts_ = [p_ for p_ in (c_.get("near_pos"), c_.get("pos")) if p_]
                    if any(math.hypot((g_[0] - p_[0]) * 110.57, (g_[1] - p_[1]) * 111.32 * math.cos(math.radians(lat))) <= 20 for p_ in pts_ for g_ in gs_):
                        continue                                     # ground strikes near it: real enough
                    if L.get("source") != "windy":
                        continue                                     # no ground-strike feed on this run: cannot tell
                    old_ = [r_ for r_ in own_ if 9 * 60 <= nts_ - r_[0] <= 30 * 60 and any(
                        math.hypot((r_[2] - p_[1]) * 111.32 * math.cos(math.radians(lat)) + cve * (nts_ - r_[0]) / 3600.0,
                                   (r_[1] - p_[0]) * 110.57 + cvn * (nts_ - r_[0]) / 3600.0) <= 18 for p_ in pts_)]
                    if not old_ and nts_ - st.setdefault("own_since", int(nts_)) >= 9 * 60:
                        c_["_new"] = True
            except Exception as e:
                errs.append("new patch %s" % str(e)[:40])
            _e_kw = {}
            if DRAFT & E_SW:
                # DRAFT E: the Weather Service radar block is worked out further down (saws_cells, after the lightning);
                # E1 needs it here.  saws_cells only reads its shared file unless that is over a minute old, so asking
                # twice in one run gives the same answer; its error notes are dropped here (the later call reports them).
                try: _e_saws = saws_cells(lat, lon, [])
                except Exception: _e_saws = None
                _e_kw = dict(e_saws=_e_saws, e_own=own_, e_vel=tuple(L.get("vel_kmh") or (0.0, 0.0)))
            tracked, rest_ = confirm_eta(tracked, eh_, arr_, nts_, lat, lon, L.get("age_min") or 0, passing,
                                         vel=(tuple(L.get("vel_kmh") or (0.0, 0.0)) if ("D1" in DRAFT or "S" in DRAFT) else None), **_e_kw)      # DRAFT D1 (vel is unused without it)
            for c_ in list(tracked) + list(rest_):       # where each patch's nearest lightning is now, for the next runs
                pp_ = c_.get("near_pos") or c_.get("pos")
                if pp_ and c_.get("km") is not None:
                    own_.append([int(nts_), pp_[0], pp_[1], c_["km"]])
            st["own_hist"] = own_[-400:]
            for c_ in list(tracked) + list(rest_): c_.pop("_new", None)
            st["arrive"] = arr_
            try:
                st["ids_cell"] = shared_ids("cell", [c_ for c_ in tracked if not c_.get("fromCore")], "ABCDEF", lat, nts_)
            except Exception as e:
                errs.append("ids %s" % str(e)[:40])
                st["ids_cell"] = keep_ids([c_ for c_ in tracked if not c_.get("fromCore")], st.get("ids_cell"), nts_, "ABCDEF", lat, 45)
            kxp_ = 111.32 * math.cos(math.radians(lat))
            def _en(pp_): return (pp_[1] - lon) * kxp_, (pp_[0] - lat) * 110.57
            def _pxen(q_):
                d_, b_ = polar(*q_); return d_ * math.sin(math.radians(b_)), d_ * math.cos(math.radians(b_))
            tp_ = [_en(c_["pos"]) for c_ in tracked] + [_en(c_["near_pos"]) for c_ in tracked if c_.get("near_pos")]
            pas_ = []
            for o_ in rest_:
                px_ = [_pxen(q_) for q_ in (o_.get("_px") or [])]
                if px_ and any(math.hypot(e_ - a_, n_ - b_) <= 15 for (a_, b_) in tp_ for (e_, n_) in px_):
                    continue                               # the same storm is already shown as a tracked one
                pas_.append({"km": o_.get("km"), "compass": o_.get("compass"), "strength": o_.get("strength"), "max": o_.get("max"),
                             "area_km2": o_.get("area_km2"), "pos": o_["pos"], "near_pos": o_.get("near_pos"), "outline": o_.get("outline"),
                             "why": o_.get("why") or o_.get("verdict"), "edge_rate_kmh": o_.get("edge_rate_kmh"), "top_c": o_.get("top_c")})
                # 2026-12-10 (user): passing storms get a path line too - DISPLAY ONLY, the tracker's own movement estimate
                try:
                    ln_ = o_.get("line")
                    ve_, vn_ = L.get("vel_kmh") or [0, 0]
                    if not ln_ and math.hypot(ve_, vn_) >= 2:
                        ln_ = [[round(o_["pos"][0] + vn_ * h_ / 110.57, 3), round(o_["pos"][1] + ve_ * h_ / kxp_, 3)] for h_ in (0, 0.5, 1.0)]
                    if ln_:
                        pas_[-1]["line"] = ln_
                except Exception:
                    pass
            for c_ in tracked:
                c_.pop("_px", None)
                # 2026-12-10 (user: "storm cell B has no tracking line"): a storm taken up by the lightning-edge rule had no
                # path.  DISPLAY ONLY: its arrival comes from its edge closing on the place, so the line runs from the storm
                # to the place; any other tracked storm without a line gets the general movement (now / +30 / +60 min).
                try:
                    if not c_.get("line") and c_.get("pos"):
                        if c_.get("fromEdge") and c_.get("kind") in ("hit", "now"):
                            c_["line"] = [[round(c_["pos"][0] + (lat - c_["pos"][0]) * f_, 3), round(c_["pos"][1] + (lon - c_["pos"][1]) * f_, 3)] for f_ in (0, 0.5, 1.0)]
                            c_["line_how"] = "edge"
                        else:
                            ve_, vn_ = L.get("vel_kmh") or [0, 0]
                            if math.hypot(ve_, vn_) >= 2:
                                c_["line"] = [[round(c_["pos"][0] + vn_ * h_ / 110.57, 3), round(c_["pos"][1] + ve_ * h_ / kxp_, 3)] for h_ in (0, 0.5, 1.0)]
                except Exception:
                    pass
            pas_.sort(key=lambda o_: o_.get("km") if o_.get("km") is not None else 999)
            L["passing"] = pas_[:8]
            L["tracked"] = tracked
        except Exception as e:
            errs.append("arrival check %s" % str(e)[:60])
        # ---- lines for the map: projected track of the nearest lightning and of the nearest strong core ----
        def proj(d, brg, hours=(0, 0.5, 1.0, 1.5)):
            e0, n0 = d * math.sin(math.radians(brg)), d * math.cos(math.radians(brg))
            ve_, vn_ = L.get("vel_kmh", [0, 0])
            return [[round(lat + (n0 + vn_ * h) / 110.57, 3), round(lon + (e0 + ve_ * h) / (111.32 * math.cos(math.radians(lat))), 3)] for h in hours]
        if near:
            L["nearest_pos"] = proj(near[0][0], near[0][1], (0,))[0]
            if L.get("speed_kmh", 0) >= 2 and not L.get("track_line"):
                L["track_line"] = proj(near[0][0], near[0][1])
        if cores:
            L["core_pos"] = proj(cd, cb_, (0,))[0]
            if L.get("speed_kmh", 0) >= 2:
                L["core_line"] = proj(cd, cb_)
                ve_, vn_ = L["vel_kmh"]; s2 = ve_ * ve_ + vn_ * vn_
                ce_, cn_ = cd * math.sin(math.radians(cb_)), cd * math.cos(math.radians(cb_))
                tc_ = -(ce_ * ve_ + cn_ * vn_) / s2
                if tc_ > 0:
                    xe, xn = ce_ + ve_ * tc_, cn_ + vn_ * tc_
                    L["core_cpa_km"] = round(math.hypot(xe, xn)); L["core_cpa_min"] = round(tc_ * 60)
                    side_ = COMPASS[int(((math.degrees(math.atan2(xe, xn)) + 360) % 360 + 11.25) // 22.5) % 16]
                    L["core_path"] = ("expected to HIT your home (within 5 km) in ~%d min" % L["core_cpa_min"] if L["core_cpa_km"] <= 5 else
                                      "a near miss, passing ~%d km to your %s in ~%d min" % (L["core_cpa_km"], side_, L["core_cpa_min"]) if L["core_cpa_km"] <= 15 else
                                      "expected to MISS you, passing ~%d km to your %s in ~%d min" % (L["core_cpa_km"], side_, L["core_cpa_min"]))
                else:
                    L["core_path"] = "expected to MISS you, it is moving away"
                    L["core_receding"] = True
        if near and "track" not in L:
            d0 = near[0][0]
            slow = L.get("speed_kmh") is not None
            if d0 <= 5:
                L.update(over_home=True, over_eta_min=0, over_intensity=L["max_int_50"],
                         track="Storm is over your home now%s" % (" and barely moving" if slow else ""))
            elif slow and L.get("compass"):      # 2026-12-12: no direction is set for lightning over 300 km away - that run crashed (KeyError)
                L.update(over_home=False, track="Near-stationary storm %d km to the %s, not closing on your home" % (int(d0 + 0.5), L["compass"]))
        # compact strike list for the dashboard map (lat, lon, intensity)
        L["cells"] = [[round(lat + SPAN - (y + 0.5) * 2 * SPAN / PX, 3), round(lon - SPAN + (x + 0.5) * 2 * SPAN / PX, 3), round(v, 2)]
                      for (x, y), v in sorted(f0.items(), key=lambda kv: -kv[1])[:1500]]
    else:
        last = max(cache) if cache else st.get("last_frame")
        age = None
        if last:
            age = round((now - datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).total_seconds() / 60 + 5)
        L.update(error="no lightning frames", stale=True, age_min=age, frame_time=last, last_known=st.get("last_known"))

    # ---------- frozen picture: stop asserting it.  Keep only "last known" and fall back to the forecast model ----------
    if L.get("stale"):
        lk = L.get("last_known")
        if L.get("nearest_km") is not None:
            lk = "lightning %d km %s at %s" % (int(L["nearest_km"] + 0.5), L.get("compass", ""),
                                               (times[0] + timedelta(hours=2)).strftime("%H:%M"))
        st["last_known"] = lk
        L = {"frame_time": L.get("frame_time"), "age_min": L.get("age_min"), "stale": True, "last_known": lk,
             "history": L.get("history", []), "cells": L.get("cells", [])}

    # ---------- weather ----------
    W = {}
    cur = wx.get("current") or {}
    if cur:
        W.update(temp=cur.get("temperature_2m"), feels=cur.get("apparent_temperature"), humidity=cur.get("relative_humidity_2m"),
                 dew_point=cur.get("dew_point_2m"), pressure=cur.get("pressure_msl"), surface_pressure=cur.get("surface_pressure"),
                 wind=cur.get("wind_speed_10m"), wind_dir=cur.get("wind_direction_10m"), gust=cur.get("wind_gusts_10m"),
                 cape=cur.get("cape"), cloud=cur.get("cloud_cover"), rain=cur.get("precipitation"), code=cur.get("weather_code"),
                 is_day=cur.get("is_day"))
        if W["wind_dir"] is not None:
            W["wind_compass"] = COMPASS[int((W["wind_dir"] + 11.25) // 22.5) % 16]
    H = wx.get("hourly") or {}
    hrs = []
    if H.get("time"):
        nowkey = local.strftime("%Y-%m-%dT%H:00")
        idx = H["time"].index(nowkey) if nowkey in H["time"] else 6
        for i, t in enumerate(H["time"]):
            hrs.append({"t": t[11:16], "rel": i - idx, "p": H["pressure_msl"][i], "pp": H["precipitation_probability"][i],
                        "rain": H["precipitation"][i], "code": H["weather_code"][i], "gust": H["wind_gusts_10m"][i],
                        "cape": H["cape"][i], "li": H["lifted_index"][i], "fz": H["freezing_level_height"][i],
                        "cloud": H["cloud_cover"][i], "temp": H["temperature_2m"][i]})
        p_now = W.get("pressure") or H["pressure_msl"][idx]
        if idx >= 3 and H["pressure_msl"][idx - 3] is not None and p_now is not None:
            W["pressure_trend_3h"] = round(p_now - H["pressure_msl"][idx - 3], 1)
            tr = W["pressure_trend_3h"]
            W["pressure_tendency"] = ("falling fast" if tr <= -3 else "falling" if tr <= -1 else
                                      "rising fast" if tr >= 3 else "rising" if tr >= 1 else "steady")
        own_pressure(W, hrs, st)
        nxt = [h for h in hrs if 0 <= h["rel"] <= 3]
        W["gust_max_3h"] = max([h["gust"] or 0 for h in nxt] + [W.get("gust") or 0])
        W["rain_3h"] = round(sum(h["rain"] or 0 for h in nxt), 1)
        W["pp_max_3h"] = max([h["pp"] or 0 for h in nxt] or [0])
        W["cape_max_3h"] = max([h["cape"] or 0 for h in nxt] + [W.get("cape") or 0])
        W["lifted_index"] = H["lifted_index"][idx]
        W["freezing_level"] = H["freezing_level_height"][idx]
        codes = [h["code"] for h in nxt] + [W.get("code")] + list((wx.get("minutely_15") or {}).get("weather_code") or [])[:12]
        W["thunder_forecast"] = any(c in (95, 96, 99) for c in codes if c is not None)
        hail_code = any(c in (96, 99) for c in codes if c is not None)
        # ---- hail (tightened 2026-11-17: the first rule said "likely" for 90 min and no hail fell at home) ----
        # Hail is only raised for a storm of CONCERN, and needs much denser lightning than before:
        #   possible = a cell of concern with top-end lightning (max >= 0.80), or hail codes in the forecast
        #   likely   = forecast hail code AND a cell of concern, or a cell at the very top of the scale
        #              (max >= 0.92) that is over home / due to hit within 30 min
        # Lightning density is only a proxy - there is no hail observation in the free data.
        tr_ = L.get("tracked") or []
        topc = max(tr_, key=lambda c: c["max"]) if tr_ else None
        cold = lambda c, lim: c.get("top_c") is None or c["top_c"] <= lim        # no satellite reading = no veto
        hit_soon = [c for c in tr_ if c["max"] >= 0.92 and cold(c, -52) and c["kind"] in ("now", "hit") and (c.get("eta_min") or 0) <= 30]
        if (hail_code and tr_) or hit_soon:
            W["hail"] = "likely"
        elif (topc and topc["max"] >= 0.80 and cold(topc, -45)) or hail_code:
            W["hail"] = "possible"
        else:
            W["hail"] = "low"
        hc_ = hit_soon[0] if hit_soon else topc
        W["hail_why"] = ("hail in the forecast and a storm cell heading for you" if hail_code and tr_ else
                         "hail in the forecast" if hail_code else
                         "very dense lightning in cell %s, %d km %s, %s" % (hc_["id"], hc_["km"], hc_["compass"], hc_["verdict"]) if W["hail"] != "low" else
                         "no hail-strength storm cell heading for you")
    W["hourly"] = hrs

    # ---------- satellite storm watch (added 2026-11-25 after the Midrand hail storm) ----------
    # That storm dumped damaging hail with only ~20 lightning strikes in half an hour, so lightning alone rated it
    # "weak, little or no rain, no hail".  The satellite saw it clearly: the cloud top over Midrand went from +4 C to
    # -49 C in 20 minutes (04:10 -> 04:20) and reached -71 C by 04:50.  So the cloud-top temperature now RAISES the
    # threat by itself (before it could only veto hail):
    #   over      = deep cold cloud (<= -50 C within 15 km) with any lightning within 20 km or recent rapid growth,
    #               or explosive growth (30+ degrees colder in ~30 min, already <= -38 C)
    #   hail      = possible at <= -58 C, or after very fast growth; likely at <= -62 C with rapid growth or busy lightning
    #   upwind    = the same test 20 and 40 minutes up the steering wind -> a storm on its way
    # The picture is 10-25 min old, so this leads a fast-growing storm by less than it seems; it cannot see hail itself.
    SAT = None
    # thresholds: factory values, or what the training page has learned from the user's feedback (storm_train.py
    # writes storm_tuning.json; values are clamped to the same limits the trainer uses)
    OVC, HPC, HLC = -50, -58, -62
    OLI = 0.5            # satellite lightning value that counts as "overhead" on its own (trained from the lightning answers)
    try:
        _tn = json.load(open(os.path.join(BASE, "storm_tuning.json")))
        OVC = max(-56, min(-44, int(_tn.get("over_c", OVC))))
        HPC = max(-66, min(-52, int(_tn.get("hail_possible_c", HPC))))
        HLC = max(-74, min(-58, int(_tn.get("hail_likely_c", HLC))))
        OLI = max(0.40, min(0.65, float(_tn.get("over_li", OLI))))
    except Exception:
        pass
    try:
        saws = saws_cells(lat, lon, errs)
    except Exception as e:
        saws = None; errs.append("saws %s" % e)
    try:
        ct2 = cloud_tops(lat, lon, errs)
        if ct2:
            top2, t_sat2 = ct2
            sage = (now - t_sat2).total_seconds() / 60.0
            fe = int(t_sat2.timestamp())
            ser = [r for r in st.get("tops", []) if fe - r[0] <= 5400]
            if not ser or ser[-1][0] != fe:
                ser.append([fe, top2(lat, lon, 6), top2(lat, lon, 15), top2(lat, lon, 30)])
            st["tops"] = ser[-10:]
            t6, t15, t30 = ser[-1][1], ser[-1][2], ser[-1][3]
            # ---- developing-storm watch (user 2026-11-25: fast-growing cloud tops near Rustenburg, 90 km out, "will that
            # be noted?").  The cloud-top temperature is sampled on a grid out to ~115 km on every new picture.  A
            # grid point counts as a developing storm when it is cold (<= -45 C) and at least 20 C colder than
            # ANYTHING in its neighbourhood 15-45 min earlier - real growth, not an existing storm drifting in.
            # Information only: listed on the page and drawn on the map; no level change, no alerts, no sirens.
            try:
                GI, GLA, GLO = 7, 0.15, 0.165
                gkeys = [(i_, j_) for i_ in range(-GI, GI + 1) for j_ in range(-GI, GI + 1)]
                gpos = lambda i_, j_: (lat + i_ * GLA, lon + j_ * GLO)
                dg = [g_ for g_ in st.get("dgrid", []) if 0 <= fe - g_[0] <= 3600]
                if sage <= 40 and (not dg or dg[-1][0] != fe):
                    dg.append([fe, [top2(*gpos(i_, j_), 9) for (i_, j_) in gkeys]])
                st["dgrid"] = dg[-6:]
                dets = [x_ for x_ in st.get("dev", []) if time.time() - x_["ts"] <= 30 * 60]
                if dg and dg[-1][0] == fe and len(dg) >= 2 and st.get("dev_fe") != fe:
                    st["dev_fe"] = fe
                    cur_ = dict(zip(gkeys, dg[-1][1]))
                    prevs_ = [dict(zip(gkeys, g_[1])) for g_ in dg[:-1] if 15 * 60 <= fe - g_[0] <= 45 * 60]
                    flagged = []
                    for (i_, j_), v_ in cur_.items():
                        if v_ is None or v_ > -45 or not prevs_:
                            continue
                        nb_ = [p_.get((i_ + a_, j_ + b_)) for p_ in prevs_ for a_ in (-1, 0, 1) for b_ in (-1, 0, 1)]
                        nb_ = [x_ for x_ in nb_ if x_ is not None]
                        if len(nb_) >= 5 and min(nb_) - v_ >= 20:
                            flagged.append((v_, min(nb_) - v_, gpos(i_, j_)))
                    kxd = 111.32 * math.cos(math.radians(lat))
                    gd = lambda a_, b_: math.hypot((a_[0] - b_[0]) * 110.57, (a_[1] - b_[1]) * kxd)
                    for v_, dr_, pp_ in sorted(flagged):
                        if any(gd(pp_, x_["pos"]) <= 35 for x_ in dets if x_.get("fe") == fe):
                            continue                                   # part of a tower already taken this picture
                        dets = [x_ for x_ in dets if gd(pp_, x_["pos"]) > 35]      # newer sighting of the same tower replaces the old
                        dets.append({"ts": time.time(), "fe": fe, "pos": [round(pp_[0], 3), round(pp_[1], 3)], "top": v_, "drop": dr_})
                st["dev"] = dets[-8:]
                dev_out = []
                vel_ = L.get("vel_kmh")
                if not vel_ and L.get("steer_kmh") is not None and L.get("steer_heading") is not None:
                    vel_ = [L["steer_kmh"] * math.sin(math.radians(L["steer_heading"])), L["steer_kmh"] * math.cos(math.radians(L["steer_heading"]))]
                for x_ in st["dev"]:
                    age_h = (time.time() - x_["ts"]) / 3600.0 + sage / 60.0
                    pn_ = (x_["pos"][0] - lat) * 110.57; pe_ = (x_["pos"][1] - lon) * 111.32 * math.cos(math.radians(lat))
                    if vel_:
                        pe_ += vel_[0] * age_h; pn_ += vel_[1] * age_h          # where it should be by now
                    dk_ = math.hypot(pe_, pn_)
                    if dk_ < 12 or dk_ > 130:
                        continue                                       # on top of the place = the ordinary satellite watch
                    o_ = {"km": int(round(dk_)), "compass": COMPASS[int(((math.degrees(math.atan2(pe_, pn_)) + 360) % 360 + 11.25) // 22.5) % 16],
                          "top": x_["top"], "drop": int(x_["drop"]), "seen": datetime.fromtimestamp(x_["fe"], SAST).strftime("%H:%M"),
                          "pos": [round(lat + pn_ / 110.57, 3), round(lon + pe_ / (111.32 * math.cos(math.radians(lat))), 3)],
                          "toward": False, "cpa_km": None, "eta_min": None}
                    if vel_ and math.hypot(*vel_) >= 5:
                        # where it is expected to go in the next hour (2026-11-27, user: "i dont see any tracking direction
                        # with the dotted lines").  A developing storm has no track of its own yet, so this is the wind
                        # aloft carrying it - an estimate; the page draws it as a faint dotted line.
                        kx_ = 111.32 * math.cos(math.radians(lat))
                        o_["line"] = [[round(lat + (pn_ + vel_[1] * h_) / 110.57, 3), round(lon + (pe_ + vel_[0] * h_) / kx_, 3)] for h_ in (0, 0.5, 1.0)]
                        o_["kmh"] = int(round(math.hypot(*vel_)))
                        o_["to"] = COMPASS[int(((math.degrees(math.atan2(vel_[0], vel_[1])) + 360) % 360 + 11.25) // 22.5) % 16]
                        s2_ = vel_[0] ** 2 + vel_[1] ** 2
                        tc_ = -(pe_ * vel_[0] + pn_ * vel_[1]) / s2_
                        if tc_ > 0:
                            o_["cpa_km"] = int(round(math.hypot(pe_ + vel_[0] * tc_, pn_ + vel_[1] * tc_)))
                            o_["eta_min"] = int(round(tc_ * 60))
                            o_["toward"] = bool(o_["cpa_km"] <= 30 and tc_ <= 5)
                    dev_out.append(o_)
                dev_out.sort(key=lambda o_: (not o_["toward"], o_["km"]))
                L["dev"] = dev_out[:4]
            except Exception as e:
                errs.append("dev watch %s" % str(e)[:50])
            if sage <= 40 and t15 is not None:
                prev = [r[2] for r in ser[:-1] if fe - r[0] <= 35 * 60 and r[2] is not None]
                drop = (max(prev) - t15) if prev else 0
                # review 2026-11-26 (Westonaria 20:30 false "STORM IMMINENT", then "overhead" for 35 min with the nearest
                # lightning 39-45 km away): a cold cloud SHEET sliding in over the place also makes the top over it drop
                # fast.  Real growth = there was no equally cold cloud within 30 km half an hour ago.
                p30_ = [r[3] for r in ser[:-1] if fe - r[0] <= 35 * 60 and len(r) > 3 and r[3] is not None]
                slid = bool(p30_) and min(p30_) <= t15 + 6
                if drop >= 25 and t15 <= -38 and not slid:
                    st["sat_grow_ts"] = time.time()
                grew = time.time() - st.get("sat_grow_ts", 0) <= 45 * 60
                nowts_ = time.time()
                kx_ = 111.32 * math.cos(math.radians(lat))
                sk = [(nowts_ - ts_, (la - lat) * 110.57, (lo - lon) * kx_) for (ts_, la, lo) in (ws[0] if ws else []) if nowts_ - ts_ <= 900]
                n20 = sum(1 for a_, dn, de in sk if de * de + dn * dn <= 400)
                n8 = sum(1 for a_, dn, de in sk if a_ <= 600 and de * de + dn * dn <= 64)
                # second opinion on lightning: the satellite lightning imager's brightest pixel within 10 km (see li_check)
                _lic = st.get("lic") or {}
                li10 = (_lic.get("r") or {}).get("max10") if time.time() - _lic.get("ok", 0) <= 20 * 60 else None
                over = bool((t15 <= OVC and (n20 >= 1 or grew or (li10 or 0) >= 0.35)) or (drop >= 30 and t15 <= -38 and not slid))
                # the storm has moved off but its cold anvil cloud is still overhead (user 2026-11-25 19:35: "stopped raining,
                # no more thunder" while this still said Overhead for 15+ min): no strikes within 20 km, nothing on the
                # lightning imager within 10 km and the cloud is not cooling = not over you any more, no hold
                quiet = n20 == 0 and li10 is not None and li10 < 0.2 and drop < 10
                # steadiness (first live hour, 2026-11-25: overhead dropped out for one reading and was announced again;
                # hail went likely / possible / low / likely within 40 min): "over" holds 15 min while the cloud stays deep
                if quiet:
                    over = False
                    st.pop("sat_over_ts", None)
                elif over:
                    st["sat_over_ts"] = time.time()
                elif t15 <= OVC and time.time() - st.get("sat_over_ts", 0) <= 15 * 60:
                    over = True
                sh, why = "low", ""
                # "likely" tightened 2026-11-25 (user feedback on the 06:20-07:10 round: home was told "likely" twice at
                # -62..-67 C with 6-15 strikes and got no hail; Midrand at -59..-62 C got light hail = "possible" was right).
                # The damaging storm had rapid growth, so that is now required; lightning count alone only at <= -70 C.
                if over and ((t15 <= HLC and grew) or (t15 <= HLC - 8 and n20 >= 10)):
                    sh = "likely"
                    why = "storm cloud over you is %d C at the top and %s" % (t15, "grew very fast" if grew else "has busy lightning")
                elif over and (t15 <= HPC or drop >= 35 or (grew and t15 <= OVC)):
                    sh = "possible"
                    why = ("storm cloud over you is growing very fast (top now %d C)" % t15) if (grew or drop >= 35) else "very tall storm cloud over you (top %d C)" % t15
                # hail from the satellite only steps DOWN after 20 min without the higher reading
                hk = {"low": 0, "possible": 1, "likely": 2}
                hh0 = st.get("sat_hail") or ["low", 0, ""]
                if hk[sh] >= hk[hh0[0]]:
                    st["sat_hail"] = [sh, time.time(), why]
                elif over and time.time() - hh0[1] <= 20 * 60:
                    sh, why = hh0[0], hh0[2]
                else:
                    st["sat_hail"] = [sh, time.time(), why]
                SAT = {"time": t_sat2.astimezone(SAST).strftime("%H:%M"), "age_min": int(round(sage)), "t6": t6, "t15": t15, "t30": t30,
                       "drop": drop, "grew": bool(grew), "slid": bool(slid), "n20": n20, "n8": n8, "over": over, "hail": sh, "why": why, "eta": None}
                # ---- upwind: what is coming down the steering wind ----
                vv = L.get("vel_kmh")
                if not vv and L.get("steer_kmh"):
                    vv = [L["steer_kmh"] * math.sin(math.radians(L["steer_heading"])), L["steer_kmh"] * math.cos(math.radians(L["steer_heading"]))]
                if vv and math.hypot(vv[0], vv[1]) >= 8 and not over:
                    for tm in (20, 40):
                        hh_ = (tm + sage) / 60.0
                        ut = top2(lat - vv[1] * hh_ / 110.57, lon - vv[0] * hh_ / kx_, 12)
                        ce_, cn_ = -vv[0] * tm / 60.0, -vv[1] * tm / 60.0          # where that cloud is now
                        un = sum(1 for a_, dn, de in sk if a_ <= 600 and (de - ce_) ** 2 + (dn - cn_) ** 2 <= 225)
                        if ut is not None and ut <= -58 and un >= 2:
                            SAT.update(eta=tm, up_top=ut, up_n=un, up_km=round(math.hypot(ce_, cn_)),
                                       up_dir=COMPASS[int(((math.degrees(math.atan2(ce_, cn_)) + 360) % 360 + 11.25) // 22.5) % 16])
                            break
                L["sat"] = SAT
    except Exception as e:
        errs.append("satwatch %s" % str(e)[:60])

    # ---------- threat ----------
    nk = L.get("nearest_km")
    closing = L.get("closing_kmh", 0) or 0
    eta = L.get("eta_min")
    hist = [h["km"] for h in L.get("history", []) if h["km"] is not None]
    trend_closing = len(hist) >= 3 and hist[-1] < hist[0] - 3
    approaching = closing >= 8 or trend_closing
    gust = W.get("gust_max_3h") or 0
    hail = W.get("hail", "low")
    # ---------- threat level and "severe" - judged ONLY on storms of concern (reworked 2026-11-17) ----------
    # Before this, strong lightning anywhere within 50 km made a storm "intense"/"severe" even when that
    # lightning belonged to a cell that had passed or was never coming here.
    tracked = L.get("tracked") or []
    _now_trk = any(c["kind"] == "now" for c in tracked)
    overhead_now = _now_trk                           # (lightning within 5 km is added below, once it is backed)
    # ---- satellite and SA Weather Service radar cells can now raise the threat on their own (2026-11-25) ----
    HRK = {"low": 0, "possible": 1, "likely": 2}
    sat_over = bool(SAT and SAT.get("over"))
    # review 2026-12-03 (21:51 "Storm overhead" siren with the lightning 17 km north; level 4 held 20:10-20:45 and
    # 22:35-22:50 on cold cloud alone): OVERHEAD needs strong lightning within 8 km in the last 15 minutes.  A deep
    # cloud over the place without it is "storm cloud overhead" in words only - no level 4, no siren.
    _lic8 = st.get("lic") or {}
    # 2026-12-04 (16:11 "Storm overhead" + siren + "expect heavy rain": satellite value 0.37 carried along the wind, no
    # ground strike within 20 km, 0 mm at the station; the user saw light rain and no lightning.  Same at 15:15-15:31.)
    # A weak satellite reading (0.35+) within 8 km now needs backing: 2+ ground strikes within 20 km, or rain falling at
    # the house's own station.  On its own the satellite value must reach OLI (0.5, trained).  Replayed on the logs of
    # 25 Nov, 28 Nov, 2 Dec and 4 Dec: every overhead reading with rain or a strike within 8 km was kept.
    _px8 = time.time() - st.get("px8_ts", 0) <= 150
    _li8 = max(L.get("max_int_10") or 0, ((_lic8.get("r") or {}).get("max10") or 0) if time.time() - _lic8.get("ok", 0) <= 20 * 60 else 0)
    _r10 = (OWN.get("rain_10") or 0) if (IS_HOME and OWN) else 0
    L["px8"] = bool(_px8); L["r10"] = _r10
    if (SAT and (SAT.get("n8") or 0) >= 2) or _li8 >= OLI or (_px8 and ((SAT and (SAT.get("n20") or 0) >= 2) or _r10 > 0)):
        st["lit8_ts"] = time.time()
    lit8 = time.time() - st.get("lit8_ts", 0) <= 15 * 60
    L["lit8"] = bool(lit8)
    # ===== DRAFT R: ground-quiet (see the switch notes at the top) =====
    _rq = False
    _n_ws = ws                                    # DRAFT N: the ground strikes (the name ws is used again further down)
    if DRAFT & R_SW:
        _rnow = time.time(); _rkx = 111.32 * math.cos(math.radians(lat))
        _rg = dict(st.get("r_gs") or {})
        if ws:
            _rd = [(q_[0], math.hypot((q_[1] - lat) * 110.57, (q_[2] - lon) * _rkx)) for q_ in ws[0] if abs(q_[1] - lat) < 0.3 and q_[0] <= _rnow]
            for _k in sorted(set(R_KMS) | {int(R_KM)}):
                _c = [t_ for t_, d_ in _rd if d_ <= _k]
                if _c:
                    _o = _rg.get(str(_k)); _n = len(_c)
                    if _o and max(_c) - _o[0] <= 6000: _n = max(_n, _o[1])      # the busiest 100 minutes of this storm
                    _rg[str(_k)] = [int(max(_c)), _n]                           # [time of the last strike within _k km, count]
        _rg = {k_: v_ for k_, v_ in _rg.items() if _rnow - v_[0] <= 6 * 3600}
        st["r_gs"] = _rg
        _r_inb = bool(any((c_.get("kind") == "hit" or (c_.get("kind") == "near" and (c_["cpa_km"] if c_.get("cpa_km") is not None else 99) <= 8))
                          and c_.get("eta_min") is not None and not c_.get("stalled") for c_ in tracked) or (SAT and SAT.get("eta") is not None))
        _r_rad = bool(saws and not saws.get("stale") and (saws.get("over_now") or saws.get("hit30")))
        _r_stn = bool(IS_HOME and OWN and (OWN.get("rain_10") or 0) >= R_RAIN)
        _r_feed = bool(ws) and not L.get("stale")
        def _r_q(km_, mn_, li_, rad_, inb_):
            g_ = _rg.get(str(int(km_)))
            if not (_r_feed and g_ and g_[1] >= R_N and ws[2] <= _rnow - mn_ * 60 and _rnow - g_[0] >= mn_ * 60): return False
            return not ((inb_ and _r_inb) or (rad_ and _r_rad) or _li8 >= li_ or _r_stn)
        _rq = _r_q(R_KM, R_MIN, R_LI, R_RADAR, R_INB)
        # something for the switches to act on: the 8-km hold, a storm listed as over the place, the satellite's "over", backup on
        _r_has = bool(lit8 or _now_trk or (SAT and SAT.get("over")) or st.get("rec") or L.get("over_home"))
        if _rg:
            _rl = {"q": [n_ for n_, c_ in R_CFGS.items() if _r_q(*c_)], "rq": int(_rq),
                   "gs": {k_: [int((_rnow - v_[0]) / 60), v_[1]] for k_, v_ in _rg.items()}, "inb": int(_r_inb), "rad": int(_r_rad),
                   "li8": round(_li8, 2), "stn": int(_r_stn), "feed": int(_r_feed), "has": int(_r_has), "lit8": int(bool(lit8)), "now": int(bool(_now_trk)),
                   "sat": int(bool(SAT and SAT.get("over")))}
            R_LOG.append(_rl)
            if _r_has: DRAFT_BITE.update("Q@" + n_ for n_ in _rl["q"])
        if _rq and "R1" in DRAFT:
            lit8 = False; overhead_now = False          # R1: no backed lightning within 8 km, nothing "over you now" on satellite evidence
            L["r_quiet"] = "R1"
    # second audit 2026-12-04: lightning within 5 km gave "Overhead" without the backing test above (a weak satellite
    # value carried along the wind counts as "within 5 km" too).  It now needs the same backing, or one ground strike
    # within 8 km.
    if L.get("active_5", 0) > 0:
        if lit8 or (SAT and (SAT.get("n8") or 0) >= 1):
            overhead_now = True
        else:
            L["active_5_unbacked"] = L["active_5"]
            L["active_5"] = 0
    sat_cloud = bool(sat_over and not lit8)          # deep storm cloud overhead, lightning not on top of the place
    if sat_cloud:
        sat_over = False
        L["sat_cloud_only"] = True
    soft_eta = None
    if SAT and HRK[SAT["hail"]] > HRK[hail]:
        hail = W["hail"] = SAT["hail"]
        W["hail_why"] = SAT["why"]
    if sat_over:
        overhead_now = True
        L["over_home"] = True
        if not L.get("active_5"):
            L["track"] = ("Satellite: storm cloud over you, top %d C%s" % (
                SAT["t15"], (", was %d C half an hour ago - growing very fast" % (SAT["t15"] + SAT["drop"])) if SAT["drop"] >= 25 else
                " and growing fast" if SAT["grew"] else ""))
    # review 2026-11-26 (Home got two false SEVERE warnings at 20:43/20:59 for a dying storm "passing 10-15 km away in
    # 59 / 34 min"; nothing strong came within 22 km; and a single storm cannot be placed more than an hour ahead):
    #  - a near miss more than 60 min away is shown on the map but is not a storm of concern
    #  - a near miss only counts towards SEVERE when it passes within 8 km inside 30 min
    _nm = lambda c_: c_.get("kind") == "near"
    _eta = lambda c_: c_["eta_min"] if c_.get("eta_min") is not None else 999
    _cpa = lambda c_: c_["cpa_km"] if c_.get("cpa_km") is not None else 99
    tracked_all = tracked
    # alerts audit 2026-12-04 (R6): a near miss hovering round 60 min out (44 / 74 / 70 / 57 min) flipped the level
    # Watch <-> Approaching 9 times in 70 min.  Once a storm has been announced the line is 90 min.
    _nm_max = 90 if st.get("ann_level", 0) >= 2 else 60
    tracked = [c_ for c_ in tracked_all if not (_nm(c_) and _eta(c_) > _nm_max and not c_.get("stalled"))]
    _h_held = []                                                                          # DRAFT H
    if DRAFT & (H_SW | {"SR"}):
        _h_ann = st.get("ann_level", 0) >= 2
        for _hm in ("H1", "H2", "H3", "H4"):
            _hf = [c_ for c_ in tracked if _h_far(c_, _hm, _h_ann)]
            if _hf: DRAFT_BITE.add(_hm)
            if _hf and _hm in DRAFT:
                _h_held = _hf; tracked = [c_ for c_ in tracked if not _h_far(c_, _hm, _h_ann)]
                break
    if _rq and "R1" in DRAFT:                         # DRAFT R1
        tracked = [c_ for c_ in tracked if c_.get("kind") != "now"]
        L["over_home"] = False; L.pop("over_eta_min", None)
    real_threat = overhead_now or any(((not _nm(c_)) or (_cpa(c_) <= 8 and _eta(c_) <= 30)) and not c_.get("stalled") for c_ in tracked)
    concern = bool(tracked) or overhead_now
    # review 2026-12-03: the Weather Service cells are RADAR cells - plain rain counts too.  On their own they raised
    # "Storm approaching" / "STORM IMMINENT" with the nearest lightning 40-236 km away (23:31, 23:41, 05:11, 05:41).
    # They now only count when there is lightning within 30 km as well; otherwise they stay an information line.
    saws_hit = bool(saws and not saws.get("stale") and (saws.get("over_now") or saws.get("hit30")) and nk is not None and nk <= 30)
    # DRAFT D3: "lightning within 30 km" took the nearest pixel of ANY brightness from 0.2 (a faint satellite glow).  It
    # now needs real lightning within 30 km: a ground strike of the last 15 min, or 2+ pixels of 0.35 or more in the
    # picture (0.35 and "2 or more" = what the audit's scorer calls strong satellite lightning).
    if saws_hit and ("D3" in DRAFT or "S" in DRAFT):
        _kx3 = 111.32 * math.cos(math.radians(lat))
        _real30 = (any(q_[0] <= 15 * 60 and math.hypot((q_[1] - lat) * 110.57, (q_[2] - lon) * _kx3) <= 30 for q_ in (L.get("strikes") or []))
                   or sum(1 for q_ in (L.get("cells") or []) if q_[2] >= 0.35 and math.hypot((q_[0] - lat) * 110.57, (q_[1] - lon) * _kx3) <= 30) >= 2)
        if not _real30:
            if "D3" in DRAFT: saws_hit = False
            else: DRAFT_BITE.add("D3")
    # 2026-12-04 (user 16:49: "the dashboard still shows approaching but nothing is approaching" - level 2 was held for
    # 75 min after the storm by a radar RAIN cell over the house while the only lightning, 11-17 km east, was leaving and
    # the cloud top had warmed to -30 C).  A radar cell alone is no longer a storm of concern when the lightning is
    # moving away (the same test that prints "(moving away)"), or when the cloud over the place is no storm cloud.
    # replay 2026-12-04 (recheck/replay2): either test alone cancelled real warnings (Westonaria 11:35 siren: radar
    # expected the storm in 30 min while the sky overhead was still clear; Midrand 15:45: lightning leaving north while a
    # radar cell came over).  Now BOTH: no storm cloud over the place AND (the cell is over the place now or the
    # lightning is moving away).
    if saws_hit and (SAT and SAT.get("t15") is not None and SAT["t15"] > -45) and (saws.get("over_now") or (closing < 0 and nk > 10)):
        saws_hit = False
        L["radar_rain_only"] = True
    if not concern and SAT and SAT.get("eta") is not None:
        soft_eta = SAT["eta"]
        L["track"] = "Satellite: tall storm cloud (top %d C) with lightning %d km %s, on the wind towards you, about %d min away" % (
            SAT["up_top"], SAT["up_km"], SAT["up_dir"], SAT["eta"])
    elif not concern and saws_hit:
        # alerts audit 2026-12-04 (R4): "STORM IMMINENT, over your home now" at 01:35 and 08:47 with lightning 22-28 km
        # away and 0.0-0.2 mm of rain.  A radar cell alone counts down to 30 min at most; "now" needs lightning within 10 km.
        soft_eta = 0 if (saws.get("over_now") and nk is not None and nk <= 10) else 30
        L["track"] = ("Weather Service radar: a storm cell is over you now" if saws.get("over_now") else
                      "Weather Service radar: a storm cell is forecast over you within 30 min")
    soft = soft_eta is not None
    if soft:
        concern = True
    cloud_near = bool(sat_cloud and nk is not None and nk <= 20)     # deep cloud overhead with lightning close by: a storm of concern
    if cloud_near and _rq and "R3" in DRAFT:          # DRAFT R3
        cloud_near = False
        L["r_quiet"] = (L.get("r_quiet") or "") + "R3"
    if cloud_near:
        concern = True
        if not tracked and not soft:
            L["track"] = "Storm cloud overhead (top %d C), nearest lightning %d km %s" % (SAT["t15"], int(nk + 0.5), L.get("compass", ""))
    cell_km = min([c["km"] for c in tracked] + ([0] if overhead_now else []) + ([nk if nk is not None else 20] if (soft or cloud_near) else [])) if concern else None
    cell_eta = min([c["eta_min"] for c in tracked if c.get("eta_min") is not None and not c.get("stalled")] + ([0] if overhead_now else []) + ([soft_eta] if soft else []) or [None]) if concern else None
    cell_max = max([c["max"] for c in tracked] + [L.get("max_int_10", 0) if overhead_now else 0]) if concern else 0
    intense = cell_max >= 0.55                      # strong lightning in a cell that is heading for / over home
    if sat_over and SAT["t15"] <= HLC:
        intense = True                              # a very tall storm top overhead counts as a strong storm
    level = 0
    if (nk is not None and nk <= 75) or W.get("thunder_forecast") or any(d_.get("toward") for d_ in (L.get("dev") or [])):
        level = 1                                   # Watch: lightning in the region or thunder in the forecast
    big = False
    if concern:
        level = 2                                   # Approaching: a storm of concern exists
        # SEVERE = a storm of concern that is strong (intense lightning, or gusts 50+ km/h, or hail likely)
        # AND close (within 40 km, or due within 45 min)
        # review 2026-12-03: "within 40 km" alone made a storm severe (sirens 85-125 min before it arrived, and a
        # SEVERE warning for a storm that passed 11-17 km north).  Severe now needs the storm within 40 km AND due within 45 min, or overhead.
        soon = bool(overhead_now or any(c_.get("eta_min") is not None and c_["eta_min"] <= 45 and c_["km"] <= 40 and not c_.get("stalled") for c_ in tracked)
                    or (soft and soft_eta <= 45 and cell_km <= 40))
        big = bool((intense or gust >= 50 or hail == "likely") and soon)
        soft_sat = bool(soft and SAT and SAT.get("eta") is not None)      # radar cells alone never make a storm severe (2026-12-03)
        if (real_threat or soft_sat) and (big or (cell_km <= 25 and soon and (intense or gust >= 50 or hail != "low"))):
            level = 3
        # DRAFT D4 (a): SEVERE (level 3) is held back while every storm that makes it "due within 45 min" is beyond
        # D4_KM (live: within 40 km).  The backup decision (`big`) is left alone.
        if level == 3 and ("D4" in DRAFT or "S" in DRAFT) and not overhead_now and tracked and not any(
                c_.get("eta_min") is not None and c_["eta_min"] <= 45 and c_["km"] <= min(40, D4_KM) and not c_.get("stalled") for c_ in tracked):
            if "D4" in DRAFT: level = 2
            else: DRAFT_BITE.add("D4")
        if overhead_now:
            level = 4                               # Overhead: active lightning within 5 km
    # ---- no storm of concern = back to normal operation after a short cooldown (user rule 2026-11-17) ----
    if concern:
        st["concern_ts"] = time.time()
    elif not L.get("stale") and nk is not None:
        faint = nk <= 30
        L["track"] = ("Only faint, scattered lightning near you - no organised storm cell is heading for your home."
                      if faint else "No storm cell is heading for your home.")
        L["over_home"] = False
        for k_ in ("over_eta_min", "over_until_min", "eta_min", "track_line", "cpa_km", "closing_kmh"):
            L.pop(k_, None)
        eta = None
        approaching = False
    cooldown_left = max(0, COOLDOWN_MIN - (time.time() - st.get("concern_ts", 0)) / 60.0)
    score = 0
    if nk is not None:
        score += max(0, 45 * (1 - nk / 150.0))
        score += 15 if approaching else 0
    score += min(20, L.get("max_int_50", 0) * 20 + L.get("area_50_km2", 0) / 100.0)
    score += min(12, max(0, gust - 30) * 0.4) + (8 if hail == "likely" else 4 if hail == "possible" else 0)
    score = int(min(100, score))
    if not concern:
        score = min(score, 25)
    # the Intensity rating covers lightning within 20 km of home (user 2026-11-17; was 50 km).  The severe /
    # backup decision still looks at the wider 50 km picture via `intense`.
    intensity_txt = ("extreme" if L.get("max_int_20", 0) >= 0.8 else
                     "intense" if (L.get("max_int_20", 0) >= 0.55 or L.get("px_20a", 0) >= 60) else
                     "moderate" if L.get("px_20a", 0) >= 8 else "weak" if L.get("px_20", 0) > 0 else "none")
    # the satellite lightning imager may only RAISE this (see li_check): same cut-offs, read on its own picture
    if L.get("source") == "windy":
        try:
            _li = li_check(st, lat, lon, now, errs)
        except Exception as e:
            _li = None; errs.append("li check %s" % str(e)[:40])
        if _li:
            _li_txt = ("extreme" if _li["max20"] >= 0.8 else "intense" if (_li["max20"] >= 0.55 or _li["act20"] >= 60) else
                       "moderate" if _li["act20"] >= 8 else "weak" if _li["px20"] > 0 else "none")
            _rk = ["none", "weak", "moderate", "intense", "extreme"]
            _li["word"] = _li_txt
            _li["raised"] = _rk.index(_li_txt) > _rk.index(intensity_txt)
            L["li"] = _li
            if _li["raised"]:
                intensity_txt = _li_txt

    # ---------- backup-power decision ----------
    B = {"soc": soc, "usable_kwh": usable, "solar_left_kwh": solar, "load_w": load, "overnight_kwh": overnight}
    hrs_to_17 = max(0.0, 17 - (local.hour + local.minute / 60.0))
    derate = 0.4 if level >= 2 else 0.7 if level == 1 else 1.0
    if None not in (usable, solar, load, overnight):
        cap = BATT_KWH * (100 - FLOOR_PCT) / 100.0
        solar_exp = solar * derate
        day_load = max(load, 500) / 1000.0 * hrs_to_17
        at_dusk = max(0.0, min(cap, usable + solar_exp - day_load))
        margin = at_dusk - overnight
        B.update(solar_derate=derate, solar_expected_kwh=round(solar_exp, 1), day_load_kwh=round(day_load, 1),
                 battery_at_dusk_kwh=round(at_dusk, 1), margin_kwh=round(margin, 1),
                 energy_short=margin < RESERVE_KWH)
    else:
        B.update(energy_short=True, margin_kwh=None)
    if big:
        st["severe_ts"] = time.time()
    severe_now = big
    B["storm_severe"] = bool(severe_now)
    # late in the day the sun cannot refill what a storm outage costs: a severe storm from 15:00 on
    # always gets backup, whatever the energy sums say
    late_day = local.hour >= LATE_HOUR
    B["late_day"] = late_day
    trigger = severe_now and (B["energy_short"] or late_day)
    # once engaged, stay on until the storm has passed: no cell of concern left and the cooldown has run out
    held = bool(st.get("rec")) and (concern or cooldown_left > 0 or
                                    (L.get("stale") and W.get("thunder_forecast")))
    # DRAFT R2: ground-quiet and nothing left but satellite-over-you evidence = no backup recommendation
    _r2 = bool(_rq and "R2" in DRAFT and not soft and not any(c_.get("kind") != "now" for c_ in tracked))
    if _r2:
        trigger = False; held = False
    B["recommended"] = bool(trigger or held)
    if B["recommended"] and not concern and cooldown_left > 0:
        B["cooldown_min"] = math.ceil(cooldown_left)
    if B["recommended"]:
        if severe_now and B["energy_short"]:
            B["reason"] = ("Severe storm nearby and battery plus storm-reduced solar leaves only %s kWh spare by sunrise "
                           "(want %.1f) - hold the battery full on Eskom until the storm has passed." % (B.get("margin_kwh"), RESERVE_KWH))
        elif severe_now:
            B["reason"] = ("Severe storm late in the day - no sun left to recover, so backup stays on with Eskom "
                           "until the storm has passed.")
        elif concern:
            B["reason"] = "Storm has eased but is still tracking over you - backup stays on until it has passed."
        else:
            B["reason"] = "Storm has passed - back to normal mode in about %d min." % max(1, math.ceil(cooldown_left))
    elif severe_now:
        B["reason"] = "Severe storm, but battery and remaining solar cover tonight with %s kWh spare - no backup needed." % B.get("margin_kwh")
    elif level >= 1:
        B["reason"] = ("No storm is tracking towards your home." if not concern else
                       "Storm not severe enough to act (needs strong lightning, gusts 50+ km/h or hail within 40 km).")
    else:
        B["reason"] = "No storm threat - normal operation."
    if _r2:
        B["r_released"] = True
        B["reason"] = ("No ground lightning within %d km for %d minutes and nothing heading in - backup not needed "
                       "(storm cloud may still be overhead)." % (R_KM, R_MIN))
    st["rec"] = B["recommended"]

    # ---------- alert state machine ----------
    def band(km):
        if km is None: return 9
        return 0 if km <= 5 else 1 if km <= 15 else 2 if km <= 30 else 3 if km <= 50 else 4 if km <= 100 else 5
    prev_level, prev_band = st.get("level", 0), st.get("band", 9)
    prev_hail = st.get("hail", "low")
    # review 2026-12-03: the level dipped and came back all evening and every return was announced again ("Storm
    # approaching" four times in 90 min).  A level is announced once per storm: the announced level only steps down
    # after the real level has been lower for 30 minutes, or at the all-clear.
    ann_prev = st.get("ann_level", prev_level)
    # alerts audit 2026-12-04 (R7): a storm of concern that shows on ONE run only (2 min) is not announced yet; level 3
    # and 4 are never held back.  (R3) the same run counter guards the all-clear timer further down.
    st["lv2_runs"] = (st.get("lv2_runs", 0) + 1) if level >= 2 else 0
    # replay 2026-12-04 (second audit): "two runs in a row" cost 34 min of notice at Home and 20 at Midrand on 4 Dec (the
    # storm showed on single runs at 12:13, 12:23, 12:27, 12:43) and removed only 1-2 blips in ten days.  Now: a tracked
    # storm on course for the place is announced at once; anything else (near miss, radar, cloud) needs 2 of the last 6 runs.
    st["lv2_hist"] = (st.get("lv2_hist") or [])[-5:] + [1 if level >= 2 else 0]
    _real_trk = any(c_.get("kind") in ("now", "hit") and not c_.get("stalled") for c_ in tracked)
    debounce = bool(level == 2 and ann_prev < 2 and not _real_trk and sum(st["lv2_hist"]) < 2)
    if debounce:
        pass
    elif level >= ann_prev:
        st["ann_level"] = level; st["ann_ts"] = time.time()
    elif time.time() - st.get("ann_ts", 0) > 30 * 60:
        st["ann_level"] = level; st["ann_ts"] = time.time()
        if level < 2:
            st.pop("ann_over", None)
            st["cd_fired"] = 99          # a later storm gets its own countdown (Westonaria 2 Dec: second storm 70 min after the first)
            if "D2" in DRAFT or "S" in DRAFT: st.pop("d2_told", None)      # DRAFT D2: a new storm period starts where the countdown is released
    # What the messages talk about: the most urgent storm cell of concern - NOT the nearest faint flash
    # (2026-11-17: "Lightning 5 km NW ... arriving now" was shown while the only real cell was 79 km away).
    prim = tracked[0] if tracked else None
    if prim and not overhead_now:
        s_km, s_dir, s_noun = prim["km"], prim["compass"], "%s storm cell" % prim["strength"].capitalize()
        L["track"] = "Cell %s: %s" % (prim["id"], prim["verdict"])
    else:
        s_km, s_dir, s_noun = nk, L.get("compass", ""), ("Storm cell" if L.get("source") == "rdt" else "Lightning")
    L["overhead_now"] = bool(overhead_now)
    L["primary"] = None if not prim else {k_: prim.get(k_) for k_ in ("id", "kind", "km", "compass", "strength", "eta_min", "cpa_km", "verdict")}
    cb = band(s_km)
    if sat_over:
        cb = 0                    # the storm cloud is overhead: the distance to the nearest flash must not re-trigger "closer" alerts
        if s_km is not None and s_km > 8:
            s_noun = "Storm cloud overhead, nearest lightning"
    where = ("%d km %s" % (int(s_km + 0.5), s_dir)) if s_km is not None else "no lightning in range"
    move = ""
    if L.get("speed_kmh") and s_km is not None:           # 2026-11-26: no "moving NE at 6 km/h" when there is no lightning to move
        move = ", moving %s at %s km/h" % (L["heading_compass"], L["speed_kmh"])
        if prim and not overhead_now: pass
        elif overhead_now and not s_noun.startswith("Storm cloud overhead"): move += ", over your home now"
        elif eta is not None: move += (", ETA ~%s min" % eta) if eta >= 2 else ", arriving now"
        elif closing < 0 and nk is not None and nk > 10: move += " (moving away)"
    hail_s = {"likely": "HAIL IS LIKELY", "possible": "Hail is possible", "low": "No hail expected"}[hail]
    hail_s += (" (%s)." % W["hail_why"]) if hail != "low" and W.get("hail_why") else "."
    # ---- what to expect, in plain words (user 2026-11-17: notifications must be descriptive) ----
    top = (L.get("tracked") or [None])[0]
    lt_rank = {"extreme": 4, "intense": 3, "moderate": 2, "weak": 1, "none": 0}[intensity_txt]
    if top:
        lt_rank = max(lt_rank, {"strong": 3, "moderate": 2, "weak": 1}[top["strength"]])
    lightning_txt = ["no lightning nearby", "occasional lightning", "regular lightning", "frequent lightning",
                     "very frequent lightning"][lt_rank]
    rain_h = max([hh["rain"] or 0 for hh in W.get("hourly", []) if 0 <= hh["rel"] <= 2] + [(W.get("rain") or 0) * 4])
    code_now = W.get("code")
    # the forecast model under-reads rain inside thunderstorm cells, so a strong cell heading in counts as heavy
    rain_txt = ("heavy rain" if rain_h >= 10 or code_now in (65, 82, 99) or (top and top["strength"] == "strong") else
                "moderate rain" if rain_h >= 2.5 or code_now in (63, 81, 95, 96) or (top and top["strength"] == "moderate") else
                "light rain" if rain_h > 0.2 or code_now in (51, 53, 55, 61, 80) else "little or no rain")
    if SAT and (sat_over or soft_eta is not None):                     # deep storm cloud = real rain, whatever the forecast model says
        _t = SAT["t15"] if sat_over else SAT.get("up_top", 0)
        rain_txt = "heavy rain" if _t <= OVC else "moderate rain" if rain_txt in ("little or no rain", "light rain") else rain_txt
    elif soft and rain_txt in ("little or no rain", "light rain"):
        rain_txt = "moderate rain"
    # measured rain at the nearest station beats the forecast model (user 2026-11-25: "bucketing down" while the
    # model said 0.1 mm).  It only ever raises the wording.
    try:
        _stn = nearby_stations(st, lat, lon, errs) or {}
    except Exception:
        _stn = {}
    if _stn.get("rain_mm") is not None:
        _rate = _stn["rain_mm"] / max(1.0, float(_stn.get("rain_hours") or 1))
        _rise = _stn.get("rain_rise") or 0
        _m = "heavy rain" if (_rate >= 6 or _rise >= 1.5) else "moderate rain" if (_rate >= 2 or _rise >= 0.5) else "light rain" if _rate > 0.2 else None
        _rk = ["little or no rain", "light rain", "moderate rain", "heavy rain"]
        if _m and _rk.index(_m) > _rk.index(rain_txt):
            rain_txt = _m
        W["rain_meas"] = {"mm": _stn["rain_mm"], "hours": _stn.get("rain_hours") or 1, "km": _stn.get("rain_km"), "name": _stn.get("rain_name"),
                          "age": _stn.get("rain_age"), "rise": _stn.get("rain_rise"), "word": _m or "little or no rain",
                          "day": _stn.get("rain_day"), "day_since": _stn.get("rain_day_since")}
    # review 2026-12-03: every alert said "heavy rain" for a storm that gave 9 mm in three hours.  Once it is raining at
    # the house the wording comes from the house's own station (same cut-offs as the storm training).
    if IS_HOME and OWN and (OWN.get("rain_10") or 0) > 0:
        _r10, _r60 = OWN["rain_10"], OWN.get("rain_60") or 0
        rain_txt = "heavy rain" if (_r10 >= 4 or _r60 >= 10) else "moderate rain" if (_r10 >= 1.0 or _r60 >= 2.5) else "light rain"
        W["rain_src"] = "your weather station"
    W["rain_txt"] = rain_txt
    own_pressure(W, hrs, st)                               # (only acts if the hourly forecast was missing above)
    if OWN_ERR:
        errs.append("own station %s" % OWN_ERR)
    # second audit 2026-12-04: "(gusts to 50 km/h)" read as a measurement while the station showed 12-14 km/h - the figure
    # is the FORECAST maximum of the next 3 hours.  It is now called that, with the station's own reading beside it at
    # home; a measured gust above the forecast sets the wind wording.
    _gm = OWN.get("gust") if (IS_HOME and OWN) else None
    _gw = max(gust, _gm or 0)
    wind_word = "damaging winds" if _gw >= 70 else "strong winds" if _gw >= 50 else "gusty winds" if _gw >= 35 else "light winds"
    expect = "Expect %s, %s, %s and %s (forecast gusts up to %d km/h in the next 3 hours%s)." % (
        lightning_txt, rain_txt, {"likely": "HAIL LIKELY", "possible": "hail possible", "low": "no hail"}[hail], wind_word, round(gust),
        ("; your weather station measured %d km/h in the last 10 minutes" % round(_gm)) if _gm is not None else "")
    expect_say = "expect %s, %s, %s and %s" % (
        lightning_txt, rain_txt, {"likely": "likely hail", "possible": "possible hail", "low": "no hail"}[hail], wind_word)
    hail_reason = (" Hail risk: %s." % W["hail_why"]) if hail != "low" and W.get("hail_why") else ""
    extra = "%s%s%s" % ((L["track"] + ". ") if L.get("track") else "", expect, hail_reason)
    # snapshot, so the quiet-period gate below can take an announcement back
    _AK = ("alert_seq", "alert_title", "alert_msg", "alert_time", "alert_siren", "alert_hail_siren", "alert_tone", "alert_critical")
    _CK = ("cd_seq", "cd_title", "cd_msg", "cd_stage", "cd_siren", "cd_hail_siren", "cd_critical")
    _pre = {k_: st.get(k_) for k_ in _AK + _CK}
    _pre_snap = dict(st["warn_snap"]) if st.get("warn_snap") else None
    _pre_snap2 = dict(st["d2_snap"]) if st.get("d2_snap") else None      # DRAFT D2 (shadow copy) / what has been told so far
    _pre_told = dict(st["d2_told"]) if st.get("d2_told") else None
    # replay 2026-12-04 (Home 2 Dec: a second storm at 22:15 got 30 min less notice - "heading for your home" fires once
    # per storm period).  Once the announced storm HAS been over the place (backed lightning within 8 km after the
    # announcement) and that lightning has been gone for 30 min, the next storm gets its own announcement and countdown.
    if st.get("ann_over"):
        st.setdefault("ann_over_ts", time.time())
        # (replay4: released on time alone, the radar cell trailing the storm started a fresh countdown - 4 false sirens.
        #  The release now also needs a tracked storm on its way.)
        _onway = any((c_.get("kind") in ("hit", "now") or (c_.get("kind") == "near" and (c_.get("cpa_km") if c_.get("cpa_km") is not None else 99) <= 8))
                     and c_.get("eta_min") is not None and not c_.get("stalled")
                     # replay5: the 3 unwanted Home 4 Dec sirens (15:30, 16:10, 16:20) all came from a release on a patch
                     # the lightning-edge rule took up beside the departing storm; both real second storms were on the
                     # movement tracking.  (Evidence is thin: 4 releases in 9 runs.)
                     and not c_.get("fromEdge")
                     # DRAFT P (= the parked draft of 2026-12-10): the release also needs that storm inside the 30-minute stage
                     and ("P" not in DRAFT or c_["eta_min"] <= 32) for c_ in tracked)
        if DRAFT & R_PSW and not overhead_now and st.get("lit8_ts", 0) > st["ann_over_ts"] and time.time() - st.get("lit8_ts", 0) > 30 * 60:
            # note for the replay tool: a release the live rule makes (or would make) on this run that P refuses
            _ow = [c_ for c_ in tracked if (c_.get("kind") in ("hit", "now") or (c_.get("kind") == "near" and (c_.get("cpa_km") if c_.get("cpa_km") is not None else 99) <= 8))
                   and c_.get("eta_min") is not None and not c_.get("stalled") and not c_.get("fromEdge")]
            if _ow and not any(c_["eta_min"] <= 32 for c_ in _ow): DRAFT_BITE.add("P")
        if (_onway and not overhead_now and st.get("lit8_ts", 0) > st["ann_over_ts"] and time.time() - st.get("lit8_ts", 0) > 30 * 60):
            st.pop("ann_over", None); st.pop("ann_over_ts", None)
            st["cd_fired"] = 99
            if "D2" in DRAFT or "S" in DRAFT: st.pop("d2_told", None)      # DRAFT D2: a new storm period starts where the countdown is released
    else:
        st.pop("ann_over_ts", None)
    _pre_over = st.get("ann_over")
    _retry_over = []
    if _h_held and level < 2 and st.get("ann_level", 0) < 2 and not L.get("stale") and time.time() - st.get("hu_ts", 0) > H_REPEAT * 60:      # DRAFT H
        _hc = min(_h_held, key=lambda c_: c_.get("eta_min") if c_.get("eta_min") is not None else 999)
        st["hu_ts"] = time.time(); st["hu_seq"] = st.get("hu_seq", 0) + 1
        st["hu"] = {"t": local.strftime("%H:%M"), "km": _hc.get("km"), "compass": _hc.get("compass"), "eta_min": _hc.get("eta_min"), "kind": _hc.get("kind"),
                    "msg": "Heads-up: storms in the area. One %s km %s may reach you in about %s min. Nothing to do yet." % (_hc.get("km"), _hc.get("compass") or "", _hc.get("eta_min"))}
    title = msg = None
    peak = st.get("peak", 0)
    # DRAFT D4 (b): while the storm the messages talk about (the first on the list) is beyond D4_KM and nothing is
    # overhead, "Storm heading for your home" and "Storm intensifying" are held back (tried again on later runs), and a
    # "Hail warning" goes out without the siren.  "Storm approaching" and "Storm closer" are left as they are.
    _d4f = bool(("D4" in DRAFT or "S" in DRAFT) and prim and not overhead_now and prim.get("km") is not None and prim["km"] > D4_KM)
    _d4_far = _d4f and "D4" in DRAFT
    _d4_head = bool(_d4f and not debounce and not (level > ann_prev and level >= 2) and not (level >= 2 and cb < prev_band)
                    and level >= 2 and L.get("over_home") and not st.get("over_home") and not st.get("ann_over"))
    if _d4_head and not _d4_far: DRAFT_BITE.add("D4")
    _d4_held_over = bool(_d4_head and _d4_far)
    _c_wait = 15 if "C1b" in DRAFT else C_MIN if "C1" in DRAFT else ALLCLEAR_MIN          # DRAFT C
    if level <= 1 and peak >= 2 and not L.get("stale") and st.get("clear_since"):
        _c_el = time.time() - st["clear_since"]
        if C_MIN * 60 < _c_el <= ALLCLEAR_MIN * 60: DRAFT_BITE.add("C1")
        if 15 * 60 < _c_el <= ALLCLEAR_MIN * 60: DRAFT_BITE.add("C1b")
    if debounce:
        pass
    elif level > ann_prev and level >= 2:          # only storms of concern notify; "Watch" is dashboard-only (user 2026-11-17)
        title = ["", "Storm watch", "Storm approaching", "SEVERE storm warning", "Storm overhead"][level]
        if level == 1 and nk is None:
            msg = "Thunderstorms forecast in the next 3 hours. " + extra
        else:
            msg = "%s %s%s. %s" % (s_noun, where, move, extra)
    elif level >= 2 and cb < prev_band:
        title = "Storm closer: %s" % where
        msg = "%s %s%s. %s" % (s_noun, where, move, extra)
    elif level >= 2 and L.get("over_home") and not st.get("over_home") and not st.get("ann_over") and not _d4_held_over:      # DRAFT D4
        # alerts audit 2026-12-04 (R1): once per storm.  It went out 5 times in 53 min for one storm and again 72 min
        # after the storm had arrived; each repeat also used up the quiet period, which blocked the countdown.
        title = "Storm heading for your home"
        msg = "%s %s%s. %s" % (s_noun, where, move, extra)
    elif L.get("stale") and not st.get("stale") and prev_level >= 2:
        title = "Storm data delayed"
        msg = ("The satellite lightning feed is delayed: the picture is %d minutes old and frozen. Last known: %s. "
               "Until it recovers the tracker falls back to the weather forecast only." % (L.get("age_min") or 0, L.get("last_known") or "no lightning"))
    elif hail == "likely" and prev_hail != "likely" and level >= 2 and not L.get("stale"):
        title = "Hail warning"
        msg = "HAIL IS LIKELY. %s %s%s. %s" % (s_noun, where, move, extra)
    elif level <= 1 and peak >= 2 and not L.get("stale"):
        if not st.get("clear_since"):
            st["clear_since"] = time.time()
        elif time.time() - st["clear_since"] > _c_wait * 60:
            title = "Storm has passed"
            st["ann_level"] = level; st["ann_ts"] = time.time()
            msg = "All clear: the storm has moved off. Nearest lightning now %s. %s Pressure %s hPa (%s)." % (where, hail_s, W.get("pressure"), W.get("pressure_tendency", "-"))
            st["peak"] = peak = 0
            st.pop("clear_since", None)
            st.pop("ann_over", None)
    if title and title != "Storm has passed" and not title.startswith("Storm data") and L.get("over_home"):
        st["ann_over"] = True                    # the storm has been announced as coming over the place (R1)
    # alerts audit 2026-12-04 (R3): the all-clear wait was restarted by ANY single run at level 2 (Westonaria "Storm
    # has passed" ~100 min late).  It now restarts only for a real threat or two runs in a row.
    if level >= 2 and (overhead_now or st.get("lv2_runs", 0) >= 2 or
                       any(c_.get("kind") in ("now", "hit") and not c_.get("stalled") for c_ in tracked)):
        _c_soft = False                                                                   # DRAFT C2
        if level == 2 and not overhead_now and st.get("clear_since"):
            _kxc = 111.32 * math.cos(math.radians(lat))
            _c_gs = any(q_[0] <= 600 and math.hypot((q_[1] - lat) * 110.57, (q_[2] - lon) * _kxc) <= C_KM for q_ in (L.get("strikes") or []))
            _c_soft = not _c_gs and not bool(saws and not saws.get("stale") and saws.get("over_now"))
            if _c_soft: DRAFT_BITE.add("C2")
        if not (_c_soft and "C2" in DRAFT): st.pop("clear_since", None)
    if not debounce:                             # code review 2026-12-04: a run that was held back is not a storm that "passed"
        st["peak"] = max(peak, level)
    if title:
        # siren on the alerts that announce a dangerous storm arriving (severe / overhead / heading for home /
        # hail warning) when it is severe or carries a hail risk - not on watch, approaching, distance
        # updates, "passed" or data notices (user 2026-11-17: "hail is likely so I should have had a siren")
        loud = (title in ("SEVERE storm warning", "Storm overhead", "Storm heading for your home", "Hail warning"))
        st["alert_siren"] = bool(loud and (severe_now or hail in ("likely", "possible")))
        if st["alert_siren"] and title == "Hail warning" and _d4f:      # DRAFT D4: no siren for a storm beyond D4_KM
            if _d4_far: st["alert_siren"] = False
            else: DRAFT_BITE.add("D4")
        st["alert_hail_siren"] = bool(st["alert_siren"] and hail in ("likely", "possible"))
        # all-clear: a friendly fanfare instead of a siren (user 2026-11-17)
        st["alert_tone"] = "amzn_sfx_trumpet_bugle_04" if title == "Storm has passed" else ""
        st["alert_critical"] = bool(hail == "likely" and title != "Storm has passed" and not title.startswith("Storm data"))
        st["alert_seq"] = st.get("alert_seq", 0) + 1
        st["alert_title"], st["alert_msg"] = title, msg
        st["alert_time"] = local.strftime("%H:%M")
        log = st.get("log", [])
        log.append({"t": local.strftime("%d %b %H:%M"), "title": title, "msg": msg, "level": level})
        st["log"] = log[-30:]
    # ---------- countdown to arrival over Centurion: 30 / 15 / 10 / 5 min / imminent ----------
    FULL = {"N": "north", "NNE": "north north east", "NE": "north east", "ENE": "east north east", "E": "east", "ESE": "east south east",
            "SE": "south east", "SSE": "south south east", "S": "south", "SSW": "south south west", "SW": "south west",
            "WSW": "west south west", "W": "west", "WNW": "west north west", "NW": "north west", "NNW": "north north west"}
    # arrival time comes from the storm cells of concern (hits, and near misses inside 10 km - the satellite
    # squares are ~10 km wide), already corrected for the age of the picture.  Faint flashes do not count.
    cell_etas = [c["eta_min"] for c in tracked if c.get("eta_min") is not None and not c.get("stalled") and
                 (c["kind"] in ("now", "hit") or (c["kind"] == "near" and (c.get("cpa_km") or 99) <= 8))]
    eta_now = 0 if overhead_now else (min(cell_etas) if cell_etas else soft_eta)
    L["eta_now_min"] = eta_now
    stage = None
    cd_just_fired = False
    if level >= 2 and not L.get("stale"):            # never count down or escalate on a frozen picture
        if eta_now is not None and eta_now <= 2: stage = 0
        elif eta_now is not None:
            stage = 5 if eta_now <= 6 else 10 if eta_now <= 11 else 15 if eta_now <= 16 else 30 if eta_now <= 32 else 60 if eta_now <= 62 else None
    # DRAFT D4 (c): the countdown rests on the storm with the earliest arrival time.  While that storm is beyond D4_KM
    # (and nothing is overhead) only the early "Storm in about 1 hour" may go out: 30 / 15 / 10 / 5 min and STORM
    # IMMINENT wait until it is within D4_KM (they then fire as coded, because only the 60-min step has been used).
    if stage is not None and stage < 60 and ("D4" in DRAFT or "S" in DRAFT) and not overhead_now and cell_etas:
        _cdc = min((c for c in tracked if c.get("eta_min") is not None and not c.get("stalled") and
                    (c["kind"] in ("now", "hit") or (c["kind"] == "near" and (c.get("cpa_km") or 99) <= 8))), key=lambda c: (c["eta_min"], c.get("km") or 0))
        if _cdc.get("km") is not None and _cdc["km"] > D4_KM:
            if "D4" in DRAFT: stage = 60
            elif stage < st.get("cd_fired", 99) and not debounce: DRAFT_BITE.add("D4")
    if title == "Storm has passed":
        st["cd_fired"] = 99
        if "D2" in DRAFT or "S" in DRAFT: st.pop("d2_told", None)      # DRAFT D2: a new storm period starts where the countdown is released
    if stage is not None and stage < st.get("cd_fired", 99) and not debounce:
        st["cd_fired"] = stage
        cd_just_fired = True
        st["cd_seq"] = st.get("cd_seq", 0) + 1
        hail_txt = " Hail is likely." if hail == "likely" else " Hail is possible." if hail == "possible" else " No hail is expected."
        desc = "%s thunderstorm" % ("A severe" if severe_now else "An intense" if intense else "A")
        pos = "%d km to the %s" % (int(s_km + 0.5), FULL.get(s_dir, "")) if s_km is not None else ""
        if stage == 0:
            st["ann_over"] = True
            st["cd_title"] = "STORM IMMINENT"
            st["cd_msg"] = "Storm imminent. %s is over your home now, lightning %s. %s%s" % (desc, pos, expect, hail_reason)
        else:
            when = "1 hour" if stage == 60 else "%d minutes" % stage
            st["cd_title"] = "Storm in about %s" % when
            st["cd_msg"] = "%s. %s is about %s from your home, %s. %s%s" % (
                "Early storm warning" if stage == 60 else "Storm warning", desc, when, pos, expect, hail_reason)
        st["cd_stage"] = stage
        st["cd_siren"] = bool(stage in (0, 5, 10, 15, 30) and (severe_now or hail in ("likely", "possible")))
        st["cd_hail_siren"] = bool(st["cd_siren"] and hail in ("likely", "possible"))
        st["cd_critical"] = bool(hail == "likely")
        log = st.get("log", [])
        log.append({"t": local.strftime("%d %b %H:%M"), "title": st["cd_title"] + (" (siren)" if st["cd_siren"] else ""), "msg": st["cd_msg"], "level": level})
        st["log"] = log[-30:]
    # ---------- intensification since the last warning (checked on every run, no rate limit) ----------
    IR = {"none": 0, "weak": 1, "moderate": 2, "intense": 3, "extreme": 4}
    HR = {"low": 0, "possible": 1, "likely": 2}
    # alerts audit 2026-12-04 (R2): lightning within 20 km rises for EVERY arriving storm, so each one "intensified"
    # (false siren 13:54 "lightning is now moderate" for a storm already announced as strong).  The baseline is now the
    # higher of that and the tracked storm's own strength.
    _irk = IR.get(intensity_txt, 0)
    if top:
        _irk = max(_irk, {"strong": 3, "moderate": 2, "weak": 1}.get(top.get("strength"), 0))
    snap_now = {"i": _irk, "h": HR[hail], "s": bool(severe_now), "g": round(gust)}
    # DRAFT D2.  (a) A tracked storm whose strongest pixel sits exactly at the satellite cap (LI_CAP 0.70 = the "strong"
    #   line) counts as "moderate", not "strong", in the intensification comparison: "strong" needs a value ABOVE the cap,
    #   which only ground strikes can give.
    # (b) "Storm intensifying" is compared with the HIGHEST values already told in this storm period (d2_told), so a
    #   countdown or a short dip of the level can no longer lower the comparison line; the period ends where the
    #   countdown is released (the three places that set cd_fired = 99).
    # (c) After the first "Storm intensifying" of a storm period a further one needs something materially new: the storm
    #   is rated severe for the first time, or the hail risk steps up.  A lightning-word step or a forecast-gust step
    #   alone does not send a second one.
    # In shadow mode the same sums run beside the live ones on the keys d2_snap / d2_told.
    _d2 = "D2" in DRAFT; _d2s = _d2 or "S" in DRAFT
    _K2 = "warn_snap" if _d2 else "d2_snap"
    if _d2s:
        _irk2 = IR.get(intensity_txt, 0)
        if top:
            _s2 = top.get("strength")
            if _s2 == "strong" and (top.get("max") or 0) <= LI_CAP: _s2 = "moderate"
            _irk2 = max(_irk2, {"strong": 3, "moderate": 2, "weak": 1}.get(_s2, 0))
        snap2 = dict(snap_now, i=_irk2)
        if _d2: snap_now = snap2
    fired_now = cd_just_fired
    if title == "Storm has passed" or level < 2:
        if level < 2 and not st.get("clear_since"):
            st.pop("warn_snap", None); st.pop("d2_snap", None)
        if title == "Storm has passed":
            st.pop("warn_snap", None); st.pop("d2_snap", None)
    elif fired_now or not st.get("warn_snap"):
        st["warn_snap"] = snap_now
        if _d2s:
            _told = st.get("d2_told") or {"i": 0, "h": 0, "s": False, "g": 0, "n": 0}
            st[_K2] = {k: max(snap2[k], _told[k]) for k in snap2}
            st["d2_told"] = dict(st[_K2], n=_told["n"])
        if fired_now: st["intens_ts"] = time.time()
    elif not L.get("stale"):      # no waiting period (user 2026-11-17): alert on the first reading that is worse.
        # It cannot spam: the comparison baseline only ratchets upward, so each step fires once per storm.
        ws = st["warn_snap"]
        why = []
        if snap_now["s"] and not ws["s"]: why.append("it is now rated severe")
        if snap_now["i"] > ws["i"] and snap_now["i"] >= 2: why.append("lightning is now %s" % ["none", "weak", "moderate", "intense", "extreme"][snap_now["i"]])
        if snap_now["h"] > ws["h"]: why.append("hail is now %s" % hail)
        if snap_now["g"] >= ws["g"] + 15: why.append("gusts now up to %d kilometres per hour" % snap_now["g"])
        if _d2s:
            ws2 = st.get(_K2) or ws
            _told = st.get("d2_told") or dict(ws2, n=0)
            why2 = []
            if snap2["s"] and not ws2["s"]: why2.append("it is now rated severe")
            if snap2["i"] > ws2["i"] and snap2["i"] >= 2: why2.append("lightning is now %s" % ["none", "weak", "moderate", "intense", "extreme"][snap2["i"]])
            if snap2["h"] > ws2["h"]: why2.append("hail is now %s" % hail)
            if snap2["g"] >= ws2["g"] + 15: why2.append("gusts now up to %d kilometres per hour" % snap2["g"])
            if why2 and _told.get("n", 0) >= 1 and not ((snap2["s"] and not ws2["s"]) or snap2["h"] > ws2["h"]):
                why2 = []
            if _d2: why = why2
            elif why2 != why: DRAFT_BITE.add("D2")
        if why and _d4f:                     # DRAFT D4 (b): held back while the storm is beyond D4_KM; not lost, the comparison line stays
            if _d4_far: why = []
            else: DRAFT_BITE.add("D4")
        if why and _d2s:
            st[_K2] = {k: max(snap2[k], ws2[k]) for k in snap2}
            st["d2_told"] = dict(st[_K2], n=_told.get("n", 0) + 1)
        if why:
            st["intens_ts"] = time.time()
            st["warn_snap"] = {k: max(snap_now[k], ws[k]) for k in snap_now}
            st["cd_seq"] = st.get("cd_seq", 0) + 1
            hail_txt = " Hail is likely." if hail == "likely" else " Hail is possible." if hail == "possible" else " No hail is expected."
            pos = ("%s %d km to the %s" % (s_noun, int(s_km + 0.5), FULL.get(s_dir, ""))) if s_km is not None else "Lightning nearby"
            arr = ""
            if eta_now is not None:
                arr = " It is over your home now." if eta_now <= 2 else " About %d minutes from your home." % eta_now
            st["cd_title"] = "Storm intensifying"
            st["cd_msg"] = "Storm update. The storm has intensified: %s. %s.%s %s%s" % (", ".join(why), pos, arr, expect, hail_reason)
            st["cd_siren"] = bool(severe_now or hail in ("likely", "possible"))
            st["cd_hail_siren"] = bool(hail in ("likely", "possible"))
            st["cd_critical"] = bool(hail == "likely")
            log = st.get("log", [])
            log.append({"t": local.strftime("%d %b %H:%M"), "title": "Storm intensifying" + (" (siren)" if st["cd_siren"] else ""), "msg": st["cd_msg"], "level": level})
            st["log"] = log[-30:]
    # ---------- quiet period: at most one announcement per QUIET_MIN (user 2026-11-18) ----------
    # Two alerts born in the same run become one; anything inside the quiet period is logged but not
    # announced.  Only "storm imminent" and a new "hail is likely" break through.
    def _undo(keys, tag):
        t_ = st.get(keys[1])
        if t_ == "Storm heading for your home":
            _retry_over.append(1)                     # code review 2026-12-04: not lost - tried again on the next run
        for k_ in keys:
            if _pre[k_] is None: st.pop(k_, None)
            else: st[k_] = _pre[k_]
        for e_ in reversed(st.get("log", [])[-2:]):
            if t_ and e_["title"].startswith(t_) and "not announced" not in e_["title"]:
                e_["title"] += " (%s, not announced)" % tag
                break
    f_a = st.get("alert_seq", 0) != (_pre["alert_seq"] or 0)
    f_c = st.get("cd_seq", 0) != (_pre["cd_seq"] or 0)
    if f_a and f_c:                                   # same moment: keep the one that says more
        if st.get("alert_title") in ("Hail warning", "Storm has passed"):
            _undo(_CK, "merged"); f_c = False
        else:
            _undo(_AK, "merged"); f_a = False
    if f_a or f_c:
        t_ = st.get("alert_title") if f_a else st.get("cd_title")
        new_hail = hail == "likely" and prev_hail != "likely"
        urgent = t_ in ("STORM IMMINENT", "Hail warning", "Storm has passed") or new_hail
        if not urgent and time.time() - st.get("last_notify_ts", 0) < QUIET_MIN * 60:
            if f_c and t_ == "Storm intensifying" and _pre_snap:
                st["warn_snap"] = _pre_snap           # not lost: announced once the quiet period is over
                if "D2" in DRAFT or "S" in DRAFT:     # DRAFT D2: the same for its own figures
                    if "D2" not in DRAFT:
                        if _pre_snap2: st["d2_snap"] = _pre_snap2
                        else: st.pop("d2_snap", None)
                    if _pre_told: st["d2_told"] = _pre_told
                    else: st.pop("d2_told", None)
            _undo(_AK if f_a else _CK, "quiet period")
        else:
            st["last_notify_ts"] = time.time()
    # ---------- fewer sirens (2026-12-14, N1, live) + DRAFT G (see the switch notes at the top) ----------
    _n_a = st.get("alert_seq", 0) != (_pre["alert_seq"] or 0); _n_c = st.get("cd_seq", 0) != (_pre["cd_seq"] or 0)
    if _n_a and st.get("alert_title") == "Storm has passed":
        st.pop("siren_ts", None)
    elif _n_a or _n_c:
        _nk = "alert" if _n_a else "cd"; _nt = st.get(_nk + "_title")
        if st.get(_nk + "_siren"):
            _n_strip = not (_nt in ("STORM IMMINENT", "Storm overhead", "Hail warning") or (hail == "likely" and prev_hail != "likely")
                            or time.time() - st.get("siren_ts", 0) > SIREN_REARM_MIN * 60)
            if not _n_strip and (DRAFT & (G_SW | {"SR"})):
                _g_now = time.time()
                _g_feed = bool(_n_ws and not L.get("stale") and _n_ws[2] <= _g_now - 30 * 60)
                _g_kx = 111.32 * math.cos(math.radians(lat))
                _g_d = min([math.hypot((q_[1] - lat) * 110.57, (q_[2] - lon) * _g_kx) for q_ in _n_ws[0]
                            if _g_now - 30 * 60 <= q_[0] <= _g_now and abs(q_[1] - lat) < 0.6] or [999]) if _g_feed else 999
                _g_rad = bool(saws and not saws.get("stale"))
                _g_rk = saws.get("nearest_km") if (_g_rad and saws.get("nearest_km") is not None) else 999
                _g_rh = bool(_g_rad and (saws.get("over_now") or saws.get("hit30") or saws.get("hit60")))
                for _gm, (_gR, _gG, _gU) in G_CFG.items():
                    if _nt == "STORM IMMINENT":
                        _gok = _gU is None or not _g_feed or _g_d <= _gU
                    elif _nt in ("Storm overhead", "Hail warning") or hail != "low" or _gR is None or not (_g_feed or _g_rad):
                        _gok = True
                    else:
                        _gok = _g_rk <= _gR or _g_rh or _g_d <= _gG
                    if not _gok:
                        DRAFT_BITE.add(_gm)
                        if _gm in DRAFT: _n_strip = True
            elif not _n_strip:
                pass
            if _n_strip:
                st[_nk + "_siren"] = False; st[_nk + "_hail_siren"] = False
                for e_ in reversed(st.get("log", [])[-2:]):
                    if e_["title"].startswith(_nt) and " (siren)" in e_["title"]:
                        e_["title"] = e_["title"].replace(" (siren)", ""); break
            else:
                st["siren_ts"] = time.time()
    st["stale"] = bool(L.get("stale"))
    # distance band: only moves closer during a storm (no repeat "Storm closer" when the tracked storm changes); it lets
    # go after 30 min further out, or when the storm is over
    if level >= 2 and cb > prev_band:
        st.setdefault("band_far_ts", time.time())
        nb_ = cb if time.time() - st["band_far_ts"] > 30 * 60 else prev_band
    else:
        st.pop("band_far_ts", None)
        nb_ = cb if level >= 2 else (prev_band if st.get("ann_level", 0) >= 2 else 9)
    if _retry_over and not _pre_over:
        st.pop("ann_over", None)
    st.update(level=level, band=nb_, hail=hail, over_home=bool(L.get("over_home")) and not _retry_over and not _d4_held_over)      # DRAFT D4: a held "heading for your home" is tried again
    # distance history for the dashboard (2-min samples, 12 h; was 3 h until 2026-11-24)
    tl = st.get("timeline", [])
    if IS_HOME and W.get("pressure_src") and not st.get("p_sw") and st.get("p_off") is not None:
        for x_ in tl:
            if len(x_) > 4 and x_[4] is not None:
                x_[4] = round(x_[4] + st["p_off"], 1)
        st["p_sw"] = int(time.time())
    tl.append([int(time.time()), nk, level, score, W.get("pressure")])
    st["timeline"] = tl[-360:]
    try:
        tmp = STATE_F + ".tmp"
        json.dump(st, open(tmp, "w"))
        os.replace(tmp, STATE_F)
    except Exception as e:
        errs.append("state %s" % e)

    summary = ("%s%s" % ((s_noun + " " + where) if s_km is not None else ("No storm cells within 300 km" if L.get("source") == "rdt" else "No lightning within 300 km"), move))
    if prim and not overhead_now:
        summary += " - " + prim["verdict"]
    ncell = len(L.get("tracked") or [])
    if ncell >= 2:
        summary += " - tracking %d storm cells" % ncell
    elif not concern and nk is not None and not L.get("stale"):
        summary = "No storm tracking towards you. Nearest lightning %s%s" % (where, " (faint, scattered)" if L.get("max_int_10", 0) < 0.35 and nk <= 10 else "")
        if cooldown_left > 0 and st.get("rec"):
            summary += " - normal mode in %d min" % math.ceil(cooldown_left)
    # ---------- RAIN events (user 2026-12-04: "include these radar rain cells as a warning for rain and not a storm ...
    # storm will override a rain event").  The Weather Service cells are RADAR cells: rain, with or without thunder.
    # A cell over the place / forecast over it within 30 min, or rain falling at the house's own station, is a rain
    # event: its own line and one quiet written notification per event.  While a storm of concern exists (or one has
    # been announced and not yet cleared) the storm messages stand and no rain notification goes out.
    RAIN = {"state": "none"}
    try:
        rs_ = st.get("rain_ev") or {}
        _fresh = bool(saws and not saws.get("stale"))
        rad_now, rad_30 = bool(_fresh and saws.get("over_now")), bool(_fresh and saws.get("hit30"))
        # user 2026-12-04 17:58: "it says there is a rain cell over me now. the sky is clear" - the radar cell was 5 km
        # NNW, 16 min old ("over now" = any cell within 8 km) and the satellite showed NO cloud over the house (top 0 C
        # within 6 km, -13 C within 15 km).  "Over you now" now needs the cell within 3 km, and no radar rain is claimed
        # at all while the satellite shows no rain cloud near (top warmer than -5 C within 6 km and -20 C within 15 km).
        if rad_now and (saws.get("nearest_km") is None or saws["nearest_km"] > 3):
            rad_now = False; rad_30 = bool(rad_30)
        if SAT and SAT.get("t6") is not None and SAT.get("t15") is not None and SAT.get("age_min", 99) <= 25 and SAT["t6"] > -20 and SAT["t15"] > -20:   # t6 cut -5 -> -20 (replay6: 3,828 such rows since 27 Nov, none followed by 0.3 mm)
            if rad_now or rad_30: RAIN["radar_ignored"] = "no rain cloud over you on the satellite picture"
            rad_now = rad_30 = False
        r10_ = (OWN.get("rain_10") or 0) if (IS_HOME and OWN) else 0
        r60_ = (OWN.get("rain_60") or 0) if (IS_HOME and OWN) else None
        if IS_HOME and OWN:                              # for the page's rain tile (the true reading, before the 0.2 mm cut-off)
            RAIN.update(station=True, mm10=OWN.get("rain_10") or 0, mm60=r60_, mm24=OWN.get("rain_24"))
        # user 2026-12-04 18:00: "the weather station should verify if rain is above us, along with the other data".
        # At home "raining / rain over you NOW" is only said when the station measures rain.  A radar cell over the
        # house that the station does not confirm is "rain cell on the radar, not confirmed" - shown, never "now".
        if rad_now and IS_HOME and OWN and (OWN.get("age_min") is None or OWN["age_min"] <= 10) and not (OWN.get("rain_10") or 0) > 0:
            rad_now = False; rad_30 = True
            RAIN["unverified"] = True
        RAIN.update(radar_now=rad_now, radar_30=rad_30)
        # replay: 6 of 7 notices in ten days were for a first 0.1 mm that never reached 1 mm -> station rain counts from 0.3 mm
        if r10_ <= 0.2: r10_ = 0
        seen_ = bool(rad_now or rad_30 or r10_ > 0)
        # replay 2026-12-04 (Home 28 Nov 03:45: 3.9 mm after the storm, no notice because the storm still counted as
        # announced): an announced storm only overrides rain while its lightning was within 8 km in the last 30 min
        storm_on = bool(level >= 2 or (st.get("ann_level", 0) >= 2 and time.time() - st.get("lit8_ts", 0) <= 30 * 60))
        tn_ = time.time()
        if seen_:
            rs_["runs"] = rs_.get("runs", 0) + 1
            rs_["last"] = tn_
            rs_.setdefault("since", tn_)
        else:
            rs_["runs"] = 0
            if tn_ - rs_.get("last", 0) > 30 * 60:
                rs_ = {}                                    # 30 min with no rain cell and no rain: the event is over
        if seen_:
            if r10_ > 0:
                RAIN["state"] = "now"
                RAIN["text"] = "Raining at your home: %.1f mm in the last 10 minutes" % r10_ + (" (%.1f mm in the last hour)" % r60_ if r60_ and r60_ > r10_ else "")
                r_title = "It is raining"
            elif rad_now:
                RAIN["state"] = "now"
                RAIN["text"] = "Rain: the Weather Service radar shows a rain cell over your home now" + (" - nothing measured at your weather station yet" if IS_HOME and OWN else "")
                r_title = "Rain over you now"
            else:
                RAIN["state"] = "expected"
                RAIN["text"] = ("Rain close by: the Weather Service radar shows a rain cell at your home, but your weather station measures no rain"
                                if RAIN.get("unverified") else
                                "Rain on the way: the Weather Service radar expects a rain cell over your home within 30 minutes")
                r_title = "Rain on the way"
            RAIN.update(since=int(rs_.get("since", tn_)), storm=storm_on)
            # (replay5: storm_ts never cleared, so hours of light rain after a storm could block a later notice)
            if not storm_on and rs_.get("storm_ts") and tn_ - rs_["storm_ts"] > 60 * 60:
                rs_.pop("storm_ts", None)
            if storm_on:
                rs_["storm_ts"] = tn_                       # the storm warnings cover it for now
            # (replay4: 3 of the notices that followed a storm were for 0.1-0.2 mm of trailing drizzle - a rain event that
            #  began under a storm is announced only once the station measures 0.5 mm or more in 10 minutes)
            elif rs_.get("runs", 0) >= 2 and not rs_.get("ann") and (not rs_.get("storm_ts") or r10_ >= 0.5):
                rs_["ann"] = RAIN["state"]
                st["rain_seq"] = st.get("rain_seq", 0) + 1
                st["rain_title"] = r_title
                st["rain_msg"] = "%s. This is rain, not a storm warning: %s." % (
                    RAIN["text"], ("nearest lightning is %d km away" % round(nk)) if nk is not None and nk <= 75 else "no lightning nearby")
                log = st.get("log", [])
                log.append({"t": local.strftime("%d %b %H:%M"), "title": r_title + " (rain notice)", "msg": st["rain_msg"], "level": level})
                st["log"] = log[-30:]
        st["rain_ev"] = rs_
        W["rain_event"] = RAIN
        if RAIN["state"] != "none" and level < 2 and not L.get("stale"):
            summary = RAIN["text"] + ". " + summary
    except Exception as e:
        errs.append("rain event %s" % str(e)[:50])
    if L.get("stale"):
        WMO = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "fog", 51: "light drizzle", 53: "drizzle",
               55: "heavy drizzle", 61: "light rain", 63: "rain", 65: "heavy rain", 80: "light showers", 81: "showers", 82: "heavy showers",
               95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with heavy hail"}
        _a = L.get("age_min")
        _for = ("" if _a is None else " for %d min" % _a if _a < 120 else " for %d hours" % round(_a / 60.0))
        L["age_txt"] = _for.strip()
        summary = "No live lightning data%s (satellite lightning feed is down). Forecast now: %s, gusts %d km/h" % (
            _for, WMO.get(W.get("code"), "unknown"), round(W.get("gust") or 0))
        L["track"] = ("Last lightning picture: %s." % L["last_known"]) if L.get("last_known") else "Last lightning picture showed nothing nearby."
    if L.get("source") == "rdt" and not L.get("stale"):
        summary += " (backup storm-cell data, %d min old - lightning feed is down)" % L["age_min"]
    extra = {}
    for key_, fn_ in (("warnings", lambda: saws_warnings(lat, lon, errs)), ("stations", lambda: nearby_stations(st, lat, lon, errs)),
                      ("outlook", lambda: ecmwf_outlook(lat, lon, errs))):
        try:
            extra[key_] = fn_()
        except Exception as e:
            extra[key_] = None; errs.append("%s %s" % (key_, str(e)[:50]))
    # ---- headline from the strong storms (audit 2026-11-25: the band logic said "moving ENE at 20 km/h" while the
    # main storm was measured, and seen, coming in from the west at ~60 km/h; predictions from the steering wind
    # missed by ~20 km at 20-30 min, the cloud-top measurement by ~8 km).  Wording only: level and alert timing are
    # still decided by the logic above.
    try:
        _thr = [o_ for o_ in (L.get("cores") or []) if o_.get("over") or o_.get("edge_hit") or (o_.get("edge_cpa_km") is not None and o_["edge_cpa_km"] <= 15)]
        if _thr and level >= 1:
            o_ = min(_thr, key=lambda o_: (0 if (o_.get("over") or o_.get("edge_km", 99) <= 5) else 1, o_.get("edge_eta_min") if o_.get("edge_eta_min") is not None else 999))
            mv_ = o_.get("move") or {}
            _what = ("its edge is over your home now" if (o_.get("over") or o_.get("edge_km", 99) <= 5) else
                     "its edge reaches your home in ~%d min" % o_["edge_eta_min"] if o_.get("edge_hit") else
                     "its edge passes ~%d km away in ~%d min" % (o_["edge_cpa_km"], o_.get("edge_eta_min") or 0))
            summary = "Strong storm %d km %s%s%s - %s" % (o_["km"], o_["compass"], (", cloud top %d C" % o_["top_c"]) if o_.get("top_c") is not None else "",
                                                        (", moving %s at %d km/h" % (mv_["compass"], mv_["kmh"])) if mv_.get("kmh") else "", _what)
    except Exception as e:
        errs.append("summary %s" % str(e)[:40])
    full = {"saws": saws, "warnings": extra.get("warnings"), "stations": extra.get("stations"), "outlook": extra.get("outlook"), "updated": local.strftime("%Y-%m-%d %H:%M:%S"), "ts": int(time.time()), "home": [lat, lon],
            "level": level, "level_name": ("No satellite data" if L.get("stale") and level == 0 else LEVELS[level]), "score": score, "summary": summary,
            "intensity": intensity_txt, "approaching": bool(approaching), "lightning": L, "weather": W,
            "feed_down": False, "backup": B, "alert": {"seq": st.get("alert_seq", 0), "title": st.get("alert_title"),
                                   "msg": st.get("alert_msg"), "time": st.get("alert_time")},
            "log": st.get("log", [])[::-1], "timeline": st["timeline"], "errors": errs}
    try:        # ---- one line per run for later checking / calibration (added 2026-11-25): /share/storm_log, kept 21 days ----
        ld = "/share/storm_log"
        os.makedirs(ld, exist_ok=True)
        with open(os.path.join(ld, "%s_%s.jsonl" % (local.strftime("%Y-%m-%d"), site or "home")), "a") as lf:
            lf.write(json.dumps({"t": local.strftime("%H:%M:%S"), "ll": [round(lat, 3), round(lon, 3)], "level": level, "hail": hail, "nk": nk, "int": intensity_txt,
                                 "nmax": L.get("windy_nmax"), "max10": L.get("max_int_10"), "cells": len(tracked), "sat": SAT,
                                 "saws": None if not saws else {k_: saws.get(k_) for k_ in ("t", "n", "nearest_km", "over_now", "hit30", "hit60")},
                                 "rain_txt": rain_txt, "gust": round(gust), "code": W.get("code"),
                                 "cores": [[o_.get("km"), o_.get("compass"), o_.get("top_c"), o_.get("edge_km"), o_.get("edge_hit"), o_.get("edge_eta_min"),
                                            (o_.get("move") or {}).get("kmh"), (o_.get("move") or {}).get("heading")] for o_ in (L.get("cores") or [])],
                                 "li10": (L.get("li") or {}).get("max10"), "px8": L.get("px8"), "r10": L.get("r10"),
                                 "stn": [[r_.get("km"), r_.get("rain"), r_.get("gust")] for r_ in ((extra.get("stations") or {}).get("list") or [])[:4]] if isinstance(extra.get("stations"), dict) else None}) + "\n")
        if local.minute == 0 and local.hour == 3:
            for f_ in os.listdir(ld):
                if time.time() - os.path.getmtime(os.path.join(ld, f_)) > 21 * 86400:
                    os.remove(os.path.join(ld, f_))
    except Exception as e:
        errs.append("log %s" % str(e)[:40])
    try:
        os.makedirs(OUT_DIR, exist_ok=True)
        fn = "storm%s.json" % (("_" + site) if site else "")
        tmp = os.path.join(OUT_DIR, fn + ".tmp")
        json.dump(full, open(tmp, "w"))
        os.replace(tmp, os.path.join(OUT_DIR, fn))
    except Exception as e:
        errs.append("write %s" % e)

    def short(lead):
        """Short plain sentence set for speech.  Alexa on the Fire TV repeats "Simon says <text>" only when the
        text is short and plain - a long weather sentence gets taken for another request (2026-11-17)."""
        lead = (lead or "Storm update").split(":")[0].strip()
        if lead == "Storm has passed":
            return "All clear, the storm has passed" + ((", nearest lightning is now %d kilometres %s" % (int(nk + 0.5), _FULL[L["compass"]])) if nk is not None and L.get("compass") else "") + "."
        lead = lead[0].upper() + lead[1:].lower()
        parts = [lead]
        if s_km is not None and s_dir:
            parts.append("%s %d kilometres %s" % (s_noun, int(s_km + 0.5), _FULL.get(s_dir, "")))
        if eta_now is not None and "minute" not in lead and "hour" not in lead and "imminent" not in lead.lower():
            parts.append("Over your home now" if eta_now <= 2 else
                         ("Passing close to your home in about %d minutes" if (prim and prim["kind"] == "near" and not overhead_now)
                          else "Over your home in about %d minutes") % eta_now)
        if lead.lower().startswith("storm data"):
            return ". ".join(parts) + "."
        parts.append(expect_say)
        return ". ".join(parts) + "."
    siren = bool(level >= 2 and (severe_now or hail != "low"))
    out = {
        "level": ("No data" if L.get("stale") and level == 0 else LEVELS[level]), "level_num": level, "score": score, "summary": summary, "intensity": intensity_txt,
        "nearest_km": nk, "direction": L.get("compass"), "speed_kmh": L.get("speed_kmh"), "eta_min": eta,
        "approaching": bool(approaching), "data_age_min": L.get("age_min"),
        "track": L.get("track"), "over_home": L.get("over_home"), "over_eta_min": L.get("over_eta_min"),
        "hail": hail, "gust_max_3h": W.get("gust_max_3h"), "pressure": W.get("pressure"),
        "pressure_trend_3h": W.get("pressure_trend_3h"), "pressure_tendency": W.get("pressure_tendency"),
        "cape": W.get("cape"), "temperature": W.get("temp"), "humidity": W.get("humidity"),
        "wind": W.get("wind"), "gust": W.get("gust"), "rain_3h": W.get("rain_3h"),
        "storm_severe": B["storm_severe"], "backup_recommended": B["recommended"], "backup_reason": B["reason"],
        "margin_kwh": B.get("margin_kwh"), "alert_seq": st.get("alert_seq", 0),
        "rain_state": RAIN.get("state"), "rain_seq": st.get("rain_seq", 0), "rain_title": st.get("rain_title"), "rain_msg": st.get("rain_msg"),
        "alert_title": st.get("alert_title"), "alert_msg": st.get("alert_msg"),
        "alert_siren": st.get("alert_siren", False), "alert_hail_siren": st.get("alert_hail_siren", False), "alert_tone": st.get("alert_tone", ""), "alert_critical": st.get("alert_critical", False), "countdown_critical": st.get("cd_critical", False),
        "alert_say": short(st.get("alert_title")), "countdown_say": short(st.get("cd_title")), "siren": siren,
        "countdown_seq": st.get("cd_seq", 0), "countdown_stage": st.get("cd_stage"), "countdown_title": st.get("cd_title"),
        "countdown_msg": st.get("cd_msg"), "countdown_siren": st.get("cd_siren", False), "countdown_hail_siren": st.get("cd_hail_siren", False), "eta_now_min": eta_now, "feed_down": False, "stale": bool(L.get("stale")), "cells_of_concern": len(L.get("tracked") or []), "errors": "; ".join(errs)[:200]}
    try:
        st["last_out"] = out
        json.dump(st, open(STATE_F + ".tmp", "w")); os.replace(STATE_F + ".tmp", STATE_F)
    except Exception:
        pass
    if site:                                   # name the place instead of "your home" / "you"
        def loc(s):
            for a_, b_ in (("over your home", "over " + label), ("your home", label), ("towards you", "towards " + label),
                           ("near you", "near " + label), ("heading for you", "heading for " + label),
                           ("MISS you", "MISS " + label), ("to your ", "to the "), ("of you", "of " + label)):
                s = s.replace(a_, b_)
            return s
        for k_, v_ in list(out.items()):
            if isinstance(v_, str):
                out[k_] = loc(v_)
        for k_ in ("alert_title", "countdown_title"):
            if out.get(k_):
                out[k_] = "%s: %s" % (label[:1].upper() + label[1:], out[k_])
        for k_ in ("alert_say", "countdown_say"):
            if out.get(k_):
                out[k_] = "%s. %s" % (label[:1].upper() + label[1:], out[k_])
    print(json.dumps(out))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:                                   # never leave the sensor without JSON
        print(json.dumps({"level": "unknown", "errors": "crash: %s" % e}))
