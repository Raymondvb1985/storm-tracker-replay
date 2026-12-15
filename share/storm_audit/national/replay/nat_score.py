#!/usr/bin/env python3
"""nat_score.py - score a nat_replay.py result per place and per region.

  python3 nat_score.py <out-folder> [<out-folder> ...] [--variant +Xeta32] [--variant ...] [--per-place] [--json FILE] [--list]

Rows of the table, for every region and for all places together:
  engine          the alerts the sandboxed engine itself issued (the rules as coded)
  copy            the same day through the rule copy engine/rules.py with the standard switches - must equal "engine"
  copy <variant>  the rule copy with a drafted change switched on (see the head of engine/rules.py)

DEFINITIONS
  arrival            first ground strike within 8 km of the place after 40 min without one (owner's definition).  An arrival
                     less than 90 min after the start of the replay window is "window-limited": shown, not used for the
                     60 / 30 min percentages.
  first-alert lead   minutes from the first announcement of any kind (not "Storm has passed") to the arrival; negative =
                     after it (up to 20 min after counts).  Only announcements of the SAME warning episode count: looking
                     back from the arrival, at most 150 min, and not past a spell of 30+ min in which the level stayed
                     below "Approaching" (an alert for an earlier storm that was followed by half an hour of calm is not
                     a warning for this arrival).  first-siren lead: same, sirens only.
  early >= 60        an announcement of any kind at least 60 min before the arrival (owner's ~1-hour EARLY warning)
  confirmed >= 30    an announcement that names a storm on course - a countdown ("Storm in about N min", STORM IMMINENT),
                     "Storm heading for your home", SEVERE, "Storm overhead", or anything with the siren - at least 30 min
                     before the arrival (owner's ~30-minute CONFIRMED warning)
  travel / growth    travel = lightning (ground strike or strong satellite lightning) already within 28 km of the place
                     20-40 min before the arrival, i.e. within reach at 40 km/h; growth = nothing that near: the storm
                     grew or jumped there.  Cheap separation, no tracking.
  alert verdicts     the 4 Dec definitions as coded in replay10.judge: storm-arrival there = 2+ strong satellite-lightning
                     pixels within 8 km after 40 min without; present = that, or a ground strike within 8 km, from 15 min
                     before to 10 min after the alert; false = no such arrival within 120 min and not present; duplicate =
                     second "ok" alert of the same kind for the same arrival; early / late / correct as there.
                     (No rain gauge at virtual places: the "rain rising at the Home station" part of "present" is absent.)
  false, none near   false AND no ground strike and no 2+ strong pixels within 10 km from 15 min before to 120 min after
                     (owner: a strong storm passing within 8-10 km is not a false alarm)
  open               a "false" alert in the last 120 min of the window - not judgeable yet, not counted as false
  TWO-TIER (2026-12-13)  a SECOND scorecard next to the one above ("strict"), which stays as it is.  Every alert the strict card
                     does not call false keeps its verdict.  A strict-false alert is judged again by the class of its text
                     (alert_class): SPECIFIC = any alert with the siren, countdowns under 45 min, "Storm closer", "heading for
                     your home", IMMINENT, overhead, intensifying, SEVERE, hail and unknown texts - it is good ("ok/ground")
                     when a ground strike falls within 8 km from 15 min before to 120 min after it.  HEADS-UP = "Storm
                     approaching" and the 1-hour countdown without siren - good by the same strike within 8 km, or a
                     "fair/near-miss" heads-up when a ground strike falls within 15 km or a picture shows 2+ strong pixels
                     within 15 km in that window.  Counters: t2_false, t2_false_sirens, t2_false_far, t2_ok_ground,
                     t2_near_miss, hu / sp (alerts per class), hu_false / sp_false (strict), hu_t2_false / sp_t2_false,
                     t2_places (score_place calls that carry these counters).  Each alert row gets the two-tier verdict as a
                     5th field.  duplicate / late / early / open / all-clear and everything about arrivals are untouched.
  all-clear          "Storm has passed": minutes after the last lightning within 8 km; late = more than 60 min"""
