#!/usr/bin/env python3
"""
Validate config.json mappings against live GitHub and Jira field options.

Three categories of checks:
  1. Structural — required keys, types, format (no API calls)
  2. GitHub — board field options match config mapping keys
  3. Jira — mapped status/priority values exist in the project

Usage:
  python3 scripts/validate-config.py              # Full validation
  python3 scripts/validate-config.py --offline     # Structural checks only
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = PROJECT_ROOT / "config.json"

OFFLINE = "--offline" in sys.argv

# ANSI colors
GREEN = "\033[92m"
YELLOW = "\033[93m"
RED = "\033[91m"
BLUE = "\033[94m"
BOLD = "\033[1m"
RESET = "\033[0m"

errors: list[str] = []
warnings: list[str] = []


def ok(msg: str):
    print(f"  {GREEN}✓{RESET} {msg}")


def error(msg: str):
    print(f"  {RED}✗{RESET} {msg}")
    errors.append(msg)


def warn(msg: str):
    print(f"  {YELLOW}!{RESET} {msg}")
    warnings.append(msg)


# ---------------------------------------------------------------------------
# Structural checks
# ---------------------------------------------------------------------------

REQUIRED_GITHUB_KEYS = {
    "org": str,
    "project_number": int,
    "repos": list,
}

REQUIRED_JIRA_KEYS = {
    "base_url": str,
    "project": str,
    "board_id": int,
    "status_mapping": dict,
}

CUSTOM_FIELD_PATTERN = re.compile(r"^customfield_\d+$")

CUSTOM_FIELD_KEYS = [
    "sprint_field",
    "epic_link_field",
    "story_points_field",
    "activity_type_field",
    "qa_contact_field",
]

REQUIRED_ENGINEER_KEYS = {"name": str, "jira_account_id": str, "role": str}
VALID_ROLES = {"dev", "qa"}


def validate_structure(config: dict) -> None:
    print(f"\n{BOLD}--- Structure ---{RESET}")

    for key in ("github", "jira", "engineers"):
        if key not in config:
            error(f"Missing required top-level key: '{key}'")
    if errors:
        return

    gh = config["github"]
    for key, expected_type in REQUIRED_GITHUB_KEYS.items():
        if key not in gh:
            error(f"github.{key} missing")
        elif not isinstance(gh[key], expected_type):
            error(f"github.{key} should be {expected_type.__name__}, got {type(gh[key]).__name__}")

    jira = config["jira"]
    for key, expected_type in REQUIRED_JIRA_KEYS.items():
        if key not in jira:
            error(f"jira.{key} missing")
        elif not isinstance(jira[key], expected_type):
            error(f"jira.{key} should be {expected_type.__name__}, got {type(jira[key]).__name__}")

    for key in CUSTOM_FIELD_KEYS:
        val = jira.get(key)
        if val is not None and not CUSTOM_FIELD_PATTERN.match(str(val)):
            error(f"jira.{key} = '{val}' doesn't match customfield_NNNNN format")

    mappings = {
        "status_mapping": jira.get("status_mapping"),
        "priority_mapping": jira.get("priority_mapping"),
        "size_to_points_mapping": jira.get("size_to_points_mapping"),
    }
    for name, mapping in mappings.items():
        if mapping is not None and not mapping:
            warn(f"jira.{name} is empty")

    engineers = config.get("engineers", {})
    if not engineers:
        warn("No engineers configured")
    for login, info in engineers.items():
        for key, expected_type in REQUIRED_ENGINEER_KEYS.items():
            if key not in info:
                error(f"Engineer '{login}' missing '{key}'")
            elif not isinstance(info[key], expected_type):
                error(f"Engineer '{login}'.{key} should be {expected_type.__name__}")
        if info.get("role") and info["role"] not in VALID_ROLES:
            error(f"Engineer '{login}' has invalid role '{info['role']}' (expected: {VALID_ROLES})")

    if not errors:
        ok("All required keys present and valid")


# ---------------------------------------------------------------------------
# GitHub field option checks
# ---------------------------------------------------------------------------

FIELDS_QUERY = """
query($org: String!, $projectNumber: Int!) {
  organization(login: $org) {
    projectV2(number: $projectNumber) {
      title
      fields(first: 50) {
        nodes {
          ... on ProjectV2SingleSelectField {
            name
            options { name }
          }
          ... on ProjectV2IterationField {
            name
          }
          ... on ProjectV2Field {
            name
          }
        }
      }
    }
  }
}
"""


def github_graphql(pat: str, query: str, variables: dict) -> dict:
    headers = {
        "Authorization": f"bearer {pat}",
        "Content-Type": "application/json",
    }
    data = json.dumps({"query": query, "variables": variables}).encode()
    req = urllib.request.Request(
        "https://api.github.com/graphql", data=data, headers=headers, method="POST"
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        result = json.loads(resp.read().decode())
    if "errors" in result:
        raise RuntimeError(f"GraphQL errors: {result['errors']}")
    return result


def validate_github(config: dict) -> None:
    gh = config["github"]
    org = gh["org"]
    project_number = gh["project_number"]
    print(f"\n{BOLD}--- GitHub Fields ({org}/projects/{project_number}) ---{RESET}")

    pat = os.environ.get("GITHUB_PAT", "")
    if not pat:
        warn("GITHUB_PAT not set, skipping GitHub checks")
        return

    try:
        result = github_graphql(pat, FIELDS_QUERY, {"org": org, "projectNumber": project_number})
    except (RuntimeError, urllib.error.URLError, OSError) as e:
        error(f"Failed to query GitHub project: {e}")
        return

    project = result.get("data", {}).get("organization", {}).get("projectV2")
    if not project:
        error(f"Project {org}/projects/{project_number} not found or not accessible")
        return

    field_options: dict[str, set[str]] = {}
    for field in project.get("fields", {}).get("nodes", []):
        name = field.get("name")
        options = field.get("options")
        if name and options:
            field_options[name] = {opt["name"] for opt in options}

    jira = config["jira"]
    excluded = set(gh.get("excluded_board_statuses", []))

    # Status: check each issue type individually so warnings name the type
    status_mapping = jira.get("status_mapping", {})
    board_statuses = field_options.get("Status")
    if board_statuses is None and status_mapping:
        warn("Field 'Status' not found on board (may be a different field type)")
    elif board_statuses is not None:
        synthetic = {"NEW", "pr_merged"}
        for jira_type, type_map in status_mapping.items():
            if isinstance(type_map, dict):
                type_keys = set(type_map.keys()) - synthetic
                _compare_field(f"Status ({jira_type})", type_keys, board_statuses, excluded)

    checks = [
        ("Priority", set(jira.get("priority_mapping", {}).keys()), set()),
        ("Size", set(jira.get("size_to_points_mapping", {}).keys()), set()),
    ]

    for field_name, config_keys, field_excludes in checks:
        board_options = field_options.get(field_name)
        if board_options is None:
            warn(f"Field '{field_name}' not found on board (may be a different field type)")
            continue
        _compare_field(field_name, config_keys, board_options, field_excludes)



def _compare_field(field_name: str, config_keys: set[str], board_options: set[str], excludes: set[str]) -> None:
    print(f"  {field_name}:")
    board_options = board_options - excludes

    missing = board_options - config_keys
    stale = config_keys - board_options

    if not missing and not stale:
        ok(f"{len(config_keys)}/{len(config_keys)} config keys match board options")
        return

    for opt in sorted(missing):
        warn(f"Missing from config: \"{opt}\" (board has it, config doesn't)")
    for opt in sorted(stale):
        error(f"Stale in config: \"{opt}\" (config has it, board doesn't)")


# ---------------------------------------------------------------------------
# Jira field checks
# ---------------------------------------------------------------------------


def jira_request(base_url: str, path: str, email: str, token: str) -> dict | None:
    import base64

    url = f"{base_url}/rest/api/3/{path}"
    auth = base64.b64encode(f"{email}:{token}".encode()).decode()
    headers = {
        "Accept": "application/json",
        "Authorization": f"Basic {auth}",
    }
    req = urllib.request.Request(url, headers=headers)
    max_retries = 2
    for attempt in range(max_retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code == 429 and attempt < max_retries:
                time.sleep(5 * (2 ** attempt))
                req = urllib.request.Request(url, headers=headers)
                continue
            body = e.read().decode() if e.fp else ""
            raise RuntimeError(f"Jira API {e.code} GET {path}: {body[:300]}") from e
    return None


def validate_jira(config: dict) -> None:
    jira = config["jira"]
    project = jira["project"]
    base_url = jira["base_url"]
    print(f"\n{BOLD}--- Jira Fields ({project}) ---{RESET}")

    token = os.environ.get("JIRA_API_TOKEN", "") or os.environ.get("ATLASSIAN_OAUTH_TOKEN", "")
    email = os.environ.get("JIRA_EMAIL", "")
    if not token or not email:
        warn("JIRA_API_TOKEN/JIRA_EMAIL not set, skipping Jira checks")
        return

    _validate_jira_priorities(jira, base_url, email, token)
    _validate_jira_statuses(jira, project, base_url, email, token)
    _validate_jira_fields(jira, base_url, email, token)


def _validate_jira_priorities(jira: dict, base_url: str, email: str, token: str) -> None:
    priority_mapping = jira.get("priority_mapping", {})
    if not priority_mapping:
        return

    try:
        result = jira_request(base_url, "priority", email, token)
    except (RuntimeError, urllib.error.URLError, OSError) as e:
        error(f"Failed to fetch Jira priorities: {e}")
        return

    if not result:
        warn("Could not fetch Jira priorities")
        return

    valid_priorities = {p["name"] for p in result}
    mapped_values = set(priority_mapping.values())
    invalid = mapped_values - valid_priorities

    if invalid:
        for p in sorted(invalid):
            error(f"Priority \"{p}\" not found in Jira (mapped from config)")
    else:
        ok(f"Priorities: {len(mapped_values)}/{len(mapped_values)} mapped values valid")


def _validate_jira_statuses(jira: dict, project: str, base_url: str, email: str, token: str) -> None:
    status_mapping = jira.get("status_mapping", {})
    if not status_mapping:
        return

    try:
        result = jira_request(base_url, f"project/{project}/statuses", email, token)
    except (RuntimeError, urllib.error.URLError, OSError) as e:
        error(f"Failed to fetch Jira project statuses: {e}")
        return

    if not result:
        warn(f"Could not fetch statuses for project {project}")
        return

    statuses_by_type: dict[str, set[str]] = {}
    for issue_type_info in result:
        type_name = issue_type_info.get("name", "")
        statuses_by_type[type_name] = {s["name"] for s in issue_type_info.get("statuses", [])}

    for jira_type, type_map in status_mapping.items():
        if not isinstance(type_map, dict):
            continue
        mapped_statuses = set(type_map.values())
        valid_statuses = statuses_by_type.get(jira_type)
        if valid_statuses is None:
            warn(f"Issue type '{jira_type}' not found in Jira project {project}")
            continue

        invalid = mapped_statuses - valid_statuses
        if invalid:
            for s in sorted(invalid):
                error(f"Status \"{s}\" not valid for {jira_type} in {project}")
        else:
            ok(f"Statuses ({jira_type}): {len(mapped_statuses)}/{len(mapped_statuses)} mapped values valid")


def _validate_jira_fields(jira: dict, base_url: str, email: str, token: str) -> None:
    try:
        result = jira_request(base_url, "field", email, token)
    except (RuntimeError, urllib.error.URLError, OSError) as e:
        error(f"Failed to fetch Jira fields: {e}")
        return

    if not result:
        warn("Could not fetch Jira field definitions")
        return

    valid_field_ids = {f["id"] for f in result}
    checked = 0
    for key in CUSTOM_FIELD_KEYS:
        field_id = jira.get(key)
        if field_id is None:
            continue
        checked += 1
        if field_id not in valid_field_ids:
            error(f"Custom field '{key}' = '{field_id}' not found in Jira")

    if checked and not any("Custom field" in e for e in errors):
        ok(f"Custom fields: {checked}/{checked} field IDs exist")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def load_config(path: Path | None = None) -> dict:
    config_path = path or CONFIG_FILE
    if not config_path.exists():
        print(f"{RED}ERROR:{RESET} Config file not found: {config_path}")
        sys.exit(1)
    return json.loads(config_path.read_text())


def validate(config: dict, offline: bool = False) -> int:
    print(f"\n{BOLD}=== CONFIG VALIDATION ==={RESET}")

    validate_structure(config)
    if not offline:
        validate_github(config)
        validate_jira(config)

    print(f"\n{BOLD}=== RESULT: ", end="")
    if errors:
        print(f"{RED}{len(errors)} error(s){RESET}", end="")
    else:
        print(f"{GREEN}0 errors{RESET}", end="")
    if warnings:
        print(f", {YELLOW}{len(warnings)} warning(s){RESET}", end="")
    print(f" ==={RESET}")

    return 1 if errors else 0


def main():
    config = load_config()
    rc = validate(config, offline=OFFLINE)
    sys.exit(rc)


if __name__ == "__main__":
    main()
