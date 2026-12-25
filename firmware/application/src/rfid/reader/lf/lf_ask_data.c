#include "bsp_time.h"
#include "bsp_wdt.h"
#include "lf_125khz_radio.h"
#include "lf_ask_demod.h"
#include "lf_reader_data.h"

// Edges that wait for the demodulator. A power of two.
#define EDGE_COUNT (128)

// While a read runs, only the interrupt writes m_head and only the read loop writes m_tail. Both count up and wrap at
// 65536.
static volatile uint16_t *volatile m_edges;  // on the stack of lf_ask_read() while it runs
static volatile uint16_t m_head;
static volatile uint16_t m_tail;

static void edge_cb(void) {
    const uint16_t head = m_head;
    if ((uint16_t)(head - m_tail) >= EDGE_COUNT) {
        // The counter keeps running. The next interval then covers the time up to this edge as well.
        return;
    }
    const uint32_t interval = get_lf_counter_value();
    clear_lf_counter_value();
    m_edges[head % EDGE_COUNT] = interval > UINT16_MAX ? UINT16_MAX : (uint16_t)interval;
    m_head = head + 1;
}

bool lf_ask_read(const protocol *p, uint8_t *data, uint32_t timeout_ms) {
    volatile uint16_t edges[EDGE_COUNT];
    lf_ask_demod_t demod;
    if (!lf_ask_demod_start(&demod, p)) {
        return false;
    }

    m_edges = edges;
    m_head = 0;
    m_tail = 0;
    register_rio_callback(edge_cb);
    lf_125khz_radio_gpiote_enable();
    start_lf_125khz_radio();

    bool found = false;
    autotimer *timer = bsp_obtain_timer(0);
    while (!found && NO_TIMEOUT_1MS(timer, timeout_ms)) {
        const uint16_t tail = m_tail;
        if (tail != m_head) {
            const uint16_t interval = edges[tail % EDGE_COUNT];
            m_tail = tail + 1;
            found = lf_ask_demod_feed(&demod, interval, data);
        }
        bsp_wdt_feed();
    }

    bsp_return_timer(timer);
    stop_lf_125khz_radio();
    lf_125khz_radio_gpiote_disable();
    unregister_rio_callback();
    return found;
}
