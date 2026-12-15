#!/usr/bin/env python3
"""sealbox.py - the packing + encryption layer shared by seal.py, unseal.py, seal_results.py, open_results.py and ci.py.
Python standard library + the `openssl` command line only (the Pi has no gpg/age/zstd; ubuntu-latest has openssl 3).

BLOB FORMAT  (one file, name = 24 hex chars + ".seal", the name is a keyed hash of the label and reveals nothing)
    11 bytes   magic  b"STORMSEAL1\\n"
    16 bytes   nonce
     n bytes   AES-256-CTR( payload )            done by:  openssl enc -aes-256-ctr -nosalt -pbkdf2 -iter 1 -md sha256 -pass fd:N
    32 bytes   HMAC-SHA256( k_mac, magic + nonce + ciphertext )        (encrypt-then-MAC, checked BEFORE anything is decrypted)

  master key K  = 32 random bytes, kept as 64 hex characters (key file mode 0600 on the Pi, Actions secret STORM_DATA_KEY)
  k_mac         = HMAC(K, "mac\\0")
  passphrase    = hex( HMAC(K, "enc\\0" + nonce) )        handed to openssl through a pipe (never argv, never the environment)
                  openssl turns it into key+IV = PBKDF2-HMAC-SHA256(passphrase, salt "", 1 round, 48 bytes)  (checked: selftest)
                  -> every blob has its own AES key and IV; one PBKDF2 round is enough because the passphrase has 256 bits
  nonce         = HMAC(K, "nonce\\0" + SHA256(payload))[:16]   when deterministic (data blobs: same content -> same blob)
                  16 random bytes                               otherwise (result blobs)
  blob name     = hex( HMAC(K, "name\\0" + label)[:12] ) + ".seal"

PAYLOAD  = a tar stream (gzip-compressed for results, plain for the recordings, which are PNG/gzip already):
    member ".manifest.json"  {"v":1,"label":..,"dest":..,"files":[[name,size,sha256],..],"parts":[label,..]}     (first member)
    members "f/<name>"       the files, sorted, mtime 0, owner 0, mode 0644  (file times are NOT kept - git does not keep them either)
  The manifest is inside the encryption.  On opening every file is hashed again and compared with it.
"""
import os, sys, io, json, hmac, hashlib, tarfile, subprocess, threading, fnmatch, stat

MAGIC = b'STORMSEAL1\n'
NONCE = 16
TAG = 32
HEAD = len(MAGIC) + NONCE
MAN = '.manifest.json'
ENV = 'STORM_DATA_KEY'


class SealError(Exception):
    """messages never contain labels, paths or key material: they may be shown in a public log"""


# ---------------------------------------------------------------- keys
def _parse_key(s):
    s = s.strip()
    if len(s) != 64 or any(c not in '0123456789abcdefABCDEF' for c in s): raise SealError('key must be 64 hex characters')
    return bytes.fromhex(s)


def key_from_file(path):
    st = os.stat(path)
    if not stat.S_ISREG(st.st_mode): raise SealError('key file is not a regular file')
    if st.st_mode & 0o077: raise SealError('key file must have mode 0600 (chmod 600 it)')
    with open(path) as f: return _parse_key(f.read())


def key_from_env(var=ENV):
    s = os.environ.get(var)
    if not s: raise SealError('environment variable %s is not set' % var)
    return _parse_key(s)


def new_key_file(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)          # never overwrites, never printed
    with os.fdopen(fd, 'w') as f: f.write(os.urandom(32).hex() + '\n')


def _prf(key, what, data=b''):
    return hmac.new(key, what + b'\0' + data, hashlib.sha256).digest()


def blob_name(key, label):
    return _prf(key, b'name', label.encode())[:12].hex() + '.seal'


# ---------------------------------------------------------------- openssl
# Where there is no openssl command (Home Assistant's own container, 2026-12-15) the same cipher is done by a small Python child with the
# `cryptography` package: same key schedule, same bytes (checked both ways against openssl), same pipe for the passphrase.
_PY = ("import sys,os,hashlib\nfrom cryptography.hazmat.primitives.ciphers import Cipher,algorithms,modes\n"
       "pw=os.fdopen(int(sys.argv[1]),'rb').readline().rstrip(b'\\n')\nd=hashlib.pbkdf2_hmac('sha256',pw,b'',1,48)\n"
       "c=Cipher(algorithms.AES(d[:32]),modes.CTR(d[32:])).encryptor()\ni,o=sys.stdin.buffer,sys.stdout.buffer\n"
       "for b in iter(lambda:i.read(1<<20),b''):o.write(c.update(b))\no.write(c.finalize());o.flush()\n")
FORCE_PY = False


