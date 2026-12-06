#include "lf_tag_em.h"

#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "app_timer.h"
#include "app_util_platform.h"
#include "bsp_delay.h"
#include "fds_util.h"
#include "nrf_clock.h"
#include "nrf_gpio.h"
#include "nrf_sdh.h"
#include "nrf_soc.h"
#include "nrfx_lpcomp.h"
#include "nrfx_pwm.h"
#include "nrfx_ppi.h"
#include "nrf_timer.h"
#include "ble_main.h"
#include "bsp_wdt.h"
#include "nrf_saadc.h"
#include "nrfx_saadc.h"
#include "protocols/em410x.h"
#include "protocols/hidprox.h"
#include "protocols/idteck.h"
#include "protocols/ioprox.h"
#include "protocols/jablotron.h"
#include "protocols/pac.h"
#include "protocols/paradox.h"
#include "protocols/pyramid.h"
#include "lf_exp_fsk.h"
#include "protocols/viking.h"
#include "syssleep.h"
#include "tag_emulation.h"
#include "tag_persistence.h"
#include "utils/fp_dsp.h"
#include "utils/fsktrim.h"
#include "lf_selftrim_fsk.h"

#define NRF_LOG_MODULE_NAME tag_em410x
#include "nrf_log.h"
#include "nrf_log_ctrl.h"
#include "nrf_log_default_backends.h"
NRF_LOG_MODULE_REGISTER();

#define ANT_NO_MOD() nrf_gpio_pin_clear(LF_MOD)

// Whether the USB light effect is allowed to enable
extern bool g_usb_led_marquee_enable;

// Whether it is currently in the low -frequency card number of broadcasting
static volatile bool m_is_lf_emulating = false;
// Cache tag type
static tag_specific_type_t m_tag_type = TAG_TYPE_UNDEFINED;

// The pwm to broadcast modulated card id
const nrfx_pwm_t m_broadcast = NRFX_PWM_INSTANCE(0);
const nrf_pwm_sequence_t *m_pwm_seq = NULL;
// The PWM base clock currently in use
static nrf_pwm_clk_t m_pwm_clk = NRF_PWM_CLK_125kHz;

// volatile: read by pwm_handler (IRQ) while lf_sense_disable (thread) changes it
static volatile enum {
    LF_SENSE_STATE_NONE,
    LF_SENSE_STATE_DISABLE,
    LF_SENSE_STATE_ENABLE,
} m_lf_sense_state = LF_SENSE_STATE_NONE;

// research: burst watchdog and state counters for the lock-up hunt (REVIEW-lockup.md §4b/§5).
// The PWM, LPCOMP and app_timer IRQs all run at priority 6, so none preempts another.
#define LF_WD_PERIOD_MS 50
APP_TIMER_DEF(m_lf_wd_timer);
static bool m_lf_wd_created = false;
static volatile bool m_lf_wd_busy = false;  // pwm_handler ignores STOPPED while the watchdog resets PWM0
static volatile uint32_t m_lf_wd_ticks = 0;
static const nrf_pwm_sequence_t *m_lf_wd_seq = NULL;  // sequence the limit below was computed for
static uint32_t m_lf_wd_limit_ms = 0;

static volatile uint16_t d_irq_up, d_det, d_det_null, d_play, d_stopped, d_stopped_ign, d_chk_hi, d_chk_lo,
                         d_lost, d_en, d_dis, d_stop_to, d_wd_fire, d_wd_pwr;
static volatile uint32_t d_t_play, d_t_stop;  // m_lf_wd_ticks at the last playback start / STOPPED
// research: wait between a burst's STOPPED and the field check; settable (hw lfsettle) to test whether
// drvC's own emission is what keeps the check reading 'present'
static volatile uint16_t m_lf_settle_ms = 20;
// research drvC-p4: drvC's own residual holds LF_RSSI above threshold for ~13 ms after a burst
// (NOTES-hard-2026-10-10.md), so a 2 ms check alone never sees the reader leave. Check after 2 ms on
// most bursts, and after m_lf_settle_ms on every LF_LONG_CHECK_EVERY-th burst since the detection, so
// emission ends within ~4 bursts (~1.3 s for ioProx) of the field going away.
#define LF_SHORT_SETTLE_MS 2
#define LF_LONG_CHECK_EVERY 4
static volatile uint16_t m_lf_bursts = 0;  // bursts completed since the last detection
static volatile uint16_t d_lo_short = 0;   // short (2 ms) checks that read low (lfstate v3 'lo_short')

// research exp/fsk-drvtrim: FSK emulation (ioProx, HID Prox) at a 16 MHz PWM base, with a runtime drive
// mode (hw lfdrive, 3093) and subcarrier trim (hw lftrim, 3094); see utils/fsktrim.h. The commands only set
// the *_req values. The sequence and the pins are brought to them in lf_fsk_sync(), which runs right before
// every playback start, i.e. only while PWM0 is stopped (pwm_handler at STOPPED, the LPCOMP UP handler while
// idle, the watchdog after its stop) or from pwm_init. So a change takes effect at the next burst.
#define IS_FSK_EMU_TYPE(t) ((t) == TAG_TYPE_IOPROX || (t) == TAG_TYPE_HID_PROX || (t) == TAG_TYPE_PARADOX)
static volatile uint8_t m_fsk_drive_req = LF_FSK_DRIVE_DEFAULT;
static void lf_exp_fsk_sync(void);
static uint8_t m_fsk_drive_act = LF_FSK_DRIVE_DEFAULT;    // the mode PWM0's pins were set up for
static tag_specific_type_t m_pwm_init_type = TAG_TYPE_UNDEFINED;  // m_tag_type when pwm_init last ran
static volatile int16_t m_fsk_trim_req = 0;
static int16_t m_fsk_trim_built = 0;   // trim_req the sequence was last prepared with
static int16_t m_fsk_trim_act = 0;     // trim actually in the sequence (after clamping)
static uint8_t m_fsk_drive_built = LF_FSK_DRIVE_DEFAULT;  // drive mode the sequence's channel_1 was set for
static volatile bool m_fsk_seq_dirty = true;  // a modulator rewrote the sequence (nominal tops, stale channel_1)
static uint32_t m_fsk_frame_ticks = 0;  // ticks per frame of the sequence as prepared
static uint16_t d_fsk_prep = 0, d_fsk_reinit = 0;
// research exp/fsk-selftrim: while a self-trim measurement is due (lf_selftrim_fsk.c), FSK bursts play in the
// measure drive instead of the emulate drive (m_fsk_drive_req): the reader's carrier alias reaches LF_RSSI only
// while LF_MOD switches (modes 0, 2), and the Flipper reads best in mode 1. m_fsk_measure_playing is set when a
// burst starts in the measure drive, so the capture lines up with it.
static volatile bool m_fsk_measure_on = false;
static bool m_fsk_measure_alt = false;  // exp/fsk-selftrim-wide: lf_tag_em_fsk_measure_alt
static volatile uint8_t m_fsk_measure_drive = LF_FSK_DRIVE_U1_SAME;
static volatile bool m_fsk_measure_playing = false;
static volatile uint16_t d_fsk_measure_bursts = 0;
static volatile uint16_t m_fsk_loads = 0;  // counts FSK sequence loads (slot load / econfig)
// research exp/fsk-selftrim: a fixed delay (us) added before every burst. Each restart advances the U1 phase vs the
// reader by a roughly fixed step (NOTES-burstphase); the same delay on every gap shifts that step, so a sweep can
// drive it toward 0 (phase held across a field) and then pick the phase. 0 = off.
static volatile uint8_t m_fsk_phase_us = 0;
// research exp/fsk-phasecont: phase-continuous burst restart (hw lfcont, 3097). The software gap (bsp_delay_ms in
// pwm_handler, then the nrfx start) lands each restart at an arbitrary point of the reader's carrier cycle, so the U1
// phase steps at every burst (NOTES-burstphase). Here TIMER3 free-runs at 16 MHz (the PWM's clock) and each burst
// starts on TIMER3 COMPARE0 -> PPI -> PWM0 SEQSTART; after the field check the next start is armed at the first
// whole number of reader carrier cycles after now. A reader cycle is the trimmed sequence length over its cycle count,
// so with the trim matched the PWM resumes as if it had kept playing. A PPI fork disables the channel's group, so each
// arm fires once. A field's first burst starts m_cont_offset ticks (of 128 per cycle) after its detection.
#define LF_CONT_MARGIN_TICKS 800u  // 50 us: arm no closer than this to now
static volatile bool m_cont_req = false;
static volatile uint8_t m_cont_offset = 0;
static bool m_cont_ready = false;  // PPI channel and group allocated
static nrf_ppi_channel_t m_cont_ch;
static nrf_ppi_channel_group_t m_cont_grp;
static volatile bool m_cont_run = false;  // TIMER3 is running and m_cont_start is the current burst's start
static uint32_t m_cont_start;             // TIMER3 tick the current burst started at
static volatile uint16_t d_cont_arm, d_cont_first, d_cont_late, d_cont_fail;
static volatile uint32_t d_cont_gap_cycles;  // reader cycles from the last burst's start to the next one's
// research exp/fsk-phasecont: phase select (hw lfcont mode 2). A field's first burst plays in the measure drive with
// the trim detuned (m_fsk_measure_detune steps), so the reader's alias line on LF_RSSI clears our own line; the
// self-trim module captures it with the first sample started from TIMER3 (PPI), takes its frequency and phase, and
// sets an anchor: the TIMER3 tick (q32) where the reader's carrier is at the chosen phase, and the reader's cycle
// in ticks (q32). While the anchor is valid, every restart lands on anchor + n cycles (not the trimmed grid).
static volatile bool m_cont_phsel = false;
static volatile bool m_anchor_valid = false;
static uint64_t m_anchor_q32;  // TIMER3 ticks << 32 (integer part mod 2^32)
static uint64_t m_cycle_q32;   // reader carrier cycle, TIMER3 ticks << 32
static volatile int16_t m_fsk_measure_detune = 0;  // trim steps added while the measure drive plays
static volatile uint16_t d_cont_anchored;  // restarts placed from the anchor
// research exp/fsk-phasecont: placed-phase telemetry. Mode 3 measures as mode 2 but keeps the restarts on the
// trimmed grid (no anchor), so the start phase is the field's natural one and the measurement can be checked against
// the level it gives. Per field: the start tick of the first burst, of the first burst after the measurement, and of
// the last burst; hw lfcont converts them to the measured reader phase.
static volatile bool m_cont_noanchor = false;
// The anchored restarts' period. Mode 2: the reader's cycle from fp averaged over fields (lf_selftrim_fsk.c): the
// trimmed grid is only matched to a trim step (0.21 Hz) and the reader drifts, and each 0.1 Hz of grid - reader
// error moves the placed phase ~4/128 by burst 2 (NOTES-burst1 section 4); one field's fp scatters +-0.2 Hz
// (NOTES-phplace section 4). Mode 4: the per-field fp. Mode 5: the trimmed grid's cycle. 4 and 5 are for A/B.
// Mode 6: mode 2 with the measure burst in LF_MOD only (drive 0) and no detune. Without U1 there is no line of
// our own on LF_RSSI to clear, so burst 1 plays at the matched rate and the switch to emulate changes only the drive
// (NOTES-burst1 section 3: the measure -> emulate junction cost 3 misframes in 15).
static volatile bool m_cont_measure_lfmod = false;
// The measure burst's detune (ppm below the emulate trim; hw lfcont's optional 3rd byte) and mode 7: the measure burst
// plays LF_CONT_SHORT_LOOPS of the usual 10 sequence loops (ends on a frame boundary, after the 200 ms capture).
#define LF_CONT_SHORT_LOOPS 7u
static volatile uint8_t m_cont_detune_ppm = 240;  // 30 Hz = 6 bins of the 200 ms capture: our own line's leakage has a
                                                   // null at the window and it sits outside the leakage check (F4)
static volatile bool m_cont_short_measure = false;
// Mode 8: mode 7 whose measure burst carries no ID: a constant fc/8 tone (LF_CONT_IDLE_PERIODS periods, 4096 carrier
// cycles), trimmed to the same ppm as the emulate sequence and driven like it. (exp/fsk-selftrim-wide: the trim was the
// frame's tick count, the same ppm only for a 4096-cycle frame (ioProx). An HID frame is 4704 cycles, so the idle tone
// ran 15 % further off than the frame: the -240 ppm measure detune played at -276.6, outside self-trim's exclusion of
// our own line, which then locked on itself at a reader it could not see (Pavilion P1 elevator).) The capture needs LF_MOD switching, not our data; a reader then sees no frame for ~260 ms instead of a
// detuned, fading one it can bit-slip into a wrong ID (NOTES-burst1 section 8).
#define LF_CONT_IDLE_PERIODS 512u
#define LF_CONT_IDLE_LOOPS   8u  // 8 x 32.8 ms: room for the 200 ms capture and its compute
static volatile bool m_cont_idle_measure = false;
// Mode 9: mode 8 that finds and holds the trim itself (lf_selftrim_fsk.c: a wide search on a new reader, then the
// field-averaged line). m_cont_auto_gen counts switch-ons, so a re-enable starts from a wide search again.
static volatile bool m_cont_auto = false;
static volatile uint16_t m_cont_auto_gen = 0;
static bool m_cont_kept_loaded = false;  // hw lfcont's mode and K restored from the retained store (after a wake)
static void lf_cont_apply(uint8_t mode, uint8_t offset);
static nrf_pwm_values_wave_form_t m_idle_vals[LF_CONT_IDLE_PERIODS];
static nrf_pwm_sequence_t m_idle_seq;

static inline int16_t fsk_trim_want(void);

// Build the idle tone for the current trim and drive. PWM0 is stopped (between bursts).
static const nrf_pwm_sequence_t *lf_cont_idle_seq(void) {
    const nrf_pwm_values_wave_form_t *v0 = m_pwm_seq->values.p_wave_form;
    for (uint32_t i = 0; i < LF_CONT_IDLE_PERIODS; i++) {
        m_idle_vals[i].counter_top = 8u * LF_FSK_TICKS_PER_CYCLE;
        m_idle_vals[i].channel_0 = 4u * LF_FSK_TICKS_PER_CYCLE;
        m_idle_vals[i].channel_1 = 0;
        m_idle_vals[i].channel_2 = v0[0].channel_2;
    }
    // the frame's trim in ticks, scaled to the idle tone's length: the same ppm
    const uint64_t frame_nominal = (uint64_t)((int64_t)m_fsk_frame_ticks + m_fsk_trim_act);
    const int64_t idle_nominal = (int64_t)LF_CONT_IDLE_PERIODS * 8 * LF_FSK_TICKS_PER_CYCLE;
    const int64_t want = fsk_trim_want();
    const int32_t trim = frame_nominal == 0 ? (int32_t)want
                                            : (int32_t)((want * idle_nominal * 2 + (want < 0 ? -1 : 1) * (int64_t)frame_nominal) /
                                                        (int64_t)(frame_nominal * 2));
    uint32_t ft;
    lf_fsk_prepare(m_idle_vals, LF_CONT_IDLE_PERIODS, trim, m_fsk_drive_act, &ft);
    m_idle_seq.values.p_wave_form = m_idle_vals;
    m_idle_seq.length = LF_CONT_IDLE_PERIODS * 4u;
    m_idle_seq.repeats = m_pwm_seq->repeats;
    m_idle_seq.end_delay = 0;
    return &m_idle_seq;
}
static volatile uint8_t m_cont_period = 0;  // 0 averaged measured (mode 2), 1 per-field measured (4), 2 grid (5)
static volatile uint16_t d_cont_burst, d_cont_post_idx = 0xFFFF;
static volatile uint8_t d_cont_post_how;  // 1 grid, 2 anchored
static volatile uint32_t d_cont_first_cc, d_cont_post_cc, d_cont_last_cc;
static bool m_saadc_ppi_ready = false;
static nrf_ppi_channel_t m_saadc_ch;
static inline uint8_t fsk_drive_want(void) {
    return m_fsk_measure_on ? m_fsk_measure_drive : m_fsk_drive_req;
}
static inline int16_t fsk_trim_want(void) {
    return (int16_t)(m_fsk_trim_req + (m_fsk_measure_on ? m_fsk_measure_detune : 0));
}

