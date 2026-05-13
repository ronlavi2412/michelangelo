# Architecture -- Michelangelo

## System Context

Michelangelo bridges two issue tracking systems for the MIG-NET Frontend team. GitHub is the team's primary workspace (konveyor org). Jira (MTA project on your-org.atlassian.net) is the organizational tracker. The sync runs one-way: GitHub to Jira.

```text
GitHub Projects v2       Jira Cloud (MTA)       Google Sheets
  (GraphQL API)          (REST API v3)          (gspread)
       |                      ^                      ^
       v                      |                      |
  fetch-github-         sync-github-            google_sheets.py
  project-issues.py     to-jira.py              (read/write layer)
       |                      |                      |
       v                      |                      |
  data/sync/github-     config.json             Persistent record
  project-issues.json   (field IDs,             of all GH-Jira
  (regenerated          status maps,            pairs
   each run)            engineer map)
```

## Data Flow

### Fetch Phase

1. `fetch-github-project-issues.py` queries the GitHub Projects v2 GraphQL API for all items on project board 67 in the konveyor org
2. Paginated results are filtered to target repos and target assignees
3. Board metadata (status, sprint, size, priority) is extracted from project field values
4. Jira keys are extracted from issue bodies and comments via regex
5. Issue type is inferred from GitHub labels and sub-issue count
6. Output is written to `data/sync/github-project-issues.json`

If the GraphQL query fails (PAT lacks `read:project` scope), the script falls back to REST search. In fallback mode, board-level metadata (status, sprint, size) is unavailable.

### Sync Phase

1. `sync-github-to-jira.py` loads the fetched GitHub data and the Google Sheet
2. Items are categorized as tracked, linked, or new
3. **Linked items**: engineer is assigned in Jira, story points and priority are set, the pair is recorded in the Google Sheet
4. **Tracked items**: Jira status is synced from the GitHub board status. Field drift is audited.
5. **Orphan closure**: items that are tracked in the sheet but no longer on the GitHub board are checked via the GitHub REST API. If the GitHub issue is closed, the Jira ticket is closed.
6. **New items**: displayed for interactive user approval, then created in Jira with full metadata (labels, components, fixVersion, sprint)
7. **Epic linking**: child issues with a parent in GitHub are linked to the parent's Jira Epic via the Epic Link field
8. The Google Sheet is updated with current statuses and sorted by `updated_at`

### Sprint Mapping

GitHub sprints map to Jira sprints via an offset formula:

```text
jira_sprint_number = github_sprint_number - github_sprint_base + 1
```

The base value and sprint name prefix are set in `config.json`. Sprint IDs are resolved at runtime via the Jira Agile API (`/board/{id}/sprint`) and cached for the duration of the run.

## External Dependencies

| System | API | Auth | Purpose |
|--------|-----|------|---------|
| GitHub | GraphQL (Projects v2) + REST | PAT (`read:project`, `repo`) | Fetch board data, check issue state |
| Jira Cloud | REST API v3 + Agile API | Basic auth (email + API token) | Create/edit issues, transitions, sprint assignment |
| Google Sheets | Sheets API v4 via gspread | Service account JSON key | Persistent pair storage, visibility |

## Key Design Decisions

- **No ORM or SDK for Jira**: all Jira calls go through `urllib.request` with a thin `jira_request()` wrapper. This avoids the weight of `jira-python` and keeps the dependency footprint minimal.
- **Google Sheet as source of truth**: the sheet replaced a local `mapping.json` file. It provides team visibility and survives CI environment resets.
- **Config over code**: `config.json` centralizes all parameters that change between environments or over time (engineers, repos, field IDs, status mappings). The scripts themselves rarely need modification.
- **Interactive approval for new tickets**: the sync never creates Jira tickets without user consent (or an explicit `--approve` flag for CI).
- **Status protection**: the sync only touches the "dev" portion of each workflow. Statuses managed by QE or release processes are never overwritten.

## CI/CD Pipeline

GitLab CI (`.gitlab-ci.yml`) runs three stages on every push:

1. **lint** -- `ruff check scripts/` on `python:3.12-slim`
2. **test** -- `pytest tests/ -v` on `python:3.12-slim`
3. **sync** -- full fetch + sync pipeline, triggered only by schedule or manual web trigger. Uses `--approve` mode for non-interactive execution. The Google service account key is written from a CI variable and cleaned up in `after_script`.
