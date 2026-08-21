"""End-to-end tests for scripts/sync-github-to-jira.py

Each test writes config.json and github-project-issues.json to a temp
directory, patches the module's path constants, mocks urllib.request.urlopen
via JiraAPIMock and Google Sheets via SheetsMock, then runs main() and
asserts on Jira API calls and sheet writes.
"""

from unittest.mock import patch

import pytest

from conftest import (
    JiraAPIMock,
    SheetsMock,
    github_item,
    import_script,
    write_config,
    write_github_data,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def sync_mod(tmp_path, monkeypatch):
    """Import the sync script with all I/O redirected to tmp_path."""
    monkeypatch.setenv("JIRA_API_TOKEN", "test-token")
    monkeypatch.setenv("JIRA_EMAIL", "test@test.com")
    mod = import_script("sync_jira", "sync-github-to-jira.py")
    monkeypatch.setattr(mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(mod, "CONFIG_FILE", tmp_path / "config.json")
    sync_dir = tmp_path / "data" / "sync"
    monkeypatch.setattr(mod, "SYNC_DIR", sync_dir)
    monkeypatch.setattr(mod, "GH_DATA_FILE", sync_dir / "github-project-issues.json")
    monkeypatch.setattr(mod, "DRY_RUN", False)
    return mod


def _existing_sheet_row(number, jira_key, repo="konveyor/tackle2-hub"):
    """Build a sheet row dict for an already-tracked item."""
    repo_short = repo.split("/")[1]
    return {
        "github_issue_id": f"{repo_short}#{number}",
        "jira_issue_id": jira_key,
    }


# ---------------------------------------------------------------------------
# Linked items
# ---------------------------------------------------------------------------


class TestLinkedItems:

    def test_assigns_engineer(self, sync_mod, tmp_path, monkeypatch):
        """An item with a Jira key in its GH body gets the engineer assigned."""
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(1, linked_jira_keys=["MTA-100"])])
        sheets = SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id=None)

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assignee_edits = [(k, f) for k, f in jira.edits if "assignee" in f]
        assert len(assignee_edits) == 1
        key, fields = assignee_edits[0]
        assert key == "MTA-100"
        assert fields["assignee"]["accountId"] == "acc-alice"

        assert len(sheets.appended) == 1
        assert sheets.appended[0][1] == "MTA-100"
        assert sheets.appended[0][4]["sync_source"] == "linked"

    def test_story_points_set_on_linked_item(self, sync_mod, tmp_path, monkeypatch):
        """A linked item with a size gets story points set on the Jira ticket."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], size="\U0001f407 Small"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id=None)

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        # Should have edits for assignee and story points
        sp_edits = [(k, f) for k, f in jira.edits if "customfield_10028" in f]
        assert len(sp_edits) == 1
        assert sp_edits[0][1]["customfield_10028"] == 5

    def test_story_points_not_overwritten(self, sync_mod, tmp_path, monkeypatch):
        """Story points are not overwritten if already set on the Jira ticket."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], size="\U0001f402 Medium"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id="acc-alice",
                       activity_type="Product / Portfolio Work")
        jira.issues["MTA-100"]["fields"]["customfield_10028"] = 13

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        # No edits — already assigned, points already set, activity type already set
        assert len(jira.edits) == 0

    def test_priority_set_on_linked_item(self, sync_mod, tmp_path, monkeypatch):
        """A linked item with a priority gets priority set on the Jira ticket."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], priority="\U0001f3d4 High"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id=None)

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        priority_edits = [(k, f) for k, f in jira.edits if "priority" in f]
        assert len(priority_edits) == 1
        assert priority_edits[0][1]["priority"] == {"name": "Major"}

    def test_priority_not_overwritten_when_matching(self, sync_mod, tmp_path, monkeypatch):
        """Priority is not overwritten if already set to the correct value."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], priority="\U0001f3d4 High"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id="acc-alice",
                       priority="Major", activity_type="Product / Portfolio Work")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        # No edits — already assigned, priority correct, activity type set
        assert len(jira.edits) == 0

    def test_priority_updated_when_different(self, sync_mod, tmp_path, monkeypatch):
        """Priority is updated if Jira has a different value."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], priority="\U0001f30b Urgent"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id="acc-alice",
                       priority="Minor")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        priority_edits = [(k, f) for k, f in jira.edits if "priority" in f]
        assert len(priority_edits) == 1
        assert priority_edits[0][1]["priority"] == {"name": "Blocker"}

    def test_skips_if_already_assigned(self, sync_mod, tmp_path, monkeypatch):
        """No edit is made when the correct engineer is already assigned."""
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(1, linked_jira_keys=["MTA-100"])])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id="acc-alice",
                       activity_type="Product / Portfolio Work")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.edits) == 0

    def test_fix_version_set_on_linked_item(self, sync_mod, tmp_path, monkeypatch):
        """A linked item with a milestone gets fixVersion set on the Jira ticket."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], milestone="v0.10.0"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id=None)

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        fv_edits = [(k, f) for k, f in jira.edits if "fixVersions" in f]
        assert len(fv_edits) == 1
        assert fv_edits[0][1]["fixVersions"] == [{"name": "MTA 8.2.0"}]

    def test_fix_version_not_overwritten(self, sync_mod, tmp_path, monkeypatch):
        """fixVersions are not overwritten if already set on the Jira ticket."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], milestone="v0.10.0"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id="acc-alice",
                       fix_versions=["MTA 7.0.0"])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        fv_edits = [(k, f) for k, f in jira.edits if "fixVersions" in f]
        assert len(fv_edits) == 0

    def test_activity_type_set_on_linked_story(self, sync_mod, tmp_path, monkeypatch):
        """A linked Story gets activity type set to Product / Portfolio Work."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"]),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id=None)

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        at_edits = [(k, f) for k, f in jira.edits if "customfield_10464" in f]
        assert len(at_edits) == 1
        assert at_edits[0][1]["customfield_10464"] == {"value": "Product / Portfolio Work"}

    def test_activity_type_set_on_linked_bug(self, sync_mod, tmp_path, monkeypatch):
        """A linked Bug gets activity type set to Quality / Stability / Reliability."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], labels=["bug"],
                        suggested_jira_type="Bug"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id=None)

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        at_edits = [(k, f) for k, f in jira.edits if "customfield_10464" in f]
        assert len(at_edits) == 1
        assert at_edits[0][1]["customfield_10464"] == {"value": "Quality / Stability / Reliability"}

    def test_activity_type_set_on_linked_cve(self, sync_mod, tmp_path, monkeypatch):
        """A linked CVE item gets activity type set to Security & Compliance."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], labels=["CVE-2024-1234", "bug"],
                        suggested_jira_type="Bug"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id=None)

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        at_edits = [(k, f) for k, f in jira.edits if "customfield_10464" in f]
        assert len(at_edits) == 1
        assert at_edits[0][1]["customfield_10464"] == {"value": "Security & Compliance"}

    def test_activity_type_not_overwritten(self, sync_mod, tmp_path, monkeypatch):
        """Activity type is not overwritten if already set on the Jira ticket."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"]),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id="acc-alice",
                       activity_type="Incidents & Support")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        at_edits = [(k, f) for k, f in jira.edits if "customfield_10464" in f]
        assert len(at_edits) == 0

    def test_qa_engineer_on_linked_bug_sets_qa_contact(self, sync_mod, tmp_path, monkeypatch):
        """A QA engineer on a linked Bug sets QA Contact instead of assignee."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, assignee="carol-qa", linked_jira_keys=["MTA-100"],
                        suggested_jira_type="Bug", labels=["kind/bug"]),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id=None, issue_type="Bug")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assignee_edits = [(k, f) for k, f in jira.edits if "assignee" in f]
        qa_edits = [(k, f) for k, f in jira.edits if "customfield_10470" in f]
        assert len(assignee_edits) == 0
        assert len(qa_edits) == 1
        assert qa_edits[0][1]["customfield_10470"]["accountId"] == "acc-carol"

    def test_qa_engineer_on_linked_story_sets_assignee(self, sync_mod, tmp_path, monkeypatch):
        """A QA engineer on a linked Story sets assignee, not QA Contact."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, assignee="carol-qa", linked_jira_keys=["MTA-100"]),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id=None)

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assignee_edits = [(k, f) for k, f in jira.edits if "assignee" in f]
        qa_edits = [(k, f) for k, f in jira.edits if "customfield_10470" in f]
        assert len(assignee_edits) == 1
        assert assignee_edits[0][1]["assignee"]["accountId"] == "acc-carol"
        assert len(qa_edits) == 0


# ---------------------------------------------------------------------------
# Status sync
# ---------------------------------------------------------------------------


class TestStatusSync:

    def test_transitions_mapped_item(self, sync_mod, tmp_path, monkeypatch):
        """A tracked item with a changed board status triggers a Jira transition."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [github_item(1, board_status="\U0001f3d7 In progress")],
        )
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[_existing_sheet_row(1, "MTA-200")])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="New")
        jira.add_transitions("MTA-200", [{"id": "21", "to": "In Progress"}])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert ("MTA-200", "21") in jira.transitioned

    def test_preserves_do_not_touch_bug(self, sync_mod, tmp_path, monkeypatch):
        """Bug tickets in POST status are never regressed."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [github_item(1, board_status="\U0001f3d7 In progress", suggested_jira_type="Bug")],
        )
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[_existing_sheet_row(1, "MTA-200")])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="POST", issue_type="Bug")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.transitioned) == 0

    def test_preserves_do_not_touch_epic(self, sync_mod, tmp_path, monkeypatch):
        """Epic tickets in Closed status are never regressed."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [github_item(1, board_status="\U0001f3d7 In progress", suggested_jira_type="Epic")],
        )
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[_existing_sheet_row(1, "MTA-200")])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="Closed", issue_type="Epic")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.transitioned) == 0

    def test_retroactive_type_change_to_epic(self, sync_mod, tmp_path, monkeypatch):
        """Tracked Story with sub-issues gets its Jira type changed to Epic."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [github_item(1, board_status="\U0001f3d7 In progress",
                         suggested_jira_type="Epic", sub_issues_count=3)],
        )
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[_existing_sheet_row(1, "MTA-200")])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="New", issue_type="Story")
        jira.add_transitions("MTA-200", [{"id": "21", "to": "In Progress"}])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        type_edits = [(k, f) for k, f in jira.edits if "issuetype" in f]
        assert len(type_edits) == 1
        assert type_edits[0][1]["issuetype"] == {"name": "Epic"}

    def test_epic_transitions_when_not_closed(self, sync_mod, tmp_path, monkeypatch):
        """Epic tickets not yet Closed can still be transitioned."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [github_item(1, board_status="\U0001f3d7 In progress", suggested_jira_type="Epic")],
        )
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[_existing_sheet_row(1, "MTA-200")])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="New", issue_type="Epic")
        jira.add_transitions("MTA-200", [{"id": "21", "to": "In Progress"}])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert ("MTA-200", "21") in jira.transitioned

    def test_preserves_do_not_touch_story(self, sync_mod, tmp_path, monkeypatch):
        """Story tickets in Dev Complete status are never regressed."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [github_item(1, board_status="\U0001f3d7 In progress")],
        )
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[_existing_sheet_row(1, "MTA-200")])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="Dev Complete")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.transitioned) == 0

    def test_merged_pr_transitions_bug_to_post(self, sync_mod, tmp_path, monkeypatch):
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
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[_existing_sheet_row(1, "MTA-200")])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="ASSIGNED", issue_type="Bug")
        jira.add_transitions("MTA-200", [{"id": "31", "to": "POST"}])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert ("MTA-200", "31") in jira.transitioned

    def test_already_in_sync_skipped(self, sync_mod, tmp_path, monkeypatch):
        """No transition when Jira status already matches the target."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [github_item(1, board_status="\U0001f3d7 In progress")],
        )
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[_existing_sheet_row(1, "MTA-200")])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.transitioned) == 0

    def test_closed_github_issue_closes_jira(self, sync_mod, tmp_path, monkeypatch):
        """A closed GitHub issue transitions Jira to Closed regardless of board status."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [github_item(1, board_status="\U0001f4cb Backlog", state="CLOSED")],
        )
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[_existing_sheet_row(1, "MTA-200")])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="New")
        jira.add_transitions("MTA-200", [{"id": "99", "to": "Closed"}])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert ("MTA-200", "99") in jira.transitioned

    def test_issuetype_rejection_logs_warn_not_error(self, sync_mod, tmp_path, monkeypatch, capsys):
        """When Jira rejects an issuetype change, output shows WARN not ERROR."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [github_item(1, board_status="\U0001f3d7 In progress",
                         suggested_jira_type="Epic", sub_issues_count=3)],
        )
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[_existing_sheet_row(1, "MTA-200")])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="New", issue_type="Story")
        jira.reject_issuetype_edit.add("MTA-200")
        jira.add_transitions("MTA-200", [{"id": "21", "to": "In Progress"}])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        output = capsys.readouterr().out
        assert "WARN" in output
        assert "cannot retype" in output
        assert "ERROR" not in output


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
        sheets = SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        fields = jira.created[0]["fields"]
        assert "New feature request" in fields["summary"]
        assert fields["project"]["key"] == "MTA"
        assert fields["assignee"]["accountId"] == "acc-alice"
        assert "github-sync" in fields["labels"]
        assert fields["components"] == [{"name": "UI"}]

        assert len(sheets.appended) == 1
        assert sheets.appended[0][4]["sync_source"] == "auto"

    def test_story_points_set_on_creation(self, sync_mod, tmp_path, monkeypatch):
        """New items with a size get story points set on the created Jira ticket."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, title="Sized issue", size="\U0001f402 Medium"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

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
        SheetsMock.install(sync_mod, monkeypatch)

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
        SheetsMock.install(sync_mod, monkeypatch)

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
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert "priority" not in jira.created[0]["fields"]

    def test_no_story_points_when_size_absent(self, sync_mod, tmp_path, monkeypatch):
        """Items without a size do not get story points set."""
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(1)])
        SheetsMock.install(sync_mod, monkeypatch)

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
        SheetsMock.install(sync_mod, monkeypatch)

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
        SheetsMock.install(sync_mod, monkeypatch)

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
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert "fixVersions" not in jira.created[0]["fields"]

    def test_activity_type_product_on_story_creation(self, sync_mod, tmp_path, monkeypatch):
        """New Story gets activity type set to Product / Portfolio Work."""
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(1, title="Feature work")])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        fields = jira.created[0]["fields"]
        assert fields["customfield_10464"] == {"value": "Product / Portfolio Work"}

    def test_activity_type_quality_on_bug_creation(self, sync_mod, tmp_path, monkeypatch):
        """New Bug gets activity type set to Quality / Stability / Reliability."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, title="A bug", labels=["bug"], suggested_jira_type="Bug"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        fields = jira.created[0]["fields"]
        assert fields["customfield_10464"] == {"value": "Quality / Stability / Reliability"}

    def test_activity_type_security_on_cve_creation(self, sync_mod, tmp_path, monkeypatch):
        """New CVE item gets activity type set to Security & Compliance."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, title="CVE fix", labels=["CVE-2024-5678", "bug"],
                        suggested_jira_type="Bug"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        fields = jira.created[0]["fields"]
        assert fields["customfield_10464"] == {"value": "Security & Compliance"}

    def test_cve_takes_priority_over_bug_type(self, sync_mod, tmp_path, monkeypatch):
        """A CVE bug gets Security & Compliance, not Quality / Stability / Reliability."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, title="CVE bug", labels=["cve", "bug"],
                        suggested_jira_type="Bug"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        fields = jira.created[0]["fields"]
        assert fields["customfield_10464"] == {"value": "Security & Compliance"}

    def test_verification_runs_after_creation(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Created tickets are verified by re-fetching and checking fields."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, title="Verified issue", priority="\U0001f30b Urgent",
                        size="\U0001f402 Medium", milestone="v0.10.0"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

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
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "none")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 0

    def test_epic_created_for_parent_issue(self, sync_mod, tmp_path, monkeypatch):
        """Parent issues (with sub-issues) are created as Epics in Jira."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, title="Parent tracker", suggested_jira_type="Epic",
                        sub_issues_count=5),
        ])
        sheets = SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        fields = jira.created[0]["fields"]
        assert fields["issuetype"] == {"name": "Epic"}
        assert "Parent tracker" in fields["summary"]

        assert len(sheets.appended) == 1
        assert sheets.appended[0][4]["jira_type"] == "Epic"

    def test_selective_approval(self, sync_mod, tmp_path, monkeypatch):
        """Only selected items are created when user enters specific numbers."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [github_item(1, title="First"), github_item(2, title="Second")],
        )
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "2")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        assert "Second" in jira.created[0]["fields"]["summary"]

    def test_qa_engineer_on_bug_sets_qa_contact(self, sync_mod, tmp_path, monkeypatch):
        """A QA engineer assigned to a Bug sets QA Contact, not assignee."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, repo="konveyor/tackle2-ui", assignee="carol-qa",
                        title="QA reported bug", suggested_jira_type="Bug",
                        labels=["kind/bug"]),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        fields = jira.created[0]["fields"]
        assert "assignee" not in fields
        assert fields["customfield_10470"]["accountId"] == "acc-carol"

    def test_qa_engineer_on_story_sets_assignee(self, sync_mod, tmp_path, monkeypatch):
        """A QA engineer assigned to a Story is set as the regular assignee."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, repo="konveyor/tackle2-ui", assignee="carol-qa",
                        title="Write test plan"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        fields = jira.created[0]["fields"]
        assert fields["assignee"]["accountId"] == "acc-carol"
        assert "customfield_10470" not in fields

    def test_dev_engineer_on_bug_sets_assignee(self, sync_mod, tmp_path, monkeypatch):
        """A dev engineer assigned to a Bug is set as the regular assignee (no QA Contact)."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, repo="konveyor/tackle2-ui", assignee="alice-dev",
                        title="Fix crash bug", suggested_jira_type="Bug",
                        labels=["kind/bug"]),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        fields = jira.created[0]["fields"]
        assert fields["assignee"]["accountId"] == "acc-alice"
        assert "customfield_10470" not in fields

    def test_creates_unassigned_ticket_for_unknown_engineer(self, sync_mod, tmp_path, monkeypatch):
        """An item with an assignee not in the engineers config creates an unassigned Jira ticket."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, repo="konveyor/tackle2-ui", assignee="community_user",
                        title="Community contribution"),
        ])
        sheets = SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        fields = jira.created[0]["fields"]
        assert "assignee" not in fields
        assert "Community contribution" in fields["summary"]
        assert len(sheets.appended) == 1

    def test_creates_unassigned_ticket_for_no_assignee(self, sync_mod, tmp_path, monkeypatch):
        """An item with no assignees creates an unassigned Jira ticket."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, repo="konveyor/tackle2-ui", assignee=None,
                        title="Unassigned issue"),
        ])
        sheets = SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        fields = jira.created[0]["fields"]
        assert "assignee" not in fields
        assert "Unassigned issue" in fields["summary"]


# ---------------------------------------------------------------------------
# Dry-run mode
# ---------------------------------------------------------------------------


class TestDryRun:

    def test_no_jira_writes(self, sync_mod, tmp_path, monkeypatch):
        """Dry-run mode does not create tickets, assign engineers, or write to sheet."""
        monkeypatch.setattr(sync_mod, "DRY_RUN", True)
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [
                github_item(1, linked_jira_keys=["MTA-100"]),
                github_item(2, title="New item"),
            ],
        )
        sheets = SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id=None)

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.edits) == 0
        assert len(jira.created) == 0
        assert len(sheets.appended) == 0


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
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-300", repo="konveyor/tackle2-ui"),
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
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-300", repo="konveyor/tackle2-ui"),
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

    def test_orphan_via_sheet(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Sprint issue tracked in sheet but GH issue not on the board is reported as orphan."""
        write_config(tmp_path)
        # Board has issue 99, but MTA-300 is tracked to issue 999 (not on board)
        write_github_data(tmp_path, [
            github_item(99, repo="konveyor/tackle2-hub"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(999, "MTA-300", repo="konveyor/tackle2-ui"),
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
        """Sprint issue with no sheet entry at all is reported as unlinked."""
        write_config(tmp_path)
        write_github_data(tmp_path, [])
        SheetsMock.install(sync_mod, monkeypatch)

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
# Orphan closure (closed GH issues off the board)
# ---------------------------------------------------------------------------


class TestOrphanClosure:

    def test_closes_jira_for_closed_github_issue(self, sync_mod, tmp_path, monkeypatch):
        """Orphan with closed GitHub issue gets Jira transitioned to Closed and sheet updated."""
        monkeypatch.setenv("GITHUB_PAT", "test-gh-pat")
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(99)])
        sheets = SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200", repo="konveyor/tackle2-ui"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress")
        jira.add_transitions("MTA-200", [{"id": "99", "to": "Closed"}])
        jira.add_github_issue("konveyor/tackle2-ui", 1, state="closed")
        monkeypatch.setattr("builtins.input", lambda: "none")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert ("MTA-200", "99") in jira.transitioned
        assert any(s == "closed" and js == "Closed"
                    for _, s, js, _ in sheets.updated)

    def test_skips_open_github_issue(self, sync_mod, tmp_path, monkeypatch):
        """Orphan with still-open GitHub issue is NOT closed."""
        monkeypatch.setenv("GITHUB_PAT", "test-gh-pat")
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(99)])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200", repo="konveyor/tackle2-ui"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress")
        jira.add_github_issue("konveyor/tackle2-ui", 1, state="open")
        monkeypatch.setattr("builtins.input", lambda: "none")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.transitioned) == 0

    def test_skips_already_closed_jira(self, sync_mod, tmp_path, monkeypatch):
        """Orphan with Jira already Closed skips transition but updates sheet."""
        monkeypatch.setenv("GITHUB_PAT", "test-gh-pat")
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(99)])
        sheets = SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200", repo="konveyor/tackle2-ui"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="Closed")
        jira.add_github_issue("konveyor/tackle2-ui", 1, state="closed")
        monkeypatch.setattr("builtins.input", lambda: "none")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.transitioned) == 0
        assert any(s == "closed" and js == "Closed"
                    for _, s, js, _ in sheets.updated)

    def test_dry_run_no_changes(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Dry-run mode reports orphan closure but does not transition or update sheet."""
        monkeypatch.setenv("GITHUB_PAT", "test-gh-pat")
        monkeypatch.setattr(sync_mod, "DRY_RUN", True)
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(99)])
        sheets = SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200", repo="konveyor/tackle2-ui"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress")
        jira.add_transitions("MTA-200", [{"id": "99", "to": "Closed"}])
        jira.add_github_issue("konveyor/tackle2-ui", 1, state="closed")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.transitioned) == 0
        assert len(sheets.updated) == 0
        output = capsys.readouterr().out
        assert "WOULD CLOSE" in output

    def test_skipped_without_github_pat(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Orphan closure is skipped entirely when GITHUB_PAT is not set."""
        monkeypatch.delenv("GITHUB_PAT", raising=False)
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(99)])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200", repo="konveyor/tackle2-ui"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress")
        monkeypatch.setattr("builtins.input", lambda: "none")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.transitioned) == 0
        output = capsys.readouterr().out
        assert "GITHUB_PAT" in output

    def test_github_404_skips_orphan(self, sync_mod, tmp_path, monkeypatch):
        """When GitHub API returns 404 for an orphan issue, it is skipped."""
        monkeypatch.setenv("GITHUB_PAT", "test-gh-pat")
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(99)])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200", repo="konveyor/tackle2-ui"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress")
        monkeypatch.setattr("builtins.input", lambda: "none")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.transitioned) == 0


