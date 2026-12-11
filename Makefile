.PHONY: help up up-core down test test-all lint format migrate

help:
	@echo "Stampede Makefile"
	@echo "  make up         - Start minimal dev stack (postgres, redis, api_1)"
	@echo "  make up-core    - Start full core stack (datastores, kafka, workers, 2x api, nginx)"
	@echo "  make down       - Tear down all running containers and volumes"
	@echo "  make test       - Run unit test suite"
	@echo "  make test-all   - Run unit, integration, and concurrency tests"
	@echo "  make lint       - Run ruff linter and format checker"
	@echo "  make format     - Fix linting and format code"
	@echo "  make migrate    - Apply alembic migrations"

up:
	docker compose --profile dev-min up -d --build

up-core:
	docker compose --profile core up -d --build

down:
	docker compose --profile dev-min --profile core --profile observability --profile ci --profile sim down -v

test:
	pytest tests/unit

test-all:
	pytest tests/

lint:
	ruff check .
	ruff format --check .

format:
	ruff format .
	ruff check --fix .

migrate:
	alembic upgrade head
