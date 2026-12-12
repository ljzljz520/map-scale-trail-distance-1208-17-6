"""Deterministic synthetic trail dataset with surveyed ground truth.

- 32 regular surveyed segments (chains 0..3), including one zero-length
  segment that must never produce a unit distance.
- One long trail (chain 4) whose frame projection changes between two
  sheets at the viewport boundary shared by both zoom levels; the physical
  break is marked with break_after and may not be measured across.
"""
from __future__ import annotations

import math
import random

from .model import Region, Segment, Sheet

ZOOM_LEVELS = (1, 2)
BASE_PX_PER_M = 0.5
PRINT_SCALES = (1.0, 1.25, 0.8)

# Region 2 keeps only one sheet so region switching changes the viewport.
SHEET_SPEC = (
    (0, 0, 0.0, 0.0),
    (1, 0, 4000.0, -1500.0),
    (2, 0, 8000.0, 1200.0),
    (3, 1, -2500.0, 3000.0),
    (4, 1, 1700.0, -2200.0),
    (5, 1, 5200.0, 2600.0),
    (6, 2, 12000.0, 9000.0),
)


def build_sheets() -> list[Sheet]:
    return [Sheet(sid, region, ox, oy) for sid, region, ox, oy in SHEET_SPEC]


def build_regions(sheets: list[Sheet]) -> list[Region]:
    out: list[Region] = []
    for region in range(3):
        ids = tuple(s.id for s in sheets if s.region == region)
        out.append(Region(region, f"region-{region}", ids))
    return out


def _chain_points(rng: random.Random, start: tuple[float, float],
                  lengths: list[float]) -> list[tuple[float, float]]:
    x, y = start
    pts = [(x, y)]
    heading = rng.uniform(0.0, 2.0 * math.pi)
    for length in lengths:
        heading += rng.uniform(-0.9, 0.9)
        x += math.cos(heading) * length
        y += math.sin(heading) * length
        pts.append((x, y))
    out = list(pts)
    return out


def build_segments(sheets: list[Sheet]) -> list[Segment]:
    rng = random.Random(20261212)
    segments: list[Segment] = []
    next_id = 0

    # 4 chains x 8 segments = 32 surveyed segments.  Chain 3 ends in a
    # zero-length segment.
    chain_sheets = (0, 1, 3, 4)
    chain_starts = (
        (120.0, 80.0),
        (4200.0, -1200.0),
        (-2200.0, 3300.0),
        (2050.0, -1900.0),
    )
    for chain_index in range(4):
        lengths = [rng.uniform(55.0, 145.0) for _ in range(8)]
        if chain_index == 3:
            lengths[-1] = 0.0
        pts = _chain_points(rng, chain_starts[chain_index], lengths)
        sheet_id = chain_sheets[chain_index]
        for k in range(8):
            (x0, y0), (x1, y1) = pts[k], pts[k + 1]
            seg = Segment(
                id=next_id,
                chain_id=chain_index,
                sheet_id=sheet_id,
                wx0=x0,
                wy0=y0,
                wx1=x1,
                wy1=y1,
                measured_len=lengths[k],
            )
            segments.append(seg)
            next_id += 1

    # Long trail split by a projection change between sheets 2 and 5, both
    # visible at the shared viewport boundary under either zoom.  The last
    # segment on sheet 2 carries break_after: the trail is physically open
    # there and no ruler pair may check out across it.
    break_lengths_a = [rng.uniform(90.0, 160.0) for _ in range(5)]
    break_lengths_b = [rng.uniform(90.0, 160.0) for _ in range(5)]
    pts_a = _chain_points(rng, (8150.0, 1350.0), break_lengths_a)
    # Restart offset in sheet 5's frame: the projection change plus this
    # gap models the real discontinuity between the two published sheets.
    pts_b = _chain_points(rng, (5350.0, 2750.0), break_lengths_b)
    for k in range(5):
        (x0, y0), (x1, y1) = pts_a[k], pts_a[k + 1]
        segments.append(Segment(
            id=next_id, chain_id=4, sheet_id=2,
            wx0=x0, wy0=y0, wx1=x1, wy1=y1,
            measured_len=break_lengths_a[k],
            break_after=(k == 4),
        ))
        next_id += 1
    for k in range(5):
        (x0, y0), (x1, y1) = pts_b[k], pts_b[k + 1]
        segments.append(Segment(
            id=next_id, chain_id=4, sheet_id=5,
            wx0=x0, wy0=y0, wx1=x1, wy1=y1,
            measured_len=break_lengths_b[k],
        ))
        next_id += 1

    assert len(segments) == 42
    assert [s.id for s in segments] == list(range(len(segments)))
    return segments


def px_per_m(zoom: int, print_scale: float = 1.0) -> float:
    return BASE_PX_PER_M * (2 ** (zoom - 1)) * print_scale


def surveyed_total(segments: list[Segment], ids: list[int]) -> float:
    return sum(segments[i].measured_len for i in ids)
