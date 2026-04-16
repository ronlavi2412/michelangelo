#!/usr/bin/env python3
"""
GitHub-to-Jira Sync for team engineers (MTA/Konveyor)

One-way sync: reads GitHub data from data/sync/github-project-issues.json
(produced by fetch-github-project-issues.py), then creates/updates Jira
tickets in the MTA project via REST API.

Workflow:
  1. Load GitHub data + mapping + config
  2. Categorize items (linked Jira, already mapped, new)
  3. For linked Jira items: assign engineer + add to sprint
  4. For new items: present for user approval, create on approval
  5. Save updated mapping

Usage:
  python3 scripts/fetch-github-project-issues.py   # Step 1: fetch GH data
  python3 scripts/sync-github-to-jira.py            # Step 2: sync to Jira
  python3 scripts/sync-github-to-jira.py --dry-run  # Preview without changes
  python3 scripts/sync-github-to-jira.py --approve all       # Non-interactive: approve all
  python3 scripts/sync-github-to-jira.py --approve 1,3,5     # Non-interactive: approve specific
"""

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# Allow importing sibling modules (google_sheets.py)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import google_sheets  # noqa: E402

# --- Configuration ---

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = PROJECT_ROOT / "config.json"
SYNC_DIR = PROJECT_ROOT / "data" / "sync"
GH_DATA_FILE = SYNC_DIR / "github-project-issues.json"
MAPPING_FILE = SYNC_DIR / "mapping.json"

# Set from config in main()
JIRA_BASE = ""
JIRA_API = ""
JIRA_AGILE_API = ""

DRY_RUN = "--dry-run" in sys.argv

APPROVE = None
if "--approve" in sys.argv:
    idx = sys.argv.index("--approve")
    if idx + 1 < len(sys.argv):
        APPROVE = sys.argv[idx + 1]
    else:
        print(f"\033[91mERROR:\033[0m --approve requires a value: 'all', 'none', or comma-separated numbers (e.g., '1,3,5')")
        sys.exit(1)

# Module-level state (set in main)
_jira_creds: dict = {}
_sync_config: dict = {}
_sheets_ws = None       # gspread Worksheet (or None if not configured)
_sheets_rows: list = [] # cached sheet rows (list of dicts)

# ANSI colors
GREEN = "\033[92m"
YELLOW = "\033[93m"
RED = "\033[91m"
BLUE = "\033[94m"
BOLD = "\033[1m"
RESET = "\033[0m"


# --- Jira REST API ---


def load_env_vars() -> dict:
    """Load ATLASSIAN_OAUTH_TOKEN and JIRA_EMAIL from environment variables."""
    token = os.environ.get("ATLASSIAN_OAUTH_TOKEN", "")
    if not token:
        print(f"{RED}ERROR:{RESET} ATLASSIAN_OAUTH_TOKEN not set in environment")
        print(f"  export ATLASSIAN_OAUTH_TOKEN=your_jira_api_token_here")
        sys.exit(1)

    email = os.environ.get("JIRA_EMAIL", "")
    if not email:
        print(f"{RED}ERROR:{RESET} JIRA_EMAIL not set in environment")
        print(f"  export JIRA_EMAIL=you@example.com")
        sys.exit(1)

    return {"token": token, "email": email}


def jira_request(
    path: str, method: str = "GET", data: dict | None = None
) -> dict | None:
    """Make an authenticated Jira REST API request using module-level credentials."""
    url = f"{JIRA_API}/{path}" if not path.startswith("http") else path
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
    }

    import base64

    auth = base64.b64encode(
        f"{_jira_creds['email']}:{_jira_creds['token']}".encode()
    ).decode()
    headers["Authorization"] = f"Basic {auth}"

    body = json.dumps(data).encode() if data else None
    req = urllib.request.Request(url, data=body, headers=headers, method=method)

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            content = resp.read().decode()
            return json.loads(content) if content else None
    except urllib.error.HTTPError as e:
        body_text = e.read().decode() if e.fp else ""
        if e.code == 404:
            return None
        raise RuntimeError(f"Jira API {e.code} {method} {path}: {body_text[:300]}") from e


def jira_search(jql: str, fields: list[str], max_results: int = 50) -> list[dict]:
    """Search Jira issues using JQL (v3 search/jql endpoint)."""
    encoded_jql = urllib.request.quote(jql)
    encoded_fields = ",".join(fields)
    path = f"search/jql?jql={encoded_jql}&maxResults={max_results}&fields={encoded_fields}"
    result = jira_request(path)
    return result.get("issues", []) if result else []


def jira_get_issue(key: str, fields: list[str]) -> dict | None:
    """Get a single Jira issue."""
    encoded_fields = ",".join(fields)
    return jira_request(f"issue/{key}?fields={encoded_fields}")