static void pwm_init(void);
static void lf_fsk_prepare_seq(void);

// drive mode 4 (IDLEHI) leaves U1's GPIO high between bursts; every other path expects it low (tag mode
// sets it low, U1 not selected). Put it back when PWM0 is re-created for another mode or sensing ends.
static bool m_lf_u1_idle_high = false;
static void lf_u1_idle_low(void) {
    if (m_lf_u1_idle_high) {
        nrf_gpio_pin_clear(LF_ANT_DRIVER);
        m_lf_u1_idle_high = false;
    }
}

static void lf_fsk_sync(void) {
    if (!IS_FSK_EMU_TYPE(m_tag_type) && !IS_FSK_EMU_TYPE(m_pwm_init_type)) {
        return;  // other tag types: unchanged
    }
    if (m_tag_type != m_pwm_init_type || fsk_drive_want() != m_fsk_drive_act) {
        // pins or base clock differ: re-create PWM0 (as the watchdog does; PWM0 is stopped here).
        // pwm_init prepares the sequence too.
        d_fsk_reinit++;
        nrfx_pwm_uninit(&m_broadcast);
        pwm_init();
        return;
    }
    if (IS_FSK_EMU_TYPE(m_tag_type) &&
        (m_fsk_seq_dirty || fsk_trim_want() != m_fsk_trim_built || m_fsk_drive_built != m_fsk_drive_act)) {
        lf_fsk_prepare_seq();
    }
}

#define CONT_TIMER NRF_TIMER3

static bool lf_cont_setup(void) {
    if (!m_cont_ready) {
        if (nrfx_ppi_channel_alloc(&m_cont_ch) != NRFX_SUCCESS) {
            return false;
        }
        if (nrfx_ppi_group_alloc(&m_cont_grp) != NRFX_SUCCESS) {
            nrfx_ppi_channel_free(m_cont_ch);
            return false;
        }
        nrfx_ppi_channel_include_in_group(m_cont_ch, m_cont_grp);
        m_cont_ready = true;
    }
    return true;
}

// Stop TIMER3 and drop a pending arm. The next burst then starts a new grid (as a field's first burst).
static void lf_cont_disarm(void) {
    if (m_cont_ready) {
        nrfx_ppi_group_disable(m_cont_grp);
    }
    nrf_timer_task_trigger(CONT_TIMER, NRF_TIMER_TASK_STOP);
    m_cont_run = false;
    m_anchor_valid = false;  // TIMER3 restarts from 0 at the next field
}

static uint32_t lf_cont_now(void) {
    nrf_timer_task_trigger(CONT_TIMER, NRF_TIMER_TASK_CAPTURE1);
    return nrf_timer_cc_read(CONT_TIMER, NRF_TIMER_CC_CHANNEL1);
}

// placed-phase telemetry: a burst armed to start at cc (how: 0 first of the field, 1 grid, 2 anchored)
static void lf_cont_note(uint32_t cc, uint8_t how) {
    if (how == 0) {
        d_cont_burst = 0;
        d_cont_post_idx = 0xFFFF;
        d_cont_first_cc = cc;
    } else {
        d_cont_burst++;
        if (d_cont_post_idx == 0xFFFF && !m_fsk_measure_on) {
            d_cont_post_idx = d_cont_burst;
            d_cont_post_cc = cc;
            d_cont_post_how = how;
        }
    }
    d_cont_last_cc = cc;
}

// Set up the next burst to start on TIMER3 COMPARE0. Returns false if it could not (caller starts it directly).
// TIMER3 free-runs (32 bits at 16 MHz, wraps after 268 s; all differences below are mod 2^32 and < 1 s).
static bool lf_cont_arm(bool loop) {
    if (!lf_cont_setup() || m_pwm_seq == NULL || m_fsk_frame_ticks == 0) {
        d_cont_fail++;
        return false;
    }
    // one sequence = seq_ticks ticks = seq_cycles reader cycles (each nominal period is a whole number of cycles)
    uint32_t reps = m_pwm_seq->repeats + 1u;
    uint64_t seq_ticks = (uint64_t)m_fsk_frame_ticks * reps;
    uint64_t seq_cycles = (uint64_t)((int64_t)m_fsk_frame_ticks + m_fsk_trim_act) / LF_FSK_TICKS_PER_CYCLE * reps;
    if (seq_cycles == 0) {
        d_cont_fail++;
        return false;
    }
    const bool idle = m_fsk_measure_on && m_cont_idle_measure;
    const uint16_t loops = idle ? LF_CONT_IDLE_LOOPS : (m_fsk_measure_on && m_cont_short_measure) ? LF_CONT_SHORT_LOOPS : 10u;
    // loop: the field watch's play without a break, started on the reader's phase like a burst
    uint32_t task = loop ? nrfx_pwm_simple_playback(&m_broadcast, m_pwm_seq, 2,
                                                    NRFX_PWM_FLAG_LOOP | NRFX_PWM_FLAG_NO_EVT_FINISHED |
                                                        NRFX_PWM_FLAG_START_VIA_TASK)
                         : nrfx_pwm_simple_playback(&m_broadcast, idle ? lf_cont_idle_seq() : m_pwm_seq, loops,
                                                    NRFX_PWM_FLAG_STOP | NRFX_PWM_FLAG_START_VIA_TASK);
    NRF_PPI->CH[m_cont_ch].EEP = (uint32_t)nrf_timer_event_address_get(CONT_TIMER, NRF_TIMER_EVENT_COMPARE0);
    NRF_PPI->CH[m_cont_ch].TEP = task;
    NRF_PPI->FORK[m_cont_ch].TEP = nrfx_ppi_task_addr_group_disable_get(m_cont_grp);
    d_cont_arm++;

    if (!m_cont_run) {
        // (re)start TIMER3 free-running; the field's first burst starts a new grid
        nrf_timer_task_trigger(CONT_TIMER, NRF_TIMER_TASK_STOP);
        nrf_timer_mode_set(CONT_TIMER, NRF_TIMER_MODE_TIMER);
        nrf_timer_bit_width_set(CONT_TIMER, NRF_TIMER_BIT_WIDTH_32);
        nrf_timer_frequency_set(CONT_TIMER, NRF_TIMER_FREQ_16MHz);
        nrf_timer_int_disable(CONT_TIMER, 0xFFFFFFFFu);
        nrf_timer_shorts_disable(CONT_TIMER, 0xFFFFFFFFu);
        nrf_timer_task_trigger(CONT_TIMER, NRF_TIMER_TASK_CLEAR);
        uint32_t cc = LF_CONT_MARGIN_TICKS + m_cont_offset;
        nrf_timer_cc_write(CONT_TIMER, NRF_TIMER_CC_CHANNEL0, cc);
        nrf_timer_event_clear(CONT_TIMER, NRF_TIMER_EVENT_COMPARE0);
        nrfx_ppi_group_enable(m_cont_grp);
        nrf_timer_task_trigger(CONT_TIMER, NRF_TIMER_TASK_START);
        m_cont_start = cc;
        m_cont_run = true;
        d_cont_first++;
        d_cont_gap_cycles = 0;
        lf_cont_note(cc, 0);
        return true;
    }
    if (m_anchor_valid && !m_fsk_measure_on) {
        // phase select: the first anchor + n reader cycles at least LF_CONT_MARGIN_TICKS from now
        const uint64_t cyc_q32 = m_cont_period != 2 ? m_cycle_q32 : (seq_ticks << 32) / seq_cycles;
        nrf_timer_event_clear(CONT_TIMER, NRF_TIMER_EVENT_COMPARE0);
        nrfx_ppi_group_enable(m_cont_grp);
        const uint32_t a_int = (uint32_t)(m_anchor_q32 >> 32);
        const uint64_t a_frac = m_anchor_q32 & 0xFFFFFFFFull;
        for (uint32_t tries = 0; tries < 8; tries++) {
            int32_t rel = (int32_t)(lf_cont_now() + LF_CONT_MARGIN_TICKS * (1u + tries) - a_int);
            int64_t el = ((int64_t)rel << 32) - (int64_t)a_frac;  // target - anchor, q32
            uint64_t n = el <= 0 ? 0 : ((uint64_t)el + cyc_q32 - 1) / cyc_q32;
            uint32_t cc = a_int + (uint32_t)((a_frac + n * cyc_q32 + 0x80000000ull) >> 32);
            nrf_timer_cc_write(CONT_TIMER, NRF_TIMER_CC_CHANNEL0, cc);
            if (nrf_timer_event_check(CONT_TIMER, NRF_TIMER_EVENT_COMPARE0) || (int32_t)(cc - lf_cont_now()) > 0) {
                d_cont_gap_cycles = (uint32_t)(((uint64_t)(uint32_t)(cc - m_cont_start) << 32) / cyc_q32);
                m_cont_start = cc;
                d_cont_anchored++;
                lf_cont_note(cc, 2);
                return true;
            }
            d_cont_late++;
        }
        nrfx_ppi_group_disable(m_cont_grp);
        m_cont_run = false;
        m_anchor_valid = false;
        d_cont_fail++;
        *(volatile uint32_t *)task = 1u;
        return true;
    }
    // Next start: reader cycle n after the last start, at tick round(n * seq_ticks / seq_cycles), the first one at
    // least LF_CONT_MARGIN_TICKS from now. If now passes it before the compare is written, take a later one
    // (counted; it should only happen under a long higher-priority interrupt).
    nrf_timer_event_clear(CONT_TIMER, NRF_TIMER_EVENT_COMPARE0);
    nrfx_ppi_group_enable(m_cont_grp);
    for (uint32_t tries = 0; tries < 8; tries++) {
        uint64_t target = (uint64_t)(uint32_t)(lf_cont_now() - m_cont_start) + LF_CONT_MARGIN_TICKS * (1u + tries);
        uint64_t n = (target * seq_cycles + seq_ticks - 1) / seq_ticks;
        uint64_t off = (n * seq_ticks + seq_cycles / 2) / seq_cycles;
        if (off < target) {
            n++;
            off = (n * seq_ticks + seq_cycles / 2) / seq_cycles;
        }
        uint32_t cc = m_cont_start + (uint32_t)off;
        nrf_timer_cc_write(CONT_TIMER, NRF_TIMER_CC_CHANNEL0, cc);
        if (nrf_timer_event_check(CONT_TIMER, NRF_TIMER_EVENT_COMPARE0) || (int32_t)(cc - lf_cont_now()) > 0) {
            m_cont_start = cc;
            d_cont_gap_cycles = (uint32_t)n;
            lf_cont_note(cc, 1);
            return true;  // fired (now reached cc after the write) or still ahead
        }
        d_cont_late++;
    }
    // give up on the grid: start now, new grid at the next field
    nrfx_ppi_group_disable(m_cont_grp);
    m_cont_run = false;
    d_cont_fail++;
    *(volatile uint32_t *)task = 1u;
    return true;
}

// EXPERIMENT (lf_exp_fsk.h, LF_EXP_FSK_NO_WATCH): this FSK slot plays bursts with a field check after each, as main
// does, for a comparison at the same reader
static bool m_watch_off = false;

// EXPERIMENT (lf_exp_fsk.h, LF_EXP_FSK_FAST_START): the pulse test's fast start (exp/fsk-selftrim-489-pulse fd981f70),
// for a comparison at the same reader.
// A T5577 starts its frame ~2.2 ms after the field comes on (PM3, 50 ms pulses), and a reader that listens from soon
// after field-on misses a frame that starts earlier. The CU sees the field ~0.1 ms after it comes on.
#define LF_START_DELAY_US 2100
// While self-trim measures, the burst watchdog only restarts its count, as the pulse test's m_pt_measuring did. Bounded,
// so a burst that never stops is still caught: mode 9 gives up on a capture after 2 s.
#define LF_WD_HOLD_MAX_MS 2500
static bool m_fast_start = false;
static uint16_t m_wd_hold_ms = 0;  // how long the watchdog has been held

// EXPERIMENT (lf_exp_fsk.h, LF_EXP_FSK_EMULATE_FIRST): mode 9 spends every field's first burst (8 x 32.8 ms of plain
// tone, no card) measuring the reader's phase, even when the slot remembers the reader. With this flag, a field whose
// slot has a kept trim for its card type plays the card at that trim from the field's start: no measurement, no phase
// grid and no 2 s re-measures in that field (m_trim_only), as the pulse test's learned-trim slots do. A trim-only
// field that lasts LF_TRIM_ONLY_HOLD_MS or more was probably held because it didn't read, perhaps at another reader, so
// the next field measures as mode 9 always does (and finds a different reader there).
#define LF_TRIM_ONLY_HOLD_MS 2000
// A trim-only field plays on the U1 drive, whose own signal on the field line can keep the field watch from seeing the
// reader leave, and whose residual hides a 2 ms check. Mode 9's 2 s re-measures used to pause the play, and each pause
// checked the field. Without them, a trim-only field pauses every LF_TRIM_ONLY_CHECK_MS just to check, and every check
// in it waits m_lf_settle_ms. Field test 2026-12-05: emulation stayed on after the reader went.
#define LF_TRIM_ONLY_CHECK_MS 2000
static bool m_emulate_first = false;
static volatile bool m_trim_only = false;  // this field plays at the kept trim without measuring
static bool m_trim_only_measure_next = false;
static uint32_t m_trim_only_t0;  // the trim-only field's start, app timer ticks

// EXPERIMENT (lf_exp_fsk.h, LF_EXP_FSK_QUICK_LEARN): frequency without phase. A self-trim slot with this flag runs no
// mode 9 at all. Every field it plays is trim-only, at a trim it learned in 41 ms: the pulse test's measurement
// (exp/fsk-selftrim-489-pulse, its LF_EXP_FSK_TRIM_LEARN), in place of mode 9's 262 ms idle burst. A field whose slot
// hasn't learned the reader (or held 2 s or more last time, as with emulate first) is measured before it is played:
// LF_MOD held on, 41 ms at 100 kHz, the carrier fitted (lf_tag_em_quick_process(), ~45 ms each). Two results within
// 11.4 ppm learn it. QL_TRIES results without that and the field plays at the best guess: the trim learned before,
// else the last result, else none; the next field measures again.
static bool m_quick = false;
static volatile bool m_ql_pending = false;    // the main loop measures
static volatile bool m_ql_measuring = false;  // this field is being measured, not played
static bool ql_needs_measure(bool again);
static int16_t ql_trim(void);
// EXPERIMENT (LF_EXP_FSK_QUICK_RECHECK, with quick learn): a slot that has learned a reader measures once at every
// field's start anyway, and plays at the learned trim if the result is within QL_RECHECK_PPM10 of it. Further off, it is
// another reader: one more result that agrees learns it. No line: the learned trim. The 2 s hold rule is off for these
// slots. PLAN-fsk-quicklearn-recheck-2026-12-05.md in the research notes.
static bool m_ql_recheck_on = false;
static bool ql_learned(void);
static void ql_field_start(void);
static volatile bool m_ql_recheck = false;  // this field's next measurement is the recheck

