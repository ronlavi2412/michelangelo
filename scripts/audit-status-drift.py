#!/usr/bin/env python3
"""
Status audit script - checks each GitHub-to-Jira tracked pair for status mismatches.
Queries GitHub and Jira APIs individually for current statuses.
"""

import os
import sys
import json
import requests
from google.oauth2 import service_account
from googleapiclient.discovery import build
from typing import List, Tuple, Optional

# Load config
with open('config.json', 'r') as f:
    config = json.load(f)

# Environment
GITHUB_PAT = os.environ.get('GITHUB_PAT')
JIRA_EMAIL = os.environ.get('JIRA_EMAIL')
JIRA_TOKEN = os.environ.get('JIRA_API_TOKEN') or os.environ.get('ATLASSIAN_OAUTH_TOKEN')
JIRA_BASE_URL = config['jira']['base_url']

if not all([GITHUB_PAT, JIRA_EMAIL, JIRA_TOKEN]):
    print("Error: Missing required environment variables")
    sys.exit(1)


def fetch_sheet_data() -> List[List[str]]:
    """Fetch all tracked pairs from Google Sheet."""
    creds = service_account.Credentials.from_service_account_file(
        os.environ['GOOGLE_SERVICE_ACCOUNT_JSON'],
        scopes=['https://www.googleapis.com/auth/spreadsheets.readonly']
    )
    service = build('sheets', 'v4', credentials=creds)
    sheet = service.spreadsheets()

    result = sheet.values().get(
        spreadsheetId=os.environ['GOOGLE_SHEET_ID'],
        range='Sheet1!A:F'
    ).execute()

    return result.get('values', [])


def parse_github_id(github_id: str) -> Tuple[Optional[str], Optional[int], bool]:
    """
    Parse GitHub ID into (repo, issue_number, is_pr).
    Handles both issue format (tackle2-ui#3223) and PR format (PVTI_...).
    """
    if github_id.startswith('PVTI_'):
        # This is a PR node ID, we'll need to query it separately
        return None, None, True

    if '#' in github_id:
        repo, num = github_id.split('#')
        return repo, int(num), False

    return None, None, False


def get_github_issue_status(repo: str, issue_number: int) -> Tuple[str, Optional[str]]:
    """
    Get current GitHub issue/PR status using GraphQL.
    Returns (state, board_column) where state is 'open' or 'closed'.
    """
    # Get issue node ID first
    rest_headers = {
        'Authorization': f'token {GITHUB_PAT}',
        'Accept': 'application/vnd.github.v3+json'
    }
    url = f'https://api.github.com/repos/konveyor/{repo}/issues/{issue_number}'
    resp = requests.get(url, rest_headers)

    if resp.status_code != 200:
        return f'error: {resp.status_code}', None

    node_id = resp.json().get('node_id')
    if not node_id:
        return resp.json().get('state', 'unknown'), None

    # Now use GraphQL to get state and project status
    query = """
    query($nodeId: ID!) {
      node(id: $nodeId) {
        ... on Issue {
          state
          projectItems(first: 10) {
            nodes {
              project {
                number
              }
              fieldValueByName(name: "Status") {
                ... on ProjectV2ItemFieldSingleSelectValue {
                  name
                }
              }
            }
          }
        }
        ... on PullRequest {
          state
          merged
          projectItems(first: 10) {
            nodes {
              project {
                number
              }
              fieldValueByName(name: "Status") {
                ... on ProjectV2ItemFieldSingleSelectValue {
                  name
                }
              }
            }
          }
        }
      }
    }
    """

    headers = {
        'Authorization': f'bearer {GITHUB_PAT}',
        'Content-Type': 'application/json'
    }

    resp = requests.post(
        'https://api.github.com/graphql',
        json={'query': query, 'variables': {'nodeId': node_id}},
        headers=headers
    )

    if resp.status_code != 200:
        return 'error: graphql failed', None

    data = resp.json()
    node = data.get('data', {}).get('node', {})

    state = node.get('state', 'UNKNOWN').lower()
    merged = node.get('merged', False)

    if merged:
        state = 'merged'

    # Get project board status
    project_items = node.get('projectItems', {}).get('nodes', [])
    board_status = None

    for item in project_items:
        if item.get('project', {}).get('number') == config['github']['project_number']:
            field_value = item.get('fieldValueByName')
            if field_value:
                board_status = field_value.get('name')
                break

    return state, board_status