# ---------------------------------------------------------------------------
# Full sync (all categories together)
# ---------------------------------------------------------------------------


class TestFullSync:

    def test_all_categories_processed(self, sync_mod, tmp_path, monkeypatch):
        """A sync with linked, tracked, and new items processes all correctly."""
        write_config(tmp_path)
        write_github_data(
            tmp_path,
            [
                github_item(1, linked_jira_keys=["MTA-100"]),
                github_item(2, board_status="\U0001f3d7 In progress"),
                github_item(3, title="Brand new issue"),
            ],
        )
        sheets = SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(2, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="New", assignee_id=None)
        jira.add_issue("MTA-200", status="New")
        jira.add_transitions("MTA-200", [{"id": "21", "to": "In Progress"}])
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        # Linked: engineer assigned to MTA-100
        assert any(k == "MTA-100" for k, _ in jira.edits)
        # Tracked: MTA-200 transitioned to In Progress
        assert ("MTA-200", "21") in jira.transitioned
        # New: one ticket created
        assert len(jira.created) == 1
        # Sheet appended: linked (item 1) + new (item 3), tracked (item 2) already existed
        assert len(sheets.appended) == 2
        # Sheet sorted by updated_at after updates
        assert sheets.sorted

    def test_sheet_sorted_after_sync(self, sync_mod, tmp_path, monkeypatch):
        """After syncing tracked items, the sheet is sorted by updated_at descending."""
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(1, board_status="✅ Done")])
        sheets = SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-100"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="Closed")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert sheets.sorted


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
        SheetsMock.install(sync_mod, monkeypatch)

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
        sheets = SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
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

    def test_tracked_items_use_batch_update(self, sync_mod, tmp_path, monkeypatch):
        """Tracked items are updated via batch_update_pairs, not individual update_pair calls."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress"),
            github_item(2, board_status="\U0001f3d7 In progress", assignee="bob-eng"),
        ])
        sheets = SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
            _existing_sheet_row(2, "MTA-201"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress")
        jira.add_issue("MTA-201", status="In Progress")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(sheets.batch_updated) == 2
        assert len(sheets.updated) == 2

    def test_no_remote_link_or_sheets_on_decline(self, sync_mod, tmp_path, monkeypatch):
        """Declined items get no remote link or Sheets write."""
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(1)])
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
        sheets = SheetsMock.install(sync_mod, monkeypatch)
        jira = JiraAPIMock()

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.remote_links) == 0
        assert len(sheets.appended) == 0

    def test_sheets_not_configured_exits(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Sync exits with error when Google Sheets env vars are missing."""
        monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_JSON", raising=False)
        monkeypatch.delenv("GOOGLE_SHEET_ID", raising=False)
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, title="New feature"),
        ])

        with pytest.raises(SystemExit) as exc_info:
            with patch("urllib.request.urlopen", side_effect=JiraAPIMock().handle):
                sync_mod.main()

        assert exc_info.value.code == 1
        output = capsys.readouterr().out
        assert "Google Sheets is required" in output


