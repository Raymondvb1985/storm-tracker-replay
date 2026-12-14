#!/usr/bin/env python3
"""make_draft_R.py - builds engine_R/storm_tracker.py from this evening's draft copy (engine_R/storm_tracker_E.py =
edge/engine_E/storm_tracker.py, md5 634b837c: the frozen engine + the unset D and E switches) by exact text replacements,
and writes draft_R.diff (against that copy) and draft_R_vs_frozen.diff (against the frozen engine 9f4c4ced).
NOT LIVE.  Writes only in this folder."""
import os, sys, difflib, hashlib
H = os.path.dirname(os.path.abspath(__file__))
src = open(os.path.join(H, 'engine_R', 'storm_tracker_E.py')).read()
assert hashlib.md5(src.encode()).hexdigest().startswith('634b837c'), 'not the evening draft E copy'
R = []
# 1 ---- switches and settings
R.append(('''E_LOG = []
''', '''E_LOG = []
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
'''))
# 2 ---- ground-quiet, worked out right after the "lightning within 8 km" hold
R.append(('''    L["lit8"] = bool(lit8)
''', '''    L["lit8"] = bool(lit8)
    # ===== DRAFT R: ground-quiet (see the switch notes at the top) =====
    _rq = False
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
'''))
# 3 ---- R1: a storm listed as "over your home now" is not a storm of concern while ground-quiet
R.append(('''    tracked = [c_ for c_ in tracked_all if not (_nm(c_) and _eta(c_) > _nm_max and not c_.get("stalled"))]
''', '''    tracked = [c_ for c_ in tracked_all if not (_nm(c_) and _eta(c_) > _nm_max and not c_.get("stalled"))]
    if _rq and "R1" in DRAFT:                         # DRAFT R1
        tracked = [c_ for c_ in tracked if c_.get("kind") != "now"]
        L["over_home"] = False; L.pop("over_eta_min", None)
'''))
# 4 ---- R3: the deep cloud with lightning within 20 km
R.append(('''    cloud_near = bool(sat_cloud and nk is not None and nk <= 20)     # deep cloud overhead with lightning close by: a storm of concern
''', '''    cloud_near = bool(sat_cloud and nk is not None and nk <= 20)     # deep cloud overhead with lightning close by: a storm of concern
    if cloud_near and _rq and "R3" in DRAFT:          # DRAFT R3
        cloud_near = False
        L["r_quiet"] = (L.get("r_quiet") or "") + "R3"
'''))
# 5 ---- R2: the backup recommendation
R.append(('''    B["recommended"] = bool(trigger or held)
''', '''    # DRAFT R2: ground-quiet and nothing left but satellite-over-you evidence = no backup recommendation
    _r2 = bool(_rq and "R2" in DRAFT and not soft and not any(c_.get("kind") != "now" for c_ in tracked))
    if _r2:
        trigger = False; held = False
    B["recommended"] = bool(trigger or held)
'''))
R.append(('''    st["rec"] = B["recommended"]
''', '''    if _r2:
        B["r_released"] = True
        B["reason"] = ("No ground lightning within %d km for %d minutes and nothing heading in - backup not needed "
                       "(storm cloud may still be overhead)." % (R_KM, R_MIN))
    st["rec"] = B["recommended"]
'''))
# 6 ---- P: the parked second-storm release draft of 10 Dec, as a switch
R.append(('''                     and not c_.get("fromEdge") for c_ in tracked)
        if (_onway and not overhead_now and st.get("lit8_ts", 0) > st["ann_over_ts"] and time.time() - st.get("lit8_ts", 0) > 30 * 60):
''', '''                     and not c_.get("fromEdge")
                     # DRAFT P (= the parked draft of 2026-12-10): the release also needs that storm inside the 30-minute stage
                     and ("P" not in DRAFT or c_["eta_min"] <= 32) for c_ in tracked)
        if DRAFT & R_PSW and not overhead_now and st.get("lit8_ts", 0) > st["ann_over_ts"] and time.time() - st.get("lit8_ts", 0) > 30 * 60:
            # note for the replay tool: a release the live rule makes (or would make) on this run that P refuses
            _ow = [c_ for c_ in tracked if (c_.get("kind") in ("hit", "now") or (c_.get("kind") == "near" and (c_.get("cpa_km") if c_.get("cpa_km") is not None else 99) <= 8))
                   and c_.get("eta_min") is not None and not c_.get("stalled") and not c_.get("fromEdge")]
            if _ow and not any(c_["eta_min"] <= 32 for c_ in _ow): DRAFT_BITE.add("P")
        if (_onway and not overhead_now and st.get("lit8_ts", 0) > st["ann_over_ts"] and time.time() - st.get("lit8_ts", 0) > 30 * 60):
'''))
out = src
for a, b in R:
    assert out.count(a) == 1, 'anchor found %d times: %r' % (out.count(a), a[:70])
    out = out.replace(a, b)
compile(out, 'storm_tracker.py', 'exec')
open(os.path.join(H, 'engine_R', 'storm_tracker.py'), 'w').write(out)
def diff(a_path, a_label, fn):
    a = open(a_path).read().splitlines(True)
    d = ''.join(difflib.unified_diff(a, out.splitlines(True), a_label, 'release/engine_R/storm_tracker.py'))
    open(os.path.join(H, fn), 'w').write(d); return d.count('\n')
print('draft_R.diff lines', diff(os.path.join(H, 'engine_R', 'storm_tracker_E.py'), 'edge/engine_E/storm_tracker.py (evening draft E copy, md5 634b837c; = frozen engine while no switch is set)', 'draft_R.diff'))
print('vs frozen lines', diff(os.path.join(H, '..', 'engine', 'storm_tracker.py'), 'engine/storm_tracker.py (frozen = live, md5 9f4c4ced)', 'draft_R_vs_frozen.diff'))
print('md5', hashlib.md5(out.encode()).hexdigest())
