# Michelangelo - GitHub-to-Jira Sync

One-way sync from GitHub (konveyor org) to Jira (MTA project) for the MIG-NET Frontend team.

## Skills

- `/sync-mta` - Run the full sync (fetches GitHub data, then syncs to Jira interactively)
- `/sync-mta --dry-run` - Preview mode, no changes made

## How It Works

Two Python scripts run sequentially:

1. `scripts/fetch-github-project-issues.py` - Fetches GitHub Projects v2 board data via GraphQL
2. `scripts/sync-github-to-jira.py` - Syncs to Jira via REST API (interactive approval for new tickets)

## Configuration

- `config.json` - Engineers, repos, Jira project, status mapping, sprint (all configurable, no code changes needed)
- Environment variables - `GITHUB_PAT`, `ATLASSIAN_OAUTH_TOKEN`, `JIRA_EMAIL` (set before launch)
- `data/sync/mapping.json` - Persistent GitHub->Jira mapping (auto-maintained)

## Engineers

| Name | GitHub | Jira accountId |
|------|--------|----------------|
| Alice Developer | @alice-dev | 000000:00000000-0000-0000-0000-000000000000 |
| Bob Engineer | @bob-eng | 000000:00000000-0000-0000-0000-000000000001 |

## Jira Project

- **Project**: MTA (Migration Toolkit for Applications)
- **Sprint**: "MIG-NET-Frontend Sprint 1" (Apr 24 - May 14, 2026), MTV board 11806
- **Sprint field**: customfield_10020

## Target Repos

konveyor/tackle2-hub, tackle2-ui, tackle2-seed, tackle2-addon, tackle2-addon-analyzer, tackle2-addon-platform, operator
