#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "nrf_pwm.h"

/*
 * Experiment: replay a T5577-style FSK2a RF/50 loop built from a short header
 * and up to 96 data bits. Written for 7-block tags whose loop is a run of
 * zeros, a run of ones, then Manchester-coded data.
 *
 * Slot data, 16 bytes:
 *   [0]      data bit count, 1..96
 *   [1]      zero bits before the data (sent first)
 *   [2]      one bits after the zeros
 *   [3]      flags: bit 0 set = Manchester, 1 as 10 and 0 as 01
 *   [4..15]  data bits, MSB first
 */
#define FSK2A_LOOP_DATA_SIZE (16)
#define FSK2A_LOOP_MAX_DATA_BITS (96)
#define FSK2A_LOOP_MAX_BITS (256)
#define FSK2A_LOOP_FLAG_MANCHESTER (0x01)

bool fsk2a_loop_valid(const uint8_t *data);
uint16_t fsk2a_loop_bit_count(const uint8_t *data);
const nrf_pwm_sequence_t *fsk2a_loop_modulator(const uint8_t *data);