// EXPERIMENT: one record per field, the last FL_N, read through 3130: what quick learn did in the field and what the
// field watch saw (FL_END_*: what ended it). In noinit RAM, so a field from sleep keeps the one before.
#define FL_END_OTHER 0      // a burst's field check, or not known
#define FL_END_ABSENT 1     // the watch saw no field for LF_WATCH_ABSENT_WINDOWS windows, and the check agreed
#define FL_END_NOT_SURE 2   // no sure window for LF_WATCH_RECHECK_MS
#define FL_END_BACKSTOP 3   // LF_WATCH_BACKSTOP_MS
#define FL_END_TRIM_ONLY 4  // a trim-only field's LF_TRIM_ONLY_CHECK_MS check
#define FL_END_MEASURING 5  // the field went while quick learn measured
#define FL_TRIM_ONLY 0x01
#define FL_QUICK 0x02
#define FL_MEASURED 0x04
#define FL_RECHECK 0x08
#define FL_LEARNED 0x10     // two results agreed in this field
#define FL_NEW_READER 0x20  // the recheck found another reader
#define FL_GUESS 0x40       // played on a guess
#define FL_RECHECK_SAME 0x80  // the recheck matched the learned reader
static void fl_open(uint8_t flags);
static void fl_flag(uint8_t flags);
static void fl_result(int32_t ppm10);
static void fl_window(int32_t max);
static void fl_close(void);
static uint8_t m_fl_pause = FL_END_OTHER;  // why the watch last paused the play

// Self-trim is measuring: its capture has claimed the SAADC. The field watch leaves the SAADC alone and doesn't count
// the tick, and with LF_EXP_FSK_FAST_START the burst watchdog doesn't fire either. One rule for both.
static bool lf_trim_measuring(void) {
    return lf_adc_claimed();
}

// True while self-trim needs PWM0 stopped: a measurement burst, or a type, drive or trim change for lf_fsk_sync()
static bool lf_fsk_burst_wanted(void) {
    if (!IS_FSK_EMU_TYPE(m_tag_type)) {
        return false;
    }
    return m_fsk_measure_on || m_tag_type != m_pwm_init_type || fsk_drive_want() != m_fsk_drive_act ||
           m_fsk_seq_dirty || fsk_trim_want() != m_fsk_trim_built || m_fsk_drive_built != m_fsk_drive_act;
}

// pwm_handler() pauses the signal to check the field and restarts the frame. A reader can decode the pause as extra
// bits. While the field watch below is trusted, lf_playback() plays without a break and pauses only to confirm that
// the field has gone, or when self-trim needs a burst. Otherwise it plays bursts and checks the field between them.
#define LF_TAG_BURST_TARGET_MS 500

// The field watch samples the field line (LF_RSSI) with the SAADC while the emulator plays. With a field, the line
// swings between the field's level and the rail as the load switches. Without one it stays near zero, even while the
// load switches. Each tick takes the largest sample of a window long enough to include the load off at least once.
// On the two Ultras tested (14-bit samples), windows with no field peaked at 255 at most. The weakest field one of them
// still detected peaked at 640 or more.
// Sampling every 10 ms cost another Chameleon's HID reader reads, and every 50 ms didn't. The sampling probably
// disturbs the field line enough to show in the load modulation.
#define LF_WATCH_TICK_MS 50
#define LF_WATCH_SAMPLES 128         // 2.56 ms
#define LF_WATCH_SAADC_CC 320        // 16 MHz / 320: 50 kHz
#define LF_WATCH_ABSENT 500          // a window whose largest sample is below this saw no field
#define LF_WATCH_PRESENT 600         // a window that reaches this saw the field for sure
#define LF_WATCH_ABSENT_WINDOWS 2    // windows in a row with no field before the emulator pauses to confirm
// If the check finds the field after the watch saw none this many times, with no sure window in between, the emulator
// stops trusting the watch until the field goes. A reader that turns its field off between reads makes the check find
// the field too, because its field returns just as the emulator pauses. The sure windows between its reads clear the
// count.
#define LF_WATCH_MISSES 3
#define LF_WATCH_RECHECK_MS LF_TAG_BURST_TARGET_MS  // the longest the emulator plays without a sure window
// The longest it plays without the pausing check, even with the field sure. If a unit's own modulation ever read as a
// field, the emulator would otherwise never notice the reader leave, and never sleep.
#define LF_WATCH_BACKSTOP_MS 5000

static nrf_saadc_value_t m_watch_buf[LF_WATCH_SAMPLES];
static struct {
    volatile bool on;        // the SAADC is the watch's, and the timer runs
    bool paused;             // the emulator has stopped to check the field
    bool trusted;            // false after LF_WATCH_MISSES misses, until the field goes
    uint8_t misses;          // times the check found a field after the watch saw none, since the last sure window
    bool stop_was_absent;    // the last pause came from windows with no field
    uint8_t absent;          // windows in a row with no field
    uint16_t since_sure_ms;  // time since the last window that saw the field for sure
    uint16_t since_check_ms; // time since the emulator last paused to check the field
    uint32_t saved[8];       // the SAADC registers as the battery measurement left them
} m_watch;
APP_TIMER_DEF(m_watch_timer);
static bool m_watch_timer_created = false;

// The battery measurement shares the SAADC. It skips its reading while the watch runs.
bool lf_field_watch_adc_busy(void) {
    return m_watch.on;
}

static void watch_capture_start(void) {
    nrf_saadc_buffer_init(m_watch_buf, LF_WATCH_SAMPLES);
    nrf_saadc_event_clear(NRF_SAADC_EVENT_STARTED);
    nrf_saadc_event_clear(NRF_SAADC_EVENT_END);
    nrf_saadc_task_trigger(NRF_SAADC_TASK_START);
    for (int i = 0; i < 1000 && !nrf_saadc_event_check(NRF_SAADC_EVENT_STARTED); i++) {
    }
    nrf_saadc_task_trigger(NRF_SAADC_TASK_SAMPLE);  // the SAADC's own timer takes the rest
}

static void watch_capture_stop(void) {
    nrf_saadc_event_clear(NRF_SAADC_EVENT_STOPPED);
    nrf_saadc_task_trigger(NRF_SAADC_TASK_STOP);
    for (int i = 0; i < 1000 && !nrf_saadc_event_check(NRF_SAADC_EVENT_STOPPED); i++) {
    }
}

// Returns the window's largest sample, or -1 if the window isn't complete.
static int32_t watch_capture_max(void) {
    if (!nrf_saadc_event_check(NRF_SAADC_EVENT_END)) {
        return -1;
    }
    watch_capture_stop();
    int32_t max = INT16_MIN;
    for (int i = 0; i < LF_WATCH_SAMPLES; i++) {
        if (m_watch_buf[i] > max) {
            max = m_watch_buf[i];
        }
    }
    return max;
}

static void watch_stop(void) {
    if (!m_watch.on) {
        return;
    }
    m_watch.on = false;
    app_timer_stop(m_watch_timer);
    watch_capture_stop();
    nrf_saadc_continuous_mode_disable();
    nrf_saadc_disable();
    NRF_SAADC->CH[0].PSELP = m_watch.saved[0];
    NRF_SAADC->CH[0].PSELN = m_watch.saved[1];
    NRF_SAADC->CH[0].CONFIG = m_watch.saved[2];
    NRF_SAADC->RESOLUTION = m_watch.saved[3];
    NRF_SAADC->OVERSAMPLE = m_watch.saved[4];
    NRF_SAADC->SAMPLERATE = m_watch.saved[5];
    nrf_saadc_event_clear(NRF_SAADC_EVENT_STARTED);
    nrf_saadc_event_clear(NRF_SAADC_EVENT_END);
    nrf_saadc_event_clear(NRF_SAADC_EVENT_STOPPED);
    NRF_SAADC->INTENSET = m_watch.saved[6];
    NRF_SAADC->ENABLE = m_watch.saved[7];
}

// LPCOMP input n and SAADC input AINn are the same pin
#define LF_WATCH_INPUT ((nrf_saadc_input_t)(NRF_SAADC_INPUT_AIN0 + LF_RSSI))

// Keeps the SAADC's settings for watch_stop() to put back, and sets it up for the watch
static void watch_take_saadc(void) {
    m_watch.saved[0] = NRF_SAADC->CH[0].PSELP;
    m_watch.saved[1] = NRF_SAADC->CH[0].PSELN;
    m_watch.saved[2] = NRF_SAADC->CH[0].CONFIG;
    m_watch.saved[3] = NRF_SAADC->RESOLUTION;
    m_watch.saved[4] = NRF_SAADC->OVERSAMPLE;
    m_watch.saved[5] = NRF_SAADC->SAMPLERATE;
    m_watch.saved[6] = NRF_SAADC->INTEN;
    m_watch.saved[7] = NRF_SAADC->ENABLE;
    nrf_saadc_int_disable(NRF_SAADC_INT_ALL);
    nrf_saadc_disable();
    nrf_saadc_resolution_set(NRF_SAADC_RESOLUTION_14BIT);
    nrf_saadc_oversample_set(NRF_SAADC_OVERSAMPLE_DISABLED);
    nrf_saadc_channel_config_t ch = NRFX_SAADC_DEFAULT_CHANNEL_CONFIG_SE(LF_WATCH_INPUT);
    ch.acq_time = NRF_SAADC_ACQTIME_5US;
    nrf_saadc_channel_init(0, &ch);
    nrf_saadc_continuous_mode_enable(LF_WATCH_SAADC_CC);
    nrf_saadc_enable();
}

// True if something else has set up the SAADC since the watch took it. When the emulator starts before Bluetooth (a
// field at boot, as every field wake-up from System OFF is), ble_slave_init() then runs the battery meter's
// nrfx_saadc_init(): its interrupt handler takes every END event, and channel 0 reads the battery.
static bool watch_saadc_lost(void) {
    return NRF_SAADC->INTEN != 0 || NRF_SAADC->CH[0].PSELP != (uint32_t)LF_WATCH_INPUT ||
           NRF_SAADC->RESOLUTION != NRF_SAADC_RESOLUTION_14BIT;
}

static void watch_start(void) {
    if (m_watch.on || !m_watch_timer_created) {
        return;
    }
    watch_take_saadc();
    m_watch.paused = false;
    m_watch.absent = 0;
    m_watch.since_sure_ms = 0;
    m_watch.since_check_ms = 0;
    watch_capture_start();
    m_watch.on = true;  // last: a tick that interrupts a call from thread context must not see a stale window
    app_timer_start(m_watch_timer, APP_TIMER_TICKS(LF_WATCH_TICK_MS), NULL);
}

// The app timer runs this at the same interrupt priority as pwm_handler() and lpcomp_event_handler(). None of the three
// interrupts another.
static void watch_tick(void *ctx) {
    (void)ctx;
    if (!m_watch.on || m_watch.paused) {
        return;
    }
    // research: the burst watchdog expects a restart within a few bursts, and a looping PWM never restarts. The watch's
    // own backstop below bounds the loop instead.
    d_t_play = m_lf_wd_ticks;
    // Self-trim's capture has claimed the SAADC: leave it, and don't count the tick
    if (lf_trim_measuring()) {
        return;
    }
    // Self-trim wants a burst: a measurement, or a trim or drive that lf_fsk_sync() applies only while PWM0 is stopped.
    // Pause as for a check; pwm_handler() checks the field and lf_playback() plays the burst.
    if (lf_fsk_burst_wanted()) {
        m_watch.paused = true;
        m_watch.stop_was_absent = false;
        nrfx_pwm_stop(&m_broadcast, false);
        return;
    }
    // Every tick counts, with a window or without, so nothing can keep the emulator from the pausing check
    m_watch.since_check_ms += LF_WATCH_TICK_MS;
    int32_t max = -1;
    if (watch_saadc_lost()) {
        // Take it back. The new settings are the ones watch_stop() puts back, so the battery meter keeps its own.
        watch_capture_stop();
        watch_take_saadc();
    } else {
        max = watch_capture_max();  // -1: the window isn't complete
    }
    fl_window(max);
    if (max >= LF_WATCH_PRESENT) {
        m_watch.absent = 0;
        m_watch.since_sure_ms = 0;
        m_watch.misses = 0;
    } else {
        m_watch.since_sure_ms += LF_WATCH_TICK_MS;
        // Only a complete window can say the field is gone
        m_watch.absent = (max >= 0 && max < LF_WATCH_ABSENT) ? m_watch.absent + 1 : 0;
    }
    const bool absent = m_watch.absent >= LF_WATCH_ABSENT_WINDOWS;
    if (absent || m_watch.since_sure_ms >= LF_WATCH_RECHECK_MS || m_watch.since_check_ms >= LF_WATCH_BACKSTOP_MS ||
        (m_trim_only && m_watch.since_check_ms >= LF_TRIM_ONLY_CHECK_MS)) {
        // Pause to confirm: pwm_handler() checks the field once the PWM has stopped
        m_fl_pause = absent                                                ? FL_END_ABSENT
                     : m_watch.since_sure_ms >= LF_WATCH_RECHECK_MS        ? FL_END_NOT_SURE
                     : m_watch.since_check_ms >= LF_WATCH_BACKSTOP_MS      ? FL_END_BACKSTOP
                                                                           : FL_END_TRIM_ONLY;
        m_watch.paused = true;
        m_watch.stop_was_absent = absent;
        nrfx_pwm_stop(&m_broadcast, false);
        return;
    }
    if (max < 0) {
        watch_capture_stop();  // start the next window afresh
    }
    watch_capture_start();
}

static void watch_init(void) {
    if (!m_watch_timer_created) {
        APP_ERROR_CHECK(app_timer_create(&m_watch_timer, APP_TIMER_MODE_REPEATED, watch_tick));
        m_watch_timer_created = true;
    }
}

// lf_playback() has started the waveform looping: start the watch, or restart its counts and window
static void lf_watch_resume(void) {
    if (m_watch.on) {
        m_watch.paused = false;
        m_watch.absent = 0;
        m_watch.since_sure_ms = 0;
        m_watch.since_check_ms = 0;
        watch_capture_start();
    } else {
        watch_start();
    }
}

static void lf_playback(void) {
    m_fl_pause = FL_END_OTHER;  // a burst's own check, unless the watch pauses this play
    if (m_fsk_phase_us && IS_FSK_EMU_TYPE(m_tag_type)) {
        bsp_delay_us(m_fsk_phase_us);
    }
    lf_fsk_sync();
    if (m_fsk_measure_on && IS_FSK_EMU_TYPE(m_tag_type) && m_fsk_drive_act == m_fsk_measure_drive) {
        m_fsk_measure_playing = true;
        d_fsk_measure_bursts++;
    }
    d_play++;
    d_t_play = m_lf_wd_ticks;
    // Without a break under the field watch, unless this slot opts out or self-trim needs a burst
    const bool loop = m_watch.trusted && !(IS_FSK_EMU_TYPE(m_tag_type) && m_watch_off) && !lf_fsk_burst_wanted();
    if (!loop) {
        watch_stop();
    }
    if (m_cont_req && !m_trim_only && IS_FSK_EMU_TYPE(m_tag_type) && lf_cont_arm(loop)) {
        // research exp/fsk-phasecont: starts on TIMER3's compare
    } else {
        if (m_cont_run) {
            lf_cont_disarm();
        }
        if (loop) {
            // An even count, so the PWM's loop plays the same frame from both of its sequences
            nrfx_pwm_simple_playback(&m_broadcast, m_pwm_seq, 2, NRFX_PWM_FLAG_LOOP | NRFX_PWM_FLAG_NO_EVT_FINISHED);
        } else {
            nrfx_pwm_simple_playback(&m_broadcast, m_pwm_seq, 10, NRFX_PWM_FLAG_STOP);
        }
    }
    if (loop) {
        lf_watch_resume();
    }
}

static void lf_field_lost(void) {
    watch_stop();
    fl_close();
    if (m_trim_only) {
        m_trim_only = false;
        if (app_timer_cnt_diff_compute(app_timer_cnt_get(), m_trim_only_t0) >= APP_TIMER_TICKS(LF_TRIM_ONLY_HOLD_MS)) {
            m_trim_only_measure_next = true;
        }
    }
    // Open the incident interruption, so that the next event can be in and out normally
    d_lost++;
    lf_cont_disarm();            // research exp/fsk-phasecont: the next field starts a new grid
    g_is_tag_emulating = false;  // Reset the flag in the emulation
    m_is_lf_emulating = false;
    TAG_FIELD_LED_OFF()  // Make sure the indicator light of the LF field status
    // Re-arm LPCOMP so the next field appearance triggers lpcomp_event_handler.
    NRF_LPCOMP->INTENSET = LPCOMP_INTENSET_UP_Msk;
    // call sleep_timer_start *after* unsetting g_is_tag_emulating
    sleep_timer_start(SLEEP_DELAY_MS_FIELD_125KHZ_LOST);  // Start the timer to enter the sleep
    NRF_LOG_INFO("LF FIELD LOST");
}

