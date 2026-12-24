#include "lf_tag_em.h"

#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "app_timer.h"
#include "app_util_platform.h"
#include "ble_main.h"
#include "bsp_delay.h"
#include "bsp_wdt.h"
#include "fds_util.h"
#include "lf_selftrim.h"
#include "selftrim.h"
#include "nrf_clock.h"
#include "interactive/lf_ia.h"
#include "interactive/lf_ia_hitag2.h"
#include "interactive/lf_ia_test_module.h"
#include "fsktrim.h"
#include "lf_fsk_preset.h"
#include "line_fit.h"
#include "settings.h"
#include "nrf_gpio.h"
#include "nrf_sdh.h"
#include "nrf_soc.h"
#include "nrf_timer.h"
#include "nrfx_lpcomp.h"
#include "nrfx_ppi.h"
#include "nrfx_pwm.h"
#include "nrfx_saadc.h"
#include "protocols/em410x.h"
#include "protocols/hidprox.h"
#include "protocols/idteck.h"
#include "protocols/indala.h"
#include "protocols/ioprox.h"
#include "protocols/jablotron.h"
#include "protocols/pac.h"
#include "protocols/pyramid.h"
#include "protocols/viking.h"
#include "rfid_main.h"
#include "syssleep.h"
#include "tag_emulation.h"
#include "tag_persistence.h"

#define NRF_LOG_MODULE_NAME tag_em410x
#include "nrf_log.h"
#include "nrf_log_ctrl.h"
#include "nrf_log_default_backends.h"
NRF_LOG_MODULE_REGISTER();

#define ANT_NO_MOD() nrf_gpio_pin_clear(LF_MOD)

// Whether the USB light effect is allowed to enable
extern bool g_usb_led_marquee_enable;
extern bool g_is_static_wake;

// Whether it is currently in the low -frequency card number of broadcasting
static volatile bool m_is_lf_emulating = false;
// An LF field has started emulation since the app booted up
static volatile bool m_lf_field_seen = false;
// Cache tag type
static tag_specific_type_t m_tag_type = TAG_TYPE_UNDEFINED;

// The interactive engine, instead of the broadcast, owns the PWM while sense is enabled.
static bool m_ia_active = false;

// The pwm to broadcast modulated card id
const nrfx_pwm_t m_broadcast = NRFX_PWM_INSTANCE(0);
const nrf_pwm_sequence_t *m_pwm_seq = NULL;
// The PWM base clock currently in use
static nrf_pwm_clk_t m_pwm_clk = NRF_PWM_CLK_125kHz;

// HID Prox and ioProx play at a 16 MHz base (128 ticks per carrier cycle), so the subcarrier can be trimmed by single
// ticks to the reader's carrier, on the pin their slot's preset picks (lf_fsk_preset.h). The trim is applied to the
// sequence only while the PWM is stopped: at pwm_init() and before each lf_play().
#define IS_FSK_EMU_TYPE(t) ((t) == TAG_TYPE_HID_PROX || (t) == TAG_TYPE_IOPROX)
#define LF_FSK_DRIVE_LFMOD (0u)
#define LF_FSK_DRIVE_U1 (1u)  // LF_ANT_DRIVER
static uint8_t m_fsk_preset = LF_FSK_STOCK;  // the active slot's, read when its data loaded
static uint8_t m_fsk_drive = LF_FSK_DRIVE_LFMOD;      // the pin pwm_init() gave PWM0
static int16_t m_fsk_trim_req = 0;                    // the trim wanted, in ticks per frame (> 0: faster)
static int16_t m_fsk_trim_built = 0;                  // the trim the sequence was last prepared for
static int16_t m_fsk_trim_act = 0;                    // the trim in the sequence, after the clamp
static bool m_fsk_seq_dirty = true;                   // a modulator wrote the sequence again
static uint32_t m_fsk_frame_ticks = 0;                // the prepared frame's length

static inline bool fsk_loaded(void) {
    return IS_FSK_EMU_TYPE(m_tag_type);
}

static inline bool fsk_flag(uint8_t flag) {
    return fsk_loaded() && (m_fsk_preset & flag) != 0;
}

// Test only, for one printer reader: LF_FSK_EMULATE_FIRST picks a second way to play U1. With auto, U1's phase offset
// alternates (u1_offset()). With quick learn, U1 plays without a break and at no chosen phase (fsk_u1_loop()).
static inline bool fsk_test_play(void) {
    return fsk_flag(LF_FSK_EMULATE_FIRST);
}

static inline bool fsk_quick(void) {
    return fsk_loaded() && (m_fsk_preset & LF_FSK_MODE_MASK) >= LF_FSK_QUICK;  // quick learn, or auto
}

// The preset asks for the U1 drive. The Lite has no U1 (no LF_ANT_DRIVER), so there every preset drives LF_MOD; trim
// and quick learn still apply.
static inline bool fsk_wants_u1(void) {
#if defined(PROJECT_CHAMELEON_ULTRA)
    return fsk_loaded() && (m_fsk_preset & LF_FSK_MODE_MASK) != LF_FSK_STOCK;
#else
    return false;
#endif
}

static inline bool fsk_on_u1(void) {
    return fsk_loaded() && m_fsk_drive == LF_FSK_DRIVE_U1;
}

// Test only: a quick-learn slot with fsk_test_play() plays U1 as one unbroken loop. The watch can't see a reader leave
// under U1, so the loop stops for a field check every LF_LOOP_CHECK_MS.
#define LF_LOOP_CHECK_MS 2000
static inline bool fsk_u1_loop(void) {
    return fsk_on_u1() && fsk_test_play() && (m_fsk_preset & LF_FSK_MODE_MASK) == LF_FSK_QUICK;
}

// The U1 drive's own signal charges the field line to the top with or without a reader, so the field watch can't see a
// reader leave. A field played on U1 plays in bursts of LF_U1_BURST_FRAMES frames instead, with a field check after
// each burst. The check first empties the detector: LF_MOD on for LF_U1_DUMP_US discharges LF_RSSI through its load.
// LF_U1_RISE_US after LF_MOD's release, a reader's field has charged the line again, and without one it stays near
// zero. Waiting for U1's residual to decay instead would make each gap many times as long. The next burst starts in
// phase with the last (u1_restart()).
// LF_U1_BURST_FRAMES must stay at 2 or more. A reader that checks a frame by the next frame's preamble needs two frames
// with no gap between them.
#define LF_SETTLE_MS 2
#define LF_U1_BURST_FRAMES 4  // must be even, and divide auto's turns (AUTO_SWAP_FRAMES)
#define LF_U1_DUMP_US 500
#define LF_U1_RISE_US 200
// LF_FSK_FAST_START: a T5577 starts its frame about 2.2 ms after the field comes on, and a reader that listens from
// soon after field-on can miss a frame that starts earlier. The Chameleon sees the field about 0.1 ms after it comes on.
#define LF_START_DELAY_US 2100

static void fsk_prepare_seq(void) {
    if (m_pwm_seq == NULL) {
        return;
    }
    m_fsk_trim_act = (int16_t)lf_fsk_prepare((nrf_pwm_values_wave_form_t *)m_pwm_seq->values.p_wave_form,
                                             m_pwm_seq->length / 4u, m_fsk_trim_req, &m_fsk_frame_ticks);
    m_fsk_trim_built = m_fsk_trim_req;
    m_fsk_seq_dirty = false;
}

// Only while PWM0 is stopped
static void fsk_sync(void) {
    if (fsk_loaded() && (m_fsk_seq_dirty || m_fsk_trim_req != m_fsk_trim_built)) {
        fsk_prepare_seq();
    }
}

// Moves PWM0's output to the drive's pin, within a field. Only while PWM0 is stopped. The pin it leaves is held low.
static void fsk_drive_set(uint8_t drive) {
#if defined(PROJECT_CHAMELEON_ULTRA)
    if (drive == m_fsk_drive) {
        return;
    }
    const uint32_t pin = drive == LF_FSK_DRIVE_U1 ? LF_ANT_DRIVER : LF_MOD;
    const uint32_t old = drive == LF_FSK_DRIVE_U1 ? LF_MOD : LF_ANT_DRIVER;
    uint32_t pins[NRF_PWM_CHANNEL_COUNT] = {pin, NRF_PWM_PIN_NOT_CONNECTED, NRF_PWM_PIN_NOT_CONNECTED,
                                            NRF_PWM_PIN_NOT_CONNECTED};
    nrf_gpio_pin_clear(pin);
    nrf_gpio_cfg_output(pin);
    nrf_pwm_disable(m_broadcast.p_registers);
    nrf_pwm_pins_set(m_broadcast.p_registers, pins);
    nrf_pwm_enable(m_broadcast.p_registers);
    nrf_gpio_pin_clear(old);
    m_fsk_drive = drive;
#else
    (void)drive;
#endif
}

// The field records (fl_*, below): what ended a field
#define FL_END_OTHER 0      // a burst's field check (every U1 field ends here), or not known
#define FL_END_ABSENT 1     // the watch saw no field for LF_WATCH_ABSENT_WINDOWS windows, and the check agreed
#define FL_END_NOT_SURE 2   // no sure window for LF_WATCH_RECHECK_MS
#define FL_END_BACKSTOP 3   // LF_WATCH_BACKSTOP_MS
#define FL_END_LOOP 6       // test only: fsk_u1_loop()'s LF_LOOP_CHECK_MS
#define FL_END_MEASURING 5  // the field went while quick learn measured
#define FL_END_PULSE_SKIP 0x40  // with the above: the field skipped the recheck, as a pulsed reader's
static uint8_t m_fl_pause = FL_END_OTHER;  // why the watch last paused the play
static void fl_open(void);
static void fl_window(int32_t max);
static void fl_close(void);

// Quick learn (below). A field plays from its start, and quick learn measures the reader in a pause in the play: the
// main loop asks for the pause (m_ql_hold), pwm_handler() stops the play at its next field check, and
// lf_tag_em_quick_process() measures, plays on, then fits the measurement.
#define QL_HOLD_NONE 0
#define QL_HOLD_MEASURE 1  // asked: at the next field check, stop the play and leave the field to the main loop
#define QL_HOLD_HELD 2     // the play is stopped, the field was there, and the main loop measures
#define QL_HOLD_APPLY 3    // asked: at the next field check, play on at m_ql_next_trim on m_ql_next_drive
// The frames a field plays before its first measurement pauses it. A HID Prox reader that checks a frame by the next
// frame's preamble needs two, and a reader may start listening a while after its field comes on: a Proxmark 3's
// `lf read` samples from 50 ms, and a pause after two frames cut its reads. Between two measurements in a field, and
// in a field that follows a field of the same slot within QL_PULSE_GAP_MS which ended with a measurement still due, the
// field plays QL_PLAY_SHORT_FRAMES. A reader whose fields end before four frames and a capture is then still measured.
#define QL_PLAY_MIN_FRAMES (4)
#define QL_PLAY_SHORT_FRAMES (2)

static volatile bool m_ql_pending = false;  // this field needs a measurement
static volatile uint8_t m_ql_hold = QL_HOLD_NONE;
static volatile uint32_t m_ql_field_seq = 0;  // counts fields, so the main loop can tell its field has ended
static int16_t m_ql_next_trim;
static uint8_t m_ql_next_drive;
static uint32_t m_ql_resume_t;  // app timer ticks: when the play last started or restarted
static uint8_t m_ql_frames;     // U1: frames played since then, counted at each burst's end
static uint8_t m_ql_min_frames = QL_PLAY_MIN_FRAMES;  // the frames before this field's next pause
static bool m_ql_due;           // this field has had no measurement it asked for
static bool ql_field_start(void);
static bool ql_slot_learned(void);
static void ql_field_end(void);
static void ql_apply(void);

// The field check in pwm_handler() pauses the signal for about 2 ms and restarts the frame. A reader can decode the
// pause as extra bits. While the field watch below is trusted, the emulator plays without a break and pauses only to
// confirm that the field has gone. Otherwise it plays bursts of about 500 ms and checks the field between them.
#define LF_TAG_BURST_TARGET_MS 500
#define LF_TAG_BURST_MIN_FRAMES 2
#define LF_TAG_BURST_MAX_FRAMES 255
static uint16_t m_frames_per_burst = LF_TAG_BURST_MIN_FRAMES;

// A T5577 starts its first PSK1 frame about 8 bits after the field comes on.
#define LF_TAG_PSK1_POWERUP_US (8 * 256)  // 8 bits at RF/32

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

static void watch_put_saadc(void);
static void watch_stop(void) {
    if (!m_watch.on) {
        return;
    }
    m_watch.on = false;
    app_timer_stop(m_watch_timer);
    watch_put_saadc();
}

