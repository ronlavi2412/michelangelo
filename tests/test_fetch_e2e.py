"""End-to-end tests for scripts/fetch-github-project-issues.py

Each test writes a config.json to a temp directory, patches the module's
path constants to point there, mocks urllib.request.urlopen to return
canned GitHub API responses, then runs main() and asserts on the output
JSON that gets written.
"""

import json
import urllib.error
from unittest.mock import patch

import pytest

from conftest import MockHTTPResponse, import_script, write_config


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def fetch_mod(tmp_path, monkeypatch):
    """Import the fetch script with all I/O redirected to tmp_path."""
    monkeypatch.setenv("GITHUB_PAT", "ghp_test_token")
    mod = import_script("fetch_gh", "fetch-github-project-issues.py")
    monkeypatch.setattr(mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(mod, "CONFIG_FILE", tmp_path / "config.json")
    out_dir = tmp_path / "data" / "sync"
    monkeypatch.setattr(mod, "OUTPUT_DIR", out_dir)
    monkeypatch.setattr(mod, "OUTPUT_FILE", out_dir / "github-project-issues.json")
    return mod


# ---------------------------------------------------------------------------
# Response builders
# ---------------------------------------------------------------------------


def _graphql_response(nodes, has_next=False, cursor=None):
    return {
        "data": {
            "organization": {
                "projectV2": {
                    "title": "Test Project",
                    "items": {
                        "totalCount": len(nodes),
                        "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                        "nodes": nodes,
                    },
                }
            }
        }
    }


def _gql_item(
    number,
    repo="konveyor/tackle2-hub",
    assignee="alice-dev",
    status="\U0001f3d7 In progress",
    size=None,
    priority=None,
    milestone=None,
    labels=None,
    body="",
    comments=None,
    is_pr=False,
    closing_issues=None,
    merged_prs=None,
    sub_issues_count=0,
    sub_issue_nodes=None,
    parent_number=None,
    parent_repo=None,
):
    content = {
        "number": number,
        "title": f"Test item {number}",
        "state": "OPEN",
        "url": f"https://github.com/{repo}/issues/{number}",
        "body": body,
        "repository": {"nameWithOwner": repo},
        "assignees": {"nodes": [{"login": assignee}] if assignee else []},
        "labels": {"nodes": [{"name": l} for l in (labels or [])]},
        "comments": {"nodes": [{"body": c} for c in (comments or [])]},
        "milestone": {"title": milestone} if milestone else None,
    }
    if is_pr:
        content["closingIssuesReferences"] = {
            "nodes": closing_issues or []
        }
    else:
        content["closedByPullRequestsReferences"] = {
            "nodes": merged_prs or []
        }
        if sub_issue_nodes is not None:
            nodes = sub_issue_nodes
        else:
            nodes = [{"issueType": None} for _ in range(sub_issues_count)]
        content["subIssues"] = {"totalCount": len(nodes), "nodes": nodes}
        if parent_number:
            content["parent"] = {
                "number": parent_number,
                "repository": {"nameWithOwner": parent_repo or repo},
            }
        else:
            content["parent"] = None
    fv_nodes = []
    if status:
        fv_nodes.append({"name": status, "field": {"name": "Status"}})
    item = {
        "id": f"node-{number}",
        "content": content,
        "fieldValues": {"nodes": fv_nodes},
        "sizeField": {"name": size} if size else None,
        "priorityField": {"name": priority} if priority else None,
    }
    return item


def _rest_search(items):
    return {"total_count": len(items), "incomplete_results": False, "items": items}


def _rest_item(number, repo="konveyor/tackle2-hub", assignee="alice-dev",
               milestone=None, labels=None):
    item = {
        "node_id": f"node-{number}",
        "number": number,
        "title": f"Test item {number}",
        "state": "open",
        "html_url": f"https://github.com/{repo}/issues/{number}",
        "body": "",
        "repository_url": f"https://api.github.com/repos/{repo}",
        "assignees": [{"login": assignee}] if assignee else [],
        "labels": [{"name": l} for l in (labels or [])],
        "milestone": {"title": milestone} if milestone else None,
    }
    return item


def _mock_gh(graphql_resp, rest_resp=None):
    """Build a urlopen side_effect for the fetch script."""
    if rest_resp is None:
        rest_resp = _rest_search([])

    def handler(req, **kwargs):
        if "graphql" in req.full_url:
            return MockHTTPResponse(graphql_resp)
        return MockHTTPResponse(rest_resp)

    return handler


def _read_output(tmp_path):
    return json.loads(
        (tmp_path / "data" / "sync" / "github-project-issues.json").read_text()
    )


# ---------------------------------------------------------------------------
# GraphQL happy-path tests
# ---------------------------------------------------------------------------


class TestFetchGraphQL:

    def test_basic_fetch_writes_output(self, fetch_mod, tmp_path):
        """Items fetched via GraphQL are written to output JSON."""
        write_config(tmp_path)
        nodes = [
            _gql_item(1, assignee="alice-dev"),
            _gql_item(2, repo="konveyor/tackle2-ui", assignee="bob-eng"),
        ]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        out = _read_output(tmp_path)
        assert out["source"] == "projects_v2"
        assert out["total_items"] == 2
        assert out["engineers"]["alice-dev"] == 1
        assert out["engineers"]["bob-eng"] == 1

    def test_excluded_status_filtered(self, fetch_mod, tmp_path):
        """Items with excluded board statuses are dropped; Done items pass through."""
        write_config(tmp_path)
        nodes = [
            _gql_item(1, status="\U0001f3d7 In progress"),
            _gql_item(2, status="\u2705 Done"),
        ]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        out = _read_output(tmp_path)
        assert out["total_items"] == 2
        assert {item["number"] for item in out["items"]} == {1, 2}

    def test_non_target_repo_filtered(self, fetch_mod, tmp_path):
        """Items from repos not in the config are dropped."""
        write_config(tmp_path)
        nodes = [
            _gql_item(1, repo="konveyor/tackle2-hub"),
            _gql_item(2, repo="konveyor/other-repo"),
        ]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        out = _read_output(tmp_path)
        assert out["total_items"] == 1
        assert out["items"][0]["repo"] == "konveyor/tackle2-hub"

    def test_linked_pr_filtered(self, fetch_mod, tmp_path):
        """PRs that close an issue are filtered out (they're implementation, not work items)."""
        write_config(tmp_path)
        pr = _gql_item(
            10,
            is_pr=True,
            closing_issues=[{"number": 1, "url": "..."}],
        )
        nodes = [_gql_item(1), pr]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        out = _read_output(tmp_path)
        assert out["total_items"] == 1
        assert out["items"][0]["number"] == 1

    def test_jira_keys_extracted(self, fetch_mod, tmp_path):
        """Jira keys and URLs in issue body are extracted."""
        write_config(tmp_path)
        body = "Related to MTA-123 and https://example.atlassian.net/browse/MTV-456"
        nodes = [_gql_item(1, body=body)]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        keys = _read_output(tmp_path)["items"][0]["linked_jira_keys"]
        assert "MTA-123" in keys
        assert "MTV-456" in keys

    def test_jira_keys_extracted_from_comments(self, fetch_mod, tmp_path):
        """Jira keys in issue comments are also extracted."""
        write_config(tmp_path)
        nodes = [_gql_item(1, body="No keys here",
                           comments=["Mirrored to Jira: MTA-6833"])]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        keys = _read_output(tmp_path)["items"][0]["linked_jira_keys"]
        assert "MTA-6833" in keys

    def test_jira_keys_merged_from_body_and_comments(self, fetch_mod, tmp_path):
        """Jira keys from body and comments are merged and deduplicated."""
        write_config(tmp_path)
        nodes = [_gql_item(1, body="See MTA-100",
                           comments=["Also MTA-200", "Duplicate MTA-100"])]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        keys = _read_output(tmp_path)["items"][0]["linked_jira_keys"]
        assert keys == ["MTA-100", "MTA-200"]

    def test_issue_type_inferred(self, fetch_mod, tmp_path):
        """Issue type is inferred from labels: bug labels -> Bug, else -> Story."""
        write_config(tmp_path)
        nodes = [
            _gql_item(1, labels=["kind/bug"]),
            _gql_item(2, labels=["enhancement"]),
            _gql_item(3, labels=[]),
        ]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        items = _read_output(tmp_path)["items"]
        assert items[0]["suggested_jira_type"] == "Bug"
        assert items[1]["suggested_jira_type"] == "Story"
        assert items[2]["suggested_jira_type"] == "Story"

    def test_supplementary_rest_items_added(self, fetch_mod, tmp_path):
        """Items found via REST but not on the board are added with _source=supplementary."""
        write_config(tmp_path)
        nodes = [_gql_item(1)]
        rest_item = _rest_item(2, assignee="alice-dev")

        def handler(req, **kwargs):
            if "graphql" in req.full_url:
                return MockHTTPResponse(_graphql_response(nodes))
            return MockHTTPResponse(_rest_search([rest_item]))

        with patch("urllib.request.urlopen", side_effect=handler):
            fetch_mod.main()

        out = _read_output(tmp_path)
        assert out["total_items"] == 2
        supplementary = [i for i in out["items"] if i.get("_source") == "supplementary"]
        assert len(supplementary) == 1
        assert supplementary[0]["number"] == 2

    def test_duplicates_deduplicated(self, fetch_mod, tmp_path):
        """Duplicate items (same URL) are kept only once."""
        write_config(tmp_path)
        nodes = [_gql_item(1), _gql_item(1)]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        assert _read_output(tmp_path)["total_items"] == 1

    def test_size_extracted(self, fetch_mod, tmp_path):
        """Size field from Projects v2 is extracted into the item data."""
        write_config(tmp_path)
        nodes = [_gql_item(1, size="\U0001f402 Medium")]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()
        assert _read_output(tmp_path)["items"][0]["size"] == "\U0001f402 Medium"

    def test_size_none_when_absent(self, fetch_mod, tmp_path):
        """Items without a Size field have size=None."""
        write_config(tmp_path)
        nodes = [_gql_item(1)]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()
        assert _read_output(tmp_path)["items"][0]["size"] is None

    def test_priority_extracted(self, fetch_mod, tmp_path):
        """Priority field from Projects v2 is extracted into the item data."""
        write_config(tmp_path)
        nodes = [_gql_item(1, priority="\U0001f3d4 High")]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()
        assert _read_output(tmp_path)["items"][0]["priority"] == "\U0001f3d4 High"

    def test_priority_none_when_absent(self, fetch_mod, tmp_path):
        """Items without a Priority field have priority=None."""
        write_config(tmp_path)
        nodes = [_gql_item(1)]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()
        assert _read_output(tmp_path)["items"][0]["priority"] is None

    def test_milestone_extracted(self, fetch_mod, tmp_path):
        """Milestone title from GitHub Issue is extracted."""
        write_config(tmp_path)
        nodes = [_gql_item(1, milestone="v0.10.0")]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()
        assert _read_output(tmp_path)["items"][0]["milestone"] == "v0.10.0"

    def test_milestone_none_when_absent(self, fetch_mod, tmp_path):
        """Items without a milestone have milestone=None."""
        write_config(tmp_path)
        nodes = [_gql_item(1)]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()
        assert _read_output(tmp_path)["items"][0]["milestone"] is None

    def test_merged_pr_detected(self, fetch_mod, tmp_path):
        """Issues closed by a merged PR have has_merged_pr=True."""
        write_config(tmp_path)
        nodes = [
            _gql_item(1, merged_prs=[{"number": 10, "state": "MERGED", "url": "...", "merged": True}]),
        ]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        assert _read_output(tmp_path)["items"][0]["has_merged_pr"] is True

    def test_parent_issue_becomes_epic(self, fetch_mod, tmp_path):
        """Issues with sub-issues are inferred as Epic."""
        write_config(tmp_path)
        nodes = [
            _gql_item(1, sub_issues_count=3),
            _gql_item(2, sub_issues_count=0),
        ]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        items = _read_output(tmp_path)["items"]
        assert items[0]["suggested_jira_type"] == "Epic"
        assert items[0]["sub_issues_count"] == 3
        assert items[1]["suggested_jira_type"] == "Story"
        assert items[1]["sub_issues_count"] == 0

    def test_sub_issues_override_bug_label(self, fetch_mod, tmp_path):
        """Sub-issues take precedence over bug labels for type inference."""
        write_config(tmp_path)
        nodes = [
            _gql_item(1, labels=["kind/bug"], sub_issues_count=2),
        ]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        assert _read_output(tmp_path)["items"][0]["suggested_jira_type"] == "Epic"

    def test_task_only_sub_issues_not_epic(self, fetch_mod, tmp_path):
        """Issues whose sub-issues are all GitHub Tasks stay as Story."""
        write_config(tmp_path)
        task_nodes = [{"issueType": {"name": "Task"}}]
        nodes = [
            _gql_item(1, sub_issue_nodes=task_nodes),
        ]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        item = _read_output(tmp_path)["items"][0]
        assert item["suggested_jira_type"] == "Story"
        assert item["sub_issues_count"] == 0

    def test_mixed_sub_issues_still_epic(self, fetch_mod, tmp_path):
        """Issues with a mix of Task and non-Task sub-issues become Epic."""
        write_config(tmp_path)
        mixed_nodes = [
            {"issueType": {"name": "Task"}},
            {"issueType": None},
            {"issueType": {"name": "Task"}},
        ]
        nodes = [
            _gql_item(1, sub_issue_nodes=mixed_nodes),
        ]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        item = _read_output(tmp_path)["items"][0]
        assert item["suggested_jira_type"] == "Epic"
        assert item["sub_issues_count"] == 1

    def test_parent_issue_id_extracted(self, fetch_mod, tmp_path):
        """Child issues report their parent's ID."""
        write_config(tmp_path)
        nodes = [
            _gql_item(1, parent_number=100, parent_repo="konveyor/tackle2-ui"),
            _gql_item(2),
        ]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        items = _read_output(tmp_path)["items"]
        assert items[0]["parent_issue_id"] == "tackle2-ui#100"
        assert items[1]["parent_issue_id"] is None


# ---------------------------------------------------------------------------
# REST fallback tests
# ---------------------------------------------------------------------------


class TestFetchRESTFallback:

    def test_graphql_error_triggers_rest(self, fetch_mod, tmp_path):
        """When GraphQL returns errors, the script falls back to REST search."""
        write_config(tmp_path)
        error_resp = {"errors": [{"message": "forbidden", "type": "FORBIDDEN"}]}
        rest_item = _rest_item(1, assignee="alice-dev")

        def handler(req, **kwargs):
            if "graphql" in req.full_url:
                return MockHTTPResponse(error_resp)
            return MockHTTPResponse(_rest_search([rest_item]))

        with patch("urllib.request.urlopen", side_effect=handler):
            fetch_mod.main()

        out = _read_output(tmp_path)
        assert out["source"] == "rest_search"
        assert out["total_items"] == 1

    def test_graphql_http_error_triggers_rest(self, fetch_mod, tmp_path):
        """When the GraphQL HTTP request fails (403), falls back to REST."""
        write_config(tmp_path)
        rest_item = _rest_item(1, assignee="alice-dev")

        def handler(req, **kwargs):
            if "graphql" in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)
            return MockHTTPResponse(_rest_search([rest_item]))

        with patch("urllib.request.urlopen", side_effect=handler):
            fetch_mod.main()

        assert _read_output(tmp_path)["source"] == "rest_search"


