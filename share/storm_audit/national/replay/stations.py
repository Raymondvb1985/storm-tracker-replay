#!/usr/bin/env python3
"""stations.py - decoder for the recorded STATION reports (stdlib only, read-only).

  python3 stations.py <day-folder> [<day-folder> ...] [--from HH] [--to HH] [--near lat,lon,km]     self-check + table (UTC hours)

Reads  <day>/stations/synop.csv.gz   Weather Service stations, raw FM-12 SYNOP via OGIMET ("wmo,yyyy,mm,dd,hh,mi,<raw>")
       <day>/stations/metar.jsonl.gz airport reports (aviationweather.gov JSON)
       /share/storm_national/stations_synop.json   position of every SYNOP station
and returns one observation (dict) per report:
  t (epoch of the observation), id, name, lat, lon, src ("synop" / "metar"), pos_doubt (True: position uncertain)
  wind_kmh, wind_dir      mean wind (10-min)
  gust_kmh, gust_kind     SYNOP section 3: 910ff = highest gust of the 10 min before the observation ("10min"),
                          911ff = highest gust of the past-weather period ("period"); the larger is kept;
                          METAR: the G.. value ("metar", only present when gusting)
                          Unit: SYNOP from the indicator iw of the YYGGiw group (0/1 = m/s, 3/4 = knots); METAR knots.
  p_msl, p_station (hPa), temp, dew (deg C)
  wx_reported             True  = the station reports present weather (SYNOP ix 1/2/4/5/7; METAR that is not AUTO
                                  with a "//" weather field): "no thunder" from it means something
                          False = it does not (SYNOP ix 3/6, automatic METAR without weather sensor): no thunder flag
                                  from such a station is NOT evidence of no thunder
  thunder                 thunderstorm at the station now or in the past hour (SYNOP ww 17, 29, 91-99; METAR TS not VCTS, RETS)
  th_min                  with thunder: 10 = thunderstorm at observation time, 60 = during the past hour (ww 29, 91-94; METAR RETS)
  thunder_vc              METAR VCTS only (8-16 km off)       thunder_past   SYNOP past weather W1/W2 = 9 (the last 1-6 h)
  hail                    SYNOP ww 27, 89, 90, 96, 99; METAR GR / GS (also RE..)        hail_maybe   SYNOP ww 87, 88, 93, 94
                          (codes that also cover snow pellets / mixed precipitation)
  rain, shower            precipitation at the station now or in the past hour (ww / wxString)
  ww                      the raw SYNOP present-weather code, or the METAR wxString
  rain_mm, rain_h         SYNOP 6RRRtR: a TOTAL over rain_h hours (1, 2, 3, 6, 9, 12, 15, 18 or 24) - not a rate.
                          0.05 = trace.  None when not sent.  (iR = 3 means "no rain": rain_mm 0.0 with rain_h None.)
  raw
STRICT: a group that cannot be decoded with confidence is left empty and counted in stats['undecoded'][reason];
values outside the sanity ranges are dropped and listed in stats['outliers'] instead of being used:
  gust 0-200 km/h, mean wind 0-150 km/h, sea-level pressure 950-1050 hPa, station pressure 550-1050 hPa,
  temperature -25..50 C, dew point not above temperature + 1 C, rain total 0-400 mm."""
import sys, os, json, gzip, calendar, time, math, collections

COORDS = '/share/storm_national/stations_synop.json'
NOAA_POS = ('68813',)                    # Robben Island: the Weather Service position is wrong, use NOAA's
TR = {'1': 6, '2': 12, '3': 18, '4': 24, '5': 1, '6': 2, '7': 3, '8': 9, '9': 15}
WW_TH = {17, 29, 91, 92, 93, 94, 95, 96, 97, 98, 99}
WW_HAIL = {27, 89, 90, 96, 99}; WW_HAILQ = {87, 88, 93, 94}
WW_RAIN = {21, 23, 24, 25, 27, 91, 92, 95, 96, 97, 99} | set(range(50, 70)) | set(range(80, 91))
WW_SH = {25, 26, 27} | set(range(80, 91))
WA_TH = {17, 90, 91, 92, 93, 94, 95, 96}; WA_HAIL = {89, 93, 96}                    # automatic stations (code 4680)
WA_RAIN = {21, 23, 24, 25} | set(range(40, 69)) | set(range(80, 85)) | {91, 92, 93, 95, 96}; WA_SH = {25} | set(range(80, 90))