// Puts the SAADC back as watch_take_saadc() found it
static void watch_put_saadc(void) {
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

// Keeps the SAADC's settings for watch_put_saadc() to put back, and sets it up for the watch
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

// True if something else has set up the SAADC since the watch took it: the battery meter's nrfx_saadc_init(), when
// emulation starts before Bluetooth (a field at boot), takes every END event and reads the battery on channel 0.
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
    const bool not_sure = m_watch.since_sure_ms >= LF_WATCH_RECHECK_MS;
    const bool backstop = m_watch.since_check_ms >= LF_WATCH_BACKSTOP_MS;
    const bool loop = fsk_u1_loop() && m_watch.since_check_ms >= LF_LOOP_CHECK_MS;
    if (absent || not_sure || backstop || loop) {
        // Pause to confirm: pwm_handler() checks the field once the PWM has stopped
        m_fl_pause = absent ? FL_END_ABSENT : not_sure ? FL_END_NOT_SURE : backstop ? FL_END_BACKSTOP : FL_END_LOOP;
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

// The PSK1 self-trim measures through the nrfx SAADC driver, which the watch can't share: with it on, a PSK1 slot plays
// in bursts with a field check after each, as it did before the watch.
static bool selftrim_wants_adc(void) {
    return IS_PSK1_TYPE(m_tag_type) && settings_get_lf_selftrim();
}

// U1's strength depends on its phase against the reader's carrier: a burst at the wrong phase works against the reader's
// field and plays weak. So each burst starts at a chosen phase (m_u1_phase, below). If a capture finds no crest, a burst
// starts a whole number of the reader's carrier periods after the last one ended, where the waveform would have been
// had it played on. TIMER1 counts at 16 MHz from the same clock as the PWM. PPI captures the count when a burst stops
// (U1_CC_STOP) and starts the next burst when the count reaches U1_CC_START. The busy-waits in pwm_handler() and any
// interrupt during them then don't move the start.
// TIMER1 has the four compare channels U1_CC_* need. Keep U1 off TIMER3: the interactive LF engine and the LF reader's
// phase timer use it in builds that carry them, and u1_timer_stop() stops the timer at every field's end.
#define U1_TIMER NRF_TIMER1
#define U1_CC_START NRF_TIMER_CC_CHANNEL0
#define U1_CC_STOP NRF_TIMER_CC_CHANNEL1
#define U1_CC_NOW NRF_TIMER_CC_CHANNEL2
#define U1_CC_SAMPLE NRF_TIMER_CC_CHANNEL3  // the SAADC's capture starts here (u1_capture_into(), ql_capture())
// u1_restart() picks the first start at least this far ahead of the count it reads, so it can arm the start in time
#define U1_ARM_TICKS (2u * LF_FSK_TICKS_PER_CYCLE)
// The same for a field's first burst from a crest. Its double arithmetic runs in software (the FPU is single precision)
// and takes longer than U1_ARM_TICKS. A later burst's start is worked out during the wait before the field check
// (u1_plan()), so only arming is left after it.
#define U1_CREST_ARM_TICKS (8u * LF_FSK_TICKS_PER_CYCLE)
// The field check after the wait: is_lf_field_exists()'s 30 us and the PWM handler's own time
#define U1_CHECK_US 40u
// The PPI start and the STOPPED capture lag the waveform by a fixed count. A measured lag outside this isn't used.
#define U1_LAG_MAX 1023
static struct {
    bool ready;               // the PPI channels are allocated and assigned
    bool running;             // the count runs, from this field's start
    nrf_ppi_channel_t stop;   // PWM0 STOPPED -> capture U1_CC_STOP
    nrf_ppi_channel_t start;  // compare U1_CC_START -> PWM0 SEQSTART[0]
    nrf_ppi_channel_t sample; // compare U1_CC_SAMPLE -> SAADC SAMPLE
    bool armed;               // the start channel is on, and the next burst starts or started at start_cc
    uint32_t t_on;            // the count when the field started
    bool plan_ok;             // u1_plan() has the next burst's start
    double plan_slot;         // ... at this count, or a whole number of plan_period later
    double plan_period;
    uint32_t plan_periods;    // ... that many of the reader's carrier periods after the last burst's end
    bool plan_phased;         // ... from a crest
    bool locked;              // the bursts since the field's first play at a crest's phase
    int32_t plan_shift16;     // ... which asked for this move against the last burst's phase, in sixteenths of a tick
    uint32_t walk;            // test only: m_u1_test.step times the bursts restarted in this field
    uint32_t start_cc;        // the count that starts that burst
    uint32_t burst_ticks;     // the length of that burst
    int32_t lag;              // the count from U1_CC_START to the burst's start, plus from its end to U1_CC_STOP
} m_u1;
// Where each burst starts against the reader's carrier. With LF_MOD on and U1 off, the carrier leaves a ripple on
// LF_RSSI. u1_capture_into() samples it from the count, and u1_crest() places a crest of the carrier on the count from
// it, at the frequency the slot plays. A field's first burst starts LF_U1_PHASE_OFFSET ticks after a crest found at its
// start. Each later burst starts the same way from a crest found during the dump before it, so a long field can't drift
// away from that phase. A burst that started without a crest follows the next crest however far it moves. A field that
// quick learn measures takes its next burst's crest from that capture.
// LF_U1_PHASE_OFFSET: U1's strength repeats every half carrier period. On one Ultra at a Proxmark 3's coil, flush and
// 9 mm above it, the first burst read weakest started 16 and 80 ticks after a crest and strongest at 48 and 112
// (offsets swept in steps of 16).
#define LF_U1_PHASE_OFFSET 48
#define LF_U1_START_SETTLE_US 300  // LF_MOD on before the capture at a field's start
#define LF_U1_START_N 64           // that capture: 0.63 ms
#define LF_U1_RING_US 150          // LF_MOD on after a burst before the dump's capture: U1's own ring dies away first
#define LF_U1_GAP_N 32             // the dump's capture: 0.31 ms
// A later burst follows its dump's crest only if that moves its start this little from the last burst's phase, in
// sixteenths of a tick. In a steady field the crests move a start by 1.5 ticks at most and correct the trim's drift. A
// reader that turned its field off and on between two checks restarts its carrier at another phase. At a Proxmark 3 the
// crest then moved starts by about 43 ticks, and following it read worse than keeping the last burst's phase.
#define LF_U1_SHIFT_MAX16 (8 * 16)
// The count's ticks per microsecond
#define U1_TICKS_US 16u
// A crest of the reader's carrier on the count, from the last capture in this field
static struct {
    bool ok;
    double crest;   // a count at which the carrier crests
    double period;  // the carrier's period, in ticks
} m_u1_phase;
// Test only, in RAM, off at a restart; set by 3130 request 0x50. step: the nth later burst of a field starts n x step ticks
// after the phase its crest gives, so one long field plays at every phase in turn. offset: replaces LF_U1_PHASE_OFFSET.
// off: leaves out captures, to compare against.
static struct {
    uint8_t step;
    bool offset_set;
    uint8_t offset;
    // bit 0: no capture at a field's start; bit 1: none in the dump; bit 2: a later burst ignores its crest;
    // bit 3: a later burst starts in phase with the last, moved by its crest 1 tick at most
    uint8_t off;
} m_u1_test;
// Test only, read through 3130: captures that placed a crest and those that didn't, and the last and longest delay from
// a field's start to its first burst, in microseconds
static struct {
    uint16_t phases;
    uint16_t misses;
    uint16_t first_us;
    uint16_t first_max_us;
} m_u1_dbg;
static bool u1_capture_into(int16_t *buf, uint32_t n, uint32_t *t0);
static void u1_crest(const int16_t *x, uint32_t n, uint32_t t0, double period);
static void auto_stock_locked(void);
static uint32_t auto_gap_ms(void);
static bool ql_new_visit(void);
static uint16_t ck_field_ms(void);
static void ql_apply_locked(void);
static void ql_ask_locked(uint8_t hold);
static bool pl_learn_look(void);
static bool pl_far(void);
static void pl_settle(void);
// Phase learn, on a quick-learn slot that can play U1 and has the fast start. It learns the reader from one unbroken
// capture of the carrier, PL_LEARN_N samples (pl_learn_look()), before the field's first frame. If that look can't
// learn the reader (a weak field, or one that changes), the field plays stock without a pause, as preset 0x00 does, and
// looks again after PL_RETRY_FRAMES (pl_look_again()), or at the next field's start. Pauses every two frames lost the
// HID wall reader at 18 mm: it switched its field off at the first one, 86 ms in, and read 2 of 15.
// A slot that has learned a reader takes a look of PL_START_N samples instead, inside the fast start's delay, and plays
// at once. If that look is far from the learned reader (pl_far()), the field takes the long look too.
// Later looks, LF_U1_GAP_N samples in U1's dump after each burst, check the learned reader. Each gives the carrier's
// phase on the count. The reader's offset moves that phase along the count, so a straight line through the looks'
// phases gives the frequency (pl_solve()).
#define PL_START_N 128            // 1.26 ms: with LF_U1_START_SETTLE_US it ends inside LF_START_DELAY_US
#define PL_LOOKS 8                // looks a field keeps, the first included
#define PL_START_BIAS16 14        // the first look places the carrier 0.88 ticks early against the dumps' looks
#define PL_LEARN_N 512            // 5.06 ms. At half the length the learned trim's error is 3 to 4 times as large
#define PL_BLOCK_N (PL_LEARN_N / 4)
#define PL_RETRY_FRAMES 8         // stock frames between a field's long looks
// The least ripple a long look or a start check is worked out from. Long looks at a ripple of 300 (the HID wall reader at
// 18 mm) landed within 20 ppm of each other. At 80 to 115 (33 mm) the accepted looks were at most 90 ppm off. The spread
// and SNR limits refuse most looks this weak. Ripples under 80 are not measured.
#define PL_LEARN_WEAK_RANGE 50
#define PL_LEARN_SPREAD_TICKS 2.0f  // blocks further than this from their line: the carrier changed during the look
// The start check's limit: PL_FAR_PPM, or in a weaker field PL_FAR_PPM_COUNTS over the ripple. At the HID wall reader at
// 18 mm, ripple 320, the learned reader's checks scattered by 80 ppm rms and 240 at most.
#define PL_FAR_PPM 75.0f
#define PL_FAR_PPM_COUNTS 90000.0f
#define PL_REFINE_PPM10 30        // a confirming result this far from the learned frequency replaces it
#define PL_ROUGH_SD_PPM 20.0      // the first look's own frequency, rms
#define PL_LOOK_SD_TICKS 1.0      // a later look's phase, rms
#define PL_RESID_MAX_TICKS 2.0    // a result whose looks sit further from its line than this isn't learned alone
// A learned slot's first bursts in a field, one frame each, so their looks check the reader sooner. None: a reader whose
// field holds about two frames (the HID wall reader's 87 ms) heard nothing but them, and it reads only two frames back
// to back. The dump after each two-frame burst still takes a look.
#define PL_CHECK_BURSTS 0
#define PL_MIN_SNR_DB 20.0f
// A learned slot lines its looks up against the learned frequency, not the first look's, when the first look lands
// within PL_PRIOR_WIN_PPM10 of it. Looks about 80 ms apart are a whole cycle apart for every 12.5 Hz (100 ppm), and at
// a reader with a weaker field (the HID wall reader, 2026-12-10) the first look's frequency was 130 ppm off, so a check
// of the learned reader slipped whole cycles and moved to stock about one field in three. A reader within the window
// but more than about 50 ppm from the learned one is then counted the learned one at a whole-cycle error.
#define PL_PRIOR_WIN_PPM10 5000   // 500 ppm
#define PL_PRIOR_SD_PPM 5.0
// A field whose first look's ripple (largest sample less smallest) is below this is weak: its results scatter by
// hundreds of ppm. One that matches the learned reader counts, but one that doesn't neither learns nor calls a new
// reader. At the HID wall reader (2026-12-10) the ripple was about 1,100 flush and 76 to 230 from 21 to 33 mm; at a
// Proxmark flush, about 1,700. Two scattered results at 33 mm agreed by chance and relearned the trim 200 ppm off.
#define PL_WEAK_RANGE 400
// Auto (preset mode LF_FSK_AUTO), on a slot with phase learn: fields take turns. A stock turn plays LF_MOD as preset
// 0x00 does, with no looks after its frames. A U1 turn plays as quick learn does: U1 at the learned trim. Until the
// slot has learned, both turns play stock with no pause (pl_look_again()). Once the slot has learned, a field that
// stays on swaps drive, after AUTO_SWAP_FRAMES frames at first and AUTO_SWAP_FRAMES_MAX in the end. The CU can't tell
// a reader close by from one further off, so it doesn't choose: the reader reads the turns it can. The turn passes at a
// field's end, and only after a field of a frame or more: a reader's short idle poll (13 ms every 100 ms at the HID
// wall reader) can't play a frame, and would otherwise use up a turn.
// Test only, in RAM, off at a restart, set by 3130 request 0x57: mode overrides the preset's, and flags.
#define AUTO_OFF 0    // as the preset
#define AUTO_ALT 1    // turns, on a quick-learn slot too
#define AUTO_STOCK 2  // every field a stock turn
#define AUTO_TRIM_STOCK 0x01  // flags: a stock turn plays at the learned trim from the field's start, unconfirmed
#define AUTO_EVERY_FIELD 0x02 // flags: the turn passes after every field, however short (the behaviour before the fix)
// The frames of a field's first turn on each drive. Four, so a pulse of up to about 150 ms stays on the drive it
// started on. One printer reader pulses about 126 ms, and a swap after two frames cut its stock pulses short. More
// frames make a long field slower to reach the drive its reader reads: the HID wall reader keeps its field on for
// seconds flush over U1, which it can't read there, and with eight frames its reads came 0.4 s later than with two. U1
// swaps only at the end of a two-frame burst, so this must be even.
#define AUTO_SWAP_FRAMES 4
// Each later pair of turns, one on each drive, is twice as long, up to this many frames. A Flipper (2026-12-23) read no
// field reliably with turns of 4 to 10 frames, and every one from 12. It must be even too.
#define AUTO_SWAP_FRAMES_MAX 16
static struct {
    uint8_t mode;
    uint8_t flags;
    bool turn_u1;     // the next field's turn
    bool field;       // this field takes turns
    bool start_u1;    // this field's turn at its start: the next field's is the other
    bool cur_u1;      // this field's drive now: at its start, then after each swap
    bool measured;    // this field's looks confirmed the learned reader, or learned a new one
    bool stock_trimmed;  // a stock turn in this field played at the learned trim
    uint8_t field_swaps;
    uint16_t gap_ms;  // this field: from the last field's end to its start
} m_auto;
// Test only, read through 3130 (tail 0x5C): U1's last CK_N field checks, to see what a check after a burst finds in a
// reader's gap: the comparator's answer, and the ripple (largest sample less smallest) of the dump's capture
#define CK_N 48
static struct {
    uint32_t total;
    struct {
        uint16_t ms;      // since the field's start
        uint8_t present;  // bit 0: the comparator saw a field; bit 1: the dump captured
        uint16_t ripple;
    } e[CK_N];
} m_ck_log;
// Test only, read through 3130 (tail 0x5B): auto's last AUTO_LOG_N fields
#define AUTO_LOG_N 16
static __attribute__((section(".noinit_autolog"))) struct {
    uint32_t magic;
    uint16_t stock_fields, u1_fields, swaps, polls;
    uint8_t offsets;  // this field: bit 0: a U1 turn at the first offset; bit 1: at the other (u1_offset())
    uint32_t total;
    struct {
        // bit 0: started on U1; bit 1: a stock turn played trimmed; bits 2 and 3: offsets; bits 4-7: swaps, up to 15
        uint8_t flags;
        uint16_t ms, gap_ms;
    } e[AUTO_LOG_N];
} m_auto_log;
// The field takes turns: preset mode LF_FSK_AUTO, or the test setting
static inline uint8_t auto_mode(void) {
    if (m_auto.mode != AUTO_OFF) {
        return m_auto.mode;
    }
    return (m_fsk_preset & LF_FSK_MODE_MASK) == LF_FSK_AUTO ? AUTO_ALT : AUTO_OFF;
}
static struct {
    bool on;         // this field takes looks
    bool learning;   // stock, until a long look learns the reader
    bool look;       // take a long look at the play's next stop
    uint8_t retry;   // stock frames to play before that
    bool settled;    // a long look in this field learned or confirmed the reader
    uint8_t check;   // one-frame U1 bursts left in this field, to check a learned reader
    uint8_t n;       // looks kept
    uint8_t solved;  // looks pl_process() has used
    uint16_t range0; // the first look's ripple, largest sample less smallest
    uint32_t seq;    // m_ql_field_seq of the field the looks belong to
    uint32_t cyc0;   // test only: the cycle count at the first look
    uint32_t t0[PL_LOOKS];
    uint8_t len[PL_LOOKS];
    int16_t x[PL_START_N + (PL_LOOKS - 1) * LF_U1_GAP_N];
} m_pl;
// Test only, read through 3130: results, those learned from one field and from a pair, rechecks that matched, results
// refused by their looks' spread, and failed solves; the last result's looks, worst residual (1/16 tick), first-look
// and final ppm x10; the last and longest solve (us); and, from the field's first look, when the last result in its own
// field came and when a result last moved its field to U1 at a learned trim (ms)
static __attribute__((section(".noinit_autolog"))) struct {
    uint16_t results, direct, pairs, same, refused, fails;
    uint8_t last_n;
    uint16_t last_resid16;
    uint16_t prior;  // solves lined up against the learned frequency
    uint16_t weak;   // results from a weak field that didn't match the learned reader, set aside
    int32_t last_rough10, last_ppm10;
    uint16_t solve_us, solve_max_us, at_ms, u1_ms;
    // Read through 3130 (tail 0x5A): long looks, those that learned nothing, start looks far from the learned reader,
    // the last start look's distance (ppm), the time the check and the long look's fit took, and, from field-on, when
    // the last long look settled the reader and when the last field's first frame could start (us)
    uint16_t longs, long_refused, far;
    int16_t far_ppm;
    uint16_t far_us, fit_us, learn_us, play_us;
} m_pl_dbg;

// Test only, read through 3130 (tail 0x5D): the last LK_N long looks and start checks
#define LK_N 20
static __attribute__((section(".noinit_autolog"))) struct {
    uint32_t total;
    struct {
        uint8_t kind;       // 0: long look that learned or confirmed; 1: refused; 2: start check
        uint8_t snr;        // long look: dB
        uint16_t range;     // ripple
        int32_t ppm10;      // long look: the reader's; start check: the distance from the learned one
        uint16_t spread100; // long look: 1/100 tick
    } e[LK_N];
} m_lk_log;
// The logs keep through sleep, like m_ql. A field's start or a 3130 request sets them up after a cold start.
#define AUTO_LOG_MAGIC (0x414C4F31u)
static void auto_log_clear(void) {
    memset(&m_auto_log, 0, sizeof(m_auto_log));
    memset(&m_pl_dbg, 0, sizeof(m_pl_dbg));
    memset(&m_lk_log, 0, sizeof(m_lk_log));
    m_auto_log.magic = AUTO_LOG_MAGIC;
}
static void auto_log_init(void) {
    if (m_auto_log.magic != AUTO_LOG_MAGIC) {
        auto_log_clear();
    }
}
static void lk_note(uint8_t kind, float snr, uint16_t range, int32_t ppm10, float spread) {
    const uint8_t k = (uint8_t)(m_lk_log.total++ % LK_N);
    m_lk_log.e[k].kind = kind;
    m_lk_log.e[k].snr = (uint8_t)(snr < 0.0f ? 0.0f : snr);
    m_lk_log.e[k].range = range;
    m_lk_log.e[k].ppm10 = ppm10;
    m_lk_log.e[k].spread100 = (uint16_t)(spread > 655.0f ? 65535.0f : spread * 100.0f);
}

// The looks are worked out in a software interrupt of the lowest priority, as soon as they arrive: the main loop starts
// only about 0.8 s into a wake, after Bluetooth, and stops for USB commands and flash writes. The play's interrupts
// (LPCOMP, PWM, the count) sit above it, so a solve never delays a frame.
#define PL_SWI_IRQn SWI4_EGU4_IRQn
#define PL_SWI_IRQHandler SWI4_EGU4_IRQHandler
static volatile bool m_ql_fitting;  // the main loop's ql_fit() is using m_ql_work, which pl_solve() also uses

static void pl_kick(void) {
    NVIC_SetPendingIRQ(PL_SWI_IRQn);
}

static void pl_swi_init(void) {
    CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk;  // test only: the cycle count for m_pl_dbg's times
    DWT->CTRL |= DWT_CTRL_CYCCNTENA_Msk;
    NVIC_SetPriority(PL_SWI_IRQn, APP_IRQ_PRIORITY_LOWEST);
    NVIC_ClearPendingIRQ(PL_SWI_IRQn);
    NVIC_EnableIRQ(PL_SWI_IRQn);
}

static uint16_t pl_ms_since(uint32_t cyc0, uint32_t cyc) {
    const uint32_t ms = (cyc - cyc0) / 64000u;
    return (uint16_t)(ms > 65535u ? 65535u : ms);
}

// The ripple of n samples: the largest less the smallest
static uint16_t pl_range(const int16_t *x, uint32_t n) {
    int16_t lo = x[0], hi = x[0];
    for (uint32_t k = 1; k < n; k++) {
        lo = x[k] < lo ? x[k] : lo;
        hi = x[k] > hi ? x[k] : hi;
    }
    return (uint16_t)(hi - lo);
}

// The carrier's ripple in n samples, from the differences between neighbours, so that a slow change of the detector's
// level doesn't count. A difference of the 23 to 25 kHz the carrier folds to is about 4/3 of the ripple.
static uint16_t pl_ripple(const int16_t *x, uint32_t n) {
    int32_t lo = x[1] - x[0], hi = lo;
    for (uint32_t k = 2; k < n; k++) {
        const int32_t d = x[k] - x[k - 1];
        lo = d < lo ? d : lo;
        hi = d > hi ? d : hi;
    }
    const int32_t v = (hi - lo) * 3 / 4;
    return (uint16_t)(v > 65535 ? 65535 : v);
}

static bool pl_one_frame(void) {
    return m_pl.on && m_pl.check > 0;
}

// Makes the PL_START_N samples at x, sample 0 at count t0, the field's first look
static void pl_first_look(const int16_t *x, uint32_t t0) {
    memmove(m_pl.x, x, PL_START_N * sizeof(int16_t));
    m_pl.t0[0] = t0;
    m_pl.len[0] = PL_START_N;
    m_pl.range0 = pl_ripple(m_pl.x, PL_START_N);
    m_pl.cyc0 = DWT->CYCCNT;
    m_pl.n = 1;
    m_pl.solved = 0;
    m_pl.on = true;
}

// Keeps a later look. In the LPCOMP and PWM handlers.
static void pl_keep(const int16_t *x, uint32_t t0) {
    if (!m_pl.on || m_pl.n == 0 || m_pl.n >= PL_LOOKS) {
        return;
    }
    // A look with a third of the first look's ripple or less saw no field: the dump after a reader's field has gone
    if (3u * pl_ripple(x, LF_U1_GAP_N) <= m_pl.range0) {
        return;
    }
    memcpy(&m_pl.x[PL_START_N + (m_pl.n - 1u) * LF_U1_GAP_N], x, LF_U1_GAP_N * sizeof(int16_t));
    m_pl.t0[m_pl.n] = t0;
    m_pl.len[m_pl.n] = LF_U1_GAP_N;
    m_pl.n++;
    if (m_pl.n >= PL_LOOKS) {
        m_pl.check = 0;
    }
    pl_kick();
}

static uint8_t u1_burst_frames(void) {
    return pl_one_frame() ? 1 : LF_U1_BURST_FRAMES;
}

// After nrfx_pwm_simple_playback() with the start channel: a one-frame burst. The driver plays an odd count from
// sequence 1, but the start channel starts sequence 0, so a loop of one plays both. No loop, and a stop at sequence 0's
// end, plays one.
static void u1_burst_one(void) {
    if (u1_burst_frames() == 1) {
        nrf_pwm_loop_set(m_broadcast.p_registers, 0);
        nrf_pwm_shorts_set(m_broadcast.p_registers, NRF_PWM_SHORT_SEQEND0_STOP_MASK);
    }
}
static uint32_t pl_ticks(uint32_t samples);  // the count's ticks between capture samples
static inline void ql_count(uint16_t *c);
static int16_t m_u1_cap[LF_U1_START_N];  // the captures at a field's start and in each dump
static double u1_period(void);
static void fl_u1_restart(uint32_t periods, bool phased, int32_t shift16);
static void lf_play(void);

static uint32_t u1_now(void) {
    nrf_timer_task_trigger(U1_TIMER, nrf_timer_capture_task_get(U1_CC_NOW));
    return nrf_timer_cc_read(U1_TIMER, U1_CC_NOW);
}

// Starts the count at a field's start on U1, unless it already runs for this field
static void u1_timer_start(void) {
    if (!m_u1.ready) {
        APP_ERROR_CHECK(nrfx_ppi_channel_alloc(&m_u1.stop));
        APP_ERROR_CHECK(nrfx_ppi_channel_alloc(&m_u1.start));
        APP_ERROR_CHECK(nrfx_ppi_channel_alloc(&m_u1.sample));
        APP_ERROR_CHECK(nrfx_ppi_channel_assign(
            m_u1.stop, nrfx_pwm_event_address_get(&m_broadcast, NRF_PWM_EVENT_STOPPED),
            (uint32_t)nrf_timer_task_address_get(U1_TIMER, nrf_timer_capture_task_get(U1_CC_STOP))));
        APP_ERROR_CHECK(nrfx_ppi_channel_assign(
            m_u1.start, (uint32_t)nrf_timer_event_address_get(U1_TIMER, nrf_timer_compare_event_get(U1_CC_START)),
            nrfx_pwm_task_address_get(&m_broadcast, NRF_PWM_TASK_SEQSTART0)));
        APP_ERROR_CHECK(nrfx_ppi_channel_assign(
            m_u1.sample, (uint32_t)nrf_timer_event_address_get(U1_TIMER, nrf_timer_compare_event_get(U1_CC_SAMPLE)),
            nrf_saadc_task_address_get(NRF_SAADC_TASK_SAMPLE)));
        m_u1.ready = true;
    }
    nrfx_ppi_channel_disable(m_u1.start);
    m_u1.armed = false;
    if (m_u1.running) {
        return;  // quick learn's capture started the count for this field
    }
    m_u1.running = true;
    nrf_timer_task_trigger(U1_TIMER, NRF_TIMER_TASK_STOP);
    nrf_timer_mode_set(U1_TIMER, NRF_TIMER_MODE_TIMER);
    nrf_timer_bit_width_set(U1_TIMER, NRF_TIMER_BIT_WIDTH_32);
    nrf_timer_frequency_set(U1_TIMER, NRF_TIMER_FREQ_16MHz);
    nrf_timer_task_trigger(U1_TIMER, NRF_TIMER_TASK_CLEAR);
    nrf_timer_task_trigger(U1_TIMER, NRF_TIMER_TASK_START);
    nrfx_ppi_channel_enable(m_u1.stop);
}

// Returns true if a start was armed and the PWM hadn't started. The PWM then raises no STOPPED for a stop to wait on.
static bool u1_timer_stop(void) {
    if (!m_u1.ready) {
        return false;
    }
    nrfx_ppi_channel_disable(m_u1.start);
    nrfx_ppi_channel_disable(m_u1.stop);
    nrfx_ppi_channel_disable(m_u1.sample);
    nrf_timer_task_trigger(U1_TIMER, NRF_TIMER_TASK_STOP);
    m_u1.running = false;
    const bool pending = m_u1.armed && !nrf_pwm_event_check(m_broadcast.p_registers, NRF_PWM_EVENT_SEQSTARTED0);
    m_u1.armed = false;
    return pending;
}

// pwm_handler() runs this when a U1 burst stops. If the timer started the burst, the burst's end gives the lag.
static void u1_burst_end(void) {
    if (!m_u1.ready) {
        return;
    }
    nrfx_ppi_channel_disable(m_u1.start);
    if (m_u1.armed) {
        const int32_t lag = (int32_t)(nrf_timer_cc_read(U1_TIMER, U1_CC_STOP) - m_u1.start_cc - m_u1.burst_ticks);
        if (lag >= 0 && lag <= U1_LAG_MAX) {
            m_u1.lag = lag;
        }
    }
    m_u1.armed = false;
}

// The number of the reader's carrier periods from base to the first start at least U1_ARM_TICKS after now. The
// reader's carrier period is LF_FSK_TICKS_PER_CYCLE x frame / nominal ticks, so the trim keeps the reader's phase.
static uint32_t u1_periods(uint32_t base, uint32_t now, uint32_t frame, uint32_t nominal) {
    const uint64_t ahead = (uint64_t)(now + U1_ARM_TICKS - base);
    const uint64_t per = (uint64_t)LF_FSK_TICKS_PER_CYCLE * frame;
    return (uint32_t)((ahead * nominal + per - 1u) / per);
}

// Starts the SAADC's capture (its SAMPLE task) when the count reaches a known value, so its samples fall at known counts.
// Returns that count.
static uint32_t u1_sample_at(void) {
    u1_timer_start();
    nrf_timer_cc_write(U1_TIMER, U1_CC_SAMPLE, u1_now() - 1u);  // as in u1_arm_begin()
    nrf_timer_event_clear(U1_TIMER, nrf_timer_compare_event_get(U1_CC_SAMPLE));
    nrfx_ppi_channel_enable(m_u1.sample);
    uint32_t t;
    do {
        t = u1_now() + U1_ARM_TICKS;
        nrf_timer_cc_write(U1_TIMER, U1_CC_SAMPLE, t);
    } while ((int32_t)(t - u1_now()) <= 0 &&
             !nrf_timer_event_check(U1_TIMER, nrf_timer_compare_event_get(U1_CC_SAMPLE)));
    return t;
}

// Turns the start channel on, for a PWM that waits for its start task
static void u1_arm_on(void) {
    nrf_pwm_event_clear(m_broadcast.p_registers, NRF_PWM_EVENT_SEQSTARTED0);
    nrf_timer_cc_write(U1_TIMER, U1_CC_START, u1_now() - 1u);
    nrf_timer_event_clear(U1_TIMER, nrf_timer_compare_event_get(U1_CC_START));
    nrfx_ppi_channel_enable(m_u1.start);
}

// Arms the PWM to start when the count reaches U1_CC_START. The start channel goes on while U1_CC_START holds a count
// just passed, which matches again only after a wrap (268 s). Once it is on, a match always starts the PWM.
static void u1_arm_begin(void) {
    nrfx_pwm_simple_playback(&m_broadcast, m_pwm_seq, u1_burst_frames(),
                             NRFX_PWM_FLAG_STOP | NRFX_PWM_FLAG_START_VIA_TASK);
    u1_burst_one();
    u1_arm_on();
}

// Sets the start to cc. False if the count had passed cc before the start was set, so no start will come.
static bool u1_arm_try(uint32_t cc) {
    nrf_timer_cc_write(U1_TIMER, U1_CC_START, cc);
    return (int32_t)(cc - u1_now()) > 0 || nrf_timer_event_check(U1_TIMER, nrf_timer_compare_event_get(U1_CC_START));
}

static void u1_arm_done(uint32_t cc) {
    m_u1.start_cc = cc;
    m_u1.burst_ticks = u1_burst_frames() * m_fsk_frame_ticks;
    m_u1.armed = true;
}

// Test only: with auto and fsk_test_play(), each U1 turn takes the other of two offsets, LF_U1_PHASE_ALT ticks apart.
// U1's strength repeats every 64 ticks, so where one offset is weakest the other is strongest.
#define LF_U1_PHASE_ALT 32
static bool m_u1_alt;
static bool u1_alternates(void) {
    return fsk_test_play() && (m_fsk_preset & LF_FSK_MODE_MASK) == LF_FSK_AUTO;
}

static uint8_t u1_offset(void) {
    return m_u1_test.offset_set ? m_u1_test.offset
           : LF_U1_PHASE_OFFSET + (m_u1_alt && u1_alternates() ? LF_U1_PHASE_ALT : 0);
}

// The first count from m_u1_phase's crest plus the offset, a whole number of periods on, that is at or after earliest
static double u1_phase_slot(uint32_t earliest) {
    const double from = m_u1_phase.crest + u1_offset(), p = m_u1_phase.period;
    return from + ceil(((double)earliest - from) / p) * p;
}

// Arms a start at slot, or a whole number of periods later if the count passes it first
static uint32_t u1_arm_slot(double slot, double period) {
    uint32_t cc = (uint32_t)llround(slot);
    while (!u1_arm_try(cc)) {
        slot += period;
        cc = (uint32_t)llround(slot);
    }
    return cc;
}

// Starts a field's first burst at the phase m_u1_phase gives, or at once if no capture placed a crest. A field that
// played at once starts LF_START_DELAY_US after the field came up, with LF_FSK_FAST_START.
static void u1_start_first(void) {
    const uint32_t delay = fsk_flag(LF_FSK_FAST_START) ? LF_START_DELAY_US * U1_TICKS_US : 0u;
    uint32_t cc;
    m_u1.locked = m_u1_phase.ok;
    m_u1_alt = !m_u1_alt;
    m_auto_log.offsets |= m_u1_alt && u1_alternates() ? 2u : 1u;
    if (!m_u1_phase.ok) {
        while ((int32_t)(u1_now() - (m_u1.t_on + delay)) < 0) {
        }
        cc = u1_now();
        nrfx_pwm_simple_playback(&m_broadcast, m_pwm_seq, u1_burst_frames(), NRFX_PWM_FLAG_STOP);
    } else {
        u1_arm_begin();
        const uint32_t soon = u1_now() + U1_CREST_ARM_TICKS;
        const uint32_t min = (int32_t)(soon - (m_u1.t_on + delay)) > 0 ? soon : m_u1.t_on + delay;
        cc = u1_arm_slot(u1_phase_slot(min), m_u1_phase.period);
        u1_arm_done(cc);
    }
    const uint32_t us = (cc - m_u1.t_on) / U1_TICKS_US;
    m_u1_dbg.first_us = (uint16_t)(us > 0xFFFF ? 0xFFFF : us);
    if (m_u1_dbg.first_us > m_u1_dbg.first_max_us) {
        m_u1_dbg.first_max_us = m_u1_dbg.first_us;
    }
}

// Works out the next burst's start, while pwm_handler() waits before its field check: at the phase the dump's crest
// gives, else a whole number of the reader's carrier periods after the last burst ended, as if it had played on. The
// start is at or after earliest.
static void u1_plan(uint32_t earliest) {
    m_u1.plan_ok = false;
    fsk_sync();
    const uint32_t frame = m_fsk_frame_ticks;
    const uint32_t nominal = (uint32_t)((int32_t)frame + m_fsk_trim_act);  // whole carrier cycles
    if (!m_u1.ready || frame == 0) {
        return;
    }
    // Where the last burst's waveform ended, on the count that U1_CC_START compares
    const uint32_t base = nrf_timer_cc_read(U1_TIMER, U1_CC_STOP) - (uint32_t)m_u1.lag;
    const uint32_t periods = u1_periods(base, earliest - U1_ARM_TICKS, frame, nominal);
    const double period = (double)LF_FSK_TICKS_PER_CYCLE * frame / nominal;
    const double in_phase = (double)base + (double)periods * period;
    double move = 0.0;
    m_u1.plan_phased = false;
    m_u1.plan_shift16 = 0;
    if (m_u1_phase.ok) {
        // How far the crest moves the start from the last burst's phase, within half a period
        double d = fmod(u1_phase_slot(earliest) - in_phase, m_u1_phase.period);
        if (d > m_u1_phase.period / 2.0) {
            d -= m_u1_phase.period;
        } else if (d < -m_u1_phase.period / 2.0) {
            d += m_u1_phase.period;
        }
        m_u1.plan_shift16 = (int32_t)lround(d * 16.0);
        if (m_u1_test.off & 8u) {
            move = d > 1.0 ? 1.0 : d < -1.0 ? -1.0 : d;
            m_u1.plan_phased = true;
        } else if (!m_u1.locked || labs(m_u1.plan_shift16) <= LF_U1_SHIFT_MAX16) {
            // A burst that started without a crest has no phase to keep
            move = d;
            m_u1.plan_phased = true;
            m_u1.locked = true;
        }
    }
    m_u1.walk += m_u1_test.step;
    m_u1.plan_slot = in_phase + move + m_u1.walk;
    m_u1.plan_period = period;
    m_u1.plan_periods = periods;
    m_u1.plan_ok = true;
}

// Starts the next U1 burst where u1_plan() put it
static void u1_restart(void) {
    m_fl_pause = FL_END_OTHER;
    if (!m_u1.plan_ok) {
        lf_play();
        return;
    }
    u1_arm_begin();
    u1_arm_done(u1_arm_slot(m_u1.plan_slot, m_u1.plan_period));
    fl_u1_restart(m_u1.plan_periods, m_u1.plan_phased, m_u1.plan_shift16);
}

// A stock play that follows a U1 burst starts at the carrier phase u1_plan() gave the next burst, plus this many ticks.
// On one Ultra at a Proxmark 3's coil, offsets of 104 to 128 read best. At 6 to 90 the Proxmark lost most of the captures
// that had the change of drive near their middle.
#define LF_JOIN_TICKS 114
static bool m_join;  // the next stock play follows a U1 burst

// Starts a stock play. After a U1 burst the timer starts it, as it starts a U1 burst, so the code's run time doesn't move
// the phase between the two. The timer starts the PWM's first sequence, and the PWM starts an odd count with its second,
// so an odd count starts at once.
static void lf_start_stock(uint16_t count, uint32_t flags) {
    const bool join = m_join && (count & 1u) == 0;
    m_join = false;
    if (!join) {
        nrfx_pwm_simple_playback(&m_broadcast, m_pwm_seq, count, flags);
        return;
    }
    nrfx_pwm_simple_playback(&m_broadcast, m_pwm_seq, count, flags | NRFX_PWM_FLAG_START_VIA_TASK);
    u1_arm_on();
    const double from = m_u1.plan_slot + LF_JOIN_TICKS, p = m_u1.plan_period;
    m_u1.start_cc = u1_arm_slot(from + ceil(((double)(u1_now() + U1_ARM_TICKS) - from) / p) * p, p);
    m_u1.armed = true;
}

// Plays the waveform: without a break while the watch is trusted, else in bursts with a field check after each. U1
// always plays in bursts of LF_U1_BURST_FRAMES.
static void lf_play(void) {
    m_fl_pause = FL_END_OTHER;  // a burst's own check, unless the watch pauses this play
    fsk_sync();
    lf_selftrim_apply(m_pwm_seq, IS_PSK1_TYPE(m_tag_type));
    if (fsk_u1_loop()) {
        nrfx_pwm_simple_playback(&m_broadcast, m_pwm_seq, 2, NRFX_PWM_FLAG_LOOP | NRFX_PWM_FLAG_NO_EVT_FINISHED);
        if (m_watch.on) {
            m_watch.paused = false;
            m_watch.absent = 0;
            m_watch.since_sure_ms = 0;
            m_watch.since_check_ms = 0;
            watch_capture_start();
        } else {
            watch_start();
        }
    } else if (fsk_on_u1()) {
        watch_stop();
        u1_timer_start();
        u1_start_first();
    } else if (m_watch.trusted && !fsk_flag(LF_FSK_NO_WATCH) && !selftrim_wants_adc() && !pl_one_frame()) {
        // An even count, so the PWM's loop plays the same frame from both of its sequences
        lf_start_stock(2, NRFX_PWM_FLAG_LOOP | NRFX_PWM_FLAG_NO_EVT_FINISHED);
        if (m_watch.on) {
            m_watch.paused = false;
            m_watch.absent = 0;
            m_watch.since_sure_ms = 0;
            m_watch.since_check_ms = 0;
            watch_capture_start();
        } else {
            watch_start();
        }
    } else {
        watch_stop();
        lf_start_stock(pl_one_frame() ? 1 : m_frames_per_burst, NRFX_PWM_FLAG_STOP);
    }
}

static void lf_field_lost(void) {
    m_pl.on = false;  // the looks stay for pl_process()
    pl_kick();
    watch_stop();
    u1_timer_stop();
    m_ql_pending = false;
    m_ql_hold = QL_HOLD_NONE;
    if (fsk_loaded()) {
        ql_field_end();
        fl_close();
    }
    // Open the incident interruption, so that the next event can be in and out normally
    g_is_tag_emulating = false;  // Reset the flag in the emulation
    m_is_lf_emulating = false;
    TAG_FIELD_LED_OFF()  // Make sure the indicator light of the LF field status
    // Re-arm LPCOMP so the next field appearance triggers lpcomp_event_handler.
    NRF_LPCOMP->INTENSET = LPCOMP_INTENSET_UP_Msk;
    // call sleep_timer_start *after* unsetting g_is_tag_emulating
    sleep_timer_start(SLEEP_DELAY_MS_FIELD_125KHZ_LOST);  // Start the timer to enter the sleep
    NRF_LOG_INFO("LF FIELD LOST");
}

// Main loop: PSK1 self-trim measurement (lf_selftrim.c).
void lf_tag_em_selftrim_process(void) {
    lf_selftrim_process(m_is_lf_emulating, IS_PSK1_TYPE(m_tag_type));
}

void lf_tag_em_ia_field_lost(void) {
    lf_field_lost();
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
    // No tag data loaded yet (a new slot before its default data is written). An interactive type loads a module, not
    // a waveform, so it never sets m_pwm_seq.
    if (m_pwm_seq == NULL && !m_ia_active) {
        return;
    }

    auto_log_init();
    m_auto_log.offsets = 0;
    m_u1_phase.ok = false;
    // The count runs for every slot that can play U1, because quick learn may move a field to U1 once it knows the
    // reader, and its capture takes sample times from the count.
    if (fsk_wants_u1()) {
        u1_timer_start();
        m_u1.t_on = u1_now();
        m_u1.walk = 0;
    }
    // The carrier's phase for the first U1 burst, captured inside the fast start's delay. It comes before the work
    // below, which can take that long on a wake: a new trim's sequence and the LEDs. Without the fast start the first
    // burst starts at once, and the dump after it gives the phase.
    bool start_cap = false;
    uint32_t start_t0 = 0;
    m_pl.on = false;
    m_pl.n = 0;
    m_pl.solved = 0;
    if (fsk_loaded() && fsk_quick() && fsk_wants_u1() && fsk_flag(LF_FSK_FAST_START) && !(m_u1_test.off & 1u)) {
        // Phase learn's first look. A U1 field's first crest comes from its last LF_U1_START_N samples.
        nrf_gpio_pin_set(LF_MOD);
        bsp_delay_us(LF_U1_START_SETTLE_US - 100);
        m_pl.settled = false;
        uint32_t t0;
        // The first capture after a field comes up starts with one false sample, about 9,000 counts. This one takes it.
        (void)u1_capture_into(m_pl.x, 4, &t0);
        if (!ql_slot_learned()) {
            // Test only: m_u1_test.off's bit 4 leaves the learning to the looks between bursts
            m_pl.settled = !(m_u1_test.off & 16u) && pl_learn_look();
            m_pl.on = m_pl.on || (m_u1_test.off & 16u);
        } else if (u1_capture_into(m_pl.x, PL_START_N, &t0)) {
            pl_first_look(m_pl.x, t0);
            // The first field of a visit takes the long look too: a reader's frequency drifts between visits, and a burst
            // of four frames fades if its trim is some tens of ppm off.
            if (pl_far() || ql_new_visit()) {
                m_pl.settled = pl_learn_look();
            }
        }
        if (m_pl.on && ql_slot_learned()) {
            memcpy(m_u1_cap, m_pl.x + PL_START_N - LF_U1_START_N, sizeof(m_u1_cap));
            start_t0 = m_pl.t0[0] + pl_ticks(PL_START_N - LF_U1_START_N);
            start_cap = true;
        } else if (!m_pl.on) {
            ql_count(&m_u1_dbg.misses);
        }
        ANT_NO_MOD();
    } else if (fsk_wants_u1() && fsk_flag(LF_FSK_FAST_START) && (!fsk_quick() || ql_slot_learned()) &&
            !(m_u1_test.off & 1u)) {
        nrf_gpio_pin_set(LF_MOD);
        bsp_delay_us(LF_U1_START_SETTLE_US);
        start_cap = u1_capture_into(m_u1_cap, LF_U1_START_N, &start_t0);
        ANT_NO_MOD();
        if (!start_cap) {
            ql_count(&m_u1_dbg.misses);
        }
    }
    m_ql_field_seq++;
    m_ql_hold = QL_HOLD_NONE;
    m_ql_pending = false;
    if (fsk_loaded()) {
        lf_fsk_note_field();
        fl_open();
        if (fsk_quick()) {
            m_ql_pending = ql_field_start();  // sets the trim and drive to play at once
            m_fsk_trim_req = m_ql_next_trim;
            fsk_drive_set(m_ql_next_drive);
            if (m_pl.on) {
                m_ql_pending = false;  // phase learn measures from its looks, without a pause
                m_pl.seq = m_ql_field_seq;
                m_pl.learning = !ql_slot_learned();
                m_pl.look = false;
                m_pl.retry = PL_RETRY_FRAMES;
                m_pl.check = m_pl.learning ? 0 : PL_CHECK_BURSTS;
                m_auto.field = auto_mode() != AUTO_OFF;
                if (m_auto.field) {
                    const uint32_t gap = auto_gap_ms();
                    m_auto.gap_ms = (uint16_t)(gap > 0xFFFF ? 0xFFFF : gap);
                    m_auto.field_swaps = 0;
                    m_auto.measured = m_pl.settled;
                    m_auto.stock_trimmed = false;
                    m_auto.cur_u1 = auto_mode() == AUTO_ALT && m_auto.turn_u1;
                    m_auto.start_u1 = m_auto.cur_u1;
                    if (m_auto.cur_u1) {
                        m_auto_log.u1_fields++;
                    } else {
                        auto_stock_locked();
                        m_fsk_trim_req = m_ql_next_trim;
                        fsk_drive_set(m_ql_next_drive);
                        m_auto_log.stock_fields++;
                    }
                }
            }
        }
    }
    m_ql_resume_t = app_timer_cnt_get();
    m_ql_frames = 0;

    sleep_timer_stop();  // turn off dormant delay
    // Disable LPCOMP during emulation — LF_RSSI fluctuates during load
    // modulation and would trigger spurious DOWN events with DETECT_CROSS.
    // Field-loss is checked periodically via EVT_END_SEQ0 in pwm_handler.
    nrfx_lpcomp_disable();

    // set the emulation status logo bit
    m_is_lf_emulating = true;
    m_lf_field_seen = true;
    g_is_tag_emulating = true;
    // turn off USB light effect when emulating cards
    g_usb_led_marquee_enable = false;

    // LED status update
    set_slot_light_color(RGB_BLUE);
    TAG_FIELD_LED_ON()
    // A field that arrives after the static-wake check ends the dark wake
    if (g_is_static_wake) {
        g_is_static_wake = false;
        light_up_by_slot();
    }

    // Delay PSK1 ~2 ms to mimic a T5577's startup time
    if (IS_PSK1_TYPE(m_tag_type)) {
        bsp_delay_us(LF_TAG_PSK1_POWERUP_US);
    }

    if (m_ia_active) {
        lf_ia_field_detected();
        NRF_LOG_INFO("LF FIELD DETECTED, interactive");
        return;
    }

    lf_selftrim_on_field();  // lf_play() writes a PSK1 trim kept from an earlier field
    // LPCOMP reads the field line as "present" while the PWM owns LF_MOD, even without a field. The field check runs in
    // pwm_handler() once the PWM has stopped, and the field watch decides when to stop it.
    m_watch.trusted = true;
    m_watch.misses = 0;
    if (fsk_on_u1()) {
        fsk_sync();
        if (start_cap) {
            u1_crest(m_u1_cap, LF_U1_START_N, start_t0, u1_period());  // at the trim the field plays
        }
    } else if (fsk_flag(LF_FSK_FAST_START)) {
        // The field watch is off until lf_play() starts it, and Bluetooth's interrupts are above this one. A field that
        // took phase learn's first look counts the delay from its start.
        if (m_pl.on) {
            while ((int32_t)(u1_now() - (m_u1.t_on + LF_START_DELAY_US * U1_TICKS_US)) < 0) {
            }
        } else {
            bsp_delay_us(LF_START_DELAY_US);
        }
    }
    if (m_pl.on) {
        const uint32_t us = (u1_now() - m_u1.t_on) / U1_TICKS_US;
        m_pl_dbg.play_us = (uint16_t)(us > 0xFFFF ? 0xFFFF : us);
    }
    lf_play();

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
    // PWM has fully stopped — LF_MOD is released back to GPIO.
    // Now ANT_NO_MOD() and the settle delay are effective.
    ANT_NO_MOD();
    bool present;
    if (fsk_u1_loop()) {
        m_u1_phase.ok = false;
        // The same emptying of the detector as after a burst. LF_SETTLE_MS alone still finds U1's own signal, and the loop
        // then plays on after the reader has gone.
        nrf_gpio_pin_set(LF_MOD);
        bsp_delay_us(LF_U1_DUMP_US);
        ANT_NO_MOD();
        bsp_delay_us(LF_U1_RISE_US);
        present = is_lf_field_exists();
    } else if (fsk_on_u1()) {
        u1_burst_end();
        if (m_ql_frames < UINT8_MAX - LF_U1_BURST_FRAMES) {
            m_ql_frames += LF_U1_BURST_FRAMES;
        }
        // Empty the detector, then let a reader's field charge it again (LF_U1_DUMP_US). The carrier's phase for the next
        // burst comes from the dump, once U1's ring has gone.
        const uint32_t t_dump = u1_now();
        nrf_gpio_pin_set(LF_MOD);
        bsp_delay_us(LF_U1_RING_US);
        uint32_t t0 = 0;
        const bool captured = !(m_u1_test.off & 2u) && u1_capture_into(m_u1_cap, LF_U1_GAP_N, &t0);
        if (captured) {
            pl_keep(m_u1_cap, t0);
        }
        if (m_pl.check > 0) {
            m_pl.check--;
        }
        while (u1_now() - t_dump < LF_U1_DUMP_US * U1_TICKS_US) {
        }
        ANT_NO_MOD();
        // The crest and the next start, during the wait before the check
        const uint32_t t_rise = u1_now();
        m_u1_phase.ok = false;
        if (captured && !(m_u1_test.off & 4u)) {
            u1_crest(m_u1_cap, LF_U1_GAP_N, t0, u1_period());
        } else if (!(m_u1_test.off & 2u)) {
            ql_count(&m_u1_dbg.misses);
        }
        u1_plan(t_rise + (LF_U1_RISE_US + U1_CHECK_US) * U1_TICKS_US + U1_ARM_TICKS);
        while (u1_now() - t_rise < LF_U1_RISE_US * U1_TICKS_US) {
        }
        present = is_lf_field_exists();
        {
            const uint8_t k = (uint8_t)(m_ck_log.total % CK_N);
            m_ck_log.e[k].ms = ck_field_ms();
            m_ck_log.e[k].present = (uint8_t)(present | (captured << 1));
            m_ck_log.e[k].ripple = captured ? pl_range(m_u1_cap, LF_U1_GAP_N) : 0;
            m_ck_log.total++;
        }
    } else {
        // A crest from an earlier U1 burst is stale once stock has played: a move back to U1 would lock its first burst
        // to that phase and refuse every later dump's correction
        m_u1_phase.ok = false;
        if (m_pl.on && m_pl.learning && m_pl.look) {
            m_pl.look = false;
            m_pl.retry = PL_RETRY_FRAMES;
            // Phase learn's next try. If it learns the reader, the field plays on at the trim.
            nrf_gpio_pin_set(LF_MOD);
            bsp_delay_us(LF_U1_START_SETTLE_US);
            if (pl_learn_look()) {
                pl_settle();
            }
            ANT_NO_MOD();
        }
        // let peak detector drain: ~2 ms time constant on LF_RSSI
        bsp_delay_ms(LF_SETTLE_MS);
        present = is_lf_field_exists();
    }
    if (present) {
        // Field still present. If the watch had seen none too often, it can't be trusted in this field.
        if (m_watch.on && m_watch.paused && m_watch.stop_was_absent && ++m_watch.misses >= LF_WATCH_MISSES) {
            m_watch.trusted = false;
        }
        // Turn LPCOMP off again, as lpcomp_event_handler() does. In a weak field the load's switching crosses its
        // threshold every subcarrier period, and each crossing interrupts.
        nrfx_lpcomp_disable();
        if (m_ql_hold == QL_HOLD_MEASURE && (!fsk_on_u1() || m_ql_frames >= m_ql_min_frames)) {
            watch_stop();
            m_ql_hold = QL_HOLD_HELD;  // lf_tag_em_quick_process() measures and plays on
        } else if (m_ql_hold == QL_HOLD_APPLY) {
            const bool from_u1 = fsk_on_u1();
            ql_apply();
            m_join = from_u1 && !fsk_on_u1() && m_u1.plan_ok;
            lf_play();
        } else if (fsk_on_u1() && !fsk_u1_loop()) {
            u1_restart();
        } else {
            lf_play();
        }
    } else {
        // Field gone — clean up.
        lf_field_lost();
    }
}

static nrf_pwm_clk_t pwm_clk_for_type(tag_specific_type_t type) {
    return (IS_PSK1_TYPE(type) || IS_FSK_EMU_TYPE(type)) ? NRF_PWM_CLK_16MHz : NRF_PWM_CLK_125kHz;
}

static void pwm_init(void) {
    nrfx_pwm_config_t cfg = NRFX_PWM_DEFAULT_CONFIG;
    cfg.output_pins[0] = LF_MOD;
    for (uint8_t i = 1; i < NRF_PWM_CHANNEL_COUNT; i++) {
        cfg.output_pins[i] = NRFX_PWM_PIN_NOT_USED;
    }
    // HID Prox and ioProx: the preset's drive. LF_MOD stays low while U1 drives.
    m_fsk_drive = LF_FSK_DRIVE_LFMOD;
#if defined(PROJECT_CHAMELEON_ULTRA)
    if (fsk_wants_u1()) {
        m_fsk_drive = LF_FSK_DRIVE_U1;
        cfg.output_pins[0] = LF_ANT_DRIVER;
    }
#endif
    cfg.irq_priority = APP_IRQ_PRIORITY_LOW;
    // Base clock depends on the currently-loaded tag type. Legacy ASK
    // protocols (EM410x, Viking, PAC) use 125kHz base so that
    // their hardcoded counter_top values (8-64 range) produce the correct
    // absolute timing. FSK protocols (HID Prox, ioProx) use 16MHz, so that
    // the subcarrier can be trimmed by single ticks (utils/fsktrim.h).
    // PSK1 protocols use a 16MHz base with counter_top=256 for
    // the 16us subcarrier period, fine enough to trim its rate (utils/psk1.h).
    // See tag_base_type.h IS_PSK1_TYPE for the list of qualifying types.
    cfg.base_clock = pwm_clk_for_type(m_tag_type);
    m_pwm_clk = cfg.base_clock;
    cfg.count_mode = NRF_PWM_MODE_UP;
    cfg.load_mode = NRF_PWM_LOAD_WAVE_FORM;
    cfg.step_mode = NRF_PWM_STEP_AUTO;

    nrfx_err_t err_code = nrfx_pwm_init(&m_broadcast, &cfg, pwm_handler);
    APP_ERROR_CHECK(err_code);
    if (fsk_loaded()) {
        fsk_prepare_seq();  // PWM0 is idle here
    }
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
    pl_swi_init();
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

    lpcomp_init();
    watch_init();
    m_ia_active = lf_ia_get_module() != NULL;
    if (m_ia_active) {
        lf_ia_sense_enable();
    } else {
        pwm_init();  // use precise hardware pwm to broadcast card id
    }
    if (is_lf_field_exists()) {
        lpcomp_event_handler(NRF_LPCOMP_EVENT_UP);
    }
}

static void lf_sense_disable(void) {
    lf_selftrim_abort();
    watch_stop();
    m_ql_pending = false;  // a measurement due in the main loop belongs to this field and this slot
    m_ql_hold = QL_HOLD_NONE;
    m_ql_field_seq++;
    m_pl.on = false;
    m_pl.n = 0;
    u1_timer_stop();
    if (m_ia_active) {
        lf_ia_sense_disable();
        m_ia_active = false;
    } else {
        nrfx_pwm_uninit(&m_broadcast);
    }
    nrfx_lpcomp_uninit();
    // Keep m_pwm_seq: lf_sense_enable() doesn't load it again
    if (m_is_lf_emulating) {
        // A field that was playing ends here, not in lf_field_lost(): without this, a switch to reader mode in a
        // field left g_is_tag_emulating set, and sleep_timer_start() never armed on battery
        g_is_tag_emulating = false;
        TAG_FIELD_LED_OFF()
    }
    m_is_lf_emulating = false;
    hfclk_release();
}

static enum {
    LF_SENSE_STATE_NONE,
    LF_SENSE_STATE_DISABLE,
    LF_SENSE_STATE_ENABLE,
} m_lf_sense_state = LF_SENSE_STATE_NONE;

// The LPCOMP and PWM interrupt handlers start and continue emulation. lf_emulation_stop() masks both until
// lf_emulation_resume(). An interrupt while the PWM restarts could start emulation on an uninitialised PWM, start it
// twice, or end it twice.
static bool lf_emulation_stop(void) {
    NRFX_IRQ_DISABLE(LPCOMP_IRQn);
    NRFX_IRQ_DISABLE(nrfx_get_irq_number(m_broadcast.p_registers));
    const bool was_emulating = m_is_lf_emulating;
    watch_stop();  // the interrupt masks above don't cover the watch's timer
    m_ql_pending = false;  // a measurement due in the main loop: lf_emulation_resume() starts the field again
    m_ql_hold = QL_HOLD_NONE;
    m_ql_field_seq++;
    m_pl.on = false;
    m_pl.n = 0;
    nrfx_pwm_stop(&m_broadcast, !u1_timer_stop());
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

bool lf_field_seen(void) {
    return m_lf_field_seen;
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

// An FSK slot's data is loading: its preset, and the nominal rate until quick learn sets a trim at a field's start
static void fsk_load_preset(void) {
    m_fsk_preset = lf_fsk_preset(tag_emulation_get_slot());
    g_lf_fsk_exact_bits = (m_fsk_preset & LF_FSK_EXACT_BITS) != 0;
    m_fsk_trim_req = 0;
    m_fsk_seq_dirty = true;  // the modulator writes nominal tops
}

static int lf_tag_data_load(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    lf_selftrim_on_load();
    // The interactive types replace the module in one step: the engine may be using the old one from an interrupt, so
    // it must never see NULL between the two.
    if (type == TAG_TYPE_HITAG2 && buffer->length >= LF_HITAG2_DATA_SIZE) {
        m_tag_type = type;
        lf_ia_set_module(lf_ia_hitag2_load(buffer->buffer));
        NRF_LOG_INFO("load lf hitag2 data finish.");
        return LF_HITAG2_DATA_SIZE;
    }

    if (type == TAG_TYPE_LF_IA_TEST && buffer->length >= LF_IA_TEST_FRAME_SIZE) {
        m_tag_type = type;
        lf_ia_set_module(lf_ia_test_module_load(buffer->buffer));
        NRF_LOG_INFO("load lf interactive test data finish.");
        return LF_IA_TEST_FRAME_SIZE;
    }

    lf_ia_set_module(NULL);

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

    if (type == TAG_TYPE_HID_PROX && buffer->length >= HIDPROX_DATA_SIZE) {
        m_tag_type = type;
        fsk_load_preset();
        // A slot holds fields but no payload if 5002 just set them, or if older firmware saved it. Build the payload
        // from the fields. This only changes RAM. The record in flash still holds only the fields until the slot's
        // data changes.
        hidprox_slot_fill_raw(buffer->buffer);
        void *codec = hidprox.alloc();
        m_pwm_seq = hidprox.modulator(codec, buffer->buffer);
        hidprox.free(codec);
        NRF_LOG_INFO("load lf hidprox data finish.");
        return HIDPROX_DATA_SIZE;
    }

    if (type == TAG_TYPE_IOPROX && buffer->length >= LF_IOPROX_TAG_ID_SIZE) {
        m_tag_type = type;
        fsk_load_preset();
        void *codec = ioprox.alloc();
        m_pwm_seq = ioprox.modulator(codec, buffer->buffer);
        ioprox.free(codec);
        NRF_LOG_INFO("load lf ioprox data finish.");
        return LF_IOPROX_TAG_ID_SIZE;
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

    if (type == TAG_TYPE_INDALA && buffer->length >= LF_INDALA_TAG_ID_SIZE) {
        m_tag_type = type;
        void *codec = indala.alloc();
        m_pwm_seq = indala.modulator(codec, buffer->buffer);
        indala.free(codec);
        NRF_LOG_INFO("load lf indala data finish.");
        return LF_INDALA_TAG_ID_SIZE;
    }

    NRF_LOG_ERROR("no valid data exists in buffer for tag type: %d.", type);
    return 0;
}

// Sizes bursts for the loaded waveform, at the clock pwm_init() picks for its type
static void update_frames_per_burst(void) {
    const size_t entries = (size_t)m_pwm_seq->length / 4u;
    uint64_t ticks = 0;
    for (size_t i = 0; i < entries; i++) {
        ticks += m_pwm_seq->values.p_wave_form[i].counter_top;
    }
    ticks *= (uint64_t)m_pwm_seq->repeats + 1u;
    const nrf_pwm_clk_t clk = pwm_clk_for_type(m_tag_type);
    const uint32_t hz = clk == NRF_PWM_CLK_1MHz ? 1000000u : clk == NRF_PWM_CLK_16MHz ? 16000000u : 125000u;
    const uint64_t frame_us = ticks * 1000000u / hz;
    // pwm_handler() reads the count between bursts, so write it once
    uint64_t n = LF_TAG_BURST_MIN_FRAMES;
    if (frame_us > 0) {
        n = ((uint64_t)LF_TAG_BURST_TARGET_MS * 1000u + frame_us - 1u) / frame_us;
    }
    if (n < LF_TAG_BURST_MIN_FRAMES) {
        n = LF_TAG_BURST_MIN_FRAMES;
    } else if (n > LF_TAG_BURST_MAX_FRAMES) {
        n = LF_TAG_BURST_MAX_FRAMES;
    }
    m_frames_per_burst = (uint16_t)n;
}

/** @brief lf card data loader
 * @param type     Refined tag type
 * @param buffer   Data buffer
 */
int lf_tag_data_loadcb(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    int ret = lf_tag_data_load(type, buffer);
    // An interactive type loads a module, not a waveform, so it has no bursts to size
    bool ia = lf_ia_get_module() != NULL;
    if (ret > 0 && !ia) {
        update_frames_per_burst();
    }
    if (ret > 0 && m_lf_sense_state == LF_SENSE_STATE_ENABLE) {
        if (ia != m_ia_active) {
            // lf_sense_enable() picks the PWM or the interactive engine, and lf_emulation_resume() restarts only the
            // PWM. So a load that changes engine turns sensing off and on, which also starts the new engine in a field
            // that's already on.
            lf_sense_disable();
            lf_sense_enable();
        } else if (!ia && (pwm_clk_for_type(m_tag_type) != m_pwm_clk || !m_is_lf_emulating || fsk_loaded())) {
            // pwm_init() picks the base clock from the tag type, but only runs when sense is enabled. Restart
            // emulation as well if it isn't running: a reader whose field is already on doesn't raise another
            // field-detect interrupt. An FSK slot restarts too: pwm_init() sets up its drive and prepares the sequence
            // for it.
            lf_emulation_resume(lf_emulation_stop());
        }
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
    return m_tag_type == TAG_TYPE_HID_PROX ? HIDPROX_DATA_SIZE : 0;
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
    uint8_t tag_id[HIDPROX_DATA_SIZE] = {0x01, 0x00, 0x00, 0x00, 0x64, 0x00, 0x00, 0x00, 0x51, 0x45, 0x00, 0x00, 0x00};
    hidprox_slot_fill_raw(tag_id);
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

int lf_tag_indala_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    return m_tag_type == TAG_TYPE_INDALA ? LF_INDALA_TAG_ID_SIZE : 0;
}

/** @brief Indala default frame: 26-bit format, FC 123, card 1337. */
bool lf_tag_indala_data_factory(uint8_t slot, tag_specific_type_t tag_type) {
    uint8_t tag_id[8] = {0xA0, 0x00, 0x00, 0x00, 0x8F, 0x49, 0xD2, 0xA1};
    return lf_tag_data_factory(slot, tag_type, tag_id, sizeof(tag_id));
}

int lf_tag_ia_test_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    return m_tag_type == TAG_TYPE_LF_IA_TEST ? LF_IA_TEST_FRAME_SIZE : 0;
}

bool lf_tag_ia_test_data_factory(uint8_t slot, tag_specific_type_t tag_type) {
    uint8_t frame[LF_IA_TEST_FRAME_SIZE] = {0xA5, 0x5A, 0xF0, 0x0F};
    return lf_tag_data_factory(slot, tag_type, frame, sizeof(frame));
}

int lf_tag_hitag2_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    return m_tag_type == TAG_TYPE_HITAG2 ? LF_HITAG2_DATA_SIZE : 0;
}

// A made-up tag: UID 01020304, reader password 0A0B0C0D, configuration 06 (Hitag 2, Manchester, password mode) with
// tag password 0E0F10, and every other page its own number repeated.
bool lf_tag_hitag2_data_factory(uint8_t slot, tag_specific_type_t tag_type) {
    uint8_t pages[LF_HITAG2_DATA_SIZE] = {
        0x01, 0x02, 0x03, 0x04,
        0x0A, 0x0B, 0x0C, 0x0D,
        0x02, 0x02, 0x02, 0x02,
        0x06, 0x0E, 0x0F, 0x10,
        0x04, 0x04, 0x04, 0x04,
        0x05, 0x05, 0x05, 0x05,
        0x06, 0x06, 0x06, 0x06,
        0x07, 0x07, 0x07, 0x07,
    };
    return lf_tag_data_factory(slot, tag_type, pages, sizeof(pages));
}

// ---------------------------------------------------------------- quick learn
// A slot with the quick-learn preset (LF_FSK_QUICK) plays at a trim learned from the reader's carrier. With LF_MOD held
// on, the carrier ripples LF_RSSI; sampled at QL_FS, about 101.3 kHz, carriers from 101 to 152 kHz alias one to one to
// 0..51 kHz. Not 100 kHz: 125 kHz is 5/4 of that, so the carrier's odd harmonics fold onto its own line, a few Hz away
// for a reader near the CU's crystal, and pull the fit by tens of ppm. At 16 MHz / 158, harmonics to the 11th land
// 3 kHz or more from the line for any carrier within 0.6 % of 125 kHz.
// The line is fitted on the longest stretch with the field on, so a pulsing reader works as a steady one. Frequency
// only, no phase. Two results within QL_AGREE_PPM10 learn the reader; QL_TRIES results without that and the field
// plays at the best guess: the trim learned before, else the last result, else none, and the next field measures
// again. Kept per slot in RAM that survives sleep, until 3120 or 3130 clears it, in ppm, so the slot's card type and
// bit timing can change.
// A field plays from its start and is never held back for a measurement: a slot that has learned a reader plays at its
// trim on the preset's drive, and one that hasn't plays LF_MOD at no trim. A measurement pauses the play once it has
// played QL_PLAY_MIN_FRAMES frames, for the capture only (about 41 ms, or 21 for the recheck). The fit runs while the
// field plays, and the play moves to the trim it gives at its next field check. Results come one per pause.
// With LF_FSK_RECHECK, a slot that has learned a reader measures QL_RECHECK_N samples in every field, and plays on at
// the learned trim if the result is within QL_RECHECK_PPM10 of it. Further off, it is another reader: the field plays
// LF_MOD until one more result agrees and learns it. No line: the learned trim. Without the recheck, a field that
// played for QL_HOLD_MS or more was probably held because it didn't read, perhaps at another reader, so the next field
// learns afresh.
// A pulsed reader's field can be too short for two frames and a recheck. A field that follows a short one within
// QL_PULSE_GAP_MS, on the same slot, after that one played at the learned trim, skips the recheck.
#define QL_MAGIC (0x514C5432u)
#define QL_SLOTS (8)
#define QL_N (4096)               // 40 ms, inside a 50 ms pulse
#define QL_MIN_N (2000)           // 20 ms of field, at least
#define QL_RECHECK_N (2048)       // 20 ms
#define QL_RECHECK_MIN_N (1600)   // 16 ms
#define QL_CC (158)               // 16 MHz / 158, about 101.3 kHz: see above
#define QL_FS (16000000.0f / QL_CC)

static uint32_t pl_ticks(uint32_t samples) {
    return samples * QL_CC;
}
#define QL_BLOCK (64)             // the on-off blocks: 0.63 ms, 15 periods of the carrier's alias
#define QL_MIN_SNR (20.0f)
#define QL_AGREE_PPM10 (114)      // 11.4 ppm
#define QL_FIELD_MIN (200)        // ADC counts: a field's level at least this
#define QL_TRIES (4)              // results in one field before it plays on a guess
#define QL_RECHECK_PPM10 (500)    // 50 ppm: results repeat to about 2 ppm, and one site's readers were 4 apart
#define QL_HOLD_MS (2000)
#define QL_PULSE_MAX_MS (300)     // a field this short may be a pulse: the watch takes 100-150 ms to see one end
#define QL_PULSE_GAP_MS (2000)    // a pulsed Paradox door reader paused 0.6-1.5 s between its trains of pulses

typedef struct {
    int32_t ppm10;       // the reader against 125 kHz on our crystal, x10, if learned
    int32_t last_ppm10;  // the last result, waiting for one that agrees
    int16_t last_snr10;
    uint16_t measures;   // results with a line
    uint16_t fails;      // measurements with no line (field too short or too weak)
    uint16_t lost;       // fields that went while measured
    uint16_t guesses;    // fields played on a guess (no two results agreed)
    uint16_t re_same;    // rechecks that matched the learned reader
    uint16_t re_new;     // rechecks that found another reader
    uint16_t re_noline;  // rechecks with no line (played at the learned trim)
    uint8_t learned;
    uint8_t have_last;
} ql_slot_t;

static __attribute__((section(".noinit_quicktrim"))) struct {
    uint32_t magic;
    ql_slot_t s[QL_SLOTS];
} m_ql;

// The PSK1 self-trim's buffers (lf_selftrim.c, utils/selftrim.c): it measures only while a PSK1 slot emulates, and
// quick learn only for an FSK slot, and a slot change stops both (lf_sense_disable()). 24 KB less RAM.
_Static_assert(LF_SELFTRIM_CAPTURE_SAMPLES >= QL_N, "quick learn's capture is the self-trim's buffer");
_Static_assert(SELFTRIM_N_MAX >= LINE_FIT_FFT_MAX, "quick learn's FFT work is the self-trim detector's buffer");
#define m_ql_cap (lf_selftrim_capture_buf())
#define m_ql_work (selftrim_work())
static volatile uint32_t m_ql_len;
static uint8_t m_ql_tries;          // results this field
static bool m_ql_agreed;            // the field can play at the learned trim
static bool m_ql_use_last;          // the recheck found another reader: its result is the guess, not the learned trim
static bool m_ql_recheck;           // this field's next measurement is the recheck
static bool m_ql_played;            // this field has played
static bool m_ql_played_learned;    // ... at the learned trim
static bool m_ql_relearn;           // the last field was held: this one learns afresh
static int16_t m_ql_offset_ppm10;   // a bench offset added to every quick-learn trim (3130 0x0F), RAM only
static uint32_t m_ql_field_t0;      // app timer ticks
static uint32_t m_ql_play_t0;
static struct {
    uint8_t slot;
    bool learned;   // it played at the learned trim
    bool unmeasured;  // it ended with a measurement still due
    uint16_t ms;    // how long it lasted
    uint32_t end;   // app timer ticks
} m_ql_prev = {.slot = 0xFF};

// The app timer counts at APP_TIMER_CLOCK_FREQ / (APP_TIMER_CONFIG_RTC_FREQUENCY + 1): sdk_config.h sets a prescaler
#define QL_MS(ticks) \
    ((uint32_t)(((uint64_t)(ticks) * 1000u * (APP_TIMER_CONFIG_RTC_FREQUENCY + 1u)) / APP_TIMER_CLOCK_FREQ))

// Test only, for the check log: from this field's start to now
static uint16_t ck_field_ms(void) {
    const uint32_t ms = QL_MS(app_timer_cnt_diff_compute(app_timer_cnt_get(), m_ql_field_t0));
    return (uint16_t)(ms > 0xFFFF ? 0xFFFF : ms);
}

// Test only, for auto's field log: from the last field's end to now. The app timer wraps (24 bits).
static uint32_t auto_gap_ms(void) {
    return QL_MS(app_timer_cnt_diff_compute(app_timer_cnt_get(), m_ql_prev.end));
}

// This slot's last field ended long ago, or the CU has slept since
static bool ql_new_visit(void) {
    return m_ql_prev.slot != tag_emulation_get_slot() || auto_gap_ms() > QL_PULSE_GAP_MS;
}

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

static bool ql_slot_learned(void) {
    return ql_slot()->learned != 0;
}

// The trim (ticks per frame) for the slot's learned ppm, or the best guess
static int16_t ql_trim(void) {
    const ql_slot_t *e = ql_slot();
    const int32_t ppm10 = ((m_ql_use_last && e->have_last) ? e->last_ppm10
                           : e->learned                     ? e->ppm10
                           : e->have_last                   ? e->last_ppm10
                                                            : 0) +
                          m_ql_offset_ppm10;
    if (ppm10 == 0) {
        return 0;
    }
    // The nominal frame, whatever trim the sequence holds. pwm_init() prepared the sequence, and fsk_sync() isn't safe
    // here: the main loop calls this while the field plays.
    const double n = (double)m_fsk_frame_ticks + m_fsk_trim_act;
    if (n <= 0) {
        return 0;
    }
    // Clamped before the cast: lf_fsk_prepare() would clamp it too, but a cast first can flip its sign
    const double lim = n * (LF_FSK_TRIM_MAX_PPM * 1e-6);
    double t = n * (1.0 - 1.0 / (1.0 + (double)ppm10 * 1e-7));
    t = t > lim ? lim : t < -lim ? -lim : t;
    t = t > INT16_MAX ? INT16_MAX : t < INT16_MIN ? INT16_MIN : t;
    return (int16_t)lround(t);
}

// This field follows a pulse of the same reader
static bool ql_pulsed(void) {
    return m_ql_prev.slot == tag_emulation_get_slot() && m_ql_prev.learned && m_ql_prev.ms <= QL_PULSE_MAX_MS &&
           QL_MS(app_timer_cnt_diff_compute(app_timer_cnt_get(), m_ql_prev.end)) <= QL_PULSE_GAP_MS;
}

static void fl_flag(uint8_t flags);
static void fl_end_flag(uint8_t flag);
static void fl_result(int32_t ppm10);
#define FL_TRIM_ONLY 0x01     // played at a learned trim, with no phase measurement (every quick-learn field)
#define FL_QUICK 0x02
#define FL_MEASURED 0x04
#define FL_RECHECK 0x08
#define FL_LEARNED 0x10       // two results agreed in this field
#define FL_NEW_READER 0x20    // the recheck found another reader
#define FL_GUESS 0x40         // played on a guess
#define FL_RECHECK_SAME 0x80  // the recheck matched the learned reader

// Sets the trim and drive for ql_apply() or a field's start. With a trim (learned, or the guess), the preset's drive.
// Without one, LF_MOD at no trim: LF_MOD reads at any trim, and U1 at a trim that doesn't match the reader reads badly
// (at no trim, nothing from a Proxmark 1 % off).
static void ql_choose(bool trimmed) {
    m_ql_next_trim = trimmed ? ql_trim() : 0;
    m_ql_next_drive = trimmed && fsk_wants_u1() ? LF_FSK_DRIVE_U1 : LF_FSK_DRIVE_LFMOD;
}

// Auto's stock turn (m_auto): LF_MOD, with looks only until the slot has learned a reader. It plays at the learned trim
// once this field's looks have confirmed or learned the reader, and at no trim before that. A trim from another reader
// can put stock's bit timing further off than no trim does.
static void auto_stock_locked(void) {
    m_pl.learning = auto_mode() == AUTO_ALT && !ql_slot_learned();
    m_pl.check = 0;
    const bool trim = (m_auto.measured || (m_auto.flags & AUTO_TRIM_STOCK)) && ql_slot_learned();
    m_ql_next_trim = trim ? ql_trim() : 0;
    m_ql_next_drive = LF_FSK_DRIVE_LFMOD;
    m_auto.stock_trimmed |= trim;
}

// Auto, in the main loop: a field that stays on swaps drive, once the slot has learned. The turns grow
// (AUTO_SWAP_FRAMES_MAX).
static void auto_swap(void) {
    if (!m_auto.field || auto_mode() != AUTO_ALT || !m_is_lf_emulating || !fsk_quick() || !m_pl.on || m_pl.learning ||
            !ql_slot_learned() || m_ql_hold != QL_HOLD_NONE || m_fsk_frame_ticks == 0) {
        return;
    }
    // Stock stops at once, so it plays a quarter frame more: its last frame is then followed by the next one's preamble.
    // U1 is asked half a frame early, during its last burst, and stops at that burst's end.
    const uint32_t grown = (uint32_t)AUTO_SWAP_FRAMES << (m_auto.field_swaps / 2);
    const uint32_t frames = grown < AUTO_SWAP_FRAMES_MAX ? grown : AUTO_SWAP_FRAMES_MAX;
    const uint32_t quarters = fsk_on_u1() ? frames * 4u - 2u : frames * 4u + 1u;
    const uint32_t need_ms = quarters * m_fsk_frame_ticks / 64000u + 1u;
    CRITICAL_REGION_ENTER();
    const uint32_t played_ms = QL_MS(app_timer_cnt_diff_compute(app_timer_cnt_get(), m_ql_resume_t));
    if (played_ms >= need_ms) {
        if (fsk_on_u1()) {
            auto_stock_locked();
        } else {
            ql_choose(true);
            m_pl.check = 0;
        }
        m_auto.cur_u1 = !m_auto.cur_u1;
        m_auto_log.swaps++;
        m_auto.field_swaps += m_auto.field_swaps < 15;
        ql_apply_locked();
    }
    CRITICAL_REGION_EXIT();
}

// At a field check with QL_HOLD_APPLY (pwm_handler(), PWM0 stopped). The caller plays on.
static void ql_apply(void) {
    m_fsk_trim_req = m_ql_next_trim;
    fsk_drive_set(m_ql_next_drive);
    m_ql_hold = QL_HOLD_NONE;
    m_ql_resume_t = app_timer_cnt_get();
    m_ql_frames = 0;
}

// At a field's start (LPCOMP IRQ). Chooses what the field plays at once (ql_choose()), and returns true if the field
// also needs a measurement.
static bool ql_field_start(void) {
    ql_slot_t *e = ql_slot();
    m_ql_tries = 0;
    m_ql_agreed = false;
    m_ql_use_last = false;
    m_ql_recheck = false;
    m_ql_field_t0 = app_timer_cnt_get();
    uint8_t flags = FL_TRIM_ONLY | FL_QUICK;
    bool measure = !e->learned;
    if (e->learned && (m_fsk_preset & LF_FSK_RECHECK)) {
        if (ql_pulsed()) {
            fl_end_flag(FL_END_PULSE_SKIP);
        } else {
            m_ql_recheck = true;
            measure = true;
            flags |= FL_RECHECK;
        }
    } else if (e->learned && m_ql_relearn) {
        e->have_last = 0;  // a new pair; the trim learned before stays the guess
        measure = true;
    }
    m_ql_relearn = false;
    if (measure) {
        flags |= FL_MEASURED;
    }
    m_ql_due = measure;
    m_ql_min_frames = (m_ql_prev.slot == tag_emulation_get_slot() && m_ql_prev.unmeasured &&
                       QL_MS(app_timer_cnt_diff_compute(m_ql_field_t0, m_ql_prev.end)) <= QL_PULSE_GAP_MS)
                          ? QL_PLAY_SHORT_FRAMES
                          : QL_PLAY_MIN_FRAMES;
    // A learned slot plays at its trim until a measurement says the reader is another. A slot with none plays LF_MOD.
    ql_choose(e->learned != 0);
    m_ql_played = true;
    m_ql_played_learned = e->learned != 0;
    m_ql_play_t0 = m_ql_field_t0;
    fl_flag(flags);
    return measure;
}

// At a field's end
static void ql_field_end(void) {
    if (!fsk_quick()) {
        return;
    }
    const uint32_t now = app_timer_cnt_get();
    if (m_ql_played && !(m_fsk_preset & LF_FSK_RECHECK) &&
            QL_MS(app_timer_cnt_diff_compute(now, m_ql_play_t0)) >= QL_HOLD_MS) {
        m_ql_relearn = true;
    }
    const uint32_t ms = QL_MS(app_timer_cnt_diff_compute(now, m_ql_field_t0));
    if (m_auto.field) {
        m_auto.field = false;
        const uint8_t k = (uint8_t)(m_auto_log.total % AUTO_LOG_N);
        m_auto_log.e[k].flags = (uint8_t)(m_auto.start_u1 | (m_auto.stock_trimmed << 1) |
                                            (m_auto_log.offsets << 2) | (m_auto.field_swaps << 4));
        m_auto_log.e[k].ms = (uint16_t)(ms > 0xFFFF ? 0xFFFF : ms);
        m_auto_log.e[k].gap_ms = m_auto.gap_ms;
        m_auto_log.total++;
        if (ms * 16000u >= m_fsk_frame_ticks || (m_auto.flags & AUTO_EVERY_FIELD)) {
            // From the turn the field started on, not the drive it ended on: a field just over two frames swaps
            // at its very end (the wall reader's 87 ms), and every field would start on the same drive
            m_auto.turn_u1 = !m_auto.start_u1;
        } else {
            m_auto_log.polls++;
        }
    }
    m_ql_prev.slot = tag_emulation_get_slot();
    m_ql_prev.learned = m_ql_played_learned;
    m_ql_prev.ms = (uint16_t)(ms > 0xFFFF ? 0xFFFF : ms);
    m_ql_prev.end = now;
    m_ql_prev.unmeasured = m_ql_due;
}

static void ql_adc_cb(nrf_saadc_value_t *v, size_t n) {
    const uint32_t room = QL_N - m_ql_len;
    const uint32_t k = n < room ? n : room;
    memcpy(m_ql_cap + m_ql_len, v, k * sizeof(int16_t));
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
        if (m[b] > top) {
            top = m[b];
        }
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

// The reader's carrier period in ticks, from the trim in the sequence: a frame of nominal whole carrier cycles plays in
// m_fsk_frame_ticks ticks
static double u1_period(void) {
    const double frame = (double)m_fsk_frame_ticks, nominal = frame + (double)m_fsk_trim_act;
    return frame > 0.0 ? (double)LF_FSK_TICKS_PER_CYCLE * frame / nominal : (double)LF_FSK_TICKS_PER_CYCLE;
}

// Places a crest of the carrier on the count, in m_u1_phase, from n samples at QL_FS from x, sample 0 at count t0. The
// carrier is QL_FS above the line its ripple aliases to, and the line has the carrier's phase at the sample times.
static void u1_crest(const int16_t *x, uint32_t n, uint32_t t0, double period) {
    const float line_hz = (float)(16000000.0 / period - (double)QL_FS);
    const double mid = (double)t0 + (double)((n - 1u) / 2u) * QL_CC;
    m_u1_phase.crest = mid - (double)line_phase(x, n, line_hz, QL_FS) / 6.283185307179586 * period;
    m_u1_phase.period = period;
    m_u1_phase.ok = true;
    ql_count(&m_u1_dbg.phases);
}

// n samples of LF_RSSI at QL_FS into buf, sample 0 at count *t0. The caller holds LF_MOD on. Runs in the LPCOMP and PWM
// handlers, which the battery timer doesn't interrupt, and puts the SAADC back as it found it. False if it can't take
// the SAADC or the capture doesn't finish.
static bool u1_capture_into(int16_t *buf, uint32_t n, uint32_t *t0) {
    if (lf_adc_claimed() || m_watch.on) {
        return false;
    }
    watch_take_saadc();
    nrf_saadc_continuous_mode_enable(QL_CC);
    nrf_saadc_buffer_init(buf, n);
    nrf_saadc_event_clear(NRF_SAADC_EVENT_STARTED);
    nrf_saadc_event_clear(NRF_SAADC_EVENT_END);
    nrf_saadc_task_trigger(NRF_SAADC_TASK_START);
    for (int i = 0; i < 1000 && !nrf_saadc_event_check(NRF_SAADC_EVENT_STARTED); i++) {
    }
    *t0 = u1_sample_at();
    // *t0 is still ahead of the count here
    while (!nrf_saadc_event_check(NRF_SAADC_EVENT_END) &&
           (int32_t)(u1_now() - *t0) < (int32_t)((n + 8u) * QL_CC)) {
    }
    const bool done = nrf_saadc_event_check(NRF_SAADC_EVENT_END);
    nrfx_ppi_channel_disable(m_u1.sample);
    watch_put_saadc();
    return done;
}

// want samples of LF_RSSI at QL_FS into m_ql_cap, in the main loop, with LF_MOD on (a constant load) and the play
// stopped. If the slot can play U1, sample 0 is at count *t0. Sets *at and *n to the longest stretch with the field on.
// False if the SAADC is someone else's or the field watch's, or the capture didn't finish.
static bool ql_capture(uint32_t want, uint32_t *t0, uint32_t *at, uint32_t *n) {
    *t0 = 0;
    *at = 0;
    *n = 0;
    if (lf_adc_claimed() || m_watch.on) {
        return false;
    }
    nrf_gpio_pin_set(LF_MOD);
    bsp_delay_ms(1);
    m_ql_len = 0;
    register_lf_adc_callback_input(ql_adc_cb, LF_WATCH_INPUT, NRF_SAADC_ACQTIME_5US);
    nrf_saadc_continuous_mode_enable(QL_CC);
    const bool timed = fsk_wants_u1();  // a burst can start from this capture's crest
    if (timed) {
        *t0 = u1_sample_at();
    } else {
        nrf_saadc_task_trigger(NRF_SAADC_TASK_SAMPLE);
    }
    const uint32_t ms_max = want / 100u + 20u;
    for (uint32_t ms = 0; ms < ms_max && m_ql_len < want; ms++) {
        bsp_delay_ms(1);
        bsp_wdt_feed();
    }
    nrf_saadc_continuous_mode_disable();
    if (timed) {
        nrfx_ppi_channel_disable(m_u1.sample);
    }
    unregister_lf_adc_callback();
    ANT_NO_MOD();
    if (m_ql_len < want) {
        return false;
    }
    ql_longest_on(m_ql_cap, want, at, n);
    return true;
}

// Fits the reader's carrier in m_ql_cap[at, at + n), in the main loop while the field plays. Sets *hz to the line's
// frequency. False if there was no line to fit.
static bool ql_fit(uint32_t at, uint32_t n, uint32_t min_n, int32_t *ppm10, int16_t *snr10, float *hz) {
    if (n < min_n) {
        return false;
    }
    float snr;
    m_ql_fitting = true;
    const float a = line_fit(m_ql_cap + at, n, QL_N, QL_FS, 2000.0f, m_ql_work, &snr);
    m_ql_fitting = false;
    pl_kick();  // looks that came during the fit
    if (a <= 0.0f || snr < QL_MIN_SNR) {
        return false;
    }
    *ppm10 = (int32_t)lround((((double)QL_FS + a) / 125000.0 - 1.0) * 1e7);
    if (labs(*ppm10) > (long)LF_FSK_TRIM_MAX_PPM * 10) {
        return false;  // further off than the trim reaches: not a reader we can follow, or not a carrier
    }
    *snr10 = (int16_t)lrintf(snr * 10.0f);
    *hz = a;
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

static inline void ql_count(uint16_t *c) {
    if (*c < 0xFFFF) {
        (*c)++;
    }
}

// Asks the play to stop at its next field check, in pwm_handler(), for hold. Call with interrupts masked. A
// measurement waits until the field has played m_ql_min_frames frames. U1 plays in bursts, and pwm_handler()
// counts their frames and stops at the first burst's end that reaches it. LF_MOD plays without an end while the
// watch is trusted, so it is stopped here once its time has passed, and at once for QL_HOLD_APPLY.
static void ql_ask_locked(uint8_t hold) {
    if (!m_is_lf_emulating || m_ql_hold != QL_HOLD_NONE) {
        return;
    }
    if (fsk_on_u1()) {
        m_ql_hold = hold;
        return;
    }
    const uint32_t played_ms = QL_MS(app_timer_cnt_diff_compute(app_timer_cnt_get(), m_ql_resume_t));
    if (hold == QL_HOLD_MEASURE && played_ms < m_ql_min_frames * m_fsk_frame_ticks / 16000u + 1u) {
        return;
    }
    m_ql_hold = hold;
    if (m_watch.on && !m_watch.paused) {
        m_watch.paused = true;  // the watch leaves the stop to pwm_handler()
        m_watch.stop_was_absent = false;
    }
    // Only a PWM that is still playing: a stopped one raises no STOPPED, and pwm_handler() already has one to handle
    if (!nrfx_pwm_is_stopped(&m_broadcast) && !nrf_pwm_event_check(m_broadcast.p_registers, NRF_PWM_EVENT_STOPPED)) {
        nrfx_pwm_stop(&m_broadcast, false);
    }
}

// Plays on at ql_choose()'s trim and drive, at the next field check, if they differ from the play's. Call with
// interrupts masked.
static void ql_apply_locked(void) {
    if (m_ql_next_trim != m_fsk_trim_req || m_ql_next_drive != m_fsk_drive) {
        ql_ask_locked(QL_HOLD_APPLY);
    }
}

// A measurement's result, in the main loop with interrupts masked. same: the field measured is still on. Updates the
// slot's pair, then, in the same field, what it plays and whether it measures again.
static void ql_result(ql_slot_t *e, bool same, bool recheck, bool line, int32_t ppm10, int16_t snr10) {
    if (line) {
        ql_count(&e->measures);
        if (same) {
            fl_result(ppm10);
        }
        if (recheck && e->learned && abs(ppm10 - e->ppm10) <= QL_RECHECK_PPM10) {
            ql_count(&e->re_same);
            if (same) {
                fl_flag(FL_RECHECK_SAME);
                m_ql_agreed = true;  // the learned reader
            }
        } else {
            if (recheck && e->have_last && abs(ppm10 - e->last_ppm10) <= QL_AGREE_PPM10) {
                // The reader the last recheck found, again: a field too short for a pair still learns it
                ql_count(&e->re_new);
                e->ppm10 = (ppm10 + e->last_ppm10) / 2;
                e->learned = 1;
                if (same) {
                    fl_flag(FL_NEW_READER | FL_LEARNED);
                    m_ql_agreed = true;
                    m_ql_use_last = false;
                }
            } else if (recheck) {
                ql_count(&e->re_new);
                if (same) {
                    fl_flag(FL_NEW_READER);
                    m_ql_use_last = true;  // a pair starts with this result; the old trim is no longer the guess
                }
            } else if (e->have_last && abs(ppm10 - e->last_ppm10) <= QL_AGREE_PPM10) {
                e->ppm10 = (ppm10 + e->last_ppm10) / 2;
                e->learned = 1;
                if (same) {
                    m_ql_agreed = true;
                    m_ql_use_last = false;
                    fl_flag(FL_LEARNED);
                }
            }
            e->last_ppm10 = ppm10;
            e->last_snr10 = snr10;
            e->have_last = 1;
        }
    } else {
        ql_count(&e->fails);
        if (recheck) {
            ql_count(&e->re_noline);
            if (same) {
                m_ql_agreed = true;  // no line: the learned trim, as without the recheck
            }
        }
    }
    if (!same) {
        return;
    }
    m_ql_tries++;
    if (!m_ql_agreed && m_ql_tries < QL_TRIES) {
        m_ql_pending = true;  // measure again after the next stretch of play
        if (m_ql_use_last) {
            // Another reader than the learned one: LF_MOD until a pair agrees
            m_ql_played_learned = false;
            ql_choose(false);
            ql_apply_locked();
        }
        return;
    }
    if (!m_ql_agreed) {
        ql_count(&e->guesses);
        fl_flag(FL_GUESS);
    }
    m_ql_played_learned = e->learned && !m_ql_use_last;
    ql_choose(e->learned || e->have_last);
    ql_apply_locked();
}

// The slope of phase (cycles) against time (s) over looks 0..n-1, weighted against prior (Hz) with variance var_p.
static double pl_slope(const double *t, const double *u, uint8_t n, double prior, double var_p, double var_ph) {
    double tm = 0, um = 0;
    for (uint8_t k = 0; k < n; k++) {
        tm += t[k];
        um += u[k];
    }
    tm /= n;
    um /= n;
    double sxx = 0, sxu = 0;
    for (uint8_t k = 0; k < n; k++) {
        sxx += (t[k] - tm) * (t[k] - tm);
        sxu += (t[k] - tm) * (u[k] - um);
    }
    if (sxx <= 0) {
        return prior;
    }
    const double w = sxx / var_ph;
    return (sxu / sxx * w + prior / var_p) / (w + 1.0 / var_p);
}

// The reader's frequency from n looks: the first's own line, then each look's phase at that frequency, moved by whole
// cycles to the prediction from the looks already placed, and a straight line through them. Sets *ppm10, the worst
// look's distance from the line in ticks, and the first look's own ppm10. False if the first look has no line.
static bool pl_solve(const int16_t *x, const uint32_t *t0, const uint8_t *len, uint8_t n, int32_t *ppm10,
                     double *resid, int32_t *rough10, const int32_t *prior10, bool *used_prior) {
    float snr;
    const float a = line_fit(x, PL_START_N, 256, QL_FS, 2000.0f, m_ql_work, &snr);
    if (a <= 0.0f || snr < PL_MIN_SNR_DB) {
        return false;
    }
    double f_rough = (double)QL_FS + a;
    *rough10 = (int32_t)lround((f_rough / 125000.0 - 1.0) * 1e7);
    double sd_ppm = PL_ROUGH_SD_PPM;
    *used_prior = prior10 != NULL && labs(*rough10 - *prior10) <= PL_PRIOR_WIN_PPM10;
    if (*used_prior) {
        f_rough = 125000.0 * (1.0 + *prior10 / 1e7);
        sd_ppm = PL_PRIOR_SD_PPM;
    }
    const double var_p = (sd_ppm * 1e-6 * 125000.0) * (sd_ppm * 1e-6 * 125000.0);
    const double var_ph = (PL_LOOK_SD_TICKS / 16e6 * 125000.0) * (PL_LOOK_SD_TICKS / 16e6 * 125000.0);
    double mid[PL_LOOKS], ph[PL_LOOKS], un[PL_LOOKS];
    for (uint8_t k = 0; k < n; k++) {
        mid[k] = ((double)(uint32_t)(t0[k] - t0[0]) + (double)((len[k] - 1u) / 2u) * QL_CC) / 16e6;
    }
    // Start from the two neighbours closest in time. If auto starts a field on stock, the second look comes about 0.23 s
    // after the first. A whole cycle over that gap is 35 ppm, and a first look 16 ppm off was placed a cycle wrong.
    uint8_t first = 0;
    for (uint8_t k = 1; k + 1u < n; k++) {
        if (mid[k + 1] - mid[k] < mid[first + 1] - mid[first]) {
            first = k;
        }
    }
    double f = f_rough;
    *resid = 0;
    for (int it = 0; it < 2; it++) {
        const int16_t *q = x;
        for (uint8_t k = 0; k < n; k++) {
            const double th = line_phase(q, len[k], (float)(f - (double)QL_FS), QL_FS);
            double p = th / 6.283185307179586 - f * mid[k];
            if (k == 0) {
                p += PL_START_BIAS16 / 16.0 / 16e6 * f;
            }
            ph[k] = p - floor(p);
            q += len[k];
        }
        uint8_t lo = first, hi = first;  // the looks placed so far
        un[first] = ph[first];
        while (lo > 0 || hi < n - 1u) {
            const uint8_t k = hi < n - 1u ? hi + 1u : lo - 1u;
            const uint8_t m = hi - lo + 1u;
            double tm = 0, um = 0;
            for (uint8_t j = lo; j <= hi; j++) {
                tm += mid[j];
                um += un[j];
            }
            tm /= m;
            um /= m;
            const double pred = um + pl_slope(mid + lo, un + lo, m, f_rough - f, var_p, var_ph) * (mid[k] - tm);
            un[k] = ph[k] + round(pred - ph[k]);
            if (k > hi) {
                hi = k;
            } else {
                lo = k;
            }
        }
        const double s = pl_slope(mid, un, n, f_rough - f, var_p, var_ph);
        double tm = 0, um = 0;
        for (uint8_t k = 0; k < n; k++) {
            tm += mid[k];
            um += un[k];
        }
        tm /= n;
        um /= n;
        *resid = 0;
        for (uint8_t k = 0; k < n; k++) {
            const double r = fabs(un[k] - (um + s * (mid[k] - tm))) / f * 16e6;
            *resid = r > *resid ? r : *resid;
        }
        f += s;
    }
    *ppm10 = (int32_t)lround((f / 125000.0 - 1.0) * 1e7);
    return labs(*ppm10) <= (long)LF_FSK_TRIM_MAX_PPM * 10;
}

// A long look (pl_learn_look()) at ppm10: the learned reader, or a new one, which it learns
static void pl_learn(int32_t ppm10) {
    ql_slot_t *e = ql_slot();
    ql_count(&e->measures);
    if (e->learned && abs(ppm10 - e->ppm10) <= QL_RECHECK_PPM10) {
        ql_count(&e->re_same);
        if (m_pl.range0 >= PL_WEAK_RANGE) {
            e->ppm10 = ppm10;
        }
        return;
    }
    if (e->learned) {
        ql_count(&e->re_new);
    }
    e->ppm10 = ppm10;
    e->last_ppm10 = ppm10;
    e->have_last = 1;
    e->learned = 1;
    m_pl_dbg.direct++;
}

// Phase learn's long look, in the LPCOMP and PWM handlers with the play stopped and LF_MOD held on. Learns or confirms
// the reader, and leaves the look's end as the field's first look. False if it learned nothing: a weak field, no line,
// or a carrier that changed during the look (a field that came up, went, or restarted).
static bool pl_learn_look(void) {
    // Quick learn's buffers. This can interrupt pl_solve(), which uses the first 256 floats of the work buffer, and
    // ql_fit(), which uses all of both.
    if (m_ql_fitting) {
        return false;
    }
    int16_t *const x = m_ql_cap;
    float *const work = m_ql_work + 256;
    uint32_t t0;
    if (!u1_capture_into(x, PL_LEARN_N, &t0)) {
        return false;
    }
    ql_count(&m_pl_dbg.longs);
    pl_first_look(x + PL_LEARN_N - PL_START_N, t0 + pl_ticks(PL_LEARN_N - PL_START_N));
    ql_count(&m_pl_dbg.long_refused);  // taken back below
    const uint16_t first = pl_ripple(x, PL_BLOCK_N);
    const uint16_t range = first < m_pl.range0 ? first : m_pl.range0;
    if (range < PL_LEARN_WEAK_RANGE) {
        lk_note(1, 0, range, 0, 0);
        return false;
    }
    const uint32_t c0 = DWT->CYCCNT;
    float snr;
    const float hz = line_fit(x, PL_BLOCK_N, 256, QL_FS, 2000.0f, work, &snr);  // rough: the first block's
    if (hz <= 0.0f || snr < PL_MIN_SNR_DB) {
        lk_note(1, snr, range, 0, 0);
        return false;
    }
    // The blocks' phases at hz, in turns, and the slope of a straight line through them
    float u[4];
    for (uint32_t b = 0; b < 4; b++) {
        u[b] = line_phase(x + b * PL_BLOCK_N, PL_BLOCK_N, hz, QL_FS) / 6.2831853f -
               hz / QL_FS * (float)(b * PL_BLOCK_N);
        u[b] -= b == 0 ? 0.0f : roundf(u[b] - u[b - 1]);
    }
    const float slope = (3.0f * (u[3] - u[0]) + u[2] - u[1]) / 10.0f;
    const float mid = (u[0] + u[1] + u[2] + u[3]) / 4.0f;
    float lo = 0.0f, hi = 0.0f;
    for (uint32_t b = 0; b < 4; b++) {
        const float d = u[b] - mid - slope * ((float)b - 1.5f);
        lo = d < lo ? d : lo;
        hi = d > hi ? d : hi;
    }
    const double line_hz = (double)hz + (double)slope * (double)QL_FS / PL_BLOCK_N;
    const int32_t ppm10 = (int32_t)lround((((double)QL_FS + line_hz) / 125000.0 - 1.0) * 1e7);
    m_pl_dbg.fit_us = (uint16_t)((DWT->CYCCNT - c0) / 64u);
    const float spread = (hi - lo) * LF_FSK_TICKS_PER_CYCLE;
    const bool bad = spread > PL_LEARN_SPREAD_TICKS || labs(ppm10) > (long)LF_FSK_TRIM_MAX_PPM * 10;
    lk_note(bad, snr, range, ppm10, spread);
    if (bad) {
        return false;
    }
    m_pl_dbg.long_refused--;
    const uint32_t us = (u1_now() - m_u1.t_on) / U1_TICKS_US;
    m_pl_dbg.learn_us = (uint16_t)(us > 0xFFFF ? 0xFFFF : us);
    pl_learn(ppm10);
    return true;
}

// After a long look between bursts that learned or confirmed the reader, in the PWM handler. The field check that
// follows plays on at the learned trim.
static void pl_settle(void) {
    m_pl.learning = false;
    m_pl.settled = true;
    m_auto.measured = true;
    m_ql_use_last = false;
    m_ql_played_learned = true;
    ql_choose(true);
    m_ql_hold = QL_HOLD_APPLY;
}

// Whether the field's first look is far from the learned reader (PL_FAR_PPM): the carrier's phase at the learned
// frequency moves between the look's two halves. A weak look can't tell.
static bool pl_far(void) {
    if (m_pl.range0 < PL_LEARN_WEAK_RANGE) {
        return false;
    }
    const uint32_t c0 = DWT->CYCCNT;
    const uint32_t h = PL_START_N / 2;
    const float carrier = 125000.0f * (1.0f + (float)ql_slot()->ppm10 / 1e7f);
    const float hz = (float)(125000.0 * (1.0 + ql_slot()->ppm10 / 1e7) - (double)QL_FS);
    // Of the differences between neighbours, which leave out a slow change of the detector's level. Both halves' phases
    // move by the same amount.
    int16_t d[PL_START_N];
    for (uint32_t k = 0; k + 1 < PL_START_N; k++) {
        d[k] = (int16_t)(m_pl.x[k + 1] - m_pl.x[k]);
    }
    d[PL_START_N - 1] = 0;
    float turn = (line_phase(d + h, h, hz, QL_FS) - line_phase(d, h, hz, QL_FS)) / 6.2831853f -
                 hz / QL_FS * (float)h;
    turn -= roundf(turn);
    const float ppm = turn * QL_FS / (float)h / carrier * 1e6f;
    m_pl_dbg.far_us = (uint16_t)((DWT->CYCCNT - c0) / 64u);
    m_pl_dbg.far_ppm = (int16_t)lrintf(ppm);
    lk_note(2, 0, m_pl.range0, (int32_t)lrintf(ppm * 10.0f), 0);
    const float limit = PL_FAR_PPM_COUNTS / (float)m_pl.range0;
    if (fabsf(ppm) <= (limit > PL_FAR_PPM ? limit : PL_FAR_PPM)) {
        return false;
    }
    ql_count(&m_pl_dbg.far);
    return true;
}

// A result from a learned slot's looks, with interrupts masked. It confirms the learned reader, or sends the field to
// stock and the long look. same: the field it came from still plays.
static void pl_result(ql_slot_t *e, bool same, uint8_t n, bool line_ok, int32_t ppm10, bool weak) {
    ql_count(&e->measures);
    m_pl_dbg.results++;
    if (!line_ok) {
        // The looks don't sit on a line. A reader that turned its field off and on faster than the CU saw restarts its
        // carrier at another phase, and a line across the restart is off by up to a few ppm a cycle.
        m_pl_dbg.refused++;
        return;
    }
    if (same) {
        fl_result(ppm10);
    }
    if (!e->learned || m_pl.learning) {
        return;  // the long look decides
    }
    if (abs(ppm10 - e->ppm10) <= QL_RECHECK_PPM10) {
        ql_count(&e->re_same);
        m_pl_dbg.same++;
        if (n >= 3 && !weak && abs(ppm10 - e->ppm10) >= PL_REFINE_PPM10) {
            e->ppm10 = ppm10;  // from the next swap or field
        }
        if (same) {
            fl_flag(FL_RECHECK_SAME);
            m_auto.measured = true;
            m_pl.check = 0;
        }
        return;
    }
    if (weak) {
        m_pl_dbg.weak++;
        return;
    }
    if (same) {
        fl_flag(FL_NEW_READER);
        m_auto.measured = false;
        m_pl.learning = true;
        m_pl.look = !fsk_on_u1();  // a stock play stops for it now
        m_pl.retry = 2;
        m_pl.check = 0;
        m_ql_played_learned = false;
        ql_choose(false);
        ql_ask_locked(QL_HOLD_APPLY);  // also from an untrimmed stock play, which has no end to look at
    }
}

// In the software interrupt only: works out the looks at 2 and 3, the first time it finds 2 or more, and at the field's
// end
static void pl_process(void) {
    static int16_t x[sizeof(m_pl.x) / sizeof(m_pl.x[0])];
    uint32_t t0[PL_LOOKS];
    uint8_t len[PL_LOOKS];
    uint8_t n;
    uint32_t seq, cyc0;
    bool due, weak;
    CRITICAL_REGION_ENTER();
    weak = m_pl.range0 < PL_WEAK_RANGE;
    n = m_pl.n;
    seq = m_pl.seq;
    cyc0 = m_pl.cyc0;
    // The first time too: looks that came while the interrupt waited. Not while ql_fit() holds the work buffer: it asks
    // again when it's done.
    due = !m_ql_fitting && n >= 2 && n > m_pl.solved &&
          (n <= 3 || !m_pl.on || m_pl.solved == 0);
    if (due) {
        m_pl.solved = n;
        memcpy(x, m_pl.x, sizeof(x));
        memcpy(t0, m_pl.t0, sizeof(t0));
        memcpy(len, m_pl.len, sizeof(len));
    }
    CRITICAL_REGION_EXIT();
    if (!due) {
        return;
    }
    int32_t ppm10 = 0, rough10 = 0, prior10 = 0;
    double resid = 0;
    bool have_prior, used_prior = false;
    CRITICAL_REGION_ENTER();
    const ql_slot_t *ep = ql_slot();
    have_prior = ep->learned != 0;
    prior10 = ep->ppm10;
    CRITICAL_REGION_EXIT();
    const uint32_t c0 = DWT->CYCCNT;
    const bool ok = pl_solve(x, t0, len, n, &ppm10, &resid, &rough10, have_prior ? &prior10 : NULL, &used_prior);
    const uint32_t c1 = DWT->CYCCNT;
    CRITICAL_REGION_ENTER();
    const uint32_t us = (c1 - c0) / 64u;
    m_pl_dbg.solve_us = (uint16_t)(us > 65535u ? 65535u : us);
    m_pl_dbg.solve_max_us = m_pl_dbg.solve_us > m_pl_dbg.solve_max_us ? m_pl_dbg.solve_us : m_pl_dbg.solve_max_us;
    if (seq == m_ql_field_seq) {
        m_pl_dbg.at_ms = pl_ms_since(cyc0, c1);
    }
    m_pl_dbg.last_n = n;
    m_pl_dbg.last_resid16 = (uint16_t)(resid * 16.0 > 65535.0 ? 65535 : lround(resid * 16.0));
    m_pl_dbg.last_rough10 = rough10;
    m_pl_dbg.last_ppm10 = ppm10;
    m_pl_dbg.prior += used_prior;
    ql_slot_t *e = ql_slot();
    if (!ok) {
        m_pl_dbg.fails++;
        ql_count(&e->fails);
    } else {
        const bool same = seq == m_ql_field_seq && m_pl.on && m_is_lf_emulating;
        pl_result(e, same, n, resid <= PL_RESID_MAX_TICKS, ppm10, weak);
    }
    CRITICAL_REGION_EXIT();
}

void PL_SWI_IRQHandler(void) {
    pl_process();
}

// In the main loop: stops a stock play that has gone m_pl.retry frames with nothing learned, for another long look
static void pl_look_again(void) {
    if (!m_pl.on || !m_pl.learning || !m_is_lf_emulating || fsk_on_u1() || m_ql_hold != QL_HOLD_NONE ||
            m_fsk_frame_ticks == 0) {
        return;
    }
    // A quarter frame more, as auto_swap() gives a stock turn
    const uint32_t need_ms = (m_pl.retry * 4u + 1u) * m_fsk_frame_ticks / 64000u + 1u;
    CRITICAL_REGION_ENTER();
    if (m_pl.on && m_pl.learning && QL_MS(app_timer_cnt_diff_compute(app_timer_cnt_get(), m_ql_resume_t)) >= need_ms) {
        m_pl.look = true;
        ql_ask_locked(QL_HOLD_APPLY);
    }
    CRITICAL_REGION_EXIT();
}

void lf_tag_em_quick_process(void) {
    pl_look_again();
    auto_swap();
    if (!m_ql_pending || m_ql_hold == QL_HOLD_APPLY) {
        return;
    }
    if (m_lf_sense_state != LF_SENSE_STATE_ENABLE) {
        m_ql_pending = false;
        return;
    }
    if (m_ql_hold == QL_HOLD_NONE) {
        CRITICAL_REGION_ENTER();
        ql_ask_locked(QL_HOLD_MEASURE);
        CRITICAL_REGION_EXIT();
        return;
    }
    if (m_ql_hold != QL_HOLD_HELD) {
        return;
    }
    // The play is stopped, and the field and its interrupts wait for this function
    m_ql_pending = false;
    const uint32_t seq = m_ql_field_seq;
    ql_slot_t *e = ql_slot();
    const bool recheck = m_ql_recheck;
    m_ql_recheck = false;
    uint32_t t0, at, n;
    const bool captured = ql_capture(recheck ? QL_RECHECK_N : QL_N, &t0, &at, &n);
    if (!ql_field_present()) {
        ql_count(&e->lost);
        m_fl_pause = FL_END_MEASURING;
        // lf_field_lost() and lf_play() are written for the LPCOMP, PWM and app timer interrupts' priority, where none
        // interrupts another. Here in the main loop they would, so those interrupts wait: a field that comes back
        // during lf_field_lost() is seen once it has re-armed LPCOMP, and the battery timer can't take the SAADC
        // halfway through watch_start().
        CRITICAL_REGION_ENTER();
        lf_field_lost();
        CRITICAL_REGION_EXIT();
        return;
    }
    m_ql_due = false;
    // The next U1 burst's phase, from the end of the capture, at the trim it plays
    if (captured && fsk_on_u1() && n >= LF_U1_START_N) {
        const uint32_t k = at + n - LF_U1_START_N;
        u1_crest(m_ql_cap + k, LF_U1_START_N, t0 + k * QL_CC, u1_period());
    }
    nrfx_lpcomp_disable();  // as at a field's start: the field checks are the PWM handler's and the watch's
    CRITICAL_REGION_ENTER();  // as for lf_field_lost() above
    m_ql_min_frames = QL_PLAY_SHORT_FRAMES;  // a reader that reads in this field already listens
    m_ql_hold = QL_HOLD_NONE;
    m_ql_resume_t = app_timer_cnt_get();
    m_ql_frames = 0;
    lf_play();
    CRITICAL_REGION_EXIT();

    // The fit runs while the field plays
    int32_t ppm10 = 0;
    int16_t snr10 = 0;
    float hz = 0.0f;
    const bool line = captured && ql_fit(at, n, recheck ? QL_RECHECK_MIN_N : QL_MIN_N, &ppm10, &snr10, &hz);
    CRITICAL_REGION_ENTER();
    const bool same = seq == m_ql_field_seq && m_is_lf_emulating;
    const bool to_u1 = m_fsk_drive != LF_FSK_DRIVE_U1;
    ql_result(e, same, recheck, line, ppm10, snr10);
    // A move from LF_MOD to U1 starts its first burst from this capture's crest, at the reader's own frequency
    if (same && to_u1 && m_ql_hold == QL_HOLD_APPLY && m_ql_next_drive == LF_FSK_DRIVE_U1 && line &&
            n >= LF_U1_START_N) {
        const uint32_t k = at + n - LF_U1_START_N;
        u1_crest(m_ql_cap + k, LF_U1_START_N, t0 + k * QL_CC, 16000000.0 / ((double)QL_FS + hz));
    }
    CRITICAL_REGION_EXIT();
}

// ---------------------------------------------------------------- field records
// One record per FSK field, the last FL_N, read through 3130: what quick learn did in the field and what the field
// watch saw. In RAM that survives sleep, so a field from sleep keeps the one before.
#define FL_N (8)
#define FL_MAGIC (0x464C5231u)
typedef struct {
    uint8_t slot;
    uint8_t flags;     // FL_*
    int32_t ppm10;     // quick learn's last result in the field, 0 none
    uint16_t ms;       // field start to its end (saturates)
    // A field on U1 has no watch windows. These five fields then hold the bursts u1_restart() started, the longest gap
    // in the reader's carrier periods, the bursts that didn't follow a crest from their dump, and the smallest and
    // largest move a crest asked of a start against the last burst's phase, in sixteenths of a tick (int16).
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
static uint8_t m_fl_end_flags;
static bool m_fl_u1_shift_seen;  // fl_u1_restart() has set lo and hi in this field

static void fl_init(void) {
    if (m_fl.magic != FL_MAGIC) {
        memset(&m_fl, 0, sizeof(m_fl));
        m_fl.magic = FL_MAGIC;
    }
}

static void fl_open(void) {
    fl_init();
    fl_t *r = &m_fl.r[m_fl.total % FL_N];
    memset(r, 0, sizeof(*r));
    r->slot = tag_emulation_get_slot();
    r->lo = 0xFFFF;
    m_fl.total++;
    m_fl_t0 = app_timer_cnt_get();
    m_fl_pause = FL_END_OTHER;
    m_fl_end_flags = 0;
    m_fl_u1_shift_seen = false;
    m_fl_cur = r;
}

static void fl_flag(uint8_t flags) {
    if (m_fl_cur != NULL) {
        m_fl_cur->flags |= flags;
    }
}

static void fl_end_flag(uint8_t flag) {
    m_fl_end_flags |= flag;
}

static void fl_result(int32_t ppm10) {
    if (m_fl_cur != NULL) {
        m_fl_cur->ppm10 = ppm10;
        if (m_fl_cur->results < 0xFF) {
            m_fl_cur->results++;
        }
    }
}

static void fl_window(int32_t max) {
    fl_t *r = m_fl_cur;
    if (r == NULL || max < 0) {
        return;
    }
    const uint16_t m = (uint16_t)(max > 0xFFFF ? 0xFFFF : max);
    ql_count(&r->windows);
    if (max >= LF_WATCH_PRESENT) {
        ql_count(&r->sure);
    }
    if (max < LF_WATCH_ABSENT) {
        ql_count(&r->empty);
    }
    if (m < r->lo) {
        r->lo = m;
    }
    if (m > r->hi) {
        r->hi = m;
    }
}

static void fl_u1_restart(uint32_t periods, bool phased, int32_t shift16) {
    fl_t *r = m_fl_cur;
    if (r == NULL) {
        return;
    }
    ql_count(&r->windows);
    if (periods > r->sure) {
        r->sure = (uint16_t)(periods > 0xFFFF ? 0xFFFF : periods);
    }
    if (!phased) {
        ql_count(&r->empty);
        return;
    }
    const int16_t v = (int16_t)(shift16 > INT16_MAX ? INT16_MAX : shift16 < INT16_MIN ? INT16_MIN : shift16);
    if (!m_fl_u1_shift_seen || v < (int16_t)r->lo) {
        r->lo = (uint16_t)v;
    }
    if (!m_fl_u1_shift_seen || v > (int16_t)r->hi) {
        r->hi = (uint16_t)v;
    }
    m_fl_u1_shift_seen = true;
}

static void fl_close(void) {
    fl_t *r = m_fl_cur;
    if (r == NULL) {
        return;
    }
    m_fl_cur = NULL;
    const uint32_t ms = QL_MS(app_timer_cnt_diff_compute(app_timer_cnt_get(), m_fl_t0));
    r->ms = (uint16_t)(ms > 0xFFFF ? 0xFFFF : ms);
    r->end = m_fl_pause | m_fl_end_flags;
    if (r->lo == 0xFFFF && !m_fl_u1_shift_seen) {
        r->lo = 0;
    }
}

void lf_tag_em_quick_clear(void) {
    memset(&m_ql, 0, sizeof(m_ql));
    m_ql.magic = QL_MAGIC;
    m_ql_prev.slot = 0xFF;
    m_ql_relearn = false;
    m_fl_cur = NULL;
    memset(&m_fl, 0, sizeof(m_fl));
    m_fl.magic = FL_MAGIC;
}

static uint16_t put_u16(uint8_t *o, uint16_t n, uint16_t v) {
    o[n++] = (uint8_t)(v >> 8);
    o[n++] = (uint8_t)v;
    return n;
}

static uint16_t put_u32(uint8_t *o, uint16_t n, uint32_t v) {
    n = put_u16(o, n, (uint16_t)(v >> 16));
    return put_u16(o, n, (uint16_t)v);
}

uint16_t lf_tag_em_quick_status(const uint8_t *req, uint16_t len, uint8_t *o) {
    ql_init();
    fl_init();
    auto_log_init();
    if (len == 1 && req[0] == 0xC1) {
        lf_tag_em_quick_clear();
        auto_log_clear();
    } else if (len == 3 && req[0] == 0x0F) {
        m_ql_offset_ppm10 = (int16_t)((req[1] << 8) | req[2]);  // applies from the next field
    } else if ((len == 3 || len == 4) && req[0] == 0x50) {
        // Test only: m_u1_test, from the next burst. An offset of 0xFF goes back to LF_U1_PHASE_OFFSET.
        m_u1_test.step = req[1];
        m_u1_test.offset_set = req[2] != 0xFF;
        m_u1_test.offset = req[2];
        m_u1_test.off = len == 4 ? req[3] : 0;
        memset(&m_u1_dbg, 0, sizeof(m_u1_dbg));
    } else if (len == 3 && req[0] == 0x57) {
        // Test only: m_auto, from the next field
        m_auto.mode = req[1];
        m_auto.flags = req[2];
        m_auto.turn_u1 = false;
        m_auto_log.stock_fields = m_auto_log.u1_fields = m_auto_log.swaps = m_auto_log.polls = 0;
    }
    uint16_t n = 0;
    o[n++] = 2;
    o[n++] = tag_emulation_get_slot();
    for (uint8_t i = 0; i < QL_SLOTS; i++) {
        const ql_slot_t *e = &m_ql.s[i];
        o[n++] = lf_fsk_preset(i);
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
        if (k >= m_fl.total) {
            memset(&o[n], 0, 20);
            n += 20;
            continue;
        }
        const fl_t *r = &m_fl.r[m_fl.total < FL_N ? k : (m_fl.total + k) % FL_N];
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
    // Test only: m_u1_test and m_u1_dbg
    o[n++] = 0x51;
    o[n++] = m_u1_test.step;
    o[n++] = u1_offset();
    n = put_u16(o, n, m_u1_dbg.phases);
    n = put_u16(o, n, m_u1_dbg.misses);
    n = put_u16(o, n, m_u1_dbg.first_us);
    n = put_u16(o, n, m_u1_dbg.first_max_us);
    n = put_u16(o, n, (uint16_t)lround(u1_period() * 100.0));
    n = put_u16(o, n, (uint16_t)m_u1.lag);
    // Test only: m_pl_dbg
    o[n++] = 0x52;
    n = put_u16(o, n, m_pl_dbg.results);
    n = put_u16(o, n, m_pl_dbg.direct);
    n = put_u16(o, n, m_pl_dbg.pairs);
    n = put_u16(o, n, m_pl_dbg.same);
    n = put_u16(o, n, m_pl_dbg.refused);
    n = put_u16(o, n, m_pl_dbg.fails);
    o[n++] = m_pl_dbg.last_n;
    n = put_u16(o, n, m_pl_dbg.last_resid16);
    n = put_u32(o, n, (uint32_t)m_pl_dbg.last_rough10);
    n = put_u32(o, n, (uint32_t)m_pl_dbg.last_ppm10);
    o[n++] = 0x53;
    n = put_u16(o, n, m_pl_dbg.solve_us);
    n = put_u16(o, n, m_pl_dbg.solve_max_us);
    n = put_u16(o, n, m_pl_dbg.at_ms);
    n = put_u16(o, n, m_pl_dbg.u1_ms);
    o[n++] = 0x56;
    n = put_u16(o, n, m_pl_dbg.prior);
    o[n++] = 0x57;
    o[n++] = m_auto.mode;
    o[n++] = m_auto.flags;
    n = put_u16(o, n, m_auto_log.stock_fields);
    n = put_u16(o, n, m_auto_log.u1_fields);
    n = put_u16(o, n, m_auto_log.swaps);
    o[n++] = 0x58;
    n = put_u16(o, n, m_pl_dbg.weak);
    n = put_u16(o, n, m_pl.range0);
    o[n++] = 0x59;
    n = put_u16(o, n, m_auto_log.polls);
    // Last, so a reader of the older tails strips it first: 1 + 4 + AUTO_LOG_N x 5 bytes, oldest first
    o[n++] = 0x5B;
    n = put_u32(o, n, m_auto_log.total);
    for (uint8_t i = 0; i < AUTO_LOG_N; i++) {
        const uint32_t idx = m_auto_log.total + i;  // from the oldest kept
        const uint8_t k = (uint8_t)(idx % AUTO_LOG_N);
        o[n++] = m_auto_log.e[k].flags;
        n = put_u16(o, n, m_auto_log.e[k].ms);
        n = put_u16(o, n, m_auto_log.e[k].gap_ms);
    }
    // After 0x5B: 1 + 4 + CK_N x 5 bytes, oldest first
    o[n++] = 0x5C;
    n = put_u32(o, n, m_ck_log.total);
    for (uint8_t i = 0; i < CK_N; i++) {
        const uint8_t k = (uint8_t)((m_ck_log.total + i) % CK_N);
        n = put_u16(o, n, m_ck_log.e[k].ms);
        o[n++] = m_ck_log.e[k].present;
        n = put_u16(o, n, m_ck_log.e[k].ripple);
    }
    // After 0x5C: 17 bytes
    o[n++] = 0x5A;
    n = put_u16(o, n, m_pl_dbg.longs);
    n = put_u16(o, n, m_pl_dbg.long_refused);
    n = put_u16(o, n, m_pl_dbg.far);
    n = put_u16(o, n, (uint16_t)m_pl_dbg.far_ppm);
    n = put_u16(o, n, m_pl_dbg.far_us);
    n = put_u16(o, n, m_pl_dbg.fit_us);
    n = put_u16(o, n, m_pl_dbg.learn_us);
    n = put_u16(o, n, m_pl_dbg.play_us);
    // Last: 1 + 4 + LK_N x 10 bytes, oldest first
    o[n++] = 0x5D;
    n = put_u32(o, n, m_lk_log.total);
    for (uint8_t i = 0; i < LK_N; i++) {
        const uint8_t k = (uint8_t)((m_lk_log.total + i) % LK_N);
        o[n++] = m_lk_log.e[k].kind;
        o[n++] = m_lk_log.e[k].snr;
        n = put_u16(o, n, m_lk_log.e[k].range);
        n = put_u32(o, n, (uint32_t)m_lk_log.e[k].ppm10);
        n = put_u16(o, n, m_lk_log.e[k].spread100);
    }
    return n;
}

void lf_tag_em_fsk_state(lf_tag_em_fsk_state_t *st) {
    st->drive_req = fsk_wants_u1() ? LF_FSK_DRIVE_U1 : LF_FSK_DRIVE_LFMOD;
    st->drive_act = m_fsk_drive;
    st->trim_req = m_fsk_trim_req;
    st->trim_act = m_fsk_trim_act;
    st->frame_ticks = m_fsk_frame_ticks;
}
