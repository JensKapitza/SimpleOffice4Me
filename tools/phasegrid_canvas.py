"""Experimental, bounded, in-memory multi-file XOR point-response archive."""
import hashlib
import re
import struct
import unicodedata
from .phasegrid_logger import Reader, var
from . import phasegrid_codec

BLK = 4096
MAX_BYTES = 16 * 1024 * 1024
KERNELS = ((0,1,7,31), (0,5,16,63), (0,4,8,19,53,117))
CAP = 384

def names_ok(name):
    return (0 < len(name.encode('utf-8')) <= 127 and name == name.strip()
            and name not in ('.', '..') and not name.endswith('.')
            and not any(ch in '/\\:<>"|?*' or unicodedata.category(ch).startswith('C') for ch in name)
            and not re.fullmatch(r'(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])', name.split('.')[0].rstrip(), re.I))


def name_key(name):
    return unicodedata.normalize('NFC', name).casefold()

def points(remainder, kernel, bits):
    mask = (1 << bits) - 1
    found = []
    predicted = 0
    while remainder and len(found) < CAP:
        x = (remainder & -remainder).bit_length() - 1
        found.append(x)
        delta = kernel << x
        remainder ^= delta & mask
        predicted ^= delta
    return found, remainder, predicted >> bits

def gaps(seq):
    prev = -1
    out = bytearray(var(len(seq)))
    for i in seq:
        out.extend(var(i - prev - 1))
        prev = i
    return bytes(out)

def canvas(raw, taps, overlap):
    k = sum(1 << x for x in taps)
    out = bytearray()
    carry = 0
    for start in range(0,len(raw),BLK):
        chunk = raw[start:start+BLK]
        bits = 8 * len(chunk)
        n = int.from_bytes(chunk, 'little')
        target = (n ^ carry) & ((1 << bits) - 1)
        # CAP points contribute at most CAP * len(taps) ones, and CAP
        # corrections at most CAP more. XOR cannot increase that sum.
        if target.bit_count() > CAP * (len(taps) + 1):
            out.extend(b'\x00' + chunk)
            carry = 0
            continue
        selected, rest, following = points(target, k, bits)
        fixes = []
        while rest and len(fixes) < CAP:
            b = (rest & -rest).bit_length()-1
            fixes.append(b)
            rest ^= 1 << b
        modeled = b'\x01' + gaps(selected) + gaps(fixes)
        if rest or len(modeled) >= len(chunk)+1:
            out.extend(b'\x00' + chunk)
            carry = 0
        else:
            out.extend(modeled)
            carry = following if overlap else 0
    return bytes(out)

def chain(raw, width=4):
    # The only state shared across blocks is the pending right-hand pattern.
    # Among equal carry patterns, only the cheapest prefix can win.
    beam = {0: (0, None)}
    for start in range(0, len(raw), BLK):
        chunk = raw[start:start + BLK]
        bits = 8 * len(chunk)
        n = int.from_bytes(chunk, 'little')
        next_beam = {}

        def add(carry, history, block):
            total = history[0] + len(block)
            if carry not in next_beam or total < next_beam[carry][0]:
                next_beam[carry] = (total, (history[1], block))

        cheapest = min(beam.values(), key=lambda story: story[0])
        add(0, cheapest, b'\0' + chunk)
        mask = (1 << bits) - 1
        for carry, history in beam.items():
            target = (n ^ carry) & mask
            ones = target.bit_count()
            for kind, taps in enumerate(KERNELS):
                if ones > CAP * (len(taps) + 1):
                    continue
                k = sum(1 << x for x in taps)
                selected, rest, following = points(target, k, bits)
                if rest.bit_count() > CAP:
                    continue
                fixes = []
                while rest:
                    bit = (rest & -rest).bit_length() - 1
                    fixes.append(bit)
                    rest ^= 1 << bit
                lanes = gaps(selected) + gaps(fixes)
                if len(lanes) >= len(chunk):
                    continue
                add(0, history, bytes((1 + 2 * kind,)) + lanes)
                if following:
                    add(following, history, bytes((2 + 2 * kind,)) + lanes)
        beam = dict(sorted(next_beam.items(), key=lambda pair: pair[1][0])[:width])
    history = min(beam.values(), key=lambda story: story[0])[1]
    result = []
    while history is not None:
        history, block = history
        result.append(block)
    return b''.join(reversed(result))


