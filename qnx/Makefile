#
# RIFT-QNX host-side make targets.
#
# These targets run on any host with Python 3.10+ — no QNX SDP required.
# The QNX target itself is built with the Makefiles under qnx/target/ on a
# QNX SDP 8.0 development host.
#
#   make verify   # one-command judge gate: full host test suite + demo
#   make demo     # the hero demo
#   make fixtures # regenerate the trace fixtures deterministically
#   make doctor   # report the host and QNX environment
#   make clean    # remove generated artifacts
#
# On a QNX SDP 8.0 development host:
#
#   make -C qnx/target/resource_manager all
#   make -C qnx/target/clients all
#
# On an Apple Silicon Mac, with an unpacked QNX SDP 8.0 available:
#
#   QNX_SDP=~/qnx800 ./qnx/target/scripts/qnx_docker_build.sh
#
# Resolve this Makefile's directory through the shell: make's own path
# functions split on spaces, and the checkout path may contain one.
# Works for both `make -C qnx verify` and `make -f qnx/Makefile verify`.
QNX_ROOT := $(shell cd "$(dir $(firstword $(MAKEFILE_LIST)))" && pwd)
REPO_ROOT := $(shell cd "$(QNX_ROOT)/.." && pwd)
PYTHON ?= python3

.PHONY: verify demo fixtures doctor clean ctest

verify:
	@$(PYTHON) "$(QNX_ROOT)/tests/run_all.py"

# The deferred-reply queue is plain POSIX, so its concurrency test can be
# compiled and run on any host with a C compiler -- including inside the
# x86-64 container used to cross-compile the QNX target.
ctest:
	@cc -O2 -Wall -Wextra -o "$(QNX_ROOT)/tests/.test_request_queue" \
		-I "$(QNX_ROOT)/target/resource_manager/include" \
		"$(QNX_ROOT)/tests/test_request_queue.c" \
		"$(QNX_ROOT)/target/resource_manager/src/request_queue.c" -lpthread \
		&& "$(QNX_ROOT)/tests/.test_request_queue" \
		; rm -f "$(QNX_ROOT)/tests/.test_request_queue"

demo:
	@$(PYTHON) "$(QNX_ROOT)/docs/demo.py"

fixtures:
	@$(PYTHON) "$(QNX_ROOT)/tests/fixtures/make_fixtures.py"

doctor:
	@$(PYTHON) "$(QNX_ROOT)/host/rift_qnx/cli.py" doctor

clean:
	@rm -rf "$(REPO_ROOT)/.rift_store/qnx"
	@find "$(QNX_ROOT)" -name '__pycache__' -type d -prune -exec rm -rf {} +
	@echo "cleaned generated artifacts"
