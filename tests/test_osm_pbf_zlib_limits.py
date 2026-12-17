"""Exercise bounded zlib decoding through the actual PBF block reader."""
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from app.osm_pbf import MAX_RAW_BLOB_BYTES, PbfFormatError, iter_file_blocks


def _varint(value):
    result = bytearray()
    while value >= 128:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def _field_bytes(number, value):
    return _varint((number << 3) | 2) + _varint(len(value)) + value


def _pbf_block(compressed, raw_size, extra_blob=b""):
    blob = b"\x10" + _varint(raw_size) + _field_bytes(3, compressed) + extra_blob
    header = _field_bytes(1, b"OSMData") + b"\x18" + _varint(len(blob))
    return len(header).to_bytes(4, "big") + header + blob


class OsmPbfZlibLimitsTests(unittest.TestCase):
    def read_blocks(self, compressed, raw_size, extra_blob=b""):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "test.osm.pbf"
            content = _pbf_block(compressed, raw_size, extra_blob)
            source.write_bytes(content)
            try:
                return list(iter_file_blocks(source))
            finally:
                self.assertEqual(content, source.read_bytes())

    def test_exact_size_valid_stream(self):
        payload = b"synthetic data" * 8
        blocks = self.read_blocks(zlib.compress(payload), len(payload))
        self.assertEqual([payload], [block.data for block in blocks])
        self.assertEqual(0, blocks[0].offset)
        self.assertGreater(blocks[0].next_offset, 0)

    def test_decompression_is_bounded_by_declared_size(self):
        real_decoder = zlib.decompressobj()
        limits = []

        class RecordingDecoder:
            def decompress(self, data, max_length=0):
                limits.append(max_length)
                return real_decoder.decompress(data, max_length)

            def __getattr__(self, name):
                return getattr(real_decoder, name)

        with patch("app.osm_pbf.zlib.decompressobj", return_value=RecordingDecoder()):
            with self.assertRaisesRegex(PbfFormatError, "size mismatch"):
                self.read_blocks(zlib.compress(b"x" * 4096), 16)
        self.assertEqual([17], limits)

    def test_incomplete_or_extra_compressed_data_rejected(self):
        payload = b"synthetic data"
        compressed = zlib.compress(payload)
        for malformed in (compressed[:-1], compressed + b"extra", compressed + compressed):
            with self.subTest(length=len(malformed)), self.assertRaises(PbfFormatError):
                self.read_blocks(malformed, len(payload))

    def test_wrong_size_and_invalid_declaration_rejected(self):
        compressed = zlib.compress(b"abc")
        for declared in (0, 2, 4, MAX_RAW_BLOB_BYTES + 1):
            with self.subTest(declared=declared), self.assertRaises(PbfFormatError):
                self.read_blocks(compressed, declared)

    def test_unknown_varint_field_accepts_uint64_max(self):
        payload = b"abc"
        extra = b"\x40" + _varint((1 << 64) - 1)
        blocks = self.read_blocks(zlib.compress(payload), len(payload), extra)
        self.assertEqual([payload], [block.data for block in blocks])

    def test_unknown_varint_field_rejects_uint64_overflow(self):
        payload = b"abc"
        for value in (1 << 64, (1 << 70) - 1, 1 << 70):
            with self.subTest(value=value), self.assertRaises(PbfFormatError):
                self.read_blocks(zlib.compress(payload), len(payload), b"\x40" + _varint(value))
