#!/usr/bin/env python3
"""Fix field drift and status mismatches detected by sync.

Reads a list of fixes from data/sync/drift-fixes.json and applies them
via the Jira REST API.  Each fix specifies a Jira key, the fields to set,
and an optional comment.

Example drift-fixes.json:

    [
      {
        "key": "MTA-1234",
        "fields": {"assignee": {"accountId": "000000:0000-..."}},
        "comment": "GitHub Sync: reassigned (drift fix)"
      },
      {
        "key": "MTA-5678",
        "transition_to": "In Progress",
        "comment": "GitHub Sync: status corrected (drift fix)"
      }
    ]
"""

import base64
import json
import os
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = PROJECT_ROOT / "config.json"
DRIFT_FILE = PROJECT_ROOT / "data" / "sync" / "drift-fixes.json"

RED = "\033[91m"
YELLOW = "\033[93m"
BOLD = "\033[1m"
RESET = "\033[0m"

with open(CONFIG_FILE) as f:
    config = json.load(f)

jira_config = config["jira"]
JIRA_API = f"{jira_config['base_url']}/rest/api/3"

token = os.environ.get("JIRA_API_TOKEN", "") or os.environ.get("ATLASSIAN_OAUTH_TOKEN", "")
email = os.environ.get("JIRA_EMAIL", "")

if not token or not email:
    print(f"{RED}ERROR:{RESET} JIRA_API_TOKEN and JIRA_EMAIL must be set")
    sys.exit(1)

AUTH = base64.b64encode(f"{email}:{token}".encode()).decode()


def jira_request(path: str, method: str = "GET", data: dict | None = None) -> dict | None:
    url = f"{JIRA_API}/{path}"
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Authorization": f"Basic {AUTH}",
    }
    body = json.dumps(data).encode() if data else None
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            content = resp.read().decode()
            return json.loads(content) if content else None
    except urllib.error.HTTPError as e:
        body_text = e.read().decode() if e.fp else ""
        raise RuntimeError(f"Jira API {e.code} {method} {path}: {body_text[:300]}") from e


def add_comment(key: str, body: str) -> None:
    try:
        jira_request(f"issue/{key}/comment", method="POST", data={
            "body": {
                "type": "doc",
                "version": 1,
                "content": [{"type": "paragraph", "content": [{"type": "text", "text": body}]}],
            }
        })
    except RuntimeError as e:
        print(f"  {YELLOW}WARN:{RESET} Failed to add comment to {key}: {e}")


def edit_fields(key: str, fields: dict) -> bool:
    try:
        jira_request(f"issue/{key}", method="PUT", data={"fields": fields})
        return True
    except RuntimeError as e:
        print(f"  {RED}ERROR:{RESET} {e}")
        return False


def transition_to(key: str, target_status: str) -> bool:
    result = jira_request(f"issue/{key}/transitions")
    if not result:
        print(f"  {RED}ERROR:{RESET} Could not fetch transitions for {key}")
        return False
    for t in result.get("transitions", []):
        if t["to"]["name"] == target_status:
            try:
                jira_request(f"issue/{key}/transitions", method="POST",
                             data={"transition": {"id": t["id"]}})
                return True
            except RuntimeError as e:
                print(f"  {RED}ERROR:{RESET} {e}")
                return False
    available = [f"{t['to']['name']} (id={t['id']})" for t in result.get("transitions", [])]
    print(f"  {RED}ERROR:{RESET} No transition to '{target_status}' available. Options: {available}")
    return False


def main() -> None:
    drift_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DRIFT_FILE
    if not drift_path.exists():
        print(f"{RED}ERROR:{RESET} No drift fixes file found: {drift_path}")
        print("Create it with a JSON array of fixes (see --help or script docstring)")
        sys.exit(1)

    with open(drift_path) as f:
        fixes = json.load(f)

    if not fixes:
        print("No drift fixes to apply.")
        return

    errors = 0
    total = len(fixes)
    print(f"{BOLD}--- Applying {total} drift fix(es) ---{RESET}")

    for fix in fixes:
        key = fix["key"]
        fields = fix.get("fields")
        target_status = fix.get("transition_to")
        comment = fix.get("comment")

        if fields:
            print(f"{key}: updating fields {list(fields.keys())}")
            if not edit_fields(key, fields):
                errors += 1
                continue

        if target_status:
            print(f"{key}: transitioning to {target_status}")
            if not transition_to(key, target_status):
                errors += 1
                continue

        if comment:
            add_comment(key, comment)

    print(f"\n{BOLD}=== DONE: {total - errors}/{total} fixes applied ==={RESET}")
    if errors:
        print(f"{RED}{errors} fix(es) failed — see errors above{RESET}")
        sys.exit(1)


if __name__ == "__main__":
    main()
