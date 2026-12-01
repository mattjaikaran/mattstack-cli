# Mattstack CLI task runner
# Usage: just <recipe>  (or `just` to list recipes)

default:
    @just --list

# Install dependencies
setup:
    uv sync

# Install in editable mode
dev:
    uv pip install -e ".[dev]"

# Run tests
test:
    uv run pytest -v

# Run linter
lint:
    uv run ruff check src/ tests/

# Format code
format:
    uv run ruff format src/ tests/
    uv run ruff check --fix src/ tests/

# Clean build artifacts
clean:
    rm -rf dist/ build/ *.egg-info .pytest_cache .ruff_cache __pycache__
    find . -type d -name __pycache__ -exec rm -rf {} +

# Run all gauntlet gates
gauntlet:
    uv run python scripts/gauntlet.py

# Run gauntlet skipping mutation + audit
gauntlet-quick:
    uv run python scripts/gauntlet.py --quick

# Run a single gauntlet gate (usage: just gauntlet-gate lint)
@gauntlet-gate gate="lint":
    uv run python scripts/gauntlet.py --gate {{gate}}

# Scaffold presets and run just ci in each (needs network, just, uv, bun; usage: just smoke-scaffold --preset starter-api)
@smoke-scaffold *ARGS="":
    uv run python scripts/smoke_scaffold.py {{ARGS}}

# Boot each frontend preset's dev server and check the shell, a route and the API proxy (needs network and bun; usage: just smoke-frontend-dev --preset starter-fullstack)
@smoke-frontend-dev *ARGS="":
    uv run python scripts/smoke_frontend_dev.py {{ARGS}}

# Check architecture layer enforcement
arch-check:
    uv run python scripts/check_architecture.py

# Check file length limits
filelength-check:
    uv run python scripts/check_file_length.py

# Run mypy type checking
typecheck:
    uv run mypy src/
