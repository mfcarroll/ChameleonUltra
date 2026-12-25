#!/usr/bin/env python3
"""
Host tests for the pause of BLE advertising during LF reader commands.

One test reads the command table: every command that turns the 125 kHz field on must have the pause. The other runs the
generic scan and write commands through the firmware's command function, readers and pause, with a fake radio.
"""

import re
import unittest

from lf_host import LF, REGISTRY_SOURCES, SOURCE_ROOT, compile_and_run
from lf_host_card import LOOP_CFLAGS, LOOP_HEADERS, READER
from lf_host_psk import DELAY_HEADER
from test_lf_commands import source_text

ROW = re.compile(
    r"^ *\{ *(?P<cmd>DATA_CMD_\w+), *(?P<before>\w+), *(?P<run>\w+), *(?P<after>\w+) *\},",
    re.MULTILINE,
)
FUNCTION = re.compile(
    r"^(?:\w[\w \*]*?[ \*])(?P<name>\w+)\([^;{}()]*\) *\{\n(?P<body>.*?)^\}",
    re.MULTILINE | re.DOTALL,
)


def functions(path):
    """{name: body} for the functions of a firmware file"""
    return {
        m["name"]: m["body"]
        for m in FUNCTION.finditer((SOURCE_ROOT / path).read_text())
    }


def field_users():
    """The names of the functions in app_cmd.c and the LF reader that can turn the 125 kHz field on"""
    calls = {}
    readers = (SOURCE_ROOT / "rfid" / "reader" / "lf").glob("*.c")
    for path in ("app_cmd.c", *(p.relative_to(SOURCE_ROOT) for p in readers)):
        for name, body in functions(path).items():
            calls.setdefault(name, set()).update(re.findall(r"\b(\w+)\(", body))
    users = {"start_lf_125khz_radio"}
    while True:
        more = {name for name, called in calls.items() if called & users} - users
        if not more:
            return users
        users |= more


