"""Shared test infrastructure for e2e tests."""

import importlib.util
import io
import json
import re
import urllib.error
import urllib.parse
from pathlib import Path

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"


def import_script(name: str, filename: str):
    """Import a Python script by file path (handles hyphens in filenames)."""
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Mock HTTP
# ---------------------------------------------------------------------------


class MockHTTPResponse:
    """Stand-in for urllib.request.urlopen() return value."""

    def __init__(self, body, status=200):
        if body is None:
            self._data = b""
        elif isinstance(body, (dict, list)):
            self._data = json.dumps(body).encode()
        else:
            self._data = body
        self.status = status

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


# ---------------------------------------------------------------------------
# Jira API mock (used by sync tests)
# ---------------------------------------------------------------------------


class JiraAPIMock:
    """Intercepts urllib calls and simulates Jira REST / Agile API responses.

    Usage:
        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW")
        jira.add_transitions("MTA-100", [{"id": "11", "to": "ASSIGNED"}])
        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()
        assert jira.edits  # verify side-effects
    """

    def __init__(self):
        self.issues: dict[str, dict] = {}
        self.transitions: dict[str, list[dict]] = {}
        self.search_results: dict[str, list[dict]] = {}
        self.created: list[dict] = []
        self.edits: list[tuple[str, dict]] = []
        self.transitioned: list[tuple[str, str]] = []
        self.remote_links: list[tuple[str, dict]] = []
        self.comments: list[tuple[str, dict]] = []
        self.sprint_assignments: list[tuple[int, list[str]]] = []
        self.board_sprints: list[dict] = []
        self.github_issues: dict[str, dict] = {}
        self.reject_issuetype_edit: set[str] = set()
        self._next_id = 500

    def add_issue(self, key, status, assignee_id=None, issue_type="Story",
                  github_url=None, labels=None, priority=None,
                  fix_versions=None, components=None, story_points=None,
                  sprint_names=None, activity_type=None, qa_contact_id=None):
        sprints = [{"name": s, "id": str(i), "state": "active"} for i, s in enumerate(sprint_names or [])]
        self.issues[key] = {
            "key": key,
            "id": str(abs(hash(key))),
            "fields": {
                "summary": f"[test] {key}",
                "status": {"name": status, "id": "1"},
                "issuetype": {"name": issue_type},
                "assignee": {"accountId": assignee_id} if assignee_id else None,
                "priority": {"name": priority} if priority else None,
                "customfield_10020": sprints if sprints else None,
                "customfield_10028": story_points,
                "customfield_10464": {"value": activity_type} if activity_type else None,
                "customfield_10470": {"accountId": qa_contact_id} if qa_contact_id else None,
                "customfield_10747": github_url,
                "labels": [{"name": l} for l in (labels or [])],
                "fixVersions": [{"name": v} for v in (fix_versions or [])],
                "components": [{"name": c} for c in (components or [])],
            },
        }

    def add_transitions(self, key, transitions):
        """Each entry: {"id": str, "to": str target_status_name}."""
        self.transitions[key] = [
            {"id": t["id"], "name": t.get("name", ""), "to": {"name": t["to"]}}
            for t in transitions
        ]

    def add_github_issue(self, repo: str, number: int, state: str = "closed"):
        """Register a GitHub issue for REST API simulation."""
        self.github_issues[f"{repo}#{number}"] = {
            "number": number,
            "state": state,
            "title": f"Test GH issue {number}",
        }

    def add_board_sprint(self, sprint_id: int, name: str, state: str = "active"):
        """Register a sprint for the board sprint listing endpoint."""
        self.board_sprints.append({"id": sprint_id, "name": name, "state": state})

    def add_search_result(self, jql_substring, issues):
        """Return *issues* when any JQL query contains *jql_substring*."""
        self.search_results[jql_substring] = issues

    # -- dispatcher --

    def handle(self, req, **kwargs):
        url = req.full_url

        if "api.github.com" in url:
            return self._handle_github(url)

        method = req.method or ("POST" if req.data else "GET")

        if "search/jql" in url:
            return self._handle_search(url)

        if "/transitions" in url:
            return self._handle_transitions(url, method, req)

        if "/comment" in url:
            return self._handle_comment(url, method, req)

        if "/remotelink" in url:
            return self._handle_remote_link(url, method, req)

        if "/issue/rank" in url:
            return MockHTTPResponse(None)

        if "/backlog" in url:
            return MockHTTPResponse({"issues": [{"key": "MTA-1"}]})

        if re.search(r"/sprint/\d+/issue", url):
            return self._handle_sprint_issue(url, req)

        if re.search(r"/board/\d+/sprint", url):
            return self._handle_board_sprints(url)

        if method == "POST" and re.search(r"/issue$", url):
            return self._handle_create(req)

        m = re.search(r"/issue/([A-Z]+-\d+)", url)
        if m:
            return self._handle_issue(m.group(1), method, req)

        return MockHTTPResponse({})

    def _handle_search(self, url):
        m = re.search(r"jql=([^&]+)", url)
        if m:
            jql = urllib.parse.unquote(m.group(1))
            for pattern, results in self.search_results.items():
                if pattern in jql:
                    return MockHTTPResponse({"issues": results})
        return MockHTTPResponse({"issues": []})

    def _handle_transitions(self, url, method, req):
        key = re.search(r"/issue/([A-Z]+-\d+)/transitions", url).group(1)
        if method == "POST":
            data = json.loads(req.data)
            self.transitioned.append((key, data["transition"]["id"]))
            return MockHTTPResponse(None)
        return MockHTTPResponse({"transitions": self.transitions.get(key, [])})

    def _handle_remote_link(self, url, method, req):
        key = re.search(r"/issue/([A-Z]+-\d+)/remotelink", url).group(1)
        if method == "POST":
            data = json.loads(req.data)
            self.remote_links.append((key, data.get("object", {})))
            return MockHTTPResponse({"id": 1}, status=201)
        return MockHTTPResponse([])

    def _handle_comment(self, url, method, req):
        key = re.search(r"/issue/([A-Z]+-\d+)/comment", url).group(1)
        if method == "POST":
            data = json.loads(req.data)
            self.comments.append((key, data.get("body", {})))
            return MockHTTPResponse({"id": "10001"}, status=201)
        return MockHTTPResponse({"comments": []})

    def _handle_create(self, req):
        data = json.loads(req.data)
        self.created.append(data)
        key = f"MTA-{self._next_id}"
        self._next_id += 1
        # Store created issue so verification GET can find it
        fields = data.get("fields", {})
        self.issues[key] = {
            "key": key,
            "id": str(self._next_id),
            "fields": fields,
        }
        return MockHTTPResponse({"key": key, "id": str(self._next_id)})

    def _handle_issue(self, key, method, req):
        if method == "PUT":
            data = json.loads(req.data)
            fields = data.get("fields", {})
            if "issuetype" in fields and key in self.reject_issuetype_edit:
                body = json.dumps({"errorMessages": [], "errors": {"issuetype": "The issue type selected is invalid."}})
                raise urllib.error.HTTPError("", 400, "Bad Request", {}, io.BytesIO(body.encode()))
            self.edits.append((key, fields))
            return MockHTTPResponse(None)
        if key in self.issues:
            return MockHTTPResponse(self.issues[key])
        raise urllib.error.HTTPError("", 404, "Not Found", {}, None)

    def _handle_board_sprints(self, url):
        return MockHTTPResponse({"values": self.board_sprints})

    def _handle_sprint_issue(self, url, req):
        m = re.search(r"/sprint/(\d+)/issue", url)
        sprint_id = int(m.group(1))
        data = json.loads(req.data)
        issues = data.get("issues", [])
        self.sprint_assignments.append((sprint_id, issues))
        return MockHTTPResponse(None)

    def _handle_github(self, url):
        m = re.search(r"/repos/([^/]+/[^/]+)/issues/(\d+)", url)
        if m:
            repo = m.group(1)
            number = int(m.group(2))
            key = f"{repo}#{number}"
            if key in self.github_issues:
                return MockHTTPResponse(self.github_issues[key])
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return MockHTTPResponse({})