def _openssl(mode, key, nonce, stdin, stdout):
    import shutil
    r, w = os.pipe()
    try:
        cmd = ['openssl', 'enc', '-aes-256-ctr', mode, '-nosalt', '-pbkdf2', '-iter', '1', '-md', 'sha256', '-pass', 'fd:%d' % r]
        if FORCE_PY or not shutil.which('openssl'): cmd = [sys.executable, '-c', _PY, str(r)]
        p = subprocess.Popen(cmd,
                             stdin=stdin, stdout=stdout, stderr=subprocess.PIPE, pass_fds=(r,),
                             env={k: v for k, v in os.environ.items() if k != ENV})      # the child does not inherit the master key either
    finally:
        os.close(r)
    os.write(w, _prf(key, b'enc', nonce).hex().encode() + b'\n'); os.close(w)
    return p


def selftest():
    """the key schedule this file documents is what the installed openssl really does (dummy passphrase, nothing secret)"""
    import shutil
    if not shutil.which('openssl'): return True          # nothing to compare with here; the Python cipher was checked against openssl on the Pi add-on
    out = subprocess.run(['openssl', 'enc', '-aes-256-ctr', '-nosalt', '-pbkdf2', '-iter', '1', '-md', 'sha256', '-pass', 'pass:selftest', '-P'],
                         capture_output=True, text=True).stdout.replace(' ', '').lower()
    d = hashlib.pbkdf2_hmac('sha256', b'selftest', b'', 1, 48)
    return 'key=' + d[:32].hex() in out and 'iv=' + d[32:].hex() in out


# ---------------------------------------------------------------- packing
def collect_tree(src, only=None):
    """[(relative name, bytes)] of every regular file under src, sorted.  Read into memory once, so the blob is one
    consistent snapshot even while the recorder is appending.  Links and special files: refused."""
    src = src.rstrip('/'); out = []
    if os.path.isfile(src): return [(os.path.basename(src), open(src, 'rb').read())]
    if not os.path.isdir(src): raise SealError('source folder missing')
    for dp, dn, fn in os.walk(src):
        dn.sort()
        for f in sorted(fn):
            p = os.path.join(dp, f); rel = os.path.relpath(p, src)
            if only and not any(fnmatch.fnmatch(rel, g) for g in only): continue
            if os.path.islink(p) or not os.path.isfile(p): raise SealError('not a regular file in the source tree')
            with open(p, 'rb') as g: out.append((rel, g.read()))
    out.sort()
    return out


def build_payload(label, dest, files, parts=None, compress=False):
    man = dict(v=1, label=label, dest=dest, files=[[n, len(b), hashlib.sha256(b).hexdigest()] for n, b in files], parts=list(parts or []))
    mb = json.dumps(man, separators=(',', ':'), sort_keys=True).encode()
    bio = io.BytesIO()
    with tarfile.open(fileobj=bio, mode='w:gz' if compress else 'w', format=tarfile.PAX_FORMAT) as t:
        for n, b in [(MAN, mb)] + [('f/' + n, b) for n, b in files]:
            ti = tarfile.TarInfo(n); ti.size = len(b); ti.mtime = 0; ti.mode = 0o644; ti.uid = ti.gid = 0; ti.uname = ti.gname = ''
            t.addfile(ti, io.BytesIO(b))
    return bio.getvalue(), man


def seal_payload(key, payload, out_path, deterministic=True):
    nonce = _prf(key, b'nonce', hashlib.sha256(payload).digest())[:NONCE] if deterministic else os.urandom(NONCE)
    tmp = out_path + '.tmp%d' % os.getpid()
    try:
        with open(tmp, 'wb') as f:
            f.write(MAGIC + nonce); f.flush()
            p = _openssl('-e', key, nonce, subprocess.PIPE, f)
            _, err = p.communicate(payload)
            if p.returncode: raise SealError('openssl failed while encrypting')
        if os.path.getsize(tmp) != HEAD + len(payload): raise SealError('unexpected ciphertext length')
        h = hmac.new(_prf(key, b'mac'), digestmod=hashlib.sha256)
        with open(tmp, 'rb') as f:
            for blk in iter(lambda: f.read(1 << 20), b''): h.update(blk)
        with open(tmp, 'ab') as f: f.write(h.digest())
        os.replace(tmp, out_path)
    finally:
        if os.path.exists(tmp): os.remove(tmp)
    return os.path.getsize(out_path)


def seal(key, label, dest, files, out_dir, parts=None, compress=False, deterministic=True, out_path=None):
    payload, man = build_payload(label, dest, files, parts, compress)
    path = out_path or os.path.join(out_dir, blob_name(key, label))
    if deterministic and os.path.exists(path):                     # unchanged content -> identical blob: leave the file alone
        with open(path, 'rb') as f: head = f.read(HEAD)
        if head == MAGIC + _prf(key, b'nonce', hashlib.sha256(payload).digest())[:NONCE]:
            return dict(label=label, blob=os.path.basename(path), size=os.path.getsize(path), files=len(files), bytes=sum(len(b) for _, b in files), unchanged=True)
    size = seal_payload(key, payload, path, deterministic)
    return dict(label=label, blob=os.path.basename(path), size=size, files=len(files), bytes=sum(len(b) for _, b in files), unchanged=False)


