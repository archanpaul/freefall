# Freefall Linux client (Python). Self-contained: run from anywhere with
# `make -C clients/linux-py <target>`. Fedora first; see README.md.

ROOT := $(abspath ../..)
PY := .venv/bin/python
# The brain, for the fake-brain and end-to-end runs (the repository's .venv).
BRAIN_PY := $(ROOT)/.venv/bin/python

.PHONY: help venv test spec e2e e2e-wayland install-desktop uninstall-desktop xephyr fake-brain brain-venv deps clean

help:
	@echo "make venv        clients/linux-py/.venv on Python 3.12 with the client and its test tools"
	@echo "make test        every unit and session test (offline, fakes only)"
	@echo "make spec        client payloads against protocol/freefall-protocol.v1.json"
	@echo "make brain-venv  the brain in the repository's .venv (Python 3.12), for fake-brain"
	@echo "make fake-brain  the real brain with the scripted fake model (no key); prints PORT n"
	@echo "make e2e         real X11 + AT-SPI backends in Xephyr (Xvfb headless) with GTK fixtures and the brain"
	@echo "make e2e-wayland the Wayland backends on a headless GNOME compositor (nothing on your screen)"
	@echo "make install-desktop    one .desktop file in ~/.local/share/applications: the Wayland stop shortcut needs it"
	@echo "make uninstall-desktop  remove that file"
	@echo "make xephyr      a Xephyr playground with the fixtures and a shell pointed at it"
	@echo "make deps        check the Fedora packages the X11 tests need"

venv:
	@if [ ! -x $(PY) ]; then uv venv --quiet --python 3.12 .venv; fi
	uv pip install --quiet --python $(PY) -e '.[dev]'

test: venv
	$(PY) -m pytest -p no:cacheprovider

spec: venv
	$(PY) -m pytest -p no:cacheprovider tests/test_spec.py

# uv with ">=3.11" could pick Fedora's Python 3.15, which the brain's pinned
# wheels do not target: ask for 3.12.
brain-venv:
	@if [ ! -x $(BRAIN_PY) ]; then uv venv --quiet --python 3.12 $(ROOT)/.venv; fi
	uv pip install --quiet --python $(BRAIN_PY) -e '$(ROOT)[dev]'

# FREEFALL_XSERVER=xvfb runs it headless, as CI does.
e2e: venv brain-venv
	FREEFALL_PYTHON=$(BRAIN_PY) scripts/e2e.sh

e2e-wayland: venv brain-venv
	FREEFALL_PYTHON=$(BRAIN_PY) scripts/e2e-wayland.sh

install-desktop: venv
	scripts/desktop-entry.sh install

uninstall-desktop:
	scripts/desktop-entry.sh uninstall

xephyr: venv
	scripts/xephyr-session.sh

fake-brain: brain-venv
	@mkdir -p $(ROOT)/.scratch/fake-brain
	cd $(ROOT) && env -u OPENAI_API_KEY -u ANTHROPIC_API_KEY -u GEMINI_API_KEY -u OPENROUTER_API_KEY \
		$(BRAIN_PY) clients/linux-py/scripts/fake_brain.py --data-dir .scratch/fake-brain

deps:
	scripts/fedora-deps.sh

clean:
	rm -rf .venv build src/*.egg-info