/**
 * @brief Judge field status
 */
bool is_lf_field_exists(void) {
    nrfx_lpcomp_enable();
    bsp_delay_us(30);  // Display for a period of time and sampling to avoid misjudgment
    nrf_lpcomp_task_trigger(NRF_LPCOMP_TASK_SAMPLE);
    return nrf_lpcomp_result_get() == 1;  // Determine the sampling results of the LF field status
}

/**
 * @brief LPCOMP event handler is called when LPCOMP detects voltage drop.
 *
 * This function is called from interrupt context so it is very important
 * to return quickly. Don't put busy loops or any other CPU intensive actions here.
 * It is also not allowed to call soft device functions from it (if LPCOMP IRQ
 * priority is set to APP_IRQ_PRIORITY_HIGH).
 */
static void lpcomp_event_handler(nrf_lpcomp_event_t event) {
    // Only when the lf-frequency emulation is not launched, and the analog card is started
    if (m_is_lf_emulating || event != NRF_LPCOMP_EVENT_UP) {
        return;
    }
    d_irq_up++;
    // research C129: with no waveform loaded, stay in sense mode rather than play from address 0
    if (m_pwm_seq == NULL) {
        d_det_null++;
        return;
    }
    d_det++;
    m_lf_bursts = 0;
    if (IS_FSK_EMU_TYPE(m_tag_type)) {
        lf_exp_fsk_sync();  // EXPERIMENT: the slot's preset (lf_exp_fsk.h), before the field's first burst
        lf_exp_fsk_note_field();
    }
    if (!m_cont_kept_loaded) {
        uint8_t km, kk;
        m_cont_kept_loaded = true;
        if (lf_selftrim_fsk_kept_cont(&km, &kk)) {
            lf_cont_apply(km, kk);
        }
    }
    m_trim_only = false;
    m_ql_measuring = false;
    if (m_quick && IS_FSK_EMU_TYPE(m_tag_type)) {
        m_trim_only = true;  // EXPERIMENT LF_EXP_FSK_QUICK_LEARN: no mode 9, and a trim-only field's checks
        ql_field_start();
        m_ql_recheck = false;
        if (m_ql_recheck_on && ql_learned()) {
            m_ql_recheck = true;  // LF_EXP_FSK_QUICK_RECHECK: one measurement, then the learned trim or a new reader
            m_ql_measuring = true;
        } else if (ql_needs_measure(m_trim_only_measure_next && !m_ql_recheck_on)) {
            m_ql_measuring = true;  // measured first, then played (lf_tag_em_quick_process)
        } else {
            m_fsk_trim_req = ql_trim();
        }
    } else if (m_cont_auto && IS_FSK_EMU_TYPE(m_tag_type)) {
        int16_t kt;
        if (lf_selftrim_fsk_keep_trim(&kt)) {
            m_fsk_trim_req = kt;  // the slot's kept reader: this first burst is built at its trim
            m_trim_only = m_emulate_first && !m_trim_only_measure_next;
        }
    }
    m_trim_only_measure_next = false;
    if (IS_FSK_EMU_TYPE(m_tag_type)) {
        fl_open((m_trim_only ? FL_TRIM_ONLY : 0) | (m_quick ? FL_QUICK : 0) | (m_ql_measuring ? FL_MEASURED : 0) |
                (m_ql_recheck ? FL_RECHECK : 0));
    }
    if (m_trim_only) {
        m_trim_only_t0 = app_timer_cnt_get();
        m_fsk_measure_on = false;  // EXPERIMENT LF_EXP_FSK_EMULATE_FIRST: the card from the first burst
        m_fsk_measure_detune = 0;
    } else if (m_cont_req && m_cont_phsel && IS_FSK_EMU_TYPE(m_tag_type)) {
        // research exp/fsk-phasecont: the field's first burst is the phase measurement (lf_selftrim_fsk.c)
        m_fsk_measure_playing = false;
        m_fsk_measure_drive = m_cont_measure_lfmod ? LF_FSK_DRIVE_LFMOD : LF_FSK_DRIVE_U1_SAME;
        m_fsk_measure_detune = m_cont_measure_lfmod
                                   ? 0
                                   : -(int16_t)(((uint64_t)m_fsk_frame_ticks * m_cont_detune_ppm + 500000u) / 1000000u);
        if (m_fsk_measure_alt) {
            lf_tag_em_fsk_measure_alt(true);  // exp/fsk-selftrim-wide: a pair's second capture can be in a later field
        }
        m_fsk_measure_on = true;
    } else {
        m_fsk_measure_detune = 0;  // self-trim's measure bursts are not detuned (a phase-select field left it set)
    }

    sleep_timer_stop();  // turn off dormant delay
    // Disable LPCOMP during emulation — LF_RSSI fluctuates during load
    // modulation and would trigger spurious DOWN events with DETECT_CROSS.
    // Field-loss is checked periodically via EVT_END_SEQ0 in pwm_handler.
    nrfx_lpcomp_disable();

    // set the emulation status logo bit
    d_t_play = m_lf_wd_ticks;  // research: lf_sense_enable calls this from thread context; keep the watchdog quiet
    m_is_lf_emulating = true;
    g_is_tag_emulating = true;
    // turn off USB light effect when emulating cards
    g_usb_led_marquee_enable = false;

    // LED status update
    set_slot_light_color(RGB_BLUE);
    TAG_FIELD_LED_ON()

    // LPCOMP reads the field line as "present" while the PWM owns LF_MOD, even without a field. The field check runs in
    // pwm_handler() once the PWM has stopped. lf_playback() plays without a break under the field watch, or in bursts.
    m_watch.trusted = true;
    m_watch.misses = 0;
    if (m_ql_measuring) {
        m_ql_pending = true;  // LF_EXP_FSK_QUICK_LEARN: the main loop measures, then plays
        return;
    }
    if (m_fast_start && IS_FSK_EMU_TYPE(m_tag_type)) {
        // The field watch is off until lf_playback() starts it, and Bluetooth's interrupts are above this one.
        bsp_delay_us(LF_START_DELAY_US);
    }
    lf_playback();

    NRF_LOG_INFO("LF FIELD DETECTED");
}

static void lpcomp_init(void) {
    nrfx_lpcomp_config_t cfg = NRFX_LPCOMP_DEFAULT_CONFIG;
    cfg.input = LF_RSSI;
    cfg.hal.reference = NRF_LPCOMP_REF_SUPPLY_1_16;
    cfg.hal.detection = NRF_LPCOMP_DETECT_UP;
    cfg.hal.hyst = NRF_LPCOMP_HYST_50mV;

    ret_code_t err_code = nrfx_lpcomp_init(&cfg, lpcomp_event_handler);
    APP_ERROR_CHECK(err_code);
}

static void pwm_handler(nrfx_pwm_evt_type_t event_type) {
    if (event_type != NRFX_PWM_EVT_STOPPED) {
        return;
    }
    d_t_stop = m_lf_wd_ticks;
    // PWM has fully stopped — LF_MOD is released back to GPIO.
    // Now ANT_NO_MOD() and the settle delay are effective.
    ANT_NO_MOD();
    // research: a STOPPED caused by lf_sense_disable or the watchdog must not start another burst
    if (m_lf_sense_state != LF_SENSE_STATE_ENABLE || m_lf_wd_busy) {
        d_stopped_ign++;
        return;
    }
    d_stopped++;
    m_lf_bursts++;
    // let peak detector drain: ~2 ms time constant on LF_RSSI (longer after drvC's own emission)
    bool long_check = m_lf_bursts % LF_LONG_CHECK_EVERY == 0 || m_trim_only;
    bsp_delay_ms(long_check ? m_lf_settle_ms : LF_SHORT_SETTLE_MS);
    if (is_lf_field_exists() && m_pwm_seq != NULL) {
        // Field still present — play another finite burst then check again.
        d_chk_hi++;
        // If the watch had seen no field too often, it can't be trusted in this field.
        if (m_watch.on && m_watch.paused && m_watch.stop_was_absent && ++m_watch.misses >= LF_WATCH_MISSES) {
            m_watch.trusted = false;
        }
        // Turn LPCOMP off again, as lpcomp_event_handler() does. In a weak field the load's switching crosses its
        // threshold every subcarrier period, and each crossing interrupts.
        nrfx_lpcomp_disable();
        lf_playback();
    } else {
        // Field gone — clean up.
        if (!long_check) {
            d_lo_short++;
        }
        d_chk_lo++;
        lf_field_lost();
    }
}

// research: stop PWM0 and wait for it, bounded. A junk sequence can hold one period for up to
// 0x7FFF ticks (262 ms at 125 kHz; 2 ms at 16 MHz), so allow 300 ms. Returns false if it never stopped.
static bool lf_pwm_stop_bounded(void) {
    nrfx_pwm_stop(&m_broadcast, false);
    for (uint32_t i = 0; i < 3000; i++) {
        if (nrfx_pwm_is_stopped(&m_broadcast)) {
            return true;
        }
        bsp_delay_us(100);
    }
    d_stop_to++;
    return false;
}

// The base clock pwm_init() picks. research exp/fsk-drvtrim: ioProx, HID Prox and Paradox run at 16 MHz (128 ticks
// per carrier cycle) so the subcarrier can be trimmed by single ticks; their modulators write 16 MHz tops.
static nrf_pwm_clk_t pwm_clk_for_type(tag_specific_type_t type) {
    return IS_PSK1_TYPE(type)       ? NRF_PWM_CLK_1MHz
           : IS_FSK_EMU_TYPE(type) ? NRF_PWM_CLK_16MHz
                                   : NRF_PWM_CLK_125kHz;
}

static void pwm_init(void) {
    nrfx_pwm_config_t cfg = NRFX_PWM_DEFAULT_CONFIG;
    cfg.output_pins[0] = LF_MOD;
    for (uint8_t i = 1; i < NRF_PWM_CHANNEL_COUNT; i++) {
        cfg.output_pins[i] = NRFX_PWM_PIN_NOT_USED;
    }
    // research exp/fsk-drvtrim: FSK types (ioProx, HID Prox) take their pins from the drive mode (hw lfdrive).
    // Channel 0 carries channel_0 (stock compare), channel 1 carries channel_1 (set by lf_fsk_prepare).
    m_pwm_init_type = m_tag_type;
    lf_u1_idle_low();
    if (IS_FSK_EMU_TYPE(m_tag_type)) {
        m_fsk_drive_act = fsk_drive_want();
        switch (m_fsk_drive_act) {
            case LF_FSK_DRIVE_LFMOD:
                break;
            case LF_FSK_DRIVE_U1:
                cfg.output_pins[0] = LF_ANT_DRIVER;
                break;
            case LF_FSK_DRIVE_U1_IDLEHI:
                // nrfx's INVERTED only sets the pin's idle (GPIO) level high; the waveform is not inverted
                cfg.output_pins[1] = LF_ANT_DRIVER | NRFX_PWM_PIN_INVERTED;
                m_lf_u1_idle_high = true;
                break;
            default:  // LF_FSK_DRIVE_U1_SAME, LF_FSK_DRIVE_U1_INV
                cfg.output_pins[1] = LF_ANT_DRIVER;
                break;
        }
    }
    cfg.irq_priority = APP_IRQ_PRIORITY_LOW;
    // Base clock depends on the currently-loaded tag type. Legacy ASK/FSK
    // protocols (EM410x, HID, ioProx, Viking, PAC) use 125kHz base so that
    // their hardcoded counter_top values (8-64 range) produce the correct
    // absolute timing. Paradox uses the same FSK2a timing as HID Prox.
    // PSK1 protocols need finer resolution for the 16us
    // subcarrier period, so pwm_init uses 1MHz base with counter_top=16.
    // See tag_base_type.h IS_PSK1_TYPE for the list of qualifying types.
    cfg.base_clock = pwm_clk_for_type(m_tag_type);
    m_pwm_clk = cfg.base_clock;
    cfg.count_mode = NRF_PWM_MODE_UP;
    cfg.load_mode = NRF_PWM_LOAD_WAVE_FORM;
    cfg.step_mode = NRF_PWM_STEP_AUTO;

    nrfx_err_t err_code = nrfx_pwm_init(&m_broadcast, &cfg, pwm_handler);
    APP_ERROR_CHECK(err_code);
    if (IS_FSK_EMU_TYPE(m_tag_type)) {
        lf_fsk_prepare_seq();  // PWM0 is idle here
    }
}

// Bring the loaded FSK sequence to the drive mode PWM0 was set up for and to the requested trim.
// Only while PWM0 is not playing it.
static void lf_fsk_prepare_seq(void) {
    if (m_pwm_seq == NULL) {
        return;
    }
    int16_t req = fsk_trim_want();
    m_fsk_trim_act = (int16_t)lf_fsk_prepare((nrf_pwm_values_wave_form_t *)m_pwm_seq->values.p_wave_form,
                                             m_pwm_seq->length / 4u, req, m_fsk_drive_act, &m_fsk_frame_ticks);
    m_fsk_trim_built = req;
    m_fsk_drive_built = m_fsk_drive_act;
    m_fsk_seq_dirty = false;
    m_lf_wd_seq = NULL;  // recompute the watchdog limit from the new lengths
    d_fsk_prep++;
}

// research: how long one 10-frame burst of the loaded sequence should take, times 3, plus margin.
static uint32_t lf_wd_limit_ms(void) {
    if (m_pwm_seq != m_lf_wd_seq) {
        m_lf_wd_seq = m_pwm_seq;
        uint64_t ticks = 0;
        if (m_pwm_seq != NULL) {
            const nrf_pwm_values_wave_form_t *v = m_pwm_seq->values.p_wave_form;
            for (uint32_t i = 0; i < m_pwm_seq->length / 4u; i++) {
                ticks += (uint64_t)(v[i].counter_top & 0x7FFF) * (m_pwm_seq->repeats + 1u);
            }
        }
        // PWM ticks per ms for the base clock pwm_init chose (exp/fsk-drvtrim: 16 MHz for ioProx and HID;
        // keyed on the type pwm_init ran for, so a slot type change without a re-arm still gets the right base)
        uint32_t ticks_per_ms = IS_PSK1_TYPE(m_pwm_init_type)       ? 1000u
                                : IS_FSK_EMU_TYPE(m_pwm_init_type) ? 16000u
                                                                   : 125u;
        uint32_t burst_ms = (uint32_t)(ticks * 10u / ticks_per_ms);
        m_lf_wd_limit_ms = 3u * burst_ms + 100u;
        if (m_lf_wd_limit_ms < 300u) {
            m_lf_wd_limit_ms = 300u;
        }
    }
    return m_lf_wd_limit_ms;
}

