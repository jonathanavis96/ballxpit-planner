/* BALL x PIT harvest loop: the C twin of harvest_sim.run_py (same operations in the same order, so the same
 * results; harvest_sim selftest checks it). Built by harvest_sim._core():
 *   cc -O2 -ffp-contract=off -fno-fast-math -shared -fPIC -o tools/build/harvest_core.so tools/harvest_core.c -lm
 * See tools/harvest_sim.py for where every rule comes from in the game code. */
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define WALL (-1)
#define BOTTOM (-2)
#define EMPTY (-9)
#define MAXB 64
#define MAXT 64

static uint64_t splitmix(uint64_t *s) {
    *s += 0x9E3779B97F4A7C15ULL;
    uint64_t z = *s;
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}

/* a scaffold / upgrade in progress reached its target (see hs_run) */
#define COMPLETE(j) do { bst[j] = 0; done[j] = 1; \
        if (rk1[j] != 0.0) { town_mult = town_mult + rk1[j]; rk_on = 1; } } while (0)

typedef struct {
    double x, y, dx, dy, sp;
    int flag, w, nt;
    int touch[MAXT];
} Ball;

/* the circle of shape s along the ray, within [t_in, t_out] and dist: 1 and (t, nx, ny) on a hit */
static int circ_hit(const double *ccx, const double *ccy, const double *ccr, int s, double x, double y, double dx,
                    double dy, double t_in, double t_out, double dist, double *t, double *nx, double *ny) {
    double ox = x - ccx[s];
    double oy = y - ccy[s];
    double r = ccr[s];
    double bq = ox * dx + oy * dy;
    double cq = ox * ox + oy * oy - r * r;
    double disc = bq * bq - cq;
    if (disc >= 0) {
        double tt = -bq - sqrt(disc);
        if (tt >= 0 && tt >= t_in - 1e-9 && tt <= t_out && tt <= dist) {
            *t = tt;
            *nx = (x + dx * tt - ccx[s]) / r;
            *ny = (y + dy * tt - ccy[s]) / r;
            return 1;
        }
    }
    return 0;
}

