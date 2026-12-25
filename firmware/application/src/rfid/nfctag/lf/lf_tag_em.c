#include "lf_tag_em.h"

#include <stdint.h>
#include <string.h>

#include "app_timer.h"
#include "ble_main.h"
#include "bsp_delay.h"
#include "fds_util.h"
#include "lf_emu_trim.h"
#include "nrf_clock.h"
#include "nrf_gpio.h"
#include "nrf_sdh.h"
#include "nrf_soc.h"
#include "nrfx_lpcomp.h"
#include "nrfx_pwm.h"
#include "nrfx_saadc.h"
#include "protocols/hidprox.h"
#include "protocols/idteck.h"
#include "protocols/indala.h"
#include "protocols/ioprox.h"
#include "protocols/jablotron.h"
#include "protocols/pac.h"
#include "protocols/paradox.h"
#include "protocols/pyramid.h"
#include "protocols/viking.h"
#include "syssleep.h"
#include "tag_emulation.h"
#include "tag_persistence.h"
#include "utils.h"
#include "utils/lf_wave.h"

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
// The PWM base clock for the loaded waveform
static nrf_pwm_clk_t m_pwm_clk = NRF_PWM_CLK_125kHz;

// The field check in pwm_handler() pauses the signal for about 2 ms and restarts the frame. A reader can decode the
// pause as extra bits. Bursts last about 500 ms. That keeps the pauses rare, and the device still notices a reader
// leave within 500 ms. If a slot uses the field watch below, it has fewer pauses or notices the reader sooner.
// A frame of more than 250 ms, which a slow raw card can have, makes the burst longer: it always plays two frames.
#define LF_TAG_BURST_TARGET_MS 500
#define LF_TAG_BURST_MIN_FRAMES 2
#define LF_TAG_BURST_MAX_FRAMES 255
static uint16_t m_frames_per_burst = LF_TAG_BURST_MIN_FRAMES;
static uint32_t m_frame_ticks = 0;  // the PWM base clock's ticks in a frame

static void render_trim(const lf_emu_plan_t *plan);

// Plays m_frames_per_burst frames and stops
static void play_burst(void) {
    uint8_t offset;
    const bool phased = lf_emu_trim_on_burst(&offset);
    const uint32_t flags = NRFX_PWM_FLAG_STOP | (phased ? NRFX_PWM_FLAG_START_VIA_TASK : 0);
    uint32_t start_task;
    if (m_pwm_seq->repeats == 0) {
        start_task = nrfx_pwm_simple_playback(&m_broadcast, m_pwm_seq, m_frames_per_burst, flags);
    } else {
        // Only the shared buffer's waveforms have repeats. lf_wave.h says why they play in two parts.
        start_task = nrfx_pwm_complex_playback(&m_broadcast, lf_wave_body(), lf_wave_last_entry(), m_frames_per_burst,
                                               flags);
    }
    if (phased) {
        lf_carrier_start_burst(start_task, offset, m_frame_ticks, m_frames_per_burst);
    }
}

// Plays until something stops the PWM
static void play_loop(void) {
    const uint32_t flags = NRFX_PWM_FLAG_LOOP | NRFX_PWM_FLAG_NO_EVT_FINISHED;
    // An even count, so the PWM's loop plays the same frame from both of its sequences
    if (m_pwm_seq->repeats == 0) {
        nrfx_pwm_simple_playback(&m_broadcast, m_pwm_seq, 2, flags);
    } else {
        nrfx_pwm_complex_playback(&m_broadcast, lf_wave_body(), lf_wave_last_entry(), 2, flags);
    }
}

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
#define LF_WATCH_ABSENT_WINDOWS 2    // windows in a row with no field before the emulator pauses to confirm
// A trimmed PSK burst belongs to one field. If the reader restarts its carrier, the burst plays on at a phase that the
// reader may not see, so its watch has to notice a gap of a few ms. It takes about as many samples per second as the
// watch above. Its window is long enough for PSK only, whose load is off in every subcarrier period.
#define LF_WATCH_PSK_TICK_MS 5
#define LF_WATCH_PSK_SAMPLES 16      // 0.32 ms
#define LF_WATCH_PSK_ABSENT_WINDOWS 1
#define LF_WATCH_PSK_ABSENT 350      // lower than LF_WATCH_ABSENT, because a single window decides
// One window at this level doesn't clear the misses, as it does above. In a weak field, the windows can vary around both
// levels, and the emulator would restart all the time.
#define LF_WATCH_PSK_SURE_WINDOWS 10
#define LF_WATCH_ABSENT 500          // a window whose largest sample is below this saw no field
#define LF_WATCH_PRESENT 600         // a window that reaches this saw the field for sure
// If the check finds the field after the watch saw none this many times, with no sure window in between, the emulator
// stops trusting the watch until the field goes. A reader that turns its field off between reads makes the check find
// the field too, because its field returns just as the emulator pauses. The sure windows between its reads clear the
// count.
#define LF_WATCH_MISSES 3
#define LF_WATCH_RECHECK_MS LF_TAG_BURST_TARGET_MS  // the longest the emulator plays without a sure window
// The longest it plays without the pausing check, even with the field sure. If a unit's own modulation ever read as a
// field, the emulator would otherwise never notice the reader leave, and never sleep.
#define LF_WATCH_BACKSTOP_MS 5000

