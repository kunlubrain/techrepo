"""Unit tests for sync_github."""

from __future__ import annotations

import datetime as dt
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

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
        "image_urls": ["not-a-url", "https://example.com/preview.png", "https://example.com/2.png"],
        "extra": {"source": "github"},
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


class NormalizeTests(unittest.TestCase):
    def test_normalize_repo_full(self) -> None:
        doc = _make_doc()
        row = sync_github.normalize_repo(doc)
        self.assertEqual(
            row,
            {
                "RepoName": "owner/repo",
                "URL": "https://github.com/owner/repo",
                "Description": "An agentic framework",
                "Stars": 1234,
                "Homepage": "",
                "Image": "https://example.com/preview.png",
                "CreationDate": "2026-11-18",
                "Topic": "agentic-ai; multi-agent",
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
        row = sync_github.normalize_repo(doc)
        assert row is not None
        self.assertEqual(row["Description"], "")
        self.assertEqual(row["Stars"], 0)
        self.assertEqual(row["Homepage"], "")
        self.assertEqual(row["Image"], "")
        self.assertEqual(row["CreationDate"], "")
        self.assertEqual(row["Topic"], "")

    def test_normalize_and_deduplicate_sorts_by_stars_desc(self) -> None:
        docs = [
            _make_doc(id="a/low", url="https://github.com/a/low", stargazers_count=10),
            _make_doc(id="b/high", url="https://github.com/b/high", stargazers_count=500),
            _make_doc(id="b/high", url="https://github.com/b/high/", stargazers_count=999),
            _make_doc(id="", url="https://github.com/invalid/name", title=""),
        ]
        rows = sync_github.normalize_and_deduplicate(docs)
        self.assertEqual([r["RepoName"] for r in rows], ["b/high", "a/low"])
        self.assertEqual([r["Stars"] for r in rows], [500, 10])


class PostAndCliTests(unittest.TestCase):
    @patch("sync_github.requests.post")
    def test_post_to_google_sheet_success(self, mock_post: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "status": "ok",
            "sheet": "Github",
            "mode": "overwrite",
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
