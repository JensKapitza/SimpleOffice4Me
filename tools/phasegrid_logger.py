"""Canonical logger CSV phase: clock grid, exact decimal residuals and literal lanes.

Pure Python standard library. The SPG1 dispatcher decides whether the candidate wins.
"""
from collections import Counter
from datetime import datetime, timezone, timedelta
import csv
import hashlib
import io
import math
import re
import struct
HEAD = ['time_utc', 'channel_id', 'channel', 'source', 'source_kind', 'unit', 'value', 'status', 'error_code']
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
ATOM = re.compile('(-?)(0|[1-9][0-9]{0,6})(?:\\.([0-9]{1,4}))?\\Z')
STRIDE = 64
NMAX = 10000
HOW = struct.Struct('>4sIIqqI32s')

def var(n):
    if not 0 <= n <= 2 ** 63 - 1:
        raise ValueError('varint')
    out = bytearray()
    while n >= 128:
        out.append(n & 127 | 128)
        n >>= 7
    return bytes(out) + bytes((n,))

def val(x):
    return x * 2 if x >= 0 else -2 * x - 1

def inv(x):
    return x // 2 if not x & 1 else -(x // 2) - 1

class Reader:

    def __init__(self, data):
        self.d = data
        self.at = 0

    def get(self, n):
        if n < 0 or self.at + n > len(self.d):
            raise ValueError('truncated')
        a = self.d[self.at:self.at + n]
        self.at += n
        return a

    def var(self):
        v = 0
        for i in range(9):
            t = self.get(1)[0]
            v |= (t & 127) << 7 * i
            if t < 128:
                return v
        raise ValueError('varint')

    def done(self):
        if self.at != len(self.d):
            raise ValueError('trailing')