// research: a burst that never reaches STOPPED leaves the emulator 'emulating' with LPCOMP off,
// deaf to the field (REVIEW-lockup.md §3a). Stop and re-create PWM0, then resume as pwm_handler
// would. Counted, so a dump says how often it happened.
static void lf_wd_handler(void *p_context) {
    m_lf_wd_ticks++;
    if (m_lf_sense_state != LF_SENSE_STATE_ENABLE || !m_is_lf_emulating) {
        return;
    }
    if (m_ql_measuring) {
        d_t_play = m_lf_wd_ticks;  // nothing plays while the field is measured (LF_EXP_FSK_QUICK_LEARN)
        return;
    }
    if (m_fast_start && IS_FSK_EMU_TYPE(m_tag_type) && lf_trim_measuring()) {
        if (m_wd_hold_ms < LF_WD_HOLD_MAX_MS) {
            m_wd_hold_ms += LF_WD_PERIOD_MS;
            d_t_play = m_lf_wd_ticks;  // the first burst after the measurement starts the count afresh
            return;
        }
    } else {
        m_wd_hold_ms = 0;
    }
    if ((m_lf_wd_ticks - d_t_play) * LF_WD_PERIOD_MS < lf_wd_limit_ms()) {
        return;
    }
    d_wd_fire++;
    m_lf_wd_busy = true;
    lf_cont_disarm();  // research exp/fsk-phasecont: an arm that never fired lands here; restart the grid
    if (!lf_pwm_stop_bounded()) {
        // [PS?] undocumented peripheral power-cycle (offset 0xFFC), as in Nordic's errata workarounds
        d_wd_pwr++;
        volatile uint32_t *power = (volatile uint32_t *)((uint32_t)NRF_PWM0 + 0xFFC);
        *power = 0;
        (void)*power;
        *power = 1;
    }
    nrfx_pwm_uninit(&m_broadcast);
    pwm_init();
    m_lf_wd_busy = false;
    ANT_NO_MOD();
    bsp_delay_ms(m_lf_settle_ms);
    if (is_lf_field_exists() && m_pwm_seq != NULL) {
        d_chk_hi++;
        lf_playback();
    } else {
        d_chk_lo++;
        lf_field_lost();
    }
}

static void lf_wd_start(void) {
    if (!m_lf_wd_created) {
        APP_ERROR_CHECK(app_timer_create(&m_lf_wd_timer, APP_TIMER_MODE_REPEATED, lf_wd_handler));
        m_lf_wd_created = true;
    }
    APP_ERROR_CHECK(app_timer_start(m_lf_wd_timer, APP_TIMER_TICKS(LF_WD_PERIOD_MS), NULL));
}

// HFXO started without the SoftDevice: a field wake-up emulates before the SoftDevice is enabled
static bool m_hfclk_direct = false;

static void hfclk_request(void) {
    if (nrf_sdh_is_enabled()) {
        sd_clock_hfclk_request();
        uint32_t hfclk_running = 0;
        while (!hfclk_running) {
            sd_clock_hfclk_is_running(&hfclk_running);
        }
    } else {
        nrf_clock_task_trigger(NRF_CLOCK_TASK_HFCLKSTART);
        while (!nrf_clock_hf_is_running(NRF_CLOCK_HFCLK_HIGH_ACCURACY)) {
        }
        m_hfclk_direct = true;
    }
}

static void hfclk_release(void) {
    if (m_hfclk_direct) {
        m_hfclk_direct = false;
        nrf_clock_task_trigger(NRF_CLOCK_TASK_HFCLKSTOP);
    } else {
        sd_clock_hfclk_release();
    }
}

// The SoftDevice now owns the clock: move the direct request to it so it keeps HFXO running
static void lf_sdh_state_handler(nrf_sdh_state_evt_t state, void *p_context) {
    if (state == NRF_SDH_EVT_STATE_ENABLED && m_hfclk_direct) {
        m_hfclk_direct = false;
        sd_clock_hfclk_request();
    }
}

NRF_SDH_STATE_OBSERVER(m_lf_sdh_state_observer, 0) = {
    .handler = lf_sdh_state_handler,
};

static void lf_sense_enable(void) {
    // PWM bit timing divides HFCLK by a fixed ratio. On HFINT (64 MHz RC,
    // ±1.5% at 25°C after factory trim, wider over temperature) this gives a
    // chip-to-chip spread that NRZ readers — which see cumulative error across
    // runs of same-polarity bits with no intra-run resync — reject even when
    // Manchester/FSK readers don't. Holding HFXO brings the PWM clock to
    // ±40 ppm, which is also tight enough for differential PSK encodings
    // (e.g. IDTECK) where what the reader decodes are bit-to-bit phase
    // transitions, so absolute phase lock to the reader's carrier is not
    // required. The tag-mode antenna taps on this board are envelope-only,
    // which rules out coherent demodulation or phase-lock-based approaches,
    // but does not preclude the differential-phase encodings supported here.
    //
    // Paired release in lf_sense_disable(). SD reference-counts HFXO requests,
    // so this coexists with BLE. Both functions run from thread context
    // (tag_mode_enter/tag_emulation_sense_end) where SVCs are safe.
    hfclk_request();

    d_en++;
    lpcomp_init();
    watch_init();
    pwm_init();  // use precise hardware pwm to broadcast card id
    lf_wd_start();
    if (is_lf_field_exists()) {
        lpcomp_event_handler(NRF_LPCOMP_EVENT_UP);
    }
}

static void lf_sense_disable(void) {
    watch_stop();
    d_dis++;
    app_timer_stop(m_lf_wd_timer);
    // research: LPCOMP first, so no UP can start a playback below; then STOP before ENABLE=0
    // (nrfx_pwm_uninit only clears ENABLE). m_lf_sense_state is already DISABLE here, so the
    // STOPPED event does not start another burst.
    nrfx_lpcomp_uninit();
    lf_cont_disarm();
    lf_pwm_stop_bounded();
    nrfx_pwm_uninit(&m_broadcast);
    lf_u1_idle_low();
    // research C129: keep m_pwm_seq. The sequences are static, and hw mode -r then -e re-enables
    // sensing without reloading the slot, which left nothing to play.
    m_is_lf_emulating = false;
    m_trim_only = false;
    m_ql_measuring = false;
    m_ql_pending = false;
    m_ql_recheck = false;
    hfclk_release();
}

// The LPCOMP and PWM interrupt handlers start and continue emulation. lf_emulation_stop() masks both until
// lf_emulation_resume(). An interrupt while the PWM restarts could start emulation on an uninitialised PWM, start it
// twice, or end it twice.
static bool lf_emulation_stop(void) {
    NRFX_IRQ_DISABLE(LPCOMP_IRQn);
    NRFX_IRQ_DISABLE(nrfx_get_irq_number(m_broadcast.p_registers));
    const bool was_emulating = m_is_lf_emulating;
    watch_stop();  // the interrupt masks above don't cover the watch's timer
    lf_cont_disarm();  // a burst armed on TIMER3 must not start on the PWM being re-created
    nrfx_pwm_stop(&m_broadcast, true);
    nrfx_pwm_uninit(&m_broadcast);
    m_is_lf_emulating = false;
    return was_emulating;
}

// Sets the PWM up for the current tag type, then starts emulation again if a field is present
static void lf_emulation_resume(bool was_emulating) {
    pwm_init();  // also unmasks the PWM interrupt
    if (was_emulating) {
        // As in pwm_handler(), the field check needs LF_MOD released and LF_RSSI settled
        ANT_NO_MOD();
        bsp_delay_ms(2);
    }
    // is_lf_field_exists() also turns LPCOMP back on, which lf_field_lost() needs
    if (is_lf_field_exists() && m_pwm_seq != NULL) {
        lpcomp_event_handler(NRF_LPCOMP_EVENT_UP);
    } else if (was_emulating) {
        lf_field_lost();
    }
    NRFX_IRQ_ENABLE(LPCOMP_IRQn);
}

/**@brief Forget the waveform, for a slot with no LF data. Stops emulation if it's running.
 */
void lf_tag_data_clear(void) {
    if (m_lf_sense_state == LF_SENSE_STATE_ENABLE) {
        const bool was_emulating = lf_emulation_stop();
        m_pwm_seq = NULL;
        lf_emulation_resume(was_emulating);
    } else {
        m_pwm_seq = NULL;
    }
}

static uint16_t lf_em410x_id_size(tag_specific_type_t type) {
    return type == TAG_TYPE_EM410X_ELECTRA ? LF_EM410X_ELECTRA_TAG_ID_SIZE : LF_EM410X_TAG_ID_SIZE;
}

/**
 * @brief switchLfFieldInductionToEnableTheState
 */
void lf_tag_125khz_sense_switch(bool enable) {
    // init modulation PIN as output PIN
    nrf_gpio_cfg_output(LF_MOD);
    // turn off mod, otherwise its hard to judge RSSI
    ANT_NO_MOD();

    if ((m_lf_sense_state == LF_SENSE_STATE_NONE || m_lf_sense_state == LF_SENSE_STATE_DISABLE) && enable) {
        // switch from disable -> enable
        m_lf_sense_state = LF_SENSE_STATE_ENABLE;
        lf_sense_enable();
    } else if (m_lf_sense_state == LF_SENSE_STATE_ENABLE && !enable) {
        // switch from enable -> disable
        m_lf_sense_state = LF_SENSE_STATE_DISABLE;
        lf_sense_disable();
    }
}

static int lf_tag_data_load(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    // ensure buffer size is large enough for specific tag type,
    // so that tag data (e.g., card numbers) can be converted to corresponding pwm sequence here.
    if ((type == TAG_TYPE_EM410X || type == TAG_TYPE_EM410X_ELECTRA) && buffer->length >= lf_em410x_id_size(type)) {
        const protocol *p = type == TAG_TYPE_EM410X_ELECTRA ? &em410x_electra : &em410x_64;
        m_tag_type = type;
        void *codec = p->alloc();
        m_pwm_seq = p->modulator(codec, buffer->buffer);
        p->free(codec);
        NRF_LOG_INFO("load lf em410x%s data finish.", type == TAG_TYPE_EM410X_ELECTRA ? " electra" : "");
        return lf_em410x_id_size(type);
    }

    if (type == TAG_TYPE_HID_PROX && buffer->length >= LF_HIDPROX_TAG_ID_SIZE) {
        m_tag_type = type;
        g_lf_fsk_exact_bits = (lf_exp_fsk_preset(tag_emulation_get_slot()) & LF_EXP_FSK_EXACT_BITS) != 0;  // EXPERIMENT
        void *codec = hidprox.alloc();
        m_pwm_seq = hidprox.modulator(codec, buffer->buffer);
        hidprox.free(codec);
        m_fsk_seq_dirty = true;  // research exp/fsk-drvtrim: nominal tops; drive and trim applied before playing
        m_fsk_loads++;
        lf_exp_fsk_sync();  // EXPERIMENT: the slot's preset
        NRF_LOG_INFO("load lf hidprox data finish.");
        return LF_HIDPROX_TAG_ID_SIZE;
    }

    if (type == TAG_TYPE_IOPROX && buffer->length >= LF_IOPROX_TAG_ID_SIZE) {
        m_tag_type = type;
        void *codec = ioprox.alloc();
        m_pwm_seq = ioprox.modulator(codec, buffer->buffer);
        ioprox.free(codec);
        m_fsk_seq_dirty = true;  // research exp/fsk-drvtrim: nominal tops; drive and trim applied before playing
        m_fsk_loads++;
        lf_exp_fsk_sync();  // EXPERIMENT: the slot's preset
        NRF_LOG_INFO("load lf ioprox data finish.");
        return LF_IOPROX_TAG_ID_SIZE;
    }

    if (type == TAG_TYPE_PARADOX && buffer->length >= LF_PARADOX_TAG_ID_SIZE) {
        m_tag_type = type;
        g_lf_fsk_exact_bits = (lf_exp_fsk_preset(tag_emulation_get_slot()) & LF_EXP_FSK_EXACT_BITS) != 0;  // EXPERIMENT
        void *codec = paradox.alloc();
        m_pwm_seq = paradox.modulator(codec, buffer->buffer);
        paradox.free(codec);
        m_fsk_seq_dirty = true;  // EXPERIMENT: as HID Prox, drive and trim applied before playing
        m_fsk_loads++;
        lf_exp_fsk_sync();  // EXPERIMENT: the slot's preset
        NRF_LOG_INFO("load lf paradox data finish.");
        return LF_PARADOX_TAG_ID_SIZE;
    }

    if (type == TAG_TYPE_VIKING && buffer->length >= LF_VIKING_TAG_ID_SIZE) {
        m_tag_type = type;
        void *codec = viking.alloc();
        m_pwm_seq = viking.modulator(codec, buffer->buffer);
        viking.free(codec);
        NRF_LOG_INFO("load lf viking data finish.");
        return LF_VIKING_TAG_ID_SIZE;
    }

    if (type == TAG_TYPE_PAC && buffer->length >= LF_PAC_TAG_ID_SIZE) {
        m_tag_type = type;
        void *codec = pac.alloc();
        m_pwm_seq = pac.modulator(codec, buffer->buffer);
        pac.free(codec);
        NRF_LOG_INFO("load lf pac data finish.");
        return LF_PAC_TAG_ID_SIZE;
    }

    if (type == TAG_TYPE_JABLOTRON && buffer->length >= LF_JABLOTRON_TAG_ID_SIZE) {
        m_tag_type = type;
        void *codec = jablotron.alloc();
        m_pwm_seq = jablotron.modulator(codec, buffer->buffer);
        jablotron.free(codec);
        NRF_LOG_INFO("load lf jablotron data finish.");
        return LF_JABLOTRON_TAG_ID_SIZE;
    }

    if (type == TAG_TYPE_IDTECK && buffer->length >= LF_IDTECK_TAG_ID_SIZE) {
        m_tag_type = type;
        void *codec = idteck.alloc();
        m_pwm_seq = idteck.modulator(codec, buffer->buffer);
        idteck.free(codec);
        NRF_LOG_INFO("load lf idteck data finish.");
        return LF_IDTECK_TAG_ID_SIZE;
    }

    if (type == TAG_TYPE_FARPOINTE_PYRAMID && buffer->length >= LF_PYRAMID_TAG_ID_SIZE) {
        m_tag_type = type;
        void *codec = pyramid.alloc();
        m_pwm_seq = pyramid.modulator(codec, buffer->buffer);
        pyramid.free(codec);
        NRF_LOG_INFO("load lf pyramid data finish.");
        return LF_PYRAMID_TAG_ID_SIZE;
    }

    NRF_LOG_ERROR("no valid data exists in buffer for tag type: %d.", type);
    return 0;
}

/** @brief lf card data loader
 * @param type     Refined tag type
 * @param buffer   Data buffer
 */
int lf_tag_data_loadcb(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    int ret = lf_tag_data_load(type, buffer);
    // pwm_init() picks the base clock from the tag type, but only runs when sense is enabled. Restart emulation as
    // well if it isn't running: a reader whose field is already on doesn't raise another field-detect interrupt.
    if (ret > 0 && m_lf_sense_state == LF_SENSE_STATE_ENABLE &&
            (pwm_clk_for_type(m_tag_type) != m_pwm_clk || !m_is_lf_emulating)) {
        lf_emulation_resume(lf_emulation_stop());
    }
    return ret;
}

/** @brief Id card deposit card number before callback
 * @param type      Refined tag type
 * @param buffer    Data buffer
 * @return The length of the data that needs to be saved is that it does not save when 0
 */
int lf_tag_em410x_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    // Make sure to load this tag before allowing saving
    // Just save the original card package directly
    if (m_tag_type == TAG_TYPE_EM410X) {
        return LF_EM410X_TAG_ID_SIZE;
    }
    if (m_tag_type == TAG_TYPE_EM410X_ELECTRA) {
        return LF_EM410X_ELECTRA_TAG_ID_SIZE;
    }
    return 0;
}

/** @brief Id card deposit card number before callback
 * @param type      Refined tag type
 * @param buffer    Data buffer
 * @return The length of the data that needs to be saved is that it does not save when 0
 */
int lf_tag_hidprox_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    // Make sure to load this tag before allowing saving
    // Just save the original card package directly
    return m_tag_type == TAG_TYPE_HID_PROX ? LF_HIDPROX_TAG_ID_SIZE : 0;
}

/** @brief Id card deposit card number before callback
 * @param type      Refined tag type
 * @param buffer    Data buffer
 * @return The length of the data that needs to be saved is that it does not save when 0
 */
int lf_tag_ioprox_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    // Make sure to load this tag before allowing saving
    // Just save the original card package directly
    return m_tag_type == TAG_TYPE_IOPROX ? LF_IOPROX_TAG_ID_SIZE : 0;
}

