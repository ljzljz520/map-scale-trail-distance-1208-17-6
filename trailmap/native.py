"""ctypes bindings for the native measurement library (libtm_native.so)."""
from __future__ import annotations

import ctypes
import ctypes.util
from array import array
from dataclasses import dataclass
from pathlib import Path

MAX_PATH = 64

OK = 0
ERR_BAD_HANDLE = 1
ERR_DISCONNECTED = 2
ERR_BUFFER = 3


class _CSegment(ctypes.Structure):
    _fields_ = [
        ("id", ctypes.c_int32),
        ("chain_id", ctypes.c_int32),
        ("sheet_id", ctypes.c_int32),
        ("break_after", ctypes.c_int32),
        ("zero", ctypes.c_int32),
        ("_pad", ctypes.c_int32),
        ("wx0", ctypes.c_double),
        ("wy0", ctypes.c_double),
        ("wx1", ctypes.c_double),
        ("wy1", ctypes.c_double),
        ("measured_len", ctypes.c_double),
        ("pixel_len", ctypes.c_double),
        ("scale", ctypes.c_double),
        ("origin_x", ctypes.c_double),
        ("origin_y", ctypes.c_double),
        ("px_per_m", ctypes.c_double),
        ("calib_key", ctypes.c_int64),
    ]


class _CSheet(ctypes.Structure):
    _fields_ = [
        ("id", ctypes.c_int32),
        ("_pad", ctypes.c_int32),
        ("origin_x", ctypes.c_double),
        ("origin_y", ctypes.c_double),
    ]


class _CRuler(ctypes.Structure):
    _fields_ = [
        ("sheet_id", ctypes.c_int32),
        ("segment_id", ctypes.c_int32),
        ("side", ctypes.c_int32),
        ("_pad", ctypes.c_int32),
        ("px", ctypes.c_double),
        ("py", ctypes.c_double),
    ]


class _CLocation(ctypes.Structure):
    _fields_ = [
        ("segment_id", ctypes.c_int32),
        ("side", ctypes.c_int32),
        ("frac", ctypes.c_double),
        ("dist_px", ctypes.c_double),
    ]


class _CResult(ctypes.Structure):
    _fields_ = [
        ("status", ctypes.c_int32),
        ("n_ids", ctypes.c_int32),
        ("path", ctypes.c_int32 * MAX_PATH),
        ("side_len", ctypes.c_double * MAX_PATH),
        ("total", ctypes.c_double),
    ]


@dataclass
class NativeResult:
    status: int
    path_ids: list[int]
    side_lengths: list[float]
    total: float

    @property
    def connected(self) -> bool:
        return self.status == OK


def _default_lib_path() -> Path:
    return Path(__file__).resolve().parent.parent / "native" / "libtm_native.so"


_lib: ctypes.CDLL | None = None


