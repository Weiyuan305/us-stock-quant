PYTHON := backend/.venv/bin/python
PIP := backend/.venv/bin/pip

.PHONY: install db-upgrade test lint api web demo live e2e smoke verify verify-all desktop-build desktop-build-ci desktop-verify desktop-acceptance

install:
	$(PIP) install -e 'backend[dev]'
	cd frontend && npm install

db-upgrade:
	$(PYTHON) -m us_stock_quant.cli db-upgrade

test:
	$(PYTHON) -m pytest backend/tests -q
	cd frontend && npm test -- --run

lint:
	backend/.venv/bin/ruff check backend/src backend/tests
	cd frontend && npm run typecheck

api:
	$(PYTHON) -m us_stock_quant.cli serve

web:
	cd frontend && npm run dev

demo:
	$(PYTHON) -m us_stock_quant.cli seed-demo

live:
	$(PYTHON) -m us_stock_quant.cli refresh-live --years 10

e2e:
	cd frontend && npm run e2e

smoke:
	./scripts/smoke.sh

verify: test lint
	cd frontend && npm run build

verify-all: verify e2e

desktop-build:
	./scripts/build-macos-desktop.sh

desktop-build-ci:
	NORTHSTAR_ALLOW_DIRTY_BUILD=1 ./scripts/build-macos-desktop.sh

desktop-verify:
	./scripts/verify-macos-desktop.sh

desktop-acceptance:
	./scripts/desktop-acceptance.sh
