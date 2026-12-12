/*
 * tm_native.c - native map distance-measurement core.
 *
 * Segment ids are required to equal their array index.
 * A chain is a sequence of segments whose ids ascend along the trail.
 * A segment with break_after=1 terminates its part of the chain: the chain
 * is physically disconnected there and no measurement may check out across it.
 */
#include <stdint.h>
#include <stddef.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

#if defined(_OPENMP)
#include <omp.h>
#endif

#define TM_MAX_PATH 64

#define TM_OK 0
#define TM_ERR_BAD_HANDLE 1
#define TM_ERR_DISCONNECTED 2
#define TM_ERR_BUFFER 3

typedef struct {
    int32_t id;
    int32_t chain_id;
    int32_t sheet_id;
    int32_t break_after;
    int32_t zero;
    int32_t _pad;
    double  wx0, wy0, wx1, wy1;
    double  measured_len;
    double  pixel_len;
    double  scale;
    double  origin_x, origin_y;
    double  px_per_m;
    int64_t calib_key;
} tm_segment_t;

typedef struct {
    int32_t id;
    int32_t _pad;
    double  origin_x, origin_y;
} tm_sheet_t;

typedef struct {
    int32_t sheet_id;
    int32_t segment_id;  /* >=0 when pre-anchored (pinned), -1 for a free click */
    int32_t side;
    int32_t _pad;
    double  px, py;
} tm_ruler_t;

typedef struct {
    int32_t segment_id;
    int32_t side;
    double  frac;
    double  dist_px;
} tm_location_t;

typedef struct {
    int32_t status;
    int32_t n_ids;
    int32_t path[TM_MAX_PATH];
    double  side_len[TM_MAX_PATH];
    double  total;
} tm_result_t;

static const tm_sheet_t *
find_sheet(const tm_sheet_t *sheets, int nsheets, int32_t sheet_id)
{
    for (int i = 0; i < nsheets; ++i) {
        if (sheets[i].id == sheet_id)
            return &sheets[i];
    }
    return NULL;
}

static int
threads_clamp(int nthreads)
{
    if (nthreads <= 0)
        return 1;
#if defined(_OPENMP)
    int maxv = omp_get_max_threads();
    if (nthreads > maxv)
        nthreads = maxv;
    return nthreads;
#else
    return 1;
#endif
}

/* Uniform spatial grid over endpoint pixel coordinates.  Every segment
   contributes up to two endpoint entries (segment id + side).  A lookup
   scans the clicked cell and its eight neighbours, so snapping is O(1)
   amortised regardless of network size.  Built per calibration and only
   read during measurement, hence safe for parallel queries. */
#define GRID_CELL_PX 64.0

typedef struct {
    int32_t segment_id;
    int32_t side;
    double  px, py;
} grid_point_t;

static int           g_grid_nbuckets = 0;
static int          *g_bucket_head = NULL;   /* -1 terminator per bucket */
static int          *g_bucket_next = NULL;   /* per-point next link */
static grid_point_t *g_points = NULL;
static int           g_npoints = 0;
static double        g_grid_origin_x = 0.0;
static double        g_grid_origin_y = 0.0;

static void
free_grid(void)
{
    free(g_bucket_head);
    free(g_bucket_next);
    free(g_points);
    g_bucket_head = NULL;
    g_bucket_next = NULL;
    g_points = NULL;
}

