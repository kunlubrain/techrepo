"""Unit tests for sync_github."""

from __future__ import annotations

import datetime as dt
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from korpus.exceptions import RateLimitError, SourceFetchError

import sync_github


def _make_doc(**overrides: object) -> SimpleNamespace:
    defaults: dict[str, object] = {
        "id": "owner/repo",
        "title": "owner/repo",
        "url": "https://github.com/owner/repo",
        "description": "  An agentic framework  ",
        "stargazers_count": 1234,
        "date": dt.datetime(2026, 11, 18, 10, 30, tzinfo=dt.UTC),
        "topics": ["agentic-ai", " multi-agent ", "Agentic-AI", ""],
        "default_branch": "main",
        "image_urls": ["not-a-url", "https://example.com/preview.png", "https://example.com/2.png"],
        "extra": {"source": "github"},
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


class NormalizeTests(unittest.TestCase):
    def test_normalize_repo_full_includes_sample_date(self) -> None:
        doc = _make_doc(extra={"source": "github", "homepage": "https://hermesagent.com"})
        row = sync_github.normalize_repo(
            doc, sample_date="2026-12-31", window="30d", query="ai agent"
        )
        self.assertEqual(
            row,
            {
                "RepoName": "owner/repo",
                "URL": "https://github.com/owner/repo",
                "Description": "An agentic framework",
                "Stars": 1234,
                "Homepage": "https://hermesagent.com",
                "Image": "https://example.com/preview.png",
                "CreationDate": "2026-11-18",
                "Topic": "agentic-ai; multi-agent",
                "SampleDate": "2026-12-31",
                "Window": "30d",
                "Query": "ai agent",
            },
        )

    def test_normalize_repo_handles_empty_optional_fields(self) -> None:
        doc = _make_doc(
            description=None,
            stargazers_count=-5,
            date=None,
            topics=[],
            image_urls=[],
            extra={"homepage": "ftp://invalid.example.com"},
        )
        row = sync_github.normalize_repo(doc, sample_date="2026-12-31")
        assert row is not None
        self.assertEqual(row["Description"], "")
        self.assertEqual(row["Stars"], 0)
        self.assertEqual(row["Homepage"], "")
        self.assertEqual(row["Image"], "")
        self.assertEqual(row["CreationDate"], "")
        self.assertEqual(row["Topic"], "")
        self.assertEqual(row["SampleDate"], "2026-12-31")
        self.assertEqual(row["Window"], "")
        self.assertEqual(row["Query"], "")

    def test_normalize_and_deduplicate_sorts_by_stars_desc(self) -> None:
        docs = [
            _make_doc(
                id="a/low",
                url="https://github.com/a/low",
                stargazers_count=10,
                extra={"_query": "ai agent"},
            ),
            _make_doc(
                id="b/high",
                url="https://github.com/b/high",
                stargazers_count=500,
                extra={"_query": "ai agent"},
            ),
            _make_doc(
                id="b/high",
                url="https://github.com/b/high/",
                stargazers_count=999,
                extra={"_query": "ontology"},
            ),
            _make_doc(id="", url="https://github.com/invalid/name", title=""),
        ]
        rows = sync_github.normalize_and_deduplicate(docs, sample_date="2026-12-31")
        self.assertEqual([r["RepoName"] for r in rows], ["b/high", "a/low"])
        self.assertEqual([r["Stars"] for r in rows], [500, 10])
        self.assertEqual(rows[0]["Query"], "ai agent; ontology")
        self.assertEqual(rows[1]["Query"], "ai agent")


class RateLimitAndCacheTests(unittest.TestCase):
    def test_backoff_pauses_and_retries_on_403_and_429(self) -> None:
        calls = 0
        sleeps: list[float] = []

        def flaky() -> str:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RateLimitError("rate limited", status_code=429)
            if calls == 2:
                raise SourceFetchError("forbidden", status_code=403)
            return "ok"

        result = sync_github.call_with_rate_limit_backoff(
            flaky,
            label="test-call",
            wait_seconds=120,
            max_retries=3,
            sleep_fn=sleeps.append,
        )
        self.assertEqual(result, "ok")
        self.assertEqual(calls, 3)
        self.assertEqual(sleeps, [120, 120])

    @patch("sync_github.requests.get")
    def test_fetch_existing_repos_from_sheet_maps_reponame(self, mock_get: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "status": "ok",
            "sheet": "github",
            "values": [
                ["RepoName", "URL", "Image", "Homepage"],
                ["owner/cached", "https://github.com/owner/cached", "https://img.test/a.png", ""],
            ],
        }
        mock_get.return_value = mock_resp

        existing = sync_github.fetch_existing_repos_from_sheet(
            web_app_url="https://script.google.com/macros/s/test/exec",
            token="secret",
        )
        self.assertIn("owner/cached", existing)
        self.assertEqual(existing["owner/cached"]["Image"], "https://img.test/a.png")

    def test_enrich_readme_images_skips_cached_repos(self) -> None:
        cached_doc = _make_doc(id="owner/cached", image_urls=[])
        new_doc = _make_doc(id="owner/new", image_urls=[])

        mock_gh = MagicMock()
        mock_gh._fetch_readme.return_value = "![logo](https://example.com/new.png)"

        sync_github._enrich_readme_images(
            mock_gh,
            [cached_doc, new_doc],
            existing_repos={
                "owner/cached": {"RepoName": "owner/cached", "Image": "https://cached.test/img.png"}
            },
            include_readme=True,
            wait_seconds=10,
            sleep_fn=lambda _: None,
        )

        self.assertEqual(cached_doc.image_urls, ["https://cached.test/img.png"])
        self.assertEqual(new_doc.image_urls, ["https://example.com/new.png"])
        mock_gh._fetch_readme.assert_called_once_with("owner", "new")

    def test_parse_queries_splits_trims_and_deduplicates(self) -> None:
        self.assertEqual(
            sync_github.parse_queries("ai agent; ontology ; ; AI agent; chatbot"),
            ["ai agent", "ontology", "chatbot"],
        )

    def test_enrich_readme_images_caches_newly_fetched_repo_in_memory(self) -> None:
        cache: dict[str, dict[str, str]] = {}
        doc_first = _make_doc(id="owner/shared", image_urls=[])
        doc_second = _make_doc(id="owner/shared", image_urls=[])

        mock_gh = MagicMock()
        mock_gh._fetch_readme.return_value = "![logo](https://example.com/shared.png)"

        sync_github._enrich_readme_images(
            mock_gh,
            [doc_first],
            existing_repos=cache,
            include_readme=True,
            wait_seconds=10,
            sleep_fn=lambda _: None,
        )
        sync_github._enrich_readme_images(
            mock_gh,
            [doc_second],
            existing_repos=cache,
            include_readme=True,
            wait_seconds=10,
            sleep_fn=lambda _: None,
        )

        self.assertEqual(doc_first.image_urls, ["https://example.com/shared.png"])
        self.assertEqual(doc_second.image_urls, ["https://example.com/shared.png"])
        mock_gh._fetch_readme.assert_called_once_with("owner", "shared")


class PostAndCliTests(unittest.TestCase):
    @patch("sync_github.requests.post")
    def test_post_to_google_sheet_success(self, mock_post: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "status": "ok",
            "sheet": "github",
            "mode": "append",
            "written": 1,
        }
        mock_post.return_value = mock_resp

        result = sync_github.post_to_google_sheet(
            web_app_url="https://script.google.com/macros/s/test/exec",
            token="secret",
            rows=[{"RepoName": "a/b"}],
        )
        self.assertEqual(result["written"], 1)
        mock_post.assert_called_once()
        sent_json = mock_post.call_args.kwargs["json"]
        self.assertEqual(sent_json["mode"], "append")

    @patch("sync_github.requests.post")
    def test_post_to_google_sheet_error_status_raises(self, mock_post: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"status": "error", "message": "Invalid token"}
        mock_post.return_value = mock_resp

        with self.assertRaises(RuntimeError):
            sync_github.post_to_google_sheet(
                web_app_url="https://script.google.com/macros/s/test/exec",
                token="bad",
                rows=[{"RepoName": "a/b"}],
            )

    @patch("sync_github.fetch_github_repos", return_value=[])
    def test_main_exits_nonzero_on_empty_results(self, _mock_fetch: MagicMock) -> None:
        code = sync_github.main(["--dry-run"])
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
