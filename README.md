# Michelangelo - GitHub-to-Jira Sync

One-way sync from GitHub (konveyor org) to Jira (MTA project) for the MIG-NET Frontend team.

## What It Does

- Fetches open issues and PRs from the [Konveyor GitHub Projects board](https://github.com/orgs/konveyor/projects/67/views/35) assigned to team members
- Detects existing Jira tickets linked in GitHub issue descriptions (QE-reported bugs)
- Assigns engineers to those existing Jira tickets
- Creates new MTA Jira tickets for untracked GitHub work (always asks before creating)
- Syncs board statuses from GitHub to Jira
- Adds items to the Sprint

## Quick Start

```bash
# 1. Set required environment variables
export GITHUB_PAT=ghp_your_token_here          # GitHub PAT (read:project + repo scopes)
export ATLASSIAN_OAUTH_TOKEN=your_token_here    # Jira Cloud API token
export JIRA_EMAIL=you@example.com                # Jira account email

# 2. Fetch GitHub data
python3 scripts/fetch-github-project-issues.py

# 3. Sync to Jira (interactive - asks before creating tickets)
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
claude                    # launch Claude Code with tokens in the environment

# Then use the skill shortcut
/sync-mta

# Or preview
/sync-mta --dry-run
```

## Requirements

- Python 3.10+ (stdlib only, no pip install needed)
- `GITHUB_PAT` with `read:project` and `repo` scopes
- `ATLASSIAN_OAUTH_TOKEN` (Jira Cloud API token)
- `JIRA_EMAIL` (your Jira account email for API auth)

## Architecture

```
GitHub Projects v2 (GraphQL API)
        |
        v
fetch-github-project-issues.py --> data/sync/github-project-issues.json
        |
        v
sync-github-to-jira.py (Jira REST API)
        |
        +--> Linked items: assign engineer in Jira
        +--> Mapped items: sync status
        +--> New items: propose for user approval --> create in MTA
        |
        v
data/sync/mapping.json (persistent state)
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

### Sprint

Once your Sprint is created in Jira:
1. Find the sprint ID (from any issue in that sprint, check `customfield_10020`)
2. Set `jira.sprint_id` in `config.json`
3. New tickets will be assigned to the sprint automatically

## File Structure

```
config.json                         # All configuration (engineers, repos, statuses)
scripts/
  fetch-github-project-issues.py    # GitHub Projects v2 data fetcher
  sync-github-to-jira.py            # Jira REST API sync + interactive approval
data/sync/
  github-project-issues.json        # Fetched GitHub data (regenerated each run)
  mapping.json                      # Persistent GitHub->Jira ID mapping
.claude/
  agents/github-jira-sync.md        # Claude Code agent specification
  skills/sync-mta.md                # Claude Code /sync-mta skill
```

## De-duplication

The sync never creates duplicate tickets. It checks 4 layers:

1. **Jira links in GitHub description** - Parses issue body for MTA-xxx, MTV-xxx, or Jira URLs
2. **mapping.json** - Checks persistent mapping from previous syncs
3. **Jira JQL search** - Searches for `[repo#number]` pattern in ticket summaries
4. **User confirmation** - Always asks before creating new tickets
