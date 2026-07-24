.PHONY: validate fetch sync dry-run lint test

validate:
	python3 scripts/validate-config.py

fetch:
	python3 scripts/fetch-github-project-issues.py

sync: validate fetch
	python3 scripts/sync-github-to-jira.py

dry-run: validate fetch
	python3 scripts/sync-github-to-jira.py --dry-run

lint:
	ruff check scripts/

test:
	python3 -m pytest tests/ -v
