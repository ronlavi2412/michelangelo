"""End-to-end tests for scripts/sync-github-to-jira.py

Each test writes config.json, github-project-issues.json, and mapping.json
to a temp directory, patches the module's path constants, mocks
urllib.request.urlopen via JiraAPIMock, then runs main() and asserts on
Jira API calls made and the updated mapping.json.
"""

import json
from unittest.mock import patch

import pytest

from conftest import (
    JiraAPIMock,
    SheetsMock,
    github_item,
    import_script,
    write_config,
    write_github_data,
    write_mapping,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def sync_mod(tmp_path, monkeypatch):
    """Import the sync script with all I/O redirected to tmp_path."""
    monkeypatch.setenv("ATLASSIAN_OAUTH_TOKEN", "test-token")
    monkeypatch.setenv("JIRA_EMAIL", "test@test.com")
    mod = import_script("sync_jira", "sync-github-to-jira.py")
    monkeypatch.setattr(mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(mod, "CONFIG_FILE", tmp_path / "config.json")
    sync_dir = tmp_path / "data" / "sync"
    monkeypatch.setattr(mod, "SYNC_DIR", sync_dir)
    monkeypatch.setattr(mod, "GH_DATA_FILE", sync_dir / "github-project-issues.json")
    monkeypatch.setattr(mod, "MAPPING_FILE", sync_dir / "mapping.json")
    monkeypatch.setattr(mod, "DRY_RUN", False)
    return mod


def _read_mapping(tmp_path):
    return json.loads((tmp_path / "data" / "sync" / "mapping.json").read_text())


def _existing_mapping(number, jira_key, repo="konveyor/tackle2-hub", engineer="alice-dev"):
    """Build a mapping entry for an already-tracked item."""
    return {
        "github_url": f"https://github.com/{repo}/issues/{number}",
        "github_repo": repo,
        "github_number": number,
        "github_title": f"Test issue {number}",
        "jira_key": jira_key,
        "jira_url": f"https://test.atlassian.net/browse/{jira_key}",
        "created_at": "2026-04-14T10:00:00+00:00",
        "last_synced": "2026-04-14T10:00:00+00:00",
        "engineer": engineer,
        "sync_source": "auto",
    }


# ---------------------------------------------------------------------------
# Linked items
# ---------------------------------------------------------------------------


class TestLinkedItems:

    def test_assigns_engineer(self, sync_mod, tmp_path):
        """An item with a Jira key in its GH body gets the engineer assigned."""
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(1, linked_jira_keys=["MTA-100"])])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id=None)

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.edits) == 1
        key, fields = jira.edits[0]
        assert key == "MTA-100"
        assert fields["assignee"]["accountId"] == "acc-scott"

        mapping = _read_mapping(tmp_path)
        assert len(mapping["mappings"]) == 1
        assert mapping["mappings"][0]["jira_key"] == "MTA-100"
        assert mapping["mappings"][0]["sync_source"] == "linked"

    def test_story_points_set_on_linked_item(self, sync_mod, tmp_path):
        """A linked item with a size gets story points set on the Jira ticket."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], size="\U0001f407 Small"),
        ])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id=None)

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        # Should have edits for assignee and story points
        sp_edits = [(k, f) for k, f in jira.edits if "customfield_10028" in f]
        assert len(sp_edits) == 1
        assert sp_edits[0][1]["customfield_10028"] == 5

    def test_story_points_not_overwritten(self, sync_mod, tmp_path):
        """Story points are not overwritten if already set on the Jira ticket."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], size="\U0001f402 Medium"),
        ])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id="acc-scott")
        jira.issues["MTA-100"]["fields"]["customfield_10028"] = 13

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        # No edits — already assigned and points already set
        assert len(jira.edits) == 0

    def test_priority_set_on_linked_item(self, sync_mod, tmp_path):
        """A linked item with a priority gets priority set on the Jira ticket."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], priority="\U0001f3d4 High"),
        ])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id=None)

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        priority_edits = [(k, f) for k, f in jira.edits if "priority" in f]
        assert len(priority_edits) == 1
        assert priority_edits[0][1]["priority"] == {"name": "Major"}

    def test_priority_not_overwritten_when_matching(self, sync_mod, tmp_path):
        """Priority is not overwritten if already set to the correct value."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], priority="\U0001f3d4 High"),
        ])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id="acc-scott",
                       priority="Major")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        # No edits — already assigned and priority already correct
        assert len(jira.edits) == 0

    def test_priority_updated_when_different(self, sync_mod, tmp_path):
        """Priority is updated if Jira has a different value."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], priority="\U0001f30b Urgent"),
        ])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id="acc-scott",
                       priority="Minor")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        priority_edits = [(k, f) for k, f in jira.edits if "priority" in f]
        assert len(priority_edits) == 1
        assert priority_edits[0][1]["priority"] == {"name": "Blocker"}

    def test_skips_if_already_assigned(self, sync_mod, tmp_path):
        """No edit is made when the correct engineer is already assigned."""
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(1, linked_jira_keys=["MTA-100"])])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id="acc-scott")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.edits) == 0

    def test_fix_version_set_on_linked_item(self, sync_mod, tmp_path):
        """A linked item with a milestone gets fixVersion set on the Jira ticket."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], milestone="v0.10.0"),
        ])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id=None)

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        fv_edits = [(k, f) for k, f in jira.edits if "fixVersions" in f]
        assert len(fv_edits) == 1
        assert fv_edits[0][1]["fixVersions"] == [{"name": "MTA 8.2.0"}]

    def test_fix_version_not_overwritten(self, sync_mod, tmp_path):
        """fixVersions are not overwritten if already set on the Jira ticket."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], milestone="v0.10.0"),
        ])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id="acc-scott",
                       fix_versions=["MTA 7.0.0"])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        fv_edits = [(k, f) for k, f in jira.edits if "fixVersions" in f]
        assert len(fv_edits) == 0


# ---------------------------------------------------------------------------
# Status sync
# ---------------------------------------------------------------------------


class TestStatusSync:

    def test_transitions_mapped_item(self, sync_mod, tmp_path):
        """A mapped item with a changed board status triggers a Jira transition."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [github_item(1, board_status="\U0001f3d7 In progress")],
        )
        write_mapping(tmp_path, mappings=[_existing_mapping(1, "MTA-200")])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="New")
        jira.add_transitions("MTA-200", [{"id": "21", "to": "In Progress"}])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert ("MTA-200", "21") in jira.transitioned

    def test_preserves_do_not_touch_bug(self, sync_mod, tmp_path):
        """Bug tickets in POST status are never regressed."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [github_item(1, board_status="\U0001f3d7 In progress", suggested_jira_type="Bug")],
        )
        write_mapping(tmp_path, mappings=[_existing_mapping(1, "MTA-200")])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="POST", issue_type="Bug")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.transitioned) == 0

    def test_preserves_do_not_touch_story(self, sync_mod, tmp_path):
        """Story tickets in Dev Complete status are never regressed."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [github_item(1, board_status="\U0001f3d7 In progress")],
        )
        write_mapping(tmp_path, mappings=[_existing_mapping(1, "MTA-200")])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="Dev Complete")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.transitioned) == 0

    def test_merged_pr_transitions_bug_to_post(self, sync_mod, tmp_path):
        """Bug with a merged PR uses pr_merged mapping to transition to POST."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [github_item(
                1,
                board_status="\U0001f3d7 In progress",
                suggested_jira_type="Bug",
                has_merged_pr=True,
            )],
        )
        write_mapping(tmp_path, mappings=[_existing_mapping(1, "MTA-200")])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="ASSIGNED", issue_type="Bug")
        jira.add_transitions("MTA-200", [{"id": "31", "to": "POST"}])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert ("MTA-200", "31") in jira.transitioned

    def test_already_in_sync_skipped(self, sync_mod, tmp_path):
        """No transition when Jira status already matches the target."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [github_item(1, board_status="\U0001f3d7 In progress")],
        )
        write_mapping(tmp_path, mappings=[_existing_mapping(1, "MTA-200")])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.transitioned) == 0


