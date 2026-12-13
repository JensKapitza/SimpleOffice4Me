"""Regression tests for exact, faster PhasePack candidate pruning."""
import hashlib
import unittest
from unittest.mock import patch

from app import simpleoffice_file as phase
from app.simpleoffice_file_generators import GeneratorHint, predict


def scalar_differences(left, right):
    return sum(a != b for a, b in zip(left, right))


def scalar_corrections(prefix, block, predicted, compete):
    previous = -1
    for index, (value, guess) in enumerate(zip(block, predicted)):
        if value != guess:
            prefix.extend(phase._varint(index - previous - 1))
            prefix.append(value)
            previous = index
            if len(prefix) >= compete:
                return None
    return bytes(prefix) if len(prefix) < compete else None


class ExactPhasePerformanceTests(unittest.TestCase):
    def test_difference_mask_cannot_cross_byte_lanes(self):
        for shift in range(5):
            for value in range(256):
                altered = bytearray(5)
                altered[shift] = value
                self.assertEqual(phase._differences(bytes(5), bytes(altered)), int(value != 0))
        left = hashlib.shake_256(b"lane mask left").digest(65536)
        right = hashlib.shake_256(b"lane mask right").digest(65536)
        self.assertEqual(scalar_differences(left, right), phase._differences(left, right))

    def test_pruning_matches_scalar_for_varint_boundaries_and_budget_edges(self):
        original = bytes(65536)
        for indices in ((), (0, 1, 2), (127,), (128,), (16384,), (127, 256, 16641, 65535),
                        tuple(range(300))):
            changed = bytearray(original)
            for i in indices:
                changed[i] = 128
            predicted = bytes(changed)
            exact = scalar_corrections(bytearray(b"hdr"), original, predicted, 131080)
            for limit in (4, len(exact) - 1, len(exact), len(exact) + 1):
                with self.subTest(indices=len(indices), budget=limit):
                    self.assertEqual(phase._add_corrections(bytearray(b"hdr"), original, predicted, limit),
                                     scalar_corrections(bytearray(b"hdr"), original, predicted, limit))

    def test_complete_archives_and_per_profile_sizes_match_scalar_search(self):
        period = bytes((i * 13 + 19) & 255 for i in range(97))
        waveform = (period * 713)[:65536]
        layered = bytearray(predict(1, 0x9fe5a025, 65536))
        for i in range(333, len(layered), 1301):
            layered[i] ^= 251
        samples = (
            (b"A" * 32768, None),
            (waveform, None),
            (bytes(layered), GeneratorHint(1, 0x9fe5a025)),
            (hashlib.shake_256(b"no usable phase").digest(65536), None),
        )
        for source, hint in samples:
            with patch.object(phase, "_differences", scalar_differences), patch.object(
                    phase, "_add_corrections", scalar_corrections):
                expected = phase._pack_with_profile(source, "result.bin", generator_hint=hint)
            self.assertEqual(phase._pack_with_profile(source, "result.bin", generator_hint=hint), expected)
