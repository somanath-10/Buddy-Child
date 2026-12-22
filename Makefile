.DEFAULT_GOAL := check

UV ?= uv
COMPOSE ?= docker compose
LOCAL_ENV ?= $(HOME)/.local/state/buddy-child-ai/p00/local.env
PHASE ?= P13
THROUGH ?= P13
GATE_OUTPUT ?= evidence/.run/P13-release
GATE ?=
RUN = $(UV) run --locked
STACK = $(COMPOSE) -f infrastructure/compose/compose.yml --env-file "$(LOCAL_ENV)"
export COMPOSE

.PHONY: bootstrap dev-up dev-down dev-workflow-up dev-workflow-down dev-fake-executor-up dev-fake-executor-down migrate local-env lint typecheck test-unit test-integration \
	test-contract test-security test-regression test-phase test-gate check check-package test-guard pin-gate-tests ci ci-portable release-prepare release-local

bootstrap:
	$(UV) sync --locked

local-env:
	$(RUN) python scripts/local_env.py "$(LOCAL_ENV)"

dev-up: local-env
	$(STACK) up --build --wait --wait-timeout 100

dev-down:
	$(STACK) down

dev-workflow-up: local-env
	$(STACK) --profile workflow up --build --wait --wait-timeout 150

dev-workflow-down:
	$(STACK) --profile workflow down

dev-fake-executor-up: local-env
	BUDDY_P05_FIXTURES=true BUDDY_DEV_FIXTURES=true BUDDY_WORKFLOW_FAKE_PUBLISH=true $(STACK) --profile workflow --profile fake-executor up --build --wait --wait-timeout 150

dev-fake-executor-down:
	$(STACK) --profile workflow --profile fake-executor down

migrate: local-env
	$(STACK) up -d --wait db
	$(STACK) run --build --rm migrate

lint:
	$(RUN) ruff check guard
	$(RUN) ruff format --check guard
	$(RUN) ruff check src migrations tests scripts/local_env.py scripts/run_gates.py scripts/build_evaluation_fixture.py scripts/run_evaluation.py scripts/seal_release.py scripts/build_inventory.py scripts/signal_desk_local.py
	$(RUN) ruff format --check src migrations tests scripts/local_env.py scripts/run_gates.py scripts/build_evaluation_fixture.py scripts/run_evaluation.py scripts/seal_release.py scripts/build_inventory.py scripts/signal_desk_local.py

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

# Buddy Guard needs no packages, so its tests run on any Python from 3.9.
test-guard:
	python3 -m unittest discover -s guard/tests

test-phase:
	$(RUN) python scripts/run_gates.py phase "$(PHASE)"

test-gate:
	$(RUN) python scripts/run_gates.py gate "$(GATE)"

test-regression:
	$(RUN) python scripts/run_gates.py regression "$(THROUGH)"

check-package:
	$(RUN) python scripts/check_package.py

# Re-pin after adding, renaming or removing a gate-marked test; a gate must run its pinned tests.
pin-gate-tests:
	$(RUN) python scripts/run_gates.py pin all

check: lint typecheck check-package test-regression

ci:
	$(MAKE) bootstrap
	$(MAKE) check


# Portable CI is a check, not P12/P13 release acceptance.
ci-portable:
	$(MAKE) bootstrap
	$(MAKE) check THROUGH=P11

release-prepare: lint typecheck check-package
	$(RUN) python scripts/build_inventory.py prepare "$(GATE_OUTPUT)"

release-local: lint typecheck check-package
	@test -n "$$BUDDY_NATIVE_ADB_SERIAL" || (echo "A named disposable Android emulator is required"; exit 1)
	@test -n "$$BUDDY_P13_SECURITY_REPORT" || (echo "A matching independent security scan is required"; exit 1)
	env -u PYTEST_ADDOPTS $(RUN) python scripts/run_gates.py regression P13 --output-dir "$(GATE_OUTPUT)" --release-report "$$BUDDY_P13_SECURITY_REPORT"
	$(RUN) python scripts/seal_release.py "$(GATE_OUTPUT)" --output "$(GATE_OUTPUT)/release-evidence.json"
