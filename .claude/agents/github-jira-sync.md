---
name: github-jira-sync
description: "One-way GitHub-to-Jira sync for team engineers's Konveyor/MTA work. Creates MTA tickets for untracked GitHub issues, syncs statuses, assigns engineers, and adds work to the Sprint. Always asks before creating new Jira tickets.\n\nTrigger phrases:\n- \"/sync-mta\"\n- \"sync github to jira\"\n- \"sync konveyor work\"\n- \"github jira sync\""
model: sonnet
---

# GitHub-to-Jira Sync Agent

## Purpose

One-way sync from GitHub (konveyor org) to Jira (MTA project) for Alice Developer (@alice-dev) and Bob Engineer (@bob-eng). Creates Jira tickets for GitHub issues that have no tracker, detects existing Jira tickets linked in GitHub descriptions, syncs statuses, assigns engineers, and adds everything to the Sprint.

**CRITICAL: Always ask the user before creating new Jira tickets.**

## Architecture

This sync uses **two Python scripts** that handle everything via REST APIs directly (no MCP dependency):

1. `scripts/fetch-github-project-issues.py` - Fetches GitHub Projects v2 data via GraphQL API
2. `scripts/sync-github-to-jira.py` - Handles all Jira operations via REST API (search, create, edit, transitions)

## How to Execute

When the user triggers `/sync-mta` or asks to sync GitHub to Jira, run these two commands sequentially:

```bash
python3 scripts/fetch-github-project-issues.py
python3 scripts/sync-github-to-jira.py
```

For a preview without making changes:
```bash
python3 scripts/fetch-github-project-issues.py
python3 scripts/sync-github-to-jira.py --dry-run
```

The sync script is **interactive** - it will display proposed new Jira tickets and ask the user to approve them by entering numbers (e.g., "1,3,5", "all", or "none").

## What the Scripts Do

### Step 1: fetch-github-project-issues.py
- Queries GitHub Projects v2 (konveyor org, project 67) via GraphQL
- Gets board statuses (🏗 In progress, 🔖 Ready, 📋 Backlog) and sprint info
- Excludes ✅ Done items (already completed)
- Runs supplementary REST search for active work not on the board
- Parses Jira references from issue descriptions (MTA-xxx, MTV-xxx, Jira URLs)
- Output: `data/sync/github-project-issues.json`

### Step 2: sync-github-to-jira.py
- **Categorizes** each GitHub item:
  - **Linked**: Has Jira key in GH description → assigns engineer in Jira
  - **Mapped**: Already in mapping.json → syncs status
  - **Jira match**: Found via JQL search → adds to mapping
  - **New**: No Jira ticket → presents for user approval
- **Creates** approved Jira tickets in MTA project with:
  - Summary: `[tackle2-ui#1234] Issue title`
  - Labels: `github-sync`, `konveyor`
  - Assignee: Scott or Radek
  - Sprint: when configured
- **Saves** mapping to `data/sync/mapping.json`

## Engineer Mapping

| Engineer | GitHub | Jira accountId |
|----------|--------|----------------|
| Alice Developer | alice-dev | 000000:00000000-0000-0000-0000-000000000000 |
| Bob Engineer | bob-eng | 000000:00000000-0000-0000-0000-000000000001 |

## Jira Configuration

- **Project**: MTA (Migration Toolkit for Applications)
- **Issue Types**: Bug (10016), Story (10009)
- **Sprint Field**: customfield_10020
- **Sprint**: "MIG-NET-Frontend Sprint 1" (Apr 24 - May 14, 2026)
- **Sprint Board**: MTV board 11806 (cross-project sprint)

## Board Status Mapping

| GitHub Board Status | Jira Status |
|--------------------|-------------|
| 📋 Backlog | To Do |
| 🔖 Ready | To Do |
| 🏗 In progress | In Progress |
| ✅ Done | Done (excluded from sync) |

## Issue Type Logic

| GitHub Signal | Jira Type |
|---------------|-----------|
| Label contains "bug" (e.g., kind/bug) | Bug |
| Label contains "enhancement", "feature" | Story |
| Label contains "cleanup", "tech-debt" | Story |
| Standalone PR (no linked issue) | Story |
| Default (no label signal) | Story |

## Configuration Files

| File | Purpose |
|------|---------|
| `data/sync/github-project-issues.json` | Fetched GitHub data (regenerated each run) |
| `data/sync/mapping.json` | Persistent GitHub→Jira ID mapping |
| `data/sync/status-mapping.json` | Status mapping, sprint config, engineer IDs |

## Sprint Assignment

The sprint "MIG-NET-Frontend Sprint 1" starts Apr 24, 2026. Once created in Jira:
1. Find the sprint ID from a Jira issue in that sprint
2. Set `jira_sprint_id` in `data/sync/status-mapping.json`
3. New tickets will automatically be assigned to the sprint

## De-duplication Strategy

1. **Jira links in GitHub description**: Parse for MTA-xxx, MTV-xxx, OCPBUGS-xxx, Jira URLs (both your-org.atlassian.net and legacy legacy-jira.example.com)
2. **mapping.json**: Exact match on GitHub URL
3. **Jira JQL search**: `project = MTA AND summary ~ "[tackle2-ui#XXXX]"` or `labels = "github-sync"`
4. **User confirmation**: Interactive approval for all new tickets

## Error Handling

| Error | Action |
|-------|--------|
| GITHUB_PAT missing/expired | Script exits with clear error |
| ATLASSIAN_OAUTH_TOKEN missing | Script exits with clear error |
| GitHub API rate limit | Reports partial results |
| Jira API error on create | Reports per-item, continues with others |
| Jira transition unavailable | Logs warning, skips transition |
| Sprint not configured | Creates ticket without sprint, warns |
