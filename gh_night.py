#!/usr/bin/env python3
"""Replay places of a nightly audit on a GitHub runner, exactly as nightly.py does on the Pi (same do_place, same engine copy
of the night, same recording).  usage: gh_night.py <night> name1,name2,...   ->  lines.jsonl (one result line per place)"""
import sys, os, json, time, traceback
night, names = sys.argv[1], [x for x in sys.argv[2].split(',') if x]
ROOT = '/share/storm_audit/national/nightly'; ND = os.path.join(ROOT, night)
sys.path.insert(0, ROOT)
import nightly as NL
NL.beat = lambda *a, **k: None                       # no lock, no heartbeat here
sys.path.insert(0, NL.REP); sys.path.insert(0, os.path.join(NL.REP, 'engine')); sys.path.insert(0, os.path.join(NL.NAT, 'regions'))
import natlib as N
N.no_network()
import rules as R
import nat_score as S
from regions import region
state = json.load(open(os.path.join(ND, 'state.json'))); w = NL.window(night)
assert all(w[k] == state[k] for k in ('W0', 'W1', 'A0', 'A1', 'RS')), 'window differs from the night state'
t0 = time.time()
day = N.Day(state['folders'], verbose=False, t_from=w['RS'] - 7200, t_to=w['W1'] + 900, tick=lambda *a, **k: None); day.cache = False
day.li_all()
nr = NL.Near(day.strikes, w['RS'] - 6000, w['W1'] + 900)
ef = os.path.join(ND, 'engine', 'storm_tracker.py'); sb = N.Sandbox(day, eng_file=ef)
plan = {p[0]: p for p in json.load(open(os.path.join(ND, 'plan.json')))}
print('day loaded %.0f s, %d strikes' % (time.time() - t0, len(day.strikes)), flush=True)
with open('lines.jsonl', 'w') as f:
    for nm in names:
        p = plan[nm]; t1 = time.time()
        try: res = NL.do_place(p[:4], day, sb, nr.times(p[2], p[3]), w, N, R, S, region, float('inf'))
        except Exception as e:
            res = dict(name=p[0], set=p[1], lat=p[2], lon=p[3], crash=repr(e)[:200] + ' | ' + traceback.format_exc()[-300:]); sb = N.Sandbox(day, eng_file=ef)
        f.write(json.dumps(res, separators=(',', ':')) + '\n'); f.flush()
        print('%s %.0f s%s' % (nm, time.time() - t1, ' CRASH ' + res['crash'] if 'crash' in res else ''), flush=True)
