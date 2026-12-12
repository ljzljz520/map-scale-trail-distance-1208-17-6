"""Data model for the map distance-measurement console.

World coordinates are ground coordinates in metres.  A *sheet* is one map
frame with its own affine projection (origin).  Zoom levels change the
pixel-per-metre scale only; a print-size change is handled the same way.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Sheet:
    id: int
    region: int
    origin_x: float
    origin_y: float


@dataclass
class Segment:
    id: int
    chain_id: int
    sheet_id: int
    wx0: float
    wy0: float
    wx1: float
    wy1: float
    measured_len: float
    break_after: bool = False

    @property
    def is_zero(self) -> bool:
        return self.wx0 == self.wx1 and self.wy0 == self.wy1


@dataclass
class Region:
    id: int
    name: str
    sheet_ids: tuple[int, ...]
