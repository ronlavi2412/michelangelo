"""
Google Sheets integration for GitHub-to-Jira sync.

Stores mirrored pairs (GitHub issue <-> Jira ticket) in a Google Sheet
for visibility and tracking.

Requires:
  - gspread + google-auth
  - GOOGLE_SERVICE_ACCOUNT_JSON env var (path to service account key file)
  - GOOGLE_SHEET_ID env var (spreadsheet ID from the sheet URL)

Sheet columns:
  github_issue_id | jira_issue_id | title | engineer |
  github_issue_status | jira_issue_status |
  jira_type | story_points | github_size | priority | github_priority |
  fix_version | github_milestone | github_labels |
  github_sprint | jira_sprint |
  created_at | updated_at | sync_source
"""

import re
import sys

import gspread
from google.oauth2.service_account import Credentials

from datetime import datetime, timezone

_USE_COLOR = sys.stdout.isatty()
YELLOW = "\033[93m" if _USE_COLOR else ""
RESET = "\033[0m" if _USE_COLOR else ""

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

HEADER_ROW = [
    "github_issue_id", "jira_issue_id", "title", "engineer",
    "github_issue_status", "jira_issue_status",
    "jira_type", "story_points", "github_size", "priority", "github_priority",
    "fix_version", "github_milestone", "github_labels",
    "github_sprint", "jira_sprint",
    "created_at", "updated_at", "sync_source",
]


def _col(name: str) -> int:
    """Return the 1-based column index for a header name."""
    return HEADER_ROW.index(name) + 1


def _cell_ref(row_index: int, col_name: str) -> str:
    """Return A1-notation cell reference (e.g., 'E5') for a row and column name."""
    return f"{chr(ord('A') + HEADER_ROW.index(col_name))}{row_index}"


def load_sheet(sheet_id: str, creds_path: str, sheet_name: str = "Sheet1") -> gspread.Worksheet | None:
    """Authenticate and return the worksheet. Returns None on failure."""
    try:
        creds = Credentials.from_service_account_file(creds_path, scopes=SCOPES)
        client = gspread.authorize(creds)
        spreadsheet = client.open_by_key(sheet_id)
        return spreadsheet.worksheet(sheet_name)
    except Exception as e:
        print(f"{YELLOW}WARN:{RESET} Google Sheets: failed to load sheet: {e}")
        return None


def read_all_rows(worksheet: gspread.Worksheet) -> list[dict]:
    """Read all rows from the sheet as a list of dicts (keyed by header)."""
    try:
        records = worksheet.get_all_records()
        return records
    except Exception as e:
        print(f"{YELLOW}WARN:{RESET} Google Sheets: failed to read rows: {e}")
        return []


def find_by_github_id(rows: list[dict], github_id: str) -> dict | None:
    """Find a row by github_issue_id (in-memory lookup from pre-loaded rows)."""
    for row in rows:
        if row.get("github_issue_id") == github_id:
            return row
    return None


def load_archived_ids(main_ws: gspread.Worksheet) -> set[str]:
    """Load github_issue_id values from the 'Archived' tab (if it exists)."""
    try:
        archive_ws = main_ws.spreadsheet.worksheet("Archived")
        col_values = archive_ws.col_values(_col("github_issue_id"))
        return set(col_values[1:])  # skip header
    except gspread.exceptions.WorksheetNotFound:
        return set()
    except Exception as e:
        print(f"{YELLOW}WARN:{RESET} Google Sheets: failed to load archived IDs: {e}")
        return set()


def append_pair(worksheet: gspread.Worksheet, github_id: str, jira_key: str,
                status: str, jira_status: str = "",
                github_url: str = "", jira_url: str = "",
                fields: dict | None = None) -> bool:
    """Append a new mirrored pair row to the sheet."""
    f = fields or {}
    now = datetime.now(timezone.utc).isoformat()
    gh_cell = f'=HYPERLINK("{github_url}", "{github_id}")' if github_url else github_id
    jira_cell = f'=HYPERLINK("{jira_url}", "{jira_key}")' if jira_url else jira_key
    row = [
        gh_cell, jira_cell, f.get("title", ""), f.get("engineer", ""),
        status, jira_status,
        f.get("jira_type", ""),
        f.get("story_points", ""),
        f.get("github_size", ""),
        f.get("priority", ""),
        f.get("github_priority", ""),
        f.get("fix_version", ""),
        f.get("github_milestone", ""),
        f.get("github_labels", ""),
        f.get("github_sprint", ""),
        f.get("jira_sprint", ""),
        now, now, f.get("sync_source", ""),
    ]
    try:
        worksheet.append_row(row, value_input_option="USER_ENTERED")
        return True
    except Exception as e:
        print(f"{YELLOW}WARN:{RESET} Google Sheets: failed to append row: {e}")
        return False


