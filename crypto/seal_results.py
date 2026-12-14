#!/usr/bin/env python3
"""seal_results.py - runner side: pack (tar+gzip) and encrypt result files into ONE blob for upload as an artifact.

  seal_results.py --label LABEL --out FILE  PATH[=NAME] [PATH[=NAME] ..]

  PATH is a file or a folder; NAME is the name it gets inside the blob (default: its base name).  A missing PATH is
  skipped (a crashed job may have left nothing) and counted.  Key: environment variable STORM_DATA_KEY only.
  Result blobs use a random nonce (two blobs of the same content differ).
PUBLIC-LOG SAFE: prints counts only."""
import sys, os
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sealbox as SB


def gather(specs):
    files = []; missing = 0
    for s in specs:
        path, _, name = s.partition('=')
        name = name or os.path.basename(path.rstrip('/'))
        if os.path.isfile(path): files.append((name, open(path, 'rb').read()))
        elif os.path.isdir(path): files += [(name + '/' + n, b) for n, b in SB.collect_tree(path)]
        else: missing += 1
    files.sort()
    return files, missing


def seal_results(key, label, out, specs):
    files, missing = gather(specs)
    r = SB.seal(key, label, '', files, None, compress=True, deterministic=False, out_path=out)
    r['missing'] = missing
    return r


def main(argv):
    label = out = None; specs = []
    it = iter(argv)
    for x in it:
        if x == '--label': label = next(it)
        elif x == '--out': out = next(it)
        else: specs.append(x)
    if not (label and out and specs): print(__doc__); return 2
    r = seal_results(SB.key_from_env(), label, out, specs)
    print('results sealed: %d files, %d bytes -> %d bytes (%d inputs missing)' % (r['files'], r['bytes'], r['size'], r['missing']))
    return 0


if __name__ == '__main__':
    try: sys.exit(main(sys.argv[1:]))
    except SB.SealError as e: print('seal_results.py: FAILED: %s' % e, file=sys.stderr); sys.exit(2)
    except Exception as e: print('seal_results.py: FAILED: %s' % type(e).__name__, file=sys.stderr); sys.exit(2)