# ---------------------------------------------------------------------------
# File helpers
# ---------------------------------------------------------------------------


def write_config(tmp_path):
    """Write a standard test config.json. Returns the config dict."""
    cfg = {
        "github": {
            "org": "konveyor",
            "project_number": 67,
            "repos": ["konveyor/tackle2-hub", "konveyor/tackle2-ui"],
            "excluded_board_statuses": ["\u2705 Done"],
            "full_sync_repos": ["konveyor/tackle2-ui"],
        },
        "jira": {
            "base_url": "https://test.atlassian.net",
            "project": "MTA",
            "github_issue_field": None,
            "sprint_field": "customfield_10020",
            "sprint_name": "MIG-NET-Frontend Sprint 1",
            "sprint_id": 12345,
            "github_sprint_base": 17,
            "board_id": 100,
            "epic_link_field": "customfield_10014",
            "story_points_field": "customfield_10028",
            "activity_type_field": "customfield_10464",
            "qa_contact_field": "customfield_10470",
            "activity_type_mapping": {
                "cve": "Security & Compliance",
                "bug": "Quality / Stability / Reliability",
                "default": "Product / Portfolio Work",
            },
            "size_to_points_mapping": {
                "\U0001f40b X-Large": 21,
                "\U0001f991 Large": 13,
                "\U0001f402 Medium": 8,
                "\U0001f407 Small": 5,
                "\U0001f994 Tiny": 2,
            },
            "priority_mapping": {
                "\U0001f30b Urgent": "Blocker",
                "\U0001f3d4 High": "Major",
                "\U0001f3d5 Medium": "Normal",
                "\U0001f3dd Low": "Minor",
            },
            "milestone_to_fix_version": {
                "v0.10.0": "MTA 8.2.0",
            },
            "components": ["UI"],
            "status_mapping": {
                "Bug": {
                    "\U0001f4cb Backlog": "New",
                    "\U0001f516 Ready": "New",
                    "\U0001f3d7 In progress": "ASSIGNED",
                    "\u2705 Done": "POST",
                    "pr_merged": "POST",
                },
                "Story": {
                    "\U0001f4cb Backlog": "New",
                    "\U0001f516 Ready": "To Do",
                    "\U0001f3d7 In progress": "In Progress",
                    "\u2705 Done": "Dev Complete",
                },
                "Epic": {
                    "\U0001f4cb Backlog": "New",
                    "\U0001f516 Ready": "Refinement",
                    "\U0001f3d7 In progress": "In Progress",
                    "\u2705 Done": "Closed",
                },
            },
        },
        "engineers": {
            "alice-dev": {"name": "Alice Developer", "jira_account_id": "acc-alice", "role": "dev", "sprint_eligible": True},
            "bob-eng": {
                "name": "Bob Engineer",
                "jira_account_id": "acc-bob",
                "role": "dev",
                "sprint_eligible": True,
            },
            "carol-qa": {
                "name": "Carol Tester",
                "jira_account_id": "acc-carol",
                "role": "qa",
            },
        },
    }
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    return cfg


