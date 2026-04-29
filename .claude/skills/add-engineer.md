---
skill: add-engineer
description: Add a new engineer to the sync config (GitHub username + Jira account ID)
user-invocable: true
---

Add a new engineer to `config.json` so their GitHub issues are synced to Jira.

## Usage

```bash
/add-engineer              # Interactive - will ask for details
/add-engineer ghuser "Full Name" jira-account-id
```

## What's Needed

- **GitHub username** - their GitHub login (e.g., `alice-dev`)
- **Full name** - display name (e.g., `Alice Developer`)
- **Jira account ID** - their Atlassian account ID (e.g., `000000:00000000-0000-0000-0000-000000000000`)

To find a Jira account ID: look at any Jira ticket assigned to them, use the Jira REST API, or check the browser network tab when viewing their profile.

---

When this skill is invoked:

1. If arguments are provided, parse them as: `github_username "Full Name" jira_account_id`
2. If not, ask the user for each piece of information
3. Read `config.json`, add the new engineer to the `engineers` object
4. Write the updated config back
5. Show the user what was added and remind them to also update the `CLAUDE.md` engineers table
