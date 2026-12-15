"""engine/rules.py - the RULE COPY: level + alert rules of the live engine as a plain function with switches ("variants").

MIRRORS: /homeassistant/shell/storm_tracker.py md5 19cdf7a63dd676bceeeba1471f07894f (file of 2026-12-10 15:53) - the same
file as ./storm_tracker.py beside this one (see SYNC.txt).  It is replay10.py (review_2026-12-10/replay) in its `rec` mode
with `sync`, cut down to what a national replay can use, and fed from rows the sandboxed engine itself produced at the
virtual place (natlib.compact).  Because the rows come from the engine, the copy takes the engine's own inputs where
replay10 had to estimate them from 10-min-late pictures and logs:
   lit8 / lit8_ts   the engine's own "backed lightning within 8 km" clock          (replay10: rebuilt from the 2-min log)
   px5              the engine's own count of active lightning within 5 km (a5+a5u) (replay10: lightning picture)
   over_home        the engine's own flag, used alone as the live code does        (replay10: full files at Home, text elsewhere,
                    OR-ed with "a tracked storm is on course" - that OR is NOT in the live code and is dropped here)
   closing          the engine's own closing speed for the radar-rain-only rule, or rebuilt from its own velocity and bearing when
                    the engine dropped it from the output                          (replay10: recomputed from the headline)
   level 1          also "thunder in the forecast" and a developing cell heading in (replay10: lightning within 75 km only)
Everything from "---- announcements ----" down is replay10 line for line.

WHY IT EXISTS when the sandbox already runs the real engine: a drafted rule change can be scored on every recorded place
with one switch and no second engine run.  Limit: the rows were made under the UNCHANGED rules; a variant that would
change which storms the engine keeps tracking (its near-miss line depends on the announced level) is only approximated.

Standard switch set (BASE) = the live rules:  Bv1,Xnoedge,gB,gC,gE,gG,sync
Variants on record:   Xeta32   draft of 2026-12-10 (review_2026-12-10/change): second-storm release only for a storm on the
                               movement tracking that is due within 32 min
                      Xgap<N>, Xstrong, Xgs, Xkm15, Xann3, Xedge15   further release conditions (4 Dec)
                      Bwarm, Baway   halves of the radar-rain-only rule;  En20  strike backing for lightning within 5 km
                      remove a live rule: drop gB / gC / gE / gG from the set, or add nohold / nolatch / nointens / noclear /
                      noradar / nonm (old behaviour of that rule, as in replay10)"""
import math, copy, collections

BASE = 'Bv1,Xnoedge,gB,gC,gE,gG,sync'
ENGINE_MD5 = '7f1a3334707e2103dad7200bc8e04d4d'
COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
BAND = lambda km: 0 if km <= 5 else 1 if km <= 15 else 2 if km <= 30 else 3 if km <= 50 else 4 if km <= 100 else 5


def flagset(variant=''):
    """'' -> BASE;  '+Xeta32' adds;  '-gG' removes;  several separated by commas;  a list without +/- replaces BASE."""
    fl = set(BASE.split(','))
    parts = [p for p in variant.split(',') if p]
    if parts and not any(p[0] in '+-' for p in parts): return set(parts)
    for p in parts:
        if p[0] == '+': fl.add(p[1:])
        elif p[0] == '-': fl.discard(p[1:])
    return fl


