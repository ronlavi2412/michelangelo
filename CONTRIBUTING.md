# Contributing to Michelangelo

## Getting Started

For initial setup (environment variables, dependencies, first run), see [README.md](README.md#quick-start).

## Development

### Linting

The project uses [Ruff](https://docs.astral.sh/ruff/) with a line length of 120 characters (configured in `pyproject.toml`).

```bash
make lint              # ruff check scripts/
ruff check scripts/ --fix  # auto-fix
```

### Testing

Tests live in `tests/` and mock all HTTP calls (no real API access needed).

```bash
make test              # python3 -m pytest tests/ -v
```

- `test_fetch_e2e.py` covers the GitHub fetch script (22 tests)
- `test_sync_e2e.py` covers the Jira sync script (78 tests)
- `conftest.py` provides `JiraAPIMock` and `SheetsMock` for intercepting `urllib` calls

### Dev Dependencies

Install with `pip install -e '.[dev]'` to get `pytest` and `ruff`.

## Code Conventions

### Style

- Python 3.10+ type hints (`list[str]`, `dict | None` union syntax)
- No third-party HTTP libraries; all API calls use `urllib.request` from the standard library
- ANSI color constants (`GREEN`, `RED`, `YELLOW`, `BLUE`, `BOLD`, `RESET`) for terminal output
- Config-driven design: behavior changes go in `config.json`, not code

### Project Layout

- Scripts are standalone CLI tools in `scripts/` (entry point: `if __name__ == "__main__": main()`)
- Shared modules (like `google_sheets.py`) are imported via `sys.path.insert` from within `scripts/`
- No package-level `__init__.py`; scripts are invoked directly with `python3 scripts/...`

### Error Handling

- API failures raise `RuntimeError` with the HTTP status code and truncated response body
- Errors on individual items are logged and skipped; the sync continues with remaining items
- Missing environment variables cause an immediate `sys.exit(1)` with a clear error message

## Making Changes

### Adding an Engineer

Edit `config.json` -- no code changes needed. See [README.md](README.md#adding-an-engineer) for the exact format.

### Adding a Repository

Add the `org/repo` string to `github.repos` in `config.json`.

### Changing Status Mappings

Edit `jira.status_mapping` in `config.json`. Mappings are organized by Jira issue type (`Bug`, `Story`, `Epic`), and keys include the emoji prefix from the GitHub Projects board.

## CI Pipeline

GitLab CI runs three stages (defined in `.gitlab-ci.yml`):

1. **lint** -- `ruff check scripts/`
2. **test** -- `python -m pytest tests/ -v`
3. **sync** -- runs the full fetch + sync pipeline (scheduled or manual trigger only)

The sync stage writes a temporary Google service account key from CI variables and cleans it up in `after_script`.

## Commit Conventions

Use imperative mood in commit messages. Prefix with the area of change when helpful:

```text
Add sprint tracking columns and status drift audit tooling
Fix stale Google Sheet columns on tracked items
```