// Whether slots in stock mode use the watch too. Trimmed slots always do.
#ifndef LF_WATCH_STOCK
#define LF_WATCH_STOCK 0
#endif

typedef enum {
    WATCH_NONE,   // bursts, and a field check after each
    WATCH_LOOP,   // no bursts: the watch stops the PWM when the field goes, or when a trimmed slot needs a look
    WATCH_BURST,  // bursts, and the watch stops one early if the field goes
} watch_mode_t;

static struct {
    nrf_saadc_value_t *buf;  // the window, in the SAADC's own buffer. NULL if the watch doesn't have the SAADC
    volatile bool on;        // the timer runs
    volatile bool paused;    // ticks have no effect: the PWM is stopped, or about to stop
    bool burst;              // the mode is WATCH_BURST
    bool trusted;            // false after LF_WATCH_MISSES misses, until the field goes
    uint8_t misses;          // times the check found a field after the watch saw none, since the last sure window
    bool stop_was_absent;    // the watch stopped the PWM because of windows with no field
    uint8_t absent;          // windows in a row with no field
    uint8_t sure;            // windows in a row that saw the field for sure, up to LF_WATCH_PSK_SURE_WINDOWS
    uint16_t since_sure_ms;  // time since the last window that saw the field for sure
    uint16_t since_check_ms; // time since the emulator last paused to check the field
    struct {
        uint32_t config, inten;
        uint16_t samplerate;
        uint8_t pselp, pseln, resolution, oversample, enable;
    } saved;  // the SAADC registers as the battery measurement left them
} m_watch;
APP_TIMER_DEF(m_watch_timer);
static bool m_watch_timer_created = false;

static uint16_t watch_samples(void) {
    return m_watch.burst ? LF_WATCH_PSK_SAMPLES : LF_WATCH_SAMPLES;
}

static void watch_capture_start(void) {
    nrf_saadc_buffer_init(m_watch.buf, watch_samples());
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
    for (int i = 0; i < watch_samples(); i++) {
        if (m_watch.buf[i] > max) {
            max = m_watch.buf[i];
        }
    }
    return max;
}

// LPCOMP input n and SAADC input AINn are the same pin
#define LF_WATCH_INPUT ((nrf_saadc_input_t)(NRF_SAADC_INPUT_AIN0 + LF_RSSI))

// True if something else has set up the SAADC since the watch took it: the battery meter's nrfx_saadc_init(), when
// emulation starts before Bluetooth (a field at boot), takes every END event and reads the battery on channel 0.
static bool watch_saadc_lost(void) {
    return NRF_SAADC->INTEN != 0 || NRF_SAADC->CH[0].PSELP != (uint32_t)LF_WATCH_INPUT ||
           NRF_SAADC->RESOLUTION != NRF_SAADC_RESOLUTION_14BIT;
}

