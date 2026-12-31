# TechRepo — Weekly Agentic AI GitHub Repo Sync

Weekly job that fetches top trending **Agentic AI** GitHub repositories via [`langin`](https://pypi.org/project/langin/) (`korpus`) and appends timestamped snapshots (`SampleDate`) to the `github` tab in the TechNewsPull Google Sheet via Google Apps Script (`doGet` / `doPost`).

### How It Works
- Reads existing rows from the `github` tab via `doGet` to build a `RepoName` cache.
- Searches GitHub repositories (supports `--limit > 100`, e.g. `200`, via pagination).
- Skips `/readme` requests for any `RepoName` already in the sheet and reuses its cached `Image` (and `Homepage`).
- On GitHub HTTP `403` / `429` rate limits, logs a backoff message, pauses (`--rate-limit-wait`, default `3600` seconds), and retries.
- Appends normalized rows with `SampleDate` (`YYYY-MM-DD`) so historical snapshots are preserved.

## Local Setup

1. Install dependencies with `uv`:

```bash
uv sync
```

2. Create a `.env` file from `.env.example` and fill in your Google Apps Script URL and token:

```bash
cp .env.example .env
```

Required environment variables:
- `GOOGLE_SHEET_WEB_APP_URL`: Apps Script `/exec` URL
- `GOOGLE_SHEET_TOKEN`: Shared token matching Apps Script `SECRET_TOKEN`
- `GH_TOKEN` *(optional)*: GitHub Personal Access Token for higher API rate limits

## Manual CLI Usage

Run the full sync to update the Google Sheet (without `--dry-run`):

```bash
# Default: top 30 repos for "Agentic AI"
uv run python sync_github.py

# Custom keyword and count (supports > 100 via pagination)
uv run python sync_github.py --query "AI agent" --limit 200

# Filter to repositories created within the last 30 days
uv run python sync_github.py --query "AI agent" --limit 20 --created-within-days 30

# Multiple keywords separated by ';' (reuses in-memory cache across keywords)
uv run python sync_github.py --query "ai agent;ontology;chatbot;knowledge graph" --limit 20 --created-within-days 30
```

Test fetching and normalization locally without writing to Google Sheets (`--dry-run`):

```bash
uv run python sync_github.py --dry-run --limit 5
```

Optional flags:
- `--query "Agentic AI"`: Search keyword(s); separate multiple keywords with `;` (e.g. `"ai agent;ontology"`)
- `--limit 30`: Maximum number of repositories to fetch (supports `> 100` via pagination)
- `--created-within-days N`: Restrict to repositories created within the last `N` days
- `--no-readme`: Skip README image extraction
- `--rate-limit-wait 3600`: Seconds to pause before retrying on GitHub HTTP `403` / `429`
- `--dry-run`: Print normalized JSON rows to stdout without posting to Google Sheets

## Development Checks

```bash
uv run ruff check .
uv run ruff format --check .
uv run python -m unittest discover -s tests -v
```

## GitHub Actions

- **Weekly** ([.github/workflows/sync-github-repos.yml](.github/workflows/sync-github-repos.yml)): runs Monday at `04:15 UTC` (`05:15 CET` / `06:15 CEST`) and manually via `workflow_dispatch`.
- **Monthly** ([.github/workflows/sync-github-repos-monthly.yml](.github/workflows/sync-github-repos-monthly.yml)): runs on the 1st of each month at `07:15 UTC` (3 hours after the weekly job) with `--created-within-days 60 --limit 50` (sets `Window` to `60d`).

Configure these repository secrets in **Settings → Secrets and variables → Actions**:
- `GOOGLE_SHEET_WEB_APP_URL`
- `GOOGLE_SHEET_TOKEN`
- `GH_TOKEN` *(optional)*
