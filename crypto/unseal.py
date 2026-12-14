#!/usr/bin/env python3
"""unseal.py - runner side: check + decrypt + unpack sealed blobs to exactly where the replay code expects the files.

  unseal.py [--blobs DIR] [--root /] [--check] LABEL [LABEL ..]
  unseal.py names LABEL [LABEL ..]            print the opaque blob file name of each label (names are public anyway)

The key comes ONLY from the environment variable STORM_DATA_KEY (64 hex characters) and is never printed.
Every blob's MAC is checked before anything is decrypted; every file is compared with the SHA-256 in the (encrypted)
manifest; files are only written under /share/ (below --root, which exists for offline tests).
Exit 0 = everything restored and verified.  Exit 2 = wrong key / changed blob / anything else: nothing may be trusted.
PUBLIC-LOG SAFE: prints counts and seconds only - no label, date, file name or path."""
import sys, os, time
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sealbox as SB


def main(argv):
    if argv and argv[0] == 'names':
        key = SB.key_from_env()
        for l in argv[1:]: print(SB.blob_name(key, l))
        return 0
    blobs, root, check, labels = '.', '/', False, []
    it = iter(argv)
    for x in it:
        if x == '--blobs': blobs = next(it)
        elif x == '--root': root = next(it)
        elif x == '--check': check = True
        else: labels.append(x)
    if not labels: print(__doc__); return 2
    key = SB.key_from_env()
    for i, l in enumerate(labels):
        t0 = time.time(); st = SB.unseal(key, l, blobs, root, check_only=check)
        print('item %d/%d %s: %d blobs, %d files, %d bytes, %.1f s' % (i + 1, len(labels), 'verified' if check else 'restored', st['blobs'], st['files'], st['bytes'], time.time() - t0), flush=True)
    return 0


if __name__ == '__main__':
    try: sys.exit(main(sys.argv[1:]))
    except SB.SealError as e: print('unseal.py: FAILED: %s' % e, file=sys.stderr); sys.exit(2)
    except Exception as e: print('unseal.py: FAILED: %s' % type(e).__name__, file=sys.stderr); sys.exit(2)      # no message, no traceback: public log
