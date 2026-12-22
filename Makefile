.PHONY: install dev up down lint format test test-unit test-integration sim sim-eval race docker web-install web-dev web-check web-build

PY ?= python3
BASE_URL ?= http://localhost:8000

install:            ## create venv + install deps
	$(PY) -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt

dev:                ## run the API with auto-reload (needs Postgres + Redis, see .env.example)
	EVAL_ENABLED=true uvicorn app.main:app --reload --port 8000

up:                 ## full stack in Docker (Postgres, Redis, API) on :8000
	docker compose up --build

down:
	docker compose down -v

lint:               ## ruff lint + format check (backend)
	ruff check . && ruff format --check .

format:             ## auto-format the backend
	ruff check . --fix && ruff format .

test:               ## all tests (unit + integration; needs local Postgres + Redis)
	pytest -q

test-unit:
	pytest -q tests/unit

test-integration:
	pytest -q tests/integration

sim:                ## G2 simulator: 200 orders, 100 moving riders
	$(PY) scripts/simulate.py --base-url $(BASE_URL) --riders 100 --orders 200

sim-eval:           ## evaluator scenario: 100 riders, 300 orders in 2 minutes
	$(PY) scripts/simulate.py --base-url $(BASE_URL) --riders 100 --orders 300 --duration-seconds 120 --speed-kmph 300

race:               ## concurrent-accept / late-accept black-box checks
	$(PY) scripts/race_check.py --base-url $(BASE_URL)

docker:
	docker build -t tomato-live .

web-install:        ## install the web app's dependencies
	cd frontend && npm ci

web-dev:            ## web app dev server on :5173 (proxies the API on :8000)
	cd frontend && npm run dev

web-check:          ## type-check + lint + format check + unit tests
	cd frontend && npm run check

web-build:          ## build the web app into frontend/dist (served by the API at /)
	cd frontend && npm run build