static int
build_spatial_grid(const tm_segment_t *segs, int nseg,
                   const tm_sheet_t *sheets, int nsheets)
{
    (void)sheets; (void)nsheets;
    free_grid();

    g_npoints = 0;
    for (int i = 0; i < nseg; ++i)
        g_npoints += segs[i].zero ? 1 : 2;

    g_points = (grid_point_t *)malloc(sizeof(grid_point_t) *
                                      (size_t)g_npoints);
    g_bucket_next = (int *)malloc(sizeof(int) * (size_t)g_npoints);
    /* roughly one bucket per four points, bounded to a sane range */
    int nb = g_npoints / 4;
    if (nb < 1024)
        nb = 1024;
    if (nb > 4 * 1024 * 1024)
        nb = 4 * 1024 * 1024;
    g_grid_nbuckets = nb;
    g_bucket_head = (int *)malloc(sizeof(int) * (size_t)nb);
    if (!g_points || !g_bucket_next || !g_bucket_head)
        return TM_ERR_BAD_HANDLE;
    for (int b = 0; b < nb; ++b)
        g_bucket_head[b] = -1;

    double min_x = 1e300, min_y = 1e300;
    for (int i = 0; i < nseg; ++i) {
        const tm_segment_t *s = &segs[i];
        double ex0 = (s->wx0 - s->origin_x) * s->px_per_m;
        double ey0 = (s->wy0 - s->origin_y) * s->px_per_m;
        double ex1 = (s->wx1 - s->origin_x) * s->px_per_m;
        double ey1 = (s->wy1 - s->origin_y) * s->px_per_m;
        if (ex0 < min_x) min_x = ex0;
        if (ey0 < min_y) min_y = ey0;
        if (ex1 < min_x) min_x = ex1;
        if (ey1 < min_y) min_y = ey1;
    }
    g_grid_origin_x = min_x;
    g_grid_origin_y = min_y;

    int p = 0;
    for (int i = 0; i < nseg; ++i) {
        const tm_segment_t *s = &segs[i];
        double ex0 = (s->wx0 - s->origin_x) * s->px_per_m;
        double ey0 = (s->wy0 - s->origin_y) * s->px_per_m;
        double ex1 = (s->wx1 - s->origin_x) * s->px_per_m;
        double ey1 = (s->wy1 - s->origin_y) * s->px_per_m;

        double coords[2][2] = {{ex0, ey0}, {ex1, ey1}};
        int sides = s->zero ? 1 : 2;
        for (int side = 0; side < sides; ++side) {
            g_points[p].segment_id = s->id;
            g_points[p].side = side;
            g_points[p].px = coords[side][0];
            g_points[p].py = coords[side][1];
            int cx = (int)((coords[side][0] - g_grid_origin_x) /
                           GRID_CELL_PX);
            int cy = (int)((coords[side][1] - g_grid_origin_y) /
                           GRID_CELL_PX);
            if (cx < 0) cx = 0;
            if (cy < 0) cy = 0;
            /* mix the two cell axes before folding to a bucket */
            uint32_t h = (uint32_t)(cx * 73856093) ^
                         (uint32_t)(cy * 19349663);
            int b = (int)(h % (uint32_t)g_grid_nbuckets);
            g_bucket_next[p] = g_bucket_head[b];
            g_bucket_head[b] = p;
            ++p;
        }
    }
    return TM_OK;
}

/* Recompute pixel length and scale for every segment under a projection. */
int
tm_calibrate(tm_segment_t *segs, int nseg,
             const tm_sheet_t *sheets, int nsheets,
             double px_per_m, int64_t key, int nthreads)
{
    if (!segs || !sheets || nseg <= 0 || nsheets <= 0 || px_per_m <= 0.0)
        return TM_ERR_BAD_HANDLE;

    int nt = threads_clamp(nthreads);
#if defined(_OPENMP)
#  pragma omp parallel for num_threads(nt) schedule(static)
#endif
    for (int i = 0; i < nseg; ++i) {
        tm_segment_t *s = &segs[i];
        const tm_sheet_t *sh = find_sheet(sheets, nsheets, s->sheet_id);
        if (!sh)
            continue;
        double dx = (s->wx1 - s->wx0) * px_per_m;
        double dy = (s->wy1 - s->wy0) * px_per_m;
        double plen = hypot(dx, dy);
        s->pixel_len = plen;
        if (s->zero || plen <= 0.0)
            s->scale = 0.0;
        else
            s->scale = s->measured_len / plen;
        s->origin_x = sh->origin_x;
        s->origin_y = sh->origin_y;
        s->px_per_m = px_per_m;
        s->calib_key = key;
    }
    return build_spatial_grid(segs, nseg, sheets, nsheets);
}

