"""Daily AI & tech news pull via Gemini + Google Search grounding -> Google Sheets."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import math
import os
import sys
from collections.abc import Iterable
from typing import Any
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv
from google import genai
from google.genai import types

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gemini-helium"
GEMINI_TIMEOUT_MS = 60_000
DEFAULT_PRIMARY_LIMIT = 25
SECONDARY_PROMPT_DEFAULT_LIMIT = 10
MODEL_ALIASES: dict[str, str] = {
    "helium": "gemini-helium",
    "neon": "gemini-4-neon",
    "flash": "gemini-3.8-flash",
}
BERLIN_TZ = ZoneInfo("Europe/Berlin")
REQUEST_TIMEOUT_SECONDS = 30
HOT_SHEET = "hot"
HOTPICK_SHEET = "hotpick"
DUMP_SHEET = "dump"
LOG_SHEET = "log"

DEFAULT_PROMPTS: tuple[str, ...] = (
    (
        'Important news about (AI OR tech OR "physical AI" OR robotics OR chips OR semiconductors) '
        "in the last 24 hours. Given each a shocking score."
    ),
    (
        "Important news about agentic coding e.g. adoption in industry or new tools etc. "
        "in the last 24 hours. Given each a shocking score."
    ),
    (
        "Important news about big round of AI startup funding at least 5M USD "
        "in the last 24 hours. Given each a shocking score."
    ),
)

NEWS_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "title": {"type": "STRING"},
            "date": {"type": "STRING"},
            "source_url": {"type": "STRING"},
            "shocking": {"type": "NUMBER"},
            "entity": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "name": {"type": "STRING"},
                        "type": {"type": "STRING"},
                    },
                    "required": ["name", "type"],
                },
            },
            "location": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {"name": {"type": "STRING"}},
                    "required": ["name"],
                },
            },
            "topics": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {"name": {"type": "STRING"}},
                    "required": ["name"],
                },
            },
            "keywords": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {"name": {"type": "STRING"}},
                    "required": ["name"],
                },
            },
        },
        "required": ["title", "date", "source_url", "shocking", "entity", "topics", "keywords"],
    },
}


def _clean_http_url(value: Any) -> str:
    """Return trimmed HTTP(S) URL or empty string."""
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(("http://", "https://")):
            return stripped
    return ""


def _validate_date(value: Any, *, fallback: str | None = None) -> str:
    """Validate YYYY-MM-DD date string or return fallback (empty string if None)."""
    if isinstance(value, str):
        candidate = value.strip()[:10]
        try:
            dt.date.fromisoformat(candidate)
            return candidate
        except ValueError:
            pass
    return fallback or ""


def _clamp_shocking(value: Any) -> float:
    """Return finite float clamped to [0.0, 1.0]."""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(num):
        return 0.0
    return max(0.0, min(1.0, round(num, 4)))


def _normalize_named_items(raw: Any, *, include_type: bool = False) -> list[dict[str, str]]:
    """Normalize an array of {name, [type]} objects."""
    if not isinstance(raw, list):
        return []
    cleaned: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        entry: dict[str, str] = {"name": name}
        if include_type:
            item_type = str(item.get("type") or "").strip() or "Other"
            entry["type"] = item_type
        cleaned.append(entry)
    return cleaned


def compute_article_id(date_str: str, title: str) -> str:
    """Compute deterministic ID YYYYMMDD.<8-hex-sha256> over '{date}|{lower_title}'."""
    payload = f"{date_str}|{title.strip().lower()}".encode()
    digest = hashlib.sha256(payload).hexdigest()[:8]
    return f"{date_str.replace('-', '')}.{digest}"


def build_prompt(
    base_prompt: str,
    *,
    target_date: str,
    utc_now_iso: str | None = None,
    limit: int | None = None,
) -> str:
    """Append timestamp, date, and JSON schema instructions to a base prompt."""
    utc_iso = utc_now_iso or dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    yesterday = (dt.date.fromisoformat(target_date) - dt.timedelta(days=1)).isoformat()
    limit_note = (
        f"- Return at most {limit} of the highest-impact items.\n"
        if limit is not None and limit > 0
        else ""
    )
    return (
        f"{base_prompt.strip()}\n\n"
        f"Current UTC time: {utc_iso}\n"
        f"Reference date (Europe/Berlin): {target_date} "
        f"(allowed window: {yesterday} to {target_date})\n\n"
        "Instructions:\n"
        "- Use Google Search to verify important artificial intelligence and technology news "
        f"published between {yesterday} and {target_date} (last 24-36 hours).\n"
        "- STRICT DATE RULE: Only include articles whose ACTUAL original publication date "
        f"(verified in the search result) is {yesterday} or {target_date}. "
        f"NEVER guess or rewrite an older article's date to {yesterday} or {target_date}. "
        "If an article is older or its date cannot be verified, "
        "OMIT it and return [] if none qualify.\n"
        f"{limit_note}"
        "- Return ONLY a JSON array matching this schema (or [] if none):\n"
        "  - title: concise, factual headline of the story\n"
        "  - date: publication date in YYYY-MM-DD format\n"
        "  - source_url: direct canonical URL to the primary article\n"
        "  - shocking: float between 0.0 and 1.0 (0.0-0.4 routine, 0.41-0.78 notable, "
        "> 0.78 major breakthrough, regulatory shock, or disruptive event)\n"
        '  - entity: array of {"name": string, "type": string} '
        "(e.g. Person, Company, Product, Model, Country)\n"
        '  - location: array of {"name": string} (or [] if not region-specific)\n'
        '  - topics: array of {"name": string} '
        "(e.g. AI, Tech, Regulation, Semiconductors, Robotics)\n"
        '  - keywords: array of {"name": string} with short, specific keyword phrases\n'
    )


def resolve_model(model: str | None) -> str:
    """Resolve a short model alias (e.g. 'carbon') or return the model ID."""
    if not model or not model.strip():
        return DEFAULT_MODEL
    cleaned = model.strip()
    return MODEL_ALIASES.get(cleaned.lower(), cleaned)


def parse_queries(raw_query: str | None) -> list[str]:
    """Return custom semicolon-delimited prompts or the 3 default prompts."""
    if not raw_query or not raw_query.strip():
        return list(DEFAULT_PROMPTS)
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


def normalize_article(item: Any, *, default_date: str | None = None) -> dict[str, Any] | None:
    """Normalize a raw Gemini JSON item into the internal article representation."""
    if not isinstance(item, dict):
        return None
    title = str(item.get("title") or "").strip()
    if not title:
        return None

    date_str = _validate_date(item.get("date"), fallback=default_date)
    if not date_str:
        return None
    raw_url = (
        item.get("source_url") if item.get("source_url") is not None else item.get("sourceUrl")
    )
    source_url = _clean_http_url(raw_url)

    return {
        "id": compute_article_id(date_str, title),
        "title": title,
        "date": date_str,
        "shocking": _clamp_shocking(item.get("shocking")),
        "entity": _normalize_named_items(item.get("entity"), include_type=True),
        "location": _normalize_named_items(item.get("location")),
        "topics": _normalize_named_items(item.get("topics")),
        "keywords": _normalize_named_items(item.get("keywords")),
        "source_url": source_url,
    }


def deduplicate_articles(
    items: Iterable[Any],
    *,
    default_date: str,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Normalize, filter to [today-1, today], and deduplicate by source_url."""
    min_date = (dt.date.fromisoformat(default_date) - dt.timedelta(days=1)).isoformat()
    max_date = default_date
    seen_keys: set[str] = set()
    deduped: list[dict[str, Any]] = []
    dropped_old = 0

    for raw in items:
        article = normalize_article(raw, default_date=None)
        if article is None:
            dropped_old += 1
            continue
        if article["date"] < min_date or article["date"] > max_date:
            dropped_old += 1
            continue

        if article["source_url"]:
            dedup_key = f"url:{article['source_url'].rstrip('/').lower()}"
        else:
            dedup_key = f"dt:{article['date']}|{article['title'].lower()}"

        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        deduped.append(article)

        if limit is not None and limit > 0 and len(deduped) >= limit:
            break

    if dropped_old:
        logger.info(
            "Filtered out %d article(s) outside %s..%s or missing a valid date.",
            dropped_old,
            min_date,
            max_date,
        )

    return deduped


