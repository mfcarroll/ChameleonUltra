#pragma once

#include <stddef.h>
#include <stdint.h>
#include <stdbool.h>

#include "protocols/protocols.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef void (*RIO_CALLBACK_S)(void);  // Call the function format

void register_rio_callback(RIO_CALLBACK_S P);
void unregister_rio_callback(void);
void gpio_int0_irq_handler(void);

// Counter
uint32_t get_lf_counter_value(void);
void clear_lf_counter_value(void);

bool em410x_read(uint8_t *data, uint32_t timeout_ms);
bool ioprox_read(uint8_t *data, uint8_t format_hint, uint32_t timeout_ms);
bool hidprox_read(uint8_t *data, uint8_t format_hint, uint32_t timeout_ms);
bool paradox_read(uint8_t *data, uint32_t timeout_ms);
bool pac_read(uint8_t *data, uint32_t timeout_ms);
bool viking_read(uint8_t *data, uint32_t timeout_ms);
bool jablotron_read(uint8_t *data, uint32_t timeout_ms);
bool pyramid_read(uint8_t *data, uint32_t timeout_ms);
bool indala_read(uint8_t *data, uint32_t timeout_ms);
// Reads an ASK Manchester or biphase card of a thin codec
bool lf_ask_read(const protocol *p, uint8_t *data, uint32_t timeout_ms);
// Reads an FSK card of a thin codec
bool lf_fsk_read(const protocol *p, uint8_t *data, uint32_t timeout_ms);
// The time limit of a PSK read allows this many choices of the ADC's sample point that find no card
#define LF_PSK_CHOICES (3)
// The client waits 5 s for a scan
#define LF_PSK_TIMEOUT_MAX_MS (4500)
// Reads a PSK card of a thin codec that lf_psk_demod_supports() accepts. Two choices in a row must give the same
// card, and each choice gets a part of timeout_ms. data can change even if it returns false.
bool lf_psk_read(const protocol *p, uint8_t *data, uint32_t timeout_ms);

bool raw_read_to_buffer(uint8_t *data, size_t maxlen, uint32_t timeout_ms, size_t *outlen);

#ifdef __cplusplus
}
#endif