// Gives the SAADC back. The timer runs on, and its ticks have no effect until watch_run().
static void watch_release(void) {
    m_watch.paused = true;
    if (m_watch.buf == NULL) {
        return;
    }
    watch_capture_stop();
    m_watch.buf = NULL;
    nrf_saadc_continuous_mode_disable();
    if (watch_saadc_lost()) {
        lf_adc_return();  // the battery meter has just set up all the other registers
        return;
    }
    nrf_saadc_disable();
    NRF_SAADC->CH[0].PSELP = m_watch.saved.pselp;
    NRF_SAADC->CH[0].PSELN = m_watch.saved.pseln;
    NRF_SAADC->CH[0].CONFIG = m_watch.saved.config;
    NRF_SAADC->RESOLUTION = m_watch.saved.resolution;
    NRF_SAADC->OVERSAMPLE = m_watch.saved.oversample;
    NRF_SAADC->SAMPLERATE = m_watch.saved.samplerate;
    nrf_saadc_event_clear(NRF_SAADC_EVENT_STARTED);
    nrf_saadc_event_clear(NRF_SAADC_EVENT_END);
    nrf_saadc_event_clear(NRF_SAADC_EVENT_STOPPED);
    NRF_SAADC->INTENSET = m_watch.saved.inten;
    NRF_SAADC->ENABLE = m_watch.saved.enable;
    lf_adc_return();
}

static void watch_stop(void) {
    if (!m_watch.on) {
        return;
    }
    m_watch.on = false;
    app_timer_stop(m_watch_timer);
    watch_release();
}