# ---------------------------------------------------------------------------
# New items
# ---------------------------------------------------------------------------


class TestNewItems:

    def test_creates_on_approval(self, sync_mod, tmp_path, monkeypatch):
        """New items approved by the user are created as Jira tickets."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [github_item(1, title="New feature request")],
        )
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        fields = jira.created[0]["fields"]
        assert "New feature request" in fields["summary"]
        assert fields["project"]["key"] == "MTA"
        assert fields["assignee"]["accountId"] == "acc-scott"
        assert "github-sync" in fields["labels"]
        assert fields["components"] == [{"name": "UI"}]

        mapping = _read_mapping(tmp_path)
        assert len(mapping["mappings"]) == 1
        assert mapping["mappings"][0]["sync_source"] == "auto"

    def test_story_points_set_on_creation(self, sync_mod, tmp_path, monkeypatch):
        """New items with a size get story points set on the created Jira ticket."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, title="Sized issue", size="\U0001f402 Medium"),
        ])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        fields = jira.created[0]["fields"]
        assert fields["customfield_10028"] == 8

    def test_priority_set_on_creation(self, sync_mod, tmp_path, monkeypatch):
        """New items with a priority get the mapped Jira priority set."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, title="Urgent fix", priority="\U0001f30b Urgent"),
        ])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        fields = jira.created[0]["fields"]
        assert fields["priority"] == {"name": "Blocker"}

    def test_no_priority_when_absent(self, sync_mod, tmp_path, monkeypatch):
        """Items without a priority do not get the priority field set."""
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(1)])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert "priority" not in jira.created[0]["fields"]

    def test_no_priority_when_unmapped_value(self, sync_mod, tmp_path, monkeypatch):
        """Items with an unrecognized priority value do not get the priority field set."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, priority="Unknown Priority"),
        ])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert "priority" not in jira.created[0]["fields"]

    def test_no_story_points_when_size_absent(self, sync_mod, tmp_path, monkeypatch):
        """Items without a size do not get story points set."""
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(1)])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert "customfield_10028" not in jira.created[0]["fields"]

    def test_fix_version_set_on_creation(self, sync_mod, tmp_path, monkeypatch):
        """New items with a mapped milestone get fixVersions set."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, title="Versioned issue", milestone="v0.10.0"),
        ])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        fields = jira.created[0]["fields"]
        assert fields["fixVersions"] == [{"name": "MTA 8.2.0"}]

    def test_no_fix_version_when_milestone_absent(self, sync_mod, tmp_path, monkeypatch):
        """Items without a milestone do not get fixVersions set."""
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(1)])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert "fixVersions" not in jira.created[0]["fields"]

    def test_no_fix_version_when_unmapped_milestone(self, sync_mod, tmp_path, monkeypatch):
        """Items with an unrecognized milestone do not get fixVersions set."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, milestone="v99.99.99"),
        ])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert "fixVersions" not in jira.created[0]["fields"]

    def test_verification_runs_after_creation(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Created tickets are verified by re-fetching and checking fields."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, title="Verified issue", priority="\U0001f30b Urgent",
                        size="\U0001f402 Medium", milestone="v0.10.0"),
        ])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        output = capsys.readouterr().out
        assert "VERIFY" in output
        assert "all fields confirmed" in output

    def test_declined_items_not_created(self, sync_mod, tmp_path, monkeypatch):
        """Items declined by the user are not created."""
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(1), github_item(2)])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "none")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 0

    def test_selective_approval(self, sync_mod, tmp_path, monkeypatch):
        """Only selected items are created when user enters specific numbers."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [github_item(1, title="First"), github_item(2, title="Second")],
        )
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "2")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        assert "Second" in jira.created[0]["fields"]["summary"]


# ---------------------------------------------------------------------------
# Dry-run mode
# ---------------------------------------------------------------------------


class TestDryRun:

    def test_no_jira_writes(self, sync_mod, tmp_path, monkeypatch):
        """Dry-run mode does not create tickets, assign engineers, or update mapping."""
        monkeypatch.setattr(sync_mod, "DRY_RUN", True)
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [
                github_item(1, linked_jira_keys=["MTA-100"]),
                github_item(2, title="New item"),
            ],
        )
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id=None)

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.edits) == 0
        assert len(jira.created) == 0
        mapping = _read_mapping(tmp_path)
        assert len(mapping["mappings"]) == 0


# ---------------------------------------------------------------------------
# Sprint audit (Jira -> GitHub reverse check)
# ---------------------------------------------------------------------------


class TestSprintAudit:

    def _sprint_issue(self, key, status, issue_type="Story", labels=None):
        """Build an issue dict as returned by jira_search for sprint JQL."""
        return {
            "key": key,
            "id": str(abs(hash(key))),
            "fields": {
                "summary": f"[test] {key}",
                "status": {"name": status, "id": "1"},
                "issuetype": {"name": issue_type},
                "labels": [{"name": l} for l in (labels or [])],
            },
        }

    def test_in_sync(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Sprint issue whose Jira status matches the GH board mapping reports consistent."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, repo="konveyor/tackle2-ui",
                        board_status="\U0001f3d7 In progress"),
        ])
        # Mapping links MTA-300 to the GitHub issue
        write_mapping(tmp_path, mappings=[
            _existing_mapping(1, "MTA-300", repo="konveyor/tackle2-ui"),
        ])

        jira = JiraAPIMock()
        jira.add_search_result("openSprints()", [
            self._sprint_issue("MTA-300", "In Progress"),
        ])
        monkeypatch.setattr("builtins.input", lambda: "none")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        output = capsys.readouterr().out
        assert "All sprint tickets consistent" in output

    def test_status_mismatch(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Sprint issue with Jira status not matching GH board is reported as mismatch."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, repo="konveyor/tackle2-ui",
                        board_status="\U0001f3d7 In progress"),
        ])
        # Mapping links MTA-300 to the GitHub issue
        write_mapping(tmp_path, mappings=[
            _existing_mapping(1, "MTA-300", repo="konveyor/tackle2-ui"),
        ])

        jira = JiraAPIMock()
        # Jira says New, but GH board "In progress" maps to "In Progress"
        jira.add_search_result("openSprints()", [
            self._sprint_issue("MTA-300", "New"),
        ])
        monkeypatch.setattr("builtins.input", lambda: "none")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        output = capsys.readouterr().out
        assert "MISMATCH" in output
        assert "MTA-300" in output
        assert "expected=In Progress" in output

    def test_orphan_via_mapping(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Sprint issue mapped to a GH URL not on the board is reported as orphan."""
        write_config(tmp_path)
        # Board has issue 99, but MTA-300 is mapped to issue 999 (not on board)
        write_github_data(tmp_path, [
            github_item(99, repo="konveyor/tackle2-hub"),
        ])
        write_mapping(tmp_path, mappings=[
            _existing_mapping(999, "MTA-300", repo="konveyor/tackle2-ui"),
        ])

        jira = JiraAPIMock()
        jira.add_search_result("openSprints()", [
            self._sprint_issue("MTA-300", "New"),
        ])
        monkeypatch.setattr("builtins.input", lambda: "none")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        output = capsys.readouterr().out
        assert "ORPHAN" in output
        assert "MTA-300" in output

    def test_unlinked_ticket(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Sprint issue with no mapping at all is reported as unlinked."""
        write_config(tmp_path)
        write_github_data(tmp_path, [])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        jira.add_search_result("openSprints()", [
            self._sprint_issue("MTA-300", "To Do"),
        ])
        monkeypatch.setattr("builtins.input", lambda: "none")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        output = capsys.readouterr().out
        assert "INFO" in output
        assert "MTA-300" in output
        assert "unlinked" in output


# ---------------------------------------------------------------------------
# Full sync (all categories together)
# ---------------------------------------------------------------------------


class TestFullSync:

    def test_all_categories_processed(self, sync_mod, tmp_path, monkeypatch):
        """A sync with linked, mapped, and new items processes all correctly."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [
                github_item(1, linked_jira_keys=["MTA-100"]),
                github_item(2, board_status="\U0001f3d7 In progress"),
                github_item(3, title="Brand new issue"),
            ],
        )
        write_mapping(tmp_path, mappings=[_existing_mapping(2, "MTA-200")])

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="New", assignee_id=None)
        jira.add_issue("MTA-200", status="New")
        jira.add_transitions("MTA-200", [{"id": "21", "to": "In Progress"}])
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        # Linked: engineer assigned to MTA-100
        assert any(k == "MTA-100" for k, _ in jira.edits)
        # Mapped: MTA-200 transitioned to In Progress
        assert ("MTA-200", "21") in jira.transitioned
        # New: one ticket created
        assert len(jira.created) == 1
        # Mapping has: pre-existing (item 2) + linked (item 1) + new (item 3)
        mapping = _read_mapping(tmp_path)
        assert len(mapping["mappings"]) == 3


