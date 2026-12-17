.DEFAULT_GOAL := check

UV ?= uv
COMPOSE ?= docker compose
LOCAL_ENV ?= $(HOME)/.local/state/buddy-child-ai/p00/local.env
PHASE ?= P00
THROUGH ?= P00
GATE ?=
RUN = $(UV) run --locked
STACK = $(COMPOSE) -f infrastructure/compose/compose.yml --env-file "$(LOCAL_ENV)"
export COMPOSE

.PHONY: bootstrap dev-up dev-down migrate local-env lint typecheck test-unit test-integration \
	test-contract test-security test-regression test-phase test-gate check check-package ci

bootstrap:
	$(UV) sync --locked

local-env:
	$(RUN) python scripts/local_env.py "$(LOCAL_ENV)"

dev-up: local-env
	$(STACK) up --build --wait --wait-timeout 100

dev-down:
	$(STACK) down

migrate: local-env
	$(STACK) up -d --wait db
	$(STACK) run --build --rm migrate

lint:
	$(RUN) ruff check src migrations tests scripts/local_env.py scripts/run_gates.py
	$(RUN) ruff format --check src migrations tests scripts/local_env.py scripts/run_gates.py

typecheck:
	$(RUN) mypy

test-unit:
	$(RUN) pytest -q --require-no-skips -m unit

test-integration:
	$(RUN) pytest -q --require-no-skips -m integration

test-contract:
	$(RUN) pytest -q --require-no-skips -m contract

test-security:
	$(RUN) pytest -q --require-no-skips -m security

test-phase:
	$(RUN) python scripts/run_gates.py phase "$(PHASE)"

test-gate:
	$(RUN) python scripts/run_gates.py gate "$(GATE)"

test-regression:
	$(RUN) python scripts/run_gates.py regression "$(THROUGH)"

check-package:
	$(RUN) python scripts/check_package.py

check: lint typecheck check-package test-regression

ci:
	$(MAKE) bootstrap
	$(MAKE) check
