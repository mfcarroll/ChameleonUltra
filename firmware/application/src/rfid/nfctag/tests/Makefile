CC ?= cc
CFLAGS ?= -std=c11 -O2 -Wall -Wextra -Werror -fsanitize=address,undefined

test: test_flash_log
	./test_flash_log

test_flash_log: test_flash_log.c lf_ia_trace_golden.h ../flash_log.c ../flash_log.h ../flash_log_port.h ../fm_round.c \
                ../fm_round.h ../field_measure.h ../lf/utils/fm_dsp.h
	$(CC) $(CFLAGS) -I.. -I../lf/utils -o $@ test_flash_log.c ../fm_round.c

clean:
	rm -f test_flash_log

.PHONY: test clean
