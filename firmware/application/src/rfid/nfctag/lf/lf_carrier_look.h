#pragma once

// Measures the reader's carrier while this device emulates an LF card. It holds LF_MOD on and samples the ripple that the
// carrier leaves on LF_RSSI.
//
// Stop the PWM first. The functions busy-wait, leave LF_MOD low and turn LPCOMP off. is_lf_field_exists() turns it on
// again. They run in the LPCOMP and PWM handlers, or in the
// main loop with both of those masked. They borrow the SAADC and its buffers for the time of the call (lf_adc_borrow()).

#include <stdbool.h>
#include <stdint.h>

#include "utils/lf_carrier.h"

// The carriers that these functions measure. See the note at LF_CARRIER_SAADC_CC for 134.2 kHz.
#define LF_CARRIER_LOOK_HZ (125000u)

// A long look: about 5.4 ms with LF_MOD on, then about 3 ms of arithmetic. Returns false if the SAADC is in use or the
// capture didn't finish. Otherwise *r has the answer, and r->status says whether it is any good.
bool lf_carrier_look(lf_carrier_result_t *r);

// A short check, about 1.6 ms with LF_MOD on: whether the carrier is too far from learned_ppm10 to be the same reader
// (lf_carrier_differs()). Returns false if the SAADC is in use or the capture didn't finish.
bool lf_carrier_check(int32_t learned_ppm10, bool *differs);

// These two start a burst at a chosen phase of the reader's carrier. TIMER1 counts at 16 MHz from the first call to the
// end of the second.
// Finds a crest of the carrier, which runs at ppm10. It takes about 1 ms, with LF_MOD on. If this returns false, start
// the burst without lf_carrier_start_burst().
bool lf_carrier_find_crest(int32_t ppm10);
// Starts a burst of frames x frame_ticks so that its middle is offset ticks after a crest. Returns once the PWM has
// started, within about 0.1 ms. start_task is what nrfx's playback functions return with NRFX_PWM_FLAG_START_VIA_TASK.
void lf_carrier_start_burst(uint32_t start_task, uint8_t offset, uint32_t frame_ticks, uint16_t frames);

// The same for a card that plays until it's stopped. TIMER1 counts on until lf_carrier_wake_stop(), for lf_drive_phase.c.
void lf_carrier_start_loop(uint32_t start_task, uint8_t offset, uint32_t frame_ticks, uint16_t frames);
// The count at which that loop started, and the count now
uint32_t lf_carrier_loop_start(void);
uint32_t lf_carrier_count(void);
// Calls lf_drive_phase_step() at this count, at the priority of the PWM's handler
void lf_carrier_wake_at(uint32_t count);
void lf_carrier_wake_stop(void);
// Starts to take n samples of LF_RSSI while the PWM plays. Returns false if the SAADC is in use.
bool lf_carrier_sample_start(uint16_t n);
// Ends that, at least n * LF_CARRIER_SAADC_CC ticks later. Sets *last to the count at the last sample. Returns false if the
// samples aren't complete. lf_carrier_wake_stop() ends it too.
bool lf_carrier_sample_end(int16_t *x, uint16_t n, uint32_t *last);

// The answers of the last long looks since the start, newest first. Returns how many there are.
#define LF_CARRIER_LOG_N (8)
uint8_t lf_carrier_log(lf_carrier_result_t looks[LF_CARRIER_LOG_N]);
