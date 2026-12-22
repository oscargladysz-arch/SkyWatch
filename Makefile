# SkyWatch shortcuts. `make help` lists them.
PY ?= .venv/bin/python
NPM ?= npm

.PHONY: help venv test seed mock dry-run reset-demo web-install dev web-check gate

help: ## List the targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

venv: ## Create .venv and install Python dependencies (incl. test tools)
	python3.12 -m venv .venv
	$(PY) -m pip install -r requirements-dev.txt

test: ## Run the offline pytest suite
	$(PY) -m pytest

seed: ## Replay demo runs against the in-process fake source (state in data/demo/seed/, bundles in web/public/data/, no network)
	$(PY) -m skywatch.run --seed-demo

mock: ## Run the pipeline once against the in-process fake source (state in data/demo/mock/, bundles in web/public/data/, no network)
	$(PY) -m skywatch.run --mock-api

dry-run: ## Search and score without writing files or sending alerts; searches only on a GitHub-hosted runner or with SKYWATCH_ALLOW_LIVE=1, otherwise reports the provider as disabled
	$(PY) -m skywatch.run --dry-run

reset-demo: ## Delete demo/mock state under data/demo/
	$(PY) -m skywatch.run --reset-history --demo --yes

web-install: ## Install web dependencies
	cd web && $(NPM) ci

dev: ## Start the dashboard dev server
	cd web && $(NPM) run dev

web-check: ## Web lint + tests + production build
	cd web && $(NPM) run lint && $(NPM) run test && $(NPM) run build

gate: test seed web-check ## Release gate (ARCHITECTURE.md §14): pytest -> seed demo -> web lint/test/build