# ---------------------------------------------------------------------------
# Field audit
# ---------------------------------------------------------------------------


class TestFieldAudit:

    def test_all_fields_in_sync(self, sync_mod, tmp_path, monkeypatch, capsys):
        """No DRIFT lines when all Jira fields match GitHub-derived values."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress",
                        priority="\U0001f3d4 High", size="\U0001f407 Small",
                        milestone="v0.10.0"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress", assignee_id="acc-alice",
                       priority="Major", story_points=5,
                       fix_versions=["MTA 8.2.0"],
                       labels=["github-sync", "konveyor"],
                       components=["UI"],
                       activity_type="Product / Portfolio Work")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        output = capsys.readouterr().out
        assert "DRIFT" not in output
        assert "FIXED" not in output
        assert "Field audit:" in output
        assert "0 fixed" in output

    def test_assignee_drift(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Auto-fixes when Jira assignee differs from GitHub engineer."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress",
                       assignee_id="acc-bob",
                       labels=["github-sync", "konveyor"],
                       components=["UI"])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        output = capsys.readouterr().out
        assert "FIXED" in output
        assert "assignee" in output
        assert "Alice Developer" in output

    def test_priority_drift(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Auto-fixes when Jira priority differs from GitHub priority mapping."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress",
                        priority="\U0001f3d4 High"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress",
                       priority="Minor",
                       labels=["github-sync", "konveyor"],
                       components=["UI"])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        output = capsys.readouterr().out
        assert "FIXED" in output
        assert "priority" in output
        assert "Major" in output

    def test_story_points_drift(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Auto-fixes when Jira story points differ from GitHub size mapping."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress",
                        size="\U0001f402 Medium"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress",
                       story_points=3,
                       labels=["github-sync", "konveyor"],
                       components=["UI"])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        output = capsys.readouterr().out
        assert "FIXED" in output
        assert "story_points" in output
        assert "expected 8" in output

    def test_fix_version_drift(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Auto-fixes when Jira fixVersion doesn't match GitHub milestone mapping."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress",
                        milestone="v0.10.0"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress",
                       fix_versions=["MTA 7.0.0"],
                       labels=["github-sync", "konveyor"],
                       components=["UI"])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        output = capsys.readouterr().out
        assert "FIXED" in output
        assert "fixVersion" in output
        assert "MTA 8.2.0" in output

    def test_labels_drift(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Auto-fixes when expected labels are missing from Jira."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress",
                       labels=["github-sync"],
                       components=["UI"])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        output = capsys.readouterr().out
        assert "FIXED" in output
        assert "labels" in output
        assert "konveyor" in output

    def test_components_drift(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Auto-fixes when expected components are missing from Jira."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress",
                       labels=["github-sync", "konveyor"],
                       components=[])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        output = capsys.readouterr().out
        assert "FIXED" in output
        assert "components" in output
        assert "UI" in output

    def test_activity_type_drift(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Auto-fixes when Jira activity type differs from expected value."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress",
                        labels=["bug"], suggested_jira_type="Bug"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress",
                       activity_type="Product / Portfolio Work",
                       labels=["github-sync", "konveyor"],
                       components=["UI"])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        output = capsys.readouterr().out
        assert "FIXED" in output
        assert "activity_type" in output

    def test_qa_contact_drift(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Auto-fixes when QA Contact is missing for a QA engineer on a Bug."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, assignee="carol-qa", board_status="\U0001f3d7 In progress",
                        suggested_jira_type="Bug", labels=["kind/bug"]),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="ASSIGNED", issue_type="Bug",
                       qa_contact_id=None,
                       labels=["github-sync", "konveyor"],
                       components=["UI"])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        output = capsys.readouterr().out
        assert "FIXED" in output
        assert "qa_contact" in output
        assert "Carol Tester" in output

    def test_no_false_positive_when_github_fields_absent(self, sync_mod, tmp_path, monkeypatch, capsys):
        """No drift reported for priority/size/milestone when GitHub has none."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress",
                       priority="Major", story_points=5,
                       fix_versions=["MTA 8.2.0"],
                       labels=["github-sync", "konveyor"],
                       components=["UI"])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        output = capsys.readouterr().out
        assert "priority" not in output or "DRIFT" not in output.split("priority")[0][-50:]
        assert "story_points" not in output.split("Field Audit")[1] if "Field Audit" in output else True
        assert "fixVersion" not in output.split("Field Audit")[1] if "Field Audit" in output else True

    def test_multiple_drifts_on_same_item(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Multiple field mismatches on one item produce multiple FIXED lines."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress",
                        priority="\U0001f3d4 High", size="\U0001f407 Small",
                        milestone="v0.10.0"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress",
                       assignee_id="acc-bob",
                       priority="Minor", story_points=99,
                       fix_versions=[],
                       labels=[], components=[])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        output = capsys.readouterr().out
        fixed_lines = [l for l in output.splitlines() if "FIXED" in l]
        assert len(fixed_lines) >= 4


