#ifndef BLE_MAIN_H
#define BLE_MAIN_H

#include "ble_bas.h"
#include "ble_gatts.h"
#include "ble_nus.h"
#include "nrfx_saadc.h"

extern uint16_t batt_lvl_in_milli_volts;
extern uint8_t percentage_batt_lvl;

typedef void (*lf_adc_callback_t)(nrf_saadc_value_t *, size_t);

void ble_slave_init(void);
void advertising_start(bool erase_bonds);
void advertising_stop(void);
bool advertising_pause(void);
void advertising_resume(void);
void ble_disconnect(void);
void delete_bonds_all(void);
void nus_data_response(uint8_t *p_data, uint16_t length);
bool is_nus_working(void);
void set_ble_connect_key(uint8_t *key);

void register_lf_adc_callback(lf_adc_callback_t cb);
void unregister_lf_adc_callback(void);

// Lends the SAADC and its two buffers of LF_ADC_BUF_SIZE samples each, for a measurement in tag mode. Between
// lf_adc_borrow() and lf_adc_return() the battery reading is skipped, so the borrower may set the SAADC's registers and
// must put them back. The buffers' contents are only valid until lf_adc_return(). LF readers have the SAADC from
// register_lf_adc_callback() to unregister_lf_adc_callback(). lf_adc_borrow() returns false then, and while the SAADC is
// lent already. They run in reader mode only, so they never start while it is lent.
#define LF_ADC_BUF_SIZE 2048
bool lf_adc_borrow(nrf_saadc_value_t **a, nrf_saadc_value_t **b);
void lf_adc_return(void);

#endif
