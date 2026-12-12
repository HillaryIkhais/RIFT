#
# RIFT-QNX resource manager Makefile (QNX SDP 8.0, x86_64).
#
# Build on a supported QNX development host (x86_64 Linux/Windows) with
# QNX SDP 8.0 installed. Run: make
#
# The QNX toolchain (qcc, ntox86-*) is NOT available on macOS/ARM hosts.
# This Makefile targets x86_64 QNX; on a host without QNX SDP it reports the
# missing toolchain rather than silently producing a bad binary.
#
# IMPORTANT -- the two variants differ only by -DDEFAULT_MODE, so each one
# compiles its own copy of the shared sources into a per-variant object
# directory. If the variants shared a .o file, the -DDEFAULT_MODE of
# whichever variant happened to be built first would leak into the other and
# both binaries would silently contain the same default handler mode.
#

CC = qcc -Vgcc_ntox86_64

CFLAGS += -O2 -Wall -Wextra -Iinclude
LDFLAGS += -lsocket

TARGETS = rift_resmgr rift_resmgr_deferred

COMMON_SRCS = src/resmgr_main.c src/request_queue.c

# One object set per variant. Never share these between targets.
BLOCKING_OBJS = obj/blocking/resmgr_main.o obj/blocking/request_queue.o
DEFERRED_OBJS = obj/deferred/resmgr_main.o obj/deferred/request_queue.o

.PHONY: all clean block defer check-toolchain

all: check-toolchain $(TARGETS)

check-toolchain:
	@if ! command -v qcc >/dev/null 2>&1; then \
		echo "ERROR: qcc not found on PATH. Source the QNX SDP 8.0 environment."; \
		echo "  . /path/to/qnx800/qnxsdp-8.0.0/qnxsdp-env.sh"; \
		exit 2; \
	fi

# Version A: blocking handler (the faulty baseline).
rift_resmgr: $(BLOCKING_OBJS)
	$(CC) $(LDFLAGS) -o $@ $(BLOCKING_OBJS)

# Version B: deferred reply (the corrected design).
rift_resmgr_deferred: $(DEFERRED_OBJS)
	$(CC) $(LDFLAGS) -o $@ $(DEFERRED_OBJS)

obj/blocking/%.o: src/%.c
	@mkdir -p $(dir $@)
	$(CC) $(CFLAGS) -DDEFAULT_MODE=MODE_BLOCKING -c $< -o $@

obj/deferred/%.o: src/%.c
	@mkdir -p $(dir $@)
	$(CC) $(CFLAGS) -DDEFAULT_MODE=MODE_DEFERRED -c $< -o $@

block: all

defer: all

clean:
	rm -rf obj $(TARGETS)
