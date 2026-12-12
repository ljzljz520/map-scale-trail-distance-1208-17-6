"""End-to-end demonstration of the map distance-measurement console.

Run:  python3 -m trailmap.demo
"""
from __future__ import annotations

from . import MeasureConsole, measure_reference
from .dataset import PRINT_SCALES, ZOOM_LEVELS
from .native import ERR_DISCONNECTED


def main() -> None:
    c = MeasureConsole(nthreads=4)

    print("== surveyed network ==")
    print(f"segments={len(c.segments)} sheets={len(c.sheets)} "
          f"regions={[r.id for r in c.regions]}")
    zero_id = next(s.id for s in c.segments[:32] if s.is_zero)
    print(f"zero-length surveyed segment id={zero_id}")

    print("\n== ruler readback across a connected chain, all projections ==")
    spec = (0, 0, 7, 1)
    ref = measure_reference(c.segments, (spec[0], spec[1]),
                            (spec[2], spec[3]))
    for zoom in ZOOM_LEVELS:
        for print_scale in PRINT_SCALES:
            c.set_zoom(zoom)
            c.set_print_scale(print_scale)
            a = c.place_ruler("a", spec[0], spec[1])
            b = c.place_ruler("b", spec[2], spec[3])
            r = c.measure(a, b)
            rel = abs(r.total - ref.total) / ref.total
            print(f"zoom={zoom} print={print_scale:<4} "
                  f"ids={r.path_ids} readback={r.total:.6f} m "
                  f"rel_err={rel:.2e}")

    print("\n== zero-length segment ==")
    c.switch_region(1)
    z0 = c.place_ruler("z0", zero_id, 0)
    z1 = c.place_ruler("z1", zero_id, 1)
    rz = c.measure(z0, z1)
    print(f"measure across segment {zero_id}: total={rz.total} m "
          f"(no fabricated unit distance)")

    print("\n== projection-break long trail (no cross-break checkout) ==")
    c.switch_region(0)
    last_a = next(s.id for s in c.segments if s.break_after)
    ea = c.place_ruler("ea", last_a, 1)
    c.switch_region(1)
    eb = c.place_ruler("eb", last_a + 1, 0)
    rb = c.measure(ea, eb)
    assert rb.status == ERR_DISCONNECTED
    print(MeasureConsole.explain(rb))

    print("\n== native batch vs per-call throughput ==")
    import random
    from .tests.acceptance_test import _all_connected_pairs, _build_large_engine
    big_engine, big_segs = _build_large_engine(500_000)
    rng = random.Random(3)
    rulers = []
    for i in range(100_000):
        sa = big_segs[(2 * i) % len(big_segs)]
        sb = big_segs[(2 * i + 1) % len(big_segs)]
        rulers.append(
            (sa.sheet_id, *big_engine.world_to_pixel(sa.sheet_id, sa.wx0, sa.wy0))
        )
        rulers.append(
            (sb.sheet_id, *big_engine.world_to_pixel(sb.sheet_id, sb.wx1, sb.wy1))
        )
    t_single, t_batch = big_engine.bench(rulers, 4)
    print(f"per-call {t_single*1000:.1f} ms vs batch {t_batch*1000:.1f} ms "
          f"=> x{t_single / t_batch:.2f} throughput")


if __name__ == "__main__":
    main()