def update_pair(worksheet: gspread.Worksheet, row_index: int,
                status: str, jira_status: str = "",
                fields: dict | None = None) -> bool:
    """Update updated_at, statuses, and mutable fields for an existing row.

    row_index is 1-based (as returned by gspread), with row 1 being the header.
    Uses batch_update to send all cell changes in a single API call.
    """
    now = datetime.now(timezone.utc).isoformat()
    try:
        updates = [
            {"range": _cell_ref(row_index, "updated_at"), "values": [[now]]},
            {"range": _cell_ref(row_index, "github_issue_status"), "values": [[status]]},
            {"range": _cell_ref(row_index, "jira_issue_status"), "values": [[jira_status]]},
        ]
        if fields:
            mutable = ("title", "engineer", "jira_type",
                        "story_points", "priority", "fix_version",
                        "github_size", "github_priority", "github_milestone",
                        "github_labels", "github_sprint", "jira_sprint")
            for key in mutable:
                if key in fields:
                    updates.append({"range": _cell_ref(row_index, key), "values": [[fields[key]]]})
        worksheet.batch_update(updates, value_input_option="USER_ENTERED")
        return True
    except Exception as e:
        print(f"{YELLOW}WARN:{RESET} Google Sheets: failed to update row {row_index}: {e}")
        return False


def batch_update_pairs(worksheet: gspread.Worksheet,
                       updates: list[tuple[int, str, str, dict | None]]) -> int:
    """Batch-update multiple rows in a single API call.

    Each entry in *updates* is (row_index, status, jira_status, fields)
    with the same semantics as update_pair().
    Returns the number of rows included in the batch.
    """
    if not updates:
        return 0

    now = datetime.now(timezone.utc).isoformat()
    all_cells: list[dict] = []
    for row_index, status, jira_status, fields in updates:
        all_cells.extend([
            {"range": _cell_ref(row_index, "updated_at"), "values": [[now]]},
            {"range": _cell_ref(row_index, "github_issue_status"), "values": [[status]]},
            {"range": _cell_ref(row_index, "jira_issue_status"), "values": [[jira_status]]},
        ])
        if fields:
            mutable = ("title", "engineer", "jira_type",
                       "story_points", "priority", "fix_version",
                       "github_size", "github_priority", "github_milestone",
                       "github_labels", "github_sprint", "jira_sprint")
            for key in mutable:
                if key in fields:
                    all_cells.append({"range": _cell_ref(row_index, key), "values": [[fields[key]]]})
    try:
        worksheet.batch_update(all_cells, value_input_option="USER_ENTERED")
        return len(updates)
    except Exception as e:
        print(f"{YELLOW}WARN:{RESET} Google Sheets: batch update failed ({len(updates)} rows): {e}")
        return 0


def delete_rows(worksheet: gspread.Worksheet, row_indices: list[int]) -> int:
    """Delete rows by their 1-based indices (row 1 = header).

    Uses a single batch API call with deleteDimension requests
    processed highest-index-first so earlier indices stay valid.
    Returns the number of rows deleted.
    """
    if not row_indices:
        return 0
    try:
        requests = [
            {
                "deleteDimension": {
                    "range": {
                        "sheetId": worksheet.id,
                        "dimension": "ROWS",
                        "startIndex": idx - 1,
                        "endIndex": idx,
                    }
                }
            }
            for idx in sorted(row_indices, reverse=True)
        ]
        worksheet.spreadsheet.batch_update({"requests": requests})
        return len(row_indices)
    except Exception as e:
        print(f"{YELLOW}WARN:{RESET} Google Sheets: failed to delete {len(row_indices)} rows: {e}")
        return 0