def get_github_pr_status(node_id: str) -> Tuple[str, Optional[str]]:
    """Get status for a PR using its node ID."""
    query = """
    query($nodeId: ID!) {
      node(id: $nodeId) {
        ... on PullRequest {
          state
          merged
          projectItems(first: 10) {
            nodes {
              project {
                number
              }
              fieldValueByName(name: "Status") {
                ... on ProjectV2ItemFieldSingleSelectValue {
                  name
                }
              }
            }
          }
        }
      }
    }
    """

    headers = {
        'Authorization': f'bearer {GITHUB_PAT}',
        'Content-Type': 'application/json'
    }

    resp = requests.post(
        'https://api.github.com/graphql',
        json={'query': query, 'variables': {'nodeId': node_id}},
        headers=headers
    )

    if resp.status_code != 200:
        return f'error: {resp.status_code}', None

    data = resp.json()
    node = data.get('data', {}).get('node', {})

    state = node.get('state', 'unknown').lower()
    merged = node.get('merged', False)

    if merged:
        state = 'merged'

    # Get board status
    project_items = node.get('projectItems', {}).get('nodes', [])
    board_status = None

    for item in project_items:
        if item.get('project', {}).get('number') == config['github']['project_number']:
            field_value = item.get('fieldValueByName')
            if field_value:
                board_status = field_value.get('name')
                break

    return state, board_status


def get_jira_issue_status(jira_key: str) -> Tuple[str, str]:
    """
    Get current Jira issue status and type.
    Returns (issue_type, status_name).
    """
    url = f'{JIRA_BASE_URL}/rest/api/3/issue/{jira_key}?fields=status,issuetype'

    resp = requests.get(
        url,
        auth=(JIRA_EMAIL, JIRA_TOKEN),
        headers={'Accept': 'application/json'}
    )

    if resp.status_code != 200:
        return 'unknown', f'error: {resp.status_code}'

    data = resp.json()
    issue_type = data['fields']['issuetype']['name']
    status = data['fields']['status']['name']

    return issue_type, status


def determine_expected_jira_status(github_state: str, board_status: Optional[str], jira_type: str) -> str:
    """
    Determine what the Jira status should be based on GitHub state and board status.
    """
    status_mapping = config['jira']['status_mapping'].get(jira_type, {})

    # Closed/merged takes precedence
    if github_state == 'closed':
        return status_mapping.get('✅ Done', 'Unknown')
    elif github_state == 'merged':
        return status_mapping.get('pr_merged', status_mapping.get('✅ Done', 'Unknown'))

    # Use board status if available
    if board_status:
        mapped = status_mapping.get(board_status)
        if mapped:
            return mapped

    # Fallback to open state mapping
    if github_state == 'open':
        return status_mapping.get('NEW', 'Unknown')

    return 'Unknown'


def main():
    print("Fetching tracked pairs from Google Sheet...")
    sheet_data = fetch_sheet_data()

    if not sheet_data or len(sheet_data) < 2:
        print("No tracked pairs found in sheet.")
        return

    # Skip header row
    rows = sheet_data[1:]

    print(f"\nAuditing {len(rows)} tracked pairs...\n")

    results = []

    for row in rows:
        if len(row) < 2:
            continue

        github_id = row[0]
        jira_key = row[1]

        print(f"Checking {github_id} -> {jira_key}...")

        # Parse GitHub ID
        repo, issue_num, is_pr_node = parse_github_id(github_id)

        # Get GitHub status
        if is_pr_node:
            gh_state, gh_board = get_github_pr_status(github_id)
        elif repo and issue_num:
            gh_state, gh_board = get_github_issue_status(repo, issue_num)
        else:
            gh_state, gh_board = 'unknown', None

        # Get Jira status
        jira_type, jira_status = get_jira_issue_status(jira_key)

        # Determine expected status
        expected_status = determine_expected_jira_status(gh_state, gh_board, jira_type)

        # Check if update needed
        needs_update = (jira_status != expected_status) and (expected_status != 'Unknown')

        results.append({
            'github_id': github_id,
            'jira_key': jira_key,
            'gh_state': gh_state,
            'gh_board': gh_board or 'not on board',
            'jira_type': jira_type,
            'jira_status': jira_status,
            'expected_status': expected_status,
            'needs_update': needs_update
        })

    # Print results table
    print("\n" + "="*140)
    print(f"{'GitHub ID':<25} {'Jira Key':<12} {'GH State':<10} {'GH Board':<20} {'Jira Type':<8} {'Current Status':<20} {'Expected Status':<20} {'Update?':<8}")
    print("="*140)

    for r in results:
        update_marker = 'YES' if r['needs_update'] else 'No'
        print(f"{r['github_id']:<25} {r['jira_key']:<12} {r['gh_state']:<10} {r['gh_board']:<20} {r['jira_type']:<8} {r['jira_status']:<20} {r['expected_status']:<20} {update_marker:<8}")

    print("="*140)

    # Summary
    needs_update_count = sum(1 for r in results if r['needs_update'])
    print(f"\nSummary: {needs_update_count} of {len(results)} items need status updates")

    # Save results to JSON
    with open('data/sync/audit-results.json', 'w') as f:
        json.dump(results, indent=2, fp=f)

    print("\nDetailed results saved to data/sync/audit-results.json")


if __name__ == '__main__':
    main()