PRELUDE = r"""
#include <assert.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

#include "app_cmd.h"
#include "app_status.h"
#include "bsp_time.h"
#include "data_cmd.h"
#include "lf_125khz_radio.h"
#include "lf_ask_demod.h"
#include "lf_fsk_demod.h"
#include "lf_psk_demod.h"
#include "lf_reader_data.h"
#include "lf_reader_main.h"
#include "protocols/t55xx.h"

#define NRF_LOG_INFO(...) ((void)0)
#define NRF_LOG_WARNING(...) ((void)0)
#define NRF_LOG_ERROR(...) ((void)0)
#define ARRAY_SIZE(array) (sizeof(array) / sizeof((array)[0]))
#define LF_EM410X_ELECTRA_TAG_ID_SIZE 13

// The SoftDevice, the settings and the SDK's advertising module
typedef uint32_t ret_code_t;
#define NRF_SUCCESS 0
#define NRF_ERROR_INVALID_STATE 8
#define NRF_ERROR_CONN_COUNT 18
#define BLE_ADV_MODE_IDLE 0
#define BLE_ADV_MODE_FAST 4
#define PM_PEER_ID_LIST_SKIP_NO_ID_ADDR 1
static struct {
    uint8_t adv_handle;
    uint8_t adv_mode_current;
} m_advertising = {0, BLE_ADV_MODE_FAST};
static bool advertising;
static bool setting_on;
static bool g_is_ble_connected;
static uint32_t stops;
static uint32_t starts;
static bool settings_get_ble_advertising_enable(void) { return setting_on; }
static bool settings_get_ble_pairing_enable_first_load(void) { return true; }
static void whitelist_set(int skip) { (void)skip; assert(!advertising); }
static ret_code_t sd_ble_gap_adv_stop(uint8_t handle) {
    (void)handle;
    if (!advertising) {
        return NRF_ERROR_INVALID_STATE;
    }
    advertising = false;
    stops++;
    return NRF_SUCCESS;
}
static ret_code_t ble_advertising_start(void *module, uint8_t mode) {
    (void)module;
    assert(mode == BLE_ADV_MODE_FAST && !advertising);
    if (g_is_ble_connected) {
        return NRF_ERROR_CONN_COUNT;
    }
    advertising = true;
    starts++;
    return NRF_SUCCESS;
}

// The field, the edge interrupt, the ADC and the clock. bsp_wdt_feed() runs once in every pass of a read loop.
#define BATCH 2048
static autotimer timer;
static bool timer_busy;
static bool field_on;
static uint32_t fields;     // how often the field came on
static uint32_t noisy_ms;   // how long the field was on while the unit advertised
static uint32_t total_ms;
static uint32_t disconnect_at;  // the client leaves after this time. 0: it stays
static RIO_CALLBACK_S edge;
static lf_adc_callback_t adc;
static void pass_time(uint32_t ms) {
    timer.time += ms;
    total_ms += ms;
    noisy_ms += field_on && advertising ? ms : 0;
    if (disconnect_at != 0 && total_ms >= disconnect_at) {
        // The SDK's advertising module starts advertising again when a client leaves
        disconnect_at = 0;
        g_is_ble_connected = false;
        advertising = true;
    }
}
autotimer *bsp_obtain_timer(uint32_t start_value) {
    assert(!timer_busy);
    timer_busy = true;
    timer.time = start_value;
    return &timer;
}
void bsp_return_timer(autotimer *t) {
    assert(t == &timer && timer_busy);
    timer_busy = false;
}
void bsp_delay_ms(uint16_t ms) { pass_time(ms); }
void bsp_wdt_feed(void) {
    static nrf_saadc_value_t samples[BATCH];
    pass_time(adc != NULL ? 16 : 1);
    if (edge != NULL) {
        edge();
    }
    if (adc != NULL) {
        adc(samples, BATCH);
    }
}
void start_lf_125khz_radio(void) {
    assert(!field_on);
    field_on = true;
    fields++;
}
void stop_lf_125khz_radio(void) { field_on = false; }
void lf_125khz_radio_gpiote_enable(void) {}
void lf_125khz_radio_gpiote_disable(void) {}
void lf_125khz_radio_saadc_phase_set(uint8_t ticks) { (void)ticks; }
void lf_125khz_radio_saadc_enable(lf_adc_callback_t cb) { adc = cb; }
void lf_125khz_radio_saadc_disable(void) { adc = NULL; }
void register_rio_callback(RIO_CALLBACK_S cb) { edge = cb; }
void unregister_rio_callback(void) { edge = NULL; }
uint32_t get_lf_counter_value(void) { return 64; }
void clear_lf_counter_value(void) {}

// The demodulators. They find a card after one batch or 100 edges, if there is one.
static bool card_present;
static bool no_memory;
static uint32_t fed;
bool lf_ask_demod_start(lf_ask_demod_t *d, const protocol *p) { (void)d; (void)p; fed = 0; return !no_memory; }
bool lf_ask_demod_feed(lf_ask_demod_t *d, uint16_t interval, uint8_t *data) {
    (void)d;
    (void)interval;
    data[0] = 0x5A;
    return card_present && ++fed == 100;
}
bool lf_fsk_demod_start(lf_fsk_demod_t *d, const protocol *p) { (void)d; (void)p; fed = 0; return !no_memory; }
void lf_fsk_demod_stop(lf_fsk_demod_t *d) { (void)d; }
void lf_fsk_demod_break(lf_fsk_demod_t *d) { (void)d; }
bool lf_fsk_demod_feed(lf_fsk_demod_t *d, uint16_t sample, uint8_t *data) {
    (void)d;
    (void)sample;
    data[0] = 0x5A;
    return card_present && ++fed == BATCH;
}
bool lf_psk_demod_supports(const protocol *p) { return p->mod.modulation == LF_MODULATION_PSK && p->mod.coding != LF_PSK_3; }
bool lf_psk_demod_start(lf_psk_demod_t *d, const protocol *p) { (void)p; d->samples = 0; return true; }
void lf_psk_demod_break(lf_psk_demod_t *d) { d->samples = 0; }
bool lf_psk_demod_feed(lf_psk_demod_t *d, uint16_t sample, uint8_t *data) {
    (void)sample;
    data[0] = 0x5A;
    return ++d->samples == BATCH && card_present;
}
uint32_t lf_psk_demod_strength(const lf_psk_demod_t *d) { return d->samples; }

// The older readers. Only EM410x's can run here.
bool em410x_read(uint8_t *data, uint32_t timeout_ms) {
    start_lf_125khz_radio();
    pass_time(card_present ? 40 : timeout_ms);
    stop_lf_125khz_radio();
    data[0] = 0;
    data[1] = TAG_TYPE_EM410X_32;
    return card_present;
}
#define NOT_HERE(name, ...) bool name(__VA_ARGS__) { abort(); }
NOT_HERE(ioprox_read, uint8_t *data, uint8_t format_hint, uint32_t timeout_ms)
NOT_HERE(hidprox_read, uint8_t *data, uint8_t format_hint, uint32_t timeout_ms)
NOT_HERE(paradox_read, uint8_t *data, uint32_t timeout_ms)
NOT_HERE(pac_read, uint8_t *data, uint32_t timeout_ms)
NOT_HERE(viking_read, uint8_t *data, uint32_t timeout_ms)
NOT_HERE(jablotron_read, uint8_t *data, uint32_t timeout_ms)
NOT_HERE(pyramid_read, uint8_t *data, uint32_t timeout_ms)
NOT_HERE(indala_read, uint8_t *data, uint32_t timeout_ms)

static uint32_t writes;
void t55xx_reset_passwd(uint32_t old_passwd, uint32_t new_passwd) { (void)old_passwd; (void)new_passwd; }
void t55xx_write_data(uint32_t passwd, uint32_t *blks, uint8_t blk_count) {
    (void)passwd;
    (void)blks;
    (void)blk_count;
    assert(field_on);
    pass_time(50);
    writes++;
}

void t55xx_send_cmd(uint8_t opcode, uint32_t *passwd, uint8_t data_len, uint32_t *data, uint8_t block) { abort(); }

typedef enum { DEVICE_MODE_READER, DEVICE_MODE_TAG } device_mode_t;
static device_mode_t mode = DEVICE_MODE_READER;
static device_mode_t get_device_mode(void) { return mode; }

static uint16_t answered;
static uint32_t answers;
data_frame_tx_t *data_frame_make(uint16_t cmd, uint16_t status, uint16_t length, uint8_t *data) {
    static data_frame_tx_t frame;
    (void)cmd;
    (void)length;
    (void)data;
    answered = status;
    return &frame;
}
static void auto_response_data(data_frame_tx_t *resp) { assert(resp != NULL); answers++; }
"""

