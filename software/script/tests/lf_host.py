"""Compile LF firmware code for the host, with stubs for the nRF SDK headers, and run it."""

import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SOURCE_ROOT = ROOT / "firmware" / "application" / "src"
NFCTAG = SOURCE_ROOT / "rfid" / "nfctag"
LF = NFCTAG / "lf"

STUB_HEADERS = {
    "nrf_pwm.h": r"""
#pragma once
#include <stdint.h>

typedef struct {
    uint16_t channel_0;
    uint16_t channel_1;
    uint16_t channel_2;
    uint16_t counter_top;
} nrf_pwm_values_wave_form_t;

typedef union {
    nrf_pwm_values_wave_form_t *p_wave_form;
} nrf_pwm_values_t;

typedef struct {
    nrf_pwm_values_t values;
    uint16_t length;
    uint32_t repeats;
    uint32_t end_delay;
} nrf_pwm_sequence_t;

#define NRF_PWM_VALUES_LENGTH(array) (sizeof(array) / (sizeof(uint16_t)))
""",
    "nordic_common.h": r"""
#pragma once
#define ARRAY_SIZE(array) (sizeof(array) / sizeof((array)[0]))
#define IS_SET(value, bit) (((value) >> (bit)) & 1)
#define SET_BIT(value, bit) ((value) |= (1U << (bit)))
#define UNUSED_PARAMETER(x) ((void)(x))
""",
    "nrf_log.h": r"""
#pragma once
#define NRF_LOG_MODULE_REGISTER() struct lf_host_log_stub
#define NRF_LOG_ERROR(...) ((void)0)
#define NRF_LOG_WARNING(...) ((void)0)
#define NRF_LOG_INFO(...) ((void)0)
#define NRF_LOG_DEBUG(...) ((void)0)
""",
    "nrf_log_ctrl.h": "#pragma once\n",
    "nrf_log_default_backends.h": "#pragma once\n",
}


def compile_and_run(test_source, sources=(), args=(), cflags=(), stdin=None):
    """
    Compile a C program with firmware sources, run it and return its stdout.

    :param test_source: the C program, as text. It includes firmware headers as the firmware does, for example
        "protocols/protocols.h"
    :param sources: firmware .c files, relative to firmware/application/src/rfid/nfctag/lf
    :param args: command line arguments for the program
    :param cflags: extra compiler flags
    :param stdin: text for the program's standard input
    Raises CalledProcessError if the compiler reports a warning or the program fails.
    """
    with tempfile.TemporaryDirectory() as temp_name:
        temp = Path(temp_name)
        for name, text in STUB_HEADERS.items():
            (temp / name).write_text(text)
        harness = temp / "lf_host_test.c"
        harness.write_text(test_source)
        binary = temp / "lf_host_test"
        include_dirs = (
            temp,
            LF,
            LF / "utils",
            NFCTAG,
            SOURCE_ROOT / "rfid",
            SOURCE_ROOT,
        )
        command = [
            "gcc",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            *(f"-I{path}" for path in include_dirs),
            *cflags,
            str(harness),
            *(str(LF / source) for source in sources),
            "-lm",
            "-o",
            str(binary),
        ]
        subprocess.run(command, check=True)
        result = subprocess.run(
            [str(binary), *args],
            check=True,
            input=stdin,
            stdout=subprocess.PIPE,
            text=True,
        )
        return result.stdout
