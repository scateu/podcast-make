PYTHON ?= python3
BIND ?= 127.0.0.1
PORT ?= 8000

.PHONY: all serve test
all:
	$(PYTHON) generate.py

serve: all
	$(PYTHON) serve.py --bind "$(BIND)" --port "$(PORT)"

test:
	$(PYTHON) -m unittest -v