def write_github_data(tmp_path, items):
    """Write data/sync/github-project-issues.json with the given items."""
    data = {
        "fetched_at": "2026-04-14T10:00:00+00:00",
        "source": "projects_v2",
        "total_items": len(items),
        "engineers": {},
        "items": items,
    }
    sync_dir = tmp_path / "data" / "sync"
    sync_dir.mkdir(parents=True, exist_ok=True)
    (sync_dir / "github-project-issues.json").write_text(json.dumps(data))



def github_item(number, repo="konveyor/tackle2-hub", assignee="alice-dev", **kw):
    """Build a GitHub item dict (as produced by the fetch script)."""
    return {
        "github_node_id": f"node-{number}",
        "number": number,
        "title": kw.get("title", f"Test issue {number}"),
        "type": kw.get("item_type", "Issue"),
        "state": kw.get("state", "OPEN"),
        "url": f"https://github.com/{repo}/issues/{number}",
        "repo": repo,
        "assignees": [assignee] if assignee else [],
        "board_status": kw.get("board_status", "\U0001f3d7 In progress"),
        "sprint": kw.get("sprint"),
        "size": kw.get("size"),
        "priority": kw.get("priority"),
        "milestone": kw.get("milestone"),
        "labels": kw.get("labels", []),
        "body": kw.get("body", ""),
        "linked_jira_keys": kw.get("linked_jira_keys", []),
        "linked_issues": kw.get("linked_issues", []),
        "has_merged_pr": kw.get("has_merged_pr", False),
        "sub_issues_count": kw.get("sub_issues_count", 0),
        "parent_issue_id": kw.get("parent_issue_id"),
        "suggested_jira_type": kw.get("suggested_jira_type", "Story"),
    }


