#!/usr/bin/env python3
"""Run a list of draft-replay jobs on a GitHub runner.  usage: runjob.py release|edge id1,id2,...
Results land in the queue's own results/ and rows/ folders (uploaded by the workflow).  Nothing live is touched."""
import sys, os, json, time, traceback
q, ids = sys.argv[1], [x for x in sys.argv[2].split(',') if x]
d = '/share/storm_audit/review_2026-12-13_false/' + q
sys.path.insert(0, d)
drv = __import__('edrv' if q == 'edge' else 'rdrv')
jobs = {x['id']: x for x in json.load(open(d + '/jobs.json'))}
bad = 0
for i in ids:
    t0 = time.time()
    try:
        drv.job(jobs[i]); print('%s ok %.0f s' % (i, time.time() - t0), flush=True)
    except Exception as e:
        bad += 1; print('%s CRASH %r\n%s' % (i, e, traceback.format_exc()[-1500:]), flush=True); drv._day.clear()
sys.exit(1 if bad else 0)
