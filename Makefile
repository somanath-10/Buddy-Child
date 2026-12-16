.PHONY: setup start dev-client check test format openapi build
setup:
	./scripts/setup
start:
	./scripts/start
dev-client:
	npm run dev --prefix client
check:
	./scripts/check
test:
	uv run --project server pytest server/tests -q
format:
	uv run --project server ruff check --fix server/src server/tests scripts/export_openapi.py
	uv run --project server ruff format server/src server/tests scripts/export_openapi.py
openapi:
	uv run --project server python scripts/export_openapi.py
	npm run api:generate --prefix client
build:
	npm run build --prefix client
