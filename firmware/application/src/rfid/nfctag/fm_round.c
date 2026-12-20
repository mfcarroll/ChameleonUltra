#include "fm_round.h"

#include <string.h>

// The record's bytes outside its arrays, in three spans, and the arrays after them.
#define SPAN1_AT  (0u)
#define SPAN1_LEN (offsetof(fm_lf_rec_t, dips))
#define SPAN2_AT  (offsetof(fm_lf_rec_t, carrier_n))
#define SPAN2_LEN (offsetof(fm_lf_rec_t, runs) - offsetof(fm_lf_rec_t, carrier_n))
#define SPAN3_AT  (offsetof(fm_lf_rec_t, auth_mode))
#define SPAN3_LEN (offsetof(fm_lf_rec_t, level_dips) - offsetof(fm_lf_rec_t, auth_mode))

_Static_assert(SPAN1_LEN + SPAN2_LEN + SPAN3_LEN == FM_REC_FIXED, "FM_REC_FIXED");
_Static_assert(sizeof(fm_lf_rec_t) == 636, "the round record keeps log version 5's layout");

static uint8_t clamp(uint8_t n, uint8_t max) {
    return n < max ? n : max;
}

uint32_t fm_round_encode(const fm_lf_rec_t *r, uint8_t *out) {
    const uint8_t *b = (const uint8_t *)r;
    const uint8_t n_dips = clamp(r->n_dips, FM_DIPS);
    const uint8_t n_runs = clamp(r->n_runs, FM_RUNS);
    const uint8_t n_level = clamp(r->n_level_dips, FM_LEVEL_DIPS);
    uint32_t n = 0;
    out[n++] = FM_REC_LAYOUT;
    out[n++] = 0;
    out[n++] = (uint8_t)FM_REC_FIXED;
    out[n++] = 0;
    memcpy(out + n, b + SPAN1_AT, SPAN1_LEN);
    n += SPAN1_LEN;
    memcpy(out + n, b + SPAN2_AT, SPAN2_LEN);
    n += SPAN2_LEN;
    memcpy(out + n, b + SPAN3_AT, SPAN3_LEN);
    n += SPAN3_LEN;
    memcpy(out + n, r->dips, n_dips * sizeof(fm_dip_t));
    n += n_dips * sizeof(fm_dip_t);
    memcpy(out + n, r->runs, n_runs * sizeof(uint16_t));
    n += n_runs * sizeof(uint16_t);
    memcpy(out + n, r->level_dips, n_level * sizeof(fm_dip_t));
    n += n_level * sizeof(fm_dip_t);
    return n;
}

bool fm_round_decode(const uint8_t *p, uint32_t len, fm_lf_rec_t *r) {
    if (len < 4u + FM_REC_FIXED || p[0] != FM_REC_LAYOUT || p[2] != FM_REC_FIXED) {
        return false;
    }
    uint8_t *b = (uint8_t *)r;
    memset(r, 0, sizeof(*r));
    uint32_t n = 4;
    memcpy(b + SPAN1_AT, p + n, SPAN1_LEN);
    n += SPAN1_LEN;
    memcpy(b + SPAN2_AT, p + n, SPAN2_LEN);
    n += SPAN2_LEN;
    memcpy(b + SPAN3_AT, p + n, SPAN3_LEN);
    n += SPAN3_LEN;
    const uint32_t n_dips = clamp(r->n_dips, FM_DIPS), n_runs = clamp(r->n_runs, FM_RUNS),
                   n_level = clamp(r->n_level_dips, FM_LEVEL_DIPS);
    if (len != n + 6u * n_dips + 2u * n_runs + 6u * n_level) {
        return false;
    }
    memcpy(b + offsetof(fm_lf_rec_t, dips), p + n, 6u * n_dips);
    n += 6u * n_dips;
    memcpy(b + offsetof(fm_lf_rec_t, runs), p + n, 2u * n_runs);
    n += 2u * n_runs;
    memcpy(b + offsetof(fm_lf_rec_t, level_dips), p + n, 6u * n_level);
    return true;
}
