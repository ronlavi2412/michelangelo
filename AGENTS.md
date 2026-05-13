# Agents Guide -- Michelangelo

## Overview

Michelangelo is a one-way sync tool: GitHub (konveyor org) to Jira (MTA project). It fetches GitHub Projects v2 board data, then creates/updates Jira tickets to mirror that state. A Google Sheet serves as the persistent record of all GitHub-Jira pairs.

## Repository Structure

```text
config.json                         # Engineers, repos, status mappings, field IDs
pyproject.toml                      # Python 3.10+, deps: gspread, google-auth
Makefile                            # fetch, sync, dry-run, lint, test
.gitlab-ci.yml                      # CI: lint -> test -> sync (scheduled)

scripts/
  fetch-github-project-issues.py    # GitHub Projects v2 GraphQL fetcher (547 LOC)
  sync-github-to-jira.py            # Jira REST sync + interactive approval (1539 LOC)
  google_sheets.py                  # Google Sheets read/write layer (215 LOC)
  audit-status-drift.py             # Status mismatch audit tool (348 LOC)
  fix-drift.py                      # One-off field correction script (74 LOC)
  backfill-sheet.py                 # Backfill Google Sheet from APIs (241 LOC)

tests/
  conftest.py                       # JiraAPIMock, SheetsMock, test helpers
  test_fetch_e2e.py                 # 22 tests for the fetch script
  test_sync_e2e.py                  # 78 tests for the sync script

data/sync/
  github-project-issues.json        # Fetched GitHub data (regenerated each run)

.claude/
  agents/github-jira-sync.md        # Claude Code agent specification
  skills/sync/SKILL.md              # /sync skill definition
  skills/add-engineer.md            # /add-engineer skill
  skills/add-repo.md                # /add-repo skill
  skills/backfill-sheet.md          # /backfill-sheet skill
  skills/check-env.md               # /check-env skill
  skills/run-tests.md               # /run-tests skill
```

## Key Patterns

### Config-Driven Design

All behavioral parameters live in `config.json`. Engineers, target repos, status mappings, field IDs, sprint offsets, size-to-points conversions, and priority mappings are all config entries. When changing sync behavior, edit `config.json` rather than modifying script code.

### HTTP Without Libraries

All API calls use `urllib.request` from the Python standard library. There is no `requests` dependency. The `github_request()` and `jira_request()` functions handle authentication, JSON encoding, and error wrapping.

### Three-Way Discovery

Items are categorized in this order:

1. **Google Sheet lookup** -- if a `github_issue_id` exists in the sheet, the item is "tracked"
2. **Jira key extraction** -- `extract_jira_keys()` parses issue bodies and comments for `MTA-xxx`, `MTV-xxx`, or Jira URLs; these are "linked"
3. **New** -- everything else is proposed for user approval

### Status Protection

The sync only moves tickets forward through the dev portion of the workflow. Statuses managed by downstream processes (QE, builds) are never overwritten:

- Bug: `POST`, `MODIFIED`, `ON_QA`, `Verified`, `Release Pending`, `Closed`
- Story: `Dev Complete`, `Testing`, `Release Pending`, `Closed`
- Epic: `Closed`

### Testing Strategy

Tests mock all HTTP calls at the `urllib.request.urlopen` level via `JiraAPIMock`. Google Sheets operations are mocked via `SheetsMock` which patches the `google_sheets` module's functions. No real API calls are made during tests.

The `github_item()` helper in `conftest.py` builds test fixtures with sensible defaults.

## Code Conventions

- Python 3.10+ union syntax: `dict | None`, `list[str]`
- `urllib.request` for all HTTP (no `requests` library)
- ANSI escape codes for colored terminal output
- Module-level globals for credentials and config (set in `main()`)
- `Path` objects from `pathlib` for all file paths
- Scripts import siblings via `sys.path.insert(0, ...)` -- no package structure

## Review Guidelines

When reviewing changes to this repo:

- Verify that `config.json` changes match the expected Jira field IDs and status names (case-sensitive)
- Check that new sync behaviors have corresponding tests in `test_sync_e2e.py`
- Confirm that status protection sets (`BUG_DO_NOT_TOUCH`, `STORY_DO_NOT_TOUCH`) are updated if new downstream statuses are introduced
- Ensure `google_sheets.HEADER_ROW` stays in sync with any new columns added to the sheet
- Watch for hardcoded Jira field IDs -- they belong in `config.json`
