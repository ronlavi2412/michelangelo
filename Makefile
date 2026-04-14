.PHONY: fetch sync dry-run lint test

fetch:
	python3 scripts/fetch-github-project-issues.py

sync: fetch
	python3 scripts/sync-github-to-jira.py

dry-run: fetch
	python3 scripts/sync-github-to-jira.py --dry-run

lint:
	ruff check scripts/

test:
	python3 -m pytest tests/ -v
