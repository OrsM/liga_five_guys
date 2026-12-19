#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>

#define POSITIONS 4
#define KMAX 6
#define NEG (-1e300)
#define MAXPOOL 32
#define MAXKEEP 8
#define MAXSHAPE 16

typedef struct {
  int R, RP, nshape, lmax;
  int depth[POSITIONS];
  int shape[MAXSHAPE][POSITIONS];
  int *len, *idx;
  double *val;
  double points;
  int bitpos[POSITIONS][32];
  int lanesize[POSITIONS];
  uint32_t lane[POSITIONS];
  double *T[POSITIONS];
  unsigned char *have[POSITIONS];
} Side;

static size_t cell(int sub, int k, int RP) { return ((size_t)sub * KMAX + k) * RP; }

void *side_new(int R, int nshape, const int *depth, const int *shape, int lmax, const int *len, const int *idx, const double *val, double points) {
  if (nshape > MAXSHAPE) return NULL;
  Side *s = calloc(1, sizeof(Side));
  s->R = R; s->RP = (R + 3) & ~3; s->nshape = nshape; s->lmax = lmax; s->points = points;
  memcpy(s->depth, depth, sizeof(int) * POSITIONS);
  for (int h = 0; h < nshape; h++) for (int p = 0; p < POSITIONS; p++) s->shape[h][p] = shape[h * POSITIONS + p];
  s->len = malloc(sizeof(int) * R * POSITIONS); memcpy(s->len, len, sizeof(int) * R * POSITIONS);
  size_t nv = (size_t)R * POSITIONS * lmax;
  s->idx = malloc(sizeof(int) * (nv ? nv : 1)); if (nv) memcpy(s->idx, idx, sizeof(int) * nv);
  s->val = malloc(sizeof(double) * (nv ? nv : 1)); if (nv) memcpy(s->val, val, sizeof(double) * nv);
  for (int p = 0; p < POSITIONS; p++) {
    uint32_t lm = 0;
    if (R > 0) for (int j = 0; j < s->len[p]; j++) lm |= 1u << s->idx[(size_t)p * lmax + j];
    s->lane[p] = lm;
    int n = 0;
    for (int b = 0; b < 32; b++) if ((lm >> b) & 1u) s->bitpos[p][n++] = b;
    s->lanesize[p] = n;
    if (n > 20) { free(s); return NULL; }
    size_t nsub = (size_t)1 << n;
    s->T[p] = calloc(nsub * KMAX * s->RP, sizeof(double));
    s->have[p] = calloc(nsub, 1);
  }
  return s;
}

void side_free(void *vs) {
  Side *s = vs;
  if (!s) return;
  for (int p = 0; p < POSITIONS; p++) { free(s->T[p]); free(s->have[p]); }
  free(s->len); free(s->idx); free(s->val); free(s);
}

static void fill(Side *s, int p, int sub) {
  uint32_t lm = s->lane[p];
  for (int r = 0; r < s->RP; r++) {
    double sum = 0.0; int c = 0;
    s->T[p][cell(sub, 0, s->RP) + r] = 0.0;
    for (int k = 1; k < KMAX; k++) s->T[p][cell(sub, k, s->RP) + r] = r < s->R ? NEG : 0.0;
    if (r >= s->R) continue;
    int n = s->len[r * POSITIONS + p];
    for (int j = 0; j < n && c < s->depth[p]; j++) {
      size_t at = ((size_t)r * POSITIONS + p) * s->lmax + j;
      int local = __builtin_popcount(lm & ((1u << s->idx[at]) - 1u));
      if (!((sub >> local) & 1)) { sum += s->val[at]; c++; s->T[p][cell(sub, c, s->RP) + r] = sum; }
    }
  }
  s->have[p][sub] = 1;
}

static const double *row_of(Side *s, int p, uint32_t mask) {
  int sub = 0;
  for (int j = 0; j < s->lanesize[p]; j++) sub |= (int)((mask >> s->bitpos[p][j]) & 1u) << j;
  if (!s->have[p][sub]) fill(s, p, sub);
  return s->T[p] + cell(sub, 0, s->RP);
}

static int best_of(Side *s, uint32_t mask, double *best) {
  const double *row[POSITIONS];
  for (int p = 0; p < POSITIONS; p++) row[p] = row_of(s, p, mask);
  int RP = s->RP;
  for (int r = 0; r < RP; r++) best[r] = NEG;
  for (int h = 0; h < s->nshape; h++) {
    const double *a = row[0] + s->shape[h][0] * RP, *b = row[1] + s->shape[h][1] * RP, *c = row[2] + s->shape[h][2] * RP, *d = row[3] + s->shape[h][3] * RP;
    for (int r = 0; r < RP; r++) { double t = a[r] + b[r] + c[r] + d[r]; best[r] = t > best[r] ? t : best[r]; }
  }
  return 1;
}

