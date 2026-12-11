"""Fixed, portable 32-bit generators for PhasePack predictions, not cryptography."""
from collections import Counter
from dataclasses import dataclass
import struct

MASK = 0xFFFFFFFF
WORD = struct.Struct("<I")
LCG_MULTIPLIER = 1664525
LCG_INCREMENT = 1013904223
LCG_INVERSE = pow(LCG_MULTIPLIER, -1, 1 << 32)


def _xorshift32(state: int) -> int:
    state ^= (state << 13) & MASK
    state ^= state >> 17
    return (state ^ (state << 5)) & MASK


def _undo_xorshift32(state: int) -> int:
    state ^= (state << 5) & MASK
    state ^= (state << 10) & MASK
    state ^= (state << 20) & MASK
    state ^= state >> 17
    state ^= (state << 13) & MASK
    return (state ^ (state << 26)) & MASK


def _lcg32(state: int) -> int:
    return (LCG_MULTIPLIER * state + LCG_INCREMENT) & MASK


def _undo_lcg32(state: int) -> int:
    return ((state - LCG_INCREMENT) * LCG_INVERSE) & MASK


GENERATORS = {1: (_xorshift32, _undo_xorshift32), 2: (_lcg32, _undo_lcg32)}


@dataclass(frozen=True)
class GeneratorHint:
    """Producer-supplied state at byte zero, for non-secret generated data."""

    family: int
    state: int

    def __post_init__(self):
        if (type(self.family) is not int or self.family not in GENERATORS
                or type(self.state) is not int or not 0 <= self.state <= MASK
                or (self.family == 1 and self.state == 0)):
            raise ValueError("invalid PhasePack generator hint")

    def block_states(self, size: int, step: int):
        """One checkpoint per aligned block, without allocating predicted bytes."""
        advance, _ = GENERATORS[self.family]
        state = self.state
        checkpoints = {}
        for offset in range(0, size, step):
            checkpoints[offset] = self.family, state
            if offset + step < size:
                for _ in range(step // WORD.size):
                    state = advance(state)
        return checkpoints


def candidates(block: bytes):
    """Infer at most one start state per algorithm from 16 aligned words.

    Agreement between four words is required before generating a whole block.
    Backtracking each word lets inference tolerate edits to the first word.
    """
    if len(block) < 64:
        return
    words = [value for (value,) in WORD.iter_unpack(block[:64])]
    for family, (_, reverse) in GENERATORS.items():
        starts = Counter()
        for index, value in enumerate(words):
            for _ in range(index):
                value = reverse(value)
            if value != 0 or family != 1:
                starts[value] += 1
        for state, hits in starts.most_common(1):
            if hits >= 4:
                yield family, state


def predict(family: int, state: int, size: int) -> bytes:
    """Emit the current word before advancing; truncate the last word if needed."""
    advance, _ = GENERATORS[family]
    out = bytearray((size + 3) & ~3)
    for offset in range(0, size, 4):
        WORD.pack_into(out, offset, state)
        state = advance(state)
    return bytes(out[:size])
