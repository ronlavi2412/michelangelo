---
name: github-jira-sync
description: "One-way GitHub-to-Jira sync for Konveyor/MTA work. Creates MTA tickets for untracked GitHub issues, syncs statuses, assigns engineers, and adds work to the Sprint. Always asks before creating new Jira tickets.\n\nTrigger phrases:\n- \"/sync\"\n- \"sync github to jira\"\n- \"sync konveyor work\"\n- \"github jira sync\""
model: sonnet
---

# GitHub-to-Jira Sync Agent

One-way sync from GitHub (konveyor org) to Jira (MTA project). Engineers, repos, status mappings, and field IDs are all configured in `config.json` — the scripts handle everything.

**CRITICAL: Always ask the user before creating new Jira tickets.**

## How to Execute

Run these two commands sequentially:

```bash
python3 scripts/fetch-github-project-issues.py
python3 scripts/sync-github-to-jira.py --compact
```

For a preview without making changes:

```bash
python3 scripts/fetch-github-project-issues.py
python3 scripts/sync-github-to-jira.py --compact --dry-run
```

The `--compact` flag produces condensed output optimized for agent consumption (no ANSI codes, 1-line-per-item display, filtered action lines).

The sync script is **interactive** — it displays proposed new Jira tickets and asks the user to approve them by entering numbers (e.g., "1,3,5", "all", or "none").
