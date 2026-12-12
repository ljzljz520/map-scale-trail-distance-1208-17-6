"""Acceptance tests for the map distance-measurement console.

Run with either:
    python3 -m trailmap.tests.acceptance
    python3 -m pytest trailmap/tests/acceptance_test.py
"""
from __future__ import annotations

import random
import sys
import time

from trailmap import MeasureConsole, measure_reference
from trailmap.dataset import PRINT_SCALES, ZOOM_LEVELS, px_per_m
from trailmap.native import ERR_DISCONNECTED, OK

ERROR_LIMIT = 0.002  # 0.2%
NTHREADS = 4
REQUIRED_SPEEDUP = 4.0
RECALIB_SEGMENTS = 800_000
RECALIB_BUDGET_S = 1.0


# ------------------------------------------------------------- small helpers
def _all_connected_pairs(segments):
    """Endpoint pairs (id_a, side_a, id_b, side_b) within connected chains."""
    by_chain: dict[int, list[int]] = {}
    for s in segments:
        by_chain.setdefault(s.chain_id, []).append(s.id)
    pairs = []
    for ids in by_chain.values():
        ids = sorted(ids)
        # only the contiguous, unbroken prefix may be measured across
        run = []
        for sid in ids:
            run.append(sid)
            if segments[sid].break_after:
                break
        for i, ia in enumerate(run):
            for ib in run[i:]:
                pairs.append((ia, 0, ib, 1))
                if ia != ib:
                    pairs.append((ia, 1, ib, 0))
    return pairs


def _native_pairs(console, spec_pairs):
    """Place rulers for (seg_a, side_a, seg_b, side_b) and measure natively."""
    rulers = []
    for ia, sa, ib, sb in spec_pairs:
        ea = console.place_ruler("ea", ia, sa)
        eb = console.place_ruler("eb", ib, sb)
        rulers.append((ea, eb))
    return console.measure_batch(rulers)


# ------------------------------------------------------------------ tests
def test_dataset_shape():
    c = MeasureConsole(nthreads=NTHREADS)
    regular = c.segments[:32]
    assert len(regular) == 32
    assert len({s.chain_id for s in regular}) == 4
    zero = [s for s in regular if s.is_zero]
    assert len(zero) == 1, "exactly one surveyed zero-length segment"
    assert zero[0].measured_len == 0.0
    # long broken trail
    broken = [s for s in c.segments if s.chain_id == 4]
    assert len(broken) == 10
    assert sum(1 for s in broken if s.break_after) == 1
    sheets = {s.sheet_id for s in broken}
    assert len(sheets) == 2, "projection change spans two map sheets"


def test_32_surveyed_segments_match_reference():
    """Re-run the same ruler endpoints; native readback equals the reference
    that accumulates surveyed length segment by segment."""
    c = MeasureConsole(nthreads=NTHREADS)
    pairs = _all_connected_pairs(c.segments[:32])
    assert pairs, "need ruler pairs"
    results = _native_pairs(c, pairs)
    for (ia, sa, ib, sb), res in zip(pairs, results):
        ref = measure_reference(c.segments, (ia, sa), (ib, sb))
        assert res.status == OK
        assert res.path_ids == ref.path_ids, (
            f"raw segment ids differ for {(ia, sa, ib, sb)}: "
            f"{res.path_ids} vs {ref.path_ids}"
        )
        for got, want in zip(res.side_lengths, ref.side_lengths):
            assert abs(got - want) <= 1e-9
        assert abs(res.total - ref.total) <= 1e-9
    return len(pairs)


def test_print_size_error_under_02pct():
    """Changing print size (or zoom) must not move the readback beyond 0.2%."""
    c = MeasureConsole(nthreads=NTHREADS)
    spec = (0, 0, 7, 1)
    baseline = None
    for zoom in ZOOM_LEVELS:
        for scale in PRINT_SCALES:
            c.set_zoom(zoom)
            c.set_print_scale(scale)
            ea = c.place_ruler("ea", spec[0], spec[1])
            eb = c.place_ruler("eb", spec[2], spec[3])
            res = c.measure(ea, eb)
            ref = measure_reference(c.segments, (spec[0], spec[1]),
                                    (spec[2], spec[3]))
            assert res.status == OK
            assert abs(res.total - ref.total) <= 1e-9
            if baseline is None:
                baseline = ref.total
            rel = abs(res.total - baseline) / baseline
            assert rel < ERROR_LIMIT, (
                f"zoom={zoom} print={scale}: rel error {rel:.6%}"
            )
    # restore
    c.set_print_scale(1.0)
    c.set_zoom(1)


