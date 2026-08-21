---
skill: sync
description: Sync GitHub Konveyor issues to Jira MTA
user-invocable: true
---

Run these commands sequentially:

```bash
python3 scripts/validate-config.py
python3 scripts/fetch-github-project-issues.py
python3 scripts/sync-github-to-jira.py --compact [--dry-run]
```

If validation fails (exit code 1), stop and show the user the errors before proceeding.

The sync script is interactive — it will prompt the user to approve new Jira ticket creation.