/** @brief Paradox data save callback. */
int lf_tag_paradox_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    return m_tag_type == TAG_TYPE_PARADOX ? LF_PARADOX_TAG_ID_SIZE : 0;
}

/** @brief Id card deposit card number before callback
 * @param type      Refined tag type
 * @param buffer    Data buffer
 * @return The length of the data that needs to be saved is that it does not save when 0
 */
int lf_tag_viking_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    // Make sure to load this tag before allowing saving
    // Just save the original card package directly
    return m_tag_type == TAG_TYPE_VIKING ? LF_VIKING_TAG_ID_SIZE : 0;
}

bool lf_tag_data_factory(uint8_t slot, tag_specific_type_t tag_type, uint8_t *tag_id, uint16_t length) {
    // write data to flash
    tag_sense_type_t sense_type = get_sense_type_from_tag_type(tag_type);
    fds_slot_record_map_t map_info;  // Get the special card slot FDS record information
    get_fds_map_by_slot_sense_type_for_dump(slot, sense_type, &map_info);
    // Call the blocked FDS to write the function, and write the data of the specified field type of the card slot into the Flash
    bool ret = fds_write_sync(map_info.id, map_info.key, length, (uint8_t *)tag_id);
    if (ret) {
        NRF_LOG_INFO("Factory slot data success.");
    } else {
        NRF_LOG_ERROR("Factory slot data error.");
    }
    return ret;
}

/** @brief Id card deposit card number before callback
 * @param slot      Card slot number
 * @param tag_type  Refined tag type
 * @return Whether the format is successful, if the formatting is successful, it will return to True, otherwise False will be returned
 */
bool lf_tag_em410x_data_factory(uint8_t slot, tag_specific_type_t tag_type) {
    static const uint8_t tag_id_base[LF_EM410X_TAG_ID_SIZE] = {0xDE, 0xAD, 0xBE, 0xEF, 0x88};
    static const uint8_t tag_id_electra[LF_EM410X_ELECTRA_TAG_ID_SIZE] = {0xDE, 0xAD, 0xBE, 0xEF, 0x88,
                                                                          0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00
                                                                         };

    switch (tag_type) {
        case TAG_TYPE_EM410X_ELECTRA:
            return lf_tag_data_factory(slot, tag_type, (uint8_t *)tag_id_electra, sizeof(tag_id_electra));
        case TAG_TYPE_EM410X:
            return lf_tag_data_factory(slot, tag_type, (uint8_t *)tag_id_base, sizeof(tag_id_base));
        default:
            return false;
    }
}

/** @brief Id card deposit card number before callback
 * @param slot      Card slot number
 * @param tag_type  Refined tag type
 * @return Whether the format is successful, if the formatting is successful, it will return to True, otherwise False will be returned
 */
bool lf_tag_hidprox_data_factory(uint8_t slot, tag_specific_type_t tag_type) {
    // default id, must to align(4), more word...
    uint8_t tag_id[13] = {0x01, 0x00, 0x00, 0x00, 0x64, 0x00, 0x00, 0x00, 0x51, 0x45, 0x00, 0x00, 0x00};
    return lf_tag_data_factory(slot, tag_type, tag_id, sizeof(tag_id));
}

/** @brief Id card deposit card number before callback
 * @param slot      Card slot number
 * @param tag_type  Refined tag type
 * @return Whether the format is successful, if the formatting is successful, it will return to True, otherwise False will be returned
 */
bool lf_tag_ioprox_data_factory(uint8_t slot, tag_specific_type_t tag_type) {
    uint8_t tag_id[16] = {
        0x01, 0xAA, 0x30, 0x39, 0x00, 0x78, 0x6A, 0xA0, 0x33, 0x09, 0xCF, 0xEF, 0x00, 0x00, 0x00, 0x00
    };
    return lf_tag_data_factory(slot, tag_type, tag_id, sizeof(tag_id));
}

/** @brief Paradox default data. */
bool lf_tag_paradox_data_factory(uint8_t slot, tag_specific_type_t tag_type) {
    static const uint8_t tag_id[LF_PARADOX_TAG_ID_SIZE] = {
        0x00, 0x00, 0x40, 0x00, 0x7A, 0xC0
    };
    return lf_tag_data_factory(slot, tag_type, (uint8_t *)tag_id, sizeof(tag_id));
}

/** @brief Id card deposit card number before callback
 * @param slot      Card slot number
 * @param tag_type  Refined tag type
 * @return Whether the format is successful, if the formatting is successful, it will return to True, otherwise False will be returned
 */
bool lf_tag_viking_data_factory(uint8_t slot, tag_specific_type_t tag_type) {
    // default id
    uint8_t tag_id[4] = {0xDE, 0xAD, 0xBE, 0xEF};
    return lf_tag_data_factory(slot, tag_type, tag_id, sizeof(tag_id));
}

int lf_tag_pac_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    return m_tag_type == TAG_TYPE_PAC ? LF_PAC_TAG_ID_SIZE : 0;
}

bool lf_tag_pac_data_factory(uint8_t slot, tag_specific_type_t tag_type) {
    // default id: 8 ASCII bytes
    uint8_t tag_id[8] = {'C', 'A', 'R', 'D', '0', '0', '0', '1'};
    return lf_tag_data_factory(slot, tag_type, tag_id, sizeof(tag_id));
}

int lf_tag_jablotron_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    return m_tag_type == TAG_TYPE_JABLOTRON ? LF_JABLOTRON_TAG_ID_SIZE : 0;
}

bool lf_tag_jablotron_data_factory(uint8_t slot, tag_specific_type_t tag_type) {
    // default id: 5 bytes (top bit must be 0)
    uint8_t tag_id[5] = {0x01, 0xB6, 0x69, 0x00, 0x00};
    return lf_tag_data_factory(slot, tag_type, tag_id, sizeof(tag_id));
}

/** @brief IDTECK data save callback. */
int lf_tag_idteck_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    return m_tag_type == TAG_TYPE_IDTECK ? LF_IDTECK_TAG_ID_SIZE : 0;
}

/** @brief IDTECK default frame: preamble "IDTK" + 32-bit placeholder card data. */
bool lf_tag_idteck_data_factory(uint8_t slot, tag_specific_type_t tag_type) {
    uint8_t tag_id[LF_IDTECK_TAG_ID_SIZE] = {
        0x49, 0x44, 0x54, 0x4B,   // "IDTK" preamble (MSB first)
        0xDE, 0xAD, 0xBE, 0xEF,   // default card data
    };
    return lf_tag_data_factory(slot, tag_type, tag_id, sizeof(tag_id));
}

/** @brief Pyramid data save callback. */
int lf_tag_pyramid_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    return m_tag_type == TAG_TYPE_FARPOINTE_PYRAMID ? LF_PYRAMID_TAG_ID_SIZE : 0;
}

/** @brief Pyramid default frame: full 128-bit on-air frame, replayed verbatim. */
bool lf_tag_pyramid_data_factory(uint8_t slot, tag_specific_type_t tag_type) {
    // A valid 26-bit Pyramid frame (preamble + Wiegand + parity + CRC-8/Maxim).
    uint8_t tag_id[LF_PYRAMID_TAG_ID_SIZE] = {
        0x00, 0x01, 0x01, 0x4A, 0x3E, 0x01, 0x01, 0x01,
        0x01, 0x01, 0x01, 0x4A, 0xE3, 0x5E, 0x7F, 0x4F,
    };
    return lf_tag_data_factory(slot, tag_type, tag_id, sizeof(tag_id));
}

// research: hw lfstate. Read-only snapshot of the LF emulation state for the lock-up hunt
// (REVIEW-lockup.md §4b). Deliberately does not call is_lf_field_exists(), which enables LPCOMP
// and samples it, changing the state being measured. Big-endian; layout in lfstate.py.
static uint16_t put_u16(uint8_t *o, uint16_t n, uint16_t v) {
    o[n] = (uint8_t)(v >> 8);
    o[n + 1] = (uint8_t)v;
    return n + 2;
}

static uint16_t put_u32(uint8_t *o, uint16_t n, uint32_t v) {
    n = put_u16(o, n, (uint16_t)(v >> 16));
    return put_u16(o, n, (uint16_t)v);
}

static uint16_t put_pin(uint8_t *o, uint16_t n, uint32_t pin) {
    uint32_t p = pin;
    NRF_GPIO_Type *reg = nrf_gpio_pin_port_decode(&p);
    n = put_u32(o, n, reg->PIN_CNF[p]);
    o[n++] = (uint8_t)((reg->OUT >> p) & 1u);
    o[n++] = (uint8_t)((reg->IN >> p) & 1u);
    return n;
}

// research: hw lfstall, a test hook for the watchdog. Puts the emulator into REVIEW-lockup.md state (a):
// 'emulating', LPCOMP off, and a looping playback that never reaches STOPPED.
bool lf_tag_em_stall(void) {
    if (m_lf_sense_state != LF_SENSE_STATE_ENABLE || m_pwm_seq == NULL) {
        return false;
    }
    CRITICAL_REGION_ENTER();
    m_lf_wd_busy = true;
    lf_pwm_stop_bounded();
    if (!m_is_lf_emulating) {
        nrfx_lpcomp_disable();
        m_is_lf_emulating = true;
        g_is_tag_emulating = true;
        TAG_FIELD_LED_ON()
    }
    d_t_play = m_lf_wd_ticks;
    nrfx_pwm_simple_playback(&m_broadcast, m_pwm_seq, 1, NRFX_PWM_FLAG_LOOP);
    m_lf_wd_busy = false;
    CRITICAL_REGION_EXIT();
    return true;
}

uint16_t lf_tag_em_settle_set(uint16_t ms) {
    if (ms != 0) {
        m_lf_settle_ms = ms > 50 ? 50 : ms;
    }
    return m_lf_settle_ms;
}

// research exp/fsk-drvtrim: hw lfdrive. mode > LF_FSK_DRIVE_MAX queries. Takes effect at the next burst
// start (PWM0 is re-created then, between bursts). Returns the requested mode; *active gets the mode PWM0
// is currently set up for.
uint8_t lf_tag_em_phase_set(uint8_t set, uint8_t us) {
    if (set) {
        m_fsk_phase_us = us;
    }
    return m_fsk_phase_us;
}

// research exp/fsk-phasecont: hw lfcont. Sets (if set) on/off and the first-burst offset (ticks, of 128 per carrier
// cycle); takes effect at the next burst start. Fills the reply (LF_TAG_EM_CONT_LEN bytes, BE).
static void lf_cont_apply(uint8_t mode, uint8_t offset) {
    m_cont_offset = offset;
    m_cont_noanchor = mode == 3;
    m_cont_period = mode == 4 ? 1u : mode == 5 ? 2u : 0u;
    m_cont_measure_lfmod = mode == 6;
    m_cont_short_measure = mode == 7;
    m_cont_idle_measure = mode == 8 || mode == 9;
    if (mode == 9 && !m_cont_auto) {
        m_cont_auto_gen++;
    }
    m_cont_auto = mode == 9;
    m_cont_phsel = mode >= 2;
    m_cont_req = mode >= 1;
}

// EXPERIMENT (lf_exp_fsk.h): bring drive, trim and mode 9 to the active slot's preset, if it or the slot changed.
// From the load callback and at a field's start (LPCOMP IRQ); takes effect at the next burst, as the commands do.
static uint8_t m_exp_slot = 0xFF, m_exp_preset = 0xFF;
static void lf_exp_fsk_sync(void) {
    const uint8_t slot = tag_emulation_get_slot();
    const uint8_t preset = lf_exp_fsk_preset(slot);
    m_cont_kept_loaded = true;  // the preset decides the mode, not the research store's kept mode
    m_watch_off = (preset & LF_EXP_FSK_NO_WATCH) != 0;
    m_fast_start = (preset & LF_EXP_FSK_FAST_START) != 0;
    m_emulate_first = (preset & LF_EXP_FSK_EMULATE_FIRST) != 0;
    m_quick = (preset & LF_EXP_FSK_MODE_MASK) == LF_EXP_FSK_SELFTRIM && (preset & LF_EXP_FSK_QUICK_LEARN) != 0;
    m_ql_recheck_on = m_quick && (preset & LF_EXP_FSK_QUICK_RECHECK) != 0;
    if (slot == m_exp_slot && preset == m_exp_preset) {
        return;
    }
    m_exp_slot = slot;
    m_exp_preset = preset;
    const uint8_t mode = preset & LF_EXP_FSK_MODE_MASK;
    m_fsk_drive_req = mode == LF_EXP_FSK_STOCK ? LF_FSK_DRIVE_LFMOD : LF_FSK_DRIVE_U1;
    // Every slot starts at the nominal rate. A self-trim slot that has learned its reader gets its own trim back
    // when the field starts (lpcomp_event_handler). Without this, a self-trim slot that hasn't learned a reader played
    // the trim of the self-trim slot before it, and its first search could lock on a false line.
    m_fsk_trim_req = 0;
    lf_cont_apply(0, 0);  // off first, so mode 9 starts over
    if (mode == LF_EXP_FSK_SELFTRIM && !m_quick) {
        lf_cont_apply(9, LF_EXP_FSK_K);  // a quick-learn slot: U1 and its own trim, no mode 9
    }
}

uint16_t lf_tag_em_cont_set(bool set, uint8_t mode, uint8_t offset, uint8_t detune_ppm, uint8_t *o) {
    if (detune_ppm != 0) {
        m_cont_detune_ppm = detune_ppm;
    }
    if (!m_cont_kept_loaded) {
        uint8_t km, kk;
        m_cont_kept_loaded = true;
        if (!set && lf_selftrim_fsk_kept_cont(&km, &kk)) {
            lf_cont_apply(km, kk);
        }
    }
    if (set) {
        lf_cont_apply(mode, offset);
        lf_selftrim_fsk_keep_cont(mode, offset);  // kept across sleep with the per-slot store
    }
    uint16_t n = 0;
    o[n++] = m_cont_req ? (m_cont_phsel ? (m_cont_noanchor ? 3u : m_cont_period == 1 ? 4u : m_cont_period == 2 ? 5u : m_cont_measure_lfmod ? 6u : m_cont_short_measure ? 7u : m_cont_auto ? 9u : m_cont_idle_measure ? 8u : 2u) : 1u) : 0u;
    o[n++] = m_cont_offset;
    o[n++] = (uint8_t)(m_cont_run | (m_cont_ready << 1) | (m_anchor_valid << 2));
    n = put_u16(o, n, d_cont_arm);
    n = put_u16(o, n, d_cont_first);
    n = put_u16(o, n, d_cont_late);
    n = put_u16(o, n, d_cont_fail);
    n = put_u32(o, n, d_cont_gap_cycles);
    n = put_u16(o, n, d_cont_anchored);
    n += lf_selftrim_fsk_phsel_status(&o[n]);
    // placed-phase telemetry (the last field): burst indices, start ticks, and the measured reader phase at each
    // start (1/128 cycle, from the field's own measurement; 0xFF none)
    n = put_u16(o, n, d_cont_burst);
    n = put_u16(o, n, d_cont_post_idx);
    o[n++] = d_cont_post_how;
    n = put_u32(o, n, d_cont_first_cc);
    n = put_u32(o, n, d_cont_post_cc);
    n = put_u32(o, n, d_cont_last_cc);
    o[n++] = lf_selftrim_fsk_phase_at(d_cont_first_cc);
    o[n++] = d_cont_post_idx == 0xFFFF ? 0xFFu : lf_selftrim_fsk_phase_at(d_cont_post_cc);
    o[n++] = lf_selftrim_fsk_phase_at(d_cont_last_cc);
    n += lf_selftrim_fsk_phavg_status(&o[n]);  // v4: the averaged reader line
    o[n++] = m_cont_detune_ppm;                  // v5
    n += lf_selftrim_fsk_auto_status(&o[n]);     // v6: mode 9's trim finding
    return n;
}

