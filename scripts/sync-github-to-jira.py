#!/usr/bin/env python3
"""
GitHub-to-Jira Sync for team engineers (MTA/Konveyor)

One-way sync: reads GitHub data from data/sync/github-project-issues.json
(produced by fetch-github-project-issues.py), then creates/updates Jira
tickets in the MTA project via REST API.

Workflow:
  1. Load GitHub data + config + Google Sheet
  2. Categorize items (tracked in sheet, linked Jira, new)
  3. For linked Jira items: assign engineer, record in sheet
  4. For tracked items: sync status
  5. For new items: present for user approval, create on approval

Usage:
  python3 scripts/fetch-github-project-issues.py   # Step 1: fetch GH data
  python3 scripts/sync-github-to-jira.py            # Step 2: sync to Jira
  python3 scripts/sync-github-to-jira.py --dry-run  # Preview without changes
  python3 scripts/sync-github-to-jira.py --compact  # Condensed output (for LLM agents)
  python3 scripts/sync-github-to-jira.py --approve all       # Non-interactive: approve all
  python3 scripts/sync-github-to-jira.py --approve 1,3,5     # Non-interactive: approve specific
"""

import json
import os
import re
import sys
import time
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

# Set from config in main()
JIRA_BASE = ""
JIRA_API = ""
JIRA_AGILE_API = ""

_github_pat: str = ""

DRY_RUN = "--dry-run" in sys.argv
COMPACT = "--compact" in sys.argv

APPROVE = None
if "--approve" in sys.argv:
    idx = sys.argv.index("--approve")
    if idx + 1 < len(sys.argv):
        APPROVE = sys.argv[idx + 1]
    else:
        print("ERROR: --approve requires a value: 'all', 'none', or comma-separated numbers (e.g., '1,3,5')")
        sys.exit(1)

# Module-level state (set in main)
_jira_creds: dict = {}
_sync_config: dict = {}
_sheets_ws = None       # gspread Worksheet (or None if not configured)
_sheets_rows: list = [] # cached sheet rows (list of dicts)

# ANSI colors (disabled when stdout is not a TTY or --compact is set)
_USE_COLOR = sys.stdout.isatty() and not COMPACT
GREEN = "\033[92m" if _USE_COLOR else ""
YELLOW = "\033[93m" if _USE_COLOR else ""
RED = "\033[91m" if _USE_COLOR else ""
BLUE = "\033[94m" if _USE_COLOR else ""
BOLD = "\033[1m" if _USE_COLOR else ""
RESET = "\033[0m" if _USE_COLOR else ""


# --- Jira REST API ---


def load_env_vars() -> dict:
    """Load Jira API token and JIRA_EMAIL from environment variables."""
    token = os.environ.get("JIRA_API_TOKEN", "") or os.environ.get("ATLASSIAN_OAUTH_TOKEN", "")
    if not token:
        print(f"{RED}ERROR:{RESET} JIRA_API_TOKEN not set in environment")
        print("  export JIRA_API_TOKEN=your_jira_api_token_here")
        sys.exit(1)

    email = os.environ.get("JIRA_EMAIL", "")
    if not email:
        print(f"{RED}ERROR:{RESET} JIRA_EMAIL not set in environment")
        print("  export JIRA_EMAIL=you@example.com")
        sys.exit(1)

    return {"token": token, "email": email}


def github_request(url: str) -> dict | None:
    """Make an authenticated GitHub REST API request. Returns None on 404."""
    headers = {
        "Authorization": f"bearer {_github_pat}",
        "Accept": "application/vnd.github.v3+json",
    }
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        body_text = e.read().decode() if e.fp else ""
        raise RuntimeError(f"GitHub API {e.code} GET {url}: {body_text[:300]}") from e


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

    max_retries = 3
    for attempt in range(max_retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                content = resp.read().decode()
                return json.loads(content) if content else None
        except urllib.error.HTTPError as e:
            body_text = e.read().decode() if e.fp else ""
            if e.code == 404:
                return None
            if e.code == 429 and attempt < max_retries:
                delay = 5 * (2 ** attempt)
                print(f"{YELLOW}  Rate limited (429), retrying in {delay}s (attempt {attempt + 1}/{max_retries})...{RESET}")
                time.sleep(delay)
                req = urllib.request.Request(url, data=body, headers=headers, method=method)
                continue
            raise RuntimeError(f"Jira API {e.code} {method} {path}: {body_text[:300]}") from e
        except urllib.error.URLError as e:
            if attempt < max_retries:
                delay = 5 * (2 ** attempt)
                print(f"{YELLOW}  Connection error, retrying in {delay}s (attempt {attempt + 1}/{max_retries})...{RESET}")
                time.sleep(delay)
                req = urllib.request.Request(url, data=body, headers=headers, method=method)
                continue
            raise RuntimeError(f"Jira API connection error {method} {path}: {e}") from e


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
                      fix_version: str | None = None,
                      activity_type: str | None = None,
                      qa_contact_id: str | None = None) -> dict | None:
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
    if activity_type:
        at_field = _sync_config.get("jira", {}).get("activity_type_field", "customfield_10464")
        fields[at_field] = {"value": activity_type}
    if qa_contact_id:
        qc_field = _sync_config.get("jira", {}).get("qa_contact_field", "customfield_10470")
        fields[qc_field] = {"accountId": qa_contact_id}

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


def jira_add_comment(key: str, body: str) -> bool:
    """Add a comment to a Jira issue using Atlassian Document Format."""
    try:
        jira_request(
            f"issue/{key}/comment",
            method="POST",
            data={
                "body": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "paragraph",
                            "content": [{"type": "text", "text": body}],
                        }
                    ],
                }
            },
        )
        return True
    except RuntimeError as e:
        print(f"  {YELLOW}WARN{RESET} Failed to add comment to {key}: {e}")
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
    at_field = _sync_config.get("jira", {}).get("activity_type_field", "customfield_10464")
    qc_field = _sync_config.get("jira", {}).get("qa_contact_field", "customfield_10470")
    fields_to_fetch = ["summary", "issuetype", "assignee", "priority",
                       "labels", "components", "fixVersions",
                       _sync_config.get("jira", {}).get("story_points_field", "customfield_10028"),
                       at_field, qc_field]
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

    if expected.get("activity_type"):
        actual = (f.get(at_field) or {}).get("value")
        if actual != expected["activity_type"]:
            mismatches.append(f"activity_type: expected {expected['activity_type']}, got {actual}")

    if expected.get("qa_contact_id"):
        actual = (f.get(qc_field) or {}).get("accountId")
        if actual != expected["qa_contact_id"]:
            mismatches.append(f"qa_contact: expected {expected['qa_contact_id']}, got {actual}")

    return mismatches


# --- Data Loading ---


def load_json(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text())
    return {}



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


