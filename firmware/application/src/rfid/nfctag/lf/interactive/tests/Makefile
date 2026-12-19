CC ?= cc
CFLAGS ?= -std=c99 -O2 -Wall -Wextra -Werror -fsanitize=address,undefined

test: test_lf_ia_codec test_lf_ia_hitag2 test_lf_hitag2_frame test_lf_ia_carrier test_lf_rdr_frame test_lf_ia_trace \
      test_lf_hitag2_reader
	./test_lf_ia_codec
	./test_lf_ia_hitag2
	./test_lf_hitag2_frame
	./test_lf_ia_carrier
	./test_lf_rdr_frame
	./test_lf_ia_trace
	./test_lf_hitag2_reader

test_lf_ia_codec: test_lf_ia_codec.c ht2_answer_capture.h ht2_cu_answer_capture.h ht2_tag_answer_capture.h ../lf_ia_codec.c ../lf_ia_codec.h
	$(CC) $(CFLAGS) -o $@ test_lf_ia_codec.c ../lf_ia_codec.c

test_lf_ia_hitag2: test_lf_ia_hitag2.c ../lf_ia_hitag2.c ../lf_ia_hitag2.h ../lf_ia_hitag2_cipher.c ../lf_ia_hitag2_cipher.h ../lf_ia_codec.c ../lf_ia_codec.h ../lf_ia.h
	$(CC) $(CFLAGS) -o $@ test_lf_ia_hitag2.c ../lf_ia_hitag2.c ../lf_ia_hitag2_cipher.c ../lf_ia_codec.c

FRAME = ../../../../reader/lf/lf_hitag2_frame

test_lf_hitag2_frame: test_lf_hitag2_frame.c ht2_answer_capture.h ht2_no_tag_capture.h $(FRAME).c $(FRAME).h ../lf_ia_codec.c ../lf_ia_codec.h
	$(CC) $(CFLAGS) -I.. -o $@ test_lf_hitag2_frame.c $(FRAME).c ../lf_ia_codec.c

test_lf_ia_carrier: test_lf_ia_carrier.c ../lf_ia_carrier.c ../lf_ia_carrier.h
	$(CC) $(CFLAGS) -o $@ test_lf_ia_carrier.c ../lf_ia_carrier.c -lm

RDR_FRAME = ../../../../reader/lf/lf_rdr_frame

RDR_TRACE = ../../../../reader/lf/lf_rdr_trace

test_lf_rdr_frame: test_lf_rdr_frame.c $(RDR_FRAME).c $(RDR_FRAME).h $(RDR_TRACE).c $(RDR_TRACE).h ../../../../reader/lf/lf_rdr_ia.h ../lf_ia_codec.h
	$(CC) $(CFLAGS) -I.. -I../../../../reader/lf -o $@ test_lf_rdr_frame.c $(RDR_FRAME).c $(RDR_TRACE).c

test_lf_ia_trace: test_lf_ia_trace.c ../lf_ia_trace.c ../lf_ia_trace.h ../lf_ia_trace_flash.h ../lf_ia.h ../lf_ia_debug.h
	$(CC) $(CFLAGS) -I.. -o $@ test_lf_ia_trace.c

HT2_READER = ../../../../reader/lf/lf_hitag2_reader

# The reader against a simulated tag: the test fakes the reader link and the delays.
test_lf_hitag2_reader: test_lf_hitag2_reader.c $(HT2_READER).c $(HT2_READER).h $(FRAME).c $(FRAME).h ../lf_ia_codec.c ../lf_ia_codec.h
	$(CC) $(CFLAGS) -I.. -I../../../../reader/lf -I../../../../.. -I../../../../../bsp -o $@ test_lf_hitag2_reader.c $(HT2_READER).c $(FRAME).c ../lf_ia_codec.c

# Crypto mode against the Proxmark3's cipher. Needs a Proxmark3 checkout: make PM3=/path/to/proxmark3 test_pm3
PM3 ?=
PM3_CRYPTO = $(PM3)/common/hitag2/hitag2_crypto.c

test_lf_ia_hitag2_pm3: test_lf_ia_hitag2_pm3.c ../lf_ia_hitag2.c ../lf_ia_hitag2.h ../lf_ia_hitag2_cipher.c ../lf_ia_hitag2_cipher.h ../lf_ia_codec.c ../lf_ia_codec.h $(PM3_CRYPTO)
	@test -n "$(PM3)" || { echo "set PM3 to a Proxmark3 checkout"; exit 1; }
	$(CC) -std=c99 -O2 -DON_DEVICE -Ipm3stub -I$(PM3)/common/hitag2 -fsanitize=address,undefined -c -o hitag2_crypto_pm3.o $(PM3_CRYPTO)
	$(CC) $(CFLAGS) -Ipm3stub -I$(PM3)/common/hitag2 -o $@ test_lf_ia_hitag2_pm3.c ../lf_ia_hitag2.c ../lf_ia_hitag2_cipher.c ../lf_ia_codec.c hitag2_crypto_pm3.o

test_pm3: test_lf_ia_hitag2_pm3
	./test_lf_ia_hitag2_pm3

clean:
	rm -f test_lf_ia_codec test_lf_ia_hitag2 test_lf_hitag2_frame test_lf_ia_carrier test_lf_rdr_frame test_lf_ia_trace \
	      test_lf_hitag2_reader test_lf_ia_hitag2_pm3 hitag2_crypto_pm3.o

.PHONY: test test_pm3 clean