def coords():
    try: S = json.load(open(COORDS))
    except Exception: return {}
    out = {}
    for k, v in S.items():
        try:
            la, lo = float(v['lat']), float(v['lon']); doubt = bool(v.get('position_doubt_km'))
            if k in NOAA_POS and v.get('noaa_lat') is not None: la, lo, doubt = float(v['noaa_lat']), float(v['noaa_lon']), False
            out[k] = ((v.get('stationName') or k).strip(), la, lo, doubt)
        except Exception: pass
    return out


def _new(t, sid, name, la, lo, src, raw, doubt=False):
    return dict(t=t, id=sid, name=name, lat=la, lon=lo, src=src, pos_doubt=doubt, wind_kmh=None, wind_dir=None, gust_kmh=None, gust_kind=None,
                p_msl=None, p_station=None, temp=None, dew=None, wx_reported=False, thunder=False, thunder_vc=False, thunder_past=False,
                th_min=None, hail=False, hail_maybe=False, rain=False, shower=False, ww=None, rain_mm=None, rain_h=None, raw=raw)


def _sane(o, k, lo, hi, stats):
    v = o.get(k)
    if v is not None and not (lo <= v <= hi):
        stats['outliers'].append('%s %s %s=%s' % (o['id'], time.strftime('%d %H:%MZ', time.gmtime(o['t'])), k, v)); o[k] = None


def _rrr(g, bad):
    """6RRRtR -> (mm, hours)"""
    if not g[1:4].isdigit() or g[4] not in TR: bad['rain group'] += 1; return None, None
    r = int(g[1:4])
    mm = 0.05 if r == 990 else (r - 990) / 10.0 if r > 990 else float(r)
    return mm, TR[g[4]]


