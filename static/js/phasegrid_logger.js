/* Canonical, bounded CSV reconstruction for the independent logger phase. */
(() => {
  'use strict';
  const HEADER = 64, MAX_ROWS = 10000, MAX_BYTES = 4 * 1024 * 1024;
  const COLUMNS = 'time_utc,channel_id,channel,source,source_kind,unit,value,status,error_code';
  const utf8 = new TextEncoder(), text = new TextDecoder('utf-8', {fatal:true, ignoreBOM:true});
  const fail = () => { throw new Error('Invalid PhaseGrid logger frame'); };
  function reader(data) {
    let at = HEADER;
    function bytes(n) {
      if (!Number.isSafeInteger(n) || n < 0 || at + n > data.length) fail();
      const chunk = data.subarray(at, at + n);
      at += n;
      return chunk;
    }
    function number() {
      let v = 0n;
      for (let i = 0n; i < 9n; i++) {
        const part = bytes(1)[0];
        v |= BigInt(part & 127) << (7n * i);
        if (part < 128) return v;
      }
      fail();
    }
    return {bytes, number, done: () => at === data.length};
  }
  function lane(r, count) {
    const tag = r.bytes(1)[0];
    if (tag === 0) {
      const n = Number(r.number());
      if (!count && !n) return [];
      if (n < 1 || n > Math.min(128, count)) fail();
      const period = Array.from({length:n}, () => r.number());
      return Array.from({length:count}, (_, i) => period[i % n]);
    }
    if (tag !== 1) fail();
    const out = new Array(count);
    for (let start = 0; start < count; start += 64) {
      const n = Math.min(64, count - start), base = r.number(), bits = BigInt(r.bytes(1)[0]);
      if (bits > 63n) fail();
      let v = 0n;
      for (const byte of r.bytes(Math.ceil(Number(bits) * n / 8))) v = (v << 8n) | BigInt(byte);
      const mask = (1n << bits) - 1n;
      for (let i = start + n - 1; i >= start; i--) {
        out[i] = base + (v & mask);
        v >>= bits;
      }
      if (v) fail();
    }
    return out;
  }
  const signed = n => n & 1n ? -(n / 2n) - 1n : n / 2n;
  function tokenLane(r, n, maxTokens = 128, maxBytes = 4096) {
    const count = Number(r.number());
    if (count < 1 || count > maxTokens) fail();
    const entries = Array.from({length:count}, () => {
      const length = Number(r.number());
      if (length > maxBytes) fail();
      return text.decode(r.bytes(length));
    });
    return lane(r, n).map(n => {
      if (n >= BigInt(count)) fail();
      return entries[Number(n)];
    });
  }
  const csv = s => /[",\r\n]/.test(s) ? '"' + s.replaceAll('"', '""') + '"' : s;
  function timestamp(microseconds) {
    const rest = ((microseconds % 1000000n) + 1000000n) % 1000000n;
    const date = new Date(Number((microseconds - rest) / 1000n));
    if (!Number.isFinite(date.getTime()) || date.getUTCFullYear() < 1 || date.getUTCFullYear() > 9999) fail();
    return date.toISOString().slice(0, 19) + (rest ? '.' + String(rest).padStart(6,'0') : '') + '+00:00';
  }
  function decimal(value, p) {
    if (value > 99999999999n || value < -99999999999n) fail();
    const neg = value < 0n, abs = neg ? -value : value;
    return (neg ? '-' : '') + String(abs / 10000n) +
      (p > 1 ? '.' + String(abs % 10000n).padStart(4,'0').slice(0,p - 1) : '');
  }
  function numericLane(r, count) {
    const kind = r.bytes(1)[0];
    if (kind > 2) fail();
    let prev = 0n, diff = 0n;
    return lane(r, count).map(s => {
      const a = signed(s) + (kind ? prev : 0n) + (kind === 2 ? diff : 0n);
      diff = a - prev; prev = a; return a;
    });
  }
  function exactValue(s) {
    if (s.length > 63 || (s && !/^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?(?![\s\S])/.test(s))) fail();
    return s;
  }
  function exactValues(r, count) {
    const variant = r.bytes(1)[0];
    if (!variant) return tokenLane(r, count, count, 64).map(exactValue);
    if (variant > 5) fail();
    const places = variant - 1, limit = 10n ** BigInt(7 + places);
    const coarse = numericLane(r, count);
    return tokenLane(r, count, count, 64).map((token, i) => {
      const value = coarse[i], tag = token[0], tail = token.slice(1);
      if (value < 0n || value >= limit || !tag) fail();
      if (tag === '=') {
        if (value !== 0n) fail();
        return exactValue(tail);
      }
      const fractional = tag === 'p' || tag === 'n';
      if ((!fractional && (tag !== 'P' && tag !== 'N' || places || tail)) || /[^0-9]/.test(tail)) fail();
      const digits = String(value).padStart(places + 1, '0');
      const whole = places ? digits.slice(0, -places) : digits;
      const suffix = places ? digits.slice(-places) : '';
      return exactValue((tag === 'n' || tag === 'N' ? '-' : '') + whole +
        (fractional ? '.' + suffix + tail : ''));
    });
  }
  async function unpack(data) {
    if (data.length <= HEADER || data.length > MAX_BYTES ||
        data[0] !== 80 || data[1] !== 71 || data[2] !== 67 || (data[3] !== 48 && data[3] !== 49)) fail();
    const v = new DataView(data.buffer, data.byteOffset, data.byteLength);
    const n = v.getUint32(4), length = v.getUint32(8), first = v.getBigInt64(12);
    const step = v.getBigInt64(20), divisor = BigInt(v.getUint32(28));
    if (n < 1 || n > MAX_ROWS || length < 1 || length > MAX_BYTES || !divisor) fail();
    const r = reader(data), time = lane(r,n);
    let values;
    if (data[3] === 49) {
      values = exactValues(r, n);
    } else {
      const precision = lane(r,n).map(p => { if (p > 5n) fail(); return Number(p); });
      const nums = numericLane(r, precision.filter(Boolean).length);
      let vi = 0;
      values = precision.map(p => p ? decimal(nums[vi++],p) : '');
    }
    const literals = Array.from({length:7}, () => tokenLane(r,n));
    if (!r.done()) fail();
    const out = new Uint8Array(length);
    let at = 0;
    function push(line) {
      const bytes = utf8.encode(line);
      if (at + bytes.length > length) fail();
      out.set(bytes, at);
      at += bytes.length;
    }
    push(COLUMNS + '\r\n');
    for (let i = 0; i < n; i++) {
      const fields = [timestamp(first + BigInt(i)*step + signed(time[i])*divisor),
        ...literals.slice(0,5).map(c => c[i]), values[i], literals[5][i], literals[6][i]];
      push(fields.map(csv).join(',') + '\r\n');
    }
    if (at !== length) fail();
    const digest = new Uint8Array(await globalThis.crypto.subtle.digest('SHA-256', out));
    for (let i = 0; i < 32; i++) if (digest[i] !== data[32 + i]) fail();
    return out;
  }
  globalThis.SimpleOfficePhaseGridLogger = Object.freeze({unpack});
})();