// research exp/fsk-phasecont: for lf_selftrim_fsk.c's phase measurement.
// Phase select requested and the field's measure burst due? *k = the chosen phase (1/128 cycle).
bool lf_tag_em_cont_phsel(uint8_t *k) {
    *k = m_cont_offset;
    return m_cont_req && m_cont_phsel;
}

// Restart period source for lf_selftrim_fsk.c: 0 averaged measured, 1 per-field measured, 2 grid (unused there).
// Mode 9 on? *gen counts its switch-ons (a change means: start over with a wide search).
bool lf_tag_em_cont_auto(uint16_t *gen) {
    *gen = m_cont_auto_gen;
    return m_cont_auto;
}

uint8_t lf_tag_em_cont_period(void) {
    return m_cont_period;
}

// Start the SAADC (already set up, continuous mode) with its SAMPLE task from TIMER3 COMPARE2, so the first sample's
// time is known on TIMER3. Thread context. Returns false if TIMER3 is not running or the compare was missed.
bool lf_tag_em_cont_saadc_start(uint32_t *t0) {
    if (!m_cont_run) {
        return false;
    }
    if (!m_saadc_ppi_ready) {
        if (nrfx_ppi_channel_alloc(&m_saadc_ch) != NRFX_SUCCESS) {
            return false;
        }
        m_saadc_ppi_ready = true;
    }
    NRF_PPI->CH[m_saadc_ch].EEP = (uint32_t)nrf_timer_event_address_get(CONT_TIMER, NRF_TIMER_EVENT_COMPARE2);
    NRF_PPI->CH[m_saadc_ch].TEP = (uint32_t)nrf_saadc_task_address_get(NRF_SAADC_TASK_SAMPLE);
    for (int tries = 0; tries < 4; tries++) {
        nrf_timer_event_clear(CONT_TIMER, NRF_TIMER_EVENT_COMPARE2);
        nrfx_ppi_channel_enable(m_saadc_ch);
        uint32_t cc = lf_cont_now() + 3200u;  // 200 us
        nrf_timer_cc_write(CONT_TIMER, NRF_TIMER_CC_CHANNEL2, cc);
        for (int i = 0; i < 100 && !nrf_timer_event_check(CONT_TIMER, NRF_TIMER_EVENT_COMPARE2); i++) {
            bsp_delay_us(10);
        }
        nrfx_ppi_channel_disable(m_saadc_ch);
        if (nrf_timer_event_check(CONT_TIMER, NRF_TIMER_EVENT_COMPARE2)) {
            *t0 = cc;
            return true;
        }
    }
    return false;
}

// Place the following restarts on the reader: anchor (TIMER3 tick q32 at the chosen phase), cycle (ticks q32).
void lf_tag_em_cont_anchor_set(uint64_t anchor_q32, uint64_t cycle_q32) {
    CRITICAL_REGION_ENTER();
    m_anchor_q32 = anchor_q32;
    m_cycle_q32 = cycle_q32;
    m_anchor_valid = m_cont_run && cycle_q32 != 0 && !m_cont_noanchor;  // mode 3: measure only
    CRITICAL_REGION_EXIT();
}

uint8_t lf_tag_em_drive_set(uint8_t mode, uint8_t *active) {
    if (mode <= LF_FSK_DRIVE_MAX) {
        m_fsk_drive_req = mode;
    }
    *active = m_fsk_drive_act;
    return m_fsk_drive_req;
}

// research exp/fsk-drvtrim: hw lftrim. Sets the requested trim (if set); applied (clamped to LF_FSK_TRIM_MAX_PPM of
// the frame) at the next burst start. Returns the requested trim; *applied / *frame_ticks describe the
// sequence as last prepared.
int16_t lf_tag_em_trim_set(bool set, int16_t trim, int16_t *applied, uint32_t *frame_ticks) {
    if (set) {
        m_fsk_trim_req = trim;
    }
    *applied = m_fsk_trim_act;
    *frame_ticks = m_fsk_frame_ticks;
    return m_fsk_trim_req;
}

uint16_t lf_tag_em_state_get(uint8_t *o) {
    uint16_t n = 0;
    o[n++] = 4;  // layout version
    o[n++] = (uint8_t)m_lf_sense_state;
    o[n++] = m_is_lf_emulating ? 1u : 0u;
    o[n++] = (uint8_t)((m_pwm_seq != NULL) | (m_lf_wd_busy << 1) | (m_lf_wd_created << 2));
    n = put_u16(o, n, (uint16_t)m_tag_type);

    const uint16_t counters[] = {d_irq_up, d_det, d_det_null, d_play, d_stopped, d_stopped_ign, d_chk_hi,
                                 d_chk_lo, d_lost, d_en, d_dis, d_stop_to, d_wd_fire, d_wd_pwr};
    for (uint32_t i = 0; i < sizeof(counters) / sizeof(counters[0]); i++) {
        n = put_u16(o, n, counters[i]);
    }
    n = put_u32(o, n, m_lf_wd_ticks);
    n = put_u32(o, n, d_t_play);
    n = put_u32(o, n, d_t_stop);
    n = put_u32(o, n, m_lf_wd_limit_ms);
    n = put_u32(o, n, (uint32_t)m_pwm_seq);

    NRF_PWM_Type *pwm = NRF_PWM0;
    const uint32_t pwm_regs[] = {pwm->ENABLE, pwm->SEQ[0].PTR, pwm->SEQ[0].CNT, pwm->SEQ[0].REFRESH,
                                 pwm->SEQ[0].ENDDELAY, pwm->LOOP, pwm->SHORTS, pwm->INTEN, pwm->PSEL.OUT[0],
                                 pwm->COUNTERTOP, pwm->PRESCALER, pwm->DECODER, pwm->EVENTS_SEQSTARTED[0],
                                 pwm->EVENTS_SEQEND[0], pwm->EVENTS_SEQEND[1], pwm->EVENTS_LOOPSDONE,
                                 pwm->EVENTS_STOPPED, pwm->EVENTS_PWMPERIODEND};
    for (uint32_t i = 0; i < sizeof(pwm_regs) / sizeof(pwm_regs[0]); i++) {
        n = put_u32(o, n, pwm_regs[i]);
    }
    const uint32_t comp_regs[] = {NRF_LPCOMP->ENABLE, NRF_LPCOMP->RESULT, NRF_LPCOMP->INTENSET,
                                  NRF_LPCOMP->SHORTS, NRF_LPCOMP->PSEL, NRF_LPCOMP->REFSEL, NRF_LPCOMP->HYST,
                                  NRF_LPCOMP->ANADETECT, NRF_LPCOMP->EVENTS_READY, NRF_LPCOMP->EVENTS_UP,
                                  NRF_LPCOMP->EVENTS_DOWN, NRF_LPCOMP->EVENTS_CROSS};
    for (uint32_t i = 0; i < sizeof(comp_regs) / sizeof(comp_regs[0]); i++) {
        n = put_u32(o, n, comp_regs[i]);
    }
    o[n++] = (uint8_t)NVIC_GetEnableIRQ(PWM0_IRQn);
    o[n++] = (uint8_t)NVIC_GetPendingIRQ(PWM0_IRQn);
    o[n++] = (uint8_t)NVIC_GetEnableIRQ(LPCOMP_IRQn);
    o[n++] = (uint8_t)NVIC_GetPendingIRQ(LPCOMP_IRQn);

    n = put_pin(o, n, LF_MOD);
    n = put_pin(o, n, LF_ANT_DRIVER);
    n = put_pin(o, n, LF_RSSI_PIN);
    n = put_pin(o, n, LF_OA_OUT);
    n = put_pin(o, n, READER_POWER);
    n = put_pin(o, n, LED_FIELD);
    n = put_u16(o, n, m_lf_settle_ms);
    n = put_u32(o, n, m_pwm_seq != NULL ? (uint32_t)m_pwm_seq->values.p_raw : 0);
    // v3 block (as exp/drvc-p4l2 / p4poll). This build has the p4 check schedule: no idle poll, no
    // held 'lost', so poll_det, chk_lo_held and rescue stay 0; lo_short is counted.
    n = put_u16(o, n, 0);           // poll_det
    n = put_u16(o, n, 0);           // chk_lo_held
    n = put_u16(o, n, d_lo_short);  // lo_short
    n = put_u16(o, n, 0);           // rescue
    o[n++] = LF_LONG_CHECK_EVERY;   // long_every
    o[n++] = 1;                     // lost_after
    o[n++] = 0;                     // poll
    // v4 (exp/fsk-drvtrim): drive mode and trim, requested and in force; the prepared frame
    n = put_u16(o, n, (uint16_t)((m_fsk_drive_req << 8) | m_fsk_drive_act));
    n = put_u16(o, n, (uint16_t)m_fsk_trim_req);
    n = put_u16(o, n, (uint16_t)m_fsk_trim_act);
    n = put_u32(o, n, m_fsk_frame_ticks);
    n = put_u16(o, n, m_pwm_seq != NULL ? (uint16_t)(m_pwm_seq->length / 4u) : 0);  // periods per frame
    n = put_u32(o, n, NRF_PWM0->PSEL.OUT[1]);
    n = put_u16(o, n, d_fsk_prep);
    n = put_u16(o, n, d_fsk_reinit);
    o[n++] = m_fsk_seq_dirty ? 1u : 0u;
    return n;
}

// EXPERIMENT (research/lf/emulation-ceiling E24): continuous raw capture of LF_RSSI (AIN0), to look for
// the reader's carrier ripple aliased by the SAADC. Free-running at 16 MHz / cc with the given acquisition
// time; with force_play our waveform plays meanwhile (LPCOMP off). Samples stay in RAM for read-out.
#define ALIAS_MAX 16384
static int16_t m_alias_buf[ALIAS_MAX] __attribute__((aligned(4)));  // also the self-trim capture + float work
static volatile size_t m_alias_len;
static size_t m_alias_want;
static void alias_adc_cb(nrf_saadc_value_t *v, size_t n) {
    size_t room = m_alias_want - m_alias_len;
    size_t k = n < room ? n : room;
    for (size_t i = 0; i < k; i++) {
        m_alias_buf[m_alias_len + i] = v[i];
    }
    m_alias_len += k;
}
bool lf_selftrim_fsk_busy(void);
size_t lf_tag_em_alias_capture(uint16_t cc, uint8_t acq, bool force_play, size_t want) {
    bool started = false;
    if (lf_selftrim_fsk_busy()) {
        return 0;  // research exp/fsk-selftrim: the self-trim capture owns the buffer and the LF ADC callback
    }
    m_alias_want = want < ALIAS_MAX ? want : ALIAS_MAX;
    m_alias_len = 0;
    if (force_play && !m_is_lf_emulating && m_pwm_seq != NULL) {
        nrfx_lpcomp_disable();
        nrfx_pwm_simple_playback(&m_broadcast, m_pwm_seq, 255, NRFX_PWM_FLAG_STOP);
        started = true;
        bsp_delay_ms(5);
    }
    register_lf_adc_callback_input(alias_adc_cb, NRF_SAADC_INPUT_AIN0, (nrf_saadc_acqtime_t)acq);
    nrf_saadc_continuous_mode_enable(cc);
    nrf_saadc_task_trigger(NRF_SAADC_TASK_SAMPLE);
    for (int i = 0; i < 3000 && m_alias_len < m_alias_want; i++) {
        bsp_delay_ms(1);
        bsp_wdt_feed();
    }
    nrf_saadc_continuous_mode_disable();
    unregister_lf_adc_callback();
    if (started) {
        nrfx_pwm_stop(&m_broadcast, true);
        ANT_NO_MOD();
    }
    return m_alias_len;
}
size_t lf_tag_em_alias_read(size_t offset, int16_t **out) {
    *out = &m_alias_buf[offset < ALIAS_MAX ? offset : ALIAS_MAX];
    return offset < m_alias_len ? m_alias_len - offset : 0;
}

// research exp/fsk-selftrim: accessors for lf_selftrim_fsk.c.
int16_t *lf_tag_em_alias_buffer(size_t *cap_samples) {
    *cap_samples = ALIAS_MAX;
    return m_alias_buf;
}

// ---------------------------------------------------------------- EXPERIMENT LF_EXP_FSK_QUICK_LEARN
// The pulse test's learned trim (exp/fsk-selftrim-489-pulse fd981f70, pt_*), here for self-trim slots: the field
// probe's method (exp/field-probe). With LF_MOD held on, the reader's carrier ripples LF_RSSI; at 100 kHz, carriers
// from 100 to 150 kHz alias one to one to 0..50 kHz. The line is fitted on the longest stretch with the field on, so a
// pulsing reader works as a steady one. Frequency only: it finds no phase. Kept per slot in noinit RAM, through sleep,
// until 3120 or 3130 clears it; in ppm, so the slot's card type and bit timing can change.
#define QL_MAGIC (0x514C5432u)
#define QL_SLOTS (8)
#define QL_N (4096)            // 41 ms, inside a 50 ms pulse
#define QL_CC (160)            // 16 MHz / 160 = 100 kHz
#define QL_FS (100000.0f)
#define QL_BLOCK (64)          // the on-off blocks: 0.64 ms, 16 periods of the carrier's alias
#define QL_MIN_N (2000)        // 20 ms of field, at least
#define QL_MIN_SNR (20.0f)
#define QL_AGREE_PPM10 (114)   // 11.4 ppm, AGREE_PPM in lf_selftrim_fsk.c
#define QL_FIELD_MIN (200)     // ADC counts: a field's level at least this
#define QL_TRIES (4)           // results in one field before it plays on a guess (~0.2 s)
#define QL_RECHECK_PPM10 (500) // 50 ppm: the recheck's margin (results repeat to ~2 ppm; one site's readers ~4 apart)
#define QL_WORK (0)            // m_alias_buf layout: FFT work (4096 floats), the capture, the stretch fitted
#define QL_CAP (8192)
#define QL_SEG (12288)

typedef struct {
    int32_t ppm10;          // the reader vs 125 kHz on our crystal, x10, if learned
    int32_t last_ppm10;     // the last result, waiting for one that agrees
    int16_t last_snr10;
    uint16_t measures;      // results with a line
    uint16_t fails;         // measurements with no line (field too short or too weak)
    uint16_t lost;          // fields that went while measured
    uint16_t guesses;       // fields played on a guess (no two results agreed)
    uint16_t re_same;       // rechecks that matched the learned reader
    uint16_t re_new;        // rechecks that found another reader
    uint16_t re_noline;     // rechecks with no line (played at the learned trim)
    uint8_t learned;
    uint8_t have_last;
} ql_slot_t;

static __attribute__((section(".noinit_quicktrim"))) struct {
    uint32_t magic;
    ql_slot_t s[QL_SLOTS];
} m_ql;

static volatile uint32_t m_ql_len;
static uint8_t m_ql_tries;  // results this field
static bool m_ql_agreed;    // two results agreed this field

static void ql_init(void) {
    if (m_ql.magic != QL_MAGIC) {
        memset(&m_ql, 0, sizeof(m_ql));
        m_ql.magic = QL_MAGIC;
    }
}

static ql_slot_t *ql_slot(void) {
    ql_init();
    const uint8_t slot = tag_emulation_get_slot();
    return &m_ql.s[slot < QL_SLOTS ? slot : 0];
}

static bool m_ql_use_last;  // the recheck found another reader: its result is the best guess, not the learned trim

// At a field's start (LPCOMP IRQ), before ql_needs_measure() or a recheck.
static void ql_field_start(void) {
    m_ql_tries = 0;
    m_ql_agreed = false;
    m_ql_use_last = false;
}

static bool ql_learned(void) {
    return ql_slot()->learned != 0;
}

// At a field's start (LPCOMP IRQ). again: the slot's last field was held 2 s or more, so this one learns afresh.
static bool ql_needs_measure(bool again) {
    ql_slot_t *e = ql_slot();
    if (again) {
        e->have_last = 0;  // a new pair; the trim learned before stays the guess
    }
    return again || !e->learned;
}

