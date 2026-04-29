---
skill: run-tests
description: Run the pytest suite for the GitHub-to-Jira sync scripts
user-invocable: true
---

Run the project test suite.

## Usage

```bash
/run-tests           # Run all tests
/run-tests -k sync   # Run only sync tests
/run-tests -k fetch  # Run only fetch tests
```

---

When this skill is invoked, run pytest with verbose output. If the user passed arguments, append them:

```bash
python3 -m pytest tests/ -v [user args]
```

Report results concisely: number of tests passed/failed and any failure details.