def _parse_json_list_field(value: Any) -> list[dict[str, Any]]:
    """Parse a JSON array string (or list) from a sheet cell into a list."""
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list):
                return parsed
        except ValueError:
            pass
    return []


def fetch_hotpick_articles(
    *,
    web_app_url: str,
    token: str,
    target_date: str,
    sheet: str = HOTPICK_SHEET,
) -> list[dict[str, Any]]:
    """Fetch manually curated articles from 'hotpick' via doGet."""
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
        logger.warning("Could not read '%s' sheet (continuing without hotpick): %s", sheet, exc)
        return []

    if not isinstance(payload, dict) or payload.get("status") != "ok":
        logger.warning(
            "Unexpected '%s' doGet response (continuing without hotpick): %s",
            sheet,
            payload,
        )
        return []

    values = payload.get("values")
    if not isinstance(values, list) or len(values) < 2:
        return []

    headers = [str(h).strip() for h in values[0]]
    raw_items: list[dict[str, Any]] = []
    for row in values[1:]:
        if not isinstance(row, list):
            continue
        row_map = {
            headers[idx]: row[idx] if idx < len(row) and row[idx] is not None else ""
            for idx in range(len(headers))
        }
        title = str(row_map.get("title") or "").strip()
        if not title:
            continue
        date_val = str(row_map.get("date") or "").strip() or target_date
        raw_items.append(
            {
                "title": title,
                "date": date_val,
                "shocking": row_map.get("shocking", 0.0),
                "entity": _parse_json_list_field(row_map.get("entity")),
                "topics": _parse_json_list_field(row_map.get("topics")),
                "keywords": _parse_json_list_field(row_map.get("keywords")),
                "source_url": row_map.get("source_url", ""),
            }
        )

    logger.info("Loaded %d candidate row(s) from '%s'.", len(raw_items), sheet)
    return raw_items