def load_library(path: str | Path | None = None) -> ctypes.CDLL:
    global _lib
    if _lib is not None:
        return _lib
    lib_path = Path(path) if path else _default_lib_path()
    if not lib_path.exists():
        raise FileNotFoundError(
            f"native library not found at {lib_path}; build it with `make -C native`"
        )
    lib = ctypes.CDLL(str(lib_path))

    lib.tm_calibrate.argtypes = [
        ctypes.POINTER(_CSegment), ctypes.c_int,
        ctypes.POINTER(_CSheet), ctypes.c_int,
        ctypes.c_double, ctypes.c_int64, ctypes.c_int,
    ]
    lib.tm_calibrate.restype = ctypes.c_int

    lib.tm_apply_calibration.argtypes = [
        ctypes.POINTER(_CSegment), ctypes.c_int,
        ctypes.POINTER(_CSheet), ctypes.c_int,
        ctypes.c_double, ctypes.c_int64,
        ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double),
        ctypes.c_int,
    ]
    lib.tm_apply_calibration.restype = ctypes.c_int

    lib.tm_locate.argtypes = [
        ctypes.POINTER(_CSegment), ctypes.c_int,
        ctypes.c_int32, ctypes.c_double, ctypes.c_double,
        ctypes.POINTER(_CLocation),
    ]
    lib.tm_locate.restype = ctypes.c_int

    lib.tm_pin.argtypes = [
        ctypes.POINTER(_CSegment), ctypes.c_int,
        ctypes.c_int32, ctypes.c_int32, ctypes.POINTER(_CLocation),
    ]
    lib.tm_pin.restype = ctypes.c_int

    lib.tm_measure.argtypes = [
        ctypes.POINTER(_CSegment), ctypes.c_int,
        ctypes.POINTER(_CRuler), ctypes.POINTER(_CRuler),
        ctypes.POINTER(_CResult),
    ]
    lib.tm_measure.restype = ctypes.c_int

    lib.tm_measure_batch.argtypes = [
        ctypes.POINTER(_CSegment), ctypes.c_int,
        ctypes.POINTER(_CRuler), ctypes.c_int,
        ctypes.POINTER(_CResult), ctypes.c_int,
    ]
    lib.tm_measure_batch.restype = ctypes.c_int

    lib.tm_bench.argtypes = [
        ctypes.POINTER(_CSegment), ctypes.c_int,
        ctypes.POINTER(_CRuler), ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double),
    ]
    lib.tm_bench.restype = ctypes.c_int

    lib.tm_native_version.restype = ctypes.c_int
    _lib = lib
    return lib


def _to_result(raw: _CResult) -> NativeResult:
    n = raw.n_ids
    return NativeResult(
        status=raw.status,
        path_ids=[raw.path[k] for k in range(n)],
        side_lengths=[raw.side_len[k] for k in range(n)],
        total=raw.total,
    )


def _make_ruler(ruler) -> _CRuler:
    """3-tuple = free pixel click (resolved by the native locator);
    5-tuple = pre-anchored ruler carrying its original segment id/side."""
    if len(ruler) == 5:
        sheet_id, segment_id, side, px, py = ruler
        return _CRuler(sheet_id, segment_id, side, 0, px, py)
    sheet_id, px, py = ruler
    return _CRuler(sheet_id, -1, 0, 0, px, py)


