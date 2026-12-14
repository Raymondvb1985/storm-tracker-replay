#!/usr/bin/env python3
"""ci.py - the three steps of one runner job in the PUBLIC repo.  Everything it prints is safe for a public log:
numbers, seconds, ok/FAILED - never a job id, place, date, coordinate, path, label or traceback.

  ci.py prepare ORDER_ID INDEX [--blobs DIR] [--root /]     needs STORM_DATA_KEY, DATA_REMOTE, DATA_SSH_KEY
        fetch + unseal the order (the encrypted job list of this dispatch), then fetch + unseal what chunk INDEX needs
        (day folders, the night's engine copy/plan/state, a queue's jobs.json) to /share/...
  ci.py run INDEX [--root /] [--out DIR]                                     NO key in this step
        run the chunk's command (runjob.py / gh_night.py, unchanged) with ALL of its output captured into
        DIR/runner_log.txt (which goes into the encrypted result); print one opaque line per finished job.
  ci.py seal INDEX --to FILE [--root /] [--out DIR]                          needs STORM_DATA_KEY
        pack + encrypt the chunk's result files + runner_log.txt + status.json into FILE (label results/<order id>/<index>)

ORDER (written on the Pi, sealed with `seal.py order`; unsealed to /share/_order/order.json):
  {"id": "<hex>", "chunks": [ {"argv": ["runjob.py", "release", "id1,id2"],
                               "needs": ["day/2026-12-10", "day/2026-12-11", "night/2026-12-11", "inputs/release"],
                               "collect": [["/share/storm_audit/review_2026-12-13_false/release/results", "results"],
                                           ["/share/storm_audit/review_2026-12-13_false/release/rows", "rows"]]}, .. ]}
  DIR defaults to $RUNNER_TEMP/out, blobs are downloaded to $RUNNER_TEMP/blobs.  --root exists for offline tests."""
import sys, os, json, time, re, subprocess
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sealbox as SB
import seal_results as SR

ALLOW = ('runjob.py', 'gh_night.py')                  # the only programs an order may start
TMP = os.environ.get('RUNNER_TEMP') or '/tmp'


def opt(argv, name, default=None):
    return argv[argv.index(name) + 1] if name in argv else default


def order_chunk(root, index):
    o = json.load(open(os.path.join(root, 'share/_order/order.json')))
    return o, o['chunks'][int(index)]


GITHUB_HOST = 'github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl'   # GitHub's published host key (api.github.com/meta)


