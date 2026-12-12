"""Pure-Python reference measurement.

The reference deliberately recomputes each part of the walk in surveyed
metres and accumulates it segment by segment; it never looks at pixel
scale, which makes it the ground-truth oracle for the native readback.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .model import Segment

DISCONNECTED = "disconnected"
OK = "ok"


@dataclass
class ReferenceResult:
    status: str
    path_ids: list[int] = field(default_factory=list)
    side_lengths: list[float] = field(default_factory=list)
    total: float = -1.0


def _locate(segments: list[Segment], segment_id: int, side: int) -> tuple[int, int]:
    return segment_id, side


def measure_reference(segments: list[Segment],
                      a: tuple[int, int], b: tuple[int, int]) -> ReferenceResult:
    """Measure between (segment_id, side) endpoints; side 0 = start, 1 = end."""
    ia, sa_side = _locate(segments, *a)
    ib, sb_side = _locate(segments, *b)
    seg_a = segments[ia]
    seg_b = segments[ib]

    if ia == ib:
        frac_a = float(sa_side)
        frac_b = float(sb_side)
        total = abs(frac_b - frac_a) * seg_a.measured_len
        return ReferenceResult(OK, [ia], [total], total)

    lo, hi = sorted((ia, ib))
    connected = (
        seg_a.chain_id == seg_b.chain_id
        and not any(segments[k].break_after for k in range(lo, hi))
    )
    if not connected:
        pa = sa_side * seg_a.measured_len
        pb = sb_side * seg_b.measured_len
        return ReferenceResult(DISCONNECTED, [ia, ib], [pa, pb], -1.0)

    forward = ib > ia
    if forward:
        ids = list(range(ia, ib + 1))
        first = (1.0 - sa_side) * seg_a.measured_len
        last = sb_side * seg_b.measured_len
    else:
        ids = list(range(ia, ib - 1, -1))
        first = sa_side * seg_a.measured_len
        last = (1.0 - sb_side) * seg_b.measured_len

    sides: list[float] = []
    total = first + last
    for k, idx in enumerate(ids):
        if k == 0:
            sides.append(first)
        elif k == len(ids) - 1:
            sides.append(last)
        else:
            sides.append(segments[idx].measured_len)
            total += segments[idx].measured_len
    return ReferenceResult(OK, ids, sides, total)