class NativeEngine:
    """Owns the C segment array and all projection/calibration state."""

    def __init__(self, segments, sheets, lib: ctypes.CDLL | None = None):
        self.lib = lib or load_library()
        self.segments = segments
        self.sheets = sheets
        self.nseg = len(segments)
        self.nsheets = len(sheets)

        self._cseg = (_CSegment * self.nseg)()
        for i, s in enumerate(segments):
            c = self._cseg[i]
            c.id = s.id
            c.chain_id = s.chain_id
            c.sheet_id = s.sheet_id
            c.break_after = 1 if s.break_after else 0
            c.zero = 1 if s.is_zero else 0
            c.wx0, c.wy0 = s.wx0, s.wy0
            c.wx1, c.wy1 = s.wx1, s.wy1
            c.measured_len = s.measured_len
            c.pixel_len = 0.0
            c.scale = 0.0
            c.calib_key = 0

        self._csheet = (_CSheet * self.nsheets)()
        for i, sh in enumerate(sheets):
            self._csheet[i].id = sh.id
            self._csheet[i].origin_x = sh.origin_x
            self._csheet[i].origin_y = sh.origin_y

        self.current_key = 0
        self._cache: dict[int, tuple[array, array]] = {}

    def calibrate(self, px_per_m: float, key: int, nthreads: int = 4) -> None:
        if key in self._cache:
            pixel_lens, scales = self._cache[key]
            rc = self.lib.tm_apply_calibration(
                self._cseg, self.nseg, self._csheet, self.nsheets,
                px_per_m, ctypes.c_int64(key),
                (ctypes.c_double * self.nseg).from_buffer(pixel_lens),
                (ctypes.c_double * self.nseg).from_buffer(scales),
                nthreads,
            )
        else:
            rc = self.lib.tm_calibrate(
                self._cseg, self.nseg, self._csheet, self.nsheets,
                px_per_m, ctypes.c_int64(key), nthreads,
            )
            pixel_lens = array("d", (self._cseg[i].pixel_len for i in range(self.nseg)))
            scales = array("d", (self._cseg[i].scale for i in range(self.nseg)))
            self._cache[key] = (pixel_lens, scales)
        if rc != OK:
            raise RuntimeError(f"tm_calibrate failed: {rc}")
        self.current_key = key

    def locate(self, sheet_id: int, px: float, py: float):
        loc = _CLocation()
        rc = self.lib.tm_locate(
            self._cseg, self.nseg, ctypes.c_int32(sheet_id),
            ctypes.c_double(px), ctypes.c_double(py), ctypes.byref(loc),
        )
        if rc != OK:
            raise RuntimeError(f"tm_locate failed: {rc}")
        return loc.segment_id, loc.side, loc.frac, loc.dist_px

    def pin(self, segment_id: int, side: int):
        """Anchor directly to an original segment endpoint (no pixel snap)."""
        loc = _CLocation()
        rc = self.lib.tm_pin(
            self._cseg, self.nseg,
            ctypes.c_int32(segment_id), ctypes.c_int32(side),
            ctypes.byref(loc),
        )
        if rc != OK:
            raise RuntimeError(f"tm_pin failed: {rc}")
        return loc.segment_id, loc.side, loc.frac, loc.dist_px

    def world_to_pixel(self, sheet_id: int, wx: float, wy: float) -> tuple[float, float]:
        sh = next(s for s in self.sheets if s.id == sheet_id)
        c = self._cseg[0]
        return ((wx - sh.origin_x) * c.px_per_m,
                (wy - sh.origin_y) * c.px_per_m)

    def measure(self, a: tuple[int, float, float],
                b: tuple[int, float, float]) -> NativeResult:
        """Rulers are (sheet_id, px, py) for a free click or
        (sheet_id, segment_id, side, px, py) for a pre-anchored ruler."""
        ra = _make_ruler(a)
        rb = _make_ruler(b)
        out = _CResult()
        rc = self.lib.tm_measure(
            self._cseg, self.nseg,
            ctypes.byref(ra), ctypes.byref(rb), ctypes.byref(out),
        )
        if rc not in (OK, ERR_DISCONNECTED):
            raise RuntimeError(f"tm_measure failed: {rc}")
        return _to_result(out)

    def measure_batch(self, rulers, nthreads: int = 4) -> list[NativeResult]:
        npairs = len(rulers) // 2
        flat = (_CRuler * (2 * npairs))()
        for i, ruler in enumerate(rulers):
            flat[i] = _make_ruler(ruler)
        out = (_CResult * npairs)()
        rc = self.lib.tm_measure_batch(
            self._cseg, self.nseg, flat, npairs, out, nthreads,
        )
        if rc != OK:
            raise RuntimeError(f"tm_measure_batch failed: {rc}")
        return [_to_result(out[i]) for i in range(npairs)]

    def bench(self, rulers, nthreads: int = 4) -> tuple[float, float]:
        """Pure-native throughput: (per-call seconds, batch seconds)."""
        npairs = len(rulers) // 2
        flat = (_CRuler * (2 * npairs))()
        for i, ruler in enumerate(rulers):
            flat[i] = _make_ruler(ruler)
        t_single = ctypes.c_double(0.0)
        t_batch = ctypes.c_double(0.0)
        rc = self.lib.tm_bench(
            self._cseg, self.nseg, flat, npairs, nthreads,
            ctypes.byref(t_single), ctypes.byref(t_batch),
        )
        if rc != OK:
            raise RuntimeError(f"tm_bench failed: {rc}")
        return t_single.value, t_batch.value
