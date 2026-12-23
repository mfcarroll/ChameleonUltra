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
#define FSK2A_LOOP_BURST_LOOPS (10)  // loops a burst plays with LF_FSK_NO_WATCH

// Every period is at least 8 carrier cycles and ends less than one period past its bit's end, so a loop has at most
// this many. RAM has no room for this table beside the others, so the Pyramid and ioProx modulators write their
// waveforms here too: only the loaded card's waveform is in use at a time.
#define FSK2A_LOOP_MAX_PERIODS (FSK2A_LOOP_MAX_BITS * 50 / 8 + 1)
extern nrf_pwm_values_wave_form_t g_fsk2a_loop_pwm_vals[FSK2A_LOOP_MAX_PERIODS];

bool fsk2a_loop_valid(const uint8_t *data);
uint16_t fsk2a_loop_bit_count(const uint8_t *data);
// zeros_last starts the waveform at the ones, as a T5577 starts at block 1 when its zeros are in its last block. A burst
// of two loops then holds two whole frames.
const nrf_pwm_sequence_t *fsk2a_loop_modulator(const uint8_t *data, bool zeros_last);