int hs_run(int gx0, int gy0, int gw, int gh, const int *grid, const int *ov, int n, const int *kind,
           const double *ccx, const double *ccy, const double *ccr,
           const double *bx0, const double *by0, const double *bx1, const double *by1,
           const int *res, const int *held0, const int *bps, const int *need0,
           const int *eff, const double *ea, const int *el, const int *ex,
           const int *eff1, const double *ea1, const int *el1, const int *ex1, const double *rk1,
           const int *f_off, const int *f_tg,
           const int *w_off, const int *w_idx, int nw, const double *w_speed, const double *w_mult,
           double town_mult0, double BASE_SPEED, const double *w_pick,
           const int *w_fast, const int *w_mast, const int *w_build, const int *w_pierce,
           double clock0, double dt0, double jit, double bottom_top, double player_y, double top, double left, double right,
           double ly, int own, int mini, const int *b0,
           double lx, double ax, double ay, uint64_t seed, double TILE, double LAUNCH_GAP, double SKIN,
           double ACCEL, double MAX_SPEED, double MASTER_SECS, int MASTER_MAX, int MAX_SUBSTEPS,
           int *bounces, int *took, int *bp, int *gold_out, int *wall_out, double *dur_out, double *ends,
           int *wb, int *wt, uint64_t *seen_ray, uint64_t *seen_pick, uint64_t *seen_shape) {
    /* seen_* (NULL: not wanted): bit sets of what this harvest read, for the search's exact reuse rule
     * (harvest_sim.run_seen): grid cells the raycasts examined, grid cells the wheat pickup looked up, layout
     * indices whose state was read (shapes in examined cells, wheat fields in looked-up cells). A layout change
     * that touches none of them cannot change one operation of this harvest.
     * Completion (BuildingInst.AddUpgradePts 0x1804AF1B0): when a scaffold or upgrade reaches its target it becomes an
     * ordinary building at once: same collider, no more points (the rest of that hit's points are lost), its effect
     * from the next hit on (an upgrade: from this hit, at the new level; eff1..ex1), and BuildingMgr.CalculateBonuses
     * runs, so a Road Keeper (rk1) speeds up the workers launched after it.
     * Mini-harvest (a Gatherer's Hut, notes/gatherer-hut.md): workers start at y = ly (PlayerY for a main harvest),
     * own >= 0 is the hut: a bounce on it is handled like any other and then the worker is removed (BaseGridMgr
     * .WorkerHitBuilding -> BaseMgr.RemoveWorker); mini = 1: no clock additions (Wheat/Wood/Stone Master, Monastery:
     * they add to the main harvest's clock, the hut's worker ends at its age); b0: every building's bounce count at
     * the start (NumBouncesThisHarvest is reset only when a main harvest launches). */
    int *held = malloc(sizeof(int) * (n + 1));
    int *need = malloc(sizeof(int) * (n + 1));
    int *bst = malloc(sizeof(int) * (n + 1));
    char *done = calloc(n + 1, 1);
    double town_mult = town_mult0;
    int rk_on = 0;
    char *alive = malloc(n + 1);
    int *mast_n = calloc(nw * 5 + 1, sizeof(int));
    Ball *balls = malloc(sizeof(Ball) * (nw + 1));
    int nb = 0, i;
    for (i = 0; i < n; i++) {
        held[i] = held0[i];
        need[i] = need0[i];
        bst[i] = bps[i];
        alive[i] = (kind[i] == 1 || kind[i] == 2) && (res[i] == 0 || held[i] > 0);
        bounces[i] = b0[i];
        took[i] = bp[i] = 0;
    }
    for (i = 0; i < nw; i++) { ends[i] = 0.0; wb[i] = 0; }
    for (i = 0; i < nw * 5; i++) wt[i] = 0;
    if (seen_ray) {
        memset(seen_ray, 0, sizeof(uint64_t) * ((gw * gh + 63) / 64));
        memset(seen_pick, 0, sizeof(uint64_t) * ((gw * gh + 63) / 64));
        memset(seen_shape, 0, sizeof(uint64_t) * ((n + 63) / 64));
    }
    int gold = 0, wallb = 0;
    uint64_t rng = seed;
    uint64_t frs = seed ^ 0xD1B54A32D192ED03ULL; /* frame-time stream (harvest_sim.FRAME_SALT) */
    double clock = clock0;
    double an = sqrt(ax * ax + ay * ay);
    ax = ax / an;
    ay = ay / an;
    double t = 0.0, last = -999.0;
    int nxt = 0;
    for (;;) {
        /* each frame's own delta (TimeMgr.MyUpdate: one fixed update per frame faster than 60 fps) */
        double dt = dt0;
        if (jit > 0.0) {
            uint64_t z = splitmix(&frs);
            dt = dt0 * (1.0 + jit * ((double)(z >> 11) * 1.1102230246251565e-16 * 2.0 - 1.0));
        }
        if (nxt < nw && t - last >= LAUNCH_GAP) {
            Ball *b = &balls[nb++];
            b->x = lx; b->y = ly; b->dx = ax; b->dy = ay;
            /* InitWorker reads WorkerMoveSpeed at launch: a Road Keeper completed earlier counts */
            b->sp = rk_on ? BASE_SPEED * town_mult * w_mult[nxt] : w_speed[nxt];
            b->flag = 0; b->nt = 0; b->w = nxt;
            last = t;
            nxt++;
        }
        int k = 0;
        while (k < nb) {
            Ball *b = &balls[k];
            int wi = b->w;
            double dist = b->sp * dt;
            int sub = 0, removed = 0;
            while (dist > 0 && sub < MAX_SUBSTEPS) {
                double x = b->x, y = b->y, dx = b->dx, dy = b->dy;
                double tx = x + dx * dist;
                double ty = y + dy * dist;
                int hit_s = EMPTY, home = 0;
                double th = 0.0, hnx = 0.0, hny = 0.0;
                int cx = (int)floor(x / TILE + 0.5);
                int cy = (int)floor(y / TILE + 0.5);
                int sx, sy;
                double tmx, tdx, tmy, tdy;
                if (dx > 0) { sx = 1; tmx = (((double)cx + 0.5) * TILE - x) / dx; tdx = TILE / dx; }
                else if (dx < 0) { sx = -1; tmx = (((double)cx - 0.5) * TILE - x) / dx; tdx = -TILE / dx; }
                else { sx = 0; tmx = 1e300; tdx = 1e300; }
                if (dy > 0) { sy = 1; tmy = (((double)cy + 0.5) * TILE - y) / dy; tdy = TILE / dy; }
                else if (dy < 0) { sy = -1; tmy = (((double)cy - 0.5) * TILE - y) / dy; tdy = -TILE / dy; }
                else { sy = 0; tmy = 1e300; tdy = 1e300; }
                double t_in = 0.0;
                int axis = 0, first = 1, skipb = y < bottom_top;
                while (t_in <= dist) {
                    int gx = cx - gx0, gy = cy - gy0;
                    int in_ = gx >= 0 && gx < gw && gy >= 0 && gy < gh;
                    int s = in_ ? grid[gy * gw + gx] : WALL;
                    int o = in_ ? ov[gy * gw + gx] : -1;
                    if (seen_ray && in_) {
                        int c_ = gy * gw + gx;
                        seen_ray[c_ >> 6] |= 1ULL << (c_ & 63);
                        if (s >= 0) seen_shape[s >> 6] |= 1ULL << (s & 63);
                        if (o >= 0) seen_shape[o >> 6] |= 1ULL << (o & 63);
                    }
                    int found = 0;
                    double t_out = tmx < tmy ? tmx : tmy;
                    if (s != EMPTY && (s < 0 || alive[s])) {
                        if (s >= 0 && kind[s] == 2) {
                            if (circ_hit(ccx, ccy, ccr, s, x, y, dx, dy, t_in, t_out, dist, &th, &hnx, &hny)) {
                                hit_s = s;
                                found = 1;
                            }
                        } else if (!first) {
                            hit_s = s; th = t_in;
                            if (axis == 1) { hnx = (double)(-sx); hny = 0.0; }
                            else { hnx = 0.0; hny = (double)(-sy); }
                            found = 1;
                        }
                    }
                    if (o >= 0 && o != s && alive[o]) {
                        /* a circle reaching into this cell from outside its footprint */
                        double t2, nx2, ny2;
                        if (circ_hit(ccx, ccy, ccr, o, x, y, dx, dy, t_in, t_out, dist, &t2, &nx2, &ny2)
                            && (!found || t2 < th)) {
                            hit_s = o; th = t2; hnx = nx2; hny = ny2;
                            found = 1;
                        }
                    }
                    if (found) break;
                    first = 0;
                    if (tmx < tmy) { t_in = tmx; tmx += tdx; cx += sx; axis = 1; }
                    else { t_in = tmy; tmy += tdy; cy += sy; axis = 2; }
                }
                /* the bottom wall: the plane y = bottom_top, unless the ray starts below it (inside the collider) */
                if (!skipb && dy < 0) {
                    double tb = (bottom_top - y) / dy;
                    if (tb <= dist && (hit_s == EMPTY || tb < th)) {
                        hit_s = BOTTOM; th = tb; hnx = 0.0; hny = 1.0;
                    }
                }
                double nx_, ny_;
                if (hit_s == EMPTY) {
                    nx_ = tx; ny_ = ty; dist = 0.0;
                } else {
                    int s = hit_s, bounce = 1;
                    wb[wi]++;
                    if (s < 0) {
                        wallb++;
                    } else {
                        int rc = res[s];
                        if (rc) {
                            if (held[s] > 0) {
                                int amt = w_fast[wi * 5 + rc];
                                if (amt > held[s]) amt = held[s];
                                held[s] -= amt;
                                took[s] += amt;
                                wt[wi * 5 + rc] += amt;
                                int ml = w_mast[wi * 5 + rc];
                                if (ml && !mini && mast_n[wi * 5 + rc] < MASTER_MAX) {
                                    mast_n[wi * 5 + rc]++;
                                    clock += MASTER_SECS * ml;
                                }
                                if (held[s] <= 0) alive[s] = 0;
                            }
                            if (w_pierce[wi * 5 + rc]) bounce = 0;
                        } else {
                            int st = bst[s];
                            if (st) {
                                int add = w_build[wi];
                                if (add > need[s]) add = need[s];
                                need[s] -= add;
                                bp[s] += add;
                                if (need[s] <= 0) COMPLETE(s);
                            }
                            int e = done[s] ? eff1[s] : eff[s];
                            double ea_ = done[s] ? ea1[s] : ea[s];
                            int el_ = done[s] ? el1[s] : el[s], ex_ = done[s] ? ex1[s] : ex[s];
                            if (e && st != 1) {
                                if (e == 1) {
                                    if (bounces[s] < el_) {
                                        uint64_t z = splitmix(&rng);
                                        gold += 1 + (int)(z % (uint64_t)(int)ea_) + ex_;
                                    }
                                } else if (e == 2) {
                                    if (bounces[s] < el_) b->sp = b->sp * ea_;
                                } else if (e == 3) {
                                    if (bounces[s] < el_ && !mini) clock += ea_;
                                } else {
                                    int a_ = (int)ea_, q;
                                    for (q = f_off[s]; q < f_off[s + 1]; q++) {
                                        int j = f_tg[q];
                                        if (bst[j]) {
                                            int add = a_ < need[j] ? a_ : need[j];
                                            need[j] -= add;
                                            bp[j] += add;
                                            if (need[j] <= 0) COMPLETE(j);
                                        }
                                    }
                                }
                            }
                        }
                        bounces[s]++;
                        if (s == own) home = 1;
                    }
                    if (!bounce) {
                        nx_ = tx; ny_ = ty; dist = 0.0;
                    } else {
                        double hx = x + dx * th;
                        double hy = y + dy * th;
                        double d2 = dx * hnx + dy * hny;
                        double rx = dx - 2 * d2 * hnx;
                        double ry = dy - 2 * d2 * hny;
                        double rn = sqrt(rx * rx + ry * ry);
                        rx = rx / rn;
                        ry = ry / rn;
                        b->dx = rx; b->dy = ry;
                        nx_ = hx + rx * SKIN;
                        ny_ = hy + ry * SKIN;
                        double ex_ = nx_ - x, ey_ = ny_ - y;
                        dist -= sqrt(ex_ * ex_ + ey_ * ey_);
                        double sp = b->sp + ACCEL;
                        b->sp = sp < MAX_SPEED ? sp : MAX_SPEED;
                        b->flag = 1;
                    }
                }
                if (home) {
                    removed = 1;
                    ends[wi] = -t - 1e-9;
                    break;
                }
                if (b->dy < 0 && (ny_ < player_y || ny_ > top || nx_ < left || nx_ > right)) {
                    removed = 1;
                    ends[wi] = -t - 1e-9;
                    break;
                }
                {
                    int gx = (int)floor(x / TILE + 0.5) - gx0;
                    int gy = (int)floor(y / TILE + 0.5) - gy0;
                    int ci = (gx >= 0 && gx < gw && gy >= 0 && gy < gh) ? gy * gw + gx : -1;
                    int lo = ci >= 0 ? w_off[ci] : 0, hi = ci >= 0 ? w_off[ci + 1] : 0;
                    if (seen_ray && ci >= 0) {
                        int q_;
                        seen_pick[ci >> 6] |= 1ULL << (ci & 63);
                        for (q_ = lo; q_ < hi; q_++) seen_shape[w_idx[q_] >> 6] |= 1ULL << (w_idx[q_] & 63);
                    }
                    if (lo < hi || b->nt) {
                        double pr = w_pick[wi];
                        int now[MAXT], nn = 0, q, m;
                        for (q = lo; q < hi; q++) {
                            int ii = w_idx[q];
                            double qx = x < bx0[ii] ? bx0[ii] : (x > bx1[ii] ? bx1[ii] : x);
                            double qy = y < by0[ii] ? by0[ii] : (y > by1[ii] ? by1[ii] : y);
                            if ((x - qx) * (x - qx) + (y - qy) * (y - qy) <= pr * pr && nn < MAXT) now[nn++] = ii;
                        }
                        for (q = 0; q < nn; q++) {
                            int ii = now[q], was = 0;
                            for (m = 0; m < b->nt; m++) if (b->touch[m] == ii) { was = 1; break; }
                            if (!was || b->flag) {
                                bounces[ii]++;  /* wheat: pickup touches */
                                if (held[ii] > 0) {
                                    int amt = w_fast[wi * 5 + 1];
                                    if (amt > held[ii]) amt = held[ii];
                                    held[ii] -= amt;
                                    took[ii] += amt;
                                    wt[wi * 5 + 1] += amt;
                                    int ml = w_mast[wi * 5 + 1];
                                    if (ml && !mini && mast_n[wi * 5 + 1] < MASTER_MAX) {
                                        mast_n[wi * 5 + 1]++;
                                        clock += MASTER_SECS * ml;
                                    }
                                }
                                b->flag = 0;
                            }
                        }
                        memcpy(b->touch, now, sizeof(int) * nn);
                        b->nt = nn;
                    }
                }
                b->x = nx_; b->y = ny_;
                sub++;
            }
            if (removed) {
                memmove(&balls[k], &balls[k + 1], sizeof(Ball) * (nb - k - 1));
                nb--;
            } else {
                k++;
            }
        }
        t += dt;
        clock -= dt;
        if (clock <= 0) {
            for (k = 0; k < nb; k++) ends[balls[k].w] = t;
            break;
        }
        if (nxt >= nw && nb == 0) break;
    }
    *gold_out = gold;
    *wall_out = wallb;
    *dur_out = t;
    free(held); free(need); free(bst); free(done); free(alive); free(mast_n); free(balls);
    return 0;
}
