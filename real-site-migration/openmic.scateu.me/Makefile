PYTHON ?= python3

.PHONY: all compare
all:
	$(PYTHON) ../build_site.py

compare: all
	cmp feed.xml ../openmic.xml