def lane(seq):
    if not seq:
        return b'\x00' + var(0)
    for period in range(1, min(128, len(seq)) + 1):
        p = seq[:period]
        if all((v == p[i % period] for i, v in enumerate(seq))):
            periodic = b'\x00' + var(period) + b''.join(map(var, p))
            break
    else:
        periodic = None
    b = bytearray(b'\x01')
    for i in range(0, len(seq), STRIDE):
        q = seq[i:i + STRIDE]
        lo = min(q)
        bits = (max(q) - lo).bit_length()
        v = 0
        for x in q:
            v = v << bits | x - lo
        b.extend(var(lo))
        b.extend(bytes((bits,)))
        b.extend(v.to_bytes((bits * len(q) + 7) // 8, 'big'))
    return min([bytes(b)] + ([periodic] if periodic else []), key=len)

def unlane(r, n):
    tag = r.get(1)[0]
    if tag == 0:
        pt = r.var()
        if not n and pt == 0:
            return []
        if not 1 <= pt <= min(128, n):
            raise ValueError('period')
        a = [r.var() for _ in range(pt)]
        return [a[i % pt] for i in range(n)]
    if tag != 1:
        raise ValueError('lane')
    out = []
    for i in range(0, n, STRIDE):
        lo, bits = (r.var(), r.get(1)[0])
        size = min(STRIDE, n - i)
        if bits > 63:
            raise ValueError('width')
        v = int.from_bytes(r.get((bits * size + 7) // 8), 'big')
        part = []
        for j in range(size):
            part.append(lo + (v & (1 << bits) - 1))
            v >>= bits
        if v:
            raise ValueError('padding')
        out.extend(reversed(part))
    return out

def token(seq):
    strings = list(dict.fromkeys(seq))
    if len(strings) > 128:
        raise ValueError('token table')
    idx = {a: i for i, a in enumerate(strings)}
    b = bytearray(var(len(strings)))
    for s in strings:
        v = s.encode()
        if len(v) > 4096:
            raise ValueError('token size')
        b.extend(var(len(v)))
        b.extend(v)
    return bytes(b) + lane([idx[v] for v in seq])

def untoken(r, n):
    count = r.var()
    if not 1 <= count <= 128:
        raise ValueError('token table')
    table = []
    for _ in range(count):
        size = r.var()
        if size > 4096:
            raise ValueError('token size')
        table.append(r.get(size).decode())
    values = unlane(r, n)
    if any((i >= count for i in values)):
        raise ValueError('token index')
    return [table[i] for i in values]

def utc(raw):
    t = datetime.fromisoformat(raw)
    if t.utcoffset() != timedelta(0) or raw != t.isoformat():
        raise ValueError('timestamp spelling')
    d = t - EPOCH
    return (d.days * 86400 + d.seconds) * 1000000 + d.microseconds

def decimal(s):
    if not s:
        return (None, 0)
    m = ATOM.fullmatch(s)
    if not m:
        raise ValueError('number')
    sign, whole, frac = m.groups()
    frac = frac or ''
    return ((int(whole) * 10000 + int(frac.ljust(4, '0'))) * (-1 if sign else 1), len(frac) + 1)

def dec_text(n, p):
    if not p:
        return ''
    if p > 5:
        raise ValueError('precision')
    a = abs(n)
    whole, frac = divmod(a, 10000)
    return ('-' if n < 0 else '') + str(whole) + ('.' + f'{frac:04d}'[:p - 1] if p > 1 else '')

def value_codec(nums):
    options = []
    for style in range(3):
        vs = []
        p = d = 0
        for n in nums:
            vs.append(val(n - p - (d if style == 2 else 0)) if style else val(n))
            d = n - p
            p = n
        options.append(bytes((style,)) + lane(vs))
    return min(options, key=len)

def value_decode(r, n):
    style = r.get(1)[0]
    if style > 2:
        raise ValueError('predictor')
    nums = []
    p = d = 0
    for v in unlane(r, n):
        a = inv(v) + (p if style else 0) + (d if style == 2 else 0)
        d = a - p
        p = a
        nums.append(a)
    return nums

def pack(raw):
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError('large')
    rows = list(csv.reader(io.StringIO(raw.decode(), newline=''), strict=True))
    if not rows or rows[0] != HEAD or (not 1 <= len(rows) - 1 <= NMAX) or any((len(r) != 9 for r in rows)):
        raise ValueError('schema')
    cols = list(zip(*rows[1:]))
    ts = list(map(utc, cols[0]))
    n = len(ts)
    step = round((ts[-1] - ts[0]) / ((n - 1) * 1000000)) * 1000000 if n > 1 else 0
    def clock_lane(interval):
        diff = [t - ts[0] - i * interval for i, t in enumerate(ts)]
        divisor = math.gcd(*diff) or 1
        if divisor > 2 ** 32 - 1:
            divisor = 1
        return divisor, lane([val(d // divisor) for d in diff])

    divisor, time = clock_lane(step)
    intervals = Counter(b - a for a, b in zip(ts, ts[1:]) if b > a)
    if intervals:
        cadence = intervals.most_common(1)[0][0]
        if cadence != step:
            candidate_divisor, candidate_time = clock_lane(cadence)
            if len(candidate_time) < len(time):
                step, divisor, time = cadence, candidate_divisor, candidate_time
    vals = list(map(decimal, cols[6]))
    precision = lane([p for v, p in vals])
    vbody = value_codec([v for v, p in vals if p])
    literals = b''.join((token(cols[i]) for i in range(1, 9) if i != 6))
    frame = HOW.pack(b'PGC0', n, len(raw), ts[0], step, divisor, hashlib.sha256(raw).digest()) + time + precision + vbody + literals
    if unpack(frame) != raw:
        raise ValueError('noncanonical input')
    return (frame, [len(time), len(precision), len(vbody), len(literals)])

def unpack(frame):
    if not HOW.size < len(frame) <= 4 * 1024 * 1024:
        raise ValueError('frame size')
    magic, n, length, ts, step, g, digest = HOW.unpack_from(frame)
    if magic != b'PGC0' or not 1 <= n <= NMAX or (not 1 <= length <= 4 * 1024 * 1024) or (not g):
        raise ValueError('metadata')
    r = Reader(frame[HOW.size:])
    timeline = unlane(r, n)
    prec = unlane(r, n)
    vals = iter(value_decode(r, sum((p != 0 for p in prec))))
    lits = [untoken(r, n) for _ in range(7)]
    r.done()
    row = io.StringIO(newline='')
    w = csv.writer(row)
    w.writerow(HEAD)
    out = bytearray(row.getvalue().encode())
    if len(out) > length:
        raise ValueError('output size')
    for i in range(n):
        t = (EPOCH + timedelta(microseconds=ts + i * step + inv(timeline[i]) * g)).isoformat()
        row.seek(0)
        row.truncate()
        w.writerow([t, *(lane[i] for lane in lits[:5]), dec_text(next(vals), prec[i]) if prec[i] else '', lits[5][i], lits[6][i]])
        line = row.getvalue().encode()
        if len(out) + len(line) > length:
            raise ValueError('output size')
        out.extend(line)
    s = bytes(out)
    if len(s) != length or hashlib.sha256(s).digest() != digest:
        raise ValueError('digest')
    return s
