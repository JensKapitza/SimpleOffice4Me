/* Offline SimpleOffice PhasePack decoder. No network, imports, or automatic execution. */
(() => {
  'use strict';
  const LIMIT = 4194304, MAX_ARCHIVE = LIMIT + 1024, BLOCK = 65536;
  const fail = () => { throw new Error('invalid archive'); };
  class UnknownArchiveFormat extends Error {}
  function crc32(bytes) {
    let v = -1;
    for (const byte of bytes) {
      v ^= byte;
      for (let bit = 0; bit < 8; bit++) v = (v >>> 1) ^ ((v & 1) ? 0xedb88320 : 0);
    }
    return (v ^ -1) >>> 0;
  }
  async function inflate(body, max) {
    if (typeof DecompressionStream !== 'function') throw new Error('browser not supported');
    const reader = new Blob([body]).stream().pipeThrough(new DecompressionStream('deflate')).getReader();
    const out = new Uint8Array(max);
    let at = 0;
    try {
      for (;;) {
        const {done, value} = await reader.read();
        if (done) return out.subarray(0, at);
        if (at + value.length > max) fail();
        out.set(value, at);
        at += value.length;
      }
    } finally { await reader.cancel().catch(() => {}); }
  }
  function generatorPrediction(out, to, length, family, state, add) {
    for (let i = 0; i < length; i += 4) {
      for (let j = 0; j < Math.min(4, length - i); j++) {
        const octet = (state >>> (8 * j)) & 255;
        const pos = to + i + j;
        out[pos] = add ? (out[pos] + octet) & 255 : octet;
      }
      if (family === 1) {
        state = (state ^ (state << 13)) >>> 0;
        state = (state ^ (state >>> 17)) >>> 0;
        state = (state ^ (state << 5)) >>> 0;
      } else {
        state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
      }
    }
  }
  function phaseDecode(payload, size, adaptive, generators) {
    const out = new Uint8Array(size);
    const view = new DataView(payload.buffer, payload.byteOffset, payload.byteLength);
    let at = 0;
    function corrections(to, expected, end) {
      let prior = -1;
      while (at < end) {
        let delta = 0, c, used = 0;
        do {
          if (at >= end || used === 3) fail();
          c = payload[at++];
          delta |= (c & 127) << (7 * used++);
        } while (c & 128);
        if (used > 1 && c === 0) fail();
        prior += delta + 1;
        if (at >= end || prior >= expected) fail();
        out[to + prior] = payload[at++];
      }
    }
    function periodic(to, expected, end) {
      if (at + 3 > end) fail();
      const period = view.getUint16(at);
      at += 2;
      if (period < 1 || period > 512 || period > expected || at + period > end) fail();
      const table = payload.subarray(at, at + period);
      at += period;
      for (let i = 0; i < expected; i++) out[to + i] = table[i % period];
      corrections(to, expected, end);
    }
    function frame(to, expected, limit, split) {
      if (at + 5 > limit) fail();
      const mode = payload[at++], span = view.getUint32(at);
      at += 4;
      const end = at + span;
      if (end > limit) fail();
      if (mode === 0) {
        if (span !== expected) fail();
        out.set(payload.subarray(at, end), to);
        at = end;
        return;
      }
      if (mode === 2) {
        if (!split || expected < 8192) fail();
        for (let offset = 0; offset < expected; offset += 4096)
          frame(to + offset, Math.min(4096, expected - offset), end, false);
        if (at !== end) fail();
        return;
      }
      if (mode === 1) {
        periodic(to, expected, end);
        return;
      }
      if (!generators || (mode !== 3 && mode !== 4) || span < 5 || expected < 64 || span >= expected) fail();
      const family = payload[at++], state = view.getUint32(at);
      at += 4;
      if ((family !== 1 && family !== 2) || (family === 1 && state === 0)) fail();
      if (mode === 4) {
        periodic(to, expected, end);
        generatorPrediction(out, to, expected, family, state, true);
      } else {
        generatorPrediction(out, to, expected, family, state, false);
        corrections(to, expected, end);
      }
    }
    for (let to = 0; to < size; to += BLOCK)
      frame(to, Math.min(BLOCK, size - to), payload.length, adaptive);
    if (at !== payload.length) fail();
    return out;
  }
  function pdfFromLayout(bytes, size) {
    if (bytes.length < 28 || bytes[0] !== 76 || bytes[1] !== 90 || bytes[2] !== 87 || bytes[3] !== 80 ||
        bytes[4] > 2 || bytes[5] || bytes[6] || bytes[7]) fail();
    const kind = bytes[4], view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const entries = view.getUint32(8), literals = view.getUint32(12), codes = view.getUint32(16);
    const highLength = view.getUint32(20), tails = view.getUint32(24), stride = Math.ceil(codes / 8);
    const expectedHigh = kind === 0 ? codes : kind === 1 ? Math.ceil(codes / 2) : 4 * stride;
    const metadataEnd = 28 + 12 * entries, literalEnd = metadataEnd + literals;
    const codeEnd = literalEnd + codes, highEnd = codeEnd + highLength;
    if (!entries || entries > 4096 || literals > size || codes > size || tails > size ||
        highLength !== expectedHigh || highEnd + tails !== bytes.length) fail();

    const out = new Uint8Array(size);
    let at = 0, plain = metadataEnd, index = 0, tail = highEnd;
    function put(value) {
      if (at >= size) fail();
      out[at++] = value;
    }
    function append(start, length) {
      if (length > size - at) fail();
      out.set(bytes.subarray(start, start + length), at);
      at += length;
    }
    function high(i) {
      if (kind === 0) return bytes[codeEnd + i];
      if (kind === 1) return (bytes[codeEnd + Math.floor(i / 2)] >>> (i % 2 ? 0 : 4)) & 15;
      let v = 0;
      for (let bit = 0; bit < 4; bit++)
        v |= ((bytes[codeEnd + bit * stride + Math.floor(i / 8)] >>> (7 - i % 8)) & 1) << bit;
      return v;
    }

    for (let offset = 28; offset < metadataEnd; offset += 12) {
      const skip = view.getUint32(offset), count = view.getUint32(offset + 4), rest = view.getUint32(offset + 8);
      if (skip > literalEnd - plain || count < 2 || count > codes - index || rest > bytes.length - tail) fail();
      append(plain, skip);
      plain += skip;
      let width = 9, next = 258, first = true, acc = 0, bits = 0;
      for (let i = 0; i < count; i++, index++) {
        const code = bytes[literalEnd + index] | (high(index) << 8);
        if ((i === 0 && code !== 256) || (code === 257) !== (i === count - 1) ||
            code >= (1 << width) || code > next || (first && code > 257)) fail();
        acc = (acc << width) | code;
        bits += width;
        while (bits >= 8) {
          bits -= 8;
          put(acc >>> bits);
          acc &= (1 << bits) - 1;
        }
        if (code === 256) {
          width = 9; next = 258; first = true;
        } else if (first) first = false;
        else if (code !== 257 && next < 4096) {
          next++;
          if (width < 12 && next === (1 << width) - 1) width++;
        }
      }
      const padded = bits ? 1 : 0;
      if (bits) {
        if (!rest || bytes[tail] >= (1 << (8 - bits))) fail();
        put((acc << (8 - bits)) | bytes[tail]);
      }
      append(tail + padded, rest - padded);
      tail += rest;
    }
    append(plain, literalEnd - plain);
    if (at !== size || index !== codes || tail !== bytes.length) fail();
    return out;
  }

  async function pdfArchive(body, size, mode) {
    const max = 2 * size + 4096;
    if (mode === 8) return pdfFromLayout(await inflate(body, max), size);
    if (body.length < 6) fail();
    const view = new DataView(body.buffer, body.byteOffset, body.byteLength);
    const layoutSize = view.getUint32(0), submode = body[4];
    if (layoutSize < 28 || layoutSize > max || ![1, 4, 6].includes(submode)) fail();
    const stream = await inflate(body.subarray(5), layoutSize + 5 * Math.ceil(layoutSize / BLOCK));
    return pdfFromLayout(phaseDecode(stream, layoutSize, submode >= 4, submode === 6), size);
  }

  function gridFromLayout(bytes, size) {
    if (bytes.length !== size + 24 || bytes[4] > 2 || bytes[5] < 1 || bytes[5] > 32 ||
        bytes[6] || bytes[7]) fail();
    const predictor = bytes[4], group = bytes[5];
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const start = view.getUint32(8), rows = view.getUint32(12), cols = view.getUint32(16);
    const stride = view.getUint32(20);
    if (!rows || rows > 65536 || !cols || !stride || cols * group > stride ||
        start >= size || rows > Math.floor((size - start) / stride)) fail();
    const section = rows * stride, count = rows * cols, tight = cols * group;
    if (section < 64) fail();
    const out = new Uint8Array(size);
    let at = 24;
    out.set(bytes.subarray(at, at + start));
    at += start;
    const suffix = size - start - section;
    out.set(bytes.subarray(at, at + suffix), start + section);
    at += suffix;
    for (let lane = 0; lane < group; lane++) {
      for (let row = 0; row < rows; row++) {
        const base = start + row * stride + lane;
        for (let col = 0; col < cols; col++) {
          const i = base + col * group;
          const previous = predictor === 1 && col ? out[i - group]
            : predictor === 2 && row ? out[i - stride] : 0;
          out[i] = (previous + bytes[at++]) & 255;
        }
      }
    }
    const pad = stride - tight;
    if (pad) {
      for (let row = 0; row < rows; row++) {
        out.set(bytes.subarray(at, at + pad), start + row * stride + tight);
        at += pad;
      }
    }
    if (at !== bytes.length || count * group + pad * rows !== section) fail();
    return out;
  }

  function textFromLayout(bytes, size) {
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const count = view.getUint32(4);
    if (!count || count > size || bytes.length !== 8 + count + size) fail();
    const laneLengths = [0, 0, 0, 0, 0], starts = [], out = new Uint8Array(size);
    let total = 0;
    for (let i = 8; i < 8 + count; i++) {
      const kind = bytes[i] >>> 5, length = (bytes[i] & 31) + 1;
      if (kind >= laneLengths.length || total + length > size) fail();
      laneLengths[kind] += length;
      total += length;
    }
    if (total !== size) fail();
    let at = 8 + count;
    for (const length of laneLengths) {
      starts.push(at);
      at += length;
    }
    at = 0;
    for (let i = 8; i < 8 + count; i++) {
      const kind = bytes[i] >>> 5, length = (bytes[i] & 31) + 1;
      out.set(bytes.subarray(starts[kind], starts[kind] + length), at);
      starts[kind] += length;
      at += length;
    }
    return out;
  }

  function columnsFromLayout(bytes, size) {
    if (bytes.length < 12 || ![9, 44, 59].includes(bytes[4]) || bytes[5] < 2 || bytes[5] > 32) fail();
    const sep = bytes[4], cols = bytes[5], view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const trailing = view.getUint16(6), rows = view.getUint32(8), cells = rows * cols;
    const metadataEnd = 12 + 2 * cells;
    if (rows < 3 || rows > 65536 || trailing > 1 || cells - 1 + trailing > size ||
        metadataEnd > bytes.length || bytes.length - metadataEnd + cells - 1 + trailing !== size) fail();
    let data = metadataEnd;
    const starts = [];
    for (let col = 0; col < cols; col++) {
      starts.push(data);
      for (let row = 0; row < rows; row++) data += view.getUint16(12 + 2 * (col * rows + row));
      if (data > bytes.length) fail();
    }
    if (data !== bytes.length) fail();
    const out = new Uint8Array(size);
    let at = 0;
    for (let row = 0; row < rows; row++) {
      for (let col = 0; col < cols; col++) {
        const length = view.getUint16(12 + 2 * (col * rows + row)), start = starts[col];
        if (length > size - at) fail();
        out.set(bytes.subarray(start, start + length), at);
        starts[col] += length;
        at += length;
        if (col + 1 < cols) out[at++] = sep;
      }
      if (row + 1 < rows || trailing) out[at++] = 10;
    }
    if (at !== size) fail();
    return out;
  }

  function pcmFromLayout(layout, size) {
    const header = 15;
    if (layout.length !== size + header) fail();
    const view = new DataView(layout.buffer, layout.byteOffset, layout.byteLength);
    const start = view.getUint32(4, true), length = view.getUint32(8, true);
    const channels = layout[12], order = layout[13], coupled = layout[14];
    if (start < 12 || length < 1024 || start + length > size ||
        (channels !== 1 && channels !== 2) || length % (channels * 2) ||
        (order !== 1 && order !== 2) || coupled > 1 || (coupled && channels !== 2)) fail();
    const out = new Uint8Array(size);
    out.set(layout.subarray(header, header + start));
    out.set(layout.subarray(header + start + length), start + length);
    const output = new DataView(out.buffer);
    const frames = length / (channels * 2);
    for (let channel = 0; channel < channels; channel++) {
      const base = header + start + channel * frames * 2;
      let prior = 0, older = 0;
      for (let i = 0; i < frames; i++) {
        const value = layout[base + i] | (layout[base + frames + i] << 8);
        const diff = (value >>> 1) ^ -(value & 1);
        const pred = order === 2 && i >= 2 ? 2 * prior - older : prior;
        const word = ((diff + pred) << 16) >> 16;
        const at = start + (i * channels + channel) * 2;
        output.setUint16(at, word + (coupled && channel === 1 ? output.getInt16(at - 2, true) : 0), true);
        older = prior;
        prior = word;
      }
    }
    return out;
  }

  function sqliteFromLayout(layout, size) {
    const header = 10;
    if (layout.length < header) fail();
    const view = new DataView(layout.buffer, layout.byteOffset, layout.byteLength);
    const stride = view.getUint32(4), width = view.getUint16(8);
    if (stride < 512 || stride > 65536 || (stride & (stride - 1)) ||
        size % stride || size < 3 * stride || ![32, 128, 256].includes(width)) fail();
    const pages = size / stride;
    const mapStart = header + stride;
    const dataStart = mapStart + pages - 1;
    if (layout.length !== size + header + pages - 1) fail();
    const magic = [83, 81, 76, 105, 116, 101, 32, 102, 111, 114, 109, 97, 116, 32, 51, 0];
    if (!magic.every((byte, i) => byte === layout[header + i])) fail();
    const code = view.getUint16(header + 16);
    if ((code === 1 ? 65536 : code) !== stride) fail();
    const order = layout.subarray(mapStart, dataStart);
    const counts = [0, 0, 0, 0, 0], seen = counts.slice(), offsets = counts.slice();
    for (const group of order) {
      if (group > 4) fail();
      counts[group]++;
    }
    let next = dataStart;
    for (let group = 0; group < counts.length; group++) {
      offsets[group] = next;
      next += counts[group] * stride;
    }
    const output = new Uint8Array(size);
    output.set(layout.subarray(header, mapStart));
    for (let i = 0; i < order.length; i++) {
      const group = order[i], index = seen[group]++;
      const prefix = offsets[group] + index * width;
      const body = offsets[group] + counts[group] * width + index * (stride - width);
      const target = (i + 1) * stride;
      output.set(layout.subarray(prefix, prefix + width), target);
      output.set(layout.subarray(body, body + stride - width), target + width);
    }
    return output;
  }

  function quantizedFromLayout(layout, size) {
    const header = 5, width = layout[4];
    if (![1, 2, 3, 4].includes(width) || size < 1 ||
        layout.length !== header + size + Math.ceil(size * width / 8)) fail();
    const out = new Uint8Array(size);
    const mask = (1 << width) - 1, tail = header + size;
    const finalBits = (size * width) & 7;
    if (finalBits && layout[layout.length - 1] >>> finalBits) fail();
    for (let i = 0; i < size; i++) {
      const high = layout[header + i];
      if (high > (255 >>> width)) fail();
      const bit = i * width, index = tail + (bit >>> 3), shift = bit & 7;
      let low = layout[index] >>> shift;
      if (shift + width > 8) low |= layout[index + 1] << (8 - shift);
      const correction = low & mask;
      out[i] = (high << width) | correction;
    }
    return out;
  }

  function stlFromLayout(bytes, size) {
    const header = 93;
    if (bytes.length < header) fail();
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const facets = view.getUint32(84, true), vertices = view.getUint32(88, true), lanes = bytes[92];
    if (facets < 2 || size !== 84 + 50 * facets || !vertices || vertices > 3 * facets || lanes > 1) fail();
    const width = vertices <= 256 ? 1 : vertices <= 65536 ? 2 : 3;
    const table = header + 14 * facets, indices = table + 12 * vertices;
    if (bytes.length !== indices + 3 * facets * width) fail();
    const out = new Uint8Array(size);
    out.set(bytes.subarray(4, 88));
    const byte = (start, row, column, rows, stride) =>
      bytes[start + (lanes ? column * rows + row : row * stride + column)];
    for (let i = 0; i < facets; i++) {
      const row = 84 + 50 * i;
      for (let j = 0; j < 12; j++) out[row + j] = byte(header, i, j, facets, 14);
      for (let corner = 0; corner < 3; corner++) {
        let index = 0;
        for (let j = 0; j < width; j++)
          index |= byte(indices, 3 * i + corner, j, 3 * facets, width) << (j * 8);
        if (index >= vertices) fail();
        for (let j = 0; j < 12; j++)
          out[row + 12 + corner * 12 + j] = byte(table, index, j, vertices, 12);
      }
      out[row + 48] = byte(header, i, 12, facets, 14);
      out[row + 49] = byte(header, i, 13, facets, 14);
    }
    return out;
  }

  function zstdLayout(body, cap) {
    if (typeof globalThis.fzstd?.Decompress !== 'function') throw new Error('browser not supported');
    if (body.length < 9 || body[0] !== 0x28 || body[1] !== 0xb5 || body[2] !== 0x2f || body[3] !== 0xfd) fail();
    // Accept one ordinary frame, with known content size, no dictionary or checksum.
    const descriptor = body[4], flag = descriptor >>> 6;
    if ((descriptor & 63) !== 32 || flag === 3) fail();
    let at = 5, expected = flag === 1 ? 256 : 0;
    const sizeBytes = 1 << flag;
    if (at + sizeBytes > body.length) fail();
    for (let i = 0; i < sizeBytes; i++) expected += body[at++] * 256 ** i;
    if (expected < 8 || expected > cap) fail();
    // Reject oversized blocks, concatenated frames, skippable frames and trailing bytes.
    for (;;) {
      if (at + 3 > body.length) fail();
      const flags = body[at] | (body[at + 1] << 8) | (body[at + 2] << 16);
      at += 3;
      const type = (flags >>> 1) & 3, length = flags >>> 3;
      if (type === 3 || length > Math.min(131072, expected)) fail();
      at += type === 1 ? 1 : length;
      if (at > body.length) fail();
      if (flags & 1) break;
    }
    if (at !== body.length) fail();
    const out = new Uint8Array(expected);
    let used = 0, finished = false;
    new globalThis.fzstd.Decompress((chunk, final) => {
      if (used + chunk.length > expected) fail();
      out.set(chunk, used);
      used += chunk.length;
      finished ||= final;
    }).push(body, true);
    if (!finished || used !== expected) fail();
    return out;
  }

  function structureFromLayout(layout, size) {
    if (layout.length < 8) fail();
    if (layout[0] === 81 && layout[1] === 78 && layout[2] === 84 && layout[3] === 49)
      return quantizedFromLayout(layout, size);
    if (layout[0] === 71 && layout[1] === 82 && layout[2] === 73 && layout[3] === 68)
      return gridFromLayout(layout, size);
    if (layout[0] === 84 && layout[1] === 69 && layout[2] === 88 && layout[3] === 84)
      return textFromLayout(layout, size);
    if (layout[0] === 67 && layout[1] === 79 && layout[2] === 76 && layout[3] === 83)
      return columnsFromLayout(layout, size);
    if (layout[0] === 80 && layout[1] === 67 && layout[2] === 77 && layout[3] === 49)
      return pcmFromLayout(layout, size);
    if (layout[0] === 83 && layout[1] === 81 && layout[2] === 76 && layout[3] === 49)
      return sqliteFromLayout(layout, size);
    if (layout[0] === 83 && layout[1] === 84 && layout[2] === 76 && layout[3] === 49)
      return stlFromLayout(layout, size);
    throw new UnknownArchiveFormat();
  }

  async function columnPhaseArchive(body, size) {
    if (body.length < 6) fail();
    const view = new DataView(body.buffer, body.byteOffset, body.byteLength);
    const layoutSize = view.getUint32(0), submode = body[4];
    if (layoutSize < 12 || layoutSize > 2 * size + 24 || ![1, 4].includes(submode)) fail();
    const stream = await inflate(body.subarray(5), layoutSize + 5 * Math.ceil(layoutSize / BLOCK));
    const layout = phaseDecode(stream, layoutSize, submode === 4, false);
    if (layout[0] !== 67 || layout[1] !== 79 || layout[2] !== 76 || layout[3] !== 83) fail();
    return columnsFromLayout(layout, size);
  }

  async function decodePayload(mode, body, size) {
    if (mode === 2 || mode === 3 || mode === 5 || mode === 7)
      body = await inflate(body, mode === 2 ? size : size + 5 * Math.ceil(size / BLOCK));
    return mode === 13 ? structureFromLayout(zstdLayout(body, 2 * size + 24), size)
      : mode === 11 ? await columnPhaseArchive(body, size)
      : mode === 10 ? structureFromLayout(await inflate(body, 2 * size + 24), size)
      : mode >= 8 ? await pdfArchive(body, size, mode)
      : [1, 3, 4, 5, 6, 7].includes(mode) ? phaseDecode(body, size, mode >= 4, mode >= 6) : body;
  }

  async function repeatArchive(body, size) {
    if (body.length < 8) fail();
    const mode = body[0], count = body[1], start = 2 + count * 5;
    if (![2, 3, 5, 7, 8, 9, 10].includes(mode) || count < 1 || count > 3 || start >= body.length) fail();
    const view = new DataView(body.buffer, body.byteOffset, body.byteLength);
    const steps = [];
    for (let i = 0; i < count; i++) {
      const flags = body[2 + 5 * i], length = view.getUint32(3 + 5 * i);
      if (flags > 3 || !length || length > LIMIT) fail();
      steps.push([flags, length]);
    }
    if (body.length >= steps[0][1]) fail();
    let payload = body.subarray(start);
    for (let i = steps.length - 1; i >= 0; i--) {
      const [flags, length] = steps[i];
      const bits = flags === 2 ? 2 : flags === 3 ? 4 : 0;
      const group = bits ? 8 / bits : 1, mask = (1 << bits) - 1;
      const paddedLength = length + (bits ? Math.ceil(length / group) : 0);
      payload = await inflate(payload, paddedLength);
      if (payload.length !== paddedLength) fail();
      if (flags === 1)
        for (let j = 1; j < length; j++) payload[j] = (payload[j] + payload[j - 1]) & 255;
      if (bits) {
        const usedBits = (length % group) * bits;
        if (usedBits && payload[paddedLength - 1] >>> usedBits) fail();
        for (let j = 0; j < length; j++) {
          if (payload[j] & mask) fail();
          payload[j] |= (payload[length + Math.floor(j / group)] >>> ((j % group) * bits)) & mask;
        }
        payload = payload.subarray(0, length);
      }
    }
    return decodePayload(mode, payload, size);
  }

  async function unpack(bytes) {
    if (!(bytes instanceof Uint8Array) || bytes.length < 17 || bytes.length > MAX_ARCHIVE ||
        bytes[0] !== 83 || bytes[1] !== 80 || bytes[2] !== 80 || bytes[3] !== 49 || bytes[5] !== 0) fail();
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const mode = bytes[4], nameSize = view.getUint16(6), size = view.getUint32(8), checksum = view.getUint32(12);
    if (nameSize < 1 || nameSize > 255 || 16 + nameSize > bytes.length || size > LIMIT) fail();
    let name = new TextDecoder('utf-8', {fatal: true}).decode(bytes.subarray(16, 16 + nameSize));
    if (!name || /^ |[ .]$|[\/\\:<>"|?*\p{Cc}\p{Cf}]/u.test(name) ||
        /^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]) *(?:\.|$)/i.test(name)) name = 'original.bin';
    if (mode > 13) throw new UnknownArchiveFormat();
    const body = bytes.subarray(16 + nameSize);
    const data = mode === 12 ? await repeatArchive(body, size) : await decodePayload(mode, body, size);
    if (data.length !== size || crc32(data) !== checksum) fail();
    return {name, data};
  }
  globalThis.SimpleOfficeFile = Object.freeze({unpack});
  if (typeof document === 'undefined') return;
  const picker = document.querySelector('#sof-archive'), result = document.querySelector('#sof-result');
  const status = document.querySelector('#sof-status');
  if (!picker || !result || !status) return;
  let url;
  picker.addEventListener('change', async () => {
    const file = picker.files[0];
    result.hidden = true;
    result.removeAttribute('href');
    result.removeAttribute('download');
    if (url) URL.revokeObjectURL(url);
    url = undefined;
    if (!file) { status.textContent = ''; return; }
    picker.disabled = true;
    status.textContent = 'Archiv wird geprüft …';
    try {
      if (file.size > MAX_ARCHIVE) fail();
      const {name, data} = await unpack(new Uint8Array(await file.arrayBuffer()));
      url = URL.createObjectURL(new Blob([data], {type: 'application/octet-stream'}));
      result.href = url;
      result.download = name;
      result.textContent = 'Original speichern: ' + name;
      result.hidden = false;
      status.textContent = 'Datei erfolgreich geprüft.';
    } catch (error) {
      status.textContent = error.message === 'browser not supported'
        ? 'Dieser Browser kann das komprimierte Archiv nicht öffnen. Verwende einen aktuellen Browser.'
        : error instanceof UnknownArchiveFormat
          ? 'Archivformat nicht erkannt. Versuche den aktuellen Offline-Entpacker aus SimpleOffice. Es wurde keine Datei ausgegeben.'
          : 'Ungültiges oder beschädigtes Archiv. Es wurde keine Datei ausgegeben.';
    } finally { picker.disabled = false; }
  });
  window.addEventListener('pagehide', () => { if (url) URL.revokeObjectURL(url); });
})();