def jira_create_issue(project: str, issue_type: str, summary: str,
                      description: str, assignee_id: str | None = None,
                      labels: list[str] | None = None,
                      components: list[str] | None = None,
                      story_points: int | None = None,
                      priority: str | None = None,
                      fix_version: str | None = None) -> dict | None:
    """Create a new Jira issue."""
    fields = {
        "project": {"key": project},
        "issuetype": {"name": issue_type},
        "summary": summary,
        "description": {
            "type": "doc",
            "version": 1,
            "content": [
                {
                    "type": "paragraph",
                    "content": [{"type": "text", "text": description}],
                }
            ],
        },
    }
    if assignee_id:
        fields["assignee"] = {"accountId": assignee_id}
    if labels:
        fields["labels"] = labels
    if components:
        fields["components"] = [{"name": c} for c in components]
    if story_points is not None:
        sp_field = _sync_config.get("jira", {}).get("story_points_field", "customfield_10028")
        fields[sp_field] = story_points
    if priority:
        fields["priority"] = {"name": priority}
    if fix_version:
        fields["fixVersions"] = [{"name": fix_version}]

    return jira_request("issue", method="POST", data={"fields": fields})


def jira_edit_issue(key: str, fields: dict) -> bool:
    """Update fields on an existing Jira issue."""
    try:
        jira_request(f"issue/{key}", method="PUT", data={"fields": fields})
        return True
    except RuntimeError as e:
        print(f"{RED}ERROR:{RESET} Failed to edit {key}: {e}")
        return False


def jira_add_remote_link(key: str, url: str, title: str) -> bool:
    """Add a remote web link to a Jira issue."""
    try:
        jira_request(
            f"issue/{key}/remotelink",
            method="POST",
            data={"object": {"url": url, "title": title}},
        )
        return True
    except RuntimeError as e:
        print(f"{RED}ERROR:{RESET} Failed to add remote link to {key}: {e}")
        return False


def jira_transition(key: str, transition_id: str) -> bool:
    """Transition a Jira issue to a new status."""
    try:
        jira_request(
            f"issue/{key}/transitions",
            method="POST",
            data={"transition": {"id": transition_id}},
        )
        return True
    except RuntimeError as e:
        print(f"{RED}ERROR:{RESET} Failed to transition {key}: {e}")
        return False


def jira_get_transitions(key: str) -> list[dict]:
    """Get available transitions for an issue."""
    result = jira_request(f"issue/{key}/transitions")
    return result.get("transitions", []) if result else []



# --- Verification ---


def verify_created_issue(key: str, expected: dict) -> list[str]:
    """Re-fetch a Jira issue and verify fields match what was requested.

    Returns a list of mismatch descriptions (empty = all good).
    """
    fields_to_fetch = ["summary", "issuetype", "assignee", "priority",
                       "labels", "components", "fixVersions",
                       _sync_config.get("jira", {}).get("story_points_field", "customfield_10028")]
    issue = jira_get_issue(key, fields_to_fetch)
    if not issue:
        return [f"could not fetch {key} for verification"]

    f = issue.get("fields", {})
    mismatches = []

    if expected.get("assignee_id"):
        actual = (f.get("assignee") or {}).get("accountId")
        if actual != expected["assignee_id"]:
            mismatches.append(f"assignee: expected {expected['assignee_id']}, got {actual}")

    if expected.get("priority"):
        actual = (f.get("priority") or {}).get("name")
        if actual != expected["priority"]:
            mismatches.append(f"priority: expected {expected['priority']}, got {actual}")

    sp_field = _sync_config.get("jira", {}).get("story_points_field", "customfield_10028")
    if expected.get("story_points") is not None:
        actual = f.get(sp_field)
        if actual != expected["story_points"]:
            mismatches.append(f"story_points: expected {expected['story_points']}, got {actual}")

    if expected.get("fix_version"):
        actual_versions = [v.get("name") for v in (f.get("fixVersions") or [])]
        if expected["fix_version"] not in actual_versions:
            mismatches.append(f"fixVersion: expected {expected['fix_version']}, got {actual_versions}")

    expected_labels = set(expected.get("labels") or [])
    actual_labels = set(f.get("labels") or [])
    if expected_labels and not expected_labels.issubset(actual_labels):
        mismatches.append(f"labels: expected {expected_labels}, got {actual_labels}")

    expected_components = set(expected.get("components") or [])
    actual_components = {c.get("name") for c in (f.get("components") or [])}
    if expected_components and not expected_components.issubset(actual_components):
        mismatches.append(f"components: expected {expected_components}, got {actual_components}")

    return mismatches


# --- Data Loading ---


def load_json(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text())
    return {}