# ---------------------------------------------------------------------------
# Google Sheets mock
# ---------------------------------------------------------------------------


class SheetsMock:
    """Patches google_sheets functions on the sync module to track writes.

    Usage:
        sheets = SheetsMock.install(sync_mod, monkeypatch)
        # ... run sync ...
        assert sheets.appended[0][:2] == ("tackle2-hub#1", "MTA-500")
    """

    def __init__(self):
        self.appended: list[tuple] = []   # (github_id, jira_key, status, jira_status, fields)
        self.updated: list[tuple] = []    # (row_index, status, jira_status, fields)
        self.batch_updated: list[tuple] = []  # same shape as updated, from batch_update_pairs
        self.initial_rows: list[dict] = []

    @classmethod
    def install(cls, sync_mod, monkeypatch, initial_rows=None):
        """Patch google_sheets functions on the sync module and set env vars."""
        mock = cls()
        mock.initial_rows = list(initial_rows or [])
        monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", "/fake/creds.json")
        monkeypatch.setenv("GOOGLE_SHEET_ID", "fake-sheet-id")

        gs = sync_mod.google_sheets
        monkeypatch.setattr(gs, "load_sheet", lambda *a: "mock_worksheet")
        monkeypatch.setattr(gs, "ensure_header", lambda *a, **kw: None)
        monkeypatch.setattr(gs, "read_all_rows", lambda *a: list(mock.initial_rows))
        monkeypatch.setattr(
            gs, "find_by_github_id",
            lambda rows, gid: next((r for r in rows if r.get("github_issue_id") == gid), None),
        )
        monkeypatch.setattr(
            gs, "append_pair",
            lambda ws, gid, jkey, status, jira_status="", github_url="", jira_url="", fields=None: mock.appended.append((gid, jkey, status, jira_status, fields)) or True,
        )
        monkeypatch.setattr(
            gs, "update_pair",
            lambda ws, idx, status, jira_status="", fields=None: mock.updated.append((idx, status, jira_status, fields)) or True,
        )

        def _batch_update(ws, updates):
            mock.batch_updated.extend(updates)
            mock.updated.extend(updates)
            return len(updates)
        monkeypatch.setattr(gs, "batch_update_pairs", _batch_update)

        mock.sorted = False
        def _track_sort(ws):
            mock.sorted = True
        monkeypatch.setattr(gs, "refresh_links", lambda *a, **kw: None)
        monkeypatch.setattr(gs, "sort_by_updated_at", _track_sort)
        return mock
