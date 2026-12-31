"""Sync top trending Agentic AI GitHub repositories to Google Sheets."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import sys
import time
from collections.abc import Callable, Iterable
from typing import Any

import korpus
import requests
from dotenv import load_dotenv
from korpus.exceptions import RateLimitError, SourceFetchError
from korpus.sources.github import MAX_LIMIT, build_search_query, extract_readme_image_urls

logger = logging.getLogger(__name__)

DEFAULT_QUERY = "Agentic AI"
DEFAULT_LIMIT = 30
TARGET_SHEET = "github"
REQUEST_TIMEOUT_SECONDS = 30
DEFAULT_RATE_LIMIT_WAIT_SECONDS = 3600
DEFAULT_RATE_LIMIT_MAX_RETRIES = 3


def _is_http_url(value: Any) -> bool:
    """Return True if value is a non-empty HTTP or HTTPS URL string."""
    return isinstance(value, str) and value.strip().startswith(("http://", "https://"))


def _clean_url(value: Any) -> str:
    """Return trimmed HTTP(S) URL or empty string."""
    if _is_http_url(value):
        return value.strip()
    return ""


def _format_creation_date(doc: Any) -> str:
    """Format a GitHubDocument creation date as YYYY-MM-DD, or empty string."""
    date_val = getattr(doc, "date", None)
    if isinstance(date_val, (dt.datetime, dt.date)):
        return date_val.strftime("%Y-%m-%d")
    if isinstance(date_val, str) and len(date_val.strip()) >= 10:
        return date_val.strip()[:10]

    extra = getattr(doc, "extra", None)
    if isinstance(extra, dict):
        created_at = extra.get("created_at")
        if isinstance(created_at, str) and len(created_at.strip()) >= 10:
            return created_at.strip()[:10]
    return ""


def _format_topics(raw_topics: Any) -> str:
    """Normalize, deduplicate, and join topics with '; '."""
    if not isinstance(raw_topics, Iterable) or isinstance(raw_topics, (str, bytes)):
        return ""
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in raw_topics:
        if not isinstance(item, str):
            continue
        topic = item.strip()
        if not topic:
            continue
        key = topic.lower()
        if key not in seen:
            seen.add(key)
            cleaned.append(topic)
    return "; ".join(cleaned)


def _first_valid_image(doc: Any) -> str:
    """Return the first valid HTTP(S) image URL from doc.image_urls, or ''."""
    image_urls = getattr(doc, "image_urls", None)
    if isinstance(image_urls, Iterable) and not isinstance(image_urls, (str, bytes)):
        for url in image_urls:
            cleaned = _clean_url(url)
            if cleaned:
                return cleaned
    return ""


def call_with_rate_limit_backoff[T](
    fn: Callable[[], T],
    *,
    label: str,
    wait_seconds: int = DEFAULT_RATE_LIMIT_WAIT_SECONDS,
    max_retries: int = DEFAULT_RATE_LIMIT_MAX_RETRIES,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> T:
    """Execute fn(), pausing and retrying if GitHub returns HTTP 403 or 429."""
    attempt = 0
    while True:
        try:
            return fn()
        except RateLimitError as exc:
            status_code = getattr(exc, "status_code", None) or 429
        except SourceFetchError as exc:
            status_code = getattr(exc, "status_code", None)
            if status_code not in (403, 429):
                raise

        attempt += 1
        if attempt > max_retries:
            raise RuntimeError(
                f"GitHub rate limit persisted after {max_retries} backoff(s) during {label}."
            )
        logger.warning(
            "GitHub API rate limit hit (HTTP %s) during %s. "
            "Backing off and pausing for %d seconds (attempt %d/%d)...",
            status_code,
            label,
            wait_seconds,
            attempt,
            max_retries,
        )
        sleep_fn(wait_seconds)


def fetch_existing_repos_from_sheet(
    *,
    web_app_url: str,
    token: str,
    sheet: str = TARGET_SHEET,
) -> dict[str, dict[str, str]]:
    """Fetch existing rows from Google Sheet via doGet and map RepoName -> info."""
    try:
        response = requests.get(
            web_app_url,
            params={"token": token, "sheet": sheet},
            timeout=REQUEST_TIMEOUT_SECONDS,
            allow_redirects=True,
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Could not read existing sheet rows (continuing without cache): %s", exc)
        return {}

    if not isinstance(payload, dict) or payload.get("status") != "ok":
        logger.warning("Unexpected doGet response (continuing without cache): %s", payload)
        return {}

    values = payload.get("values")
    if not isinstance(values, list) or len(values) < 2:
        return {}

    headers = [str(h).strip() for h in values[0]]
    if "RepoName" not in headers:
        return {}

    existing: dict[str, dict[str, str]] = {}
    for row in values[1:]:
        if not isinstance(row, list):
            continue
        row_map = {
            headers[idx]: (str(row[idx]).strip() if idx < len(row) and row[idx] is not None else "")
            for idx in range(len(headers))
        }
        repo_name = row_map.get("RepoName", "")
        if repo_name:
            existing[repo_name.lower()] = row_map

    logger.info("Loaded %d existing unique RepoName entries from '%s'.", len(existing), sheet)
    return existing


def normalize_repo(
    doc: Any,
    *,
    sample_date: str | None = None,
    window: str = "",
    query: str = "",
) -> dict[str, Any] | None:
    """Map a korpus GitHubDocument to the 11-column 'github' sheet row schema."""
    repo_name = (getattr(doc, "id", None) or getattr(doc, "title", None) or "").strip()
    url = _clean_url(getattr(doc, "url", None))
    if not repo_name or not url:
        return None

    description_raw = getattr(doc, "description", None)
    description = description_raw.strip() if isinstance(description_raw, str) else ""

    try:
        stars = max(0, int(getattr(doc, "stargazers_count", 0) or 0))
    except (TypeError, ValueError):
        stars = 0

    extra = getattr(doc, "extra", None)
    extra_homepage = extra.get("homepage") if isinstance(extra, dict) else None
    homepage = _clean_url(getattr(doc, "homepage", None) or extra_homepage)

    resolved_sample_date = sample_date or dt.datetime.now(dt.UTC).strftime("%Y-%m-%d")

    resolved_query = query
    if not resolved_query and isinstance(extra, dict):
        raw_q = extra.get("_query")
        if isinstance(raw_q, str):
            resolved_query = raw_q.strip()

    return {
        "RepoName": repo_name,
        "URL": url,
        "Description": description,
        "Stars": stars,
        "Homepage": homepage,
        "Image": _first_valid_image(doc),
        "CreationDate": _format_creation_date(doc),
        "Topic": _format_topics(getattr(doc, "topics", None)),
        "SampleDate": resolved_sample_date,
        "Window": window,
        "Query": resolved_query,
    }


def normalize_and_deduplicate(
    docs: Iterable[Any],
    *,
    sample_date: str | None = None,
    window: str = "",
    query: str = "",
) -> list[dict[str, Any]]:
    """Normalize documents, deduplicate by URL/RepoName, and sort by Stars desc."""
    rows: list[dict[str, Any]] = []
    by_url: dict[str, dict[str, Any]] = {}
    by_name: dict[str, dict[str, Any]] = {}

    for doc in docs:
        row = normalize_repo(doc, sample_date=sample_date, window=window, query=query)
        if row is None:
            continue

        norm_url = row["URL"].rstrip("/").lower()
        norm_name = row["RepoName"].lower()
        existing_row = by_url.get(norm_url) or by_name.get(norm_name)
        if existing_row is not None:
            new_q = row["Query"]
            if new_q:
                existing_queries = [
                    q.strip() for q in existing_row["Query"].split(";") if q.strip()
                ]
                if new_q.lower() not in {q.lower() for q in existing_queries}:
                    existing_queries.append(new_q)
                    existing_row["Query"] = "; ".join(existing_queries)
            continue

        by_url[norm_url] = row
        by_name[norm_name] = row
        rows.append(row)

    rows.sort(key=lambda r: r["Stars"], reverse=True)
    return rows


def parse_queries(raw_query: str) -> list[str]:
    """Split a semicolon-delimited query string into unique non-empty queries."""
    seen: set[str] = set()
    queries: list[str] = []
    for part in raw_query.split(";"):
        cleaned = part.strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            queries.append(cleaned)
    return queries


def _search_github_repos(
    gh: Any,
    *,
    query: str,
    limit: int,
    created_within_days: int | None,
    wait_seconds: int,
    sleep_fn: Callable[[float], None],
) -> list[Any]:
    """Search GitHub repositories across pages (supporting limit > 100)."""
    if limit <= 0:
        return []

    search_q = build_search_query(query, created_within_days=created_within_days)
    search_url = f"{gh.base_url}/search/repositories"
    docs: list[Any] = []
    page = 1

    while len(docs) < limit:
        per_page = min(MAX_LIMIT, limit - len(docs))
        payload = call_with_rate_limit_backoff(
            lambda p=page, pp=per_page: gh._get_json(
                search_url,
                params={
                    "q": search_q,
                    "sort": "stars",
                    "order": "desc",
                    "per_page": pp,
                    "page": p,
                },
            ),
            label=f"search page {page}",
            wait_seconds=wait_seconds,
            sleep_fn=sleep_fn,
        )
        if not isinstance(payload, dict):
            break
        items = payload.get("items")
        if not isinstance(items, list) or not items:
            break

        for item in items:
            if isinstance(item, dict):
                doc = gh._repo_to_document(
                    item,
                    paged=False,
                    include_authors=False,
                    include_readme=False,
                    text_page_size=None,
                    page_separator="\f",
                    join_separator="\n\n",
                )
                homepage = _clean_url(item.get("homepage"))
                if homepage:
                    doc.extra["homepage"] = homepage
                docs.append(doc)
                if len(docs) >= limit:
                    break

        if len(items) < per_page:
            break
        page += 1

    return docs


def _enrich_readme_images(
    gh: Any,
    docs: list[Any],
    *,
    existing_repos: dict[str, dict[str, str]],
    include_readme: bool,
    wait_seconds: int,
    sleep_fn: Callable[[float], None],
) -> None:
    """Populate doc.image_urls from existing_repos cache or by fetching README."""
    reused_count = 0
    fetched_count = 0

    for doc in docs:
        repo_name = (getattr(doc, "id", None) or getattr(doc, "title", None) or "").strip()
        cached = existing_repos.get(repo_name.lower())
        if cached is not None:
            cached_image = _clean_url(cached.get("Image", ""))
            if cached_image:
                doc.image_urls = [cached_image]
            cached_homepage = _clean_url(cached.get("Homepage", ""))
            if cached_homepage and isinstance(getattr(doc, "extra", None), dict):
                doc.extra.setdefault("homepage", cached_homepage)
            reused_count += 1
            continue

        if not include_readme or "/" not in repo_name:
            continue

        owner_part, repo_part = repo_name.split("/", 1)
        default_branch = getattr(doc, "default_branch", None) or "main"
        readme_text = call_with_rate_limit_backoff(
            lambda o=owner_part, r=repo_part: gh._fetch_readme(o, r),
            label=f"README fetch for {repo_name}",
            wait_seconds=wait_seconds,
            sleep_fn=sleep_fn,
        )
        fetched_count += 1
        if readme_text:
            doc.image_urls = extract_readme_image_urls(
                readme_text,
                owner=owner_part,
                repo=repo_part,
                default_branch=default_branch,
            )

        # Cache in memory so subsequent keywords in the same run skip /readme
        cached_homepage = ""
        if isinstance(getattr(doc, "extra", None), dict):
            cached_homepage = _clean_url(doc.extra.get("homepage", ""))
        existing_repos[repo_name.lower()] = {
            "RepoName": repo_name,
            "Image": _first_valid_image(doc),
            "Homepage": cached_homepage,
        }

    logger.info(
        "README enrichment complete: reused=%d from sheet cache, fetched=%d from GitHub.",
        reused_count,
        fetched_count,
    )


def fetch_github_repos(
    *,
    query: str = DEFAULT_QUERY,
    limit: int = DEFAULT_LIMIT,
    created_within_days: int | None = None,
    include_readme: bool = True,
    gh_token: str | None = None,
    existing_repos: dict[str, dict[str, str]] | None = None,
    sample_date: str | None = None,
    rate_limit_wait_seconds: int = DEFAULT_RATE_LIMIT_WAIT_SECONDS,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> list[dict[str, Any]]:
    """Fetch, enrich (skipping existing RepoName READMEs), and normalize GitHub repos."""
    queries = parse_queries(query)
    if not queries:
        return []

    source_kwargs: dict[str, Any] = {}
    if gh_token:
        source_kwargs["token"] = gh_token

    cache = existing_repos if existing_repos is not None else {}
    all_docs: list[Any] = []

    with korpus.get_source("github", **source_kwargs) as gh:
        for single_query in queries:
            logger.info("Searching GitHub for query=%r (limit=%d)...", single_query, limit)
            docs = _search_github_repos(
                gh,
                query=single_query,
                limit=limit,
                created_within_days=created_within_days,
                wait_seconds=rate_limit_wait_seconds,
                sleep_fn=sleep_fn,
            )
            _enrich_readme_images(
                gh,
                docs,
                existing_repos=cache,
                include_readme=include_readme,
                wait_seconds=rate_limit_wait_seconds,
                sleep_fn=sleep_fn,
            )
            for doc in docs:
                if isinstance(getattr(doc, "extra", None), dict):
                    doc.extra["_query"] = single_query
            all_docs.extend(docs)

    window = f"{created_within_days}d" if created_within_days is not None else ""
    return normalize_and_deduplicate(all_docs, sample_date=sample_date, window=window)


def post_to_google_sheet(
    *,
    web_app_url: str,
    token: str,
    rows: list[dict[str, Any]],
    sheet: str = TARGET_SHEET,
    mode: str = "append",
) -> dict[str, Any]:
    """POST normalized repository rows to the Google Apps Script Web App."""
    payload = {
        "token": token,
        "sheet": sheet,
        "mode": mode,
        "rows": rows,
    }
    response = requests.post(
        web_app_url,
        json=payload,
        timeout=REQUEST_TIMEOUT_SECONDS,
        allow_redirects=True,
    )
    response.raise_for_status()

    try:
        result = response.json()
    except ValueError as exc:
        content_type = response.headers.get("Content-Type", "unknown")
        snippet = response.text.strip().replace("\n", " ")[:300]
        raise RuntimeError(
            f"Google Apps Script returned non-JSON response "
            f"(HTTP {response.status_code}, Content-Type={content_type}, "
            f"url={response.url}): {snippet!r}"
        ) from exc

    if not isinstance(result, dict):
        raise RuntimeError(f"Unexpected response payload type: {type(result).__name__}")
    if result.get("status") == "error" or result.get("ok") is False:
        message = result.get("message") or result.get("error") or str(result)
        raise RuntimeError(f"Google Apps Script error: {message}")

    return result


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Fetch trending Agentic AI GitHub repos and sync to Google Sheets."
    )
    parser.add_argument(
        "--query",
        default=DEFAULT_QUERY,
        help=(
            "GitHub search keyword(s), semicolon-separated for multiple "
            f"(default: {DEFAULT_QUERY!r})"
        ),
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"Maximum number of repos to fetch (default: {DEFAULT_LIMIT})",
    )
    parser.add_argument(
        "--created-within-days",
        type=int,
        default=None,
        help="Optional: restrict to repos created within the last N days",
    )
    parser.add_argument(
        "--no-readme",
        action="store_true",
        help="Skip fetching READMEs for image extraction",
    )
    parser.add_argument(
        "--rate-limit-wait",
        type=int,
        default=DEFAULT_RATE_LIMIT_WAIT_SECONDS,
        help=(
            "Seconds to pause before retrying on GitHub HTTP 403/429 "
            f"(default: {DEFAULT_RATE_LIMIT_WAIT_SECONDS})"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and normalize repos without posting to Google Sheets",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    load_dotenv()
    args = parse_args(argv)

    gh_token = (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip() or None
    web_app_url = (os.environ.get("GOOGLE_SHEET_WEB_APP_URL") or "").strip()
    sheet_token = (os.environ.get("GOOGLE_SHEET_TOKEN") or "").strip()

    if not args.dry_run:
        missing = [
            name
            for name, val in (
                ("GOOGLE_SHEET_WEB_APP_URL", web_app_url),
                ("GOOGLE_SHEET_TOKEN", sheet_token),
            )
            if not val
        ]
        if missing:
            logger.error("Missing required environment variable(s): %s", ", ".join(missing))
            return 1

    existing_repos: dict[str, dict[str, str]] = {}
    if web_app_url and sheet_token:
        existing_repos = fetch_existing_repos_from_sheet(
            web_app_url=web_app_url,
            token=sheet_token,
            sheet=TARGET_SHEET,
        )

    sample_date = dt.datetime.now(dt.UTC).strftime("%Y-%m-%d")
    logger.info(
        "Fetching GitHub repos (query=%r, limit=%d, include_readme=%s, sample_date=%s)...",
        args.query,
        args.limit,
        not args.no_readme,
        sample_date,
    )
    rows = fetch_github_repos(
        query=args.query,
        limit=args.limit,
        created_within_days=args.created_within_days,
        include_readme=not args.no_readme,
        gh_token=gh_token,
        existing_repos=existing_repos,
        sample_date=sample_date,
        rate_limit_wait_seconds=args.rate_limit_wait,
    )

    if not rows:
        logger.warning(
            "0 valid repositories returned; aborting without updating '%s'.",
            TARGET_SHEET,
        )
        return 1

    logger.info("Fetched and normalized %d unique repositories.", len(rows))

    if args.dry_run:
        print(json.dumps(rows, indent=2))
        return 0

    result = post_to_google_sheet(
        web_app_url=web_app_url,
        token=sheet_token,
        rows=rows,
        sheet=TARGET_SHEET,
        mode="append",
    )
    written = result.get("written", len(rows))
    logger.info(
        "Sync complete: fetched=%d, written=%s, sheet=%r, mode='append'",
        len(rows),
        written,
        TARGET_SHEET,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