def fetch(names, blobs, release=None):
    """sealed blobs -> blobs folder.  They live in a PRIVATE store repository, one blob per branch b/<name>, read with a
    read-only deploy key: DATA_REMOTE (ssh address of the store) and DATA_SSH_KEY (the key) come from Actions secrets.
    The key file exists only while this function runs.  Nothing it prints names a blob."""
    os.makedirs(blobs, exist_ok=True)
    names = [n for n in names if not os.path.exists(os.path.join(blobs, n))]
    if not names: return
    if not all(re.fullmatch(r'[0-9a-f]{24}\.seal', n) for n in names): raise SB.SealError('bad blob name')
    remote, sk = os.environ.get('DATA_REMOTE'), os.environ.get('DATA_SSH_KEY')
    if not remote or not sk: raise SB.SealError('the data store secrets are not set')
    store = os.path.join(TMP, 'store.git'); kf = os.path.join(TMP, 'dk'); kh = os.path.join(TMP, 'kh')
    fd = os.open(kf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f: f.write(sk.strip() + '\n')
    open(kh, 'w').write(GITHUB_HOST + '\n')
    env = {k: v for k, v in os.environ.items() if k not in (SB.ENV, 'DATA_SSH_KEY', 'GH_TOKEN', 'GITHUB_TOKEN')}
    env['GIT_SSH_COMMAND'] = 'ssh -i %s -o IdentitiesOnly=yes -o UserKnownHostsFile=%s -o StrictHostKeyChecking=yes -o BatchMode=yes' % (kf, kh)
    try:
        if not os.path.isdir(store): subprocess.run(['git', 'init', '-q', '--bare', store], check=True, capture_output=True)
        for attempt in (1, 2, 3):
            r = subprocess.run(['git', '-C', store, 'fetch', '-q', '--depth', '1', '--no-tags', remote] + ['+refs/heads/b/%s:refs/b/%s' % (n[:-5], n[:-5]) for n in names], capture_output=True, env=env)
            if r.returncode == 0: break
            time.sleep(10 * attempt)
        else: raise SB.SealError('download of %d blobs failed' % len(names))
        for n in names:
            with open(os.path.join(blobs, n), 'wb') as f:
                if subprocess.run(['git', '-C', store, 'cat-file', 'blob', 'refs/b/%s:%s' % (n[:-5], n)], stdout=f, stderr=subprocess.DEVNULL).returncode: raise SB.SealError('a blob is missing in the store')
    finally:
        for x in (kf, kh):
            try: os.remove(x)
            except OSError: pass


def prepare(argv):
    oid, index = argv[0], int(argv[1]); root = opt(argv, '--root', '/'); release = opt(argv, '--release'); blobs = opt(argv, '--blobs', os.path.join(TMP, 'blobs'))
    if not re.fullmatch(r'[0-9a-f]{8,32}', oid): raise SB.SealError('bad order id')
    key = SB.key_from_env(); t0 = time.time()
    fetch([SB.blob_name(key, 'order/' + oid)], blobs, release)
    SB.unseal(key, 'order/' + oid, blobs, root)
    o, ch = order_chunk(root, index)
    if o.get('id') != oid: raise SB.SealError('order id mismatch')
    fetch([SB.blob_name(key, l) for l in ch['needs']], blobs, release)
    t1 = time.time(); tot = dict(blobs=0, files=0, bytes=0)
    for l in ch['needs']: SB.unseal(key, l, blobs, root, stats=tot)
    print('prepared chunk %d of %d: %d blobs, %d files, %.1f MB (fetch %.1f s, check+unpack %.1f s)' % (
        index, len(o['chunks']), tot['blobs'], tot['files'], tot['bytes'] / 1e6, t1 - t0, time.time() - t1), flush=True)
    return 0


def run(argv):
    index = int(argv[0]); root = opt(argv, '--root', '/'); out = opt(argv, '--out', os.path.join(TMP, 'out')); os.makedirs(out, exist_ok=True)
    o, ch = order_chunk(root, index); a = ch['argv']
    if a[0] not in ALLOW or not os.path.isfile(a[0]): raise SB.SealError('order asks for a program that is not allowed')
    env = {k: v for k, v in os.environ.items() if k not in (SB.ENV, 'GH_TOKEN', 'GITHUB_TOKEN', 'DATA_SSH_KEY', 'DATA_REMOTE')}
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    t0 = time.time(); ok = bad = other = 0
    with open(os.path.join(out, 'runner_log.txt'), 'w') as lg:
        p = subprocess.Popen([sys.executable, '-u'] + a, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace', env=env)
        for ln in p.stdout:
            lg.write('%7.1f  %s' % (time.time() - t0, ln)); lg.flush(); s = ln.rstrip('\n')
            m = re.fullmatch(r'\S+ ok (\d+) s', s) or re.fullmatch(r'.* (\d+) s', s)                      # runjob.py / gh_night.py: one job finished
            if s.startswith('day loaded '): print('data loaded at %.0f s' % (time.time() - t0), flush=True)
            elif re.match(r'\S+ CRASH ', s) or re.fullmatch(r'.* \d+ s CRASH .*', s): bad += 1; print('job %d FAILED at %.0f s' % (ok + bad, time.time() - t0), flush=True)
            elif m: ok += 1; print('job %d ok %s s' % (ok + bad, m.group(1)), flush=True)
            else: other += 1
        rc = p.wait()
    json.dump(dict(order=o.get('id'), index=index, rc=rc, secs=round(time.time() - t0, 1), ok=ok, failed=bad, other_lines=other), open(os.path.join(out, 'status.json'), 'w'))
    print('chunk %d finished: exit %d, %d ok, %d failed, %d log lines kept private, %.0f s' % (index, rc, ok, bad, other, time.time() - t0), flush=True)
    return 0 if rc == 0 else 1


def seal(argv):
    index = int(argv[0]); root = opt(argv, '--root', '/'); out = opt(argv, '--out', os.path.join(TMP, 'out')); to = opt(argv, '--to')
    o, ch = order_chunk(root, index)
    specs = ['%s=%s' % (os.path.join(root, p.lstrip('/')) if p.startswith('/') else p, n) for p, n in ch.get('collect') or []]
    specs += [os.path.join(out, 'runner_log.txt') + '=runner_log.txt', os.path.join(out, 'status.json') + '=status.json']
    r = SR.seal_results(SB.key_from_env(), 'results/%s/%d' % (o['id'], index), to, specs)
    print('results sealed: %d files, %d bytes -> %d bytes' % (r['files'], r['bytes'], r['size']), flush=True)
    return 0


def canary(argv):
    key = SB.key_from_env(); blobs = os.path.join(TMP, 'blobs')
    fetch([SB.blob_name(key, 'canary/1')], blobs); st = SB.unseal(key, 'canary/1', blobs, '/')
    print('canary restored: %d file' % st['files'], flush=True); return 0


if __name__ == '__main__':
    try:
        cmd = sys.argv[1] if len(sys.argv) > 1 else ''
        if cmd not in ('prepare', 'run', 'seal', 'canary'): print(__doc__); sys.exit(2)
        sys.exit({'prepare': prepare, 'run': run, 'seal': seal, 'canary': canary}[cmd](sys.argv[2:]))
    except SB.SealError as e: print('ci.py %s: FAILED: %s' % (cmd, e), file=sys.stderr); sys.exit(2)
    except Exception as e: print('ci.py %s: FAILED: %s' % (cmd, type(e).__name__), file=sys.stderr); sys.exit(2)       # class name only