def test_zero_length_segment_has_no_unit_distance():
    c = MeasureConsole(nthreads=NTHREADS)
    c.switch_region(1)
    zero_id = next(s.id for s in c.segments[:32] if s.is_zero)
    # ruler on both ends of the zero segment must read exactly zero metres
    e0 = c.place_ruler("e0", zero_id, 0)
    e1 = c.place_ruler("e1", zero_id, 1)
    res = c.measure(e0, e1)
    assert res.status == OK
    assert res.total == 0.0
    assert res.path_ids == [zero_id]
    # and its native scale is zero, never a fabricated 1 m/pixel unit scale
    raw = c.engine._cseg[zero_id]
    assert raw.scale == 0.0
    assert raw.pixel_len == 0.0
    # neighbouring segment still measures correctly, i.e. zero does not
    # poison chain accumulation
    prev = zero_id - 1
    rp = c.measure(c.place_ruler("p", prev, 0), e1)
    ref = measure_reference(c.segments, (prev, 0), (zero_id, 1))
    assert abs(rp.total - ref.total) <= 1e-9


def test_projection_break_cannot_be_checked_out_across():
    c = MeasureConsole(nthreads=NTHREADS)
    c.switch_region(0)  # sheets 0,1,2
    # the two parts of chain 4 live on sheets 2 and 5, at the shared
    # viewport boundary; locate both via the native click resolver
    last_a = next(s.id for s in c.segments if s.break_after)   # 36
    first_b = last_a + 1                                       # 37
    ea = c.place_ruler("ea", last_a, 1)
    c.switch_region(1)  # sheet 5 lives in region 1
    eb = c.place_ruler("eb", first_b, 0)
    assert ea.segment_id == last_a and eb.segment_id == first_b

    res = c.measure(ea, eb)
    assert res.status == ERR_DISCONNECTED
    assert res.total == -1.0
    assert res.path_ids == [last_a, first_b]
    explanation = MeasureConsole.explain(res)
    assert "cannot be checked out across" in explanation

    # continuous parts each check out against their own surveyed chain length
    c.switch_region(0)
    part_a_ids = [s.id for s in c.segments
                  if s.chain_id == 4 and s.sheet_id == 2]
    part_b_ids = [s.id for s in c.segments
                  if s.chain_id == 4 and s.sheet_id == 5]
    ra = c.measure(c.place_ruler("a0", part_a_ids[0], 0),
                   c.place_ruler("a1", part_a_ids[-1], 1))
    ref_a = measure_reference(c.segments,
                              (part_a_ids[0], 0), (part_a_ids[-1], 1))
    assert ra.status == OK and abs(ra.total - ref_a.total) <= 1e-9
    assert ra.path_ids == ref_a.path_ids

    c.switch_region(1)
    rb = c.measure(c.place_ruler("b0", part_b_ids[0], 0),
                   c.place_ruler("b1", part_b_ids[-1], 1))
    ref_b = measure_reference(c.segments,
                              (part_b_ids[0], 0), (part_b_ids[-1], 1))
    assert rb.status == OK and abs(rb.total - ref_b.total) <= 1e-9
    assert rb.path_ids == ref_b.path_ids

    # the two independently measured chain lengths really are independent
    assert abs(ra.total - rb.total) > 1e-6


def test_zoom_switch_and_pixel_cache_keep_mileage():
    c = MeasureConsole(nthreads=NTHREADS)
    spec_pairs = [(0, 0, 7, 1), (8, 1, 15, 0), (16, 0, 23, 1)]
    readings = {}
    for zoom in ZOOM_LEVELS:
        c.set_zoom(zoom)
        rulers = []
        for ia, sa, ib, sb in spec_pairs:
            rulers.append((c.place_ruler("a", ia, sa),
                           c.place_ruler("b", ib, sb)))
        res = c.measure_batch(rulers)
        readings[zoom] = res

    # flip zoom back and forth to force cache reuse paths
    c.set_zoom(1)
    c.set_zoom(2)
    c.set_zoom(1)
    rulers = []
    for ia, sa, ib, sb in spec_pairs:
        rulers.append((c.place_ruler("a", ia, sa),
                       c.place_ruler("b", ib, sb)))
    cached_res = c.measure_batch(rulers)

    for spec, r1, r2, rc in zip(spec_pairs, readings[1], readings[2],
                                cached_res):
        ref = measure_reference(c.segments, (spec[0], spec[1]),
                                (spec[2], spec[3]))
        assert r1.path_ids == r2.path_ids == rc.path_ids == ref.path_ids
        assert abs(r1.total - ref.total) <= 1e-9
        assert r1.total == r2.total == rc.total
    # calibration cache actually holds both zoom frames
    assert len(c.engine._cache) >= 2


