#!/usr/bin/env python3
"""Fix field drift for MTA-6858: update assignee and story points."""

import json
import os
import sys
import urllib.request
from pathlib import Path

# Allow importing sibling modules
sys.path.insert(0, str(Path(__file__).resolve().parent))

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = PROJECT_ROOT / "config.json"

# Load config
with open(CONFIG_FILE) as f:
    config = json.load(f)

# Jira config
jira_config = config["jira"]
JIRA_API = f"{jira_config['base_url']}/rest/api/3"

# Load credentials
token = os.environ.get("ATLASSIAN_OAUTH_TOKEN", "")
email = os.environ.get("JIRA_EMAIL", "")

if not token or not email:
    print("ERROR: ATLASSIAN_OAUTH_TOKEN and JIRA_EMAIL must be set")
    sys.exit(1)

def jira_request(path: str, method: str = "GET", data: dict | None = None) -> dict | None:
    """Make an authenticated Jira REST API request."""
    url = f"{JIRA_API}/{path}"
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
    }

    import base64
    auth = base64.b64encode(f"{email}:{token}".encode()).decode()
    headers["Authorization"] = f"Basic {auth}"

    body = json.dumps(data).encode() if data else None
    req = urllib.request.Request(url, data=body, headers=headers, method=method)

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            content = resp.read().decode()
            return json.loads(content) if content else None
    except urllib.error.HTTPError as e:
        body_text = e.read().decode() if e.fp else ""
        raise RuntimeError(f"Jira API {e.code} {method} {path}: {body_text[:300]}") from e

# Fix MTA-6858
issue_key = "MTA-6858"
radek_account_id = "000000:00000000-0000-0000-0000-000000000001"
story_points_field = jira_config.get("story_points_field", "customfield_10028")

fields = {
    "assignee": {"accountId": radek_account_id},
    story_points_field: 8
}

print(f"Updating {issue_key}...")
print(f"  - Assignee: Bob Engineer ({radek_account_id})")
print(f"  - Story Points: 8")

try:
    jira_request(f"issue/{issue_key}", method="PUT", data={"fields": fields})
    print(f"\033[92mSUCCESS:\033[0m {issue_key} updated")
except RuntimeError as e:
    print(f"\033[91mERROR:\033[0m {e}")
    sys.exit(1)