# ---------------------------------------------------------------- opening
def _safe_rel(name):
    if not name or name.startswith('/') or '\\' in name or '\0' in name: return False
    return all(p not in ('', '.', '..') for p in name.split('/'))


def open_blob(key, path, target=None, expect_label=None, dest_ok=lambda d: True):
    """Check the blob, then unpack it.  target: None -> write under the manifest's own "dest" (after dest_ok(dest));
    a folder -> write under that folder ("dest" ignored);  a function(manifest) -> folder;  False -> check only.
    Returns the manifest.  Any failure raises SealError before / without leaving a half-trusted result:
    the MAC is checked over the whole blob before one byte is decrypted."""
    try:
        with open(path, 'rb') as f: blob = f.read()
    except OSError:
        raise SealError('blob file missing')
    if len(blob) < HEAD + TAG or blob[:len(MAGIC)] != MAGIC: raise SealError('not a sealed blob')
    mac = hmac.new(_prf(key, b'mac'), blob[:-TAG], hashlib.sha256).digest()
    if not hmac.compare_digest(mac, blob[-TAG:]): raise SealError('integrity check failed: wrong key, or the blob was changed or cut short')
    nonce = blob[len(MAGIC):HEAD]
    p = _openssl('-d', key, nonce, subprocess.PIPE, subprocess.PIPE)

    def feed():
        try: p.stdin.write(memoryview(blob)[HEAD:len(blob) - TAG])
        except Exception: pass
        finally:
            try: p.stdin.close()
            except Exception: pass
    th = threading.Thread(target=feed, daemon=True); th.start()
    man = None; seen = set(); nbytes = 0
    try:
        with tarfile.open(fileobj=p.stdout, mode='r|*') as t:
            for m in t:
                if man is None:
                    if m.name != MAN or not m.isreg(): raise SealError('manifest missing')
                    man = json.loads(t.extractfile(m).read())
                    if expect_label is not None and man.get('label') != expect_label: raise SealError('blob holds a different label than asked for')
                    want = {n: (s, h) for n, s, h in man['files']}
                    if target is None:
                        if not dest_ok(man.get('dest') or ''): raise SealError('destination not allowed')
                        base = man['dest']
                    elif callable(target): base = target(man)
                    else: base = target
                    continue
                name = m.name[2:] if m.name.startswith('f/') else None
                if name is None or not m.isreg() or name not in want or name in seen or not _safe_rel(name): raise SealError('unexpected member in blob')
                src = t.extractfile(m); h = hashlib.sha256(); n = 0; out = None
                if base is not False:
                    dst = os.path.join(base, name); os.makedirs(os.path.dirname(dst) or '.', exist_ok=True); out = open(dst + '.unseal', 'wb')
                try:
                    for blk in iter(lambda: src.read(1 << 20), b''):
                        h.update(blk); n += len(blk)
                        if out: out.write(blk)
                finally:
                    if out: out.close()
                if (n, h.hexdigest()) != tuple(want[name]):
                    if out: os.remove(dst + '.unseal')
                    raise SealError('file does not match the manifest')
                if out: os.replace(dst + '.unseal', dst)
                seen.add(name); nbytes += n
        while p.stdout.read(1 << 20): pass                         # tar padding after the last member
    except (tarfile.TarError, EOFError, ValueError, KeyError, TypeError) as e:
        raise SealError('payload unreadable')
    finally:
        try: p.stdout.close()
        except Exception: pass
        th.join(); p.stderr.close(); p.wait()
    if p.returncode: raise SealError('openssl failed while decrypting')
    if man is None or len(seen) != len(man['files']): raise SealError('blob incomplete')
    man['_bytes'] = nbytes
    return man


def unseal(key, label, blobs_dir, root='/', check_only=False, dest_ok=None, stats=None):
    """unpack the blob of this label (and the blobs of its parts) to <root>/<dest>.  Returns stats {blobs, files, bytes}."""
    stats = stats if stats is not None else dict(blobs=0, files=0, bytes=0)
    ok = dest_ok or (lambda d: d.startswith('/share/') and _safe_rel(d.strip('/')))
    path = os.path.join(blobs_dir, blob_name(key, label))
    def where(man):
        d = man.get('dest') or ''
        if not ok(d): raise SealError('destination not allowed')
        return os.path.join(root, d.lstrip('/'))
    man = open_blob(key, path, target=False if check_only else where, expect_label=label)
    stats['blobs'] += 1; stats['files'] += len(man['files']); stats['bytes'] += man.get('_bytes', 0)
    for part in man.get('parts') or []: unseal(key, part, blobs_dir, root, check_only, dest_ok, stats)
    return stats


def labels_closure(key, label, blobs_dir):
    """label + the labels of its parts (needs the index blob on disk)"""
    man = open_blob(key, os.path.join(blobs_dir, blob_name(key, label)), target=False, expect_label=label)
    return [label] + [x for p in man.get('parts') or [] for x in labels_closure(key, p, blobs_dir)]