import sys, os, json, gzip, math, time, bisect, collections
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, 'engine'))
import natlib as N
import rules as R
try:
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'regions'))
    from regions import region as REGION
    REG_SRC = 'regions.py'
except Exception:
    REGION = lambda la, lo: 'all'
    REG_SRC = 'stub (no ../regions/regions.py): every place is region "all"'
CONF = ('Storm in about', 'STORM IMMINENT', 'Storm heading for your home', 'SEVERE storm warning', 'Storm overhead')
HEADSUP = ('Storm approaching',)                # two-tier: texts that are a heads-up when sent without the siren
HEADSUP_MIN = 45                                # two-tier: "Storm in about N min" is a heads-up from this N on (the 1-hour notice)


def alert_class(title, siren=0):
    """two-tier class of an alert text: 'P' all-clear, 'H' heads-up, 'S' specific (also every unknown text and every siren)"""
    if title == 'Storm has passed': return 'P'
    if siren: return 'S'
    if title in HEADSUP: return 'H'
    if title.startswith('Storm in about'):
        try: return 'H' if int(title.split()[3]) >= HEADSUP_MIN else 'S'
        except Exception: return 'S'
    return 'S'
med = lambda v: (sorted(v)[len(v) // 2] if v else None)


class Truth:
    def __init__(self, day, la, lo, t0, t1):
        self.t0, self.t1 = t0, t1
        kx = 111.32 * math.cos(math.radians(la))
        self.gs = sorted((ts, math.hypot((a - la) * 110.57, (o - lo) * kx)) for ts, a, o in day.strikes if abs(a - la) < 0.6 and abs(o - lo) < 0.7)
        self.gs = [(ts, d) for ts, d in self.gs if d <= 60]
        Xc = int((lo - N.LI_LON0) / N.LI_RES); Yc = int((N.LI_LAT0 - la) / N.LI_RES); W = 16
        self.li = []                                   # (picture time, strong px within 8 km, within 10 km, nearest strong km within ~33 km)
        self.li15 = []                                 # (picture time, strong px within 15 km) - two-tier heads-up rule
        for ts in day.li_ts:
            if not (t0 - 3600 <= ts <= t1 + 1): continue
            n8 = n10 = n15 = 0; nearest = None
            for (x, y), v in day.li_crop(ts, Xc - W, Yc - W, 2 * W + 1, 2 * W + 1).items():
                if v < 0.35: continue
                d = math.hypot(((Xc - W + x + 0.5) * N.LI_RES + N.LI_LON0 - lo) * kx, (N.LI_LAT0 - (Yc - W + y + 0.5) * N.LI_RES - la) * 110.57)
                if d <= 8: n8 += 1
                if d <= 10: n10 += 1
                if d <= 15: n15 += 1
                if nearest is None or d < nearest: nearest = d
            self.li.append((ts, n8, n10, nearest)); self.li15.append((ts, n15))
        g8 = [ts for ts, d in self.gs if d <= 8]
        self.arr = []                                   # owner arrivals: [first, last] ground strike within 8 km, 40-min gaps
        for ts in g8:
            if not self.arr or ts - self.arr[-1][1] >= 2400: self.arr.append([ts, ts])
            self.arr[-1][1] = ts
        self.arr = [a for a in self.arr if t0 <= a[0] <= t1]
        self.arr4 = []; last = None                     # 4 Dec arrivals: 2+ strong px within 8 km
        for ts, n8, n10, _ in self.li:
            if n8 >= 2:
                if last is None or ts - last >= 2400: self.arr4.append([ts, ts])
                self.arr4[-1][1] = ts; last = ts
        self.arr4 = [a for a in self.arr4 if a[0] >= t0]

    def li_n(self, a, b, km): return max([(x[1] if km == 8 else x[2]) for x in self.li if a <= x[0] <= b] or [0])
    def gs_n(self, a, b, km): return sum(1 for ts, d in self.gs if a <= ts <= b and d <= km)
    def present(self, t): return self.li_n(t - 900, t + 600, 8) >= 2 or self.gs_n(t - 900, t + 600, 8) >= 1
    def near(self, t): return self.li_n(t - 900, t + 7200, 10) >= 2 or self.gs_n(t - 900, t + 7200, 10) >= 1
    def last8(self, t):
        v = [ts for ts, d in self.gs if d <= 8 and ts <= t] + [x[0] for x in self.li if x[1] >= 2 and x[0] <= t]
        return max(v) if v else None
    def how(self, a0):
        d = [dd for ts, dd in self.gs if a0 - 2400 <= ts <= a0 - 1200] + [x[3] for x in self.li if a0 - 2400 <= x[0] <= a0 - 1200 and x[3] is not None]
        if a0 - 2400 < self.t0 - 3600: return '?'
        return 'travel' if d and min(d) <= 28 else 'growth'

    def judge2(self, a, strict):                        # two-tier card: strict = this alert's verdict on the strict card
        if strict.split('/')[0] != 'false': return strict
        t = a['t']
        if self.gs_n(t - 900, t + 7200, 8) >= 1: return 'ok/ground'
        if alert_class(a['title'], a['siren']) == 'H' and (self.gs_n(t - 900, t + 7200, 15) >= 1 or max([n for ts, n in self.li15 if t - 900 <= ts <= t + 7200] or [0]) >= 2):
            return 'fair/near-miss'
        return strict

    def judge(self, a):                                 # replay10.judge
        t, ti = a['t'], a['title']
        nxt = [x for x in self.arr4 if x[0] >= t - 300]
        cur = [x for x in self.arr4 if x[0] - 300 <= t <= x[1] + 900]
        lead = round((nxt[0][0] - t) / 60) if nxt else None
        here = self.present(t)
        if ti == 'Storm has passed': return 'passed', lead
        if ti in ('Storm overhead', 'STORM IMMINENT'):
            if here: return 'correct', lead
            if lead is not None and lead <= 20: return 'early', lead
            return 'false', lead
        if cur and t > cur[0][0] + 600 and (ti.startswith('Storm in about') or ti in ('Storm approaching', 'Storm heading for your home')): return 'late', lead
        if (lead is not None and lead <= 120) or here: return 'ok', lead
        return 'false', lead


def score_place(tr, alerts, lv=(), count=None):
    """alerts: [dict(t, title, siren)] in time order -> counters + per-arrival list"""
    c = collections.Counter(); seen = {}; al = []
    c['t2_places'] = 1
    for a in alerts:
        if count and not (count[0] <= a['t'] <= count[1]): continue      # outside the scored window: used for the leads below, not counted
        v, lead = tr.judge(a)
        if v == 'ok':
            nxt = [x for x in tr.arr4 if x[0] >= a['t'] - 300]
            k = (nxt[0][0] if nxt else 0, a['title'])
            if k in seen: v = 'duplicate'
            seen[k] = 1
        if v == 'false' and a['t'] > tr.t1 - 7200: v = 'open'
        far = v == 'false' and not tr.near(a['t'])
        c['alerts'] += 1; c['sirens'] += bool(a['siren']); c[v] += 1; c['false_far'] += far
        if v == 'false' and a['siren']: c['false_sirens'] += 1
        if v == 'passed':
            l8 = tr.last8(a['t'])
            if l8 is not None:
                m = round((a['t'] - l8) / 60); c['clear_n'] += 1; c['clear_late'] += m > 60; c.setdefault('clear_min', []); c['clear_min'].append(m)
        vs = v + ('/none near' if far else ''); v2 = tr.judge2(a, vs); cl = alert_class(a['title'], a['siren'])      # two-tier card (the strict one above is untouched)
        if cl != 'P':
            c['hu' if cl == 'H' else 'sp'] += 1
            if v == 'false':
                c['hu_false' if cl == 'H' else 'sp_false'] += 1
                if v2 == 'ok/ground': c['t2_ok_ground'] += 1
                elif v2 == 'fair/near-miss': c['t2_near_miss'] += 1
                else:
                    c['t2_false'] += 1; c['hu_t2_false' if cl == 'H' else 'sp_t2_false'] += 1; c['t2_false_far'] += far
                    if a['siren']: c['t2_false_sirens'] += 1
        al.append([N.hm(a['t']), a['title'], int(bool(a['siren'])), vs, v2])
    ev = []
    hi = [t for t, l in lv if (l or 0) >= 2]
    prev_end = None
    for a0, a1 in tr.arr:
        # 2026-12-14 (owner: "fix the scorecard"): arrivals are cut wherever the ground strikes within 8 km pause for 40 min.  When
        # the engine held the place at level 2 or higher on EVERY run between the previous arrival and this one, no all-clear
        # was given and the person was still under the same warning: this is the same storm going on, not a new arrival.  It
        # is kept in the list (cont = True) but not counted as an arrival, as unwarned or in the leads.
        gap = [l for t, l in lv if prev_end is not None and prev_end < t < a0]
        cont = bool(prev_end is not None and len(gap) >= max(3, (a0 - prev_end) / 180 * 0.6) and all((l or 0) >= 2 for l in gap))
        prev_end = a1
        if cont:
            ev.append(dict(arrive=N.hm(a0), until=N.hm(a1), how='continues', limited=False, first_alert_lead=None, first_siren_lead=None, early60=False, confirmed30=False,
                           cleared=any(a['title'] == 'Storm has passed' and a['t'] > a1 for a in alerts), clear_due=False, cont=True, n8=tr.gs_n(a0, a0 + 1800, 8)))
            c['arr_cont'] += 1; continue
        h = [t for t in hi if t <= a0 + 1200]
        ep = a0
        if h and a0 - h[-1] <= 1800:
            ep = h[-1]
            for t in reversed(h[:-1]):
                if ep - t > 2100: break
                ep = t
        pre = [a for a in alerts if max(a0 - 9000, ep - 600) <= a['t'] <= a0 + 1200 and a['title'] != 'Storm has passed']
        fa = min([a['t'] for a in pre], default=None); fs = min([a['t'] for a in pre if a['siren']], default=None)
        lim = a0 - tr.t0 < 5400
        e = dict(arrive=N.hm(a0), until=N.hm(a1), how=tr.how(a0), limited=lim, first_alert_lead=None if fa is None else round((a0 - fa) / 60),
                 first_siren_lead=None if fs is None else round((a0 - fs) / 60),
                 early60=any(a0 - a['t'] >= 3600 for a in pre),
                 confirmed30=any(a0 - a['t'] >= 1800 and (a['siren'] or a['title'].startswith(CONF)) for a in pre),
                 cleared=any(a['title'] == 'Storm has passed' and a['t'] > a1 for a in alerts), clear_due=a1 + 5400 <= tr.t1,
                 n8=tr.gs_n(a0, a0 + 1800, 8))        # 2026-12-15: ground strikes within 8 km in the half hour from the arrival (1 = a single stray strike)
        ev.append(e)
        c['arrivals'] += 1; c['arr_' + e['how']] += 1
        if lim: c['arr_limited'] += 1
        else:
            c['arr_full'] += 1; c['early60'] += e['early60']; c['conf30'] += e['confirmed30']
        c['warned'] += fa is not None and fa <= a0; c['sirened'] += fs is not None and fs <= a0
        if fa is not None: c.setdefault('leads', []); c['leads'].append(e['first_alert_lead'])
        if fs is not None: c.setdefault('sleads', []); c['sleads'].append(e['first_siren_lead'])
        if e['clear_due'] and not e['cleared']: c['clear_missing'] += 1
    return c, ev, al


def add(a, b):
    for k, v in b.items():
        if isinstance(v, list): a.setdefault(k, []); a[k] += v
        else: a[k] = a.get(k, 0) + v


HEAD = ('%-13s %-16s %5s %5s %-11s | %-9s %-9s %-11s %-9s | %-9s %-10s | %6s %6s %5s %5s %4s %5s %4s %4s | %-14s' % (
    'region', 'rules', 'place', 'arriv', 'travel/grow', 'warned', 'lead med', 'early>=60', 'conf>=30', 'sirened', 'siren lead',
    'alerts', 'sirens', 'false', 'f.far', 'dup', 'early', 'late', 'open', 'all-clear n/late/missing/med'))


def line(reg, rules, n, c):
    f = lambda k: c.get(k, 0)
    return '%-13s %-16s %5d %5d %-11s | %-9s %-9s %-11s %-9s | %-9s %-10s | %6d %6d %5d %5d %4d %5d %4d %4d | %d/%d/%d/%s' % (
        reg[:13], rules[:16], n, f('arrivals'), '%d/%d%s' % (f('arr_travel'), f('arr_growth'), ('/?%d' % f('arr_?')) if f('arr_?') else ''),
        '%d/%d' % (f('warned'), f('arrivals')), '%s min' % med(c.get('leads') or []) if c.get('leads') else '-',
        '%d/%d' % (f('early60'), f('arr_full')), '%d/%d' % (f('conf30'), f('arr_full')),
        '%d/%d' % (f('sirened'), f('arrivals')), '%s min' % med(c.get('sleads') or []) if c.get('sleads') else '-',
        f('alerts'), f('sirens'), f('false'), f('false_far'), f('duplicate'), f('early'), f('late'), f('open'),
        f('clear_n'), f('clear_late'), f('clear_missing'), med(c.get('clear_min') or []))


def main():
    args = sys.argv[1:]; outs = []; variants = []; i = 0
    while i < len(args):
        if args[i] == '--variant': variants.append(args[i + 1]); i += 2
        elif args[i] == '--json': jf = args[i + 1]; i += 2
        elif args[i].startswith('--'): i += 1
        else: outs.append(args[i]); i += 1
    if not outs: print(__doc__); return
    jf = sys.argv[sys.argv.index('--json') + 1] if '--json' in sys.argv else os.path.join(outs[0], 'score.json')
    rulesets = [('engine', None), ('copy', '')] + [('copy ' + v, v) for v in variants]
    tot = collections.OrderedDict(); per = []; days = {}; cmp_ = [0, 0, 0, 0]; nplace = collections.Counter()
    for out in outs:
        meta = json.load(open(os.path.join(out, 'run.json')))
        day = days.get(meta['folder']) or N.Day(meta['folder'], verbose=False); days[meta['folder']] = day
        for ln in open(os.path.join(out, 'places.jsonl')):
            p = json.loads(ln); la, lo = p['lat'], p['lon']
            rows = [json.loads(x) for x in gzip.open(os.path.join(out, 'rows', p['name'] + '.jsonl.gz'), 'rt')]
            tr = Truth(day, la, lo, meta['t0'], meta['t1'])
            reg = REGION(la, lo); nplace[reg] += 1; nplace['ALL'] += 1
            near = [s for s in day.strikes if abs(s[1] - la) < 1.5 and abs(s[2] - lo) < 1.5]
            rec = dict(name=p['name'], lat=la, lon=lo, region=reg, day=meta['day'], runs=p['runs'], tile_edge_km=p.get('tile_edge_km'), has_tile=p.get('has_tile'),
                       arrivals4=[[N.hm(a), N.hm(b)] for a, b in tr.arr4], rules={})
            for label, var in rulesets:
                if var is None:
                    alerts = [dict(t=e['t'], title=e['title'], siren=e['siren']) for e in p['engine_log'] if e['sent'] and not e['rain']]
                    lv = [(r['ts'], r['level']) for r in rows]
                else:
                    cp = R.replay(rows, R.flagset(var), la, lo, near); alerts = cp['alerts']; lv = [(x['t'], x['level']) for x in cp['runs']]
                    if var == '':
                        cmp_[0] += sum(1 for x in cp['runs'] if x['level'] == x['eng']); cmp_[1] += len(cp['runs'])
                        ea = [(e['t'], e['title'], e['siren']) for e in p['engine_log'] if e['sent'] and not e['rain']]
                        ca = [(a['t'], a['title'], a['siren']) for a in alerts]
                        cmp_[2] += len(set(ea) & set(ca)); cmp_[3] += len(set(ea) | set(ca))
                c, ev, al = score_place(tr, alerts, lv)
                rec['rules'][label] = dict(counts={k: v for k, v in c.items()}, arrivals=ev, alerts=al)
                for rg in (reg, 'ALL'): add(tot.setdefault((rg, label), {}), c)
            per.append(rec)
    L = []
    L.append('NATIONAL REPLAY SCORE   %s   (%d places; regions from %s)' % (', '.join(sorted(set(r['day'] for r in per))), len(per), REG_SRC))
    L.append('rule copy against the sandboxed engine on these places: level equal on %d of %d runs (%.1f %%); alerts in common %d of %d (%.0f %%)' % (
        cmp_[0], cmp_[1], 100.0 * cmp_[0] / max(1, cmp_[1]), cmp_[2], cmp_[3], 100.0 * cmp_[2] / max(1, cmp_[3])))
    L.append(''); L.append(HEAD); L.append('-' * len(HEAD))
    regs = sorted(set(k[0] for k in tot if k[0] != 'ALL')) + ['ALL']
    for rg in regs:
        if rg == 'ALL' and len(regs) == 2 and regs[0] == 'all': continue
        for label, var in rulesets: L.append(line(rg, label, nplace[rg], tot[(rg, label)]))
        L.append('')
    L.append('columns: warned / sirened = arrivals with an announcement / a siren BEFORE the first ground strike within 8 km; early>=60 and conf>=30 out of the')
    L.append('arrivals that are not window-limited; f.far = false with nothing within 10 km; all-clear = sent / later than 60 min / due but never sent / median min.')
    if '--per-place' in sys.argv or '--list' in sys.argv:
        for r in per:
            L.append('')
            L.append('%s  %.3f %.3f  region %s  runs %d  cloud tile edge %s km%s' % (r['name'], r['lat'], r['lon'], r['region'], r['runs'], r['tile_edge_km'], '' if r['has_tile'] else '  NO CLOUD TILE'))
            for label, var in rulesets:
                x = r['rules'][label]
                L.append('   %-14s arrivals: %s' % (label, ' ; '.join('%s%s %s first alert %s, siren %s, early60 %s, conf30 %s' % (
                    e['arrive'], '(window-limited)' if e['limited'] else '', e['how'], e['first_alert_lead'], e['first_siren_lead'], 'Y' if e['early60'] else 'n', 'Y' if e['confirmed30'] else 'n') for e in x['arrivals']) or 'none'))
                if '--list' in sys.argv:
                    for a in x['alerts']: L.append('        %s  %-30s %-5s %s' % (a[0], a[1], 'SIREN' if a[2] else '', a[3]))
    txt = '\n'.join(L); print(txt)
    json.dump(dict(regions={'%s|%s' % k: v for k, v in tot.items()}, places=per, copy_check=cmp_, region_source=REG_SRC), open(jf, 'w'))
    open(os.path.splitext(jf)[0] + '.txt', 'w').write(txt + '\n')


if __name__ == '__main__':
    main()
