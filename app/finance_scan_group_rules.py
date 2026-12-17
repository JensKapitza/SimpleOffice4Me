"""Experimental, review-only matching of stored multiline examples to fresh OCR."""
from collections.abc import Sequence

from .finance_scan_profiles import clean_scan_layout
from .finance_scan_suggest import RegionSuggestion

# Units are fractions of page width/height. Text width is deliberately ignored:
# a longer payee changes the right edge, not the indent.
_X_TOL = .022
_Y_TOL = .008

def _shape(lines: Sequence[Sequence[float]]) -> tuple[tuple[float, float], ...]:
    x0, y0 = lines[0][:2]
    return tuple((line[0] - x0, line[1] - y0) for line in lines[1:])

def _matches(a, b) -> bool:
    return len(a) == len(b) and all(
        abs(x - u) <= _X_TOL and abs(y - v) <= _Y_TOL
        for (x, y), (u, v) in zip(a, b, strict=True)
    )

def apply_group_examples(layout, suggestions: Sequence[RegionSuggestion]):
    """Return pairs of fresh groups and matching example positions, never old boxes.

    Only previously detected booking groups are eligible. Multiple matching
    samples are ambiguous; never select a rule arbitrarily.
    """
    layout = clean_scan_layout(layout)
    examples = [_shape(g["lines"]) for g in layout["groups"]]
    result = []
    for group in suggestions:
        if group.kind != "booking_group" or len(group.line_bounds) < 2:
            continue
        shape = _shape(group.line_bounds)
        indices = tuple(i for i, example in enumerate(examples) if _matches(example, shape))
        if indices:
            result.append((group, indices))
    return tuple(result)
