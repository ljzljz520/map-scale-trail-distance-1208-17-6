"""Interactive map distance-measurement console."""
from __future__ import annotations

from dataclasses import dataclass

from .dataset import build_regions, build_segments, build_sheets, px_per_m
from .model import Region, Segment, Sheet
from .native import ERR_DISCONNECTED, NativeEngine, NativeResult


@dataclass(frozen=True)
class ProjectionKey:
    zoom: int
    print_scale: float

    @property
    def int_key(self) -> int:
        # Encode zoom in the high word and a quantised print scale in the low.
        scale_code = int(round(self.print_scale * 10000.0))
        return (self.zoom << 32) | (scale_code & 0xFFFFFFFF)


@dataclass
class RulerEndpoint:
    sheet_id: int
    segment_id: int
    side: int
    px: float
    py: float


class MeasureConsole:
    """Map console with region/zoom switching and native distance readback."""

    def __init__(self, nthreads: int = 4):
        self.sheets: list[Sheet] = build_sheets()
        self.segments: list[Segment] = build_segments(self.sheets)
        self.regions: list[Region] = build_regions(self.sheets)
        self.engine = NativeEngine(self.segments, self.sheets)
        self.nthreads = nthreads

        self.region = self.regions[0]
        self.zoom = 1
        self.print_scale = 1.0
        self._apply_projection()
        self.endpoints: dict[str, RulerEndpoint] = {}

    # ------------------------------------------------------------------ view
    def switch_region(self, region_id: int) -> None:
        self.region = next(r for r in self.regions if r.id == region_id)

    def set_zoom(self, zoom: int) -> None:
        if zoom not in (1, 2):
            raise ValueError("supported zoom levels are 1 and 2")
        self.zoom = zoom
        self._apply_projection()

    def set_print_scale(self, print_scale: float) -> None:
        if print_scale <= 0:
            raise ValueError("print scale must be positive")
        self.print_scale = print_scale
        self._apply_projection()

    def _apply_projection(self) -> None:
        key = ProjectionKey(self.zoom, self.print_scale)
        self.engine.calibrate(
            px_per_m(self.zoom, self.print_scale),
            key.int_key, self.nthreads,
        )

    # ---------------------------------------------------------------- rulers
    def place_ruler(self, name: str, segment_id: int, side: int,
                    sheet_id: int | None = None) -> RulerEndpoint:
        """Place a ruler on an original segment endpoint (side 0/1).

        The viewport follows the segment's sheet, switching region if the
        segment lives in another map frame.
        """
        seg = self.segments[segment_id]
        sid = sheet_id if sheet_id is not None else seg.sheet_id
        if sid not in self.region.sheet_ids:
            target = next(r for r in self.regions if sid in r.sheet_ids)
            self.switch_region(target.id)
        wx = seg.wx1 if side else seg.wx0
        wy = seg.wy1 if side else seg.wy0
        px, py = self.engine.world_to_pixel(sid, wx, wy)
        # Defined rulers anchor directly to the original segment endpoint;
        # free pixel clicks go through click()/locate() instead.
        found_id, found_side, _frac, _dist = self.engine.pin(segment_id, side)
        endpoint = RulerEndpoint(sid, found_id, found_side, px, py)
        self.endpoints[name] = endpoint
        return endpoint

    def click(self, sheet_id: int, px: float, py: float) -> RulerEndpoint:
        """Resolve a raw pixel click to the nearest original segment."""
        if sheet_id not in self.region.sheet_ids:
            raise ValueError(f"sheet {sheet_id} is not in region {self.region.id}")
        found_id, found_side, _frac, _dist = self.engine.locate(sheet_id, px, py)
        return RulerEndpoint(sheet_id, found_id, found_side, px, py)

    # -------------------------------------------------------------- readback
    @staticmethod
    def _ruler_tuple(ep: RulerEndpoint):
        return (ep.sheet_id, ep.segment_id, ep.side, ep.px, ep.py)

    def measure(self, a: RulerEndpoint, b: RulerEndpoint) -> NativeResult:
        return self.engine.measure(
            self._ruler_tuple(a), self._ruler_tuple(b),
        )

    def measure_named(self, name_a: str, name_b: str) -> NativeResult:
        return self.measure(self.endpoints[name_a], self.endpoints[name_b])

    def measure_batch(self, pairs) -> list[NativeResult]:
        rulers = []
        for a, b in pairs:
            rulers.append(self._ruler_tuple(a))
            rulers.append(self._ruler_tuple(b))
        return self.engine.measure_batch(rulers, self.nthreads)

    @staticmethod
    def explain(result: NativeResult) -> str:
        if result.status == ERR_DISCONNECTED:
            return (
                "disconnected: segments "
                f"{result.path_ids[0]} and {result.path_ids[1]} sit on "
                "physically open parts of the trail; the break cannot be "
                "checked out across (no cross-segment distance)"
            )
        return f"ok: {result.total:.6f} m over segments {result.path_ids}"
