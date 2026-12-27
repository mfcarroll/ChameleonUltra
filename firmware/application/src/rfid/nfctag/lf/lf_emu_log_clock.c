#include "app_timer.h"
#include "lf_emu_log.h"

uint32_t lf_emu_log_now_ms(void) {
    return (uint32_t)((uint64_t)app_timer_cnt_get() * 1000u * (APP_TIMER_CONFIG_RTC_FREQUENCY + 1u) / APP_TIMER_CLOCK_FREQ);
}
