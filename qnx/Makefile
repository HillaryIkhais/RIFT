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
# Resolve this Makefile's directory through the shell: make's own path
# functions split on spaces, and the checkout path may contain one.
# Works for both `make -C qnx verify` and `make -f qnx/Makefile verify`.
QNX_ROOT := $(shell cd "$(dir $(firstword $(MAKEFILE_LIST)))" && pwd)
REPO_ROOT := $(shell cd "$(QNX_ROOT)/.." && pwd)
PYTHON ?= python3

.PHONY: verify demo fixtures doctor clean

verify:
	@$(PYTHON) "$(QNX_ROOT)/tests/run_all.py"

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
