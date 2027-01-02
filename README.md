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
- `GEMINI_API_KEY` *(for `sync_news.py`)*: Google Gemini API key for Google Search grounding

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

### Daily AI & Tech News (`sync_news.py`)

Pull daily AI & tech news via Gemini (`gemini-helium` by default) + Google Search grounding, merge any recent rows from `hotpick`, overwrite `hot`, append to `dump`, and log token usage to `log`:

```bash
# Default: 3 serial prompts (AI/tech/physical AI/chips, Agentic Coding, AI Startup Funding) for today (Europe/Berlin)
# Writes directly to 'hot' (overwrite) and 'dump' (append)
uv run python sync_news.py

# Write to Google Sheets with custom query and limit (omit --dry-run to update the sheet)
uv run python sync_news.py --query "Agentic AI" --limit 10

# Preview JSON without writing to Google Sheets (--dry-run)
uv run python sync_news.py --query "Agentic AI" --limit 10 --date 2027-01-01 --model flash --dry-run
```

Optional flags:
- `--query "..."`: Custom prompt(s), semicolon-separated, instead of the 3 default prompts
- `--limit N`: Maximum articles for the first prompt (default: `25`; prompts 2 and 3 default to `10`)
- `--limitall N`: Override the `10` limit for prompts 2 and 3
- `--date YYYY-MM-DD`: Reference date in `Europe/Berlin` (defaults to today)
- `--model <alias|id>`: Model alias (`helium`, `neon`, `flash`) or full API model ID (default: `gemini-helium`)
- `--dry-run`: Print normalized JSON rows to stdout without posting to Google Sheets

Supported model aliases:
- `helium` → `gemini-helium` *(default — everyday news & live summaries)*
- `neon` → `gemini-4-neon` *(dense analytical & technical news)*
- `flash` → `gemini-3.8-flash` *(high-speed / low-cost parsing)*

## Development Checks

```bash
uv run ruff check .
uv run ruff format --check .
uv run python -m unittest discover -s tests -v
```

## GitHub Actions

- **Weekly** ([.github/workflows/sync-github-repos.yml](.github/workflows/sync-github-repos.yml)): runs Monday at `04:15 UTC` (`05:15 CET` / `06:15 CEST`) and manually via `workflow_dispatch`.
- **Monthly** ([.github/workflows/sync-github-repos-monthly.yml](.github/workflows/sync-github-repos-monthly.yml)): runs on the 1st of each month at `07:15 UTC` (3 hours after the weekly job) with `--created-within-days 60 --limit 50` (sets `Window` to `60d`).
- **Daily News** ([.github/workflows/sync-news-daily.yml](.github/workflows/sync-news-daily.yml)): runs daily at `04:00 UTC` (`05:00 CET` / `06:00 CEST`) and manually via `workflow_dispatch` (with optional `query`, `limit`, `date` inputs).

Configure these repository secrets in **Settings → Secrets and variables → Actions**:
- `GOOGLE_SHEET_WEB_APP_URL`
- `GOOGLE_SHEET_TOKEN`
- `GEMINI_API_KEY` *(for `sync_news.py`)*
- `GH_TOKEN` *(optional)*

## Deploying on Hetzner or Cloudflare

### Option A: Hetzner Cloud (VPS + `cron`) — Recommended for self-hosting Python
Hetzner works directly with `uv`, `.env`, and long `--rate-limit-wait` pauses.

1. **Install `uv` and clone the repo** on your Hetzner server (Ubuntu/Debian):
   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   git clone <YOUR_REPO_URL> /opt/techrepo
   cd /opt/techrepo
   /root/.local/bin/uv sync --locked
   ```
2. **Prepare environment variables** (`.env`):
   ```bash
   cp .env.example .env
   chmod 600 .env
   ```
   Edit `.env` and fill in:
   ```dotenv
   GOOGLE_SHEET_WEB_APP_URL=https://script.google.com/macros/s/YOUR_DEPLOYMENT_ID/exec
   GOOGLE_SHEET_TOKEN=your_secret_token
   GH_TOKEN=ghp_optional_github_pat
   ```
3. **Verify manually**:
   ```bash
   /root/.local/bin/uv run python sync_github.py --dry-run --limit 3
   /root/.local/bin/uv run python sync_github.py --query "ai agent;ontology" --limit 20 --created-within-days 30
   ```
4. **Schedule weekly & monthly runs** via `crontab -e`:
   ```cron
   # Weekly Monday 04:15 UTC
   15 4 * * 1 cd /opt/techrepo && /root/.local/bin/uv run python sync_github.py >> /var/log/techrepo-sync.log 2>&1
   # Monthly 1st 07:15 UTC (60d window, limit 50)
   15 7 1 * * cd /opt/techrepo && /root/.local/bin/uv run python sync_github.py --created-within-days 60 --limit 50 >> /var/log/techrepo-sync.log 2>&1
   ```

### Option B: Cloudflare (Cron Trigger → GitHub Actions, or Cloudflare Containers)
Standard Cloudflare Workers cannot run `uv` / arbitrary Python packages or sleep for `--rate-limit-wait 3600`, so use one of these two patterns:

1. **Cloudflare Worker Cron Trigger → GitHub Actions `workflow_dispatch`** *(simplest)*:
   - Store `GOOGLE_SHEET_WEB_APP_URL`, `GOOGLE_SHEET_TOKEN`, and optional `GH_TOKEN` in **GitHub Actions secrets** (as above).
   - In a Cloudflare Worker project (`wrangler.toml`), configure a cron trigger:
     ```toml
     [triggers]
     crons = ["15 4 * * 1", "15 7 1 * *"]
     ```
   - Set the GitHub PAT secret in Cloudflare so the Worker can trigger `workflow_dispatch`:
     ```bash
     npx wrangler secret put GH_PAT
     ```
   - Have the Worker's `scheduled()` handler `POST` to `https://api.github.com/repos/<owner>/<repo>/actions/workflows/sync-github-repos.yml/dispatches` (and `sync-github-repos-monthly.yml` on the 1st).
2. **Cloudflare Containers**:
   - Package `pyproject.toml`, `uv.lock`, and `sync_github.py` into a Python `3.12` Docker image with `uv sync --locked`.
   - Inject `GOOGLE_SHEET_WEB_APP_URL`, `GOOGLE_SHEET_TOKEN`, and `GH_TOKEN` via `npx wrangler secret put <NAME>`.
