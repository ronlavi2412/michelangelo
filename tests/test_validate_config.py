"""Tests for scripts/validate-config.py

Each test writes a config.json to a temp directory, patches module paths,
and mocks API calls to verify validation logic.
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
def validate_mod(tmp_path, monkeypatch):
    """Import the validate script with I/O redirected to tmp_path."""
    monkeypatch.setenv("GITHUB_PAT", "ghp_test_token")
    monkeypatch.setenv("JIRA_API_TOKEN", "test_token")
    monkeypatch.setenv("JIRA_EMAIL", "test@example.com")
    mod = import_script("validate_config", "validate-config.py")
    monkeypatch.setattr(mod, "CONFIG_FILE", tmp_path / "config.json")
    return mod


@pytest.fixture(autouse=True)
def _reset_globals(validate_mod):
    """Clear error/warning lists between tests."""
    validate_mod.errors.clear()
    validate_mod.warnings.clear()


# ---------------------------------------------------------------------------
# GitHub API mock helpers
# ---------------------------------------------------------------------------

def _github_fields_response(status_options=None, priority_options=None, size_options=None):
    """Build a GraphQL response for the fields query."""
    fields = []
    if status_options is not None:
        fields.append({
            "name": "Status",
            "options": [{"name": s} for s in status_options],
        })
    if priority_options is not None:
        fields.append({
            "name": "Priority",
            "options": [{"name": p} for p in priority_options],
        })
    if size_options is not None:
        fields.append({
            "name": "Size",
            "options": [{"name": s} for s in size_options],
        })
    return {
        "data": {
            "organization": {
                "projectV2": {
                    "title": "Test Project",
                    "fields": {"nodes": fields},
                }
            }
        }
    }


def _jira_mock_handler(priorities=None, statuses_by_type=None, fields=None):
    """Build a urlopen side_effect that handles both GitHub GraphQL and Jira REST."""
    def handler(req, **kwargs):
        url = req.full_url if hasattr(req, "full_url") else str(req)

        if "api.github.com/graphql" in url:
            return MockHTTPResponse(_github_fields_response(
                status_options=["\U0001f4cb Backlog", "\U0001f516 Ready", "\U0001f3d7 In progress", "✅ Done"],
                priority_options=["\U0001f30b Urgent", "\U0001f3d4 High", "\U0001f3d5 Medium", "\U0001f3dd Low"],
                size_options=[
                    "\U0001f40b X-Large", "\U0001f991 Large", "\U0001f402 Medium",
                    "\U0001f407 Small", "\U0001f994 Tiny",
                ],
            ))

        if "/rest/api/3/priority" in url:
            plist = priorities or [
                {"name": "Blocker"}, {"name": "Critical"}, {"name": "Major"},
                {"name": "Normal"}, {"name": "Minor"}, {"name": "Trivial"},
            ]
            return MockHTTPResponse(plist)

        if "/rest/api/3/project/" in url and "/statuses" in url:
            types = statuses_by_type or [
                {"name": "Bug", "statuses": [
                    {"name": "New"}, {"name": "ASSIGNED"}, {"name": "POST"},
                    {"name": "ON_QA"}, {"name": "Closed"},
                ]},
                {"name": "Story", "statuses": [
                    {"name": "New"}, {"name": "To Do"}, {"name": "In Progress"},
                    {"name": "Dev Complete"}, {"name": "Closed"},
                ]},
                {"name": "Epic", "statuses": [
                    {"name": "New"}, {"name": "Refinement"}, {"name": "In Progress"},
                    {"name": "Closed"},
                ]},
            ]
            return MockHTTPResponse(types)

        if "/rest/api/3/field" in url:
            flist = fields or [
                {"id": "customfield_10020"}, {"id": "customfield_10014"},
                {"id": "customfield_10028"}, {"id": "customfield_10464"},
                {"id": "customfield_10470"}, {"id": "summary"}, {"id": "status"},
            ]
            return MockHTTPResponse(flist)

        return MockHTTPResponse({})

    return handler


# ---------------------------------------------------------------------------
# Structural checks
# ---------------------------------------------------------------------------


class TestStructuralValidation:

    def test_valid_config(self, validate_mod, tmp_path):
        write_config(tmp_path)
        config = validate_mod.load_config(tmp_path / "config.json")
        validate_mod.validate_structure(config)
        assert not validate_mod.errors

    def test_missing_top_level_keys(self, validate_mod, tmp_path):
        (tmp_path / "config.json").write_text(json.dumps({"github": {}}))
        config = validate_mod.load_config(tmp_path / "config.json")
        validate_mod.validate_structure(config)
        assert any("jira" in e for e in validate_mod.errors)
        assert any("engineers" in e for e in validate_mod.errors)

    def test_missing_github_keys(self, validate_mod, tmp_path):
        cfg = write_config(tmp_path)
        del cfg["github"]["org"]
        (tmp_path / "config.json").write_text(json.dumps(cfg))
        config = validate_mod.load_config(tmp_path / "config.json")
        validate_mod.validate_structure(config)
        assert any("github.org" in e for e in validate_mod.errors)

    def test_wrong_type_github_key(self, validate_mod, tmp_path):
        cfg = write_config(tmp_path)
        cfg["github"]["project_number"] = "not_a_number"
        (tmp_path / "config.json").write_text(json.dumps(cfg))
        config = validate_mod.load_config(tmp_path / "config.json")
        validate_mod.validate_structure(config)
        assert any("project_number" in e and "int" in e for e in validate_mod.errors)

    def test_invalid_custom_field_format(self, validate_mod, tmp_path):
        cfg = write_config(tmp_path)
        cfg["jira"]["sprint_field"] = "bad_field_id"
        (tmp_path / "config.json").write_text(json.dumps(cfg))
        config = validate_mod.load_config(tmp_path / "config.json")
        validate_mod.validate_structure(config)
        assert any("sprint_field" in e for e in validate_mod.errors)

    def test_null_custom_field_allowed(self, validate_mod, tmp_path):
        cfg = write_config(tmp_path)
        cfg["jira"]["qa_contact_field"] = None
        (tmp_path / "config.json").write_text(json.dumps(cfg))
        config = validate_mod.load_config(tmp_path / "config.json")
        validate_mod.validate_structure(config)
        assert not any("qa_contact_field" in e for e in validate_mod.errors)

    def test_engineer_missing_required_field(self, validate_mod, tmp_path):
        cfg = write_config(tmp_path)
        cfg["engineers"]["new-user"] = {"name": "New User"}
        (tmp_path / "config.json").write_text(json.dumps(cfg))
        config = validate_mod.load_config(tmp_path / "config.json")
        validate_mod.validate_structure(config)
        assert any("new-user" in e and "jira_account_id" in e for e in validate_mod.errors)

    def test_engineer_invalid_role(self, validate_mod, tmp_path):
        cfg = write_config(tmp_path)
        cfg["engineers"]["bad-role"] = {
            "name": "Test", "jira_account_id": "acc-test", "role": "manager"
        }
        (tmp_path / "config.json").write_text(json.dumps(cfg))
        config = validate_mod.load_config(tmp_path / "config.json")
        validate_mod.validate_structure(config)
        assert any("bad-role" in e and "manager" in e for e in validate_mod.errors)

    def test_empty_mapping_warns(self, validate_mod, tmp_path):
        cfg = write_config(tmp_path)
        cfg["jira"]["priority_mapping"] = {}
        (tmp_path / "config.json").write_text(json.dumps(cfg))
        config = validate_mod.load_config(tmp_path / "config.json")
        validate_mod.validate_structure(config)
        assert any("priority_mapping" in w and "empty" in w for w in validate_mod.warnings)


# ---------------------------------------------------------------------------
# GitHub field checks
# ---------------------------------------------------------------------------


class TestGitHubValidation:

    def test_all_fields_match(self, validate_mod, tmp_path):
        write_config(tmp_path)
        config = validate_mod.load_config(tmp_path / "config.json")
        gh_response = _github_fields_response(
            status_options=["\U0001f4cb Backlog", "\U0001f516 Ready", "\U0001f3d7 In progress", "✅ Done"],
            priority_options=["\U0001f30b Urgent", "\U0001f3d4 High", "\U0001f3d5 Medium", "\U0001f3dd Low"],
            size_options=[
                "\U0001f40b X-Large", "\U0001f991 Large", "\U0001f402 Medium",
                "\U0001f407 Small", "\U0001f994 Tiny",
            ],
        )
        with patch("urllib.request.urlopen", return_value=MockHTTPResponse(gh_response)):
            validate_mod.validate_github(config)
        assert not validate_mod.errors

    def test_missing_board_option(self, validate_mod, tmp_path):
        write_config(tmp_path)
        config = validate_mod.load_config(tmp_path / "config.json")
        gh_response = _github_fields_response(
            status_options=[
                "\U0001f4cb Backlog", "\U0001f516 Ready", "\U0001f3d7 In progress",
                "✅ Done", "New Column",
            ],
            priority_options=["\U0001f30b Urgent"],
            size_options=["\U0001f40b X-Large"],
        )
        with patch("urllib.request.urlopen", return_value=MockHTTPResponse(gh_response)):
            validate_mod.validate_github(config)
        assert any("New Column" in w for w in validate_mod.warnings)

    def test_stale_config_key(self, validate_mod, tmp_path):
        cfg = write_config(tmp_path)
        cfg["jira"]["priority_mapping"]["Nonexistent"] = "Major"
        (tmp_path / "config.json").write_text(json.dumps(cfg))
        config = validate_mod.load_config(tmp_path / "config.json")
        gh_response = _github_fields_response(
            status_options=["\U0001f4cb Backlog", "\U0001f516 Ready", "\U0001f3d7 In progress", "✅ Done"],
            priority_options=["\U0001f30b Urgent", "\U0001f3d4 High", "\U0001f3d5 Medium", "\U0001f3dd Low"],
            size_options=[
                "\U0001f40b X-Large", "\U0001f991 Large", "\U0001f402 Medium",
                "\U0001f407 Small", "\U0001f994 Tiny",
            ],
        )
        with patch("urllib.request.urlopen", return_value=MockHTTPResponse(gh_response)):
            validate_mod.validate_github(config)
        assert any("Nonexistent" in e and "Stale" in e for e in validate_mod.errors)

    def test_excluded_statuses_ignored(self, validate_mod, tmp_path):
        cfg = write_config(tmp_path)
        cfg["github"]["excluded_board_statuses"] = ["Testing"]
        (tmp_path / "config.json").write_text(json.dumps(cfg))
        config = validate_mod.load_config(tmp_path / "config.json")
        gh_response = _github_fields_response(
            status_options=[
                "\U0001f4cb Backlog", "\U0001f516 Ready", "\U0001f3d7 In progress",
                "✅ Done", "Testing",
            ],
            priority_options=["\U0001f30b Urgent", "\U0001f3d4 High", "\U0001f3d5 Medium", "\U0001f3dd Low"],
            size_options=[
                "\U0001f40b X-Large", "\U0001f991 Large", "\U0001f402 Medium",
                "\U0001f407 Small", "\U0001f994 Tiny",
            ],
        )
        with patch("urllib.request.urlopen", return_value=MockHTTPResponse(gh_response)):
            validate_mod.validate_github(config)
        assert not any("Testing" in w for w in validate_mod.warnings)
        assert not any("Testing" in e for e in validate_mod.errors)

    def test_synthetic_keys_excluded(self, validate_mod, tmp_path):
        """NEW and pr_merged are synthetic config keys, not board columns."""
        write_config(tmp_path)
        config = validate_mod.load_config(tmp_path / "config.json")
        gh_response = _github_fields_response(
            status_options=["\U0001f4cb Backlog", "\U0001f516 Ready", "\U0001f3d7 In progress", "✅ Done"],
            priority_options=["\U0001f30b Urgent", "\U0001f3d4 High", "\U0001f3d5 Medium", "\U0001f3dd Low"],
            size_options=[
                "\U0001f40b X-Large", "\U0001f991 Large", "\U0001f402 Medium",
                "\U0001f407 Small", "\U0001f994 Tiny",
            ],
        )
        with patch("urllib.request.urlopen", return_value=MockHTTPResponse(gh_response)):
            validate_mod.validate_github(config)
        assert not any("NEW" in e for e in validate_mod.errors)
        assert not any("pr_merged" in e for e in validate_mod.errors)

    def test_no_pat_skips_github(self, validate_mod, tmp_path, monkeypatch):
        monkeypatch.delenv("GITHUB_PAT", raising=False)
        write_config(tmp_path)
        config = validate_mod.load_config(tmp_path / "config.json")
        validate_mod.validate_github(config)
        assert any("GITHUB_PAT" in w for w in validate_mod.warnings)
        assert not validate_mod.errors

    def test_api_error_reports_error(self, validate_mod, tmp_path):
        write_config(tmp_path)
        config = validate_mod.load_config(tmp_path / "config.json")
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("Connection refused")):
            validate_mod.validate_github(config)
        assert any("Failed" in e for e in validate_mod.errors)


# ---------------------------------------------------------------------------
# Jira field checks
# ---------------------------------------------------------------------------


class TestJiraValidation:

    def test_all_valid(self, validate_mod, tmp_path):
        write_config(tmp_path)
        config = validate_mod.load_config(tmp_path / "config.json")
        with patch("urllib.request.urlopen", side_effect=_jira_mock_handler()):
            validate_mod.validate_jira(config)
        assert not validate_mod.errors

    def test_invalid_priority(self, validate_mod, tmp_path):
        cfg = write_config(tmp_path)
        cfg["jira"]["priority_mapping"]["\U0001f30b Urgent"] = "NonexistentPriority"
        (tmp_path / "config.json").write_text(json.dumps(cfg))
        config = validate_mod.load_config(tmp_path / "config.json")
        with patch("urllib.request.urlopen", side_effect=_jira_mock_handler()):
            validate_mod.validate_jira(config)
        assert any("NonexistentPriority" in e for e in validate_mod.errors)

    def test_invalid_status_for_type(self, validate_mod, tmp_path):
        cfg = write_config(tmp_path)
        cfg["jira"]["status_mapping"]["Bug"]["✅ Done"] = "BadStatus"
        (tmp_path / "config.json").write_text(json.dumps(cfg))
        config = validate_mod.load_config(tmp_path / "config.json")
        with patch("urllib.request.urlopen", side_effect=_jira_mock_handler()):
            validate_mod.validate_jira(config)
        assert any("BadStatus" in e and "Bug" in e for e in validate_mod.errors)

    def test_invalid_custom_field_id(self, validate_mod, tmp_path):
        write_config(tmp_path)
        config = validate_mod.load_config(tmp_path / "config.json")
        with patch("urllib.request.urlopen", side_effect=_jira_mock_handler(
            fields=[{"id": "customfield_99999"}, {"id": "summary"}]
        )):
            validate_mod.validate_jira(config)
        assert any("Custom field" in e for e in validate_mod.errors)

    def test_no_credentials_skips_jira(self, validate_mod, tmp_path, monkeypatch):
        monkeypatch.delenv("JIRA_API_TOKEN", raising=False)
        monkeypatch.delenv("JIRA_EMAIL", raising=False)
        write_config(tmp_path)
        config = validate_mod.load_config(tmp_path / "config.json")
        validate_mod.validate_jira(config)
        assert any("JIRA_API_TOKEN" in w for w in validate_mod.warnings)
        assert not validate_mod.errors

    def test_unknown_issue_type_warns(self, validate_mod, tmp_path):
        cfg = write_config(tmp_path)
        cfg["jira"]["status_mapping"]["Task"] = {"In progress": "Active"}
        (tmp_path / "config.json").write_text(json.dumps(cfg))
        config = validate_mod.load_config(tmp_path / "config.json")
        with patch("urllib.request.urlopen", side_effect=_jira_mock_handler()):
            validate_mod.validate_jira(config)
        assert any("Task" in w for w in validate_mod.warnings)


# ---------------------------------------------------------------------------
# Full validate() integration
# ---------------------------------------------------------------------------


class TestValidateIntegration:

    def test_offline_skips_api_checks(self, validate_mod, tmp_path):
        write_config(tmp_path)
        config = validate_mod.load_config(tmp_path / "config.json")
        rc = validate_mod.validate(config, offline=True)
        assert rc == 0

    def test_full_pass(self, validate_mod, tmp_path):
        write_config(tmp_path)
        config = validate_mod.load_config(tmp_path / "config.json")
        with patch("urllib.request.urlopen", side_effect=_jira_mock_handler()):
            rc = validate_mod.validate(config, offline=False)
        assert rc == 0

    def test_returns_1_on_errors(self, validate_mod, tmp_path):
        cfg = write_config(tmp_path)
        del cfg["github"]["org"]
        (tmp_path / "config.json").write_text(json.dumps(cfg))
        config = validate_mod.load_config(tmp_path / "config.json")
        rc = validate_mod.validate(config, offline=True)
        assert rc == 1