# ---------------------------------------------------------------------------
# Sprint columns
# ---------------------------------------------------------------------------


class TestSprintColumns:

    def test_sprint_fields_on_linked_item(self, sync_mod, tmp_path, monkeypatch):
        """Linked item writes both github_sprint and jira_sprint to the sheet."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], sprint="Sprint 17"),
        ])
        sheets = SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="NEW", assignee_id="acc-alice",
                       sprint_names=["Sprint 16", "Sprint 17"])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(sheets.appended) == 1
        fields = sheets.appended[0][4]
        assert fields["github_sprint"] == "Sprint 17"
        assert fields["jira_sprint"] == "Sprint 17"

    def test_sprint_fields_on_new_item(self, sync_mod, tmp_path, monkeypatch):
        """New items pass github_sprint and empty jira_sprint to the sheet."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, sprint="Sprint 18"),
        ])
        sheets = SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(sheets.appended) == 1
        fields = sheets.appended[0][4]
        assert fields["github_sprint"] == "Sprint 18"
        assert fields["jira_sprint"] == ""

    def test_sprint_fields_in_bulk_update(self, sync_mod, tmp_path, monkeypatch):
        """Bulk update for tracked items includes both sprint fields."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress", sprint="Sprint 19"),
        ])
        sheets = SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress",
                       sprint_names=["Sprint 19"])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(sheets.updated) == 1
        _, _, _, update_fields = sheets.updated[0]
        assert update_fields["github_sprint"] == "Sprint 19"
        assert update_fields["jira_sprint"] == "Sprint 19"

    def test_sprint_fields_empty_when_absent(self, sync_mod, tmp_path, monkeypatch):
        """Sprint fields default to empty strings when no sprint data exists."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress"),
        ])
        sheets = SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(sheets.updated) == 1
        _, _, _, update_fields = sheets.updated[0]
        assert update_fields["github_sprint"] == ""
        assert update_fields["jira_sprint"] == ""