def synop(line, C, stats):
    bad = stats['undecoded']
    p = line.strip().split(',', 6)
    if len(p) < 7: bad['line'] += 1; return None
    wmo, raw = p[0], p[6].strip()
    try: t = calendar.timegm((int(p[1]), int(p[2]), int(p[3]), int(p[4]), int(p[5]), 0))
    except Exception: bad['line'] += 1; return None
    body = raw.replace('==', '').replace('=', '').split()
    if 'NIL' in body or len(body) < 5: stats['nil'] += 1; return None
    if body[0] != 'AAXX' or len(body[1]) != 5 or body[2] != wmo: bad['header'] += 1; return None
    iw = body[1][4]
    if iw in '01': kmh = 3.6
    elif iw in '34': kmh = 1.852
    else: kmh = None
    stats['iw'][iw] += 1
    if wmo not in C: stats['no_position'][wmo] += 1; return None
    name, la, lo, doubt = C[wmo]
    o = _new(t, wmo, name, la, lo, 'synop', raw, doubt)
    g = body[3]                                        # iR ix h VV
    if len(g) != 5: bad['iRixhVV'] += 1; return o
    iR, ix = g[0], g[1]
    o['wx_reported'] = ix in '12457'; o['ix'] = ix
    if iR == '3': o['rain_mm'] = 0.0
    g = body[4]                                        # Nddff
    k = 5
    if len(g) == 5 and g[1:5].isdigit():
        dd, ff = int(g[1:3]), int(g[3:5])
        if ff == 99 and len(body) > 5 and body[5].startswith('00') and body[5][2:].isdigit(): ff = int(body[5][2:]); k = 6
        if kmh is None: bad['wind unit'] += 1
        elif dd <= 36 or dd == 99:
            o['wind_kmh'] = round(ff * kmh, 1); o['wind_dir'] = None if dd == 99 else dd * 10 % 360
        else: bad['wind'] += 1
    elif '/' not in g: bad['wind'] += 1
    sec = 1; last = 0
    for g in body[k:]:
        if g in ('333', '444', '555'): sec = int(g[0]); last = 0; continue
        if g in ('222',) or (sec == 1 and g.startswith('222') and len(g) == 5): sec = 2; continue
        if len(g) != 5: bad['group length'] += 1; continue
        if sec == 1:
            d = g[0]
            if not d.isdigit() or int(d) < last: bad['group order'] += 1; continue
            last = int(d)
            if d in '12' and g[1] in '01' and g[2:].isdigit():
                o['temp' if d == '1' else 'dew'] = (-1 if g[1] == '1' else 1) * int(g[2:]) / 10.0
            elif d == '2' and g[1] == '9': pass                                          # relative humidity
            elif d == '3' and g[1:].isdigit():
                v = int(g[1:]) / 10.0; o['p_station'] = v + 1000 if v < 100 else v
            elif d == '4' and g[1:].isdigit():
                if g[1] in '09': v = int(g[1:]) / 10.0; o['p_msl'] = v + 1000 if g[1] == '0' else v
                # else 4a3hhh: height of a pressure level (high stations) - not a pressure
            elif d == '6': o['rain_mm'], o['rain_h'] = _rrr(g, bad)
            elif d == '7':
                if not o['wx_reported']: bad['7-group from a station whose ix says none'] += 1
                elif g[1:3].isdigit():
                    ww = int(g[1:3]); o['ww'] = ww; auto = ix == '7'
                    o['thunder'] = ww in (WA_TH if auto else WW_TH); o['th_min'] = (60 if ww in (29, 91, 92, 93, 94) else 10) if o['thunder'] else None; o['hail'] = ww in (WA_HAIL if auto else WW_HAIL)
                    o['hail_maybe'] = (not auto) and ww in WW_HAILQ
                    o['rain'] = ww in (WA_RAIN if auto else WW_RAIN); o['shower'] = ww in (WA_SH if auto else WW_SH)
                    o['thunder_past'] = '9' in g[3:5]
                else: bad['weather group'] += 1
            elif '/' in g or d in '1234589': pass
        elif sec == 3:
            if g[:3] in ('910', '911'):
                if not g[3:].isdigit():
                    if '/' not in g: bad['gust group'] += 1
                    continue
                if g[3:] == '99': bad['gust >= 99 units (extra group not read)'] += 1; continue
                if kmh is None: bad['gust unit'] += 1; continue
                v = round(int(g[3:]) * kmh, 1)
                if o['gust_kmh'] is None or v > o['gust_kmh']: o['gust_kmh'] = v; o['gust_kind'] = '10min' if g[:3] == '910' else 'period'
            elif g[0] == '6' and o['rain_h'] is None and iR == '2': o['rain_mm'], o['rain_h'] = _rrr(g, bad)
    return o