def to_sheet_row(article: dict[str, Any]) -> dict[str, Any]:
    """Convert a normalized article into the 7-column 'hot'/'dump' sheet row."""
    return {
        "title": article["title"],
        "date": article["date"],
        "shocking": article["shocking"],
        "entity": json.dumps(article["entity"], separators=(",", ":"), ensure_ascii=False),
        "topics": json.dumps(article["topics"], separators=(",", ":"), ensure_ascii=False),
        "keywords": json.dumps(article["keywords"], separators=(",", ":"), ensure_ascii=False),
        "source_url": article["source_url"],
    }


def _strip_json_fences(text: str) -> str:
    """Strip optional markdown code fences around JSON output."""
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return stripped


def query_gemini_news(
    client: Any,
    prompt: str,
    *,
    model: str = DEFAULT_MODEL,
    usage_totals: dict[str, int] | None = None,
) -> list[Any]:
    """Call Gemini with Google Search grounding and parse the JSON array response."""
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            tools=[{"google_search": {}}],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            thinking_config=types.ThinkingConfig(thinking_budget=0),
            response_mime_type="application/json",
            response_schema=NEWS_RESPONSE_SCHEMA,
        ),
    )
    if usage_totals is not None:
        meta = getattr(response, "usage_metadata", None)
        if meta is not None:
            usage_totals["tokenout"] = usage_totals.get("tokenout", 0) + int(
                getattr(meta, "candidates_token_count", 0) or 0
            )
            usage_totals["tokenthinking"] = usage_totals.get("tokenthinking", 0) + int(
                getattr(meta, "thoughts_token_count", 0) or 0
            )
    raw_text = getattr(response, "text", None)
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise RuntimeError("Gemini returned an empty response.")

    cleaned = _strip_json_fences(raw_text)
    try:
        parsed = json.loads(cleaned)
    except ValueError as exc:
        raise RuntimeError(f"Failed to parse Gemini JSON output: {cleaned[:300]!r}") from exc

    if not isinstance(parsed, list):
        raise RuntimeError(f"Expected JSON array from Gemini, got {type(parsed).__name__}.")
    return parsed


