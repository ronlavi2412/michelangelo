---
skill: sync
description: Sync GitHub Konveyor issues to Jira MTA
user-invocable: true
---

Sync GitHub Konveyor work to Jira MTA project. One-way sync (GitHub -> Jira).

## Usage

```bash
/sync              # Full sync (interactive - asks before creating tickets)
/sync --dry-run    # Preview only, no changes
```

## What This Does

Runs two Python scripts sequentially:

1. **`scripts/fetch-github-project-issues.py`** - Fetches GitHub Projects v2 board data (statuses, sprints, assignees) for configured engineers across konveyor repos
2. **`scripts/sync-github-to-jira.py`** - Syncs to Jira MTA via REST API:
   - Detects existing Jira tickets linked in GitHub descriptions (QE-reported bugs)
   - Assigns configured engineers to those existing tickets
   - Syncs statuses from GitHub board to Jira
   - Proposes new Jira tickets for untracked work (asks for approval)
   - Saves mapping state for future runs

## Key Behaviors

- **Always asks before creating** new Jira tickets
- **Never creates duplicates** (4-layer de-duplication)
- **One-way sync only**: GitHub -> Jira
- **Excludes Done items** (only syncs active work)

## Performance

~15-30 seconds total

## Prerequisites

- `GITHUB_PAT` set in environment (with `read:project` scope)
- `JIRA_API_TOKEN` set in environment
- `JIRA_EMAIL` set in environment

---

When this skill is invoked, run three scripts sequentially. If `--dry-run` is in the arguments, pass it to the sync script:

```bash
# Validate config mappings against live GitHub/Jira field options
python3 scripts/validate-config.py

# Fetch GitHub data
python3 scripts/fetch-github-project-issues.py

# Then run the sync (with optional --dry-run)
python3 scripts/sync-github-to-jira.py [--dry-run]
```

If validation fails (exit code 1), stop and show the user the errors before proceeding.

The sync script is interactive - it will prompt the user to approve new Jira ticket creation. Let the terminal handle the interaction directly.
