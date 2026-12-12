"""Lossless and bounded in-memory PhaseGrid multi-file canvas."""
import hashlib
import random
import unittest
from unittest.mock import patch

from tools.phasegrid_canvas import BLK, KERNELS, decode, encode, pack_bundle, unpack_bundle


def canvas_fixture():
    rng = random.Random(1478)
    data = bytearray(18 * BLK)
    for index in range(18):
        start, end = index * BLK * 8, (index + 1) * BLK * 8
        pts = {rng.randrange(start, end) for _ in range(24)} | {end - 1, end - 8}
        for pos in pts:
            for tap in KERNELS[index % 3]:
                bit = pos + tap
                if bit < len(data) * 8:
                    data[bit // 8] ^= 1 << (bit % 8)
    return bytes(data)


class CanvasTests(unittest.TestCase):
    def test_changing_kernels_cross_block_and_file_boundaries(self):
        raw = canvas_fixture()
        files = [('Teil ä.bin', raw[:12345]), ('zwei.bin', raw[12345:46111]),
                 ('drei.bin', raw[46111:65418]), ('vier.bin', raw[65418:])]
        archives = {mode: encode(files, mode) for mode in ('raw', 'per-file', 'clipped', 'overlap', 'chain')}
        self.assertLess(len(archives['chain']), min(len(x) for k, x in archives.items() if k != 'chain'))
        for archive in archives.values():
            self.assertEqual(files, decode(archive))
            for invalid in (archive + b'!', archive[:-1]):
                with self.assertRaises(ValueError):
                    decode(invalid)

    def test_dense_block_cannot_win_with_the_available_points(self):
        files = [("dense.bin", b"\xff" * BLK)]
        with patch("tools.phasegrid_canvas.points", side_effect=AssertionError("impossible search")):
            for mode in ("clipped", "overlap", "chain"):
                self.assertEqual(files, decode(encode(files, mode)))

    def test_tail_shorter_than_pending_point_response(self):
        draws = bytearray(BLK + 1)
        for pos in (23, 100, BLK * 8 - 1):
            for tap in KERNELS[2]:
                bit = pos + tap
                if bit < len(draws) * 8:
                    draws[bit // 8] ^= 1 << (bit % 8)
        files = [("first.bin", bytes(draws[:BLK])), ("last.bin", bytes(draws[BLK:]))]
        for mode in ("clipped", "overlap", "chain"):
            self.assertEqual(files, decode(encode(files, mode)))

    def test_selector_keeps_names_metadata_and_empty_files(self):
        source = [('Mäßchen.csv', b'alpha\n' * 95, b'\0opaque metadata'),
                  ('second', b'', b'{}'), ('third', b'abc' * 300, b'v2')]
        archive, winner = pack_bundle(source)
        self.assertIn(winner, ('raw', 'per-file', 'clipped', 'overlap', 'chain'))
        self.assertEqual(unpack_bundle(archive), source)
        for invalid in (archive[:-1], archive[:40] + bytes((archive[40] ^ 1,)) + archive[41:]):
            with self.assertRaises(ValueError):
                unpack_bundle(invalid)

    def test_rejects_ambiguous_names_and_oversized_manifest(self):
        for pair in [
            [('Á', b'', b''), ('A\u0301', b'', b'')],
            [('../escape', b'', b'')], [('a', b'', b'x' * 1025)], [('NUL.txt', b'', b'')],
        ]:
            with self.assertRaises(ValueError):
                pack_bundle(pair)
        archive, _ = pack_bundle([('good', b'data', b'')])
        body = bytearray(archive[36:])
        body[0] = 0
        with self.assertRaises(ValueError):
            unpack_bundle(b'CVB1' + hashlib.sha256(body).digest() + body)