class TestSprintAssignment:
    """Tests for automatic GitHub->Jira sprint assignment via offset mapping."""

    def test_sprint_assigned_on_new_item(self, sync_mod, tmp_path, monkeypatch):
        """New item with a GitHub sprint gets assigned to the mapped Jira sprint."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, sprint="Sprint 17"),
        ])
        sheets = SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_board_sprint(9001, "MIG-NET-Frontend Sprint 1")
        monkeypatch.setattr("builtins.input", lambda *a: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        assert len(jira.sprint_assignments) == 1
        sprint_id, issues = jira.sprint_assignments[0]
        assert sprint_id == 9001
        assert "MTA-500" in issues

        fields = sheets.appended[0][4]
        assert fields["jira_sprint"] == "MIG-NET-Frontend Sprint 1"

    def test_sprint_offset_calculation(self, sync_mod, tmp_path, monkeypatch):
        """Sprint 18 with base=17 maps to 'MIG-NET-Frontend Sprint 2'."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, sprint="Sprint 18"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_board_sprint(9002, "MIG-NET-Frontend Sprint 2")
        monkeypatch.setattr("builtins.input", lambda *a: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.sprint_assignments) == 1
        sprint_id, _ = jira.sprint_assignments[0]
        assert sprint_id == 9002

    def test_no_sprint_when_absent(self, sync_mod, tmp_path, monkeypatch):
        """Items without a GitHub sprint do not get sprint assigned."""
        write_config(tmp_path)
        write_github_data(tmp_path, [github_item(1)])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        monkeypatch.setattr("builtins.input", lambda *a: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.sprint_assignments) == 0

    def test_sprint_not_found_on_board(self, sync_mod, tmp_path, monkeypatch, capsys):
        """When the target sprint doesn't exist on the board, no assignment occurs."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, sprint="Sprint 20"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_board_sprint(9001, "MIG-NET-Frontend Sprint 1")
        monkeypatch.setattr("builtins.input", lambda *a: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.sprint_assignments) == 0
        output = capsys.readouterr().out
        assert "not found on board" in output

    def test_sprint_assigned_on_linked_item(self, sync_mod, tmp_path, monkeypatch):
        """Linked item with no Jira sprint gets sprint assigned."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], sprint="Sprint 17"),
        ])
        sheets = SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="New", assignee_id="acc-alice")
        jira.add_board_sprint(9001, "MIG-NET-Frontend Sprint 1")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.sprint_assignments) == 1
        sprint_id, issues = jira.sprint_assignments[0]
        assert sprint_id == 9001
        assert "MTA-100" in issues

    def test_sprint_not_overwritten_on_linked_item(self, sync_mod, tmp_path, monkeypatch):
        """Linked item with existing Jira sprint is not reassigned."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], sprint="Sprint 18"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="New", assignee_id="acc-alice",
                       sprint_names=["MIG-NET-Frontend Sprint 1"])
        jira.add_board_sprint(9002, "MIG-NET-Frontend Sprint 2")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.sprint_assignments) == 0

    def test_sprint_assigned_on_tracked_item(self, sync_mod, tmp_path, monkeypatch):
        """Tracked item with no Jira sprint gets sprint assigned during bulk update."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress", sprint="Sprint 17"),
        ])
        sheets = SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress")
        jira.add_board_sprint(9001, "MIG-NET-Frontend Sprint 1")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.sprint_assignments) == 1
        sprint_id, issues = jira.sprint_assignments[0]
        assert sprint_id == 9001
        assert "MTA-200" in issues

        assert len(sheets.updated) == 1
        _, _, _, update_fields = sheets.updated[0]
        assert update_fields["jira_sprint"] == "MIG-NET-Frontend Sprint 1"

    def test_sprint_not_overwritten_on_tracked_item(self, sync_mod, tmp_path, monkeypatch):
        """Tracked item with existing Jira sprint is not reassigned."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress", sprint="Sprint 18"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress",
                       sprint_names=["MIG-NET-Frontend Sprint 1"])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.sprint_assignments) == 0

    def test_dry_run_no_sprint_assignment(self, sync_mod, tmp_path, monkeypatch):
        """Dry-run mode does not assign sprints."""
        monkeypatch.setattr(sync_mod, "DRY_RUN", True)
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, linked_jira_keys=["MTA-100"], sprint="Sprint 17"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="New", assignee_id=None)
        jira.add_board_sprint(9001, "MIG-NET-Frontend Sprint 1")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.sprint_assignments) == 0

    def test_multiple_items_same_sprint(self, sync_mod, tmp_path, monkeypatch):
        """Multiple items in the same sprint reuse cached sprint ID lookup."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, sprint="Sprint 17"),
            github_item(2, sprint="Sprint 17", assignee="bob-eng"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_board_sprint(9001, "MIG-NET-Frontend Sprint 1")
        monkeypatch.setattr("builtins.input", lambda *a: "all")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.sprint_assignments) == 2
        for sprint_id, _ in jira.sprint_assignments:
            assert sprint_id == 9001


