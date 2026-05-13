# Michelangelo - GitHub-to-Jira Sync

One-way sync from GitHub (konveyor org) to Jira (MTA project) for the MIG-NET Frontend team.

## Skills

- `/sync` - Run the full sync (fetches GitHub data, then syncs to Jira interactively)
- `/sync --dry-run` - Preview mode, no changes made

## How It Works

Two Python scripts run sequentially:

1. `scripts/fetch-github-project-issues.py` - Fetches GitHub Projects v2 board data via GraphQL
2. `scripts/sync-github-to-jira.py` - Syncs to Jira via REST API (interactive approval for new tickets)

### Sync Lifecycle for New Tickets

When a new Jira ticket is created from a GitHub issue:

1. Jira ticket created with: summary, description (includes GH body + source URL), assignee, priority, story points, fixVersion, labels (`github-sync`, `konveyor`), components (`UI`)
2. Remote link added to the Jira ticket pointing to the GitHub issue
3. Pair recorded in Google Sheet: `github_issue_id`, `jira_issue_id`, `created_at`, `updated_at`, `github_issue_status`
4. Ticket transitioned from New to the target status (mapped from GH board status)

### Discovery Mechanisms

How the sync detects whether a GitHub issue already has a Jira ticket:

1. **Google Sheet** - Reads all tracked pairs at startup; if `github_issue_id` matches, the item is already tracked
2. **Jira keys in GH issue body** - `extract_jira_keys` scans for patterns like `MTA-1234` or Jira URLs (for items not yet in the sheet)

### Sprint Assignment

Offset-based mapping from GitHub sprints to Jira sprints via `github_sprint_base` in config:
- GitHub "Sprint 17" (base) → Jira "MIG-NET-Frontend Sprint 1"
- GitHub "Sprint 18" → Jira "MIG-NET-Frontend Sprint 2"
- Formula: `jira_number = github_number - github_sprint_base + 1`
- Jira sprint name prefix is derived from `sprint_name` in config
- Only assigns if the Jira ticket has no sprint (never overwrites)
- Applies to new tickets, linked items, and tracked items during bulk update
- Sprint IDs are resolved via the Jira Agile API (`/board/{id}/sprint`) and cached per run

### Disabled Features

- **GitHub Issue URL custom field** (`customfield_10747`) - not available on MTA project screens; GitHub URL is stored in the description and as a remote link instead

## Configuration

- `config.json` - Engineers, repos, Jira project, status mapping (all configurable, no code changes needed)
- Environment variables - `GITHUB_PAT`, `ATLASSIAN_OAUTH_TOKEN`, `JIRA_EMAIL` (set before launch)
- Google Sheets (required) - `GOOGLE_SERVICE_ACCOUNT_JSON` (path to service account key), `GOOGLE_SHEET_ID` (spreadsheet ID from URL)

## Issue Type Detection

Issue type is inferred during fetch from GitHub labels and sub-issue count:
- **Epic**: GitHub issue has sub-issues (child issues) → always Epic, regardless of labels
- **Bug**: Label contains "bug"
- **Story**: Default (or label contains "enhancement"/"feature"/"story")

Child issues that have a parent in GitHub are automatically linked to the parent's Jira Epic via the Epic Link field (`customfield_10014`). Links are only set once (never overwritten) and only when both parent and child have Jira tickets.

### Status Mapping

Jira status names are case-sensitive. Each issue type has its own workflow:

- **Story**: New, To Do, In Progress, Dev Complete, Testing, Release Pending, Closed
- **Bug**: New, ASSIGNED, POST, MODIFIED, ON_QA, Verified, Release Pending, Closed
- **Epic**: New, Refinement, In Progress, Closed

## Engineers

| Name | GitHub | Jira accountId |
|------|--------|----------------|
| Alice Developer | @alice-dev | 000000:00000000-0000-0000-0000-000000000000 |
| Bob Engineer | @bob-eng | 000000:00000000-0000-0000-0000-000000000001 |

## Jira Project

- **Project**: MTA (Migration Toolkit for Applications)
- **Board**: MTV board 11806

## Target Repos

konveyor/tackle2-hub, tackle2-ui, tackle2-seed, tackle2-addon, tackle2-addon-analyzer, tackle2-addon-platform, operator

## Tests

Run with `python3 -m pytest tests/ -v`. Tests mock all HTTP calls (Jira and GitHub APIs) via `JiraAPIMock` and Google Sheets via `SheetsMock` in `tests/conftest.py`.
