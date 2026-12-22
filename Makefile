PYTHON ?= python3

.PHONY: all clean test
all:
	$(PYTHON) -B generate.py

clean:
	$(PYTHON) -B generate.py --clean

test:
	$(PYTHON) -B -m unittest -v