def metar(j, stats):
    bad = stats['undecoded']
    try: t = int(j['obsTime']); la, lo = float(j['lat']), float(j['lon']); sid = j['icaoId']
    except Exception: bad['metar line'] += 1; return None
    raw = j.get('rawOb') or ''
    o = _new(t, sid, (j.get('name') or sid).split(',')[0], la, lo, 'metar', raw)
    num = lambda k: j[k] if isinstance(j.get(k), (int, float)) and not isinstance(j.get(k), bool) else None
    if num('wspd') is not None: o['wind_kmh'] = round(num('wspd') * 1.852, 1)
    if num('wdir') is not None: o['wind_dir'] = int(num('wdir')) % 360
    if num('wgst') is not None: o['gust_kmh'] = round(num('wgst') * 1.852, 1); o['gust_kind'] = 'metar'
    o['temp'] = num('temp'); o['dew'] = num('dewp'); o['p_msl'] = num('altim')
    wx = (j.get('wxString') or '').strip(); toks = wx.split()
    rmk = raw.split(' RMK')[0].split()
    toks_re = [x[2:] for x in rmk if x.startswith('RE') and len(x) >= 4 and x[2:].isalpha() and x.isupper()]
    auto_nowx = ' AUTO ' in raw and not wx and (' // ' in raw + ' ' or '////' in raw)
    o['wx_reported'] = not auto_nowx; o['ww'] = (wx + (' ' + ' '.join('RE' + x for x in toks_re) if toks_re else '')).strip() or None
    here = [x for x in toks if not x.startswith('VC')] + toks_re
    o['thunder'] = any('TS' in x for x in here); o['th_min'] = (10 if any('TS' in x for x in toks if not x.startswith('VC')) else 60) if o['thunder'] else None; o['thunder_vc'] = (not o['thunder']) and any(x.startswith('VC') and 'TS' in x for x in toks)
    o['hail'] = any(('GR' in x or 'GS' in x) for x in here)
    o['rain'] = any(('RA' in x or 'DZ' in x) for x in here); o['shower'] = any('SH' in x for x in here)
    return o


def load(folders, t0=None, t1=None):
    """-> (observations sorted by time, stats).  folders: day folders; t0/t1 epoch limits on the observation time."""
    C = coords()
    stats = dict(undecoded=collections.Counter(), outliers=[], nil=0, iw=collections.Counter(), no_position=collections.Counter(), reports=collections.Counter(), files_missing=[])
    obs = {}
    for d in folders:
        f = os.path.join(d, 'stations', 'synop.csv.gz')
        try:
            with gzip.open(f, 'rt', errors='replace') as g:
                for ln in g:
                    if not ln.strip(): continue
                    stats['reports']['synop'] += 1
                    try: o = synop(ln, C, stats)
                    except Exception: stats['undecoded']['synop crash'] += 1; o = None
                    if o: obs[('s', o['id'], o['t'])] = o
        except (OSError, EOFError): stats['files_missing'].append(f)
        f = os.path.join(d, 'stations', 'metar.jsonl.gz')
        try:
            with gzip.open(f, 'rt', errors='replace') as g:
                for ln in g:
                    try: j = json.loads(ln)
                    except Exception: stats['undecoded']['metar line'] += 1; continue
                    stats['reports']['metar'] += 1
                    o = metar(j, stats)
                    if o: obs[('m', o['id'], o['t'])] = o
        except (OSError, EOFError): stats['files_missing'].append(f)
    out = []
    for o in obs.values():
        if (t0 is not None and o['t'] < t0) or (t1 is not None and o['t'] > t1): continue
        _sane(o, 'gust_kmh', 0, 200, stats); _sane(o, 'wind_kmh', 0, 150, stats); _sane(o, 'p_msl', 950, 1050, stats)
        _sane(o, 'p_station', 550, 1050, stats); _sane(o, 'temp', -25, 50, stats); _sane(o, 'rain_mm', 0, 400, stats)
        if o['gust_kmh'] is None: o['gust_kind'] = None
        if o['dew'] is not None and (o['temp'] is None or o['dew'] > o['temp'] + 1 or o['dew'] < -40):
            if o['temp'] is not None: stats['outliers'].append('%s %s dew=%s temp=%s' % (o['id'], time.strftime('%d %H:%MZ', time.gmtime(o['t'])), o['dew'], o['temp']))
            o['dew'] = None
        out.append(o)
    out.sort(key=lambda o: (o['t'], o['id']))
    return out, stats