def resolve_activity_type(item: dict, config: dict) -> str | None:
    """Infer Jira Activity Type from GitHub labels and issue type via config."""
    mapping = config.get("jira", {}).get("activity_type_mapping")
    if not mapping:
        return None
    labels = {lb.lower() for lb in (item.get("labels") or [])}
    if any("cve" in lb for lb in labels):
        return mapping.get("cve")
    if item.get("suggested_jira_type") == "Bug":
        return mapping.get("bug")
    return mapping.get("default")


def resolve_jira_sprint_name(item: dict, config: dict) -> str | None:
    """Map a GitHub sprint name to the corresponding Jira sprint name via offset."""
    gh_sprint = item.get("sprint")
    if not gh_sprint:
        return None

    jira_cfg = config.get("jira", {})
    base = jira_cfg.get("github_sprint_base")
    sprint_name_pattern = jira_cfg.get("sprint_name", "")

    if base is None or not sprint_name_pattern:
        return None

    m = re.match(r"Sprint\s+(\d+)", gh_sprint)
    if not m:
        return None
    gh_num = int(m.group(1))

    prefix_match = re.match(r"(.+\s)\d+$", sprint_name_pattern)
    if not prefix_match:
        return None
    prefix = prefix_match.group(1)

    jira_num = gh_num - base + 1
    if jira_num < 1:
        return None

    return f"{prefix}{jira_num}"


def resolve_assignee_and_qa(item: dict, engineers: dict) -> tuple[str | None, str | None, str | None]:
    """Determine Jira assignee and QA Contact based on engineer role.

    Returns (assignee_id, qa_contact_id, eng_name).
    """
    eng_login = item["assignees"][0] if item.get("assignees") else None
    eng_info = engineers.get(eng_login, {})
    eng_name = eng_info.get("name", eng_login or "unassigned")
    account_id = eng_info.get("jira_account_id")

    if not account_id:
        return None, None, eng_name

    if eng_info.get("role") == "qa" and item.get("suggested_jira_type") == "Bug":
        return None, account_id, eng_name

    return account_id, None, eng_name


_sprint_id_cache: dict[str, int | None] = {}


def lookup_sprint_id(sprint_name: str, config: dict) -> int | None:
    """Look up a Jira sprint ID by name using the Agile API. Results are cached."""
    if sprint_name in _sprint_id_cache:
        return _sprint_id_cache[sprint_name]

    board_id = config.get("jira", {}).get("board_id")
    if not board_id:
        return None

    url = f"{JIRA_AGILE_API}/board/{board_id}/sprint?state=active,future"
    result = jira_request(url)

    if result:
        for sprint in result.get("values", []):
            _sprint_id_cache[sprint.get("name", "")] = sprint.get("id")

    return _sprint_id_cache.get(sprint_name)


def jira_assign_sprint(key: str, sprint_id: int) -> bool:
    """Move a Jira issue into a sprint using the Agile API."""
    url = f"{JIRA_AGILE_API}/sprint/{sprint_id}/issue"
    try:
        jira_request(url, method="POST", data={"issues": [key]})
        return True
    except RuntimeError as e:
        print(f"{RED}ERROR:{RESET} Failed to assign sprint to {key}: {e}")
        return False


def extract_jira_sprint(item: dict, config: dict) -> str:
    """Extract the active Jira sprint name from fetched issue fields."""
    sprint_field = config.get("jira", {}).get("sprint_field", "customfield_10020")
    if "_jira_sprint" in item:
        return item["_jira_sprint"]
    jira_fields = item.get("_jira_fields", {})
    sprints = jira_fields.get(sprint_field) or []
    return sprints[-1].get("name", "") if sprints else ""


def categorize_items(items: list[dict], sheet_rows: list[dict],
                     config: dict, archived_ids: set[str] | None = None) -> dict:
    """Categorize items into: tracked, linked, new.

    Items already in the Archived tab are silently skipped.
    """
    categories = {
        "tracked": [],    # Already in Google Sheet
        "linked": [],     # Has Jira key in GH description (not yet tracked)
        "new": [],        # No Jira ticket found
    }
    _archived = archived_ids or set()

    for item in items:
        repo_short = item["repo"].split("/")[1]
        github_id = f"{repo_short}#{item['number']}"

        if github_id in _archived:
            continue

        sheet_row = google_sheets.find_by_github_id(sheet_rows, github_id)
        if sheet_row:
            item["_jira_key"] = sheet_row.get("jira_issue_id", "")
            categories["tracked"].append(item)
            continue

        if item.get("linked_jira_keys"):
            categories["linked"].append(item)
            continue

        categories["new"].append(item)

    return categories


