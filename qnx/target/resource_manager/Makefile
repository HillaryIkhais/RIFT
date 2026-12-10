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

CC = qcc -Vgcc_ntox86_64

CFLAGS += -O2 -Wall -Wextra -Iinclude
LDFLAGS += -lsocket

TARGETS = rift_resmgr rift_resmgr_deferred

COMMON_SRCS = src/resmgr_main.c src/request_queue.c
COMMON_OBJS = $(COMMON_SRCS:.c=.o)

.PHONY: all clean block defer check-toolchain

all: check-toolchain $(TARGETS)

check-toolchain:
	@if ! command -v qcc >/dev/null 2>&1; then \
		echo "ERROR: qcc not found on PATH. Source the QNX SDP 8.0 environment."; \
		echo "  . /path/to/qnx800/qnxsdp-8.0.0/qnxsdp-env.sh"; \
		exit 2; \
	fi

# Version A: blocking handler (the faulty baseline).
rift_resmgr: CFLAGS += -DDEFAULT_MODE=MODE_BLOCKING
rift_resmgr: $(COMMON_OBJS)
	$(CC) $(LDFLAGS) -o $@ $(COMMON_OBJS)

# Version B: deferred reply (the corrected design).
rift_resmgr_deferred: CFLAGS += -DDEFAULT_MODE=MODE_DEFERRED
rift_resmgr_deferred: $(COMMON_OBJS)
	$(CC) $(LDFLAGS) -o $@ $(COMMON_OBJS)

%.o: %.c
	$(CC) $(CFLAGS) -c $< -o $@

block: all

defer: all

clean:
	rm -f $(COMMON_OBJS) $(TARGETS)
