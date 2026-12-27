"""Run the firmware's slot loading, LF emulation and ISO14443-A emulation code on the host, and check which card a
reader gets from a slot whose own card doesn't load."""

import subprocess
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[3] / "firmware" / "application" / "src"
NFCTAG = SOURCE / "rfid" / "nfctag"

# The nRF5 SDK headers that the firmware files include. Each one becomes a file that includes HOST_HEADER.
SDK_HEADERS = """
    app_timer.h app_util.h ble_main.h bsp_delay.h fds.h nordic_common.h nrf_clock.h nrf_drv_pwm.h nrf_gpio.h nrf_log.h nrf_log_ctrl.h
    nrf_log_default_backends.h nrf_pwm.h nrf_sdh.h nrf_soc.h nrfx_lpcomp.h nrfx_nfct.h nrfx_pwm.h nrfx_saadc.h
    hal/nrf_nfct.h utils.h
""".split()

HOST_HEADER = r"""
#pragma once
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define ARRAYLEN(a) (sizeof(a) / sizeof((a)[0]))
#define ARRAY_SIZE ARRAYLEN
#define ALIGN_U32 __attribute__((aligned(4)))
#define PACKED __attribute__((packed))
#define STATIC_ASSERT(...) _Static_assert(__VA_ARGS__, "size")
#define ASSERT(x) assert(x)
#define APP_ERROR_CHECK(e) assert((e) == 0)
#define IS_SET(v, bit) (((v) >> (bit)) & 1)
#define SET_BIT(v, bit) ((v) |= 1u << (bit))
#define CLR_BIT(v, bit) ((v) &= ~(1u << (bit)))
#define GETBIT(v, bit) (((v) >> (bit)) & 1)
#define NRF_LOG_MODULE_REGISTER() extern int host_log_module
#define NRF_LOG_INFO(...) ((void)0)
#define NRF_LOG_DEBUG(...) ((void)0)
#define NRF_LOG_ERROR(...) ((void)0)
#define NRF_LOG_HEXDUMP_INFO(...) ((void)0)
#define NRF_LOG_HEXDUMP_DEBUG(...) ((void)0)
typedef uint32_t ret_code_t;
typedef uint32_t nrfx_err_t;
enum { NRFX_SUCCESS = 0, NRF_ERROR_INVALID_PARAM = 7 };

// Board, sleep and lights
enum { LF_MOD, LF_RSSI };
enum { RGB_BLUE, RGB_GREEN };
#define TAG_FIELD_LED_ON() ((void)0);
#define TAG_FIELD_LED_OFF() ((void)0);
static inline void nrf_gpio_pin_set(int pin) { (void)pin; }
static inline void nrf_gpio_pin_clear(int pin) { (void)pin; }
static inline void nrf_gpio_cfg_output(int pin) { (void)pin; }
static inline void bsp_delay_us(uint32_t us) { (void)us; }
static inline void bsp_delay_ms(uint16_t ms) { (void)ms; }
static inline void set_slot_light_color(int color) { (void)color; }

// Clock and SoftDevice
typedef enum { NRF_SDH_EVT_STATE_ENABLED } nrf_sdh_state_evt_t;
#define NRF_SDH_STATE_OBSERVER(name, prio) \
    __attribute__((unused)) static struct { void (*handler)(nrf_sdh_state_evt_t, void *); } name
enum { NRF_CLOCK_TASK_HFCLKSTART, NRF_CLOCK_TASK_HFCLKSTOP, NRF_CLOCK_HFCLK_HIGH_ACCURACY };
static inline bool nrf_sdh_is_enabled(void) { return false; }
static inline void sd_clock_hfclk_request(void) {}
static inline void sd_clock_hfclk_release(void) {}
static inline void sd_clock_hfclk_is_running(uint32_t *running) { *running = 1; }
static inline void nrf_clock_task_trigger(int task) { (void)task; }
static inline bool nrf_clock_hf_is_running(int source) { (void)source; return true; }

// LF field comparator
typedef enum { NRF_LPCOMP_EVENT_UP } nrf_lpcomp_event_t;
#define nrf_lpcomp_event_clear(event) ((void)0)
typedef void (*nrfx_lpcomp_event_handler_t)(nrf_lpcomp_event_t event);
typedef struct { struct { int reference, detection, hyst; } hal; int input; } nrfx_lpcomp_config_t;
#define NRFX_LPCOMP_DEFAULT_CONFIG {0}
enum { NRF_LPCOMP_REF_SUPPLY_1_16, NRF_LPCOMP_DETECT_UP, NRF_LPCOMP_HYST_50mV, NRF_LPCOMP_TASK_SAMPLE };
enum { LPCOMP_INTENSET_UP_Msk = 4 };
typedef struct { uint32_t INTENSET; } host_lpcomp_t;
extern host_lpcomp_t *NRF_LPCOMP;
nrfx_err_t nrfx_lpcomp_init(const nrfx_lpcomp_config_t *config, nrfx_lpcomp_event_handler_t handler);
void nrfx_lpcomp_uninit(void);
void nrfx_lpcomp_enable(void);
void nrfx_lpcomp_disable(void);
static inline void nrf_lpcomp_task_trigger(int task) { (void)task; }
uint32_t nrf_lpcomp_result_get(void);

// PWM
typedef struct { uint16_t channel_0, channel_1, channel_2, counter_top; } nrf_pwm_values_wave_form_t;
typedef struct {
    union { nrf_pwm_values_wave_form_t const *p_wave_form; uint16_t const *p_raw; } values;
    uint16_t length;
    uint32_t repeats, end_delay;
} nrf_pwm_sequence_t;
#define NRF_PWM_VALUES_LENGTH(a) (sizeof(a) / sizeof(uint16_t))
typedef enum { NRF_PWM_CLK_1MHz, NRF_PWM_CLK_125kHz, NRF_PWM_CLK_16MHz } nrf_pwm_clk_t;
enum { NRF_PWM_CHANNEL_COUNT = 4, NRF_PWM_MODE_UP = 0, NRF_PWM_LOAD_WAVE_FORM = 0, NRF_PWM_STEP_AUTO = 0 };
enum { NRFX_PWM_PIN_NOT_USED = 0xFF, NRFX_PWM_FLAG_STOP = 1, NRFX_PWM_FLAG_LOOP, NRFX_PWM_FLAG_NO_EVT_FINISHED = 4,
       NRFX_PWM_FLAG_START_VIA_TASK = 8, APP_IRQ_PRIORITY_LOW = 6 };
typedef enum { NRFX_PWM_EVT_STOPPED } nrfx_pwm_evt_type_t;
typedef void (*nrfx_pwm_handler_t)(nrfx_pwm_evt_type_t event_type);
typedef struct { void *p_registers; } nrfx_pwm_t;
#define NRFX_PWM_INSTANCE(id) {0}
enum { LPCOMP_IRQn };
#define NRFX_IRQ_ENABLE(irq) ((void)(irq))
#define NRFX_IRQ_DISABLE(irq) ((void)(irq))
#define NRFX_IRQ_PENDING_CLEAR(irq) ((void)(irq))
#define nrfx_get_irq_number(registers) 0
#define nrfx_pwm_stop(pwm, wait) true
typedef struct {
    uint8_t output_pins[NRF_PWM_CHANNEL_COUNT];
    int irq_priority, base_clock, count_mode, load_mode, step_mode;
} nrfx_pwm_config_t;
#define NRFX_PWM_DEFAULT_CONFIG {{0}}
nrfx_err_t nrfx_pwm_init(const nrfx_pwm_t *pwm, const nrfx_pwm_config_t *config, nrfx_pwm_handler_t handler);
void nrfx_pwm_uninit(const nrfx_pwm_t *pwm);
uint32_t nrfx_pwm_simple_playback(const nrfx_pwm_t *pwm, const nrf_pwm_sequence_t *seq, uint16_t count, uint32_t flags);
// The second sequence only lengthens the first one's last entry
#define nrfx_pwm_complex_playback(pwm, first, second, count, flags) nrfx_pwm_simple_playback(pwm, first, count, flags)

// The field watch. A slot that uses it plays plain bursts here, because something else always has the SAADC.
#define NRF_PWM_SHORT_LOOPSDONE_STOP_MASK 1
#define nrf_pwm_shorts_set(registers, shorts) ((void)0)
#define APP_TIMER_DEF(name) static int name
#define APP_TIMER_TICKS(ms) (ms)
#define APP_TIMER_MODE_REPEATED 1
#define APP_TIMER_MODE_SINGLE_SHOT 2
#define NRF_SUCCESS 0
#define app_timer_create(timer, mode, handler) ((void)(handler), 0)
static inline int app_timer_start(int timer, uint32_t ticks, void *context) { abort(); }
#define app_timer_stop(timer) ((void)(timer))
typedef int16_t nrf_saadc_value_t;
static inline bool lf_adc_borrow(nrf_saadc_value_t **a, nrf_saadc_value_t **b) { return false; }
static inline void lf_adc_return(void) {}
typedef struct {
    uint32_t ENABLE, INTEN, RESOLUTION, OVERSAMPLE, SAMPLERATE, INTENSET;
    struct { uint32_t PSELP, PSELN, CONFIG; } CH[1];
} host_saadc_t;
extern host_saadc_t *NRF_SAADC;
typedef int nrf_saadc_input_t;
typedef struct { int acq_time; } nrf_saadc_channel_config_t;
#define NRFX_SAADC_DEFAULT_CHANNEL_CONFIG_SE(pin) {0}
enum { NRF_SAADC_EVENT_STARTED, NRF_SAADC_EVENT_END, NRF_SAADC_EVENT_STOPPED, NRF_SAADC_TASK_START,
       NRF_SAADC_TASK_SAMPLE, NRF_SAADC_TASK_STOP, NRF_SAADC_INPUT_AIN0, NRF_SAADC_INT_ALL, NRF_SAADC_RESOLUTION_14BIT,
       NRF_SAADC_OVERSAMPLE_DISABLED, NRF_SAADC_ACQTIME_5US };
#define nrf_saadc_buffer_init(buffer, n) ((void)0)
#define nrf_saadc_event_clear(event) ((void)0)
#define nrf_saadc_event_check(event) true
#define nrf_saadc_task_trigger(task) ((void)0)
#define nrf_saadc_continuous_mode_enable(cc) ((void)0)
#define nrf_saadc_continuous_mode_disable() ((void)0)
#define nrf_saadc_int_disable(mask) ((void)0)
#define nrf_saadc_enable() ((void)0)
#define nrf_saadc_disable() ((void)0)
#define nrf_saadc_resolution_set(resolution) ((void)0)
#define nrf_saadc_oversample_set(oversample) ((void)0)
#define nrf_saadc_channel_init(channel, config) ((void)(config))

// NFCT
typedef struct {
    struct { uint32_t FRAMECONFIG, AMOUNT; } RXD, TXD;
    uint32_t PACKETPTR, MAXLEN, INTENSET, TASKS_ENABLERXDATA, TASKS_STARTTX, FRAMEDELAYMODE, FRAMEDELAYMAX;
} host_nfct_t;
extern host_nfct_t *NRF_NFCT;
enum { NFCT_RXD_AMOUNT_RXDATABITS_Msk = 7, NFCT_RXD_AMOUNT_RXDATABYTES_Msk = 0xFF8 };
enum { NFCT_TXD_AMOUNT_TXDATABYTES_Pos = 3, NFCT_TXD_AMOUNT_TXDATABYTES_Msk = 0xFF8 };
enum { NFCT_MAXLEN_MAXLEN_Pos = 0, NFCT_MAXLEN_MAXLEN_Msk = 0x1FF };
enum { NFCT_TXD_FRAMECONFIG_PARITY_Msk = 1, NFCT_TXD_FRAMECONFIG_DISCARDMODE_Msk = 2, NFCT_TXD_FRAMECONFIG_SOF_Msk = 4,
       NFCT_TXD_FRAMECONFIG_CRCMODETX_Msk = 16 };
enum { NRF_NFCT_INT_RXFRAMESTART_MASK, NRF_NFCT_INT_RXFRAMEEND_MASK, NRF_NFCT_INT_RXERROR_MASK,
       NRF_NFCT_INT_TXFRAMESTART_MASK, NRF_NFCT_INT_TXFRAMEEND_MASK };
enum { NRF_NFCT_FRAME_DELAY_MODE_WINDOWGRID, NRF_NFCT_FRAME_DELAY_MODE_WINDOW };
typedef enum { NRFX_NFCT_EVT_FIELD_DETECTED, NRFX_NFCT_EVT_FIELD_LOST, NRFX_NFCT_EVT_TX_FRAMESTART,
               NRFX_NFCT_EVT_TX_FRAMEEND, NRFX_NFCT_EVT_RX_FRAMEEND, NRFX_NFCT_EVT_ERROR } nrfx_nfct_evt_id_t;
enum { NRFX_NFCT_ERROR_FRAMEDELAYTIMEOUT, NRFX_NFCT_ERROR_NUM };
typedef struct { nrfx_nfct_evt_id_t evt_id; struct { struct { int reason; } error; } params; } nrfx_nfct_evt_t;
typedef struct { uint32_t rxtx_int_mask; void (*cb)(nrfx_nfct_evt_t const *event); } nrfx_nfct_config_t;
enum { NRFX_NFCT_STATE_ACTIVATED, NRF_NFCT_SENSRES_BIT_FRAME_SDD_00001 };
uint32_t nrfx_nfct_init(nrfx_nfct_config_t const *config);
void nrfx_nfct_uninit(void);
#define nrfx_nfct_enable() ((void)0)
#define nrfx_nfct_autocolres_disable() ((void)0)
#define nrfx_nfct_state_force(state) ((void)0)
#define nrf_nfct_frame_delay_max_get() 0
#define nrf_nfct_frame_delay_max_set(ticks) ((void)(ticks))
#define nrf_nfct_frame_delay_mode_set(mode) ((void)0)
#define nrf_nfct_sensres_bit_frame_sdd_set(sdd) ((void)0)
#define nrf_nfct_int_enable_get() 0
#define nrf_nfct_int_enable(mask) ((void)(mask))
#define nrf_nfct_int_disable(mask) ((void)0)
"""