def process_linked_items(items: list[dict], config: dict,
                         sheet_rows: list[dict], dry_run: bool) -> list[str]:
    """Process items with Jira links in GH description - assign engineer + sprint."""
    actions = []
    engineers = config.get("engineers", {})
    jira_cfg = config.get("jira", {})
    sp_field = jira_cfg.get("story_points_field", "customfield_10028")
    at_field = jira_cfg.get("activity_type_field", "customfield_10464")

    for item in items:
        for jira_key in item["linked_jira_keys"]:
            # Get current issue state
            qc_field_name = jira_cfg.get("qa_contact_field", "customfield_10470")
            issue = jira_get_issue(jira_key, ["summary", "status", "assignee", "customfield_10020", sp_field, "priority", "fixVersions", at_field, qc_field_name])
            if not issue:
                actions.append(f"  {YELLOW}SKIP{RESET} {jira_key} (not found in Jira)")
                continue

            issue_fields = issue.get("fields", {})
            current_assignee = issue_fields.get("assignee")
            current_assignee_id = current_assignee.get("accountId") if current_assignee else None

            sprint_field = jira_cfg.get("sprint_field", "customfield_10020")
            jira_sprints = issue_fields.get(sprint_field) or []
            jira_sprint_name = jira_sprints[-1].get("name", "") if jira_sprints else ""
            item["_jira_sprint"] = jira_sprint_name

            # Determine the engineer to assign (or set as QA Contact)
            target_assignee_id, target_qa_id, engineer_name = resolve_assignee_and_qa(item, engineers)
            qc_field = jira_cfg.get("qa_contact_field", "customfield_10470")

            changes = []

            # Assign engineer if not already assigned to them
            if target_assignee_id and current_assignee_id != target_assignee_id:
                if not dry_run:
                    ok = jira_edit_issue(jira_key, {"assignee": {"accountId": target_assignee_id}})
                    if ok:
                        changes.append(f"assigned to {engineer_name}")
                else:
                    changes.append(f"would assign to {engineer_name}")

            # Set QA Contact if this is a QA engineer on a Bug
            if target_qa_id:
                current_qa = (issue_fields.get(qc_field) or {}).get("accountId")
                if current_qa != target_qa_id:
                    if not dry_run:
                        ok = jira_edit_issue(jira_key, {qc_field: {"accountId": target_qa_id}})
                        if ok:
                            changes.append(f"QA Contact set to {engineer_name}")
                    else:
                        changes.append(f"would set QA Contact to {engineer_name}")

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

            # Set activity type if not already set
            activity_type = resolve_activity_type(item, config)
            current_activity = (issue_fields.get(at_field) or {}).get("value")
            if activity_type and not current_activity:
                if not dry_run:
                    ok = jira_edit_issue(jira_key, {at_field: {"value": activity_type}})
                    if ok:
                        changes.append(f"activity type set to {activity_type}")
                else:
                    changes.append(f"would set activity type to {activity_type}")

            # Assign sprint if GitHub has one, Jira ticket has none, and engineer is sprint-eligible
            eng_login_sprint = item["assignees"][0] if item.get("assignees") else None
            sprint_eligible = engineers.get(eng_login_sprint, {}).get("sprint_eligible", False)
            target_sprint_name = resolve_jira_sprint_name(item, config)
            if target_sprint_name and not jira_sprint_name and sprint_eligible:
                if not dry_run:
                    sprint_id = lookup_sprint_id(target_sprint_name, config)
                    if sprint_id:
                        ok = jira_assign_sprint(jira_key, sprint_id)
                        if ok:
                            jira_sprint_name = target_sprint_name
                            changes.append(f"sprint set to {target_sprint_name}")
                    else:
                        changes.append(f"sprint '{target_sprint_name}' not found on board")
                else:
                    changes.append(f"would set sprint to {target_sprint_name}")

            # Record pair in Google Sheet
            if not dry_run:
                repo_short_link = item["repo"].split("/")[1]
                github_id = f"{repo_short_link}#{item['number']}"
                board_status = item.get("board_status", "")
                jira_status = issue_fields.get("status", {}).get("name", "")
                if not google_sheets.find_by_github_id(sheet_rows, github_id):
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
                            "github_sprint": item.get("sprint") or "",
                            "jira_sprint": jira_sprint_name,
                        },
                    )
                    sheet_rows.append({"github_issue_id": github_id, "jira_issue_id": jira_key})

            status = issue_fields.get("status", {}).get("name", "?")
            item["_jira_status"] = status
            change_str = " | ".join(changes) if changes else "no changes needed"
            repo_short = item["repo"].split("/")[1]
            actions.append(
                f"  {GREEN}LINKED{RESET} {jira_key} ({status}) <- {repo_short}#{item['number']} | {change_str}"
            )

            if changes and not dry_run:
                comment = f"GitHub Sync: {', '.join(changes)} (from {repo_short}#{item['number']})"
                jira_add_comment(jira_key, comment)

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
                      sheet_rows: list[dict], dry_run: bool,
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
        assignee_id, qa_contact_id, eng_name = resolve_assignee_and_qa(item, engineers)
        eng_login = item["assignees"][0] if item.get("assignees") else None
        if qa_contact_id:
            jira_assignee_display = "unassigned"
            jira_qa_display = eng_name
        elif assignee_id:
            jira_assignee_display = eng_name
            jira_qa_display = None
        else:
            jira_assignee_display = "unassigned"
            jira_qa_display = None

        # GitHub labels (all, unfiltered)
        gh_labels = item.get("labels", [])
        gh_label_str = ", ".join(gh_labels) if gh_labels else "none"

        # Jira labels (what actually gets set on the ticket)
        jira_label_str = "github-sync, konveyor"

        # Resolve the Jira status the new ticket will get
        jira_type = item["suggested_jira_type"]
        board_status = item.get("board_status", "")
        type_map = status_map.get(jira_type, {})
        target_jira_status = type_map.get(board_status) or "New"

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

        # Resolve sprint
        gh_sprint = item.get("sprint", "")
        target_sprint = resolve_jira_sprint_name(item, config)
        sprint_str = f"{gh_sprint} -> {target_sprint}" if gh_sprint and target_sprint else (gh_sprint or "n/a")

        if COMPACT:
            qa_tag = f" QA:{jira_qa_display}" if jira_qa_display else ""
            pts_tag = f" {points}pts" if points else ""
            print(f"  {i}. {repo_short}#{item['number']} {jira_type} {jira_assignee_display}{qa_tag} [{board_status or '?'}]->{target_jira_status}{pts_tag}")
        else:
            print(f"  {BOLD}{i}.{RESET} [{repo_short}#{item['number']}] {item['title'][:65]}")
            print(f"     {item['url']}")
            print(f"     GH:   Engineer: {eng_name} ({eng_login or '?'}) | Board: {board_status or 'n/a'} | Labels: {gh_label_str}")
            qa_suffix = f" | QA Contact: {jira_qa_display}" if jira_qa_display else ""
            print(f"     Jira: {jira_type} | Status: {target_jira_status} | Assignee: {jira_assignee_display}{qa_suffix} | Priority: {priority_str} | Size: {size_str}")
            print(f"           Labels: {jira_label_str} | Components: {components_str} | fixVersion: {milestone_str} | Sprint: {sprint_str}")
            print()

        rows.append({
            "i": i, "issue": f"[{repo_short}#{item['number']}]({item['url']})",
            "title": item["title"],
            "eng": f"{eng_name} ({eng_login or '?'})", "board": board_status or "n/a",
            "gh_labels": gh_label_str, "jira_type": jira_type,
            "jira_status": target_jira_status, "jira_assignee": jira_assignee_display,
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
        print("Enter numbers to approve (e.g., '1,3,5'), 'all', or 'none': ", end="")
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
        assignee_id, qa_contact_id, eng_name = resolve_assignee_and_qa(item, engineers)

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
        activity_type = resolve_activity_type(item, config)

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
                activity_type=activity_type,
                qa_contact_id=qa_contact_id,
            )

            if result and "key" in result:
                jira_key = result["key"]
                item["_created_jira_key"] = jira_key
                created += 1

                # Add GitHub issue link to the Jira ticket
                link_title = f"GitHub: {repo_short}#{item['number']}"
                jira_add_remote_link(jira_key, item["url"], link_title)

                # Assign sprint if GitHub has one and engineer is sprint-eligible
                eng_login_s = item["assignees"][0] if item.get("assignees") else None
                sprint_elig = engineers.get(eng_login_s, {}).get("sprint_eligible", False)
                target_sprint_name = resolve_jira_sprint_name(item, config)
                assigned_sprint = ""
                if target_sprint_name and sprint_elig:
                    sprint_id = lookup_sprint_id(target_sprint_name, config)
                    if sprint_id:
                        ok = jira_assign_sprint(jira_key, sprint_id)
                        if ok:
                            assigned_sprint = target_sprint_name
                            actions.append(
                                f"  {GREEN}SPRINT{RESET} {jira_key}: assigned to {target_sprint_name}"
                            )
                    else:
                        actions.append(
                            f"  {YELLOW}SPRINT{RESET} {jira_key}: sprint '{target_sprint_name}' not found on board"
                        )

                # Record pair in Google Sheet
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
                        "github_sprint": item.get("sprint") or "",
                        "jira_sprint": assigned_sprint,
                    },
                )
                sheet_rows.append({"github_issue_id": github_id, "jira_issue_id": jira_key})

                actions.append(
                    f"  {GREEN}CREATED{RESET} {jira_key} <- {repo_short}#{item['number']} ({item['suggested_jira_type']}, {eng_name})"
                )

                jira_add_comment(jira_key, f"GitHub Sync: ticket created from {repo_short}#{item['number']}")

                # Verify the created ticket
                expected = {
                    "assignee_id": assignee_id,
                    "qa_contact_id": qa_contact_id,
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


def process_epic_linking(items: list[dict], config: dict, dry_run: bool) -> list[str]:
    """Link child issues to their parent Epic in Jira via the Epic Link field."""
    actions = []
    epic_link_field = config.get("jira", {}).get("epic_link_field")
    if not epic_link_field:
        return actions

    github_id_to_jira = {}
    for item in items:
        repo_short = item["repo"].split("/")[1]
        gid = f"{repo_short}#{item['number']}"
        jira_key = item.get("_jira_key") or item.get("_created_jira_key")
        if not jira_key:
            for k in item.get("linked_jira_keys", []):
                jira_key = k
                break
        if jira_key:
            github_id_to_jira[gid] = jira_key

    for item in items:
        parent_id = item.get("parent_issue_id")
        if not parent_id:
            continue

        parent_jira_key = github_id_to_jira.get(parent_id)
        if not parent_jira_key:
            continue

        child_jira_key = item.get("_jira_key") or item.get("_created_jira_key")
        if not child_jira_key:
            continue

        if item.get("suggested_jira_type") == "Epic":
            continue

        repo_short = item["repo"].split("/")[1]

        if dry_run:
            actions.append(
                f"  {YELLOW}WOULD LINK{RESET} {child_jira_key} -> {parent_jira_key} ({repo_short}#{item['number']} is child of {parent_id})"
            )
            continue

        parent_issue = jira_get_issue(parent_jira_key, ["issuetype"])
        if not parent_issue:
            continue
        parent_type = parent_issue.get("fields", {}).get("issuetype", {}).get("name", "")
        if parent_type != "Epic":
            actions.append(
                f"  {YELLOW}SKIP{RESET} {child_jira_key}: parent {parent_jira_key} is {parent_type}, not Epic ({parent_id})"
            )
            continue

        issue = jira_get_issue(child_jira_key, [epic_link_field])
        if not issue:
            continue
        current_epic = issue.get("fields", {}).get(epic_link_field)
        if current_epic:
            continue

        ok = jira_edit_issue(child_jira_key, {epic_link_field: parent_jira_key})
        if ok:
            actions.append(
                f"  {GREEN}LINKED{RESET} {child_jira_key} -> {parent_jira_key} ({repo_short}#{item['number']} is child of {parent_id})"
            )
            jira_add_comment(child_jira_key, f"GitHub Sync: linked as child of {parent_jira_key} (from {parent_id})")

    return actions


# Statuses managed by downstream processes (builds, QE) — never overwrite these
BUG_DO_NOT_TOUCH = {"POST", "MODIFIED", "ON_QA", "Verified", "Release Pending", "Closed"}
STORY_DO_NOT_TOUCH = {"Dev Complete", "Testing", "Release Pending", "Closed"}
EPIC_DO_NOT_TOUCH = {"Closed"}


def process_status_sync(items: list[dict], config: dict) -> list[str]:
    """Sync status from GitHub board to Jira for mapped items.

    Only moves tickets forward through the dev portion of the workflow.
    Never touches tickets that have reached POST (bugs) or DEV COMPLETE (stories)
    — those are managed by downstream build/QE processes.
    """
    actions = []
    status_map = config.get("jira", {}).get("status_mapping", {})

    sp_field = config.get("jira", {}).get("story_points_field", "customfield_10028")
    sprint_field = config.get("jira", {}).get("sprint_field", "customfield_10020")
    at_field = config.get("jira", {}).get("activity_type_field", "customfield_10464")
    qc_field = config.get("jira", {}).get("qa_contact_field", "customfield_10470")

    for item in items:
        jira_key = item.get("_jira_key")
        board_status = item.get("board_status")

        if not jira_key:
            continue

        # Always fetch current Jira state so the sheet stays up to date
        issue = jira_get_issue(jira_key, [
            "status", "issuetype", "assignee", "priority",
            "labels", "components", "fixVersions", sp_field, sprint_field,
            at_field, qc_field,
        ])
        if not issue:
            continue

        item["_jira_fields"] = issue.get("fields", {})
        current_status = item["_jira_fields"].get("status", {}).get("name", "")
        item["_jira_status"] = current_status

        # Update issue type if it changed (e.g., Story -> Epic when sub-issues added)
        jira_type = item.get("suggested_jira_type", "Story")
        actual_type = item["_jira_fields"].get("issuetype", {}).get("name", "")
        if actual_type and actual_type != jira_type and not DRY_RUN:
            repo_short = item["repo"].split("/")[1]
            try:
                jira_request(f"issue/{jira_key}", method="PUT",
                             data={"fields": {"issuetype": {"name": jira_type}}})
                actions.append(
                    f"  {GREEN}TYPE{RESET} {jira_key}: {actual_type} -> {jira_type} ({repo_short}#{item['number']})"
                )
            except RuntimeError:
                actions.append(
                    f"  {YELLOW}WARN{RESET} {jira_key}: cannot retype {actual_type} -> {jira_type} ({repo_short}#{item['number']})"
                )
                jira_type = actual_type
        elif actual_type and actual_type != jira_type and DRY_RUN:
            repo_short = item["repo"].split("/")[1]
            actions.append(
                f"  {YELLOW}WOULD RETYPE{RESET} {jira_key}: {actual_type} -> {jira_type} ({repo_short}#{item['number']})"
            )

        # Look up status mapping by Jira issue type (Bug vs Story have different workflows)
        type_map = status_map.get(jira_type)
        if not type_map:
            type_map = status_map if not any(isinstance(v, dict) for v in status_map.values()) else {}

        # GitHub issue closed -> close the Jira ticket regardless of board status
        if item.get("state") == "CLOSED":
            target_jira_status = "Closed"
        # If a PR was merged for this issue, use "pr_merged" mapping (e.g., Bug -> POST)
        elif item.get("has_merged_pr") and "pr_merged" in type_map:
            target_jira_status = type_map["pr_merged"]
        else:
            target_jira_status = type_map.get(board_status)

        if not target_jira_status:
            continue

        if current_status == target_jira_status:
            continue  # Already in sync

        # Never regress tickets that are past the dev handoff point
        if jira_type == "Bug":
            do_not_touch = BUG_DO_NOT_TOUCH
        elif jira_type == "Epic":
            do_not_touch = EPIC_DO_NOT_TOUCH
        else:
            do_not_touch = STORY_DO_NOT_TOUCH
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
                if not DRY_RUN:
                    jira_add_comment(
                        jira_key,
                        f"GitHub Sync: status changed from {current_status} to {target_jira_status}"
                        f" (from {repo_short}#{item['number']} board status: {board_status})",
                    )
        else:
            repo_short = item["repo"].split("/")[1]
            actions.append(
                f"  {YELLOW}SKIP{RESET} {jira_key}: no transition from '{current_status}' to '{target_jira_status}'"
            )

    return actions


def process_orphan_closure(
    gh_items: list[dict],
    sheet_rows: list[dict],
    config: dict,
    dry_run: bool,
) -> list[str]:
    """Close Jira tickets for GitHub issues that are closed and off the board."""
    actions = []

    board_ids: set[str] = set()
    for item in gh_items:
        repo_short = item["repo"].split("/")[1]
        board_ids.add(f"{repo_short}#{item['number']}")

    repos = config.get("github", {}).get("repos", [])
    short_to_full: dict[str, str] = {}
    for r in repos:
        short_to_full[r.split("/")[1]] = r

    orphans = []
    for row in sheet_rows:
        gid = row.get("github_issue_id", "")
        jira_key = row.get("jira_issue_id", "")
        if gid and jira_key and gid not in board_ids:
            orphans.append(row)

    if not orphans:
        return actions

    closed_count = 0
    for row in orphans:
        gid = row["github_issue_id"]
        jira_key = row["jira_issue_id"]
        parts = gid.split("#")
        if len(parts) != 2:
            continue
        repo_short, number = parts[0], parts[1]
        full_repo = short_to_full.get(repo_short)
        if not full_repo:
            continue

        gh_issue = github_request(f"https://api.github.com/repos/{full_repo}/issues/{number}")
        if not gh_issue or gh_issue.get("state") != "closed":
            continue

        issue = jira_get_issue(jira_key, ["status", "issuetype"])
        if not issue:
            continue
        current_status = issue.get("fields", {}).get("status", {}).get("name", "")

        if current_status == "Closed":
            if not dry_run:
                for idx, sr in enumerate(sheet_rows):
                    if sr.get("github_issue_id") == gid:
                        google_sheets.update_pair(_sheets_ws, idx + 2, "closed", "Closed")
                        break
            actions.append(
                f"  {GREEN}ALREADY{RESET} {jira_key}: already Closed ({gid})"
            )
            closed_count += 1
            continue

        transitions = jira_get_transitions(jira_key)
        matching = [t for t in transitions if t["to"]["name"] == "Closed"]
        if not matching:
            actions.append(
                f"  {YELLOW}SKIP{RESET} {jira_key}: no transition to Closed from '{current_status}' ({gid})"
            )
            continue

        if dry_run:
            actions.append(
                f"  {GREEN}WOULD CLOSE{RESET} {jira_key}: {current_status} -> Closed ({gid})"
            )
        else:
            ok = jira_transition(jira_key, matching[0]["id"])
            if ok:
                for idx, sr in enumerate(sheet_rows):
                    if sr.get("github_issue_id") == gid:
                        google_sheets.update_pair(_sheets_ws, idx + 2, "closed", "Closed")
                        break
                actions.append(
                    f"  {GREEN}CLOSED{RESET} {jira_key}: {current_status} -> Closed ({gid})"
                )
                jira_add_comment(jira_key, f"GitHub Sync: closed — GitHub issue {gid} is closed and off the board")
        closed_count += 1

    actions.append(f"  Orphan closure: {closed_count} closed, {len(orphans) - closed_count} skipped")
    return actions


def process_duplicate_cleanup(
    sheet_rows: list[dict],
    dry_run: bool,
) -> tuple[list[str], int]:
    """Remove tracked rows whose Jira ticket was closed as Duplicate.

    Uses a single JQL query to batch-check all closed tickets.
    Returns (action_lines, removed_count).
    """
    actions = []

    closed_map: dict[str, tuple[int, str]] = {}
    for idx, row in enumerate(sheet_rows):
        jira_key = row.get("jira_issue_id", "")
        gid = row.get("github_issue_id", "")
        if jira_key and row.get("jira_issue_status", "") == "Closed":
            closed_map[jira_key] = (idx, gid)

    if not closed_map:
        return actions, 0

    keys_csv = ", ".join(closed_map.keys())
    duplicates = jira_search(
        f"key in ({keys_csv}) AND resolution = Duplicate",
        ["resolution"],
        max_results=len(closed_map),
    )

    dup_keys = {issue["key"] for issue in duplicates}
    if not dup_keys:
        return actions, 0

    row_indices_to_delete = []
    gids_to_remove = set()
    for jira_key in sorted(dup_keys):
        idx, gid = closed_map[jira_key]
        sheet_row_index = idx + 2  # +1 for header, +1 for 0-based to 1-based
        row_indices_to_delete.append(sheet_row_index)
        gids_to_remove.add(gid)
        actions.append(
            f"  {GREEN}REMOVED{RESET} {jira_key}: closed duplicate ({gid})"
        )

    if not dry_run:
        google_sheets.delete_rows(_sheets_ws, row_indices_to_delete)
        sheet_rows[:] = [r for r in sheet_rows if r.get("github_issue_id", "") not in gids_to_remove]

    removed = len(dup_keys)
    actions.append(f"  Duplicate cleanup: {removed} removed")
    return actions, removed


def process_archive_closed(
    sheet_rows: list[dict],
    config: dict,
    dry_run: bool,
) -> tuple[list[str], int]:
    """Move closed rows from the main sheet to an 'Archived' tab.

    Returns (action_lines, archived_count).
    """
    actions = []

    closed_rows = []
    for idx, row in enumerate(sheet_rows):
        if row.get("jira_issue_status", "") == "Closed":
            closed_rows.append((idx + 2, row))  # +2: header + 0-based to 1-based

    if not closed_rows:
        return actions, 0

    row_indices = [r[0] for r in closed_rows]
    row_data = [r[1] for r in closed_rows]

    for row in row_data:
        jira_key = row.get("jira_issue_id", "")
        gid = row.get("github_issue_id", "")
        actions.append(f"  {GREEN}ARCHIVED{RESET} {jira_key} ({gid})")

    if not dry_run:
        github_org = config.get("github", {}).get("org", "")
        archived = google_sheets.archive_rows(
            _sheets_ws, row_indices, row_data, github_org, JIRA_BASE,
        )
        if archived:
            gids = {r.get("github_issue_id") for r in row_data}
            sheet_rows[:] = [r for r in sheet_rows if r.get("github_issue_id", "") not in gids]

    count = len(closed_rows)
    actions.append(f"  Archive: {count} closed issues moved to Archived tab")
    return actions, count


def audit_tracked_fields(items: list[dict], config: dict,
                         dry_run: bool = False) -> tuple[list[str], int, int, int]:
    """Audit Jira fields on tracked items and auto-correct drift.

    Returns (action_lines, items_with_drift, total_mismatches, fixed_count).
    """
    actions = []
    engineers = config.get("engineers", {})
    jira_cfg = config.get("jira", {})
    sp_field = jira_cfg.get("story_points_field", "customfield_10028")
    at_field = jira_cfg.get("activity_type_field", "customfield_10464")
    qc_field = jira_cfg.get("qa_contact_field", "customfield_10470")
    expected_labels = {"github-sync", "konveyor"}
    expected_components = set(jira_cfg.get("components", []))
    drift_items = 0
    total_mismatches = 0
    fixed_count = 0

    account_id_to_name = {}
    for info in engineers.values():
        if "jira_account_id" in info:
            account_id_to_name[info["jira_account_id"]] = info.get("name", info["jira_account_id"])

    for item in items:
        jira_key = item.get("_jira_key")
        if not jira_key:
            continue

        jira_fields = item.get("_jira_fields")
        if jira_fields is None:
            issue = jira_get_issue(jira_key, [
                "assignee", "priority", "labels", "components", "fixVersions", sp_field, at_field, qc_field,
            ])
            if not issue:
                continue
            jira_fields = issue.get("fields", {})

        mismatches = []
        fix_fields: dict = {}

        expected_assignee, expected_qa, eng_name = resolve_assignee_and_qa(item, engineers)
        if expected_assignee:
            actual_assignee = (jira_fields.get("assignee") or {}).get("accountId")
            if actual_assignee != expected_assignee:
                actual_name = account_id_to_name.get(actual_assignee, "unassigned")
                mismatches.append(f"assignee: expected {eng_name}, got {actual_name}")
                fix_fields["assignee"] = {"accountId": expected_assignee}
        if expected_qa:
            actual_qa = (jira_fields.get(qc_field) or {}).get("accountId")
            if actual_qa != expected_qa:
                actual_name = account_id_to_name.get(actual_qa, "None")
                mismatches.append(f"qa_contact: expected {eng_name}, got {actual_name}")
                fix_fields[qc_field] = {"accountId": expected_qa}

        expected_priority = resolve_priority(item, config)
        if expected_priority:
            actual_priority = (jira_fields.get("priority") or {}).get("name")
            if actual_priority != expected_priority:
                mismatches.append(f"priority: expected {expected_priority}, got {actual_priority}")
                fix_fields["priority"] = {"name": expected_priority}

        expected_sp = resolve_story_points(item, config)
        if expected_sp is not None:
            actual_sp = jira_fields.get(sp_field)
            if actual_sp is not None:
                actual_sp = int(actual_sp)
            if actual_sp != expected_sp:
                mismatches.append(f"story_points: expected {expected_sp}, got {actual_sp}")
                fix_fields[sp_field] = expected_sp

        expected_fv = resolve_fix_version(item, config)
        if expected_fv:
            actual_versions = [v.get("name") for v in (jira_fields.get("fixVersions") or [])]
            if expected_fv not in actual_versions:
                mismatches.append(f"fixVersion: expected {expected_fv}, got {actual_versions}")
                fix_fields["fixVersions"] = [{"name": expected_fv}]

        actual_labels = {
            lb.get("name", "") if isinstance(lb, dict) else lb
            for lb in (jira_fields.get("labels") or [])
        }
        if not expected_labels.issubset(actual_labels):
            missing = expected_labels - actual_labels
            mismatches.append(f"labels: missing {missing}")
            fix_fields["labels"] = sorted(actual_labels | expected_labels)

        actual_components = {c.get("name") for c in (jira_fields.get("components") or [])}
        if expected_components and not expected_components.issubset(actual_components):
            missing = expected_components - actual_components
            mismatches.append(f"components: missing {missing}")
            fix_fields["components"] = [{"name": c} for c in sorted(actual_components | expected_components)]

        expected_at = resolve_activity_type(item, config)
        if expected_at:
            actual_at = (jira_fields.get(at_field) or {}).get("value")
            if actual_at != expected_at:
                mismatches.append(f"activity_type: expected {expected_at}, got {actual_at}")
                fix_fields[at_field] = {"value": expected_at}

        if mismatches:
            drift_items += 1
            total_mismatches += len(mismatches)

            if dry_run:
                for m in mismatches:
                    actions.append(f"  {YELLOW}DRIFT{RESET} {jira_key}: {m}")
            elif jira_edit_issue(jira_key, fix_fields):
                fixed_count += 1
                fixed_fields = ", ".join(m.split(":")[0] for m in mismatches)
                jira_add_comment(jira_key, f"GitHub Sync: corrected {fixed_fields} (drift fix)")
                for m in mismatches:
                    actions.append(f"  {GREEN}FIXED{RESET} {jira_key}: {m}")
            else:
                for m in mismatches:
                    actions.append(f"  {RED}FAILED{RESET} {jira_key}: {m}")

    in_sync = len([i for i in items if i.get("_jira_key")]) - drift_items
    if dry_run:
        summary = f"  Field audit: {in_sync} in-sync, {drift_items} with drift"
    else:
        summary = f"  Field audit: {in_sync} in-sync, {fixed_count} fixed"
        if drift_items - fixed_count > 0:
            summary += f", {drift_items - fixed_count} failed"
    if total_mismatches:
        summary += f" ({total_mismatches} fields)"
    actions.append(summary)
    return actions, drift_items, total_mismatches, fixed_count


def process_sprint_audit(config: dict, gh_items: list[dict],
                         sheet_rows: list[dict]) -> list[str]:
    """Audit Jira sprint issues against GitHub board data (read-only).

    For each issue in the active Jira sprint:
    1. Find the linked GitHub item via Google Sheet
    2. Compare Jira status against what the GitHub board_status maps to
    3. Report mismatches, orphans, and unlinked tickets
    """
    actions = []
    jira_cfg = config.get("jira", {})
    project = jira_cfg.get("project", "MTA")
    status_map = jira_cfg.get("status_mapping", {})

    # Build lookup structures
    gh_by_id: dict[str, dict] = {}
    for item in gh_items:
        repo_short = item["repo"].split("/")[1]
        gh_by_id[f"{repo_short}#{item['number']}"] = item
    jira_key_to_gh_id: dict[str, str] = {
        row.get("jira_issue_id", ""): row.get("github_issue_id", "")
        for row in sheet_rows
        if row.get("jira_issue_id")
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
            lb.get("name", "") if isinstance(lb, dict) else lb
            for lb in (fields_data.get("labels") or [])
        ]

        # Find GitHub item via sheet
        github_id = jira_key_to_gh_id.get(key, "")
        gh_item = gh_by_id.get(github_id) if github_id else None

        # Classify items with no GitHub counterpart
        if gh_item is None:
            if github_id or "github-sync" in labels:
                orphans.append((key, summary, jira_status,
                               f"Tracked but issue not on board: {github_id or 'label only'}"))
            else:
                unlinked.append((key, summary, jira_status))
            continue

        # Status comparison
        board_status = gh_item.get("board_status")
        type_map = status_map.get(jira_type, {})

        if gh_item.get("has_merged_pr") and "pr_merged" in type_map:
            expected_jira_status = type_map["pr_merged"]
        else:
            expected_jira_status = type_map.get(board_status) or "New"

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

_COMPACT_KEYWORDS = ("CREATED", "STATUS", "FIXED", "CLOSED", "LINKED", "SPRINT",
                     "REMOVED", "ARCHIVED", "FAILED", "ERROR", "MISMATCH",
                     "ORPHAN", "WOULD", "DRIFT", "EPIC")


def _filter_actions(actions: list[str]) -> list[str]:
    if not COMPACT:
        return actions
    return [a for a in actions if any(kw in a for kw in _COMPACT_KEYWORDS)]


def main():
    # Load config
    if not CONFIG_FILE.exists():
        print(f"{RED}ERROR:{RESET} Config file not found: {CONFIG_FILE}")
        print("  Copy config.json.example to config.json and edit it.")
        sys.exit(1)

    config = load_json(CONFIG_FILE)

    if APPROVE is not None and DRY_RUN:
        print(f"{RED}ERROR:{RESET} --approve and --dry-run are mutually exclusive.")
        print("  Run --dry-run first to preview, then --approve to execute.")
        sys.exit(1)

    # Set module-level Jira URL from config
    global JIRA_BASE, JIRA_API, JIRA_AGILE_API
    JIRA_BASE = config["jira"]["base_url"]
    JIRA_API = f"{JIRA_BASE}/rest/api/3"
    JIRA_AGILE_API = f"{JIRA_BASE}/rest/agile/1.0"

    # Load data
    if not GH_DATA_FILE.exists():
        print(f"{RED}ERROR:{RESET} GitHub data not found. Run first:")
        print("  python3 scripts/fetch-github-project-issues.py")
        sys.exit(1)

    gh_data = load_json(GH_DATA_FILE)
    items = gh_data.get("items", [])

    if DRY_RUN and not COMPACT:
        print(f"{YELLOW}=== DRY RUN MODE (no changes will be made) ==={RESET}\n")

    if COMPACT:
        mode = " DRY-RUN" if DRY_RUN else ""
        print(f"SYNC{mode} items={len(items)}")
    else:
        print(f"{BOLD}=== GITHUB-TO-JIRA SYNC ==={RESET}")
        print(f"GitHub items: {len(items)} | Source: {gh_data.get('source', '?')}")
        print(f"Fetched at: {gh_data.get('fetched_at', '?')}")

    # Load credentials
    global _jira_creds, _sync_config, _sheets_ws, _sheets_rows, _sprint_id_cache
    _jira_creds = load_env_vars()
    _sync_config = config
    _sprint_id_cache = {}

    # Load Google Sheets (required)
    sheets_creds = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    sheet_id = os.environ.get("GOOGLE_SHEET_ID", "")
    if not sheets_creds or not sheet_id:
        print(f"{RED}ERROR:{RESET} Google Sheets is required. Set GOOGLE_SERVICE_ACCOUNT_JSON and GOOGLE_SHEET_ID.")
        sys.exit(1)
    _sheets_ws = google_sheets.load_sheet(sheet_id, sheets_creds)
    if not _sheets_ws:
        print(f"{RED}ERROR:{RESET} Failed to load Google Sheet. Cannot continue.")
        sys.exit(1)
    google_sheets.ensure_header(_sheets_ws, github_org=config["github"]["org"],
                                    jira_base_url=JIRA_BASE)
    _sheets_rows = google_sheets.read_all_rows(_sheets_ws)
    archived_ids = google_sheets.load_archived_ids(_sheets_ws)
    if not COMPACT:
        print(f"Google Sheets: loaded {len(_sheets_rows)} tracked pairs, {len(archived_ids)} archived")
        print()

    # Categorize
    if not COMPACT:
        print(f"{BLUE}Categorizing items...{RESET}")
    categories = categorize_items(items, _sheets_rows, config, archived_ids)

    if COMPACT:
        print(f"tracked={len(categories['tracked'])} linked={len(categories['linked'])} new={len(categories['new'])}")
    else:
        print(f"  Tracked (in Google Sheet): {len(categories['tracked'])}")
        print(f"  Linked (Jira key in GH description): {len(categories['linked'])}")
        print(f"  New (no Jira ticket): {len(categories['new'])}")
        print()

    all_actions = []

    # Process linked items (assign engineer)
    if categories["linked"]:
        if not COMPACT:
            print(f"{BOLD}--- Processing Linked Items ---{RESET}")
        actions = process_linked_items(
            categories["linked"], config, _sheets_rows, DRY_RUN
        )
        all_actions.extend(actions)
        for a in _filter_actions(actions):
            print(a)
        if not COMPACT:
            print()

    # Process status sync for tracked items
    if categories["tracked"]:
        if not COMPACT:
            print(f"{BOLD}--- Status Sync (Tracked Items) ---{RESET}")
        actions = process_status_sync(categories["tracked"], config)
        if actions:
            all_actions.extend(actions)
            for a in _filter_actions(actions):
                print(a)
        elif not COMPACT:
            print(f"  {GREEN}All statuses in sync{RESET}")
        if not COMPACT:
            print()

    # Field audit for tracked items
    drift_count = 0
    if categories["tracked"]:
        if not COMPACT:
            print(f"{BOLD}--- Field Audit (Tracked Items) ---{RESET}")
        audit_actions, drift_count, _, drift_fixed = audit_tracked_fields(
            categories["tracked"], config, dry_run=DRY_RUN
        )
        all_actions.extend(audit_actions)
        for a in _filter_actions(audit_actions):
            print(a)
        if not COMPACT:
            print()

    # Close orphaned items (tracked in sheet but off the board and closed on GitHub)
    orphan_closed = 0
    github_pat = os.environ.get("GITHUB_PAT", "")
    if github_pat:
        global _github_pat
        _github_pat = github_pat
        if not COMPACT:
            print(f"{BOLD}--- Orphan Closure (Closed Issues Off Board) ---{RESET}")
        orphan_actions = process_orphan_closure(items, _sheets_rows, config, DRY_RUN)
        if orphan_actions:
            all_actions.extend(orphan_actions)
            for a in _filter_actions(orphan_actions):
                print(a)
            orphan_closed = sum(1 for a in orphan_actions if "CLOSED" in a or "ALREADY" in a)
        elif not COMPACT:
            print(f"  {GREEN}No orphans to close{RESET}")
        if not COMPACT:
            print()
    elif not COMPACT:
        print(f"  {YELLOW}SKIP{RESET} Orphan closure: GITHUB_PAT not set")
        print()

    # Remove tracked rows whose Jira ticket was closed as Duplicate
    dup_removed = 0
    if not COMPACT:
        print(f"{BOLD}--- Duplicate Cleanup ---{RESET}")
    dup_actions, dup_removed = process_duplicate_cleanup(_sheets_rows, DRY_RUN)
    if dup_actions:
        all_actions.extend(dup_actions)
        for a in _filter_actions(dup_actions):
            print(a)
    elif not COMPACT:
        print(f"  {GREEN}No closed duplicates{RESET}")
    if not COMPACT:
        print()

    # Archive remaining closed rows to a separate tab
    archived_count = 0
    if not COMPACT:
        print(f"{BOLD}--- Archive Closed ---{RESET}")
    archive_actions, archived_count = process_archive_closed(_sheets_rows, config, DRY_RUN)
    if archive_actions:
        all_actions.extend(archive_actions)
        for a in _filter_actions(archive_actions):
            print(a)
    elif not COMPACT:
        print(f"  {GREEN}No closed issues to archive{RESET}")
    if not COMPACT:
        print()

    # Update Google Sheet rows for all tracked items
    if not DRY_RUN:
        engineers = config.get("engineers", {})
        all_tracked = categories["linked"] + categories["tracked"]
        pending_updates = []
        for item in all_tracked:
            repo_short = item["repo"].split("/")[1]
            github_id = f"{repo_short}#{item['number']}"
            board_status = item.get("board_status", "")
            jira_status = item.get("_jira_status", "")
            eng_login = item["assignees"][0] if item.get("assignees") else None
            eng_name = engineers.get(eng_login, {}).get("name", eng_login or "")
            jira_sprint_current = extract_jira_sprint(item, config)
            target_sprint_name = resolve_jira_sprint_name(item, config)
            sprint_ok = engineers.get(eng_login, {}).get("sprint_eligible", False)
            if target_sprint_name and not jira_sprint_current and sprint_ok:
                sprint_id = lookup_sprint_id(target_sprint_name, config)
                if sprint_id:
                    jira_key = item.get("_jira_key", "")
                    if jira_key and jira_assign_sprint(jira_key, sprint_id):
                        jira_sprint_current = target_sprint_name
            summary = f"[{repo_short}#{item['number']}] {item['title']}"
            if len(summary) > 255:
                summary = summary[:252] + "..."
            update_fields = {
                "title": summary,
                "engineer": eng_name,
                "jira_type": item.get("suggested_jira_type", "Story"),
                "story_points": resolve_story_points(item, config) or "",
                "priority": resolve_priority(item, config) or "",
                "fix_version": resolve_fix_version(item, config) or "",
                "github_size": item.get("size") or "",
                "github_priority": item.get("priority") or "",
                "github_milestone": item.get("milestone") or "",
                "github_labels": ", ".join(item.get("labels") or []),
                "github_sprint": item.get("sprint") or "",
                "jira_sprint": jira_sprint_current,
            }
            for idx, row in enumerate(_sheets_rows):
                if row.get("github_issue_id") == github_id:
                    pending_updates.append((idx + 2, board_status, jira_status, update_fields))
                    break
        updated_count = google_sheets.batch_update_pairs(_sheets_ws, pending_updates)
        if updated_count and not COMPACT:
            print(f"  Google Sheets: updated {updated_count} existing rows")

    # Sprint audit (reverse check: Jira sprint -> GitHub)
    if not COMPACT:
        print(f"{BOLD}--- Sprint Audit (Jira -> GitHub) ---{RESET}")
    audit_actions = process_sprint_audit(config, items, _sheets_rows)
    all_actions.extend(audit_actions)
    for a in _filter_actions(audit_actions):
        print(a)
    if not COMPACT:
        print()

    # Process new items (user approval required)
    created_count = 0
    skipped_count = 0
    if categories["new"]:
        actions, created_count, skipped_count = process_new_items(
            categories["new"], config, _sheets_rows, DRY_RUN, APPROVE
        )
        all_actions.extend(actions)
        for a in _filter_actions(actions):
            print(a)
        if not COMPACT:
            print()

    # Link child issues to parent Epics
    if not COMPACT:
        print(f"{BOLD}--- Epic Linking ---{RESET}")
    link_actions = process_epic_linking(items, config, DRY_RUN)
    if link_actions:
        all_actions.extend(link_actions)
        for a in _filter_actions(link_actions):
            print(a)
    elif not COMPACT:
        print(f"  {GREEN}No new links needed{RESET}")
    if not COMPACT:
        print()

    # Sort sheet after all modifications (tracked updates + new items)
    if not DRY_RUN and _sheets_ws:
        google_sheets.refresh_links(_sheets_ws, config["github"]["org"], JIRA_BASE)
        google_sheets.sort_by_updated_at(_sheets_ws)

    # Summary
    jira_cfg = config.get("jira", {})
    engineers = config.get("engineers", {})

    if COMPACT:
        parts = [f"DONE items={len(items)} linked={len(categories['linked'])}",
                 f"tracked={len(categories['tracked'])} created={created_count}",
                 f"skipped={skipped_count}"]
        if drift_count:
            parts.append(f"drift={drift_count}")
        if orphan_closed:
            parts.append(f"orphans={orphan_closed}")
        if dup_removed:
            parts.append(f"dups={dup_removed}")
        if archived_count:
            parts.append(f"archived={archived_count}")
        print(" ".join(parts))
    else:
        print(f"\n{BOLD}=== SYNC SUMMARY ==={RESET}")
        print(f"  GitHub items processed: {len(items)}")
        eng = gh_data.get("engineers", {})
        for login, count in eng.items():
            name = engineers.get(login, {}).get("name", login)
            print(f"    {name} ({login}): {count}")
        print(f"  Linked (assigned engineer): {len(categories['linked'])}")
        print(f"  Tracked (status synced): {len(categories['tracked'])}")
        print(f"  New tickets created: {created_count}")
        print(f"  Skipped (user declined): {skipped_count}")
        if drift_count:
            if DRY_RUN:
                print(f"  Field drift detected: {drift_count} items")
            else:
                print(f"  Field drift fixed: {drift_fixed}/{drift_count} items")
        if orphan_closed:
            print(f"  Orphans closed: {orphan_closed}")
        if dup_removed:
            print(f"  Duplicates removed: {dup_removed}")
        if archived_count:
            print(f"  Archived (closed): {archived_count}")
        print(f"  Jira board: {jira_cfg.get('board_id', 'n/a')}")


if __name__ == "__main__":
    main()