def replay(rows, FL, lat, lon, strikes=()):
    """rows: natlib.compact rows of ONE place in time order.  strikes: [(ts, lat, lon)] near the place, time order (only the
    Xgs variant reads them).  -> dict(alerts, logged, runs, released, facts)"""
    on = lambda f: f not in FL
    kx_ = 111.32 * math.cos(math.radians(lat))
    en_site = lambda p: ((p[1] - lon) * kx_, (p[0] - lat) * 110.57)
    S = dict(ann=0, ann_ts=0, clear_since=None, peak=0, cd_fired=99, lv2=0, ann_over=False, over_home=False, band=9, prev_level=0, prev_hail='low',
             warn=None, last_notify=0, band_far=None)
    alerts = []; runs = []; logged = []; REL = []; FACT = []
    for r in rows:
        t = r['ts']; mo = r.get('motion') or {}
        tr = copy.deepcopy(r.get('tracked') or [])
        sat = r.get('sat') or {}; saws = r.get('saws') or {}; nk = r.get('nearest_km'); lic = r.get('li') or {}
        n8, n20 = sat.get('n8') or 0, sat.get('n20') or 0
        lit8_ts = r.get('lit8_ts') or 0
        lit8 = bool(r.get('lit8'))
        px5 = (r.get('a5') or 0) + (r.get('a5u') or 0) > 0; unb = False
        if 'gE' in FL and px5 and not (lit8 or n8 >= 1 or ('En20' in FL and n20 >= 1)): px5 = False; unb = True
        overhead = any(c['kind'] == 'now' for c in tr) or px5
        over_src = 'cell/px5' if overhead else ''
        sat_over = bool(sat.get('over')); sat_cloud = sat_over and not lit8
        if sat_cloud: sat_over = False
        if sat_over:
            if not overhead: over_src = 'sat'
            overhead = True
        nm = lambda c: c.get('kind') == 'near'; eta_ = lambda c: c['eta_min'] if c.get('eta_min') is not None else 999; cpa_ = lambda c: c['cpa_km'] if c.get('cpa_km') is not None else 99
        nm_max = 90 if (on('nonm') and S['ann'] >= 2) else 60
        trk = [c for c in tr if not (nm(c) and eta_(c) > nm_max and not c.get('stalled'))]
        real = overhead or any(((not nm(c)) or (cpa_(c) <= 8 and eta_(c) <= 30)) and not c.get('stalled') for c in trk)
        concern = bool(trk) or overhead
        saws_hit = bool(saws and not saws.get('stale') and (saws.get('over_now') or saws.get('hit30')) and nk is not None and nk <= 30)
        rro = False
        if 'gB' in FL and saws_hit:
            clo = mo.get('closing_kmh')
            if clo is None:                    # the engine removes closing_kmh from its output when no storm is of concern: rebuild it (line 1747)
                clo = 0; v = mo.get('vel_kmh'); sp_ = mo.get('speed_kmh') or 0
                if v is None and sp_ and mo.get('heading') is not None:
                    v = [sp_ * math.sin(math.radians(mo['heading'])), sp_ * math.cos(math.radians(mo['heading']))]
                b_ = mo.get('bearing')
                if b_ is None and r.get('compass') in COMPASS: b_ = COMPASS.index(r['compass']) * 22.5       # rows made before 'bearing' was stored
                if v is not None and sp_ >= 5 and b_ is not None and nk:
                    clo = round(-(nk * math.sin(math.radians(b_)) * v[0] + nk * math.cos(math.radians(b_)) * v[1]) / max(nk, 0.1))
            aw_ = clo < 0 and nk > 10; wm_ = sat.get('t15') is not None and sat['t15'] > -45
            if 'Bwarm' in FL: aw_ = False
            if 'Baway' in FL: wm_ = False
            if (wm_ and (saws.get('over_now') or aw_)) if 'Bv1' in FL else (aw_ or wm_):
                saws_hit = False; rro = True
        soft_eta = None
        if not concern and sat.get('eta') is not None: soft_eta = sat['eta']
        elif not concern and saws_hit:
            if on('noradar'): soft_eta = 0 if (saws.get('over_now') and nk <= 10) else 30
            else: soft_eta = 0 if saws.get('over_now') else 30
        soft = soft_eta is not None
        if soft: concern = True
        cloud_near = bool(sat_cloud and nk is not None and nk <= 20)
        if cloud_near: concern = True
        cell_km = min([c['km'] for c in trk] + ([0] if overhead else []) + ([nk if nk is not None else 20] if (soft or cloud_near) else [])) if concern else None
        cell_max = max([c.get('max') or 0 for c in trk] + [(r.get('max10') or 0) if overhead else 0]) if concern else 0
        intense = cell_max >= 0.55 or (sat_over and (sat.get('t15') or 0) <= -62)
        gust = r.get('gust') or 0; hail = r.get('hail') or 'low'
        level = 1 if ((nk is not None and nk <= 75) or r.get('thunder') or r.get('dev_toward')) else 0
        big = False
        if concern:
            level = 2
            soon = bool(overhead or any(c.get('eta_min') is not None and c['eta_min'] <= 45 and c['km'] <= 40 and not c.get('stalled') for c in trk) or (soft and soft_eta <= 45 and cell_km <= 40))
            big = bool((intense or gust >= 50 or hail == 'likely') and soon)
            if (real or (soft and sat.get('eta') is not None)) and (big or (cell_km <= 25 and soon and (intense or gust >= 50 or hail != 'low'))): level = 3
            if overhead: level = 4
        over_home = bool(r.get('over_home'))          # live: L.get("over_home") alone (lines 3035 / 3057 / 3209)
        prim = trk[0] if trk else None
        s_km = prim['km'] if prim else nk
        if 'sync' in FL:
            s_km = prim['km'] if (prim and not overhead) else nk
            cb = BAND(s_km) if s_km is not None else 9
            if sat_over: cb = 0
        else:
            cb = BAND(s_km) if s_km is not None else 9
            if overhead: cb = 0
        # ---- announcements ----
        ann_prev = S['ann']
        S['lv2'] = S['lv2'] + 1 if level >= 2 else 0
        S['lvh'] = (S.get('lvh', []) + [1 if level >= 2 else 0])[-6:]          # the engine keeps the last 6 RUNS (replay10: last 11 min of 5-min snapshots)
        real_trk = any(c.get('kind') in ('now', 'hit') and not c.get('stalled') for c in trk)
        if 'gC' in FL: debounce = bool(level == 2 and ann_prev < 2 and not real_trk and sum(S['lvh']) < 2)
        elif 'nohold' in FL: debounce = False
        else: debounce = bool(level == 2 and ann_prev < 2 and S['lv2'] < 2)
        if 'gG' in FL:
            if S['ann_over']:
                S.setdefault('ann_over_ts', t)
                ow_ = [c for c in trk if c.get('eta_min') is not None and not c.get('stalled') and (c['kind'] in ('now', 'hit') or (c['kind'] == 'near' and (c.get('cpa_km') if c.get('cpa_km') is not None else 99) <= 8))]
                def gsn_(c):
                    k_ = 0
                    pts_ = [en_site(p) for p in (c.get('near_pos'), c.get('pos')) if p]
                    for ts, la, lo in strikes:
                        if ts > t: break
                        if t - ts <= 15 * 60:
                            se, sn = en_site((la, lo))
                            if any(math.hypot(se - e, sn - n) <= 20 for e, n in pts_): k_ += 1
                    return k_
                base_ = bool(ow_) and (not overhead) and lit8_ts > S['ann_over_ts'] and t - lit8_ts > 30 * 60
                gap_ = (t - lit8_ts) / 60.0
                ok_ = base_
                for f_ in FL:
                    if f_.startswith('Xgap'): ok_ = ok_ and gap_ >= int(f_[4:])
                if 'Xstrong' in FL: ok_ = ok_ and any(c.get('strength') == 'strong' or (c.get('max') or 0) >= 0.5 for c in ow_)
                if 'Xgs' in FL: ok_ = ok_ and any(gsn_(c) >= 2 for c in ow_)
                if 'Xkm15' in FL: ok_ = ok_ and any(c['km'] >= 15 for c in ow_)
                if 'Xann3' in FL: ok_ = ok_ and S['ann'] < 3
                if 'Xnoedge' in FL: ok_ = ok_ and any(not c.get('fromEdge') for c in ow_)
                if 'Xeta32' in FL: ok_ = ok_ and any((not c.get('fromEdge')) and c['eta_min'] <= 32 for c in ow_)   # draft 2026-12-10
                if 'Xedge15' in FL: ok_ = ok_ and any((not c.get('fromEdge')) or c['km'] >= 15 for c in ow_)
                if base_:
                    FACT.append(dict(t=t, released=bool(ok_), min_since_lit8=round(gap_), ann=S['ann'],
                                     storms=[dict(id=c.get('id'), kind=c['kind'], km=c['km'], eta=c['eta_min'], max=c.get('max'), edge=bool(c.get('fromEdge'))) for c in ow_]))
                if ok_:
                    S['ann_over'] = False; S.pop('ann_over_ts', None); S['cd_fired'] = 99; REL.append(t)
            else: S.pop('ann_over_ts', None)
        pre_over = S['ann_over']; retry = False
        if debounce: pass
        elif level >= ann_prev: S['ann'] = level; S['ann_ts'] = t
        elif t - S['ann_ts'] > 30 * 60:
            S['ann'] = level; S['ann_ts'] = t
            if level < 2:
                S['cd_fired'] = 99
                if on('nolatch'): S['ann_over'] = False
        title = None
        if debounce: pass
        elif level > ann_prev and level >= 2: title = ['', '', 'Storm approaching', 'SEVERE storm warning', 'Storm overhead'][level]
        elif level >= 2 and cb < S['band']: title = 'Storm closer'
        elif level >= 2 and over_home and not S['over_home'] and not (on('nolatch') and S['ann_over']): title = 'Storm heading for your home'
        elif hail == 'likely' and S['prev_hail'] != 'likely' and level >= 2: title = 'Hail warning'
        elif level <= 1 and S['peak'] >= 2:
            if not S['clear_since']: S['clear_since'] = t
            elif t - S['clear_since'] > 20 * 60:                                   # ALLCLEAR_MIN 30 -> 20 (2026-12-14, with the engine)
                title = 'Storm has passed'; S['peak'] = 0; S['clear_since'] = None; S['ann'] = level; S['ann_ts'] = t; S['ann_over'] = False
        if on('nolatch') and title and title != 'Storm has passed' and over_home: S['ann_over'] = True
        if on('noclear'):
            if level >= 2 and (overhead or S['lv2'] >= 2 or any(c.get('kind') in ('now', 'hit') and not c.get('stalled') for c in trk)): S['clear_since'] = None
        elif level >= 2: S['clear_since'] = None
        if not ('gC' in FL and debounce): S['peak'] = max(S['peak'], level)
        siren_ok = bool(big or hail in ('likely', 'possible'))
        a_siren = bool(title in ('SEVERE storm warning', 'Storm overhead', 'Storm heading for your home', 'Hail warning') and siren_ok)
        ce = [c['eta_min'] for c in trk if c.get('eta_min') is not None and not c.get('stalled') and (c['kind'] in ('now', 'hit') or (c['kind'] == 'near' and (c.get('cpa_km') or 99) <= 8))]
        eta_now = 0 if overhead else (min(ce) if ce else soft_eta)
        stage = None
        if level >= 2 and eta_now is not None:
            stage = 0 if eta_now <= 2 else 5 if eta_now <= 6 else 10 if eta_now <= 11 else 15 if eta_now <= 16 else 30 if eta_now <= 32 else 60 if eta_now <= 62 else None
        if title == 'Storm has passed': S['cd_fired'] = 99
        cd = None; cd_siren = False
        if stage is not None and stage < S['cd_fired'] and not ('gC' in FL and debounce):
            S['cd_fired'] = stage; cd = 'STORM IMMINENT' if stage == 0 else 'Storm in about %d min' % stage
            cd_siren = bool(stage in (0, 5, 10, 15, 30) and siren_ok)
            if stage == 0 and on('nolatch'): S['ann_over'] = True
        # intensifying
        IRK = {"none": 0, "weak": 1, "moderate": 2, "intense": 3, "extreme": 4}
        irk = IRK.get(r.get('intensity') or 'none', 0)
        top_ = (tr[0] if tr else None) if 'sync' in FL else prim
        if on('nointens') and top_: irk = max(irk, {"strong": 3, "moderate": 2, "weak": 1}.get(top_.get('strength'), 0))
        snap_now = {"i": irk, "h": {"low": 0, "possible": 1, "likely": 2}[hail], "s": bool(big), "g": round(gust)}
        pre_warn = dict(S['warn']) if S['warn'] else None
        if title == 'Storm has passed' or level < 2:
            if (level < 2 and not S['clear_since']) or title == 'Storm has passed': S['warn'] = None
        elif cd or not S['warn']:
            S['warn'] = snap_now
        else:
            ws = S['warn']; why = []
            if snap_now['s'] and not ws['s']: why.append('severe')
            if snap_now['i'] > ws['i'] and snap_now['i'] >= 2: why.append('lightning %d' % snap_now['i'])
            if snap_now['h'] > ws['h']: why.append('hail %s' % hail)
            if snap_now['g'] >= ws['g'] + 15: why.append('gusts')
            if why:
                S['warn'] = {k: max(snap_now[k], ws[k]) for k in snap_now}
                cd = 'Storm intensifying [%s]' % ', '.join(why); cd_siren = siren_ok
        # quiet period
        cand = []
        if title and cd:
            if title in ('Hail warning', 'Storm has passed'): logged.append((t, cd, 'merged')); cd = None
            else:
                logged.append((t, title, 'merged')); retry = retry or title == 'Storm heading for your home'; title = None
        if title: cand.append((title, a_siren))
        if cd: cand.append((cd, cd_siren))
        for nm_, sir in cand:
            new_hail = hail == 'likely' and S['prev_hail'] != 'likely'
            urgent = nm_ in ('STORM IMMINENT', 'Hail warning', 'Storm has passed') or new_hail
            if not urgent and t - S['last_notify'] < 9 * 60:
                if nm_.startswith('Storm intensifying') and pre_warn: S['warn'] = pre_warn
                logged.append((t, nm_, 'quiet')); retry = retry or nm_ == 'Storm heading for your home'
            else:
                S['last_notify'] = t
                # fewer sirens (2026-12-14, draft N1, with the engine): one ordinary siren per storm period, again after 60 min
                if nm_ == 'Storm has passed': S['siren_ts'] = 0
                elif sir:
                    t0_ = nm_.split(' [')[0]
                    ok_s = t0_ in ('STORM IMMINENT', 'Storm overhead', 'Hail warning') or new_hail or t - (S.get('siren_ts') or 0) > 60 * 60
                    if ok_s:      # second source (2026-12-14, draft G1, with the engine): radar within 25 km / reaches in 60 min, or a ground strike within 25 km (imminent: 15 km) in 30 min
                        gd_ = min([math.hypot((la_ - lat) * 110.57, (lo_ - lon) * kx_) for ts_, la_, lo_ in strikes if t - 1800 <= ts_ <= t - 30 and abs(la_ - lat) < 0.6] or [999])      # (2026-12-15: the engine gets a strike 30 s after it fell - natlib strike_lat; without this 3 sirens differed in the audit of 14 Dec)
                        rad_ = bool(saws and not saws.get('stale'))
                        rk_ = saws.get('nearest_km') if (rad_ and saws.get('nearest_km') is not None) else 999
                        rh_ = bool(rad_ and (saws.get('over_now') or saws.get('hit30') or saws.get('hit60')))
                        if t0_ == 'STORM IMMINENT': ok_s = gd_ <= 15
                        elif not (t0_ in ('Storm overhead', 'Hail warning') or hail != 'low'): ok_s = rk_ <= 25 or rh_ or gd_ <= 25
                    if ok_s: S['siren_ts'] = t
                    else: sir = False
                alerts.append(dict(t=t, title=nm_.split(' [')[0], why=nm_, siren=bool(sir), level=level, hail=hail, eta=eta_now,
                                   prim=('%s %s km %s %s eta %s%s' % (prim.get('id'), prim.get('km'), prim.get('compass'), prim.get('kind'), prim.get('eta_min'), ' edge' if prim.get('fromEdge') else '')) if prim else (over_src or 'radar/satellite')))
        # band memory
        if level >= 2 and cb > S['band']:
            if S['band_far'] is None: S['band_far'] = t
            nb = cb if t - S['band_far'] > 30 * 60 else S['band']
        else:
            S['band_far'] = None
            nb = cb if level >= 2 else (S['band'] if S['ann'] >= 2 else 9)
        if 'gC' in FL and retry:
            if not pre_over: S['ann_over'] = False
            over_home_st = False
        else: over_home_st = over_home
        S.update(band=nb, prev_level=level, prev_hail=hail, over_home=over_home_st)
        runs.append(dict(t=t, level=level, eng=r.get('level'), overhead=overhead, src=over_src, eta=eta_now, big=big, unb=unb, rro=rro))
    return dict(alerts=alerts, logged=logged, runs=runs, released=REL, facts=FACT)