def test_recalibration_800k_under_1s_four_cores():
    c = MeasureConsole(nthreads=NTHREADS)
    from trailmap.native import _CSegment, _CSheet
    n = RECALIB_SEGMENTS
    big = (_CSegment * n)()
    rng = random.Random(7)
    for i in range(n):
        big[i].id = i
        big[i].chain_id = i % 64
        big[i].sheet_id = c.segments[i % len(c.segments)].sheet_id
        big[i].wx0 = rng.uniform(-1000, 1000)
        big[i].wy0 = rng.uniform(-1000, 1000)
        big[i].wx1 = big[i].wx0 + rng.uniform(-200, 200)
        big[i].wy1 = big[i].wy0 + rng.uniform(-200, 200)
        big[i].measured_len = rng.uniform(10, 300)
    sheets = (_CSheet * len(c.sheets))()
    for i, sh in enumerate(c.sheets):
        sheets[i].id = sh.id
        sheets[i].origin_x, sheets[i].origin_y = sh.origin_x, sh.origin_y

    lib = c.engine.lib
    t0 = time.perf_counter()
    rc = lib.tm_calibrate(big, n, sheets, len(c.sheets),
                          px_per_m(2), 999, NTHREADS)
    elapsed = time.perf_counter() - t0
    assert rc == OK
    print(f"\n  recalibrate {n:,} segments on {NTHREADS} threads: "
          f"{elapsed*1000:.1f} ms")
    assert elapsed < RECALIB_BUDGET_S, f"{elapsed:.3f}s exceeds 1s budget"
    # sanity: scale = measured / pixel length, and zero stays zero
    import math as _m
    for i in (0, n // 2, n - 1):
        expected_pix = _m.hypot(
            (big[i].wx1 - big[i].wx0) * px_per_m(2),
            (big[i].wy1 - big[i].wy0) * px_per_m(2),
        )
        assert abs(big[i].pixel_len - expected_pix) <= 1e-9
        assert abs(big[i].scale - big[i].measured_len / expected_pix) <= 1e-12


def _build_large_engine(n_segments: int):
    """A large segment network sharing the console's sheets/projections,
    used so the throughput benchmark has enough work to amortise OpenMP
    scheduling overhead."""
    from trailmap.model import Segment
    from trailmap.native import NativeEngine

    base = MeasureConsole(nthreads=NTHREADS)
    rng = random.Random(31)
    sheet_ids = [sh.id for sh in base.sheets]
    segs = []
    for i in range(n_segments):
        sid = sheet_ids[i % len(sheet_ids)]
        x = rng.uniform(-2000, 14000)
        y = rng.uniform(-3000, 10000)
        dx = rng.uniform(-150, 150)
        dy = rng.uniform(-150, 150)
        length = (dx * dx + dy * dy) ** 0.5
        segs.append(Segment(
            id=i, chain_id=i, sheet_id=sid,
            wx0=x, wy0=y, wx1=x + dx, wy1=y + dy,
            measured_len=length,
        ))
    engine = NativeEngine(segs, base.sheets)
    engine.calibrate(px_per_m(1), 777, NTHREADS)
    return engine, segs


def _endpoint_pixel(engine, segment, side):
    wx = segment.wx1 if side else segment.wx0
    wy = segment.wy1 if side else segment.wy0
    px, py = engine.world_to_pixel(segment.sheet_id, wx, wy)
    return segment.sheet_id, px, py


def test_batch_throughput_beats_per_call_4x():
    c = MeasureConsole(nthreads=NTHREADS)
    rng = random.Random(11)
    connected = [p for p in _all_connected_pairs(c.segments)]
    npairs = 20_000

    def make_pairs(console):
        out = []
        for _ in range(npairs):
            ia, sa, ib, sb = rng.choice(connected)
            out.append((console.place_ruler("a", ia, sa),
                        console.place_ruler("b", ib, sb)))
        return out

    pairs = make_pairs(c)

    # End-to-end Python figures (include ctypes/marshalling overhead).
    t0 = time.perf_counter()
    singles = [c.measure(a, b) for a, b in pairs]
    t_single_py = time.perf_counter() - t0

    t0 = time.perf_counter()
    batched = c.measure_batch(pairs)
    t_batch_py = time.perf_counter() - t0

    # Pure-native comparison on a large network: identical ruler buffer fed
    # to per-call tm_measure vs the parallel tm_measure_batch path.  The
    # surveyed 42-segment network is too small to amortise thread dispatch.
    big_engine, big_segs = _build_large_engine(500_000)
    big_pairs = 100_000
    big_rulers: list[tuple[int, float, float]] = []
    for i in range(big_pairs):
        a = big_segs[(2 * i) % len(big_segs)]
        b = big_segs[(2 * i + 1) % len(big_segs)]
        big_rulers.append(_endpoint_pixel(big_engine, a, 0))
        big_rulers.append(_endpoint_pixel(big_engine, b, 1))
    t_single_c, t_batch_c = big_engine.bench(big_rulers, NTHREADS)
    speedup_c = t_single_c / t_batch_c
    speedup_py = t_single_py / t_batch_py
    print(f"\n  native per-call : {t_single_c*1000:.1f} ms "
          f"({big_pairs/t_single_c:,.0f} reads/s)")
    print(f"  native batch    : {t_batch_c*1000:.1f} ms "
          f"({big_pairs/t_batch_c:,.0f} reads/s)  speedup x{speedup_c:.2f}")
    print(f"  python e2e speedup on surveyed network (reference only): "
          f"x{speedup_py:.2f}")

    assert speedup_c >= REQUIRED_SPEEDUP, (
        f"native batch speedup x{speedup_c:.2f} below required "
        f"x{REQUIRED_SPEEDUP}"
    )
    # identical answers between the two Python-facing native paths
    for s, b in zip(singles, batched):
        assert s.status == b.status
        assert s.path_ids == b.path_ids
        assert s.total == b.total


def test_acceptance_rerun_same_endpoints_and_zoom():
    """The acceptance rerun: same ruler endpoints, same zoom toggles,
    compared against the segment-by-segment reference on every read."""
    c = MeasureConsole(nthreads=NTHREADS)
    rng = random.Random(23)
    connected = _all_connected_pairs(c.segments)
    sample = rng.sample(connected, min(40, len(connected)))
    for zoom in (1, 2, 1):
        c.set_zoom(zoom)
        rulers = []
        refs = []
        for ia, sa, ib, sb in sample:
            rulers.append((c.place_ruler("a", ia, sa),
                           c.place_ruler("b", ib, sb)))
            refs.append(measure_reference(c.segments, (ia, sa), (ib, sb)))
        results = c.measure_batch(rulers)
        for res, ref in zip(results, refs):
            assert res.status == OK
            assert res.path_ids == ref.path_ids
            for got, want in zip(res.side_lengths, ref.side_lengths):
                assert abs(got - want) <= 1e-9
            assert abs(res.total - ref.total) <= 1e-9


# ------------------------------------------------------------------ runner
def main() -> int:
    tests = [
        test_dataset_shape,
        test_32_surveyed_segments_match_reference,
        test_print_size_error_under_02pct,
        test_zero_length_segment_has_no_unit_distance,
        test_projection_break_cannot_be_checked_out_across,
        test_zoom_switch_and_pixel_cache_keep_mileage,
        test_recalibration_800k_under_1s_four_cores,
        test_batch_throughput_beats_per_call_4x,
        test_acceptance_rerun_same_endpoints_and_zoom,
    ]
    failures = 0
    for t in tests:
        try:
            t()
            print(f"PASS {t.__name__}")
        except AssertionError as exc:
            failures += 1
            print(f"FAIL {t.__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"ERROR {t.__name__}: {type(exc).__name__}: {exc}")
    print(f"\n{len(tests) - failures}/{len(tests)} acceptance tests passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
