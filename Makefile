PYTHON ?= python3
OUT ?= out

.DEFAULT_GOAL := help
.PHONY: help install test smoke sample compare studio clean

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

install: ## Install test dependency (pytest)
	$(PYTHON) -m pip install "pytest>=8.0"

test: ## Run the full pytest suite
	$(PYTHON) -m pytest -q

smoke: ## Stdlib-only smoke run (same as CI)
	$(PYTHON) -m elevator_bus examples/sample.csv --floors 60 --elevators 4 --output-dir $(OUT)/smoke
	test -s $(OUT)/smoke/positions.csv
	test -s $(OUT)/smoke/summary.txt

sample: ## Run examples/sample.csv with an offline 3D replay
	$(PYTHON) -m elevator_bus examples/sample.csv --floors 60 --elevators 4 --dispatcher cost_based \
		--output-dir $(OUT)/sample --viewer-out $(OUT)/sample/replay.html

compare: ## Compare all dispatchers on examples/morning_rush.csv
	$(PYTHON) -m elevator_bus compare examples/morning_rush.csv --floors 10 --elevators 3 \
		--output-dir $(OUT)/morning_rush --viewer-out $(OUT)/morning_rush/compare.html

studio: ## Launch the local Studio web app
	$(PYTHON) -m elevator_bus studio

clean: ## Remove generated outputs and caches
	rm -rf $(OUT) .pytest_cache
	find . -path ./.venv -prune -o -name __pycache__ -type d -exec rm -rf {} +
