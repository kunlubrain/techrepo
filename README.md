# TechRepo — Weekly Agentic AI GitHub Repo Sync

Weekly job that fetches top trending **Agentic AI** GitHub repositories via [`langin`](https://pypi.org/project/langin/) (`korpus`) and overwrites the `Github` tab in the TechNewsPull Google Sheet via Google Apps Script (`doPost`).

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

Run the full sync to update the Google Sheet:

```bash
uv run python sync_github.py
```

Test fetching and normalization locally without writing to Google Sheets (`--dry-run`):

```bash
uv run python sync_github.py --dry-run --limit 5
```

Optional flags:
- `--query "Agentic AI"`: Search keyword
- `--limit 30`: Maximum number of repositories to fetch
- `--created-within-days N`: Restrict to repositories created within the last `N` days
- `--no-readme`: Skip README image extraction
- `--dry-run`: Print normalized JSON rows to stdout without posting to Google Sheets

## Development Checks

```bash
uv run ruff check .
uv run ruff format --check .
uv run python -m unittest discover -s tests -v
```

## GitHub Actions

The workflow at [.github/workflows/sync-github-repos.yml](.github/workflows/sync-github-repos.yml) runs:
- **Weekly** on Monday at `04:15 UTC` (`05:15 CET` / `06:15 CEST`)
- **Manually** via **Actions → Sync Agentic AI GitHub Repos → Run workflow**

Configure these repository secrets in **Settings → Secrets and variables → Actions**:
- `GOOGLE_SHEET_WEB_APP_URL`
- `GOOGLE_SHEET_TOKEN`
- `GH_TOKEN` *(optional)*
