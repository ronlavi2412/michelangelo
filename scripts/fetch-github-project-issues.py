#!/usr/bin/env python3
"""
Fetch GitHub Issues from Konveyor Repos

Collects open issues assigned to configured engineers across Konveyor
repositories. Attempts GitHub Projects v2 GraphQL query first (requires
read:project PAT scope), falls back to REST search.

Output: data/sync/github-project-issues.json

Usage: python3 scripts/fetch-github-project-issues.py [--verbose]
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# --- Configuration ---

GITHUB_API = "https://api.github.com"
GITHUB_GRAPHQL = "https://api.github.com/graphql"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = PROJECT_ROOT / "config.json"
OUTPUT_DIR = PROJECT_ROOT / "data" / "sync"
OUTPUT_FILE = OUTPUT_DIR / "github-project-issues.json"

# Jira reference patterns (both old server and new cloud URLs)
JIRA_KEY_PATTERN = re.compile(r"\b(MTA|MTV|OCPBUGS|CNV)-\d+\b")
JIRA_URL_PATTERNS = [
    re.compile(r"https://[\w-]+\.atlassian\.net/browse/([\w]+-\d+)"),
]


def load_config() -> dict:
    """Load configuration from config.json."""
    if not CONFIG_FILE.exists():
        print(f"{RED}ERROR:{RESET} Config file not found: {CONFIG_FILE}")
        print("  Copy config.json.example to config.json and edit it.")
        sys.exit(1)
    return json.loads(CONFIG_FILE.read_text())

VERBOSE = "--verbose" in sys.argv or "-v" in sys.argv

# ANSI colors (disabled when stdout is not a TTY)
_USE_COLOR = sys.stdout.isatty()
GREEN = "\033[92m" if _USE_COLOR else ""
YELLOW = "\033[93m" if _USE_COLOR else ""
RED = "\033[91m" if _USE_COLOR else ""
BLUE = "\033[94m" if _USE_COLOR else ""
RESET = "\033[0m" if _USE_COLOR else ""


def log(msg: str, level: str = "INFO"):
    if level == "ERROR":
        print(f"{RED}ERROR:{RESET} {msg}", file=sys.stderr)
    elif level == "WARN":
        print(f"{YELLOW}WARN:{RESET} {msg}", file=sys.stderr)
    elif VERBOSE:
        if level == "OK":
            print(f"{GREEN}OK:{RESET} {msg}")
        else:
            print(f"{BLUE}INFO:{RESET} {msg}")


def load_github_pat() -> str:
    """Load GITHUB_PAT from environment variables."""
    pat = os.environ.get("GITHUB_PAT", "")
    if pat:
        return pat

    print(f"{RED}ERROR:{RESET} GITHUB_PAT not set in environment")
    print("  export GITHUB_PAT=ghp_your_token_here")
    sys.exit(1)


def github_request(url: str, pat: str, data: dict | None = None) -> dict:
    """Make an authenticated GitHub API request."""
    headers = {
        "Authorization": f"bearer {pat}",
        "Accept": "application/vnd.github.v3+json",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            url,
            data=json.dumps(data).encode(),
            headers=headers,
            method="POST",
        )
    else:
        req = urllib.request.Request(url, headers=headers)

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode() if e.fp else ""
        raise RuntimeError(f"GitHub API {e.code}: {body[:500]}") from e


def extract_jira_keys(text: str | None) -> list[str]:
    """Extract Jira ticket keys from text (body, comments)."""
    if not text:
        return []
    keys = set()
    # Match bare keys like MTA-1234
    for m in JIRA_KEY_PATTERN.finditer(text):
        keys.add(m.group(0))
    # Match full URLs (both old and new Jira)
    for pattern in JIRA_URL_PATTERNS:
        for m in pattern.finditer(text):
            keys.add(m.group(1))
    return sorted(keys)


def infer_issue_type(labels: list[str], sub_issues_count: int = 0) -> str:
    """Infer Jira issue type from GitHub labels and sub-issue count."""
    if sub_issues_count > 0:
        return "Epic"
    label_set = {lb.lower() for lb in labels}
    if any("bug" in lb for lb in label_set):
        return "Bug"
    if any(k in lb for lb in label_set for k in ("enhancement", "feature", "story")):
        return "Story"
    return "Story"  # default


# --- Projects v2 GraphQL ---

PROJECTS_V2_QUERY = """
query($org: String!, $projectNumber: Int!, $cursor: String) {
  organization(login: $org) {
    projectV2(number: $projectNumber) {
      title
      items(first: 100, after: $cursor) {
        totalCount
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          priorityField: fieldValueByName(name: "Priority") {
            ... on ProjectV2ItemFieldSingleSelectValue { name }
          }
          sizeField: fieldValueByName(name: "Size") {
            ... on ProjectV2ItemFieldSingleSelectValue { name }
            ... on ProjectV2ItemFieldNumberValue { number }
            ... on ProjectV2ItemFieldTextValue { text }
          }
          content {
            ... on Issue {
              number
              title
              state
              url
              body
              repository { nameWithOwner }
              assignees(first: 10) { nodes { login } }
              labels(first: 20) { nodes { name } }
              milestone { title }
              comments(last: 10) { nodes { body } }
              closedByPullRequestsReferences(first: 5) {
                nodes { number state url merged }
              }
              subIssues(first: 50) {
                nodes {
                  issueType { name }
                }
              }
              parent {
                number
                repository { nameWithOwner }
              }
            }
            ... on PullRequest {
              number
              title
              state
              url
              body
              repository { nameWithOwner }
              assignees(first: 10) { nodes { login } }
              labels(first: 20) { nodes { name } }
              closingIssuesReferences(first: 5) {
                nodes { number url }
              }
            }
          }
          fieldValues(first: 20) {
            nodes {
              ... on ProjectV2ItemFieldSingleSelectValue {
                name
                field { ... on ProjectV2SingleSelectField { name } }
              }
              ... on ProjectV2ItemFieldIterationValue {
                title
                startDate
                duration
                field { ... on ProjectV2IterationField { name } }
              }
            }
          }
        }
      }
    }
  }
}
"""


def fetch_projects_v2(pat: str, org: str, project_number: int) -> list[dict] | None:
    """Try to fetch items from GitHub Projects v2 via GraphQL.

    Returns None if the project is not accessible (PAT lacks read:project scope).
    """
    log("Attempting GitHub Projects v2 GraphQL query...")
    all_items = []
    cursor = None

    while True:
        variables = {"org": org, "projectNumber": project_number, "cursor": cursor}
        try:
            result = github_request(
                GITHUB_GRAPHQL, pat, {"query": PROJECTS_V2_QUERY, "variables": variables}
            )
        except RuntimeError as e:
            log(f"GraphQL request failed: {e}", "WARN")
            return None

        if "errors" in result:
            log(f"GraphQL errors: {result['errors']}", "WARN")
            return None

        project = result.get("data", {}).get("organization", {}).get("projectV2")
        if project is None:
            log(
                "Projects v2 returned null. PAT likely needs 'read:project' scope.",
                "WARN",
            )
            return None

        log(f"Project: {project.get('title', 'unknown')}", "OK")
        items_data = project.get("items", {})
        nodes = items_data.get("nodes", [])

        for node in nodes:
            if node is None:
                continue
            content = node.get("content")
            if content is None:
                continue

            # Extract field values (Status, Sprint)
            board_status = None
            sprint = None
            for fv in node.get("fieldValues", {}).get("nodes", []):
                if fv is None:
                    continue
                field = fv.get("field", {})
                field_name = field.get("name", "")
                if field_name == "Status":
                    board_status = fv.get("name")
                elif field_name == "Sprint":
                    sprint = fv.get("title")

            # Extract Size and Priority via fieldValueByName
            size = None
            size_fv = node.get("sizeField")
            if size_fv:
                size = size_fv.get("name") or size_fv.get("text")
                if size is None and "number" in size_fv:
                    size = str(size_fv["number"])

            priority = None
            priority_fv = node.get("priorityField")
            if priority_fv:
                priority = priority_fv.get("name")

            # Determine type
            is_pr = "closingIssuesReferences" in content
            content_type = "PullRequest" if is_pr else "Issue"

            # Extract milestone (standard Issue field, not available on PRs)
            milestone = None
            if not is_pr:
                ms = content.get("milestone")
                if ms:
                    milestone = ms.get("title")

            # For PRs, check if linked to an issue (skip if so)
            linked_issues = []
            if is_pr:
                refs = content.get("closingIssuesReferences", {}).get("nodes", [])
                linked_issues = [r.get("number") for r in refs if r]

            # For Issues, check if any merged PR closes this issue
            has_merged_pr = False
            sub_issues_count = 0
            if not is_pr:
                closing_prs = content.get("closedByPullRequestsReferences", {}).get("nodes", [])
                has_merged_pr = any(pr.get("merged") for pr in closing_prs if pr)
                sub_issue_nodes = content.get("subIssues", {}).get("nodes", [])
                sub_issues_count = sum(
                    1 for n in sub_issue_nodes
                    if (n.get("issueType") or {}).get("name") != "Task"
                )

            parent_issue_id = None
            if not is_pr:
                parent_data = content.get("parent")
                if parent_data:
                    parent_repo = parent_data.get("repository", {}).get("nameWithOwner", "")
                    parent_num = parent_data.get("number")
                    if parent_repo and parent_num:
                        parent_issue_id = f"{parent_repo.split('/')[1]}#{parent_num}"

            repo = content.get("repository", {}).get("nameWithOwner", "")
            assignees = [a["login"] for a in content.get("assignees", {}).get("nodes", []) if a]
            labels = [lb["name"] for lb in content.get("labels", {}).get("nodes", []) if lb]
            body = content.get("body", "") or ""
            comments = [c.get("body", "") for c in content.get("comments", {}).get("nodes", []) if c]

            # Extract Jira keys from body and comments
            jira_keys = extract_jira_keys(body)
            for comment in comments:
                jira_keys.extend(extract_jira_keys(comment))
            jira_keys = sorted(set(jira_keys))

            all_items.append({
                "github_node_id": node.get("id", ""),
                "number": content.get("number"),
                "title": content.get("title", ""),
                "type": content_type,
                "state": content.get("state", ""),
                "url": content.get("url", ""),
                "repo": repo,
                "assignees": assignees,
                "board_status": board_status,
                "sprint": sprint,
                "size": size,
                "priority": priority,
                "milestone": milestone,
                "labels": labels,
                "body": body,
                "linked_jira_keys": jira_keys,
                "linked_issues": linked_issues,
                "has_merged_pr": has_merged_pr,
                "sub_issues_count": sub_issues_count,
                "parent_issue_id": parent_issue_id,
                "suggested_jira_type": infer_issue_type(labels, sub_issues_count),
            })

        page_info = items_data.get("pageInfo", {})
        if page_info.get("hasNextPage"):
            cursor = page_info.get("endCursor")
            log(f"Fetching next page (cursor: {cursor[:20]}...)")
        else:
            break

    log(f"Projects v2: fetched {len(all_items)} total items", "OK")
    return all_items


# --- REST API Search Fallback ---


def search_issues_rest(pat: str, assignee: str, org: str, target_repos: list[str]) -> list[dict]:
    """Search for open issues and standalone PRs assigned to a user via REST.

    Uses org-level search (2 API calls per assignee) instead of per-repo search
    to minimize API usage and avoid rate limits.
    """
    items = []
    target_repo_set = set(target_repos)

    for item_type in ("issue", "pr"):
        query = f"assignee:{assignee} is:open is:{item_type} org:{org}"
        url = f"{GITHUB_API}/search/issues?q={urllib.request.quote(query)}&per_page=100&sort=updated&order=desc"

        log(f"REST search: {assignee} {item_type}s in org:{org}")
        try:
            result = github_request(url, pat)
        except RuntimeError as e:
            log(f"REST search failed: {e}", "WARN")
            continue

        for item in result.get("items", []):
            # Extract repo from URL (e.g., konveyor/tackle2-ui)
            repo_url = item.get("repository_url", "")
            repo = "/".join(repo_url.rstrip("/").split("/")[-2:]) if repo_url else ""

            # Filter to target repos only
            if repo not in target_repo_set:
                log(f"Skipping {repo}#{item.get('number')} (not in target repos)")
                continue

            is_pr = item_type == "pr"
            content_type = "PullRequest" if is_pr else "Issue"
            assignees = [a["login"] for a in item.get("assignees", []) if a]
            labels = [lb["name"] for lb in item.get("labels", []) if lb]
            body = item.get("body", "") or ""

            items.append({
                "github_node_id": item.get("node_id", ""),
                "number": item.get("number"),
                "title": item.get("title", ""),
                "type": content_type,
                "state": item.get("state", "").upper(),
                "url": item.get("html_url", ""),
                "repo": repo,
                "assignees": assignees,
                "board_status": None,  # Not available via REST search
                "sprint": None,  # Not available via REST search
                "size": None,  # Not available via REST search
                "priority": None,  # Not available via REST search
                "milestone": (item.get("milestone") or {}).get("title"),
                "labels": labels,
                "body": body,
                "linked_jira_keys": extract_jira_keys(body),
                "linked_issues": [],
                "sub_issues_count": 0,
                "parent_issue_id": None,
                "suggested_jira_type": infer_issue_type(labels),
            })

    log(f"REST search: found {len(items)} items for {assignee}", "OK")
    return items


def search_all_repo_issues_rest(pat: str, repo: str) -> list[dict]:
    """Fetch ALL open issues from a repo via REST search (no assignee filter).

    Used for full-sync repos where every issue should be mirrored to Jira.
    """
    items = []
    page = 1
    query = f"repo:{repo} is:issue is:open"

    while True:
        url = (f"{GITHUB_API}/search/issues?q={urllib.request.quote(query)}"
               f"&per_page=100&page={page}&sort=updated&order=desc")

        log(f"Full-repo search: {repo} page {page}")
        try:
            result = github_request(url, pat)
        except RuntimeError as e:
            log(f"Full-repo search failed: {e}", "WARN")
            break

        page_items = result.get("items", [])
        if not page_items:
            break

        total_count = result.get("total_count", 0)
        if page == 1 and total_count > 1000:
            log(f"{repo} has {total_count} open issues; GitHub search caps at 1000", "WARN")

        for item in page_items:
            assignees = [a["login"] for a in item.get("assignees", []) if a]
            labels = [lb["name"] for lb in item.get("labels", []) if lb]
            body = item.get("body", "") or ""

            items.append({
                "github_node_id": item.get("node_id", ""),
                "number": item.get("number"),
                "title": item.get("title", ""),
                "type": "Issue",
                "state": item.get("state", "").upper(),
                "url": item.get("html_url", ""),
                "repo": repo,
                "assignees": assignees,
                "board_status": None,
                "sprint": None,
                "size": None,
                "priority": None,
                "milestone": (item.get("milestone") or {}).get("title"),
                "labels": labels,
                "body": body,
                "linked_jira_keys": extract_jira_keys(body),
                "linked_issues": [],
                "sub_issues_count": 0,
                "parent_issue_id": None,
                "suggested_jira_type": infer_issue_type(labels),
            })

        if len(page_items) < 100:
            break
        page += 1

    log(f"Full-repo search: found {len(items)} issues in {repo}", "OK")
    return items


# --- Main Logic ---


def filter_and_deduplicate(items: list[dict], target_repos: list[str],
                           target_assignees: list[str],
                           excluded_statuses: set[str],
                           full_sync_repos: set[str] | None = None) -> list[dict]:
    """Filter items to target repos/assignees and deduplicate."""
    full_sync_repos = full_sync_repos or set()
    seen_urls = set()
    filtered = []

    for item in items:
        # Skip items not in target repos
        if item["repo"] not in target_repos:
            continue

        # Skip items not assigned to our target engineers (unless full-sync repo)
        if item["repo"] not in full_sync_repos:
            if not any(a in target_assignees for a in item["assignees"]):
                continue

        # Skip excluded board statuses (Projects v2 only)
        if item.get("board_status") in excluded_statuses:
            log(f"Skipping {item['repo'].split('/')[1]}#{item['number']} (status: {item['board_status']})")
            continue

        # Skip PRs that are linked to an issue (they're implementation, not work items)
        if item["type"] == "PullRequest" and item.get("linked_issues"):
            log(f"Skipping PR #{item['number']} (linked to issues: {item['linked_issues']})")
            continue

        # Deduplicate
        url = item["url"]
        if url in seen_urls:
            continue
        seen_urls.add(url)

        filtered.append(item)

    return filtered


def main():
    config = load_config()
    gh = config["github"]
    engineers = config["engineers"]

    org = gh["org"]
    project_number = gh["project_number"]
    target_repos = gh["repos"]
    assignees = list(engineers.keys())
    excluded_statuses = set(gh.get("excluded_board_statuses", []))
    full_sync_repos = set(gh.get("full_sync_repos", []))

    pat = load_github_pat()
    log(f"Loaded GITHUB_PAT ({len(pat)} chars)")
    log(f"Config: org={org} project={project_number} engineers={assignees}")
    if full_sync_repos:
        log(f"Full-sync repos: {sorted(full_sync_repos)}")

    # Try Projects v2 first
    project_items = fetch_projects_v2(pat, org, project_number)
    source = "projects_v2"

    if project_items is not None:
        items = filter_and_deduplicate(project_items, target_repos, assignees, excluded_statuses, full_sync_repos)
        log(f"Projects v2: {len(items)} items after filtering", "OK")

        # Also do supplementary REST search for items NOT on the board
        board_urls = {i["url"] for i in items}
        for assignee in assignees:
            rest_items = search_issues_rest(pat, assignee, org, target_repos)
            for ri in rest_items:
                if ri["url"] not in board_urls:
                    ri["_source"] = "supplementary"
                    items.append(ri)
                    board_urls.add(ri["url"])
        log(f"Total after supplementary search: {len(items)} items", "OK")

        # Full-sync repos: fetch ALL open issues (regardless of assignee or board)
        for repo in sorted(full_sync_repos):
            repo_items = search_all_repo_issues_rest(pat, repo)
            added = 0
            for ri in repo_items:
                if ri["url"] not in board_urls:
                    ri["_source"] = "full_sync"
                    items.append(ri)
                    board_urls.add(ri["url"])
                    added += 1
            if added:
                log(f"Full-sync {repo}: added {added} issues not on board", "OK")
    else:
        # Fallback to REST search only
        log("Falling back to REST API search (no board statuses available)", "WARN")
        source = "rest_search"
        all_items = []
        for assignee in assignees:
            all_items.extend(search_issues_rest(pat, assignee, org, target_repos))
        for repo in sorted(full_sync_repos):
            all_items.extend(search_all_repo_issues_rest(pat, repo))
        items = filter_and_deduplicate(all_items, target_repos, assignees, excluded_statuses, full_sync_repos)
        log(f"REST fallback: {len(items)} items after filtering", "OK")

    # Build output
    output = {
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "source": source,
        "total_items": len(items),
        "engineers": {
            assignee: len([i for i in items if assignee in i["assignees"]])
            for assignee in assignees
        },
        "items": items,
    }

    # Write output
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_FILE.write_text(json.dumps(output, indent=2))

    # Summary
    print(f"\n{GREEN}GitHub data fetched successfully{RESET}")
    print(f"  Source: {source}")
    print(f"  Total items: {len(items)}")
    for assignee in assignees:
        count = output["engineers"][assignee]
        print(f"  {assignee}: {count} items")
    items_with_jira = [i for i in items if i["linked_jira_keys"]]
    print(f"  Items with Jira links: {len(items_with_jira)}")
    prs = [i for i in items if i["type"] == "PullRequest"]
    print(f"  Standalone PRs: {len(prs)}")
    print(f"  Output: {OUTPUT_FILE}")

    if source == "rest_search":
        print(f"\n{YELLOW}NOTE:{RESET} Board statuses not available (PAT needs 'read:project' scope)")
        print("  Update your PAT at: https://github.com/settings/tokens")
        print("  Required scope: read:project (for organization projects)")


if __name__ == "__main__":
    main()