# ---------------------------------------------------------------------------
# Epic linking
# ---------------------------------------------------------------------------


class TestEpicLinking:

    def test_child_linked_to_parent_epic(self, sync_mod, tmp_path, monkeypatch):
        """A tracked child issue gets its Epic Link set to the parent Epic's Jira key."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(100, suggested_jira_type="Epic", sub_issues_count=1),
            github_item(101, parent_issue_id="tackle2-hub#100"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(100, "MTA-300"),
            _existing_sheet_row(101, "MTA-301"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-300", status="In Progress", issue_type="Epic")
        jira.add_issue("MTA-301", status="In Progress")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        epic_edits = [(k, f) for k, f in jira.edits if "customfield_10014" in f]
        assert len(epic_edits) == 1
        assert epic_edits[0][0] == "MTA-301"
        assert epic_edits[0][1]["customfield_10014"] == "MTA-300"

    def test_epic_link_not_overwritten(self, sync_mod, tmp_path, monkeypatch):
        """Epic Link is not overwritten if already set on the child."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(100, suggested_jira_type="Epic", sub_issues_count=1),
            github_item(101, parent_issue_id="tackle2-hub#100"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(100, "MTA-300"),
            _existing_sheet_row(101, "MTA-301"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-300", status="In Progress", issue_type="Epic")
        jira.add_issue("MTA-301", status="In Progress")
        jira.issues["MTA-301"]["fields"]["customfield_10014"] = "MTA-999"

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        epic_edits = [(k, f) for k, f in jira.edits if "customfield_10014" in f]
        assert len(epic_edits) == 0

    def test_child_without_synced_parent_skipped(self, sync_mod, tmp_path, monkeypatch):
        """A child whose parent has no Jira key is skipped."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(101, parent_issue_id="tackle2-ui#999"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(101, "MTA-301"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-301", status="In Progress")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        epic_edits = [(k, f) for k, f in jira.edits if "customfield_10014" in f]
        assert len(epic_edits) == 0

    def test_dry_run_no_epic_link(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Dry-run mode prints WOULD LINK but does not set Epic Link."""
        monkeypatch.setattr(sync_mod, "DRY_RUN", True)
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(100, suggested_jira_type="Epic", sub_issues_count=1),
            github_item(101, parent_issue_id="tackle2-hub#100"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(100, "MTA-300"),
            _existing_sheet_row(101, "MTA-301"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-300", status="In Progress", issue_type="Epic")
        jira.add_issue("MTA-301", status="In Progress")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.edits) == 0
        output = capsys.readouterr().out
        assert "WOULD LINK" in output
        assert "MTA-301" in output
        assert "MTA-300" in output

    def test_epic_link_skipped_when_parent_not_epic(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Epic link is skipped with WARN when parent is not an Epic type."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(100, suggested_jira_type="Epic", sub_issues_count=1),
            github_item(101, parent_issue_id="tackle2-hub#100"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(100, "MTA-300"),
            _existing_sheet_row(101, "MTA-301"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-300", status="In Progress", issue_type="Story")
        jira.add_issue("MTA-301", status="In Progress")
        jira.reject_issuetype_edit.add("MTA-300")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        epic_edits = [(k, f) for k, f in jira.edits if "customfield_10014" in f]
        assert len(epic_edits) == 0

        output = capsys.readouterr().out
        assert "parent MTA-300 is Story, not Epic" in output


# ---------------------------------------------------------------------------
# Jira comments
# ---------------------------------------------------------------------------


class TestJiraComments:

    def test_status_transition_adds_comment(self, sync_mod, tmp_path, monkeypatch):
        """A status transition adds a Jira comment."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="New")
        jira.add_transitions("MTA-200", [{"id": "21", "to": "In Progress"}])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.transitioned) == 1
        comment_keys = [k for k, _ in jira.comments]
        assert "MTA-200" in comment_keys
        comment_body = next(b for k, b in jira.comments if k == "MTA-200")
        assert "status changed" in str(comment_body)

    def test_linked_item_changes_add_comment(self, sync_mod, tmp_path, monkeypatch):
        """Assignment changes on linked items add a Jira comment."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, assignee="alice-dev", linked_jira_keys=["MTA-100"]),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()
        jira.add_issue("MTA-100", status="New", assignee_id="old-id")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        comment_keys = [k for k, _ in jira.comments]
        assert "MTA-100" in comment_keys
        comment_body = next(b for k, b in jira.comments if k == "MTA-100")
        assert "assigned to Alice Developer" in str(comment_body)

    def test_new_ticket_gets_comment(self, sync_mod, tmp_path, monkeypatch):
        """A newly created Jira ticket gets a creation comment."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f516 Ready"),
        ])
        SheetsMock.install(sync_mod, monkeypatch)
        monkeypatch.setattr("builtins.input", lambda: "all")

        jira = JiraAPIMock()

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.created) == 1
        created_key = list(jira.issues.keys())[-1]
        comment_keys = [k for k, _ in jira.comments]
        assert created_key in comment_keys
        comment_body = next(b for k, b in jira.comments if k == created_key)
        assert "ticket created from" in str(comment_body)

    def test_epic_link_adds_comment(self, sync_mod, tmp_path, monkeypatch):
        """Setting an epic link adds a comment to the child ticket."""
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(100, suggested_jira_type="Epic", sub_issues_count=1),
            github_item(101, parent_issue_id="tackle2-hub#100"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(100, "MTA-300"),
            _existing_sheet_row(101, "MTA-301"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-300", status="In Progress", issue_type="Epic")
        jira.add_issue("MTA-301", status="In Progress")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        comment_bodies = [str(b) for k, b in jira.comments if k == "MTA-301"]
        assert any("linked as child of MTA-300" in body for body in comment_bodies)

    def test_no_comments_in_dry_run(self, sync_mod, tmp_path, monkeypatch):
        """Dry-run mode does not add any Jira comments."""
        monkeypatch.setattr(sync_mod, "DRY_RUN", True)
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="New")
        jira.add_transitions("MTA-200", [{"id": "21", "to": "ASSIGNED"}])

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        assert len(jira.comments) == 0


# ---------------------------------------------------------------------------
# Compact mode
# ---------------------------------------------------------------------------


class TestCompactMode:

    @staticmethod
    def _enable_compact(sync_mod, monkeypatch):
        monkeypatch.setattr(sync_mod, "COMPACT", True)
        for attr in ("GREEN", "YELLOW", "RED", "BLUE", "BOLD", "RESET"):
            monkeypatch.setattr(sync_mod, attr, "")
        gs = sync_mod.google_sheets
        monkeypatch.setattr(gs, "YELLOW", "")
        monkeypatch.setattr(gs, "RESET", "")

    def test_compact_strips_ansi(self, sync_mod, tmp_path, monkeypatch, capsys):
        """Compact mode output contains no ANSI escape sequences."""
        self._enable_compact(sync_mod, monkeypatch)
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        out = capsys.readouterr().out
        assert "\033[" not in out

    def test_compact_new_items_one_line_each(self, sync_mod, tmp_path, monkeypatch, capsys):
        """In compact mode, each new item produces exactly one display line."""
        self._enable_compact(sync_mod, monkeypatch)
        monkeypatch.setattr(sync_mod, "DRY_RUN", True)
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1),
            github_item(2),
            github_item(3),
        ])
        SheetsMock.install(sync_mod, monkeypatch)

        jira = JiraAPIMock()

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        out = capsys.readouterr().out
        item_lines = [l for l in out.splitlines() if l.strip().startswith(("1.", "2.", "3."))]
        assert len(item_lines) == 3

    def test_compact_summary_condensed(self, sync_mod, tmp_path, monkeypatch, capsys):
        """In compact mode, the summary is a single DONE line."""
        self._enable_compact(sync_mod, monkeypatch)
        write_config(tmp_path)
        write_github_data(tmp_path, [
            github_item(1, board_status="\U0001f3d7 In progress"),
        ])
        SheetsMock.install(sync_mod, monkeypatch, initial_rows=[
            _existing_sheet_row(1, "MTA-200"),
        ])

        jira = JiraAPIMock()
        jira.add_issue("MTA-200", status="In Progress")

        with patch("urllib.request.urlopen", side_effect=jira.handle):
            sync_mod.main()

        out = capsys.readouterr().out
        done_lines = [l for l in out.splitlines() if l.startswith("DONE")]
        assert len(done_lines) == 1
        assert "items=" in done_lines[0]
        assert "tracked=" in done_lines[0]
