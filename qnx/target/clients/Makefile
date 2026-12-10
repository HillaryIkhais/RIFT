#
# RIFT-QNX client workload Makefile (QNX SDP 8.0, x86_64).
#
# Build on a QNX SDP 8.0 development host: make
#

CC = qcc -Vgcc_ntox86_64

CFLAGS += -O2 -Wall -Wextra -Iinclude
LDFLAGS += -lsocket

TARGETS = load_client workload_controller

LOAD_SRCS = src/load_client.c
LOAD_OBJS = $(LOAD_SRCS:.c=.o)

CTRL_SRCS = src/workload_controller.c
CTRL_OBJS = $(CTRL_SRCS:.c=.o)

.PHONY: all clean check-toolchain

all: check-toolchain $(TARGETS)

check-toolchain:
	@if ! command -v qcc >/dev/null 2>&1; then \
		echo "ERROR: qcc not found on PATH. Source the QNX SDP 8.0 environment."; \
		exit 2; \
	fi

load_client: $(LOAD_OBJS)
	$(CC) $(LDFLAGS) -o $@ $(LOAD_OBJS)

workload_controller: $(CTRL_OBJS)
	$(CC) $(LDFLAGS) -o $@ $(CTRL_OBJS)

%.o: %.c
	$(CC) $(CFLAGS) -c $< -o $@

clean:
	rm -f $(LOAD_OBJS) $(CTRL_OBJS) $(TARGETS)