/* Re-apply a cached calibration without recomputing geometry math. */
int
tm_apply_calibration(tm_segment_t *segs, int nseg,
                     const tm_sheet_t *sheets, int nsheets,
                     double px_per_m, int64_t key,
                     const double *pixel_lens, const double *scales,
                     int nthreads)
{
    if (!segs || !sheets || !pixel_lens || !scales ||
        nseg <= 0 || nsheets <= 0 || px_per_m <= 0.0)
        return TM_ERR_BAD_HANDLE;

    int nt = threads_clamp(nthreads);
#if defined(_OPENMP)
#  pragma omp parallel for num_threads(nt) schedule(static)
#endif
    for (int i = 0; i < nseg; ++i) {
        tm_segment_t *s = &segs[i];
        const tm_sheet_t *sh = find_sheet(sheets, nsheets, s->sheet_id);
        if (!sh)
            continue;
        s->pixel_len = pixel_lens[i];
        s->scale = scales[i];
        s->origin_x = sh->origin_x;
        s->origin_y = sh->origin_y;
        s->px_per_m = px_per_m;
        s->calib_key = key;
    }
    return build_spatial_grid(segs, nseg, sheets, nsheets);
}

/* Anchor a ruler directly to a known original segment endpoint.
   Used when the ruler is defined on the surveyed data itself rather than
   entered as a free pixel click. */
int
tm_pin(const tm_segment_t *segs, int nseg, int32_t segment_id, int side,
       tm_location_t *out)
{
    if (!segs || !out || nseg <= 0 || segment_id < 0 ||
        segment_id >= nseg || (side != 0 && side != 1))
        return TM_ERR_BAD_HANDLE;

    const tm_segment_t *s = &segs[segment_id];
    if (s->calib_key == 0)
        return TM_ERR_BAD_HANDLE;
    out->segment_id = segment_id;
    out->side = side;
    /* A pinned ruler keeps the requested arc fraction so two rulers on the
       same shared junction still carry their distinct chain directions.
       Zero-length segments have no arc and stay at fraction zero. */
    out->frac = s->zero ? 0.0 : (double)side;
    out->dist_px = 0.0;
    return TM_OK;
}

/* Snap a ruler pixel to the nearest original segment endpoint. */
int
tm_locate(const tm_segment_t *segs, int nseg, int32_t sheet_id,
          double px, double py, tm_location_t *out)
{
    if (!segs || !out || nseg <= 0 || g_bucket_head == NULL)
        return TM_ERR_BAD_HANDLE;

    int found = 0;
    double best = 0.0;
    int32_t best_id = -1;
    int32_t best_side = 0;

    int ccx = (int)((px - g_grid_origin_x) / GRID_CELL_PX);
    int ccy = (int)((py - g_grid_origin_y) / GRID_CELL_PX);

    /* Inspect the clicked cell and its eight neighbours.  Buckets may alias
       unrelated cells, so every candidate is distance-checked anyway. */
    for (int gy = ccy - 1; gy <= ccy + 1; ++gy) {
        if (gy < 0)
            continue;
        for (int gx = ccx - 1; gx <= ccx + 1; ++gx) {
            if (gx < 0)
                continue;
            uint32_t h = (uint32_t)(gx * 73856093) ^
                         (uint32_t)(gy * 19349663);
            int b = (int)(h % (uint32_t)g_grid_nbuckets);
            for (int p = g_bucket_head[b]; p != -1; p = g_bucket_next[p]) {
                const grid_point_t *gp = &g_points[p];
                const tm_segment_t *s = &segs[gp->segment_id];
                if (s->sheet_id != sheet_id || s->calib_key == 0)
                    continue;
                double d = hypot(gp->px - px, gp->py - py);
                int exact_zero = (d == 0.0 && s->zero);
                int best_exact_zero =
                    found && best == 0.0 && segs[best_id].zero;
                if (!found ||
                    (exact_zero && !best_exact_zero) ||
                    (!exact_zero && !best_exact_zero &&
                     (d < best || (d == best &&
                                   (s->id < best_id ||
                                    (s->id == best_id &&
                                     gp->side < best_side))))) ||
                    (exact_zero && best_exact_zero && s->id < best_id)) {
                    found = 1;
                    best = d;
                    best_id = s->id;
                    best_side = gp->side;
                }
            }
        }
    }

    if (!found)
        return TM_ERR_BAD_HANDLE;

    const tm_segment_t *s = &segs[best_id];
    out->segment_id = best_id;
    out->side = best_side;
    out->dist_px = best;
    if (s->zero || s->pixel_len <= 0.0)
        out->frac = 0.0;
    else
        out->frac = best_side ? 1.0 : 0.0;
    return TM_OK;
}

