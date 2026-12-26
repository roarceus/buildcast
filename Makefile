.PHONY: check test fmt ingest

check:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy
	uv run pytest
	uv run pre-commit run no-dashes --all-files

test:
	uv run pytest

fmt:
	uv run ruff format .
	uv run ruff check --fix .

# Needs GITHUB_TOKEN in .env. Safe to stop and start again.
ingest:
	uv run --env-file .env python -m buildcast.ingest