// The trim (ticks per frame) for the slot's learned or best-guess ppm: lf_selftrim_fsk.c's ppm_trim.
static int16_t ql_trim(void) {
    const ql_slot_t *e = ql_slot();
    const int32_t ppm10 = (m_ql_use_last && e->have_last) ? e->last_ppm10
                          : e->learned                     ? e->ppm10
                          : e->have_last                   ? e->last_ppm10
                                                           : 0;
    if (ppm10 == 0) {
        return 0;
    }
    if (m_fsk_frame_ticks == 0) {
        lf_fsk_sync();  // the frame's length (PWM0 is stopped: a field's start)
    }
    const double n = (double)m_fsk_frame_ticks + m_fsk_trim_act;
    if (n <= 0) {
        return 0;
    }
    return (int16_t)lround(n * (1.0 - 1.0 / (1.0 + (double)ppm10 * 1e-7)));
}

static void ql_adc_cb(nrf_saadc_value_t *v, size_t n) {
    const uint32_t room = QL_N - m_ql_len;
    const uint32_t k = n < room ? n : room;
    memcpy(m_alias_buf + QL_CAP + m_ql_len, v, k * sizeof(int16_t));
    m_ql_len += k;
}

// The longest stretch of x with the field on: block means at least half the highest, less an edge block where the
// stretch meets the field off.
static void ql_longest_on(const int16_t *x, uint32_t n, uint32_t *at, uint32_t *len) {
    int32_t m[QL_N / QL_BLOCK];
    const uint32_t nb = n / QL_BLOCK;
    int32_t top = 0;
    for (uint32_t b = 0; b < nb; b++) {
        int32_t sum = 0;
        for (uint32_t i = 0; i < QL_BLOCK; i++) {
            sum += x[b * QL_BLOCK + i];
        }
        m[b] = sum / QL_BLOCK;
        if (m[b] > top) top = m[b];
    }
    *at = 0;
    *len = 0;
    if (top < QL_FIELD_MIN) {
        return;
    }
    uint32_t start = 0;
    bool in = false;
    for (uint32_t b = 0; b <= nb; b++) {
        const bool on = b < nb && 2 * m[b] >= top;
        if (on && !in) {
            in = true;
            start = b;
        } else if (!on && in) {
            in = false;
            const uint32_t a = start + (start > 0 ? 1 : 0), e = b - (b < nb ? 1 : 0);
            if (e > a && (e - a) * QL_BLOCK > *len) {
                *at = a * QL_BLOCK;
                *len = (e - a) * QL_BLOCK;
            }
        }
    }
}

// One measurement, in the main loop (~45 ms). False if there was no line to fit.
static bool ql_measure(int32_t *ppm10, int16_t *snr10) {
    if (lf_adc_claimed()) {
        return false;  // the SAADC is someone else's (nothing else should hold it in this field)
    }
    nrf_gpio_pin_set(LF_MOD);  // a constant load
    bsp_delay_ms(1);
    m_ql_len = 0;
    register_lf_adc_callback_input(ql_adc_cb, NRF_SAADC_INPUT_AIN0, NRF_SAADC_ACQTIME_5US);
    nrf_saadc_continuous_mode_enable(QL_CC);
    nrf_saadc_task_trigger(NRF_SAADC_TASK_SAMPLE);
    for (uint32_t ms = 0; ms < 60 && m_ql_len < QL_N; ms++) {
        bsp_delay_ms(1);
        bsp_wdt_feed();
    }
    nrf_saadc_continuous_mode_disable();
    unregister_lf_adc_callback();
    ANT_NO_MOD();
    if (m_ql_len < QL_N) {
        return false;
    }
    uint32_t at, n;
    ql_longest_on(m_alias_buf + QL_CAP, QL_N, &at, &n);
    if (n < QL_MIN_N) {
        return false;
    }
    memcpy(m_alias_buf + QL_SEG, m_alias_buf + QL_CAP + at, n * sizeof(int16_t));
    float snr;
    const float a = fp_line(m_alias_buf + QL_SEG, n, QL_N, QL_FS, 2000.0f, NULL, 0, 0.0f,
                            (float *)(m_alias_buf + QL_WORK), &snr);
    if (a <= 0.0f || snr < QL_MIN_SNR) {
        return false;
    }
    *ppm10 = (int32_t)lround(((100000.0 + a) / 125000.0 - 1.0) * 1e7);
    *snr10 = (int16_t)lrintf(snr * 10.0f);
    return true;
}

static bool ql_field_present(void) {
    if (!NRF_LPCOMP->ENABLE) {
        nrfx_lpcomp_enable();
        bsp_delay_us(200);  // LPCOMP's start-up
    }
    nrf_lpcomp_task_trigger(NRF_LPCOMP_TASK_SAMPLE);
    return nrf_lpcomp_result_get() == 1;
}

void lf_tag_em_quick_process(void) {
    if (!m_ql_pending) {
        return;
    }
    m_ql_pending = false;
    if (m_lf_sense_state != LF_SENSE_STATE_ENABLE || !m_ql_measuring) {
        m_ql_measuring = false;
        return;
    }
    ql_slot_t *e = ql_slot();
    int32_t ppm10;
    int16_t snr10;
    const bool recheck = m_ql_recheck;
    m_ql_recheck = false;
    if (ql_measure(&ppm10, &snr10)) {
        if (e->measures < 0xFFFF) e->measures++;
        fl_result(ppm10);
        if (recheck && e->learned && abs(ppm10 - e->ppm10) <= QL_RECHECK_PPM10) {
            if (e->re_same < 0xFFFF) e->re_same++;
            fl_flag(FL_RECHECK_SAME);
            m_ql_agreed = true;  // the learned reader: play at its trim
        } else {
            if (recheck) {
                if (e->re_new < 0xFFFF) e->re_new++;
                fl_flag(FL_NEW_READER);
                m_ql_use_last = true;  // a pair starts with this result; the old trim is no longer the guess
            } else if (e->have_last && abs(ppm10 - e->last_ppm10) <= QL_AGREE_PPM10) {
                e->ppm10 = (ppm10 + e->last_ppm10) / 2;
                e->learned = 1;
                m_ql_agreed = true;
                m_ql_use_last = false;
                fl_flag(FL_LEARNED);
            }
            e->last_ppm10 = ppm10;
            e->last_snr10 = snr10;
            e->have_last = 1;
        }
    } else {
        if (e->fails < 0xFFFF) e->fails++;
        if (recheck) {
            if (e->re_noline < 0xFFFF) e->re_noline++;
            m_ql_agreed = true;  // no line: the learned trim, as without the recheck
        }
    }
    m_ql_tries++;
    if (!ql_field_present()) {
        if (e->lost < 0xFFFF) e->lost++;
        m_ql_measuring = false;
        m_fl_pause = FL_END_MEASURING;
        lf_field_lost();
        return;
    }
    if (!m_ql_agreed && m_ql_tries < QL_TRIES) {
        m_ql_pending = true;  // a field that stays on: measure again now
        return;
    }
    if (!m_ql_agreed) {
        if (e->guesses < 0xFFFF) e->guesses++;
        fl_flag(FL_GUESS);
    }
    nrfx_lpcomp_disable();  // as at a field's start: the field checks are the PWM handler's and the watch's
    m_fsk_trim_req = ql_trim();
    m_lf_bursts = 0;
    m_trim_only_t0 = app_timer_cnt_get();  // the hold rule counts the play, not the measurement
    m_ql_measuring = false;
    d_t_play = m_lf_wd_ticks;
    lf_playback();
}


// ---- the field records (fl_*)
#define FL_N (8)
#define FL_MAGIC (0x464C5231u)
typedef struct {
    uint8_t slot;
    uint8_t flags;     // FL_*
    int32_t ppm10;     // quick learn's last result in the field, 0 none
    uint16_t ms;       // field start to its end (saturates)
    uint16_t windows;  // field watch windows complete
    uint16_t sure;     // ... that reached LF_WATCH_PRESENT
    uint16_t empty;    // ... below LF_WATCH_ABSENT
    uint16_t lo, hi;   // the lowest and highest window maximum
    uint8_t end;       // FL_END_*
    uint8_t results;   // quick learn's results with a line in the field
} fl_t;
static __attribute__((section(".noinit_fieldrec"))) struct {
    uint32_t magic;
    uint32_t total;  // records written since the clear
    fl_t r[FL_N];
} m_fl;
static fl_t *m_fl_cur = NULL;
static uint32_t m_fl_t0;

static void fl_init(void) {
    if (m_fl.magic != FL_MAGIC) {
        memset(&m_fl, 0, sizeof(m_fl));
        m_fl.magic = FL_MAGIC;
    }
}

static void fl_open(uint8_t flags) {
    fl_init();
    fl_t *r = &m_fl.r[m_fl.total % FL_N];
    memset(r, 0, sizeof(*r));
    r->slot = tag_emulation_get_slot();
    r->flags = flags;
    r->lo = 0xFFFF;
    m_fl.total++;
    m_fl_t0 = app_timer_cnt_get();
    m_fl_pause = FL_END_OTHER;
    m_fl_cur = r;
}

static void fl_flag(uint8_t flags) {
    if (m_fl_cur != NULL) m_fl_cur->flags |= flags;
}

static void fl_result(int32_t ppm10) {
    if (m_fl_cur != NULL) {
        m_fl_cur->ppm10 = ppm10;
        if (m_fl_cur->results < 0xFF) m_fl_cur->results++;
    }
}

static void fl_window(int32_t max) {
    fl_t *r = m_fl_cur;
    if (r == NULL || max < 0) {
        return;
    }
    const uint16_t m = (uint16_t)(max > 0xFFFF ? 0xFFFF : max);
    if (r->windows < 0xFFFF) r->windows++;
    if (max >= LF_WATCH_PRESENT && r->sure < 0xFFFF) r->sure++;
    if (max < LF_WATCH_ABSENT && r->empty < 0xFFFF) r->empty++;
    if (m < r->lo) r->lo = m;
    if (m > r->hi) r->hi = m;
}

static void fl_close(void) {
    fl_t *r = m_fl_cur;
    if (r == NULL) {
        return;
    }
    m_fl_cur = NULL;
    const uint32_t ms = app_timer_cnt_diff_compute(app_timer_cnt_get(), m_fl_t0) * 1000u / APP_TIMER_CLOCK_FREQ;
    r->ms = (uint16_t)(ms > 0xFFFF ? 0xFFFF : ms);
    r->end = m_fl_pause;
    if (r->lo == 0xFFFF) r->lo = 0;
}

void lf_tag_em_quick_clear(void) {
    memset(&m_ql, 0, sizeof(m_ql));
    m_ql.magic = QL_MAGIC;
    m_fl_cur = NULL;
    memset(&m_fl, 0, sizeof(m_fl));
    m_fl.magic = FL_MAGIC;
}

// Command 3130. Request: none, or 0xC1 to clear (with the field records). Reply (big-endian): version u8 (2), active
// slot u8, then per slot (8 x 27 bytes): preset u8, learned u8, have_last u8, learned ppm x10 s32, last ppm x10 s32,
// last SNR x10 s16, measures u16, fails u16, fields lost while measured u16, fields played on a guess u16, rechecks
// that matched u16, rechecks that found another reader u16, rechecks with no line u16; then field records written
// since the clear u32, and FL_N records of 20 bytes, oldest first: slot u8, flags u8 (FL_*), last result ppm x10 s32,
// ms u16, windows u16, sure u16, empty u16, lowest window max u16, highest u16, end u8 (FL_END_*), results u8.
// ppm: the reader against 125 kHz on this CU's crystal.
uint16_t lf_tag_em_quick_status(const uint8_t *req, uint16_t len, uint8_t *o) {
    ql_init();
    fl_init();
    if (len == 1 && req[0] == 0xC1) {
        lf_tag_em_quick_clear();
    }
    uint16_t n = 0;
    o[n++] = 2;
    o[n++] = tag_emulation_get_slot();
    for (uint8_t i = 0; i < QL_SLOTS; i++) {
        const ql_slot_t *e = &m_ql.s[i];
        o[n++] = lf_exp_fsk_preset(i);
        o[n++] = e->learned;
        o[n++] = e->have_last;
        n = put_u32(o, n, (uint32_t)e->ppm10);
        n = put_u32(o, n, (uint32_t)e->last_ppm10);
        n = put_u16(o, n, (uint16_t)e->last_snr10);
        n = put_u16(o, n, e->measures);
        n = put_u16(o, n, e->fails);
        n = put_u16(o, n, e->lost);
        n = put_u16(o, n, e->guesses);
        n = put_u16(o, n, e->re_same);
        n = put_u16(o, n, e->re_new);
        n = put_u16(o, n, e->re_noline);
    }
    n = put_u32(o, n, m_fl.total);
    for (uint32_t k = 0; k < FL_N; k++) {
        const uint32_t idx = m_fl.total < FL_N ? k : (m_fl.total + k) % FL_N;
        const fl_t *r = &m_fl.r[idx];
        if (k >= m_fl.total) {
            memset(&o[n], 0, 20);
            n += 20;
            continue;
        }
        o[n++] = r->slot;
        o[n++] = r->flags;
        n = put_u32(o, n, (uint32_t)r->ppm10);
        n = put_u16(o, n, r->ms);
        n = put_u16(o, n, r->windows);
        n = put_u16(o, n, r->sure);
        n = put_u16(o, n, r->empty);
        n = put_u16(o, n, r->lo);
        n = put_u16(o, n, r->hi);
        o[n++] = r->end;
        o[n++] = r->results;
    }
    return n;
}

void lf_tag_em_fsk_info(lf_tag_em_fsk_info_t *i) {
    i->emulating = m_is_lf_emulating;
    i->fsk = IS_FSK_EMU_TYPE(m_tag_type) && m_pwm_seq != NULL;
    i->frame_ticks = m_fsk_frame_ticks;
    i->trim_req = m_fsk_trim_req;
    i->trim_act = m_fsk_trim_act;
    i->drive_act = m_fsk_drive_act;
    i->det = d_det;
    i->loads = m_fsk_loads;
    i->measure_bursts = d_fsk_measure_bursts;
    i->trim_only = m_trim_only;
}

// exp/fsk-selftrim-wide: the measure detune for the following measure bursts: the usual -m_cont_detune_ppm, or (alt)
// +LF_CONT_ALT_DETUNE_PPM, so a second capture's idle tone runs at a different rate (the wide search keeps the lines
// that stay put: the reader's). Kept across fields until cleared: a short field (a PM3's reads) gives one capture.
#define LF_CONT_ALT_DETUNE_PPM 3760u  // 4000 ppm from -240: our tone's h1 moves 62 Hz (13 bins of the 200 ms capture;
                                      // at 2000 ppm, 31 Hz, its skirt survived the minimum once)
void lf_tag_em_fsk_measure_alt(bool alt) {
    m_fsk_measure_alt = alt;
    if (m_cont_measure_lfmod) {
        return;
    }
    const uint64_t ppm = alt ? LF_CONT_ALT_DETUNE_PPM : m_cont_detune_ppm;
    const int16_t ticks = (int16_t)(((uint64_t)m_fsk_frame_ticks * ppm + 500000u) / 1000000u);
    m_fsk_measure_detune = alt ? ticks : (int16_t)-ticks;
}

void lf_tag_em_fsk_measure(bool on, uint8_t drive) {
    if (drive <= LF_FSK_DRIVE_MAX) {
        m_fsk_measure_drive = drive;
    }
    if (on && !m_fsk_measure_on) {
        m_fsk_measure_playing = false;
    }
    m_fsk_measure_on = on;
    if (!on) {
        m_fsk_measure_playing = false;
    }
}

bool lf_tag_em_fsk_measure_playing(void) {
    return m_fsk_measure_playing;
}
