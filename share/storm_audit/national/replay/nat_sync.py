#!/usr/bin/env python3
"""nat_sync.py - ONE-STEP RE-SYNC of the frozen engine copy with the live engine (read-only on the live side).

  python3 nat_sync.py            show whether engine/ still mirrors the live engine
  python3 nat_sync.py --apply    copy the live storm_tracker.py + storm_tuning.json into engine/ (old copy kept as *.prev)

The sandbox (natlib.Sandbox) always runs engine/storm_tracker.py, so after --apply every replay is "as coded today".
The RULE COPY engine/rules.py cannot be synced by machine: after a sync run nat_replay.py on a test day and read the
"copy=engine" column / the first lines of nat_score.py - any difference there is a rule the copy no longer mirrors.  When
they agree again, set ENGINE_MD5 in engine/rules.py to the new md5."""
import sys, os, hashlib, shutil, time, difflib
HERE = os.path.dirname(os.path.abspath(__file__)); E = os.path.join(HERE, 'engine'); LIVE = '/homeassistant/shell'
md5 = lambda p: hashlib.md5(open(p, 'rb').read()).hexdigest() if os.path.exists(p) else None
sys.path.insert(0, E)
import rules
out = []
for f in ('storm_tracker.py', 'storm_tuning.json'):
    a, b = md5(os.path.join(LIVE, f)), md5(os.path.join(E, f))
    out.append('%-18s live %s   copy %s   %s' % (f, a, b, 'same' if a == b else 'DIFFERENT'))
    if a != b and f.endswith('.py') and b:
        d = list(difflib.unified_diff(open(os.path.join(E, f)).read().splitlines(), open(os.path.join(LIVE, f)).read().splitlines(), lineterm='', n=0))
        out.append('   %d changed lines (first 40):' % sum(1 for x in d if x[:1] in '+-' and x[:3] not in ('+++', '---')))
        out += ['   ' + x[:150] for x in d[:40]]
    if a != b and '--apply' in sys.argv and a:
        if b: shutil.copyfile(os.path.join(E, f), os.path.join(E, f + '.prev'))
        shutil.copyfile(os.path.join(LIVE, f), os.path.join(E, f)); out.append('   -> copied')
m = md5(os.path.join(E, 'storm_tracker.py'))
out.append('rule copy engine/rules.py mirrors %s : %s' % (rules.ENGINE_MD5, 'same as the engine copy' if rules.ENGINE_MD5 == m else 'NOT the engine copy - check copy=engine in a replay, then update ENGINE_MD5'))
print('\n'.join(out))
if '--apply' in sys.argv:
    open(os.path.join(E, 'SYNC.txt'), 'a').write('\n%s  nat_sync.py --apply\n' % time.strftime('%Y-%m-%d %H:%M') + '\n'.join(out) + '\n')
