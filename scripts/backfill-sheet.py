#!/usr/bin/env python3
"""One-time backfill: populate the Google Sheet by fetching live data from GitHub and Jira APIs.

Discovers GitHub<->Jira pairs using the same mechanisms as the sync:
1. Jira keys referenced in GitHub issue body/comments
2. Jira search by [repo#number] summary convention
3. Jira search by github-sync label

Then fetches current field values from both APIs and writes rows to the sheet.

Usage: python3 scripts/backfill-sheet.py
"""

import base64
import importlib.util
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))
import google_sheets  # noqa: E402

# Import fetch script (hyphenated filename requires importlib)
_fetch_spec = importlib.util.spec_from_file_location(
    "fetch_github", SCRIPTS_DIR / "fetch-github-project-issues.py"
)
fetch_github = importlib.util.module_from_spec(_fetch_spec)
_fetch_spec.loader.exec_module(fetch_github)

PROJECT_ROOT = SCRIPTS_DIR.parent
CONFIG_FILE = PROJECT_ROOT / "config.json"

# ANSI colors
GREEN = "\033[92m"
YELLOW = "\033[93m"
RED = "\033[91m"
DIM = "\033[2m"
RESET = "\033[0m"


# --- Jira helpers ---

def jira_request(url, email, token):
    """GET a Jira REST API URL."""
    headers = {
        "Accept": "application/json",
        "Authorization": f"Basic {base64.b64encode(f'{email}:{token}'.encode()).decode()}",
    }
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        print(f"{YELLOW}WARN:{RESET} Jira API {e.code} for {url}")
        return None
    except (urllib.error.URLError, TimeoutError):
        print(f"{YELLOW}WARN:{RESET} Jira API timeout for {url}")
        return None


def jira_get_issue(key, jira_api, email, token, sp_field, sprint_field="customfield_10020"):
    """Fetch a Jira issue with the fields we need for the sheet."""
    fields = f"summary,status,issuetype,priority,fixVersions,{sp_field},{sprint_field}"
    return jira_request(f"{jira_api}/issue/{key}?fields={fields}", email, token)


def jira_search(jql, jira_api, email, token):
    """Search Jira with JQL, return list of issues."""
    encoded_jql = urllib.request.quote(jql)
    result = jira_request(
        f"{jira_api}/search/jql?jql={encoded_jql}&maxResults=1&fields=summary,status",
        email, token,
    )
    return result.get("issues", []) if result else []


def find_jira_match(github_id, repo_short, number, project, jira_api, email, token):
    """Search Jira for a ticket matching a GitHub issue (by summary convention or label)."""
    # Strategy 1: summary matches [repo#number]
    jql = f'project = {project} AND summary ~ "[{repo_short}#{number}]"'
    results = jira_search(jql, jira_api, email, token)
    if results:
        return results[0]["key"]

    # Strategy 2: github-sync label + issue number
    jql = f'project = {project} AND labels = "github-sync" AND summary ~ "#{number}"'
    results = jira_search(jql, jira_api, email, token)
    if results:
        return results[0]["key"]

    return None