def archive_rows(main_ws: gspread.Worksheet, row_indices: list[int],
                  row_data_list: list[dict],
                  github_org: str, jira_base_url: str) -> int:
    """Move rows from the main worksheet to an 'Archived' tab.

    Creates the Archived tab if it doesn't exist. Appends rows in batch,
    restores hyperlinks, then deletes from the main sheet.
    Returns the number of rows archived.
    """
    if not row_indices or not row_data_list:
        return 0

    try:
        spreadsheet = main_ws.spreadsheet
        try:
            archive_ws = spreadsheet.worksheet("Archived")
        except gspread.exceptions.WorksheetNotFound:
            archive_ws = spreadsheet.add_worksheet("Archived", rows=1, cols=len(HEADER_ROW))
            last_col = chr(ord("A") + len(HEADER_ROW) - 1)
            archive_ws.update([HEADER_ROW], f"A1:{last_col}1", value_input_option="USER_ENTERED")

        rows = [[row.get(col, "") for col in HEADER_ROW] for row in row_data_list]
        archive_ws.append_rows(rows, value_input_option="USER_ENTERED")
        refresh_links(archive_ws, github_org, jira_base_url)
        delete_rows(main_ws, row_indices)
        return len(row_data_list)
    except Exception as e:
        print(f"{YELLOW}WARN:{RESET} Google Sheets: failed to archive rows: {e}")
        return 0


def sort_by_updated_at(worksheet: gspread.Worksheet) -> None:
    """Sort sheet by updated_at descending so recently updated rows appear first."""
    try:
        worksheet.sort((_col("updated_at"), "des"))
        print("  Google Sheets: sorted by updated_at (newest first)")
    except Exception as e:
        print(f"{YELLOW}WARN:{RESET} Google Sheets: failed to sort: {e}")


def refresh_links(worksheet: gspread.Worksheet, github_org: str, jira_base_url: str) -> None:
    """Reconstruct HYPERLINK formulas for github_issue_id and jira_issue_id columns."""
    try:
        gh_col = chr(ord("A") + HEADER_ROW.index("github_issue_id"))
        jira_col = chr(ord("A") + HEADER_ROW.index("jira_issue_id"))
        num_rows = len(worksheet.col_values(1))
        if num_rows < 2:
            return

        gh_range = f"{gh_col}2:{gh_col}{num_rows}"
        jira_range = f"{jira_col}2:{jira_col}{num_rows}"
        gh_cells = worksheet.get(gh_range, value_render_option="FORMULA")
        jira_cells = worksheet.get(jira_range, value_render_option="FORMULA")

        updates = []
        for i, row in enumerate(gh_cells):
            cell_val = row[0] if row else ""
            if cell_val and not cell_val.startswith("=HYPERLINK"):
                m = re.match(r"^(.+)#(\d+)$", cell_val)
                if m:
                    repo, number = m.group(1), m.group(2)
                    url = f"https://github.com/{github_org}/{repo}/issues/{number}"
                    formula = f'=HYPERLINK("{url}", "{cell_val}")'
                    updates.append({"range": f"{gh_col}{i + 2}", "values": [[formula]]})

        for i, row in enumerate(jira_cells):
            cell_val = row[0] if row else ""
            if cell_val and not cell_val.startswith("=HYPERLINK"):
                url = f"{jira_base_url}/browse/{cell_val}"
                formula = f'=HYPERLINK("{url}", "{cell_val}")'
                updates.append({"range": f"{jira_col}{i + 2}", "values": [[formula]]})

        if updates:
            worksheet.batch_update(updates, value_input_option="USER_ENTERED")
            print(f"  Google Sheets: restored hyperlinks for {len(updates)} cells")
    except Exception as e:
        print(f"{YELLOW}WARN:{RESET} Google Sheets: failed to refresh links: {e}")


def ensure_header(worksheet: gspread.Worksheet,
                  github_org: str = "", jira_base_url: str = "") -> None:
    """Ensure the header row exists. If columns were reordered, migrates existing data."""
    try:
        first_row = worksheet.row_values(1)
        if not first_row:
            last_col = chr(ord("A") + len(HEADER_ROW) - 1)
            worksheet.update([HEADER_ROW], f"A1:{last_col}1", value_input_option="USER_ENTERED")
        elif first_row != HEADER_ROW:
            # Read all data rows keyed by the OLD header
            all_data = worksheet.get_all_records()
            # Build new rows in the correct column order
            new_rows = [HEADER_ROW]
            for record in all_data:
                new_rows.append([record.get(col, "") for col in HEADER_ROW])
            # Overwrite the entire sheet
            last_col = chr(ord("A") + len(HEADER_ROW) - 1)
            cell_range = f"A1:{last_col}{len(new_rows)}"
            worksheet.update(new_rows, cell_range, value_input_option="USER_ENTERED")
            print(f"Google Sheets: migrated {len(all_data)} rows to new column order")
            if github_org and jira_base_url:
                refresh_links(worksheet, github_org, jira_base_url)
    except Exception as e:
        print(f"{YELLOW}WARN:{RESET} Google Sheets: failed to ensure header: {e}")
