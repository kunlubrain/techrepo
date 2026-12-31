"""Sync top trending Agentic AI GitHub repositories to Google Sheets."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import sys
from collections.abc import Iterable
from typing import Any

import korpus
import requests
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

DEFAULT_QUERY = "Agentic AI"
DEFAULT_LIMIT = 30
TARGET_SHEET = "Github"
REQUEST_TIMEOUT_SECONDS = 30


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


def normalize_repo(doc: Any) -> dict[str, Any] | None:
    """Map a korpus GitHubDocument to the 8-column 'Github' sheet row schema."""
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

    return {
        "RepoName": repo_name,
        "URL": url,
        "Description": description,
        "Stars": stars,
        "Homepage": homepage,
        "Image": _first_valid_image(doc),
        "CreationDate": _format_creation_date(doc),
        "Topic": _format_topics(getattr(doc, "topics", None)),
    }


def normalize_and_deduplicate(docs: Iterable[Any]) -> list[dict[str, Any]]:
    """Normalize documents, deduplicate by URL/RepoName, and sort by Stars desc."""
    rows: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    seen_names: set[str] = set()

    for doc in docs:
        row = normalize_repo(doc)
        if row is None:
            continue

        norm_url = row["URL"].rstrip("/").lower()
        norm_name = row["RepoName"].lower()
        if norm_url in seen_urls or norm_name in seen_names:
            continue

        seen_urls.add(norm_url)
        seen_names.add(norm_name)
        rows.append(row)

    rows.sort(key=lambda r: r["Stars"], reverse=True)
    return rows


def fetch_github_repos(
    *,
    query: str = DEFAULT_QUERY,
    limit: int = DEFAULT_LIMIT,
    created_within_days: int | None = None,
    include_readme: bool = True,
    gh_token: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch and normalize GitHub repositories via korpus."""
    stream_kwargs: dict[str, Any] = {
        "limit": limit,
        "include_readme": include_readme,
    }
    if created_within_days is not None:
        stream_kwargs["created_within_days"] = created_within_days
    if gh_token:
        stream_kwargs["source_kwargs"] = {"token": gh_token}

    docs = list(korpus.stream("github", query, **stream_kwargs))
    return normalize_and_deduplicate(docs)


def post_to_google_sheet(
    *,
    web_app_url: str,
    token: str,
    rows: list[dict[str, Any]],
    sheet: str = TARGET_SHEET,
) -> dict[str, Any]:
    """POST normalized repository rows to the Google Apps Script Web App."""
    payload = {
        "token": token,
        "sheet": sheet,
        "mode": "overwrite",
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
        raise RuntimeError(
            f"Google Apps Script returned non-JSON response (HTTP {response.status_code})"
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
        help=f"GitHub search keyword (default: {DEFAULT_QUERY!r})",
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

    if not args.dry_run:
        web_app_url = (os.environ.get("GOOGLE_SHEET_WEB_APP_URL") or "").strip()
        sheet_token = (os.environ.get("GOOGLE_SHEET_TOKEN") or "").strip()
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
    else:
        web_app_url = ""
        sheet_token = ""

    logger.info(
        "Fetching GitHub repos (query=%r, limit=%d, include_readme=%s)...",
        args.query,
        args.limit,
        not args.no_readme,
    )
    rows = fetch_github_repos(
        query=args.query,
        limit=args.limit,
        created_within_days=args.created_within_days,
        include_readme=not args.no_readme,
        gh_token=gh_token,
    )

    if not rows:
        logger.warning(
            "0 valid repositories returned; aborting without overwriting '%s'.",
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
    )
    written = result.get("written", len(rows))
    logger.info(
        "Sync complete: fetched=%d, written=%s, sheet=%r",
        len(rows),
        written,
        TARGET_SHEET,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