def wxword(o):
    w = []
    if o['thunder']: w.append('THUNDER')
    if o['thunder_vc']: w.append('thunder nearby')
    if o['hail']: w.append('HAIL')
    if o['hail_maybe']: w.append('hail?')
    if o['shower']: w.append('shower')
    elif o['rain']: w.append('rain')
    if o['thunder_past'] and not o['thunder']: w.append('thunder earlier')
    return ', '.join(w) or ('-' if o['wx_reported'] else 'no weather sensor')


def main():
    a = sys.argv[1:]; fl = [x for x in a if os.path.isdir(x)]
    if not fl: print(__doc__); return
    opt = lambda n, d=None: a[a.index('--' + n) + 1] if '--' + n in a else d
    obs, st = load(fl)
    print('reports read: %s; decoded observations %d (synop %d, metar %d); NIL %d; stations: synop %d, metar %d' % (dict(st['reports']), len(obs),
          sum(o['src'] == 'synop' for o in obs), sum(o['src'] == 'metar' for o in obs), st['nil'], len(set(o['id'] for o in obs if o['src'] == 'synop')), len(set(o['id'] for o in obs if o['src'] == 'metar'))))
    print('SYNOP wind unit indicator iw:', dict(st['iw']), '(0/1 = m/s, 3/4 = knots)')
    for src in ('synop', 'metar'):
        L = [o for o in obs if o['src'] == src]
        print('%-5s fields decoded of %d: ' % (src, len(L)) + ', '.join('%s %d' % (k, sum(o[k] is not None for o in L)) for k in ('wind_kmh', 'gust_kmh', 'temp', 'dew', 'p_msl', 'p_station', 'rain_mm', 'rain_h', 'ww'))
              + '; reports weather %d, thunder %d, thunder nearby %d, thunder earlier %d, hail %d, hail? %d, rain %d, shower %d' % tuple(sum(bool(o[k]) for o in L) for k in ('wx_reported', 'thunder', 'thunder_vc', 'thunder_past', 'hail', 'hail_maybe', 'rain', 'shower')))
    print('undecoded:', dict(st['undecoded']) or 'nothing'); print('outliers dropped:', st['outliers'] or 'none'); print('stations without a position:', dict(st['no_position']) or 'none')
    if st['files_missing']: print('missing files:', st['files_missing'])
    h0, h1 = int(opt('from', 0)), int(opt('to', 24)); near = opt('near', '-25.866,28.155,70').split(',')
    la0, lo0, r = float(near[0]), float(near[1]), float(near[2])
    print('\nobservations within %.0f km of %.3f, %.3f, %02d-%02d UTC:' % (r, la0, lo0, h0, h1))
    print('%-9s %-5s %-6s %-22s %5s %5s %-7s %5s %5s %7s %-11s %-30s %s' % ('time UTC', 'src', 'id', 'name', 'wind', 'gust', 'kind', 'temp', 'dew', 'p msl', 'rain total', 'weather', 'code'))
    f = lambda v, p='%.0f': '-' if v is None else p % v
    for o in obs:
        d = math.hypot((o['lat'] - la0) * 110.57, (o['lon'] - lo0) * 111.32 * math.cos(math.radians(la0)))
        hh = time.gmtime(o['t']).tm_hour
        if d > r or not (h0 <= hh < h1): continue
        print('%-9s %-5s %-6s %-22s %5s %5s %-7s %5s %5s %7s %-11s %-30s %s' % (time.strftime('%d %H:%M', time.gmtime(o['t'])), o['src'], o['id'], o['name'][:22] + ('*' if o['pos_doubt'] else ''),
              f(o['wind_kmh']), f(o['gust_kmh']), o['gust_kind'] or '-', f(o['temp'], '%.1f'), f(o['dew'], '%.1f'), f(o['p_msl'], '%.1f'),
              '-' if o['rain_mm'] is None else ('%.1f mm/%s h' % (o['rain_mm'], o['rain_h']) if o['rain_h'] else 'none'), wxword(o), o['ww'] if o['ww'] is not None else ''))


if __name__ == '__main__':
    main()