def main():
    config = json.loads(CONFIG_FILE.read_text())
    engineers = config["engineers"]
    jira_base = config["jira"]["base_url"]
    jira_api = f"{jira_base}/rest/api/3"
    jira_project = config["jira"]["project"]
    sp_field = config["jira"].get("story_points_field", "customfield_10028")
    sprint_field = config["jira"].get("sprint_field", "customfield_10020")
    target_repos = set(config["github"]["repos"])

    # Check required env vars
    gh_pat = os.environ.get("GITHUB_PAT", "")
    jira_token = os.environ.get("JIRA_API_TOKEN", "") or os.environ.get("ATLASSIAN_OAUTH_TOKEN", "")
    jira_email = os.environ.get("JIRA_EMAIL", "")
    sheets_creds = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    sheet_id = os.environ.get("GOOGLE_SHEET_ID", "")

    missing = [name for name, val in [
        ("GITHUB_PAT", gh_pat), ("JIRA_API_TOKEN", jira_token),
        ("JIRA_EMAIL", jira_email), ("GOOGLE_SERVICE_ACCOUNT_JSON", sheets_creds),
        ("GOOGLE_SHEET_ID", sheet_id),
    ] if not val]
    if missing:
        print(f"{RED}ERROR:{RESET} Missing env vars: {', '.join(missing)}")
        sys.exit(1)

    # --- Fetch live GitHub data via Projects v2 GraphQL ---
    print("Fetching GitHub Projects v2 data...")
    gh_org = config["github"]["org"]
    gh_project_number = config["github"]["project_number"]
    all_items = fetch_github.fetch_projects_v2(gh_pat, gh_org, gh_project_number)
    if all_items is None:
        print(f"{RED}ERROR:{RESET} Could not fetch GitHub Projects v2 data")
        sys.exit(1)

    # Filter to target repos + tracked engineers (items are already parsed dicts)
    gh_items = []
    for item in all_items:
        if item["repo"] not in target_repos:
            continue
        if item.get("type") == "PullRequest":
            continue
        if not any(a in engineers for a in item.get("assignees", [])):
            continue
        gh_items.append(item)

    print(f"  Found {len(gh_items)} GitHub items assigned to tracked engineers")

    # --- Connect to Google Sheet ---
    ws = google_sheets.load_sheet(sheet_id, sheets_creds)
    if not ws:
        print(f"{RED}ERROR:{RESET} Could not connect to Google Sheet")
        sys.exit(1)

    google_sheets.ensure_header(ws)
    existing = google_sheets.read_all_rows(ws)
    existing_ids = {row.get("github_issue_id") for row in existing}

    # --- Discover pairs and backfill ---
    added = 0
    skipped = 0
    no_jira = 0

    for gh in gh_items:
        repo_short = gh["repo"].split("/")[1]
        github_id = f"{repo_short}#{gh['number']}"

        if github_id in existing_ids:
            print(f"  SKIP {github_id} {DIM}(already in sheet){RESET}")
            skipped += 1
            continue

        # Discover Jira ticket
        jira_key = None

        # Method 1: Jira keys referenced in GH issue body/comments
        for key in gh.get("linked_jira_keys") or []:
            if key.startswith(f"{jira_project}-"):
                jira_key = key
                break

        # Method 2: Search Jira by summary/label
        if not jira_key:
            jira_key = find_jira_match(
                github_id, repo_short, gh["number"],
                jira_project, jira_api, jira_email, jira_token,
            )

        if not jira_key:
            print(f"  SKIP {github_id} {DIM}(no Jira ticket found){RESET}")
            no_jira += 1
            continue

        # Fetch live Jira data
        jira_data = jira_get_issue(jira_key, jira_api, jira_email, jira_token, sp_field, sprint_field)
        jira_fields = jira_data.get("fields", {}) if jira_data else {}

        jira_status = jira_fields.get("status", {}).get("name", "")
        jira_type = jira_fields.get("issuetype", {}).get("name", "Story")
        jira_priority = jira_fields.get("priority", {}).get("name", "")
        jira_sp = jira_fields.get(sp_field)
        jira_sp = int(jira_sp) if jira_sp is not None else ""
        fix_versions = jira_fields.get("fixVersions") or []
        jira_fv = fix_versions[0]["name"] if fix_versions else ""
        jira_sprints = jira_fields.get(sprint_field) or []
        jira_sprint = jira_sprints[-1].get("name", "") if jira_sprints else ""

        # Resolve engineer name
        eng_login = next((a for a in gh.get("assignees", []) if a in engineers), "")
        eng_name = engineers.get(eng_login, {}).get("name", eng_login)

        title = f"[{github_id}] {gh['title']}"

        google_sheets.append_pair(
            ws, github_id, jira_key, gh.get("board_status") or "", jira_status,
            github_url=gh.get("url", ""),
            jira_url=f"{jira_base}/browse/{jira_key}",
            fields={
                "title": title,
                "engineer": eng_name,
                "jira_type": jira_type,
                "story_points": jira_sp,
                "priority": jira_priority,
                "fix_version": jira_fv,
                "sync_source": "backfill",
                "github_labels": ", ".join(gh.get("labels") or []),
                "github_size": gh.get("size") or "",
                "github_priority": gh.get("priority") or "",
                "github_milestone": gh.get("milestone") or "",
                "github_sprint": gh.get("sprint") or "",
                "jira_sprint": jira_sprint,
            },
        )
        added += 1
        print(f"  {GREEN}ADD{RESET} {github_id} -> {jira_key} ({jira_status})")

    print(f"\nDone: {added} added, {skipped} already in sheet, {no_jira} without Jira ticket")


if __name__ == "__main__":
    main()