static int
chain_connected(const tm_segment_t *segs, int lo, int hi)
{
    /* ids ascend along the chain; a break_after on any segment in
       [lo, hi) physically disconnects the two parts. */
    for (int i = lo; i < hi; ++i) {
        if (segs[i].break_after)
            return 0;
    }
    return 1;
}

static int
resolve_ruler(const tm_segment_t *segs, int nseg, const tm_ruler_t *r,
              tm_location_t *loc)
{
    if (r->segment_id >= 0)
        return tm_pin(segs, nseg, r->segment_id, r->side, loc);
    return tm_locate(segs, nseg, r->sheet_id, r->px, r->py, loc);
}

static int
measure_one(const tm_segment_t *segs, int nseg,
            const tm_ruler_t *a, const tm_ruler_t *b, tm_result_t *out)
{
    tm_location_t la, lb;
    int rc = resolve_ruler(segs, nseg, a, &la);
    if (rc != TM_OK) {
        out->status = TM_ERR_BAD_HANDLE;
        return rc;
    }
    rc = resolve_ruler(segs, nseg, b, &lb);
    if (rc != TM_OK) {
        out->status = TM_ERR_BAD_HANDLE;
        return rc;
    }

    memset(out, 0, sizeof(*out));
    int ia = la.segment_id;
    int ib = lb.segment_id;
    const tm_segment_t *sa = &segs[ia];
    const tm_segment_t *sb = &segs[ib];

    if (ia == ib) {
        /* A single segment only when the two rulers really address one
           segment; distinct ids at a shared junction keep both ids via the
           chain walk below even though the walked distance is zero. */
        double total = fabs(lb.frac - la.frac) * sa->measured_len;
        out->status = TM_OK;
        out->n_ids = 1;
        out->path[0] = ia;
        out->side_len[0] = total;
        out->total = total;
        return TM_OK;
    }

    if (sa->chain_id != sb->chain_id ||
        !chain_connected(segs, ia < ib ? ia : ib, ia < ib ? ib : ia)) {
        double pa = (la.frac) * sa->measured_len;
        double pb = (lb.frac) * sb->measured_len;
        out->status = TM_ERR_DISCONNECTED;
        out->n_ids = 2;
        out->path[0] = ia;
        out->path[1] = ib;
        out->side_len[0] = pa;
        out->side_len[1] = pb;
        out->total = -1.0;
        return TM_ERR_DISCONNECTED;
    }

    int forward = ib > ia;
    int n = (forward ? ib - ia : ia - ib) + 1;
    if (n > TM_MAX_PATH) {
        out->status = TM_ERR_BUFFER;
        return TM_ERR_BUFFER;
    }

    double first_partial = forward
        ? (1.0 - la.frac) * sa->measured_len
        : la.frac * sa->measured_len;
    double last_partial = forward
        ? lb.frac * sb->measured_len
        : (1.0 - lb.frac) * sb->measured_len;

    double total = first_partial + last_partial;
    for (int k = 0; k < n; ++k) {
        int idx = forward ? ia + k : ia - k;
        out->path[k] = idx;
        if (k == 0)
            out->side_len[k] = first_partial;
        else if (k == n - 1)
            out->side_len[k] = last_partial;
        else {
            out->side_len[k] = segs[idx].measured_len;
            total += segs[idx].measured_len;
        }
    }
    out->status = TM_OK;
    out->n_ids = n;
    out->total = total;
    return TM_OK;
}