// Keeps the SAADC's settings for watch_release() to put back, and sets it up for the watch
static void watch_setup_saadc(void) {
    m_watch.saved.pselp = NRF_SAADC->CH[0].PSELP;
    m_watch.saved.pseln = NRF_SAADC->CH[0].PSELN;
    m_watch.saved.config = NRF_SAADC->CH[0].CONFIG;
    m_watch.saved.resolution = NRF_SAADC->RESOLUTION;
    m_watch.saved.oversample = NRF_SAADC->OVERSAMPLE;
    m_watch.saved.samplerate = NRF_SAADC->SAMPLERATE;
    m_watch.saved.inten = NRF_SAADC->INTEN;
    m_watch.saved.enable = NRF_SAADC->ENABLE;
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

// Borrows the SAADC and its buffer for the watch and starts the timer. Returns false if it can't watch.
static bool watch_take(void) {
    nrf_saadc_value_t *buf, *unused;
    if (!m_watch_timer_created || !lf_adc_borrow(&buf, &unused)) {
        return false;
    }
    m_watch.paused = true;
    if (!m_watch.on) {
        const uint32_t ticks =
            m_watch.burst ? APP_TIMER_TICKS(LF_WATCH_PSK_TICK_MS) : APP_TIMER_TICKS(LF_WATCH_TICK_MS);
        if (app_timer_start(m_watch_timer, ticks, NULL) != NRF_SUCCESS) {
            app_timer_stop(m_watch_timer);  // otherwise the next start succeeds without starting it
            lf_adc_return();
            return false;
        }
        m_watch.on = true;
    }
    m_watch.buf = buf;
    watch_setup_saadc();
    return true;
}

// Starts the watch once the PWM plays. watch_take() must have succeeded.
static void watch_run(void) {
    m_watch.absent = 0;
    m_watch.sure = 0;
    m_watch.since_sure_ms = 0;
    m_watch.since_check_ms = 0;
    watch_capture_start();
    m_watch.paused = false;  // last: a tick that interrupts a call from thread context must not see a stale window
}

// The app timer runs this at the same interrupt priority as pwm_handler() and lpcomp_event_handler(). None of the three
// interrupts another.
static void watch_tick(void *ctx) {
    (void)ctx;
    if (!m_watch.on || m_watch.paused) {
        return;
    }
    // Every tick counts, with a window or without, so nothing can keep the emulator from the pausing check
    const uint16_t tick_ms = m_watch.burst ? LF_WATCH_PSK_TICK_MS : LF_WATCH_TICK_MS;
    m_watch.since_check_ms += tick_ms;
    int32_t max = -1;
    if (watch_saadc_lost()) {
        // Take it back. The new settings are the ones watch_release() puts back, so the battery meter keeps its own.
        watch_capture_stop();
        nrf_saadc_continuous_mode_disable();  // the meter's set-up leaves this as it is
        watch_setup_saadc();
    } else {
        max = watch_capture_max();  // -1: the window isn't complete
    }
    if (max >= LF_WATCH_PRESENT) {
        m_watch.absent = 0;
        m_watch.since_sure_ms = 0;
        if (m_watch.sure < LF_WATCH_PSK_SURE_WINDOWS) {
            m_watch.sure++;
        }
        if (!m_watch.burst || m_watch.sure == LF_WATCH_PSK_SURE_WINDOWS) {
            m_watch.misses = 0;
        }
    } else {
        m_watch.sure = 0;
        m_watch.since_sure_ms += tick_ms;
        // Only a complete window can say the field is gone
        const int32_t absent_below = m_watch.burst ? LF_WATCH_PSK_ABSENT : LF_WATCH_ABSENT;
        m_watch.absent = (max >= 0 && max < absent_below) ? m_watch.absent + 1 : 0;
    }
    const bool absent = m_watch.absent >= (m_watch.burst ? LF_WATCH_PSK_ABSENT_WINDOWS : LF_WATCH_ABSENT_WINDOWS);
    // A burst ends by itself, so only a loop needs these two
    const bool recheck = !m_watch.burst && (m_watch.since_sure_ms >= LF_WATCH_RECHECK_MS ||
                                            m_watch.since_check_ms >= LF_WATCH_BACKSTOP_MS);
    if (absent || recheck) {
        // Pause to confirm: pwm_handler() checks the field once the PWM has stopped
        m_watch.paused = true;
        m_watch.stop_was_absent = absent;
        nrfx_pwm_stop(&m_broadcast, false);
        return;
    }
    // A trimmed slot takes its looks where a burst would have ended. The PWM finishes its loop of two frames first.
    if (!m_watch.burst && m_watch.since_check_ms % LF_TAG_BURST_TARGET_MS == 0 && lf_emu_trim_burst_passed()) {
        m_watch.paused = true;
        nrf_pwm_shorts_set(m_broadcast.p_registers, NRF_PWM_SHORT_LOOPSDONE_STOP_MASK);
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

// How the loaded card plays while the watch is trusted
static watch_mode_t watch_mode(void) {
    if (lf_emu_trim_active()) {
        return lf_emu_trim_phased() ? WATCH_BURST : WATCH_LOOP;
    }
    return LF_WATCH_STOCK ? WATCH_LOOP : WATCH_NONE;
}

// Plays the waveform and starts the watch, if this slot uses it. The watch must not have the SAADC.
static void lf_play(void) {
    const watch_mode_t mode = m_watch.trusted ? watch_mode() : WATCH_NONE;
    m_watch.burst = mode == WATCH_BURST;
    m_watch.stop_was_absent = false;
    if (mode == WATCH_LOOP && watch_take()) {
        play_loop();
        watch_run();
        return;
    }
    if (mode == WATCH_NONE) {
        watch_stop();
    }
    play_burst();  // before watch_take(), because it measures the carrier for a PSK burst
    if (mode == WATCH_BURST && watch_take()) {
        watch_run();
    }
}

static void lf_field_lost(void) {
    watch_stop();
    lf_emu_trim_on_field_lost();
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
 * The one exception is a slot that plays trimmed: lf_emu_trim_on_field() takes about 9 ms, and play_burst() about 1 ms
 * for a PSK card.
 * It is also not allowed to call soft device functions from it (if LPCOMP IRQ
 * priority is set to APP_IRQ_PRIORITY_HIGH).
 */
static void lpcomp_event_handler(nrf_lpcomp_event_t event) {
    // Only when the lf-frequency emulation is not launched, and the analog card is started
    if (m_is_lf_emulating || event != NRF_LPCOMP_EVENT_UP) {
        return;
    }
    // No tag data loaded yet (a new slot before its default data is written)
    if (m_pwm_seq == NULL) {
        return;
    }

    sleep_timer_stop();  // turn off dormant delay
    // Disable LPCOMP during emulation — LF_RSSI fluctuates during load
    // modulation and would trigger spurious DOWN events with DETECT_CROSS.
    // Field-loss is checked periodically via EVT_END_SEQ0 in pwm_handler.
    nrfx_lpcomp_disable();

    // set the emulation status logo bit
    m_is_lf_emulating = true;
    g_is_tag_emulating = true;
    // turn off USB light effect when emulating cards
    g_usb_led_marquee_enable = false;

    // LED status update
    set_slot_light_color(RGB_BLUE);
    TAG_FIELD_LED_ON()

    lf_emu_plan_t plan;
    if (lf_emu_trim_on_field(&plan)) {
        render_trim(&plan);
    }
    // LPCOMP reads the field line as "present" while the PWM owns LF_MOD, even without a field. The field check runs in
    // pwm_handler() once the PWM has stopped, and the field watch decides when to stop it.
    m_watch.trusted = true;
    m_watch.misses = 0;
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
    const bool dropped = m_watch.on && m_watch.stop_was_absent;
    watch_release();  // the looks below need the SAADC
    bsp_delay_ms(2);  // let peak detector drain: ~2 ms time constant on LF_RSSI
    if (is_lf_field_exists()) {
        // Field still present. If the watch had seen none too often, it can't be trusted in this field.
        if (dropped && ++m_watch.misses >= LF_WATCH_MISSES) {
            m_watch.trusted = false;
        }
        lf_emu_plan_t plan;
        bool render;
        if (dropped) {
            // The reader turned its field off and on again. A trimmed slot starts over, as for a new field.
            lf_emu_trim_on_field_lost();
            render = lf_emu_trim_on_field(&plan);
        } else {
            render = lf_emu_trim_on_burst_end(&plan);
        }
        if (render) {
            render_trim(&plan);
        }
        if (watch_mode() != WATCH_NONE) {
            // Turn LPCOMP off again, as lpcomp_event_handler() does. In a weak field the load's switching crosses its
            // threshold every subcarrier period, and each crossing interrupts.
            nrfx_lpcomp_disable();
        }
        lf_play();
    } else {
        // Field gone — clean up.
        lf_field_lost();
    }
}

static nrf_pwm_clk_t pwm_clk_for_type(tag_specific_type_t type) {
    return IS_PSK1_TYPE(type) ? NRF_PWM_CLK_1MHz : NRF_PWM_CLK_125kHz;
}

// The base clock that lf_wave_ticks_per_cycle() counted on
static nrf_pwm_clk_t pwm_clk_for_ticks(uint8_t ticks_per_cycle) {
    switch (ticks_per_cycle) {
        case LF_TICKS_PER_CYCLE_134:
        case LF_TICKS_PER_CYCLE_TRIM:
            return NRF_PWM_CLK_16MHz;
        case 8:
            return NRF_PWM_CLK_1MHz;
        default:
            return NRF_PWM_CLK_125kHz;
    }
}

static void pwm_init(void) {
    nrfx_pwm_config_t cfg = NRFX_PWM_DEFAULT_CONFIG;
    cfg.output_pins[0] = LF_MOD;
    for (uint8_t i = 1; i < NRF_PWM_CHANNEL_COUNT; i++) {
        cfg.output_pins[i] = NRFX_PWM_PIN_NOT_USED;
    }
    cfg.irq_priority = APP_IRQ_PRIORITY_LOW;
    // Base clock depends on the currently-loaded tag type. Legacy ASK/FSK
    // protocols (HID, ioProx, Viking, PAC) use 125kHz base so that
    // their hardcoded counter_top values (8-64 range) produce the correct
    // absolute timing. Paradox uses the same FSK2a timing as HID Prox.
    // PSK1 protocols need finer resolution for the 16us
    // subcarrier period, so pwm_init uses 1MHz base with counter_top=16.
    // See tag_base_type.h IS_PSK1_TYPE for the list of qualifying types.
    // A thin codec's air description decides its clock.
    cfg.base_clock = m_pwm_clk;
    cfg.count_mode = NRF_PWM_MODE_UP;
    cfg.load_mode = NRF_PWM_LOAD_WAVE_FORM;
    cfg.step_mode = NRF_PWM_STEP_AUTO;

    nrfx_err_t err_code = nrfx_pwm_init(&m_broadcast, &cfg, pwm_handler);
    APP_ERROR_CHECK(err_code);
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

    lpcomp_init();
    watch_init();
    pwm_init();  // use precise hardware pwm to broadcast card id
    // An LPCOMP interrupt during the call below would start emulation twice
    NRFX_IRQ_DISABLE(LPCOMP_IRQn);
    if (is_lf_field_exists()) {
        lpcomp_event_handler(NRF_LPCOMP_EVENT_UP);
    }
    NRFX_IRQ_ENABLE(LPCOMP_IRQn);
}

static void lf_sense_disable(void) {
    // An interrupt that comes after watch_stop() could start the card and the watch again. lf_sense_enable() unmasks both.
    NRFX_IRQ_DISABLE(LPCOMP_IRQn);
    NRFX_IRQ_DISABLE(nrfx_get_irq_number(m_broadcast.p_registers));
    watch_stop();
    nrfx_pwm_uninit(&m_broadcast);
    nrfx_lpcomp_uninit();
    // A field that came while the interrupt was masked would start the card in lf_sense_enable(), before pwm_init()
    nrf_lpcomp_event_clear(NRF_LPCOMP_EVENT_UP);
    NRFX_IRQ_PENDING_CLEAR(LPCOMP_IRQn);
    // Keep m_pwm_seq: lf_sense_enable() doesn't load it again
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

/**@brief Measures the reader's carrier now. The card stops for about 11 ms.
 * @return false if LF emulation is off or the SAADC is in use
 */
bool lf_tag_carrier_look(lf_carrier_result_t *r) {
    if (m_lf_sense_state != LF_SENSE_STATE_ENABLE) {
        return false;
    }
    const bool was_emulating = lf_emulation_stop();
    const bool ok = lf_carrier_look(r);
    lf_emulation_resume(was_emulating);
    return ok;
}

/**@brief Forget the waveform, for a slot with no LF data. Stops emulation if it's running.
 */
void lf_tag_data_clear(void) {
    // The save callbacks only save the loaded type. The buffer may now hold another type's data, which must not be saved.
    m_tag_type = TAG_TYPE_UNDEFINED;
    const bool sensing = m_lf_sense_state == LF_SENSE_STATE_ENABLE;
    const bool was_emulating = sensing && lf_emulation_stop();
    m_pwm_seq = NULL;
    lf_emu_trim_on_load(tag_emulation_get_slot(), 0, NULL, NULL);
    if (sensing) {
        lf_emulation_resume(was_emulating);
    }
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
    const protocol *thin = lf_protocol_find(type);
    if (thin != NULL) {
        uint8_t ticks_per_cycle;
        const nrf_pwm_sequence_t *seq =
            buffer->length >= thin->data_size ? lf_protocol_load(thin, buffer->buffer, &ticks_per_cycle) : NULL;
        if (seq == NULL) {
            NRF_LOG_ERROR("invalid data for tag type: %d.", type);
            return 0;
        }
        m_tag_type = type;
        m_pwm_seq = seq;
        m_pwm_clk = pwm_clk_for_ticks(ticks_per_cycle);
        return thin->data_size;
    }

    if (type == TAG_TYPE_HID_PROX && buffer->length >= LF_HIDPROX_TAG_ID_SIZE) {
        m_tag_type = type;
        void *codec = hidprox.alloc();
        m_pwm_seq = hidprox.modulator(codec, buffer->buffer);
        hidprox.free(codec);
        NRF_LOG_INFO("load lf hidprox data finish.");
        return LF_HIDPROX_TAG_ID_SIZE;
    }

    if (type == TAG_TYPE_IOPROX && buffer->length >= LF_IOPROX_TAG_ID_SIZE) {
        m_tag_type = type;
        void *codec = ioprox.alloc();
        m_pwm_seq = ioprox.modulator(codec, buffer->buffer);
        ioprox.free(codec);
        NRF_LOG_INFO("load lf ioprox data finish.");
        return LF_IOPROX_TAG_ID_SIZE;
    }

    if (type == TAG_TYPE_PARADOX && buffer->length >= LF_PARADOX_TAG_ID_SIZE) {
        m_tag_type = type;
        void *codec = paradox.alloc();
        m_pwm_seq = paradox.modulator(codec, buffer->buffer);
        paradox.free(codec);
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

// Sizes bursts for the loaded waveform, at the clock pwm_init() will use
static void update_frames_per_burst(void) {
    const size_t entries = (size_t)m_pwm_seq->length / 4u;
    uint64_t ticks = 0;
    for (size_t i = 0; i < entries; i++) {
        ticks += m_pwm_seq->values.p_wave_form[i].counter_top;
    }
    ticks *= (uint64_t)m_pwm_seq->repeats + 1u;
    const uint32_t hz = m_pwm_clk == NRF_PWM_CLK_16MHz ? 16000000u : m_pwm_clk == NRF_PWM_CLK_1MHz ? 1000000u : 125000u;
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
    m_frame_ticks = (uint32_t)ticks;
}

/** @brief lf card data loader
 * @param type     Refined tag type
 * @param buffer   Data buffer
 */
int lf_tag_data_loadcb(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    // The load rewrites the entries that the PWM plays from, so stop it first. pwm_init() then picks the base clock for
    // the new type. A reader whose field is already on doesn't raise another field-detect interrupt, so
    // lf_emulation_resume() also starts emulation if it wasn't running.
    const bool sensing = m_lf_sense_state == LF_SENSE_STATE_ENABLE;
    const bool was_emulating = sensing && lf_emulation_stop();
    const int ret = lf_tag_data_load(type, buffer);
    if (ret > 0) {
        const protocol *thin = lf_protocol_find(type);
        if (thin == NULL) {
            m_pwm_clk = pwm_clk_for_type(type);
        }
        update_frames_per_burst();
        lf_emu_plan_t plan;
        if (lf_emu_trim_on_load(tag_emulation_get_slot(), thin != NULL ? thin->emu_flags : 0,
                                thin != NULL ? lf_protocol_loaded() : NULL, &plan)) {
            render_trim(&plan);
        }
    }
    if (sensing) {
        lf_emulation_resume(was_emulating);
    }
    return ret;
}

/** @brief Loads the card again, for a change of the slot's options. Does nothing if this type isn't loaded, because the
 * buffer then holds no card.
 */
void lf_tag_data_reload(tag_specific_type_t type) {
    if (type != TAG_TYPE_UNDEFINED && type == m_tag_type) {
        lf_tag_data_loadcb(type, get_buffer_by_tag_type(type));
    }
}

/** @brief Writes the loaded card's waveform again, in time with the reader's carrier. The PWM must be stopped. The first
 * render after a load can change the base clock, so pwm_init() has to run after it. Later ones keep the clock.
 */
static void render_trim(const lf_emu_plan_t *plan) {
    uint8_t ticks_per_cycle;
    const nrf_pwm_sequence_t *seq = lf_protocol_render(plan->trim_ppm10, &ticks_per_cycle);
    if (seq == NULL) {
        return;
    }
    m_pwm_seq = seq;
    m_pwm_clk = pwm_clk_for_ticks(ticks_per_cycle);
    update_frames_per_burst();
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

/** @brief Data length to save for a thin codec, or 0 if its data isn't the data loaded now */
int lf_tag_protocol_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    const protocol *p = lf_protocol_find(type);
    return p != NULL && m_tag_type == type ? (int)p->data_size : 0;
}

/** @brief Writes a thin codec's default data to a slot */
bool lf_tag_protocol_data_factory(uint8_t slot, tag_specific_type_t tag_type) {
    // FDS needs word-aligned data and writes whole words
    uint8_t tag_id[LF_PROTOCOL_DATA_MAX] ALIGN_U32 = {0};
    const protocol *p = lf_protocol_find(tag_type);
    if (p == NULL || p->factory_data == NULL || p->data_size > sizeof(tag_id)) {
        return false;
    }
    memcpy(tag_id, p->factory_data, p->data_size);
    return lf_tag_data_factory(slot, tag_type, tag_id, p->data_size);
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
        0x00, 0x00, 0x40, 0x00, 0x7A, 0xF0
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

int lf_tag_indala_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    return m_tag_type == TAG_TYPE_INDALA ? LF_INDALA_TAG_ID_SIZE : 0;
}

/** @brief Indala default frame: 26-bit format, FC 123, card 1337. */
bool lf_tag_indala_data_factory(uint8_t slot, tag_specific_type_t tag_type) {
    uint8_t tag_id[8] = {0xA0, 0x00, 0x00, 0x00, 0x8F, 0x49, 0xD2, 0xA1};
    return lf_tag_data_factory(slot, tag_type, tag_id, sizeof(tag_id));
}