def encode(files, mode):
    if not 1 <= len(files) <= 64 or len({name_key(n) for n,_ in files}) != len(files):
        raise ValueError('files')
    if sum(len(x) for _,x in files) > MAX_BYTES:
        raise ValueError('size')
    meta = bytearray()
    for name, raw in files:
        if not names_ok(name):
            raise ValueError('name')
        n = name.encode('utf-8')
        meta.extend(bytes((len(n),)) + n + struct.pack('>I',len(raw)) + hashlib.sha256(raw).digest())
    meta = bytes(meta)
    def frame(tag, tail):
        return b'CVS0' + bytes((tag,len(files))) + meta + tail
    if mode == 'raw':
        return frame(0,b''.join(x for _,x in files))
    if mode == 'per-file':
        parts = [phasegrid_codec.pack(x)[0] for _,x in files]
        return frame(1,b''.join(var(len(x)) + x for x in parts))
    raw = b''.join(x for _,x in files)
    if mode == 'chain':
        return frame(4, chain(raw))
    if mode not in ('clipped', 'overlap'):
        raise ValueError('mode')
    return min((frame(2 + (mode == 'overlap'),bytes((len(taps),*taps)) + canvas(raw,taps,mode=='overlap'))
                for taps in KERNELS),key=len)

def decode(frame):
    if not 6 <= len(frame) <= MAX_BYTES + 128 * 1024:
        raise ValueError('frame size')
    r = Reader(frame)
    if r.get(4) != b'CVS0':
        raise ValueError('magic')
    mode, count = r.get(2)
    if not 1 <= count <= 64 or mode > 4:
        raise ValueError('mode/count')
    files = []
    for _ in range(count):
        name = r.get(r.get(1)[0]).decode('utf-8')
        if not names_ok(name) or name_key(name) in {name_key(n) for n,_,_ in files}:
            raise ValueError('name')
        size = int.from_bytes(r.get(4),'big')
        files.append((name,size,r.get(32)))
    total = sum(size for _,size,_ in files)
    if total > MAX_BYTES:
        raise ValueError('size')
    if mode in (2,3,4):
        k = 0
        if mode != 4:
            taps = tuple(r.get(r.get(1)[0]))
            if taps not in KERNELS:
                raise ValueError('kernel')
            k = sum(1 << x for x in taps)
        def read_lane(bits,kernel):
            acc = 0
            offset = -1
            n = r.var()
            if n > min(bits,CAP):
                raise ValueError('point count')
            for _ in range(n):
                offset += 1+r.var()
                if offset >= bits:
                    raise ValueError('point offset')
                acc ^= kernel << offset
            return acc
        all_bytes = bytearray()
        carry = 0
        for start in range(0,total,BLK):
            n = min(total-start,BLK)
            bits = n*8
            tag = r.get(1)[0]
            if not tag:
                all_bytes.extend(r.get(n))
                carry = 0
            elif (mode != 4 and tag == 1) or (mode == 4 and 1 <= tag <= 2 * len(KERNELS)):
                kernel = sum(1 << x for x in KERNELS[(tag - 1) // 2]) if mode == 4 else k
                drawn = read_lane(bits,kernel)
                fixes = read_lane(bits,1)
                all_bytes.extend(((drawn ^ fixes ^ carry) & ((1 << bits)-1)).to_bytes(n,'little'))
                carry = drawn >> bits if (tag % 2 == 0 if mode == 4 else mode == 3) else 0
            else:
                raise ValueError('block')
        source = Reader(bytes(all_bytes))
    else:
        source = r
    output = []
    for name,size,digest in files:
        value = phasegrid_codec.unpack(r.get(r.var())) if mode == 1 else source.get(size)
        if len(value) != size or hashlib.sha256(value).digest() != digest:
            raise ValueError('integrity')
        output.append((name,value))
    source.done()
    r.done()
    return output


def pack_bundle(entries):
    """Pack ordered (basename, bytes, opaque metadata bytes) entries."""
    entries = tuple(entries)
    if not 1 <= len(entries) <= 64:
        raise ValueError('files')
    files = [(name, raw) for name, raw, _ in entries]
    manifests = bytearray()
    for _, _, meta in entries:
        if not isinstance(meta, bytes) or len(meta) > 1024:
            raise ValueError('metadata')
        manifests.extend(var(len(meta)) + meta)
    candidates = ((mode, encode(files, mode)) for mode in ('raw', 'per-file', 'clipped', 'overlap', 'chain'))
    mode, archive = min(candidates, key=lambda item: len(item[1]))
    body = bytes((len(files),)) + manifests + archive
    return b'CVB1' + hashlib.sha256(body).digest() + body, mode


def unpack_bundle(frame):
    """Return original names, content and metadata, without touching disk."""
    if not 38 <= len(frame) <= MAX_BYTES + 128 * 1024 or frame[:4] != b'CVB1':
        raise ValueError('bundle')
    body = frame[36:]
    if hashlib.sha256(body).digest() != frame[4:36]:
        raise ValueError('bundle integrity')
    r = Reader(body)
    n = r.get(1)[0]
    if not 1 <= n <= 64:
        raise ValueError('files')
    meta = []
    for _ in range(n):
        size = r.var()
        if size > 1024:
            raise ValueError('metadata')
        meta.append(r.get(size))
    files = decode(body[r.at:])
    if len(files) != n:
        raise ValueError('manifest count')
    return [(name, raw, detail) for (name, raw), detail in zip(files, meta)]
