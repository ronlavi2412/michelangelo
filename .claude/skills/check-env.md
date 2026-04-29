---
skill: check-env
description: Validate that all required environment variables are set for running the sync
user-invocable: true
---

Check that all required environment variables are configured before running the sync.

## Usage

```bash
/check-env
```

---

When this skill is invoked, check the following environment variables and report which are set vs missing. Do NOT print the actual values (they are secrets), only whether each is set and its length.

Required variables:
- `GITHUB_PAT` - GitHub personal access token (needs `read:project` scope)
- `ATLASSIAN_OAUTH_TOKEN` - Jira API token
- `JIRA_EMAIL` - Jira account email
- `GOOGLE_SERVICE_ACCOUNT_JSON` - Path to Google service account key file (also verify the file exists at that path)
- `GOOGLE_SHEET_ID` - Google Spreadsheet ID

Run this bash command to check:

```bash
for var in GITHUB_PAT ATLASSIAN_OAUTH_TOKEN JIRA_EMAIL GOOGLE_SERVICE_ACCOUNT_JSON GOOGLE_SHEET_ID; do
  val="${!var}"
  if [ -z "$val" ]; then
    echo "MISSING: $var"
  else
    echo "OK: $var (${#val} chars)"
  fi
done

# Check if service account file exists
if [ -n "$GOOGLE_SERVICE_ACCOUNT_JSON" ] && [ -f "$GOOGLE_SERVICE_ACCOUNT_JSON" ]; then
  echo "OK: Service account file exists at $GOOGLE_SERVICE_ACCOUNT_JSON"
elif [ -n "$GOOGLE_SERVICE_ACCOUNT_JSON" ]; then
  echo "WARN: GOOGLE_SERVICE_ACCOUNT_JSON is set but file not found at $GOOGLE_SERVICE_ACCOUNT_JSON"
fi
```

Report results clearly, flagging any missing variables and providing the `export` command template for each missing one.