# ---------------------------------------------------------------------------
# Remote links and Google Sheets
# ---------------------------------------------------------------------------


class TestRemoteLinkAndSheets:

    def test_remote_link_added_on_creation(self, sync_mod, tmp_path, monkeypatch):
        """Creating a Jira ticket adds a remote link to the GitHub issue."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(42, repo="konveyor/tackle2-ui", title="New feature"),
        ])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        assert len(jira.remote_links) == 1
        key, link_obj = jira.remote_links[0]
        assert key == "MTA-500"
        assert link_obj["url"] == "https://github.com/konveyor/tackle2-ui/issues/42"
        assert "tackle2-ui#42" in link_obj["title"]

    def test_sheets_row_appended_on_creation(self, sync_mod, tmp_path, monkeypatch):
        """Creating a Jira ticket appends a row to Google Sheets."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(42, repo="konveyor/tackle2-ui", title="New feature",
                        board_status="\U0001f3d7 In progress"),
        ])
        write_mapping(tmp_path)

        sheets = SheetsMock.install(sync_mod, monkeypatch)
        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(sheets.appended) == 1
        github_id, jira_key, status, jira_status, fields = sheets.appended[0]
        assert github_id == "tackle2-ui#42"
        assert jira_key == "MTA-500"
        assert status == "\U0001f3d7 In progress"
        assert jira_status == "In Progress"
        assert fields["engineer"] == "Alice Developer"
        assert fields["jira_type"] == "Story"
        assert fields["sync_source"] == "auto"

    def test_sheets_fields_on_linked_item(self, sync_mod, tmp_path, monkeypatch):
        """A linked item appends a Sheets row with all field data."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"],
                        priority="\U0001f30b Urgent", size="\U0001f402 Medium",
                        milestone="v0.10.0"),
        ])
        write_mapping(tmp_path)

        sheets = SheetsMock.install(sync_mod, monkeypatch)
        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id=None)

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(sheets.appended) == 1
        _, _, _, _, fields = sheets.appended[0]
        assert fields["engineer"] == "Alice Developer"
        assert fields["jira_type"] == "Story"
        assert fields["story_points"] == 8
        assert fields["priority"] == "Blocker"
        assert fields["fix_version"] == "MTA 8.2.0"
        assert fields["sync_source"] == "linked"
        assert fields["github_size"] == "\U0001f402 Medium"
        assert fields["github_priority"] == "\U0001f30b Urgent"
        assert fields["github_milestone"] == "v0.10.0"

    def test_sheets_update_includes_fields(self, sync_mod, tmp_path, monkeypatch):
        """Bulk update writes mutable fields to existing sheet rows."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress",
                        priority="\U0001f3d4 High", size="\U0001f407 Small"),
        ])
        write_mapping(tmp_path, mappings=[_existing_mapping(1, "MTA-200")])

        sheets = SheetsMock.install(sync_mod, monkeypatch)
        gs = sync_mod.google_sheets
        monkeypatch.setattr(gs, "read_all_rows", lambda *a: [
            {"github_issue_id": "tackle2-hub#1", "jira_issue_id": "MTA-200"},
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(sheets.updated) == 1
        _, _, _, update_fields = sheets.updated[0]
        assert update_fields["engineer"] == "Alice Developer"
        assert update_fields["story_points"] == 5
        assert update_fields["priority"] == "Major"
        assert update_fields["github_size"] == "\U0001f407 Small"
        assert update_fields["github_priority"] == "\U0001f3d4 High"

    def test_no_remote_link_or_sheets_on_decline(self, sync_mod, tmp_path, monkeypatch):
        """Declined items get no remote link or Sheets write."""
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(1)])
        write_mapping(tmp_path)

        sheets = SheetsMock.install(sync_mod, monkeypatch)
        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "none")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.remote_links) == 0
        assert len(sheets.appended) == 0

    def test_no_remote_link_or_sheets_in_dry_run(self, sync_mod, tmp_path, monkeypatch):
        """Dry-run mode does not create remote links or Sheets rows."""
        monkeypatch.setattr(sync_mod, "DRY_RUN", True)
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(1)])
        write_mapping(tmp_path)

        sheets = SheetsMock.install(sync_mod, monkeypatch)
        jira = JiraAPIMock()

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.remote_links) == 0
        assert len(sheets.appended) == 0

    def test_sheets_not_configured(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Sync works without Google Sheets env vars configured."""
        monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_JSON", raising=False)
        monkeypatch.delenv("GOOGLE_SHEET_ID", raising=False)
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, title="New feature"),
        ])
        write_mapping(tmp_path)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        output = capsys.readouterr().out
        assert "Google Sheets not configured" in output