TEST = r"""
enum { ON, OFF_BY_SETTING, NOT_RUNNING, CONNECTED, CLIENT_LEAVES, STATES };

// Runs a command in each state of the BLE radio and checks that advertising is afterwards as it was
static void check(uint16_t cmd, const uint8_t *request, uint16_t length, uint16_t status, uint32_t expected_fields) {
    for (int state = 0; state < STATES; state++) {
        setting_on = state != OFF_BY_SETTING;
        advertising = state == ON;
        g_is_ble_connected = state >= CONNECTED;
        disconnect_at = state == CLIENT_LEAVES ? 1 : 0;
        stops = starts = fields = noisy_ms = total_ms = answers = 0;
        uint8_t data[64] = {0};
        assert(length <= sizeof(data));
        memcpy(data, request, length);

        on_data_frame_received(cmd, 0, length, data);

        assert(answered == status && answers == 1);
        assert(!field_on && fields == expected_fields && edge == NULL && adc == NULL && !timer_busy);
        assert(!m_lf_adv_paused && stops == starts);
        const bool left = state == CLIENT_LEAVES && disconnect_at == 0;
        assert(advertising == (state == ON || left) && g_is_ble_connected == (state >= CONNECTED && !left));
        assert(stops == (state == ON && mode == DEVICE_MODE_READER));
        if (state != CLIENT_LEAVES) {
            assert(noisy_ms == 0);
        }
    }
}
#define CHECK(cmd, status, fields, ...) \
    check(cmd, (const uint8_t[]) {__VA_ARGS__}, sizeof((const uint8_t[]) {__VA_ARGS__}), status, fields)

int main(void) {
    static const uint8_t none[1];
    uint32_t readable = 0;
    const protocol *p;
    for (uint8_t i = 0; (p = lf_protocol_at(i)) != NULL; i++) {
        const uint8_t type[2] = {p->tag_type >> 8, (uint8_t)p->tag_type};
        card_present = false;
        const bool em410x = p->tag_type == TAG_TYPE_EM410X_16 || p->tag_type == TAG_TYPE_EM410X_32;
        const bool has_reader = em410x || (p->decode != NULL && (p->mod.modulation == LF_MODULATION_FSK
            || (p->mod.modulation == LF_MODULATION_ASK && p->mod.coding != LF_ASK_NRZ) || lf_psk_demod_supports(p)));
        if (!has_reader) {
            check(DATA_CMD_LF_PROTOCOL_SCAN, type, 2, STATUS_NOT_IMPLEMENTED, 0);
            continue;
        }
        readable++;
        check(DATA_CMD_LF_PROTOCOL_SCAN, type, 2, STATUS_LF_TAG_NO_FOUND, 1);
        card_present = true;
        // The fake EM410x reader finds an RF/32 card. For the RF/16 type that is no card.
        const bool other = p->tag_type == TAG_TYPE_EM410X_16;
        check(DATA_CMD_LF_PROTOCOL_SCAN, type, 2, other ? STATUS_LF_TAG_NO_FOUND : STATUS_LF_TAG_OK, 1);
        if (!em410x && p->mod.modulation != LF_MODULATION_PSK) {
            no_memory = true;
            check(DATA_CMD_LF_PROTOCOL_SCAN, type, 2, STATUS_LF_TAG_NO_FOUND, 0);
            no_memory = false;
        }
    }
    assert(readable > 20);

    CHECK(DATA_CMD_LF_PROTOCOL_SCAN, STATUS_PAR_ERR, 0, 0, 99);
    CHECK(DATA_CMD_LF_PROTOCOL_SCAN, STATUS_PAR_ERR, 0, 0);
    check(DATA_CMD_LF_PROTOCOL_SCAN, none, 0, STATUS_PAR_ERR, 0);

    // EM410x at RF/32: the card, the new key, an old key and the flags byte
    const uint8_t type = TAG_TYPE_EM410X_32;
    CHECK(DATA_CMD_LF_PROTOCOL_WRITE_TO_T55XX, STATUS_LF_TAG_OK, 1, 0, type, 1, 2, 3, 4, 5, 0, 0, 0, 0, 0, 0, 0, 0, T55XX_WRITE_FLAG_NO_PASSWORD);
    assert(writes == STATES);
    CHECK(DATA_CMD_LF_PROTOCOL_WRITE_TO_T55XX, STATUS_PAR_ERR, 0, 0, type, 1, 2, 3, 4, 5, 0, 0, 0, 0, 0, 0, 0, 0, 9);
    CHECK(DATA_CMD_LF_PROTOCOL_WRITE_TO_T55XX, STATUS_PAR_ERR, 0, 0, type, 1, 2, 3);
    CHECK(DATA_CMD_LF_PROTOCOL_WRITE_TO_T55XX, STATUS_PAR_ERR, 0, 0, 99);

    // In tag mode the command is refused, and advertising goes on
    mode = DEVICE_MODE_TAG;
    CHECK(DATA_CMD_LF_PROTOCOL_SCAN, STATUS_DEVICE_MODE_ERROR, 0, 0, type);
    return 0;
}
"""