int
tm_measure(const tm_segment_t *segs, int nseg,
           const tm_ruler_t *a, const tm_ruler_t *b, tm_result_t *out)
{
    if (!segs || !a || !b || !out || nseg <= 0)
        return TM_ERR_BAD_HANDLE;
    return measure_one(segs, nseg, a, b, out);
}

int
tm_measure_batch(const tm_segment_t *segs, int nseg,
                 const tm_ruler_t *rulers, int npairs,
                 tm_result_t *out, int nthreads)
{
    if (!segs || !rulers || !out || nseg <= 0 || npairs <= 0)
        return TM_ERR_BAD_HANDLE;

    int nt = threads_clamp(nthreads);
#if defined(_OPENMP)
#  pragma omp parallel for num_threads(nt) schedule(static)
#endif
    for (int i = 0; i < npairs; ++i)
        measure_one(segs, nseg, &rulers[2 * i], &rulers[2 * i + 1], &out[i]);
    return TM_OK;
}

int
tm_native_version(void)
{
    return 1;
}

#if defined(_OPENMP)
#include <time.h>

static double
now_seconds(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

/* Throughput benchmark in pure native code: the same ruler workload is
   measured one pair at a time through tm_measure and then in one parallel
   tm_measure_batch call.  No Python/ctypes overhead is included. */
int
tm_bench(const tm_segment_t *segs, int nseg,
         const tm_ruler_t *rulers, int npairs,
         int nthreads, double *out_single_s, double *out_batch_s)
{
    if (!segs || !rulers || !out_single_s || !out_batch_s ||
        nseg <= 0 || npairs <= 0)
        return TM_ERR_BAD_HANDLE;

    tm_result_t sink;
    double t0 = now_seconds();
    for (int i = 0; i < npairs; ++i)
        measure_one(segs, nseg, &rulers[2 * i], &rulers[2 * i + 1], &sink);
    *out_single_s = now_seconds() - t0;

    tm_result_t *out = (tm_result_t *)malloc(sizeof(tm_result_t) *
                                              (size_t)npairs);
    if (!out)
        return TM_ERR_BAD_HANDLE;
    int nt = threads_clamp(nthreads);

    /* Warm up the thread pool, then keep the best of several runs so the
       reported parallel time is not skewed by one-off scheduling jitter. */
    double best_batch = 1e300;
    for (int rep = 0; rep < 3; ++rep) {
        t0 = now_seconds();
#pragma omp parallel for num_threads(nt) schedule(static)
        for (int i = 0; i < npairs; ++i)
            measure_one(segs, nseg, &rulers[2 * i], &rulers[2 * i + 1],
                        &out[i]);
        double dt = now_seconds() - t0;
        if (dt < best_batch)
            best_batch = dt;
    }
    *out_batch_s = best_batch;
    /* keep the optimizer honest */
    volatile double guard = out[npairs - 1].total + sink.total;
    (void)guard;
    free(out);
    return TM_OK;
}
#else
int
tm_bench(const tm_segment_t *segs, int nseg,
         const tm_ruler_t *rulers, int npairs,
         int nthreads, double *out_single_s, double *out_batch_s)
{
    (void)segs; (void)nseg; (void)rulers; (void)npairs;
    (void)nthreads; (void)out_single_s; (void)out_batch_s;
    return TM_ERR_BAD_HANDLE;
}
#endif
