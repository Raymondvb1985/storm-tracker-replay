#!/usr/bin/env python3
"""make_draft_E.py - builds engine_E/storm_tracker.py from the morning's draft copy (engine_E/storm_tracker_D.py =
drafts/engine_draft/storm_tracker.py, md5 4da32840) by exact text replacements, and writes draft_E.diff (against the
morning draft) and draft_E_vs_frozen.diff (against the frozen engine 9f4c4ced).  NOT LIVE.  Writes only in this folder."""
import os, sys, difflib, hashlib
H = os.path.dirname(os.path.abspath(__file__))
src = open(os.path.join(H, 'engine_E', 'storm_tracker_D.py')).read()
assert hashlib.md5(src.encode()).hexdigest().startswith('4da32840'), 'not the morning draft'
R = []
# 1 ---- switches
R.append(('''DRAFT_BITE = set()
''', '''DRAFT_BITE = set()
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
'''))
# 2 ---- helper, placed before confirm_eta
R.append(('''def confirm_eta(tracked, hist, arr, now_ts, lat, lon, age_min, cands=None, own=None, vel=None):
''', '''def e_bearing_swing(hist, own, now_ts, p, brg, vel, lat, lon, kx_):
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
'''))
# 3 ---- the take-up itself
R.append(('''                rest.append(c); continue
            c["kind"] = "hit"; c["fromEdge"] = True; c["cpa_km"] = 0
''', '''                rest.append(c); continue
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
'''))
# 4 ---- the call: radar is read before the lightning check (live order: after), own history and movement handed in
R.append(('''            tracked, rest_ = confirm_eta(tracked, eh_, arr_, nts_, lat, lon, L.get("age_min") or 0, passing,
                                         vel=(tuple(L.get("vel_kmh") or (0.0, 0.0)) if ("D1" in DRAFT or "S" in DRAFT) else None))      # DRAFT D1 (vel is unused without it)
''', '''            _e_kw = {}
            if DRAFT & E_SW:
                # DRAFT E: the Weather Service radar block is worked out further down (saws_cells, after the lightning);
                # E1 needs it here.  saws_cells only reads its shared file unless that is over a minute old, so asking
                # twice in one run gives the same answer; its error notes are dropped here (the later call reports them).
                try: _e_saws = saws_cells(lat, lon, [])
                except Exception: _e_saws = None
                _e_kw = dict(e_saws=_e_saws, e_own=own_, e_vel=tuple(L.get("vel_kmh") or (0.0, 0.0)))
            tracked, rest_ = confirm_eta(tracked, eh_, arr_, nts_, lat, lon, L.get("age_min") or 0, passing,
                                         vel=(tuple(L.get("vel_kmh") or (0.0, 0.0)) if ("D1" in DRAFT or "S" in DRAFT) else None), **_e_kw)      # DRAFT D1 (vel is unused without it)
'''))
out = src
for a, b in R:
    assert out.count(a) == 1, 'anchor found %d times: %r' % (out.count(a), a[:70])
    out = out.replace(a, b)
compile(out, 'storm_tracker.py', 'exec')
open(os.path.join(H, 'engine_E', 'storm_tracker.py'), 'w').write(out)
def diff(a_path, a_label, fn):
    a = open(a_path).read().splitlines(True)
    d = ''.join(difflib.unified_diff(a, out.splitlines(True), a_label, 'edge/engine_E/storm_tracker.py'))
    open(os.path.join(H, fn), 'w').write(d); return d.count('\n')
print('draft_E.diff lines', diff(os.path.join(H, 'engine_E', 'storm_tracker_D.py'), 'drafts/engine_draft/storm_tracker.py (morning draft, md5 4da32840)', 'draft_E.diff'))
print('vs frozen lines', diff(os.path.join(H, '..', 'engine', 'storm_tracker.py'), 'engine/storm_tracker.py (frozen = live, md5 9f4c4ced)', 'draft_E_vs_frozen.diff'))
print('md5', hashlib.md5(out.encode()).hexdigest())
