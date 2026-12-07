# Shortcuts. Everything here is plain `docker compose`; Windows users without `make`
# can run the commands directly (see README.md).
.PHONY: setup up down logs ps test lint fmt migrate revision psql

setup:            ## first-time setup: create .env and install the git hooks
	@test -f .env || cp .env.example .env
	pip install pre-commit && pre-commit install

up:               ## start everything with hot reload
	docker compose up --build

down:             ## stop (data is kept)
	docker compose down

logs:
	docker compose logs -f --tail=100

ps:
	docker compose ps

test:             ## run backend and web tests inside the containers
	docker compose run --rm --no-deps api pytest
	docker compose run --rm --no-deps web npm test

lint:
	docker compose run --rm --no-deps api ruff check .
	docker compose run --rm --no-deps web npm run lint

fmt:
	docker compose run --rm --no-deps api ruff format .
	docker compose run --rm --no-deps api ruff check --fix .

migrate:          ## apply migrations (one-shot job that holds the owner credentials)
	docker compose run --rm migrate

revision:         ## new migration from the models:  make revision m="add invoices"
	docker compose run --rm migrate alembic revision --autogenerate -m "$(m)"

psql:
	docker compose exec postgres sh -c 'psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'