class TestLfAdvGuard(unittest.TestCase):
    def test_every_command_that_uses_the_field_pauses_advertising(self):
        users = field_users()
        rows = list(ROW.finditer((SOURCE_ROOT / "app_cmd.c").read_text()))
        guarded = set()
        for row in rows:
            with self.subTest(command=row["cmd"]):
                pause = "before_lf_reader_run", "after_lf_reader_run"
                if row["run"] in users:
                    self.assertEqual((row["before"], row["after"]), pause)
                    guarded.add(row["cmd"])
                else:
                    self.assertNotIn(row["before"], pause)
                    self.assertNotIn(row["after"], pause)
        # field_users() can miss a function that is written in another style, so check the other way round too. A
        # command whose guard is only the check for reader mode must be one of these, which use the HF antenna.
        plain = {row["cmd"] for row in rows if row["before"] == "before_reader_run"}
        hf = {"HF14A_RAW", "HF14A_SET_FIELD_ON", "HF14A_SET_FIELD_OFF"}
        self.assertEqual(plain, {f"DATA_CMD_{name}" for name in hf})
        # The search above must find commands that reach the field in different ways
        expected = {
            f"DATA_CMD_{name}"
            for name in (
                "EM410X_SCAN",
                "INDALA_SCAN",
                "LF_PROTOCOL_SCAN",
                "LF_PROTOCOL_WRITE_TO_T55XX",
                "LF_T55XX_WRITE",
                "ADC_GENERIC_READ",
                "EM4X05_SCAN",
                "LF_SNIFF",
            )
        }
        self.assertLessEqual(expected, guarded)

    def test_every_exit_resumes_advertising(self):
        app_cmd = (SOURCE_ROOT / "app_cmd.c").read_text()
        rows = [
            m[0]
            for m in ROW.finditer(app_cmd)
            if "LF_PROTOCOL_SCAN" in m["cmd"] or "LF_PROTOCOL_WRITE" in m["cmd"]
        ]
        self.assertEqual(len(rows), 2)
        code = (
            source_text(
                "ble_main.c",
                "bool advertising_pause(void)",
                "/**\n * @brief Terminate the active BLE link",
            )
            + source_text(
                "app_cmd.c",
                "#define LF_PROTOCOL_TYPE_SIZE",
                "static void change_slot_auto(",
            )
            + source_text(
                "app_cmd.c",
                "static bool parse_t55xx_write_keys(",
                "static data_frame_tx_t *cmd_processor_lf_t55xx_write_features(",
            )
            + source_text(
                "app_cmd.c",
                "static data_frame_tx_t *cmd_processor_lf_protocol_scan(",
                "static data_frame_tx_t *cmd_processor_lf_t55xx_write(",
            )
            + source_text(
                "app_cmd.c",
                "static data_frame_tx_t *before_reader_run(",
                "static data_frame_tx_t *before_hf_reader_run(",
            )
            + "static cmd_data_map_t m_data_cmd_map[] = {\n"
            + "\n".join(rows)
            + "\n};\n"
            + app_cmd[app_cmd.index("\nvoid on_data_frame_received(") :]
        )
        compile_and_run(
            PRELUDE + code + TEST,
            sources=(
                *REGISTRY_SOURCES,
                READER + "lf_adc_stream.c",
                READER + "lf_ask_data.c",
                READER + "lf_frame_check.c",
                READER + "lf_fsk_data.c",
                READER + "lf_psk_data.c",
                READER + "lf_reader_main.c",
            ),
            cflags=(
                *LOOP_CFLAGS,
                "-Wno-unused-parameter",
                "-Wno-sign-compare",
                "-DPROJECT_CHAMELEON_ULTRA",
                f"-I{LF / READER}",
            ),
            headers={**LOOP_HEADERS, "bsp_delay.h": DELAY_HEADER},
        )


if __name__ == "__main__":
    unittest.main()
