# make         the program, with the SDRplay API installed on this machine (docs/SDRPLAY.md)
# make bench   the benchmark; needs no API
# make fake    the program with the test double in fake/, for tools/test_sdrplay.py
#
# API in another place:  make SDRPLAY_INC=/opt/x/include SDRPLAY_LIB=/opt/x/lib

CC ?= cc
CFLAGS ?= -O3
WARN = -Wall -Wextra -Wshadow -Werror=incompatible-pointer-types -Werror=int-conversion -Werror=implicit-function-declaration
# -ffp-contract=off: ARM can multiply and add in one step with one rounding, and the compiler's use of that changes with the options.
# Without it every processor and every build gives the same bits.
ALL = -std=gnu11 -fno-math-errno $(WARN) $(CFLAGS) -ffp-contract=off
OUT ?= build
SDRPLAY_INC ?= /usr/local/include
SDRPLAY_LIB ?= /usr/local/lib

.PHONY: all bench fake check-api clean
all: check-api $(OUT)/sdrplay_iq $(OUT)/iq_bench
bench: $(OUT)/iq_bench
fake: $(OUT)/sdrplay_iq_fake $(OUT)/iq_bench

check-api:
	@printf '#include <sdrplay_api.h>\n#ifdef FAKE_SDRPLAY_API\n#error test double\n#endif\nint main(void) { return sdrplay_api_Open(); }\n' | \
	$(CC) -x c - -I$(SDRPLAY_INC) -L$(SDRPLAY_LIB) -Wl,-rpath,$(SDRPLAY_LIB) -lsdrplay_api -o /dev/null || { \
	echo; echo "The SDRplay API (version 3) was not found in $(SDRPLAY_INC) and $(SDRPLAY_LIB)."; \
	echo "Install it yourself from the maker's site; its licence is yours to accept. See docs/SDRPLAY.md."; \
	echo "If it is in another place: make SDRPLAY_INC=... SDRPLAY_LIB=..."; exit 1; } >&2

$(OUT):
	mkdir -p $@

$(OUT)/sdrplay_iq: sdrplay_iq.c iq_path.h | check-api $(OUT)
	$(CC) $(ALL) -I$(SDRPLAY_INC) -o $@ sdrplay_iq.c -L$(SDRPLAY_LIB) -Wl,-rpath,$(SDRPLAY_LIB) -lsdrplay_api -lpthread -lm

$(OUT)/iq_bench: iq_bench.c iq_path.h | $(OUT)
	$(CC) $(ALL) -o $@ iq_bench.c -lpthread -lm

$(OUT)/sdrplay_iq_fake: sdrplay_iq.c iq_path.h fake/fake_sdrplay.c fake/sdrplay_api.h | $(OUT)
	$(CC) $(ALL) -Ifake -o $@ sdrplay_iq.c fake/fake_sdrplay.c -lpthread -lm

clean:
	rm -rf $(OUT)
