PYTHON ?= python3

.PHONY: all test
all:
	$(PYTHON) generate.py

test:
	$(PYTHON) -m unittest -v