def save_json(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


# --- Sync Logic ---


def resolve_story_points(item: dict, config: dict) -> int | None:
    """Map GitHub board Size field to Jira story points via config."""
    size = item.get("size")
    if not size:
        return None
    return config.get("jira", {}).get("size_to_points_mapping", {}).get(size)


def resolve_priority(item: dict, config: dict) -> str | None:
    """Map GitHub board Priority field to Jira priority name via config."""
    priority = item.get("priority")
    if not priority:
        return None
    return config.get("jira", {}).get("priority_mapping", {}).get(priority)


def resolve_fix_version(item: dict, config: dict) -> str | None:
    """Map GitHub milestone title to Jira fixVersion name via config."""
    milestone = item.get("milestone")
    if not milestone:
        return None
    return config.get("jira", {}).get("milestone_to_fix_version", {}).get(milestone)


def find_mapping(mappings: list[dict], github_url: str) -> dict | None:
    """Find existing mapping by GitHub URL."""
    for m in mappings:
        if m.get("github_url") == github_url:
            return m
    return None


def search_jira_for_match(item: dict, config: dict) -> str | None:
    """Search Jira for an existing ticket matching a GitHub issue.

    Two search strategies (in order of reliability):
    1. Summary matches our naming convention [repo#number]
    2. github-sync label + issue number in summary
    """
    repo_short = item["repo"].split("/")[1]
    number = item["number"]
    project = config["jira"]["project"]

    # Strategy 1: Search by our naming convention
    jql = f'project = {project} AND summary ~ "[{repo_short}#{number}]"'
    results = jira_search(jql, ["summary", "status"], max_results=1)
    if results:
        return results[0]["key"]

    # Strategy 3: Search by github-sync label + issue number
    jql = f'project = {project} AND labels = "github-sync" AND summary ~ "#{number}"'
    results = jira_search(jql, ["summary", "status"], max_results=1)
    if results:
        return results[0]["key"]

    return None


def categorize_items(items: list[dict], mappings: list[dict], config: dict) -> dict:
    """Categorize items into: linked, mapped, jira_match, new."""
    categories = {
        "linked": [],     # Has Jira key in GH description
        "mapped": [],     # Already in mapping.json
        "jira_match": [], # Found via Jira search
        "new": [],        # No Jira ticket found
    }

    for item in items:
        github_url = item["url"]

        # Category A: Has linked Jira keys from GH description
        if item.get("linked_jira_keys"):
            categories["linked"].append(item)
            continue

        # Category B: Already in mapping
        mapping = find_mapping(mappings, github_url)
        if mapping:
            item["_jira_key"] = mapping["jira_key"]
            categories["mapped"].append(item)
            continue

        # Category C: Search Jira for match
        jira_key = search_jira_for_match(item, config)
        if jira_key:
            item["_jira_key"] = jira_key
            categories["jira_match"].append(item)
            continue

        # Category D: New
        categories["new"].append(item)

    return categories


def process_linked_items(items: list[dict], config: dict,
                         mappings: list[dict], dry_run: bool) -> list[str]:
    """Process items with Jira links in GH description - assign engineer + sprint."""
    actions = []
    engineers = config.get("engineers", {})
    jira_cfg = config.get("jira", {})
    sp_field = jira_cfg.get("story_points_field", "customfield_10028")

    for item in items:
        for jira_key in item["linked_jira_keys"]:
            # Get current issue state
            issue = jira_get_issue(jira_key, ["summary", "status", "assignee", "customfield_10020", sp_field, "priority", "fixVersions"])
            if not issue:
                actions.append(f"  {YELLOW}SKIP{RESET} {jira_key} (not found in Jira)")
                continue

            issue_fields = issue.get("fields", {})
            current_assignee = issue_fields.get("assignee")
            current_assignee_id = current_assignee.get("accountId") if current_assignee else None

            # Determine the engineer to assign
            engineer_login = item["assignees"][0] if item["assignees"] else None
            engineer_info = engineers.get(engineer_login, {})
            target_assignee_id = engineer_info.get("jira_account_id")
            engineer_name = engineer_info.get("name", engineer_login)

            changes = []

            # Assign engineer if not already assigned to them
            if target_assignee_id and current_assignee_id != target_assignee_id:
                if not dry_run:
                    ok = jira_edit_issue(jira_key, {"assignee": {"accountId": target_assignee_id}})
                    if ok:
                        changes.append(f"assigned to {engineer_name}")
                else:
                    changes.append(f"would assign to {engineer_name}")

            # Set story points if size is available and Jira field is empty
            story_points = resolve_story_points(item, config)
            current_points = issue_fields.get(sp_field)
            if story_points is not None and not current_points:
                if not dry_run:
                    ok = jira_edit_issue(jira_key, {sp_field: story_points})
                    if ok:
                        changes.append(f"story points set to {story_points}")
                else:
                    changes.append(f"would set story points to {story_points}")

            # Set priority if available and Jira priority differs
            jira_priority = resolve_priority(item, config)
            current_priority = (issue_fields.get("priority") or {}).get("name")
            if jira_priority and current_priority != jira_priority:
                if not dry_run:
                    ok = jira_edit_issue(jira_key, {"priority": {"name": jira_priority}})
                    if ok:
                        changes.append(f"priority set to {jira_priority}")
                else:
                    changes.append(f"would set priority to {jira_priority}")

            # Set fixVersion if milestone is available and Jira field is empty
            fix_version = resolve_fix_version(item, config)
            current_fix_versions = issue_fields.get("fixVersions") or []
            if fix_version and not current_fix_versions:
                if not dry_run:
                    ok = jira_edit_issue(jira_key, {"fixVersions": [{"name": fix_version}]})
                    if ok:
                        changes.append(f"fixVersion set to {fix_version}")
                else:
                    changes.append(f"would set fixVersion to {fix_version}")

            # Add to mapping
            existing = find_mapping(mappings, item["url"])
            if not existing:
                mappings.append({
                    "github_url": item["url"],
                    "github_repo": item["repo"],
                    "github_number": item["number"],
                    "github_title": item["title"],
                    "jira_key": jira_key,
                    "jira_url": f"{JIRA_BASE}/browse/{jira_key}",
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "last_synced": datetime.now(timezone.utc).isoformat(),
                    "engineer": engineer_login,
                    "sync_source": "linked",
                })

                # Record pair in Google Sheet
                if _sheets_ws is not None and not dry_run:
                    repo_short_link = item["repo"].split("/")[1]
                    github_id = f"{repo_short_link}#{item['number']}"
                    board_status = item.get("board_status", "")
                    jira_status = issue_fields.get("status", {}).get("name", "")
                    if not google_sheets.find_by_github_id(_sheets_rows, github_id):
                        google_sheets.append_pair(
                            _sheets_ws, github_id, jira_key, board_status, jira_status,
                            github_url=item["url"], jira_url=f"{JIRA_BASE}/browse/{jira_key}",
                            fields={
                                "title": f"[{repo_short_link}#{item['number']}] {item['title']}",
                                "engineer": engineer_name,
                                "jira_type": item.get("suggested_jira_type", "Story"),
                                "story_points": story_points if story_points is not None else "",
                                "priority": jira_priority or "",
                                "fix_version": fix_version or "",
                                "sync_source": "linked",
                                "github_labels": ", ".join(item.get("labels") or []),
                                "github_size": item.get("size") or "",
                                "github_priority": item.get("priority") or "",
                                "github_milestone": item.get("milestone") or "",
                            },
                        )

            status = issue_fields.get("status", {}).get("name", "?")
            item["_jira_status"] = status
            change_str = " | ".join(changes) if changes else "no changes needed"
            repo_short = item["repo"].split("/")[1]
            actions.append(
                f"  {GREEN}LINKED{RESET} {jira_key} ({status}) <- {repo_short}#{item['number']} | {change_str}"
            )

    return actions


def _write_preview_md(rows: list[dict], total: int) -> None:
    """Write the sync preview table to a timestamped markdown file."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M")
    preview_path = SYNC_DIR / f"preview-{now}.md"

    header = (
        "| # | Issue | Title | GH Engineer | GH Board | GH Labels "
        "| Jira Type | Jira Status | Jira Assignee | Jira Priority | Jira Size "
        "| Jira Labels | Jira Components | Jira fixVersion |\n"
    )
    separator = (
        "|---|-------|-------|-------------|----------|-----------|"
        "-----------|-------------|---------------|---------------|-----------|"
        "-------------|------------------|------------------|\n"
    )

    lines = [
        f"# Sync Preview — {now} UTC\n\n",
        f"New items (no Jira ticket): {total}\n\n",
        header,
        separator,
    ]
    for r in rows:
        lines.append(
            f"| {r['i']} | {r['issue']} | {r['title']} | {r['eng']} | {r['board']} "
            f"| {r['gh_labels']} | {r['jira_type']} | {r['jira_status']} | {r['jira_assignee']} "
            f"| {r['jira_priority']} | {r['jira_size']} | {r['jira_labels']} | {r['jira_components']} | {r['jira_fix_version']} |\n"
        )

    preview_path.write_text("".join(lines))
    print(f"  Preview saved to {preview_path}")


def process_new_items(items: list[dict], config: dict,
                      mappings: list[dict], dry_run: bool,
                      approve: str | None = None) -> tuple[list[str], int, int]:
    """Present new items for approval and create Jira tickets."""
    if not items:
        return [], 0, 0

    engineers = config.get("engineers", {})
    jira_cfg = config.get("jira", {})
    project = jira_cfg.get("project", "MTA")

    # Display proposals
    status_map = jira_cfg.get("status_mapping", {})
    components = jira_cfg.get("components", [])
    components_str = ", ".join(components) if components else "none"

    # Build rows for both terminal display and markdown file
    rows = []

    print(f"\n{BOLD}=== GITHUB ISSUES WITHOUT JIRA TRACKER ==={RESET}\n")
    for i, item in enumerate(items, 1):
        repo_short = item["repo"].split("/")[1]
        eng_login = item["assignees"][0] if item["assignees"] else "?"
        eng_name = engineers.get(eng_login, {}).get("name", eng_login)

        # GitHub labels (all, unfiltered)
        gh_labels = item.get("labels", [])
        gh_label_str = ", ".join(gh_labels) if gh_labels else "none"

        # Jira labels (what actually gets set on the ticket)
        jira_label_str = "github-sync, konveyor"

        # Resolve the Jira status the new ticket will get
        jira_type = item["suggested_jira_type"]
        board_status = item.get("board_status", "")
        type_map = status_map.get(jira_type, {})
        target_jira_status = type_map.get(board_status) or "NEW"

        # Resolve story points from size
        size = item.get("size", "")
        size_mapping = jira_cfg.get("size_to_points_mapping", {})
        points = size_mapping.get(size)
        size_str = f"{size} ({points} pts)" if size and points else (size or "n/a")

        # Resolve priority
        gh_priority = item.get("priority", "")
        priority_mapping = jira_cfg.get("priority_mapping", {})
        jira_priority = priority_mapping.get(gh_priority)
        priority_str = f"{gh_priority} -> {jira_priority}" if gh_priority and jira_priority else (gh_priority or "n/a")

        # Resolve fixVersion from milestone
        gh_milestone = item.get("milestone", "")
        milestone_mapping = jira_cfg.get("milestone_to_fix_version", {})
        jira_fix_version = milestone_mapping.get(gh_milestone)
        milestone_str = f"{gh_milestone} -> {jira_fix_version}" if gh_milestone and jira_fix_version else (gh_milestone or "n/a")

        print(f"  {BOLD}{i}.{RESET} [{repo_short}#{item['number']}] {item['title'][:65]}")
        print(f"     {item['url']}")
        print(f"     GH:   Engineer: {eng_name} ({eng_login}) | Board: {board_status or 'n/a'} | Labels: {gh_label_str}")
        print(f"     Jira: {jira_type} | Status: {target_jira_status} | Assignee: {eng_name} | Priority: {priority_str} | Size: {size_str}")
        print(f"           Labels: {jira_label_str} | Components: {components_str} | fixVersion: {milestone_str}")
        print()

        rows.append({
            "i": i, "issue": f"[{repo_short}#{item['number']}]({item['url']})",
            "title": item["title"],
            "eng": f"{eng_name} ({eng_login})", "board": board_status or "n/a",
            "gh_labels": gh_label_str, "jira_type": jira_type,
            "jira_status": target_jira_status, "jira_assignee": eng_name,
            "jira_priority": priority_str, "jira_size": size_str,
            "jira_labels": jira_label_str, "jira_components": components_str,
            "jira_fix_version": milestone_str,
        })

    # Write markdown preview file
    _write_preview_md(rows, len(items))

    if dry_run:
        rank_msg = " and rank to top of backlog" if jira_cfg.get("board_id") else ""
        print(f"{YELLOW}DRY RUN:{RESET} Would ask to create {len(items)} Jira tickets{rank_msg}")
        return [f"  {YELLOW}DRY RUN{RESET} {len(items)} items would be proposed"], 0, len(items)

    # Determine approval
    if approve is not None:
        response = approve.strip().lower()
        print(f"{BLUE}AUTO-APPROVE:{RESET} Using pre-approved selection: {approve}")
    else:
        print(f"Enter numbers to approve (e.g., '1,3,5'), 'all', or 'none': ", end="")
        try:
            response = input().strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return [f"  {YELLOW}SKIP{RESET} User cancelled"], 0, len(items)

    if response == "none" or response == "":
        return [f"  {YELLOW}SKIP{RESET} User declined all {len(items)} items"], 0, len(items)

    if response == "all":
        approved_indices = set(range(len(items)))
    else:
        try:
            approved_indices = {int(x.strip()) - 1 for x in response.split(",")}
        except ValueError:
            print(f"{RED}Invalid input.{RESET} Skipping all.")
            return [f"  {YELLOW}SKIP{RESET} Invalid input"], 0, len(items)

    actions = []
    created = 0
    skipped = 0

    for i, item in enumerate(items):
        if i not in approved_indices:
            skipped += 1
            continue

        repo_short = item["repo"].split("/")[1]
        eng_login = item["assignees"][0] if item["assignees"] else None
        eng_info = engineers.get(eng_login, {})
        eng_name = eng_info.get("name", eng_login)
        assignee_id = eng_info.get("jira_account_id")

        summary = f"[{repo_short}#{item['number']}] {item['title']}"
        if len(summary) > 255:
            summary = summary[:252] + "..."

        gh_body = (item.get("body") or "").strip()
        description = (
            f"{gh_body}\n\n---\n\n"
            f"Source: {item['url']}\n"
            f"This ticket was created by GitHub-Jira Sync. "
            f"Status syncs one-way from GitHub to Jira."
        ) if gh_body else (
            f"Source: {item['url']}\n"
            f"This ticket was created by GitHub-Jira Sync. "
            f"Status syncs one-way from GitHub to Jira."
        )

        story_points = resolve_story_points(item, config)
        priority = resolve_priority(item, config)
        fix_version = resolve_fix_version(item, config)

        try:
            result = jira_create_issue(
                project=project,
                issue_type=item["suggested_jira_type"],
                summary=summary,
                description=description,
                assignee_id=assignee_id,
                labels=["github-sync", "konveyor"],
                components=jira_cfg.get("components"),
                story_points=story_points,
                priority=priority,
                fix_version=fix_version,
            )

            if result and "key" in result:
                jira_key = result["key"]
                created += 1

                # Add GitHub issue link to the Jira ticket
                link_title = f"GitHub: {repo_short}#{item['number']}"
                jira_add_remote_link(jira_key, item["url"], link_title)

                # Record pair in Google Sheet
                if _sheets_ws is not None:
                    github_id = f"{repo_short}#{item['number']}"
                    board_status = item.get("board_status", "")
                    google_sheets.append_pair(
                        _sheets_ws, github_id, jira_key, board_status, target_jira_status,
                        github_url=item["url"], jira_url=f"{JIRA_BASE}/browse/{jira_key}",
                        fields={
                            "title": summary,
                            "engineer": eng_name,
                            "jira_type": item["suggested_jira_type"],
                            "story_points": story_points if story_points is not None else "",
                            "priority": priority or "",
                            "fix_version": fix_version or "",
                            "sync_source": "auto",
                            "github_labels": ", ".join(item.get("labels") or []),
                            "github_size": item.get("size") or "",
                            "github_priority": item.get("priority") or "",
                            "github_milestone": item.get("milestone") or "",
                        },
                    )

                actions.append(
                    f"  {GREEN}CREATED{RESET} {jira_key} <- {repo_short}#{item['number']} ({item['suggested_jira_type']}, {eng_name})"
                )

                # Verify the created ticket
                expected = {
                    "assignee_id": assignee_id,
                    "priority": priority,
                    "story_points": story_points,
                    "fix_version": fix_version,
                    "labels": ["github-sync", "konveyor"],
                    "components": jira_cfg.get("components"),
                }
                mismatches = verify_created_issue(jira_key, expected)
                if mismatches:
                    for m in mismatches:
                        actions.append(f"  {YELLOW}VERIFY{RESET} {jira_key}: {m}")
                else:
                    actions.append(f"  {GREEN}VERIFY{RESET} {jira_key}: all fields confirmed")

                # Add to mapping
                mappings.append({
                    "github_url": item["url"],
                    "github_repo": item["repo"],
                    "github_number": item["number"],
                    "github_title": item["title"],
                    "jira_key": jira_key,
                    "jira_url": f"{JIRA_BASE}/browse/{jira_key}",
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "last_synced": datetime.now(timezone.utc).isoformat(),
                    "engineer": eng_login,
                    "sync_source": "auto",
                })

                # Transition to target status if it's not the default
                if target_jira_status != "NEW":
                    transitions = jira_get_transitions(jira_key)
                    matching = [t for t in transitions if t["to"]["name"] == target_jira_status]
                    if matching:
                        ok = jira_transition(jira_key, matching[0]["id"])
                        if ok:
                            actions.append(
                                f"  {GREEN}STATUS{RESET} {jira_key}: NEW -> {target_jira_status}"
                            )
                    else:
                        actions.append(
                            f"  {YELLOW}SKIP{RESET} {jira_key}: no transition from 'NEW' to '{target_jira_status}'"
                        )
            else:
                actions.append(f"  {RED}FAILED{RESET} {repo_short}#{item['number']}: unexpected response")
        except RuntimeError as e:
            actions.append(f"  {RED}FAILED{RESET} {repo_short}#{item['number']}: {e}")

    return actions, created, skipped


# Statuses managed by downstream processes (builds, QE) — never overwrite these
BUG_DO_NOT_TOUCH = {"POST", "MODIFIED", "ON_QA", "Verified", "Release Pending", "Closed"}
STORY_DO_NOT_TOUCH = {"Dev Complete", "Testing", "Release Pending", "Closed"}


def process_status_sync(items: list[dict], config: dict) -> list[str]:
    """Sync status from GitHub board to Jira for mapped items.

    Only moves tickets forward through the dev portion of the workflow.
    Never touches tickets that have reached POST (bugs) or DEV COMPLETE (stories)
    — those are managed by downstream build/QE processes.
    """
    actions = []
    status_map = config.get("jira", {}).get("status_mapping", {})

    for item in items:
        jira_key = item.get("_jira_key")
        board_status = item.get("board_status")

        if not jira_key:
            continue

        # Look up status mapping by Jira issue type (Bug vs Story have different workflows)
        jira_type = item.get("suggested_jira_type", "Story")
        type_map = status_map.get(jira_type)
        if not type_map:
            type_map = status_map if not any(isinstance(v, dict) for v in status_map.values()) else {}

        # If a PR was merged for this issue, use "pr_merged" mapping (e.g., Bug -> POST)
        if item.get("has_merged_pr") and "pr_merged" in type_map:
            target_jira_status = type_map["pr_merged"]
        else:
            target_jira_status = type_map.get(board_status) or "NEW"

        if not target_jira_status:
            continue

        # Get current Jira status
        issue = jira_get_issue(jira_key, ["status", "issuetype"])
        if not issue:
            continue

        current_status = issue.get("fields", {}).get("status", {}).get("name", "")
        item["_jira_status"] = current_status
        if current_status == target_jira_status:
            continue  # Already in sync

        # Never regress tickets that are past the dev handoff point
        do_not_touch = BUG_DO_NOT_TOUCH if jira_type == "Bug" else STORY_DO_NOT_TOUCH
        if current_status in do_not_touch:
            continue

        # Find matching transition
        transitions = jira_get_transitions(jira_key)
        matching = [t for t in transitions if t["to"]["name"] == target_jira_status]

        if matching:
            ok = jira_transition(jira_key, matching[0]["id"])
            if ok:
                item["_jira_status"] = target_jira_status
                repo_short = item["repo"].split("/")[1]
                actions.append(
                    f"  {GREEN}STATUS{RESET} {jira_key}: {current_status} -> {target_jira_status} (from {repo_short}#{item['number']})"
                )
        else:
            repo_short = item["repo"].split("/")[1]
            actions.append(
                f"  {YELLOW}SKIP{RESET} {jira_key}: no transition from '{current_status}' to '{target_jira_status}'"
            )

    return actions


def process_sprint_audit(config: dict, gh_items: list[dict],
                         mappings: list[dict]) -> list[str]:
    """Audit Jira sprint issues against GitHub board data (read-only).

    For each issue in the active Jira sprint:
    1. Find the linked GitHub item via mapping.json
    2. Compare Jira status against what the GitHub board_status maps to
    3. Report mismatches, orphans, and unlinked tickets
    """
    actions = []
    jira_cfg = config.get("jira", {})
    project = jira_cfg.get("project", "MTA")
    status_map = jira_cfg.get("status_mapping", {})

    # Build lookup structures
    gh_by_url: dict[str, dict] = {item["url"]: item for item in gh_items}
    jira_key_to_gh_url: dict[str, str] = {
        m["jira_key"]: m["github_url"] for m in mappings
    }

    # Fetch current sprint issues
    jql = f"project = {project} AND sprint in openSprints()"
    fields = ["summary", "status", "labels", "issuetype"]
    sprint_issues = jira_search(jql, fields, max_results=200)

    if not sprint_issues:
        actions.append(f"  {YELLOW}No issues found in the current sprint{RESET}")
        return actions

    mismatches = []
    orphans = []
    unlinked = []
    in_sync = 0

    for issue in sprint_issues:
        key = issue["key"]
        fields_data = issue.get("fields", {})
        summary = fields_data.get("summary", "")
        jira_status = fields_data.get("status", {}).get("name", "")
        jira_type = fields_data.get("issuetype", {}).get("name", "Story")
        labels = [
            l.get("name", "") if isinstance(l, dict) else l
            for l in (fields_data.get("labels") or [])
        ]

        # Find GitHub item via mapping
        github_url = jira_key_to_gh_url.get(key, "")
        gh_item = gh_by_url.get(github_url) if github_url else None

        # Classify items with no GitHub counterpart
        if gh_item is None:
            if github_url or "github-sync" in labels:
                orphans.append((key, summary, jira_status,
                               f"Mapped but issue not on board: {github_url or 'label only'}"))
            else:
                unlinked.append((key, summary, jira_status))
            continue

        # Status comparison
        board_status = gh_item.get("board_status")
        type_map = status_map.get(jira_type, {})

        if gh_item.get("has_merged_pr") and "pr_merged" in type_map:
            expected_jira_status = type_map["pr_merged"]
        else:
            expected_jira_status = type_map.get(board_status) or "NEW"

        if jira_status != expected_jira_status:
            repo_short = gh_item["repo"].split("/")[1]
            gh_ref = f"{repo_short}#{gh_item['number']}"
            mismatches.append((key, summary, jira_status, expected_jira_status,
                              board_status, gh_ref))
        else:
            in_sync += 1

    # Format output
    if mismatches:
        actions.append(f"  {RED}STATUS MISMATCHES ({len(mismatches)}):{RESET}")
        for key, summary, current, expected, board_st, gh_ref in mismatches:
            actions.append(
                f"    {RED}MISMATCH{RESET} {key}: Jira={current}, expected={expected} "
                f"(GH {gh_ref} board=\"{board_st}\")"
            )

    if orphans:
        actions.append(f"  {YELLOW}ORPHANED TICKETS ({len(orphans)}):{RESET}")
        for key, summary, status, reason in orphans:
            actions.append(
                f"    {YELLOW}ORPHAN{RESET} {key} ({status}): {reason}"
            )

    if unlinked:
        actions.append(f"  {BLUE}UNLINKED TICKETS ({len(unlinked)}):{RESET}")
        for key, summary, status in unlinked:
            actions.append(
                f"    {BLUE}INFO{RESET} {key} ({status}): {summary[:70]}"
            )

    if not mismatches and not orphans:
        actions.append(f"  {GREEN}All sprint tickets consistent with GitHub board{RESET}")

    actions.append(
        f"  Summary: {in_sync} in-sync, {len(mismatches)} mismatches, "
        f"{len(orphans)} orphans, {len(unlinked)} unlinked"
    )

    return actions


# --- Main ---


def main():
    # Load config
    if not CONFIG_FILE.exists():
        print(f"{RED}ERROR:{RESET} Config file not found: {CONFIG_FILE}")
        print(f"  Copy config.json.example to config.json and edit it.")
        sys.exit(1)

    config = load_json(CONFIG_FILE)

    if APPROVE is not None and DRY_RUN:
        print(f"{RED}ERROR:{RESET} --approve and --dry-run are mutually exclusive.")
        print(f"  Run --dry-run first to preview, then --approve to execute.")
        sys.exit(1)

    # Set module-level Jira URL from config
    global JIRA_BASE, JIRA_API, JIRA_AGILE_API
    JIRA_BASE = config["jira"]["base_url"]
    JIRA_API = f"{JIRA_BASE}/rest/api/3"
    JIRA_AGILE_API = f"{JIRA_BASE}/rest/agile/1.0"

    # Load data
    if not GH_DATA_FILE.exists():
        print(f"{RED}ERROR:{RESET} GitHub data not found. Run first:")
        print(f"  python3 scripts/fetch-github-project-issues.py")
        sys.exit(1)

    gh_data = load_json(GH_DATA_FILE)
    mapping_data = load_json(MAPPING_FILE)

    mappings = mapping_data.get("mappings", [])
    items = gh_data.get("items", [])

    if DRY_RUN:
        print(f"{YELLOW}=== DRY RUN MODE (no changes will be made) ==={RESET}\n")

    print(f"{BOLD}=== GITHUB-TO-JIRA SYNC ==={RESET}")
    print(f"GitHub items: {len(items)} | Source: {gh_data.get('source', '?')}")
    print(f"Fetched at: {gh_data.get('fetched_at', '?')}")
    print(f"Existing mappings: {len(mappings)}")
    print()

    # Load credentials
    global _jira_creds, _sync_config, _sheets_ws, _sheets_rows
    _jira_creds = load_env_vars()
    _sync_config = config

    # Load Google Sheets (optional)
    sheets_creds = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    sheet_id = os.environ.get("GOOGLE_SHEET_ID", "")
    if sheets_creds and sheet_id:
        _sheets_ws = google_sheets.load_sheet(sheet_id, sheets_creds)
        if _sheets_ws:
            google_sheets.ensure_header(_sheets_ws)
            _sheets_rows = google_sheets.read_all_rows(_sheets_ws)
            print(f"Google Sheets: loaded {len(_sheets_rows)} existing rows")
    else:
        print(f"{YELLOW}NOTE:{RESET} Google Sheets not configured (GOOGLE_SERVICE_ACCOUNT_JSON / GOOGLE_SHEET_ID)")

    # Categorize
    print(f"{BLUE}Categorizing items...{RESET}")
    categories = categorize_items(items, mappings, config)

    print(f"  Linked (Jira key in GH description): {len(categories['linked'])}")
    print(f"  Already mapped: {len(categories['mapped'])}")
    print(f"  Found via Jira search: {len(categories['jira_match'])}")
    print(f"  New (no Jira ticket): {len(categories['new'])}")
    print()

    all_actions = []

    # Process linked items (assign engineer)
    if categories["linked"]:
        print(f"{BOLD}--- Processing Linked Items ---{RESET}")
        actions = process_linked_items(
            categories["linked"], config, mappings, DRY_RUN
        )
        all_actions.extend(actions)
        for a in actions:
            print(a)
        print()

    # Process status sync for mapped items
    mapped_and_matched = categories["mapped"] + categories["jira_match"]
    if mapped_and_matched:
        print(f"{BOLD}--- Status Sync (Mapped Items) ---{RESET}")
        actions = process_status_sync(mapped_and_matched, config)
        if actions:
            all_actions.extend(actions)
            for a in actions:
                print(a)
        else:
            print(f"  {GREEN}All statuses in sync{RESET}")
        print()

    # Update Google Sheet rows for all tracked items
    if _sheets_ws is not None and not DRY_RUN:
        engineers = config.get("engineers", {})
        all_tracked = categories["linked"] + categories["mapped"] + categories["jira_match"]
        updated_count = 0
        for item in all_tracked:
            repo_short = item["repo"].split("/")[1]
            github_id = f"{repo_short}#{item['number']}"
            board_status = item.get("board_status", "")
            jira_status = item.get("_jira_status", "")
            eng_login = item["assignees"][0] if item.get("assignees") else None
            eng_name = engineers.get(eng_login, {}).get("name", eng_login or "")
            update_fields = {
                "engineer": eng_name,
                "story_points": resolve_story_points(item, config) or "",
                "priority": resolve_priority(item, config) or "",
                "fix_version": resolve_fix_version(item, config) or "",
                "github_size": item.get("size") or "",
                "github_priority": item.get("priority") or "",
                "github_milestone": item.get("milestone") or "",
            }
            for idx, row in enumerate(_sheets_rows):
                if row.get("github_issue_id") == github_id:
                    # row_index is idx+2 (1-based, header is row 1)
                    google_sheets.update_pair(_sheets_ws, idx + 2, board_status, jira_status,
                                              fields=update_fields)
                    updated_count += 1
                    break
        if updated_count:
            print(f"  Google Sheets: updated {updated_count} existing rows")

    # Sprint audit (reverse check: Jira sprint -> GitHub)
    print(f"{BOLD}--- Sprint Audit (Jira -> GitHub) ---{RESET}")
    audit_actions = process_sprint_audit(config, items, mappings)
    all_actions.extend(audit_actions)
    for a in audit_actions:
        print(a)
    print()

    # Process new items (user approval required)
    created_count = 0
    skipped_count = 0
    if categories["new"]:
        actions, created_count, skipped_count = process_new_items(
            categories["new"], config, mappings, DRY_RUN, APPROVE
        )
        all_actions.extend(actions)
        for a in actions:
            print(a)
        print()

    # Save mapping
    if not DRY_RUN:
        mapping_data["mappings"] = mappings
        mapping_data["last_updated"] = datetime.now(timezone.utc).isoformat()
        save_json(MAPPING_FILE, mapping_data)

    # Summary
    jira_cfg = config.get("jira", {})
    engineers = config.get("engineers", {})

    print(f"\n{BOLD}=== SYNC SUMMARY ==={RESET}")
    print(f"  GitHub items processed: {len(items)}")
    eng = gh_data.get("engineers", {})
    for login, count in eng.items():
        name = engineers.get(login, {}).get("name", login)
        print(f"    {name} ({login}): {count}")
    print(f"  Linked (assigned engineer): {len(categories['linked'])}")
    print(f"  Mapped (status synced): {len(mapped_and_matched)}")
    print(f"  New tickets created: {created_count}")
    print(f"  Skipped (user declined): {skipped_count}")
    print(f"  Total mappings: {len(mappings)}")
    print(f"  Mapping file: {MAPPING_FILE}")

    print(f"  Jira board: {jira_cfg.get('board_id', 'n/a')}")


if __name__ == "__main__":
    main()
