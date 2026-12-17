"""One PhaseGrid container, choosing among the existing lossless codecs."""
from __future__ import annotations

import hashlib
from struct import pack as struct_pack
from time import perf_counter

from tools import phasegrid_codec
from tools.phasegrid_canvas import name_key, names_ok, pack_bundle as pack_canvas

from . import simpleoffice_file

MAGIC = b"SPG2"
EXTENSION = ".phasegrid"
MIME = "application/vnd.simpleoffice.phasegrid"
LIMIT = simpleoffice_file.LIMIT  # Bundle ceiling; never use the single-document ceiling.
SINGLE_LIMIT = phasegrid_codec.LIMIT
GRID, PHASEPACK, CANVAS, GROUP = range(4)
OVERHEAD = len(MAGIC) + 1 + hashlib.sha256().digest_size


def _frame(method: int, body: bytes) -> bytes:
    payload = bytes((method,)) + body
    return MAGIC + hashlib.sha256(payload).digest() + payload


def _grid_frame(grid: bytes, filename: str) -> bytes:
    name = simpleoffice_file.safe_filename(filename).encode("utf-8")
    return _frame(GRID, bytes((len(name),)) + name + grid[4:])


def pack(content: bytes, filename: str, *, trace: list[tuple] | None = None) -> tuple[bytes, dict]:
    """Compare complete canonical archives, not intermediate compressed streams."""
    if len(content) > SINGLE_LIMIT:
        raise ValueError("archive size limit")
    started = perf_counter()
    grid, grid_info = phasegrid_codec.pack(content, trace=trace)
    grid_frame = _grid_frame(grid, filename)
    grid_ms = (perf_counter() - started) * 1000
    if len(content) > simpleoffice_file.LIMIT:
        return grid_frame, {
            "method": "phasegrid", "round": grid_info["round"], "phase": None,
            "phasepack_round": None, "packer": None,
            "sizes": {"phasegrid": len(grid_frame)}, "milliseconds": {"phasegrid": grid_ms},
            "grid": grid_info,
            "grid_roundtrip": phasegrid_codec.unpack(grid) == content if trace is not None else None,
        }
    started = perf_counter()
    phasepack, phasepack_info = simpleoffice_file._pack_with_profile(
        content, filename, use_passes=True, use_zstd=True,
    )
    phasepack_frame = _frame(PHASEPACK, phasepack[4:])
    phasepack_ms = (perf_counter() - started) * 1000
    candidates = ((grid_frame, "phasegrid"), (phasepack_frame, "phasepack"))
    chosen, method = min(candidates, key=lambda item: len(item[0]))
    return chosen, {
        "method": method,
        "round": grid_info["round"] if method == "phasegrid" else phasepack_info["selection"]["round"],
        "phase": phasepack_info["selection"]["phase"],
        "phasepack_round": phasepack_info["selection"]["round"],
        "packer": phasepack_info["selection"]["packer"],
        "sizes": {name: len(frame) for frame, name in candidates},
        "milliseconds": {"phasegrid": grid_ms, "phasepack": phasepack_ms},
        "grid": grid_info,
        "grid_roundtrip": phasegrid_codec.unpack(grid) == content if trace is not None else None,
    }


def pack_bundle(entries: list[tuple[str, bytes, bytes]]) -> tuple[bytes, str]:
    """Choose whole-canvas coding or the best method separately per file."""
    if not 2 <= len(entries) <= 8 or sum(len(data) for _, data, _ in entries) > LIMIT:
        raise ValueError("bundle size limit")
    names = [name for name, _, _ in entries]
    if not all(names_ok(name) for name in names) or len({name_key(name) for name in names}) != len(names):
        raise ValueError("bundle filenames")
    canvas, mode = pack_canvas(entries)
    canvas_frame = _frame(CANVAS, canvas[4:])
    # Single-file frames normalize names. A bundle must preserve the exact
    # accepted spelling; normalization is only for duplicate detection.
    if any(metadata or simpleoffice_file.safe_filename(name) != name for name, _, metadata in entries):
        return canvas_frame, mode
    group = bytearray((len(entries),))
    for name, data, _ in entries:
        frame, _ = pack(data, name)
        group.extend(struct_pack(">I", len(frame)))
        group.extend(frame)
    group_frame = _frame(GROUP, bytes(group))
    return (group_frame, "mixed-per-file") if len(group_frame) < len(canvas_frame) else (canvas_frame, mode)
