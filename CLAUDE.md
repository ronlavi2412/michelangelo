# Michelangelo - GitHub-to-Jira Sync

One-way sync from GitHub (konveyor org) to Jira (MTA project) for the MIG-NET Frontend team.

## Context Files

- [AGENTS.md](AGENTS.md) -- repo structure, code patterns, review guidelines
- [ARCHITECTURE.md](ARCHITECTURE.md) -- system design, data flow, external dependencies
- [CONTRIBUTING.md](CONTRIBUTING.md) -- dev setup, testing, code conventions

## Quick Reference

- **Stack**: Python 3.10+, `urllib.request` (no requests lib), `gspread`, `google-auth`
- **Lint**: `make lint` (Ruff, line-length 120)
- **Test**: `make test` (pytest, 100 tests, all HTTP mocked)
- **Run**: `make sync` (fetch + sync) or `make dry-run` (preview)
- **Config**: all behavior changes go in `config.json`, not code
- **CI**: GitLab CI -- lint, test, scheduled sync

## Key Rules

- Never create Jira tickets without user approval (or `--approve` flag)
- Status protection: never overwrite QE/release statuses (POST, ON_QA, Dev Complete, etc.)
- All HTTP uses `urllib.request` -- do not introduce `requests` as a dependency
- Jira field IDs belong in `config.json`, never hardcoded in scripts
- Environment variables for secrets -- no `.env` files

## Skills

- `/sync` -- full fetch + sync (interactive)
- `/sync --dry-run` -- preview without changes