RFID_MAIN_HEADER = """
#pragma once
#include "host.h"
#include "tag_emulation.h"
#include "lf_tag_em.h"
#include "nfc_14a.h"
#include "nfc_mf0_ntag.h"
#include "nfc_mf1.h"
#include "nfc_seos.h"
"""

HOST_TEST = r"""
#include <stddef.h>
#include "rfid_main.h"
#include "crc_utils.h"
#include "fds_ids.h"
#include "fds_util.h"
#include "lf_carrier_look.h"
#include "nfc_14a_4.h"
#include "syssleep.h"

#define UNKNOWN_LF 399
#define UNKNOWN_HF 3999

bool g_usb_led_marquee_enable;
void sleep_timer_stop(void) {}
void sleep_timer_start(uint32_t delay_ms) { (void)delay_ms; }
void rgb_marquee_reset(void) {}

// Flash. As in fds_util.c, a record is a whole number of words.
static struct { uint16_t id, key, length; uint8_t data[4600]; } records[20];
static int record_count;
static int find(uint16_t id, uint16_t key) {
    for (int i = 0; i < record_count; i++) {
        if (records[i].id == id && records[i].key == key) return i;
    }
    return -1;
}
bool fds_is_exists(uint16_t id, uint16_t key) { return find(id, key) >= 0; }
bool fds_read_sync(uint16_t id, uint16_t key, uint16_t *length, uint8_t *buffer) {
    int i = find(id, key);
    if (i < 0 || records[i].length > *length) {
        *length = 0;
        return false;
    }
    *length = records[i].length;
    memcpy(buffer, records[i].data, *length);
    return true;
}
bool fds_write_sync(uint16_t id, uint16_t key, uint16_t length, void *buffer) {
    int i = find(id, key);
    if (i < 0) i = record_count++;
    assert(record_count <= 20 && length <= sizeof(records[i].data));
    records[i].id = id;
    records[i].key = key;
    records[i].length = (length + 3) / 4 * 4;
    memcpy(records[i].data, buffer, length);
    return true;
}
int fds_delete_sync(uint16_t id, uint16_t key) {
    int i = find(id, key);
    if (i < 0) return 0;
    records[i].id = 0xFFFF;
    return 1;
}
static int slot_record(uint8_t slot, tag_sense_type_t side) { return find(FDS_SLOT_TAG_DUMP_FILE_ID_BASE + slot, side); }

// LF hardware
static host_lpcomp_t lpcomp_registers;
host_lpcomp_t *NRF_LPCOMP = &lpcomp_registers;
static nrfx_lpcomp_event_handler_t lpcomp_handler;
static nrfx_pwm_handler_t pwm_handler;
static bool lpcomp_on, lf_field;
static const nrf_pwm_sequence_t *playing;
nrfx_err_t nrfx_lpcomp_init(const nrfx_lpcomp_config_t *config, nrfx_lpcomp_event_handler_t handler) {
    (void)config;
    lpcomp_handler = handler;
    lpcomp_on = true;
    return 0;
}
void nrfx_lpcomp_uninit(void) { lpcomp_handler = NULL; lpcomp_on = false; }
void nrfx_lpcomp_enable(void) { lpcomp_on = true; }
void nrfx_lpcomp_disable(void) { lpcomp_on = false; }
uint32_t nrf_lpcomp_result_get(void) { return lf_field; }
nrfx_err_t nrfx_pwm_init(const nrfx_pwm_t *pwm, const nrfx_pwm_config_t *config, nrfx_pwm_handler_t handler) {
    (void)pwm;
    (void)config;
    pwm_handler = handler;
    return 0;
}
void nrfx_pwm_uninit(const nrfx_pwm_t *pwm) { (void)pwm; playing = NULL; }
uint32_t nrfx_pwm_simple_playback(const nrfx_pwm_t *pwm, const nrf_pwm_sequence_t *seq, uint16_t count, uint32_t flags) {
    (void)pwm;
    (void)count;
    (void)flags;
    assert(seq != NULL);
    playing = seq;
    return 0;
}
static void lf_burst_ends(void) {
    playing = NULL;
    pwm_handler(NRFX_PWM_EVT_STOPPED);
}
static void lf_field_on(void) {
    lf_field = true;
    if (lpcomp_on) lpcomp_handler(NRF_LPCOMP_EVENT_UP);
}
static void lf_field_off(void) {
    lf_field = false;
    if (playing != NULL) lf_burst_ends();
}
// A number for the waveform that is playing, or 0
static uint32_t lf_waveform(void) {
    uint32_t hash = playing != NULL;
    for (int i = 0; playing != NULL && i < playing->length; i++) hash = hash * 31 + playing->values.p_raw[i];
    return hash;
}
// Bring a reader up, note what it gets, and take it away
static uint32_t read_lf(void) {
    lf_field_on();
    uint32_t card = lf_waveform();
    lf_field_off();
    return card;
}

// The measurements of a trimmed slot, without the SAADC
host_saadc_t *NRF_SAADC;
bool lf_carrier_look(lf_carrier_result_t *r) { return false; }
bool lf_carrier_check(int32_t learned_ppm10, bool *differs) { return false; }
bool lf_carrier_find_crest(int32_t ppm10) { abort(); }
void lf_carrier_start_burst(uint32_t task, uint8_t offset, uint32_t frame_ticks, uint16_t frames) { abort(); }
void lf_carrier_start_loop(uint32_t task, uint8_t offset, uint32_t frame_ticks, uint16_t frames) { abort(); }
void lf_drive_phase_begin(uint16_t entries, uint32_t frame_ticks, int32_t ppm10) { abort(); }
void lf_drive_phase_end(void) {}

// HF hardware
static host_nfct_t nfct_registers;
host_nfct_t *NRF_NFCT = &nfct_registers;
static void (*nfct_handler)(nrfx_nfct_evt_t const *event);
uint32_t nrfx_nfct_init(nrfx_nfct_config_t const *config) { nfct_handler = config->cb; return 0; }
void nrfx_nfct_uninit(void) { nfct_handler = NULL; }
static uint8_t reply[600];
static uint32_t reply_bits;
static void on_reply(const uint8_t *data, uint16_t bits) { memcpy(reply, data, (bits + 7) / 8); reply_bits = bits; }
void nfc_tag_14a_data_process(uint8_t *data);
void nfc_tag_14a_set_tx_sniff_cb(void (*cb)(const uint8_t *, uint16_t));
static uint32_t hf_send(const uint8_t *data, int bits) {
    uint8_t frame[64] = {0}, parity[32] = {0};
    if (nfct_handler == NULL) return 0;
    nfct_registers.RXD.AMOUNT = nfc_tag_14a_wrap_frame(data, bits, parity, frame);
    nfct_registers.TXD.AMOUNT = 0;
    reply_bits = 0;
    nfc_tag_14a_data_process(frame);
    nfc_tag_14a_set_tx_sniff_cb(on_reply);
    nrfx_nfct_evt_t event = {.evt_id = NRFX_NFCT_EVT_TX_FRAMESTART};
    nfct_handler(&event);
    return reply_bits;
}
// The first UID bytes that a reader gets, or 0 if no card answers
static uint32_t read_hf(void) {
    uint8_t wupa = 0x52, anticollision[] = {0x93, 0x20};
    if (!hf_send(&wupa, 7) && !hf_send(&wupa, 7)) return 0;
    if (!hf_send(anticollision, 16)) return 0;
    return (uint32_t)reply[0] << 24 | reply[1] << 16 | reply[2] << 8 | reply[3];
}
static void hf_select(void) {
    assert(read_hf() != 0);
    uint8_t select[9] = {0x93, 0x70};
    memcpy(select + 2, reply, 5);
    calc_14a_crc_lut(select, 7, select + 7);
    assert(hf_send(select, 72));
}

// The other HF card types. Their data starts with the same anti-collision data as nfc_14a_4.c's.
static tag_data_buffer_t *other_hf;
static nfc_tag_14a_coll_res_reference_t *other_coll_res(void) {
    static nfc_tag_14a_coll_res_reference_t ref;
    nfc_tag_14a_coll_res_entity_t *entity = (nfc_tag_14a_coll_res_entity_t *)other_hf->buffer;
    ref = (nfc_tag_14a_coll_res_reference_t) {&entity->size, entity->atqa, entity->sak, entity->uid, &entity->ats};
    return &ref;
}
static int other_size(tag_specific_type_t type) { return type == TAG_TYPE_MIFARE_4096 ? 4200 : 1100; }
static int other_load(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    other_hf = buffer;
    nfc_tag_14a_handler_t handler = {.get_coll_res = other_coll_res};
    nfc_tag_14a_set_handler(&handler);
    return other_size(type);
}
static int other_save(tag_specific_type_t type) { return other_hf == NULL ? 0 : other_size(type); }
#define OTHER_TYPE(name) \
    int name##_data_loadcb(tag_specific_type_t t, tag_data_buffer_t *b) { return other_load(t, b); } \
    int name##_data_savecb(tag_specific_type_t t, tag_data_buffer_t *b) { (void)b; return other_save(t); } \
    bool name##_data_factory(uint8_t s, tag_specific_type_t t) { (void)s; (void)t; return false; }
OTHER_TYPE(nfc_tag_mf1)
OTHER_TYPE(nfc_tag_mf0_ntag)
OTHER_TYPE(nfc_tag_seos)

// Slots
static tag_slot_config_t config = {.version = TAG_SLOT_CONFIG_CURRENT_VERSION};
static void set_lf(uint8_t slot, tag_specific_type_t type, bool enabled) {
    config.slots[slot].tag_lf = type;
    config.slots[slot].enabled_lf = enabled;
}
static void set_hf(uint8_t slot, tag_specific_type_t type, bool enabled) {
    config.slots[slot].tag_hf = type;
    config.slots[slot].enabled_hf = enabled;
}
static void em410x_record(uint8_t slot, uint8_t number) {
    uint8_t id[5] = {1, 2, 3, 4, number};
    fds_write_sync(FDS_SLOT_TAG_DUMP_FILE_ID_BASE + slot, TAG_SENSE_LF, sizeof(id), id);
}
// An HF card of `size` bytes with the UID 01 02 03 `number`. The rest of the record is 0xEE.
static void hf_record(uint8_t slot, uint8_t number, int size) {
    static uint8_t data[4500];
    memset(data, 0xEE, sizeof(data));
    nfc_tag_14a_coll_res_entity_t *entity = (nfc_tag_14a_coll_res_entity_t *)data;
    memset(entity, 0, sizeof(*entity));
    entity->size = NFC_TAG_14A_UID_SINGLE_SIZE;
    entity->atqa[0] = 4;
    memcpy(entity->uid, (uint8_t[]) {1, 2, 3, number}, 4);
    if (size == sizeof(nfc_tag_14a_4_information_t)) data[offsetof(nfc_tag_14a_4_information_t, static_resp_count)] = 0;
    fds_write_sync(FDS_SLOT_TAG_DUMP_FILE_ID_BASE + slot, TAG_SENSE_HF, size, data);
}
#define HF_UID(number) (0x01020300u | (number))
#define SIZE_14A_4 ((int)sizeof(nfc_tag_14a_4_information_t))
static void start_up(uint8_t slot) {
    config.active_slot = slot;
    fds_write_sync(FDS_EMULATION_CONFIG_FILE_ID, FDS_EMULATION_CONFIG_RECORD_KEY, sizeof(config), &config);
    tag_emulation_init();
    tag_emulation_sense_run();
}
// Slot 0 holds an EM410x card and an ISO14443-4 card. Slot 1 has the types given.
static void two_slots(tag_specific_type_t lf, tag_specific_type_t hf) {
    set_lf(0, TAG_TYPE_EM410X, true);
    set_hf(0, TAG_TYPE_HF14A_4, true);
    em410x_record(0, 1);
    hf_record(0, 1, SIZE_14A_4);
    set_lf(1, lf, true);
    set_hf(1, hf, true);
}
static void check_nothing_plays(void) {
    uint32_t lf = read_lf(), hf = read_hf();
    if (lf || hf) printf("LF %s, HF %s\n", lf ? "plays a card" : "silent", hf ? "plays a card" : "silent");
    assert(lf == 0 && hf == 0);
}
static void check_first_card_plays(void) {
    assert(read_lf() != 0);
    assert(read_hf() == HF_UID(1));
}

static void loaded_slots(void) {
    two_slots(TAG_TYPE_EM410X, TAG_TYPE_MIFARE_1024);
    em410x_record(1, 2);
    hf_record(1, 2, 1100);
    start_up(0);
    uint32_t first = read_lf();
    check_first_card_plays();
    tag_emulation_change_slot(1, true);
    assert(read_lf() != 0 && read_lf() != first);
    assert(read_hf() == HF_UID(2));
    tag_emulation_change_slot(0, true);
    assert(read_lf() == first);
    check_first_card_plays();
}
static void unknown_type_switch(void) {
    two_slots(UNKNOWN_LF, UNKNOWN_HF);
    start_up(0);
    check_first_card_plays();
    tag_emulation_change_slot(1, true);
    check_nothing_plays();
}
static void no_record_switch(void) {
    two_slots(TAG_TYPE_EM410X, TAG_TYPE_HF14A_4);
    start_up(0);
    tag_emulation_change_slot(1, true);
    check_nothing_plays();
}
// In reader mode a slot command changes the slot without a sense switch
static void change_in_reader_mode(void) {
    tag_emulation_sense_end();
    tag_emulation_change_slot(2, false);
    tag_emulation_change_slot(0, false);
    tag_emulation_change_slot(1, false);
    tag_emulation_sense_run();
}
static void unknown_type_reader_mode(void) {
    two_slots(UNKNOWN_LF, UNKNOWN_HF);
    start_up(0);
    change_in_reader_mode();
    check_nothing_plays();
}
static void no_record_reader_mode(void) {
    two_slots(TAG_TYPE_EM410X, TAG_TYPE_HF14A_4);
    start_up(0);
    change_in_reader_mode();
    check_nothing_plays();
}
static void after_disabled_card(tag_specific_type_t lf, tag_specific_type_t hf) {
    two_slots(lf, hf);
    set_lf(0, TAG_TYPE_EM410X, false);
    set_hf(0, TAG_TYPE_HF14A_4, false);
    start_up(0);
    check_nothing_plays();
    tag_emulation_change_slot(1, true);
    check_nothing_plays();
}
static void unknown_type_after_disabled_card(void) { after_disabled_card(UNKNOWN_LF, UNKNOWN_HF); }
static void no_record_after_disabled_card(void) { after_disabled_card(TAG_TYPE_EM410X, TAG_TYPE_HF14A_4); }
static void start_up_unknown_type(void) {
    two_slots(UNKNOWN_LF, UNKNOWN_HF);
    start_up(1);
    check_nothing_plays();
}
static void start_up_no_record(void) {
    two_slots(TAG_TYPE_EM410X, TAG_TYPE_HF14A_4);
    start_up(1);
    check_nothing_plays();
}
static void empty_and_disabled_sides(void) {
    two_slots(TAG_TYPE_UNDEFINED, TAG_TYPE_UNDEFINED);
    set_lf(2, TAG_TYPE_EM410X, false);
    set_hf(2, TAG_TYPE_HF14A_4, false);
    start_up(0);
    for (uint8_t slot = 1; slot < 3; slot++) {
        tag_emulation_change_slot(slot, true);
        check_nothing_plays();
        tag_emulation_change_slot(0, true);
        check_first_card_plays();
    }
}
// The active slot changes to a type it has no record for, while a reader is on both antennas
static void type_change_no_record(void) {
    two_slots(TAG_TYPE_UNDEFINED, TAG_TYPE_UNDEFINED);
    start_up(0);
    lf_field_on();
    hf_select();
    tag_emulation_delete_data(1, TAG_SENSE_LF);
    records[slot_record(0, TAG_SENSE_LF)].id = 0xFFFF;
    records[slot_record(0, TAG_SENSE_HF)].id = 0xFFFF;
    tag_emulation_change_type(0, TAG_TYPE_HID_PROX);
    tag_emulation_change_type(0, TAG_TYPE_MIFARE_1024);
    if (playing != NULL) lf_burst_ends();  // unless clearing the card stopped it
    assert(playing == NULL);
    uint8_t rats[4] = {0xE0, 0x80};
    calc_14a_crc_lut(rats, 2, rats + 2);
    assert(hf_send(rats, 32) == 0);
    lf_field_off();
    check_nothing_plays();
    // The default data loads and plays
    assert(tag_emulation_factory_data(0, TAG_TYPE_HID_PROX));
    assert(read_lf() != 0);
}
static void deleted_card(void) {
    two_slots(TAG_TYPE_UNDEFINED, TAG_TYPE_UNDEFINED);
    start_up(0);
    tag_emulation_delete_data(0, TAG_SENSE_LF);
    tag_emulation_delete_data(0, TAG_SENSE_HF);
    check_nothing_plays();
    tag_emulation_change_type(0, TAG_TYPE_EM410X);
    tag_emulation_change_type(0, TAG_TYPE_HF14A_4);
    tag_emulation_slot_set_enable(0, TAG_SENSE_LF, true);
    tag_emulation_slot_set_enable(0, TAG_SENSE_HF, true);
    tag_emulation_change_slot(0, true);
    check_nothing_plays();
}
// Setting another slot's type leaves the active slot's card alone, on the air and in flash
static void type_change_other_slot(void) {
    two_slots(TAG_TYPE_EM410X, TAG_TYPE_MIFARE_1024);
    em410x_record(1, 2);
    hf_record(1, 2, 1100);
    start_up(0);
    uint32_t first = read_lf();
    for (uint8_t slot = 1; slot < 3; slot++) {  // slot 2 has no records
        tag_emulation_change_type(slot, TAG_TYPE_EM410X);
        tag_emulation_change_type(slot, TAG_TYPE_MIFARE_1024);
        assert(read_lf() == first);
        assert(read_hf() == HF_UID(1));
        tag_emulation_save();
        assert(records[slot_record(0, TAG_SENSE_LF)].data[4] == 1);
        assert(records[slot_record(0, TAG_SENSE_HF)].length >= SIZE_14A_4);
    }
    tag_emulation_change_slot(1, true);
    tag_emulation_change_slot(0, true);
    assert(read_lf() == first);
    assert(read_hf() == HF_UID(1));
}
// A record shorter than the type's data is not filled up with the last card
static void short_record(void) {
    two_slots(TAG_TYPE_HID_PROX, TAG_TYPE_MIFARE_4096);
    set_lf(0, TAG_TYPE_HID_PROX, true);
    set_hf(0, TAG_TYPE_MIFARE_4096, true);
    uint8_t hid[13];
    memset(hid, 0x5A, sizeof(hid));
    fds_write_sync(FDS_SLOT_TAG_DUMP_FILE_ID_BASE, TAG_SENSE_LF, sizeof(hid), hid);
    hf_record(0, 1, 4200);
    em410x_record(1, 2);
    hf_record(1, 2, 1100);
    start_up(0);
    tag_emulation_change_slot(1, true);
    tag_data_buffer_t *lf = get_buffer_by_tag_type(TAG_TYPE_HID_PROX), *hf = get_buffer_by_tag_type(TAG_TYPE_MIFARE_4096);
    for (int i = 8; i < lf->length; i++) assert(lf->buffer[i] == 0);
    for (int i = 1100; i < hf->length; i++) assert(hf->buffer[i] == 0);
}
// Leaving a slot that has no record doesn't save the last slot's card in it
static void save_no_record(void) {
    two_slots(TAG_TYPE_EM410X, TAG_TYPE_HF14A_4);
    set_hf(2, TAG_TYPE_MIFARE_1024, true);
    hf_record(2, 3, 1100);
    start_up(0);
    for (int i = 0; i < 2; i++) {
        tag_emulation_change_slot(1, true);
        tag_emulation_change_slot(i == 0 ? 2 : 0, true);
        assert(slot_record(1, TAG_SENSE_LF) < 0);
        assert(slot_record(1, TAG_SENSE_HF) < 0);
    }
    check_first_card_plays();
}
static void save_after_start_up_no_record(void) {
    two_slots(TAG_TYPE_EM410X, TAG_TYPE_HF14A_4);
    start_up(1);
    tag_emulation_save();
    assert(slot_record(1, TAG_SENSE_HF) < 0);
}
// A card that the user sets in the slot after its load failed plays, and the save writes it
static void card_set_later(void) {
    two_slots(TAG_TYPE_EM410X, TAG_TYPE_HF14A_4);
    start_up(0);
    uint32_t first = read_lf();
    tag_emulation_change_slot(1, true);
    uint8_t id[5] = {1, 2, 3, 4, 1};  // slot 0's card
    memcpy(get_buffer_by_tag_type(TAG_TYPE_EM410X)->buffer, id, sizeof(id));
    tag_emulation_load_by_buffer(TAG_TYPE_EM410X, false);
    assert(read_lf() == first);
    tag_emulation_change_slot(0, true);
    assert(slot_record(1, TAG_SENSE_LF) >= 0);
    tag_emulation_change_slot(1, true);
    assert(read_lf() == first);
}

#define CASE(name) {#name, name}
static const struct { const char *name; void (*run)(void); } cases[] = {
    @CASES@
};
int main(int argc, char **argv) {
    assert(argc == 2);
    for (size_t i = 0; i < ARRAYLEN(cases); i++) {
        if (strcmp(cases[i].name, argv[1]) == 0) {
            cases[i].run();
            return 0;
        }
    }
    return 2;
}
"""

