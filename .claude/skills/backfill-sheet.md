---
skill: backfill-sheet
description: Backfill the Google Sheet with existing GitHub-Jira pairs discovered from live APIs
user-invocable: true
---

One-time backfill operation that populates the Google Sheet by discovering existing GitHub-Jira pairs from live API data. Useful after initial setup or when pairs are missing from the sheet.

## Usage

```bash
/backfill-sheet
```

## What This Does

Runs `scripts/backfill-sheet.py` which:

1. Fetches live GitHub Projects v2 data via GraphQL
2. For each GitHub issue, discovers linked Jira tickets via:
   - Jira keys referenced in the GitHub issue body/comments
   - Jira JQL search by `[repo#number]` summary convention
   - Jira search by `github-sync` label
3. Fetches current field values from both APIs
4. Writes new rows to the Google Sheet (skips items already in the sheet)

## Prerequisites

All environment variables must be set: `GITHUB_PAT`, `ATLASSIAN_OAUTH_TOKEN`, `JIRA_EMAIL`, `GOOGLE_SERVICE_ACCOUNT_JSON`, `GOOGLE_SHEET_ID`

---

When this skill is invoked, run:

```bash
python3 scripts/backfill-sheet.py
```

Report results: how many pairs were added, skipped, and not found.