def fetch_news_articles(
    *,
    gemini_api_key: str,
    target_date: str,
    queries: list[str],
    model: str = DEFAULT_MODEL,
    limit: int | None = None,
    limit_all: int | None = None,
    usage_totals: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Run all prompts serially via Gemini + Google Search and deduplicate."""
    client = genai.Client(
        api_key=gemini_api_key,
        http_options=types.HttpOptions(timeout=GEMINI_TIMEOUT_MS),
    )
    all_raw: list[Any] = []
    secondary_limit = limit_all if limit_all is not None else SECONDARY_PROMPT_DEFAULT_LIMIT

    for idx, base_prompt in enumerate(queries, start=1):
        prompt_limit = limit if idx == 1 else secondary_limit
        full_prompt = build_prompt(base_prompt, target_date=target_date, limit=prompt_limit)
        logger.info(
            "Running prompt %d/%d (limit=%s, %r)...",
            idx,
            len(queries),
            prompt_limit,
            base_prompt[:60],
        )
        try:
            items = query_gemini_news(
                client,
                full_prompt,
                model=model,
                usage_totals=usage_totals,
            )
        except Exception as exc:
            raise RuntimeError(f"Prompt {idx}/{len(queries)} failed: {exc}") from exc
        logger.info("Prompt %d/%d returned %d raw item(s).", idx, len(queries), len(items))
        all_raw.extend(items)

    return deduplicate_articles(all_raw, default_date=target_date)


def post_to_google_sheet(
    *,
    web_app_url: str,
    token: str,
    sheet: str,
    mode: str,
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """POST news rows to Google Apps Script Web App and validate JSON response."""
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
    if (
        result.get("status") == "error"
        or result.get("ok") is False
        or result.get("success") is False
    ):
        message = result.get("message") or result.get("error") or str(result)
        raise RuntimeError(f"Google Apps Script error: {message}")

    return result


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description=(
            "Pull daily AI & tech news via Gemini + Google Search and sync to Google Sheets."
        )
    )
    parser.add_argument(
        "--query",
        default=None,
        help="Optional custom query (or semicolon-separated queries) instead of the 3 defaults",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_PRIMARY_LIMIT,
        help=(
            f"Max articles for the first prompt (default: {DEFAULT_PRIMARY_LIMIT}; "
            f"prompts 2+ default to {SECONDARY_PROMPT_DEFAULT_LIMIT})"
        ),
    )
    parser.add_argument(
        "--limitall",
        type=int,
        default=None,
        help="Optional max articles for prompts 2 and 3 (overrides default 10)",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Optional reference date YYYY-MM-DD (defaults to today in Europe/Berlin)",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=(f"Gemini model ID or alias: helium, neon, flash (default: {DEFAULT_MODEL})"),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and normalize news without writing to Google Sheets",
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

    default_today = dt.datetime.now(BERLIN_TZ).strftime("%Y-%m-%d")
    if args.date:
        try:
            dt.date.fromisoformat(args.date.strip())
        except ValueError:
            logger.error("Invalid --date %r; expected YYYY-MM-DD.", args.date)
            return 1
        target_date = args.date.strip()
    else:
        target_date = default_today

    gemini_api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    web_app_url = (os.environ.get("GOOGLE_SHEET_WEB_APP_URL") or "").strip()
    sheet_token = (os.environ.get("GOOGLE_SHEET_TOKEN") or "").strip()

    missing = []
    if not gemini_api_key:
        missing.append("GEMINI_API_KEY")
    if not args.dry_run:
        if not web_app_url:
            missing.append("GOOGLE_SHEET_WEB_APP_URL")
        if not sheet_token:
            missing.append("GOOGLE_SHEET_TOKEN")
    if missing:
        logger.error("Missing required environment variable(s): %s", ", ".join(missing))
        return 1

    queries = parse_queries(args.query)
    if not queries:
        logger.error("No valid queries provided.")
        return 1

    resolved_model = resolve_model(args.model)
    usage_totals: dict[str, int] = {"tokenout": 0, "tokenthinking": 0}
    gemini_articles = fetch_news_articles(
        gemini_api_key=gemini_api_key,
        target_date=target_date,
        queries=queries,
        model=resolved_model,
        limit=args.limit,
        limit_all=args.limitall,
        usage_totals=usage_totals,
    )

    hotpick_raw: list[dict[str, Any]] = []
    if web_app_url and sheet_token:
        hotpick_raw = fetch_hotpick_articles(
            web_app_url=web_app_url,
            token=sheet_token,
            target_date=target_date,
        )

    # Merge hotpick (first, so manual curations take precedence) with Gemini articles
    articles = deduplicate_articles([*hotpick_raw, *gemini_articles], default_date=target_date)

    if not articles:
        logger.warning(
            "0 unique articles returned; skipping both '%s' and '%s'.",
            HOT_SHEET,
            DUMP_SHEET,
        )
        return 1

    rows = [to_sheet_row(article) for article in articles]
    logger.info(
        "Normalized %d unique article(s) (first id=%s, tokenout=%d, tokenthinking=%d).",
        len(rows),
        articles[0]["id"],
        usage_totals["tokenout"],
        usage_totals["tokenthinking"],
    )

    if args.dry_run:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0

    hot_res = post_to_google_sheet(
        web_app_url=web_app_url,
        token=sheet_token,
        sheet=HOT_SHEET,
        mode="overwrite",
        rows=rows,
    )
    dump_res = post_to_google_sheet(
        web_app_url=web_app_url,
        token=sheet_token,
        sheet=DUMP_SHEET,
        mode="append",
        rows=rows,
    )
    log_row = {
        "task": f"sync_news ({resolved_model}, articles={len(rows)})",
        "tokenout": usage_totals["tokenout"],
        "tokenthinking": usage_totals["tokenthinking"],
        "time": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
    }
    post_to_google_sheet(
        web_app_url=web_app_url,
        token=sheet_token,
        sheet=LOG_SHEET,
        mode="append",
        rows=[log_row],
    )
    logger.info(
        "Sync complete: articles=%d, hot_written=%s, dump_written=%s, "
        "tokenout=%d, tokenthinking=%d",
        len(rows),
        hot_res.get("written", len(rows)),
        dump_res.get("written", len(rows)),
        usage_totals["tokenout"],
        usage_totals["tokenthinking"],
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
