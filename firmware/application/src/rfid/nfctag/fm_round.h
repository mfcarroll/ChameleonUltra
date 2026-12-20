#ifndef FM_ROUND_H
#define FM_ROUND_H

// EXPERIMENT exp/field-measure: a measurement round as a flash log entry (FM_E_ROUND in field_measure.h), without the
// unused ends of the record's three arrays. Host-testable: no hardware.

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "field_measure.h"

#define FM_ROUND_MAX (4u + sizeof(fm_lf_rec_t))

// Writes the entry's payload to out (FM_ROUND_MAX bytes) and returns its length.
uint32_t fm_round_encode(const fm_lf_rec_t *r, uint8_t *out);
// Rebuilds the record, zero where the entry left an array out. False if the payload isn't a round of this layout.
bool fm_round_decode(const uint8_t *p, uint32_t len, fm_lf_rec_t *r);

#endif