int side_left(void *vs, int r, uint32_t mask, double *out) {
  Side *s = vs; double best[64 + 4];
  if (s->RP > 64) return -1;
  best_of(s, mask, best);
  if (best[r] < -1e299) return 0;
  *out = best[r];
  return 1;
}

static int cost_of(Side *s, uint32_t mask, double *out) {
  double best[64 + 4];
  best_of(s, mask, best);
  double left = 0.0;
  for (int r = 0; r < s->R; r++) { if (best[r] < -1e299) return 0; left += best[r]; }
  *out = s->points - left;
  return 1;
}

int side_cost(void *vs, uint32_t mask, double *out) { return cost_of(vs, mask, out); }

typedef struct { int i; uint32_t gone; double got, credit; } Branch;
typedef struct { double net, cost; uint32_t gone; } Chosen;
static int chosen_lt(const Chosen *a, const Chosen *b) {
  if (a->net != b->net) return a->net < b->net;
  if (a->cost != b->cost) return a->cost < b->cost;
  return a->gone < b->gone;
}

int side_covers(void *vs, uint32_t held, int n, const int *pbit, const double *pprice, const double *pcredit, double need, int keep, int proper, int budget,
                double *out_cost, uint32_t *out_gone, double *out_credit) {
  Side *s = vs;
  if (n > MAXPOOL || keep > MAXKEEP - 1 || s->RP > 64) return -1;
  double alone[MAXPOOL]; int none[MAXPOOL]; int ord[MAXPOOL];
  for (int k = 0; k < n; k++) { none[k] = !cost_of(s, held | (1u << pbit[k]), &alone[k]); ord[k] = k; }
  for (int a = 1; a < n; a++) {
    int x = ord[a], b = a - 1;
    while (b >= 0) {
      int y = ord[b];
      double kx = none[x] ? 0.0 : alone[x] / pprice[x], ky = none[y] ? 0.0 : alone[y] / pprice[y];
      int less = (none[x] != none[y]) ? (none[x] < none[y]) : (kx != ky) ? (kx < ky) : (pbit[x] < pbit[y]);
      if (!less) break;
      ord[b + 1] = ord[b]; b--;
    }
    ord[b + 1] = x;
  }
  uint32_t bits[MAXPOOL]; double worth[MAXPOOL], credits[MAXPOOL], leftw[MAXPOOL + 1], ahead[MAXPOOL + 1];
  for (int a = 0; a < n; a++) { int k = ord[a]; bits[a] = 1u << pbit[k]; worth[a] = pprice[k]; credits[a] = pcredit[k]; }
  leftw[n] = 0.0; ahead[n] = 0.0;
  for (int a = n - 1; a >= 0; a--) { leftw[a] = leftw[a + 1] + worth[a]; ahead[a] = ahead[a + 1] + (credits[a] > 0 ? credits[a] : 0.0); }
  Chosen best[MAXKEEP]; int nb = 0;
  Branch stack[4 * MAXPOOL + 8]; int sp = 0;
  stack[sp++] = (Branch){0, 0, 0.0, 0.0};
  long steps = 0;
  while (sp > 0 && (budget < 0 || nb == 0 || steps < budget)) {
    if (nb) steps++;
    Branch st = stack[--sp];
    double c;
    if (!cost_of(s, held | st.gone, &c)) continue;
    if (nb == keep && c - st.credit - ahead[st.i] >= best[nb - 1].net - 1e-12) continue;
    if (st.got >= need - 1e-6) {
      int ok = 1;
      if (proper) for (int a = 0; a < n; a++) if ((st.gone & bits[a]) && !(st.got - worth[a] < need - 1e-6)) { ok = 0; break; }
      if (ok) {
        Chosen ch = {c - st.credit, c, st.gone};
        int pos = nb;
        while (pos > 0 && chosen_lt(&ch, &best[pos - 1])) { best[pos] = best[pos - 1]; pos--; }
        best[pos] = ch;
        if (nb < keep) nb++;
      }
      continue;
    }
    if (st.i == n || st.got + leftw[st.i] < need - 1e-6) continue;
    stack[sp++] = (Branch){st.i + 1, st.gone, st.got, st.credit};
    stack[sp++] = (Branch){st.i + 1, st.gone | bits[st.i], st.got + worth[st.i], st.credit + credits[st.i]};
  }
  for (int a = 0; a < nb; a++) { out_cost[a] = best[a].cost; out_gone[a] = best[a].gone; out_credit[a] = best[a].cost - best[a].net; }
  return nb;
}
