#!/usr/bin/env python3
"""equeue.py - the queue of the DRAFT E replays (2026-12-13 evening).  ONE process, one place-night after the other, lowest
priority.  Needs no agent and no session.  Launch (safe to repeat; a second launch leaves while the first is alive):

   setsid nohup nice -n 19 python3 /share/storm_audit/review_2026-12-13_false/edge/equeue.py >> /share/storm_audit/review_2026-12-13_false/edge/queue.log 2>&1 &

  - jobs.json = the job list in the order of work (one job = one place x one night with its variants; see edrv.py).
    A job whose results/<id>.json exists is skipped, so the queue can be stopped and started as often as needed.
    The job in hand when it stops is lost and redone on the next launch (results are written whole).
  - it WAITS (sleeps, no computing) while the nightly audit runs (/share/storm_audit/national/nightly/heartbeat younger
    than 150 s) and every day between 20:45 and 21:10, so it never competes with the audit even if launched early.
  - --until HH:MM  stop for good at that clock time today.   A file STOP in this folder stops it too.
  - progress.json {done, total, job, updated}; queue.log; queue.heartbeat (touched every ~10 s while alive).
  - when every job has a result: esum.py writes the tables (results_summary.txt / .json) and DONE is written.
Nothing here touches the live engine, Home Assistant or the audit's folders.  No notifications, no network."""
import sys, os, json, time, traceback
os.environ['TZ'] = 'SAST-2'; time.tzset(); sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
BEATF, LOCK = os.path.join(HERE, 'queue.heartbeat'), os.path.join(HERE, 'queue.lock')
NIGHTLY = '/share/storm_audit/national/nightly/heartbeat'
UNTIL = None
if '--until' in sys.argv:
    h, m = map(int, sys.argv[sys.argv.index('--until') + 1].split(':')); lt = time.localtime()
    UNTIL = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, m, 0, 0, 0, -1))


def log(*a):
    s = time.strftime('%Y-%m-%d %H:%M:%S ') + ' '.join(str(x) for x in a)
    print(s, flush=True)


def age(p):
    try: return time.time() - os.path.getmtime(p)
    except OSError: return 1e9


def main():
    try: os.nice(19)
    except Exception: pass
    if age(BEATF) < 150:
        log('another runner is alive (heartbeat %.0f s old): leaving' % age(BEATF)); return
    open(LOCK, 'w').write(json.dumps(dict(pid=os.getpid(), started=time.strftime('%Y-%m-%d %H:%M:%S'))))
    open(BEATF, 'w').write(str(int(time.time())))
    import edrv
    last = [0.0]; cur = ['']
    def beat():
        now = time.time()
        if now - last[0] < 10: return
        while True:
            now = time.time(); last[0] = now
            open(BEATF, 'w').write(str(int(now)))
            if os.path.exists(os.path.join(HERE, 'STOP')): raise edrv.Stop('STOP file')
            if UNTIL and now >= UNTIL: raise edrv.Stop('--until reached')
            hmn = time.strftime('%H:%M')
            if age('/share/storm_audit/review_2026-12-13_false/release/queue.heartbeat') < 150:
                time.sleep(30); continue          # one extra process at a time: the release queue goes first
            if (age(NIGHTLY) < 150 or '20:45' <= hmn < '21:10') and not os.path.exists(os.path.join(HERE, 'ALONGSIDE')):
                time.sleep(30); continue          # the nightly audit has the machine: wait
            return
    edrv.BEAT[0] = beat
    jobs = json.load(open(os.path.join(HERE, 'jobs.json')))
    rd = os.path.join(HERE, 'results'); os.makedirs(rd, exist_ok=True)
    todo = [j for j in jobs if not os.path.exists(os.path.join(rd, j['id'] + '.json'))]
    log('runner %d: %d jobs, %d to do%s' % (os.getpid(), len(jobs), len(todo), (' until ' + time.strftime('%H:%M', time.localtime(UNTIL))) if UNTIL else ''))
    stopped = None
    for k, j in enumerate(todo):
        try:
            beat(); t0 = time.time()
            json.dump(dict(done=len(jobs) - len(todo) + k, total=len(jobs), job=j['id'], updated=time.strftime('%Y-%m-%d %H:%M:%S')), open(os.path.join(HERE, 'progress.json'), 'w'))
            res = edrv.job(j)
            if res:
                b = res['v']['base']['counts']
                log('%-28s runs %4d %5.0f s  base alerts %s false %s arr %s | take-ups %s bites %s | %s' % (j['id'], res['runs'], time.time() - t0, b.get('alerts', 0) - b.get('passed', 0), b.get('false', 0), b.get('arrivals', 0),
                    res['n_takeup'], res['n_bite'], ' '.join('%s:%s' % (kk, ('=' + x['alias']) if x.get('alias') else 'same' if x.get('same') else '%d/%d/%.0fs' % (x['counts'].get('alerts', 0) - x['counts'].get('passed', 0), x['counts'].get('false', 0), x['secs'])) for kk, x in res['v'].items() if kk != 'base')))
        except edrv.Stop as e:
            stopped = str(e); log('stopped: %s (job in hand %s is not saved)' % (e, j['id'])); break
        except Exception as e:
            log('%s CRASH %r %s' % (j['id'], e, traceback.format_exc()[-800:])); edrv._day.clear()
    left = [j['id'] for j in jobs if not os.path.exists(os.path.join(rd, j['id'] + '.json'))]
    json.dump(dict(done=len(jobs) - len(left), total=len(jobs), job=None, stopped=stopped, updated=time.strftime('%Y-%m-%d %H:%M:%S')), open(os.path.join(HERE, 'progress.json'), 'w'))
    try: os.remove(BEATF)
    except OSError: pass
    if not left and not stopped:
        try:
            import esum; esum.main(); open(os.path.join(HERE, 'DONE'), 'w').write(time.strftime('%Y-%m-%d %H:%M:%S'))
            log('all jobs done; summary written')
        except Exception as e:
            open(os.path.join(HERE, 'FAILED'), 'w').write('%r %s' % (e, traceback.format_exc()[-800:])); log('summary FAILED %r' % e)
    else:
        log('%d jobs left' % len(left))


if __name__ == '__main__':
    main()
