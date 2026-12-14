#!/usr/bin/env python3
"""rqueue.py - the queue of the DRAFT R replays (ground-strike release; written 2026-12-13 night; copy of ../release/rqueue.py).  ONE process, one place-night after the other, lowest
priority.  Needs no agent and no session.  Launch (safe to repeat; a second launch leaves while the first is alive):

   setsid nohup nice -n 19 python3 /share/storm_audit/review_2026-12-13_false/release/rqueue.py >> /share/storm_audit/review_2026-12-13_false/release/queue.log 2>&1 &

  - jobs.json = the job list in the order of work (one job = one place x one night with its variants; see rdrv.py).
    A job whose results/<id>.json exists is skipped, so the queue can be stopped and started as often as needed.
    The job in hand when it stops is lost and redone on the next launch (results are written whole).
  - it runs alongside the edge queue (../edge/equeue.py) but steps back while the 1-minute load is above 6 or less than
    1200 MB of memory is available.
  - it WAITS (sleeps, no computing) while the nightly audit runs (/share/storm_audit/national/nightly/heartbeat younger
    than 150 s) and every day between 20:45 and 21:10, so it never competes with the audit even if launched early.
  - --until HH:MM  stop for good at that clock time today.   A file STOP in this folder stops it too.
  - progress.json {done, total, job, updated}; queue.log; queue.heartbeat (touched every ~10 s while alive).
  - when every job has a result: rsum.py writes the tables (results_summary.txt / .json) and DONE is written.
Nothing here touches the live engine, Home Assistant or the audit's folders.  No notifications, no network."""
import sys, os, json, time, traceback
os.environ['TZ'] = 'SAST-2'; time.tzset(); sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
BEATF, LOCK = os.path.join(HERE, 'queue.heartbeat'), os.path.join(HERE, 'queue.lock')
NIGHTLY = '/share/storm_audit/national/nightly/heartbeat'
UNTIL = None
SMOKE = '--smoke' in sys.argv                        # self-test of this script on a tiny job list: no waiting, writes SMOKE_OK instead of DONE
JOBSF = sys.argv[sys.argv.index('--jobs') + 1] if '--jobs' in sys.argv else os.path.join(HERE, 'jobs.json')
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
    import rdrv as edrv
    last = [0.0]; cur = ['']; why = ['']
    def beat():
        now = time.time()
        if now - last[0] < 10: return
        while True:
            now = time.time(); last[0] = now
            open(BEATF, 'w').write(str(int(now)))
            if os.path.exists(os.path.join(HERE, 'STOP')): raise edrv.Stop('STOP file')
            if UNTIL and now >= UNTIL: raise edrv.Stop('--until reached')
            hmn = time.strftime('%H:%M')
            if SMOKE: return
            if (age(NIGHTLY) < 150 or '20:45' <= hmn < '21:10') and not os.path.exists(os.path.join(HERE, 'ALONGSIDE')):      # ALONGSIDE file (owner's go-ahead 14 Dec): run beside the audit
                if why[0] != 'nightly audit': log('waiting: the nightly audit has the machine (or it is 20:45-21:10)')
                why[0] = 'nightly audit'; time.sleep(30); continue          # the nightly audit has the machine: wait
            # it runs ALONGSIDE the edge queue (two low-priority processes on four cores), but steps back when the machine is
            # busy or short of memory: 1-minute load above 6, or under 1200 MB of memory available
            try: ld = os.getloadavg()[0]
            except Exception: ld = 0
            try: ma = [int(l.split()[1]) for l in open('/proc/meminfo') if l.startswith('MemAvailable')][0] // 1024
            except Exception: ma = 9999
            if ld > 6.0 or ma < 1200:
                if not why[0].startswith('busy'): log('waiting: busy machine (load %.1f, %d MB free)' % (ld, ma))
                why[0] = 'busy machine (load %.1f, %d MB free)' % (ld, ma); time.sleep(30); continue
            if why[0]: log('resuming after waiting for: %s' % why[0]); why[0] = ''
            return
    edrv.BEAT[0] = beat
    jobs = json.load(open(JOBSF))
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
                log('%-30s runs %4d %5.0f s  live rules: alerts %s false %s arrivals %s | %s' % (j['id'], res['runs'], time.time() - t0, b.get('alerts', 0) - b.get('passed', 0), b.get('false', 0), b.get('arrivals', 0),
                    ' '.join('%s:%s' % (kk, 'same' if x.get('same') else '%d/%d/%.0fs%s' % (x['counts'].get('alerts', 0) - x['counts'].get('passed', 0), x['counts'].get('false', 0), x['secs'], '' if x.get('differs') else '(=)')) for kk, x in res['v'].items() if kk != 'base')))
            if k + 1 == len(todo) or todo[k + 1].get('step') != j.get('step'):
                try:
                    import rsum; rsum.main(); log('step %s finished: summary written (results_summary.txt)' % j.get('step'))
                except Exception as e: log('interim summary failed %r' % e)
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
            import rsum; rsum.main(); open(os.path.join(HERE, 'SMOKE_OK' if SMOKE else 'DONE'), 'w').write(time.strftime('%Y-%m-%d %H:%M:%S'))
            log('all jobs done; summary written')
        except Exception as e:
            open(os.path.join(HERE, 'FAILED'), 'w').write('%r %s' % (e, traceback.format_exc()[-800:])); log('summary FAILED %r' % e)
    else:
        log('%d jobs left' % len(left))
        if not stopped:                      # went through the whole list but some jobs crashed: tables for the rest, and FAILED names them
            try:
                import rsum; rsum.main()
            except Exception as e: log('summary failed %r' % e)
            open(os.path.join(HERE, 'FAILED'), 'w').write('%s: no result for %d jobs (see CRASH lines in queue.log; launch again to retry): %s' % (time.strftime('%Y-%m-%d %H:%M:%S'), len(left), ' '.join(left)))


if __name__ == '__main__':
    main()
