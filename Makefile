PYTHON := backend/.venv/bin/python
PIP := backend/.venv/bin/pip

.PHONY: install test lint api web demo verify

install:
	$(PIP) install -e 'backend[dev]'
	cd frontend && npm install

test:
	$(PYTHON) -m pytest backend/tests -q
	cd frontend && npm test -- --run

lint:
	backend/.venv/bin/ruff check backend/src backend/tests
	cd frontend && npm run typecheck

api:
	cd backend && .venv/bin/uvicorn us_stock_quant.api.app:app --host 127.0.0.1 --port 8000 --reload

web:
	cd frontend && npm run dev

demo:
	$(PYTHON) -m us_stock_quant.cli seed-demo

verify: test lint
	cd frontend && npm run build

