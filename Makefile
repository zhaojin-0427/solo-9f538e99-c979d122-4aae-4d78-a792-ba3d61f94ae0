PYTHON ?= python3
VENV ?= .venv
PIP := $(VENV)/bin/pip
PY := $(VENV)/bin/python

.PHONY: venv install dev test demo selftest run docker-up docker-down clean

venv:
	$(PYTHON) -m venv $(VENV)

install: venv
	$(PIP) install -r requirements.txt -r requirements-dev.txt

run:
	DB_PATH=data/cutting.db $(PY) -m uvicorn app.main:app --host 0.0.0.0 --port 8000

test:
	$(PY) -m pytest -q

demo:
	API_BASE=http://127.0.0.1:8000 $(PY) scripts/demo_flow.py

selftest:
	bash scripts/run_selftest.sh

crosscheck:
	$(PY) scripts/crosscheck_simplex.py

docker-up:
	docker compose up --build -d

docker-down:
	docker compose down

clean:
	rm -rf data .pytest_cache app/__pycache__ tests/__pycache__ app/routers/__pycache__
	find . -type d -name __pycache__ -not -path './.venv/*' -exec rm -rf {} + 2>/dev/null || true
