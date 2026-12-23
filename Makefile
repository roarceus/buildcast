.PHONY: check test fmt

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
