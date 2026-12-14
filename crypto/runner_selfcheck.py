#!/usr/bin/env python3
"""runner_selfcheck.py - no secrets, no data: is this machine able to run the sealing layer exactly like the Pi?
  1 openssl's key schedule is the documented one   2 seal -> unseal of a made-up tree is byte-identical
  3 the same payload sealed twice gives the same blob   4 a flipped bit and a wrong key are refused
  5 a blob with FIXED key + content has the SAME SHA-256 here as on the Pi (printed; compare the two by eye)"""
import sys, os, hashlib, tempfile, shutil
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sealbox as SB
ok = []
ok.append(('openssl key schedule', SB.selftest()))
T = tempfile.mkdtemp(); key = os.urandom(32)
files = sorted(('d%d/f%03d.bin' % (i % 3, i), os.urandom(1 + i * 997)) for i in range(60))
r = SB.seal(key, 'check/1', '/share/_check', files, T)
st = SB.unseal(key, 'check/1', T, root=T)
back = all(open(os.path.join(T, 'share/_check', n), 'rb').read() == b for n, b in files)
ok.append(('round trip %d files %d bytes' % (st['files'], st['bytes']), back and st['files'] == len(files)))
ok.append(('same content -> same blob', SB.seal(key, 'check/1', '/share/_check', files, T)['unchanged']))
p = os.path.join(T, r['blob']); b = bytearray(open(p, 'rb').read()); b[len(b) // 2] ^= 1; open(p, 'wb').write(b)
try: SB.unseal(key, 'check/1', T, root=T, check_only=True); ok.append(('flipped bit refused', False))
except SB.SealError: ok.append(('flipped bit refused', True))
b[len(b) // 2] ^= 1; open(p, 'wb').write(b)
k2 = bytes([key[0] ^ 1]) + key[1:]; shutil.copy(p, os.path.join(T, SB.blob_name(k2, 'check/1')))
try: SB.unseal(k2, 'check/1', T, root=T, check_only=True); ok.append(('wrong key refused', False))
except SB.SealError: ok.append(('wrong key refused', True))
fixed = bytes(range(32)); payload, _ = SB.build_payload('fixed/1', '/share/_fixed', [('a.txt', b'storm' * 1000), ('b/c.bin', bytes(range(256)) * 40)])
SB.seal_payload(fixed, payload, os.path.join(T, 'fixed.seal'))
print('fixed-vector blob sha256: %s  name: %s' % (hashlib.sha256(open(os.path.join(T, 'fixed.seal'), 'rb').read()).hexdigest(), SB.blob_name(fixed, 'fixed/1')))
shutil.rmtree(T, ignore_errors=True)
for n, v in ok: print('%-40s %s' % (n, 'ok' if v else '** FAILED **'))
sys.exit(0 if all(v for _, v in ok) else 1)