# ---------------------------------------------------------------------------
# Full-sync repo tests
# ---------------------------------------------------------------------------


class TestFullSyncRepos:

    def test_full_sync_includes_unknown_assignee(self, fetch_mod, tmp_path):
        """Items in a full-sync repo pass the filter even with an unknown assignee."""
        write_config(tmp_path)
        nodes = [
            _gql_item(1, repo="konveyor/tackle2-ui", assignee="community_user"),
        ]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        out = _read_output(tmp_path)
        assert out["total_items"] == 1
        assert out["items"][0]["assignees"] == ["community_user"]

    def test_full_sync_includes_unassigned(self, fetch_mod, tmp_path):
        """Unassigned items in a full-sync repo pass the filter."""
        write_config(tmp_path)
        nodes = [
            _gql_item(1, repo="konveyor/tackle2-ui", assignee=None),
        ]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        out = _read_output(tmp_path)
        assert out["total_items"] == 1
        assert out["items"][0]["assignees"] == []

    def test_non_full_sync_repo_still_filters_assignees(self, fetch_mod, tmp_path):
        """Items in non-full-sync repos are still filtered by assignee."""
        write_config(tmp_path)
        nodes = [
            _gql_item(1, repo="konveyor/tackle2-hub", assignee="community_user"),
        ]
        with patch("urllib.request.urlopen", side_effect=_mock_gh(_graphql_response(nodes))):
            fetch_mod.main()

        assert _read_output(tmp_path)["total_items"] == 0

    def test_full_sync_rest_search_adds_non_board_items(self, fetch_mod, tmp_path):
        """Full-repo REST search adds issues not on the board."""
        write_config(tmp_path)
        nodes = [_gql_item(1, repo="konveyor/tackle2-ui", assignee="alice-dev")]
        rest_item = _rest_item(50, repo="konveyor/tackle2-ui", assignee="someone_else")

        call_count = {"graphql": 0, "rest_assignee": 0, "rest_full": 0}

        def handler(req, **kwargs):
            url = req.full_url
            if "graphql" in url:
                call_count["graphql"] += 1
                return MockHTTPResponse(_graphql_response(nodes))
            if "search/issues" in url:
                query = urllib.parse.unquote(url)
                if "assignee:" in query:
                    call_count["rest_assignee"] += 1
                    return MockHTTPResponse(_rest_search([]))
                else:
                    call_count["rest_full"] += 1
                    return MockHTTPResponse(_rest_search([rest_item]))
            return MockHTTPResponse({})

        with patch("urllib.request.urlopen", side_effect=handler):
            fetch_mod.main()

        out = _read_output(tmp_path)
        assert out["total_items"] == 2
        full_sync_items = [i for i in out["items"] if i.get("_source") == "full_sync"]
        assert len(full_sync_items) == 1
        assert full_sync_items[0]["number"] == 50
        assert call_count["rest_full"] >= 1

    def test_full_sync_rest_deduplicates_with_board(self, fetch_mod, tmp_path):
        """Items already on the board are not duplicated by full-repo REST search."""
        write_config(tmp_path)
        nodes = [_gql_item(1, repo="konveyor/tackle2-ui", assignee="alice-dev")]
        rest_item = _rest_item(1, repo="konveyor/tackle2-ui", assignee="alice-dev")

        def handler(req, **kwargs):
            if "graphql" in req.full_url:
                return MockHTTPResponse(_graphql_response(nodes))
            if "search/issues" in req.full_url:
                return MockHTTPResponse(_rest_search([rest_item]))
            return MockHTTPResponse({})

        with patch("urllib.request.urlopen", side_effect=handler):
            fetch_mod.main()

        assert _read_output(tmp_path)["total_items"] == 1