CASES = """
    loaded_slots unknown_type_switch no_record_switch unknown_type_reader_mode no_record_reader_mode
    unknown_type_after_disabled_card no_record_after_disabled_card start_up_unknown_type start_up_no_record
    empty_and_disabled_sides type_change_no_record deleted_card type_change_other_slot short_record
    save_no_record save_after_start_up_no_record card_set_later
""".split()


class TestSlotLoad(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        folder = Path(temp.name)
        (folder / "host.h").write_text(HOST_HEADER)
        (folder / "rfid_main.h").write_text(RFID_MAIN_HEADER)
        for name in SDK_HEADERS:
            (folder / name).parent.mkdir(exist_ok=True)
            (folder / name).write_text('#include "host.h"\n')
        (folder / "test.c").write_text(HOST_TEST.replace("@CASES@", ", ".join(f"CASE({case})" for case in CASES)))
        cls.binary = folder / "test"
        includes = [folder, NFCTAG, NFCTAG / "lf", NFCTAG / "lf" / "protocols", NFCTAG / "lf" / "utils", NFCTAG / "hf"]
        includes += [SOURCE, SOURCE / "rfid", SOURCE / "utils"]
        command = ["gcc", "-std=gnu11", "-w", "-fshort-enums", "-DNRF52840_XXAA"]
        command += [*(f"-I{folder}" for folder in includes), str(folder / "test.c")]
        command += [str(NFCTAG / name) for name in ("tag_emulation.c", "tag_persistence.c", "lf/lf_tag_em.c", "lf/lf_emu_options.c", "lf/lf_emu_trim.c")]
        command += [str(NFCTAG / "hf" / name) for name in ("nfc_14a.c", "nfc_14a_4.c")]
        command += [str(path) for part in ("protocols", "protocols/thin", "utils") for path in sorted((NFCTAG / "lf" / part).glob("*.c"))]
        command += [str(SOURCE / "rfid" / name) for name in ("byte_mirror.c", "crc_utils.c", "hex_utils.c", "parity.c")]
        command += ["-lm", "-o", str(cls.binary)]
        subprocess.run(command, check=True)

    def test_cases(self):
        for case in CASES:
            with self.subTest(case=case):
                result = subprocess.run([str(self.binary), case], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
