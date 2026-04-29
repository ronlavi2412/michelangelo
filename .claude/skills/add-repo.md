---
skill: add-repo
description: Add a new Konveyor repository to track in the sync
user-invocable: true
---

Add a new repository to the list of tracked repos in `config.json`.

## Usage

```bash
/add-repo konveyor/new-repo-name
```

---

When this skill is invoked:

1. Parse the repo name from arguments. It should be in `org/repo` format (e.g., `konveyor/tackle2-ui`). If only the repo name is given, prepend `konveyor/`.
2. Read `config.json` and check if the repo is already in `github.repos`
3. If not present, add it to the array and write the updated config
4. Show the user what was added and remind them to update the `CLAUDE.md` target repos list
