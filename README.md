# Michelangelo - GitHub-to-Jira Sync

## Overview

One-way sync from GitHub (konveyor org) to Jira (MTA project) for the MIG-NET Frontend team.

## What It Does

- Fetches open issues and PRs from the [Konveyor GitHub Projects board](https://github.com/orgs/konveyor/projects/67/views/35) assigned to team members
- Detects existing Jira tickets linked in GitHub issue descriptions (QE-reported bugs)
- Assigns engineers to those existing Jira tickets and sets story points, priority, fixVersion
- Creates new MTA Jira tickets for untracked GitHub work (always asks before creating)
- Syncs board statuses from GitHub to Jira
- Records all pairs in a Google Sheet for visibility and audit

## Quick Start

```bash
# 1. Copy the example config and fill in your values
cp config.example.json config.json
# Edit config.json with your Jira URL, engineer mappings, etc.

# 2. Set required environment variables
export GITHUB_PAT=ghp_your_token_here                    # GitHub PAT (read:project + repo scopes)
export ATLASSIAN_OAUTH_TOKEN=your_token_here              # Jira Cloud API token
export JIRA_EMAIL=you@example.com                         # Jira account email
export GOOGLE_SERVICE_ACCOUNT_JSON=/path/to/sa-key.json   # Google service account key
export GOOGLE_SHEET_ID=your_spreadsheet_id                # Google Sheet ID from URL

# 3. Install dependencies
pip install gspread google-auth

# 4. Fetch GitHub data
python3 scripts/fetch-github-project-issues.py

# 5. Sync to Jira (interactive - asks before creating tickets)
python3 scripts/sync-github-to-jira.py

# Or preview without making changes
python3 scripts/sync-github-to-jira.py --dry-run
```

## With Claude Code

Set the environment variables before launching Claude Code so they are
available when the scripts run:

```bash
export GITHUB_PAT=ghp_your_token_here
export ATLASSIAN_OAUTH_TOKEN=your_token_here
export JIRA_EMAIL=you@example.com
export GOOGLE_SERVICE_ACCOUNT_JSON=/path/to/sa-key.json
export GOOGLE_SHEET_ID=your_spreadsheet_id
claude                    # launch Claude Code with tokens in the environment

# Then use the skill shortcut
/sync

# Or preview
/sync --dry-run
```

## Requirements

- Python 3.10+
- `gspread>=6.0` and `google-auth>=2.0` (`pip install gspread google-auth`)
- `GITHUB_PAT` with `read:project` and `repo` scopes
- `ATLASSIAN_OAUTH_TOKEN` (Jira Cloud API token)
- `JIRA_EMAIL` (your Jira account email for API auth)
- `GOOGLE_SERVICE_ACCOUNT_JSON` (path to Google service account key JSON file)
- `GOOGLE_SHEET_ID` (spreadsheet ID from the Google Sheets URL)

## Architecture

```text
GitHub Projects v2 (GraphQL API)
        |
        v
fetch-github-project-issues.py --> data/sync/github-project-issues.json
        |
        v
sync-github-to-jira.py (Jira REST API)
        |
        +--> Linked items: assign engineer, set story points/priority/fixVersion
        +--> Tracked items: sync board status to Jira status
        +--> New items: propose for user approval --> create in MTA
        |
        v
Google Sheet (persistent state, source of truth for tracked pairs)
```

## Configuration

All configuration lives in **`config.json`**. To add a new engineer, add a new repos, or change the Jira project, edit this file - no code changes needed.

### Adding an Engineer

Add an entry to the `engineers` section:

```json
{
  "engineers": {
    "github_username": {
      "name": "Full Name",
      "jira_account_id": "their-jira-account-id"
    }
  }
}
```

To find a Jira account ID, search for the user in Jira and check the URL or use the REST API:
```bash
curl -u you@example.com:$TOKEN "https://your-org.atlassian.net/rest/api/3/user/search?query=firstname.lastname"
```

### Target Repos

Edit the `github.repos` array in `config.json`.

### Board Status Mapping

Edit `jira.status_mapping` in `config.json`. Keys are the GitHub Projects board statuses (including emoji), values are the Jira status names.

## File Structure

```text
config.json                         # All configuration (engineers, repos, statuses)
pyproject.toml                      # Python project metadata + dependencies
Makefile                            # fetch, sync, dry-run, lint, test targets
scripts/
  fetch-github-project-issues.py    # GitHub Projects v2 data fetcher
  sync-github-to-jira.py            # Jira REST API sync + interactive approval
  google_sheets.py                  # Google Sheets integration layer
  backfill-sheet.py                 # One-time utility to populate sheet from APIs
data/sync/
  github-project-issues.json        # Fetched GitHub data (regenerated each run)
tests/
  conftest.py                       # JiraAPIMock, SheetsMock, test helpers
  test_fetch_e2e.py                 # Fetch script tests (22 tests)
  test_sync_e2e.py                  # Sync script tests (78 tests)
.claude/
  agents/github-jira-sync.md        # Claude Code agent specification
  skills/sync/SKILL.md              # Claude Code /sync skill
```

## De-duplication

The sync never creates duplicate tickets. It checks 3 layers:

1. **Google Sheet** - Reads all tracked pairs at startup; if a GitHub issue is already recorded, it's treated as "tracked" (status sync only, no creation)
2. **Jira keys in GitHub description** - Parses issue body and comments for MTA-xxx, MTV-xxx, or Jira URLs; these are treated as "linked" (field sync, then recorded in sheet)
3. **User confirmation** - Items with no existing Jira ticket are proposed interactively; user must approve before creation

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup, testing, and code conventions.
