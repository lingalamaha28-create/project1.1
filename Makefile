PY ?= .venv/bin/python
QUARTERS ?=

.PHONY: setup ingest bronze silver drugmap gold stats pipeline test lint

setup:
	uv venv -p 3.11 .venv && uv pip install -p .venv -e ".[dev]"

ingest:        ## download + unzip quarters listed in configs/settings.yaml (or QUARTERS="2026Q3 ...")
	$(PY) -m signalscout.ingest.download $(QUARTERS)
bronze:
	$(PY) -m signalscout.ingest.bronze
silver:
	$(PY) -m signalscout.clean.silver
drugmap:
	$(PY) -m signalscout.normalize.drug_map
gold:
	$(PY) -m signalscout.stats.gold
stats:
	$(PY) -m signalscout.stats.signals

pipeline: ingest bronze silver drugmap gold stats

test:
	$(PY) -m pytest -q
lint:
	$(PY) -m ruff check src tests
