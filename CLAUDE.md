# Michelangelo - GitHub-to-Jira Sync

One-way sync from GitHub (konveyor org) to Jira (MTA project) for the MIG-NET Frontend team.

## Skills

- `/sync-mta` - Run the full sync (fetches GitHub data, then syncs to Jira interactively)
- `/sync-mta --dry-run` - Preview mode, no changes made

## How It Works

Two Python scripts run sequentially:

1. `scripts/fetch-github-project-issues.py` - Fetches GitHub Projects v2 board data via GraphQL
2. `scripts/sync-github-to-jira.py` - Syncs to Jira via REST API (interactive approval for new tickets)

### Sync Lifecycle for New Tickets

When a new Jira ticket is created from a GitHub issue:

1. Jira ticket created with: summary, description (includes GH body + source URL), assignee, priority, story points, fixVersion, labels (`github-sync`, `konveyor`), components (`UI`)
2. Remote link added to the Jira ticket pointing to the GitHub issue
3. Pair recorded in Google Sheet (if configured): `github_issue_id`, `jira_issue_id`, `created_at`, `updated_at`, `github_issue_status`
4. Ticket transitioned from New to the target status (mapped from GH board status)
5. Mapping saved to `data/sync/mapping.json`

### Discovery Mechanisms

How the sync detects whether a GitHub issue already has a Jira ticket:

1. **Jira keys in GH issue body** - `extract_jira_keys` scans for patterns like `MTA-1234` or Jira URLs
2. **mapping.json** - Persistent local mapping from previous sync runs
3. **Jira search by summary** - Matches the `[repo#number]` naming convention
4. **Jira search by label** - Matches `github-sync` label + issue number

### Disabled Features

- **Sprint assignment** (`customfield_10020`) - disabled, not setting sprint on new tickets
- **GitHub Issue URL custom field** (`customfield_10747`) - not available on MTA project screens; GitHub URL is stored in the description and as a remote link instead

## Configuration

- `config.json` - Engineers, repos, Jira project, status mapping (all configurable, no code changes needed)
- Environment variables - `GITHUB_PAT`, `ATLASSIAN_OAUTH_TOKEN`, `JIRA_EMAIL` (set before launch)
- Google Sheets (optional) - `GOOGLE_SERVICE_ACCOUNT_JSON` (path to service account key), `GOOGLE_SHEET_ID` (spreadsheet ID from URL)
- `data/sync/mapping.json` - Persistent GitHub->Jira mapping (auto-maintained)

## Status Mapping

Jira status names are case-sensitive. Story and Bug workflows use different statuses:

- **Story**: New, To Do, In Progress, Dev Complete, Testing, Release Pending, Closed
- **Bug**: New, ASSIGNED, POST, MODIFIED, ON_QA, Verified, Release Pending, Closed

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
